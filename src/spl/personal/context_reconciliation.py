"""Trusted exact context resource reconciliation.

Only command/operation/checkpoint IDs are transport inputs. Host end evidence is
read through trusted Host methods; a user supplied JSON proof/bool is never used.
Supports C15 standalone context_budget and repair54 context_task_helper receipts;
the latter must match the immutable accepted Task plan and manifest exactly.
"""

from __future__ import annotations
from typing import Any
from spl.personal.database import decode, encode
from spl.personal.errors import ErrorCode, PersonalError
from spl.personal.validation import digest, validate


class ContextReconciliation:
    def __init__(self, context: Any):
        self.context, self.store, self.host = context, context.store, context.host

    def _job(self, c: Any, operation_id: str) -> dict:
        row = c.execute("SELECT * FROM context09_jobs WHERE id=?", (operation_id,)).fetchone()
        if row is None:
            raise PersonalError(ErrorCode.MISSING_ENTITY)
        job = dict(row)
        job["body"] = decode(job["body"])
        job["result"] = decode(job["result"]) if job["result"] else None
        return job

    def _binding(self, c: Any, operation_id: str) -> dict:
        job = self._job(c, operation_id)
        body = job["body"]
        manifest = body["manifest"]
        task_id = body.get("task_id")
        if not task_id or job["state"] != "unknown":
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        validate("personal_id", task_id)
        expected_scope = "context09:" + self.store.installation_id
        if (manifest["project_id"], manifest["owner_id"]) != (self.store.project_id, self.store.owner_id):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        file_job = (
            job["lease"] is None
            and job["process"] is None
            and body.get("process") == "never_started"
            and body.get("file_io") is not None
        )
        if not file_job and job["lease"] != expected_scope + ":" + operation_id:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        receipt = c.execute(
            "SELECT kind,result FROM context09_commands WHERE id=? AND kind IN('context_budget','context_task_helper')",
            (operation_id,),
        ).fetchone()
        if receipt is None:
            # No inference of a parent action from a Task ID or mutable UI state.
            raise PersonalError(ErrorCode.PIN_MISSING)
        accounting_kind = receipt[0]
        budget = decode(receipt[1])
        if budget.get("task_id") != task_id or not budget.get("action_key"):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        task = self.store._task_row(c, task_id)
        if accounting_kind == "context_task_helper":
            request = budget.get("request", {})
            current = c.execute("SELECT body FROM contexts WHERE digest=?", (task["context_digest"],)).fetchone()
            if (
                budget["action_key"] != operation_id
                or request.get("kind") != "task_context"
                or request.get("manifest_digest") != manifest["generation"]
                or current is None
                or decode(current[0]).get("context_plan_digest") != request.get("accepted_plan_digest")
            ):
                raise PersonalError(ErrorCode.PIN_MISSING)
        result = job["result"] or {}
        io_known = (
            result.get("io_end") == "parent_handles_closed"
            and not result.get("diagnostic", {}).get("physical_io_end_unknown", False)
            and not result.get("server_diagnostic", {}).get("physical_io_end_unknown", False)
        )
        binding = dict(
            schema_version=1,
            kind="context09_file" if file_job else "context09",
            home=str(self.store.home),
            installation_id=self.store.installation_id,
            project_id=self.store.project_id,
            owner_id=self.store.owner_id,
            operation_id=operation_id,
            task_id=task_id,
            lease=job["lease"],
            scope=expected_scope,
            job_digest=job["digest"],
            process=job["process"],
            action_key=budget["action_key"],
            accounting_kind=accounting_kind,
            historical_reason=job["reason"],
            historical_result_digest=digest(job["result"]),
            stored_io_end="parent_handles_closed" if io_known else "unknown",
        )
        if file_job:
            binding["file_io"] = body["file_io"]
        return binding

    def _lookup(self, c: Any, command_id: str, kind: str, body: dict) -> dict | None:
        return self.context.policies._command(c, command_id, kind, body)

    def checkpoint(self, operation_id: str, *, command_id: str) -> dict:
        from .restore15 import require_new

        require_new(self.store.home, "context", operation_id)
        validate("personal_id", operation_id)
        validate("personal_id", command_id)
        request = dict(operation_id=operation_id)
        with self.store.transaction() as c:
            old = self._lookup(c, command_id, "context_checkpoint", request)
            if old:
                return old  # before session sampling or touching Host
            binding = self._binding(c, operation_id)
        # No Personal writer is held when acquiring the common Host gate.
        if binding["kind"] != "context09":
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        receipt = self.host.checkpoint_context(binding["lease"], binding)
        with self.store.transaction() as c:
            old = self._lookup(c, command_id, "context_checkpoint", request)
            if old:
                return old
            if self._binding(c, operation_id) != binding:
                raise PersonalError(ErrorCode.REVISION_CONFLICT)
            return self.context.policies._receipt(c, command_id, "context_checkpoint", request, receipt)

    def reconcile(self, operation_id: str, *, command_id: str, checkpoint_id: str | None = None) -> dict:
        from .restore15 import require_new

        require_new(self.store.home, "context", operation_id)
        validate("personal_id", operation_id)
        validate("personal_id", command_id)
        request = dict(operation_id=operation_id, checkpoint_id=checkpoint_id)
        with self.store.transaction() as c:
            old = self._lookup(c, command_id, "context_reconcile", request)
            if old:
                return old  # retry is receipt lookup, never another effect
            binding = self._binding(c, operation_id)
        if checkpoint_id is not None and binding["kind"] != "context09":
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        if checkpoint_id is not None:
            # Recover commits a Host receipt first. A crash before Personal commit
            # repeats only that receipt; no Popen/GO path exists here.
            self.host.recover_context_session(binding["lease"], checkpoint_id, binding)
        if binding["kind"] == "context09_file":
            if checkpoint_id is not None:
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            fence = self.host.context_file_end_fence(binding["file_io"]["row"]["key"], binding)
        else:
            fence = self.host.context_end_fence(binding["lease"], binding)
        with fence as end:
            with self.store.transaction() as c:
                old = self._lookup(c, command_id, "context_reconcile", request)
                if old:
                    return old
                if self._binding(c, operation_id) != binding:
                    raise PersonalError(ErrorCode.REVISION_CONFLICT)
                self._settle(c, binding, end)
                result = dict(
                    schema_version=1,
                    operation_id=operation_id,
                    task_id=binding["task_id"],
                    resource_end_proven=True,
                    task_success=False,
                    replay_permitted=False,
                    host_proof=end,
                    disposition="failed_or_cancelled_after_resource_reconciliation",
                )
                self.context.policies._receipt(c, command_id, "context_reconcile", request, result)
        retrieval = getattr(self.context, "retrieval", None)
        if retrieval is not None:
            with self.store.transaction() as c:
                unresolved = c.execute(
                    "SELECT 1 FROM context09_jobs WHERE state IN('unknown','accepted','running') LIMIT 1"
                ).fetchone()
            # Only after durable reconciliation; never reset retained local owners.
            if not unresolved and not any(
                getattr(retrieval, n, None) for n in ("thread", "lease", "witness", "child", "cleanup_errors")
            ):
                retrieval.unresolved = False
        return result

    def _settle(self, c: Any, binding: dict, end: dict) -> None:
        if (
            end.get("lineage") != binding
            or end.get("physical_end") not in ("owned_tree_ended", "payload_never_dispatched")
            or end.get("fd_end") != "proven"
        ):
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        task_id, operation_id = binding["task_id"], binding["operation_id"]
        task = self.store._task_row(c, task_id)
        if task["state"] != "needs_review":
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        children = c.execute(
            "SELECT id FROM context09_commands WHERE kind='context_child' AND json_extract(result,'$.task_id')=?",
            (task_id,),
        ).fetchall()
        for child in children:
            state = c.execute("SELECT state FROM runtime07_operations WHERE id=?", (child[0],)).fetchone()
            if not state or state[0] not in ("completed", "failed", "cancelled", "unavailable", "paused"):
                raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        job = self._job(c, operation_id)
        exact_hold = (
            digest(dict(context_helper=operation_id, result=job["result"]))
            if binding["accounting_kind"] == "context_task_helper"
            else digest(dict(operation_id=operation_id, reason=job["reason"], result=job["result"]))
        )
        holds = c.execute("SELECT id,evidence_digest FROM holds WHERE task_id=? AND resolved=0", (task_id,)).fetchall()
        if len(holds) != 1 or holds[0]["evidence_digest"] != exact_hold:
            raise PersonalError(ErrorCode.HOLD_ACTIVE)
        action = c.execute(
            "SELECT * FROM action_ledger WHERE task_id=? AND action_key=?", (task_id, binding["action_key"])
        ).fetchone()
        if action is None or action["state"] not in ("reserved", "unknown", "charged"):
            raise PersonalError(ErrorCode.PIN_MISSING)
        proof_digest = digest(end)
        # Exact original conservative ceiling is charged once; no refund/reset.
        c.execute(
            "UPDATE action_ledger SET state='charged',actual_tokens=tokens,actual_ms=active_ms WHERE task_id=? AND action_key=? AND state!='charged'",
            (task_id, binding["action_key"]),
        )
        c.execute(
            "UPDATE holds SET resolved=1,resolution_digest=? WHERE id=? AND resolved=0", (proof_digest, holds[0]["id"])
        )
        c.execute("DELETE FROM artifact_roots WHERE kind='hold' AND root_id=?", (holds[0]["id"],))
        cancelled = (
            c.execute("SELECT 1 FROM task_events WHERE task_id=? AND kind='cancel_intent'", (task_id,)).fetchone()
            is not None
        )
        state = "cancelled" if cancelled else "failed"
        result = dict(
            historical_unknown=job["result"],
            historical_reason=job["reason"],
            reconciliation=end,
            physical_end=end["physical_end"],
            fd_end="proven",
            task_success=False,
            replay_permitted=False,
        )
        c.execute(
            "UPDATE context09_jobs SET state=?,reason=?,result=? WHERE id=?",
            (state, "context_resource_end_reconciled", encode(result), operation_id),
        )
        budget = self.store._ledger_projection(c, task_id, decode(task["budget"]))
        self.store._change(
            c,
            task,
            "context_job_reconciled",
            dict(
                operation_id=operation_id,
                proof_digest=proof_digest,
                prior_result_digest=binding["historical_result_digest"],
                task_success=False,
                replay_permitted=False,
            ),
            state=state,
            phase="complete",
            reason="context_resource_end_reconciled",
            budget=encode(budget),
        )
