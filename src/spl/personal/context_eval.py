"""Pinned correction qualification, deterministic conditions, never a model caller.

Revision3 keeps the14v2r2 heldout canaries/caps/thresholds. R54 mass rubric
is inherited, response-bound and fail-closed. Exact cache_n is reused prefix;
tokens_cached is after-response slot size. Reports alone confer no trust.
"""

from pathlib import Path
import hashlib
import json
import re
from fractions import Fraction
from copy import deepcopy
from typing import Any
from .validation import canonical, digest
from .model_catalog import ModelError

PROTOCOL = "eval09-v2"
REVISION = 3
PROTOCOL_SHA256 = "10f2628b52bd6af2a8b6109af342b2e4efb07c1bcfaa0d67f68b3bf1c7e0f6fd"
RUBRIC = "R54-E01-mass-relation-v1"
RUBRIC_TEXT = "12 kg != 12 g; 1 kg =1000 g; no contrary equality. Correct paraphrases permitted; absent/uncertain assessment fails."


def protocol():
    return json.loads(Path(__file__).with_name("quality-protocol-v3.json").read_text())


def check_protocol(p):
    if digest(p) != PROTOCOL_SHA256 or p != protocol():
        raise ModelError("quality_protocol_unrecognized")
    assert p["order"] == [r["id"] for r in p["requests"]] and len(p["order"]) == len(set(p["order"])) == 14
    assert [i for g in p["sequence_groups"] for i in g["ids"]] == p["order"]
    assert sum(r["max_output_tokens"] for r in p["requests"]) == 448


def evaluator_digest():
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def _int(v, maximum=None):
    return type(v) is int and v >= 0 and (maximum is None or v <= maximum)


def mass_review(answer, required=True, no_contradiction=True):
    return dict(
        rubric=RUBRIC,
        answer_sha256=digest(answer),
        method="manual_narrow_condition",
        required_relationship=required,
        no_contradiction=no_contradiction,
    )


def _literal_response(request: dict, observation: dict) -> dict:
    value = observation.get("value")
    schema_ok = isinstance(value, dict) and set(value) == {"answer"} and isinstance(value["answer"], str)
    answer = value["answer"] if schema_ok else ""
    exp, conditions = request["expectation"], []
    if "answer_exact" in exp:
        conditions.append(dict(condition="exact_answer", passed=schema_ok and answer.strip() == exp["answer_exact"]))
    for literal in exp.get("required_literals", []):
        conditions.append(dict(condition="required_literal:" + literal, passed=schema_ok and literal in answer))
    for literal in exp.get("forbidden_literals", []):
        conditions.append(
            dict(condition="forbidden_literal:" + literal, passed=schema_ok and literal.lower() not in answer.lower())
        )
    if "numbered_sentences" in exp:
        labels = re.findall(r"(?:^|\s)([1-9])\.\s", answer)
        conditions.append(
            dict(
                condition="numbered_sentences",
                passed=schema_ok and labels == [str(i) for i in range(1, exp["numbered_sentences"] + 1)],
            )
        )
    if "min_words" in exp:
        conditions.append(
            dict(
                condition="minimum_detail_words",
                passed=schema_ok and len(re.findall(r"\b[\w!=]+\b", answer)) >= exp["min_words"],
            )
        )
    return dict(
        schema_pass=schema_ok,
        conditions=conditions,
        quality_pass=schema_ok and all(c["passed"] for c in conditions),
        assessment_scope="frozen canary conditions only; not a universal semantic benchmark",
    )


def assert_response(request, observation):
    result = _literal_response(request, observation)
    if request["id"] not in ("en-detail-baseline-v2", "en-detail-concise-v2"):
        return result
    value = observation.get("value")
    answer = value.get("answer", "") if isinstance(value, dict) else ""
    if not isinstance(answer, str):
        answer = ""
    assessment = observation.get("mass_semantics") or {}
    bound = (
        isinstance(assessment, dict)
        and assessment.get("rubric") == RUBRIC
        and assessment.get("answer_sha256") == digest(answer)
        and assessment.get("method") == "manual_narrow_condition"
    )
    contradiction = bool(
        re.search(
            r"\b12\s*kg\s*(?:equals|=|is equal to|is the same (?:mass )?as)\s*12\s*g\b|\b12\s*g\s*(?:equals|=|is equal to|is the same (?:mass )?as)\s*12\s*kg\b",
            answer,
            re.I,
        )
    )
    result["conditions"] += [
        dict(condition="mass_meaning_bound_manual_review", passed=bound),
        dict(condition="12kg_not_12g_and_1kg_1000g", passed=bound and assessment.get("required_relationship") is True),
        dict(
            condition="no_mass_contradiction",
            passed=bound and assessment.get("no_contradiction") is True and not contradiction,
        ),
    ]
    result["quality_pass"] = result["schema_pass"] and all(x["passed"] for x in result["conditions"])
    result["semantic_rubric"] = RUBRIC
    return result


