"""Owner-fixed guest diagnostic, not a sandbox qualification or Core GO.

Invoked only by a pinned, Task-funded preparation entrypoint in prep81f.
The existing process runner holds exec permission until exact cgroup enrolment.
No preexec_fn, container creation, service mutation, networking or cap changes.
"""

from contextlib import contextmanager
from pathlib import Path
import hashlib
import json
import os
import stat
import sys
import time

from spl._process import bounded_diagnostics, run_process_tree

SCOPE = "BOUNDED_TRUSTED_RUNC_DIAGNOSTIC81F"
ENGINE_ARGV = ["/opt/splime73/deps/usr/bin/dockerd", "--config-file", "/opt/splime73/daemon.json"]
COUNTERS = ("pids.max", "pids.current", "pids.events", "memory.current", "memory.max", "memory.events", "cpu.stat")


def failure(exc, phase):
    return dict(
        phase=phase,
        type=type(exc).__name__,
        code=str(getattr(exc, "code", type(exc).__name__)),
        errno=getattr(exc, "errno", None),
        message=str(exc)[:2048],
    )


class Deadline:
    def __init__(self):
        self.end = time.monotonic() + 10

    def remaining(self):
        left = self.end - time.monotonic()
        if left <= 0:
            raise TimeoutError("diagnostic absolute deadline before payload permission")
        return left


def bounded_read(path, cap):
    handle = Path(path).open("rb")
    primary = None
    try:
        value = handle.read(cap + 1)
        if len(value) > cap:
            raise ValueError("diagnostic_read_cap:" + str(path))
        return value
    except BaseException as exc:
        primary = exc
        raise
    finally:
        try:
            handle.close()
        except BaseException as exc:
            if primary is None:
                raise
            primary.cleanup_diagnostics = list(getattr(primary, "cleanup_diagnostics", ())) + [
                failure(exc, "read_close:" + str(path))
            ]


def pinned_executable(pin, deadline):
    """Nofollow opened identity, stable hash, independent close diagnostics."""
    path = "/opt/splime73/deps/usr/bin/runc"
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    primary = None
    try:
        before = os.fstat(fd)

        def binding(st):
            return dict(
                dev=st.st_dev,
                ino=st.st_ino,
                uid=st.st_uid,
                mode=st.st_mode,
                size=st.st_size,
                mtime_ns=str(st.st_mtime_ns),
                ctime_ns=str(st.st_ctime_ns),
            )

        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != 0
            or before.st_size != pin["bytes"]
            or before.st_mode & 0o022
        ):
            raise ValueError("diagnostic_runc_identity")
        h = hashlib.sha256()
        while chunk := os.read(fd, 65536):
            deadline.remaining()
            h.update(chunk)
        if (
            h.hexdigest() != pin["sha256"]
            or binding(before) != binding(os.fstat(fd))
            or binding(before) != binding(os.stat(path, follow_symlinks=False))
        ):
            raise ValueError("diagnostic_runc_changed")
        return binding(before)
    except BaseException as exc:
        primary = exc
        raise
    finally:
        try:
            os.close(fd)
        except BaseException as exc:
            if primary is None:
                raise
            primary.cleanup_diagnostics = list(getattr(primary, "cleanup_diagnostics", ())) + [
                failure(exc, "runc_close")
            ]


def engine_identity(cfg, proc=Path("/proc")):
    """Exact birth, executable, argv AND unified cgroup; PID alone is insufficient."""
    unit, expected = cfg["engine_unit"], cfg["engine_process"]
    leader = proc / unit["MainPID"]
    actual = dict(
        start_ticks=bounded_read(leader / "stat", 16384).decode().rsplit(")", 1)[1].split()[19],
        exe=os.readlink(leader / "exe"),
        argv=bounded_read(leader / "cmdline", 16384).decode().rstrip("\0").split("\0"),
    )
    if expected["argv"] != ENGINE_ARGV or actual != expected:
        raise ValueError("diagnostic_Engine_identity_changed")
    if bounded_read(leader / "cgroup", 4096).decode().strip() != "0::" + unit["ControlGroup"]:
        raise ValueError("diagnostic_Engine_cgroup_changed")
    return actual


