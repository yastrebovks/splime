"""Context preparation/evaluation uses the existing Task and action ledger.

An internal preparation Task has no task08_work row and therefore cannot start
the tool controller. Its explicit bounded job is its only action. A missing job
after acceptance is unknown, never permission to replay a costly effect.
"""

from __future__ import annotations
from typing import Any
from .database import decode, encode
from .errors import ErrorCode, PersonalError
from .validation import digest, new_id, validate, canonical


class ContextAccounting:
    def __init__(self, context: Any):
        self.context = context
        self.service = context.service
        self.store = context.store

    def for_task(self, task_id: str) -> dict | None:
        with self.store.transaction() as c:
            r = c.execute(
                "SELECT id,result FROM context09_commands WHERE kind='context_budget' AND json_extract(result,'$.task_id')=?",
                (task_id,),
            ).fetchone()
        return dict(operation_id=r[0], **decode(r[1])) if r else None

    def check(self, op: str) -> bool:
        from .restore15 import require_new

        require_new(self.store.home, "context", op)
        with self.store.transaction() as c:
            from .context_registration96 import require_registration

            require_registration(c, op)
            r = c.execute(
                "SELECT result FROM context09_commands WHERE id=? AND kind IN('context_budget','context_child','context_task_helper')",
                (op,),
            ).fetchone()
            if not r:
                return False
            value = decode(r[0])
            tid = value["task_id"]
            if tid is None or value.get("status") == "rejected":
                raise PersonalError(ErrorCode.RECEIPT_PENDING)
            task = self.store._task_row(c, tid)
            cancelled = (
                c.execute("SELECT 1 FROM task_events WHERE task_id=? AND kind='cancel_intent'", (tid,)).fetchone()
                is not None
            )
            if cancelled:
                return True
            self.store._start_guards(c, task)
            return False

    def link(self, op: str, parent_op: str, request: dict) -> None:
        from .restore15 import require_new

        require_new(self.store.home, "context", op)
        require_new(self.store.home, "context", parent_op)
        """Trusted evaluation composer: bounded commands declared before any effect."""
        request_digest = digest(request)
        with self.store.transaction() as c:
            from .context_registration96 import require_registration

            require_registration(c, op)
            require_registration(c, parent_op)
            parent = c.execute(
                "SELECT result FROM context09_commands WHERE id=? AND kind='context_budget'", (parent_op,)
            ).fetchone()
            if not parent:
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            receipt = decode(parent[0])
            task = self.store._task(c, receipt["task_id"])
            require_new(self.store.home, "task", task["id"])
            import json

            declared = json.loads(task["original_request"])["context_job"].get("allowed_commands", [])
            if request_digest not in declared or task["state"] != "running":
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            body = dict(parent_op=parent_op, request_digest=request_digest)
            old = self.context.policies._command(c, op, "context_child", body)
            if old:
                raise PersonalError(ErrorCode.RECEIPT_PENDING)
            used = c.execute(
                "SELECT count(*) FROM context09_commands WHERE kind='context_child' AND json_extract(result,'$.task_id')=?",
                (task["id"],),
            ).fetchone()[0]
            if used >= len(declared):
                raise PersonalError(ErrorCode.BUDGET_EXHAUSTED)
            same = c.execute(
                "SELECT count(*) FROM context09_commands WHERE kind='context_child' AND json_extract(result,'$.task_id')=? AND json_extract(result,'$.request_digest')=?",
                (task["id"], request_digest),
            ).fetchone()[0]
            if same >= declared.count(request_digest):
                raise PersonalError(ErrorCode.BUDGET_EXHAUSTED)
            self.context.policies._receipt(
                c,
                op,
                "context_child",
                body,
                dict(task_id=task["id"], parent_op=parent_op, request_digest=request_digest),
            )

    def linked(self, op: str, request: dict) -> bool:
        with self.store.transaction() as c:
            r = c.execute("SELECT result FROM context09_commands WHERE id=? AND kind='context_child'", (op,)).fetchone()
        if not r:
            return False
        if decode(r[0])["request_digest"] != digest(request):
            raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
        if self.check(op):
            raise PersonalError(ErrorCode.REVOKED)
        return True

    def cancel(self, task_id: str, revision: int) -> dict:
        from .restore15 import require_new

        require_new(self.store.home, "task", task_id)
        receipt = self.for_task(task_id)
        if not receipt:
            raise PersonalError(ErrorCode.MISSING_ENTITY)
        with self.store.transaction() as c:
            task = self.store._task_row(c, task_id)
            unknown = task["state"] == "needs_review"
            if unknown:
                self.store._cas(task, revision)
                # Cancellation intent is control, not proof that a missing/unknown Context
                # registration ended. Preserve the existing hold/reason/unknown settlement;
                # moving it back to cancel_requested made recover charge a second hold.
                if not c.execute(
                    "SELECT 1 FROM task_events WHERE task_id=? AND kind='cancel_intent'", (task_id,)
                ).fetchone():
                    # The permanent END-only barrier pins this exact revision/event prefix.
                    # Serialize a first cancel with its INSERT, including after restart. An
                    # existing intent is already part of that checkpoint and stays idempotent.
                    from .context_registration96 import fenced

                    if fenced(c, receipt["operation_id"]):
                        raise PersonalError(ErrorCode.RECEIPT_PENDING)
                    self.store._change(
                        c, task, "cancel_intent", dict(context_operation=receipt["operation_id"], unknown_retained=True)
                    )
        if not unknown:
            self.store.request_cancel(task_id, expected_revision=revision)
        op = receipt["operation_id"]
        try:
            self.service.inference.cancel(op)
        except Exception as exc:
            # A lexical job is owned by the same durable Task, not the runtime table.
            if str(getattr(exc, "code", "")) != "runtime_operation_missing":
                raise
        return self.view(task_id)

    def view(self, task_id: str) -> dict:
        t = self.store.task(task_id)
        receipt = self.for_task(task_id)
        from .restore15 import archived

        return dict(
            task=t,
            execution_reason=t["reason"],
            execution=dict(
                state=t["state"],
                reason=t["reason"],
                allowed_actions=["cancel"]
                if t["state"] in ("queued", "running", "waiting_resources")
                and not archived(self.store.home, "task", task_id)
                else [],
                attempt_id=None,
                run_id=None,
                result=None,
                context_job=receipt,
            ),
        )

    def recover(self) -> None:
        settlements = []
        with self.store.transaction() as c:
            intents = c.execute(
                "SELECT body FROM context09_plans WHERE json_extract(body,'$.kind')='context_budget_intent'"
            ).fetchall()
            for intent in intents:
                b = decode(intent[0])
                op = b["operation_id"]
                from .restore15 import archived

                if archived(self.store.home, "context", op):
                    continue
                settlements.append((op, digest(b["snapshot"])))
                if c.execute("SELECT 1 FROM context09_commands WHERE id=?", (op,)).fetchone():
                    continue
                admitted = c.execute(
                    "SELECT task_id FROM operations WHERE caller=? AND operation='admit' AND key=?",
                    (self.store.owner_id, op),
                ).fetchone()
                tid = admitted[0] if admitted else None
                if tid:
                    task = self.store._task_row(c, tid)
                    if task["state"] not in ("succeeded", "failed", "cancelled", "expired", "needs_review"):
                        # No effect can precede the final context_budget commit / begin return.
                        # CommitA may have returned before the final budget receipt. Only its
                        # exact zero-cost initial marker can exist before begin permits payload.
                        # Retire that marker too; failed Task state alone is not settlement.
                        if (
                            decode(task["snapshot"]) != b["snapshot"]
                            or c.execute("SELECT 1 FROM dispatches WHERE task_id=?", (tid,)).fetchone()
                            or c.execute("SELECT 1 FROM task08_work WHERE task_id=?", (tid,)).fetchone()
                            or c.execute(
                                "SELECT 1 FROM action_ledger WHERE task_id=? AND(action_key<>? OR tokens<>0 OR active_ms<>0)",
                                (tid, op),
                            ).fetchone()
                        ):
                            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
                        markers = c.execute("SELECT * FROM action_ledger WHERE task_id=?", (tid,)).fetchall()
                        if (
                            len(markers) != 1
                            or markers[0]["action_key"] != op
                            or not (
                                (
                                    markers[0]["state"] == "reserved"
                                    and markers[0]["actual_tokens"] is None
                                    and markers[0]["actual_ms"] is None
                                )
                                or (
                                    markers[0]["state"] == "charged"
                                    and markers[0]["actual_tokens"] == 0
                                    and markers[0]["actual_ms"] == 0
                                )
                            )
                        ):
                            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
                        c.execute(
                            "UPDATE action_ledger SET state='charged',actual_tokens=0,actual_ms=0 WHERE task_id=? AND action_key=? AND state='reserved' AND tokens=0 AND active_ms=0",
                            (tid, op),
                        )
                        budget = self.store._ledger_projection(c, tid, decode(task["budget"]))
                        self.store._change(
                            c,
                            task,
                            "context_job_initialization_interrupted",
                            dict(operation_id=op, payload="never_dispatched"),
                            state="failed",
                            phase="complete",
                            reason="context_initialization_interrupted",
                            budget=encode(budget),
                        )
                result = dict(
                    task_id=tid,
                    action_key=None,
                    status="rejected",
                    reason="context_initialization_interrupted",
                    physical_end="payload_never_dispatched",
                )
                self.context.policies._receipt(c, op, "context_budget", b["command_body"], result)
            rows = c.execute(
                "SELECT id FROM context09_commands WHERE kind IN('context_budget','context_task_helper')"
            ).fetchall()
            for r in rows:
                op = r[0]
                from .restore15 import archived

                if archived(self.store.home, "context", op):
                    continue
                job = (
                    c.execute("SELECT state,reason,result FROM context09_jobs WHERE id=?", (op,)).fetchone()
                    or c.execute("SELECT state,reason,result FROM runtime07_operations WHERE id=?", (op,)).fetchone()
                )
                if job and job[0] in ("accepted", "running"):
                    pending = c.execute("SELECT result FROM context09_jobs WHERE id=?", (op,)).fetchone()
                    if pending:
                        reason = "controller_restart_requires_explicit_reconciliation"
                        c.execute("UPDATE context09_jobs SET state='unknown',reason=? WHERE id=?", (reason, op))
                        self.settle(c, op, "unknown", reason, decode(pending[0]) if pending[0] else None)
                    continue
                if job and job[0] in ("completed", "failed", "cancelled", "unavailable", "paused", "unknown"):
                    self.settle(c, op, job[0], job[1], decode(job[2]) if job[2] else None)
                elif not job:
                    self.settle(c, op, "unknown", "accepted_context_job_missing_after_restart", None)
        for op, hashed in settlements:
            outcome = self.store.lookup_operation(self.store.owner_id, "admit", op, hashed)
            if outcome["status"] in ("pending", "unknown"):
                outcome = self.store.close_operation(self.store.owner_id, "admit", op, hashed)
            if outcome["status"] in ("accepted", "rejected", "closed", "registration_refused"):
                self.store.settle_intent(
                    self.store.owner_id,
                    "admit",
                    op,
                    hashed,
                    commit_id=outcome["commit_id"],
                    revision=outcome["revision"],
                )

    def execution_key(self, task_id: str, c: Any = None) -> str:
        if c is None:
            with self.store.transaction() as conn:
                return self.execution_key(task_id, conn)
        row = self.store._task_row(c, task_id)
        resume = c.execute(
            "SELECT max(seq) FROM task_events WHERE task_id=? AND kind='task08_explicit_resume'", (task_id,)
        ).fetchone()[0]
        return digest(dict(context_digest=row["context_digest"], explicit_resume_seq=resume))

    def attach_task(self, op: str, task_id: str, request: dict, *, tokens: int, active_ms: int) -> None:
        from .restore15 import require_new

        require_new(self.store.home, "context", op)
        require_new(self.store.home, "task", task_id)
        """Trusted accepted execution boundary; reserve on the same cumulative ledger."""
        with self.store.transaction() as c:
            from .context_registration96 import require_registration

            require_registration(c, op)
            request = {**request, "execution_key": request.get("execution_key", self.execution_key(task_id, c))}
            if request["execution_key"] != self.execution_key(task_id, c):
                raise PersonalError(ErrorCode.SUMMARY_CHANGED)
            body = dict(task_id=task_id, request=request, tokens=tokens, active_ms=active_ms)
            old = self.context.policies._command(c, op, "context_task_helper", body)
            if old:
                raise PersonalError(ErrorCode.RECEIPT_PENDING)
            prior = c.execute(
                "SELECT 1 FROM context09_commands WHERE kind='context_task_helper' AND json_extract(result,'$.task_id')=? AND json_extract(result,'$.request.execution_key')=?",
                (task_id, request["execution_key"]),
            ).fetchone()
            if prior:
                raise PersonalError(ErrorCode.RECEIPT_PENDING)
            row = self.store._task_row(c, task_id)
            self.store._start_guards(c, row)
            if row["state"] not in ("queued", "running"):
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            self.store._reserve_action(c, task_id, op, tokens, active_ms)
            self.context.policies._receipt(
                c, op, "context_task_helper", body, dict(task_id=task_id, action_key=op, request=request)
            )

    def begin(self, op: str, request: dict, *, tokens: int, active_ms: int, plan: dict | None = None) -> str:
        from .restore15 import require_new

        require_new(self.store.home, "context", op)
        validate("personal_id", op)
        body = dict(request=request, tokens=tokens, active_ms=active_ms, plan_digest=plan["digest"] if plan else None)
        with self.store.transaction() as c:
            from .context_registration96 import require_registration

            require_registration(c, op)
            old = self.context.policies._command(c, op, "context_budget", body)
        if old:
            raise PersonalError(ErrorCode.RECEIPT_PENDING)
        try:
            self.service.host.require_boundary("context09.preparation")
        except PersonalError as exc:
            exc.context_budget_not_accepted = True  # trusted local fact before Draft/intent/CommitA
            raise
        policy = self.context.policies.check(plan["policy_ref"]) if plan else self.context.policies.active()
        self.context.policies.check(dict(id=policy["id"], revision=policy["revision"]))
        text = canonical(dict(context_job=request)).decode()
        if len(text.encode()) > 4096:
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        criteria = ["Complete only this bounded context job; retain unknown costs and physical-end evidence."]
        if plan is None:
            # Accounting pins the active policy and mode, but cannot recursively execute
            # that policy's helpers while creating the helpers' own budget.
            from .context_policy import METHODS

            plan = self.context.assemble(
                text, criteria, policy, dict(methods={m: "off" for m in METHODS}, sources=[]), None
            )
        ctx = dict(
            revision=1,
            route="deterministic_core",
            object_version_ids=[self.service.engine.profile["core_version_id"]],
            solution_ref=None,
            model_pin=None,
            tool_digests=[self.service.engine.profile["tool_digest"]],
            validator_digests=[self.service.engine.profile["validator_digest"]]
            if "validator_digest" in self.service.engine.profile
            else [],
            resource_profile=plan["resource_profile"],
            policy_ref=plan["policy_ref"],
            context_plan_digest=plan["digest"],
        )
        # Existing schema, CommitA, pins, grants, deadline and cumulative projection.
        limits = dict(max_actions=12, max_tokens=8192, max_active_ms=600000, wall_seconds=86400)
        draft = dict(
            id=new_id(),
            installation_id=self.store.installation_id,
            project_id=self.store.project_id,
            owner_id=self.store.owner_id,
            revision=1,
            payload=dict(kind="freeform", text=text, input_refs=[]),
            lineage=None,
            launch_summary_digest=None,
        )
        snapshot = dict(
            draft_id=draft["id"],
            draft_revision=1,
            payload=draft["payload"],
            context=ctx,
            budget_limits=limits,
            scope=dict(
                input_refs=[],
                tool_digests=ctx["tool_digests"],
                effects="read_selected_write_task",
                output_policy="new_task_owned",
            ),
            authorization_template_ref=None,
        )
        snapshot["summary_digest"] = digest(snapshot)
        draft["launch_summary_digest"] = snapshot["summary_digest"]
        self.store.save_draft(draft, expected_revision=0)
        intent = dict(kind="context_budget_intent", operation_id=op, command_body=body, draft=draft, snapshot=snapshot)
        with self.store.transaction() as c:
            if c.execute(
                "SELECT 1 FROM context09_plans WHERE json_extract(body,'$.kind')='context_budget_intent' AND json_extract(body,'$.operation_id')=?",
                (op,),
            ).fetchone():
                raise PersonalError(ErrorCode.RECEIPT_PENDING)
            c.execute("INSERT INTO context09_plans VALUES(?,?)", (digest(intent), encode(intent)))
        self.store._hit("context09_budget_intent_committed")
        hashed = digest(snapshot)
        owner = self.store.owner_id
        self.store.record_intent(owner, "admit", op, hashed, draft_id=draft["id"], draft_revision=1)
        self.store.register_operation(owner, "admit", op, snapshot)
        self.store._hit("context09_budget_registered")
        outcome = self.store.admit(owner, "admit", op, hashed, criteria=criteria)
        self.store._hit("context09_budget_admitted")
        self.store.settle_intent(
            owner, "admit", op, hashed, commit_id=outcome["commit_id"], revision=outcome["revision"]
        )
        task_id = outcome["task_id"]
        task = self.store.task(task_id)
        self.store.transition(
            task_id,
            expected_revision=task["revision"],
            state="running",
            reason="explicit_context_job",
            proof=dict(kind="start_guards", digest=digest(body)),
        )
        with self.store.transaction() as c:
            action_key = new_id()
            self.store._reserve_action(c, task_id, action_key, tokens, active_ms)
            # CommitA's initial zero-cost action is distinct from this bounded job.
            c.execute(
                "UPDATE action_ledger SET state='charged',actual_tokens=0,actual_ms=0 WHERE task_id=? AND action_key=? AND tokens=0 AND active_ms=0",
                (task_id, op),
            )
            row = self.store._task_row(c, task_id)
            self.store._change(
                c,
                row,
                "context_job_reserved",
                dict(operation_id=op),
                budget=encode(self.store._ledger_projection(c, task_id, decode(row["budget"]))),
            )
            self.context.policies._receipt(
                c, op, "context_budget", body, dict(task_id=task_id, action_key=action_key, request_digest=digest(body))
            )
            from .context_registration96 import record_registration

            record_registration(c, self.context, op, task_id, action_key, body)
        return task_id

    def settle(self, c: Any, op: str, state: str, reason: str, result: Any) -> None:
        from .restore15 import archived

        if archived(self.store.home, "context", op):
            return
        row = c.execute(
            "SELECT result,kind FROM context09_commands WHERE id=? AND kind IN('context_budget','context_task_helper')",
            (op,),
        ).fetchone()
        if not row:
            return
        from .context_registration96 import fenced

        if fenced(c, op):
            return  # END consumer owns this original unknown; no second hold/refund.
        receipt = decode(row[0])
        task_id = receipt["task_id"]
        if archived(self.store.home, "task", task_id):
            return
        if task_id is None or receipt["action_key"] is None:
            return
        if row["kind"] == "context_task_helper":
            task = self.store._task_row(c, task_id)
            known = state in ("completed", "failed", "cancelled", "unavailable", "paused")
            action = c.execute(
                "SELECT state FROM action_ledger WHERE task_id=? AND action_key=?", (task_id, receipt["action_key"])
            ).fetchone()
            if action is None or action["state"] == "charged":
                return
            c.execute(
                "UPDATE action_ledger SET state=?,actual_tokens=CASE WHEN ? THEN tokens ELSE NULL END,actual_ms=CASE WHEN ? THEN active_ms ELSE NULL END WHERE task_id=? AND action_key=?",
                ("charged" if known else "unknown", known, known, task_id, receipt["action_key"]),
            )
            budget = self.store._ledger_projection(c, task_id, decode(task["budget"]))
            if not known and task["state"] != "needs_review":
                c.execute(
                    "INSERT INTO holds VALUES(?,?,?,0,NULL)",
                    (new_id(), task_id, digest(dict(context_helper=op, result=result))),
                )
                self.store._change(
                    c,
                    task,
                    "context_helper_unknown",
                    dict(operation_id=op, reason=reason),
                    state="needs_review",
                    phase="reconcile",
                    reason=reason,
                    budget=encode(budget),
                )
            else:
                self.store._change(
                    c, task, "context_helper_accounted", dict(operation_id=op, reason=reason), budget=encode(budget)
                )
            return
        task = self.store._task_row(c, task_id)
        if task["state"] in ("succeeded", "failed", "cancelled", "expired", "needs_review"):
            return
        known = state in ("completed", "failed", "cancelled", "unavailable", "paused")
        children = c.execute(
            "SELECT id FROM context09_commands WHERE kind='context_child' AND json_extract(result,'$.task_id')=?",
            (task_id,),
        ).fetchall()
        for child in children:
            child_result = c.execute("SELECT state FROM runtime07_operations WHERE id=?", (child[0],)).fetchone()
            if not child_result or child_result[0] not in ("completed", "failed", "cancelled", "unavailable", "paused"):
                known = False
        cancelled = (
            c.execute("SELECT 1 FROM task_events WHERE task_id=? AND kind='cancel_intent'", (task_id,)).fetchone()
            is not None
        )
        # No invented precision: full reservation is charged if exact total is absent.
        c.execute(
            "UPDATE action_ledger SET state=?,actual_tokens=CASE WHEN ? THEN tokens ELSE NULL END,actual_ms=CASE WHEN ? THEN active_ms ELSE NULL END WHERE task_id=? AND action_key=? AND state!='charged'",
            ("charged" if known else "unknown", known, known, task_id, receipt["action_key"]),
        )
        budget = self.store._ledger_projection(c, task_id, decode(task["budget"]))
        if not known:
            c.execute(
                "INSERT INTO holds VALUES(?,?,?,0,NULL)",
                (new_id(), task_id, digest(dict(operation_id=op, reason=reason, result=result))),
            )
        self.store._change(
            c,
            task,
            "context_job_settled",
            dict(
                operation_id=op,
                physical_end="known" if known else "unknown",
                reason=reason,
                result_digest=digest(result),
            ),
            state="needs_review"
            if not known
            else "cancelled"
            if cancelled or state == "cancelled"
            else "succeeded"
            if state == "completed"
            else "failed",
            phase="complete" if known else "reconcile",
            reason=reason,
            budget=encode(budget),
        )
