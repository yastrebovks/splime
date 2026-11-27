"""Closed identities, limits, typed failures and bounded cursor; no payload execution."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import struct
import time
import resource
import sys
from .fd_lifecycle import owned_fd
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, cast


class Refusal(Exception):
    def __init__(self, code: str, detail: str = "", *, blocked: bool = False) -> None:
        super().__init__(code)
        self.code, self.detail, self.blocked = code, detail, blocked


def require(test: bool, code: str, detail: str = "", *, blocked: bool = False) -> None:
    if not test:
        raise Refusal(code, detail, blocked=blocked)


@dataclass(frozen=True)
class Limits:
    chunk: int = 65536
    archive_bytes: int = 16548497
    expanded: int = 268435456
    member_bytes: int = 268435456
    members: int = 512
    tar_overhead: int = 1048576
    prefix: int = 4194304
    metadata: int = 512
    tensors: int = 16384
    array: int = 262144
    string: int = 262144
    key: int = 256
    commands: int = 512
    command_bytes: int = 1048576
    manifest: int = 1048576
    seconds: int = 30

    def __post_init__(self) -> None:
        # Caller may narrow defaults, never enlarge them (without recursion).
        defaults = {k: f.default for k, f in self.__dataclass_fields__.items() if isinstance(f.default, int)}
        require(
            all(type(v) is int and 0 < v <= defaults[k] for k, v in asdict(self).items()), "INVALID_LIMIT"
        )


class Clock:
    def __init__(self, seconds: int, cancel: Callable[[], bool] = lambda: False) -> None:
        self.end = time.monotonic() + seconds
        self.cancel = cancel
        self.steps = 0
        self.initial_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss

    def check(self) -> None:
        self.steps += 1
        require(not self.cancel(), "CANCELLED")
        require(time.monotonic() < self.end, "DEADLINE")
        if self.steps % 128 == 0:
            rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            scale = 1 if sys.platform == "darwin" else 1024
            require((rss - self.initial_rss) * scale <= 134217728, "OBSERVED_MEMORY_BUDGET")


def digest(b: bytes | memoryview) -> str:
    return hashlib.sha256(b).hexdigest()


def encoded(d: Any) -> bytes:
    return json.dumps(d, sort_keys=True, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode()


def load_json(p: Path, cap: int = 1048576) -> dict[str, Any]:
    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        d: dict[str, Any] = {}
        for k, v in items:
            require(k not in d, "DUPLICATE_JSON_KEY")
            d[k] = v
        return d

    b = read_regular(p, cap)
    try:
        d = json.loads(
            b,
            object_pairs_hook=pairs,
            parse_constant=lambda x: (_ for _ in ()).throw(Refusal("NONFINITE_JSON")),
        )
    except (ValueError, UnicodeError, RecursionError) as e:
        raise Refusal("INVALID_JSON") from e
    require(type(d) is dict, "JSON_OBJECT_REQUIRED")
    return cast(dict[str, Any], d)


def read_regular(
    p: Path,
    cap: int,
    metrics: dict[str, int] | None = None,
    *,
    binding: dict[str, Any] | None = None,
    checkpoint: Callable[[], None] = lambda: None,
) -> bytes:
    fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with owned_fd(fd):
        s = os.fstat(fd)
        require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1, "UNSAFE_INPUT")
        require(s.st_size <= cap, "INPUT_LIMIT")
        if binding is not None:
            require(
                (s.st_dev, s.st_ino, s.st_size) == (binding["dev"], binding["ino"], binding["bytes"]),
                "INPUT_BINDING",
            )
        chunks = bytearray()
        while len(chunks) < s.st_size:
            checkpoint()
            b = os.read(fd, min(65536, s.st_size - len(chunks)))
            if metrics is not None:
                metrics["input_consumed_bytes"] += len(b)
            require(bool(b), "INPUT_CHANGED")
            chunks.extend(b)
        t = os.fstat(fd)
        extra = os.read(fd, 1)
        if metrics is not None:
            metrics["input_consumed_bytes"] += len(extra)
        require(
            extra == b""
            and (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
            == (t.st_dev, t.st_ino, t.st_size, t.st_mtime_ns, t.st_ctime_ns),
            "INPUT_CHANGED",
        )
        if binding is not None:
            require(digest(memoryview(chunks)) == binding["sha256"], "INPUT_BINDING_HASH")
        return bytes(chunks)


def identity(d: dict[str, Any]) -> dict[str, Any]:
    require(set(d) == {"kind", "url", "revision", "full_bytes", "full_sha256", "response"}, "IDENTITY_FIELDS")
    require(d["kind"] in ("synthetic", "future-real"), "IDENTITY_KIND")
    require(type(d["full_bytes"]) is int and 0 < d["full_bytes"] < 2**63, "IDENTITY_SIZE")
    require(
        type(d["full_sha256"]) is str and re.fullmatch("[a-f0-9]{64}", d["full_sha256"]) is not None,
        "IDENTITY_DIGEST",
    )
    for k in ("url", "revision"):
        require(type(d[k]) is str and 0 < len(d[k]) <= 2048, "IDENTITY_TEXT")
    r = d["response"]
    require(
        type(r) is dict and set(r) == {"requested_range", "status", "etag", "content_range"},
        "RESPONSE_IDENTITY",
    )
    require(r["requested_range"] is None or type(r["requested_range"]) is str, "RESPONSE_RANGE")
    require(type(r["status"]) is int and r["status"] in (200, 206), "RESPONSE_STATUS")
    require(
        all(r[k] is None or type(r[k]) is str and len(r[k]) <= 2048 for k in ("etag", "content_range")),
        "RESPONSE_IDENTITY",
    )
    return d


class Cursor:
    def __init__(self, data: bytes, limits: Limits, clock: Clock) -> None:
        self.b, self.i, self.limits, self.clock = memoryview(data), 0, limits, clock

    def take(self, n: int) -> memoryview:
        self.clock.check()
        require(0 <= n <= len(self.b) - self.i, "INCOMPLETE_PREFIX", blocked=True)
        p = self.i
        self.i += n
        return self.b[p : self.i]

    def num(self, fmt: str) -> Any:
        value = struct.unpack("<" + fmt, self.take(struct.calcsize("<" + fmt)))[0]
        require(not isinstance(value, float) or math.isfinite(value), "NONFINITE_FIELD")
        return value

    def string(self, cap: int) -> str:
        n = self.num("Q")
        require(n <= cap, "STRING_LIMIT")
        try:
            s = bytes(self.take(n)).decode("utf-8", "strict")
        except UnicodeError as e:
            raise Refusal("INVALID_UTF8") from e
        require("\0" not in s, "NUL_STRING")
        return s
