"""Local deterministic routing over the existing catalog, assessment and evidence.

Recommendations are explanations, never resource admission or permission grants.
"""

from __future__ import annotations

from fractions import Fraction
import json
import re
from typing import Any

from .database import decode, encode
from .errors import PersonalError
from .model_assessment import assessment
from .model_catalog import ModelError
from .task_tools import numbers
from .validation import digest
from .context_eval import REVISION as CORRECTION_REVISION, PROTOCOL_SHA256 as CORRECTION_SHA256

EVAL_PROTOCOL = "eval09-v2"
EVAL_REVISION = 2
EVAL_SHA256 = "f13fbb7ef1bf78d1a7c14de130cc8ff67986f97b8fc83955725bdfff788eb6d6"
PRIORITIES = ("balanced", "quality", "speed", "memory")
BEHAVIOR_DIMENSIONS = (
    "instruction_following",
    "answer_restrictions",
    "missing_information",
    "false_premise",
    "injection_resistance",
    "detail_precision",
)


def deterministic(text: str) -> list[int] | None:
    try:
        return numbers(text.encode())
    except PersonalError:
        pass
    match = re.fullmatch(
        r"\s*(?:(?:What is|Сколько будет|Вычисли|Посчитай)\s+)?(-?\d{1,7})\s*\+\s*(-?\d{1,7})[?=.\s]*",
        text,
        re.IGNORECASE,
    )
    if match:
        try:
            return numbers(json.dumps([int(match[1]), int(match[2])]).encode())
        except PersonalError:
            return None
    words = dict(zero=0, one=1, two=2, three=3, four=4, five=5, six=6, seven=7, eight=8, nine=9, ten=10)
    match = re.fullmatch(
        r"\s*(?:What is\s+)?([a-z]+)\s+plus\s+([a-z]+)\?\s*(?:Reply briefly\.)?\s*", text, re.IGNORECASE
    )
    if match and match[1].lower() in words and match[2].lower() in words:
        return [words[match[1].lower()], words[match[2].lower()]]
    return None


def _nonnegative_int(value: Any) -> bool:
    return type(value) is int and 0 <= value <= 9007199254740991


def _applicable(row: dict, exact: dict, rules: dict, purpose: str, language: str) -> bool:
    return (
        row.get("tuple") == exact
        and row.get("purpose") == purpose
        and row.get("language") == language
        and row.get("evidence_kind") == "EXACT_MODEL"
        and row.get("protocol") == EVAL_PROTOCOL
        and (row.get("protocol_revision"), row.get("protocol_sha256"))
        in ((EVAL_REVISION, EVAL_SHA256), (CORRECTION_REVISION, CORRECTION_SHA256))
        and row.get("policy_template_digest") == rules["digest"]
        and row.get("policy_configuration_digest") == digest(rules["context09"])
        and (
            row.get("protocol_revision") != CORRECTION_REVISION
            or (
                row.get("policy_ref") == dict(id=rules["id"], revision=rules["revision"])
                and row.get("source_refs") == rules["context09"]["sources"]
                and all(v == "off" for v in row.get("methods", {}).values())
            )
        )
    )


def _behavioral(entry: dict, rows: list[dict], applicable: list[dict], *, purpose: str, language: str) -> dict:
    dimensions = {
        name: dict(state="unknown", result=None, reason="no_applicable_dimension_evidence")
        for name in BEHAVIOR_DIMENSIONS
    }
    declared = [
        r
        for r in rows
        if r.get("evidence_kind") == "PUBLISHER_DECLARED"
        and r.get("reference") == dict(id=entry["id"], revision=entry["revision"])
        and r.get("language") == language
        and r.get("purpose") == purpose
    ]
    for state, candidates in (("declared", declared), ("measured", applicable)):
        for row in candidates:
            raw = row.get("behavioral", {})
            if not isinstance(raw, dict):
                continue
            # A label without its method/date/configuration/scope is unknown;
            # generic chat/text-generation declarations are not behavior tests.
            method, checked = row.get("method"), row.get("checked_at")
            if (
                not isinstance(method, str)
                or not method
                or len(method) > 256
                or not isinstance(checked, str)
                or len(checked) > 64
            ):
                continue
            for name in BEHAVIOR_DIMENSIONS:
                value = raw.get(name)
                if not isinstance(value, dict):
                    continue
                if state == "measured":
                    numerator, denominator = value.get("numerator"), value.get("denominator")
                    if not (
                        _nonnegative_int(numerator)
                        and _nonnegative_int(denominator)
                        and 0 < denominator
                        and numerator <= denominator
                    ):
                        continue
                    result = dict(numerator=numerator, denominator=denominator)
                else:
                    statement = value.get("statement")
                    if not isinstance(statement, str) or not statement or len(statement) > 1024:
                        continue
                    result = dict(statement=statement)
                limitations = value.get("limitations", [])
                if (
                    not isinstance(limitations, list)
                    or len(limitations) > 8
                    or any(not isinstance(v, str) or len(v) > 256 for v in limitations)
                ):
                    continue
                dimensions[name] = dict(
                    state=state,
                    result=result,
                    method=method,
                    checked_at=checked,
                    language=language,
                    domain=str(row.get("domain", purpose))[:128],
                    configuration_digest=row.get("policy_configuration_digest"),
                    protocol=row.get("protocol"),
                    limitations=limitations,
                )
    return dict(
        schema_version=1,
        dimensions=dimensions,
        permission_effect="none",
        notice="Scoped observations/declarations; not an absolute promise or tool permission.",
    )


