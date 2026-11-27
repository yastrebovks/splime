"""Exclusive new owned roots, anchored directory FDs, positive inode cleanup."""

from __future__ import annotations

import os
import fcntl
import stat
import uuid
import json
import sqlite3
from pathlib import Path
from typing import Any, Callable

from .core import require
from .fd_lifecycle import append_cleanup, cleanup_record, close_owned, close_resource, owned_fd


def bounded_names(fd: int, cap: int) -> list[str]:
    result: list[str] = []
    entries = os.scandir(fd)
    primary = None
    try:
        for item in entries:
            require(len(result) < cap, "DIRECTORY_ENTRY_LIMIT")
            result.append(item.name)
    except BaseException as error:
        primary = error
        raise
    finally:
        close_resource(entries.close, primary=primary, handle="scandir")
    return result


def anchor(path: Path) -> int:
    require(path.is_absolute(), "ABSOLUTE_ROOT_REQUIRED")
    try:
        fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    except OSError as error:
        error.end_unknown = False  # Proven no descriptor was returned.
        raise
    try:
        for part in path.parts[1:]:
            require(part not in (".", ".."), "UNSAFE_ROOT")
            try:
                other = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except OSError as error:
                error.end_unknown = False  # Remaining parent is still tracked below.
                raise
            parent, fd = fd, other  # Track child before consuming parent ownership.
            close_owned(parent, handle="anchor-parent")
        return fd
    except BaseException as primary:
        close_owned(fd, primary=primary, handle="anchor-child")
        raise


class Workspace:
    def __init__(
        self,
        parent: Path,
        *,
        allow_existing: bool = False,
        name: str | None = None,
        bind: Callable[[str, tuple[int, int]], None] | None = None,
        checkpoint: Callable[[], None] = lambda: None,
        before_publish: Callable[[Workspace, bytes], None] | None = None,
        end_unknown: Callable[[], None] = lambda: None,
    ) -> None:
        self.end_unknown = end_unknown
        self.close_unknown = False
        self.parent = self.fd = self.lock = -1
        self.created: dict[str, tuple[int, int]] = {}
        try:
            self.parent = anchor(parent)
            require(
                name is None
                or (
                    len(name) == 36
                    and name.startswith("job-")
                    and all(c in "0123456789abcdef" for c in name[4:])
                ),
                "JOB_NAME",
            )
            self.name = name or "job-" + uuid.uuid4().hex
            self.checkpoint = checkpoint
            self.before_publish = before_publish
            self.lock = os.open(
                ".research06.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=self.parent
            )
            s = os.fstat(self.lock)
            require(
                stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_uid == os.getuid(), "UNSAFE_ROOT_LOCK"
            )
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            names = bounded_names(self.parent, 7)
            previous = [n for n in names if n != ".research06.lock"]
            require(
                (not previous or allow_existing)
                and len(previous) < 6
                and all(n.startswith("job-") and len(n) == 36 for n in previous),
                "RETAINED_TREE_REQUIRES_EXPLICIT_CLEANUP",
            )
            self.previous_logical = self.previous_allocated = 0
            regular_total = members = archive_trees = 0
            for prior in previous:
                pfd = os.open(prior, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.parent)
                with self._reader(pfd):
                    entries = bounded_names(pfd, 513)
                    require("result.json" in entries, "STALE_UNPUBLISHED_JOB")
                    for name in entries:
                        s = os.stat(name, dir_fd=pfd, follow_symlinks=False)
                        require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1, "UNSAFE_PRIOR_OBJECT")
                        if name == "result.json":
                            require(s.st_size <= 1048576, "PRIOR_MANIFEST_LIMIT")
                        else:
                            require(
                                name.startswith("member-")
                                and len(name) == 11
                                and name[7:].isdigit()
                                and s.st_size <= 268435456,
                                "UNKNOWN_PRIOR_OBJECT",
                            )
                            members += 1
                            regular_total += s.st_size
                        self.previous_logical += s.st_size
                        self.previous_allocated += s.st_blocks * 512
                    report_fd = os.open("result.json", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=pfd)
                    with self._reader(report_fd):
                        b = bytearray()
                        while len(b) < 1048576:
                            part = os.read(report_fd, min(65536, 1048576 - len(b)))
                            if not part:
                                break
                            b.extend(part)
                        require(os.read(report_fd, 1) == b"", "PRIOR_MANIFEST_LIMIT")
                    try:
                        report = json.loads(b)
                        require(
                            type(report) is dict
                            and report.get("format_version") == "splime-research06/1"
                            and report.get("kind") in ("archive", "gguf")
                            and report.get("profile_complete") is False,
                            "UNKNOWN_PRIOR_MANIFEST",
                        )
                    except (ValueError, UnicodeError, RecursionError):
                        require(False, "UNKNOWN_PRIOR_MANIFEST")
                    archive_trees += int(report["kind"] == "archive")
                    require(
                        members <= 512 and regular_total <= 268435456 and archive_trees <= 1,
                        "PRIOR_TREE_BUDGET",
                    )
            os.mkdir(self.name, 0o700, dir_fd=self.parent)
            self.fd = os.open(self.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.parent)
            s = os.fstat(self.fd)
            self.inode = (s.st_dev, s.st_ino)
            if bind is not None:
                bind(self.name, self.inode)  # Intent existed before mkdir; binding before writes.
            os.fsync(self.parent)
        except BaseException as primary:
            failures = self._close_handles()
            if failures:
                primary.end_unknown = True
                append_cleanup(primary, failures)
            if not hasattr(primary, "end_unknown"):
                primary.end_unknown = False  # Every constructor-owned FD closed.
            if primary.end_unknown:
                self._unknown()
            raise

    def _reader(self, fd):
        return owned_fd(fd, end_unknown=self._unknown)

    def _unknown(self):
        self.close_unknown = True
        self.end_unknown()

    def valid(self) -> None:
        self.checkpoint()
        s = os.stat(self.name, dir_fd=self.parent, follow_symlinks=False)
        require(stat.S_ISDIR(s.st_mode) and (s.st_dev, s.st_ino) == self.inode, "OWNED_ROOT_CHANGED")

    def write(self, name: str, data: bytes) -> None:
        self.valid()
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self.fd)
        with self._reader(fd):
            s = os.fstat(fd)
            self.created[name] = (s.st_dev, s.st_ino)
            p = 0
            while p < len(data):
                self.valid()
                n = os.write(fd, data[p : p + 65536])
                require(n > 0, "SHORT_WRITE")
                p += n
            os.fsync(fd)

    def usage(self) -> dict[str, int]:
        logical = allocated = 0
        for name, inode in self.created.items():
            try:
                s = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            require(
                stat.S_ISREG(s.st_mode) and (s.st_dev, s.st_ino) == inode and s.st_nlink == 1,
                "OWNED_OBJECT_CHANGED",
            )
            logical += s.st_size
            allocated += s.st_blocks * 512
        return {"retained_logical_bytes": logical, "retained_allocated_bytes": allocated}

    def cleanup(self) -> None:
        self.valid()
        for name, inode in self.created.items():
            try:
                s = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            require(
                stat.S_ISREG(s.st_mode) and (s.st_dev, s.st_ino) == inode and s.st_nlink == 1,
                "CLEANUP_OWNERSHIP_UNKNOWN",
            )
            os.unlink(name, dir_fd=self.fd)
        # No recursive deletion or following unregistered objects.
        os.rmdir(self.name, dir_fd=self.parent)
        os.fsync(self.parent)

    def close(self) -> None:
        failures = self._close_handles()
        if failures:
            error = OSError(failures[0]["errno"], "Workspace handle end unknown")
            error.end_unknown = True
            error.cleanup_failures = failures
            raise error
        if self.close_unknown:
            from .core import Refusal

            error = Refusal("WORKSPACE_END_UNKNOWN", blocked=True)
            error.end_unknown = True
            raise error

    def _close_handles(self) -> list[dict[str, Any]]:
        failures = []
        for name in ("fd", "lock", "parent"):
            fd = getattr(self, name)
            if fd < 0:
                continue
            setattr(self, name, -1)  # Consume once even if close's outcome is unknown.
            try:
                close_owned(fd, end_unknown=self._unknown, handle=name)
            except OSError as error:
                failures.append(cleanup_record(error, name))
        return failures

    def publish(self, payload: bytes) -> None:
        if self.before_publish is not None:
            self.before_publish(self, payload)
        self.write("manifest.tmp", payload)
        self.valid()
        os.fsync(self.fd)
        # Atomic, no-overwrite publication of fully fsynced data. No partial result.json.
        os.link("manifest.tmp", "result.json", src_dir_fd=self.fd, dst_dir_fd=self.fd, follow_symlinks=False)
        self.created["result.json"] = self.created["manifest.tmp"]
        os.unlink("manifest.tmp", dir_fd=self.fd)
        del self.created["manifest.tmp"]
        os.fsync(self.fd)
        os.fsync(self.parent)


