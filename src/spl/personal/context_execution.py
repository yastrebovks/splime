"""Realize an accepted ContextPlan on its existing Task ledger, never on save."""

from __future__ import annotations
from typing import Any
from .database import decode, encode
from .errors import ErrorCode, PersonalError
from .model_catalog import ModelError
from .validation import digest, new_id
from .context_policy import METHODS
from .context_paths import diagnostic


class ContextExecution:
    def __init__(self, context: Any):
        self.context = context
        self.store = context.store

    def materialize(self, task_id: str) -> dict:
        ctx = self.context
        t = self.store.task(task_id)
        base = ctx.check(t["context"])
        if base.get("profile") != "core09-v2":
            # Historical pins are read, not silently migrated. Role validation is current.
            return base
        with self.store.transaction() as c:
            done = c.execute(
                "SELECT result FROM context09_commands WHERE kind='context_materialized' AND json_extract(result,'$.task_id')=? AND json_extract(result,'$.accepted_plan_digest')=?",
                (task_id, base["digest"]),
            ).fetchone()
            if done:
                r = c.execute(
                    "SELECT body FROM context09_plans WHERE digest=?", (decode(done[0])["realized_plan_digest"],)
                ).fetchone()
                if r is None:
                    raise PersonalError(ErrorCode.PIN_MISSING)
                return decode(r[0])
            self.store._start_guards(c, self.store._task_row(c, task_id))
            prior = c.execute(
                "SELECT id,result FROM context09_commands WHERE kind='context_task_helper' AND json_extract(result,'$.task_id')=? AND json_extract(result,'$.request.execution_key')=?",
                (task_id, ctx.accounting.execution_key(task_id, c)),
            ).fetchone()
        if base["original_digest"] != digest(t["original_request"]) or base["criteria_digest"] != digest(t["criteria"]):
            raise PersonalError(ErrorCode.PIN_MISSING)
        refs = base["source_refs"]
        data = []
        coverage = dict(state="not_requested", source_count=0, covered_count=0, exhaustive=False)
        receipts = [dict(r) for r in base["receipts"]]
        if refs:
            ctx.sources.check_manifest(base["source_manifest"])
            request = dict(
                kind="task_context",
                accepted_plan_digest=base["digest"],
                manifest_digest=base["source_manifest"]["generation"],
                execution_key=ctx.accounting.execution_key(task_id),
            )
            if prior:
                op = prior["id"]
                try:
                    job = ctx.retrieval.job(op) if ctx.retrieval else self._job(op)
                except (PersonalError, ModelError):
                    with self.store.transaction() as c:
                        ctx.accounting.settle(c, op, "unknown", "accepted_context_job_missing_after_restart", None)
                    raise ModelError("context_helper_unknown")
                if job["state"] != "completed":
                    if job["state"] in ("accepted", "running", "unknown"):
                        with self.store.transaction() as c:
                            ctx.accounting.settle(c, op, "unknown", job["reason"], job["result"])
                    raise ModelError(
                        "context_helper_unknown"
                        if job["state"] in ("accepted", "running", "unknown")
                        else ((job.get("result") or {}).get("admission_refusal") or {}).get("reason", job["reason"])
                    )
                result = job["result"]
            else:
                if base["methods"]["retrieval"] == "on" and ctx.retrieval is not None:
                    from .context_components18 import require

                    with self.store.transaction() as c:
                        require(c, ctx.retrieval.descriptor)
                op = new_id()
                if base["methods"]["retrieval"] != "on" or ctx.retrieval is None:
                    ctx.accounting.attach_task(op, task_id, request, tokens=0, active_ms=60000)
                if base["methods"]["retrieval"] == "on":
                    if ctx.retrieval is None:
                        self._no_process_job(op, request, base, "failed", "xerj_component_not_prepared", None)
                        raise ModelError("xerj_component_not_prepared")
                    result = ctx.retrieval.retrieve(
                        refs,
                        t["original_request"],
                        exhaustive=base["require_exhaustive"],
                        operation_id=op,
                        task_id=task_id,
                        accepted_plan_digest=base["digest"],
                    )
                else:
                    file_io = None
                    try:
                        with ctx.service.models.verification_io() as io_key:
                            if io_key is not None:
                                with ctx.host.transaction() as h:
                                    row = h.execute("SELECT * FROM file_io WHERE key=?", (io_key,)).fetchone()
                                    requested = h.execute(
                                        "SELECT requested FROM file_io_requests WHERE key=?", (io_key,)
                                    ).fetchone()
                                    if row is None or requested is None:
                                        raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
                                    file_io = dict(
                                        authority_id=ctx.host.authority_id,
                                        root=str(ctx.host.root),
                                        row={
                                            k: row[k]
                                            for k in (
                                                "key",
                                                "epoch",
                                                "owner",
                                                "controller",
                                                "demand",
                                                "policy_revision",
                                            )
                                        },
                                        requested=requested[0],
                                    )
                            self._snapshot_started(op, request, base, file_io)
                            ctx.sources.check_manifest(base["source_manifest"])
                            data = [
                                dict(
                                    source=dict(id=s["id"], revision=s["revision"]),
                                    sha256=s["sha256"],
                                    text=self.store.read_artifact(s["artifact"]["id"]).decode("utf8"),
                                    range=[0, s["bytes"]],
                                )
                                for s in base["source_manifest"]["sources"]
                            ]
                        result = dict(
                            blocks=data,
                            coverage=dict(
                                state="complete_selected_sources",
                                source_count=len(refs),
                                covered_count=len(refs),
                                exhaustive=True,
                                generation=base["source_manifest"]["generation"],
                            ),
                            receipts=[],
                        )
                        self._no_process_job(
                            op, request, base, "completed", "selected_snapshot_read", result, file_io=file_io
                        )
                    except BaseException as exc:
                        details = diagnostic(exc)
                        unknown = details["physical_io_end_unknown"]
                        primary = details["primary"] or {}
                        result = dict(
                            diagnostic=details,
                            admission_refusal=primary.get("admission_refusal"),
                            resource_refusal=primary.get("resource_refusal"),
                            physical_end="unknown" if unknown else "no_process_and_parent_io_ended",
                            io_end="unknown" if unknown else "parent_handles_closed",
                        )
                        self._no_process_job(
                            op,
                            request,
                            base,
                            "unknown" if unknown else "failed",
                            str(getattr(exc, "code", type(exc).__name__)),
                            result,
                            file_io=file_io,
                        )
                        raise
            data = result["blocks"]
            coverage = result["coverage"]
            if result.get("receipt"):
                receipts.append(result["receipt"])
        policy = ctx.policies.check(base["policy_ref"])
        options = dict(methods=base["methods"], sources=refs, require_exhaustive=base["require_exhaustive"])
        # No component/model is launched by assemble. The derived view is bound below
        # to the exact approved source manifest, original intent and parent Task.
        plan = ctx.assemble(
            t["original_request"],
            t["criteria"],
            policy,
            options,
            None,
            materialized=dict(blocks=data, coverage=coverage, receipts=receipts),
            tool_instruction=base["tool_instruction"],
        )
        plan["requested_methods"] = base["requested_methods"]
        if "auto_decisions" in base:
            plan["auto_decisions"] = base["auto_decisions"]
            for receipt in plan["receipts"]:
                decision = base["auto_decisions"].get(receipt.get("method"))
                if decision and decision.get("eligible") and receipt.get("applied"):
                    receipt.update(
                        requested="auto",
                        quality="trusted_exact_positive_pair",
                        publication_id=decision["publication_id"],
                    )
        plan.update(
            model_tuple=base["model_tuple"],
            accepted_plan_digest=base["digest"],
            task_id=task_id,
            source_manifest=base["source_manifest"],
            requested_source_refs=base["requested_source_refs"],
        )
        plan["cache_namespace"] = digest(dict(parent=base["cache_namespace"], task_id=task_id, coverage=coverage))
        plan.pop("digest")
        plan["digest"] = digest(plan)
        receipt = dict(task_id=task_id, accepted_plan_digest=base["digest"], realized_plan_digest=plan["digest"])
        with self.store.transaction() as c:
            row = self.store._task_row(c, task_id)
            current = decode(
                c.execute("SELECT body FROM contexts WHERE digest=?", (row["context_digest"],)).fetchone()[0]
            )
            if current != t["context"]:
                raise PersonalError(ErrorCode.SUMMARY_CHANGED)
            if (
                row["state"] not in ("queued", "running")
                or c.execute(
                    "SELECT 1 FROM task_events WHERE task_id=? AND kind='cancel_intent'", (task_id,)
                ).fetchone()
            ):
                raise PersonalError(ErrorCode.REVOKED)
            self.store._start_guards(c, row)
            c.execute("INSERT OR IGNORE INTO context09_plans VALUES(?,?)", (plan["digest"], encode(plan)))
            existing = c.execute(
                "SELECT result FROM context09_commands WHERE kind='context_materialized' AND json_extract(result,'$.task_id')=? AND json_extract(result,'$.accepted_plan_digest')=?",
                (task_id, base["digest"]),
            ).fetchone()
            if existing:
                return decode(
                    c.execute(
                        "SELECT body FROM context09_plans WHERE digest=?",
                        (decode(existing[0])["realized_plan_digest"],),
                    ).fetchone()[0]
                )
            ctx.policies._receipt(c, new_id(), "context_materialized", receipt, receipt)
        return plan

    def _job(self, op):
        with self.store.transaction() as c:
            r = c.execute("SELECT * FROM context09_jobs WHERE id=?", (op,)).fetchone()
        if not r:
            raise ModelError("context_helper_unknown")
        return {**dict(r), "result": decode(r["result"]) if r["result"] else None}

    def _snapshot_body(self, op, request, base, file_io):
        with self.store.transaction() as c:
            receipt = decode(
                c.execute(
                    "SELECT result FROM context09_commands WHERE id=? AND kind='context_task_helper'", (op,)
                ).fetchone()[0]
            )
        return dict(
            request=request,
            task_id=receipt["task_id"],
            manifest=base["source_manifest"],
            process="never_started",
            file_io=file_io,
            resource_profile=base["resource_profile"],
        )

    def _snapshot_started(self, op, request, base, file_io):
        body = self._snapshot_body(op, request, base, file_io)
        with self.store.transaction() as c:
            from .context_registration96 import require_registration

            require_registration(c, op)
            c.execute(
                "INSERT INTO context09_jobs VALUES(?,?,?,'accepted','snapshot_read_bound_before_effect',NULL,NULL,NULL)",
                (op, digest(body), encode(body)),
            )
        self.store._hit("context09_snapshot_bound_before_read")

    def _no_process_job(self, op, request, base, state, reason, result, *, file_io=None):
        body = self._snapshot_body(op, request, base, file_io)
        with self.store.transaction() as c:
            from .context_registration96 import require_registration

            require_registration(c, op)
            old = c.execute("SELECT body FROM context09_jobs WHERE id=?", (op,)).fetchone()
            if old:
                if decode(old[0]) != body:
                    raise PersonalError(ErrorCode.PIN_MISSING)
                c.execute(
                    "UPDATE context09_jobs SET state=?,reason=?,result=? WHERE id=?",
                    (state, reason, encode(result), op),
                )
            else:
                c.execute(
                    "INSERT INTO context09_jobs VALUES(?,?,?,?,?,NULL,NULL,?)",
                    (op, digest(body), encode(body), state, reason, encode(result)),
                )
            self.context.accounting.settle(c, op, state, reason, result)