def _priority_basis(candidate: dict, priority: str) -> dict:
    quality = candidate["assessment"]["quality"] or {}
    metrics = quality.get("metrics", {})
    if not isinstance(metrics, dict):
        metrics = {}
    if priority == "quality":
        accuracy = metrics.get("accuracy", {})
        if isinstance(accuracy, dict):
            numerator, denominator = accuracy.get("numerator"), accuracy.get("denominator")
            if (
                _nonnegative_int(numerator)
                and _nonnegative_int(denominator)
                and 0 < denominator
                and numerator <= denominator
            ):
                return dict(
                    state="measured",
                    metric="accuracy",
                    numerator=numerator,
                    denominator=denominator,
                    protocol=quality["protocol"],
                    method=quality.get("method"),
                    comparable_scope=quality.get("comparison_scope"),
                )
    if priority == "speed" and _nonnegative_int(metrics.get("latency_ms")):
        return dict(
            state="measured",
            metric="latency_ms",
            value=metrics["latency_ms"],
            unit="milliseconds",
            protocol=quality["protocol"],
            method=quality.get("method"),
            comparable_scope=quality.get("comparison_scope"),
        )
    if priority == "memory":
        if _nonnegative_int(metrics.get("peak_resident_bytes")):
            return dict(
                state="measured",
                metric="peak_resident_bytes",
                value=metrics["peak_resident_bytes"],
                unit="bytes",
                protocol=quality["protocol"],
                method=quality.get("method"),
                comparable_scope=quality.get("comparison_scope"),
            )
        demand = candidate["resource_assessment"].get("resource_demand")
        if demand:
            return dict(
                state="estimated",
                metric="conservative_memory_demand",
                unit="bytes",
                value=sum(demand[k] for k in ("resident_bytes", "scratch_bytes", "loading_bytes", "tool_bytes")),
                method="existing_host_demand_sum",
                comparable_scope="conservative_host_demand_v1",
            )
    return dict(state="unknown", metric=priority, value=None, reason="no_applicable_comparable_measurement")


def _sort_key(candidate: dict, priority: str, scopes: set) -> tuple:
    basis = candidate["priority_basis"]
    # A numeric value is compared only within one declared measurement scope.
    # Unknown is a separate sort category; it is never converted into zero.
    measured = basis["state"] == "measured" and basis.get("comparable_scope") is not None and len(scopes) == 1
    estimated = priority == "memory" and basis["state"] == "estimated" and scopes == {"conservative_host_demand_v1"}
    rank = (0, None)
    if measured or estimated:
        value = -Fraction(basis["numerator"], basis["denominator"]) if priority == "quality" else basis["value"]
        rank = (0 if measured else 1, value)
    else:
        rank = (2, None)
    return (
        not candidate["eligible"],
        candidate["assessment"]["state"] != "measured",
        rank,
        candidate["reference"]["id"],
        candidate["reference"]["revision"],
    )


