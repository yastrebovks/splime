"""Data-only same-process I/O leases in the one host resource ledger.

This protocol cannot create children, execute code, or prove a compute tree ended.
Its controller PGID is never adopted, measured, or signalled.
"""

from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
from typing import Any, cast

from spl.personal.dispatch_argv import native_argv, same_argv, valid_argv
from spl.personal.dispatch_process import boot_identity, snapshot
from spl.personal.errors import ErrorCode, PersonalError
from spl.personal.validation import new_id


class IOGuard:
    """Exact anchored single-manager ownership, held until every I/O handle ends."""

    def __init__(self, root: Path):
        self.root = root
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        self.root_info = os.fstat(self.root_fd)
        try:
            self.fd = os.open(
                "io.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=self.root_fd
            )
        except BaseException:
            os.close(self.root_fd)
            raise
        self.info = os.fstat(self.fd)
        if not stat.S_ISREG(self.info.st_mode) or self.info.st_nlink != 1 or self.info.st_uid != os.getuid():
            self.close()
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        self.locked = False
        self.token = new_id()

    def acquire(self) -> bool:
        self.check()
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        self.locked = True
        return True

    def check(self) -> None:
        current = self.root.lstat()
        lock = os.stat("io.lock", dir_fd=self.root_fd, follow_symlinks=False)
        if (current.st_dev, current.st_ino) != (self.root_info.st_dev, self.root_info.st_ino) or (
            lock.st_dev,
            lock.st_ino,
            lock.st_nlink,
            lock.st_uid,
        ) != (self.info.st_dev, self.info.st_ino, 1, os.getuid()):
            raise PersonalError(ErrorCode.SCOPE_DENIED)

    def owner(self) -> dict[str, Any]:
        self.check()
        if not self.locked:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        return {
            "version": 1,
            "root": str(self.root.absolute()),
            "device": self.root_info.st_dev,
            "inode": self.root_info.st_ino,
            "lock_device": self.info.st_dev,
            "lock_inode": self.info.st_ino,
            "token": self.token,
        }

    def unlock(self) -> None:
        if self.locked:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
            self.locked = False

    def close(self) -> None:
        if getattr(self, "fd", -1) >= 0:
            os.close(self.fd)
            self.fd = -1
        if getattr(self, "root_fd", -1) >= 0:
            os.close(self.root_fd)
            self.root_fd = -1


def controller() -> dict[str, Any]:
    from spl.personal.os_session import session_witness

    session = session_witness()
    before = snapshot(os.getpid())
    argv = native_argv(os.getpid())
    after = snapshot(os.getpid())
    final_session = session_witness()
    if not before or not after or not argv or any(before[k] != after[k] for k in ("pid", "start", "pgid", "ppid")):
        raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
    value = {
        "version": 2,
        "argv_version": 2,
        "pid": os.getpid(),
        "start": after["start"],
        "boot": final_session["legacy_boot_sha256"],
        "os_session": final_session,
        "argv": argv,
    }
    if not valid_controller(value) or _session_identity(value) != _session_identity(
        {"boot": session["legacy_boot_sha256"], "os_session": session}
    ):
        raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
    return value


def _session_identity(value: dict[str, Any]) -> tuple[str, str] | None:
    from .host_resources import controller_session_identity

    return controller_session_identity(value) if "os_session" in value else None


def valid_controller(value: Any) -> bool:
    common = {"version", "argv_version", "pid", "start", "boot", "argv"}
    if not (
        isinstance(value, dict)
        and common <= value.keys()
        and type(value["version"]) is int
        and value["version"] in (1, 2)
        and type(value["argv_version"]) is int
        and value["argv_version"] == 2
        and type(value["pid"]) is int
        and 1 < value["pid"] <= 2**31 - 1
        and isinstance(value["start"], str)
        and 1 <= len(value["start"]) <= 128
        and "\x00" not in value["start"]
        and isinstance(value["boot"], str)
        and re.fullmatch("[0-9a-f]{64}", value["boot"])
        and valid_argv(value["argv"])
    ):
        return False
    if value["version"] == 1:
        return set(value) == common
    return set(value) == common | {"os_session"} and _session_identity(value) is not None


