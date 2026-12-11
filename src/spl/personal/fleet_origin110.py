"""Durable non-executing origin over the same public Server delivery API."""

from spl.fleet import FleetError, closed, fingerprint, identifier, wire
from spl.fleet.delivery110 import observe, validate_delivery, validate_submission
from .database import decode
from .restore15 import pending, archived


class FleetDeliveryOrigin:
    MAX_DELIVERY_POSTS = 3

    def __init__(self, store, *, transport=None, account_id=None):
        self.store, self.transport, self.account_id = store, transport, account_id

    def _guard(self, key):
        if pending(self.store.home) or archived(self.store.home, "fleet", key):
            raise FleetError("fleet_restored_binding_archived", 403)
        if self.transport is None:
            raise FleetError("fleet_remote_execution_disabled", 409)

    def submit(self, value):
        value = validate_submission(value)
        r = value["request"]
        key = r["operation_key"]
        self._guard(key)
        if r["account_id"] != self.account_id or r["origin_installation_id"] != self.store.installation_id:
            raise FleetError("fleet_origin_mismatch", 403)
        hashed = fingerprint(value)
        with self.store.transaction() as c:
            old = c.execute("SELECT * FROM fleet110_origins WHERE operation_key=?", (key,)).fetchone()
            if old and (old["digest"] != hashed or old["authority"] != self.transport.authority):
                raise FleetError("fleet_idempotency_conflict", 409)
            if not old:
                c.execute(
                    "INSERT INTO fleet110_origins VALUES(?,?,?,?,NULL)",
                    (key, self.transport.authority, hashed, wire(value).decode()),
                )
                self._event(c, key, "prepared")
            elif not c.execute("SELECT 1 FROM fleet111_origin_events WHERE operation_key=?", (key,)).fetchone():
                # An old r02 row may already have consumed its first send. Do
                # not silently give migration three additional delivery slots.
                self._event(c, key, "legacy_confirmed" if old["body"] else "legacy_unknown")
        if old:
            try:
                return self._record(key, self.transport.read(key))
            except FleetError as exc:
                # Exact authenticated selected-authority/key absence only.
                # Generic404,403,timeout and any previously observed receipt
                # never permit resend. The Server dedups original key+digest.
                if exc.code != "fleet_delivery_not_found" or exc.status != 404:
                    raise
                if self._row(key)["body"] is not None:
                    raise FleetError("fleet_origin_history_missing", 409) from None
        return self._deliver(key)

    @staticmethod
    def _event(c, key, phase, code=None):
        seq = c.execute(
            "SELECT COALESCE(MAX(seq),0)+1 FROM fleet111_origin_events WHERE operation_key=?", (key,)
        ).fetchone()[0]
        c.execute("INSERT INTO fleet111_origin_events VALUES(?,?,?,?)", (key, seq, phase, code))

    def _deliver(self, key):
        self._guard(key)
        with self.store.transaction() as c:
            row = c.execute("SELECT * FROM fleet110_origins WHERE operation_key=?", (key,)).fetchone()
            value = decode(row["submission"])
            if (
                row["authority"] != self.transport.authority
                or value["request"]["account_id"] != self.account_id
                or value["request"]["origin_installation_id"] != self.store.installation_id
            ):
                raise FleetError("fleet_origin_mismatch", 403)
            observed = row["body"] is not None
            if not observed:
                used = c.execute(
                    "SELECT COUNT(*) FROM fleet111_origin_events WHERE operation_key=? AND phase IN ('delivery_intent','legacy_unknown','legacy_confirmed')",
                    (key,),
                ).fetchone()[0]
                if used >= self.MAX_DELIVERY_POSTS:
                    raise FleetError("fleet_origin_retry_exhausted", 409)
                self._event(c, key, "delivery_intent")
                self.store._hit("fleet111_origin_before_send_commit")
        if observed:
            return self._record(key, self.transport.read(key))
        try:
            result = self.transport.submit(value)
        except Exception as exc:
            # This records uncertainty rather than declaring the code/key
            # unused. A later explicit submit must read back before delivery.
            code = exc.code if isinstance(exc, FleetError) else "fleet_transport_unknown"
            with self.store.transaction() as c:
                self._event(c, key, "delivery_unknown", code)
            raise
        return self._record(key, result)

    def _row(self, key):
        identifier(key)
        with self.store.transaction() as c:
            row = c.execute("SELECT * FROM fleet110_origins WHERE operation_key=?", (key,)).fetchone()
        if row is None:
            raise FleetError("fleet_delivery_not_found", 404)
        return row

    def _record(self, key, value):
        value = validate_delivery(value)
        with self.store.transaction() as c:
            row = c.execute("SELECT * FROM fleet110_origins WHERE operation_key=?", (key,)).fetchone()
            if row is None or value["digest"] != row["digest"] or value["submission"] != decode(row["submission"]):
                raise FleetError("fleet_binding_changed", 409)
            if row["body"]:
                observe(decode(row["body"]), value)
            if row["body"] != wire(value).decode():
                self._event(c, key, "confirmed")
            c.execute("UPDATE fleet110_origins SET body=? WHERE operation_key=?", (wire(value).decode(), key))
        return dict(delivery=value, executable=False, archived=False, observation="current")

    def read(self, key, *, refresh=False):
        row = self._row(key)
        if refresh:
            self._guard(key)
            if (
                row["authority"] != self.transport.authority
                or decode(row["submission"])["request"]["account_id"] != self.account_id
            ):
                raise FleetError("fleet_origin_mismatch", 403)
            return self._record(key, self.transport.read(key))
        is_archived = pending(self.store.home) or archived(self.store.home, "fleet", key)
        return dict(
            delivery=decode(row["body"]) if row["body"] else None,
            submission_digest=row["digest"],
            observation="cached" if row["body"] and not is_archived else "unknown",
            archived=is_archived,
            executable=False,
        )

    def cancel(self, key):
        self.read(key, refresh=True)
        return self._record(key, self.transport.cancel(key))
