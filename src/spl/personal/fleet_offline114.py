"""Finite authenticated offline permits over existing Personal Task/dispatch.

The companion records identity and original receipts, never another executable
queue or cost ledger. Ordinary delivery GO flags are never synthesized.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import json
import time
import secrets

# Volatile controller continuity is intentionally not reconstructible from a
# copied SQLite file. Workers only consume an already durable original start.
_CONTINUITY = {}

from spl.fleet import FleetError, fingerprint, instant, wire
from spl.fleet.delivery110 import blob_bytes, observe
from .database import decode, encode
from .restore15 import pending, archived


class Clock:
    def wall(self):
        return time.time()

    def monotonic(self):
        return time.monotonic()

    def live(self, witness):
        from .dispatch_process import alive

        return alive(witness)


def _clock(store):
    return getattr(store, "offline114_clock", None) or Clock()


def _now(store, anchor, *, terminal_proof=False):
    clock = _clock(store)
    mono = clock.monotonic()
    wall = clock.wall()
    if (
        not anchor.get("valid")
        or anchor.get("restart_blocked")
        or (anchor.get("authorization_blocked") and not terminal_proof)
        or anchor.get("home") != str(store.home)
        or not clock.live(anchor["witness"])
    ):
        raise FleetError("fleet_offline_revalidation_required", 409)
    if (
        mono < anchor.get("high_mono", anchor["mono"])
        or wall < anchor.get("high_wall", anchor["wall"])
        or wall + 1 < anchor["wall"] + (mono - anchor["mono"])
    ):
        raise FleetError("fleet_offline_clock_unknown", 409)
    # Anchor at request BEGIN, not reply receipt: network time cannot extend it.
    return anchor["server"] + (mono - anchor["mono"])


def _event(c, identity, kind, body):
    seq = c.execute("SELECT COALESCE(MAX(seq),0)+1 FROM fleet114_events WHERE identity=?", (identity,)).fetchone()[0]
    c.execute("INSERT INTO fleet114_events VALUES(?,?,?,?)", (identity, seq, kind, encode(body)))


def _permit(grant, key):
    for p in grant["permits"]:
        if p["operation_key"] == key:
            return p
    raise FleetError("fleet_offline_binding_changed", 409)


def _guard(store, c, occ, *, physical=False):
    from spl.fleet.offline114 import validate_grant

    if pending(store.home) or archived(store.home, "offline_grant", occ["grant_id"]):
        raise FleetError("fleet_restored_binding_archived", 403)
    control = c.execute("SELECT enabled FROM fleet114_control WHERE scope=?", (occ["scope"],)).fetchone()
    if control is None or not control[0]:
        raise FleetError("fleet_offline_permission_required", 409)
    row = c.execute("SELECT * FROM fleet114_grants WHERE scope=? AND id=?", (occ["scope"], occ["grant_id"])).fetchone()
    if row is None:
        raise FleetError("fleet_offline_binding_changed", 409)
    g = validate_grant(decode(row["body"]))
    p = _permit(g, occ["operation_key"])
    anchor = decode(row["anchor"])
    if g["digest"] != row["digest"] or p["delivery"]["digest"] != occ["digest"]:
        raise FleetError("fleet_offline_binding_changed", 409)
    if g["controller_id"] != anchor.get("continuity"):
        raise FleetError("fleet_offline_revalidation_required", 409)
    continuity = _CONTINUITY.get((str(store.home), occ["scope"], fingerprint(anchor["witness"])), {})
    if continuity.get("authorization_blocked"):
        raise FleetError("fleet_offline_revalidation_required", 409)
    now = _now(store, anchor)
    if g["status"] != "active" or occ["operation_key"] in g["fenced_permits"] or occ["state"] == "fenced":
        raise FleetError("fleet_offline_revoked", 409)
    if now >= instant(g["expires_at"]).timestamp() or now >= instant(p["deadline"]).timestamp():
        raise FleetError("fleet_offline_expired", 409)
    if now < instant(p["not_before"]).timestamp() or occ["operation_key"] not in g["eligible_keys"]:
        raise FleetError("fleet_offline_not_eligible", 409)
    if g["owner_kind"] == "server" and _clock(store).monotonic() - anchor["mono"] > 5:
        raise FleetError("fleet_offline_revalidation_required", 409)
    if physical and (occ["state"] != "started" or occ["start_body"] is None):
        raise FleetError("fleet_offline_start_receipt_required", 409)
    clock = _clock(store)
    anchor.update(high_wall=clock.wall(), high_mono=clock.monotonic())
    c.execute(
        "UPDATE fleet114_grants SET anchor=? WHERE scope=? AND id=?", (encode(anchor), occ["scope"], occ["grant_id"])
    )
    return g, p


def start_guard(store, c, task, *, physical=False):
    occ = c.execute("SELECT * FROM fleet114_occurrences WHERE task_id=?", (task["id"],)).fetchone()
    if occ is None:
        raise FleetError("fleet_offline_binding_changed", 409)
    _guard(store, c, occ, physical=physical)


def archive_restore(conn, marker):
    """Metadata-only Manager restore fence; old permits never become consent."""
    from .deployment15 import archive_offline_restore

    return archive_offline_restore(conn, marker)


class OfflineAgent:
    """Only device transport installs grants; no LocalAPI/renderer import path."""

    def __init__(self, target, *, clock=None):
        self.target = target
        self.store = target.store
        self.transport = target.transport
        self.scope = target.progress_scope
        if clock is not None:
            self.store.offline114_clock = clock
        key = (str(self.store.home), self.scope, fingerprint(target.control.witness))
        self.continuity = _CONTINUITY.setdefault(
            key, dict(token=secrets.token_hex(32), states={}, wall=None, mono=None)
        )
        self.close_result = None
        self.receipt_scope = fingerprint(dict(target_scope=self.scope, purpose="receipt_cursor116"))
        self.protocol_scope = fingerprint(
            dict(target_scope=self.scope, purpose="offline_protocol114", schema_version=1)
        )
        target.offline = self

    def enabled(self):
        with self.store.transaction() as c:
            r = c.execute("SELECT enabled FROM fleet114_control WHERE scope=?", (self.scope,)).fetchone()
        return bool(r and r[0])

    def enable(self, enabled=True):
        if type(enabled) is not bool:
            raise FleetError("fleet_invalid_schema")
        if pending(self.store.home):
            raise FleetError("fleet_restored_binding_archived", 403)
        with self.store.transaction() as c:
            c.execute(
                "INSERT INTO fleet114_control VALUES(?,?) ON CONFLICT(scope) DO UPDATE SET enabled=excluded.enabled",
                (self.scope, int(enabled)),
            )
            _event(c, self.scope, "local_permission", dict(enabled=enabled))
        return dict(offline_enabled=enabled, execution_started=False)

    def owns_task(self, task_id):
        with self.store.transaction() as c:
            return c.execute("SELECT 1 FROM fleet114_occurrences WHERE task_id=?", (task_id,)).fetchone() is not None

    def _rows(self, *, new_work=False):
        # Tombstones stay durable; helper working sets contain at most eight
        # live permits, not every historical grant body in the database.
        where = "g.scope=? AND json_extract(g.body,'$.status')!='closed'"
        if new_work:
            where += " AND json_extract(g.body,'$.status')='active' AND COALESCE(json_extract(g.anchor,'$.restart_blocked'),0)=0 AND EXISTS(SELECT 1 FROM fleet114_occurrences o LEFT JOIN tasks t ON t.id=o.task_id WHERE o.scope=g.scope AND o.grant_id=g.id AND o.state IN('reserved','accepted') AND (o.task_id IS NULL OR t.state IN('queued','waiting_resources')))"
        with self.store.transaction() as c:
            return [
                dict(r)
                for r in c.execute(
                    "SELECT g.* FROM fleet114_grants g WHERE " + where + " ORDER BY g.rowid DESC LIMIT 8", (self.scope,)
                )
            ]

    def _request(self, *, closing=False):
        from spl.fleet.offline114 import CONTRACT, manifest

        acks = []
        fences = []
        starts = []
        with self.store.transaction() as c:
            progress = c.execute("SELECT cursor FROM fleet111_progress WHERE scope=?", (self.receipt_scope,)).fetchone()
            sql = "SELECT rowid,* FROM fleet114_grants WHERE scope=? AND json_extract(body,'$.status')!='closed' AND rowid>? ORDER BY rowid LIMIT 8"
            rows = c.execute(sql, (self.scope, progress[0] if progress else 0)).fetchall()
            if not rows:
                rows = c.execute(sql, (self.scope, 0)).fetchall()
            selected = []
            permits = 0
            from spl.fleet.offline114 import validate_grant

            for row in rows:
                g = validate_grant(decode(row["body"]))
                if permits + len(g["permits"]) > 8:
                    break
                selected.append(row)
                permits += len(g["permits"])
            c.execute(
                "INSERT INTO fleet111_progress VALUES(?,?) ON CONFLICT(scope) DO UPDATE SET cursor=excluded.cursor",
                (self.receipt_scope, selected[-1]["rowid"] if selected else 0),
            )
            for row in selected:
                g = decode(row["body"])
                if g["controller_id"] == self.continuity["token"]:
                    acks.append(dict(grant_id=g["id"], digest=g["digest"]))
                keys = [
                    r[0]
                    for r in c.execute(
                        "SELECT operation_key FROM fleet114_occurrences WHERE scope=? AND grant_id=? AND state='fenced' AND task_id IS NULL",
                        (self.scope, g["id"]),
                    )
                ]
                if keys and g["controller_id"] == self.continuity["token"]:
                    fences.append(dict(grant_id=g["id"], digest=g["digest"], permit_keys=keys))
                # Replay the saved original start until the grant projection
                # closes, including after a new controller loses its final ACK.
                for r in c.execute(
                    "SELECT start_body FROM fleet114_occurrences WHERE scope=? AND grant_id=? AND start_body IS NOT NULL ORDER BY rowid LIMIT 8",
                    (self.scope, g["id"]),
                ):
                    starts.append(decode(r[0]))
        return dict(
            contract=CONTRACT,
            schema_version=1,
            mandatory_features=manifest()["mandatory_features"],
            controller_id=self.continuity["token"],
            closing=closing,
            local_enabled=self.enabled(),
            acks=acks,
            fences=fences,
            starts=starts,
        )

    def _hold_authority(self, exc):
        # A learned definitive refusal cannot become an offline entitlement
        # when the next request loses its transport. Keep original receipts.
        if exc.code == "fleet_transport_unknown" and exc.status >= 500:
            return
        self.continuity["authorization_blocked"] = True
        with self.store.transaction() as c:
            for row in c.execute(
                "SELECT id,anchor FROM fleet114_grants WHERE scope=? AND json_extract(body,'$.status')!='closed' ORDER BY rowid LIMIT 8",
                (self.scope,),
            ).fetchall():
                anchor = decode(row["anchor"])
                anchor["authorization_blocked"] = True
                c.execute(
                    "UPDATE fleet114_grants SET anchor=? WHERE scope=? AND id=?",
                    (encode(anchor), self.scope, row["id"]),
                )
                _event(c, self.scope, "authority_refused", dict(grant_id=row["id"], new_go_blocked=True))

    def sync(self, *, closing=False):
        try:
            self.target.control.require_new_storage()
            request = self._request(closing=closing)
        except FleetError as exc:
            self._hold_authority(exc)
            raise
        groups = list(dict.fromkeys(x["grant_id"] for kind in ("acks", "starts", "fences") for x in request[kind]))
        self.last_sync_recovery = dict(
            status="pending", groups=[dict(grant_id=gid, state="pending", code=None) for gid in groups]
        )
        try:
            reply = self._sync(closing=closing, request=request)
            self._remember_protocol()
            self.last_sync_recovery = dict(
                status="recorded", groups=[dict(grant_id=gid, state="recorded", code=None) for gid in groups]
            )
            return dict(reply, recovery=self.last_sync_recovery)
        except FleetError as exc:
            self._hold_authority(exc)
            # Only this exact, trusted per-original authorization refusal can
            # split an atomic request. Other403/unknown/binding failures abort.
            if exc.code != "fleet_terminal_recovery_required" or exc.status != 403:
                raise
            self.last_sync_recovery = dict(
                status="pending", groups=[dict(grant_id=gid, state="refused", code=exc.code) for gid in groups]
            )
            if len(groups) < 2:
                raise
            outcomes = []
            for gid in groups:
                scoped = dict(
                    request,
                    **{
                        kind: [x for x in request[kind] if x["grant_id"] == gid]
                        for kind in ("acks", "starts", "fences")
                    },
                )
                try:
                    self._sync(closing=closing, request=scoped)
                except FleetError as item:
                    self._hold_authority(item)
                    if item.code != "fleet_terminal_recovery_required" or item.status != 403:
                        raise
                    outcomes.append(dict(grant_id=gid, state="refused", code=item.code))
                else:
                    self._remember_protocol()
                    outcomes.append(dict(grant_id=gid, state="recorded", code=None))
            self._hold_authority(exc)
            self.last_sync_recovery = dict(
                groups=outcomes, status="partial" if any(x["state"] == "recorded" for x in outcomes) else "pending"
            )
            # Local summary, not a Server wire DTO or an all-debts ACK.
            return dict(terminal_only=True, recovery=self.last_sync_recovery, execution_started=False)

    def _remember_protocol(self):
        # Called only after a strictly validated, target-bound sync committed.
        # A feature witness grants neither execution nor terminal authority.
        with self.store.transaction() as c:
            c.execute(
                "INSERT INTO fleet111_progress VALUES(?,1) ON CONFLICT(scope) DO UPDATE SET cursor=1",
                (self.protocol_scope,),
            )

    def _pending_recovery(self):
        # An unforwardable original (e.g. unused permit after controller loss)
        # still owes reconciliation. Missing Task/start is never a NoStart ACK.
        with self.store.transaction() as c:
            more = (
                c.execute(
                    "SELECT 1 FROM fleet114_grants WHERE scope=? AND json_extract(body,'$.status')!='closed' LIMIT 1",
                    (self.scope,),
                ).fetchone()
                is not None
            )
            groups = [
                dict(grant_id=r[0], state="pending", code="receipt_pending")
                for r in c.execute(
                    "SELECT id FROM fleet114_grants WHERE scope=? AND json_extract(body,'$.status')!='closed' ORDER BY rowid LIMIT 8",
                    (self.scope,),
                )
            ]
        return dict(more_pending=more, groups=groups)

    def _sync(self, *, closing=False, request=None):
        from spl.fleet.offline114 import validate_sync_reply, offline_wire

        self.target.control.require_new_storage()
        if request is None:
            request = self._request(closing=closing)
        clock = _clock(self.store)
        mono = clock.monotonic()
        wall = clock.wall()
        reply = validate_sync_reply(self.transport.offline_sync(request))
        if reply["target"] != self.target.target:
            raise FleetError("fleet_target_mismatch", 403)
        if reply.get("terminal_only"):
            return self._terminal_reply(request, reply)
        server = instant(reply["server_time"]).timestamp()
        witness = deepcopy(self.target.control.witness)
        # Validate and stage bounded inline artifact data BEFORE writer mutation.
        for g in reply["grants"]:
            with self.store.transaction() as c:
                known = c.execute(
                    "SELECT 1 FROM fleet114_grants WHERE scope=? AND id=?", (self.scope, g["id"])
                ).fetchone()
            if closing and (g["controller_id"] != self.continuity["token"] or not known):
                raise FleetError("fleet_offline_binding_changed", 409)
            from .timezones18 import rules

            try:
                pin = rules(g["calendar_rules"]["zone"])[1]
            except (KeyError, ValueError):
                raise FleetError("fleet_offline_binding_changed", 409) from None
            if pin != g["calendar_rules"]:
                raise FleetError("fleet_offline_binding_changed", 409)
            if g["account_id"] != self.target.account_id or g["target"] != self.target.target:
                raise FleetError("fleet_target_mismatch", 403)
            for artifact in [g["artifacts"]["code"], *g["artifacts"]["inputs"]]:
                if artifact["availability"] == "available":
                    blob_bytes(artifact["body"], artifact["ref"])
        with self.store.transaction() as c:
            for g in reply["grants"]:
                old = c.execute(
                    "SELECT * FROM fleet114_grants WHERE scope=? AND id=?", (self.scope, g["id"])
                ).fetchone()
                old_anchor = decode(old["anchor"]) if old else None
                if old:
                    previous = decode(old["body"])
                    if old["digest"] != g["digest"] or g["revision"] < previous["revision"]:
                        raise FleetError("fleet_offline_binding_changed", 409)
                    order = ("active", "revoke_pending", "fenced", "closed")
                    if (
                        order.index(g["status"]) < order.index(previous["status"])
                        or previous["acked"]
                        and not g["acked"]
                        or not set(previous["fenced_permits"]) <= set(g["fenced_permits"])
                    ):
                        raise FleetError("fleet_late_projection", 409)
                    for oldp in previous["permits"]:
                        observe(oldp["delivery"], _permit(g, oldp["operation_key"])["delivery"])
                restart = bool(
                    g["controller_id"] != self.continuity["token"]
                    or old_anchor
                    and (
                        old_anchor.get("continuity") != self.continuity["token"]
                        or old_anchor["witness"] != witness
                        or old_anchor["home"] != str(self.store.home)
                        or mono < old_anchor.get("high_mono", old_anchor["mono"])
                        or old_anchor.get("restart_blocked")
                    )
                )
                # Authenticated clock data may narrow validity, never renew the
                # original deadline by moving below an established lower bound.
                lower = server
                if old_anchor:
                    lower = max(
                        old_anchor.get("lower_server", old_anchor["server"]),
                        old_anchor["server"] + max(0, mono - old_anchor["mono"]),
                    )
                anchor = dict(
                    server=max(server, lower),
                    server_observed=server,
                    mono=mono,
                    wall=wall,
                    high_wall=wall,
                    high_mono=mono,
                    lower_server=max(server, lower),
                    witness=witness,
                    home=str(self.store.home),
                    continuity=self.continuity["token"],
                    valid=server + 1 >= lower,
                    restart_blocked=restart,
                    authorization_blocked=False,
                )
                c.execute(
                    "INSERT INTO fleet114_grants VALUES(?,?,?,?,?) ON CONFLICT(scope,id) DO UPDATE SET body=excluded.body,anchor=excluded.anchor",
                    (self.scope, g["id"], g["digest"], offline_wire(g).decode(), encode(anchor)),
                )
                for p in g["permits"]:
                    b = p["delivery"]
                    identity = self.target._identity(b)
                    nominal = p["nominal_utc"] or "manual:" + p["operation_key"]
                    occurrence = fingerprint(
                        dict(
                            authority=self.target.authority,
                            account=self.target.account_id,
                            schedule=g["schedule_id"],
                            nominal=nominal,
                        )
                    )
                    r = c.execute("SELECT * FROM fleet114_occurrences WHERE identity=?", (identity,)).fetchone()
                    if r:
                        if (r["grant_id"], r["digest"], r["occurrence_id"]) != (g["id"], b["digest"], occurrence):
                            raise FleetError("fleet_offline_occurrence_conflict", 409)
                    else:
                        # A newer Server receipt cannot restore a lost local Task.
                        if b["target_task_id"] is not None or b["go_authorized"]:
                            raise FleetError("fleet_offline_revalidation_required", 409)
                        cached = self.continuity["states"].get(p["operation_key"])
                        state, start = ("reserved", None)
                        if cached and (cached[1] is not None or cached[0] != "reserved"):
                            # Missing canonical rows cannot make a known consumed
                            # original slot fresh. Preserve its old receipt only.
                            anchor["restart_blocked"] = True
                            state, start = cached[0], cached[2]
                            _event(c, identity, "rollback_detected", dict(original_task_id=cached[1], state=state))
                        c.execute(
                            "INSERT INTO fleet114_occurrences VALUES(?,?,?,?,?,?,?,?,NULL,?,?,0)",
                            (
                                identity,
                                self.scope,
                                g["id"],
                                p["operation_key"],
                                b["digest"],
                                g["schedule_id"],
                                nominal,
                                occurrence,
                                state,
                                start,
                            ),
                        )
                        _event(
                            c,
                            identity,
                            "permit_received",
                            dict(grant_id=g["id"], digest=g["digest"], operation_key=p["operation_key"]),
                        )
                c.execute(
                    "UPDATE fleet114_grants SET anchor=? WHERE scope=? AND id=?", (encode(anchor), self.scope, g["id"])
                )
                self.store._hit("fleet114_import_before_commit")
            # Successful strict sync is atomic on Server; verify explicit start ACKs.
            for start in request["starts"]:
                expected = dict(
                    kind="start",
                    grant_id=start["grant_id"],
                    digest=start["digest"],
                    operation_key=start["operation_key"],
                    status="recorded",
                )
                if expected not in reply["receipts"]:
                    raise FleetError("fleet_offline_binding_changed", 409)
                c.execute(
                    "UPDATE fleet114_occurrences SET start_acked=1 WHERE scope=? AND operation_key=? AND start_body=?",
                    (self.scope, start["operation_key"], encode(start)),
                )
        # Apply current cancel/revision receipts only after the all-grant commit.
        for g in reply["grants"]:
            for p in g["permits"]:
                identity = self.target._identity(p["delivery"])
                if self.target._row(identity):
                    self.target._record(identity, p["delivery"])
        for g in reply["grants"]:
            if g["status"] == "closed":
                for p in g["permits"]:
                    self.continuity["states"].pop(p["operation_key"], None)
        self._remember()
        # Only a strict authenticated same-context reply may revalidate cached
        # NEWGO. Each returned original keeps its current Server eligibility.
        self.continuity["authorization_blocked"] = False
        return reply

    def _terminal_reply(self, request, reply):
        """Merge original receipts without importing or renewing execution.

        Terminal access is not current execution authentication. Its response
        can narrow an existing projection and acknowledge its saved start, but
        cannot reconstruct rows lost to restore or supply executable artifacts.
        """
        from spl.fleet.offline114 import offline_wire

        # Learning expiry is independent of whether receipt persistence works.
        # A failed SQL commit followed by transport loss cannot restore NEWGO.
        self.continuity["authorization_blocked"] = True
        expected = []
        for kind, items in (("ack", request["acks"]), ("start", request["starts"]), ("fence", request["fences"])):
            for item in items:
                keys = (
                    item["permit_keys"] if kind == "fence" else [item["operation_key"]] if kind == "start" else [None]
                )
                expected.extend(
                    dict(
                        kind=kind,
                        grant_id=item["grant_id"],
                        digest=item["digest"],
                        operation_key=key,
                        status="recorded",
                    )
                    for key in keys
                )
        if sorted(map(fingerprint, expected)) != sorted(map(fingerprint, reply["receipts"])):
            raise FleetError("fleet_offline_binding_changed", 409)
        requested = {x["grant_id"] for kind in ("acks", "starts", "fences") for x in request[kind]}
        returned = [g["id"] for g in reply["grants"]]
        if len(returned) != len(set(returned)) or not requested <= set(returned):
            raise FleetError("fleet_offline_binding_changed", 409)
        # Server may include other independently allowed pagination entries.
        # They are not this request's receipt ACK and cannot acquire local rows.
        reply = dict(reply, grants=[g for g in reply["grants"] if g["id"] in requested])
        with self.store.transaction() as c:
            # Terminal authentication cannot validate a different cached grant
            # omitted from this bounded receipt page either.
            for row in c.execute(
                "SELECT id,anchor FROM fleet114_grants WHERE scope=? AND json_extract(body,'$.status')!='closed' ORDER BY rowid LIMIT 8",
                (self.scope,),
            ).fetchall():
                anchor = decode(row["anchor"])
                anchor["authorization_blocked"] = True
                c.execute(
                    "UPDATE fleet114_grants SET anchor=? WHERE scope=? AND id=?",
                    (encode(anchor), self.scope, row["id"]),
                )
            for g in reply["grants"]:
                row = c.execute(
                    "SELECT * FROM fleet114_grants WHERE scope=? AND id=?", (self.scope, g["id"])
                ).fetchone()
                if row is None:
                    raise FleetError("fleet_offline_revalidation_required", 409)
                old = decode(row["body"])
                if (
                    g["account_id"] != self.target.account_id
                    or g["target"] != self.target.target
                    or row["digest"] != g["digest"]
                    or g["controller_id"] != old["controller_id"]
                    or g["revision"] < old["revision"]
                    or g["eligible_keys"]
                    or g["status"] == "active"
                ):
                    raise FleetError("fleet_offline_binding_changed", 409)
                order = ("active", "revoke_pending", "fenced", "closed")
                if (
                    order.index(g["status"]) < order.index(old["status"])
                    or old["acked"]
                    and not g["acked"]
                    or not set(old["fenced_permits"]) <= set(g["fenced_permits"])
                ):
                    raise FleetError("fleet_late_projection", 409)
                for artifact in [g["artifacts"]["code"], *g["artifacts"]["inputs"]]:
                    if artifact["body"] is not None or artifact["availability"] == "available":
                        raise FleetError("fleet_offline_binding_changed", 409)
                if len(g["permits"]) != len(old["permits"]):
                    raise FleetError("fleet_offline_binding_changed", 409)
                for p in g["permits"]:
                    prior = _permit(old, p["operation_key"])
                    observe(prior["delivery"], p["delivery"])
                    identity = self.target._identity(p["delivery"])
                    occ = c.execute("SELECT * FROM fleet114_occurrences WHERE identity=?", (identity,)).fetchone()
                    if (
                        occ is None
                        or occ["scope"] != self.scope
                        or occ["grant_id"] != g["id"]
                        or occ["operation_key"] != p["operation_key"]
                        or occ["digest"] != p["delivery"]["digest"]
                    ):
                        raise FleetError("fleet_offline_revalidation_required", 409)
                anchor = decode(row["anchor"])
                anchor["authorization_blocked"] = True
                c.execute(
                    "UPDATE fleet114_grants SET body=?,anchor=? WHERE scope=? AND id=?",
                    (offline_wire(g).decode(), encode(anchor), self.scope, g["id"]),
                )
            for start in request["starts"]:
                cursor = c.execute(
                    "UPDATE fleet114_occurrences SET start_acked=1 WHERE scope=? AND operation_key=? AND start_body=?",
                    (self.scope, start["operation_key"], encode(start)),
                )
                if cursor.rowcount != 1:
                    raise FleetError("fleet_offline_binding_changed", 409)
            self.store._hit("fleet115_terminal_before_commit")
        # A failed commit cannot consume an ACK or a cached execution permit.
        self.continuity["authorization_blocked"] = True
        for g in reply["grants"]:
            for p in g["permits"]:
                identity = self.target._identity(p["delivery"])
                if self.target._row(identity):
                    self.target._record(identity, p["delivery"])
        self._remember()
        return reply

    def _remember(self):
        # Only after committed transactions: a rollback cannot consume a slot.
        with self.store.transaction() as c:
            for r in c.execute(
                "SELECT o.operation_key,o.state,o.task_id,o.start_body FROM fleet114_occurrences o JOIN fleet114_grants g ON g.scope=o.scope AND g.id=o.grant_id WHERE o.scope=? AND json_extract(g.body,'$.status')!='closed' ORDER BY o.rowid LIMIT 8",
                (self.scope,),
            ):
                old = self.continuity["states"].get(r["operation_key"])
                value = (r["state"], r["task_id"], r["start_body"])
                if old is None or old[0] == "reserved" or old[0] == "accepted" and value[0] == "started":
                    self.continuity["states"][r["operation_key"]] = value

    def view(self):
        grants = []
        for r in self._rows():
            g = decode(r["body"])
            a = decode(r["anchor"])
            grants.append(
                dict(
                    id=g["id"],
                    digest=g["digest"],
                    status=g["status"],
                    restart_blocked=bool(a.get("restart_blocked") or a.get("continuity") != self.continuity["token"]),
                    clock_valid=bool(a.get("valid")),
                    authorization_blocked=bool(
                        a.get("authorization_blocked") or self.continuity.get("authorization_blocked")
                    ),
                    remediation="fence_original_permits_then_issue_new_grant"
                    if a.get("restart_blocked") or a.get("continuity") != self.continuity["token"]
                    else "authenticated_sync_if_clock_or_authorization_uncertain",
                )
            )
        return dict(
            offline_enabled=self.enabled(),
            grants=grants,
            execution_started=False,
            physical_qualification="NOT_ESTABLISHED",
        )

    def _blob_reader(self, g):
        def read(ref, role):
            values = [g["artifacts"]["code"]] if role == "code" else g["artifacts"]["inputs"]
            for a in values:
                if a["ref"] == ref:
                    if a["availability"] != "available":
                        raise FleetError("fleet_blob_expired", 409)
                    blob_bytes(a["body"], ref)
                    return a
            raise FleetError("fleet_blob_unavailable", 409)

        return read

    def accept(self, g, p):
        b = p["delivery"]
        identity = self.target._identity(b)
        old = self.target._row(identity)
        if old:
            return old["task_id"]
        self.target.control.require_new_storage()
        profile = self.target._preflight(b, blob_reader=self._blob_reader(g))

        def guard(c):
            occ = c.execute("SELECT * FROM fleet114_occurrences WHERE identity=?", (identity,)).fetchone()
            _guard(self.store, c, occ)
            if occ["task_id"] is not None or occ["state"] != "reserved":
                raise FleetError("fleet_offline_occurrence_conflict", 409)

        def bind(c, task_id):
            c.execute(
                "UPDATE fleet114_occurrences SET task_id=?,state='accepted' WHERE identity=?", (task_id, identity)
            )
            _event(c, identity, "task_accepted", dict(task_id=task_id))
            self.store._hit("fleet114_accept_before_commit")

        task = self.target._admit_delivery(b, profile, guard=guard, receipt=bind)
        self._remember()
        return task

    def spawn(self, d, physical_spawn, *, recover_only=False):
        if recover_only or d["cancel_requested"]:
            return physical_spawn(d, recover_only=recover_only)
        self._observe_time()
        with self.store.transaction() as c:
            occ = c.execute("SELECT * FROM fleet114_occurrences WHERE task_id=?", (d["task_id"],)).fetchone()
            if occ["state"] == "started":
                return  # Consumed original effect, reconcile only.
            g, p = _guard(self.store, c, occ)
        self.target._preflight(p["delivery"], blob_reader=self._blob_reader(g))
        with self.store.transaction() as c:
            occ = c.execute("SELECT * FROM fleet114_occurrences WHERE task_id=?", (d["task_id"],)).fetchone()
            _guard(self.store, c, occ)
            if occ["state"] != "accepted":
                raise FleetError("fleet_offline_occurrence_conflict", 409)
            body = dict(
                controller_id=g["controller_id"],
                grant_id=g["id"],
                digest=g["digest"],
                operation_key=p["operation_key"],
                attempt_id=p["delivery"]["attempt_id"],
                target_task_id=d["task_id"],
                target_run_id=d["run_id"],
            )
            c.execute(
                "UPDATE fleet114_occurrences SET state='started',start_body=? WHERE identity=?",
                (encode(body), occ["identity"]),
            )
            c.execute("UPDATE fleet110_targets SET start_intent=1 WHERE identity=?", (occ["identity"],))
            _event(c, occ["identity"], "start_intent", body)
            self.store._hit("fleet114_start_before_commit")
        self._remember()
        physical_spawn(d, recover_only=False)

    def _fence_unused(self, *, force=False):
        # Only this still-live original controller can positively fence its
        # never-admitted permits. Reopen/restore uncertainty retains the reserve.
        with self.store.transaction() as c:
            for row in c.execute(
                "SELECT g.* FROM fleet114_grants g WHERE g.scope=? AND json_extract(g.body,'$.status')!='closed' AND EXISTS(SELECT 1 FROM fleet114_occurrences o WHERE o.scope=g.scope AND o.grant_id=g.id AND o.task_id IS NULL AND o.state='reserved') ORDER BY g.rowid LIMIT 8",
                (self.scope,),
            ).fetchall():
                g = decode(row["body"])
                anchor = decode(row["anchor"])
                if (
                    anchor.get("restart_blocked")
                    or anchor.get("continuity") != self.continuity["token"]
                    or anchor["witness"] != self.target.control.witness
                ):
                    continue
                try:
                    _now(self.store, anchor, terminal_proof=True)
                except FleetError:
                    continue
                enabled = c.execute("SELECT enabled FROM fleet114_control WHERE scope=?", (self.scope,)).fetchone()
                for occ in c.execute(
                    "SELECT * FROM fleet114_occurrences WHERE scope=? AND grant_id=? AND task_id IS NULL AND state='reserved'",
                    (self.scope, g["id"]),
                ).fetchall():
                    cached = self.continuity["states"].get(occ["operation_key"])
                    if cached and (cached[1] is not None or cached[2] is not None or cached[0] != "reserved"):
                        # A copied pre-start DB is not positive no-start proof.
                        # Keep the original in-memory receipt/Task reference,
                        # without reconstructing a canonical Task or its usage.
                        anchor.update(restart_blocked=True, valid=False)
                        c.execute(
                            "UPDATE fleet114_grants SET anchor=? WHERE scope=? AND id=?",
                            (encode(anchor), self.scope, g["id"]),
                        )
                        if cached[2] is not None:
                            c.execute(
                                "UPDATE fleet114_occurrences SET state='started',start_body=? WHERE identity=?",
                                (cached[2], occ["identity"]),
                            )
                            c.execute("UPDATE fleet110_targets SET start_intent=1 WHERE identity=?", (occ["identity"],))
                        _event(
                            c,
                            occ["identity"],
                            "rollback_detected",
                            dict(original_task_id=cached[1], state=cached[0], no_start_proof=False),
                        )
                        break
                    p = _permit(g, occ["operation_key"])
                    if (
                        not force
                        and g["status"] == "active"
                        and enabled
                        and enabled[0]
                        and p["delivery"]["cancel"] == "none"
                    ):
                        continue
                    c.execute("UPDATE fleet114_occurrences SET state='fenced' WHERE identity=?", (occ["identity"],))
                    _event(c, occ["identity"], "no_start_fenced", dict(operation_key=occ["operation_key"]))

    def run_due(self, *, connected):
        if not self.enabled():
            return []
        self._observe_time()
        results = []
        for row in self._rows(new_work=True):
            g = decode(row["body"])
            if g["status"] != "active" or g["owner_kind"] == "server" and not connected:
                continue
            for p in g["permits"]:
                current = self.target._row(self.target._identity(p["delivery"]))
                if p["delivery"]["cancel"] != "none" or current and decode(current["body"])["cancel"] != "none":
                    continue
                with self.store.transaction() as c:
                    occ = c.execute(
                        "SELECT * FROM fleet114_occurrences WHERE scope=? AND operation_key=?",
                        (self.scope, p["operation_key"]),
                    ).fetchone()
                    if occ["state"] in ("fenced", "started"):
                        continue
                    try:
                        _guard(self.store, c, occ)
                    except FleetError as exc:
                        if exc.code in ("fleet_offline_not_eligible", "fleet_offline_expired", "fleet_offline_revoked"):
                            continue
                        raise
                task = self.accept(g, p)
                self.target.engine.execute(
                    task,
                    dict(
                        expected_revision=self.store.task(task)["revision"],
                        capability_version=1,
                        profile_digest=self.target.profile_digest,
                    ),
                )
                results.append(
                    dict(operation_key=p["operation_key"], target_task_id=task, state=self.store.task(task)["state"])
                )
        return results

    def _observe_time(self):
        """A failed canonical admission rollback cannot erase clock uncertainty."""
        failure = None
        clock = _clock(self.store)
        rows = self._rows(new_work=True)
        with self.store.transaction() as c:
            # Only a slot that could still create a new GO needs clock/epoch
            # validity. Consumed or terminal receipts remain reconcilable.
            for row in rows:
                g = decode(row["body"])
                anchor = decode(row["anchor"])
                if g["status"] in ("closed", "fenced"):
                    continue
                restored = anchor.get("continuity") != self.continuity["token"]
                for occ in c.execute(
                    "SELECT operation_key,state,task_id,start_body FROM fleet114_occurrences WHERE scope=? AND grant_id=?",
                    (self.scope, row["id"]),
                ).fetchall():
                    old = self.continuity["states"].get(occ["operation_key"])
                    if old and (
                        old[1] is not None
                        and old[1] != occ["task_id"]
                        or old[2] is not None
                        and old[2] != occ["start_body"]
                        or old[0] in ("started", "fenced")
                        and old[0] != occ["state"]
                    ):
                        restored = True
                if restored:
                    anchor["restart_blocked"] = True
                if self.continuity.get("authorization_blocked"):
                    anchor["authorization_blocked"] = True
                if self.continuity["wall"] is not None and (
                    clock.wall() < self.continuity["wall"] or clock.monotonic() < self.continuity["mono"]
                ):
                    anchor["valid"] = False
                try:
                    _now(self.store, anchor)
                except FleetError as exc:
                    anchor["valid"] = False
                    if (
                        anchor["witness"] != self.target.control.witness
                        or not clock.live(anchor["witness"])
                        or anchor["home"] != str(self.store.home)
                        or clock.monotonic() < anchor.get("high_mono", anchor["mono"])
                    ):
                        anchor["restart_blocked"] = True
                    failure = failure or exc
                else:
                    anchor.update(high_wall=clock.wall(), high_mono=clock.monotonic())
                c.execute(
                    "UPDATE fleet114_grants SET anchor=? WHERE scope=? AND id=?",
                    (encode(anchor), self.scope, row["id"]),
                )
        self.continuity.update(wall=clock.wall(), mono=clock.monotonic())
        if failure:
            raise failure

    def close(self):
        """One close-only receipt exchange in the inherited cleanup budget.

        Never poll, stage a new grant, run due work, cancel an accepted Task or
        assert END. Uncertain clock/storage/transport retains original debt.
        """
        if self.close_result is not None:
            return self.close_result
        from .shutdown86 import remaining

        code = None
        requested = False
        unknown = False
        pending_keys = []
        try:
            # Absence in a rolled-back database is not original settlement.
            # Retain bounded recovery evidence for known volatile identities;
            # never reconstruct their Task, accounting or positive END.
            with self.store.transaction() as c:
                from itertools import islice

                if len(self.continuity["states"]) > 8:
                    unknown = True
                for key, value in islice(self.continuity["states"].items(), 8):
                    if (
                        c.execute(
                            "SELECT 1 FROM fleet114_occurrences WHERE scope=? AND operation_key=?", (self.scope, key)
                        ).fetchone()
                        is None
                    ):
                        pending_keys.append(key)
                        unknown = True
                        _event(
                            c,
                            self.scope,
                            "missing_original_on_close",
                            dict(
                                operation_key=key,
                                original_task_id=value[1],
                                state=value[0],
                                original_start=decode(value[2]) if value[2] else None,
                            ),
                        )
            live = [r for r in self._rows() if decode(r["body"])["status"] != "closed"]
            if live:
                try:
                    self._fence_unused(force=True)
                    budget = remaining(5)
                    if budget <= 0:
                        raise FleetError("fleet_controller_budget_exhausted", 409)
                    requested = True
                    with self.transport.control_window(time.monotonic() + budget, max_calls=1):
                        self.sync(closing=True)
                except Exception as exc:
                    code = str(getattr(exc, "code", "fleet_offline_close_pending"))
            for row in self._rows():
                g = decode(row["body"])
                if g["status"] != "closed":
                    pending_keys.extend(p["operation_key"] for p in g["permits"])
        except Exception as exc:
            code = str(getattr(exc, "code", "fleet_offline_close_pending"))
            unknown = True
        self.close_result = dict(
            status="pending" if pending_keys or code else "closed",
            pending_keys=pending_keys,
            pending_unknown=unknown,
            primary_code=code,
            sync_requested=requested,
            new_work_started=False,
            resource_end_claimed=False,
        )
        return self.close_result

    def cycle(self):
        try:
            self.target.control.require_new_storage()
        except FleetError as exc:
            self._hold_authority(exc)
            raise
        # Ordinary online originals have no offline grant. Reconcile them
        # before current-execution negotiation, also on a fresh transport.
        prepass_error = None
        try:
            prepass = self.target.reconcile_existing(online_only=True)
        except FleetError as exc:
            # Genuine outage may retain an already proved cached entitlement;
            # a definitive denial must never enter this fallback.
            if exc.code != "fleet_transport_unknown" or exc.status < 500 or not self._rows():
                raise
            prepass_error = exc
            prepass = dict(observations=[], terminal_refused=False, more_pending=True)
        # Original identity is not optional feature support. A strict prior
        # sync witnesses this protocol even if it delivered no offline grant;
        # keep that scoped fact through metadata reopen, separately from GO.
        with self.store.transaction() as c:
            grants = (
                c.execute("SELECT 1 FROM fleet114_grants WHERE scope=? LIMIT 1", (self.scope,)).fetchone() is not None
            )
            witnessed = (
                c.execute(
                    "SELECT 1 FROM fleet111_progress WHERE scope=? AND cursor=1", (self.protocol_scope,)
                ).fetchone()
                is not None
            )
        support = getattr(self.transport, "_offline114_supported", None)
        if support is False:
            if self._pending_recovery()["more_pending"]:
                exc = FleetError("fleet_offline_version_incompatible", 409)
                self._hold_authority(exc)
                raise exc
            return self.target._cycle()
        if support is not True and not grants and not witnessed:
            # Even an unproved pre-upgrade peer gets its originals first.
            # A local terminal refusal cannot authorize discovery/new work.
            if prepass["terminal_refused"]:
                return dict(
                    deliveries=[],
                    observations=prepass["observations"],
                    terminal_only=True,
                    recovery=dict(
                        status="pending", more_pending=prepass["more_pending"], scope="bounded_original_receipts"
                    ),
                    physical_qualification="NOT_ESTABLISHED",
                )
            try:
                support = self.transport.offline_supported()
            except FleetError as exc:
                self._hold_authority(exc)
                raise
            if not support:
                return self.target._cycle()
        connected = False
        sync_recovery = None
        try:
            if prepass_error is not None:
                raise prepass_error
            reply = self.sync()
            connected = True
            terminal = bool(reply.get("terminal_only"))
            sync_recovery = reply.get("recovery")
        except FleetError as exc:
            if exc.code == "fleet_terminal_recovery_required" and exc.status == 403:
                connected = True
                terminal = True
                sync_recovery = self.last_sync_recovery
            else:
                if exc.code != "fleet_transport_unknown" or exc.status < 500:
                    raise
                if not self._rows():
                    raise
                terminal = False
        self._fence_unused()
        if connected and terminal:
            recovered = self.target.reconcile_existing()
            observations = prepass["observations"] + recovered["observations"]
            pending_grants = self._pending_recovery()
            waiting = (
                recovered["more_pending"]
                or pending_grants["more_pending"]
                or bool(sync_recovery and sync_recovery.get("status") in ("pending", "partial"))
            )
            recovery = dict(
                status="partial"
                if waiting and any(x["state"] == "reconciled" for x in observations)
                else "pending"
                if waiting
                else "reconciled",
                more_pending=bool(waiting),
                sync=sync_recovery,
                pending_grants=pending_grants["groups"],
                scope="bounded_original_receipts",
            )
            return dict(
                deliveries=[],
                observations=observations,
                recovery=recovery,
                physical_qualification="NOT_ESTABLISHED",
                offline=dict(
                    connected=True,
                    terminal_only=True,
                    enabled=self.enabled(),
                    occurrences=[],
                    physical_qualification="NOT_ESTABLISHED",
                ),
            )
        if connected:
            try:
                online = self.target._cycle()
            except FleetError as exc:
                if exc.code != "fleet_transport_unknown" or exc.status < 500:
                    self._hold_authority(exc)
                    raise
                connected = False
            else:
                if online.get("terminal_only"):
                    return dict(
                        online,
                        offline=dict(
                            connected=True,
                            terminal_only=True,
                            enabled=self.enabled(),
                            occurrences=[],
                            physical_qualification="NOT_ESTABLISHED",
                        ),
                    )
        if not connected:
            # Existing physical owner can reconcile locally; no network success
            # or Server result availability is fabricated during disconnection.
            with self.store.transaction() as c:
                tasks = [
                    r[0]
                    for r in c.execute(
                        "SELECT task_id FROM fleet114_occurrences WHERE scope=? AND state='started' AND task_id IS NOT NULL LIMIT 8",
                        (self.scope,),
                    )
                ]
            for task in tasks:
                self.target.engine.reconcile(task)
            online = dict(
                deliveries=[],
                observations=[],
                physical_qualification="NOT_ESTABLISHED",
                recovery=dict(status="pending", code="fleet_transport_unknown"),
            )
        return dict(
            online,
            offline=dict(
                connected=connected,
                enabled=self.enabled(),
                occurrences=self.run_due(connected=connected),
                physical_qualification="NOT_ESTABLISHED",
            ),
        )
