"""Bounded archive-member installation from a previously SHA-verified original.

No extractall, links, directories supplied by an archive, or repository code.
The same ModelManager file worker/Host lease owns reader, writer and publication.
"""

from contextlib import contextmanager
import gzip
import hashlib
import os
from pathlib import PurePosixPath
import tarfile
from typing import Any
from .model_catalog import ModelError

MAX_EXPANDED = 128 << 20
MAX_MEMBERS = 512
MAX_TAR_OVERHEAD = 1 << 20


class _Info(tarfile.TarInfo):
    def _proc_member(self, archive: Any):
        archive.bounded_headers = getattr(archive, "bounded_headers", 0) + 1
        if archive.bounded_headers > MAX_MEMBERS or self.type == tarfile.GNUTYPE_SPARSE:
            raise ModelError("archive_member_denied")
        if self.type in (tarfile.XHDTYPE, tarfile.XGLTYPE, tarfile.GNUTYPE_LONGNAME, tarfile.GNUTYPE_LONGLINK):
            archive.bounded_metadata = getattr(archive, "bounded_metadata", 0) + self.size
            if self.size > 65536 or archive.bounded_metadata > 65536:
                raise ModelError("archive_metadata_limit")
        return super()._proc_member(archive)

    def _proc_gnusparse_00(self, *args: Any):
        raise ModelError("archive_member_denied")

    _proc_gnusparse_01 = _proc_gnusparse_00
    _proc_gnusparse_10 = _proc_gnusparse_00


class _Expanded:
    # A borrowed wrapper: underlying OS descriptor has one separate owner.
    def __init__(self, stream: Any):
        self.stream = stream
        self.count = 0

    def read(self, n: int) -> bytes:
        if not 0 <= n <= 65536 or self.count + n > MAX_EXPANDED + MAX_TAR_OVERHEAD:
            raise ModelError("archive_expansion_limit")
        b = self.stream.read(n)
        self.count += len(b)
        return b


@contextmanager
def _archive(reader: Any, files: Any = None):
    from contextlib import nullcontext

    decoder = gzip.GzipFile(fileobj=reader, mode="rb")
    with _owned(files, decoder, physical=False) if files is not None else decoder:
        archive = tarfile.open(fileobj=_Expanded(decoder), mode="r|", tarinfo=_Info)
        with _owned(files, archive, physical=False) if files is not None else archive:
            yield archive


def member_path(value: str) -> str:
    p = PurePosixPath(value)
    if (
        not value
        or len(value) > 512
        or p.is_absolute()
        or any(c in {"", ".", ".."} for c in value.split("/"))
        or "\\" in value
    ):
        raise ModelError("archive_path_denied")
    return value


def inventory(file: Any, files: Any = None) -> list[dict[str, Any]]:
    rows = []
    aliases: dict[str, str] = {}
    total = 0
    seen = set()
    with _archive(file, files) as archive:
        for m in archive:
            name = member_path(m.name.rstrip("/"))
            if name in seen or len(seen) >= MAX_MEMBERS or not (m.isfile() or m.isdir() or m.issym()) or m.size < 0:
                raise ModelError("archive_member_denied")
            seen.add(name)
            total += m.size
            if total > MAX_EXPANDED:
                raise ModelError("archive_expansion_limit")
            if m.issym():
                # Metadata only. Never extract/follow an archive symlink on disk.
                target = member_path(m.linkname)
                aliases[name] = member_path(str(PurePosixPath(name).parent / target))
                continue
            if m.isfile():
                src = archive.extractfile(m)
                if src is None:
                    raise ModelError("archive_member_denied")
                with src:
                    h = hashlib.sha256()
                    count = 0
                    while chunk := src.read(65536):
                        count += len(chunk)
                        if count > m.size:
                            raise ModelError("archive_expansion_limit")
                        h.update(chunk)
                if count != m.size or any(r["path"] == m.name for r in rows):
                    raise ModelError("archive_member_denied")
                rows.append({"path": m.name, "bytes": m.size, "sha256": h.hexdigest(), "mode": m.mode})
    regular = {r["path"]: r for r in rows}
    for name in sorted(aliases):
        target = aliases[name]
        chain = {name}
        while target in aliases:
            if target in chain or len(chain) >= 16:
                raise ModelError("archive_member_denied")
            chain.add(target)
            target = aliases[target]
        if target not in regular:
            raise ModelError("archive_member_denied")
        rows.append({**regular[target], "path": name, "archive_target": target, "kind": "data_alias"})
    return rows


