"""Purpose-scoped original receipt recovery; never execution authority."""

from copy import deepcopy
from . import FleetError, closed, identifier, instant
from .delivery110 import sha

CONTRACT = "spl.device_fleet.terminal/v1"
FEATURE = "terminal_recovery115"
MODES = {"current", "automatic_late", "owner_required", "owner_window", "revoked", "disabled", "epoch_mismatch"}
ACTIONS = {
    "continue_original_receipts",
    "owner_authorize_original_receipts",
    "repair_original_binding",
    "revoke_then_reenroll_when_settled",
    "contact_owner",
}


def validate_status(value):
    v = closed(
        value,
        {
            "contract",
            "operation_key",
            "run_id",
            "attempt_id",
            "digest",
            "target",
            "mode",
            "expires_at",
            "next_action",
            "execution_authorized",
        },
    )
    if (
        v["contract"] != CONTRACT
        or not isinstance(v["mode"], str)
        or v["mode"] not in MODES
        or not isinstance(v["next_action"], str)
        or v["next_action"] not in ACTIONS
        or v["execution_authorized"] is not False
    ):
        raise FleetError("fleet_invalid_schema")
    for k in ("operation_key", "run_id", "attempt_id"):
        identifier(v[k])
    sha(v["digest"])
    t = closed(v["target"], {"machine_id", "installation_id", "connection_id", "connection_epoch"})
    for x in t.values():
        identifier(x)
    if v["expires_at"] is not None:
        instant(v["expires_at"])
    return deepcopy(v)
