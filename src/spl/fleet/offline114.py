"""Finite offline permits of existing deliveries; never an execution owner."""

from copy import deepcopy
from hashlib import sha256
import json

from . import FleetError, identifier, instant, integer
from .delivery110 import KEYS, blob_bytes, validate_delivery

CONTRACT = "spl.device_fleet.offline/v1"
SCHEMA_VERSION = 1
WIRE_MAX = 524288
MAX_PERMITS = 8
LEGACY_FEATURES = ["finite_escrow", "original_occurrence", "fenced_authority", "separate_end", "controller_continuity"]
FEATURES = [*LEGACY_FEATURES, "terminal_recovery115"]
SAFE_CODES = frozenset(
    "fleet_terminal_recovery_required fleet_terminal_upgrade_required fleet_terminal_recovery_not_required fleet_offline_version_incompatible fleet_offline_feature_unsupported fleet_offline_wire_too_large fleet_offline_capacity fleet_offline_binding_changed fleet_offline_expired fleet_offline_revoked fleet_offline_fence_required fleet_offline_not_eligible fleet_offline_clock_unknown fleet_offline_revalidation_required fleet_offline_command_conflict fleet_offline_occurrence_conflict".split()
)
GRANT_FIELDS = {
    "contract",
    "schema_version",
    "id",
    "account_id",
    "target",
    "schedule_id",
    "schedule_revision",
    "authority_epoch",
    "owner_kind",
    "plan_key",
    "plan_digest",
    "calendar_rules",
    "issued_at",
    "expires_at",
    "ceilings",
    "byte_limits",
    "resources",
    "permits",
    "artifacts",
    "digest",
    "revision",
    "status",
    "acked",
    "fenced_permits",
    "eligible_keys",
    "controller_id",
}
SCHEDULE_FIELDS = {
    "id",
    "revision",
    "authority_epoch",
    "owner_kind",
    "paused",
    "target",
    "plan_key",
    "plan_digest",
    "calendar",
    "calendar_rules",
    "last_nominal_utc",
    "pending_offline",
    "deleted",
}


def offline_wire(value):
    try:
        raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()
    except (ValueError, TypeError, UnicodeError, OverflowError, RecursionError):
        raise FleetError("fleet_invalid_schema") from None
    if len(raw) > WIRE_MAX:
        raise FleetError("fleet_offline_wire_too_large", 413)
    return raw


def offline_fingerprint(value):
    return sha256(offline_wire(value)).hexdigest()


def closed(value, keys):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise FleetError("fleet_invalid_schema")
    offline_wire(value)
    return value


def manifest():
    return dict(
        contract=CONTRACT,
        schema_min=1,
        schema_max=1,
        mandatory_features=list(FEATURES),
        offline_default=False,
        max_permits=MAX_PERMITS,
        max_live_permits_per_target=MAX_PERMITS,
        max_wire_bytes=WIRE_MAX,
        qualification="SOFTWARE_ONLY_NOT_PHYSICAL",
        profile="trusted_owner_text_v1",
    )


def negotiate(value):
    if not isinstance(value, dict):
        raise FleetError("fleet_invalid_schema")
    if (
        value.get("contract") != CONTRACT
        or type(value.get("schema_version")) is not int
        or value["schema_version"] != 1
    ):
        raise FleetError("fleet_offline_version_incompatible", 409)
    f = value.get("mandatory_features")
    if not isinstance(f, list) or any(not isinstance(x, str) for x in f) or len(f) != len(set(f)):
        raise FleetError("fleet_invalid_schema")
    if set(f) not in (set(LEGACY_FEATURES), set(FEATURES)):
        raise FleetError("fleet_offline_feature_unsupported", 409)
    return manifest()


def _target(v):
    v = closed(v, {"machine_id", "installation_id", "connection_id", "connection_epoch"})
    for x in v.values():
        identifier(x)


def _sha(v):
    from .delivery110 import sha

    return sha(v)


def _calendar_pin(v):
    closed(v, {"provider", "version", "iana_version", "inventory_sha256", "zone", "tzif_sha256"})
    from spl.personal.timezones18 import rules
    from zoneinfo import ZoneInfoNotFoundError

    try:
        valid = rules(v["zone"])[1] == v
    except (ZoneInfoNotFoundError, TypeError, KeyError):
        valid = False
    if not valid:
        raise FleetError("fleet_offline_binding_changed", 409)


def normalize_calendar(value):
    from spl.personal.calendar10 import calendar
    from spl.personal.errors import PersonalError

    try:
        return calendar(value)
    except PersonalError:
        raise FleetError("fleet_invalid_schema") from None