def read_anchor(anchor, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=anchor)
    primary = None
    try:
        value = os.read(fd, 1025)
        if len(value) > 1024:
            raise ValueError("diagnostic_counter_cap")
        return value.decode().strip()
    except BaseException as exc:
        primary = exc
        raise
    finally:
        try:
            os.close(fd)
        except BaseException as exc:
            if primary is None:
                raise
            primary.cleanup_diagnostics = list(getattr(primary, "cleanup_diagnostics", ())) + [
                failure(exc, "counter_close:" + name)
            ]


def counters(anchor):
    return {name: read_anchor(anchor, name) for name in COUNTERS}


def engine_ceiling(cfg):
    if str(cfg.get("generation", "")).startswith(("prep82", "prep83")):
        from .qualification_profile82 import checked

        return checked(cfg.get("engine_profile82"), cfg["generation"])["guest_engine_tasks_max"]
    return 32


def version(anchor, cfg, deadline, pin, executable_identity):
    @contextmanager
    def enrolment():
        def on_spawn(child):
            deadline.remaining()
            engine_identity(cfg)
            if pinned_executable(pin, deadline) != executable_identity:
                raise ValueError("diagnostic_runc_replaced_before_GO")
            cgroup_pin = cfg["engine_cgroup_identity"]
            st = os.fstat(anchor)
            current = os.stat("/sys/fs/cgroup" + cfg["engine_unit"]["ControlGroup"], follow_symlinks=False)
            if (
                dict(dev=st.st_dev, ino=st.st_ino) != cgroup_pin
                or dict(dev=current.st_dev, ino=current.st_ino) != cgroup_pin
                or read_anchor(anchor, "pids.max") != str(engine_ceiling(cfg))
            ):
                raise ValueError("diagnostic_anchor_changed")
            fd = os.open("cgroup.procs", os.O_WRONLY | os.O_NOFOLLOW, dir_fd=anchor)
            primary = None
            try:
                value = str(child.pid).encode()
                if os.write(fd, value) != len(value):
                    raise OSError("diagnostic_short_join")
            except BaseException as exc:
                primary = exc
                raise
            finally:
                try:
                    os.close(fd)
                except BaseException as exc:
                    if primary is None:
                        raise
                    primary.cleanup_diagnostics = list(getattr(primary, "cleanup_diagnostics", ())) + [
                        failure(exc, "join_close")
                    ]
            if (
                bounded_read(Path("/proc") / str(child.pid) / "cgroup", 4096).decode().strip()
                != "0::" + cfg["engine_unit"]["ControlGroup"]
            ):
                raise ValueError("diagnostic_child_cgroup_changed")
            engine_identity(cfg)
            current = os.stat("/sys/fs/cgroup" + cfg["engine_unit"]["ControlGroup"], follow_symlinks=False)
            if dict(dev=current.st_dev, ino=current.st_ino) != cgroup_pin:
                raise ValueError("diagnostic_anchor_replaced_before_GO")
            deadline.remaining()

        yield on_spawn

    # Deadline existed before validation/Popen. No Python preexec can block the
    # parent before it owns a handle. Existing runner aborts/reaps on any gate,
    # selector, read, wait or close error and retains all independent failures.
    return run_process_tree(
        ["/opt/splime73/deps/usr/bin/runc", "--version"],
        env={"PATH": "/opt/splime73/deps/usr/bin:/usr/bin:/bin", "LANG": "C.UTF-8"},
        timeout=min(3, deadline.remaining()),
        max_output_bytes=8192,
        permission_gate=True,
        start_context=enrolment,
    )


