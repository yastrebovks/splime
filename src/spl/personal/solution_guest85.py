"""Untrusted source executes only here, inside the qualified guest container.

Each Core/validator is a separate child through the existing Core worker. Host
never imports candidate, unpickles output or trusts artifacts/paths from it.
External WD owns the complete process-tree deadline; child timeout is secondary.
"""


class WorkerExit(Exception):
    def __init__(self, code, traceback=None):
        self.code = code
        self.traceback = traceback
        super().__init__("worker_exit")


def bounded_traceback(raw, entrypoint):
    """Untrusted diagnostic only: object frames and bounded exception text.

    Source lines, local variables and host paths are not exported.
    This display data is never an execution/END or validation proof.
    """
    import re
    import builtins

    if not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,127}", entrypoint):
        return None
    text = raw.decode("utf-8", "replace")
    frames = re.findall(
        r'^\s*File "(?:[^"\n]*\.yaml|<Object [A-Za-z_][A-Za-z_0-9]{0,127}>)", line ([1-9][0-9]{0,5}), in ([A-Za-z_][A-Za-z_0-9]{0,127})\s*$',
        text,
        re.M,
    )[-12:]
    exceptions = re.findall(r"^([A-Za-z_][A-Za-z_0-9]{0,79})(?::([^\n]*))?$", text, re.M)
    error = next(
        (
            (name, message)
            for name, message in reversed(exceptions)
            if isinstance(getattr(builtins, name, None), type) and issubclass(getattr(builtins, name), BaseException)
        ),
        None,
    )
    if not frames or not error:
        return None
    kind, message = error
    message = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", message)
    message = re.sub(r"[\x00-\x1f\x7f]", "", message).strip()
    # Absolute paths have no finite list of roots (mounted volumes included).
    # Preserve ordinary prose/ratios and URLs; redact POSIX, drive and UNC paths.
    message = re.sub(
        r'(?<![\w:/\\])(?:/(?!/)[^\s\'"<>]+|[A-Za-z]:[\\/][^\s\'"<>]+|\\\\[^\s\'"<>]+)', "<path>", message
    )[:512]
    return (
        "Traceback (most recent call last):\n"
        + "".join(f'  File "<Object {entrypoint}>", line {line}, in {name}\n' for line, name in frames)
        + kind
        + (": " + message if message else "")
    )


def refusal(exc):
    """Bounded wrapper facts; only WorkerExit carries diagnostic exception text."""
    if isinstance(exc, WorkerExit):
        return dict(kind="worker_exit", exit_code=exc.code, **({"traceback": exc.traceback} if exc.traceback else {}))
    if isinstance(exc, OSError):
        return dict(kind="output_io_refused", errno=exc.errno)
    return dict(kind="runtime_refused", exception=type(exc).__name__[:80])


def require_empty_artifacts(path):
    """Data-only result profile exports no undeclared files, even after exit."""
    import os

    fd = None
    primary = None
    try:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return
        with os.scandir(fd) as entries:
            if next(entries, None) is not None:
                raise RuntimeError("undeclared_solution_artifact")
    except BaseException as exc:
        primary = exc
        raise
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except BaseException as exc:
                if primary is None:
                    raise
                primary.cleanup_errors = tuple(getattr(primary, "cleanup_errors", ())) + (exc,)