def validate_schedule(value):
    v = closed(value, SCHEDULE_FIELDS)
    for k in ("id", "plan_key"):
        identifier(v[k])
    for k in ("revision", "authority_epoch"):
        integer(v[k], 1)
    _target(v["target"])
    _sha(v["plan_digest"])
    if v["owner_kind"] not in ("server", "device") or any(
        type(v[k]) is not bool for k in ("paused", "pending_offline", "deleted")
    ):
        raise FleetError("fleet_invalid_schema")
    if normalize_calendar(v["calendar"]) != v["calendar"]:
        raise FleetError("fleet_invalid_schema")
    _calendar_pin(v["calendar_rules"])
    if v["last_nominal_utc"] is not None:
        instant(v["last_nominal_utc"])
    return deepcopy(v)


def grant_identity(value):
    v = {
        k: deepcopy(x)
        for k, x in value.items()
        if k not in ("digest", "revision", "status", "acked", "fenced_permits", "eligible_keys", "controller_id")
    }
    for p in v["permits"]:
        d = p["delivery"]
        p["delivery"] = {k: d[k] for k in ("contract", "submission", "digest", "run_id", "attempt_id")}
    v["artifacts"] = {
        k: (
            [{z: x[z] for z in ("ref", "expires_at")} for x in xs]
            if isinstance(xs, list)
            else {z: xs[z] for z in ("ref", "expires_at")}
        )
        for k, xs in v["artifacts"].items()
    }
    return v


def grant_digest(value):
    return offline_fingerprint(grant_identity(value))


def validate_grant(value):
    v = closed(value, GRANT_FIELDS)
    if v["contract"] != CONTRACT or type(v["schema_version"]) is not int or v["schema_version"] != 1:
        raise FleetError("fleet_offline_version_incompatible", 409)
    for k in ("id", "account_id", "schedule_id", "plan_key"):
        identifier(v[k])
    for k in ("schedule_revision", "authority_epoch", "revision"):
        integer(v[k], 1)
    _target(v["target"])
    _sha(v["plan_digest"])
    _sha(v["digest"])
    if v["controller_id"] is not None:
        _sha(v["controller_id"])
    _calendar_pin(v["calendar_rules"])
    if (
        v["owner_kind"] not in ("server", "device")
        or v["status"] not in ("active", "revoke_pending", "fenced", "closed")
        or type(v["acked"]) is not bool
    ):
        raise FleetError("fleet_invalid_schema")
    if not instant(v["issued_at"]) < instant(v["expires_at"]):
        raise FleetError("fleet_offline_expired", 409)
    if not isinstance(v["permits"], list) or not 1 <= len(v["permits"]) <= MAX_PERMITS:
        raise FleetError("fleet_offline_capacity", 409)
    keys = []
    totals = dict.fromkeys(KEYS, 0)
    for p in v["permits"]:
        closed(p, {"operation_key", "nominal_utc", "not_before", "deadline", "delivery"})
        identifier(p["operation_key"])
        if p["nominal_utc"] is not None:
            instant(p["nominal_utc"])
        if not instant(v["issued_at"]) <= instant(p["not_before"]) < instant(p["deadline"]) <= instant(v["expires_at"]):
            raise FleetError("fleet_offline_expired", 409)
        d = validate_delivery(p["delivery"])
        r = d["submission"]["request"]
        if (r["account_id"], r["target"], r["operation_key"]) != (
            v["account_id"],
            v["target"],
            p["operation_key"],
        ) or d["submission"]["spec"]["deadline"] != p["deadline"]:
            raise FleetError("fleet_offline_binding_changed", 409)
        for k in KEYS:
            totals[k] += r["authorization"]["ceilings"][k]
        keys.append(p["operation_key"])
    if len(keys) != len(set(keys)) or closed(v["ceilings"], KEYS) != totals:
        raise FleetError("fleet_offline_binding_changed", 409)
    for k in ("eligible_keys", "fenced_permits"):
        if (
            not isinstance(v[k], list)
            or any(not isinstance(x, str) for x in v[k])
            or len(v[k]) != len(set(v[k]))
            or set(v[k]) - set(keys)
        ):
            raise FleetError("fleet_invalid_schema")
    if set(v["eligible_keys"]) & set(v["fenced_permits"]):
        raise FleetError("fleet_offline_binding_changed", 409)
    for x in closed(v["byte_limits"], {"staging_bytes", "output_bytes", "protocol_bytes", "retained_bytes"}).values():
        integer(x, 1)
    for x in closed(v["resources"], {"memory_bytes", "cpu_millicores", "processes", "disk_bytes"}).values():
        integer(x, 1)
    a = closed(v["artifacts"], {"code", "inputs"})
    if not isinstance(a["inputs"], list) or len(a["inputs"]) > 1:
        raise FleetError("fleet_invalid_schema")
    for x in [a["code"]] + a["inputs"]:
        closed(x, {"ref", "body", "availability", "expires_at"})
        instant(x["expires_at"])
        if x["availability"] == "available":
            blob_bytes(x["body"], x["ref"])
        elif x["availability"] not in ("expired", "unavailable") or x["body"] is not None:
            raise FleetError("fleet_invalid_schema")
    for p in v["permits"]:
        spec = p["delivery"]["submission"]["spec"]
        if spec["code"] != a["code"]["ref"] or spec["inputs"] != [x["ref"] for x in a["inputs"]]:
            raise FleetError("fleet_offline_binding_changed", 409)
    if grant_digest(v) != v["digest"]:
        raise FleetError("fleet_offline_binding_changed", 409)
    offline_wire(v)
    return deepcopy(v)


