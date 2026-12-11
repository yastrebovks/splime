"""Offline, owner-local bundle manager. Also executable as a stdlib-only bootstrap.

No service import at module load, no network/pip/PATH lookup, no global install.
Maintenance success requires released control/controller locks, never PID expiry.
"""

from __future__ import annotations
import argparse
import contextlib

try:
    import fcntl
except ImportError:  # Standalone Core still imports on non-POSIX platforms.
    fcntl = None
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import time
import threading
import functools
import uuid
import zipfile

MAX_FILE = 2 << 30
MAX_TOTAL = 32 << 30
RESERVE = 512 << 20
SCHEMA_MIN, SCHEMA_MAX = 18, 18
MANAGED_DATABASES = {"personal.sqlite3", "core/daemon.sqlite3"}


class Refusal(RuntimeError):
    pass


class ManagedCoreBoundaryError(Refusal):
    """A managed Core operation was refused before its first effect."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


_core_context15 = threading.local()


def _managed_core15(home):
    if home is None:
        return None
    core = Path(home).expanduser().absolute()

    def anchored(path):
        if path.name != "core":
            return False
        if any(
            (path.parent / name).exists() or (path.parent / name).is_symlink()
            for name in ("deployment15.json", "maintenance15.json", "moved15.json", "restore15.json")
        ):
            return True
        config = path.parent.parent.parent / "manager.json"
        if config.exists() or config.is_symlink():
            file_info(config)
            value = read(config)
            return value.get("format") == 15
        return False

    if not anchored(core):
        core = core.resolve()
        if not anchored(core):
            return None
    marker = core.parent / "deployment15.json"
    private_dir(core.parent, create=False)
    if not marker.exists():
        raise ManagedCoreBoundaryError("managed_core_identity_missing")
    file_info(marker)
    if read(marker).get("format") != 15:
        raise ManagedCoreBoundaryError("managed_core_identity_invalid")
    if core.is_symlink() or core != core.resolve():
        raise ManagedCoreBoundaryError("managed_core_path_changed")
    if fcntl is None:
        raise ManagedCoreBoundaryError("managed_core_platform_unsupported")
    return core


def _core_stack15():
    if not hasattr(_core_context15, "stack"):
        _core_context15.stack = []
    return _core_context15.stack


class CoreOperationLease15:
    """Transferable shared operation ownership, including non-SQL file effects.

    A live admitted lease can finish after maintenance closes new admission.
    It is never reconstructed from a PID, row, or caller-provided boolean.
    """

    def __init__(self, core, fd):
        self.core = core
        self.fd = fd
        self._refs = 1
        self._mutex = threading.Lock()
        self.pid = os.getpid()

    def retain(self):
        if self.pid != os.getpid():
            raise ManagedCoreBoundaryError("managed_core_lease_closed")
        with self._mutex:
            if self.fd < 0 or self.pid != os.getpid():
                raise ManagedCoreBoundaryError("managed_core_lease_closed")
            current = self.core.stat(follow_symlinks=False)
            anchored = os.fstat(self.fd)
            if (current.st_dev, current.st_ino) != (anchored.st_dev, anchored.st_ino):
                raise ManagedCoreBoundaryError("managed_core_path_changed")
            self._refs += 1
        return self

    def release(self):
        if self.pid != os.getpid():
            # A mutex held by a vanished sibling at fork is never acquired in
            # the child. Closing its inherited fd must not LOCK_UN the parent.
            fd = self.fd
            self.fd = -1
            if fd >= 0:
                os.close(fd)
            return
        with self._mutex:
            if self.fd < 0:
                return
            if self.pid != os.getpid():
                # A fork inherited the open file description. LOCK_UN here
                # would also unlock the parent's still-live operation.
                fd = self.fd
                self.fd = -1
                os.close(fd)
                return
            self._refs -= 1
            if self._refs:
                return
            fd = self.fd
            self.fd = -1
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def acquire_core_lease15(home):
    core = _managed_core15(home)
    if core is None:
        return None
    for lease in reversed(_core_stack15()):
        if lease.core == core and lease.pid == os.getpid():
            return lease.retain()

    def fence():
        config = core.parent.parent.parent / "manager.json"
        if config.exists():
            file_info(config)
            if read(config).get("moved_to"):
                raise ManagedCoreBoundaryError("managed_core_source_moved")
        for name, code in [
            ("moved15.json", "managed_core_source_moved"),
            ("maintenance15.json", "managed_core_maintenance"),
        ]:
            if (core.parent / name).exists() or (core.parent / name).is_symlink():
                raise ManagedCoreBoundaryError(code)
        restore = core.parent / "restore15.json"
        if restore.exists() and read(restore).get("state") == "copying":
            raise ManagedCoreBoundaryError("managed_core_restore_incomplete")

    fence()
    core.mkdir(mode=0o700, exist_ok=True)
    private_dir(core, create=False)
    fd = os.open(core, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ManagedCoreBoundaryError("managed_core_writer_busy") from None
        # Close the marker/acquisition race before granting any effect.
        fence()
        return CoreOperationLease15(core, fd)
    except BaseException:
        os.close(fd)
        raise


@contextlib.contextmanager
def core_lease_context15(lease):
    if lease is None:
        yield
        return
    if lease.pid != os.getpid():
        raise ManagedCoreBoundaryError("managed_core_lease_closed")
    with lease._mutex:
        if lease.fd < 0 or lease.pid != os.getpid():
            raise ManagedCoreBoundaryError("managed_core_lease_closed")
    stack = _core_stack15()
    stack.append(lease)
    try:
        yield
    finally:
        if not stack or stack[-1] is not lease:
            raise RuntimeError("managed_core_context_order")
        stack.pop()


@contextlib.contextmanager
def core_operation15(home):
    lease = acquire_core_lease15(home)
    try:
        with core_lease_context15(lease):
            yield
    finally:
        if lease is not None:
            lease.release()


def core_guarded15(home):
    """Wrap a complete producer, rather than only its SQLite transaction."""

    def decorate(function):
        @functools.wraps(function)
        def guarded(self, *args, **kwargs):
            with core_operation15(home(self)):
                return function(self, *args, **kwargs)

        return guarded

    return decorate


def guard_core_public15(cls, home, *, skip=()):
    for name, function in list(vars(cls).items()):
        if (
            not name.startswith("_")
            and name not in skip
            and callable(function)
            and not isinstance(function, (staticmethod, classmethod))
        ):
            setattr(cls, name, core_guarded15(home)(function))
    return cls


class CoreStoreLock15:
    """Operation ownership precedes the existing reentrant SQLite mutex."""

    def __init__(self, home, mutex):
        self.home = home
        self.mutex = mutex
        self.local = threading.local()

    def __enter__(self):
        context = core_operation15(self.home() if callable(self.home) else self.home)
        context.__enter__()
        try:
            self.mutex.acquire()
        except BaseException:
            context.__exit__(*sys.exc_info())
            raise
        if not hasattr(self.local, "stack"):
            self.local.stack = []
        self.local.stack.append(context)
        return self

    def __exit__(self, *exc):
        self.mutex.release()
        self.local.stack.pop().__exit__(*exc)


@contextlib.contextmanager
def core_maintenance15(home):
    """Manager-only filesystem/SQL copy path; no SDK mutation bypass.

    Acquire Core EX before Personal EX. Every acquisition is nonblocking, so
    callbacks in the opposite direction fail instead of forming a lock cycle.
    The retained directory inode spans freshness, source fence and publication.
    """
    if fcntl is None:
        raise Refusal("managed_core_platform_unsupported")
    core = Path(home) / "core"
    core.mkdir(mode=0o700, exist_ok=True)
    private_dir(core, create=False)
    fd = os.open(core, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refusal("managed_core_writer_busy") from None
        yield
    finally:
        os.close(fd)


def require_core_ended15(home):
    """A lost process lock is not positive END for an accepted Core worker.

    Durable started/building state refuses maintenance; no row is failed,
    retried or reconciled here. Restored archived rows stay historical.
    A copying destination is already fenced and can only resume exact copy.
    """
    home = Path(home)
    restore = read(home / "restore15.json") if (home / "restore15.json").exists() else {}
    if restore.get("state") == "copying":
        return
    path = home / "core/daemon.sqlite3"
    if not path.exists():
        return
    file_info(path)
    wal = path.with_name(path.name + "-wal")
    # A valid stopped WAL is part of the source snapshot, not a reason to
    # discard committed data. The manager already owns the writer boundary.
    mode = "?mode=ro" if wal.exists() and wal.stat().st_size else "?mode=ro&immutable=1"
    connection = sqlite3.connect(path.as_uri() + mode, uri=True)
    try:
        connection.row_factory = sqlite3.Row
        tables = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "runs" in tables:
            for row in connection.execute("SELECT * FROM runs"):
                row = dict(row)
                if row["id"] in restore.get("core_run_ids", []):
                    continue
                if row["status"] in {"succeeded", "failed", "cancelled", "stale"}:
                    continue
                untouched = (
                    row["status"] == "queued"
                    and not any(row.get(k) for k in ("started_at", "container_id", "pid", "worker_pid"))
                    and row.get("command_json") in (None, "", "[]", "null")
                )
                if not untouched:
                    raise Refusal("core_runtime_end_unknown")
        if "environment_builds" in tables:
            for row in connection.execute("SELECT spec_hash FROM environment_builds WHERE status='creating'"):
                if row[0] not in restore.get("core_build_ids", []):
                    raise Refusal("core_environment_end_unknown")
    finally:
        connection.close()


def raw(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n").encode()


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while b := f.read(1 << 20):
            h.update(b)
    return h.hexdigest()


def private_dir(path, *, create=True):
    path = Path(path).absolute()
    if ".." in path.parts:
        raise Refusal("path_denied")
    for p in reversed([path, *path.parents][:-1]):
        if create:
            p.mkdir(mode=0o700, exist_ok=True)
        st = p.lstat()
        if not stat.S_ISDIR(st.st_mode) or p.is_symlink():
            raise Refusal("path_denied")
    st = path.stat()
    if st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise Refusal("private_directory_required")
    return path


def file_info(path):
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_nlink != 1 or st.st_size > MAX_FILE:
        raise Refusal("unsafe_file")
    return st


def metadata_bytes(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(stream.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_nlink != 1:
            raise Refusal("unsafe_file")
        if st.st_size > 8 << 20:
            raise Refusal("metadata_limit")
        body = stream.read((8 << 20) + 1)
        if len(body) > 8 << 20:
            raise Refusal("metadata_limit")
        return body


def read(path):
    return json.loads(metadata_bytes(path))


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def sync_tree(path):
    # Flush bytes before publishing durable metadata which names them.
    for p in path.rglob("*"):
        if p.is_file() and not p.is_symlink():
            fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    for p in sorted(
        (p for p in path.rglob("*") if p.is_dir() and not p.is_symlink()), key=lambda p: len(p.parts), reverse=True
    ):
        sync_dir(p)
    sync_dir(path)


def write(path, value):
    tmp = path.with_name("." + path.name + "." + uuid.uuid4().hex)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw(value))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        sync_dir(path.parent)
    finally:
        tmp.unlink(missing_ok=True)


def publish_file(source, target):
    file_info(source)
    if source.stat().st_size > 8 << 20:
        raise Refusal("bootstrap_size_limit")
    tmp = target.with_name(".bootstrap15-" + uuid.uuid4().hex)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(source.read_bytes())
            stream.flush()
            os.fsync(stream.fileno())
        if sha(source) != sha(tmp):
            raise Refusal("bootstrap_copy_changed")
        os.replace(tmp, target)
        sync_dir(target.parent)
    finally:
        tmp.unlink(missing_ok=True)


@contextlib.contextmanager
def locked(path):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_nlink != 1 or st.st_mode & 0o077:
            raise Refusal("unsafe_lock")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refusal("owner_busy") from None
        yield fd
    finally:
        os.close(fd)


def space(path, needed):
    if needed < 0 or needed > MAX_TOTAL or shutil.disk_usage(path).free < needed + RESERVE:
        raise Refusal("disk_reserve_insufficient")


def available_memory():
    if sys.platform.startswith("linux"):
        try:
            with open("/proc/meminfo", "rb") as stream:
                raw = stream.read(65537)
            if len(raw) > 65536:
                return None
            return _meminfo_available(raw.decode("ascii"))
        except (OSError, UnicodeError):
            return None
    return _vm_stat_memory()


def _meminfo_available(raw):
    values = re.findall(r"^MemAvailable:\s+([0-9]+)\s+kB\s*$", raw, re.MULTILINE)
    return int(values[0]) * 1024 if len(values) == 1 else None


def _vm_stat_memory():
    try:
        p = subprocess.run(["/usr/bin/vm_stat"], capture_output=True, timeout=2, env={**os.environ, "LC_ALL": "C"})
        text = p.stdout.decode()
        values = [
            re.search(pattern, text)
            for pattern in [r"page size of (\d+) bytes", r"Pages free:\s+(\d+)", r"Pages speculative:\s+(\d+)"]
        ]
        if p.returncode or not all(values):
            return None
        return int(values[0][1]) * (int(values[1][1]) + int(values[2][1]))
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        return None


def archive_offline_restore(conn, marker):
    """Stdlib-only restore fence shared with the packaged bootstrap.

    Immutable permits are retained as history, never transferred as consent.
    Older supported databases may predate the offline tables.
    """
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='fleet114_grants'").fetchone():
        marker["offline_grant_ids"] = [r[0] for r in conn.execute("SELECT DISTINCT id FROM fleet114_grants")]
        conn.execute("UPDATE fleet114_control SET enabled=0")
    return marker


def checked_relative(name):
    p = PurePosixPath(name)
    if not name or p.is_absolute() or ".." in p.parts or "\\" in name or str(p) != name:
        raise Refusal("archive_path_denied")
    return p


def schema(home, name="personal.sqlite3"):
    if name not in MANAGED_DATABASES:
        raise Refusal("database_path_denied")
    p = home / name
    if not p.exists():
        return None
    # Inspect a bounded private copy: even SQLite mode=ro can create WAL/SHM
    # sidecars next to a future database. Never touch them during refusal.
    import tempfile

    members = [q for q in (p, p.with_name(p.name + "-wal")) if q.exists()]
    total = sum(file_info(q).st_size for q in members)
    if total > 1 << 30:
        raise Refusal("schema_inspection_size_limit")
    space(home, total)
    before = {q: (q.stat().st_size, q.stat().st_mtime_ns, sha(q)) for q in members}
    with tempfile.TemporaryDirectory(prefix=".schema15-", dir=home.parent) as tmp:
        for q in members:
            shutil.copyfile(q, Path(tmp) / q.name)
        if before != {q: (q.stat().st_size, q.stat().st_mtime_ns, sha(q)) for q in members}:
            raise Refusal("schema_inspection_changed_retry_after_quiesce")
        with sqlite3.connect((Path(tmp) / p.name).as_uri() + "?mode=ro", uri=True, timeout=1) as c:
            return c.execute("PRAGMA user_version").fetchone()[0]


def database_digest(path):
    # Semantic DB identity ignores SQLite backup header counters, preserving
    # every table/row (including ledgers/holds/unknown receipts) verbatim.
    import base64

    h = hashlib.sha256()
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1) as c:
        for name, sql in c.execute(
            "SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ):
            quoted = '"' + name.replace('"', '""') + '"'
            columns = [r[1] for r in c.execute("PRAGMA table_info(" + quoted + ")")]
            order = ",".join('"' + x.replace('"', '""') + '"' for x in columns)
            h.update(raw([name, sql]))
            for row in c.execute("SELECT * FROM " + quoted + " ORDER BY " + order):
                values = [
                    {"sqlite_blob_base64": base64.b64encode(v).decode()} if isinstance(v, bytes) else v for v in row
                ]
                chunk = raw(values)
                if len(chunk) > 8 << 20:
                    raise Refusal("database_row_limit")
                h.update(chunk)
    return h.hexdigest()


def compatible(home, manifest):
    version = schema(home)
    if version is not None and not manifest["schema"]["min"] <= version <= manifest["schema"]["max"]:
        raise Refusal("data_schema_incompatible")
    core = schema(home, "core/daemon.sqlite3")
    bounds = manifest.get("core_schema", dict(min=0, max=6))
    if core is not None and not bounds["min"] <= core <= bounds["max"]:
        raise Refusal("core_data_schema_incompatible")


def retained_references(home, files):
    """Verify copied retained bytes against durable metadata, without opening SDK."""
    p = home / "personal.sqlite3"
    verified = []
    core_refs = {}
    if not p.exists():
        return verified
    with sqlite3.connect(p.as_uri() + "?mode=ro", uri=True) as c:
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "contexts" in tables:
            for (body,) in c.execute("SELECT body FROM contexts"):
                for entity in json.loads(body).get("object_version_ids", []):
                    core_refs.setdefault(entity, None)

        def collect(value):
            if isinstance(value, dict):
                if {"version_id", "content_hash"} <= value.keys():
                    old = core_refs.get(value["version_id"])
                    if old is not None and old != value["content_hash"]:
                        raise Refusal("backup_core_reference_conflict")
                    core_refs[value["version_id"]] = value["content_hash"]
                for child in value.values():
                    collect(child)
            elif isinstance(value, list):
                for child in value:
                    collect(child)

        if "solution12_manifests" in tables:
            for (body,) in c.execute("SELECT body FROM solution12_manifests"):
                collect(json.loads(body))

        def exact(name, hashed, size, kind):
            checked_relative(name)
            value = files.get(name)
            if not value or value["sha256"] != hashed or value["bytes"] != size:
                raise Refusal("backup_retained_reference_missing_or_corrupt")
            verified.append(dict(kind=kind, path=name, sha256=hashed, bytes=size))

        if "artifacts" in tables:
            for aid, hashed, size in c.execute("SELECT id,expected_hash,bytes FROM artifacts WHERE state='ready'"):
                exact("blobs/" + aid, hashed, size, "Personal_artifact")
        if "model_installations" in tables:
            for (body,) in c.execute("SELECT technical FROM model_installations WHERE state='verified'"):
                for f in json.loads(body)["files"]:
                    exact("model-files/bytes/" + f["sha256"], f["sha256"], f["bytes"], "model_pin")
        if "context09_components" in tables:
            for component_digest, body in c.execute("SELECT digest,body FROM context09_components"):
                d = json.loads(body)
                path = Path(d["executable"])
                if not path.is_relative_to(home / "context09/components"):
                    continue
                if c.execute(
                    "SELECT 1 FROM context09_commands WHERE kind='context15_delete' AND json_extract(result,'$.target')=?",
                    (component_digest,),
                ).fetchone():
                    continue
                name = str(path.relative_to(home))
                value = files.get(name)
                if not value or value["sha256"] != d["executable_sha256"]:
                    raise Refusal("backup_retained_reference_missing_or_corrupt")
                verified.append(dict(kind="context_component", path=name, **value))
    core = home / "core/daemon.sqlite3"
    versions = {}
    if core.exists():
        with sqlite3.connect(core.as_uri() + "?mode=ro", uri=True) as c:
            tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if c.execute("PRAGMA foreign_key_check").fetchone():
                raise Refusal("backup_core_reference_dangling")
            if "object_versions" in tables:
                for entity, content, yaml, expected in c.execute(
                    "SELECT id,content_hash,yaml_text,yaml_sha256 FROM object_versions"
                ):
                    if hashlib.sha256(yaml.encode("utf8")).hexdigest() != expected:
                        raise Refusal("backup_core_source_corrupt")
                    versions[entity] = content
                if (
                    "objects" in tables
                    and c.execute(
                        "SELECT 1 FROM objects o LEFT JOIN object_versions v ON v.id=o.current_version_id WHERE o.current_version_id IS NOT NULL AND v.id IS NULL LIMIT 1"
                    ).fetchone()
                ):
                    raise Refusal("backup_core_reference_dangling")
    for entity, expected in core_refs.items():
        if entity not in versions or expected is not None and versions[entity] != expected:
            raise Refusal("backup_core_reference_missing_or_changed")
        verified.append(dict(kind="Core_version", version_id=entity, content_hash=versions[entity]))
    return verified


def composition(*, cpu_millicores, memory_bytes, processes, parent_cpu=2000, mcp=True, helper=False):
    items = [
        dict(kind="launcher_control", cpu_millicores=250, memory_bytes=192 << 20, processes=1),
        dict(kind="native_launcher_and_serial_bootstrap", cpu_millicores=300, memory_bytes=384 << 20, processes=4),
        dict(kind="parent_workload", cpu_millicores=parent_cpu, memory_bytes=2 << 30, processes=12),
        dict(kind="transient_control_io", cpu_millicores=100, memory_bytes=64 << 20, processes=1),
    ]
    if mcp:
        items.append(dict(kind="mcp_stdio_wrapper_and_child", cpu_millicores=250, memory_bytes=256 << 20, processes=2))
    if helper:
        items.append(dict(kind="xerj_lexical", cpu_millicores=1000, memory_bytes=512 << 20, processes=1))
    required = {k: sum(x[k] for x in items) for k in ("cpu_millicores", "memory_bytes", "processes")}
    available = dict(cpu_millicores=cpu_millicores, memory_bytes=memory_bytes, processes=processes)
    return dict(
        state="admissible" if all(required[k] <= available[k] for k in required) else "refused",
        reason=None
        if all(required[k] <= available[k] for k in required)
        else "combined_resource_envelope_insufficient",
        required=required,
        available=available,
        items=items,
        strict_host_total=False,
        installer=dict(
            reserved_memory_bytes=512 << 20,
            reserved_processes=4,
            cpu_millicores=1000,
            disk_reserve_bytes=RESERVE,
            execution_overlap=False,
            strict_host_total=False,
        ),
        authorizes_execution=False,
    )


def managed_plan(host):
    home = getattr(host, "home", None)
    if home is None or not (home / "deployment15.json").exists():
        return None
    limits = host.policy()["limits"]
    return composition(
        cpu_millicores=limits["cpu_millicores"], memory_bytes=limits["memory_cap_bytes"], processes=limits["processes"]
    )


def require_composition(host):
    plan = managed_plan(host)
    if plan and plan["state"] != "admissible":
        from spl.personal.errors import PersonalError, ErrorCode

        error = PersonalError(ErrorCode.RESOURCE_WAIT)
        error.resource_refusal = plan
        raise error


def verify_bundle(bundle, expected):
    bundle = Path(bundle).absolute()
    private_dir(bundle, create=False)
    p = bundle / "manifest.json"
    if sha(p) != expected:
        raise Refusal("bundle_digest_mismatch")
    m = read(p)
    if (
        m.get("format") != 15
        or m.get("platform") != [sys.platform, platform.machine()]
        or sys.version_info[:2] != (3, 13)
    ):
        raise Refusal("platform_runtime_incompatible")
    if m.get("python") != dict(
        executable=str(Path(sys._base_executable).resolve()),
        sha256=sha(Path(sys._base_executable).resolve()),
        version=platform.python_version(),
    ):
        raise Refusal("pinned_python_required")
    total = 0
    actual = {str(p.relative_to(bundle)) for p in bundle.rglob("*") if p.is_file() and p != bundle / "manifest.json"}
    if actual != set(m["files"]):
        raise Refusal("bundle_component_missing_or_extra")
    for name, v in m["files"].items():
        checked_relative(name)
        p = bundle / name
        file_info(p)
        if p.stat().st_size != v["bytes"] or sha(p) != v["sha256"]:
            raise Refusal("bundle_component_corrupt")
        total += v["bytes"]
    if total > MAX_TOTAL:
        raise Refusal("bundle_size_limit")
    return m


def extract_wheel(wheel, site):
    with zipfile.ZipFile(wheel) as z:
        total = 0
        seen = set()
        for info in z.infolist():
            if info.is_dir():
                continue
            p = checked_relative(info.filename)
            if (
                info.filename in seen
                or any(x.endswith(".data") for x in p.parts)
                or stat.S_ISLNK(info.external_attr >> 16)
            ):
                raise Refusal("unsupported_wheel_layout")
            seen.add(info.filename)
            total += info.file_size
            if total > MAX_TOTAL or info.file_size > MAX_FILE:
                raise Refusal("archive_size_limit")
            target = site / str(p)
            target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            with target.open("xb") as out, z.open(info) as src:
                shutil.copyfileobj(src, out, 1 << 20)
            os.chmod(target, 0o600 if not info.external_attr >> 16 & 0o111 else 0o700)


class Manager:
    def __init__(self, destination, *, fault=None):
        self.root = private_dir(destination)
        self.fault = fault or (lambda _: None)
        self.config_path = self.root / "manager.json"
        self.home = self.root / "data/home"
        self.host = self.root / "data/host-authority"

    @contextlib.contextmanager
    def operation(self, kind):
        with locked(self.root / "manager.lock"):
            if not self.config_path.exists() and any(p.name not in {"manager.lock"} for p in self.root.iterdir()):
                raise Refusal("foreign_destination")
            op = private_dir(self.root / "operations" / uuid.uuid4().hex)
            journal = dict(kind=kind, state="started", operation_id=op.name, phases=[])

            def phase(state, **details):
                journal.update(state=state, **details)
                journal["phases"].append(state)
                write(op / "journal.json", journal)
                self.fault(state)

            phase("started")
            try:
                yield phase
            except BaseException as e:
                # Keep last durable phase. No invented END, rollback or success.
                write(
                    op / "failure.json",
                    dict(
                        type=type(e).__name__,
                        code=str(e) if isinstance(e, Refusal) else "operation_interrupted",
                        last_state=journal["state"],
                    ),
                )
                raise

    def config(self, *, allow_moved=False):
        value = read(self.config_path)
        if value.get("format") != 15 or value.get("destination") != str(self.root) or value.get("uid") != os.getuid():
            raise Refusal("installation_identity_mismatch")
        if value.get("moved_to") and not allow_moved:
            raise Refusal("installation_moved_source_retained")
        return value

    def current(self, *, allow_moved=False):
        self.config(allow_moved=allow_moved)
        p = read(self.root / "CURRENT.json")
        name = p["release"]
        if len(name) != 64 or any(x not in "0123456789abcdef" for x in name):
            raise Refusal("invalid_release_pointer")
        return name, self.root / "releases" / name

    def release_manifest(self, release):
        return read(release / "bundle/manifest.json")

    def native_helper(self, *, allow_moved=False):
        # Early native registration must precede even manager.lock refusal.
        # Verify this one stdlib component against the external CURRENT pin;
        # full release verification still precedes all service startup.
        pin, release = self.current(allow_moved=allow_moved)
        return self.bundle_native_helper(release / "bundle", pin)

    def bundle_native_helper(self, bundle, pin):
        from types import SimpleNamespace

        manifest = bundle / "manifest.json"
        body = metadata_bytes(manifest)
        if hashlib.sha256(body).hexdigest() != pin:
            raise Refusal("bundle_digest_mismatch")
        path = bundle / "native-carrier15.py"
        helper = metadata_bytes(path)
        expected = json.loads(body)["files"].get("native-carrier15.py")
        if not expected or hashlib.sha256(helper).hexdigest() != expected["sha256"]:
            raise Refusal("native_component_corrupt")
        namespace = dict(
            __name__="splime_native_carrier15",
            __file__=str(path),
            read=read,
            write=write,
            file_info=file_info,
            sha=sha,
            private_dir=private_dir,
        )
        # Execute precisely the checked bytes. No loader/pyc fallback or second
        # path read is allowed before the full installed inventory gate.
        exec(compile(helper, str(path), "exec"), namespace)
        return SimpleNamespace(**namespace)

    def verify_release(self, release):
        # Release directory name is the exact external manifest pin, not a hash
        # recomputed from an attacker-rewritten manifest.
        expected = release.name
        if expected.startswith(".stage-"):
            expected = read(release / "stage-pin.json")["manifest_sha256"]
        m = verify_bundle(release / "bundle", expected)
        self.verify_python(release, m)
        site = release / "env/lib/python3.13/site-packages"
        expected_files = {}
        for name in m["wheels"]:
            with zipfile.ZipFile(release / "bundle" / name) as z:
                for item in z.infolist():
                    if item.is_dir():
                        continue
                    checked_relative(item.filename)
                    if item.file_size > 64 << 20:
                        raise Refusal("wheel_member_size_limit")
                    h = hashlib.sha256()
                    with z.open(item) as stream:
                        while chunk := stream.read(1 << 20):
                            h.update(chunk)
                    hashed = h.hexdigest()
                    if item.filename in expected_files:
                        raise Refusal("wheel_member_collision")
                    expected_files[item.filename] = hashed
        if read(release / "installed-files.json") != expected_files:
            raise Refusal("installed_inventory_changed")
        actual = {str(p.relative_to(site)) for p in site.rglob("*") if p.is_file()}
        if actual != set(expected_files):
            raise Refusal("installed_component_missing_or_extra")
        for name, v in expected_files.items():
            p = site / name
            file_info(p)
            if sha(p) != v:
                raise Refusal("installed_component_corrupt")
        return m

    def verify_python(self, release, manifest=None):
        m = manifest or self.release_manifest(release)
        interpreter = release / "env/bin/python"
        try:
            target = interpreter.resolve(strict=True)
            if str(target) != m["python"]["executable"] or sha(target) != m["python"]["sha256"]:
                raise Refusal("installed_python_invalid")
        except OSError:
            raise Refusal("installed_python_invalid") from None

    def valid_pointer(self, name):
        try:
            value = read(self.root / name)
            pin = value["release"]
            if not re.fullmatch("[0-9a-f]{64}", pin):
                return None
            release = self.root / "releases" / pin
            self.verify_release(release)
            self.probe(release)
            return value
        except (OSError, Refusal, ValueError, KeyError):
            return None

    def probe_port(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                listener.bind(("127.0.0.1", self.config()["port"]))
            except OSError:
                raise Refusal("local_port_unavailable") from None

    def rpc(self, command, *, native_parent=None):
        ids = read(self.home / "installation.json")
        # Avoid process-wide chdir in an embedding caller; subprocess is owned,
        # fixed code and explicit cwd, bounded IO, no credential in argv/log.
        body = dict(command=command, installation_id=ids["installation_id"])
        if native_parent is not None:
            body["native_parent"] = native_parent
        script = (
            "import socket,json; s=socket.socket(socket.AF_UNIX);s.settimeout(5);s.connect('control.sock');s.sendall(json.dumps(%r).encode()+b'\\n');b=b''\nwhile b'\\n' not in b:\n chunk=s.recv(4096-len(b))\n if not chunk:raise RuntimeError()\n b+=chunk\n if len(b)>=4096:raise RuntimeError()\nprint(b.decode())"
            % body
        )
        info = (self.home / "control.sock").lstat()
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise Refusal("unsafe_control_socket")
        p = subprocess.run(
            [sys.executable, "-I", "-B", "-c", script],
            cwd=self.home,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=8,
        )
        if p.returncode:
            raise Refusal("control_unavailable")
        value = json.loads(p.stdout)
        if value.get("installation_id") != ids["installation_id"] or value.get("status") != "ok":
            raise Refusal("control_identity_mismatch")
        return value

    @contextlib.contextmanager
    def quiesce(self, phase, *, native_helper=None):
        private_dir(self.home)
        marker = self.home / "maintenance15.json"
        write(marker, dict(reason="installation_maintenance", pending=True))
        # A busy control lock is never reclaimed or killed by PID.
        try:
            with locked(self.home / "control.lock"):
                pass
        except Refusal as e:
            if str(e) != "owner_busy":
                raise
            self.rpc("stop")
        if (self.root / "SPLime Personal.app").exists() or (self.home / "launcher15-owner.json").exists():
            helper = native_helper or self.native_helper(allow_moved=True)
            if not helper.close(self.home):
                raise Refusal("native_owner_end_unknown")
        deadline = time.monotonic() + 30
        with contextlib.ExitStack() as stack:
            while True:
                try:
                    stack.enter_context(locked(self.home / "control.lock"))
                    break
                except Refusal as e:
                    if str(e) != "owner_busy" or time.monotonic() > deadline:
                        raise Refusal("controller_end_unknown") from None
                    time.sleep(0.05)
            stack.enter_context(locked(self.home / "controller11.lock"))
            stack.enter_context(core_maintenance15(self.home))
            # Same directory flock as Personal transactions: exclude SDK writers.
            fd = os.open(self.home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Refusal("store_writer_busy") from None
            self.require_host_ended()
            require_core_ended15(self.home)
            phase("quiesced")
            yield
        # Caller clears marker only on completed/recovered operation.

    def require_host_ended(self):
        p = self.host / "host.sqlite3"
        if not p.exists():
            return
        file_info(p)
        with sqlite3.connect(p.as_uri() + "?mode=ro", uri=True, timeout=1) as c:
            if c.execute("SELECT active FROM authority WHERE id=1").fetchone()[0]:
                raise Refusal("host_controller_end_unknown")
            if c.execute(
                "SELECT 1 FROM allocations WHERE state NOT IN('released','cancelled','expired','queued') LIMIT 1"
            ).fetchone():
                raise Refusal("host_payload_end_unknown")
            if c.execute("SELECT 1 FROM file_io WHERE state!='ended' LIMIT 1").fetchone():
                raise Refusal("host_io_end_unknown")

    def maintenance_admission(self, phase):
        # Positive quiescence removes runtime overlap. This phase still needs
        # its own application allowance and current conservative host headroom.
        limits = dict(memory_cap_bytes=1 << 30, cpu_millicores=2000, processes=8, os_reserve_bytes=4 << 30)
        path = self.host / "host.sqlite3"
        if path.exists():
            file_info(path)
            with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1) as c:
                limits = json.loads(c.execute("SELECT limits FROM policy WHERE id=1").fetchone()[0])
        required = dict(memory_cap_bytes=512 << 20, cpu_millicores=1000, processes=4)
        if any(required[k] > limits[k] for k in required):
            raise Refusal("maintenance_resource_envelope_insufficient")
        free = available_memory()
        if free is None:
            raise Refusal("maintenance_memory_observation_unknown")
        if free < required["memory_cap_bytes"] + limits["os_reserve_bytes"]:
            raise Refusal("maintenance_memory_headroom_insufficient")
        phase("maintenance_admitted", required=required, available_memory_bytes=free, strict_host_total=False)

    def stage(self, bundle, expected, phase, *, repair=False):
        m = verify_bundle(bundle, expected)
        private_dir(self.root / "releases")
        final = self.root / "releases" / expected
        if final.exists():
            try:
                self.verify_release(final)
                self.probe(final)
            except (OSError, Refusal):
                if not repair:
                    raise
                private_dir(final, create=False)
            else:
                phase("staged", release=expected)
                return final, m
        expanded = 0
        for name in m["wheels"]:
            with zipfile.ZipFile(bundle / name) as z:
                for item in z.infolist():
                    if item.file_size > 64 << 20:
                        raise Refusal("package_member_size_limit")
                    expanded += ((item.file_size + 4095) // 4096) * 4096
        if expanded > 1 << 30:
            raise Refusal("expanded_package_size_limit")
        space(self.root, sum(v["bytes"] for v in m["files"].values()) + expanded + (16 << 20))
        release = self.root / "releases" / (".stage-" + uuid.uuid4().hex)
        release.mkdir(mode=0o700)
        write(release / "stage-pin.json", dict(manifest_sha256=expected))
        try:
            shutil.copytree(bundle, release / "bundle", symlinks=False)
            subprocess.run(
                [sys.executable, "-I", "-B", "-m", "venv", "--without-pip", str(release / "env")],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=60,
            )
            site = release / "env/lib/python3.13/site-packages"
            os.chmod(site, 0o700)
            private_dir(site)
            for dep in m["wheels"]:
                extract_wheel(release / "bundle" / dep, site)
            files = {str(p.relative_to(site)): sha(p) for p in site.rglob("*") if p.is_file()}
            write(release / "installed-files.json", files)
            self.verify_release(release)
            self.probe(release)
            # Publication of a complete verified stage is one atomic rename.
            sync_tree(release)
            phase("stage_verified", release=expected)
            if final.exists():
                # Complete replacement exists before retaining damaged bytes.
                # Only explicit install after positive END permits this path.
                if not repair:
                    raise Refusal("release_already_exists")
                private_dir(final, create=False)
                quarantine = final.with_name(".corrupt-" + expected + "-" + uuid.uuid4().hex)
                phase("repair_quarantine_pending", release=expected, quarantine=str(quarantine))
                os.replace(final, quarantine)
                sync_dir(final.parent)
                phase("repair_quarantined", release=expected, quarantine=str(quarantine))
            os.replace(release, final)
            sync_dir(final.parent)
            phase("staged", release=expected)
        except BaseException:
            if release.exists():
                write(release / "INCOMPLETE.json", dict(state="not_activated"))
            raise
        return final, m

    def installed_command(self, release, script, *, input=b"", args=(), failure="installed_readiness_failed"):
        # All executable SDK imports belong to this verified release, including
        # when this file is invoked as __main__ by a clean base Python -I.
        self.verify_release(release)
        guard = "import sys;from pathlib import Path;assert Path(sys.prefix)==Path.cwd()/'env';import spl;assert Path(spl.__file__).is_relative_to(Path.cwd()/'env');"
        try:
            p = subprocess.run(
                [str(release / "env/bin/python"), "-I", "-B", "-c", guard + script, *map(str, args)],
                input=input,
                cwd=release,
                env={"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"},
                capture_output=True,
                timeout=20,
            )
        except (OSError, subprocess.SubprocessError):
            raise Refusal(failure) from None
        if p.returncode:
            raise Refusal(failure)
        return p.stdout

    def probe(self, release):
        lock = read(release / "bundle/dependency-lock.json")
        versions = {d["name"]: d["version"] for d in lock}
        expected_schema = self.release_manifest(release)["schema"]["max"]
        self.installed_command(
            release,
            "import spl.personal.local_service,spl.personal.mcp_wrapper14,importlib.metadata as m,json;from spl.personal.migrations import SCHEMA_VERSION;import toon_format;v=json.load(sys.stdin);assert SCHEMA_VERSION==v['schema'];assert all(m.version(k)==s for k,s in v['versions'].items());print(m.version('splime'))",
            input=raw(dict(versions=versions, schema=expected_schema)),
        )

    def fleet_restore_contract(self, release):
        body = self.installed_command(
            release,
            "import json;from spl.fleet import CONNECTION;print(json.dumps(CONNECTION))",
            failure="installed_restore_contract_failed",
        )
        try:
            if len(body) > 1024:
                raise ValueError()
            connection = json.loads(body)
            if not isinstance(connection, str) or not connection:
                raise ValueError()
        except (ValueError, UnicodeError):
            raise Refusal("installed_restore_contract_failed") from None
        return connection

    def install(self, bundle, expected, *, port=18915):
        if not 1024 <= port <= 65535:
            raise Refusal("invalid_port")
        with self.operation("install_or_update") as phase:
            bundle = Path(bundle).absolute()
            incoming = verify_bundle(bundle, expected)
            # Incompatible data is a read-only refusal, including repeat install
            # and repair. Recheck under the writer barrier before code changes.
            if self.config_path.exists():
                self.config()
            if self.home.exists() or self.home.is_symlink():
                private_dir(self.home, create=False)
                compatible(self.home, incoming)
            helper = self.bundle_native_helper(bundle, expected)
            existing = self.config_path.exists()
            if existing:
                self.config()
            else:
                write(
                    self.config_path,
                    dict(
                        format=15, uid=os.getuid(), destination=str(self.root), instance_id=uuid.uuid4().hex, port=port
                    ),
                )
                private_dir(self.home)
                private_dir(self.host)
                write(
                    self.home / "deployment15.json",
                    dict(format=15, mode="parent_plus_mcp_and_control", strict_host_total=False),
                )
            # Installation work has its own bounded resource phase. Do not
            # expand/copy a new environment concurrently with old workloads.
            old = self.valid_pointer("CURRENT.json")
            lkg = self.valid_pointer("LKG.json")
            if (
                old
                and old["release"] == expected
                and self.entrypoints_valid(self.current()[1])
                and not (self.home / "maintenance15.json").exists()
            ):
                self.probe(self.current()[1])
                phase("completed", result="already_installed")
                return dict(state="already_installed", release=expected)
            with self.quiesce(phase, native_helper=helper):
                self.maintenance_admission(phase)
                self.probe_port()
                compatible(self.home, incoming)
                release, m = self.stage(bundle, expected, phase, repair=True)
                compatible(self.home, m)
                if schema(self.home) is not None and (self.root / "CURRENT.json").exists():
                    self._backup(self.root / "backups" / uuid.uuid4().hex, phase)
                # LKG means verified code, never merely the previous pointer.
                # Same-pin repair preserves the distinct rollback generation.
                rollback = old if old and old["release"] != expected else lkg
                if rollback:
                    write(self.root / "LKG.json", rollback)
                else:
                    (self.root / "LKG.json").unlink(missing_ok=True)
                    sync_dir(self.root)
                    phase("no_valid_lkg")
                phase("activation_pending")
                write(self.root / "CURRENT.json", dict(release=expected))
                phase("activated")
                self.verify_release(release)
                self.probe(release)
                self.shortcut(release, repair=True, phase=phase)
                phase("completed", result="installed")
            (self.home / "maintenance15.json").unlink(missing_ok=True)
            return dict(state="installed", release=expected)

    def start(self, *, browser=False, native_parent=None):
        if browser:
            raise Refusal("open_installed_shortcut_for_native_window")
        with self.operation("start") as phase:
            config = self.config()
            name, release = self.current()
            m = self.verify_release(release)
            compatible(self.home, m)
            if (self.home / "maintenance15.json").exists():
                raise Refusal("maintenance_pending_use_recover")
            try:
                with locked(self.home / "control.lock"):
                    running = False
            except Refusal as e:
                if str(e) != "owner_busy":
                    raise
                running = True
            if not running:
                # Constructor also binds the port before opening any service.
                env = {
                    "PATH": "/usr/bin:/bin",
                    "LANG": os.environ.get("LANG", "en_US.UTF-8"),
                    "SPL_PERSONAL_HOST_ROOT": str(self.host),
                    "PYTHONDONTWRITEBYTECODE": "1",
                }
                args = [
                    str(release / "env/bin/python"),
                    "-I",
                    "-B",
                    "-m",
                    "spl.personal.launcher",
                    "serve",
                    "--home",
                    str(self.home),
                    "--port",
                    str(config["port"]),
                ]
                if native_parent is not None:
                    args += ["--native-parent", str(native_parent)]
                p = subprocess.Popen(
                    args,
                    cwd=release,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    if p.poll() is not None:
                        raise Refusal("control_start_failed")
                    try:
                        value = self.rpc("open")
                        break
                    except (OSError, Refusal):
                        time.sleep(0.05)
                else:
                    raise Refusal("control_start_unknown")
            else:
                value = self.rpc("open", native_parent=native_parent)
            phase("completed", result="own_control_available", release=name)
            # Deliberately omit code from machine output/journal.
            return {k: v for k, v in value.items() if k not in {"code", "ticket"}}

    def native_failure(self, error):
        directory = private_dir(self.root / "native-errors15")
        write(
            directory / (uuid.uuid4().hex + ".json"),
            dict(
                kind="native_open_failed",
                code=str(error) if isinstance(error, Refusal) else "owned_start_failed",
                state="not_opened_no_end_inferred",
            ),
        )

    def stop(self):
        with self.operation("full_exit") as phase:
            self.config()
            with self.quiesce(phase):
                phase("completed", result="own_controller_ended")
            (self.home / "maintenance15.json").unlink(missing_ok=True)
        return dict(state="ended")

    def carrier_files(self, app):
        private_dir(app, create=False)
        files = {}
        for p in app.rglob("*"):
            if p.is_dir():
                private_dir(p, create=False)
            else:
                info = file_info(p)
                if info.st_mode & 0o077:
                    raise Refusal("unsafe_shortcut")
                files[str(p.relative_to(app))] = sha(p)
        return files

    def carrier_valid(self):
        try:
            app = self.root / "SPLime Personal.app"
            info = read(app / "Contents/Info.json")
            if info != dict(instance=self.config()["instance_id"], carrier_format=15, carrier_protocol=3):
                return False
            return read(self.root / "shortcut15-inventory.json") == dict(
                instance=self.config()["instance_id"], files=self.carrier_files(app)
            )
        except (OSError, Refusal, ValueError, KeyError):
            return False

    def entrypoints_valid(self, release):
        try:
            file_info(self.root / "bootstrap15.py")
            return sha(self.root / "bootstrap15.py") == sha(release / "bundle/bootstrap.py") and self.carrier_valid()
        except (OSError, Refusal):
            return False

    def shortcut(self, release, *, repair=False, phase=None):
        # A real macOS applet owns its accessible native window. A shell .app
        # which execs Python cannot reliably receive LaunchServices/AX events.
        import shlex
        import plistlib

        final = self.root / "SPLime Personal.app"
        instance = self.config()["instance_id"]
        try:
            previous = read(final / "Contents/Info.json") if final.exists() else None
        except (OSError, Refusal, ValueError):
            if not repair:
                raise Refusal("shortcut_requires_explicit_repair") from None
            previous = None
        if previous and previous.get("instance") != instance:
            raise Refusal("foreign_shortcut")
        # Stable native carrier survives every update. Only its stdlib manager
        # is atomically replaced; CURRENT still selects the verified code.
        publish_file(release / "bundle/bootstrap.py", self.root / "bootstrap15.py")
        self.fault("shortcut_bootstrap_published")
        if self.carrier_valid():
            return
        stage = self.root / (".shortcut15-" + uuid.uuid4().hex + ".app")
        command = shlex.join(
            [
                "/usr/bin/arch",
                "-arm64",
                str(Path(sys._base_executable).resolve()),
                "-I",
                "-B",
                str(self.root / "bootstrap15.py"),
                "native-open",
                "--destination",
                str(self.root),
            ]
        )
        script = (
            "on run\nactivate\ntry\nset reply15 to do shell script "
            + json.dumps(command, ensure_ascii=False)
            + '\nset browser15 to paragraph 1 of reply15\nif browser15 is "!ERROR15" then\ndisplay alert "splime Personal is not open" message "The installation or launcher needs repair. Your data is saved. Check the installation log." as critical giving up after 60\nreturn\nend if\nopen location browser15\non error\nreturn\nend try\nend run\non reopen\nrun\nend reopen\n'
        )
        compiled = subprocess.run(
            ["/usr/bin/osacompile", "-o", str(stage), "-"],
            input=script.encode(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
        )
        if compiled.returncode:
            raise Refusal("native_shortcut_compile_failed")
        plist = stage / "Contents/Info.plist"
        value = plistlib.loads(plist.read_bytes())
        value.update(
            CFBundleIdentifier="local.splime.personal." + instance,
            CFBundleName="SPLime Personal",
            LSArchitecturePriority=["arm64"],
        )
        plist.write_bytes(plistlib.dumps(value))
        write(stage / "Contents/Info.json", dict(instance=instance, carrier_format=15, carrier_protocol=3))
        for p in stage.rglob("*"):
            os.chmod(p, 0o700 if p.is_dir() or p == stage / "Contents/MacOS/applet" else 0o600)
        os.chmod(stage, 0o700)
        sync_tree(stage)
        if final.exists():
            if not repair:
                raise Refusal("legacy_carrier_requires_explicit_repair")
            private_dir(final, create=False)
            quarantine = self.root / (".corrupt-shortcut15-" + uuid.uuid4().hex + ".app")
            if phase:
                phase("shortcut_quarantine_pending", quarantine=str(quarantine))
            os.replace(final, quarantine)
            sync_dir(self.root)
            if phase:
                phase("shortcut_quarantined", quarantine=str(quarantine))
        os.replace(stage, final)
        sync_dir(self.root)
        write(self.root / "shortcut15-inventory.json", dict(instance=instance, files=self.carrier_files(final)))

    def recover(self):
        with self.operation("recover") as phase:
            self.config()
            name, release = self.current()
            with self.quiesce(phase):
                self.maintenance_admission(phase)
                marker = self.home / "restore15.json"
                if marker.exists() and read(marker).get("state") == "copying":
                    raise Refusal("restore_incomplete_resume_exact_backup")
                m = self.verify_release(release)
                compatible(self.home, m)
                self.probe(release)
                self.shortcut(release, repair=True, phase=phase)
                phase("completed", result="current_verified_no_effect_replay", release=name)
            (self.home / "maintenance15.json").unlink(missing_ok=True)
        return dict(state="recovered", release=name)

    def rollback(self):
        with self.operation("rollback_code") as phase:
            self.config()
            target = read(self.root / "LKG.json")
            release = self.root / "releases" / target["release"]
            m = self.verify_release(release)
            compatible(self.home, m)
            old = self.valid_pointer("CURRENT.json")
            helper = self.bundle_native_helper(release / "bundle", target["release"])
            with self.quiesce(phase, native_helper=helper):
                self.maintenance_admission(phase)
                self.probe_port()
                compatible(self.home, m)
                phase("activation_pending")
                write(self.root / "CURRENT.json", target)
                phase("activated")
                self.probe(release)
                self.shortcut(release, repair=True, phase=phase)
                write(self.root / "LKG.json", old or target)
                phase("completed", result="compatible_code_only_data_unchanged")
            (self.home / "maintenance15.json").unlink(missing_ok=True)
        return dict(state="rolled_back_code")

    def backup(self, destination):
        with self.operation("backup") as phase:
            self.config()
            with self.quiesce(phase):
                result = self._backup(Path(destination).absolute(), phase)
                phase("completed")
            (self.home / "maintenance15.json").unlink(missing_ok=True)
        return result

    def _backup(self, destination, phase):
        restore = self.home / "restore15.json"
        if restore.exists() and read(restore).get("state") == "copying":
            raise Refusal("restore_incomplete_resume_exact_backup")
        self.maintenance_admission(phase)
        if destination.is_relative_to(self.home) or self.home.is_relative_to(destination):
            raise Refusal("backup_destination_scope_invalid")
        if destination.exists():
            raise Refusal("backup_destination_exists")
        destination = private_dir(destination)

        # Exclude all live ownership, secrets and disposable helper/cache data.
        def excluded(p):
            rel = p.relative_to(self.home)
            return (
                any(
                    x in {"__pycache__", "tmp", "daemon-secrets.json", "secrets.json"}
                    or x.startswith("daemon-secrets.json.")
                    or x.endswith((".sock", ".lock", "-wal", "-shm", ".pyc"))
                    for x in rel.parts
                )
                or rel.parts[:2] in {("context09", "corpora"), ("core", "environment-builds")}
                or rel.name in {"maintenance15.json", "restore15.json", "moved15.json", "launcher15-owner.json"}
            )

        paths = []
        total = 0
        for p in sorted(self.home.rglob("*")):
            if excluded(p):
                continue
            if p.is_symlink():
                raise Refusal("backup_symlink_denied")
            if p.is_dir():
                continue
            st = file_info(p)
            total += st.st_size
            paths.append(p)
        # WAL can hold a database many times larger than its main file. Use
        # SQLite's current page count rather than compressed/main-file sizes.
        for p in paths:
            if str(p.relative_to(self.home)) in MANAGED_DATABASES:
                with sqlite3.connect(p.as_uri() + "?mode=ro", uri=True) as c:
                    expanded = (
                        c.execute("PRAGMA page_count").fetchone()[0] * c.execute("PRAGMA page_size").fetchone()[0]
                    )
                total += max(0, expanded - p.stat().st_size)
        space(destination, total * 2)
        files = {}
        dbs = []
        with contextlib.ExitStack() as stack:
            for p in paths:
                if str(p.relative_to(self.home)) in MANAGED_DATABASES:
                    c = sqlite3.connect(p.as_uri() + "?mode=rw", uri=True, timeout=1, isolation_level=None)
                    stack.callback(c.close)
                    c.execute("BEGIN IMMEDIATE")
                    dbs.append(p)
            for p in paths:
                rel = str(p.relative_to(self.home))
                target = destination / "home" / rel
                target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
                if p in dbs:
                    src = sqlite3.connect(p.as_uri() + "?mode=ro", uri=True, timeout=1)
                    dst = sqlite3.connect(target)
                    try:
                        src.backup(dst)
                        assert dst.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                    finally:
                        dst.close()
                        src.close()
                else:
                    before = (p.stat().st_ino, p.stat().st_size, p.stat().st_mtime_ns, sha(p))
                    shutil.copyfile(p, target)
                    if (
                        before != (p.stat().st_ino, p.stat().st_size, p.stat().st_mtime_ns, sha(p))
                        or sha(target) != before[3]
                    ):
                        raise Refusal("backup_source_changed")
                os.chmod(target, 0o600)
                files[rel] = dict(sha256=sha(target), bytes=target.stat().st_size)
        if "installation.json" not in files:
            raise Refusal("installation_identity_missing")
        # Metadata still names the original home; validate exact copied paths
        # against the original metadata while the writer barrier remains held.
        refs = retained_references(self.home, files)
        current, release = self.current()
        value = dict(
            format=15,
            kind="move_restore",
            source=str(self.root),
            source_instance=self.config()["instance_id"],
            release=current,
            schema=schema(self.home),
            identity=read(self.home / "installation.json"),
            files=files,
            database_digests={
                name: database_digest(destination / "home" / name)
                for name in MANAGED_DATABASES
                if (destination / "home" / name).exists()
            },
            retained_references=refs,
            excluded=[
                "plaintext_secret_store",
                "context09/corpora derived index/auth/cache",
                "core/environment-builds derived executable environments (explicit fresh preparation required)",
                "host authority/live leases/sessions/handles",
            ],
            rebind_required=["credentials", "source_grants", "runtime_components", "execution_readiness"],
            verified=True,
        )
        sync_tree(destination)
        write(destination / "backup.json", value)
        phase("backed_up", backup=str(destination), backup_digest=sha(destination / "backup.json"))
        return dict(state="verified_backup", path=str(destination), digest=sha(destination / "backup.json"))

    def restore(self, backup, expected, *, bundle, bundle_digest, source):
        backup = Path(backup).absolute()
        file_info(backup / "backup.json")
        if sha(backup / "backup.json") != expected:
            raise Refusal("backup_digest_mismatch")
        b = read(backup / "backup.json")
        if b.get("format") != 15 or not b.get("verified") or b.get("kind") != "move_restore":
            raise Refusal("backup_invalid")
        src = Manager(source)
        source_config = src.config(allow_moved=True)
        if str(src.root) != b["source"] or source_config["instance_id"] != b["source_instance"]:
            raise Refusal("restore_source_identity_mismatch")
        if self.root.is_relative_to(src.root) or src.root.is_relative_to(self.root):
            raise Refusal("restore_destination_scope_invalid")
        pending = self.home / "restore15.json"
        resume = (
            pending.exists()
            and read(pending).get("state") == "copying"
            and read(pending).get("backup_digest") == expected
        )
        if self.config_path.exists() and not resume:
            raise Refusal("restore_requires_empty_destination")
        if source_config.get("moved_to") and (source_config["moved_to"] != str(self.root) or not resume):
            raise Refusal("source_moved_to_another_instance")
        with src.operation("move_restore_source") as source_phase:
            with src.quiesce(source_phase):
                src.maintenance_admission(source_phase)
                for name, v in b["files"].items():
                    checked_relative(name)
                    if (backup / "home" / name).resolve() != backup / "home" / name:
                        raise Refusal("backup_path_denied")
                    checked_relative(name)
                    p = backup / "home" / name
                    file_info(p)
                    if p.stat().st_size != v["bytes"] or sha(p) != v["sha256"]:
                        raise Refusal("backup_corrupt")
                # An older snapshot is not authority to replay work since that
                # snapshot. Keep newer source data intact and require explicit
                # reconciliation or a current backup instead.
                for name, expected_db in b.get("database_digests", {}).items():
                    if database_digest(src.home / name) != expected_db:
                        raise Refusal("backup_source_advanced_reconciliation_required")
                self.fault("restore_source_freshness_checked")
                space(self.root, sum(v["bytes"] for v in b["files"].values()) * 2)
                if not resume:
                    self.install(bundle, bundle_digest, port=source_config["port"])
                    previous = read(src.home / "restore15.json") if (src.home / "restore15.json").exists() else {}
                    roots = sorted(
                        set(
                            [
                                b["source"],
                                *previous.get("source_roots", []),
                                *([previous["source"]] if previous.get("source") else []),
                            ]
                        )
                    )
                    marker = dict(
                        format=15,
                        state="copying",
                        source=b["source"],
                        source_roots=roots,
                        source_instance=b["source_instance"],
                        instance=self.config()["instance_id"],
                        generation=uuid.uuid4().hex,
                        backup_digest=expected,
                        execution_enabled=False,
                    )
                    write(pending, marker)
                else:
                    marker = read(pending)
                # Publish the exact-backup continuation fence before the new
                # child boundary. A refused/crashed lookup must leave a
                # resumable destination, while the source is still unmoved.
                connection = self.fleet_restore_contract(self.current()[1])
                source_config["moved_to"] = str(self.root)
                write(src.home / "moved15.json", dict(destination=str(self.root), backup_digest=expected))
                write(src.config_path, source_config)
                source_phase("source_moved_fenced", destination=str(self.root))
                with self.operation("restore_move") as phase:
                    with self.quiesce(phase):
                        self.maintenance_admission(phase)
                        for name, v in b["files"].items():
                            target = self.home / name
                            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                            # A private pending instance cannot be opened. Same
                            # exact backup resumes copying; no new operation key
                            # or fresh history is substituted after interruption.
                            tmp = target.with_name(".restore15-" + uuid.uuid4().hex)
                            shutil.copyfile(backup / "home" / name, tmp)
                            os.chmod(tmp, 0o600)
                            if sha(tmp) != v["sha256"]:
                                raise Refusal("restore_copy_corrupt")
                            os.replace(tmp, target)
                            self.fault("restore_file_copied")
                        compatible(self.home, self.release_manifest(self.current()[1]))
                        retained_references(self.home, b["files"])
                        p = self.home / "personal.sqlite3"
                        if p.exists():
                            with sqlite3.connect(p) as c:
                                c.execute("UPDATE dispatch_control SET enabled=0 WHERE id=1")
                                marker["source_refs"] = [
                                    dict(id=r[0], revision=r[1])
                                    for r in c.execute("SELECT id,revision FROM context09_sources")
                                ]
                                marker["task_ids"] = [r[0] for r in c.execute("SELECT id FROM tasks")]
                                if c.execute(
                                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='fleet109_projections'"
                                ).fetchone():
                                    marker["fleet_ids"] = [
                                        r[0]
                                        for r in c.execute("SELECT DISTINCT operation_key FROM fleet109_projections")
                                    ]
                                if c.execute(
                                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='fleet110_targets'"
                                ).fetchone():
                                    marker["fleet_ids"] += [
                                        r[0]
                                        for r in c.execute(
                                            "SELECT operation_key FROM fleet110_targets UNION SELECT operation_key FROM fleet110_origins"
                                        )
                                    ]
                                    c.execute("UPDATE fleet110_control SET remote_enabled=0,drained=1 WHERE id=1")
                                archive_offline_restore(c, marker)
                                for kind, table, col in [
                                    ("runtime", "runtime07_operations", "id"),
                                    ("attempt", "solution12_attempts", "id"),
                                    ("context", "context09_jobs", "id"),
                                    ("download", "model_download_operations", "id"),
                                    ("transfer", "model_transfers", "sha256"),
                                    ("outbox", "schedule10_outbox", "id"),
                                ]:
                                    marker[kind + "_ids"] = [
                                        r[0] for r in c.execute("SELECT " + col + " FROM " + table)
                                    ]
                                marker["context_ids"] += [
                                    json.loads(r[0])["operation_id"]
                                    for r in c.execute(
                                        "SELECT body FROM context09_plans WHERE json_extract(body,'$.kind')='context_budget_intent'"
                                    )
                                ]
                                marker["context_ids"] = sorted(
                                    set(marker["context_ids"])
                                    | {
                                        r[0]
                                        for r in c.execute(
                                            "SELECT id FROM context09_commands WHERE kind IN('context_budget','context_child','context_task_helper')"
                                        )
                                    }
                                )
                                marker["inbox_ids"] = [r[0] for r in c.execute("SELECT source_id FROM inbox10")]
                                marker["folder_ids"] = [
                                    r[0]
                                    for r in c.execute("SELECT id FROM context09_commands WHERE kind='folder_grant'")
                                ]
                                marker["mcp_generations"] = {
                                    r[0]: json.loads(r[1])["binding_generation"]
                                    for r in c.execute("SELECT id,body FROM mcp14_connections")
                                }
                                marker["schedule_revisions"] = {
                                    r[0]: r[1] for r in c.execute("SELECT id,revision FROM schedules")
                                }
                                marker["schedule_authorizations"] = [
                                    json.loads(r[0])["authorization_template_ref"]["id"]
                                    for r in c.execute("SELECT body FROM schedule_versions")
                                ]
                                c.execute("DELETE FROM runtime11_slots")
                                c.execute("UPDATE runtime07_slot SET operation_id=NULL WHERE id=1")
                        core = self.home / "core/daemon.sqlite3"
                        if core.exists():
                            with sqlite3.connect(core) as c:
                                if c.execute(
                                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='server_connections'"
                                ).fetchone():
                                    marker["fleet_connection_ids"] = [
                                        r[0]
                                        for r in c.execute("SELECT id,capabilities_json FROM server_connections")
                                        if connection in json.loads(r[1])
                                    ]
                                if c.execute(
                                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='runs'"
                                ).fetchone():
                                    marker["core_run_ids"] = [r[0] for r in c.execute("SELECT id FROM runs")]
                                if c.execute(
                                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='object_versions'"
                                ).fetchone():
                                    marker["core_object_ids"] = [
                                        r[0] for r in c.execute("SELECT id FROM object_versions")
                                    ]
                                if c.execute(
                                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='environment_builds'"
                                ).fetchone():
                                    marker["core_build_ids"] = [
                                        r[0] for r in c.execute("SELECT spec_hash FROM environment_builds")
                                    ]
                                if c.execute(
                                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='envs'"
                                ).fetchone():
                                    marker["core_env_bindings"] = {
                                        r[0]: r[1] for r in c.execute("SELECT name,python FROM envs")
                                    }
                        sync_tree(self.home)
                        marker["state"] = "rebind_required"
                        write(pending, marker)
                        phase("completed", result="logical_history_moved_execution_fenced")
                    (self.home / "maintenance15.json").unlink(missing_ok=True)
                source_phase("completed", result="moved_source_remains_fenced", destination=str(self.root))
        return dict(state="restored_rebind_required", execution_enabled=False)

    def rebind(self):
        with self.operation("restore_rebind") as phase:
            self.config()
            name, release = self.current()
            self.verify_release(release)
            marker_path = self.home / "restore15.json"
            marker = read(marker_path)
            if marker.get("state") != "rebind_required":
                raise Refusal("restore_not_ready_for_rebind")
            with self.quiesce(phase):
                p = self.home / "personal.sqlite3"
                components = []
                with sqlite3.connect(p) as c:
                    for component_digest, body in c.execute(
                        "SELECT digest,body FROM context09_components ORDER BY rowid"
                    ):
                        if c.execute(
                            "SELECT 1 FROM context09_commands WHERE kind='context15_delete' AND json_extract(result,'$.kind')='component' AND json_extract(result,'$.target')=?",
                            (component_digest,),
                        ).fetchone():
                            continue
                        d = json.loads(body)
                        old = Path(d["executable"])
                        old_root = Path(marker["source"]) / "data/home"
                        if not old.is_relative_to(old_root / "context09/components"):
                            # A previous MOVE keeps immutable ancestor rows.
                            # Only the source installation's current descriptor
                            # is eligible to become current at this destination.
                            continue
                        target = self.home / old.relative_to(old_root)
                        file_info(target)
                        if target != target.resolve() or sha(target) != d["executable_sha256"]:
                            raise Refusal("component_rebind_integrity_failed")
                        components.append({**d, "executable": str(target)})
                # Rebase current executable descriptors as NEW exact metadata;
                # old accepted/history descriptors are not rewritten.
                script = "import json,sqlite3,sys;from spl.personal.validation import digest;from spl.personal.database import encode;ds=json.load(sys.stdin);c=sqlite3.connect(sys.argv[1]);c.executemany('INSERT OR IGNORE INTO context09_components VALUES(?,?)',[(digest(d),encode(d))for d in ds]);c.commit();c.close()"
                self.installed_command(
                    release, script, input=raw(components), args=(p,), failure="installed_rebind_failed"
                )
                marker["state"] = "rebound_execution_stopped"
                marker["current_readiness"] = "unqualified_requires_current_preparation"
                write(marker_path, marker)
                phase("completed", result="logical_instance_rebound_no_execution_or_source_grant")
            (self.home / "maintenance15.json").unlink(missing_ok=True)
        return dict(
            state="rebound_execution_stopped",
            credentials="explicit_MCP_rebind_required",
            sources="new_explicit_grants_required",
            runtime_ready=False,
            old_operations="archived_no_replay",
        )

    def support(self, destination):
        # Deliberate allowlist: no DB dump, request text, logs, credentials,
        # process argv, environment or arbitrary files enter the support output.
        self.config()
        name, release = self.current()
        m = self.verify_release(release)
        value = dict(
            format=15,
            release=name,
            sdk_version=m["version"],
            schema=schema(self.home),
            core_schema=schema(self.home, "core/daemon.sqlite3"),
            strict_host_total=False,
            execution_consent=False,
            content_policy="allowlisted_counts_and_pins_only",
        )
        p = self.home / "personal.sqlite3"
        if p.exists():
            with sqlite3.connect(p.as_uri() + "?mode=ro", uri=True) as c:
                tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                value["counts"] = {
                    t: c.execute("SELECT count(*) FROM " + t).fetchone()[0]
                    for t in ("tasks", "holds", "model_download_operations", "context09_jobs")
                    if t in tables
                }
                if "action_ledger" in tables:
                    value["actions_by_state"] = {
                        r[0]: r[1] for r in c.execute("SELECT state,count(*) FROM action_ledger GROUP BY state")
                    }
        marker = self.home / "restore15.json"
        value["restore_state"] = read(marker).get("state") if marker.exists() else None
        value["maintenance_pending"] = (self.home / "maintenance15.json").exists()
        destination = Path(destination).absolute()
        if destination.exists():
            raise Refusal("support_destination_exists")
        private_dir(destination.parent, create=False)
        write(destination, value)
        return dict(state="support_written", sha256=sha(destination))

    def uninstall(self):
        with self.operation("uninstall_retain_data") as phase:
            self.config()
            with self.quiesce(phase):
                # Only manager-owned code paths; all data/cache/history retained.
                for name in ("SPLime Personal.app", "SPLime Personal Recovery.app", "releases"):
                    p = self.root / name
                    if p.exists():
                        if p.is_symlink():
                            raise Refusal("owned_code_path_changed")
                        shutil.rmtree(p)
                for name in ("CURRENT.json", "LKG.json"):
                    (self.root / name).unlink(missing_ok=True)
                (self.root / "bootstrap15.py").unlink(missing_ok=True)
                phase("completed", result="code_removed_all_data_retained")
            (self.home / "maintenance15.json").unlink(missing_ok=True)
        return dict(state="uninstalled_data_retained")


def main():
    p = argparse.ArgumentParser(description="SPLime owner-local offline installation manager")
    p.add_argument(
        "command",
        choices=[
            "install",
            "start",
            "stop",
            "recover",
            "rollback",
            "backup",
            "restore",
            "rebind",
            "uninstall",
            "resources",
            "support",
            "native-open",
        ],
    )
    p.add_argument("--destination", type=Path, required=True)
    p.add_argument("--bundle", type=Path)
    p.add_argument("--bundle-digest")
    p.add_argument("--backup", type=Path)
    p.add_argument("--backup-digest")
    p.add_argument("--source", type=Path)
    p.add_argument("--port", type=int, default=18915)
    p.add_argument("--browser", action="store_true")
    p.add_argument("--output", type=Path)
    a = p.parse_args()
    m = Manager(a.destination)
    try:
        if a.command == "install":
            result = m.install(a.bundle, a.bundle_digest, port=a.port)
        elif a.command == "start":
            result = m.start(browser=a.browser)
        elif a.command == "native-open":
            # An error alert is allowed only after a durable native witness.
            # A corrupt helper/identity refuses without a lingering unknown UI.
            helper = m.native_helper()
            if not helper.register(m.home, os.getpid()):
                raise Refusal("native_owner_unavailable")
            try:
                m.start(native_parent=os.getpid())
                value = m.rpc("browser", native_parent=os.getpid())
            except Exception as error:
                m.native_failure(error)
                print("!ERROR15\nowned_start_failed")
                return
            # Private native pipe only; no code in argv, URL or durable journal.
            if (
                not value["origin"].startswith("http://127.0.0.1:")
                or not value["origin"].removeprefix("http://127.0.0.1:").isdigit()
            ):
                raise Refusal("control_origin_invalid")
            sys.stdout.write(value["browser_url"] + "\n")
            return
        elif a.command == "stop":
            result = m.stop()
        elif a.command == "recover":
            result = m.recover()
        elif a.command == "rollback":
            result = m.rollback()
        elif a.command == "backup":
            result = m.backup(a.backup)
        elif a.command == "restore":
            result = m.restore(
                a.backup, a.backup_digest, bundle=a.bundle, bundle_digest=a.bundle_digest, source=a.source
            )
        elif a.command == "rebind":
            result = m.rebind()
        elif a.command == "uninstall":
            result = m.uninstall()
        elif a.command == "support":
            result = m.support(a.output)
        else:
            result = composition(cpu_millicores=2250, memory_bytes=3 << 30, processes=40)
        print(raw(result).decode(), end="")
    except (Refusal, OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as e:
        print(
            raw(dict(state="refused", code=str(e) if isinstance(e, Refusal) else "local_operation_failed")).decode(),
            end="",
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
