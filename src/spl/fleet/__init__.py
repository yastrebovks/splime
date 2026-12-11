"""Device Fleet v1 data contracts. No transport, credentials issuer or executor.

The same validator is used by Server and Personal. A valid contract never grants
execution: permissions, commercial admission and target admission are separate.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
import re
from typing import Any

CONTRACT = "spl.device_fleet/v1"
CONNECTION = "spl.device_fleet.connection.v1"
FEATURES = ("bound_identity", "cas_projection", "separate_end", "report_only")
MAX_BYTES = 32768
ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
SHA = re.compile(r"^[a-f0-9]{64}$")
STAGES = ("server_accepted", "target_accepted", "running", "result_committed")


class FleetError(ValueError):
    def __init__(self, code: str, status: int = 422):
        self.code, self.status = code, status
        super().__init__(code)


def closed(value: Any, keys: set[str]) -> dict:
    if not isinstance(value, dict) or set(value) != keys:
        raise FleetError("fleet_invalid_schema")
    wire(value)
    return value


def wire(value: Any) -> bytes:
    try:
        result = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise FleetError("fleet_invalid_schema") from None
    if len(result) > MAX_BYTES:
        raise FleetError("fleet_payload_too_large", 413)
    return result


def identifier(value: Any) -> str:
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise FleetError("fleet_invalid_identity")
    return value


def integer(value: Any, minimum: int = 0) -> int:
    if type(value) is not int or not minimum <= value <= 2**53 - 1:
        raise FleetError("fleet_invalid_schema")
    return value


def fingerprint(value: Any) -> str:
    return sha256(wire(value)).hexdigest()


def manifest() -> dict:
    return dict(
        contract=CONTRACT,
        schema_min=1,
        schema_max=1,
        components={"server": [1, 1], "personal": [1, 1], "console": [1, 1]},
        features=list(FEATURES),
        max_bytes=MAX_BYTES,
        mode="contract_only",
        executable=False,
        remote_execution=False,
    )


def negotiate(value: Any) -> dict:
    value = closed(value, {"contract", "schema_min", "schema_max", "components", "mandatory_features"})
    if value["contract"] != CONTRACT or not integer(value["schema_min"], 1) <= 1 <= integer(value["schema_max"], 1):
        raise FleetError("fleet_version_incompatible", 409)
    components = closed(value["components"], {"server", "personal", "console"})
    if any(type(v) is not int or v != 1 for v in components.values()):
        raise FleetError("fleet_version_incompatible", 409)
    mandatory = value["mandatory_features"]
    if not isinstance(mandatory, list) or len(mandatory) > 16 or any(not isinstance(v, str) for v in mandatory):
        raise FleetError("fleet_invalid_schema")
    if len(set(mandatory)) != len(mandatory) or set(mandatory) - set(FEATURES):
        raise FleetError("fleet_mandatory_feature_unsupported", 409)
    return manifest()


def connection_descriptor(capabilities: Any) -> dict | None:
    if not isinstance(capabilities, dict):
        raise FleetError("fleet_invalid_schema")
    if CONNECTION not in capabilities:
        return None  # Existing explicit Core/private worker protocol.
    value = closed(
        capabilities[CONNECTION],
        {
            "schema_version",
            "mode",
            "installation_id",
            "connection_epoch",
            "credential_id",
            "credential_revision",
            "expires_at",
        },
    )
    if value["schema_version"] != 1 or type(value["schema_version"]) is not int:
        raise FleetError("fleet_version_incompatible", 409)
    if value["mode"] != "personal_report_only":
        raise FleetError("fleet_remote_execution_disabled", 409)
    for k in ("installation_id", "connection_epoch", "credential_id"):
        identifier(value[k])
    integer(value["credential_revision"], 1)
    instant(value["expires_at"])
    return deepcopy(value)


def instant(value: Any) -> datetime:
    if not isinstance(value, str) or len(value) > 40:
        raise FleetError("fleet_invalid_schema")
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None or dt.utcoffset().total_seconds() != 0:
            raise ValueError()
        return dt
    except (ValueError, TypeError, AttributeError):
        raise FleetError("fleet_invalid_schema") from None


def claims_allowed(capabilities: Any) -> bool:
    return connection_descriptor(capabilities) is None


def preserve_connection(requested: dict, returned: dict) -> dict:
    """Never let a reconnect/heartbeat response remove or replace a mode fence."""
    old, new = connection_descriptor(requested), connection_descriptor(returned)
    if old != new:
        raise FleetError("fleet_connection_binding_changed", 409)
    return deepcopy(returned)


def validate_request(value: Any) -> dict:
    value = closed(
        value,
        {
            "schema_version",
            "operation_key",
            "account_id",
            "origin_installation_id",
            "target",
            "workload",
            "authorization",
        },
    )
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise FleetError("fleet_version_incompatible", 409)
    for k in ("operation_key", "account_id", "origin_installation_id"):
        identifier(value[k])
    target = closed(value["target"], {"machine_id", "installation_id", "connection_id", "connection_epoch"})
    for v in target.values():
        identifier(v)
    workload = closed(value["workload"], {"object_version_id", "code_sha256", "model_sha256", "environment_sha256"})
    identifier(workload["object_version_id"])
    if any(
        not isinstance(workload[k], str) or not SHA.fullmatch(workload[k])
        for k in workload
        if k not in {"object_version_id", "model_sha256"}
    ):
        raise FleetError("fleet_pin_invalid")
    if workload["model_sha256"] is not None and (
        not isinstance(workload["model_sha256"], str) or not SHA.fullmatch(workload["model_sha256"])
    ):
        raise FleetError("fleet_pin_invalid")
    auth = closed(value["authorization"], {"revision", "action_class", "ceilings"})
    integer(auth["revision"], 1)
    identifier(auth["action_class"])
    for v in closed(auth["ceilings"], {"tasks", "actions", "tokens", "canonical_ms"}).values():
        integer(v)
    return deepcopy(value)


def eligibility(
    *,
    permissions: bool,
    entitlement: bool,
    account_grant: bool,
    local_admission: bool,
    approved_revision: int,
    requested_revision: int,
    ceilings: dict,
    requested: dict,
) -> dict:
    """Pure intersection, not a quota reservation or GO. No per-Task approval."""
    for flag, code in (
        (permissions, "permission_denied"),
        (entitlement, "entitlement_denied"),
        (account_grant, "account_grant_required"),
        (local_admission, "local_admission_required"),
    ):
        if type(flag) is not bool or not flag:
            raise FleetError("fleet_" + code, 403)
    if integer(approved_revision, 1) != integer(requested_revision, 1):
        raise FleetError("fleet_authorization_revision_changed", 409)
    for field in closed(ceilings, {"tasks", "actions", "tokens", "canonical_ms"}):
        if integer(closed(requested, set(ceilings))[field]) > integer(ceilings[field]):
            raise FleetError("fleet_ceiling_exceeded", 429)
    return {"eligible_contract": True, "executable": False}


def initial_projection(request: dict, server_run_id: str, server_attempt_id: str) -> dict:
    request = validate_request(request)
    return dict(
        contract=CONTRACT,
        request=request,
        request_digest=fingerprint(request),
        server_run_id=identifier(server_run_id),
        server_attempt_id=identifier(server_attempt_id),
        revision=1,
        stage="server_accepted",
        target_task_id=None,
        target_run_id=None,
        observation="current",
        resource_end="unobserved",
        result_receipt=None,
        end_receipt=None,
        executable=False,
    )


def validate_projection(value: Any) -> dict:
    value = closed(
        value,
        {
            "contract",
            "request",
            "request_digest",
            "server_run_id",
            "server_attempt_id",
            "revision",
            "stage",
            "target_task_id",
            "target_run_id",
            "observation",
            "resource_end",
            "result_receipt",
            "end_receipt",
            "executable",
        },
    )
    request = validate_request(value["request"])
    if (
        value["contract"] != CONTRACT
        or value["request_digest"] != fingerprint(request)
        or value["executable"] is not False
    ):
        raise FleetError("fleet_invalid_projection")
    identifier(value["server_run_id"])
    identifier(value["server_attempt_id"])
    integer(value["revision"], 1)
    if any(not isinstance(value[k], str) for k in ("stage", "observation", "resource_end")):
        raise FleetError("fleet_invalid_projection")
    if (
        value["stage"] not in STAGES
        or value["observation"] not in {"current", "unknown"}
        or value["resource_end"] not in {"unobserved", "unknown", "confirmed"}
    ):
        raise FleetError("fleet_invalid_projection")
    for k in ("target_task_id", "target_run_id", "result_receipt", "end_receipt"):
        if value[k] is not None:
            identifier(value[k])
    if (value["target_task_id"] is None) != (value["target_run_id"] is None):
        raise FleetError("fleet_invalid_projection")
    if (value["stage"] == "server_accepted") != (value["target_task_id"] is None):
        raise FleetError("fleet_target_receipt_required")
    if (value["stage"] == "result_committed") != (value["result_receipt"] is not None):
        raise FleetError("fleet_result_receipt_required")
    if (value["resource_end"] == "confirmed") != (value["end_receipt"] is not None):
        raise FleetError("fleet_end_receipt_required")
    return deepcopy(value)


def advance(old: dict, new: dict, expected_revision: int) -> dict:
    old, new = validate_projection(old), validate_projection(new)
    integer(expected_revision, 1)
    if expected_revision != old["revision"] or new["revision"] != old["revision"] + 1:
        raise FleetError("fleet_revision_conflict", 412)
    for k in ("request", "request_digest", "server_run_id", "server_attempt_id"):
        if old[k] != new[k]:
            raise FleetError("fleet_binding_changed", 409)
    if (
        STAGES.index(new["stage"]) < STAGES.index(old["stage"])
        or STAGES.index(new["stage"]) > STAGES.index(old["stage"]) + 1
    ):
        raise FleetError("fleet_late_projection", 409)
    for k in ("target_task_id", "target_run_id", "result_receipt", "end_receipt"):
        if old[k] is not None and old[k] != new[k]:
            raise FleetError("fleet_binding_changed", 409)
    if old["resource_end"] == "unknown" and new["resource_end"] == "unobserved":
        raise FleetError("fleet_late_projection", 409)
    if old["resource_end"] == "confirmed" and new["resource_end"] != "confirmed":
        raise FleetError("fleet_late_projection", 409)
    # UNKNOWN can only be resolved by the target-authenticated service seam,
    # never by timeout, a new key, a heartbeat, or a UI-origin terminal guess.
    return new


def observe(old: dict, new: dict) -> dict:
    """Read-only origin catch-up may skip unseen authoritative revisions.

    This never substitutes for Server command CAS. No execution state is created.
    """
    old, new = validate_projection(old), validate_projection(new)
    if new == old:
        return new
    if new["revision"] <= old["revision"]:
        raise FleetError("fleet_late_projection", 409)
    for key in ("request", "request_digest", "server_run_id", "server_attempt_id"):
        if old[key] != new[key]:
            raise FleetError("fleet_binding_changed", 409)
    if STAGES.index(new["stage"]) < STAGES.index(old["stage"]):
        raise FleetError("fleet_late_projection", 409)
    for key in ("target_task_id", "target_run_id", "result_receipt", "end_receipt"):
        if old[key] is not None and old[key] != new[key]:
            raise FleetError("fleet_binding_changed", 409)
    if old["resource_end"] == "unknown" and new["resource_end"] == "unobserved":
        raise FleetError("fleet_late_projection", 409)
    if old["resource_end"] == "confirmed" and new["resource_end"] != "confirmed":
        raise FleetError("fleet_late_projection", 409)
    return new