def validate_sync(value):
    v = closed(
        value,
        {
            "contract",
            "schema_version",
            "mandatory_features",
            "controller_id",
            "closing",
            "local_enabled",
            "acks",
            "fences",
            "starts",
        },
    )
    negotiate(v)
    _sha(v["controller_id"])
    if type(v["closing"]) is not bool or type(v["local_enabled"]) is not bool:
        raise FleetError("fleet_invalid_schema")
    for k in ("acks", "fences", "starts"):
        if not isinstance(v[k], list) or len(v[k]) > 8:
            raise FleetError("fleet_offline_capacity", 409)
    n = 0
    for kind in ("acks", "fences", "starts"):
        for x in v[kind]:
            fields = {"grant_id", "digest"} | (
                {"permit_keys"}
                if kind == "fences"
                else {"operation_key", "attempt_id", "target_task_id", "target_run_id", "controller_id"}
                if kind == "starts"
                else set()
            )
            closed(x, fields)
            identifier(x["grant_id"])
            _sha(x["digest"])
            if kind == "starts":
                for k in ("operation_key", "attempt_id", "target_task_id", "target_run_id"):
                    identifier(x[k])
                _sha(x["controller_id"])
            if kind == "fences":
                if (
                    not isinstance(x["permit_keys"], list)
                    or any(not isinstance(k, str) for k in x["permit_keys"])
                    or len(x["permit_keys"]) != len(set(x["permit_keys"]))
                ):
                    raise FleetError("fleet_invalid_schema")
                for key in x["permit_keys"]:
                    identifier(key)
                n += len(x["permit_keys"])
    if n > 8:
        raise FleetError("fleet_offline_capacity", 409)
    offline_wire(v)
    return deepcopy(v)


def validate_sync_reply(value):
    v = closed(
        value,
        {"contract", "schema_version", "target", "server_time", "grants", "schedules", "receipts"}
        | ({"terminal_only"} if isinstance(value, dict) and "terminal_only" in value else set()),
    )
    if "terminal_only" in v and type(v["terminal_only"]) is not bool:
        raise FleetError("fleet_invalid_schema")
    if v["contract"] != CONTRACT or type(v["schema_version"]) is not int or v["schema_version"] != 1:
        raise FleetError("fleet_offline_version_incompatible", 409)
    _target(v["target"])
    instant(v["server_time"])
    if not isinstance(v["grants"], list) or len(v["grants"]) > 8:
        raise FleetError("fleet_offline_capacity", 409)
    for g in v["grants"]:
        validate_grant(g)
        if g["target"] != v["target"]:
            raise FleetError("fleet_target_mismatch", 403)
    if sum(len(g["permits"]) for g in v["grants"]) > 8:
        raise FleetError("fleet_offline_capacity", 409)
    if not isinstance(v["schedules"], list) or len(v["schedules"]) > 8:
        raise FleetError("fleet_offline_capacity", 409)
    for s in v["schedules"]:
        validate_schedule(s)
    if not isinstance(v["receipts"], list) or len(v["receipts"]) > 24:
        raise FleetError("fleet_offline_capacity", 409)
    for r in v["receipts"]:
        closed(r, {"kind", "grant_id", "digest", "operation_key", "status"})
        identifier(r["grant_id"])
        _sha(r["digest"])
        if r["operation_key"] is not None:
            identifier(r["operation_key"])
        if r["kind"] not in ("ack", "fence", "start") or r["status"] != "recorded":
            raise FleetError("fleet_invalid_schema")
    offline_wire(v)
    return deepcopy(v)


