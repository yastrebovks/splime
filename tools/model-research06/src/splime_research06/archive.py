"""Single gzip member / strict USTAR; inert flat extraction, never extractall."""

from __future__ import annotations

import hashlib
import os
import re
import stat
import zlib
from typing import Any, BinaryIO, Callable

from .core import Clock, Limits, Refusal, require
from .fd_lifecycle import close_owned


def member_path(name: str, directory: bool = False) -> str:
    if directory and name.endswith("/"):
        name = name[:-1]
    require(0 < len(name) <= 240 and not name.startswith("/"), "UNSAFE_PATH")
    parts = name.split("/")
    require(
        len(parts) <= 8
        and all(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}", p) and p not in (".", "..") for p in parts),
        "UNSAFE_PATH",
    )
    return name


def field(raw: bytes) -> str:
    head, sep, tail = raw.partition(b"\0")
    require(not sep or not tail.strip(b"\0"), "AMBIGUOUS_TAR_FIELD")
    try:
        return head.decode("ascii")
    except UnicodeError as e:
        raise Refusal("UNSAFE_PATH") from e


def octal(raw: bytes) -> int:
    v = raw.rstrip(b"\0 ").lstrip(b" ")
    require(bool(v) and all(48 <= c <= 55 for c in v) and len(v) <= 12, "TAR_NUMBER")
    return int(v, 8)


class GzipStream:
    def __init__(self, source: BinaryIO, limits: Limits, clock: Clock, metrics: dict[str, int]) -> None:
        self.source, self.limits, self.clock = source, limits, clock
        self.z = zlib.decompressobj(31)
        self.pending = b""
        self.consumed = self.emitted = 0
        self.sha = hashlib.sha256()
        self.done = False
        self.metrics = metrics
        self.metrics["decompressed_emitted_bytes"] = 0

    def read(self, n: int) -> bytes:
        # Tar headers remain 512 bytes even when the caller narrows chunk below
        # that size. Input reads and each zlib emission still obey chunk.
        require(0 <= n <= max(512, self.limits.chunk), "INTERNAL_READ_LIMIT")
        require(n <= self.limits.expanded + self.limits.tar_overhead - self.emitted, "EMITTED_LIMIT")
        out = bytearray()
        while len(out) < n and not self.done:
            self.clock.check()
            if not self.pending:
                room = self.limits.archive_bytes - self.consumed
                require(room > 0, "COMPRESSED_LIMIT")
                b = self.source.read(min(self.limits.chunk, room))
                require(bool(b), "TRUNCATED_GZIP")
                self.consumed += len(b)
                self.metrics["input_consumed_bytes"] = self.consumed
                self.sha.update(b)
                self.pending = b
            try:
                b = self.z.decompress(self.pending, min(self.limits.chunk, n - len(out)))
            except zlib.error as e:
                raise Refusal("INVALID_GZIP") from e
            self.pending = self.z.unconsumed_tail
            self.emitted += len(b)
            self.metrics["decompressed_emitted_bytes"] = self.emitted
            require(self.emitted <= self.limits.expanded + self.limits.tar_overhead, "EMITTED_LIMIT")
            out.extend(b)
            if self.z.eof:
                require(not self.z.unused_data and not self.pending, "TRAILING_GZIP")
                # Source size was checked before starting. This bounded EOF probe never downloads.
                extra = self.source.read(1)
                self.metrics["input_consumed_bytes"] += len(extra)
                require(extra == b"", "TRAILING_GZIP")
                self.done = True
        return bytes(out)

    def exact(self, n: int) -> bytes:
        b = self.read(n)
        require(len(b) == n, "TRUNCATED_TAR")
        return b

    def finish(self, regular_bytes: int) -> None:
        # At most tar_overhead zero padding; no unbounded gzip/tar tail scanning.
        while not self.done:
            self.clock.check()
            require(self.emitted - regular_bytes + 512 <= self.limits.tar_overhead, "TAR_OVERHEAD_LIMIT")
            b = self.read(512)
            require(len(b) % 512 == 0, "TAR_BLOCK_ALIGNMENT")
            require(not any(b), "TRAILING_TAR")


