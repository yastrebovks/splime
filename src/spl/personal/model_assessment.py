"""One catalog/router model assessment over the existing Host resource preflight."""

from __future__ import annotations

from functools import lru_cache
import platform
from typing import Any

from spl.daemon.host_assessment import assess
from spl.daemon.host_telemetry import command
from .model_catalog import ModelError
from .validation import digest


@lru_cache(maxsize=1)
def hardware_v2() -> dict[str, Any]:
    system = platform.system()
    value = dict(
        schema_version=2,
        os=system,
        arch=platform.machine(),
        os_release=platform.mac_ver()[0] if system == "Darwin" else platform.release(),
        os_build=command(["/usr/sbin/sysctl", "-n", "kern.osversion"]) if system == "Darwin" else platform.version(),
        chip=command(["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"])
        if system == "Darwin"
        else platform.processor(),
        accelerator_identity=None,
        accelerator_probe="NOT_RUN; no Metal/CUDA runtime qualification in06",
    )
    return {**value, "fingerprint": digest(value), "qualifies_model": False}


def assessment(
    host: Any, entry: dict[str, Any], *, request: dict | None = None, runtime_qualified: bool = False
) -> dict[str, Any]:
    from .inference_adapter import FAMILY, BUILD, COMMIT, CAPABILITIES
    from .inference_backend import capabilities

    request = request or dict(purpose="answer", language="en", required_capabilities=[], privacy="local_only")
    if set(request) - {"purpose", "language", "required_capabilities", "privacy"}:
        raise ModelError("routing_request_invalid")
    required = request.get("required_capabilities", [])
    if (
        not isinstance(required, list)
        or len(required) > 8
        or any(not isinstance(v, str) or len(v) > 64 for v in required)
    ):
        raise ModelError("routing_request_invalid")
    hardware = hardware_v2()
    policy = host.policy()
    common = dict(
        schema_version=3,
        hardware=hardware,
        policy_revision=policy["revision"],
        policy_digest=digest(policy),
        evidence="estimated_unqualified",
        authorizes_execution=False,
        runtime_self_test="EXACT_MODEL_PASS" if runtime_qualified else "NOT_RUN",
        privacy_fit="fits" if request.get("privacy", "local_only") == "local_only" else "unsupported",
        notice="Memory estimates are not measurements or hard limits. Current availability is reported separately from compatibility.",
    )
    technical = entry["technical"]
    if technical is None:
        return {
            **common,
            "static_compatibility": "unknown",
            "configured_cap_fit": "unknown",
            "temporary_availability": "unknown",
            "capability_fit": "unknown",
            "reason_codes": ["profile_information_only"],
            "preflight": None,
            "resource_demand": None,
        }
    ident, settings, runtime = (technical[k] for k in ("identity", "settings", "runtime"))
    profile = {
        k: ident[k]
        for k in (
            "artifact_sha256",
            "runtime_digest",
            "quantization",
            "tokenizer_digest",
            "template_digest",
            "projector_digest",
            "context_tokens",
        )
    }
    profile.update(
        bundle_sha256=technical["bundle_sha256"],
        backend="native",
        runtime_build=runtime["build"],
        modality="text",
        batch=settings["batch_tokens"],
        parallelism=settings["parallel_requests"],
        settings_digest=digest(settings),
        required_accelerator=runtime["platform"]["accelerator"],
    )
    sample = host.sample(host.root)
    data, estimate = technical["resource_estimate"], None
    if data is not None:
        estimate = dict(
            tuple_digest=digest(profile),
            hardware_id=sample["hardware_id"],
            kind="estimated",
            confidence="low",
            sampled_at=data["checked_at"],
            method=data["method"][:128],
            evidence_refs=[r[:200] for r in data["evidence_refs"]],
            demand=dict(
                schema_version=1,
                resource_class="model_residency",
                resident_bytes=data["resident_bytes"],
                scratch_bytes=data["scratch_bytes"]
                + data["kv_bytes_per_context_token"] * settings["context_tokens"] * settings["parallel_requests"],
                loading_bytes=data["loading_bytes"],
                tool_bytes=0,
                vram_bytes=0,
                disk_bytes=sum(f["bytes"] for f in technical["files"]),
                cpu_millicores=1000,
                processes=1,
                required_enforcement="admission_monitoring",
            ),
        )
    preflight = assess(
        host,
        dict(
            schema_version=1,
            profile=profile,
            hardware_id=sample["hardware_id"],
            policy_revision=policy["revision"],
            estimate=estimate,
        ),
    )
    # The shared Host preflight also knows the trusted CPython tool profile. Its
    # tool-only qualification is not a model-runtime compatibility test. The
    # exact supported model adapter is checked here, separately from self-test.
    reasons = [r for r in preflight["reason_codes"] if r != "runtime_profile_not_qualified"]
    static = "compatible"
    if (runtime["family"], runtime["build"], runtime["source_revision"]) != (FAMILY, BUILD, COMMIT):
        static = "unsupported"
        reasons.append("runtime_build_unsupported")
    if (runtime["platform"]["os"], runtime["platform"]["arch"]) != (hardware["os"], hardware["arch"]):
        static = "unsupported"
        reasons.append("runtime_platform_unsupported")
    accelerator = sample["accelerator"].get(runtime["platform"]["accelerator"], "unknown")
    if accelerator != "supported" and static != "unsupported":
        static = "unsupported" if accelerator == "unsupported" else "unknown"
    if settings["parallel_requests"] != 1:
        static = "unsupported"
        reasons.append("runtime_parallelism_unsupported")
    supported = {"text-generation"} if entry["modality"] == "text" else set()
    backend = capabilities(entry)
    supported = {name for name in supported if backend["values"].get(name) == "supported"}
    supported.update(
        k
        for k, v in CAPABILITIES.items()
        if (v is True or isinstance(v, str)) and backend["values"].get(k) == "supported"
    )
    if not any(v.startswith("chat") for v in entry.get("declared_capabilities", [])):
        supported.discard("chat_template")
    missing = sorted(set(required) - supported)
    reasons.extend("missing_capability:" + name for name in missing)
    if common["privacy_fit"] != "fits":
        reasons.append("privacy_mode_unsupported")
    if request.get("language", "en") not in entry.get("languages", []):
        reasons.append("language_not_declared")
    if preflight["configured_cap_fit"] != "fits":
        reasons.append(
            "configured_cap_exceeded" if preflight["configured_cap_fit"] == "exceeds_cap" else "configured_cap_unknown"
        )
    return {
        **common,
        "static_compatibility": static,
        "configured_cap_fit": preflight["configured_cap_fit"],
        "temporary_availability": preflight["temporary_availability"],
        "capability_fit": "missing" if missing else "fits",
        "reason_codes": list(dict.fromkeys(reasons)),
        "resource_demand": estimate["demand"] if estimate else None,
        "preflight": preflight,
    }