def main():
    import os
    import sys
    import signal
    import json
    import hashlib
    import stat
    import subprocess
    import time
    from pathlib import Path
    from .validation import loads, canonical
    from .solution_qualification12 import literal

    if sys.platform != "linux" or not Path("/.dockerenv").is_file() or os.getuid() != 65532:
        raise RuntimeError("guest_only_unqualified_on_host")
    if len(sys.argv) != 3 or sys.argv[1] != "--request-json":
        raise RuntimeError("closed_guest_protocol")
    req = loads(sys.argv[2].encode(), max_bytes=65536)
    if (
        set(req) != {"protocol", "binding", "core_refs", "cases", "deadline_ms"}
        or type(req["protocol"]) is not int
        or req["protocol"] != 2
        or type(req["deadline_ms"]) is not int
        or not 1 <= req["deadline_ms"] <= 30000
    ):
        raise RuntimeError("closed_guest_protocol")
    deadline = time.monotonic() + req["deadline_ms"] / 1000
    signal.signal(signal.SIGALRM, lambda *_: os._exit(124))
    signal.setitimer(signal.ITIMER_REAL, req["deadline_ms"] / 1000)

    def read(path, cap):
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            st = os.fstat(fd)
            raw = os.read(fd, cap + 1)
            now = os.fstat(fd)
            if (
                not stat.S_ISREG(st.st_mode)
                or st.st_nlink != 1
                or len(raw) > cap
                or (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
                != (now.st_dev, now.st_ino, now.st_size, now.st_mtime_ns)
            ):
                raise RuntimeError("unsafe_output")
            return raw
        finally:
            os.close(fd)

    bundle = loads(read("/inputs/bundle.json", 32768), max_bytes=32768)
    if (
        bundle.get("schema_version") != 3
        or bundle["manifest_digest"] != req["binding"]["manifest_digest"]
        or req["core_refs"] != [bundle["core_ref"]]
    ):
        raise RuntimeError("prepared_bundle_mismatch")
    used = seq = 0

    def emit(event, cid, status, value):
        nonlocal used, seq
        literal(value)
        seq += 1
        raw = (
            canonical(
                dict(protocol=2, binding=req["binding"], seq=seq, event=event, case_id=cid, status=status, value=value)
            )
            + b"\n"
        )
        used += len(raw)
        if used > 65536:
            raise RuntimeError("bounded_record_stream")
        sys.stdout.buffer.write(raw)
        sys.stdout.buffer.flush()

    def execute(entry, value, path):
        from spl.daemon.runtime_backend import worker_args

        version = entry["core_ref"]["version_id"]
        from .validation import validate

        validate("core_object_version_id", version)
        source = Path("/inputs") / (version + ".yaml")
        if hashlib.sha256(read(source, 32768)).hexdigest() != entry["source_sha256"]:
            raise RuntimeError("opaque_source_changed")
        path.mkdir(mode=0o700)
        (path / "input.json").write_bytes(canonical(dict(args=[], kwargs=value)))
        (path / "remote.json").write_text("{}")
        (path / "env.json").write_text("[]")
        argv = [
            sys.executable,
            "-I",
            "-B",
            "-m",
            "spl.daemon.worker",
            *worker_args(
                object_yaml_path=str(source),
                entrypoint=entry["entrypoint"],
                input_path=str(path / "input.json"),
                result_path=str(path / "result.json"),
                artifacts_dir=str(path / "artifacts"),
                env_spec_path=str(path / "env.json"),
                remote_signatures_path=str(path / "remote.json"),
                daemon_url="http://127.0.0.1:0",
            ),
        ]
        # Regular capped guest logs never become protocol records. FD ownership stays
        # inside the container; all descendants are covered by external cgroup END.
        with (path / "candidate.log").open("xb") as log:
            child = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                close_fds=True,
                env={"PATH": "/opt/python/bin:/usr/bin:/bin", "LANG": "C", "PYTHONNOUSERSITE": "1"},
            )
            try:
                code = child.wait(timeout=max(0.001, deadline - time.monotonic()))
            except BaseException:
                child.kill()
                child.wait(timeout=1)
                raise
        if code != 0:
            try:
                trace = bounded_traceback(read(path / "candidate.log", 65536), entry["entrypoint"])
            except (OSError, RuntimeError):
                trace = None
            raise WorkerExit(code, trace)
        out = loads(read(path / "result.json", 65536), max_bytes=65536)
        if type(out) is not dict or set(out) != {"result", "artifacts"} or out["artifacts"] != {}:
            raise RuntimeError("data_only_result")
        require_empty_artifacts(path / "artifacts")
        literal(out["result"])
        return out["result"]

    for case in req["cases"]:
        from .validation import validate

        validate("personal_id", case["id"])
        emit("case_started", case["id"], "started", None)
        try:
            value = execute(bundle, case["input"], Path("/output") / case["id"])
            for i, v in enumerate(bundle["validators"]):
                good = execute(
                    v["entry"], dict(input=case["input"], output=value), Path("/output") / (case["id"] + "-v" + str(i))
                )
                if good != {"valid": True}:
                    raise RuntimeError("owner_validator_rejected")
            status = "ok"
        except Exception as exc:
            status = "runtime_refused"
            value = dict(diagnostic=refusal(exc))
        emit("case_result", case["id"], status, value)
    emit("batch_end", None, "complete", None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