def failure_dict(e: BaseException) -> dict[str, Any]:
    from .core import Refusal

    if isinstance(e, Refusal):
        result = {"code": e.code, "detail": e.detail[:1024], "blocked": e.blocked}
    elif isinstance(e, OSError):
        result = {"code": "FILESYSTEM_IO", "detail": str(e.errno), "blocked": False}
    else:
        # Callback/SQLite errors are reachable in bind/before_publish. Never
        # rethrow a primary while serializing it, nor expose SQL/message/traceback.
        kind = type(e).__name__[:32]
        result = {
            "code": kind.upper() if isinstance(e, sqlite3.Error) else "CALLBACK_ERROR",
            "detail": json.dumps(dict(primary_type=kind), separators=(",", ":")),
            "blocked": False,
        }
    failures = getattr(e, "cleanup_failures", [])
    if failures:
        # Existing result-v1 fields only. At most eight independent close errors
        # on these finite FD scopes; preserve every one in the bounded detail.
        require(len(failures) <= 8, "DIAGNOSTIC_BOUND", blocked=True)
        detail = dict(
            primary_detail=result["detail"][:32],
            primary_errno=getattr(e, "errno", None),
            cleanup_failures=failures,
        )
        if not isinstance(e, (Refusal, OSError)):
            detail["primary_type"] = type(e).__name__[:32]
        result["detail"] = json.dumps(
            detail,
            ensure_ascii=True,
            separators=(",", ":"),
        )
        require(len(result["detail"]) <= 1024, "DIAGNOSTIC_BOUND", blocked=True)
    return result