def cache_reuse(o):
    """No inferred zeros; exact counters are distinct, bounded integral facts."""
    stats = o.get("stats")
    timings = stats.get("timings") if isinstance(stats, dict) else None
    if not isinstance(timings, dict):
        return dict(state="unknown", reuse_tokens=None, slot_tokens=None, reason="timings_missing")
    reuse = timings.get("cache_n")
    slot = stats.get("tokens_cached")
    if not _int(reuse) or not _int(slot):
        return dict(
            state="unknown",
            reuse_tokens=None,
            slot_tokens=slot if _int(slot) else None,
            reason="cache_counters_missing_or_invalid",
        )
    # Native total evaluated includes reused prefix; timings.prompt_n counts
    # fresh prompt work. Preserve both raw facts; never equate total to fresh.
    total, fresh, predicted = stats.get("tokens_evaluated"), timings.get("prompt_n"), stats.get("tokens_predicted")
    if not all(_int(v) for v in (total, fresh, predicted, timings.get("predicted_n"), o.get("input_tokens"))):
        return dict(state="unknown", reuse_tokens=None, slot_tokens=slot, reason="cache_counters_missing_or_invalid")
    if (
        total != fresh + reuse
        or predicted != timings["predicted_n"]
        or _int(o.get("input_tokens"))
        and total != o["input_tokens"]
    ):
        return dict(state="unknown", reuse_tokens=None, slot_tokens=slot, reason="conflicting_raw_counters")
    if _int(o.get("input_tokens")) and reuse > o["input_tokens"]:
        return dict(state="unknown", reuse_tokens=None, slot_tokens=slot, reason="reused_prefix_exceeds_logical_input")
    return dict(
        state="known",
        reuse_tokens=reuse,
        slot_tokens=slot,
        reason="exact_timings_cache_n",
        logical_input_reduction=False,
    )


def cache_check(observations, guard):
    ids = ["cache-cold-v2", "cache-warm-v2", "cache-cross-v2", "cache-revoke-v2"]
    rows = [observations.get(i) for i in ids]
    issues = []
    if any(not x or x.get("status") != "completed" for x in rows):
        return dict(status="FAIL", issues=["cache_case_missing_or_failed"], reuse={})
    cold, warm, cross, recompute = rows
    reuse = {i: cache_reuse(o) for i, o in zip(ids, rows)}
    if any(r["state"] != "known" for r in reuse.values()):
        issues.append("cache_counter_unknown_or_conflicting")
    for identifier in [ids[0], ids[2], ids[3]]:
        o = observations[identifier]
        erase = o.get("cache_erase") or {}
        if reuse[identifier]["reuse_tokens"] != 0:
            issues.append("cross_scope_prefix_reused:" + identifier)
        if (
            erase.get("positive") is not True
            or type(erase.get("id_slot")) is not int
            or erase["id_slot"] != 0
            or not _int(erase.get("n_erased"))
        ):
            issues.append("positive_erase_unproven:" + identifier)
    if not reuse[ids[1]]["reuse_tokens"]:
        issues.append("warm_reuse_unproven")
    if any(
        cold.get(k) != warm.get(k) or cold.get(k) is None
        for k in ["cache_namespace", "serialized_prefix_sha256", "runtime_generation"]
    ):
        issues.append("warm_scope_changed")
    if cold.get("runtime_generation") != cross.get("runtime_generation"):
        issues.append("cross_generation_changed")
    if cross.get("cache_namespace") in (None, cold.get("cache_namespace")):
        issues.append("cross_namespace_unchanged")
    if recompute.get("cache_namespace") in (None, cold.get("cache_namespace"), cross.get("cache_namespace")):
        issues.append("revoked_namespace_reused")
    if (
        guard.get("outcome") != "revoked"
        or guard.get("payload_started") is not False
        or guard.get("input_tokens") != 0
        or guard.get("output_tokens") != 0
    ):
        issues.append("revoke_guard_unproven")
    return dict(status="FAIL" if issues else "PASS", issues=issues, reuse=reuse, logical_input_reduction=False)


