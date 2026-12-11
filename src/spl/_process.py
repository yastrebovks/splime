"""Bounded subprocess execution with POSIX process-tree termination."""

from __future__ import annotations

import os
import signal
import select
import subprocess
import time
import selectors
import sys
import base64
import hashlib
from asyncio import CancelledError as AsyncCancelledError
from concurrent.futures import CancelledError as FutureCancelledError
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import IO, Callable, ContextManager
from contextlib import nullcontext

from spl._timeout import TimeoutDomain, validate_timeout_seconds

DEFAULT_TERMINATION_GRACE_SECONDS = 0.5
WINDOWS_TIMEOUT_UNSUPPORTED = (
    "finite subprocess timeouts require Windows Job Object support; "
    "timed worker execution is currently supported only on POSIX"
)


class ProcessCancelled(RuntimeError):
    def __init__(self, confirmed, stdout="", stderr=""):
        self.exit_confirmed, self.stdout, self.stderr = confirmed, stdout, stderr
        super().__init__(
            "Process cancelled after confirmed END." if confirmed else "Process cancellation END is unproven."
        )


def _group_end_confirmed(pid):
    import psutil

    for item in psutil.process_iter(["pid", "status"]):
        try:
            if os.getpgid(item.pid) == pid and item.info["status"] not in {psutil.STATUS_ZOMBIE, psutil.STATUS_DEAD}:
                return False
        except (ProcessLookupError, psutil.NoSuchProcess):
            continue
        except (PermissionError, psutil.AccessDenied):
            return False
    return True