def _same_controller(saved: Any, current: Any) -> bool:
    """New typed sessions survive clock drift; legacy proofs remain exact."""
    if not valid_controller(saved) or not valid_controller(current):
        return False
    if (
        saved["pid"] != current["pid"]
        or saved["start"] != current["start"]
        or not same_argv(saved["argv"], current["argv"])
    ):
        return False
    if saved["version"] == 1 or current["version"] == 1:
        # No inferred OS session, historical rewrite, or legacy proof upgrade.
        return saved["boot"] == current["boot"]
    return _session_identity(saved) == _session_identity(current)


def _controller_key(value: dict[str, Any]) -> tuple[int, str, str, str]:
    session = _session_identity(value) if value["version"] == 2 else ("legacy", value["boot"])
    assert session is not None  # caller has validated the complete proof
    return value["pid"], value["start"], *session


def observation(value: Any) -> str:
    try:
        return _observation(value)
    except Exception:
        return "unknown"


def _observation(value: Any) -> str:
    if not valid_controller(value):
        return "unknown"
    if value["version"] == 1:
        if boot_identity() != value["boot"]:
            # A legacy wall-clock mismatch cannot establish END or a new session.
            return "unknown"
    else:
        from spl.personal.os_session import session_witness

        now = session_witness()
        if _session_identity(value) != _session_identity({"boot": now["legacy_boot_sha256"], "os_session": now}):
            return "unknown"
    current = snapshot(value["pid"])
    if current is None:
        try:
            os.kill(value["pid"], 0)
        except ProcessLookupError:
            return "ended"
        except OSError:
            return "unknown"
        return "unknown"
    if current["state"].startswith("Z"):
        return "ended"
    if current["start"] != value["start"]:
        return "unknown"  # Never adopt a reused live PID.
    argv = native_argv(value["pid"])
    after = snapshot(value["pid"])
    if argv is None or after is None or after["start"] != value["start"] or not same_argv(value["argv"], argv):
        return "unknown"
    return "live"


def totals(conn: sqlite3.Connection) -> dict[str, int]:
    out = {
        k: 0
        for k in (
            "reserved_memory_bytes",
            "observed_owned_bytes",
            "committed_memory_bytes",
            "cpu_millicores",
            "processes",
            "disk_bytes",
            "unknown_observation_allocations",
        )
    }
    seen: set[tuple[int, str, str, str]] = set()
    for row in conn.execute("SELECT * FROM file_io WHERE state!='ended'"):
        demand = json.loads(row["demand"])
        if row["state"] == "retained":
            # Closed copying handles, retained private runtime files. Their
            # disk remains charged across controller death/reopen; no physical
            # controller RSS/CPU/process is attributed to these bytes.
            out["disk_bytes"] += demand["disk_bytes"]
            continue
        proof = json.loads(row["controller"])
        observed = 0
        known = False
        if row["state"] in {"running", "unknown"}:
            state = observation(proof)
            known = state == "live"
            key = _controller_key(proof) if known else None
            if known and key not in seen:
                from .host_telemetry import command

                raw = command(["/bin/ps", "-p", str(proof["pid"]), "-o", "rss="])
                known = bool(raw and raw.isdigit() and observation(proof) == "live")
                if known:
                    observed = int(cast(str, raw)) * 1024
                    seen.add(cast(tuple[int, str, str, str], key))
        if not known:
            out["unknown_observation_allocations"] += 1
        reserved = demand["tool_bytes"]
        out["reserved_memory_bytes"] += reserved
        out["observed_owned_bytes"] += observed
        out["committed_memory_bytes"] += max(reserved, observed)
        for k in ("cpu_millicores", "processes", "disk_bytes"):
            out[k] += demand[k]
    return out


def recover(host: Any, guard: IOGuard) -> list[str]:
    owner = guard.owner()
    ended_keys = []
    with host.transaction() as conn:
        for row in conn.execute("SELECT * FROM file_io WHERE state!='ended'").fetchall():
            if row["state"] == "retained":
                continue
            old = json.loads(row["owner"])
            if not isinstance(old, dict) or any(
                old.get(k) != owner[k] for k in ("version", "root", "device", "inode", "lock_device", "lock_inode")
            ):
                continue
            # The guard excludes a supported old manager. Running I/O still
            # requires positive controller-end proof, not lock/TTL alone.
            state = observation(json.loads(row["controller"]))
            if state == "ended":
                conn.execute("UPDATE file_io SET state='ended',reason='recovered_io_ended' WHERE key=?", (row["key"],))
                ended_keys.append(row["key"])
            else:
                conn.execute("UPDATE file_io SET state='unknown',reason='io_end_unknown' WHERE key=?", (row["key"],))
    return ended_keys


