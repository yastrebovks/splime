"""Private owner-only bridge for scoped stdio children, not an MCP HTTP API."""

from __future__ import annotations

import os
from pathlib import Path
import re
import socket
import socketserver
import stat
import threading
import time
from typing import Any

from .errors import ErrorCode, PersonalError
from .local_auth import LocalFailure
from .mcp_resources14 import ControlPermit
from .solutions12 import closed
from .validation import canonical, loads

MAX_WIRE = 262144
SOCKET = "mcp14.sock"


def error_code(exc: BaseException) -> str:
    code = str(getattr(exc, "code", "internal_error"))
    return code if re.fullmatch(r"[a-z0-9_]{1,96}", code) else "internal_error"


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    block_on_close = False
    request_queue_size = 8

    def __init__(self, path: str, owner: Any):
        self.owner = owner
        self.slots = threading.BoundedSemaphore(8)
        self.condition = threading.Condition()
        self.active: set[socket.socket] = set()
        super().__init__(path, _Handler)

    def process_request(self, request: socket.socket, address: Any) -> None:
        if not self.slots.acquire(blocking=False):
            request.close()
            return
        with self.condition:
            self.active.add(request)
        try:
            super().process_request(request, address)
        except BaseException:
            with self.condition:
                self.active.discard(request)
                self.condition.notify_all()
            self.slots.release()
            request.close()
            raise

    def process_request_thread(self, request: socket.socket, address: Any) -> None:
        try:
            super().process_request_thread(request, address)
        finally:
            with self.condition:
                self.active.discard(request)
                self.condition.notify_all()
            self.slots.release()

    def handle_error(self, request: Any, address: Any) -> None:
        # socketserver's default prints arbitrary exception text to stderr.
        pass


class _Handler(socketserver.StreamRequestHandler):
    def setup(self) -> None:
        self.request.settimeout(4)
        super().setup()

    def read(self) -> dict[str, Any]:
        raw = self.rfile.readline(MAX_WIRE + 1)
        if not raw.endswith(b"\n") or len(raw) > MAX_WIRE:
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        value = loads(raw[:-1], max_bytes=MAX_WIRE)
        if type(value) is not dict:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        return value

    def send(self, value: dict[str, Any]) -> None:
        raw = canonical(value)
        if len(raw) > MAX_WIRE:
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        self.wfile.write(raw + b"\n")
        self.wfile.flush()

    def handle(self) -> None:
        owner = self.server.owner
        try:
            if owner.closing:
                raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
            value = self.read()
            command = value.get("command")
            if command == "open":
                closed(value, {"command", "installation_id", "connection_id", "pid", "bootstrap_key", "harness"})
                if (
                    value["installation_id"] != owner.connections.store.installation_id
                    or type(value["harness"]) is not bool
                ):
                    raise PersonalError(ErrorCode.IDENTITY_MISMATCH)
                with owner.connections.service.lock:
                    entry = owner.permit.prepare(
                        value["connection_id"], value["pid"], value["bootstrap_key"], harness=value["harness"]
                    )
                    key = "mcp14:" + value["bootstrap_key"]
                    # The common gate remains held until the exact single child
                    # has crossed the bounded bootstrap and been witnessed.
                    with owner.connections.service.host.start_fence(key, _control14=owner.permit) as start:
                        start(entry["wrapper"])
                        self.send(
                            dict(
                                ok=True,
                                data=dict(
                                    entry["descriptor"],
                                    allocation_key=key,
                                    nonce=value["bootstrap_key"],
                                    max_seconds=900,
                                ),
                            )
                        )
                        child = self.read()
                        closed(child, {"command", "pid", "nonce"})
                        if child["command"] != "child_ready" or child["nonce"] != value["bootstrap_key"]:
                            raise PersonalError(ErrorCode.SCOPE_DENIED)
                        owner.permit.child(key, child["pid"], child["nonce"])
                        self.send(dict(ok=True, data=dict(bound=True)))
            elif command == "exchange":
                closed(value, {"command", "connection_id", "generation", "credential", "allocation_key", "child_pid"})
                entry = owner.permit.require(value["allocation_key"])
                if (
                    entry["descriptor"]["connection_id"] != value["connection_id"]
                    or entry["child"]["pid"] != value["child_pid"]
                ):
                    raise PersonalError(ErrorCode.SCOPE_DENIED)
                token = owner.connections.exchange(
                    value["connection_id"], value["generation"], value["credential"], source=entry["source"]
                )
                owner.connections.sessions[token]["allocation_key"] = value["allocation_key"]
                self.send(dict(ok=True, data=dict(session=token)))
            elif command == "rpc":
                closed(value, {"command", "session", "method", "params"})
                self.send(dict(ok=True, data=owner.rpc(value["session"], value["method"], value["params"])))
            else:
                raise PersonalError(ErrorCode.SCOPE_DENIED)
        except (PersonalError, LocalFailure) as exc:
            self.send(dict(ok=False, error=dict(code=error_code(exc))))
        except Exception as exc:
            try:
                self.send(dict(ok=False, error=dict(code=error_code(exc))))
            except (OSError, PersonalError):
                pass


