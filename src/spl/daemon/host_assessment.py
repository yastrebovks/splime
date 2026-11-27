"""Versioned resource preflight shared by future06/07/09. No model registry or download."""

from __future__ import annotations

import time
import hashlib
from functools import lru_cache
from pathlib import Path
import platform
import sys
from typing import Any

from spl.personal.validation import digest, timestamp, utc_now
from spl.personal.errors import ErrorCode, PersonalError
from .host_resources import HostAccess, memory, validate


@lru_cache(maxsize=1)
def native_runtime_digest() -> str:
    return hashlib.sha256(Path(sys.executable).resolve().read_bytes()).hexdigest()


def assess(host: HostAccess, value: dict[str, Any]) -> dict[str, Any]:
    value = validate("assessment_input", value)
    sample = host.sample(host.root)
    policy = host.policy()
    if value["policy_revision"] != policy["revision"]:
        raise PersonalError(ErrorCode.SUMMARY_CHANGED)
    profile = value["profile"]
    reasons: list[str] = []
    accelerator = sample["accelerator"].get(profile["required_accelerator"], "unknown")
    static = (
        "compatible" if accelerator == "supported" else "unsupported" if accelerator == "unsupported" else "unknown"
    )
    if (
        profile["backend"] != "native"
        or profile["modality"] != "tool"
        or profile["runtime_digest"] != native_runtime_digest()
        or profile["runtime_build"] != "cpython-" + platform.python_version()
    ):
        static = "unknown" if static != "unsupported" else static
        reasons.append("runtime_profile_not_qualified")
    if accelerator != "supported":
        reasons.append("accelerator_" + accelerator)
    estimate = value["estimate"]
    fit, available, wait_reason = "unknown", "unknown", None
    if value["hardware_id"] != sample["hardware_id"]:
        reasons.append("hardware_snapshot_changed")
    elif (
        estimate is None
        or estimate["kind"] == "unknown"
        or estimate["confidence"] == "unknown"
        or not estimate["evidence_refs"]
    ):
        reasons.append("estimate_evidence_missing")
    elif estimate["tuple_digest"] != digest(profile) or estimate["hardware_id"] != sample["hardware_id"]:
        reasons.append("estimate_scope_mismatch")
    elif timestamp(estimate["sampled_at"]) > timestamp(utc_now()):
        reasons.append("estimate_time_invalid")
    else:
        demand = estimate["demand"]
        if demand["required_enforcement"] != "admission_monitoring":
            static = "unsupported"
            reasons.append("enforcement_unavailable")
        if demand["vram_bytes"] and sample["hardware"]["unified_memory"] is not False:
            fit = "unknown"
            reasons.append("unified_vram_must_not_duplicate_ram")
        else:
            limits = policy["limits"]
            disk_capacity = sample["readings"]["disk_total"]["value"]
            if disk_capacity is None:
                reasons.append("disk_capacity_unknown")
            fit = (
                "unknown"
                if disk_capacity is None
                else "fits"
                if memory(demand) <= limits["memory_cap_bytes"]
                and demand["cpu_millicores"] <= limits["cpu_millicores"]
                and demand["processes"] <= limits["processes"]
                and demand["disk_bytes"] <= max(0, disk_capacity - limits["disk_reserve_bytes"])
                else "exceeds_cap"
            )
        with host.transaction() as conn:
            wait_reason = host._availability(conn, demand, sample)
            life = host._lifecycle(conn)
            if not life["execution_enabled"]:
                wait_reason = "execution_disabled"
            elif life["queue_paused"]:
                wait_reason = "queue_paused"
        available = (
            "available"
            if wait_reason is None
            else "unknown"
            if wait_reason in {"telemetry_stale", "telemetry_unknown"}
            else "waiting"
        )
        if wait_reason:
            reasons.append(wait_reason)
    return validate(
        "assessment_output",
        {
            "schema_version": 1,
            "method_revision": "host-resource-preflight-v1",
            "profile_digest": digest(profile),
            "bundle_sha256": profile["bundle_sha256"],
            "hardware_id": sample["hardware_id"],
            "policy_revision": policy["revision"],
            "static_compatibility": static,
            "configured_cap_fit": fit,
            "temporary_availability": available,
            "reason_codes": reasons,
            "next_step": "refresh_inventory"
            if "disk_capacity_unknown" in reasons
            else "supply_exact_estimate_evidence"
            if fit == "unknown"
            else "select_supported_profile"
            if static == "unsupported"
            else "wait_or_edit_limits"
            if available == "waiting"
            else "qualify_runtime_in_stage07"
            if static == "unknown"
            else "revalidate_at_actual_admission",
            "sampled_at": sample["sampled_at"],
            "age_seconds": max(0, time.time() - sample["sampled_at"]),
            "units": {"memory": "bytes", "disk": "bytes", "cpu": "millicores", "processes": "count"},
            "estimate": estimate,
            "estimate_is_not_hard_guarantee": True,
            "authorizes_execution": False,
            "files_change": "context_changes_assessment_not_bundle; quantization_may_require_other_bundle",
        },
    )
