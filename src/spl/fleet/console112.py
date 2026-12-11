"""Closed data-only Console inputs over the qualified delivery contract."""

from . import FleetError, closed, identifier, integer, fingerprint, wire
from .delivery110 import sha

CONSOLE = "spl.device_fleet.console/v1"
OBSERVATION = "spl.device_fleet.console.observation/v1"
SELECTION = {
    "schema_version",
    "operation_key",
    "target",
    "object_version_id",
    "text",
    "include_input",
    "canonical_ms",
    "deadline_seconds",
    "retention_seconds",
    "max_output_bytes",
}


def selection(value):
    value = closed(value, SELECTION)
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise FleetError("fleet_console_version_incompatible", 409)
    identifier(value["operation_key"])
    identifier(value["object_version_id"])
    for v in closed(value["target"], {"machine_id", "installation_id", "connection_id", "connection_epoch"}).values():
        identifier(v)
    try:
        size = len(value["text"].encode("utf-8")) if isinstance(value["text"], str) else 0
    except UnicodeError:
        raise FleetError("fleet_invalid_schema") from None
    if not isinstance(value["text"], str) or not 1 <= size <= 4096:
        raise FleetError("fleet_input_too_large", 413)
    if type(value["include_input"]) is not bool:
        raise FleetError("fleet_invalid_schema")
    for k, low, high in [
        ("canonical_ms", 15000, 300000),
        ("deadline_seconds", 30, 3600),
        ("retention_seconds", 60, 86400),
        ("max_output_bytes", 1, 16384),
    ]:
        if not low <= integer(value[k], low) <= high:
            raise FleetError("fleet_envelope_unsupported", 409)
    return value


def observation(value):
    fields = {
        "schema_version",
        "profile_digest",
        "code_sha256",
        "environment",
        "remote_enabled",
        "drained",
        "host_enabled",
        "queue_paused",
        "enforcement_grade",
        "resource_sampled_at",
        "resource_state",
    }
    value = closed(
        value, fields | ({"permission_state"} if isinstance(value, dict) and "permission_state" in value else set())
    )
    state = value.get("permission_state", "unknown")
    if state not in (
        "unknown",
        "allowed",
        "revoked",
        "native_owner_approval_required",
        "native_owner_approval_revoked",
    ):
        raise FleetError("fleet_invalid_schema")
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise FleetError("fleet_console_version_incompatible", 409)
    sha(value["profile_digest"])
    sha(value["code_sha256"])
    env = closed(value["environment"], {"os", "arch", "runtime", "python_sha256"})
    for k in ("os", "arch", "runtime"):
        identifier(env[k])
    sha(env["python_sha256"])
    if env["runtime"] != "python3.13":
        raise FleetError("fleet_runtime_unsupported", 409)
    for k in ("remote_enabled", "drained", "host_enabled", "queue_paused"):
        if type(value[k]) is not bool:
            raise FleetError("fleet_invalid_schema")
    if value["enforcement_grade"] not in ("admission_monitoring", "unknown"):
        raise FleetError("fleet_invalid_schema")
    # No new telemetry sampling or physical enforcement claim is made here.
    if value["resource_sampled_at"] is not None or value["resource_state"] != "unknown":
        raise FleetError("fleet_invalid_schema")
    result = dict(value, permission_state=state)
    wire(result)
    return result


def gateway_origin(owner):
    identifier(owner)
    return "server-console-v1:" + fingerprint(dict(owner=owner, kind="logical_gateway"))[:48]