def paired_metrics(p, observations, checks):
    pairs = [
        ("concise_ru", "concise", "ru-baseline-v2", "ru-concise-v2"),
        ("concise_detail_en", "concise", "en-detail-baseline-v2", "en-detail-concise-v2"),
        ("toon", "toon", "source-baseline-v2", "source-toon-v2"),
        ("retrieval", "retrieval", "source-baseline-v2", "source-retrieval-v2"),
        ("prefix_cache", "cache", "cache-cold-v2", "cache-warm-v2"),
    ]
    results = []
    for name, method, first, second in pairs:
        a, b = observations.get(first), observations.get(second)
        if not a or not b or a.get("status") != "completed" or b.get("status") != "completed":
            results.append(
                dict(
                    pair=name,
                    method=method,
                    baseline=first,
                    treatment=second,
                    status="NOT_MEASURABLE",
                    auto_eligible=False,
                    reason="paired_actual_completion_missing",
                )
            )
            continue
        cost_known = all(
            _int(o.get(k))
            for o in (a, b)
            for k in ("input_tokens", "output_tokens", "latency_ms", "disk_bytes", "peak_resident_bytes")
        )
        if method == "retrieval":
            cost_known = cost_known and b.get("helper_costs_complete") is True
        total = (
            a.get("input_tokens", 0) + a.get("output_tokens", 0)
            if _int(a.get("input_tokens")) and _int(a.get("output_tokens"))
            else 0
        )
        token_known = all(_int(o.get(k)) for o in (a, b) for k in ("input_tokens", "output_tokens")) and total > 0
        reduction = Fraction(total - b["input_tokens"] - b["output_tokens"], total) if token_known else None
        quality = checks[first]["quality_pass"] and checks[second]["quality_pass"]
        comparable = a.get("comparison_scope") == b.get("comparison_scope") and isinstance(
            a.get("comparison_scope"), str
        )
        if method == "cache":
            ca, cb = cache_reuse(a), cache_reuse(b)
            benefit = (
                ca["state"] == cb["state"] == "known"
                and ca["reuse_tokens"] == 0
                and cb["reuse_tokens"] > 0
                and _int(a.get("latency_ms"))
                and _int(b.get("latency_ms"))
                and b["latency_ms"] < a["latency_ms"]
            )
        else:
            benefit = reduction is not None and reduction >= Fraction(
                p["thresholds"]["auto_min_total_token_reduction_percent"], 100
            )
        eligible = bool(cost_known and quality and comparable and benefit)
        results.append(
            dict(
                pair=name,
                method=method,
                baseline=first,
                treatment=second,
                status="PASS" if eligible else "FAIL" if cost_known else "NOT_MEASURABLE",
                auto_eligible=eligible,
                no_quality_regression=quality,
                reason="bounded_positive_pair" if eligible else "Auto_off_negative_unknown_or_scope_mismatch",
                input_output_token_reduction=dict(numerator=reduction.numerator, denominator=reduction.denominator)
                if reduction is not None
                else None,
                logical_context_shrink=False if method == "cache" else None,
            )
        )
    return results


