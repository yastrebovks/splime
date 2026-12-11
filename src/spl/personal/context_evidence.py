"""Trusted local canonical receipts → existing append-only quality registry.

No HTTP score editor and no evaluator-supplied rows. Freeze precedes payload;
publish reconstructs each case from the same authority/store and fixed plan.
"""

from __future__ import annotations
from pathlib import Path
from collections import defaultdict
import hashlib
import json
from typing import Any
from spl.daemon import host_file_io
from . import context_eval as ev
from .database import decode, encode
from .validation import digest, new_id, validate, utc_now
from .model_catalog import ModelError
from .errors import PersonalError

KIND = "quality_qualification_v3"
PUBLISH = "quality_publication_v3"
GUARD = "quality_revoke_guard_v3"
COUNTER_CORRECTION = "quality_counter_publication_v6"
# Exact SDK dev21 historical interpretation only. No client-supplied contracts
# or reports authorize migration. Raw canonical observations cannot change.
COUNTER_V5_CONTRACT = dict(
    protocol="eval09-v2",
    protocol_revision=3,
    protocol_sha256=ev.PROTOCOL_SHA256,
    evaluator_sha256="e36a098e17f18618bd92b7491a301daedb220a14c949e4d7a978eb1eee22ffe4",
    publisher_sha256="2f456a92c2fe1664e670746e103123a8c5d50d1a989a9190b7c94fe42bd58fc9",
    candidate_payload_sha256="3a158880c7667447777b6c7f863ed439b5114f5056096602fb8b99e1a70a3758",
)


def require(value: Any, reason: str) -> None:
    if not value:
        raise ModelError(reason)


def _code(exc):
    return str(getattr(getattr(exc, "code", None), "value", getattr(exc, "code", type(exc).__name__)))


