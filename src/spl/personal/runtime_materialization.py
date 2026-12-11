"""Runtime staging ownership over the existing ModelManager guard/Host I/O ledger."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import stat
from typing import Any, BinaryIO, Callable, cast

from spl.daemon import host_file_io
from .model_catalog import ModelError

DIRECTORY_ALLOWANCE = 65536


def fact(exc: BaseException, phase: str) -> dict[str, Any]:
    return {
        "phase": phase,
        "type": type(exc).__name__[:80],
        "errno": getattr(exc, "errno", None),
        "code": str(getattr(exc, "code", "runtime_materialization_failed"))[:120],
    }


class RuntimeMaterialization:
    def __init__(self, models: Any, scope: str):
        self.models, self.host, self.guard = models, models.host, models.guard
        self.scope = scope
        self.records: dict[str, dict[str, Any]] = {}
        # A failed close is never retried, nor may GC discard an ambiguous writer.
        self.handles: dict[str, list[Any]] = {}
        self.closed: set[str] = set()

    def key(self, op: str) -> str:
        return self.scope + ":copy:" + op

    def directory(self, op: str) -> Path:
        return cast(Path, self.models.store.home / "runtime07" / op)

    def reserve(self, op: str, amount: int, names: list[str] | None = None) -> None:
        self.host.require_boundary("runtime_materialization.reserve")
        host_file_io.begin(self.host, self.guard, self.key(op), amount)
        self.records[op] = {
            "copy_io": "not_started",
            "disk_reserved_bytes": amount,
            "retained_bytes": 0,
            "primary": None,
            "cleanup": [],
            "files": names or ["llama-server"],
        }
        self.closed.add(op)  # No handles yet; constructor failure is known no-start.

    def copy(self, op: str, artifact: dict[str, Any], executable: Path) -> None:
        self.host.require_boundary("runtime_materialization.copy")
        record = self.records[op]
        if executable.name not in record["files"]:
            if (
                len(record["files"]) >= 17
                or executable.name != artifact["name"]
                or executable.name in {".", "..", "tmp"}
            ):
                raise ModelError("runtime_staging_scope_changed")
            record["files"].append(executable.name)
        primary: BaseException | None = None
        reader: int | None = None
        writer: BinaryIO | None = None
        unknown = []
        self.closed.discard(op)
        try:
            reader = self.models.files.open("bytes", artifact["sha256"], os.O_RDONLY)
            writer = executable.open("xb")
            h = hashlib.sha256()
            count = 0
            while chunk := os.read(reader, 65536):
                count += len(chunk)
                if count > artifact["bytes"]:
                    raise ModelError("verified_bundle_unavailable")
                h.update(chunk)
                writer.write(chunk)
            writer.flush()
            os.fsync(writer.fileno())
            if count != artifact["bytes"] or h.hexdigest() != artifact["sha256"]:
                raise ModelError("verified_bundle_unavailable")
        except BaseException as exc:
            primary = exc
            record["primary"] = fact(exc, "copy")
        finally:
            # Independent closes: a failure on one side never skips the other.
            closers: list[tuple[str, Any, Callable[[], Any]]] = []
            if writer is not None:
                closers.append(("writer_close", writer, writer.close))
            if reader is not None:
                fd = reader
                closers.append(("reader_close", fd, lambda: self.models.files.close_fd(fd)))
            for name, handle, close in closers:
                try:
                    close()
                except BaseException as exc:
                    unknown.append(handle)
                    record["cleanup"].append(fact(exc, name))
            unknown.extend(self.models.files.unknown_handles)
            record["copy_io"] = "unknown" if unknown else "ended"
            try:
                record["retained_bytes"] = sum(
                    (executable.parent / n).stat().st_size for n in record["files"] if (executable.parent / n).exists()
                )
            except OSError as exc:
                record["retained_bytes"] = record["disk_reserved_bytes"]
                record["cleanup"].append(fact(exc, "staging_stat"))
            if unknown:
                self.handles[op] = unknown
            else:
                self.closed.add(op)
        if primary is not None or unknown:
            raise ModelError("runtime_file_io_unknown" if unknown else "runtime_materialization_failed") from primary

    def io_ended(self, op: str) -> bool:
        if self.models.files.unknown_handles:
            return False
        if op in self.handles:
            return False
        if op in self.closed:
            return True
        row = host_file_io.lookup(self.host, self.guard, self.key(op))
        return row is None or row["state"] in {"ended", "retained"}

    def retain_closed_runtime(self, op: str) -> None:
        if (
            op not in self.closed
            or not self.io_ended(op)
            or not host_file_io.retain_runtime(self.host, self.guard, self.key(op), handles_closed=True)
        ):
            raise ModelError("runtime_file_io_unknown")
        self.records[op]["copy_io"] = "ended"
        self.records[op]["staging"] = "retained_disk_charged"

    def cleanup(self, op: str) -> bool:
        if not self.io_ended(op):
            return False
        directory = self.directory(op)
        record = self.records.setdefault(op, {"copy_io": "ended", "primary": None, "cleanup": []})
        try:
            original = host_file_io.lookup(self.host, self.guard, self.key(op))
            recovery_key = self.scope + ":cleanup:" + op + ":" + str(self.host.epoch)
            recovery = host_file_io.lookup(self.host, self.guard, recovery_key)
            if (
                original
                and original["state"] in {"ended", "retained"}
                and (original["state"] == "retained" or directory.exists() or directory.is_symlink())
            ):
                # Owner-end proves old handles ended; retained files still need
                # explicit staging accounting until this cleanup has completed.
                import json

                amount = 0 if original["state"] == "retained" else json.loads(original["demand"])["disk_bytes"]
                host_file_io.begin(self.host, self.guard, recovery_key, amount)
                recovery = host_file_io.lookup(self.host, self.guard, recovery_key)
                record["copy_io"] = "ended"
                record["copy_io_end_proof"] = "host_io_recovered_owner_end"
            if directory.exists() or directory.is_symlink():
                if directory.is_symlink() or not stat.S_ISDIR(directory.lstat().st_mode):
                    raise ModelError("runtime_staging_scope_changed")
                children = list(directory.iterdir())
                names = record.get("files", ["llama-server"])
                if len(names) > 17 or any(
                    not isinstance(n, str) or not __import__("re").fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", n)
                    for n in names
                ):
                    raise ModelError("runtime_staging_scope_changed")
                if len(children) > 18 or any(p.name not in {*names, "tmp"} for p in children):
                    raise ModelError("runtime_staging_scope_changed")
                for name in names:
                    target = directory / name
                    if target.exists() or target.is_symlink():
                        if target.is_symlink() or not stat.S_ISREG(target.lstat().st_mode):
                            raise ModelError("runtime_staging_scope_changed")
                        target.unlink()
                tmp = directory / "tmp"
                if tmp.exists():
                    if tmp.is_symlink():
                        raise ModelError("runtime_staging_scope_changed")
                    tmp.rmdir()  # Bounded: never recursively remove unclassified files.
                directory.rmdir()
            record["retained_bytes"] = 0
            row = host_file_io.lookup(self.host, self.guard, self.key(op))
            if row and row["state"] != "ended":
                if row["state"] == "retained":
                    if not host_file_io.retire_runtime(
                        self.host, self.guard, self.key(op), recovery_key, files_removed=True
                    ):
                        return False
                elif op not in self.closed or not host_file_io.finish(
                    self.host, self.guard, self.key(op), handles_closed=True
                ):
                    return False
            if recovery and recovery["state"] != "ended":
                if not host_file_io.finish(self.host, self.guard, recovery_key, handles_closed=True):
                    return False
            record["staging"] = "removed"
            self.closed.discard(op)
            return True
        except Exception as exc:
            record["staging"] = "cleanup_pending"
            # Explicit repeated cleanup is allowed; never repeat an ambiguous FD close.
            record["cleanup"] = (record["cleanup"] + [fact(exc, "staging_cleanup")])[-8:]
            return False

    def reason(self, op: str) -> str:
        return "runtime_file_io_unknown" if not self.io_ended(op) else "runtime_staging_cleanup_pending"
