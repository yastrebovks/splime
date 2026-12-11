"""Online headless delivery v1. A delivery is a companion of an existing Run.

DF-A projections remain descriptive. This bounded envelope carries the separate
current delivery fence; neither its validation nor possession of an artifact is GO.
"""

from __future__ import annotations

import base64
from copy import deepcopy
from hashlib import sha256

from . import FleetError, SHA, closed, fingerprint, identifier, instant, integer, validate_request, wire

DELIVERY = "spl.device_fleet.delivery/v1"
PROFILE = "trusted_owner_text_v1"
BLOB_MAX = 16384
STORE_MAX = 8 * 1024 * 1024
KEYS = {"tasks", "actions", "tokens", "canonical_ms"}


def manifest():
    from spl.personal.fleet_resources110 import CONTROL_MANIFEST
    from .offline114 import manifest as offline_manifest

    return dict(
        contract=DELIVERY,
        schema_min=1,
        schema_max=1,
        agent=[1, 1],
        control_profile=dict(CONTROL_MANIFEST),
        console=dict(contract="spl.device_fleet.console/v1", schema_min=1, schema_max=1, observation=True),
        offline=offline_manifest(),
        profiles=[PROFILE],
        remote_execution_default=False,
        offline_new_go=False,
        max_blob_bytes=BLOB_MAX,
        max_wire_bytes=32768,
        mandatory_features=["current_attempt", "durable_target", "separate_end"],
    )


def negotiate(value):
    value = closed(value, {"contract", "schema_version", "mandatory_features"})
    if value["contract"] != DELIVERY or type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise FleetError("fleet_delivery_version_incompatible", 409)
    f = value["mandatory_features"]
    if not isinstance(f, list) or len(f) > 16 or any(not isinstance(x, str) for x in f) or len(set(f)) != len(f):
        raise FleetError("fleet_invalid_schema")
    if set(f) - set(manifest()["mandatory_features"]):
        raise FleetError("fleet_mandatory_feature_unsupported", 409)
    return manifest()


def sha(value):
    if not isinstance(value, str) or not SHA.fullmatch(value):
        raise FleetError("fleet_pin_invalid")
    return value


def blob_ref(value):
    value = closed(value, {"id", "sha256", "bytes"})
    identifier(value["id"])
    sha(value["sha256"])
    if not 1 <= integer(value["bytes"], 1) <= BLOB_MAX:
        raise FleetError("fleet_blob_too_large", 413)
    return deepcopy(value)


def blob_bytes(value, ref=None):
    if not isinstance(value, str) or len(value) > ((BLOB_MAX + 2) // 3) * 4:
        raise FleetError("fleet_blob_too_large", 413)
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, TypeError):
        raise FleetError("fleet_blob_corrupt") from None
    if not 1 <= len(raw) <= BLOB_MAX:
        raise FleetError("fleet_blob_too_large", 413)
    if ref and (len(raw) != ref["bytes"] or sha256(raw).hexdigest() != ref["sha256"]):
        raise FleetError("fleet_blob_corrupt")
    return raw


def validate_submission(value):
    value = closed(value, {"contract", "request", "spec"})
    if value["contract"] != DELIVERY:
        raise FleetError("fleet_delivery_version_incompatible", 409)
    r = validate_request(value["request"])
    s = closed(
        value["spec"],
        {"profile", "profile_digest", "environment", "code", "inputs", "text", "deadline", "resources", "output"},
    )
    if s["profile"] != PROFILE or r["workload"]["model_sha256"] is not None:
        raise FleetError("fleet_profile_unsupported", 409)
    sha(s["profile_digest"])
    env = closed(s["environment"], {"os", "arch", "runtime", "python_sha256"})
    for k in ("os", "arch", "runtime"):
        identifier(env[k])
    sha(env["python_sha256"])
    if env["runtime"] != "python3.13":
        raise FleetError("fleet_runtime_unsupported", 409)
    if fingerprint(env) != r["workload"]["environment_sha256"]:
        raise FleetError("fleet_environment_pin_mismatch", 409)
    code = blob_ref(s["code"])
    if code["sha256"] != r["workload"]["code_sha256"]:
        raise FleetError("fleet_code_pin_mismatch", 409)
    if not isinstance(s["inputs"], list) or len(s["inputs"]) > 1:
        raise FleetError("fleet_inputs_unsupported", 409)
    # The first supported executor accepts exactly one bounded UTF-8 text
    # argument. A selected file is relayed as that text, never as an origin path.
    for ref in s["inputs"]:
        blob_ref(ref)
    if not isinstance(s["text"], str) or len(s["text"].encode("utf-8")) > 4096:
        raise FleetError("fleet_input_too_large", 413)
    if s["inputs"] and (
        sha256(s["text"].encode()).hexdigest() != s["inputs"][0]["sha256"]
        or len(s["text"].encode()) != s["inputs"][0]["bytes"]
    ):
        raise FleetError("fleet_input_pin_mismatch", 409)
    instant(s["deadline"])
    res = closed(s["resources"], {"memory_bytes", "cpu_millicores", "processes", "disk_bytes"})
    for x in res.values():
        integer(x, 1)
    out = closed(s["output"], {"max_bytes", "retention_seconds"})
    if not 1 <= integer(out["max_bytes"], 1) <= BLOB_MAX or not 60 <= integer(out["retention_seconds"], 1) <= 86400:
        raise FleetError("fleet_output_policy_unsupported", 409)
    c = r["authorization"]["ceilings"]
    if c["tasks"] != 1 or c["actions"] != 1 or c["tokens"] != 0 or not 15000 <= c["canonical_ms"] <= 300000:
        raise FleetError("fleet_envelope_unsupported", 409)
    wire(value)
    return deepcopy(value)


