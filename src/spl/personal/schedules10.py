"""Persistent calendar producer and inbox over Personal admission and Task08.

Only the lock owner may produce/deliver automatic work. No TTL takeover. Every
Task, executable plan and canonical outbox receipt commits in admission's TX.
"""

from .shutdown86 import remaining as remaining_shutdown
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from itertools import islice
from threading import Event, Thread, RLock
from zoneinfo import ZoneInfoNotFoundError
from .timezones18 import zone as ZoneInfo
from . import calendar_pin18
import fcntl
import os
import stat
import time
from .calendar10 import calendar, instants, describe
from .database import decode, encode
from .domain import TERMINAL
from .errors import PersonalError, ErrorCode
from .model_catalog import ModelError
from .local_service import closed, REFUSALS
from .validation import new_id, digest, integer, validate, timestamp, utc_now, text_bytes, next_counter


def iso(value):
    return value.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


class Schedules:
    def __init__(self, service, *, clock=lambda: datetime.now(UTC)):
        self.service = service
        self.store = service.store
        self.clock = clock
        self.lock = RLock()
        self.stop = Event()
        self.wakeup = Event()
        self.idle = False
        self.thread = None
        self.fd = -1
        self.epoch = None
        self.token = new_id()
        self.error = None
        self.fault = lambda _: None

    def acquire(self):
        if self.fd >= 0:
            return True
        fd = os.open("scheduler10.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600, dir_fd=self.store._root_fd)
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_uid != os.getuid()
                or info.st_mode & 0o077
            ):
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(fd)
                return False
            with self.store.transaction() as c:
                c.execute("UPDATE scheduler10_owner SET epoch=epoch+1,token=? WHERE id=1", (self.token,))
                epoch = c.execute("SELECT epoch FROM scheduler10_owner").fetchone()[0]
            self.fd = fd
            self.epoch = epoch
            return True
        except BaseException:
            os.close(fd)
            raise

    def fence(self, c):
        row = c.execute("SELECT epoch,token FROM scheduler10_owner WHERE id=1").fetchone()
        if self.fd < 0 or (row[0], row[1]) != (self.epoch, self.token):
            raise PersonalError(ErrorCode.HOST_AUTHORITY_CONFLICT)

    def start(self):
        from .restore15 import pending

        if pending(self.store.home):
            return
        if not self.acquire():
            return
        self.thread = Thread(target=self._loop, name="personal-scheduler10", daemon=True)
        self.thread.start()

    def _loop(self):
        timeout = 0.5
        while not self.stop.is_set():
            self.wakeup.wait(timeout)
            self.wakeup.clear()
            if self.stop.is_set():
                break
            try:
                self.tick()
                self.error = None
                timeout = None if self.idle else 0.5
            except Exception as exc:
                self.error = str(getattr(exc, "code", type(exc).__name__))
                timeout = 0.5

    def wake(self):
        # Mutations signal after persistence. Empty calendars need no timer;
        # accepted/future work retains the existing half-second checks.
        self.wakeup.set()

    def close(self):
        self.stop.set()
        self.wake()
        if self.thread:
            self.thread.join(remaining_shutdown(8))
            if self.thread.is_alive():
                raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
            self.thread = None
        if self.fd >= 0:
            fd = self.fd
            self.fd = -1
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def settings(self, body=None):
        if body is not None:
            closed(body, {"timezone"})
            try:
                ZoneInfo(body["timezone"])
            except (ValueError, TypeError, ZoneInfoNotFoundError):
                raise PersonalError(ErrorCode.INVALID_SCHEMA) from None
            with self.store.transaction() as c:
                c.execute(
                    "INSERT INTO settings10 VALUES(1,?) ON CONFLICT(id) DO UPDATE SET timezone=excluded.timezone",
                    (body["timezone"],),
                )
        with self.store.transaction() as c:
            r = c.execute("SELECT timezone FROM settings10 WHERE id=1").fetchone()
        available = self.service.engine is not None
        return {
            "timezone": r[0] if r else None,
            "required": not bool(r),
            "execution": {
                "available": available,
                "mode": "advanced_vm",
                "reason": None if available else "advanced_vm_schedule_setup_required",
                "message": "This page schedules Advanced VM requests. Approved local Functions and Agents run from Home. "
                + (
                    "Each scheduled start rechecks resources and permissions."
                    if available
                    else "Review and select the Advanced VM execution profile before saving a schedule."
                ),
                "setup_url": "#settings/advanced",
            },
        }

    @staticmethod
    def _prior(c, key, kind, body):
        validate("personal_id", key)
        old = c.execute("SELECT * FROM commands10 WHERE id=?", (key,)).fetchone()
        if old:
            if old["kind"] != kind or old["digest"] != digest(body):
                raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
            return decode(old["result"])

    @staticmethod
    def _receipt(c, key, kind, body, result):
        c.execute("INSERT INTO commands10 VALUES(?,?,?,?)", (key, kind, digest(body), encode(result)))

    def _plan(self, c, sid, rev):
        r = c.execute(
            "SELECT draft_id,draft_revision FROM schedule10_templates WHERE id=? AND revision=?", (sid, rev)
        ).fetchone()
        if not r:
            raise PersonalError(ErrorCode.PIN_MISSING)
        p = c.execute("SELECT body FROM task08_previews WHERE draft_id=? AND draft_revision=?", tuple(r)).fetchone()
        if not p:
            raise PersonalError(ErrorCode.PIN_MISSING)
        return decode(p[0])

    def _restored(self, sid, rev, connection=None):
        from .restore15 import info, old_schedule

        if old_schedule(self.store.home, sid, rev):
            return True
        if connection is None:
            with self.store.transaction() as c:
                return self._restored(sid, rev, c)
        r = connection.execute("SELECT body FROM schedule_versions WHERE id=? AND revision=?", (sid, rev)).fetchone()
        return bool(
            r
            and decode(r[0])["authorization_template_ref"]["id"]
            in info(self.store.home).get("schedule_authorizations", [])
        )

    def save(self, b):
        closed(
            b,
            {
                "operation_id",
                "id",
                "expected_revision",
                "draft_id",
                "draft_revision",
                "calendar",
                "paused",
                "expires_at",
            },
        )
        validate("personal_id", b["draft_id"])
        validate("personal_id", b["id"])
        integer(b["expected_revision"])
        integer(b["draft_revision"], minimum=1)
        if type(b["paused"]) is not bool:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        sid = b["id"]
        rev = b["expected_revision"] + 1
        with self.lock:
            with self.store.transaction() as c:
                prior = self._prior(c, b["operation_id"], "save", b)
                if prior:
                    return prior
            cal = calendar(b["calendar"])
            p = deepcopy(self.service.dispatch_engine()._preview(b["draft_id"], b["draft_revision"]))
            if p["blocked_reason"]:
                raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
            # Clone immutable template, never a Run/action/usage ledger. Existing
            # Task can supply its original template via the from-task endpoint.
            authorization_id = new_id()
            ref = {"id": authorization_id, "revision": 1}
            s = p["snapshot"]
            s.update(draft_id=new_id(), draft_revision=1, authorization_template_ref=ref)
            s["summary_digest"] = digest({k: v for k, v in s.items() if k != "summary_digest"})
            p["snapshot"] = s
            d = {
                "id": s["draft_id"],
                "installation_id": self.store.installation_id,
                "project_id": self.store.project_id,
                "owner_id": self.store.owner_id,
                "revision": 1,
                "payload": s["payload"],
                "lineage": None,
                "launch_summary_digest": s["summary_digest"],
            }
            auth = {
                "id": authorization_id,
                "installation_id": self.store.installation_id,
                "owner_id": self.store.owner_id,
                "issuer_id": self.store.owner_id,
                "revision": 1,
                "binding": {"kind": "schedule", "schedule_id": sid},
                "exports": [
                    {
                        "context": s["context"],
                        "argument_schema_digest": s["payload"].get("input_schema_digest"),
                        "effects": s["scope"]["effects"],
                    }
                ],
                "input_scope": {"kind": "selected", "input_refs": s["scope"]["input_refs"]},
                "output_policy": "new_task_owned",
                "max_argument_bytes": 65536,
                "budget_limits": s["budget_limits"],
                "issued_at": utc_now(),
                "expires_at": b["expires_at"],
                "revoked": False,
            }
            validate("authorization_template", auth)
            old = self.store.schedule(sid) if b["expected_revision"] else None
            schedule = {
                "id": sid,
                "revision": rev,
                "calendar": cal,
                "processed_nominal_count": old["processed_nominal_count"] if old else 0,
                "last_nominal_utc": old["last_nominal_utc"] if old else None,
                "context": s["context"],
                "payload": s["payload"],
                "authorization_template_ref": ref,
                "paused": b["paused"],
                "fence_epoch": old["fence_epoch"] + 1 if old else 0,
            }
            self.store.save_draft(d, expected_revision=0)

            def commit(c):
                c.execute("INSERT INTO task08_previews VALUES(?,?,?)", (d["id"], 1, encode(p)))
                c.execute("INSERT INTO schedule10_templates VALUES(?,?,?,?)", (sid, rev, d["id"], 1))
                self._receipt(c, b["operation_id"], "save", b, {"id": sid, "revision": rev, "commit": "saved"})
                self.wake()
                self.fault("schedule_before_commit")

            try:
                self.store.save_schedule(
                    schedule, expected_revision=b["expected_revision"], authorization=auth, _before_commit=commit
                )
            except PersonalError:
                with self.store.transaction() as c:
                    prior = self._prior(c, b["operation_id"], "save", b)
                if prior:
                    return prior
                raise
            return {"id": sid, "revision": rev, "commit": "saved"}

    def change(self, sid, b):
        closed(b, {"operation_id", "expected_revision", "action"})
        validate("personal_id", sid)
        integer(b["expected_revision"], minimum=1)
        if b["action"] not in ("pause", "resume", "delete", "revoke"):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        body = {"id": sid, **b}
        with self.store.transaction() as c:
            prior = self._prior(c, b["operation_id"], "change", body)
            if prior:
                return prior
            row = c.execute("SELECT * FROM schedules WHERE id=?", (sid,)).fetchone()
            if not row:
                raise PersonalError(ErrorCode.MISSING_ENTITY)
            if row["revision"] != b["expected_revision"] or row["deleted"]:
                raise PersonalError(ErrorCode.REVISION_CONFLICT, current_revision=row["revision"])
            current = self.store._schedule(c, sid)
            from .restore15 import old_schedule

            if b["action"] == "resume" and self._restored(sid, current["revision"], c):
                raise PersonalError(ErrorCode.REVOKED)
            if b["action"] == "resume":
                calendar_pin18.require(c, current)
            if b["action"] == "revoke":
                # One writer boundary with admission. Revoke every grant issued
                # for this Schedule, including old pinned templates. Historical
                # rows/Task snapshots remain immutable; explicit edit can issue
                # a fresh ID without reviving any of these revoked IDs.
                grants = list(
                    c.execute(
                        "SELECT a.body FROM authorizations a JOIN authorization_current x ON x.id=a.id AND x.revision=a.revision WHERE json_extract(a.body,'$.binding.kind')='schedule' AND json_extract(a.body,'$.binding.schedule_id')=?",
                        (sid,),
                    )
                )
                for grant in grants:
                    auth = validate("authorization_template", decode(grant[0]))
                    if auth["revoked"]:
                        continue
                    auth.update(revision=next_counter(auth["revision"]), revoked=True)
                    # Revocation narrows the exact prior grant; missing inputs
                    # must never prevent withdrawing it. No new scope is issued.
                    c.execute("INSERT INTO authorizations VALUES(?,?,?)", (auth["id"], auth["revision"], encode(auth)))
                    c.execute("UPDATE authorization_current SET revision=? WHERE id=?", (auth["revision"], auth["id"]))
                self.fault("revoke_before_commit")
            else:
                previous = deepcopy(current)
                rev = row["revision"] + 1
                current.update(revision=rev, fence_epoch=row["fence"] + 1, paused=b["action"] != "resume")
                c.execute(
                    "UPDATE schedules SET revision=?,fence=fence+1,paused=?,deleted=? WHERE id=?",
                    (rev, int(current["paused"]), int(b["action"] == "delete"), sid),
                )
                c.execute("INSERT INTO schedule_versions VALUES(?,?,?)", (sid, rev, encode(current)))
                calendar_pin18.carry(c, previous, current)
                t = c.execute(
                    "SELECT draft_id,draft_revision FROM schedule10_templates WHERE id=? AND revision=?",
                    (sid, row["revision"]),
                ).fetchone()
                c.execute("INSERT INTO schedule10_templates VALUES(?,?,?,?)", (sid, rev, *t))
                if b["action"] != "resume":
                    reason = "schedule_deleted" if b["action"] == "delete" else "schedule_paused"
                    self.store._suppress_schedule(c, sid, reason)
                    if b["action"] == "delete":
                        c.execute("DELETE FROM artifact_roots WHERE kind='schedule' AND root_id=?", (sid,))
                    c.execute(
                        "DELETE FROM pending_intents WHERE EXISTS(SELECT 1 FROM operations o WHERE o.caller=pending_intents.caller AND o.operation=pending_intents.operation AND o.key=pending_intents.key AND o.source_schedule=? AND o.status='rejected')",
                        (sid,),
                    )
                    c.execute(
                        "UPDATE schedule10_outbox SET state='suppressed',reason=? WHERE schedule_id=? AND kind='automatic' AND state='pending'",
                        (reason, sid),
                    )
            result = {"id": sid, "revision": current["revision"], "action": b["action"], "commit": "saved"}
            self._receipt(c, b["operation_id"], "change", body, result)
        self.wake()
        self.fault("change_ack")
        return result

    def view(self, sid):
        with self.store.transaction() as c:
            body = self.store._schedule(c, sid)
            row = c.execute("SELECT deleted FROM schedules WHERE id=?", (sid,)).fetchone()
            history = [
                dict(r)
                for r in c.execute(
                    "SELECT * FROM occurrences WHERE schedule_id=? ORDER BY nominal DESC LIMIT 100", (sid,)
                )
            ]
            prepared = [
                dict(r)
                for r in c.execute(
                    "SELECT * FROM schedule10_outbox WHERE schedule_id=? ORDER BY rowid DESC LIMIT 100", (sid,)
                )
            ]
            count = c.execute("SELECT count(*) FROM occurrences WHERE schedule_id=?", (sid,)).fetchone()[0]
            pinned = self.store._authorization(c, body["authorization_template_ref"], current=False)
            latest = c.execute("SELECT revision FROM authorization_current WHERE id=?", (pinned["id"],)).fetchone()[0]
            auth = self.store._authorization(c, dict(id=pinned["id"], revision=latest), current=False)
            template = c.execute(
                "SELECT draft_id,draft_revision FROM schedule10_templates WHERE id=? AND revision=?",
                (sid, body["revision"]),
            ).fetchone()
            bound = calendar_pin18.current(c, body)
        now = iso(self.clock())
        future = (
            [describe(t, body["calendar"]["timezone"]) for t in islice(instants(body["calendar"], after=now), 5)]
            if bound
            else []
        )
        # An edited count remains a lifetime bound, including old prepared slots.
        if body["calendar"]["kind"] == "daily" and body["calendar"]["end"]["kind"] == "count":
            future = future[: max(0, body["calendar"]["end"]["max_occurrences"] - count)]
        effective = (
            "revoked"
            if auth["revoked"]
            else "expired"
            if not timestamp(auth["issued_at"]) <= timestamp(utc_now()) < timestamp(auth["expires_at"])
            else "active"
        )
        from .restore15 import old_schedule

        rebind = self._restored(sid, body["revision"])
        return {
            "schedule": body,
            "deleted": bool(row[0]),
            "owner_id": self.store.owner_id,
            "preview": future if not row[0] else [],
            "preview_is_execution_promise": False,
            "occurrences": history,
            "deliveries": prepared,
            "authorization": auth,
            "authorization_pinned": pinned,
            "calendar_rules": {
                "status": "pinned" if bound else "requires_new_explicit_schedule_revision",
                "tzdata": "2026.2 / 2026b" if bound else None,
            },
            "authorization_status": "restore_requires_new_explicit_schedule_revision"
            if rebind
            else "calendar_requires_new_explicit_schedule_revision"
            if not bound
            else effective,
            "template": dict(template),
        }

    def list(self):
        with self.store.transaction() as c:
            ids = [r[0] for r in c.execute("SELECT id FROM schedules ORDER BY rowid DESC LIMIT 100")]
        return [self.view(sid) for sid in ids]

    def _prepare(self, sid, slot, revision):
        from .restore15 import old_schedule

        if self._restored(sid, revision):
            raise PersonalError(ErrorCode.REVOKED)
        nominal = int(timestamp(slot).timestamp())
        key = new_id()

        def commit(c):
            self.fence(c)
            c.execute(
                "INSERT INTO schedule10_outbox VALUES(?,?,?,?, 'automatic',0,'pending','prepared',NULL,NULL)",
                (key, sid, nominal, revision),
            )
            self.fault("materialize_before_commit")

        result = self.store.prepare_occurrence(sid, slot, expected_revision=revision, _before_commit=commit)
        self.fault("materialize_ack")
        return result

    def _finish(self, row, state, reason):
        with self.store.transaction() as c:
            self.fence(c)
            c.execute(
                "UPDATE schedule10_outbox SET state=?,reason=? WHERE id=? AND state='pending'",
                (state, reason, row["id"]),
            )
            if row["nominal"] is not None:
                c.execute(
                    "UPDATE occurrences SET state=?,reason=? WHERE schedule_id=? AND nominal=? AND state='materialized'",
                    ("suppressed" if state == "suppressed" else "skipped", reason, row["schedule_id"], row["nominal"]),
                )

    def run_now(self, sid, b):
        closed(b, {"operation_id", "expected_revision", "queue_consent"})
        integer(b["expected_revision"], minimum=1)
        if type(b["queue_consent"]) is not bool:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        body = {"id": sid, **b}
        validate("personal_id", b["operation_id"])
        with self.store.transaction() as c:
            old = c.execute("SELECT * FROM schedule10_outbox WHERE id=?", (b["operation_id"],)).fetchone()
            if old:
                if old["digest"] != digest(body):
                    raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
            else:
                s = self.store._schedule(c, sid)
                from .restore15 import old_schedule

                if self._restored(sid, s["revision"], c):
                    raise PersonalError(ErrorCode.REVOKED)
                if s["revision"] != b["expected_revision"]:
                    raise PersonalError(ErrorCode.REVISION_CONFLICT, current_revision=s["revision"])
                calendar_pin18.require(c, s)
                c.execute(
                    "INSERT INTO schedule10_outbox VALUES(?,?,NULL,?,'manual',?,'pending','prepared',?,NULL)",
                    (b["operation_id"], sid, s["revision"], int(b["queue_consent"]), digest(body)),
                )
        # Owner is the sole delivery authority; HTTP may remain pending until tick.
        self.wake()
        if self.fd >= 0:
            self.deliver(b["operation_id"])
        with self.store.transaction() as c:
            return dict(c.execute("SELECT * FROM schedule10_outbox WHERE id=?", (b["operation_id"],)).fetchone())

    def deliver(self, key):
        from .restore15 import archived

        if archived(self.store.home, "outbox", key):
            return dict(id=key, state="pending", reason="restore_requires_new_explicit_schedule_revision")
        with self.lock:
            with self.store.transaction() as c:
                self.fence(c)
                row = dict(c.execute("SELECT * FROM schedule10_outbox WHERE id=?", (key,)).fetchone())
                if row["state"] != "pending":
                    return row
                from .restore15 import old_schedule

                if self._restored(row["schedule_id"], row["revision"], c):
                    return {**row, "reason": "restore_requires_new_explicit_schedule_revision"}
                p = self._plan(c, row["schedule_id"], row["revision"])
            sid = row["schedule_id"]
            op = "schedule_occurrence" if row["kind"] == "automatic" else "manual_run"
            s = p["snapshot"]
            hashed = digest(s)

            def guard(c):
                self.fence(c)
                current = c.execute("SELECT * FROM schedules WHERE id=?", (sid,)).fetchone()
                calendar_pin18.require(c, self.store._schedule(c, sid, row["revision"]))
                if current["deleted"] or (row["kind"] == "automatic" and current["paused"]):
                    raise PersonalError(ErrorCode.REVOKED)
                if c.execute("SELECT count(*) FROM tasks WHERE state='queued'").fetchone()[0] >= 32:
                    raise PersonalError(ErrorCode.QUEUE_FULL)
                # Captured under Host gate held across Personal commit.
                if not life["execution_enabled"] and (row["kind"] == "automatic" or not row["queue_consent"]):
                    raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
                if self.service.engine is None:
                    raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
                if row["kind"] == "automatic" and (self.clock().timestamp() - row["nominal"]) > 300:
                    raise PersonalError(ErrorCode.BUDGET_EXHAUSTED)

            def commit(c, task_id):
                c.execute("INSERT INTO task08_work(task_id,plan,started) VALUES(?,?,1)", (task_id, encode(p)))
                if p.get("context09"):
                    c.execute("INSERT INTO context09_task_plans VALUES(?,?,?)", (task_id, 1, p["context09"]))
                c.execute(
                    "UPDATE schedule10_outbox SET state='accepted',reason='accepted',task_id=? WHERE id=?",
                    (task_id, key),
                )
                self.fault("accept_before_commit")

            try:
                # An already committed receipt precedes all current checks.
                old = self.store.lookup_operation(sid, op, key, hashed)
                if old["status"] in ("accepted", "rejected", "registration_refused"):
                    self.store.settle_intent(sid, op, key, hashed, commit_id=old["commit_id"], revision=old["revision"])
                    if old["status"] != "accepted":
                        self._finish(row, "suppressed", old.get("reason") or "rejected")
                    return old
                with self.store.transaction() as c:
                    if not calendar_pin18.current(c, self.store._schedule(c, sid, row["revision"])):
                        return {**row, "reason": "calendar_requires_new_explicit_schedule_revision"}
                self.store.record_intent(
                    sid, op, key, hashed, draft_id=s["draft_id"], draft_revision=s["draft_revision"]
                )
                self.store.register_operation(sid, op, key, s, schedule_id=sid, schedule_revision=row["revision"])
                self.fault("registered_before_accept")
                with self.service.host.transaction() as hc:
                    life = self.service.host._lifecycle(hc)
                    out = self.store.admit(
                        sid,
                        op,
                        key,
                        hashed,
                        criteria=p["criteria"],
                        nominal_utc=iso(datetime.fromtimestamp(row["nominal"], UTC))
                        if row["nominal"] is not None
                        else None,
                        _guard=guard,
                        _before_commit=commit,
                    )
                self.fault("accept_ack")
                self.store.settle_intent(sid, op, key, hashed, commit_id=out["commit_id"], revision=out["revision"])
                return out
            except PersonalError as exc:
                if exc.code in {
                    ErrorCode.STORAGE_BUSY,
                    ErrorCode.STORAGE_IO,
                    ErrorCode.RECEIPT_PENDING,
                    ErrorCode.HOST_AUTHORITY_CONFLICT,
                }:
                    raise
                reason = exc.code.value
                if exc.code == ErrorCode.RUNTIME_UNAVAILABLE:
                    reason = (
                        "runtime_stopped"
                        if not self.service.host.lifecycle()["execution_enabled"]
                        else "runtime_unavailable"
                    )
                if (
                    exc.code == ErrorCode.BUDGET_EXHAUSTED
                    and row["kind"] == "automatic"
                    and self.clock().timestamp() - row["nominal"] > 300
                ):
                    reason = "late"
                old = self.store.lookup_operation(sid, op, key, hashed)
                if old["status"] == "accepted":
                    return old

                def reject_commit(c):
                    self.fence(c)
                    c.execute(
                        "UPDATE schedule10_outbox SET state='skipped',reason=? WHERE id=? AND state='pending'",
                        (reason, key),
                    )
                    if row["nominal"] is not None:
                        c.execute(
                            "UPDATE occurrences SET state='skipped',reason=? WHERE schedule_id=? AND nominal=? AND state='materialized'",
                            (reason, sid, row["nominal"]),
                        )
                    c.execute("DELETE FROM pending_intents WHERE caller=? AND operation=? AND key=?", (sid, op, key))
                    self.fault("rejection_before_commit")

                # Definitive current refusal, its exact reason, outbox/cursor and
                # settlement form one commit; technical uncertainty never enters.
                self.store._decide_unaccepted(
                    sid,
                    op,
                    key,
                    hashed,
                    status="registration_refused" if old["status"] == "unknown" else "rejected",
                    reason=reason,
                    _before_commit=reject_commit,
                )
                self.fault("rejection_ack")
                return {"state": "skipped", "reason": reason}

    def tick(self):
        self.idle = False
        from .restore15 import pending, old_schedule

        if pending(self.store.home):
            return {"state": "restore_rebind_required", "bounded_slots": 0}
        with self.lock:
            with self.store.transaction() as c:
                self.fence(c)
                legacy_work = bool(
                    c.execute(
                        "SELECT EXISTS(SELECT 1 FROM schedules WHERE deleted=0) OR EXISTS(SELECT 1 FROM schedule10_outbox WHERE state='pending') OR EXISTS(SELECT 1 FROM pending_intents p JOIN schedule10_outbox x ON x.id=p.key)"
                    ).fetchone()[0]
                )
            studio = getattr(self.service, "studio", None)
            native = getattr(self.service, "native_schedules", None)
            studio_due = bool(studio and studio.active)
            native_due = bool(native and native.scheduler.clock().timestamp() >= native.next_check)
            if studio_due:
                studio.tick()
            if native_due:
                native.tick()
            # Keep the owner fence and due native work, while an empty Advanced
            # VM calendar needs no writer cleanup or repeated cursor scans.
            if not legacy_work:
                self.idle = not (studio and studio.active) and (not native or native.next_check == float("inf"))
                return {"owner_epoch": self.epoch, "bounded_slots": 0}
            with self.store.transaction() as c:
                c.execute(
                    "DELETE FROM pending_intents WHERE EXISTS(SELECT 1 FROM operations o WHERE o.caller=pending_intents.caller AND o.operation=pending_intents.operation AND o.key=pending_intents.key AND o.status!='pending' AND EXISTS(SELECT 1 FROM schedule10_outbox x WHERE x.id=o.key))"
                )
                keys = [
                    r[0]
                    for r in c.execute("SELECT id FROM schedule10_outbox WHERE state='pending' ORDER BY rowid LIMIT 32")
                ]
            for key in keys:
                self.deliver(key)
            slots = 32
            with self.store.transaction() as c:
                cursor = c.execute("SELECT scan_after FROM scheduler10_owner WHERE id=1").fetchone()[0]
                page = list(
                    c.execute(
                        "SELECT rowid scan_id,id FROM schedules WHERE deleted=0 AND rowid>? ORDER BY rowid LIMIT 32",
                        (cursor,),
                    )
                )
                if not page:
                    page = list(
                        c.execute("SELECT rowid scan_id,id FROM schedules WHERE deleted=0 ORDER BY rowid LIMIT 32")
                    )
            for item in page:
                if not slots:
                    break
                s = self.store.schedule(item["id"])
                if self._restored(s["id"], s["revision"]):
                    continue
                with self.store.transaction() as c:
                    if not calendar_pin18.current(c, s):
                        continue
                    last = c.execute("SELECT max(nominal) FROM occurrences WHERE schedule_id=?", (s["id"],)).fetchone()[
                        0
                    ]
                    count = c.execute("SELECT count(*) FROM occurrences WHERE schedule_id=?", (s["id"],)).fetchone()[0]
                after = iso(datetime.fromtimestamp(last, UTC)) if last is not None else None
                remaining = (
                    max(0, s["calendar"]["end"]["max_occurrences"] - count)
                    if s["calendar"]["kind"] == "daily" and s["calendar"]["end"]["kind"] == "count"
                    else slots
                )
                for slot in islice(instants(s["calendar"], after=after), min(slots, remaining)):
                    if timestamp(slot) > self.clock():
                        break
                    self._prepare(s["id"], slot, s["revision"])
                    slots -= 1
                    with self.store.transaction() as c:
                        r = c.execute(
                            "SELECT id FROM schedule10_outbox WHERE schedule_id=? AND nominal=?",
                            (s["id"], int(timestamp(slot).timestamp())),
                        ).fetchone()
                    if r:
                        self.deliver(r[0])
                with self.store.transaction() as c:
                    self.fence(c)
                    c.execute("UPDATE scheduler10_owner SET scan_after=? WHERE id=1", (item["scan_id"],))
            return {"owner_epoch": self.epoch, "bounded_slots": 32 - slots}

    def inbox(self, b=None):
        if b is None:
            # Bounded read-repair of projections whose canonical commit survived
            # a lost ACK/crash. Never infer a refusal for pending/unknown work.
            with self.store.transaction() as c:
                keys = [
                    r[0]
                    for r in c.execute(
                        "SELECT source_id FROM inbox10 WHERE state='pending' AND json_extract(body,'$.kind')='initial' ORDER BY rowid LIMIT 32"
                    )
                ]
            for key in keys:
                self.resolve_initial(key)
            with self.store.transaction() as c:
                keys = [r[0] for r in c.execute("SELECT source_id FROM inbox10 ORDER BY rowid DESC LIMIT 100")]
                questions = [
                    dict(r)
                    for r in c.execute(
                        "SELECT q.id,q.task_id,q.revision,q.text,t.revision task_revision FROM questions q JOIN tasks t ON q.task_id=t.id WHERE q.lifecycle='open' AND t.state='awaiting_input'"
                    )
                ]
            entries = []
            for key in keys:
                item = self.inbox_entry(key)
                entries.append({**item, "body": decode(item["body"])})
            return dict(entries=entries, questions=questions)
        if b.get("kind") == "answer":
            closed(b, {"kind", "source_id", "task_id", "expected_revision", "question_id", "question_revision", "text"})
            validate("personal_id", b["source_id"])
            hashed = digest(b)

            def guard(c):
                old = c.execute("SELECT digest FROM inbox10 WHERE source_id=?", (b["source_id"],)).fetchone()
                if old and old[0] != hashed:
                    raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
                if not old:
                    c.execute("INSERT INTO inbox10 VALUES(?,?,?,NULL,'pending')", (b["source_id"], hashed, encode(b)))

            def commit(c, message):
                c.execute(
                    "UPDATE inbox10 SET state='accepted',task_id=? WHERE source_id=?", (b["task_id"], b["source_id"])
                )

            message = self.store.answer(
                b["task_id"],
                expected_revision=b["expected_revision"],
                question_id=b["question_id"],
                question_revision=b["question_revision"],
                operation_key=b["source_id"],
                text=b["text"],
                _guard=guard,
                _before_commit=commit,
            )
            return {"message": message, "task": self.service.task_view(b["task_id"])}
        closed(b, {"kind", "source_id", "draft_id", "draft_revision", "queue_consent"})
        if b["kind"] != "initial" or type(b["queue_consent"]) is not bool:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        validate("revision_ref", dict(id=b["draft_id"], revision=b["draft_revision"]))
        validate("personal_id", b["source_id"])
        key = b["source_id"]
        hashed = digest(b)
        with self.lock, self.service.lock:
            with self.store.transaction() as c:
                old = c.execute("SELECT * FROM inbox10 WHERE source_id=?", (key,)).fetchone()
                if old and old["digest"] != hashed:
                    raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
                if not old:
                    c.execute("INSERT INTO inbox10 VALUES(?,?,?,NULL,'pending')", (key, hashed, encode(b)))
                    # Positive producer evidence, in the SAME commit as receipt.
                    # This is not acceptance and never authorizes an effect.
                    self._initial_phase(c, b, "received", write=True)
            if old:
                return self.resolve_initial(key)
            self.fault("inbox_received_commit")
            request_digest = hashed  # Before a preview exists, bind the closed initial envelope.
            try:
                p = self.service.dispatch_engine()._preview(b["draft_id"], b["draft_revision"])
                s = p["snapshot"]
                request_digest = digest(s)
                request = {
                    "request_key": key,
                    "request_digest": request_digest,
                    "draft_id": b["draft_id"],
                    "draft_revision": b["draft_revision"],
                    "core_version_id": s["context"]["object_version_ids"][0],
                    "summary_digest": s["summary_digest"],
                }
                intent = self.service.engine.intent(request)
                if intent["outcome"]["status"] == "pending":
                    self.service.admit(key, request_digest, queue_consent=b["queue_consent"])
            except (PersonalError, ModelError) as exc:
                if isinstance(exc, PersonalError) and exc.code not in REFUSALS | {
                    ErrorCode.MISSING_ENTITY,
                    ErrorCode.SCOPE_DENIED,
                    ErrorCode.INVALID_SCHEMA,
                }:
                    # Only the writer's exact OTHER-lane refusal proves this
                    # registration did not start. Technical uncertainty remains
                    # durable and must never turn into a guessed rejection.
                    try:
                        with self.store.transaction() as c:
                            other = c.execute(
                                "SELECT key FROM pending_intents WHERE caller=? AND operation='admit'",
                                (self.store.owner_id,),
                            ).fetchone()
                            own = c.execute(
                                "SELECT 1 FROM correlations WHERE caller=? AND operation='admit' AND key=?",
                                (self.store.owner_id, key),
                            ).fetchone()
                            if not (exc.code == ErrorCode.RECEIPT_PENDING and other and other[0] != key and not own):
                                self._initial_phase(c, b, "uncertain", write=True)
                    except PersonalError as recording_error:
                        exc.add_note("uncertainty receipt write failed: " + recording_error.code.value)
                    raise
                # A narrow authoritative pre-effect refusal, never an HTTP or
                # storage-error heuristic. _decide rechecks accepted receipts.
                oldop = self.store.lookup_operation(self.store.owner_id, "admit", key, request_digest)
                if oldop["status"] != "pending" or oldop["observation"] != "unknown":
                    reason = exc.code.value if isinstance(exc, PersonalError) else exc.code
                    self.store._decide_unaccepted(
                        self.store.owner_id,
                        "admit",
                        key,
                        request_digest,
                        status="registration_refused" if oldop["status"] == "unknown" else "rejected",
                        reason=reason,
                    )
            self.fault("inbox_before_projection")
            result = self.resolve_initial(key)
            self.fault("inbox_projection_ack")
            return result

    def _initial_phase(self, c, b, phase, *, write=False):
        from uuid import UUID, uuid5

        kind = "inbox_initial_" + phase + "59"
        key = str(uuid5(UUID(b["source_id"]), kind))
        binding = dict(
            protocol=1,
            installation=self.store.installation_id,
            project=self.store.project_id,
            owner=self.store.owner_id,
            source_id=b["source_id"],
            envelope_digest=digest(b),
            phase=phase,
        )
        row = c.execute("SELECT * FROM commands10 WHERE id=?", (key,)).fetchone()
        if row:
            if row["kind"] != kind or row["digest"] != digest(b) or decode(row["result"]) != binding:
                raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
            return binding
        if write:
            c.execute("INSERT INTO commands10 VALUES(?,?,?,?)", (key, kind, digest(b), encode(binding)))
            return binding
        return None

    def _initial_unregistered_proof(self, c, row, b):
        # A NEW current-writer assertion, never a claimed historical refusal.
        # Absence of a correlation alone is insufficient: validate the immutable
        # envelope, phase/uncertainty receipts and canonical acceptance graph.
        closed(b, {"kind", "source_id", "draft_id", "draft_revision", "queue_consent"})
        validate("personal_id", b["source_id"])
        validate("revision_ref", dict(id=b["draft_id"], revision=b["draft_revision"]))
        if b["kind"] != "initial" or type(b["queue_consent"]) is not bool:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        if row["source_id"] != b["source_id"] or row["digest"] != digest(b):
            raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
        received = self._initial_phase(c, b, "received")
        if self._initial_phase(c, b, "uncertain"):
            return None
        if row["state"] != "pending" or row["task_id"] is not None:
            return None
        from .migrations import SCHEMA_VERSION

        version = c.execute("PRAGMA user_version").fetchone()[0]
        if version != SCHEMA_VERSION:
            return None
        key = b["source_id"]
        for table in ("correlations", "operations", "operation_events", "pending_intents"):
            if c.execute(f"SELECT 1 FROM {table} WHERE key=? LIMIT 1", (key,)).fetchone():
                return None
        # In this protocol only atomic accepted operation+event+Task creates an
        # effect. An inconsistent legacy graph cannot establish this proof.
        if c.execute("PRAGMA foreign_key_check").fetchone():
            return None
        if c.execute(
            "SELECT 1 FROM tasks t WHERE NOT EXISTS(SELECT 1 FROM operations o JOIN operation_events e USING(caller,operation,key) WHERE o.task_id=t.id AND o.status='accepted' AND e.status='accepted' AND e.commit_id=o.commit_id) LIMIT 1"
        ).fetchone():
            return None
        return dict(
            protocol=1,
            source_id=key,
            envelope_digest=row["digest"],
            schema_version=version,
            provenance="received_phase_current_fence" if received else "legacy_recovery_current_fence",
            checks=[
                "exact_envelope",
                "current_supported_schema",
                "no_key_correlation_operation_event_or_pending",
                "foreign_keys",
                "accepted_task_operation_event_graph",
                "writer_rechecked_before_terminal_fence",
            ],
        )

    def _initial_projection(self, c, key):
        row = c.execute("SELECT * FROM inbox10 WHERE source_id=?", (key,)).fetchone()
        if not row:
            raise PersonalError(ErrorCode.MISSING_ENTITY)
        b = decode(row["body"])
        result = dict(row)
        from .restore15 import archived

        if archived(self.store.home, "inbox", key):
            return {**result, "reason": "restored_history_no_read_repair", "can_close_unaccepted": False}
        if b["kind"] != "initial":
            return result
        correlation = c.execute(
            "SELECT * FROM correlations WHERE caller=? AND operation='admit' AND key=?", (self.store.owner_id, key)
        ).fetchone()
        op = c.execute(
            "SELECT * FROM operations WHERE caller=? AND operation='admit' AND key=?", (self.store.owner_id, key)
        ).fetchone()
        if correlation and (correlation["draft_id"], correlation["draft_revision"]) != (
            b["draft_id"],
            b["draft_revision"],
        ):
            raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
        if op and correlation and op["digest"] != correlation["digest"]:
            raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
        terminal = op and op["status"] in ("accepted", "rejected", "registration_refused")
        if terminal:
            state = "accepted" if op["status"] == "accepted" else "rejected"
            c.execute("UPDATE inbox10 SET state=?,task_id=? WHERE source_id=?", (state, op["task_id"], key))
            c.execute(
                "DELETE FROM pending_intents WHERE caller=? AND operation='admit' AND key=?", (self.store.owner_id, key)
            )
            result.update(
                state=state,
                task_id=op["task_id"],
                reason=op["reason"],
                outcome=self.store._outcome(op, (self.store.owner_id, "admit", key), op["digest"]),
                can_close_unaccepted=False,
            )
        else:
            can_close = bool(correlation) and (not op or op["observation"] == "known")
            if not correlation and not op:
                can_close = self._initial_unregistered_proof(c, row, b) is not None
            # The canonical acceptance TX is the only path to a Task/effect.
            # Do not close any unknown observation or inconsistent old history.
            if c.execute(
                "SELECT 1 FROM operation_events WHERE caller=? AND operation='admit' AND key=? AND status='accepted'",
                (self.store.owner_id, key),
            ).fetchone():
                can_close = False
            result.update(
                reason="receipt_pending" if op and op["observation"] == "known" else "receipt_unknown",
                can_close_unaccepted=can_close,
            )
        return result

    def resolve_initial(self, key, *, close_unaccepted=False):
        validate("personal_id", key)
        # Same order as initial registration/admission, plus one writer TX.
        # A user close is a NEW authoritative fence, not invented old history.
        with self.lock, self.service.lock:
            with self.store.transaction() as c:
                result = self._initial_projection(c, key)
                if close_unaccepted and result["state"] == "pending" and result.get("can_close_unaccepted"):
                    correlation = c.execute(
                        "SELECT digest FROM correlations WHERE caller=? AND operation='admit' AND key=?",
                        (self.store.owner_id, key),
                    ).fetchone()
                    hashed = correlation[0] if correlation else result["digest"]
                else:
                    return result

            def guard(c):
                current = self._initial_projection(c, key)
                if not current.get("can_close_unaccepted"):
                    raise PersonalError(ErrorCode.RECEIPT_PENDING)
                correlation = c.execute(
                    "SELECT 1 FROM correlations WHERE caller=? AND operation='admit' AND key=?",
                    (self.store.owner_id, key),
                ).fetchone()
                if not correlation:
                    b = decode(current["body"])
                    proof = self._initial_unregistered_proof(c, current, b)
                    if not proof:
                        raise PersonalError(ErrorCode.RECEIPT_PENDING)
                    from uuid import UUID, uuid5

                    # Append provenance atomically with the new rejection.
                    c.execute(
                        "INSERT INTO commands10 VALUES(?,?,?,?)",
                        (
                            str(uuid5(UUID(key), "inbox_initial_close59")),
                            "inbox_initial_close59",
                            current["digest"],
                            encode(proof),
                        ),
                    )

            self.store._decide_unaccepted(
                self.store.owner_id,
                "admit",
                key,
                hashed,
                status="rejected",
                reason="owner_closed_unaccepted",
                _guard=guard,
            )
            with self.store.transaction() as c:
                return self._initial_projection(c, key)

    def inbox_entry(self, key):
        with self.store.transaction() as c:
            return self._initial_projection(c, key)

    def input(self, scope, b=None):
        text_bytes(scope, 200, nonempty=True)
        if b is not None:
            closed(b, {"expected_revision", "text"})
            integer(b["expected_revision"])
            text_bytes(
                b["text"],
                __import__("spl.personal.workload_limits", fromlist=["current"]).current(self.service)["request_bytes"]
                // 2,
            )
        with self.store.transaction() as c:
            row = c.execute("SELECT revision,body FROM input10 WHERE scope=?", (scope,)).fetchone()
            rev = row[0] if row else 0
            if b is not None:
                if rev != b["expected_revision"]:
                    raise PersonalError(ErrorCode.REVISION_CONFLICT, current_revision=rev)
                rev += 1
                c.execute(
                    "INSERT INTO input10 VALUES(?,?,?) ON CONFLICT(scope) DO UPDATE SET revision=excluded.revision,body=excluded.body",
                    (scope, rev, encode({"text": b["text"]})),
                )
                return {"scope": scope, "revision": rev, "text": b["text"], "commit": "saved"}
            return {"scope": scope, "revision": rev, "text": decode(row[1])["text"] if row else ""}