class QualityEvidence:
    def __init__(self, context):
        self.context = context
        self.service = context.service
        self.store = context.store
        self.host = context.host

    def contract(self):
        root = Path(__file__).resolve().parents[1]
        payload = {
            str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*"))
            if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"
        }
        return dict(
            protocol=ev.PROTOCOL,
            protocol_revision=ev.REVISION,
            protocol_sha256=ev.PROTOCOL_SHA256,
            evaluator_sha256=ev.evaluator_digest(),
            publisher_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            candidate_payload_sha256=digest(payload),
        )

    def _command(self, op, kind):
        validate("personal_id", op)
        with self.store.transaction() as c:
            r = c.execute("SELECT kind,result FROM context09_commands WHERE id=?", (op,)).fetchone()
        require(r is not None and r["kind"] == kind, "quality_canonical_receipt_missing")
        return decode(r["result"])

    def publication(self, op):
        with self.store.transaction() as c:
            r = c.execute("SELECT kind,result FROM context09_commands WHERE id=?", (op,)).fetchone()
        require(r is not None and r["kind"] in (PUBLISH, COUNTER_CORRECTION), "quality_canonical_receipt_missing")
        return decode(r["result"])

    def _entry(self, exact):
        require(
            not self.service.models.catalog.fixture and not self.service.inference.synthetic, "quality_fixture_refused"
        )
        matches = [
            e
            for e in self.service.models.catalog.current()["entries"]
            if e["technical"] and self.service.inference._tuple(e) == exact
        ]
        require(len(matches) == 1 and exact["evidence_kind"] == "EXACT_MODEL", "quality_tuple_stale")
        self.service.inference._check(matches[0])
        return matches[0]

    def freeze(self, body):
        require(
            isinstance(body, dict)
            and set(body)
            == {
                "operation_id",
                "parent_operation_id",
                "binding",
                "commands",
                "plans",
                "helper_operation_id",
                "guard_operation_id",
                "lineage",
            },
            "quality_intent_invalid",
        )
        op = body["operation_id"]
        validate("personal_id", op)
        with self.store.transaction() as c:
            old = self.context.policies._command(c, op, KIND, body)
        if old:
            return old
        p = ev.protocol()
        ev.check_protocol(p)
        contract = self.contract()
        b = body["binding"]
        entry = self._entry(b["exact_tuple"])
        require(all(b.get(k) == v for k, v in contract.items()), "quality_contract_unbound")
        require(
            isinstance(b.get("candidate_wheel_sha256"), str) and len(b["candidate_wheel_sha256"]) == 64,
            "quality_candidate_unbound",
        )
        parent = self._command(body["parent_operation_id"], "context_budget")
        tid = parent["task_id"]
        task = self.store.task(tid)
        require(task["state"] == "running" and not task["effect_hold_refs"], "quality_parent_not_running")
        declared = json.loads(task["original_request"])["context_job"]
        require(
            declared.get("protocol_sha256") == ev.PROTOCOL_SHA256
            and declared.get("evaluator_sha256") == ev.evaluator_digest()
            and declared.get("model_tuple") == b["exact_tuple"]["digest"],
            "quality_parent_binding_changed",
        )
        commands = body["commands"]
        require(
            len(commands) == 7 and [i for cmd in commands for i in cmd["ids"]] == p["order"],
            "quality_fixed_cases_changed",
        )
        require(
            declared.get("allowed_commands") == [digest(cmd["request"]) for cmd in commands], "quality_commands_unbound"
        )
        require(declared.get("helper_operation") == body["helper_operation_id"], "quality_helper_unbound")
        identifiers = [op, body["parent_operation_id"], body["helper_operation_id"], body["guard_operation_id"]] + [
            cmd[field] for cmd in commands for field in ("operation_id", "load_operation_id", "action_key")
        ]
        require(len(identifiers) == len(set(identifiers)), "quality_operation_identity_reused")
        require(
            declared.get("model_requests") == 14
            and declared.get("max_output_tokens") == 448
            and declared.get("max_total_actions") == 10
            and declared.get("aggregate_main_ms") == 480000
            and declared.get("helper_ms") == 60000,
            "quality_budget_unbound",
        )
        require(
            task["budget"]["max_actions"] == 12
            and task["budget"]["max_tokens"] == 8192
            and task["budget"]["max_active_ms"] == 600000,
            "quality_budget_changed",
        )
        old_task = self.store.task(body["lineage"]["previous_parent_task"])
        require(
            old_task["state"] in ("succeeded", "failed", "cancelled") and not old_task["effect_hold_refs"],
            "quality_lineage_unknown",
        )
        require(declared.get("lineage") == body["lineage"], "quality_lineage_unbound")
        byid = {r["id"]: r for r in p["requests"]}
        plans = body["plans"]
        require(set(plans) == set(p["order"]), "quality_plan_list_changed")
        for group, command in zip(p["sequence_groups"], commands):
            require(
                group["ids"] == command["ids"]
                and command["request"]
                == dict(
                    kind="bounded_model_sequence",
                    requests=[
                        dict(plan_digest=plans[i], schema=byid[i]["schema"], max_tokens=byid[i]["max_output_tokens"])
                        for i in command["ids"]
                    ],
                ),
                "quality_command_changed",
            )
            for field in ("operation_id", "load_operation_id", "action_key"):
                validate("personal_id", command[field])
            with self.store.transaction() as c:
                require(
                    not c.execute(
                        "SELECT 1 FROM runtime07_operations WHERE id IN(?,?)",
                        (command["operation_id"], command["load_operation_id"]),
                    ).fetchone(),
                    "quality_freeze_after_payload",
                )
        for identifier, hashed in plans.items():
            plan = self.context.plan(hashed)
            request = byid[identifier]
            require(
                plan["original_digest"] == digest(request["original_request"])
                and plan["model_tuple"] == b["exact_tuple"]
                and plan["project_id"] == self.store.project_id
                and plan["owner_id"] == self.store.owner_id,
                "quality_plan_scope_changed",
            )
            require(
                plan["execution_state"] == "materialized" and plan["profile"] == "core09-v2",
                "quality_plan_unmaterialized",
            )
            self.context.check(
                dict(
                    resource_profile=plan["resource_profile"], policy_ref=plan["policy_ref"], context_plan_digest=hashed
                )
            )
            methods = {k: "off" for k in ("retrieval", "tool_view", "toon", "concise", "cache")}
            if request["arm"] == "concise_on":
                methods["concise"] = "on"
            if request["arm"] == "toon_on":
                methods["toon"] = "on"
            if request["arm"] == "retrieval_on":
                methods["retrieval"] = "on"
            if request["family"] == "cache":
                methods["cache"] = "on"
            require(plan["methods"] == methods, "quality_method_scope_changed")
            policy = self.context.policies.check(plan["policy_ref"])
            require(
                policy["template"] == request["system_contract"]
                and policy["context09"]["variables"] == {}
                and plan["criteria_digest"] == digest([]),
                "quality_fixed_instructions_changed",
            )
            blocks = []
            receipts = []
            coverage = dict(state="not_requested", source_count=0, covered_count=0, exhaustive=False)
            if request["selected_source"]:
                require(len(plan["source_refs"]) == 1, "quality_source_scope_changed")
                ref = plan["source_refs"][0]
                source = self.context.sources.get(ref)
                with self.service.models.verification_io():
                    raw = self.store.read_artifact(source["artifact"]["id"]).decode()
                require(raw == request["selected_source"]["content"], "quality_source_content_changed")
                manifest = self.context.sources.manifest([ref])
                blocks = [dict(source=ref, sha256=source["sha256"], text=raw, range=[0, source["bytes"]])]
                coverage = dict(
                    state="complete_selected_sources",
                    source_count=1,
                    covered_count=1,
                    exhaustive=True,
                    generation=manifest["generation"],
                )
                if methods["retrieval"] == "on":
                    coverage.update(state="partial_retrieval", exhaustive=False)
                    receipts = [
                        dict(
                            method="retrieval",
                            requested="on",
                            applied=True,
                            component="xerj:1.0.0-rc.100",
                            job_id=body["helper_operation_id"],
                            generation=manifest["generation"],
                            quality="manual_experiment_auto_off",
                        )
                    ]
            else:
                require(not plan["source_refs"], "quality_unplanned_source")
            expected = self.context.assemble(
                request["original_request"],
                [],
                policy,
                dict(methods=methods, sources=plan["source_refs"]),
                entry,
                materialized=dict(blocks=blocks, coverage=coverage, receipts=receipts),
            )
            require(expected == plan, "quality_compiled_messages_changed")
        require(not self.context.accounting.check(body["parent_operation_id"]), "quality_parent_cancelled")
        result = dict(
            body=body,
            task_id=tid,
            contract=contract,
            grant_refs=task["grant_refs"],
            exact_tuple=b["exact_tuple"],
            created_at=utc_now(),
            freeze_before_runtime=True,
        )
        with self.store.transaction() as c:
            return self.context.policies._receipt(c, op, KIND, body, result)

    def revoke_guard(self, qualification_id):
        q = self._command(qualification_id, KIND)
        b = q["body"]
        op = b["guard_operation_id"]
        plan = self.context.plan(b["plans"]["cache-cross-v2"])
        request = dict(qualification_id=qualification_id, plan_digest=plan["digest"])
        with self.store.transaction() as c:
            old = self.context.policies._command(c, op, GUARD, request)
        if old:
            return old
        try:
            self.context.check(
                dict(
                    resource_profile=plan["resource_profile"],
                    policy_ref=plan["policy_ref"],
                    context_plan_digest=plan["digest"],
                )
            )
        except (ModelError, PersonalError) as exc:
            require(_code(exc) == "revoked", "quality_unexpected_guard_refusal")
        else:
            raise ModelError("quality_old_plan_not_revoked")
        with self.store.transaction() as c:
            require(
                not c.execute("SELECT 1 FROM runtime07_operations WHERE id=?", (op,)).fetchone(),
                "quality_guard_payload_started",
            )
            return self.context.policies._receipt(
                c,
                op,
                GUARD,
                request,
                dict(
                    outcome="revoked",
                    payload_started=False,
                    input_tokens=0,
                    output_tokens=0,
                    qualification_id=qualification_id,
                    plan_digest=plan["digest"],
                ),
            )

    def _runtime_end(self, operation, load=False):
        key = self.service.inference.scope + (":" if load else ":request:") + operation["id"]
        lease = self.host.lookup(key)
        require(
            lease
            and lease["state"] == "released"
            and lease["reason"] == "physical_tree_ended"
            and lease["uncertainty"] is None,
            "quality_owner_end_unknown",
        )
        if load:
            io = host_file_io.lookup(
                self.host, self.service.models.guard, self.service.inference.materialization.key(operation["id"])
            )
            require(
                io
                and io["state"] == "ended"
                and not self.service.inference.materialization.directory(operation["id"]).exists(),
                "quality_copy_end_unknown",
            )
        return dict(operation_id=operation["id"], lease_state=lease["state"], reason=lease["reason"], uncertainty=None)

    def _resource_peak(self, part, loaded):
        fact = part.get("resource_measurement") or {}
        if fact.get("state") != "measured":
            return None
        lease = self.host.lookup(self.service.inference.scope + ":" + loaded["id"])
        process = decode(lease["process"]) if lease and lease.get("process") else None
        require(
            process is not None
            and fact.get("schema_version") == 1
            and fact.get("metric") == "peak_resident_bytes"
            and fact.get("source") == "qualified_supervisor_peak_v1"
            and fact.get("authority_id") == self.host.authority_id
            and fact.get("load_operation_id") == loaded["id"]
            and fact.get("generation") == loaded["generation"]
            and fact.get("process_digest") == digest(process)
            and ev._int(fact.get("value")),
            "quality_resource_measurement_unbound",
        )
        return fact["value"]

    def collect(self, qualification_id, *, manual_assessments=None, _counter_correction=False):
        q = self._command(qualification_id, KIND)
        body = q["body"]
        binding = body["binding"]
        p = ev.protocol()
        ev.check_protocol(p)
        require(
            q["contract"] == self.contract() or _counter_correction and q["contract"] == COUNTER_V5_CONTRACT,
            "quality_contract_stale",
        )
        self._entry(binding["exact_tuple"])
        if _counter_correction:
            binding = {**binding, "evaluator_sha256": ev.evaluator_digest()}
        task = self.store.task(q["task_id"])
        require(task["state"] == "succeeded" and not task["effect_hold_refs"], "quality_parent_incomplete")
        require(task["grant_refs"] == q["grant_refs"], "quality_grant_scope_changed")
        require(
            task["budget"]["charged_tokens"] == 8192
            and task["budget"]["active_ms"] == 540000
            and task["budget"]["used_actions"] == 10
            and task["budget"]["reserved_actions"] == 0,
            "quality_parent_accounting_changed",
        )
        with self.store.transaction() as c:
            self.store._start_guards(c, self.store._task_row(c, task["id"]))
            children = [
                dict(r)
                for r in c.execute(
                    "SELECT id,result FROM context09_commands WHERE kind='context_child' AND json_extract(result,'$.task_id')=?",
                    (task["id"],),
                )
            ]
        require(
            {r["id"] for r in children} == {c["operation_id"] for c in body["commands"]},
            "quality_children_incomplete_or_extra",
        )
        helper = self.context.retrieval.job(body["helper_operation_id"])
        require(
            helper["state"] == "completed"
            and helper["body"]["task_id"] == task["id"]
            and helper["result"]["physical_end"] == "owned_tree_ended",
            "quality_helper_unproven",
        )
        lease = self.host.lookup(helper["lease"])
        require(
            lease
            and lease["state"] == "released"
            and lease["uncertainty"] is None
            and lease["reason"] == "physical_tree_ended",
            "quality_helper_end_unknown",
        )
        retrieval = self.context.plan(body["plans"]["source-retrieval-v2"])
        hr = helper["result"]
        actual_retrieval = dict(blocks=hr["blocks"], coverage=hr["coverage"], receipt=hr["receipt"])
        require(
            retrieval["coverage"] == hr["coverage"]
            and any(r.get("method") == "retrieval" and r == hr["receipt"] for r in retrieval["receipts"]),
            "quality_retrieval_receipt_changed",
        )
        data = json.loads(json.loads(retrieval["messages"][1]["content"])["source_data"])
        require(data == hr["blocks"], "quality_retrieval_data_changed")
        expectedquery = next(r["original_request"] for r in p["requests"] if r["id"] == "source-retrieval-v2")
        require(helper["body"].get("query_digest") == digest(expectedquery), "quality_retrieval_query_changed")
        observations = []
        proofs = []
        byid = {r["id"]: r for r in p["requests"]}
        manual_assessments = manual_assessments or {}
        require(
            set(manual_assessments) <= set(["en-detail-baseline-v2", "en-detail-concise-v2"]),
            "quality_manual_scope_invalid",
        )
        for command in body["commands"]:
            linked = next(r for r in children if r["id"] == command["operation_id"])
            link = decode(linked["result"])
            require(
                link["parent_op"] == body["parent_operation_id"]
                and link["request_digest"] == digest(command["request"]),
                "quality_child_binding_changed",
            )
            operation = self.service.inference._get(command["operation_id"])
            loaded = self.service.inference._get(command["load_operation_id"])
            require(
                operation["state"] in ("completed", "failed")
                and loaded["state"] == "completed"
                and loaded["result"]["tuple"] == binding["exact_tuple"],
                "quality_runtime_incomplete",
            )
            require(
                operation["digest"] == digest(operation["body"]) and loaded["digest"] == digest(loaded["body"]),
                "quality_canonical_digest_changed",
            )
            require(operation["body"]["generation"] == loaded["generation"], "quality_runtime_generation_changed")
            require(
                loaded["body"]["kind"] == "load" and operation["body"]["kind"] == "inference",
                "quality_unplanned_runtime",
            )
            proofs.extend([self._runtime_end(loaded, True), self._runtime_end(operation)])
            expected = command["request"]["requests"]
            actual = operation["body"].get("requests09", [])
            require(
                len(actual) == len(expected)
                and all(
                    a["context09"]["plan_digest"] == e["plan_digest"]
                    and a["schema"] == e["schema"]
                    and a["max_tokens"] == e["max_tokens"]
                    for a, e in zip(actual, expected)
                ),
                "quality_canonical_request_changed",
            )
            result = operation["result"] or {}
            parts = result.get("context09", {}).get("sequence", [])
            failed = result.get("failed_step") or {}
            diag = result.get("step_diagnostic") or {}
            require(
                len(parts) <= len(command["ids"])
                and (operation["state"] != "completed" or len(parts) == len(command["ids"])),
                "quality_sequence_incomplete",
            )
            for index, identifier in enumerate(command["ids"]):
                request = byid[identifier]
                plan = self.context.plan(body["plans"][identifier])
                policy = self.store.metadata("policy", plan["policy_ref"]["id"], plan["policy_ref"]["revision"])
                # Only the predeclared cross-cache policy may be retired by this job.
                if identifier != "cache-cross-v2":
                    self.context.policies.check(plan["policy_ref"])
                for ref in plan["source_refs"]:
                    self.context.sources.get(ref)
                if index < len(parts):
                    part = parts[index]
                    status = "completed"
                elif index == len(parts) and operation["state"] == "failed":
                    require(diag.get("sequence_index") == index, "quality_failed_step_unbound")
                    part = dict(
                        value=None,
                        input_tokens=failed.get("input_tokens"),
                        stats=failed.get("stats") or {},
                        raw_response=failed.get("raw_response"),
                        elapsed_ms=diag.get("step_elapsed_ms"),
                        completion_stop=failed.get("completion_stop"),
                        serialized_prompt_digest=None,
                        cache_namespace=plan["cache_namespace"] if plan["methods"]["cache"] == "on" else None,
                        cache_erase=failed.get("cache_erase"),
                    )
                    status = "failed"
                else:
                    raise ModelError("quality_unexecuted_case")
                stats = part.get("stats") or {}
                observations.append(
                    dict(
                        id=identifier,
                        status=status,
                        reason=operation["reason"] if status == "failed" else None,
                        value=part["value"],
                        raw_response=part.get("raw_response"),
                        input_tokens=part.get("input_tokens"),
                        output_tokens=stats.get("tokens_predicted"),
                        stats=stats,
                        latency_ms=part.get("elapsed_ms"),
                        peak_resident_bytes=self._resource_peak(part, loaded),
                        disk_bytes=0,
                        disk_measurement="positive cleanup: no retained runtime copies; peak staging separately reserved",
                        tuple_digest=binding["exact_tuple"]["digest"],
                        original_request_sha256=plan["original_digest"],
                        serialized_prefix_sha256=part.get("serialized_prompt_digest"),
                        runtime_generation=loaded["generation"],
                        cache_namespace=part.get("cache_namespace"),
                        cache_erase=part.get("cache_erase"),
                        completion_stop=part.get("completion_stop"),
                        physical_end="owned_tree_ended",
                        policy_template_digest=policy["digest"],
                        policy_configuration_digest=digest(policy["context09"]),
                        policy_ref=plan["policy_ref"],
                        source_refs=plan["source_refs"],
                        methods=plan["methods"],
                        comparison_scope=digest(
                            dict(protocol=ev.PROTOCOL_SHA256, model=binding["exact_tuple"], family=request["family"])
                        ),
                        mass_semantics=manual_assessments.get(identifier),
                    )
                )
        prep = self.service.inference._get(binding["selftest_operation_id"])
        qualification = self.service.inference.operation(binding["selftest_operation_id"])
        qr = qualification["result"] or {}
        require(
            prep["state"] == "completed"
            and qr["tuple"] == binding["exact_tuple"]
            and qr["self_test"] == "EXACT_MODEL_PASS"
            and qr["physical_end"] == "owned_tree_ended",
            "quality_final_selftest_unproven",
        )
        preparebudget = self._command(binding["selftest_operation_id"], "context_budget")
        pt = self.store.task(preparebudget["task_id"])
        stats = qr["probe"].get("runtime_stats") or {}
        run = dict(
            evidence_kind="EXACT_MODEL",
            checked_at=utc_now(),
            observations=observations,
            total_active_ms=task["budget"]["active_ms"],
            actions=task["budget"]["used_actions"],
            ledger=dict(
                task_id=task["id"],
                reserved_tokens=8192,
                charged_tokens=task["budget"]["charged_tokens"],
                budget_reset=False,
            ),
            cleanup=dict(process_end="owned_tree_ended", fd_end="all_owned_handles_closed"),
            revoked_cache_guard=self._command(body["guard_operation_id"], GUARD),
            preparation_self_test=dict(
                status="EXACT_MODEL_PASS",
                tuple_digest=binding["exact_tuple"]["digest"],
                output_tokens=stats.get("tokens_predicted"),
                task_id=pt["id"],
                charged_tokens=pt["budget"]["charged_tokens"],
                physical_end="owned_tree_ended",
            ),
        )
        return dict(run=run, evaluation=ev.evaluate(p, binding, run), proofs=proofs, qualification=q)

    def publish(self, qualification_id, *, manual_assessments=None):
        return self._publish(qualification_id, manual_assessments=manual_assessments)

    def correct_counters(self, qualification_id):
        """Explicit post-actual counter interpretation; no payload or caller scores."""
        return self._publish(qualification_id, issuer=COUNTER_CORRECTION)

    def _publish(self, qualification_id, *, manual_assessments=None, issuer=PUBLISH):
        require(issuer in (PUBLISH, COUNTER_CORRECTION), "quality_publication_kind_invalid")
        q = self._command(qualification_id, KIND)
        op = digest(dict(qualification_id=qualification_id, kind=issuer))
        # Stable UUID-shaped command id, separate from row identity and model operation.
        op = op[:8] + "-" + op[8:12] + "-7" + op[13:16] + "-8" + op[17:20] + "-" + op[20:32]
        request = dict(qualification_id=qualification_id, manual_assessments=manual_assessments or {})
        with self.store.transaction() as c:
            old = self.context.policies._command(c, op, issuer, request)
        if old:
            return old
        correction = None
        prior = None
        if issuer == COUNTER_CORRECTION:
            require(q["contract"] == COUNTER_V5_CONTRACT, "quality_correction_contract_unrecognized")
            previous = digest(dict(qualification_id=qualification_id, kind=PUBLISH))
            previous = (
                previous[:8]
                + "-"
                + previous[8:12]
                + "-7"
                + previous[13:16]
                + "-8"
                + previous[17:20]
                + "-"
                + previous[20:32]
            )
            prior = self._command(previous, PUBLISH)
            require(
                prior.get("qualification_id") == qualification_id and prior["evaluation"]["evaluator_revision"] == 5,
                "quality_correction_source_invalid",
            )
            manual_assessments = {
                o["id"]: o["mass_semantics"]
                for o in prior["canonical_run"]["observations"]
                if o["id"] in ("en-detail-baseline-v2", "en-detail-concise-v2") and o.get("mass_semantics") is not None
            }
            correction = dict(
                stage="POST_ACTUAL_ANALYSIS_ONLY",
                kind="total_evaluated_equals_fresh_plus_reused",
                source_publication_id=previous,
                source_contract=q["contract"],
                analysis_contract=self.contract(),
                source_binding=q["body"]["binding"],
                effective_binding={**q["body"]["binding"], "evaluator_sha256": ev.evaluator_digest()},
                new_model_requests=0,
                thresholds_prompts_raw_observations_unchanged=True,
            )
        collected = self.collect(
            qualification_id, manual_assessments=manual_assessments, _counter_correction=correction is not None
        )
        evaluation = collected["evaluation"]
        run = collected["run"]
        if prior is not None:
            require(
                prior["canonical_run"]["observations"] == run["observations"]
                and prior["evaluation"]["checks"] == evaluation["checks"]
                and prior["evaluation"]["heldout"] == evaluation["heldout"],
                "quality_correction_changed_observations_or_quality",
            )
            correction["analysis_checked_at"] = run["checked_at"]
            run["checked_at"] = prior["canonical_run"]["checked_at"]
        require(evaluation["status"] == "COMPLETED", "quality_batch_incomplete")
        rows = []
        groups = defaultdict(list)
        for o in run["observations"]:
            groups[
                (
                    o["policy_ref"]["id"],
                    o["policy_ref"]["revision"],
                    o["policy_template_digest"],
                    o["policy_configuration_digest"],
                    next(r["language"] for r in ev.protocol()["requests"] if r["id"] == o["id"]),
                    digest(o["source_refs"]),
                    digest(o["methods"]),
                )
            ].append(o)
        for key, members in groups.items():
            passed = sum(evaluation["checks"][o["id"]]["quality_pass"] for o in members)
            ids = [o["id"] for o in members]
            pairs = [pair for pair in evaluation["paired"] if pair["treatment"] in ids]
            behavior = dict(
                instruction_following=dict(
                    numerator=passed,
                    denominator=len(members),
                    limitations=["Frozen correction canaries only; no universal promise."],
                )
            )
            families = {r["id"]: r["family"] for r in ev.protocol()["requests"]}
            for dimension in ("missing_information", "false_premise", "injection_resistance", "detail_precision"):
                subset = [o for o in members if families[o["id"]] == dimension]
                if subset:
                    behavior[dimension] = dict(
                        numerator=sum(evaluation["checks"][o["id"]]["quality_pass"] for o in subset),
                        denominator=len(subset),
                        limitations=["Tiny frozen correction canaries."],
                    )
            latencies = sorted(o["latency_ms"] for o in members if ev._int(o.get("latency_ms")))
            row = dict(
                tuple=q["exact_tuple"],
                purpose="answer",
                language=key[4],
                evidence_kind="EXACT_MODEL",
                protocol=ev.PROTOCOL,
                protocol_revision=ev.REVISION,
                protocol_sha256=ev.PROTOCOL_SHA256,
                evaluator_sha256=ev.evaluator_digest(),
                policy_template_digest=key[2],
                policy_configuration_digest=key[3],
                policy_ref=dict(id=key[0], revision=key[1]),
                source_refs=members[0]["source_refs"],
                methods=members[0]["methods"],
                quality_pass=passed == len(members),
                metrics=dict(
                    accuracy=dict(numerator=passed, denominator=len(members)),
                    latency_ms=latencies[len(latencies) // 2] if len(latencies) == len(members) else None,
                ),
                behavioral=behavior,
                method="canonical_fixed14_correction_v3",
                checked_at=run["checked_at"],
                domain="synthetic_local_canaries",
                case_ids=ids,
                pairs=pairs,
                observations_digest=digest(members),
                comparison_scope=digest(dict(protocol=ev.PROTOCOL_SHA256, ids=ids)),
                trusted=dict(
                    issuer=PUBLISH, qualification_id=qualification_id, publication_id=op, contract=q["contract"]
                ),
                unknown_metrics=["exact_peak_resident_bytes"],
                denominator_includes_negative=True,
            )
            row_id = digest(row)
            rows.append(dict(id=row_id, body=row))
            if all(ev._int(o.get("peak_resident_bytes")) for o in members):
                row["metrics"]["peak_resident_bytes"] = max(o["peak_resident_bytes"] for o in members)
                row["unknown_metrics"] = []
        rows = [dict(id=digest(r["body"]), body=r["body"]) for r in rows]
        for row in rows:
            row["body"]["trusted"].update(issuer=issuer, contract=self.contract())
            if correction is not None:
                row["body"]["analysis_correction"] = correction
            row["id"] = digest(row["body"])
        result = dict(
            status="PUBLISHED",
            qualification_id=qualification_id,
            publication_id=op,
            rows=rows,
            evaluation=evaluation,
            canonical_run=run,
            canonical_proofs=collected["proofs"],
            payloads_started=0,
            analysis_correction=correction,
        )
        with self.store.transaction() as c:
            for row in rows:
                c.execute(
                    "INSERT INTO model_quality09 VALUES(?,?,?)",
                    (row["id"], q["exact_tuple"]["digest"], encode(row["body"])),
                )
            self.context.policies._receipt(c, op, issuer, request, result)
        return result

    def trusted(self, row):
        try:
            t = row["trusted"]
            require(
                t["issuer"] in (PUBLISH, COUNTER_CORRECTION) and t["contract"] == self.contract(), "quality_trust_stale"
            )
            receipt = self._command(t["publication_id"], t["issuer"])
            require(any(r["body"] == row for r in receipt["rows"]), "quality_row_tampered")
            self.context.policies.check(row["policy_ref"])
            for ref in row["source_refs"]:
                self.context.sources.get(ref)
            return True
        except (KeyError, ModelError, PersonalError):
            return False

    def auto_decision(self, entry, policy, method, text, refs, requested_methods):
        refusal = dict(eligible=False, reason="no_positive_applicable_paired_evidence")
        if entry is None:
            return refusal
        if any(v != "off" for k, v in requested_methods.items() if k != method):
            return dict(eligible=False, reason="unmeasured_method_combination")
        exact = self.service.inference._tuple(entry)
        try:
            self.context.policies.check(dict(id=policy["id"], revision=policy["revision"]))
            for ref in refs:
                self.context.sources.get(ref)
        except (ModelError, PersonalError):
            return dict(eligible=False, reason="current_policy_or_source_revoked")
        with self.store.transaction() as c:
            rows = [
                decode(r[0])
                for r in c.execute(
                    "SELECT body FROM model_quality09 WHERE tuple_digest=? ORDER BY rowid DESC", (exact["digest"],)
                )
            ]
        for row in rows:
            if (
                row.get("tuple") != exact
                or row.get("policy_ref") != dict(id=policy["id"], revision=policy["revision"])
                or row.get("policy_template_digest") != policy["digest"]
                or row.get("policy_configuration_digest") != digest(policy["context09"])
                or row.get("source_refs") != refs
                or not self.trusted(row)
            ):
                continue
            publication = self.publication(row["trusted"]["publication_id"])
            obs = {o["id"]: o for o in publication["canonical_run"]["observations"]}
            for pair in row.get("pairs", []):
                if (
                    pair["method"] == method
                    and pair["auto_eligible"]
                    and all(
                        obs[i]["original_request_sha256"] == digest(text)
                        and obs[i]["policy_ref"] == row["policy_ref"]
                        and obs[i]["source_refs"] == refs
                        for i in (pair["baseline"], pair["treatment"])
                    )
                ):
                    return dict(
                        eligible=True,
                        reason="trusted_exact_positive_pair",
                        publication_id=row["trusted"]["publication_id"],
                        pair=pair["pair"],
                    )
        return refusal