def requested_profile(disk_bytes: int, profile: dict[str, Any] | None) -> dict[str, Any]:
    """Immutable requested resources, separate from sampled controller residency."""
    if type(disk_bytes) is not int or not 0 <= disk_bytes <= 4_398_046_511_104:
        raise PersonalError(ErrorCode.INVALID_SCHEMA)
    if profile is None:
        profile = {
            "version": 1,
            "incremental_bytes": 16 << 20,
            "cpu_millicores": 100,
            "processes": 1,
            "scope": "download-default-v1",
        }
    if (
        type(profile) is not dict
        or set(profile) != {"version", "incremental_bytes", "cpu_millicores", "processes", "scope"}
        or type(profile["version"]) is not int
        or profile["version"] != 1
        or any(type(profile[k]) is not int for k in ("incremental_bytes", "cpu_millicores", "processes"))
        or not 1 <= profile["incremental_bytes"] <= 4_398_046_511_104
        or not 1 <= profile["cpu_millicores"] <= 1_024_000
        or not 1 <= profile["processes"] <= 1024
        or type(profile["scope"]) is not str
        or re.fullmatch(r"[a-zA-Z0-9:_-]{1,128}", profile["scope"]) is None
    ):
        raise PersonalError(ErrorCode.INVALID_SCHEMA)
    return {"profile": dict(profile), "disk_bytes": disk_bytes}


def lookup(host: Any, guard: IOGuard, key: str) -> dict[str, Any] | None:
    """Trusted authoritative readback, limited to this exact root/lock lineage."""
    owner = guard.owner()
    with host.transaction() as conn:
        row = conn.execute("SELECT * FROM file_io WHERE key=?", (key,)).fetchone()
        if row is None:
            return None
        old = json.loads(row["owner"])
        if any(old.get(k) != owner[k] for k in ("version", "root", "device", "inode", "lock_device", "lock_inode")):
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        return dict(row)


def _refuse(host, conn, key, reason, decision, cause=None):
    receipt = host._refusal(conn, key, "file_io_begin", reason, decision, host._lifecycle(conn))
    conn.commit()  # durable refusal is not erased by transaction error rollback
    from .host_resources import HostAdmissionRefusal

    error = HostAdmissionRefusal(receipt)
    if cause is not None:
        raise error from cause
    raise error


def begin(
    host: Any, guard: IOGuard, key: str, disk_bytes: int, *, profile: dict[str, Any] | None = None
) -> dict[str, Any]:
    host.require_boundary("file_io.begin")
    owner = guard.owner()
    if not isinstance(key, str) or not 1 <= len(key) <= 200:
        raise PersonalError(ErrorCode.INVALID_SCHEMA)
    requested = requested_profile(disk_bytes, profile)
    try:
        proof = controller()
    except (PersonalError, OSError) as primary:
        with host.transaction() as conn:
            _refuse(
                host,
                conn,
                key,
                "controller_identity_unproven",
                dict(phase="controller_identity", policy=host._policy(conn), requested_profile=requested),
                cause=primary,
            )

    def previous(conn: sqlite3.Connection) -> dict[str, Any] | None:
        old = conn.execute("SELECT * FROM file_io WHERE key=?", (key,)).fetchone()
        if old is None:
            return None
        request = conn.execute("SELECT requested FROM file_io_requests WHERE key=?", (key,)).fetchone()
        # Persisted v5 rows used only the old default; no reinterpretation of demand/RSS.
        original = (
            json.loads(request[0]) if request else requested_profile(json.loads(old["demand"])["disk_bytes"], None)
        )
        if original != requested or json.loads(old["owner"]) != owner:
            raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
        if (
            old["epoch"] != host.epoch
            or not _same_controller(json.loads(old["controller"]), proof)
            or old["state"] != "running"
        ):
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        return dict(old)

    # Lost ACK retry returns the original reservation without another RSS/sample read.
    with host.transaction() as conn:
        old = previous(conn)
        if old is not None:
            return old
    from spl.daemon.host_telemetry import command

    raw = command(["/bin/ps", "-p", str(proof["pid"]), "-o", "rss="])
    if not raw or not raw.isdigit() or observation(proof) != "live":
        with host.transaction() as conn:
            _refuse(
                host,
                conn,
                key,
                "telemetry_unknown",
                dict(
                    phase="controller_rss",
                    policy=host._policy(conn),
                    requested_profile=requested,
                    readings=dict(controller_rss_kib=int(raw) if raw and raw.isdigit() else None),
                ),
            )
    p = requested["profile"]
    demand = {
        "schema_version": 1,
        "resource_class": "tool",
        "resident_bytes": 0,
        "scratch_bytes": 0,
        "loading_bytes": 0,
        "tool_bytes": int(raw) * 1024 + p["incremental_bytes"],
        "vram_bytes": 0,
        "cpu_millicores": p["cpu_millicores"],
        "processes": p["processes"],
        "disk_bytes": disk_bytes,
        "required_enforcement": "admission_monitoring",
    }
    sample = host.sample(host.root)
    with host.transaction() as conn:
        old = previous(conn)
        if old is not None:
            return old
        existing = conn.execute("SELECT count(*) FROM file_io WHERE state NOT IN('ended','retained')").fetchone()[0]
        if existing:
            _refuse(
                host,
                conn,
                key,
                "existing_io",
                dict(phase="existing_io", existing_io_count=existing, policy=host._policy(conn), demand=demand),
            )
        decision = dict(phase="admission")
        reason = host._availability(conn, demand, sample, decision=decision)
        if reason:
            _refuse(host, conn, key, reason, decision)
        conn.execute(
            "INSERT INTO file_io VALUES(?,?,?,?,?,?,?,?)",
            (
                key,
                host.epoch,
                json.dumps(owner),
                json.dumps(proof),
                json.dumps(demand),
                "running",
                "io_started",
                host._policy(conn)["revision"],
            ),
        )
        conn.execute("INSERT INTO file_io_requests VALUES(?,?)", (key, json.dumps(requested)))
    return {"key": key, "state": "running"}