def run_process_tree(
    command: Sequence[str],
    *,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    timeout: float | None = None,
    termination_grace_seconds: float = DEFAULT_TERMINATION_GRACE_SECONDS,
    stdout_target: int | IO[str] | None = subprocess.PIPE,
    stderr_target: int | IO[str] | None = subprocess.PIPE,
    max_output_bytes: int | None = None,
    stdin_source: int | IO | None = None,
    permission_gate: bool = False,
    supervisor_nonce: str | None = None,
    start_context: Callable[[], ContextManager[Callable[[subprocess.Popen[str]], None]]] | None = None,
    cancel_event=None,
) -> subprocess.CompletedProcess[str]:
    """Run ``command`` and terminate its complete POSIX process group on timeout.

    A finite timeout fails closed on non-POSIX systems. Windows process groups
    do not contain arbitrary descendants; equivalent support requires assigning
    the child to a Job Object at creation time.
    """

    validate_timeout_seconds(
        timeout,
        name="process timeout",
        domain=TimeoutDomain.FINITE,
        allow_none=True,
    )
    validate_timeout_seconds(
        termination_grace_seconds,
        name="termination_grace_seconds",
        domain=TimeoutDomain.NON_NEGATIVE,
        allow_none=False,
    )
    process_groups_supported = _posix_process_groups_supported()
    if cancel_event is not None:
        if not process_groups_supported or max_output_bytes is not None:
            raise RuntimeError("Cancellation requires the ordinary owned POSIX process-tree runner.")
        if cancel_event.is_set():
            raise ProcessCancelled(True)
    if timeout is not None and not process_groups_supported:
        raise RuntimeError(WINDOWS_TIMEOUT_UNSUPPORTED)

    if max_output_bytes is not None and (
        type(max_output_bytes) is not int
        or not 1 <= max_output_bytes <= 1048576
        or stdout_target != subprocess.PIPE
        or stderr_target != subprocess.PIPE
    ):
        raise ValueError("bounded output requires PIPE streams and cap1..1048576")
    if permission_gate and (max_output_bytes is None or start_context is None or not process_groups_supported):
        raise ValueError("permission gate requires bounded owned POSIX start context")
    if supervisor_nonce is not None and (
        not isinstance(supervisor_nonce, str)
        or not 1 <= len(supervisor_nonce) <= 128
        or "\0" in supervisor_nonce
        or start_context is None
        or not process_groups_supported
        or permission_gate
    ):
        raise ValueError("supervisor requires an owned POSIX start context and a bounded nonce")
    gate_read = gate_write = None
    ready_read = ready_write = None
    process = None
    permission_attempted = False
    permission_deadline = (
        time.monotonic() + timeout
        if (permission_gate or supervisor_nonce is not None) and timeout is not None
        else None
    )
    try:
        if permission_gate or supervisor_nonce is not None:
            gate_read, gate_write = os.pipe()
        if supervisor_nonce is not None:
            ready_read, ready_write = os.pipe()
        with start_context() if start_context is not None else nullcontext() as on_spawn:
            options = {}
            actual = list(command)
            if permission_gate:
                actual = [sys.executable, "-I", "-S", "-c", _EXEC_PERMISSION, str(gate_read), *command]
                options["pass_fds"] = (gate_read,)
            elif supervisor_nonce is not None:
                actual = [
                    sys.executable,
                    "-I",
                    "-S",
                    str(Path(__file__).with_name("_process_supervisor.py")),
                    supervisor_nonce,
                    str(ready_write),
                    str(gate_read),
                    *command,
                ]
                options["pass_fds"] = (ready_write, gate_read)
            process = subprocess.Popen(
                actual,
                cwd=cwd,
                env=env,
                text=True,
                stdin=stdin_source,
                stdout=stdout_target,
                stderr=stderr_target,
                start_new_session=process_groups_supported,
                **options,
            )
            if permission_gate or supervisor_nonce is not None:
                closing = gate_read
                gate_read = None
                os.close(closing)
            if supervisor_nonce is not None:
                closing = ready_write
                ready_write = None
                os.close(closing)
                remaining = max(0, permission_deadline - time.monotonic()) if permission_deadline is not None else None
                if not select.select([ready_read], [], [], remaining)[0]:
                    raise subprocess.TimeoutExpired(list(command), timeout)
                if os.read(ready_read, 1) != b"R":
                    raise RuntimeError("owned supervisor exited before readiness")
                closing = ready_read
                ready_read = None
                os.close(closing)
            if on_spawn is not None:
                try:
                    on_spawn(process)
                except BaseException as primary:
                    if max_output_bytes is None and supervisor_nonce is None:
                        _terminate_timed_out_process(process, grace_seconds=termination_grace_seconds)
                    raise
            if permission_gate or supervisor_nonce is not None:
                if permission_deadline is not None and time.monotonic() >= permission_deadline:
                    if permission_gate:
                        raise TimeoutError("permission deadline before GO")
                    raise subprocess.TimeoutExpired(list(command), timeout)
                permission_attempted = True
                assert os.write(gate_write, b"G") == 1
                closing = gate_write
                gate_write = None
                os.close(closing)
    except BaseException as primary:
        if permission_gate or supervisor_nonce is not None:
            primary.process_created = process is not None
            primary.payload_permission_sent = permission_attempted
        if max_output_bytes is not None and process is not None:
            _bounded_abort(process, primary, max_output_bytes)
        elif supervisor_nonce is not None and process is not None:
            _terminate_timed_out_process(process, grace_seconds=termination_grace_seconds)
        raise
    finally:
        errors = []
        for fd in (gate_read, gate_write, ready_read, ready_write):
            if fd is not None:
                try:
                    os.close(fd)
                except BaseException as exc:
                    errors.append(type(exc).__name__)
        if errors:
            primary = sys.exception()
            if primary is not None:
                primary.cleanup_errors = tuple(getattr(primary, "cleanup_errors", ())) + tuple(errors)
            else:
                primary = BoundedProcessError("permission_gate_close", errors)
                if process is not None:
                    _bounded_abort(process, primary, max_output_bytes)
                raise primary
    if max_output_bytes is not None:
        return _bounded_result(
            process,
            command,
            max_output_bytes,
            max(0, permission_deadline - time.monotonic()) if permission_deadline is not None else timeout,
        )
    try:
        remaining = max(0, permission_deadline - time.monotonic()) if permission_deadline is not None else timeout
        if cancel_event is None:
            stdout_text, stderr_text = process.communicate(timeout=remaining)
        else:
            finish_by = time.monotonic() + remaining if remaining is not None else None
            while True:
                if cancel_event.is_set():
                    stdout_text, stderr_text = _terminate_timed_out_process(
                        process, grace_seconds=termination_grace_seconds
                    )
                    raise ProcessCancelled(_group_end_confirmed(process.pid), stdout_text, stderr_text)
                left = None if finish_by is None else finish_by - time.monotonic()
                if left is not None and left <= 0:
                    raise subprocess.TimeoutExpired(command, timeout)
                try:
                    stdout_text, stderr_text = process.communicate(timeout=min(0.1, left) if left is not None else 0.1)
                    break
                except subprocess.TimeoutExpired:
                    continue
    except subprocess.TimeoutExpired as exc:
        stdout_text, stderr_text = _terminate_timed_out_process(
            process,
            grace_seconds=termination_grace_seconds,
        )
        assert timeout is not None
        raise subprocess.TimeoutExpired(
            command,
            timeout,
            output=stdout_text,
            stderr=stderr_text,
        ) from exc
    except ProcessCancelled:
        raise
    except BaseException:
        if process_groups_supported:
            _terminate_timed_out_process(process, grace_seconds=termination_grace_seconds)
        else:
            process.kill()
            process.communicate()
        raise

    return subprocess.CompletedProcess(
        list(command),
        process.returncode,
        stdout=stdout_text,
        stderr=stderr_text,
    )


