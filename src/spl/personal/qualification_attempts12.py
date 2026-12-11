"""Durable attempts over immutable QualificationRequest12. Explicit commands only.

Production is unqualified. Controlled backend DI is test-only; it never grants
Solution readiness/approval. Task/grants/costs and Host leases are existing ones.
"""

from __future__ import annotations
from .shutdown86 import remaining as remaining_shutdown
from dataclasses import dataclass
import time
import math
import threading
import json
from jsonschema import Draft202012Validator
from referencing import Registry
from .validation import canonical, digest, new_id, integer, validate, utc_now, schema, timestamp
from .database import encode, decode
from .errors import PersonalError, ErrorCode
from .solutions12 import closed, CAPABILITIES
from .solution_qualification12 import literal
from .sandbox_adapter12 import checked_profile, BackendError, FAMILY

TERMINAL = {"completed", "failed", "cancelled", "blocked"}


@dataclass
class ControlledQualificationRuntime:
    """Internal constructor DI only, never selected by API/config/environment."""

    adapter: object
    installation_id: str
    owner_id: str
    evidence_kind: str = "CONTROLLED_TEST_ONLY"

    def __post_init__(self):
        if self.evidence_kind != "CONTROLLED_TEST_ONLY":
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        self.profile = checked_profile(self.adapter.profile)
        self.infrastructure = None

    def identity(self):
        if checked_profile(self.adapter.profile) != self.profile or self.adapter.family != FAMILY:
            raise BackendError("adapter_profile_changed")
        return dict(
            profile=self.profile,
            profile_digest=digest(self.profile),
            installation_id=self.installation_id,
            owner_id=self.owner_id,
            evidence_kind=self.evidence_kind,
            infrastructure=self.infrastructure,
        )

    def bind_infrastructure(self, host):
        from .sandbox_lease12 import infrastructure_bind

        self.infrastructure = infrastructure_bind(host, self)
        return self.infrastructure

    def infrastructure_end(self, host, **facts):
        from .sandbox_lease12 import infrastructure_end

        return infrastructure_end(host, self, **facts)


