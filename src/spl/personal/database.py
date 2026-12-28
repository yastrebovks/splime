"""Explicit SQLite boundary, bounded lock waits and no daemon side effects."""

from __future__ import annotations

import hashlib
import os
import sqlite3
import stat
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path
from threading import RLock
from typing import Any, Self

from spl.core.json_contract import dumps as json_dumps

from .errors import ErrorCode, PersonalError
from .migrations import SCHEMA_VERSION, STATEMENTS, UPGRADE_1_TO_2, UPGRADE_2_TO_3, UPGRADE_3_TO_4, UPGRADE_4_TO_5, UPGRADE_5_TO_6, UPGRADE_6_TO_7, UPGRADE_7_TO_8, UPGRADE_8_TO_9, UPGRADE_9_TO_10, UPGRADE_10_TO_11, UPGRADE_11_TO_12, UPGRADE_12_TO_13, UPGRADE_13_TO_14
from .validation import canonical, loads, new_id, validate
from .migrations import UPGRADE_14_TO_15, UPGRADE_15_TO_16, UPGRADE_16_TO_17, UPGRADE_17_TO_18, UPGRADE_18_TO_19, UPGRADE_19_TO_20, UPGRADE_20_TO_21, UPGRADE_21_TO_22, UPGRADE_22_TO_23

RECOVERY_TIMEOUT_MAX_MS = 300_000
RECOVERY_INDEX_MARGIN = 65_536


def encode(value: Any) -> str:
    canonical(value)
    # Persistence is JSON, identity is JCS. Python's finite float spelling
    # preserves binary64 vs raw unsafe integers through the strict loader.
    return json_dumps(value)


def decode(value: str) -> Any:
    # Request/parser budgets apply before writes. Stored history must remain
    # readable after a profile change; it is not another incoming request.
    raw=value.encode("utf-8")
    return loads(raw,max_bytes=len(raw))


def safe_directory(path: Path) -> int:
    """Reject symlink components rather than silently resolving another root."""
    current = Path(path.anchor)
    for part in path.parts[1:]:
        if part in {".", ".."}:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        current /= part
        try:
            current.mkdir(mode=0o700)
        except FileExistsError:
            pass
        if not stat.S_ISDIR(current.lstat().st_mode) or current.is_symlink():
            raise PersonalError(ErrorCode.SCOPE_DENIED)
    return os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)


@contextmanager
def bootstrap_lock(fd: int, timeout_ms: int) -> Iterator[None]:
    """Bounded opener lock on the checked home inode; no persistent lockfile.

    macOS unifies flock/fcntl DB-file locks: using the DB inode would contend
    with SQLite's own writer. Lock the anchored home directory instead.
    """
    if sys.platform == "win32":
        import msvcrt

        def acquire() -> None:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

        def release() -> None:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        def acquire() -> None:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def release() -> None:
            fcntl.flock(fd, fcntl.LOCK_UN)

    deadline = time.monotonic() + timeout_ms / 1000
    while True:
        try:
            acquire()
            break
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise PersonalError(ErrorCode.STORAGE_BUSY) from None
            time.sleep(min(0.005, max(0, deadline - time.monotonic())))
    try:
        yield
    finally:
        release()


