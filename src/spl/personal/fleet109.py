"""Origin-only remote Run projection, separate from local execution receipts."""

from __future__ import annotations

from spl.fleet import FleetError, observe, closed, validate_projection, validate_request, wire
from .database import decode
from .restore15 import archived, pending


class FleetOrigin:
    """No configured transport in DF-A. Tests may supply a controlled adapter.

    DF-B must supply a bounded authenticated account transport and reenrollment;
    this class has no HTTP client, scheduler, automatic retries or local fallback.
    """

    def __init__(self, store, *, transport=None, account_id=None):
        self.store, self.transport, self.account_id = store, transport, account_id

    def attach(self, value):
        value = closed(value, {"server_run_id", "request"})
        request = validate_request(value["request"])
        if request["origin_installation_id"] != self.store.installation_id:
            raise FleetError("fleet_origin_mismatch", 403)
        if pending(self.store.home) or archived(self.store.home, "fleet", request["operation_key"]):
            raise FleetError("fleet_restored_binding_archived", 403)
        if self.transport is None:
            raise FleetError("fleet_remote_execution_disabled", 409)
        if self.account_id != request["account_id"]:
            raise FleetError("fleet_account_mismatch", 403)
        # Existing Run only; no local admit(), outcome() or Task creation.
        projection = self.transport.attach(value["server_run_id"], request)
        return self._record(projection, expected_request=request, expected_run=value["server_run_id"])

    def refresh(self, key):
        old = self.read(key)
        if old["archived"]:
            raise FleetError("fleet_restored_binding_archived", 403)
        if self.transport is None:
            raise FleetError("fleet_remote_execution_disabled", 409)
        if old["projection"]["request"]["account_id"] != self.account_id:
            raise FleetError("fleet_account_mismatch", 403)
        projection = self.transport.read(key)
        return self._record(
            projection, expected_request=old["projection"]["request"], expected_run=old["projection"]["server_run_id"]
        )

    def _record(self, projection, *, expected_request, expected_run):
        projection = validate_projection(projection)
        if projection["request"] != expected_request or projection["server_run_id"] != expected_run:
            raise FleetError("fleet_binding_changed", 409)
        key = expected_request["operation_key"]
        with self.store.transaction() as conn:
            row = conn.execute(
                "SELECT body FROM fleet109_projections WHERE operation_key=? ORDER BY revision DESC LIMIT 1", (key,)
            ).fetchone()
            if row:
                old = decode(row["body"])
                observe(old, projection)
                if old == projection:
                    return dict(projection=old, archived=False, executable=False)
            conn.execute(
                "INSERT INTO fleet109_projections VALUES(?,?,?)",
                (key, projection["revision"], wire(projection).decode()),
            )
        return self.read(key)

    def read(self, key):
        from spl.fleet import identifier

        identifier(key)
        with self.store.transaction() as conn:
            row = conn.execute(
                "SELECT body FROM fleet109_projections WHERE operation_key=? ORDER BY revision DESC LIMIT 1", (key,)
            ).fetchone()
        if row is None:
            raise FleetError("fleet_unbound_run", 404)
        return dict(
            projection=decode(row["body"]),
            archived=pending(self.store.home) or archived(self.store.home, "fleet", key),
            executable=False,
        )
