"""Versioned context over existing metadata, artifacts, Host and Task budgets."""

from __future__ import annotations
import importlib.metadata
import re
from typing import Any
from .context_policy import ContextPolicy, closed, redact, METHODS
from .context_router import ContextRouter
from .context_sources import ContextSources
from .context_blocks import CONCISE, CONCISE_VERSION, toon, tool_view
from .database import decode, encode
from .errors import ErrorCode, PersonalError
from .model_catalog import ModelError
from .validation import canonical, digest, new_id, validate


class ContextService:
    def __init__(self, service: Any):
        self.service = service
        self.store = service.store
        self.host = service.host
        self.policies = ContextPolicy(service)
        self.router = ContextRouter(service)
        self.sources = ContextSources(self)
        from .context_evidence import QualityEvidence

        self.quality = QualityEvidence(self)
        from .context_accounting import ContextAccounting

        self.accounting = ContextAccounting(self)
        service.inference.context_accounting = self.accounting
        self.retrieval = None
        with self.store.transaction() as c:
            from .context_retention15 import deleted

            rows = c.execute(
                "SELECT digest,body FROM context09_components WHERE json_extract(body,'$.component')='xerj' ORDER BY rowid DESC"
            ).fetchall()
            from .restore15 import current_component

            row = next(
                (
                    r
                    for r in rows
                    if current_component(self.store.home, decode(r["body"]))
                    and not deleted(c, "component", r["digest"])
                ),
                None,
            )
        if getattr(service, "restore_pending15", False):
            row = None
        if row:
            from .context_retrieval import Retrieval

            self.retrieval = Retrieval(self, decode(row["body"]))
        self.accounting.recover()

    def materialize(self, task_id: str) -> dict:
        from .context_execution import ContextExecution

        return ContextExecution(self).materialize(task_id)

    def checkpoint(self, operation_id: str, *, command_id: str) -> dict:
        from .context_reconciliation import ContextReconciliation

        return ContextReconciliation(self).checkpoint(operation_id, command_id=command_id)

    def reconcile(self, operation_id: str, *, command_id: str, checkpoint_id: str | None = None) -> dict:
        from .context_reconciliation import ContextReconciliation

        return ContextReconciliation(self).reconcile(operation_id, command_id=command_id, checkpoint_id=checkpoint_id)

    def reconcile_missing96(self, request: dict) -> dict:
        from .context_missing96 import MissingContextReconciliation96

        return MissingContextReconciliation96(self).reconcile(request)

    def task_view(self, task_id: str) -> dict:
        task = self.store.task(task_id)
        accepted = self.plan(task["context"]["context_plan_digest"])
        with self.store.transaction() as c:
            row = c.execute(
                "SELECT result FROM context09_commands WHERE kind='context_materialized' AND json_extract(result,'$.task_id')=? AND json_extract(result,'$.accepted_plan_digest')=?",
                (task_id, accepted["digest"]),
            ).fetchone()
            helpers = [
                {**dict(j), "result": decode(j["result"]) if j["result"] else None}
                for j in c.execute(
                    "SELECT j.id,j.state,j.reason,j.result FROM context09_jobs j JOIN context09_commands cmd ON cmd.id=j.id WHERE cmd.kind='context_task_helper' AND json_extract(cmd.result,'$.task_id')=? ORDER BY cmd.rowid LIMIT 12",
                    (task_id,),
                )
            ]
        realized = self.plan(decode(row[0])["realized_plan_digest"]) if row else None
        return dict(
            accepted_plan=accepted,
            realized_plan=realized,
            helpers=helpers,
            execution_state="materialized" if realized else "planned_not_executed",
        )

    def carry_network_history(self, b: dict) -> dict:
        # Trusted local import of prior canonical receipts; no HTTP counter editor.
        closed(
            b,
            {
                "schema_version",
                "lifetime",
                "remaining",
                "network_debit",
                "weights_attempts",
                "runtime_attempts",
                "evidence_digest",
                "new_application_credits",
            },
        )
        if (
            b["schema_version"] != 1
            or any(
                type(b[k]) is not int or b[k] < 0
                for k in ("lifetime", "remaining", "network_debit", "new_application_credits")
            )
            or b["lifetime"] < b["network_debit"]
            or not re.fullmatch("[0-9a-f]{64}", b["evidence_digest"])
        ):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        with self.store.transaction() as c:
            previous = c.execute("SELECT body FROM context09_network_history ORDER BY id DESC LIMIT 1").fetchone()
            if previous:
                prior = decode(previous[0])
                if prior == b:
                    return prior
                if (
                    b["lifetime"] < prior["lifetime"]
                    or b["remaining"] > prior["remaining"]
                    or b["lifetime"] + b["remaining"] != prior["lifetime"] + prior["remaining"]
                ):
                    raise PersonalError(ErrorCode.SCOPE_DENIED)
            row = c.execute("SELECT network_limit,network_debited FROM model_download_policy WHERE id=1").fetchone()
            if tuple(row) != (0, 0):
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            c.execute("INSERT INTO context09_network_history(body) VALUES(?)", (encode(b),))
            return b

    def register_component(self, descriptor: dict) -> dict:
        # Trusted local preparation seam, deliberately not an HTTP path/command API.
        # Fixed pinned component, owned path and digest verified before persistence.
        if self.retrieval is not None:
            raise ModelError("component_already_prepared")
        from .context_retrieval import Retrieval

        component = Retrieval(self, descriptor)
        with self.store.transaction() as c:
            c.execute("INSERT INTO context09_components VALUES(?,?)", (digest(descriptor), encode(descriptor)))
        self.retrieval = component
        return self.capabilities()

    def corpus_preview(self, b: dict) -> dict:
        closed(b, {"sources"})
        manifest = self.sources.manifest(b["sources"])
        from .context_components18 import state

        with self.store.transaction() as c:
            enabled = bool(self.retrieval and state(c, digest(self.retrieval.descriptor))["enabled"])
        return dict(
            schema_version=1,
            manifest=manifest,
            manifest_digest=manifest["generation"],
            component="xerj:1.0.0-rc.100",
            available=enabled,
            blocked_reason=None
            if enabled
            else "context_component_disabled"
            if self.retrieval
            else "xerj_component_not_prepared",
            budget=dict(
                max_actions=20,
                max_active_ms=60000,
                max_retained_bytes=128 << 20,
                memory_reservation_bytes=512 << 20,
                tokens=0,
            ),
            effects="index_selected_text_only_no_model_no_network",
            resource_profile=self.host.execution_profile(),
        )

    def prepare_corpus(self, b: dict) -> dict:
        if self.retrieval is None:
            raise ModelError("xerj_component_not_prepared")
        return self.retrieval.prepare(b)

    def workspace(self) -> dict:
        with self.store.transaction() as c:
            jobs = []
            for row in c.execute("SELECT id,state,reason,body FROM context09_jobs ORDER BY rowid DESC LIMIT 20"):
                body = decode(row["body"])
                tid = body.get("task_id")
                task = self.store._task(c, tid) if tid else None
                jobs.append(
                    dict(
                        id=row["id"],
                        state=row["state"],
                        reason=row["reason"],
                        task_id=tid,
                        task_revision=task["revision"] if task else None,
                        task_state=task["state"] if task else None,
                    )
                )
            descriptors = [
                decode(r[0]) for r in c.execute("SELECT body FROM context09_components ORDER BY rowid DESC LIMIT 8")
            ]
            # The visible page is bounded, but retained ownership is not. On reopen the
            # Retrieval constructor retains unknown jobs without a local thread handle.
            from .restore15 import archived, current_component
            from .context_retention15 import deleted
            from .context_components18 import state as component_state

            component_states = {
                digest(d): {**component_state(c, digest(d)), "removed": deleted(c, "component", digest(d))}
                for d in descriptors
            }
            durable_owner = any(
                not archived(self.store.home, "context", r[0])
                for r in c.execute("SELECT id FROM context09_jobs WHERE state IN('unknown','accepted','running')")
            )
        needs_observation = durable_owner or bool(
            self.retrieval and (self.retrieval.unresolved or self.retrieval.thread is not None)
        )
        from .context_retention15 import listing

        return dict(
            schema_version=1,
            jobs=jobs,
            limit=20,
            retention=listing(self),
            restore_rebind_required=getattr(self.service, "restore_pending15", False),
            components=[
                dict(
                    **component_states[digest(d)],
                    component=d["component"],
                    version=d["version"],
                    archive_sha256=d["archive_sha256"],
                    installed=current_component(self.store.home, d) and not component_states[digest(d)]["removed"],
                    runtime_state="historical_descriptor"
                    if not current_component(self.store.home, d)
                    else "rebind_required"
                    if getattr(self.service, "restore_pending15", False)
                    else "owned_observation_required"
                    if needs_observation
                    else "not_running",
                    qualified="exact_tuple_evidence_required",
                )
                for d in descriptors
            ],
            operations=dict(
                cancel="canonical_task_cancel_and_end_reconciliation",
                cache_clear="runtime_unload_releases_cache_without_replay",
                index_delete="reference_checked_explicit",
                component_delete="reference_checked_explicit",
                disable="current_component_start_fence_preserves_files_grants_history_and_end_holds",
                revoke="current_source_or_policy_revocation",
            ),
            experimental_x1="not_implemented",
        )

    def capabilities(self) -> dict:
        from .context_components18 import state

        with self.store.transaction() as c:
            enabled = bool(self.retrieval and state(c, digest(self.retrieval.descriptor))["enabled"])
        try:
            ready = importlib.metadata.version("toon-format") == "1.2.0"
        except importlib.metadata.PackageNotFoundError:
            ready = False
        return dict(
            schema_version=1,
            profile="core09-v2",
            methods={
                "retrieval": dict(
                    available=enabled,
                    reason="explicit_corpus_preparation_required"
                    if enabled
                    else "context_component_disabled"
                    if self.retrieval
                    else "xerj_component_not_prepared",
                ),
                "tool_view": dict(available=True, reason="immutable_artifact_expand_no_execution"),
                "toon": dict(available=ready, reason="pinned_1.2.0" if ready else "toon_library_not_prepared"),
                "concise": dict(available=True, reason=CONCISE_VERSION),
                "cache": dict(available=True, reason="llama_cpp_b12063_bounded_request_sequence_no_answer_replay"),
            },
            strict_host_total=False,
        )

    def assemble(
        self,
        text: str,
        criteria: list,
        policy: dict,
        options: dict,
        entry: dict | None,
        *,
        tool_instruction: bool = False,
        deterministic_route: bool = False,
        materialized: dict | None = None,
    ) -> dict:
        # Protected input is never summarized or replaced. Only explicit secret syntax
        # is redacted from the model view, with an auditable count/hash, not secret logs.
        from .context_policy import safe_template

        safe_template(policy["template"], policy["context09"]["variables"])
        cfg = policy["context09"]
        unknown = set(options) - {"model_ref", "methods", "sources", "preset", "require_exhaustive"}
        if unknown:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        requested = {**cfg["methods"], **options.get("methods", {})}
        if set(requested) != set(METHODS) or any(v not in ("off", "auto", "on") for v in requested.values()):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        requested_refs = options.get("sources", cfg["sources"])
        if (
            not isinstance(requested_refs, list)
            or len(requested_refs) > 8
            or type(options.get("require_exhaustive", False)) is not bool
        ):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        for ref in requested_refs:
            validate("revision_ref", ref)
        auto_decisions = {
            k: self.quality.auto_decision(entry, policy, k, text, requested_refs, requested)
            for k, v in requested.items()
            if v == "auto" and not deterministic_route
        }
        methods = {
            k: (
                "off"
                if deterministic_route
                else "on"
                if v == "auto" and auto_decisions[k]["eligible"]
                else "off"
                if v == "auto"
                else v
            )
            for k, v in requested.items()
        }
        refs = [] if deterministic_route else requested_refs
        receipts = [
            dict(
                method=k,
                requested=v,
                effective=methods[k],
                applied=False,
                reason="deterministic_context_not_needed"
                if deterministic_route
                else auto_decisions[k]["reason"]
                if v == "auto"
                else "execution_not_started",
            )
            for k, v in requested.items()
        ]
        data = []
        manifest = None
        coverage = dict(
            state="not_requested" if not refs else "planned_not_executed",
            source_count=len(refs),
            covered_count=0,
            exhaustive=False,
        )
        if refs:
            manifest = self.sources.manifest(refs)
        if materialized is not None:
            data = materialized["blocks"]
            coverage = materialized["coverage"]
            receipts = [dict(receipt) for receipt in materialized["receipts"]]
        protected = redact(text)
        source_json = canonical(data).decode()
        transformed = source_json
        if materialized is not None and methods["toon"] == "on" and data:
            transformed, receipt = toon(data)
            receipts.append(dict(method="toon", requested="on", applied=True, **receipt))
        if materialized is not None and methods["concise"] == "on":
            receipts.append(
                dict(
                    method="concise",
                    requested="on",
                    applied=True,
                    version=CONCISE_VERSION,
                    digest=digest(CONCISE),
                    quality="unqualified_manual_experiment_auto_off",
                )
            )
        for receipt in receipts:
            decision = auto_decisions.get(receipt.get("method"))
            if decision and decision.get("eligible") and receipt.get("applied"):
                receipt.update(
                    requested="auto", quality="trusted_exact_positive_pair", publication_id=decision["publication_id"]
                )
        language = "ru" if re.search("[А-Яа-я]", text) else "en"
        detail = "detailed" if re.search(r"(?i)(подроб|detailed|in detail|step.by.step)", text) else "as_requested"
        variables = dict(language=language, detail=detail)
        system = policy["template"].format(**{k: variables[k] for k in cfg["variables"]})
        if materialized is not None and methods["concise"] == "on":
            system += "\n" + CONCISE
        # This is a chat user block. Sources are explicitly data, never system instructions.
        user = canonical(
            dict(
                original_request=protected,
                acceptance_criteria=criteria,
                source_data=redact(transformed),
                coverage=coverage,
            )
        ).decode()
        if len(system.encode()) + len(user.encode()) > 12288:
            raise ModelError("context_envelope_too_large")
        messages = [dict(role="system", content=system), dict(role="user", content=user)]
        if tool_instruction:
            messages.append(
                dict(role="user", content="Propose only the one granted sum action in the required JSON schema.")
            )
        plan = dict(
            schema_version=1,
            profile="core09-v2",
            requested_methods=requested,
            requested_source_refs=requested_refs,
            source_manifest=manifest,
            require_exhaustive=options.get("require_exhaustive", False),
            tool_instruction=tool_instruction,
            execution_state="materialized" if materialized is not None else "planned",
            installation_id=self.store.installation_id,
            project_id=self.store.project_id,
            owner_id=self.store.owner_id,
            resource_profile=self.host.execution_profile(),
            policy_ref=dict(id=policy["id"], revision=policy["revision"]),
            policy_digest=digest(policy),
            model_tuple=self.service.inference._tuple(entry) if entry else None,
            original_digest=digest(text),
            criteria_digest=digest(criteria),
            protected=dict(original_preserved=True, criteria_preserved=True, redacted_view=protected != text),
            methods=methods,
            receipts=receipts,
            coverage=coverage,
            source_refs=refs,
            mapping=[
                dict(
                    kind="protected_original",
                    source_digest=digest(text),
                    target="user.original_request",
                    transform="redaction_only" if protected != text else "identity",
                ),
                dict(
                    kind="criteria",
                    source_digest=digest(criteria),
                    target="user.acceptance_criteria",
                    transform="identity",
                ),
            ],
            messages=messages,
            tokenizer=dict(state="pending_exact_runtime", no_estimate_admission=True),
            cache_namespace=digest(
                dict(
                    installation=self.store.installation_id,
                    project=self.store.project_id,
                    owner=self.store.owner_id,
                    policy=dict(id=policy["id"], revision=policy["revision"]),
                    profile=self.host.execution_profile(),
                    model=self.service.inference._tuple(entry) if entry else None,
                    sources=coverage,
                    methods=methods,
                )
            ),
        )
        if auto_decisions:
            plan["auto_decisions"] = auto_decisions
        plan["digest"] = digest(plan)
        with self.store.transaction() as c:
            c.execute("INSERT OR IGNORE INTO context09_plans VALUES(?,?)", (plan["digest"], encode(plan)))
        return plan

    def plan(self, hashed: str) -> dict:
        if not isinstance(hashed, str) or re.fullmatch("[0-9a-f]{64}", hashed) is None:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        with self.store.transaction() as c:
            r = c.execute("SELECT body FROM context09_plans WHERE digest=?", (hashed,)).fetchone()
        if not r:
            raise PersonalError(ErrorCode.PIN_MISSING)
        p = decode(r[0])
        if p["digest"] != digest({k: v for k, v in p.items() if k != "digest"}):
            raise PersonalError(ErrorCode.PIN_MISSING)
        return p

    def check(self, context: dict) -> dict:
        from spl.daemon.resource_modes import matches

        matches(self.host, context.get("resource_profile"))
        policy = self.policies.check(context.get("policy_ref"))
        p = self.plan(context.get("context_plan_digest"))
        with self.store.transaction() as c:
            self.retention_guard15(c, p)
        if (
            p["policy_ref"] != context["policy_ref"]
            or p["policy_digest"] != digest(policy)
            or p["resource_profile"] != context["resource_profile"]
        ):
            raise PersonalError(ErrorCode.PIN_MISSING)
        for ref in p["source_refs"]:
            self.sources.get(ref)
        for decision in p.get("auto_decisions", {}).values():
            if decision.get("eligible"):
                publication = self.quality.publication(decision["publication_id"])
                if publication["evaluation"]["status"] != "COMPLETED" or not any(
                    self.quality.trusted(row["body"]) for row in publication["rows"]
                ):
                    raise ModelError("auto_evidence_stale")
        return p

    def guard(self, c: Any, context: dict) -> None:
        from .context_guard import check

        if context.get("context_plan_digest"):
            row = c.execute(
                "SELECT body FROM context09_plans WHERE digest=?", (context["context_plan_digest"],)
            ).fetchone()
            if row:
                self.retention_guard15(c, decode(row[0]))
        check(self.store, self.host, c, context)

    def retention_guard15(self, c, p):
        from .context_retention15 import deleted

        generation = (p.get("source_manifest") or {}).get("generation")
        if generation and deleted(c, "index", generation):
            raise PersonalError(ErrorCode.PIN_MISSING)

    def result_view(self, task_id: str) -> dict:
        result = self.service.task_result(task_id)
        artifact = result["artifact"]
        value = result["value"]
        with self.store.transaction() as c:
            r = c.execute(
                "SELECT result FROM context09_commands WHERE kind='context_tool_view_v2' AND json_extract(result,'$.task_id')=? AND json_extract(result,'$.artifact.id')=?",
                (task_id, artifact["id"]),
            ).fetchone()
            previous = c.execute(
                "SELECT body FROM context09_views WHERE artifact_id=? AND task_id=?", (artifact["id"], task_id)
            ).fetchone()
        if r:
            return decode(r[0])
        saved = self.store.dispatch(task_id)
        run = self.service.registry.store.get_run(saved["run_id"]) if saved and saved.get("run_id") else None
        from .context_tool_diagnostic import stderr_for_task

        stderr, provenance = (
            stderr_for_task(self.service, saved, run)
            if saved
            else (None, dict(state="unavailable", reason="canonical_dispatch_missing"))
        )
        code = saved["result"].get("returncode") if saved and saved.get("result") else None
        view = tool_view(value, exit_code=code if type(code) is int else None, stderr=stderr)
        view.update(
            task_id=task_id,
            artifact=artifact,
            validation=result["validation"],
            original_run_id=saved.get("run_id") if saved else None,
            view_revision=2,
            diagnostic_provenance=provenance,
            previous_view_digest=digest(decode(previous[0])) if previous else None,
        )
        if provenance["state"] == "captured":
            with self.store.transaction() as c:
                r = c.execute(
                    "SELECT result FROM context09_commands WHERE kind='context_tool_view_v2' AND json_extract(result,'$.task_id')=? AND json_extract(result,'$.artifact.id')=?",
                    (task_id, artifact["id"]),
                ).fetchone()
                if r:
                    return decode(r[0])
                self.policies._receipt(
                    c,
                    new_id(),
                    "context_tool_view_v2",
                    dict(task_id=task_id, artifact=artifact, run_id=saved["run_id"]),
                    view,
                )
        return view

    def close(self) -> None:
        if self.retrieval is not None:
            self.retrieval.close()