def diagnostic(generation, plan_digest):
    started = time.monotonic()
    deadline = Deadline()  # Before every validation, process creation and GO.
    result = dict(
        scope=SCOPE,
        generation=generation,
        plan_digest=plan_digest,
        ready=False,
        Core_GO=False,
        diagnostic_only=True,
        cause_established=False,
        prior_OCI_cause="UNKNOWN",
        primary=None,
        cleanup_diagnostics=[],
        version_attempted=False,
        process_created=False,
        process_waited=False,
        pipes_closed=False,
        handles_closed=True,
        end_unknown=False,
    )
    anchor = None
    primary = None
    try:
        if (
            sys.platform != "linux"
            or os.geteuid() != 0
            or generation not in {"prep81f", "prep81g", "prep82a", "prep82b", "prep82c", "prep83a", "prep83b"}
            or len(plan_digest) != 64
            or any(x not in "0123456789abcdef" for x in plan_digest)
        ):
            raise ValueError("diagnostic_scope")
        root = Path("/opt/splime-inputs") / generation
        runtime = Path("/run/splime81") / generation
        raw = bounded_read(root / "plan.json", 65536)
        if hashlib.sha256(raw).hexdigest() != plan_digest:
            raise ValueError("diagnostic_plan_changed")
        plan = json.loads(raw)
        cfg = json.loads(bounded_read(runtime / "config.json", 16384))
        if (
            plan["generation"] != generation
            or cfg["generation"] != generation
            or cfg["plan_digest"] != plan_digest
            or (runtime / "state.json").exists()
        ):
            raise ValueError("diagnostic_generation_or_prior_payload")
        if bounded_read("/proc/sys/kernel/random/boot_id", 128).decode().strip() != cfg["boot_id"]:
            raise ValueError("diagnostic_boot_changed")
        pin = plan["artifacts"]["runc.arm64"]
        executable_identity = pinned_executable(pin, deadline)
        result["executable_pin"] = pin
        result["executable_identity"] = executable_identity
        engine_identity(cfg)
        result["Engine_process"] = cfg["engine_process"]
        result["Engine_unit"] = cfg["engine_unit"]
        cg = Path("/sys/fs/cgroup" + cfg["engine_unit"]["ControlGroup"])
        anchor = os.open(cg, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        a = os.fstat(anchor)
        if dict(dev=a.st_dev, ino=a.st_ino) != cfg["engine_cgroup_identity"]:
            raise ValueError("diagnostic_Engine_anchor_changed")
        result["before"] = counters(anchor)
        if result["before"]["pids.max"] != str(engine_ceiling(cfg)):
            raise ValueError("diagnostic_Engine_limit_changed")
        result["version_attempted"] = True
        try:
            observed = version(anchor, cfg, deadline, pin, executable_identity)
        except BaseException as exc:
            result["process_created"] = getattr(exc, "process_created", hasattr(exc, "process_waited"))
            result["process_waited"] = getattr(exc, "process_waited", False)
            result["pipes_closed"] = getattr(exc, "pipes_closed", False)
            result["end_unknown"] = result["process_created"] and (
                not result["process_waited"] or not result["pipes_closed"] or getattr(exc, "end_unknown", False)
            )
            result["output"] = bounded_diagnostics(exc)
            raise
        result.update(
            process_created=True,
            process_waited=observed.process_waited,
            pipes_closed=observed.pipes_closed,
            exit=observed.returncode,
            version_ok=observed.returncode == 0,
            output=bounded_diagnostics(observed),
        )
        engine_identity(cfg)
        deadline.remaining()
    except BaseException as exc:
        primary = exc
        result["primary"] = failure(exc, "diagnostic")
        result["cause_summary"] = getattr(exc, "cause_summary", None)
        result["cleanup_diagnostics"].extend(getattr(exc, "cleanup_diagnostics", ()))
        result["cleanup_errors"] = list(getattr(exc, "cleanup_errors", ()))
    finally:
        if anchor is not None:
            # An independent readback must not mask stderr/primary on failure.
            # The payload deadline has expired on some paths; this fixed local
            # counter read and close belong to bounded cleanup, never a new GO.
            try:
                result["after"] = counters(anchor)
            except BaseException as exc:
                result["cleanup_diagnostics"].append(failure(exc, "after_counters"))
                result["cleanup_diagnostics"].extend(getattr(exc, "cleanup_diagnostics", ()))
            try:
                os.close(anchor)
            except BaseException as exc:
                result["handles_closed"] = False
                result["cleanup_diagnostics"].append(failure(exc, "cgroup_anchor_close"))
    result["elapsed_seconds"] = time.monotonic() - started
    result["handles_closed"] = bool(
        result["handles_closed"]
        and (not result["process_created"] or result["pipes_closed"])
        and not any("close" in x.get("phase", "") for x in result["cleanup_diagnostics"])
    )
    result["process_end_known"] = not result["process_created"] or result["process_waited"]
    result["resource_end_unknown"] = bool(result["end_unknown"] or not result["handles_closed"])
    result["VM_end_proven"] = False
    result["status"] = (
        "OBSERVED_DIAGNOSTIC_ONLY" if primary is None and not result["cleanup_diagnostics"] else "DIAGNOSTIC_ERROR"
    )
    return result


def main():
    if len(sys.argv) != 3:
        return 2
    generation, plan_digest = sys.argv[1:]
    if (
        sys.platform != "linux"
        or os.geteuid() != 0
        or generation not in {"prep81f", "prep81g", "prep82a", "prep82b", "prep82c", "prep83a", "prep83b"}
        or len(plan_digest) != 64
        or any(x not in "0123456789abcdef" for x in plan_digest)
    ):
        return 2
    runtime = Path("/run/splime81") / generation

    def write_new(name, value):
        data = json.dumps(value, sort_keys=True).encode()
        fd = os.open(runtime / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        primary = None
        directory = None
        try:
            while data:
                size = os.write(fd, data)
                if size <= 0:
                    raise OSError("diagnostic_short_receipt_write")
                data = data[size:]
            os.fsync(fd)
            directory = os.open(runtime, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            os.fsync(directory)
        except BaseException as exc:
            primary = exc
            raise
        finally:
            errors = []
            for label, handle in [("receipt_close", fd), ("receipt_directory_close", directory)]:
                if handle is None:
                    continue
                try:
                    os.close(handle)
                except BaseException as exc:
                    errors.append((label, exc))
            if errors:
                if primary is None:
                    primary = errors[0][1]
                    primary.cleanup_diagnostics = [failure(exc, label) for label, exc in errors[1:]]
                    raise primary
                primary.cleanup_diagnostics = list(getattr(primary, "cleanup_diagnostics", ())) + [
                    failure(exc, label) for label, exc in errors
                ]

    # Immutable local intent prevents accidental repeat after an uncertain SSH
    # result. The canonical parent command intent remains the sole payer.
    write_new("diagnostic81f-intent.json", dict(scope=SCOPE, generation=generation, plan_digest=plan_digest))
    result = diagnostic(generation, plan_digest)
    committed = False
    try:
        write_new("diagnostic81f-result.json", result)
        committed = True
    except BaseException as exc:
        result["receipt_error"] = failure(exc, "receipt_publication")
        result["cleanup_diagnostics"].extend(getattr(exc, "cleanup_diagnostics", ()))
        result["status"] = "DIAGNOSTIC_ERROR"
    encoded = json.dumps(result, sort_keys=True)
    if len(encoded.encode()) > 60000:
        # Preserve the full local receipt, avoid replacing the first error with
        # the outer NativeCommands output cap. A summary never opens Core GO.
        encoded = json.dumps(
            dict(
                scope=SCOPE,
                status="DIAGNOSTIC_ERROR",
                Core_GO=False,
                primary=result["primary"],
                reason="diagnostic_summary_cap",
                saved_result="diagnostic81f-result.json" if committed else None,
                saved_result_committed=committed,
                receipt_error=result.get("receipt_error"),
                bytes=len(encoded.encode()),
                sha256=hashlib.sha256(encoded.encode()).hexdigest(),
            )
        )
        result["status"] = "DIAGNOSTIC_ERROR"
    print(encoded)
    return 0 if result["status"] == "OBSERVED_DIAGNOSTIC_ONLY" else 2


if __name__ == "__main__":
    raise SystemExit(main())