def validate_delivery(value):
    value = closed(
        value,
        {
            "contract",
            "submission",
            "digest",
            "run_id",
            "attempt_id",
            "revision",
            "phase",
            "target_task_id",
            "target_run_id",
            "cancel",
            "usage",
            "resource_end",
            "result",
            "go_authorized",
            "go_expires_at",
        },
    )
    if value["contract"] != DELIVERY:
        raise FleetError("fleet_delivery_version_incompatible", 409)
    s = validate_submission(value["submission"])
    if value["digest"] != fingerprint(s):
        raise FleetError("fleet_delivery_digest_mismatch", 409)
    for k in ("run_id", "attempt_id"):
        identifier(value[k])
    if value["attempt_id"].startswith("unclaimed:"):
        raise FleetError("fleet_delivery_attempt_required", 409)
    integer(value["revision"], 1)
    if value["phase"] not in (
        "server_accepted",
        "target_accepted",
        "running",
        "result_committed",
        "cancelled",
        "failed",
        "unknown",
    ):
        raise FleetError("fleet_invalid_schema")
    if value["cancel"] not in ("none", "requested", "delivered", "effective"):
        raise FleetError("fleet_invalid_schema")
    if value["resource_end"] not in ("unobserved", "unknown", "confirmed"):
        raise FleetError("fleet_invalid_schema")
    if type(value["go_authorized"]) is not bool:
        raise FleetError("fleet_invalid_schema")
    if value["go_authorized"] != (value["go_expires_at"] is not None):
        raise FleetError("fleet_go_receipt_required", 409)
    if value["go_expires_at"] is not None:
        instant(value["go_expires_at"])
    for k in ("target_task_id", "target_run_id"):
        if value[k] is not None:
            identifier(value[k])
    if value["target_run_id"] is not None and value["target_task_id"] is None:
        raise FleetError("fleet_invalid_schema")
    if value["phase"] in ("target_accepted", "running", "result_committed") and value["target_task_id"] is None:
        raise FleetError("fleet_target_receipt_required", 409)
    if value["phase"] in ("running", "result_committed") and value["target_run_id"] is None:
        raise FleetError("fleet_target_run_required", 409)
    if value["phase"] == "result_committed" and value["result"] is None:
        raise FleetError("fleet_result_receipt_required", 409)
    if value["usage"] is not None:
        u = closed(value["usage"], {"actions", "tokens", "canonical_ms"})
        for k, v in u.items():
            if integer(v) > s["request"]["authorization"]["ceilings"][k]:
                raise FleetError("fleet_usage_exceeds_envelope", 409)
    if value["result"] is not None:
        blob_ref(value["result"])
    return deepcopy(value)


def observe(old, new):
    old, new = validate_delivery(old), validate_delivery(new)
    for k in ("submission", "digest", "run_id", "attempt_id"):
        if new[k] != old[k]:
            raise FleetError("fleet_binding_changed", 409)
    if new["revision"] < old["revision"] or (new["revision"] == old["revision"] and new != old):
        raise FleetError("fleet_late_projection", 409)
    for k in ("target_task_id", "target_run_id", "result", "usage"):
        if old[k] is not None and new[k] != old[k]:
            raise FleetError("fleet_binding_changed", 409)
    if old["resource_end"] == "confirmed" and new["resource_end"] != "confirmed":
        raise FleetError("fleet_late_projection", 409)
    if old["resource_end"] == "unknown" and new["resource_end"] == "unobserved":
        raise FleetError("fleet_late_projection", 409)
    if old["go_expires_at"] is not None and new["go_expires_at"] != old["go_expires_at"]:
        raise FleetError("fleet_binding_changed", 409)
    if old["go_authorized"] and not new["go_authorized"]:
        raise FleetError("fleet_late_projection", 409)
    if ("none", "requested", "delivered", "effective").index(new["cancel"]) < (
        "none",
        "requested",
        "delivered",
        "effective",
    ).index(old["cancel"]):
        raise FleetError("fleet_late_projection", 409)
    order = ("server_accepted", "target_accepted", "running", "result_committed")
    if old["phase"] in order and new["phase"] in order and order.index(new["phase"]) < order.index(old["phase"]):
        raise FleetError("fleet_late_projection", 409)
    if old["phase"] == "unknown" and new["phase"] in ("server_accepted", "target_accepted", "running"):
        raise FleetError("fleet_late_projection", 409)
    if old["phase"] in ("result_committed", "cancelled", "failed") and new["phase"] != old["phase"]:
        raise FleetError("fleet_late_projection", 409)
    return new