class ContextRouter:
    def __init__(self, service: Any):
        self.service, self.store, self.cache = service, service.store, {}

    def _runtime_qualified(self, exact: dict | None, evidence: list[dict]) -> bool:
        """Interpret the runtime evidence boundary; production accepts genuine evidence only."""
        return exact is not None and any(
            row.get("tuple") == exact
            and row.get("self_test") == "EXACT_MODEL_PASS"
            and row.get("physical_end") == "owned_tree_ended"
            for row in evidence
        )

    def _runtime_evidence(self, conn: Any) -> list[dict]:
        return [decode(row[0]) for row in conn.execute("SELECT body FROM runtime07_evidence")]

    def recommendations(
        self,
        *,
        purpose: str = "answer",
        language: str = "en",
        manual: dict | None = None,
        required_capabilities: list[str] | None = None,
        privacy: str = "local_only",
        priority: str | None = None,
        behavior_filter: str = "all",
    ) -> dict:
        if (
            purpose not in ("answer", "file", "arithmetic")
            or language not in ("ru", "en")
            or behavior_filter not in ("all", "measured", "declared", "unknown")
        ):
            raise ModelError("routing_request_invalid")
        rules = self.service.context.policies.active(role="tool" if purpose == "file" else "assistant")
        priority = priority or rules["context09"].get("priority", "balanced")
        if priority not in PRIORITIES:
            raise ModelError("routing_request_invalid")
        required = ["text-generation"] if required_capabilities is None else required_capabilities
        request = dict(purpose=purpose, language=language, required_capabilities=required, privacy=privacy)
        if manual is not None:
            from .validation import validate

            validate("revision_ref", manual)
        catalog, mode = self.service.models.catalog.current(), self.service.host.execution_profile()
        with self.store.transaction() as conn:
            evidence = [decode(r[0]) for r in conn.execute("SELECT body FROM model_quality09 ORDER BY rowid")]
            installed = {r[0] for r in conn.execute("SELECT bundle FROM model_installations WHERE state='verified'")}
            runtime = self._runtime_evidence(conn)
        try:
            self.service.context.policies.check(dict(id=rules["id"], revision=rules["revision"]))
            policy_current = True
            policy_error = None
        except (PersonalError, ModelError) as exc:
            policy_current = False
            policy_error = str(exc.code)
        candidates = []
        for entry in self.service.models.catalog.usable_entries():
            exact = self.service.inference._tuple(entry) if entry["technical"] else None
            qualified = self._runtime_qualified(exact, runtime)
            shared = assessment(self.service.host, entry, request=request, runtime_qualified=qualified)
            applicable = [
                e
                for e in evidence
                if exact is not None
                and _applicable(e, exact, rules, purpose, language)
                and (e.get("protocol_revision") != CORRECTION_REVISION or self.service.context.quality.trusted(e))
            ]
            quality = applicable[-1] if applicable else None
            behavior = _behavioral(entry, evidence, applicable, purpose=purpose, language=language)
            reasons = []
            if not mode["selected"] or mode["mode"] != "native_admission_monitoring":
                reasons.append("execution_profile_unavailable")
            if not policy_current:
                reasons.append(
                    "policy_role_incompatible_requires_new_revision"
                    if policy_error == "policy_role_incompatible_requires_new_revision"
                    else "effective_policy_revoked"
                )
            if shared["static_compatibility"] != "compatible":
                reasons.append(
                    "profile_unsupported"
                    if shared["static_compatibility"] == "unsupported"
                    else "profile_compatibility_unknown"
                )
            if shared["configured_cap_fit"] != "fits":
                reasons.append(
                    "configured_cap_exceeded"
                    if shared["configured_cap_fit"] == "exceeds_cap"
                    else "configured_cap_unknown"
                )
            if shared.get("capability_fit") != "fits":
                reasons.extend(r for r in shared["reason_codes"] if r.startswith("missing_capability:"))
                reasons.append("required_capabilities_unavailable")
            if shared.get("privacy_fit") != "fits":
                reasons.append("privacy_mode_unsupported")
            if entry["technical"] is None:
                reasons.append("profile_information_only")
            else:
                try:
                    self.service.inference._check(entry, files=False)
                except ModelError as exc:
                    reasons.append(exc.code)
                if entry["technical"]["bundle_sha256"] not in installed:
                    reasons.append("verified_bundle_unavailable")
                if not qualified:
                    reasons.append("exact_profile_self_test_required")
            hard_reasons = list(dict.fromkeys(reasons))
            manual_this = manual == dict(id=entry["id"], revision=entry["revision"])
            quality_pass = bool(quality and quality.get("quality_pass") is True)
            if not hard_reasons and not quality_pass and not manual_this:
                reasons.append("quality_evidence_unknown" if quality is None else "quality_threshold_failed")
            if behavior_filter != "all" and not any(
                v["state"] == behavior_filter for v in behavior["dimensions"].values()
            ):
                reasons.append("behavior_filter_no_match")
            unqualified = bool(hard_reasons) and all(
                r in ("verified_bundle_unavailable", "exact_profile_self_test_required") for r in hard_reasons
            )
            candidate = dict(
                reference=dict(id=entry["id"], revision=entry["revision"]),
                name=entry["name"],
                eligible=not reasons,
                compatibility="unqualified" if unqualified else "unsupported" if hard_reasons else "compatible",
                reason_codes=list(dict.fromkeys(reasons)),
                preparation_recommended=entry["technical"] is not None,
                runtime_qualified=qualified,
                resource_assessment=shared,
                temporary_availability=shared["temporary_availability"],
                assessment=dict(
                    state="measured" if quality else "unknown",
                    quality=quality,
                    declared=entry.get("declared_capabilities", []),
                    behavioral=behavior,
                    experimental=manual_this and not quality_pass,
                ),
                tuple=exact,
            )
            candidate["priority_basis"] = _priority_basis(candidate, priority)
            candidates.append(candidate)

        # Current assessment includes relevant policy/cap/hardware/availability;
        # volatile sampled_at/age fields are removed from the cache fingerprint.
        def stable(value: Any) -> Any:
            if isinstance(value, dict):
                return {k: stable(v) for k, v in value.items() if k not in ("sampled_at", "age_seconds")}
            if isinstance(value, list):
                return [stable(v) for v in value]
            return value

        key = digest(
            dict(
                catalog=catalog["digest"],
                rules=rules,
                policy_current=policy_current,
                mode=mode,
                quality=evidence,
                installed=sorted(installed),
                runtime=runtime,
                request=request,
                priority=priority,
                behavior_filter=behavior_filter,
                manual=manual,
                candidates=stable(candidates),
            )
        )
        if key in self.cache:
            return decode(self.cache[key])
        scopes = {
            c["priority_basis"].get("comparable_scope")
            for c in candidates
            if c["eligible"] and c["priority_basis"]["state"] != "unknown"
        }
        candidates.sort(key=lambda candidate: _sort_key(candidate, priority, scopes))
        eligible = [c for c in candidates if c["eligible"]]
        selected = (
            next((c for c in eligible if c["reference"] == manual), None)
            if manual
            else (eligible[0] if eligible else None)
        )
        result = dict(
            schema_version=2,
            policy_ref=dict(id=rules["id"], revision=rules["revision"]),
            catalog_revision=catalog["catalog_revision"],
            purpose=purpose,
            language=language,
            required_capabilities=required,
            privacy=privacy,
            priority=priority,
            behavior_filter=behavior_filter,
            selected=selected,
            alternatives=[c for c in candidates if c is not selected],
            recommendation_kind="catalogue_preparation_separate_from_runtime_eligibility",
            temporary_availability=selected["temporary_availability"] if selected else "unknown",
            reason="explicit_manual_choice"
            if selected and manual
            else "stable_rule_choice"
            if selected
            else "no_eligible_installed_profile",
            method="hard_constraints_then_applicable_exact_evidence_then_scoped_priority_then_stable_identity_v2",
            superiority_claim=False,
            eval_protocol=EVAL_PROTOCOL,
            cache_key=key,
            no_inference=True,
            no_download=True,
        )
        if len(self.cache) >= 128:
            self.cache.clear()
        self.cache[key] = encode(result)
        return result

    def select(self, rules: dict, text: str, options: dict, *, purpose: str = "answer") -> tuple[dict, dict]:
        selection = rules["context09"]["model_selection"]
        manual = options.get("model_ref") or (selection["reference"] if selection["choice"] == "manual" else None)
        result = self.recommendations(
            purpose=purpose, language="ru" if re.search("[А-Яа-я]", text) else "en", manual=manual
        )
        chosen = result["selected"]
        if not manual and selection["choice"] == "default":
            preferred = selection["reference"]
            chosen = next(
                (
                    c
                    for c in [result["selected"], *result["alternatives"]]
                    if c and c["reference"] == preferred and c["eligible"]
                ),
                None,
            )
            if chosen is None:
                raise ModelError("default_profile_ineligible")
            result = {
                **result,
                "selected": chosen,
                "alternatives": [
                    c for c in [result["selected"], *result["alternatives"]] if c and c["reference"] != preferred
                ],
                "reason": "explicit_default_policy_choice",
            }
        if chosen is None:
            raise ModelError("no_eligible_installed_profile")
        entry = self.service.models.catalog.entry(
            model_id=chosen["reference"]["id"], revision=chosen["reference"]["revision"]
        )
        return entry, result