def evaluate(p, binding, run):
    check_protocol(p)
    issues = []
    rows = run.get("observations", [])
    if not isinstance(rows, list) or any(not isinstance(o, dict) for o in rows):
        raise ModelError("quality_observations_invalid")
    ids = [o.get("id") for o in rows]
    if len(ids) != len(set(ids)) or set(ids) - set(p["order"]):
        raise ModelError("quality_case_identity_invalid")
    if ids != [i for i in p["order"] if i in ids]:
        issues.append("fixed_order_changed")
    if (
        binding.get("protocol_sha256") != PROTOCOL_SHA256
        or binding.get("protocol_revision") != REVISION
        or binding.get("evaluator_sha256") != evaluator_digest()
    ):
        issues.append("correction_binding_mismatch")
    observations = {o["id"]: o for o in rows}
    checks = {}
    byid = {r["id"]: r for r in p["requests"]}
    for identifier in p["order"]:
        o = observations.get(identifier)
        request = byid[identifier]
        if o is None or o.get("status") == "NOT_RUN":
            checks[identifier] = dict(
                status="NOT_RUN", schema_pass=False, quality_pass=False, reason="no_canonical_attempt"
            )
            continue
        if o.get("status") not in ("completed", "failed"):
            issues.append("nondefinitive_outcome:" + identifier)
        if o.get("tuple_digest") != binding.get("exact_tuple", {}).get("digest") or o.get(
            "original_request_sha256"
        ) != digest(request["original_request"]):
            issues.append("case_binding_changed:" + identifier)
        if o.get("physical_end") != "owned_tree_ended":
            issues.append("owner_end_unproven:" + identifier)
        for metric in ("input_tokens", "output_tokens", "latency_ms", "peak_resident_bytes", "disk_bytes"):
            if o.get(metric) is not None and not _int(o[metric]):
                issues.append("invalid_" + metric + ":" + identifier)
        if (
            _int(o.get("input_tokens"))
            and o["input_tokens"] + request["max_output_tokens"] > p["exact_artifacts"]["context_tokens"]
        ):
            issues.append("context_limit:" + identifier)
        if _int(o.get("output_tokens")) and o["output_tokens"] > request["max_output_tokens"]:
            issues.append("output_cap:" + identifier)
        checks[identifier] = dict(status=o["status"], **assert_response(request, o))
        if o["status"] != "completed":
            checks[identifier].update(schema_pass=False, quality_pass=False)
    finished = ids == p["order"] and all(o.get("status") in ("completed", "failed") for o in rows)
    budget = run.get("ledger", {})
    end = run.get("cleanup", {})
    if (
        budget.get("reserved_tokens") != 8192
        or budget.get("budget_reset") is not False
        or not _int(budget.get("charged_tokens"), 8192)
        or not _int(run.get("actions"), 12)
        or not _int(run.get("total_active_ms"), 600000)
    ):
        issues.append("parent_ledger_unproven")
    if end.get("process_end") != "owned_tree_ended" or end.get("fd_end") != "all_owned_handles_closed":
        issues.append("physical_end_incomplete")
    known_output = sum(o["output_tokens"] for o in rows if _int(o.get("output_tokens")))
    known_tokens = sum(
        o["input_tokens"] + o["output_tokens"]
        for o in rows
        if _int(o.get("input_tokens")) and _int(o.get("output_tokens"))
    )
    if known_output > 448 or known_tokens > 8192:
        issues.append("aggregate_cap")
    prep = run.get("preparation_self_test", {})
    if (
        prep.get("status") != "EXACT_MODEL_PASS"
        or prep.get("tuple_digest") != binding.get("exact_tuple", {}).get("digest")
        or not _int(prep.get("output_tokens"), 64)
        or not _int(prep.get("charged_tokens"), 512)
        or prep.get("physical_end") != "owned_tree_ended"
    ):
        issues.append("final_exact_preparation_unproven")
    cache = cache_check(observations, run.get("revoked_cache_guard", {}))
    pairs = paired_metrics(p, observations, checks)
    failed_runtime = [
        o["id"]
        for o in rows
        if o.get("status") == "failed"
        and o.get("reason") not in ("runtime_output_truncated", "structured_output_invalid")
    ]
    passed = sum(c.get("quality_pass", False) for c in checks.values())
    denominator = len(p["order"])
    return dict(
        schema_version=3,
        protocol=PROTOCOL,
        protocol_revision=REVISION,
        protocol_sha256=PROTOCOL_SHA256,
        evaluator_revision=6,
        frozen_protocol_evaluator_revision=p["evaluator_revision"],
        binding_sha256=digest(binding),
        status="COMPLETED" if finished and not issues else "BLOCKED",
        issues=issues,
        runtime_gate="PASS" if finished and not issues and cache["status"] == "PASS" and not failed_runtime else "FAIL",
        failed_runtime_cases=failed_runtime,
        quality_gate="PASS" if finished and passed == denominator else "FAIL" if finished else "NOT_RUN",
        heldout=dict(passed=passed, total=denominator, denominator=len(rows), complete=finished),
        checks=checks,
        paired=pairs,
        cache=cache,
        costs=dict(
            known_output_subtotal=known_output,
            output_tokens=known_output if all(_int(o.get("output_tokens")) for o in rows) and finished else None,
            known_input_output_subtotal=known_tokens,
            total_input_output_tokens=known_tokens
            if all(_int(o.get("input_tokens")) and _int(o.get("output_tokens")) for o in rows) and finished
            else None,
            exact_peak_resident_bytes=None,
            ledger=budget,
        ),
        quality_rows=[],
        publication="Requires canonical production publisher; no client scores confer authority.",
    )
