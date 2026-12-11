"""Bound own OpenSSH master through its addressed mux socket, never a pidfile."""

import os
import socket
import stat
import struct
import time
from pathlib import Path
from contextlib import contextmanager
from .dispatch_process import native_argv, identity, alive
from .sandbox_adapter12 import BackendError


@contextmanager
def _socket_owner():
    """Close once without replacing a first mux/interrupt error with close failure."""
    manager = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    stream = manager.__enter__()
    try:
        yield stream
    except BaseException as primary:
        try:
            manager.__exit__(type(primary), primary, primary.__traceback__)
        except BaseException as cleanup:
            from .preparation_diagnostics79 import cause

            primary.cleanup_errors = tuple(getattr(primary, "cleanup_errors", ())) + (
                "mux_socket_close:" + type(cleanup).__name__,
            )
            primary.cleanup_diagnostics = tuple(getattr(primary, "cleanup_diagnostics", ())) + (
                dict(phase="mux_socket_close", **cause(cleanup)),
            )
        raise
    else:
        manager.__exit__(None, None, None)


def bind_forward(prefix, *, operation=None, expected_argv=None):
    """Bounded mux v4 grammar; HELLO extensions are SSH strings, not uint32s.

    Diagnostics describe only received prefixes. This binds a current live owner;
    neither an absent endpoint nor a successful CLI establishes detached end.
    """
    import base64
    import hashlib

    path = prefix / "engine-control.sock"
    phase = "endpoint_before"
    declared = None
    wire = bytearray()

    def detail(exc):
        return dict(
            kind="preparation73_mux",
            phase=phase,
            endpoint=str(path),
            operation=operation,
            declared_length=declared,
            read_bytes=len(wire),
            retained_bytes=len(wire),
            prefix_base64=base64.b64encode(wire).decode("ascii"),
            retained_sha256=hashlib.sha256(wire).hexdigest(),
            digest_scope="received_prefix_only_unread_unknown",
            cause=type(exc).__name__,
            errno=getattr(exc, "errno", None),
            message=str(exc)[:1024],
        )

    try:
        before = path.lstat()
        if not stat.S_ISSOCK(before.st_mode) or before.st_uid != os.getuid() or stat.S_IMODE(before.st_mode) != 0o600:
            raise BackendError("preparation_forward_foreign", unknown=True)
        with _socket_owner() as s:
            deadline = time.monotonic() + 2
            s.settimeout(2)
            phase = "connect"
            s.connect(str(path))

            def recv(n):
                b = b""
                while len(b) < n:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise BackendError("preparation_mux_deadline", unknown=True)
                    s.settimeout(remaining)
                    part = s.recv(n - len(b))
                    if not part:
                        raise BackendError("preparation_mux_unknown", unknown=True)
                    b += part
                    wire.extend(part)
                return b

            def packet(values):
                b = struct.pack("!" + "I" * len(values), *values)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise BackendError("preparation_mux_deadline", unknown=True)
                s.settimeout(remaining)
                s.sendall(struct.pack("!I", len(b)) + b)

            def response(name):
                nonlocal phase, declared
                phase = name + "_length"
                declared = None
                declared = struct.unpack("!I", recv(4))[0]
                if not 4 <= declared <= 1024:
                    raise BackendError("preparation_mux_unknown", unknown=True)
                phase = name + "_body"
                return recv(declared)

            phase = "hello_send"
            packet([1, 4])
            payload = response("hello")
            phase = "hello_version"
            if len(payload) < 8 or struct.unpack("!II", payload[:8]) != (1, 4):
                raise BackendError("preparation_mux_version", unknown=True)
            phase = "hello_extensions"
            offset = 8
            while offset < len(payload):
                for _ in range(2):
                    if len(payload) - offset < 4:
                        raise BackendError("preparation_mux_unknown", unknown=True)
                    size = struct.unpack("!I", payload[offset : offset + 4])[0]
                    offset += 4
                    if size > len(payload) - offset:
                        raise BackendError("preparation_mux_unknown", unknown=True)
                    offset += size
            phase = "alive_send"
            packet([0x10000004, 1])
            payload = response("alive")
            phase = "alive_reply"
            if len(payload) != 12:
                raise BackendError("preparation_mux_unknown", unknown=True)
            kind, request, pid = struct.unpack("!III", payload)
            if kind != 0x80000005 or request != 1 or not 2 <= pid <= 2**31 - 1:
                raise BackendError("preparation_mux_unknown", unknown=True)
        phase = "endpoint_after"
        after = path.lstat()
        if (
            (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino)
            or not stat.S_ISSOCK(after.st_mode)
            or after.st_uid != os.getuid()
            or stat.S_IMODE(after.st_mode) != 0o600
        ):
            raise BackendError("preparation_mux_replaced", unknown=True)
        phase = "owner_argv"
        if time.monotonic() >= deadline:
            raise BackendError("preparation_mux_deadline", unknown=True)
        argv = native_argv(pid)
        if (
            not argv
            or argv[0] != "/usr/bin/ssh"
            or str(path) not in argv
            or str(prefix / "docker.sock") + ":/run/splime73/engine.sock" not in argv
        ):
            raise BackendError("preparation_forward_foreign", unknown=True)
        if expected_argv is not None and argv != expected_argv:
            raise BackendError("preparation_forward_foreign", unknown=True)
        phase = "owner_witness"
        w = identity(pid, argv[0])
        if w.get("argv") != argv or not alive(w):
            raise BackendError("preparation_forward_unknown", unknown=True)
        if time.monotonic() >= deadline:
            raise BackendError("preparation_mux_deadline", unknown=True)
        return w
    except BaseException as exc:
        exc.diagnostics = tuple(getattr(exc, "diagnostics", ())) + (detail(exc),)
        from asyncio import CancelledError as AsyncCancelledError
        from concurrent.futures import CancelledError as FutureCancelledError

        if isinstance(exc, (KeyboardInterrupt, SystemExit, AsyncCancelledError, FutureCancelledError)):
            raise
        if isinstance(exc, BackendError):
            raise
        from .preparation_diagnostics79 import cause

        error = BackendError("preparation_mux_unknown", unknown=True)
        error.diagnostics = exc.diagnostics
        # The wrapper adds a typed protocol failure, while the original IO and
        # independently failed close remain machine-readable through Runner.
        error.cause_summary = cause(exc)
        error.errno = getattr(exc, "errno", None)
        for name in (
            "resource_refusal",
            "admission_refusal",
            "cleanup_errors",
            "cleanup_diagnostics",
            "secondary_diagnostics",
        ):
            if hasattr(exc, name):
                setattr(error, name, getattr(exc, name))
        raise error from exc


