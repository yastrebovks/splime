"""Closed text-only Fleet protocol. Validation conveys no authority."""
from __future__ import annotations

from copy import deepcopy
from ._content import standalone

from . import FleetError, closed, fingerprint, identifier, integer
from .delivery110 import sha

PROFILE = "spl.device_fleet.chat.text/v1"
# The stored request format stays v1. Only admission needs the new wire profile.
ADMISSION_PROFILE = "spl.device_fleet.chat.text/v2"
RECOVERY_PROFILE = "spl.device_fleet.chat.text/v3"
RECOVERY = frozenset(("capabilities","close_missing","guard_refused"))


def wire_profile(verb, payload):
    if verb in RECOVERY or verb=="start" and "fence" in payload:
        return RECOVERY_PROFILE
    return ADMISSION_PROFILE if verb in ADMISSION else PROFILE


ADMISSION = frozenset(("catalog","pool","submit","offer","accept","go","start","invite","accept_invite"))
OPERATIONS = RECOVERY | frozenset((
    "binding", "catalog", "pool", "receiver", "pause", "revoke", "submit", "offer", "accept",
    "go", "start", "renew", "queue_refused", "end_unmeasured", "fragment", "read", "terminal", "ack", "discard", "status", "lookup", "cancel",
    "invitations", "invite", "accept_invite", "leave", "withdraw", "decline",
))
MAX_FRAGMENT = 8192
MAX_TOTAL = 262144
MAX_PARTS = 256
METRICS = {"tasks", "actions", "tokens", "canonical_ms"}
BOUNDS = {"input_tokens": 4096, "output_tokens": 1024, "active_ms": 60000}
PEER = {"machine_id", "installation_id", "connection_id", "connection_epoch"}


def peer(value):
    for v in closed(value, PEER).values():
        identifier(v)
    return deepcopy(value)


def model(value):
    for key, v in closed(value, {"profile", "revision", "runtime", "file_digest"}).items():
        if key == "file_digest":
            sha(v)
        else:
            identifier(v)
    return deepcopy(value)


def limits(value):
    for key, v in closed(value, set(BOUNDS)).items():
        if integer(v, 1) > BOUNDS[key]:
            raise FleetError("quota_exceeded", 429)
    return deepcopy(value)


def envelope(value):
    limits(value)
    return dict(tasks=1, actions=1, tokens=value["input_tokens"] + value["output_tokens"],
                canonical_ms=value["active_ms"])


def has_content(text):
    """Test complete, validated text without changing wire bytes or boundaries."""
    return standalone.search(text) is not None


# Compatibility for existing callers. Never apply this rule per fragment.
has_request = has_content


def text(value, maximum=MAX_FRAGMENT):
    block(value,maximum)
    if not value.strip():
        raise FleetError("unsupported_input")
    return value


def block(value, maximum=MAX_FRAGMENT):
    if not isinstance(value, str) or not value or "\0" in value:
        raise FleetError("unsupported_input")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeError:
        raise FleetError("unsupported_input") from None
    if size > maximum:
        raise FleetError("fleet_payload_too_large", 413)
    return value


def request(value):
    v = closed(value, {"profile", "operation_id", "authority", "target", "pool_id",
                       "pool_revision", "grant_id", "grant_revision", "model", "limits", "consent"})
    if v["profile"] != PROFILE:
        raise FleetError("capability_missing", 409)
    identifier(v["operation_id"])
    sha(v["authority"])
    peer(v["target"])
    identifier(v["pool_id"])
    integer(v["pool_revision"], 1)
    if v["grant_id"] is not None:
        identifier(v["grant_id"])
        integer(v["grant_revision"], 1)
    elif integer(v["grant_revision"]) != 0:
        raise FleetError("grant_changed", 409)
    model(v["model"])
    limits(v["limits"])
    if v["consent"] != "single_user_message":
        raise FleetError("consent_required", 403)
    return deepcopy(v)


def fragment(value):
    v = closed(value, {"attempt", "seq", "text"})
    identifier(v["attempt"])
    if integer(v["seq"], 1) > MAX_PARTS:
        raise FleetError("sequence_invalid", 409)
    block(v["text"])
    return deepcopy(v)


def terminal(value, budget):
    extended = isinstance(value, dict) and "delivery" in value
    v = closed(value, {"attempt", "outcome", "parts", "usage"} | ({"delivery"} if extended else set()))
    if extended and (v["outcome"] != "succeeded" or v["delivery"] not in ("lost", "cancelled")):
        raise FleetError("invalid_terminal")
    identifier(v["attempt"])
    parts = integer(v["parts"])
    if v["outcome"] not in ("no_start", "succeeded", "cancelled", "failed") or parts > MAX_PARTS:
        raise FleetError("invalid_terminal")
    if v["outcome"] == "succeeded" and not parts and not extended:
        raise FleetError("incomplete_answer", 409)
    counted = int(v["outcome"] != "no_start")
    if not counted and parts:
        raise FleetError("invalid_terminal")
    for k, actual in closed(v["usage"], METRICS).items():
        if integer(actual) > budget[k] or (not counted and actual):
            raise FleetError("fleet_usage_exceeds_envelope", 409)
        if v["outcome"] == "succeeded" and not actual:
            raise FleetError("invalid_terminal")
        if k in ("tasks", "actions") and actual != counted:
            raise FleetError("invalid_terminal")
    return fingerprint(v)