class MCPBridge:
    def __init__(self, connections: Any):
        self.connections = connections
        self.closing = False
        self.stop = threading.Event()
        self.permit = ControlPermit(connections)
        self.server = self.thread = self.reaper = None
        self.inode = None
        self.path = connections.store.home / SOCKET
        connections.bridge = self
        try:
            self._open()
        except BaseException as primary:
            try:
                self.close()
            except BaseException as cleanup:
                raise BaseExceptionGroup("MCP startup and cleanup failed", [primary, cleanup]) from None
            connections.bridge = None
            raise

    def _open(self) -> None:
        self.path = self.connections.store.home / SOCKET
        address = min((str(self.path), os.path.relpath(self.path)), key=lambda value: len(os.fsencode(value)))
        # The installed control is launched with cwd=its owned home. Relative
        # AF_UNIX addresses avoid Darwin sun_path limits without chdir in an
        # embedding application's threads or a global rendezvous directory.
        if len(os.fsencode(address)) >= 104:
            raise LocalFailure("mcp_control_path_too_long", 409)
        if self.path.exists() or self.path.is_symlink():
            st = self.path.lstat()
            if not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            with socket.socket(socket.AF_UNIX) as probe:
                probe.settimeout(0.2)
                try:
                    probe.connect(address)
                except ConnectionRefusedError:
                    if self.path.lstat().st_ino != st.st_ino:
                        raise PersonalError(ErrorCode.SCOPE_DENIED)
                    self.path.unlink()
                else:
                    raise LocalFailure("mcp_control_already_running", 409)
        self.server = _Server(address, self)
        self.inode = self.path.lstat().st_ino
        os.chmod(self.path, 0o600)
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs=dict(poll_interval=0.1), name="splime-mcp14-bridge"
        )
        self.reaper = threading.Thread(target=self._reap, name="splime-mcp14-end")
        self.thread.start()
        self.reaper.start()

    def _reap(self) -> None:
        while not self.stop.wait(0.5):
            try:
                with self.connections.service.lock:
                    self.permit.reap()
            except Exception:
                # No release is inferred from a failed observation. Existing
                # canonical allocations/identities remain for explicit cleanup.
                continue

    def rpc(self, token: str, method: str, params: dict[str, Any]) -> Any:
        if self.closing or type(params) is not dict:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        c = self.connections
        active = c.session(token)
        self.permit.require(active["allocation_key"])
        if method == "handshake":
            closed(params, {"client"})
            return c.handshake(token, params["client"])
        if method == "catalog":
            closed(params, set())
            exports = []
            with c.store.transaction() as db:
                body = c._connection(db, active["connection_id"])
                for item in body["exports"]:
                    try:
                        doc, _ = c.service.solution_lifecycle.resolve(db, item["solution_ref"])
                    except PersonalError as exc:
                        if exc.code in {ErrorCode.REVOKED, ErrorCode.PIN_MISSING, ErrorCode.SUMMARY_CHANGED}:
                            continue
                        raise
                    if doc["manifest"]["input_schema"] != item["input_schema"]:
                        raise PersonalError(ErrorCode.PIN_MISSING)
                    exports.append(
                        {
                            k: item[k]
                            for k in ("solution_ref", "title", "input_schema", "argument_constraints", "effect_policy")
                        }
                    )
            return dict(exports=exports, installation_id=c.store.installation_id)
        if method == "invoke":
            return c.invoke(token, params)
        if method == "operation":
            closed(params, {"operation_key"})
            return c.operation(active["connection_id"], params["operation_key"])
        if method in {"status", "result"}:
            closed(params, {"handle"})
            return getattr(c, method)(token, params["handle"])
        if method == "artifact":
            closed(params, {"handle", "artifact_id"})
            return c.artifact(token, params["handle"], params["artifact_id"])
        if method == "cancel":
            closed(params, {"handle", "expected_revision"})
            return c.cancel(token, params["handle"], params["expected_revision"])
        if method == "close":
            closed(params, set())
            c.sessions.pop(token, None)
            return dict(disconnected=True, tasks_cancelled=False)
        raise PersonalError(ErrorCode.SCOPE_DENIED)

    def close(self) -> None:
        self.closing = True
        self.stop.set()
        if self.thread is not None and self.thread.is_alive():
            self.server.shutdown()
            self.thread.join(timeout=2)
        if self.reaper is not None and self.reaper.ident is not None:
            self.reaper.join(timeout=3)
        if self.server is None:
            self.permit.close()
            return
        with self.server.condition:
            for peer in list(self.server.active):
                try:
                    peer.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            until = time.monotonic() + 5
            while self.server.active and time.monotonic() < until:
                self.server.condition.wait(timeout=0.1)
            if (
                self.server.active
                or (self.thread is not None and self.thread.is_alive())
                or (self.reaper is not None and self.reaper.is_alive())
            ):
                raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        self.server.server_close()
        self.permit.close()
        if self.path.exists() and self.path.lstat().st_ino == self.inode:
            self.path.unlink()