def verify_engine_channel(prefix, expected, *, socket_binding, helper, vm_witnesses, deadline=None):
    """Prove readback over the newly owned endpoint, not merely its listener.

    Bounded existing HTTP transport; no discovery/redirect/retry/Engine writes.
    Native witnesses and both endpoint inode checks remain distinct from guest
    JSON evidence. This establishes channel identity, never backend qualification.
    """
    from .sandbox_adapter12 import OwnedUnixTransport
    from .validation import loads

    def check():
        try:
            st = prefix.lstat()
            s = (prefix / "docker.sock").lstat()
        except OSError as exc:
            error = BackendError("preparation_socket_unavailable", unknown=True)
            error.diagnostics = (dict(stage="endpoint_recheck", cause=type(exc).__name__, errno=exc.errno),)
            raise error from exc
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o700:
            raise BackendError("preparation_control_storage_foreign", unknown=True)
        if (
            not stat.S_ISSOCK(s.st_mode)
            or s.st_uid != os.getuid()
            or stat.S_IMODE(s.st_mode) != 0o600
            or (s.st_dev, s.st_ino) != (socket_binding["dev"], socket_binding["ino"])
        ):
            raise BackendError("preparation_socket_replaced", unknown=True)
        if not vm_witnesses or not helper or not all(alive(w) for w in [helper, *vm_witnesses]):
            raise BackendError("preparation_channel_owner_unknown", unknown=True)

    check()
    transport = OwnedUnixTransport(prefix, deadline=deadline)

    def get(path):
        check()
        status, raw = transport.request("GET", "/v1.47/" + path, b"", 65536)
        check()
        if status != 200:
            raise BackendError("preparation_engine_http_" + str(status), unknown=True)
        try:
            return loads(raw, max_bytes=65536)
        except Exception:
            raise BackendError("preparation_engine_protocol", unknown=True) from None

    try:
        version = get("version")
        info = get("info")
        if type(version) is not dict or type(info) is not dict:
            raise BackendError("preparation_engine_protocol", unknown=True)
        if (
            version.get("Version") != expected["version"]
            or version.get("ApiVersion") != expected["api"]
            or expected["version"] != "27.5.1"
            or expected["api"] != "1.47"
        ):
            raise BackendError("preparation_engine_version", unknown=True)
        if info.get("ID") != expected["id"]:
            raise BackendError("preparation_engine_identity", unknown=True)
        if info.get("DockerRootDir") != expected["root"] or expected["root"] != "/opt/splime73/docker-data":
            raise BackendError("preparation_engine_root", unknown=True)
        check()
        return dict(
            daemon=dict(expected),
            socket=socket_binding,
            readback=["/v1.47/version", "/v1.47/info"],
            backend_qualified=False,
        )
    except BackendError as exc:
        exc.unknown = True
        raise