class QualificationAttempts:
    def __init__(self, service, *, test_runtime=None):
        self.service = service
        self.store = service.store
        self.q = service.solution_qualification
        self.runtime = test_runtime
        if test_runtime is not None and not isinstance(test_runtime, ControlledQualificationRuntime):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        self.lock = service.lock
        self._closing = threading.Event()
        self._watcher = None
        self._guards = {}
        self._stoplocks = {}

    def _watch(self):
        # This only enforces already-started owned deadlines; it never schedules GO.
        while not self._closing.wait(0.1):
            try:
                self.check_deadlines()
            except Exception:
                pass  # durable quarantine is retained; no inferred end

    def _watch_start(self):
        if self._watcher is None and self.runtime is not None:
            self._watcher = threading.Thread(target=self._watch, name="qualification12-deadlines", daemon=True)
            self._watcher.start()

    def close(self):
        self._closing.set()
        for stop, thread in self._guards.values():
            stop.set()
        for stop, thread in self._guards.values():
            thread.join(timeout=remaining_shutdown(10))
            if thread.is_alive():
                raise BackendError("deadline_guard_close_unknown", unknown=True)
        if self._watcher is not None:
            self._watcher.join(timeout=remaining_shutdown(10))
            if self._watcher.is_alive():
                raise BackendError("deadline_monitor_close_unknown", unknown=True)

    def _remaining(self, doc):
        h = self.get(doc["id"])["observation"]
        remaining = h["active_deadline_mono"] - time.monotonic()
        if remaining <= 0 or h.get("cancel_attempted"):
            raise BackendError("deadline_exceeded")
        return remaining

    def _deadline_expired(self, doc, h):
        # A guard created by this controller proves the monotonic origin even
        # after its thread stops. Wall-clock rollback must not grant more time.
        if doc["id"] in self._guards:
            deadline = h.get("active_deadline_mono")
            if type(deadline) not in (int, float) or not math.isfinite(deadline):
                raise BackendError("deadline_observation_invalid", unknown=True)
            return time.monotonic() >= deadline
        # Recovered/legacy and guest-owned controllers have no local guard.
        # Preserve their conservative fallback; never invent a new deadline.
        return int(time.time() * 1000) - h.get("started_epoch_ms", 0) > doc["limits"]["max_active_ms"]

    def _arm(self, doc, cid):
        # This timer does NOT acquire service.lock: a slow create/start cannot
        # postpone deadline enforcement until the launch call returns.
        remaining = self._remaining(doc)
        stop = threading.Event()
        ready = threading.Event()
        deadline = self.get(doc["id"])["observation"]["active_deadline_mono"]

        def watch():
            ready.set()
            if not stop.wait(max(0, deadline - time.monotonic())):
                self._deadline_stop(doc, cid)

        thread = threading.Thread(target=watch, name="qualification12-owned-deadline", daemon=True)
        self._event(
            doc["id"],
            "watchdog_armed",
            watchdog=dict(
                kind="owned_host_monotonic_v1",
                deadline_mono=self.get(doc["id"])["observation"]["active_deadline_mono"],
                binding=self.runtime.adapter.binding(doc),
            ),
        )
        self._guards[doc["id"]] = (stop, thread)
        thread.start()
        if not ready.wait(0.5):
            raise BackendError("deadline_watchdog_unavailable")
        self._remaining(doc)

    def _stop_owned(self, doc, cid):
        # Per-owned-object serialization, independent of the service launch lock.
        # A created readback while POST start is in flight is NOT an end proof.
        lock = self._stoplocks.setdefault(doc["id"], threading.Lock())
        with lock:
            h = self.get(doc["id"])["observation"]
            self._runtime_same(doc)
            view = self.runtime.adapter.inspect(doc, cid, policy=False)
            if view["status"] == "created" and h.get("start_sent") and not h.get("start_ack"):
                raise BackendError("start_outcome_unknown", unknown=True)
            if view["end"]:
                return view
            if h.get("stop_sent"):
                raise BackendError("stop_outcome_unknown", unknown=True)

            def sent():
                self._event(doc["id"], "stop_effect_intent", stop_sent=True)

            return self.runtime.adapter.cancel(doc, cid, before_stop=sent)

    def _deadline_stop(self, doc, cid):
        try:
            h = self.get(doc["id"])["observation"]
            if h["state"] in TERMINAL or h.get("cleanup_attempted") or h["end"]:
                return
            if not h.get("cancel_attempted"):
                self._event(doc["id"], "cancel_effect_intent", cancel_attempted=True, reason="deadline_stop_intent")
            self._failure(doc["id"], BackendError("deadline_exceeded", unknown=True), "deadline", state="unknown_end")
            view = self._stop_owned(doc, cid)
            if not view["end"]:
                raise BackendError("descendant_end_unknown", unknown=True)
            self._event(doc["id"], "cancel_end", end=view["end"], watchdog_receipt=view)
            # No Host release until the launch/control call has returned.
        except Exception as exc:
            self._failure(doc["id"], exc, "deadline_stop", state="unknown_end", cleanup=True)

    def check_deadlines(self, now_ms=None):
        if self.runtime is None:
            return
        with self.lock:
            with self.store.transaction() as c:
                docs = [
                    decode(r[0])
                    for r in c.execute(
                        "SELECT body FROM solution12_attempts WHERE owner_id=? AND project_id=?",
                        (self.store.owner_id, self.store.project_id),
                    )
                ]
            for doc in docs:
                from .restore15 import archived

                if archived(self.store.home, "attempt", doc["id"]):
                    continue
                h = self.get(doc["id"])["observation"]
                if h["state"] in TERMINAL or h["end"] or not h.get("container_id"):
                    continue
                expired = (
                    now_ms is not None and now_ms - h.get("started_epoch_ms", now_ms) >= doc["limits"]["max_active_ms"]
                )
                if doc["id"] not in self._guards or expired or h.get("cancel_attempted"):
                    self._deadline_stop(doc, h["container_id"])
                    h = self.get(doc["id"])["observation"]
                    if h["end"] and not h.get("start_sent") or h["end"] and h["end"]["state"].get("Status") == "exited":
                        self._cleanup(doc, h["container_id"], cancel=True)

    def _owned(self, c, entity):
        validate("personal_id", entity)
        r = c.execute(
            "SELECT body FROM solution12_attempts WHERE id=? AND owner_id=? AND project_id=?",
            (entity, self.store.owner_id, self.store.project_id),
        ).fetchone()
        if r is None:
            raise PersonalError(ErrorCode.MISSING_ENTITY)
        return decode(r[0])

    def _head(self, c, entity):
        return decode(
            c.execute(
                "SELECT body FROM solution12_attempt_events WHERE attempt_id=? ORDER BY revision DESC LIMIT 1",
                (entity,),
            ).fetchone()[0]
        )

    def _append(self, c, entity, kind, **changes):
        row = c.execute(
            "SELECT body FROM solution12_attempt_events WHERE attempt_id=? ORDER BY revision DESC LIMIT 1", (entity,)
        ).fetchone()
        h = (
            decode(row[0])
            if row
            else dict(
                revision=0,
                state="queued",
                reason="created",
                task_id=None,
                container_id=None,
                lease_key="sandbox12:" + entity,
                outcomes=[],
                first_error=None,
                cleanup_errors=[],
                end=None,
                removed=False,
            )
        )
        h.update(changes)
        h.update(revision=h["revision"] + 1, event=kind, recorded_at=utc_now())
        control = kind in {
            "finalize_intent",
            "cancel_intent",
            "cancel_effect_intent",
            "cancel_end",
            "cleanup_effect_intent",
            "cleanup_confirmed",
            "terminal",
            "cleanup_error",
            "failure",
            "cleanup_absence_confirmed",
            "never_started",
            "cancelled",
        }
        if h["revision"] > (128 if control else 96) or len(canonical(h)) > 69632:
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        size = c.execute(
            "SELECT coalesce(sum(length(body)),0) FROM solution12_attempt_events WHERE attempt_id=?", (entity,)
        ).fetchone()[0]
        if size + len(canonical(h)) > (4 if control else 3) * 1024 * 1024:
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        c.execute("INSERT INTO solution12_attempt_events VALUES(?,?,?)", (entity, h["revision"], encode(h)))
        return h

    def _event(self, entity, kind, **changes):
        with self.store.transaction() as c:
            return self._append(c, entity, kind, **changes)

    def get(self, entity):
        with self.store.transaction() as c:
            doc = self._owned(c, entity)
            head = self._head(c, entity)
            return dict(
                attempt=doc,
                observation=head,
                capabilities=dict(CAPABILITIES),
                scope="SOFTWARE_ONLY_CONTROLLED" if doc["runtime"] else "PRODUCTION_BLOCKED",
            )

    def list(self, request_id):
        with self.store.transaction() as c:
            self.q._owned(c, "solution12_requests", request_id)
            return [
                dict(attempt=decode(r["body"]), observation=self._head(c, r["id"]), capabilities=dict(CAPABILITIES))
                for r in c.execute(
                    "SELECT id,body FROM solution12_attempts WHERE request_id=? AND owner_id=? AND project_id=? ORDER BY rowid",
                    (request_id, self.store.owner_id, self.store.project_id),
                )
            ]

    def _refs(self, c, request_id, *, launch=False):
        request = self.q._owned(c, "solution12_requests", request_id)
        sol = self.q._solution(c, request["solution_ref"], writable=launch)
        suite = self.q._owned(c, "solution12_suites", request["suite_ref"]["id"], request["suite_ref"]["revision"])
        if suite["digest"] != request["suite_ref"]["digest"] or suite["solution_ref"] != request["solution_ref"]:
            raise PersonalError(ErrorCode.PIN_MISSING)
        if launch:
            for ref in sol["manifest"]["core_refs"]:
                if self.service.solutions._core(ref["version_id"])["pin"] != ref:
                    raise PersonalError(ErrorCode.PIN_MISSING)
        return request, sol, suite

    def _blockers(self, doc, request, sol, *, connection=None):
        if self.runtime is None:
            return [
                "owned_docker_environment_unprepared",
                "sandbox_isolation_unqualified",
                "dependency_preparation_unqualified",
                "full11_hr11_unaccepted",
            ]
        try:
            current = self.runtime.identity()
        except (BackendError, PersonalError):
            return ["runtime_generation_profile_or_evidence_changed"]
        p = current["profile"]
        if current != doc["runtime"]:
            return ["runtime_generation_profile_or_evidence_changed"]
        if (current["installation_id"], current["owner_id"]) != (self.store.installation_id, self.store.owner_id):
            return ["foreign_backend"]
        intent = request["backend_intent"]
        if (
            intent.get("kind") != "desired"
            or intent.get("family") != FAMILY
            or intent.get("profile_digest") != current["profile_digest"]
        ):
            return ["backend_not_exactly_selected"]
        if p["manifest_digest"] != sol["digest"] or p["dependency_digests"] != [
            d["digest"] for d in sol["manifest"]["dependencies"]
        ]:
            return ["prepared_manifest_or_dependencies_mismatch"]
        if len(sol["manifest"]["core_refs"]) != 1:
            return ["single_core_batch_required"]
        if any(
            self.service.solutions._core(ref["version_id"])["kind"] != "function"
            for ref in sol["manifest"]["core_refs"]
        ):
            return ["unsupported_core_kind_pipeline"]
        if not current.get("infrastructure"):
            return ["infrastructure_parent_missing"]
        if (
            sol["manifest"]["validator_refs"]
            or sol["manifest"]["model_constraints"]
            or sol["manifest"]["prompt_constraints"]
            or sol["manifest"]["artifact_refs"]
            or sol["manifest"]["evidence_refs"]
            or sol["manifest"]["effect_policy"] != "none"
        ):
            return ["unsupported_execution_dependency_or_effect"]
        return []

    def create(self, value):
        keys = {"operation_id", "id", "request_id"}
        if type(value) is dict and "task_key" in value:
            keys.add("task_key")
        b = self.q._front(value, keys)
        validate("personal_id", b["request_id"])
        command = dict(kind="create_attempt12", **b)
        if "task_key" in b:
            validate("personal_id", b["task_key"])
        with self.lock, self.store.transaction() as c:
            prior = self.service.solutions._prior(c, b["operation_id"], command)
            if prior is not None:
                return prior
            request, sol, suite = self._refs(c, b["request_id"])
            if (
                c.execute("SELECT count(*) FROM solution12_attempts WHERE request_id=?", (b["request_id"],)).fetchone()[
                    0
                ]
                >= 16
            ):
                raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
            runtime = self.runtime.identity() if self.runtime else None
            limits = {
                k: min(request["planned_resources"][k], sol["manifest"]["resource_policy"][k])
                for k in request["planned_resources"]
            }
            if runtime:
                limits["max_active_ms"] = min(limits["max_active_ms"], runtime["profile"]["limits"]["deadline_ms"])
            limits["max_tokens"] = 0
            doc = dict(
                schema_version=1,
                id=b["id"],
                request_id=b["request_id"],
                request_digest=request["digest"],
                solution_ref=request["solution_ref"],
                suite_ref=request["suite_ref"],
                core_refs=sol["manifest"]["core_refs"],
                dependencies=sol["manifest"]["dependencies"],
                runtime=runtime,
                profile_digest=runtime["profile_digest"] if runtime else None,
                limits=limits,
                execution_protocol=2,
                nonce=new_id(),
                deadline_operation_id=new_id(),
                task_key=b.get("task_key") or new_id(),
                draft_id=new_id(),
                batch_action=new_id(),
                installation_id=self.store.installation_id,
                project_id=self.store.project_id,
                owner_id=self.store.owner_id,
                provenance="explicit_owner_command",
            )
            validator = Draft202012Validator(
                {**sol["manifest"]["input_schema"], "$defs": schema()["$defs"]}, registry=Registry()
            )
            doc["valid_cases"] = [
                dict(id=case["id"], input=case["input"]) for case in suite["cases"] if validator.is_valid(case["input"])
            ]
            doc = self._decorate(doc, request, sol, suite, connection=c)
            if "task_key" in b and doc["task_key"] != b["task_key"]:
                raise PersonalError(ErrorCode.IDENTITY_MISMATCH)
            # One immutable producer per operation key. An explicit key is a
            # correlation, never authority: reserve/admit still check its scope.
            if c.execute(
                "SELECT 1 FROM solution12_attempts WHERE json_extract(body,'$.task_key')=?", (doc["task_key"],)
            ).fetchone():
                raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
            doc["digest"] = digest(doc)
            blockers = self._blockers(doc, request, sol, connection=c)
            if c.execute("SELECT 1 FROM solution12_attempts WHERE id=?", (doc["id"],)).fetchone():
                raise PersonalError(ErrorCode.REVISION_CONFLICT)
            c.execute(
                "INSERT INTO solution12_attempts VALUES(?,?,?,?,?)",
                (doc["id"], b["request_id"], self.store.owner_id, self.store.project_id, encode(doc)),
            )
            h = self._append(
                c,
                doc["id"],
                "created",
                state="blocked" if blockers else "queued",
                reason=blockers[0] if blockers else "explicit_start_required",
                blockers=blockers,
            )
            return self.q._ack(
                c, command, dict(attempt_id=doc["id"], revision=h["revision"], state=h["state"], blockers=blockers)
            )

    def _decorate(self, doc, request, sol, suite, *, connection=None):
        return doc

    def _command(self, entity, value, action):
        closed(value, {"operation_id", "expected_revision"})
        b = self.q._front(dict(id=entity, **value), {"id", "operation_id", "expected_revision"})
        integer(b["expected_revision"], minimum=1)
        command = dict(kind="attempt12_" + action, **b)
        with self.store.transaction() as c:
            prior = self.service.solutions._prior(c, b["operation_id"], command)
            if prior is not None:
                return prior, None, None
            from .restore15 import require_new

            require_new(self.store.home, "attempt", entity)
            doc = self._owned(c, entity)
            h = self._head(c, entity)
            if h["revision"] != b["expected_revision"]:
                raise PersonalError(ErrorCode.REVISION_CONFLICT, current_revision=h["revision"])
            if action == "advance" and h["state"] != "queued":
                raise PersonalError(ErrorCode.REVISION_CONFLICT, current_revision=h["revision"])
            if action == "advance":
                request, sol, _ = self._refs(c, doc["request_id"], launch=True)
                blockers = self._blockers(doc, request, sol, connection=c)
                if blockers:
                    h = self._append(c, entity, "start_refused", state="blocked", reason=blockers[0], blockers=blockers)
                    return (
                        self.q._ack(
                            c,
                            command,
                            dict(attempt_id=entity, revision=h["revision"], accepted=False, reason=blockers[0]),
                        ),
                        None,
                        None,
                    )
            if action in {"cancel", "finalize", "reconcile"} and h["state"] in TERMINAL:
                caller = self._admission_caller(c, doc, h)
                pending = c.execute(
                    "SELECT 1 FROM pending_intents WHERE caller=? AND operation='admit' AND key=?",
                    (caller, doc["task_key"]),
                ).fetchone()
                tid = h["task_id"] or (doc["execution85"]["task_id"] if doc.get("execution85") else None)
                reserved = (
                    c.execute("SELECT 1 FROM action_ledger WHERE task_id=? AND state!='charged'", (tid,)).fetchone()
                    if tid
                    else None
                )
                if pending or reserved:
                    raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
                return (
                    self.q._ack(
                        c,
                        command,
                        dict(attempt_id=entity, revision=h["revision"], accepted=True, terminal_readback=True),
                    ),
                    None,
                    None,
                )
            if action == "cancel" and (h.get("cancel_attempted") or h["state"] in {"cancel_intent", "unknown_cancel"}):
                raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
            if action == "finalize" and (not h["end"] or h.get("cleanup_attempted") and not h["removed"]):
                raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
            # Reconcile is read-only at the backend; no runtime-start retry path.
            if action != "reconcile":
                h = self._append(
                    c,
                    entity,
                    action + "_intent",
                    state="preparing" if action == "advance" else "cancel_intent" if action == "cancel" else h["state"],
                    reason=action + "_intent_saved",
                )
            ack = dict(
                attempt_id=entity, revision=h["revision"], accepted=True, intent=action, operation_id=b["operation_id"]
            )
            self.q._ack(c, command, ack)
            return ack, doc, h

    def _failure(self, entity, exc, stage, *, state="failed", cleanup=False):
        with self.store.transaction() as c:
            h = self._head(c, entity)
            if h["state"] in TERMINAL:
                return h
            error = dict(
                stage=stage,
                code=str(getattr(exc, "code", type(exc).__name__)),
                unknown=bool(getattr(exc, "unknown", False)),
            )
            if getattr(exc, "diagnostics", None):
                error["diagnostics"] = list(exc.diagnostics)
            first = h["first_error"]
            errors = list(h["cleanup_errors"])
            for code in getattr(exc, "cleanup_errors", ()):
                secondary = dict(stage=stage + "_transport_cleanup", code=code, unknown=True)
                if secondary not in errors:
                    errors.append(secondary)
            if cleanup and error not in errors:
                errors.append(error)
            elif first is None:
                first = error
            if first == h["first_error"] and errors == h["cleanup_errors"] and state == h["state"]:
                return h
            return self._append(
                c,
                entity,
                "cleanup_error" if cleanup else "failure",
                state=state,
                reason=(first or error)["code"],
                first_error=first,
                cleanup_errors=errors,
            )

    def _pass_verdict(self):
        return "PASS_CONTROLLED"

    def _task_limits(self, doc):
        return dict(
            max_tokens=1,
            max_actions=doc["limits"]["max_actions"],
            max_active_ms=doc["limits"]["max_active_ms"],
            wall_seconds=60,
        )

    def _fund(self, doc, tid):
        self.store.reserve_action(tid, doc["batch_action"], tokens=0, active_ms=doc["limits"]["max_active_ms"])

    def _task(self, doc, sol):
        """Ordinary Task/grant and existing ledger; no task08 work/router/Run."""
        s = self.store
        text = "QualificationRequest12 " + doc["request_digest"]
        criteria = ["Owner-fixed suite " + doc["suite_ref"]["digest"]]
        policy = self.service.context.policies.active(role="assistant")
        plan = self.service.context.assemble(text, criteria, policy, {}, None, deterministic_route=True)
        ctx = dict(
            revision=1,
            route="deterministic_core",
            object_version_ids=[v["version_id"] for v in doc["core_refs"]],
            solution_ref=None,
            model_pin=None,
            tool_digests=[],
            validator_digests=[],
            resource_profile=self.service.host.execution_profile(),
            policy_ref=dict(id=policy["id"], revision=policy["revision"]),
            context_plan_digest=plan["digest"],
        )
        snap = dict(
            draft_id=doc["draft_id"],
            draft_revision=1,
            payload=dict(kind="freeform", text=text, input_refs=[]),
            context=ctx,
            budget_limits=self._task_limits(doc),
            scope=dict(
                input_refs=[], tool_digests=[], effects="read_selected_write_task", output_policy="new_task_owned"
            ),
            authorization_template_ref=None,
        )
        snap["summary_digest"] = digest(snap)
        s.save_draft(
            dict(
                id=doc["draft_id"],
                installation_id=s.installation_id,
                owner_id=s.owner_id,
                project_id=s.project_id,
                revision=1,
                payload=snap["payload"],
                lineage=None,
                launch_summary_digest=snap["summary_digest"],
            ),
            expected_revision=0,
        )
        self._event(doc["id"], "task_plan", task_snapshot=snap)
        s.record_intent(s.owner_id, "admit", doc["task_key"], digest(snap), draft_id=doc["draft_id"], draft_revision=1)
        s.register_operation(s.owner_id, "admit", doc["task_key"], snap)
        self.store._hit("attempt12_after_registration")

        def bind(c, tid):
            self._append(
                c,
                doc["id"],
                "task_bound",
                task_id=tid,
                task_snapshot=snap,
                grant_ids=[r[0] for r in c.execute("SELECT id FROM grants WHERE task_id=?", (tid,))],
            )

        from spl.daemon.solution_scope85 import reserve_task

        reserve_task(self.service.host, s, doc["task_key"], snap)
        s.admit(s.owner_id, "admit", doc["task_key"], digest(snap), criteria=criteria, _before_commit=bind)
        with s.transaction() as c:
            t = self._head(c, doc["id"])["task_id"]
        self._admission_settle(doc)
        self.store._hit("attempt12_after_admission_settlement")
        self._fund(doc, t)
        task = s.task(t)
        s.transition(
            t,
            expected_revision=task["revision"],
            state="running",
            reason="qualification12_owned_batch",
            proof=dict(kind="start_guards", digest=doc["digest"]),
        )
        return t

    def _revalidate(self, doc, task_id):
        with self.store.transaction() as c:
            request, sol, suite = self._refs(c, doc["request_id"], launch=True)
            blockers = self._blockers(doc, request, sol, connection=c)
            if blockers:
                raise BackendError(blockers[0])
            row = self.store._task_row(c, task_id)
            self.store._start_guards(c, row)
            if row["state"] != "running":
                raise PersonalError(ErrorCode.REVOKED)

    def advance(self, entity, value):
        with self.lock:
            ack, doc, h = self._command(entity, value, "advance")
            if doc is None:
                return ack
            try:
                self.store._hit("attempt12_after_intent")
                self._event(
                    entity,
                    "preparation_clock",
                    started_epoch_ms=int(time.time() * 1000),
                    active_deadline_mono=time.monotonic() + doc["limits"]["max_active_ms"] / 1000,
                )
                with self.store.transaction() as c:
                    request, sol, suite = self._refs(c, doc["request_id"], launch=True)
                valid = []
                outcomes = []
                validator = Draft202012Validator(
                    {**sol["manifest"]["input_schema"], "$defs": schema()["$defs"]}, registry=Registry()
                )
                for case in suite["cases"]:
                    if validator.is_valid(case["input"]):
                        valid.append(case)
                    else:
                        outcomes.append(
                            dict(id=case["id"], status="PASS_INPUT_VALIDATION_REJECTION", payload_executed=False)
                        )
                self._event(entity, "input_validation", outcomes=outcomes)
                if not valid:
                    self._event(
                        entity,
                        "completed",
                        state="completed",
                        reason="owner_fixed_input_rejections_only",
                        verdict="PASS_CONTROLLED_INPUT_VALIDATION",
                        outcomes=outcomes,
                    )
                    return ack
                if doc["limits"]["max_actions"] < 2 or doc["limits"]["max_active_ms"] < 1:
                    raise PersonalError(ErrorCode.BUDGET_EXHAUSTED)
                from .sandbox_lease12 import infrastructure_require

                infrastructure_require(self.service.host, doc)
                self.runtime.adapter.preflight(doc)
                self._remaining(doc)
                task = self._task(doc, sol)
                self.store._hit("attempt12_after_task_bound")
                from .sandbox_lease12 import reserve

                lease = reserve(self.service.host, doc, task)
                self._event(entity, "lease_bound", lease=lease)
                if lease["state"] != "reserved":
                    raise BackendError("admission_" + lease["reason"])

                def notify(kind, receipt):
                    changes = dict(container_id=receipt["container_id"], backend_receipt=receipt)
                    if kind == "started":
                        changes.update(state="active", start_ack=True)
                    self._event(entity, "backend_" + kind, **changes)
                    self.store._hit("attempt12_after_" + kind)
                    if kind == "created":
                        self._revalidate(doc, task)

                self._before_create(doc)
                with self.service.host.start_fence(lease["key"], before_start=lambda: self._revalidate(doc, task)):
                    self._event(entity, "launch_intent", state="launch_intent")
                    cid = self.runtime.adapter.create(doc, valid, notify)
                    view = self.runtime.adapter.inspect(doc, cid, require_stopped=True)
                from .sandbox_lease12 import created_stopped

                created_stopped(self.service.host, doc, view)
                self._arm(doc, cid)

                def before_GO():
                    self._revalidate(doc, task)
                    self._remaining(doc)

                with self.service.host.start_fence(lease["key"], before_start=before_GO):
                    self._event(entity, "start_effect_intent", start_sent=True)
                    self._remaining(doc)
                    self.runtime.adapter.start(doc, cid, notify)
                current = self.get(entity)["observation"]
                if current.get("cancel_attempted") or time.monotonic() >= current["active_deadline_mono"]:
                    self._deadline_stop(doc, cid)
                    if self.get(entity)["observation"]["end"]:
                        self._cleanup(doc, cid, cancel=True)
                self._watch_start()
            except Exception as exc:
                h = self.get(entity)["observation"]
                lease = self.service.host.linked(entity)
                unknown = bool(lease and not lease["no_start_proven"])
                self._failure(entity, exc, "launch", state="unknown_launch" if unknown else "settling")
                if h["container_id"] and not h.get("start_sent"):
                    # A no-payload lease still owns the created container/storage.
                    unknown = True
                    try:
                        if h["container_id"]:
                            view = self.runtime.adapter.inspect(doc, h["container_id"], policy=False)
                            if view["end"] and view["status"] == "created":
                                self._event(entity, "no_start_container_end", end=view["end"])
                                self._cleanup(doc, h["container_id"])
                                unknown = self.get(entity)["observation"]["state"] not in TERMINAL
                    except Exception as cleanup:
                        self._failure(entity, cleanup, "created_cleanup", state="unknown_end", cleanup=True)
                if unknown:
                    self._watch_start()
                if not unknown and self.get(entity)["observation"]["state"] not in TERMINAL:
                    try:
                        self._unvalidated(doc, no_start=True)
                        self._settle(doc, 0, "failed", never_started=True)
                        self._event(entity, "terminal", state="failed", reason="proven_no_start_settled")
                    except Exception as cleanup:
                        self._failure(entity, cleanup, "no_start_cleanup", state="unknown_end", cleanup=True)
            return ack

    def _before_create(self, doc):
        pass

    def _admission_caller(self, c, doc, h):
        ex = doc.get("execution85")
        if ex is None:
            return self.store.owner_id
        row = self.service.solution_execution._execution_identity(c, ex)
        if (
            ex["attempt_id"] != doc["id"]
            or ex["request_id"] != doc["request_id"]
            or h.get("task_id") not in (None, ex["task_id"])
            or row["key"] != doc["task_key"]
            or h.get("task_snapshot", doc.get("ordinary_snapshot85")) != decode(row["snapshot"])
        ):
            raise PersonalError(ErrorCode.IDENTITY_MISMATCH)
        return row["caller"]

    def _admission_settle(self, doc):
        from .restore15 import require_new

        require_new(self.store.home, "attempt", doc["id"])
        h = self.get(doc["id"])["observation"]
        snap = h.get("task_snapshot", doc.get("ordinary_snapshot85"))
        if snap is None:
            return
        hashed = digest(snap)
        s = self.store
        with s.transaction() as c:
            caller = self._admission_caller(c, doc, h)
        outcome = s.lookup_operation(caller, "admit", doc["task_key"], hashed)
        if outcome["status"] in {"pending", "unknown", "not_registered"}:
            with s.transaction() as c:
                own = c.execute(
                    "SELECT 1 FROM correlations WHERE caller=? AND operation=? AND key=? AND digest=?",
                    (caller, "admit", doc["task_key"], hashed),
                ).fetchone()
            if not own:
                return
            outcome = s.close_operation(caller, "admit", doc["task_key"], hashed)
        if outcome["status"] == "accepted":
            expected = doc["execution85"]["task_id"] if doc.get("execution85") else h["task_id"]
            if not outcome.get("receipt") or outcome["task_id"] != expected:
                raise PersonalError(ErrorCode.IDENTITY_MISMATCH)
            s.settle_action(outcome["task_id"], doc["task_key"], tokens=0, active_ms=0)
            self.store._hit("attempt12_after_admission_action_settled")
        if outcome["status"] == "pending":
            raise PersonalError(ErrorCode.RECEIPT_PENDING)
        s.settle_intent(
            caller, "admit", doc["task_key"], hashed, commit_id=outcome["commit_id"], revision=outcome["revision"]
        )
        self.store._hit("attempt12_after_admission_intent_settled")

    def _settle(self, doc, active_ms, terminal, *, never_started=False):
        from .restore15 import require_new

        require_new(self.store.home, "attempt", doc["id"])
        self._admission_settle(doc)
        h = self.get(doc["id"])["observation"]
        tid = h["task_id"] or (doc["execution85"]["task_id"] if doc.get("execution85") else None)
        if tid is None:
            return
        lease = self.service.host.linked(doc["id"])
        if lease and never_started:
            if not self.service.host.release(lease["key"]):
                raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        with self.store.transaction() as c:
            exists = c.execute(
                "SELECT 1 FROM action_ledger WHERE task_id=? AND action_key=?", (tid, doc["batch_action"])
            ).fetchone()
        if exists:
            self.store.settle_action(tid, doc["batch_action"], tokens=0, active_ms=active_ms)
        task = self.store.task(tid)
        if terminal == "cancelled" and task["state"] not in {
            "succeeded",
            "failed",
            "cancelled",
            "expired",
            "cancel_requested",
        }:
            task = self.store.request_cancel(tid, expected_revision=task["revision"])
        if task["state"] == "cancel_requested" and terminal == "failed":
            terminal = "cancelled"
        if task["state"] not in {"succeeded", "failed", "cancelled", "expired"}:
            proof = dict(kind="validated_result" if terminal == "succeeded" else "proven_ended", digest=doc["digest"])
            self.store.transition(
                tid,
                expected_revision=task["revision"],
                state=terminal,
                reason="qualification12_" + terminal,
                proof=proof,
            )

    def _runtime_same(self, doc):
        if self.runtime is None or self.runtime.identity() != doc["runtime"]:
            raise BackendError("runtime_generation_profile_or_evidence_changed", unknown=True)

    def _record(self, doc, record, seen):
        closed(record, {"protocol", "binding", "seq", "event", "case_id", "status", "value"})
        if (
            type(record["protocol"]) is not int
            or record["protocol"] != 2
            or record["binding"] != self.runtime.adapter.binding(doc)
        ):
            raise BackendError("result_binding_mismatch")
        integer(record["seq"], minimum=1, maximum=33)
        if record["seq"] in seen:
            raise BackendError("duplicate_case_receipt")
        if record["seq"] != len(seen) + 1:
            raise BackendError("result_sequence_gap")
        seen.add(record["seq"])
        literal(record["value"])
        h = self.get(doc["id"])["observation"]
        receipts = list(h.get("case_receipts", []))
        old = next((r for r in receipts if r["seq"] == record["seq"]), None)
        if old:
            if old["digest"] != digest(record):
                raise BackendError("changed_case_receipt")
            return
        if record["seq"] != len(receipts) + 1:
            raise BackendError("changed_case_prefix")
        with self.store.transaction() as c:
            _, sol, suite = self._refs(c, doc["request_id"])
        expected = [c for c in suite["cases"] if c["expected"]["kind"] == "success"]
        out = list(h["outcomes"])
        if record["event"] == "batch_end":
            if (
                record["case_id"] is not None
                or record["status"] != "complete"
                or record["value"] is not None
                or record["seq"] != 2 * len(expected) + 1
            ):
                raise BackendError("batch_end_invalid")
            self._event(
                doc["id"],
                "batch_end",
                batch_complete=True,
                case_receipts=receipts
                + [dict(seq=record["seq"], digest=digest(record), event=record["event"], case_id=record["case_id"])],
            )
            return
        i = (record["seq"] - 1) // 2
        if i >= len(expected) or record["case_id"] != expected[i]["id"]:
            raise BackendError("result_case_identity")
        started = record["seq"] % 2 == 1
        if started:
            if record["event"] != "case_started" or record["status"] != "started" or record["value"] is not None:
                raise BackendError("case_started_invalid")
            entry = dict(
                id=record["case_id"],
                status="DISPATCH_OBSERVED_RESULT_UNKNOWN",
                dispatch_observed=True,
                payload_executed=None,
            )
        else:
            if record["event"] != "case_result" or record["status"] not in {"ok", "runtime_refused"}:
                raise BackendError("result_case_status")
            good = record["status"] == "ok" and self._valid_result(doc, sol, expected[i], record["value"])
            entry = dict(
                id=record["case_id"],
                status="PASS" if good else "RUNTIME_REFUSED" if record["status"] == "runtime_refused" else "MISMATCH",
                dispatch_observed=True,
                payload_executed=True if record["status"] == "ok" else None,
                value=record["value"],
            )
        out = [o for o in out if o["id"] != record["case_id"]] + [entry]
        self._event(
            doc["id"],
            "case_receipt",
            outcomes=out,
            case_receipts=receipts
            + [dict(seq=record["seq"], digest=digest(record), event=record["event"], case_id=record["case_id"])],
        )
        self.store._hit("attempt12_after_case_receipt")

    def _valid_result(self, doc, sol, case, value):
        return Draft202012Validator(
            {**sol["manifest"]["output_schema"], "$defs": schema()["$defs"]}, registry=Registry()
        ).is_valid(value) and canonical(value) == canonical(case["expected"]["output"])

    def _effective_suite(self, doc):
        with self.store.transaction() as c:
            return self._refs(c, doc["request_id"])[2]

    def _unvalidated(self, doc, *, no_start=False):
        suite = self._effective_suite(doc)
        h = self.get(doc["id"])["observation"]
        out = list(h["outcomes"])
        for case in suite["cases"]:
            if not any(r["id"] == case["id"] for r in out):
                out.append(
                    dict(
                        id=case["id"],
                        status="NOT_RUN" if no_start else "RESULT_NOT_OBSERVED",
                        payload_executed=False if no_start else None,
                    )
                )
        self._event(doc["id"], "unvalidated_cases", outcomes=out, verdict="FAIL")

    def reconcile(self, entity, value):
        with self.lock:
            ack, doc, h = self._command(entity, value, "reconcile")
            if doc is None:
                return ack
            if h["state"] in TERMINAL:
                return ack
            try:
                self._runtime_same(doc)
                if h["removed"] and h.get("cleanup_receipt"):
                    self._cleanup(doc, h["container_id"], cancel=h.get("cancel_attempted", False))
                    return ack
                if h["state"] == "ended":
                    return ack
                if h["end"] and h.get("cancel_attempted"):
                    self._cleanup(doc, h["container_id"], cancel=True)
                    return ack
                lease = self.service.host.linked(entity)
                if (lease is None or lease["no_start_proven"]) and not h["container_id"]:
                    self._settle(doc, 0, "failed", never_started=True)
                    self._event(entity, "never_started", state="failed", reason="no_external_start_proven")
                    return ack
                try:
                    view = self.runtime.adapter.inspect(doc, h["container_id"], policy=False)
                except BackendError as exc:
                    if (
                        exc.code != "backend_http_404"
                        or not h["end"]
                        or not h.get("cleanup_attempted")
                        or not h["container_id"]
                    ):
                        raise
                    self._event(entity, "cleanup_absence_confirmed", removed=True)
                    from .sandbox_lease12 import complete

                    complete(self.service.host, doc, dict(removed=True, container_id=h["container_id"], end=h["end"]))
                    self._settle(doc, doc["limits"]["max_active_ms"], "failed")
                    self._event(
                        entity, "terminal", state="failed", reason="cleanup_ACK_unknown_then_readonly_confirmed"
                    )
                    return ack
                try:
                    self.runtime.adapter.inspect(doc, view["container_id"], policy=True)
                except Exception as exc:
                    self._failure(entity, exc, "effective_policy", state=h["state"])
                if h.get("cleanup_attempted") and not h["removed"]:
                    self._failure(
                        entity,
                        BackendError("cleanup_outcome_unknown", unknown=True),
                        "cleanup_readback",
                        state="unknown_end",
                        cleanup=True,
                    )
                    return ack
                if view["status"] == "created" and h.get("start_sent") and not h.get("start_ack"):
                    raise BackendError("start_outcome_unknown", unknown=True)
                if not view["end"]:
                    if self._deadline_expired(doc, h):
                        self._failure(
                            entity, BackendError("deadline_exceeded", unknown=True), "deadline", state="unknown_end"
                        )
                    return ack
                self._event(entity, "physical_end", end=view["end"], container_id=view["container_id"])
                if not h.get("start_sent") and view["status"] == "created":
                    self._unvalidated(doc, no_start=True)
                    self._event(entity, "awaiting_cleanup", state="ended", reason="created_without_payload_start")
                    return ack
                try:
                    if self._deadline_expired(doc, h):
                        raise BackendError("deadline_exceeded")
                    seen = set()
                    self.runtime.adapter.results(view["container_id"], lambda record: self._record(doc, record, seen))
                    self._unvalidated(doc)
                    observation = self.get(entity)["observation"]
                    out = observation["outcomes"]
                    verdict = (
                        self._pass_verdict()
                        if not observation["first_error"]
                        and observation.get("batch_complete")
                        and len(out) == len(self._effective_suite(doc)["cases"])
                        and all(r["status"] in {"PASS", "PASS_INPUT_VALIDATION_REJECTION"} for r in out)
                        and view["exit_code"] == 0
                        else "FAIL"
                    )
                    self._event(entity, "validated", outcomes=out, verdict=verdict)
                except Exception as exc:
                    self._unvalidated(doc)
                    self._failure(entity, exc, "result_validation", state="ended")
                self._event(entity, "awaiting_cleanup", state="ended", reason="positive_end_requires_explicit_cleanup")
            except Exception as exc:
                self._failure(entity, exc, "reconciliation", state="unknown_end")
            return ack

    def _cleanup(self, doc, cid, *, cancel=False):
        entity = doc["id"]
        try:
            h = self.get(entity)["observation"]
            receipt = h.get("cleanup_receipt")
            if not (h["removed"] and receipt):
                self._event(entity, "cleanup_effect_intent", cleanup_attempted=True)
                receipt = self.runtime.adapter.cleanup(doc, cid)
                self._event(entity, "cleanup_confirmed", removed=True, cleanup_receipt=receipt)
                self.store._hit("attempt12_after_cleanup_receipt")
            from .sandbox_lease12 import complete

            complete(self.service.host, doc, receipt)
            h = self.get(entity)["observation"]
            passed = (
                not cancel
                and not h["first_error"]
                and not h["cleanup_errors"]
                and h.get("verdict") == self._pass_verdict()
            )
            state = "cancelled" if cancel else "completed" if passed else "failed"
            self._settle(
                doc,
                doc["limits"]["max_active_ms"] if h.get("start_sent") else 0,
                "cancelled" if cancel else "succeeded" if passed else "failed",
            )
            # Settlement can observe an original cancellation committed while
            # cleanup was in flight. Publish the canonical Task terminal, not
            # the pre-settlement guess, without changing any effect permission.
            tid = self.get(entity)["observation"].get("task_id")
            if tid:
                if self.store.task(tid)["state"] == "cancelled":
                    state = "cancelled"
            self._event(entity, "terminal", state=state, reason="proven_end_" + state, verdict=h.get("verdict", "FAIL"))
        except Exception as exc:
            self._failure(entity, exc, "cleanup", state="unknown_end", cleanup=True)

    def finalize(self, entity, value):
        with self.lock:
            ack, doc, h = self._command(entity, value, "finalize")
            if doc is None:
                return ack
            try:
                self._runtime_same(doc)
                self._cleanup(doc, h["container_id"])
            except Exception as exc:
                self._failure(entity, exc, "cleanup_preconditions", state="unknown_end", cleanup=True)
            return ack

    def cancel(self, entity, value):
        with self.lock:
            ack, doc, h = self._command(entity, value, "cancel")
            if doc is None:
                return ack
            try:
                lease = self.service.host.linked(entity)
                if (not lease or lease["no_start_proven"]) and not h["container_id"]:
                    self._settle(doc, 0, "cancelled", never_started=True)
                    self._event(entity, "cancelled", state="cancelled", reason="never_started_cancelled")
                    return ack
                self._runtime_same(doc)
                view = self.runtime.adapter.inspect(doc, h["container_id"], policy=False)
                self._event(entity, "cancel_effect_intent", container_id=view["container_id"], cancel_attempted=True)
                view = self._stop_owned(doc, view["container_id"])
                if not view["end"]:
                    raise BackendError("descendant_end_unknown", unknown=True)
                self._event(entity, "cancel_end", end=view["end"])
                self._cleanup(doc, view["container_id"], cancel=True)
            except Exception as exc:
                self._failure(entity, exc, "cancel", state="unknown_cancel")
            return ack
