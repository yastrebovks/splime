"""Shared fail-fast memory assessment; queue waits are for recoverable demand."""

import time

from .local_python.service import PythonFailure
from .validation import digest


def gb(value):
    # Stable UI/API number formatting, independent of the process locale.
    return f"{value / 1_000_000_000:.1f} GB"


def risk_key(demand):
    return "memory-risk:" + digest(
        {k: demand.get(k) for k in ("profile_id", "configuration", "memory_bytes", "docker_memory_bytes")}
    )


def assessment(service, demand, *, resources=None):
    resources = resources or service.host.resources()
    limits = resources["policy"]["limits"]
    inventory = resources["inventory"]
    wanted = demand.get("memory_bytes", 0)
    total = inventory.get("hardware", {}).get("physical_memory_bytes")
    reserve = limits.get("os_reserve_bytes", 0)
    physical = max(0, total - reserve) if total else limits["memory_cap_bytes"]
    available = inventory["readings"]["available_memory"]["value"]
    owned = service.local_python.usage().get("memory_bytes", 0)
    for owner in (getattr(service, "native_models", None), getattr(service, "local_ai", None)):
        if owner:
            owned += owner.reservation().get("memory_bytes", 0)
    # Existing owned work can finish or be evicted with END. Keep a separate
    # pressure cushion for the desktop, beyond a single MemAvailable sample.
    cushion = max(512 << 20, (total or physical) // 5)
    sustainable = min(physical, max(0, available + owned - cushion)) if available is not None else 0
    capacities = {
        "Personal memory limit": limits["memory_cap_bytes"],
        "physical memory after the OS reserve": physical,
        "sustainably available memory": sustainable,
    }
    if demand.get("docker_memory_bytes"):
        vm = service.placements.docker().get("memory_bytes")
        if vm:
            capacities["Docker VM memory"] = max(0, vm - max(256 << 20, vm // 10))
    hard = [
        name
        for name, cap in capacities.items()
        if (demand.get("docker_memory_bytes", wanted) if name == "Docker VM memory" else wanted) > cap
        and name != "sustainably available memory"
    ]
    risk = wanted > sustainable
    experience = getattr(service, "experience", None)
    decision = experience.read(risk_key(demand), {}) if experience and demand.get("profile_id") else {}
    accepted = bool(decision.get("accepted") and decision.get("physical_memory_bytes") == total)
    blocked = hard or (["sustainably available memory"] if risk and not accepted else [])
    actions = ["Raise limit", "Reduce context", "Use GPU", "Choose a smaller model", "Close other apps"]
    if risk and not hard:
        actions.append("Allow at my own risk")
    terms = {
        k: v
        for k, v in demand.get("memory_terms", {}).items()
        if k in {"weights_bytes", "kv_bytes", "workspace_bytes", "recurrent_bytes", "uncertainty_bytes"}
        and type(v) is int
    }
    parts = ", ".join(name + ": " + gb(capacities[name]) for name in blocked)
    breakdown = "; ".join(k.replace("_bytes", "").replace("_", " ") + ": " + gb(v) for k, v in terms.items())
    message = (
        (
            f"This model needs ≈ {gb(wanted)} · exceeds "
            + parts
            + ". "
            + (breakdown + ". " if breakdown else "")
            + "Use GPU, reduce context, choose a smaller model, close other apps, or review the Personal limit."
        )
        if blocked
        else f"{gb(wanted)} · within Personal memory limit ({gb(limits['memory_cap_bytes'])})."
    )
    return {
        "memory_bytes": wanted,
        "limits": capacities,
        "available_bytes": available,
        "pressure_cushion_bytes": cushion,
        "memory_terms": terms,
        "blocked": bool(blocked),
        "hard_exceeded": hard,
        "risk_required": risk and not accepted,
        "risk_accepted": accepted,
        "actions": actions,
        "message": message,
        "physical_memory_bytes": total,
    }


def preflight(service, demand, *, resources=None):
    if demand.get("memory_bytes", 0) <= 0:
        return None
    result = assessment(service, demand, resources=resources)
    if result["blocked"]:
        error = PythonFailure("model_exceeds_memory_limit", 409, result["message"])
        error.details = result
        raise error
    return result


def accept_risk(service, demand, confirmations):
    if confirmations != ["memory_pressure_risk"] or not demand.get("profile_id"):
        raise PythonFailure(
            "consent_required", 403, "Confirm that this model can cause system memory pressure and accept the risk."
        )
    value = assessment(service, demand)
    if value["hard_exceeded"]:
        preflight(service, demand)
    service.experience.write(
        risk_key(demand),
        {
            "accepted": True,
            "decided_at": time.time(),
            "physical_memory_bytes": value["physical_memory_bytes"],
            "demand": demand,
            "confirmations": confirmations,
            "source": "owner_memory_warning",
        },
    )
    return assessment(service, demand)