def extract(
    source: BinaryIO,
    dest_fd: int,
    limits: Limits,
    clock: Clock,
    created: dict[str, tuple[int, int]],
    metrics: dict[str, int],
    verify_root: Callable[[], None],
    end_unknown: Callable[[], None] = lambda: None,
) -> dict[str, Any]:
    stream = GzipStream(source, limits, clock, metrics)
    members: list[dict[str, Any]] = []
    paths: dict[str, str] = {}
    spellings: dict[str, str] = {}
    total = 0
    while True:
        h = stream.exact(512)
        if not any(h):
            require(not any(stream.exact(512)), "TAR_END_MARKER")
            break
        require(len(members) < limits.members, "MEMBER_COUNT_LIMIT")
        require(h[257:265] == b"ustar\00000", "UNSUPPORTED_TAR_LAYOUT", blocked=True)
        require(octal(h[148:156]) == sum(h[:148]) + 8 * 32 + sum(h[156:]), "TAR_CHECKSUM")
        typ = h[156:157]
        require(typ in (b"0", b"\0", b"5"), "UNSUPPORTED_TAR_TYPE", blocked=True)
        require(not any(h[157:257]) and not any(h[500:]), "UNSUPPORTED_TAR_METADATA", blocked=True)
        # Numeric fields are never applied as chmod/chown/timestamps.
        for a, b in ((100, 108), (108, 116), (116, 124), (136, 148)):
            octal(h[a:b])
        size = octal(h[124:136])
        directory = typ == b"5"
        require(size <= limits.member_bytes and size <= limits.expanded - total, "EXPANDED_LIMIT")
        require(not directory or size == 0, "DIRECTORY_BODY")
        prefix, base = field(h[345:500]), field(h[:100])
        path = member_path((prefix + "/" if prefix else "") + base, directory)
        folded = path.casefold()
        require(folded not in paths, "DUPLICATE_PATH")
        components = path.split("/")
        for i in range(1, len(components) + 1):
            spelled = "/".join(components[:i])
            require(spellings.get(spelled.casefold(), spelled) == spelled, "CASE_COLLIDING_PARENT")
            spellings[spelled.casefold()] = spelled
        for previous, previous_type in paths.items():
            require(
                not folded.startswith(previous + "/") or previous_type == "directory", "PATH_TYPE_COLLISION"
            )
            require(directory or not previous.startswith(folded + "/"), "PATH_TYPE_COLLISION")
        paths[folded] = "directory" if directory else "file"
        obj = None if directory else f"member-{len(members):04d}"
        row: dict[str, Any] = {
            "path": path,
            "kind": paths[folded],
            "bytes": size,
            "sha256": None,
            "object": obj,
            "permissions": "0600" if obj else "logical-only",
        }
        fd = -1
        primary = None
        sha = hashlib.sha256()
        try:
            if obj:
                fd = os.open(obj, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dest_fd)
                s = os.fstat(fd)
                created[obj] = (s.st_dev, s.st_ino)
                require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1, "UNSAFE_OUTPUT")
            left = size
            while left:
                clock.check()
                block = stream.exact(min(left, limits.chunk))
                require(
                    os.fstatvfs(dest_fd).f_bavail * os.fstatvfs(dest_fd).f_frsize >= 1073741824 + len(block),
                    "DISK_RESERVE",
                )
                sha.update(block)
                # os.write may short-write; never account it as a full successful write.
                written = 0
                while written < len(block):
                    clock.check()
                    verify_root()
                    n = os.write(fd, block[written:])
                    require(n > 0, "SHORT_WRITE")
                    written += n
                    metrics["output_written_bytes"] = metrics.get("output_written_bytes", 0) + n
                left -= len(block)
                total += len(block)
            if fd >= 0:
                os.fsync(fd)
                row["sha256"] = sha.hexdigest()
        except BaseException as error:
            primary = error
            raise
        finally:
            if fd >= 0:
                close_owned(fd, primary=primary, end_unknown=end_unknown, handle="archive-member")
        pad = (-size) % 512
        if pad:
            require(not any(stream.exact(pad)), "TAR_NONZERO_PADDING")
        members.append(row)
        require(stream.emitted - total <= limits.tar_overhead, "TAR_OVERHEAD_LIMIT")
    stream.finish(total)
    require(stream.emitted - total <= limits.tar_overhead, "TAR_OVERHEAD_LIMIT")
    return {
        "members": members,
        "expanded_bytes": total,
        "compressed_bytes": stream.consumed,
        "tar_emitted_bytes": stream.emitted,
        "tar_overhead_bytes": stream.emitted - total,
        "archive_sha256": stream.sha.hexdigest(),
        "recipe": "strict-ustar-flat-objects/v1",
    }
