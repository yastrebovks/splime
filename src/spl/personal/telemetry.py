"""Optional content-free capture, durable outbox and local privacy policy.

Only committed lifecycle facts enter this module. It never reads prompts/source,
probes hardware, reconstructs pre-instrumentation history or grants execution.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import os
import stat
import time
from pathlib import Path
from threading import Event, RLock, Thread
from uuid import uuid4
from contextlib import contextmanager
from contextvars import ContextVar

from spl.telemetry_contract import (
    CONTRACT,
    MAX_AGE_SECONDS,
    MAX_QUEUE_BYTES,
    MAX_QUEUE_EVENTS,
    TelemetryValidationError,
    canonical_event,
    utc_stamp,
    validate_event,
)
from .database import decode, encode
from .local_python.service import PythonFailure

_CREATION_ORIGIN = ContextVar("telemetry_creation_origin", default="user")


def uid():
    return str(uuid4())


def release_configuration():
    """Read the official defaults packaged with this exact SDK release."""
    value = json.loads(Path(__file__).with_name("release-config.json").read_text())
    from .telemetry_delivery import collector_origin

    origin = collector_origin(value["usage"]["collector_origin"])
    if (
        value["schema_version"] != 1
        or not origin.startswith("https://")
        or value["usage"]["default_enabled"] is not True
    ):
        raise ValueError("Invalid packaged Personal usage configuration.")
    return value["version"], origin


def private_json(path, data):
    """Owner-only atomic state; a credential never enters a URL or diagnostic."""
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    parent = path.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.getuid() or parent.st_mode & 0o077:
        raise OSError("unsafe_telemetry_directory")
    try:
        old = path.lstat()
        if not stat.S_ISREG(old.st_mode) or old.st_uid != os.getuid() or old.st_nlink != 1 or old.st_mode & 0o077:
            raise OSError("unsafe_telemetry_file")
    except FileNotFoundError:
        pass
    temporary = path.with_name(path.name + "." + uid() + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(data, stream, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def read_private(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "r") as stream:
        st = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_uid != os.getuid()
            or st.st_nlink != 1
            or st.st_mode & 0o077
            or st.st_size > 65536
        ):
            raise OSError("unsafe_telemetry_file")
        return json.load(stream)


class Telemetry:
    def __init__(self, store, *, ledger_root=None, transport=None):
        self.store = store
        self.lock = RLock()
        self.stop = Event()
        self.delivery_wakeup = Event()
        self.in_flight = False
        self.worker = None
        self.transport = transport
        self.process_session_id = uid()
        self.app_version, default_collector = release_configuration()
        self.ledger_root = Path(ledger_root) if ledger_root else Path.home() / ".local/share/splime/telemetry-privacy"
        self.secrets_path = store.home / "telemetry-credentials.json"
        self.coverage_unknown = False
        try:
            self.credentials = read_private(self.secrets_path) or {}
        except (OSError, ValueError):
            self.credentials = {}
            self.coverage_unknown = True
        self._needs_delivery = False
        self._receipt_policy = None
        st = store.home.stat()
        location = hashlib.sha256(f"{store.home.absolute()}:{st.st_dev}:{st.st_ino}".encode()).hexdigest()
        with store.transaction() as c:
            row = c.execute("SELECT body FROM telemetry_state WHERE id=1").fetchone()
            if not row and "SPL_PERSONAL_COLLECTOR_ORIGIN" in os.environ:
                from .telemetry_delivery import collector_origin

                initial_origin = os.environ["SPL_PERSONAL_COLLECTOR_ORIGIN"]
                default_collector = None if initial_origin == "off" else collector_origin(initial_origin)
            self.recovery_kind = "restart" if row else None
            state = (
                decode(row[0])
                if row
                else {
                    "telemetry_installation_id": uid(),
                    "producer_incarnation_id": uid(),
                    "privacy_epoch": uid(),
                    "revision": 1,
                    "enabled": True,
                    "explicit": False,
                    "notice_pending": True,
                    "capture_started_at": utc_stamp(),
                    "sequence": 0,
                    "collector_origin": default_collector,
                    "last_success_at": None,
                    "delivery_state": "pending" if default_collector else "not_configured",
                    "delivery_reason": None,
                    "next_attempt_at": 0,
                    "failures": 0,
                    "binding_revision": 0,
                    "binding": None,
                    "location": location,
                    "fenced": False,
                    "policy_version": 1,
                }
            )
            try:
                ledger = read_private(self.ledger_root / (state["telemetry_installation_id"] + ".json"))
            except (OSError, ValueError):
                ledger = {"enabled": False, "explicit": True, "revision": state["revision"] + 1}
                self.coverage_unknown = True
            if ledger and ledger.get("explicit") and (not ledger["enabled"] or ledger["revision"] > state["revision"]):
                self.recovery_kind = "restore"
                state.update(
                    enabled=False,
                    explicit=True,
                    notice_pending=False,
                    revision=max(state["revision"], ledger["revision"]),
                )
            if state.get("location") != location:
                self.recovery_kind = "clone"
                state.update(
                    enabled=False,
                    explicit=True,
                    notice_pending=False,
                    fenced=True,
                    producer_incarnation_id=uid(),
                    location=location,
                )
                self.credentials = {}
            if state.get("fenced"):
                self.credentials = {}
            if not state["enabled"]:
                c.execute("DELETE FROM telemetry_outbox")
                if state["delivery_state"] == "pending":
                    state["delivery_state"] = "disabled"
            self._write(c, state)
        store.telemetry_capture = self.flush_capture
        self.store.telemetry = self

    @staticmethod
    def _read(c):
        return decode(c.execute("SELECT body FROM telemetry_state WHERE id=1").fetchone()[0])

    def _write(self, c, state):
        self._session_notice = {k: state[k] for k in ("enabled", "notice_pending")}
        receipt_policy = {"enabled": state["enabled"], "privacy_epoch": state["privacy_epoch"]}
        if self._receipt_policy != receipt_policy:
            try:
                private_json(self.store.home / "telemetry-receipts-policy.json", receipt_policy)
            except OSError:
                self.coverage_unknown = True
            else:
                self._receipt_policy = receipt_policy
        c.execute(
            "INSERT INTO telemetry_state VALUES(1,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body", (encode(state),)
        )

    @staticmethod
    def gap(c, reason, count=1):
        now = time.time()
        c.execute(
            "INSERT INTO telemetry_gaps VALUES(?,?,?,?) ON CONFLICT(reason) DO UPDATE SET count=count+excluded.count,last_at=excluded.last_at",
            (reason, count, now, now),
        )

    def pseudonym(self, c, key):
        if key is None:
            return None
        scoped_key = hashlib.sha256((self._read(c)["telemetry_installation_id"] + "\0" + str(key)).encode()).hexdigest()
        row = c.execute("SELECT pseudonym FROM telemetry_subjects WHERE local_key=?", (scoped_key,)).fetchone()
        if row:
            return row[0]
        value = uid()
        c.execute("INSERT INTO telemetry_subjects VALUES(?,?)", (scoped_key, value))
        return value

    def record(self, event_type, local_key, properties, *, conn=None, source="personal", marker=None, occurred_at=None):
        if conn is None:
            with self.store.transaction() as c:
                result = self.record(
                    event_type, local_key, properties, conn=c, source=source, marker=marker, occurred_at=occurred_at
                )
            self.kick()
            return result
        c = conn
        if marker:
            if c.execute("SELECT 1 FROM telemetry_markers WHERE marker=?", (marker,)).fetchone():
                return
            c.execute("INSERT INTO telemetry_markers VALUES(?,?)", (marker, time.time()))
        state = self._read(c)
        props = dict(properties)
        for key in ("root_id", "parent_id"):
            if props.get(key) is not None:
                props[key] = self.pseudonym(c, props[key])
        state["sequence"] += 1
        event = {
            "contract": CONTRACT,
            "schema_version": 1,
            "event_type": event_type,
            "event_id": uid(),
            "installation_id": state["telemetry_installation_id"],
            "producer_incarnation_id": state["producer_incarnation_id"],
            "sequence": state["sequence"],
            "privacy_epoch": state["privacy_epoch"],
            "process_session_id": self.process_session_id,
            "occurred_at": occurred_at or utc_stamp(),
            "app_version": self.app_version,
            "build_version": "telemetry-sph-v1",
            "source": source,
            "subject_id": self.pseudonym(c, local_key),
            "properties": props,
        }
        try:
            validate_event(event)
        except TelemetryValidationError:
            self.gap(c, "invalid")
            self._write(c, state)
            return
        status = props.get("status", "")
        count_key = "count:" + event_type + ":" + str(event["subject_id"]) + ":" + status
        if not c.execute("SELECT 1 FROM telemetry_markers WHERE marker=?", (count_key,)).fetchone():
            c.execute("INSERT INTO telemetry_markers VALUES(?,?)", (count_key, time.time()))
            c.execute(
                "INSERT INTO telemetry_counts VALUES(?,?,1) ON CONFLICT(event_type,status) DO UPDATE SET count=count+1",
                (event_type, status),
            )
        if props.get("end_confirmed") is True:
            end_key = "end:" + event_type + ":" + str(event["subject_id"])
            if not c.execute("SELECT 1 FROM telemetry_markers WHERE marker=?", (end_key,)).fetchone():
                c.execute("INSERT INTO telemetry_markers VALUES(?,?)", (end_key, time.time()))
                c.execute(
                    "INSERT INTO telemetry_counts VALUES(?,'end_confirmed',1) ON CONFLICT(event_type,status) DO UPDATE SET count=count+1",
                    (event_type,),
                )
        self._write(c, state)
        if not state["enabled"] or state.get("fenced"):
            return
        self.expire(c)
        raw = canonical_event(event).decode()
        count, size = c.execute("SELECT count(*),coalesce(sum(bytes),0) FROM telemetry_outbox").fetchone()
        if count >= MAX_QUEUE_EVENTS or size + len(raw) > MAX_QUEUE_BYTES:
            self.gap(c, "overflow")
            return
        c.execute(
            "INSERT INTO telemetry_outbox VALUES(?,?,?,?,?)",
            (event["event_id"], event["sequence"], time.time(), len(raw), raw),
        )
        self._needs_delivery = True
        return event

    def flush_capture(self, c):
        # Only the analytics statements are inside this savepoint. Primary DB
        # integrity/I/O failures keep propagating through Database.transaction.
        count = c.execute("SELECT count(*) FROM telemetry_capture").fetchone()[0]
        if not count:
            return
        c.execute("SAVEPOINT telemetry_capture_flush")
        try:
            self._flush_capture(c)
        except sqlite3.IntegrityError:
            c.execute("ROLLBACK TO telemetry_capture_flush")
            c.execute("RELEASE telemetry_capture_flush")
            c.execute("DELETE FROM telemetry_capture")
            self.gap(c, "storage", count)
            self.coverage_unknown = True
        else:
            c.execute("RELEASE telemetry_capture_flush")

    def _flush_capture(self, c):
        rows = c.execute("SELECT * FROM telemetry_capture ORDER BY id LIMIT 1024").fetchall()
        for row in rows:
            props = decode(row["body"])
            model_key = props.pop("_private_model_key", None)
            for key in ("requested_model", "actual_model"):
                model = props.get(key)
                if isinstance(model, dict) and model.get("scope") == "private":
                    model["pseudonym"] = self.pseudonym(c, "model:" + str(model_key))
            source = props.pop("_source", "personal")
            if row["kind"] in {"entity_created", "entity_revision_created"} and props.get("origin") in {
                "user",
                "unknown",
            }:
                props["origin"] = _CREATION_ORIGIN.get()
            status = props.get("status")
            if status in ("waiting_resources", "awaiting_input", "waiting_for_answer", "waiting_for_approval"):
                props["status"] = "waiting"
            elif status in ("loading", "generating", "cancelling", "cancel_requested"):
                props["status"] = "running"
            elif status in ("interrupted", "needs_review"):
                props["status"] = "unknown"
            elif status == "partial":
                props.update(status="unknown", code="other")
            elif status == "length_limit":
                props.update(status="succeeded", code="output_limit")
            elif status is None and "status" in props:
                props["status"] = "unknown"
            elif status and status.startswith("budget_"):
                props.update(status="rejected", code="budget")
            elif status in ("queue_timeout", "answer_timeout"):
                props.update(status="expired", code="timeout")
            elif status in ("denied", "revoked"):
                props.update(status="rejected", code="permission")
            if "end_confirmed" in props and props["end_confirmed"] is not None:
                props["end_confirmed"] = bool(props["end_confirmed"])
            self.record(row["kind"], row["local_key"], props, conn=c, source=source)
        if rows:
            c.execute("DELETE FROM telemetry_capture WHERE id<=?", (rows[-1]["id"],))

    def expire(self, c):
        count = c.execute(
            "SELECT count(*) FROM telemetry_outbox WHERE created<?", (time.time() - MAX_AGE_SECONDS,)
        ).fetchone()[0]
        if count:
            c.execute("DELETE FROM telemetry_outbox WHERE created<?", (time.time() - MAX_AGE_SECONDS,))
            self.gap(c, "expired", count)

    def status(self):
        with self.store.transaction() as c:
            s = self._read(c)
            count, size = c.execute("SELECT count(*),coalesce(sum(bytes),0) FROM telemetry_outbox").fetchone()
            return {
                k: s[k]
                for k in (
                    "enabled",
                    "explicit",
                    "revision",
                    "privacy_epoch",
                    "notice_pending",
                    "capture_started_at",
                    "collector_origin",
                )
            } | {
                "fenced": s.get("fenced", False),
                "delivery": {
                    "state": s["delivery_state"],
                    "reason": s["delivery_reason"],
                    "pending_count": count,
                    "pending_bytes": size,
                    "last_success_at": s["last_success_at"],
                    "in_flight": self.in_flight,
                    "next_attempt_at": s["next_attempt_at"],
                },
                "counters": [dict(r) for r in c.execute("SELECT * FROM telemetry_counts ORDER BY event_type,status")],
                "gaps": [dict(r) for r in c.execute("SELECT * FROM telemetry_gaps")],
                "association": {
                    "state": "linked" if s.get("binding") else "anonymous",
                    "binding": s.get("binding"),
                    "account": s.get("account_label"),
                    "revision": s["binding_revision"],
                },
                "coverage": {
                    "since": s["capture_started_at"],
                    "unknown": self.coverage_unknown,
                    "history_before_capture": "not_collected",
                    "usage": "generation_only",
                    "hardware": "existing_measurements_only",
                },
            }

    def session_notice(self):
        return dict(self._session_notice)

    def notice(self):
        with self.store.transaction() as c:
            s = self._read(c)
            s["notice_pending"] = False
            self._write(c, s)
        return self.status()

    def privacy(self, value):
        if (
            set(value) != {"enabled", "expected_revision"}
            or type(value["enabled"]) is not bool
            or type(value["expected_revision"]) is not int
        ):
            raise PythonFailure("invalid_schema", 422, "Choose whether to share future technical usage.")
        with self.lock, self.store.transaction() as c:
            s = self._read(c)
            if value["expected_revision"] != s["revision"]:
                raise PythonFailure("privacy_conflict", 409, "Privacy changed. Refresh before changing it again.")
            if value["enabled"] and s.get("fenced"):
                raise PythonFailure(
                    "producer_fenced",
                    409,
                    "This is a copied or restored home. Reset its telemetry identity before sharing future events.",
                )
            s.update(
                enabled=value["enabled"],
                explicit=True,
                notice_pending=False,
                revision=s["revision"] + 1,
                effective_at=utc_stamp(),
                failures=0,
                next_attempt_at=0,
            )
            if s["enabled"]:
                s.update(privacy_epoch=uid(), producer_incarnation_id=uid())
            # External OFF durability comes before the replaceable home commit.
            try:
                private_json(
                    self.ledger_root / (s["telemetry_installation_id"] + ".json"),
                    {k: s[k] for k in ("enabled", "explicit", "revision", "privacy_epoch")},
                )
            except OSError:
                if s["enabled"]:
                    raise PythonFailure(
                        "privacy_storage", 503, "Could not save durable privacy policy. Sharing remains off."
                    ) from None
                self.coverage_unknown = True
            c.execute("DELETE FROM telemetry_outbox")
            s["delivery_state"] = "disabled" if not s["enabled"] else "pending"
            s["delivery_reason"] = None
            self._write(c, s)
        self.kick(policy=True)
        return self.status()

    def preview(self):
        with self.store.transaction() as c:
            rows = c.execute("SELECT body FROM telemetry_outbox ORDER BY sequence LIMIT 10").fetchall()
            events = [decode(r[0]) for r in rows]
        return {"events": events, "coverage": self.status()["coverage"]}

    def export_local(self):
        return {
            "schema": "spl.personal_telemetry.local_export.v1",
            "scope": "local_content_free_counters",
            "exported_at": utc_stamp(),
            **self.status(),
        }

    def configure(self, value):
        from .telemetry_delivery import collector_origin

        if set(value) != {"collector_origin"}:
            raise PythonFailure("invalid_schema", 422, "Choose the independent collector origin.")
        origin = collector_origin(value["collector_origin"])
        with self.store.transaction() as c:
            s = self._read(c)
            if s["collector_origin"] != origin and self.credentials:
                raise PythonFailure(
                    "collector_pinned",
                    409,
                    "This identity is bound to its collector. Reset telemetry identity before changing collector.",
                )
            s.update(
                collector_origin=origin, delivery_state="pending" if s["enabled"] else "disabled", next_attempt_at=0
            )
            self._write(c, s)
        self.kick()
        return self.status()

    def kick(self, *, policy=False):
        # Never an idle timer or a model/hardware monitor. One bounded worker only
        # while optional committed work or an explicit policy transition exists.
        self.delivery_wakeup.set()
        with self.lock:
            if self.stop.is_set() or self.worker and self.worker.is_alive():
                return
            with self.store.transaction() as c:
                s = self._read(c)
                pending = c.execute("SELECT 1 FROM telemetry_outbox LIMIT 1").fetchone()
            if not s["collector_origin"] or not policy and (not s["enabled"] or not pending):
                return
            self.worker = Thread(target=self._deliver, args=(policy,), name="personal-usage-export", daemon=True)
            self.worker.start()

    def _deliver(self, policy):
        from .telemetry_delivery import deliver

        deliver(self, policy)

    def hardware(self, host):
        measured = host.get("sampled_at")
        if not measured:
            return
        raw_os = host.get("os", "unknown").lower()
        unified = any(g.get("unified_memory") for g in host.get("gpus", []))
        backend = host.get("chosen_backend", "unknown").lower()
        if backend not in {"metal", "cuda", "vulkan", "rocm", "cpu"}:
            backend = "unknown"
        shape = {k: host.get(k) for k in ("os", "arch")}
        shape.update(
            ram=host.get("memory", {}).get("total_bytes"),
            cpu=host.get("cpu", {}).get("logical"),
            unified=unified,
            backend=backend,
            dedicated=[g.get("memory_bytes") for g in host.get("gpus", []) if g.get("discrete")],
        )
        identity = hashlib.sha256(json.dumps(shape, sort_keys=True).encode()).hexdigest()
        with self.store.transaction() as c:
            snapshot = self.pseudonym(c, "hardware:" + identity)
            self.record(
                "hardware_snapshot",
                snapshot,
                {
                    "snapshot_id": snapshot,
                    "measured_at": measured,
                    "source": "existing_measurement",
                    "scope": "host",
                    "os": "macos" if raw_os == "darwin" else raw_os if raw_os in {"linux", "windows"} else "unknown",
                    "arch": host.get("arch") if host.get("arch") in {"arm64", "x86_64"} else "unknown",
                    "cpu_cores": host.get("cpu", {}).get("logical"),
                    "ram_bytes": host.get("memory", {}).get("total_bytes"),
                    "unified_bytes": host.get("memory", {}).get("total_bytes") if unified else None,
                    "dedicated_gpu_bytes": []
                    if unified
                    else [
                        g["memory_bytes"]
                        for g in host.get("gpus", [])
                        if g.get("discrete") and isinstance(g.get("memory_bytes"), int)
                    ],
                    "gpu_backend": backend,
                    "reason": None,
                },
                conn=c,
                marker="hardware:" + identity,
            )
            self.latest_hardware_snapshot_id = snapshot

    @contextmanager
    def creation_origin(self, value):
        if value not in {"user", "import", "restore", "clone", "builtin", "generated", "unknown"}:
            raise ValueError("invalid_creation_origin")
        token = _CREATION_ORIGIN.set(value)
        try:
            yield
        finally:
            _CREATION_ORIGIN.reset(token)

    def reset(self, value):
        if set(value) != {"expected_revision"} or type(value["expected_revision"]) is not int:
            raise PythonFailure(
                "invalid_schema", 422, "Review the current privacy revision before resetting telemetry identity."
            )
        from .telemetry_delivery import call, DeliveryError

        with self.lock:
            with self.store.transaction() as c:
                s = self._read(c)
            if s["revision"] != value["expected_revision"]:
                raise PythonFailure("privacy_conflict", 409, "Privacy changed. Refresh before resetting identity.")
            if self.credentials and s["collector_origin"]:
                try:
                    call(self, "/credentials/revoke", {}, self.credentials["management_credential"])
                except DeliveryError:
                    raise PythonFailure(
                        "revocation_required",
                        503,
                        "Connect to the collector to revoke the old upload credential before resetting identity.",
                    ) from None
            private_json(
                self.ledger_root / (s["telemetry_installation_id"] + ".json"),
                {
                    "enabled": False,
                    "explicit": True,
                    "revision": s["revision"] + 1,
                    "privacy_epoch": s["privacy_epoch"],
                },
            )
            with self.store.transaction() as c:
                s.update(
                    telemetry_installation_id=uid(),
                    producer_incarnation_id=uid(),
                    privacy_epoch=uid(),
                    sequence=0,
                    enabled=False,
                    explicit=True,
                    notice_pending=False,
                    fenced=False,
                    revision=s["revision"] + 1,
                    binding=None,
                    account_label=None,
                    binding_revision=0,
                    delivery_state="disabled",
                    last_success_at=None,
                    failures=0,
                    next_attempt_at=0,
                )
                c.execute("DELETE FROM telemetry_outbox")
                c.execute("DELETE FROM telemetry_subjects")
                self._write(c, s)
            self.credentials = {}
            private_json(self.secrets_path, {})
        return self.status()

    def committed(self):
        if self._needs_delivery:
            self._needs_delivery = False
            self.kick()

    def startup_policy_sync(self):
        """One owner-lifecycle fence sync; never a periodic or empty-queue upload."""
        with self.lock:
            if getattr(self, "_startup_policy_checked", False) or self.stop.is_set():
                return
            self._startup_policy_checked = True
            with self.store.transaction() as connection:
                state = self._read(connection)
            if not state["enabled"] and state["collector_origin"] and self.credentials.get("enabled"):
                self.kick(policy=True)

    def close(self):
        # The transport uses this lock for every short DB transaction. After
        # stop is set, a late socket completion cannot touch a closing store.
        with self.lock:
            self.stop.set()
            self.delivery_wakeup.set()
        if self.worker and self.worker.is_alive():
            self.worker.join(timeout=6)
        self.store.telemetry_capture = None
        self.store.telemetry_committed = None