@contextmanager
def _owned(files: Any, handle: Any, *, physical: bool = True):
    primary = None
    try:
        yield handle
    except BaseException as exc:
        primary = exc
        files.io_errors.append(
            {"phase": "archive", "type": type(exc).__name__, "code": getattr(exc, "code", "file_io")}
        )
        raise
    finally:
        try:
            handle.close()
        except BaseException as exc:
            if physical:
                files.unknown_handles.append(handle)  # Never repeat ambiguous OS close.
            files.io_errors.append(
                {"phase": "archive_close", "type": type(exc).__name__, "code": getattr(exc, "code", "file_io")}
            )
            raise ModelError("file_io_unknown" if physical else "archive_cleanup_failed") from primary


class _FD:
    """Construct the owner before opening an OS descriptor. No fdopen/bind gap."""

    def __init__(self):
        self.fd: int | None = None

    def read(self, n: int) -> bytes:
        if self.fd is None or not 0 <= n <= 16 << 20:
            raise ModelError("file_io")
        chunks = bytearray()
        while len(chunks) < n:
            part = os.read(self.fd, min(65536, n - len(chunks)))
            if not part:
                break
            chunks.extend(part)
        return bytes(chunks)

    def write(self, value: bytes) -> int:
        return os.write(self.fileno(), value)

    def fileno(self) -> int:
        if self.fd is None:
            raise ModelError("file_io")
        return self.fd

    def seek(self, offset: int, whence: int = 0) -> int:
        return os.lseek(self.fileno(), offset, whence)

    def tell(self) -> int:
        return self.seek(0, os.SEEK_CUR)

    def close(self) -> None:
        if self.fd is not None:
            os.close(self.fd)  # SetNone only after known successful close.
            self.fd = None


@contextmanager
def owned_file(files: Any, area: str, name: str, flags: int):
    owner = _FD()  # Failure here cannot leak an FD; none has been opened.
    with _owned(files, owner):
        owner.fd = files.open(area, name, flags)
        yield owner


def extract_member(files: Any, artifact: dict[str, Any], hit: Any) -> None:
    provenance = artifact["archive_member"]
    member_path(provenance["path"])
    parent = provenance["archive"]
    if not files.verified(parent, seconds=60):
        raise ModelError("archive_original_unverified")
    with owned_file(files, "bytes", parent["sha256"], os.O_RDONLY) as reader:
        aliases = {r["path"] for r in inventory(reader, files) if r.get("kind") == "data_alias"}
    with owned_file(files, "bytes", parent["sha256"], os.O_RDONLY) as reader:
        with _archive(reader, files) as archive:
            seen = set()
            total = 0
            selected = False
            for m in archive:
                member_path(m.name.rstrip("/"))
                if (
                    m.name in seen
                    or len(seen) >= MAX_MEMBERS
                    or not (m.isfile() or m.isdir() or m.issym() and m.name in aliases)
                ):
                    raise ModelError("archive_member_denied")
                seen.add(m.name)
                total += m.size
                if total > MAX_EXPANDED:
                    raise ModelError("archive_expansion_limit")
                if m.name != provenance["path"]:
                    continue
                if not m.isfile() or m.size != artifact["bytes"]:
                    raise ModelError("archive_member_denied")
                source = archive.extractfile(m)
                if source is None:
                    raise ModelError("archive_member_denied")
                with _owned(files, source, physical=False):
                    with owned_file(
                        files, "staging", artifact["sha256"], os.O_CREAT | os.O_TRUNC | os.O_WRONLY
                    ) as writer:
                        remaining = m.size
                        while remaining:
                            chunk = source.read(min(65536, remaining))
                            if not chunk or writer.write(chunk) != len(chunk):
                                raise ModelError("file_io")
                            remaining -= len(chunk)
                            hit("model_archive_chunk")
                        os.fsync(writer.fileno())
                selected = True
            if not selected:
                raise ModelError("archive_member_missing")
    files.promote(artifact)
