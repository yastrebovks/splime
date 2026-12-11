"""Bounded real local client for the selected MCP stdio profile and private IPC."""

from __future__ import annotations

import os
from pathlib import Path
import selectors
import socket
import stat
import subprocess
import threading
import time
from typing import Any

from .errors import ErrorCode, PersonalError
from .local_auth import LocalFailure
from .validation import canonical, loads

MAX_WIRE = 262144


def control_socket(home: Path) -> socket.socket:
    path = home / "mcp14.sock"
    st = path.lstat()
    root = home.lstat()
    if (
        not stat.S_ISDIR(root.st_mode)
        or root.st_uid != os.getuid()
        or root.st_mode & 0o077
        or not stat.S_ISSOCK(st.st_mode)
        or st.st_uid != os.getuid()
        or st.st_mode & 0o077
    ):
        raise PersonalError(ErrorCode.SCOPE_DENIED)
    conn = socket.socket(socket.AF_UNIX)
    try:
        conn.settimeout(5)
        address = min((str(path), os.path.relpath(path)), key=lambda value: len(os.fsencode(value)))
        conn.connect(address)
        return conn
    except BaseException:
        conn.close()
        raise


def send(stream: Any, value: dict[str, Any]) -> None:
    raw = canonical(value)
    if len(raw) > MAX_WIRE:
        raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
    stream.write(raw + b"\n")
    stream.flush()


def receive(stream: Any) -> dict[str, Any]:
    raw = stream.readline(MAX_WIRE + 1)
    if len(raw) > MAX_WIRE or not raw.endswith(b"\n"):
        raise LocalFailure("mcp_control_unavailable", 409)
    value = loads(raw[:-1], max_bytes=MAX_WIRE)
    if type(value) is not dict or type(value.get("ok")) is not bool:
        raise LocalFailure("mcp_control_invalid", 409)
    if not value["ok"]:
        code = value.get("error", {}).get("code", "mcp_control_failed")
        import re

        raise LocalFailure(
            code if isinstance(code, str) and re.fullmatch(r"[a-z0-9_]{1,96}", code) else "mcp_control_failed", 409
        )
    return value["data"]


def bridge_request(home: Path, value: dict[str, Any]) -> Any:
    with control_socket(home) as conn, conn.makefile("rwb") as stream:
        send(stream, value)
        return receive(stream)


class Remote:
    def __init__(self, home: Path, session: str):
        self.home, self.session = home, session

    def call(self, method: str, params: dict[str, Any]) -> Any:
        return bridge_request(self.home, dict(command="rpc", session=self.session, method=method, params=params))


class MCPClient:
    """Client/harness evidence only; it is never labelled a user's external app."""

    version = "splime-stdio-harness14/1"

    def __init__(self, config: dict[str, Any], *, timeout: float = 8):
        if (
            set(config) != {"command", "args"}
            or not isinstance(config["command"], str)
            or type(config["args"]) is not list
        ):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        self.timeout, self.seq, self.buffer = timeout, 0, bytearray()
        self.stderr = bytearray()
        # No inherited daemon/provider credentials, PYTHONPATH or ambient MCP
        # settings. The wrapper reads only its exact scoped SecretStore item.
        env = {"PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}
        self.process = subprocess.Popen(
            [config["command"], *config["args"], "--harness"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            start_new_session=True,
            close_fds=True,
        )
        self.reader = threading.Thread(target=self._stderr, name="splime-mcp14-client-stderr")
        self.reader.start()

    def _stderr(self) -> None:
        assert self.process.stderr is not None
        while chunk := self.process.stderr.read(1024):
            if len(self.stderr) < 8192:
                self.stderr.extend(chunk[: 8192 - len(self.stderr)])

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        value: dict[str, Any] = dict(jsonrpc="2.0", method=method)
        if params is not None:
            value["params"] = params
        assert self.process.stdin is not None
        send(self.process.stdin, value)

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self.seq += 1
        value: dict[str, Any] = dict(jsonrpc="2.0", id=self.seq, method=method)
        if params is not None:
            value["params"] = params
        assert self.process.stdin is not None and self.process.stdout is not None
        send(self.process.stdin, value)
        until = time.monotonic() + self.timeout
        with selectors.DefaultSelector() as ready:
            ready.register(self.process.stdout, selectors.EVENT_READ)
            while b"\n" not in self.buffer:
                remaining = until - time.monotonic()
                if remaining <= 0 or not ready.select(remaining):
                    raise LocalFailure("mcp_response_timeout", 409)
                chunk = os.read(self.process.stdout.fileno(), min(65536, MAX_WIRE + 1 - len(self.buffer)))
                if not chunk:
                    raise LocalFailure("mcp_transport_ended", 409)
                self.buffer.extend(chunk)
                if len(self.buffer) > MAX_WIRE:
                    raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        raw, _, tail = self.buffer.partition(b"\n")
        self.buffer = bytearray(tail)
        response = loads(bytes(raw), max_bytes=MAX_WIRE)
        if (
            type(response) is not dict
            or response.get("jsonrpc") != "2.0"
            or response.get("id") != self.seq
            or ("result" in response) == ("error" in response)
        ):
            raise LocalFailure("mcp_protocol_invalid", 409)
        return response

    def initialize(self) -> dict[str, Any]:
        response = self.request(
            "initialize",
            dict(protocolVersion="2025-11-25", capabilities={}, clientInfo=dict(name=self.version, version="1")),
        )
        if response.get("result", {}).get("protocolVersion") != "2025-11-25":
            raise LocalFailure("mcp_protocol_incompatible", 409)
        self.notify("notifications/initialized")
        return response["result"]

    def tools(self) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        seen: set[str] = set()
        params: dict[str, Any] = {}
        for _ in range(8):
            response = self.request("tools/list", params)
            if "error" in response:
                raise LocalFailure("mcp_discovery_failed", 409)
            page = response["result"]
            tools.extend(page["tools"])
            if len(tools) > 32:
                raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
            cursor = page.get("nextCursor")
            if cursor is None:
                return tools
            if not isinstance(cursor, str) or cursor in seen:
                raise LocalFailure("mcp_discovery_invalid", 409)
            seen.add(cursor)
            params = dict(cursor=cursor)
        raise LocalFailure("mcp_discovery_unbounded", 409)

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        response = self.request("tools/call", dict(name=name, arguments=arguments))
        if "error" in response:
            raise LocalFailure("mcp_tool_protocol_error", 409)
        return response["result"]

    def close(self) -> None:
        if self.process.stdin is not None:
            self.process.stdin.close()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.terminate()  # Our unreaped direct Popen, not a PID lookup.
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=2)
        self.reader.join(timeout=2)
        if self.reader.is_alive():
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        for stream in (self.process.stdout, self.process.stderr):
            if stream is not None:
                stream.close()

    def __enter__(self) -> MCPClient:
        return self

    def __exit__(self, kind: Any, error: Any, trace: Any) -> None:
        try:
            self.close()
        except BaseException as cleanup:
            if error is not None:
                raise BaseExceptionGroup("MCP call and cleanup failed", [error, cleanup]) from None
            raise