class Database:
    def __init__(
        self,
        home: Path,
        installation_id: str,
        project_id: str,
        owner_id: str,
        *,
        core_version_exists: Callable[[str], bool] | None = None,
        fault: Callable[[str], None] | None = None,
        reserve_bytes: int = 10_737_418_240,
        busy_timeout_ms: int = 5000,
        recovery_timeout_ms: int = 5000,
    ):
        if (Path(home)/'moved15.json').exists() or (Path(home)/'maintenance15.json').exists():raise PersonalError(ErrorCode.SCOPE_DENIED)
        from .restore15 import info
        if info(home).get('state')=='copying':raise PersonalError(ErrorCode.RECEIPT_PENDING)
        for value in (installation_id, project_id, owner_id):
            validate("personal_id", value)
        if type(reserve_bytes) is not int or reserve_bytes < 0:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        if type(busy_timeout_ms) is not int or not 0 <= busy_timeout_ms <= 5000:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        if type(recovery_timeout_ms) is not int or not 0 <= recovery_timeout_ms <= RECOVERY_TIMEOUT_MAX_MS:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        self.home = Path(home).absolute()
        self.installation_id, self.project_id, self.owner_id = installation_id, project_id, owner_id
        self.reserve_bytes = reserve_bytes
        self.core_version_exists = core_version_exists or (lambda _: False)
        self.fault = fault or (lambda _: None)
        self._lock = RLock()
        self._root_fd = -1
        self._blob_fd = -1
        self._conn: sqlite3.Connection
        self._closed = True
        self._bootstrapping = True
        self._busy_timeout_ms = busy_timeout_ms
        self._recovery_timeout_ms = recovery_timeout_ms
        try:
            self._root_fd = safe_directory(self.home)
            self._root_stat = os.fstat(self._root_fd)
            self.db_path = self.home / "personal.sqlite3"
            for name in ("personal.sqlite3", "personal.sqlite3-wal", "personal.sqlite3-shm"):
                try:
                    info = os.stat(name, dir_fd=self._root_fd, follow_symlinks=False)
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        raise PersonalError(ErrorCode.SCOPE_DENIED)
                except FileNotFoundError:
                    pass
            with bootstrap_lock(self._root_fd, busy_timeout_ms):
                # O_EXCL separates create/open. Concurrent O_CREAT|O_NOFOLLOW can
                # return ENOENT on APFS even though another opener just created it.
                try:
                    fd = os.open(
                        "personal.sqlite3",
                        os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW,
                        0o600,
                        dir_fd=self._root_fd,
                    )
                except FileExistsError:
                    fd = os.open("personal.sqlite3", os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self._root_fd)
                try:
                    before = os.fstat(fd)
                    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                        raise PersonalError(ErrorCode.SCOPE_DENIED)
                    self._assert_database(before)
                    # A stable unsupported home must be rejected before opening a
                    # writer (close/checkpoint and journal_mode are persistent too).
                    # Exact owned scratch is safe to reclaim even before the
                    # next copy; an orphan must not permanently consume reserve.
                    self._cleanup_preflights(before)
                    self._preflight(busy_timeout_ms)
                    self._assert_database(before)
                    # Raw DB descriptors must close before our SQLite connection
                    # exists: POSIX close can release process-wide SQLite locks.
                    # The home guard excludes every supported active transaction.
                    os.close(fd)
                    fd = -1
                    # Cached SQLite statements retain copies of their last bound
                    # JSON/source values after commit. Finalize each completed
                    # statement instead of keeping a second idle history payload
                    # in this long-lived connection. Active cursors are unaffected.
                    self._conn = sqlite3.connect(
                        self.db_path, timeout=busy_timeout_ms / 1000, isolation_level=None,
                        check_same_thread=False, cached_statements=0
                    )
                    self._closed = False
                    self._conn.row_factory = sqlite3.Row
                    self._conn.execute(f"PRAGMA busy_timeout={busy_timeout_ms}")
                    self._conn.execute("PRAGMA foreign_keys=ON")
                    # Recheck under SQLite's writer lock. The descriptor opener
                    # lock covers the gap needed to change journal mode outside TX.
                    with self.transaction():
                        self._compatible(self._conn)
                    deadline = time.monotonic() + busy_timeout_ms / 1000
                    while True:
                        try:
                            self._conn.execute("PRAGMA journal_mode=WAL")
                            break
                        except sqlite3.OperationalError as exc:
                            if (getattr(exc, "sqlite_errorcode", 0) & 0xFF) not in (
                                sqlite3.SQLITE_BUSY,
                                sqlite3.SQLITE_LOCKED,
                            ) or time.monotonic() >= deadline:
                                raise
                            time.sleep(min(0.005, max(0, deadline - time.monotonic())))
                    self._conn.execute("PRAGMA synchronous=FULL")
                    with self.transaction():
                        version = self._compatible(self._conn)
                        self.opened_schema_version=version
                        if version == 0:
                            for statement in STATEMENTS:
                                self._conn.execute(statement)
                                self._hit("migration_statement")
                            self._conn.execute(
                                "INSERT INTO identity VALUES(?,?,?)", (installation_id, project_id, owner_id)
                            )
                            self._hit("migration_before_version")
                            self._conn.execute("PRAGMA user_version=1")
                            version = 1
                        if version == 1:
                            for statement in UPGRADE_1_TO_2:
                                self._conn.execute(statement)
                                self._hit("migration_statement")
                            self._hit("migration_before_version")
                            self._conn.execute("PRAGMA user_version=2")
                            version = 2
                        if version == 2:
                            for statement in UPGRADE_2_TO_3:
                                self._conn.execute(statement)
                                self._hit("dispatch_migration_statement")
                            self._hit("dispatch_migration_before_version")
                            self._conn.execute("PRAGMA user_version=3")
                            version = 3
                        if version == 3:
                            for statement in UPGRADE_3_TO_4:
                                self._conn.execute(statement)
                                self._hit("model_migration_statement")
                            self._hit("model_migration_before_version")
                            self._conn.execute("PRAGMA user_version=4")
                            version = 4
                        if version == 4:
                            for statement in UPGRADE_4_TO_5:
                                self._conn.execute(statement)
                                self._hit("runtime_migration_statement")
                            self._hit("runtime_migration_before_version")
                            self._conn.execute("PRAGMA user_version=5")
                            version = 5
                        if version == 5:
                            for statement in UPGRADE_5_TO_6:
                                self._conn.execute(statement)
                                self._hit("download_consent_migration_statement")
                            self._conn.execute("PRAGMA user_version=6")
                            version = 6
                        if version == 6:
                            for statement in UPGRADE_6_TO_7:
                                self._conn.execute(statement)
                                self._hit("attempt_grant_migration_statement")
                            self._conn.execute("PRAGMA user_version=7")
                            version = 7
                        if version == 7:
                            for statement in UPGRADE_7_TO_8:
                                self._conn.execute(statement)
                                self._hit("task08_migration_statement")
                            self._conn.execute("PRAGMA user_version=8")
                            version = 8
                        if version == 8:
                            for statement in UPGRADE_8_TO_9:
                                self._conn.execute(statement)
                                self._hit("context09_migration_statement")
                            self._hit("context09_migration_before_version")
                            self._conn.execute("PRAGMA user_version=9")
                            version = 9
                        if version == 9:
                            for statement in UPGRADE_9_TO_10:
                                self._conn.execute(statement)
                                self._hit('context09_history_migration_statement')
                            self._conn.execute('PRAGMA user_version=10')
                            version=10
                        if version == 10:
                            for statement in UPGRADE_10_TO_11:
                                self._conn.execute(statement)
                                self._hit('schedule10_migration_statement')
                            self._conn.execute('PRAGMA user_version=11')
                            version=11
                        if version == 11:
                            for statement in UPGRADE_11_TO_12:
                                self._conn.execute(statement)
                                self._hit('solution12_migration_statement')
                            self._conn.execute('PRAGMA user_version=12')
                            version=12
                        if version == 12:
                            for statement in UPGRADE_12_TO_13:
                                self._conn.execute(statement)
                                self._hit('qualification12_migration_statement')
                            self._hit('qualification12_migration_before_version')
                            self._conn.execute('PRAGMA user_version=13')
                            version=13
                        if version == 13:
                            for statement in UPGRADE_13_TO_14:
                                self._conn.execute(statement)
                                self._hit('attempt12_migration_statement')
                            self._hit('attempt12_migration_before_version')
                            self._conn.execute('PRAGMA user_version=14')
                            version=14
                        if version == 14:
                            for statement in UPGRADE_14_TO_15:
                                self._conn.execute(statement)
                                self._hit('resident11_migration_statement')
                            self._hit('resident11_migration_before_version')
                            self._conn.execute('PRAGMA user_version=15')
                            version=15
                        if version == 15:
                            for statement in UPGRADE_15_TO_16:
                                self._conn.execute(statement)
                                self._hit('solution85_migration_statement')
                            self._hit('solution85_migration_before_version')
                            self._conn.execute('PRAGMA user_version=16')
                            version=16
                        if version == 16:
                            for statement in UPGRADE_16_TO_17:
                                self._conn.execute(statement)
                                self._hit('archive13_migration_statement')
                            self._hit('archive13_migration_before_version')
                            self._conn.execute('PRAGMA user_version=17')
                            version=17
                        if version == 17:
                            for statement in UPGRADE_17_TO_18:
                                self._conn.execute(statement)
                                self._hit('mcp14_migration_statement')
                            self._hit('mcp14_migration_before_version')
                            self._conn.execute('PRAGMA user_version=18')
                            version=18
                        if version == 18:
                            for statement in UPGRADE_18_TO_19:
                                self._conn.execute(statement)
                                self._hit('fleet109_migration_statement')
                            self._hit('fleet109_migration_before_version')
                            self._conn.execute('PRAGMA user_version=19')
                            version=19
                        if version == 19:
                            for statement in UPGRADE_19_TO_20:
                                self._conn.execute(statement)
                                self._hit('fleet110_migration_statement')
                            self._hit('fleet110_migration_before_version')
                            self._conn.execute('PRAGMA user_version=20')
                            version=20
                        if version == 20:
                            for statement in UPGRADE_20_TO_21:
                                self._conn.execute(statement)
                                self._hit('fleet111_migration_statement')
                            self._hit('fleet111_migration_before_version')
                            self._conn.execute('PRAGMA user_version=21')
                            version=21
                        if version == 21:
                            for statement in UPGRADE_21_TO_22:
                                self._conn.execute(statement)
                                self._hit('fleet114_migration_statement')
                            self._hit('fleet114_migration_before_version')
                            self._conn.execute('PRAGMA user_version=22')
                            version=22
                        if version == 22:
                            for statement in UPGRADE_22_TO_23:
                                self._conn.execute(statement)
                                self._hit('function_registry_migration_statement')
                            self._hit('function_registry_migration_before_version')
                            self._conn.execute('PRAGMA user_version=23')
                            version=23
                        if version == 23:
                            # Fence pre-retirement writers before per-home,
                            # verified Function projection retirement at startup.
                            self._hit('function_retirement_before_version')
                            self._conn.execute('CREATE TABLE function_worker_tasks(id TEXT PRIMARY KEY, origin TEXT NOT NULL, sdk_run_id TEXT NOT NULL, body TEXT NOT NULL, UNIQUE(origin,sdk_run_id))')
                            self._conn.execute('PRAGMA user_version=24')
                            version=24
                        if version == 24:
                            from .migrations import UPGRADE_24_TO_25
                            for statement in UPGRADE_24_TO_25:
                                self._conn.execute(statement)
                            self._conn.execute('PRAGMA user_version=25')
                            version=25
                        if version == 25:
                            from .migrations import UPGRADE_25_TO_26
                            for statement in UPGRADE_25_TO_26:
                                self._conn.execute(statement)
                                self._hit('model_api_migration_statement')
                            self._hit('model_api_migration_before_version')
                            self._conn.execute('PRAGMA user_version=26')
                            version=26
                        if version == 26:
                            from .migrations import UPGRADE_26_TO_27
                            for statement in UPGRADE_26_TO_27:
                                self._conn.execute(statement)
                                self._hit('chat_migration_statement')
                            self._hit('chat_migration_before_version')
                            self._conn.execute('PRAGMA user_version=27')
                            version=27
                        if version == 27:
                            from .migrations import UPGRADE_27_TO_28
                            for statement in UPGRADE_27_TO_28:
                                self._conn.execute(statement)
                                self._hit('task_models_migration_statement')
                            self._hit('task_models_migration_before_version')
                            self._conn.execute('PRAGMA user_version=28')
                            version=28
                        if version == 28:
                            from .migrations import UPGRADE_28_TO_29
                            for statement in UPGRADE_28_TO_29:
                                self._conn.execute(statement)
                                self._hit('workload_migration_statement')
                            self._hit('workload_migration_before_version')
                            self._conn.execute('PRAGMA user_version=29')
                            version=29
                        if version == 29:
                            from .migrations import UPGRADE_29_TO_30
                            for statement in UPGRADE_29_TO_30:
                                self._conn.execute(statement)
                                self._hit('telemetry_migration_statement')
                            self._hit('telemetry_migration_before_version')
                            self._conn.execute('PRAGMA user_version=30')
                            version=30
                        if version == 30:
                            from .migrations import UPGRADE_30_TO_31
                            for statement in UPGRADE_30_TO_31:
                                self._hit('function_info_before_statement')
                                self._conn.execute(statement)
                                self._hit('function_info_after_statement')
                            self._check_tables(self._conn, UPGRADE_30_TO_31, fresh=True)
                            self._conn.execute('PRAGMA user_version=31')
                            self._hit('function_info_after_version')
                            version=31
                        if version == 31:
                            from .migrations import UPGRADE_31_TO_32
                            for statement in UPGRADE_31_TO_32:
                                self._hit('inference_before_statement')
                                self._conn.execute(statement)
                                self._hit('inference_after_statement')
                            self._check_tables(self._conn, UPGRADE_31_TO_32, fresh=True)
                            self._conn.execute('PRAGMA user_version=32')
                            self._hit('inference_after_version')
                            version=32
                        if version == 32:
                            from .migrations import UPGRADE_32_TO_33
                            for statement in UPGRADE_32_TO_33:
                                self._hit('skill_before_statement')
                                self._conn.execute(statement)
                                self._hit('skill_after_statement')
                            self._check_tables(self._conn, UPGRADE_32_TO_33, fresh=True)
                            self._conn.execute('PRAGMA user_version=33')
                            self._hit('skill_after_version')
                            version=33
                        if version == 33:
                            from .migrations import FLEET_DELETE_GUARD
                            self._conn.execute(FLEET_DELETE_GUARD.replace("CREATE TRIGGER ","CREATE TRIGGER IF NOT EXISTS "))
                            self._check_fleet_guard(self._conn)
                            self._conn.execute('PRAGMA user_version=34')
                            self._hit('delivery_after_version')
                            version=34
                        if version == 34:
                            from .migrations import UPGRADE_34_TO_35, SKILL_KEY_GUARD
                            self._hit('intent_before_statement')
                            for statement in UPGRADE_34_TO_35:
                                self._conn.execute(statement)
                            self._hit('intent_after_statement')
                            self._conn.execute(SKILL_KEY_GUARD.replace("CREATE TRIGGER ","CREATE TRIGGER IF NOT EXISTS "))
                            self._check_intents(self._conn, fresh=True)
                            self._conn.execute('PRAGMA user_version=35')
                            self._hit('intent_after_version')
                    self._assert_database(before)
                finally:
                    if fd >= 0:
                        os.close(fd)
            self._bootstrapping = False
            try:
                os.mkdir("blobs", mode=0o700, dir_fd=self._root_fd)
            except FileExistsError:
                pass
            self._blob_fd = os.open("blobs", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self._root_fd)
            self._blob_stat = os.fstat(self._blob_fd)
        except BaseException as exc:
            self.close()
            if isinstance(exc, (sqlite3.Error, OSError)):
                raise self._storage_error(exc) from None
            raise

    def _assert_database(self, before: os.stat_result) -> None:
        self._assert_root()
        linked = os.stat("personal.sqlite3", dir_fd=self._root_fd, follow_symlinks=False)
        if not stat.S_ISREG(linked.st_mode) or (linked.st_dev, linked.st_ino, linked.st_nlink) != (
            before.st_dev,
            before.st_ino,
            1,
        ):
            raise PersonalError(ErrorCode.SCOPE_DENIED)

    def _named_info(self, name: str) -> tuple[int, ...] | None:
        try:
            info = os.stat(name, dir_fd=self._root_fd, follow_symlinks=False)
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        return self._file_info(info)

    @staticmethod
    def _file_info(info: os.stat_result) -> tuple[int, ...]:
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_nlink)

    def _read_compatibility(self, path: Path, options: str, timeout_ms: int, deadline: float) -> None:
        remaining = max(0, deadline - time.monotonic())
        if not remaining:
            raise PersonalError(ErrorCode.STORAGE_BUSY)
        conn = sqlite3.connect(
            path.as_uri() + options, uri=True, timeout=min(timeout_ms / 1000, remaining), isolation_level=None
        )
        conn.set_progress_handler(lambda: int(time.monotonic() >= deadline), 100)
        try:
            conn.execute("BEGIN")
            self._compatible(conn)
            if time.monotonic() >= deadline:
                raise PersonalError(ErrorCode.STORAGE_BUSY)
        except (sqlite3.Error, PersonalError):
            if time.monotonic() >= deadline:
                raise PersonalError(ErrorCode.STORAGE_BUSY) from None
            raise
        finally:
            conn.close()

    def _preflight(self, timeout_ms: int) -> None:
        deadline = time.monotonic() + self._recovery_timeout_ms / 1000
        while True:
            self._assert_root()
            journal = self._named_info("personal.sqlite3-journal")
            if journal is not None and journal[2]:
                # Owned schemas use WAL. Never recover an unknown hot rollback
                # journal merely to discover that its identity is unsupported.
                raise PersonalError(ErrorCode.STORAGE_BUSY)
            before = self._named_info("personal.sqlite3")
            wal = self._named_info("personal.sqlite3-wal")
            try:
                if wal is None or wal[2] == 0:
                    # Immutable is safe ONLY without committed WAL frames.
                    try:
                        self._read_compatibility(self.db_path, "?mode=ro&immutable=1", timeout_ms, deadline)
                    finally:
                        after_wal = self._named_info("personal.sqlite3-wal")
                        if before != self._named_info("personal.sqlite3") or (after_wal is not None and after_wal[2]):
                            raise PersonalError(ErrorCode.STORAGE_BUSY)
                else:
                    self._snapshot_preflight(deadline, timeout_ms)
                return
            except FileNotFoundError:
                pass  # Concurrent checkpoint removed a sidecar; re-observe.
            except PersonalError as exc:
                if exc.code != ErrorCode.STORAGE_BUSY:
                    raise
            if time.monotonic() >= deadline:
                raise PersonalError(ErrorCode.STORAGE_BUSY)

    def _snapshot_preflight(self, deadline: float, timeout_ms: int) -> None:
        """Stable bounded main+WAL copy for compatibility without source-side writes.

        Only the private copy may create a WAL index. This is not a backup API.
        Bootstrap serializes schema/identity writers; normal writer/checkpoint
        churn is detected by two-pass hashes and descriptor/name/stat rechecks.
        """
        names = ("personal.sqlite3", "personal.sqlite3-wal")
        descriptors: list[int] = []
        scratch_fd = -1
        scratch_created = False
        scratch = ".preflight-" + new_id()
        try:
            for name in names:
                descriptors.append(os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=self._root_fd))
            before = [self._file_info(os.fstat(fd)) for fd in descriptors]
            for name, fd, info in zip(names, descriptors, before, strict=True):
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise PersonalError(ErrorCode.SCOPE_DENIED)
                if info[5] != 1:
                    # The last SQLite connection can checkpoint/unlink the WAL
                    # after open. Never read that detached descriptor: discard
                    # this observation and recheck within the existing deadline.
                    if name == 'personal.sqlite3-wal' and info[5] == 0:
                        raise PersonalError(ErrorCode.STORAGE_BUSY)
                    raise PersonalError(ErrorCode.SCOPE_DENIED)
            total = sum(info[2] for info in before)
            # A private WAL index is much smaller than its WAL. Reserving one
            # extra WAL length plus header margin is a conservative finite bound.
            overhead = before[1][2] + RECOVERY_INDEX_MARGIN
            self._recovery_space(total + overhead)
            os.mkdir(scratch, 0o700, dir_fd=self._root_fd)
            scratch_created = True
            scratch_fd = os.open(scratch, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self._root_fd)
            marker = os.open(
                "owner.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=scratch_fd
            )
            try:
                raw = canonical(self._preflight_owner(os.fstat(descriptors[0])))
                if os.write(marker, raw) != len(raw):
                    raise OSError("short preflight marker")
            finally:
                os.close(marker)
            for name, fd, info in zip(names, descriptors, before, strict=True):
                target = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=scratch_fd)
                try:
                    first = self._copy_digest(fd, info[2], deadline, target, overhead=overhead)
                finally:
                    os.close(target)
                os.lseek(fd, 0, os.SEEK_SET)
                if first != self._copy_digest(fd, info[2], deadline):
                    raise PersonalError(ErrorCode.STORAGE_BUSY)
            if before != [self._file_info(os.fstat(fd)) for fd in descriptors] or before != [
                self._named_info(n) for n in names
            ]:
                raise PersonalError(ErrorCode.STORAGE_BUSY)
            self._assert_root()
            self._hit("preflight_snapshot_ready")
            try:
                self._recovery_space(overhead)
                self._read_compatibility(self.home / scratch / names[0], "?mode=ro", timeout_ms, deadline)
                self._hit("preflight_after_query")
                self._recovery_space(0)
                if time.monotonic() > deadline:
                    raise PersonalError(ErrorCode.STORAGE_BUSY)
            finally:
                if before != [self._file_info(os.fstat(fd)) for fd in descriptors] or before != [
                    self._named_info(n) for n in names
                ]:
                    raise PersonalError(ErrorCode.STORAGE_BUSY)
            self._assert_root()
        finally:
            for fd in descriptors:
                os.close(fd)
            if scratch_fd >= 0:
                try:
                    for name in os.listdir(scratch_fd):
                        os.unlink(name, dir_fd=scratch_fd)
                finally:
                    os.close(scratch_fd)
            if scratch_created:
                os.rmdir(scratch, dir_fd=self._root_fd)

    def _preflight_owner(self, info: os.stat_result) -> dict[str, Any]:
        return {
            "kind": "personal-compatibility-scratch-v1",
            "installation": self.installation_id,
            "project": self.project_id,
            "owner": self.owner_id,
            "device": str(info.st_dev),
            "inode": str(info.st_ino),
        }

    def _cleanup_preflights(self, database: os.stat_result) -> None:
        """Reclaim exact inode/scope-owned process-death scratch before allocating.

        Unexpected contents, identities, links or names are preserved.
        """
        for name in os.listdir(self._root_fd):
            if not name.startswith(".preflight-"):
                continue
            try:
                validate("personal_id", name[len(".preflight-") :])
            except PersonalError:
                continue
            info = os.stat(name, dir_fd=self._root_fd, follow_symlinks=False)
            if not stat.S_ISDIR(info.st_mode):
                continue
            fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self._root_fd)
            try:
                opened = os.fstat(fd)
                if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
                    continue
                names = os.listdir(fd)
                if (
                    set(names)
                    - {
                        "owner.json",
                        "personal.sqlite3",
                        "personal.sqlite3-wal",
                        "personal.sqlite3-shm",
                        "personal.sqlite3-journal",
                    }
                    or "owner.json" not in names
                ):
                    continue
                infos = [os.stat(n, dir_fd=fd, follow_symlinks=False) for n in names]
                if any(not stat.S_ISREG(i.st_mode) or i.st_nlink != 1 for i in infos):
                    continue
                marker = os.open("owner.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                try:
                    raw = os.read(marker, 1025)
                finally:
                    os.close(marker)
                if len(raw) > 1024 or raw != canonical(self._preflight_owner(database)):
                    continue
                for item in names:
                    os.unlink(item, dir_fd=fd)
            finally:
                os.close(fd)
            os.rmdir(name, dir_fd=self._root_fd)

    def _recovery_space(self, required: int) -> None:
        space = os.fstatvfs(self._root_fd)
        if space.f_bavail * space.f_frsize - required < self.reserve_bytes:
            raise PersonalError(ErrorCode.STORAGE_RESERVE)

    def _copy_digest(
        self, fd: int, expected: int, deadline: float, target: int | None = None, *, overhead: int = 0
    ) -> bytes:
        hashed = hashlib.sha256()
        size = 0
        while chunk := os.read(fd, min(65536, expected - size + 1)):
            size += len(chunk)
            if size > expected or time.monotonic() > deadline:
                raise PersonalError(ErrorCode.STORAGE_BUSY)
            hashed.update(chunk)
            if target is not None:
                self._recovery_space(len(chunk) + overhead)
                view = memoryview(chunk)
                while view:
                    written = os.write(target, view)
                    if not written:
                        raise OSError("short preflight copy")
                    view = view[written:]
            self._hit("preflight_copy_chunk")
        if size != expected:
            raise PersonalError(ErrorCode.STORAGE_BUSY)
        return hashed.digest()

    @staticmethod
    def _check_function_info(conn):
        from .migrations import UPGRADE_30_TO_31
        Database._check_tables(conn, UPGRADE_30_TO_31)

    @staticmethod
    def _check_tables(conn, statements, *, fresh=False):
        for statement in statements:
            ddl = statement.replace(" IF NOT EXISTS", "")
            name = ddl.split("(", 1)[0].split()[-1]
            row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
            if not row or row[0] != ddl:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            # IF NOT EXISTS may find a table from a later schema. Never adopt
            # commands, approvals or intents when installing a new version.
            if fresh and conn.execute(f'SELECT 1 FROM "{name}" LIMIT 1').fetchone():
                raise PersonalError(ErrorCode.INVALID_SCHEMA)

    @staticmethod
    def _check_fleet_guard(conn):
        from .migrations import FLEET_DELETE_GUARD
        guard=conn.execute("SELECT sql FROM sqlite_master WHERE type='trigger' AND name='protect_fleet_delivery'").fetchone()
        if not guard or guard[0]!=FLEET_DELETE_GUARD:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)

    @staticmethod
    def _check_intents(conn, *, fresh=False):
        from .migrations import UPGRADE_34_TO_35, SKILL_KEY_GUARD
        Database._check_tables(conn, UPGRADE_34_TO_35, fresh=fresh)
        guard=conn.execute("SELECT sql FROM sqlite_master WHERE type='trigger' AND name='reserve_skill_key'").fetchone()
        if not guard or guard[0]!=SKILL_KEY_GUARD:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)

    def _compatible(self, conn: sqlite3.Connection) -> int:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise PersonalError(ErrorCode.SCHEMA_TOO_NEW)
        if version not in set(range(SCHEMA_VERSION + 1)):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        if version == 0:
            if conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
        else:
            try:
                rows = conn.execute("SELECT installation,project,owner FROM identity").fetchall()
                required = {s.split("(", 1)[0].split()[-1] for s in STATEMENTS if s.startswith("CREATE TABLE ")}
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                columns = {r[1] for r in conn.execute("PRAGMA table_info(questions)")}
            except sqlite3.Error:
                raise PersonalError(ErrorCode.INVALID_SCHEMA) from None
            if (
                len(rows) != 1
                or not required <= tables
                or not {"id", "task_id", "revision", "text", "answered"} <= columns
            ):
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            if version >= 20 and not {"fleet110_origins","fleet110_target_intents","fleet110_targets","fleet110_target_events","fleet110_control"} <= tables:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            if version >= 21 and not {"fleet111_cancellations","fleet111_progress","fleet111_observations","fleet111_observation_events","fleet111_origin_events"} <= tables:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            if version >= 22 and not {"fleet114_control","fleet114_grants","fleet114_occurrences","fleet114_events"} <= tables:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            if version >= 19 and "fleet109_projections" not in tables:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            if version >= 2 and not {"lifecycle", "retired_event_seq"} <= columns:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            if (
                version >= 3
                and not {"trusted_profiles", "tool_permissions", "dispatch_control", "dispatches"} <= tables
            ):
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            if version >= 6 and not {'model_download_envelope','model_download_consents','model_http_events'} <= tables:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            if version >= 7 and 'model_transfer_attempt_grants' not in tables:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            if version >= 11 and not {'scheduler10_owner','schedule10_templates','schedule10_outbox','commands10','inbox10','input10','settings10'} <= tables:raise PersonalError(ErrorCode.INVALID_SCHEMA)
            if version >= 35:self._check_intents(conn)
            if version >= 34:self._check_fleet_guard(conn)
            if version >= 33:
                from .migrations import UPGRADE_32_TO_33
                self._check_tables(conn, UPGRADE_32_TO_33)
            if version >= 32:
                from .migrations import UPGRADE_31_TO_32
                self._check_tables(conn, UPGRADE_31_TO_32)
            if version >= 31:self._check_function_info(conn)
            if version >= 30 and not {'telemetry_state','telemetry_outbox','telemetry_capture','telemetry_gaps'} <= tables:raise PersonalError(ErrorCode.INVALID_SCHEMA)
            if version >= 17 and 'task_archive_events' not in tables:raise PersonalError(ErrorCode.INVALID_SCHEMA)
            if version >= 25 and not {'agent_versions','agent_runs','agent_operations'} <= tables:raise PersonalError(ErrorCode.INVALID_SCHEMA)
            if version >= 16 and not {'solution12_lifecycle','solution12_sources'} <= tables:raise PersonalError(ErrorCode.INVALID_SCHEMA)
            if version >= 14 and not {'solution12_attempts','solution12_attempt_events'} <= tables:raise PersonalError(ErrorCode.INVALID_SCHEMA)
            if version >= 13 and not {'solution12_suites','solution12_requests','solution12_observations'} <= tables:raise PersonalError(ErrorCode.INVALID_SCHEMA)
            if version >= 12 and not {'solution12_manifests','solution12_commands','solution12_archives'} <= tables:raise PersonalError(ErrorCode.INVALID_SCHEMA)
            if version >= 10 and 'context09_network_history' not in tables:raise PersonalError(ErrorCode.INVALID_SCHEMA)
            if version >= 9 and not {'policy09_heads','context09_commands','context09_sources','context09_corpora','context09_plans','context09_jobs','model_quality09'} <= tables:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            if version >= 8 and not {'task08_builtins','task08_previews','task08_work','task08_actions','task08_attachment_names'} <= tables:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            if version >= 5 and not {'runtime07_operations', 'runtime07_events', 'runtime07_slot',
                                     'runtime07_plans', 'runtime07_evidence'} <= tables:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            if version >= 4 and not {
                "model_catalogs", "model_catalog_current", "model_technical", "model_download_policy",
                "model_download_plans", "model_download_operations", "model_download_commands",
                "model_download_events", "model_transfers", "model_interests", "model_cache",
                "model_installations", "model_byte_refs", "model_file_tombstones", "model_network_debits", "model_file_commands", "model_publications",
            } <= tables:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            if tuple(rows[0]) != (self.installation_id, self.project_id, self.owner_id):
                raise PersonalError(ErrorCode.IDENTITY_MISMATCH)
        return int(version)

    @staticmethod
    def _storage_error(exc: BaseException) -> PersonalError:
        if isinstance(exc, sqlite3.OperationalError) and (getattr(exc, "sqlite_errorcode", 0) & 0xFF) in (
            sqlite3.SQLITE_BUSY,
            sqlite3.SQLITE_LOCKED,
        ):
            return PersonalError(ErrorCode.STORAGE_BUSY)
        return PersonalError(ErrorCode.STORAGE_IO)

    def _hit(self, point: str) -> None:
        try:
            self.fault(point)
        except OSError as exc:
            raise self._storage_error(exc) from None

    def _assert_root(self) -> None:
        info = self.home.lstat()
        if (info.st_dev, info.st_ino) != (self._root_stat.st_dev, self._root_stat.st_ino) or not stat.S_ISDIR(
            info.st_mode
        ):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        if self._blob_fd >= 0:
            info = os.stat("blobs", dir_fd=self._root_fd, follow_symlinks=False)
            if (info.st_dev, info.st_ino) != (self._blob_stat.st_dev, self._blob_stat.st_ino):
                raise PersonalError(ErrorCode.SCOPE_DENIED)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            if self._closed:
                raise PersonalError(ErrorCode.STORAGE_IO)
            guard = nullcontext() if self._bootstrapping else bootstrap_lock(self._root_fd, self._busy_timeout_ms)
            try:
                with guard:
                    self._assert_root()
                    self._conn.execute("BEGIN IMMEDIATE")
                    try:
                        yield self._conn
                        capture=getattr(self,"telemetry_capture",None)
                        if capture is not None:capture(self._conn)
                        self._hit("before_commit")
                        self._conn.execute("COMMIT")
                    finally:
                        if self._conn.in_transaction:
                            self._conn.execute("ROLLBACK")
                    self._hit("after_commit")
            except (sqlite3.Error, OSError) as exc:
                raise self._storage_error(exc) from None
        committed=getattr(self,"telemetry_committed",None)
        if committed is not None:committed()

    def close(self) -> None:
        if not self._closed:
            self._conn.close()
            self._closed = True
        for name in ("_blob_fd", "_root_fd"):
            fd = getattr(self, name, -1)
            if fd >= 0:
                os.close(fd)
                setattr(self, name, -1)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def health(self) -> dict[str, Any]:
        with self.transaction() as conn:
            return {
                "schema_version": conn.execute("PRAGMA user_version").fetchone()[0],
                "journal_mode": conn.execute("PRAGMA journal_mode").fetchone()[0],
                "foreign_keys": conn.execute("PRAGMA foreign_keys").fetchone()[0],
                "synchronous": conn.execute("PRAGMA synchronous").fetchone()[0],
                "foreign_key_check": [tuple(r) for r in conn.execute("PRAGMA foreign_key_check")],
                "integrity_check": conn.execute("PRAGMA integrity_check").fetchone()[0],
            }