def validate_snapshot(value):
    v = closed(
        value,
        {
            "contract",
            "schema_version",
            "capabilities",
            "schedules",
            "grants",
            "occurrences",
            "accounting",
            "server_time",
            "device_observations",
        },
    )
    if v["contract"] != CONTRACT or type(v["schema_version"]) is not int or v["schema_version"] != 1:
        raise FleetError("fleet_offline_version_incompatible", 409)
    if v["capabilities"] != manifest():
        raise FleetError("fleet_offline_version_incompatible", 409)
    instant(v["server_time"])
    for k, maximum in (("schedules", 8), ("grants", 4), ("occurrences", 8)):
        if not isinstance(v[k], list) or len(v[k]) > maximum:
            raise FleetError("fleet_offline_capacity", 409)
    for s in v["schedules"]:
        validate_schedule(s)
    for g in v["grants"]:
        validate_grant(g)
    if not isinstance(v["device_observations"], list) or len(v["device_observations"]) > 8:
        raise FleetError("fleet_offline_capacity", 409)
    seen = set()
    for o in v["device_observations"]:
        closed(o, {"target", "controller_id", "local_enabled", "received_at", "closing"})
        _target(o["target"])
        _sha(o["controller_id"])
        instant(o["received_at"])
        if type(o["local_enabled"]) is not bool or type(o["closing"]) is not bool:
            raise FleetError("fleet_invalid_schema")
        identity = offline_fingerprint(dict(target=o["target"], controller_id=o["controller_id"]))
        if identity in seen:
            raise FleetError("fleet_invalid_schema")
        seen.add(identity)
    for o in v["occurrences"]:
        closed(
            o,
            {
                "schedule_id",
                "nominal_utc",
                "grant_id",
                "operation_key",
                "run_id",
                "attempt_id",
                "authority_epoch",
                "state",
                "delivery",
                "result_sync",
            },
        )
        for k in ("schedule_id", "grant_id", "operation_key", "run_id", "attempt_id"):
            identifier(o[k])
        integer(o["authority_epoch"], 1)
        if o["nominal_utc"] is not None:
            instant(o["nominal_utc"])
        d = validate_delivery(o["delivery"])
        if (d["run_id"], d["attempt_id"], d["submission"]["request"]["operation_key"]) != (
            o["run_id"],
            o["attempt_id"],
            o["operation_key"],
        ):
            raise FleetError("fleet_offline_binding_changed", 409)
        if o["state"] not in ("issued", "started", "fenced") or o["result_sync"] not in (
            "pending",
            "server_committed",
            "unavailable",
        ):
            raise FleetError("fleet_invalid_schema")
    a = closed(
        v["accounting"], {"source", "reserved", "consumed", "unknown", "available", "measured_usage", "observed_at"}
    )
    if a["source"] != "existing_per_run_reservations" or a["measured_usage"] is not None:
        raise FleetError("fleet_invalid_schema")
    for k in ("reserved", "consumed", "unknown", "available"):
        for x in closed(a[k], KEYS).values():
            integer(x)
    instant(a["observed_at"])
    return deepcopy(v)


def validate_user_reply(value, kind=None, resource_id=None, body=None):
    v = closed(value, {"command_id", "kind", "request_digest", "result"})
    identifier(v["command_id"])
    _sha(v["request_digest"])
    if v["kind"] not in ("save_schedule", "schedule_command", "issue_grant", "revoke_grant") or (
        kind is not None and kind != v["kind"]
    ):
        raise FleetError("fleet_offline_binding_changed", 409)
    if body is not None:
        if v["command_id"] != body["command_id"] or v["request_digest"] != offline_fingerprint(
            dict(kind=v["kind"], resource_id=resource_id, body=body)
        ):
            raise FleetError("fleet_offline_binding_changed", 409)
    if v["kind"] in ("save_schedule", "schedule_command"):
        r = closed(v["result"], {"schedule", "grant"})
        validate_schedule(r["schedule"])
        if resource_id is not None and r["schedule"]["id"] != resource_id:
            raise FleetError("fleet_offline_binding_changed", 409)
        if r["grant"] is not None:
            validate_grant(r["grant"])
    else:
        r = closed(v["result"], {"grant"})
        validate_grant(r["grant"])
        if resource_id is not None and r["grant"]["id"] != resource_id:
            raise FleetError("fleet_offline_binding_changed", 409)
    return deepcopy(v)
