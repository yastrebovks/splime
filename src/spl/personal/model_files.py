"""Opaque, anchored, bounded regular files; never extracts or executes artifacts."""

from __future__ import annotations

import hashlib
from contextlib import contextmanager
import os
from pathlib import Path
import re
import shutil
import stat
import time
from typing import Any

from .model_catalog import ModelError, bundle_digest
from .validation import canonical


def verification_seconds(size: int, *, minimum: int = 3) -> int:
    """Finite hashing allowance for local artifacts, never a readiness claim.

    Preserve the small-file allowance; larger files get one second per256MiB
    up to the existing60second full-file verification ceiling. Explicit caller
    deadlines remain authoritative and are never enlarged by verified().
    """
    return min(60, max(minimum, (size + (256 << 20) - 1) // (256 << 20)))


class ModelFiles:
    def storage_bytes(self, *, reservations: dict[str, int] | None = None) -> int:
        """Account files and reserved growth from the same size observation.

        Reading a partial's size again after summing it can undercharge a
        concurrent append. Keep its observed size with the total instead.
        """
        self.check()
        total = 0
        partials = {}
        for area in ("bytes", "staging"):
            for name in os.listdir(self.fds[area]):
                try:
                    info = os.stat(name, dir_fd=self.fds[area], follow_symlinks=False)
                except FileNotFoundError:
                    # A transfer may atomically publish a staging file. Its
                    # full reservation still covers the destination growth.
                    continue
                if not stat.S_ISREG(info.st_mode):
                    raise ModelError("path_denied")
                total += info.st_size
                if area == "staging":
                    partials[name] = info.st_size
        total += sum(max(0, size - partials.get(sha, 0)) for sha, size in (reservations or {}).items())
        return total

    def __init__(self, root: Path):
        self.unknown_handles: list[Any] = []
        self.io_errors: list[dict[str, Any]] = []
        self.fds: dict[str, int] = {}
        self.root_fd: int | None = None
        self.root = root
        root.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            self.root_info = os.fstat(self.root_fd)
            for name in ("staging", "bytes", "bundles"):
                try:
                    os.mkdir(name, 0o700, dir_fd=self.root_fd)
                except FileExistsError:
                    pass
                self.fds[name] = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.root_fd)
            self.inodes = {k: os.fstat(fd) for k, fd in self.fds.items()}
        except BaseException as primary:
            self.error(primary, "anchors_open")
            try:
                self.close()
            except BaseException as cleanup:
                raise primary from cleanup
            raise

    def error(self, exc: BaseException, phase: str) -> None:
        self.io_errors.append(
            {
                "phase": phase,
                "type": type(exc).__name__,
                "code": getattr(exc, "code", "file_io"),
                "errno": getattr(exc, "errno", None),
            }
        )

    def close_fd(self, fd: int) -> None:
        if any(isinstance(h, dict) and h.get("fd") == fd for h in self.unknown_handles):
            raise ModelError("file_io_unknown")  # Never blindly retry ambiguous close.
        try:
            os.close(fd)
        except BaseException as exc:
            self.unknown_handles.append({"kind": "owned_fd_close_unknown", "fd": fd})
            self.error(exc, "file_close")
            raise ModelError("file_io_unknown") from exc

    @contextmanager
    def opened(self, area: str, name: str, flags: int):
        fd = self.open(area, name, flags)
        primary = None
        try:
            yield fd
        except BaseException as exc:
            primary = exc
            self.error(exc, "file_use")
            raise
        finally:
            try:
                self.close_fd(fd)
            except BaseException as cleanup:
                if primary is not None:
                    raise cleanup from primary
                raise

    def check(self) -> None:
        info = self.root.lstat()
        if (info.st_dev, info.st_ino) != (self.root_info.st_dev, self.root_info.st_ino):
            raise ModelError("path_denied")
        for name, info in self.inodes.items():
            current = os.stat(name, dir_fd=self.root_fd, follow_symlinks=False)
            if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino):
                raise ModelError("path_denied")

    def open(self, area: str, name: str, flags: int) -> int:
        if self.unknown_handles:
            raise ModelError("file_io_unknown")
        self.check()
        if area not in self.fds or not re.fullmatch("[0-9a-f]{64}", name):
            raise ModelError("path_denied")
        fd = os.open(name, flags | os.O_NONBLOCK | os.O_NOFOLLOW, 0o600, dir_fd=self.fds[area])
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
                raise ModelError("path_denied")
        except BaseException as primary:
            self.error(primary, "file_open_validation")
            try:
                self.close_fd(fd)
            except BaseException as cleanup:
                raise primary from cleanup
            raise
        return fd

    def verified(self, artifact: dict[str, Any], *, area: str = "bytes", seconds: float | None = None) -> bool:
        if seconds is None:
            seconds = verification_seconds(artifact["bytes"])
        deadline = time.monotonic() + seconds
        try:
            with self.opened(area, artifact["sha256"], os.O_RDONLY) as fd:
                info = os.fstat(fd)
                if info.st_size != artifact["bytes"]:
                    return False
                hashed = hashlib.sha256()
                remaining = artifact["bytes"]
                while remaining:
                    if time.monotonic() > deadline:
                        raise ModelError("file_verification_timeout")
                    chunk = os.read(fd, min(65536, remaining))
                    if not chunk:
                        return False
                    hashed.update(chunk)
                    remaining -= len(chunk)
                after = os.fstat(fd)
                named = os.stat(artifact["sha256"], dir_fd=self.fds[area], follow_symlinks=False)
                valid = (
                    (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                    == (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)
                    and (named.st_dev, named.st_ino, named.st_nlink) == (info.st_dev, info.st_ino, 1)
                    and hashed.hexdigest() == artifact["sha256"]
                )
            # Observe the complete hash/identity/owned-close result before
            # accepting it. A late final read/hash/stat/close is still late.
            if time.monotonic() > deadline:
                raise ModelError("file_verification_timeout")
            return valid
        except FileNotFoundError:
            return False

    def free(self, needed: int, reserve: int) -> None:
        self.check()
        if needed < 0 or shutil.disk_usage(self.root).free - reserve < needed:
            raise ModelError("disk_reserve")

    def promote(self, artifact: dict[str, Any]) -> None:
        if not self.verified(artifact, area="staging", seconds=60):
            raise ModelError("artifact_hash_mismatch")
        # An existing destination must be an owned regular single-link file.
        try:
            with self.opened("bytes", artifact["sha256"], os.O_RDONLY):
                pass
        except FileNotFoundError:
            pass
        self.check()
        os.replace(artifact["sha256"], artifact["sha256"], src_dir_fd=self.fds["staging"], dst_dir_fd=self.fds["bytes"])
        os.fsync(self.fds["bytes"])
        os.fsync(self.fds["staging"])

    def publish_bundle(self, technical: dict[str, Any], hit: Any) -> None:
        for artifact in technical["files"]:
            if not self.verified(artifact, seconds=60):
                raise ModelError("artifact_hash_mismatch")
        from .model_facts import verify_embedded

        verify_embedded(self, technical)
        expected = technical["bundle_sha256"]
        if expected != bundle_digest(technical["files"]):
            raise ModelError("bundle_digest_invalid")
        raw = canonical(
            sorted(
                [{k: f[k] for k in ("name", "roles", "sha256", "bytes", "format")} for f in technical["files"]],
                key=lambda f: f["name"],
            )
        )
        if hashlib.sha256(raw).hexdigest() != expected:
            raise ModelError("bundle_digest_invalid")
        # Same-dir staging+rename: never publishes a partial manifest.
        temporary = hashlib.sha256((expected + "-publish").encode()).hexdigest()
        with self.opened("bundles", temporary, os.O_CREAT | os.O_TRUNC | os.O_WRONLY) as fd:
            if os.write(fd, raw) != len(raw):
                raise ModelError("file_io")
            os.fsync(fd)
        hit("model_before_bundle_rename")
        self.check()
        os.replace(temporary, expected, src_dir_fd=self.fds["bundles"], dst_dir_fd=self.fds["bundles"])
        os.fsync(self.fds["bundles"])
        hit("model_after_bundle_rename")

    def unlink(self, area: str, sha: str) -> None:
        try:
            with self.opened(area, sha, os.O_RDONLY):
                pass
        except FileNotFoundError:
            return
        self.check()
        os.unlink(sha, dir_fd=self.fds[area])
        os.fsync(self.fds[area])

    def close(self) -> None:
        if self.unknown_handles:
            raise ModelError("file_io_unknown")
        primary = None
        descriptors = list(self.fds.values())
        self.fds.clear()
        if self.root_fd is not None:
            descriptors.append(self.root_fd)
            self.root_fd = None
        for fd in descriptors:
            try:
                self.close_fd(fd)
            except BaseException as exc:
                if primary is None:
                    primary = exc
        if primary is not None:
            raise primary
