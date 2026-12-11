"""MCP 2025-11-25 stdio profile; execution stays in the shared controller."""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import os
from pathlib import Path
import secrets
import selectors
import stat
import sys
import time
from typing import Any

from .errors import ErrorCode, PersonalError
from .local_auth import LocalFailure
from .mcp_client14 import MAX_WIRE, Remote, bridge_request
from .solutions12 import closed
from .validation import canonical, digest, loads

# Compatibility export: one protocol implementation serves both profiles.
from .registry_mcp_protocol import Protocol, PROTOCOL, UUID, HANDLE, REF, STATIC, object_schema, literal_schema


def _credential(fd: int) -> dict[str, Any]:
    if not stat.S_ISFIFO(os.fstat(fd).st_mode):
        raise PersonalError(ErrorCode.SCOPE_DENIED)
    raw = bytearray()
    until = time.monotonic() + 8
    with selectors.DefaultSelector() as ready:
        ready.register(fd, selectors.EVENT_READ)
        while b"\n" not in raw:
            if time.monotonic() >= until or not ready.select(max(0, until - time.monotonic())):
                raise LocalFailure("mcp_credential_timeout", 409)
            # Preserve the next frame (GO) in this anonymous pipe. There is no
            # buffered reader shared with the later parent-death selector.
            chunk = os.read(fd, 1)
            if not chunk:
                raise LocalFailure("mcp_credential_missing", 409)
            raw.extend(chunk)
            if len(raw) > 4096:
                raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
    frame, _, tail = raw.partition(b"\n")
    if tail:
        raise PersonalError(ErrorCode.INVALID_SCHEMA)
    value = loads(bytes(frame), max_bytes=4096)
    closed(
        value,
        {
            "connection_id",
            "installation_id",
            "generation",
            "allocation_key",
            "nonce",
            "max_seconds",
            "home",
            "credential",
        },
    )
    return value


def _go(fd: int) -> None:
    raw = bytearray()
    with selectors.DefaultSelector() as ready:
        ready.register(fd, selectors.EVENT_READ)
        until = time.monotonic() + 8
        while len(raw) < 3:
            if not ready.select(max(0, until - time.monotonic())):
                raise LocalFailure("mcp_start_timeout", 409)
            part = os.read(fd, 3 - len(raw))
            if not part:
                raise LocalFailure("mcp_parent_ended_before_start", 409)
            raw.extend(part)
    if raw != b"GO\n":
        raise PersonalError(ErrorCode.SCOPE_DENIED)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--nonce", required=True)
    args = parser.parse_args()
    remote = None
    private_fd = -1
    try:
        fd_text = os.environ.pop("SPL_MCP_CREDENTIAL_FD", "")
        if not fd_text.isdecimal() or not 3 <= int(fd_text) <= 65535:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        private_fd = int(fd_text)
        private = _credential(private_fd)
        if (
            private["nonce"] != args.nonce
            or type(private["max_seconds"]) is not int
            or not 1 <= private["max_seconds"] <= 900
        ):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        home = Path(private["home"])
        _go(private_fd)  # Only after the controller witnessed this exact child.
        response = bridge_request(
            home,
            dict(
                command="exchange",
                connection_id=private["connection_id"],
                generation=private["generation"],
                credential=private.pop("credential"),
                allocation_key=private["allocation_key"],
                child_pid=os.getpid(),
            ),
        )
        remote = Remote(home, response["session"])
        from .mcp_wrapper14 import verify_component
        from .registry_mcp import serve_stdio

        serve_stdio(
            remote,
            sys.stdin.buffer,
            sys.stdout,
            watch_fd=private_fd,
            deadline=time.monotonic() + private["max_seconds"],
            sdk_version=verify_component()["sdk_version"],
        )
    except Exception as exc:
        from .mcp_bridge14 import error_code

        print("splime_mcp: " + error_code(exc), file=sys.stderr, flush=True)
        raise SystemExit(1) from None
    finally:
        if remote is not None:
            try:
                remote.call("close", {})
            except Exception:
                pass
        if private_fd >= 0:
            os.close(private_fd)


if __name__ == "__main__":
    main()
