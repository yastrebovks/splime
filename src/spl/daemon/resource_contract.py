"""Closed HR resource DTO and semantic validation; no system mutation."""

from pathlib import Path
import copy
import hashlib
import json
from jsonschema import Draft202012Validator
from importlib.resources import files

SCHEMA = json.loads(files("spl.daemon").joinpath("resource-v1.json").read_text())


def digest(v):
    return hashlib.sha256(json.dumps(v, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def checked(kind, v):
    def ints(x):
        if isinstance(x, float):
            raise ValueError("integer_units_only")
        if isinstance(x, list):
            for e in x:
                ints(e)
        if isinstance(x, dict):
            for e in x.values():
                ints(e)

    ints(v)
    json.dumps(v, allow_nan=False)
    Draft202012Validator({"$ref": "#/$defs/" + kind, "$defs": SCHEMA["$defs"]}).validate(v)
    return v


VECTORS = ("memory_bytes", "swap_bytes", "cpu_quota_us", "pids", "storage_bytes", "inodes")
FIELDS = tuple(SCHEMA["$defs"]["Limits"]["properties"])
UNITS = {
    k: (
        "gpu_mode"
        if k == "gpu"
        else "tasks"
        if k == "pids"
        else "inodes"
        if k == "inodes"
        else "microseconds"
        if k.startswith("cpu_")
        else "bytes"
    )
    for k in FIELDS
}


def validate_policy(p, *, authority, installation, minimum=None):
    checked("ResourcePolicy", p)
    if (p["authority_id"], p["installation_id"]) != (authority, installation):
        raise ValueError("identity_mismatch")
    root, control, work = (p[k] for k in ("root", "control_reserve", "workload"))
    scopes = [p["policy_id"], p["control_scope_id"], p["workload_scope_id"]] + [m["scope_id"] for m in p["models"]]
    if len(set(scopes)) != len(scopes):
        raise ValueError("duplicate_scope")
    for k in VECTORS:
        if control[k] + work[k] > root[k]:
            raise ValueError("control_reserve_outside_total")
        if minimum and control[k] < minimum[k]:
            raise ValueError("control_below_qualified_minimum")
    if len({m["model_key"] for m in p["models"]}) != len(p["models"]):
        raise ValueError("duplicate_model_identity")
    for m in p["models"]:
        if any(x["profile_id"] != m["model_key"] for x in m["membership"]):
            raise ValueError("membership_not_same_catalog_identity")
        if len({x["profile_revision"] for x in m["membership"]}) != len(m["membership"]):
            raise ValueError("duplicate_membership")
        if m["membership_digest"] != digest({"key": m["model_key"], "members": m["membership"]}):
            raise ValueError("membership_changed")
        for k in VECTORS:
            if m["limits"][k]["mode"] == "cap" and m["limits"][k]["value"] > work[k]:
                raise ValueError("child_expands_parent")
    return p


def vector(p):
    out = {
        (p[sid], k): p[scope][k]
        for scope, sid in [
            ("root", "policy_id"),
            ("control_reserve", "control_scope_id"),
            ("workload", "workload_scope_id"),
        ]
        for k in FIELDS
    }
    for m in p["models"]:
        for k in FIELDS:
            v = p["workload"][k] if k not in VECTORS or m["limits"][k]["mode"] == "inherit" else m["limits"][k]["value"]
            out[m["scope_id"], k] = v
    return out


CAP_MAP = {
    "ram": ("bytes", "cgroup_v2_memory"),
    "swap": ("bytes", "cgroup_v2_swap"),
    "cpu_bandwidth": ("microseconds_per_period", "cgroup_v2_cpu"),
    "pids_threads": ("tasks", "cgroup_v2_pids"),
    "storage_blocks": ("bytes", "fs_hard_quota"),
    "storage_inodes": ("inodes", "fs_hard_quota"),
    "gpu_denial": ("boolean", "device_deny"),
    "pre_exec_placement": ("boolean", "pre_exec_service_placement"),
}


def strict_ready(c, now, authority, installation):
    """Only proposed adapter-v1 Linux tuple; evidence digests must ALSO resolve in a trusted verifier in HR-B."""
    checked("Capability", c)
    dims = c["dimensions"]
    if not (
        (c["authority_id"], c["installation_id"]) == (authority, installation)
        and c["tuple"]["os"] == "Linux"
        and c["evidence_kind"] == "actual_probe"
        and c["current_available"]
        and c["verified_at_ms"] <= now <= c["valid_until_ms"]
        and {x["resource"] for x in dims} == set(CAP_MAP)
        and len(dims) == len(CAP_MAP)
    ):
        return False
    for d in dims:
        if (
            (d["unit"], d["mechanism"]) != CAP_MAP[d["resource"]]
            or d["scope"] != "host_total"
            or d["strength"] != "hard"
            or d["verdict"] != "proven"
            or not d["evidence_refs"]
        ):
            return False
        if any(d[k] is None for k in ("min", "max", "step")) or d["min"] > d["max"] or d["step"] <= 0:
            return False
        if d["unit"] == "boolean" and (d["min"], d["max"], d["step"]) != (0, 1, 1):
            return False
    return True


def validate_event(e):
    checked("Event", e)
    if e["kind"] == "end_unknown" and e["physical_end"] != "unknown":
        raise ValueError("end_contradiction")
    if e["kind"] == "proven_memory_oom":
        c = e["counter_evidence"]
        if (
            not c
            or any(c[k] != e[k] for k in ("scope_id", "boot_id", "generation"))
            or c["delta"] <= 0
            or c["current"] - c["baseline"] != c["delta"]
        ):
            raise ValueError("oom_unproven")
    return e


def validate_receipt(r, p, now=1500, boot="0" * 64, generation=1, max_age=500):
    checked("ApplyReceipt", r)
    if (r["authority_id"], r["installation_id"]) != (p["authority_id"], p["installation_id"]):
        raise ValueError("identity_mismatch")
    if r["state"] == "effective":
        expected = vector(p)
        a = {}
        for x in r["actual"]:
            key = (x["scope_id"], x["field"])
            if (
                key in a
                or x["status"] != "confirmed"
                or x["value"] == "unbounded"
                or not now - max_age <= x["observed_at_ms"] <= now
                or x["boot_id"] != boot
                or x["generation"] != generation
            ):
                raise ValueError("actual_unproven")
            a[key] = x["value"]
        if (
            a != expected
            or r["last_fully_effective_digest"] != digest(p)
            or r["desired_digest"] != digest(p)
            or r["policy_revision"] != p["revision"]
        ):
            raise ValueError("effective_vector_mismatch")
    return r


def parse_gib(text):
    from decimal import Decimal, InvalidOperation

    if not isinstance(text, str) or len(text) > 32 or "," in text and "." in text:
        raise ValueError("invalid_units")
    try:
        n = Decimal(text.replace(",", ".")) * (1 << 30)
    except InvalidOperation:
        raise ValueError("invalid_units")
    if not n.is_finite() or n < 0 or n != n.to_integral_value() or n > 9007199254740991:
        raise ValueError("invalid_units")
    return int(n)