def finish(host: Any, guard: IOGuard, key: str, *, handles_closed: bool) -> bool:
    """Called only after close/join; bool is trusted owner input, never HTTP proof."""
    if handles_closed is not True:
        return False
    owner = guard.owner()
    current = controller()
    with host.transaction() as conn:
        row = conn.execute("SELECT * FROM file_io WHERE key=?", (key,)).fetchone()
        if (
            not row
            or row["epoch"] != host.epoch
            or json.loads(row["owner"]) != owner
            or not _same_controller(json.loads(row["controller"]), current)
        ):
            return False
        if row["state"] == "ended":
            return True
        conn.execute("UPDATE file_io SET state='ended',reason='io_handles_closed_joined' WHERE key=?", (key,))
    return True


def retain_runtime(host: Any, guard: IOGuard, key: str, *, handles_closed: bool) -> bool:
    """Positive copy-handle end without freeing the private runtime disk.

    Trusted supervisor only, no client receipt, no deletion or new launch.
    Reopen retains the charge until addressed cleanup actually removes files.
    """
    if handles_closed is not True:
        return False
    owner = guard.owner()
    proof = controller()
    with host.transaction() as c:
        row = c.execute("SELECT * FROM file_io WHERE key=?", (key,)).fetchone()
        if (
            row is None
            or row["epoch"] != host.epoch
            or json.loads(row["owner"]) != owner
            or not _same_controller(json.loads(row["controller"]), proof)
            or row["state"] not in {"running", "retained"}
        ):
            return False
        c.execute(
            "UPDATE file_io SET state='retained',reason='runtime_copy_handles_ended_disk_retained' WHERE key=?", (key,)
        )
    return True


def retire_runtime(host: Any, guard: IOGuard, key: str, cleanup_key: str, *, files_removed: bool) -> bool:
    """Retire closed retained disk only after current owned cleanup removed it."""
    if files_removed is not True:
        return False
    owner = guard.owner()
    proof = controller()
    with host.transaction() as c:
        old = c.execute("SELECT * FROM file_io WHERE key=?", (key,)).fetchone()
        work = c.execute("SELECT * FROM file_io WHERE key=?", (cleanup_key,)).fetchone()
        if old is None:
            return False
        if old["state"] == "ended":
            return True
        if (
            old["state"] != "retained"
            or work is None
            or work["state"] != "running"
            or work["epoch"] != host.epoch
            or json.loads(work["owner"]) != owner
            or not _same_controller(json.loads(work["controller"]), proof)
        ):
            return False
        previous = json.loads(old["owner"])
        if any(
            previous.get(k) != owner[k] for k in ("version", "root", "device", "inode", "lock_device", "lock_inode")
        ):
            return False
        c.execute(
            "UPDATE file_io SET state='ended',reason='retained_runtime_files_removed_by_owned_cleanup' WHERE key=?",
            (key,),
        )
    return True