def _terminate_timed_out_process(
    process: subprocess.Popen[str],
    *,
    grace_seconds: float,
) -> tuple[str, str]:
    """Terminate, force-kill, and reap one timed-out POSIX process group."""

    _signal_process_group(process.pid, signal.SIGTERM)
    deadline = time.monotonic() + grace_seconds
    while time.monotonic() < deadline:
        if not _process_group_exists(process.pid):
            break
        time.sleep(min(0.01, max(0.0, deadline - time.monotonic())))
    _signal_process_group(process.pid, signal.SIGKILL)
    stdout, stderr = process.communicate()
    return stdout or "", stderr or ""


def _posix_process_groups_supported() -> bool:
    return os.name == "posix"


def _process_group_exists(process_group_id: int) -> bool:
    try:
        os.killpg(process_group_id, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _signal_process_group(process_group_id: int, sig: signal.Signals) -> None:
    try:
        os.killpg(process_group_id, sig)
    except ProcessLookupError:
        return
    except PermissionError:
        # macOS can report EPERM for a process group containing only a zombie
        # leader between termination and the final wait. The leader is still
        # reaped by ``communicate`` below; a live same-user group is killable.
        return


def bounded_diagnostics(value, cap=65536, *, complete=None, truncated=False):
    """Lossless retained prefixes, one shared cap; no claim about unread bytes."""
    saved = getattr(value, "bounded_output", None)
    if saved is not None:
        return saved

    def raw(v):
        if v is None:
            return b""
        return (
            v
            if isinstance(v, bytes)
            else bytes(v)
            if isinstance(v, bytearray)
            else str(v).encode("utf-8", errors="replace")
        )

    out = raw(getattr(value, "stdout", None) if hasattr(value, "stdout") else getattr(value, "output", None))
    err = raw(getattr(value, "stderr", None))
    cut = len(out) + len(err) > cap
    out = out[:cap]
    err = err[: max(0, cap - len(out))]

    def stream(b):
        return dict(
            base64=base64.b64encode(b).decode("ascii"),
            text=b.decode("utf-8", errors="replace"),
            retained_bytes=len(b),
            retained_sha256=hashlib.sha256(b).hexdigest(),
        )

    return dict(
        schema_version=1,
        cap_bytes=cap,
        retained_bytes=len(out) + len(err),
        truncated=bool(cut or truncated),
        capture_complete=bool(complete) and not cut and not truncated,
        stdout=stream(out),
        stderr=stream(err),
        digest_scope="retained_prefix_only; unread_size_and_hash_unknown",
    )


class BoundedProcessError(RuntimeError):
    """Primary failure plus independent close/wait diagnostics; no tree-end claim."""

    def __init__(self, code, cleanup=(), output=b"", stderr=b""):
        super().__init__(code)
        self.code, self.cleanup_errors, self.output = code, tuple(cleanup), output
        self.stderr = stderr
        self.end_unknown = True


def _failure(exc, phase=None):
    return dict(
        phase=phase,
        type=type(exc).__name__,
        code=str(getattr(exc, "code", type(exc).__name__)),
        errno=getattr(exc, "errno", None),
        message=str(exc).encode("utf-8", errors="replace").decode("utf-8")[:2048],
    )


def _bounded_result(process, command, cap, timeout):
    selector = None
    parts = {"stdout": bytearray(), "stderr": bytearray()}
    primary = None
    cleanup = []
    cleanup_details = []

    def cleanup_error(phase, exc):
        cleanup.append(type(exc).__name__)
        cleanup_details.append(_failure(exc, phase))

    waited = False
    truncated = False
    deadline = time.monotonic() + timeout if timeout is not None else float("inf")
    try:
        selector = selectors.DefaultSelector()
        for stream, name in ((process.stdout, "stdout"), (process.stderr, "stderr")):
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ, name)
        while selector.get_map():
            if time.monotonic() >= deadline:
                raise BoundedProcessError("process_deadline")
            for key, _ in selector.select(min(0.05, max(0, deadline - time.monotonic()))):
                chunk = os.read(key.fileobj.fileno(), min(65536, cap + 1 - sum(map(len, parts.values()))))
                if not chunk:
                    selector.unregister(key.fileobj)
                    continue
                left = cap - sum(map(len, parts.values()))
                parts[key.data].extend(chunk[:left])
                if len(chunk) > left:
                    truncated = True
                    raise BoundedProcessError("process_output_limit")
        process.wait(timeout=max(0.001, deadline - time.monotonic()) if timeout is not None else None)
        waited = True
    except BaseException as exc:
        primary = exc
        # This Popen started its own session. Reuse existing group signalling;
        # return/wait never certifies an escaped VM/helper has ended.
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                _signal_process_group(process.pid, sig)
            except BaseException as end:
                cleanup_error("terminate:" + sig.name, end)
        try:
            process.wait(timeout=2)
            waited = True
        except BaseException as end:
            cleanup_error("wait", end)
    finally:
        for name, resource in [("stdout", process.stdout), ("stderr", process.stderr), ("selector", selector)]:
            try:
                if resource is not None:
                    resource.close()
            except BaseException as exc:
                cleanup_error("close:" + name, exc)
    output, stderr = bytes(parts["stdout"]), bytes(parts["stderr"])
    if primary is not None or cleanup:
        error = (
            primary
            if isinstance(primary, (KeyboardInterrupt, SystemExit, AsyncCancelledError, FutureCancelledError))
            else BoundedProcessError(
                getattr(primary, "code", type(primary).__name__ if primary else "process_close_unknown")
            )
        )
        error.cleanup_errors = tuple(getattr(primary, "cleanup_errors", ())) + tuple(cleanup)
        error.cleanup_diagnostics = list(getattr(primary, "cleanup_diagnostics", ())) + cleanup_details
        if error is not primary and primary is not None:
            error.cause_summary = _failure(primary, "read_wait")
        error.output = output
        error.stderr = stderr
        error.process_waited = waited
        error.pipes_closed = not cleanup
        error.end_unknown = not waited or bool(cleanup)
        error.bounded_output = bounded_diagnostics(error, cap, complete=False, truncated=truncated)
        if error is primary:
            raise error
        raise error from primary
    result = subprocess.CompletedProcess(
        list(command),
        process.returncode,
        output.decode("utf-8", errors="replace"),
        stderr.decode("utf-8", errors="replace"),
    )
    # Decoding compatibility for existing callers; durable consumers use raw bytes.
    raw = BoundedProcessError("capture", output=output, stderr=stderr)
    result.bounded_output = bounded_diagnostics(raw, cap, complete=True)
    result.process_waited = True
    result.pipes_closed = True
    return result


