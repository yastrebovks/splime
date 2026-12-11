"""Bounded OS argument observation. A ps display is never an argv encoding."""

from __future__ import annotations

import ctypes
import os
from pathlib import Path
import sys

MAX_ARGUMENT_BYTES = 16384
MAX_ARGUMENTS = 128


def valid_argv(value: object) -> bool:
    shape = bool(
        isinstance(value, list)
        and 0 < len(value) <= MAX_ARGUMENTS
        and all(isinstance(v, str) and "\0" not in v and len(v) <= MAX_ARGUMENT_BYTES for v in value)
        and value[0]
        and Path(value[0]).is_absolute()
    )
    if not shape or not isinstance(value, list):
        return False
    try:
        return sum(len(v.encode("utf-8")) + 1 for v in value) <= MAX_ARGUMENT_BYTES
    except UnicodeEncodeError:
        return False


def darwin_argv(raw: bytes) -> list[str] | None:
    """Decode only argc arguments, never environment. Empty argv0 is unsupported.

    KERN_PROCARGS2: native int argc, executable C string, padding, argv C
    strings. Our absolute argv0 contract excludes ambiguous leading empty args.
    Interior empty arguments retain their exact boundaries.
    """
    width = ctypes.sizeof(ctypes.c_int)
    if not width < len(raw) <= 1048576:
        return None
    argc = int.from_bytes(raw[:width], sys.byteorder, signed=True)
    if not 0 < argc <= MAX_ARGUMENTS:
        return None
    cursor = raw.find(b"\0", width)
    if cursor < 0:
        return None
    cursor += 1
    while cursor < len(raw) and raw[cursor] == 0:
        cursor += 1
    argv = []
    for _ in range(argc):
        end = raw.find(b"\0", cursor)
        if end < 0 or end - cursor > MAX_ARGUMENT_BYTES:
            return None
        argv.append(os.fsdecode(raw[cursor:end]))
        cursor = end + 1
    return argv if valid_argv(argv) else None


def native_argv(pid: int) -> list[str] | None:
    if type(pid) is not int or not 2 <= pid <= 2**31 - 1:
        return None
    try:
        if sys.platform == "darwin":
            libc = ctypes.CDLL(None, use_errno=True)
            sysctl = libc.sysctl
            sysctl.argtypes = [
                ctypes.POINTER(ctypes.c_int),
                ctypes.c_uint,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_size_t),
                ctypes.c_void_p,
                ctypes.c_size_t,
            ]
            sysctl.restype = ctypes.c_int
            # Fixed bound also covers the environment present in the OS buffer;
            # no environment bytes leave this helper or enter durable evidence.
            buf = ctypes.create_string_buffer(1048576)
            size = ctypes.c_size_t(len(buf))
            mib = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2
            if sysctl(mib, 3, buf, ctypes.byref(size), None, 0) != 0 or size.value > len(buf):
                return None
            return darwin_argv(buf.raw[: size.value])
        if sys.platform.startswith("linux"):
            with (Path("/proc") / str(pid) / "cmdline").open("rb") as stream:
                raw = stream.read(MAX_ARGUMENT_BYTES + 1)
            if not raw.endswith(b"\0") or len(raw) > MAX_ARGUMENT_BYTES:
                return None
            argv = [os.fsdecode(v) for v in raw[:-1].split(b"\0")]
            return argv if valid_argv(argv) else None
    except (OSError, ValueError):
        return None
    return None


def same_argv(a: list[str], b: list[str]) -> bool:
    """Exact remaining arguments and only established interpreter aliases."""
    try:
        left, right = Path(a[0]).resolve(), Path(b[0]).resolve()
        framework = Path(sys.base_prefix) / "Resources/Python.app/Contents/MacOS/Python"
        interpreters = {
            Path(sys.executable).resolve(),
            Path(getattr(sys, "_base_executable", sys.executable)).resolve(),
        }
        alias = sys.platform == "darwin" and (
            (left in interpreters and right == framework) or (right in interpreters and left == framework)
        )
        return a[1:] == b[1:] and (left == right or alias)
    except (ValueError, OSError):
        return False
