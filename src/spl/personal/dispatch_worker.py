"""Explicit owned supervisor and ready/GO Core child, never run on import.

The existing daemon.worker performs exact Core deserialization/invocation and
JSON adapters. This module supplies lifecycle/fencing/durability, not a Core.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import os
from pathlib import Path
import resource
import select
import stat
import subprocess
import sys
import time
from typing import Any, Callable

from spl.daemon.personal_admission import PersonalAdmission
from spl.daemon.host_resources import HostAccess
from spl.daemon.runtime_backend import worker_args
from .dispatch import publish_result
from .dispatch_contract import validate_result
from .dispatch_process import (
    alive,
    boot_identity,
    child_environment,
    elapsed_ms,
    group_members,
    identity,
    publish,
    read_json,
    snapshot,
    terminate_owned,
)
from .dispatch_store import DispatchStore
from .errors import ErrorCode, PersonalError
from .local_registry import LocalRegistry
from .validation import new_id, timestamp, utc_now


def write_source(path: Path, raw: bytes) -> None:
    if len(raw) > 131072:
        raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
    if path.exists():
        if path.is_symlink() or path.read_bytes() != raw:
            raise PersonalError(ErrorCode.PIN_MISSING)
        return
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb", closefd=False) as out:
            out.write(raw)
            out.flush()
            os.fsync(fd)
    finally:
        os.close(fd)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def run_core(run_dir: Path, nonce: str) -> int:
    ready = {
        "nonce": nonce,
        "process": identity(os.getpid(), nonce),
        "attempt_id": read_json(run_dir / "personal-dispatch.json")["key"],
    }
    publish(run_dir / "personal-ready.json", ready)
    readable, _, _ = select.select([sys.stdin.buffer], [], [], 5)
    go = sys.stdin.buffer.readline(128) if readable else b""
    if go != ("GO " + nonce + "\n").encode():
        publish(
            run_dir / "personal-core-done.json",
            {"nonce": nonce, "started": False, "returncode": 78, "active_ms": 0, "raw_sha256": None},
        )
        return 78
    start = time.monotonic_ns()
    publish(run_dir / "personal-start.json", {"nonce": nonce, "boot": boot_identity(), "monotonic_ns": start})
    # Per-file byte bound on this owned trusted child, not a sandbox or a host cap.
    resource.setrlimit(resource.RLIMIT_FSIZE, (65536, 65536))
    resource.setrlimit(resource.RLIMIT_CPU, (6, 6))
    code = 1
    raw_hash = None
    try:
        from spl.daemon.worker import main as existing_worker

        code = existing_worker(
            worker_args(
                object_yaml_path=str(run_dir / "personal-object.yaml"),
                entrypoint=read_json(run_dir / "personal-call.json")["entrypoint"],
                input_path=str(run_dir / "input.json"),
                result_path=str(run_dir / "result.json"),
                artifacts_dir=str(run_dir / "artifacts"),
                env_spec_path=str(run_dir / "personal-env.json"),
                remote_signatures_path=str(run_dir / "personal-remote.json"),
                daemon_url="http://127.0.0.1:0",
            )
        )
        result = read_json(run_dir / "result.json")
        if set(result) != {"result", "artifacts"} or result["artifacts"] != {}:
            raise PersonalError(ErrorCode.RESULT_INVALID)
        fd = os.open(run_dir / "result.json", os.O_RDONLY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        raw_hash = hashlib.sha256((run_dir / "result.json").read_bytes()).hexdigest()
    except BaseException:
        code = 1
    publish(
        run_dir / "personal-core-done.json",
        {"nonce": nonce, "started": True, "returncode": code, "active_ms": elapsed_ms(start), "raw_sha256": raw_hash},
    )
    return code


def supervise(
    home: Path,
    task_id: str,
    attempt_id: str,
    nonce: str,
    *,
    reserve_bytes: int = 10_737_418_240,
    observe_only: bool = False,
    fault: Callable[[str], None] = lambda _: None,
) -> int:
    import json
    import sqlite3

    registry = store = admission = host = None
    child: subprocess.Popen[bytes] | None = None
    child_bound = False
    old_child = None
    slot = -1
    pipe = None
    writer = None
    deferred_start = False
    run_dir = None
    launch = None
    diagnostic = None
    phase = "launch_binding"
    try:
        from .validation import digest, loads, validate

        launch = loads(os.environ.get("SPL_PERSONAL_DISPATCH_BINDING", "").encode(), max_bytes=4096)
        required = {
            "schema_version",
            "home",
            "scope",
            "task_id",
            "attempt_id",
            "run_id",
            "nonce",
            "dispatch_digest",
            "host",
        }
        if (
            not isinstance(launch, dict)
            or set(launch) != required
            or launch["schema_version"] != 1
            or launch["home"] != str(home)
            or home != home.resolve()
            or launch["task_id"] != task_id
            or launch["attempt_id"] != attempt_id
            or launch["nonce"] != nonce
        ):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        binding = json.loads(os.environ["SPL_PERSONAL_HOST_BINDING"])
        if launch["host"] != binding or os.environ["SPL_PERSONAL_HOST_ROOT"] != binding["root"]:
            raise PersonalError(ErrorCode.IDENTITY_MISMATCH)
        scope = launch["scope"]
        if not isinstance(scope, dict) or set(scope) != {"installation_id", "project_id", "owner_id", "caller_id"}:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        validate("personal_id", scope["caller_id"])
        phase = "store_identity"
        if not (home / "personal.sqlite3").is_file():
            raise PersonalError(ErrorCode.MISSING_ENTITY)
        host = HostAccess(Path(binding["root"]), binding["authority_id"], binding["epoch"])
        registry = LocalRegistry(home / "core")
        store = DispatchStore(
            home,
            scope["installation_id"],
            scope["project_id"],
            scope["owner_id"],
            core_version_exists=registry.exists,
            reserve_bytes=reserve_bytes,
        )
        from .context_guard import check as context_check

        store.context09_guard = lambda c, ctx: context_check(store, host, c, ctx)
        d = store.dispatch(task_id, attempt_id)
        if (
            d is None
            or d["document"]["scope"] != scope
            or d["run_id"] != launch["run_id"]
            or d["digest"] != launch["dispatch_digest"]
        ):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        admission = PersonalAdmission(registry.store, scope, fault=fault)
        key, hashed = attempt_id, d["digest"]
        row = admission.required(key, hashed)
        if row["document"] != d["document"] or row["run_id"] != d["run_id"] or digest(row["document"]) != hashed:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        run = registry.store.get_run(d["run_id"])
        run_dir = Path(run["run_dir"])
        marker = read_json(run_dir / "personal-dispatch.json")
        if (
            run_dir.resolve() != Path.cwd().resolve()
            or marker["key"] != key
            or marker["scope_digest"] != digest(scope)
            or marker["digest"] != hashed
        ):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        lease = host.linked(attempt_id)
        preparation = json.loads(lease["prep"]) if lease and lease["prep"] else None
        if (
            lease is None
            or lease["scope"] != "personal:" + scope["installation_id"]
            or json.loads(lease["consumer"]).get("task_id") != task_id
            or preparation is None
            or preparation["pid"] != os.getpid()
            or preparation["nonce"] != nonce
            or not alive(preparation)
        ):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        # Revalidate the authority epoch before claim, even when the caller supplied a binding.
        with host.transaction():
            pass
        if d["result"] is not None or row["outcome"] is not None:
            return 0
        phase = "before_claim"
        fault("supervisor_before_claim")
        row = admission.required(key, hashed)
        if row is None or row["outcome"] is not None:
            return 0
        old_child = row["child_identity"]
        # Recover a ready witness committed by the child before a controller
        # died between Popen and recording its identity. The child has no GO.
        if old_child is None and (run_dir / "personal-ready.json").exists():
            witness = read_json(run_dir / "personal-ready.json")
            if witness.get("attempt_id") == attempt_id:
                old_child = witness["process"]
        if observe_only and old_child is None:
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        if old_child is None:
            slot = os.open(registry.store.home / "personal-serial.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            info = os.fstat(slot)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            try:
                fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                host.defer_bootstrap(lease["key"])
                return 75
            # A descendant need not inherit flock's descriptor. After an
            # owner crash the durable, unresolved start remains the fence.
            # Recovery must resolve that same dispatch before another starts.
            with registry.store._storage._lock:
                blocked = registry.store._storage._conn.execute(
                    "SELECT 1 FROM personal_dispatch_inbox WHERE key<>? AND outcome IS NULL AND start_permitted=1 LIMIT 1",
                    (key,),
                ).fetchone()
            if blocked:
                host.defer_bootstrap(lease["key"])
                return 75
        writer = admission.claim(key, hashed, identity(os.getpid(), nonce), alive)
        phase = "after_claim"
        store.adopt_dispatch(
            task_id, attempt_id, writer, lambda: admission.required(key, hashed)["writer_token"] == writer
        )
        fault("supervisor_claimed")
        if old_child is None:
            profile = store.profile(d["profile_digest"])
            core = registry.store.get_object_version(d["document"]["core_version_id"], include_yaml=True)
            if (
                core["yaml_sha256"] != d["document"]["core_sha256"]
                or hashlib.sha256(core["yaml"].encode()).hexdigest() != core["yaml_sha256"]
            ):
                raise PersonalError(ErrorCode.PIN_MISSING)
            if Path(core["env_python"]).absolute() != Path(sys.executable).absolute():
                raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
            write_source(run_dir / "personal-object.yaml", core["yaml"].encode())
            publish(run_dir / "personal-call.json", {"entrypoint": run["entrypoint"]})
            publish(run_dir / "personal-env.json", [])
            publish(run_dir / "personal-remote.json", {})
            child_nonce = new_id()
            out = os.fdopen(
                os.open(run_dir / "personal-stdout.log", os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600),
                "wb",
            )
            err = None
            try:
                err = os.fdopen(
                    os.open(
                        run_dir / "personal-stderr.log", os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600
                    ),
                    "wb",
                )
                with host.start_fence(lease["key"], preparation=True, child_bootstrap=True) as bind_child:
                    # Identity and ready share the child's five-second GO
                    # window. Limit identity acquisition under the host fence
                    # to three seconds: other users of its lock time out at
                    # five, and readiness/cleanup still need time to finish.
                    startup_deadline = time.monotonic() + 5
                    identity_deadline = time.monotonic() + 3
                    child = subprocess.Popen(
                        [
                            sys.executable,
                            "-m",
                            "spl.personal.dispatch_worker",
                            "execute",
                            "--run-dir",
                            str(run_dir),
                            "--nonce",
                            child_nonce,
                        ],
                        cwd=run_dir,
                        env=child_environment(run_dir / "tmp", binding),
                        stdin=subprocess.PIPE,
                        stdout=out,
                        stderr=err,
                        start_new_session=True,
                        pass_fds=(slot,),
                    )
                    phase = "child_identity"
                    while True:
                        try:
                            phase = "child_identity"
                            old_child = identity(child.pid, child_nonce)
                            phase = "child_bind"
                            bind_child(old_child)
                            child_bound = True
                            break
                        except PersonalError as exc:
                            if (
                                exc.code != ErrorCode.PROCESS_UNCERTAIN
                                or child.poll() is not None
                                or time.monotonic() >= identity_deadline
                            ):
                                raise
                            time.sleep(0.01)
            finally:
                out.close()
                if err is not None:
                    err.close()
            pipe = child.stdin
            fault("supervisor_child_spawned")
            phase = "child_ready"
            ready: dict[str, Any] | None = None
            while time.monotonic() < startup_deadline:
                if (run_dir / "personal-ready.json").exists():
                    candidate = read_json(run_dir / "personal-ready.json")
                    if candidate["nonce"] == child_nonce:
                        ready = candidate
                        break
                current = snapshot(child.pid)
                if current is None or current["state"].startswith("Z"):
                    break
                time.sleep(0.025)
            if ready is None:
                raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
            old_child = ready["process"]
            phase = "child_ready_binding"
            host.attach_ready(lease["key"], old_child)
            phase = "child_admission"
            admission.mutate(key, hashed, writer, {"child_identity": old_child, "state": "starting"})
            fault("supervisor_before_start")
            with host.start_fence(lease["key"]) as bind_host:
                store.start_dispatch(
                    task_id, attempt_id, writer, old_child, lambda: admission.mark_started(key, hashed, writer)
                )
                bind_host(old_child)
                fault("supervisor_after_start_before_GO")
                row = admission.required(key, hashed)
                if not row["cancel_requested"]:
                    assert pipe is not None
                    pipe.write(("GO " + child_nonce + "\n").encode())
                    pipe.flush()
                assert pipe is not None
                pipe.close()
                pipe = None
            fault("supervisor_after_GO")
        else:
            profile = store.profile(d["profile_digest"], authorized=False)
            row = admission.required(key, hashed)
            if row["child_identity"] is None:
                admission.mutate(key, hashed, writer, {"child_identity": old_child})
        started = time.monotonic()
        cancelled = False
        ended = False
        # Poll only this existing child; a recovery supervisor never computes again.
        while time.monotonic() - started < 13:
            row = admission.required(key, hashed)
            if row["writer_token"] != writer:
                return 76
            done: dict[str, Any] | None = None
            if (run_dir / "personal-core-done.json").exists():
                candidate = read_json(run_dir / "personal-core-done.json")
                if candidate.get("nonce") == old_child["nonce"]:
                    done = candidate
            current = snapshot(old_child["pid"])
            child_live = alive(old_child)
            if done is not None and not child_live:
                ended = (
                    terminate_owned(old_child, child=child)
                    if child is not None
                    else not any(not r["state"].startswith("Z") for r in group_members(old_child["pgid"]))
                )
                break
            expired = timestamp(utc_now()) >= timestamp(d["document"]["deadline"])
            start_path = run_dir / "personal-start.json"
            if start_path.exists():
                mark = read_json(start_path)
                expired = expired or (
                    mark.get("boot") == boot_identity() and elapsed_ms(mark["monotonic_ns"]) > profile["max_runtime_ms"]
                )
            if row["cancel_requested"] or expired:
                cancelled = bool(row["cancel_requested"])
                ended = terminate_owned(old_child, child=child)
                break
            if current is None or current["state"].startswith("Z"):
                ended = terminate_owned(old_child, child=child) if child else not group_members(old_child["pgid"])
                break
            time.sleep(0.04)
        if not ended and child is not None:
            ended = terminate_owned(old_child, child=child)
        returncode = child.wait(timeout=1) if child is not None and ended else None
        outcome = {
            "run_id": d["run_id"],
            "epoch": d["epoch"],
            "status": "needs_review",
            "reason": "process_or_result_unknown",
            "active_ms": None,
            "returncode": returncode,
        }
        done = (
            read_json(run_dir / "personal-core-done.json") if (run_dir / "personal-core-done.json").exists() else None
        )
        if ended and done and done.get("nonce") == old_child["nonce"]:
            outcome["active_ms"] = done["active_ms"]
            outcome["returncode"] = done["returncode"]
            if not done["started"]:
                outcome.update(
                    status="cancelled" if row["cancel_requested"] else "retryable",
                    reason="cancelled_before_start" if row["cancel_requested"] else "worker_not_started",
                )
            elif done["returncode"] == 0:
                raw = read_json(run_dir / "result.json")
                if (
                    set(raw) != {"result", "artifacts"}
                    or raw["artifacts"] != {}
                    or hashlib.sha256((run_dir / "result.json").read_bytes()).hexdigest() != done["raw_sha256"]
                ):
                    raise PersonalError(ErrorCode.RESULT_INVALID)
                validate_result(profile["result_schema"], raw["result"])
                if admission.required(key, hashed)["writer_token"] != writer:
                    raise PersonalError(ErrorCode.REVISION_CONFLICT)
                fault("supervisor_before_result_publication")
                artifact = publish_result(store, task_id, raw["result"])
                from .task_tools import validate_artifact

                validation = validate_artifact(store, task_id, raw["result"], artifact)
                outcome.update(
                    status="succeeded",
                    reason="validated_result",
                    value=raw["result"],
                    artifact=artifact,
                    validation=validation,
                    core_version_id=d["document"]["core_version_id"],
                )
                fault("supervisor_after_result_publication")
            else:
                outcome.update(
                    status="cancelled" if row["cancel_requested"] else "retryable",
                    reason="tool_cancelled" if row["cancel_requested"] else "tool_failed_known",
                )
        elif ended and cancelled:
            end_mark = (
                read_json(run_dir / "personal-start.json") if (run_dir / "personal-start.json").exists() else None
            )
            if end_mark and end_mark.get("boot") == boot_identity():
                outcome.update(
                    status="cancelled", reason="proven_group_ended", active_ms=elapsed_ms(end_mark["monotonic_ns"])
                )
            elif not row["start_permitted"]:
                outcome.update(status="cancelled", reason="never_started", active_ms=0)
        if outcome["active_ms"] is not None and outcome["active_ms"] > 15000:
            outcome.update(
                status="needs_review",
                reason="observed_duration_overshoot",
                observed_active_ms=outcome["active_ms"],
                active_ms=None,
            )
        fault("supervisor_before_result_commit")
        outcome = admission.complete(key, hashed, writer, outcome)
        fault("supervisor_before_personal_terminal")
        store.finish_dispatch(task_id, attempt_id, writer_token=writer, outcome=outcome)
        return 0
    except (PersonalError, OSError, RuntimeError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        # Only the parent's exact nonce/lineage-correlated wait can authorize settlement.
        # This bounded diagnostic is explanatory and grants no execution capability.
        diagnostic = {
            "schema_version": 1,
            "task_id": task_id,
            "attempt_id": attempt_id,
            "nonce": nonce,
            "run_id": launch.get("run_id") if isinstance(launch, dict) else None,
            "dispatch_digest": launch.get("dispatch_digest") if isinstance(launch, dict) else None,
            "pid": os.getpid(),
            "phase": phase,
            "primary": {
                "type": type(exc).__name__,
                "code": exc.code.value if isinstance(exc, PersonalError) else "startup_io_failed",
            },
            "child_pid": child.pid if child is not None else None,
            "child_bound": child_bound,
            "cleanup_errors": [],
        }
        try:
            mark = read_json(Path.cwd() / "personal-dispatch.json")
            if mark.get("key") == attempt_id:
                diagnostic["dispatch_digest"] = mark["digest"]
                diagnostic["run_id"] = Path.cwd().name
            # cwd is the owned Popen directory, not a caller-supplied diagnostic path.
            publish(Path.cwd() / ("personal-startup-" + nonce + ".json"), diagnostic)
        except (OSError, ValueError, PersonalError) as diagnostic_error:
            diagnostic["cleanup_errors"].append(type(diagnostic_error).__name__)
        if child is not None and not child_bound:
            # This owned fixed execute process has no GO pipe publication yet.
            # An identity observation alone is not a committed Host binding.
            # No PID adoption: close its own pipe, wait/kill only this Popen.
            ended = False
            if child.stdin is not None:
                try:
                    child.stdin.close()
                except OSError as cleanup:
                    diagnostic["cleanup_errors"].append(
                        {"operation": "unpublished_pipe_close", "type": type(cleanup).__name__}
                    )
            try:
                try:
                    code = child.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    child.kill()
                    code = child.wait(timeout=2)
                host.record_child_bootstrap_wait(lease["key"], nonce, child.pid, code)
                ended = True
            except (OSError, subprocess.SubprocessError, PersonalError, sqlite3.Error) as cleanup:
                diagnostic["cleanup_errors"].append(
                    {"operation": "unpublished_child_wait", "type": type(cleanup).__name__}
                )
        elif child is not None and old_child is not None:
            if pipe is not None:
                try:
                    pipe.close()
                except OSError as cleanup:
                    diagnostic["cleanup_errors"].append({"operation": "pipe_close", "type": type(cleanup).__name__})
                pipe = None
            # EOF before GO is a proved non-start, not an unknown effect.
            if not admission.required(key, hashed)["start_permitted"]:
                try:
                    child.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    pass
            ended = terminate_owned(old_child, child=child)
        else:
            ended = old_child is None
        if writer is not None:
            row = admission.required(key, hashed)
            if (
                isinstance(exc, PersonalError)
                and exc.code == ErrorCode.RESOURCE_WAIT
                and ended
                and not row["start_permitted"]
            ):
                # Pause/cap changed before GO: retain the same Run/Attempt and no charge.
                if old_child is None:
                    host.defer_bootstrap(lease["key"])
                else:
                    host.requeue_unstarted(lease["key"])
                deferred_start = True
                admission.mutate(key, hashed, writer, {"child_identity": None, "state": "accepted"})
                for name in [
                    "personal-ready.json",
                    "personal-core-done.json",
                    "personal-stdout.log",
                    "personal-stderr.log",
                ]:
                    path = run_dir / name
                    if path.exists():
                        path.rename(
                            run_dir / ("host-deferred-" + (old_child["nonce"] if old_child else nonce) + "-" + name)
                        )
                return 75

            if row and row["outcome"] is None and row["writer_token"] == writer:
                reason = exc.code.value if isinstance(exc, PersonalError) else "runtime_observation_failed"
                never_started = ended and not row["start_permitted"]
                status = ("cancelled" if row["cancel_requested"] else "failed") if never_started else "needs_review"
                outcome = {
                    "run_id": d["run_id"],
                    "epoch": d["epoch"],
                    "status": status,
                    "reason": "cancelled_before_start" if never_started and row["cancel_requested"] else reason,
                    "active_ms": 0 if never_started else None,
                    "returncode": None,
                }
                outcome = admission.complete(key, hashed, writer, outcome)
                store.finish_dispatch(task_id, attempt_id, writer_token=writer, outcome=outcome)
        return 1
    finally:
        cleanup_errors = []
        if host is not None and old_child is not None and not deferred_start:
            try:
                host.release(lease["key"])
            except (PersonalError, OSError, RuntimeError, sqlite3.Error) as cleanup:
                cleanup_errors.append({"operation": "host_release", "type": type(cleanup).__name__})
        for operation, close in (
            ("pipe_close", pipe.close if pipe is not None else None),
            ("slot_close", (lambda: os.close(slot)) if slot >= 0 else None),
            ("store_close", store.close if store is not None else None),
            ("registry_close", registry.close if registry is not None else None),
        ):
            if close is not None:
                try:
                    close()
                except (OSError, RuntimeError, PersonalError, sqlite3.Error) as cleanup:
                    cleanup_errors.append({"operation": operation, "type": type(cleanup).__name__})
        if diagnostic is not None:
            diagnostic["cleanup_errors"].extend(cleanup_errors)
            try:
                publish(Path.cwd() / ("personal-startup-" + nonce + ".json"), diagnostic)
            except (OSError, PersonalError):
                pass  # No receipt fabricated; the parent's physical/Core fence still governs.


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["supervise", "execute"])
    parser.add_argument("--home", type=Path)
    parser.add_argument("--task-id")
    parser.add_argument("--attempt-id")
    parser.add_argument("--run-dir", type=Path)
    parser.add_argument("--nonce", required=True)
    parser.add_argument("--observe-only", action="store_true")
    parser.add_argument("--reserve-bytes", type=int, default=10_737_418_240)
    args = parser.parse_args()
    if args.mode == "execute":
        return run_core(args.run_dir, args.nonce)
    return supervise(
        args.home,
        args.task_id,
        args.attempt_id,
        args.nonce,
        reserve_bytes=args.reserve_bytes,
        observe_only=args.observe_only,
    )


if __name__ == "__main__":
    raise SystemExit(main())