def _bounded_abort(process, primary, cap=65536):
    cleanup = []
    details = []
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            _signal_process_group(process.pid, sig)
        except BaseException as exc:
            cleanup.append(type(exc).__name__)
            details.append(_failure(exc, "terminate:" + sig.name))
    try:
        captured = _bounded_result(process, [], cap or 65536, 0.1)
    except BaseException as exc:
        captured = exc
        cleanup.extend(getattr(exc, "cleanup_errors", ()))
        details.extend(getattr(exc, "cleanup_diagnostics", ()))
        details.append(dict(**_failure(exc, "abort_capture"), cause=getattr(exc, "cause_summary", None)))
    primary.bounded_output = bounded_diagnostics(captured, cap or 65536, complete=False)
    primary.output = base64.b64decode(primary.bounded_output["stdout"]["base64"])
    primary.stderr = base64.b64decode(primary.bounded_output["stderr"]["base64"])
    primary.process_waited = getattr(captured, "process_waited", False)
    primary.pipes_closed = getattr(captured, "pipes_closed", False)
    primary.cleanup_errors = tuple(getattr(primary, "cleanup_errors", ())) + tuple(cleanup)
    primary.cleanup_diagnostics = list(getattr(primary, "cleanup_diagnostics", ())) + details


_EXEC_PERMISSION = "import os,sys; fd=int(sys.argv[1]); token=os.read(fd,1); os.close(fd); assert token==b'G'; os.execvpe(sys.argv[2],sys.argv[2:],os.environ)"
