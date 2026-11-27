"""Bounded opaque blobs, explicit publication recovery and serialized retention."""

from __future__ import annotations

import csv
import hashlib
import io
import os
import sqlite3
import stat
from collections.abc import Iterable
from pathlib import Path
from typing import Any, BinaryIO

from .database import Database
from .errors import ErrorCode, PersonalError
from .validation import FILE_BYTES, loads, new_id, utc_now, validate

MEDIA_TYPES = {"text/plain", "text/csv", "application/json"}


class FileStore(Database):
    def _reserve(self, size: int) -> None:
        info = os.fstatvfs(self._blob_fd)
        if info.f_bavail * info.f_frsize - size < self.reserve_bytes:
            raise PersonalError(ErrorCode.STORAGE_RESERVE)

    def _file_bytes(self, name: str, limit: int = FILE_BYTES) -> bytes:
        self._assert_root()
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self._blob_fd)
        try:
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > limit:
                raise PersonalError(ErrorCode.ARTIFACT_UNAVAILABLE)
            chunks: list[bytes] = []
            size = 0
            while chunk := os.read(fd, 65536):
                size += len(chunk)
                if size > limit:
                    raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
                chunks.append(chunk)
            after = os.fstat(fd)
            linked = os.stat(name, dir_fd=self._blob_fd, follow_symlinks=False)
            if (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
                raise PersonalError(ErrorCode.ARTIFACT_UNAVAILABLE)
            if (linked.st_dev, linked.st_ino, linked.st_nlink) != (before.st_dev, before.st_ino, 1):
                raise PersonalError(ErrorCode.ARTIFACT_UNAVAILABLE)
            return b"".join(chunks)
        finally:
            os.close(fd)

    @staticmethod
    def _content(raw: bytes, media_type: str) -> None:
        try:
            text = raw.decode("utf-8", errors="strict")
            if media_type == "application/json":
                loads(raw, max_bytes=FILE_BYTES)
            elif media_type == "text/csv":
                for index, _ in enumerate(csv.reader(io.StringIO(text), strict=True), 1):
                    if index > 100000:
                        raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        except (UnicodeError, csv.Error):
            raise PersonalError(ErrorCode.UNSUPPORTED_FORMAT) from None

    def _verified(self, row: sqlite3.Row) -> bytes:
        raw = self._file_bytes(row["id"])
        if len(raw) != row["bytes"] or hashlib.sha256(raw).hexdigest() != row["expected_hash"]:
            raise PersonalError(ErrorCode.ARTIFACT_UNAVAILABLE)
        self._content(raw, row["media_type"])
        return raw

    def _artifact(self, conn: sqlite3.Connection, artifact_id: str, *, ready: bool = True) -> dict[str, Any]:
        validate("personal_id", artifact_id)
        row = conn.execute("SELECT * FROM artifacts WHERE id=? AND owner=?", (artifact_id, self.owner_id)).fetchone()
        if row is None:
            raise PersonalError(ErrorCode.MISSING_ENTITY)
        if row["state"] == "expired":
            raise PersonalError(ErrorCode.ARTIFACT_EXPIRED)
        if ready:
            if row["state"] != "ready":
                raise PersonalError(ErrorCode.ARTIFACT_UNAVAILABLE)
            try:
                self._verified(row)
            except OSError:
                raise PersonalError(ErrorCode.ARTIFACT_UNAVAILABLE) from None
        return {
            "id": row["id"],
            "sha256": row["expected_hash"],
            "bytes": row["bytes"],
            "media_type": row["media_type"],
            "state": row["state"],
            "scope": row["scope"],
        }

    def artifact(self, artifact_id: str) -> dict[str, Any]:
        with self.transaction() as conn:
            return self._artifact(conn, artifact_id)

    def read_artifact(self, artifact_id: str) -> bytes:
        with self.transaction() as conn:
            self._artifact(conn, artifact_id)
            return self._verified(conn.execute("SELECT * FROM artifacts WHERE id=?", (artifact_id,)).fetchone())

    def _pin(self, conn: sqlite3.Connection, artifact_id: str, kind: str, root_id: str) -> None:
        self._artifact(conn, artifact_id)
        conn.execute("INSERT OR IGNORE INTO artifact_roots VALUES(?,?,?)", (artifact_id, kind, root_id))

    def upload(
        self,
        stream: BinaryIO,
        *,
        sha256: str,
        size: int,
        media_type: str,
        scope: str = "selected_input",
        task_id: str | None = None,
    ) -> dict[str, Any]:
        validate("artifact_pin", {"id": new_id(), "sha256": sha256})
        if type(size) is not int or size < 0 or size > FILE_BYTES:
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        if not isinstance(media_type, str) or media_type not in MEDIA_TYPES:
            raise PersonalError(ErrorCode.UNSUPPORTED_FORMAT)
        if (
            not isinstance(scope, str)
            or scope not in {"selected_input", "task_output"}
            or (scope == "task_output") != (task_id is not None)
        ):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        artifact_id = new_id()
        with self.transaction() as conn:
            self._reserve(size)
            if task_id is not None:
                validate("personal_id", task_id)
                if not conn.execute("SELECT 1 FROM tasks WHERE id=?", (task_id,)).fetchone():
                    raise PersonalError(ErrorCode.MISSING_ENTITY)
            conn.execute(
                "INSERT INTO artifacts VALUES(?,?,?,?,?,?,?,?)",
                (
                    artifact_id,
                    self.owner_id,
                    sha256,
                    size,
                    media_type,
                    scope,
                    "preparing",
                    utc_now(),
                ),
            )
            if task_id is not None:
                # Persist provenance with intent, before the separate file/DB
                # publication transaction: recovery can retain the owner pin.
                conn.execute("INSERT INTO artifact_roots VALUES(?,?,?)", (artifact_id, "task_output", task_id))
            # Preparing row itself is a recovery root; no ready ref exists yet.
        self._hit("upload_intent_committed")
        temp_name = artifact_id + ".part"
        with self.transaction() as conn:
            state = conn.execute("SELECT state FROM artifacts WHERE id=?", (artifact_id,)).fetchone()[0]
            if state != "preparing":
                raise PersonalError(ErrorCode.ARTIFACT_UNAVAILABLE)
            self._reserve(size)
            fd = os.open(temp_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self._blob_fd)
            try:
                actual_hash = hashlib.sha256()
                actual_size = 0
                while True:
                    chunk = stream.read(min(65536, size - actual_size + 1))
                    if not isinstance(chunk, bytes):
                        raise PersonalError(ErrorCode.INVALID_SCHEMA)
                    if not chunk:
                        break
                    actual_size += len(chunk)
                    if actual_size > size:
                        raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
                    actual_hash.update(chunk)
                    view = memoryview(chunk)
                    while view:
                        written = os.write(fd, view)
                        if not written:
                            raise OSError("short write")
                        view = view[written:]
                    self._hit("upload_chunk")
                if actual_size != size or actual_hash.hexdigest() != sha256:
                    raise PersonalError(ErrorCode.ARTIFACT_UNAVAILABLE)
                os.fsync(fd)
            finally:
                os.close(fd)
            self._content(self._file_bytes(temp_name), media_type)
            self._hit("before_file_publication")
            # Destination is a fresh UUID; publication never replaces a foreign name.
            if artifact_id in os.listdir(self._blob_fd):
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            os.rename(temp_name, artifact_id, src_dir_fd=self._blob_fd, dst_dir_fd=self._blob_fd)
            os.fsync(self._blob_fd)
            self._hit("after_file_publication")
            conn.execute("UPDATE artifacts SET state='ready' WHERE id=?", (artifact_id,))
            if task_id is not None:
                self._pin(conn, artifact_id, "task_output", task_id)
            self._hit("before_file_reference_commit")
        self._hit("after_file_reference_commit")
        return self.artifact(artifact_id)

    def import_file(self, source: Path, *, media_type: str) -> dict[str, Any]:
        """Explicit selected source only. Never store its path or mutate it."""
        try:
            fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                before = os.fstat(stream.fileno())
                if not stat.S_ISREG(before.st_mode):
                    raise PersonalError(ErrorCode.ARTIFACT_UNAVAILABLE)
                if before.st_nlink != 1 or before.st_size > FILE_BYTES:
                    raise PersonalError(ErrorCode.SCOPE_DENIED)
                hasher = hashlib.sha256()
                size = 0
                while chunk := stream.read(65536):
                    size += len(chunk)
                    if size > before.st_size or size > FILE_BYTES:
                        raise PersonalError(ErrorCode.ARTIFACT_UNAVAILABLE)
                    hasher.update(chunk)
                after = os.fstat(stream.fileno())
                linked = os.stat(source, follow_symlinks=False)
                if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or (
                    linked.st_dev,
                    linked.st_ino,
                    linked.st_nlink,
                ) != (before.st_dev, before.st_ino, 1):
                    raise PersonalError(ErrorCode.ARTIFACT_UNAVAILABLE)
                stream.seek(0)
                return self.upload(stream, sha256=hasher.hexdigest(), size=before.st_size, media_type=media_type)
        except OSError:
            raise PersonalError(ErrorCode.ARTIFACT_UNAVAILABLE) from None

    def gc_preview(self, artifact_id: str) -> dict[str, Any]:
        with self.transaction() as conn:
            return self._preview(conn, artifact_id)

    def _preview(self, conn: sqlite3.Connection, artifact_id: str) -> dict[str, Any]:
        validate("personal_id", artifact_id)
        row = conn.execute("SELECT state,bytes FROM artifacts WHERE id=?", (artifact_id,)).fetchone()
        if row is None:
            raise PersonalError(ErrorCode.MISSING_ENTITY)
        blockers = [
            dict(r)
            for r in conn.execute(
                "SELECT kind,root_id FROM artifact_roots WHERE artifact_id=? ORDER BY kind,root_id", (artifact_id,)
            )
        ]
        if row["state"] == "preparing":
            blockers.append({"kind": "upload", "root_id": artifact_id})
        return {"id": artifact_id, "state": row["state"], "bytes": row["bytes"], "blockers": blockers}

    def expire_artifact(self, artifact_id: str) -> dict[str, Any]:
        with self.transaction() as conn:
            preview = self._preview(conn, artifact_id)
            if preview["blockers"]:
                raise PersonalError(ErrorCode.HOLD_ACTIVE)
            self._hit("gc_checked")
            conn.execute("UPDATE artifacts SET state='expired' WHERE id=?", (artifact_id,))
        self._hit("gc_tombstone_committed")
        self._unlink(artifact_id)
        self._unlink(artifact_id + ".part")
        return {"id": artifact_id, "state": "expired", "bytes": preview["bytes"]}

    def _unlink(self, name: str) -> None:
        self._assert_root()
        try:
            # unlink of the controlled name never follows symlink or hardlink targets.
            os.unlink(name, dir_fd=self._blob_fd)
            os.fsync(self._blob_fd)
        except FileNotFoundError:
            pass
        except OSError:
            raise PersonalError(ErrorCode.STORAGE_IO) from None

    def recover_files(self) -> dict[str, int]:
        """Explicit quiescent recovery. Never creates Tasks/grants/admissions."""
        result = {"adopted": 0, "errors": 0, "removed": 0}
        with self.transaction() as conn:
            rows = list(conn.execute("SELECT * FROM artifacts"))
            known = {r["id"] for r in rows}
            for row in rows:
                if row["state"] in {"ready", "preparing"}:
                    try:
                        self._verified(row)
                    except (OSError, PersonalError):
                        conn.execute("UPDATE artifacts SET state='error' WHERE id=?", (row["id"],))
                        result["errors"] += 1
                    else:
                        if row["state"] == "preparing":
                            conn.execute("UPDATE artifacts SET state='ready' WHERE id=?", (row["id"],))
                            result["adopted"] += 1
            # Only owned blob namespace entries; no traversal or external paths.
            states = {r["id"]: r["state"] for r in conn.execute("SELECT id,state FROM artifacts")}
            for name in os.listdir(self._blob_fd):
                pinned = conn.execute("SELECT 1 FROM artifact_roots WHERE artifact_id=? LIMIT 1", (name,)).fetchone()
                if name not in known or states.get(name) == "expired" or (states.get(name) == "error" and not pinned):
                    self._unlink(name)
                    result["removed"] += 1
        return result

    def _replace_roots(self, conn: sqlite3.Connection, kind: str, root_id: str, artifact_ids: Iterable[str]) -> None:
        conn.execute("DELETE FROM artifact_roots WHERE kind=? AND root_id=?", (kind, root_id))
        for artifact_id in artifact_ids:
            self._pin(conn, artifact_id, kind, root_id)
