"""Finite trusted preparation composition. No backend qualification or raw argv API."""

from __future__ import annotations
from contextlib import contextmanager
from pathlib import Path
import hashlib
import json
import os
import stat
import shlex
import tarfile
import copy
import subprocess
import time
from .validation import canonical, digest, new_id
from .sandbox_adapter12 import BackendError
from .preparation_contract73 import STEPS
from spl.daemon import host_file_io
from spl.daemon.host_dependencies12 import require as dependency, children
from spl._process import run_process_tree, bounded_diagnostics
from .dispatch_process import identity, alive, boot_identity, native_argv
from spl.daemon.host_resources import ended
from .preparation_deadline75 import check as check_deadline
from .preparation_diagnostics79 import cause as error_cause, error as error_dto

KIND = "TRUSTED_PREPARATION_NOT_QUALIFIED"


def control_root(d):
    # Mac Unix sockets have a104-byte pathname limit, including mux suffix.
    # Deterministic own short root, bound by plan digest/UID, never user Docker.
    return Path("/private/tmp") / ("s73-" + str(os.getuid()) + "-" + d.identity["plan_digest"][:16])


def preview(plan):
    return dict(
        status="PREVIEW_ONLY",
        actual_grant=False,
        ready=False,
        platform=plan["platform"],
        steps=list(STEPS),
        prefix="canonical Task output namespace/environment73",
        executor="existing Host/HostIO/run_process_tree",
        commands="fixed trusted preparation73 compiler; no plan argv",
        outputs=[
            "rootfs_sha256",
            "image_digest",
            "daemon_id",
            "VM/helper witnesses",
            "owned socket UID/mode/inode",
            "retained copy inventory",
        ],
        backend_qualified=False,
    )


def checked_file(root, name, pin, mode=0o600, *, deadline=None):
    # Each component is opened relative to its verified directory, no symlink hop.
    check_deadline(deadline, "input_open", path=name)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    handles = [fd]
    f = None
    primary = None
    try:
        st = os.fstat(fd)
        if st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o700:
            raise BackendError("preparation_input_ownership")
        parts = Path(name).parts
        if not parts or any(p in {".", ".."} for p in parts) or Path(name).is_absolute():
            raise BackendError("preparation_input_path")
        for part in parts[:-1]:
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            handles.append(nxt)
            fd = nxt
            if os.fstat(fd).st_uid != os.getuid() or os.fstat(fd).st_mode & 0o077:
                raise BackendError("preparation_input_ownership")
        f = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        handles.append(f)
        before = os.fstat(f)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_uid != os.getuid()
            or stat.S_IMODE(before.st_mode) != mode
            or before.st_size != pin["bytes"]
        ):
            raise BackendError("preparation_input_ownership")
        h = hashlib.sha256()
        count = 0
        while True:
            check_deadline(deadline, "input_hash_read", path=name, bytes=count)
            data = os.read(f, min(1 << 20, pin["bytes"] + 1 - count))
            count += len(data)
            check_deadline(deadline, "input_hash_read_returned", path=name, bytes=count)
            if not data:
                break
            h.update(data)
            if count > pin["bytes"]:
                raise BackendError("preparation_input_changed")
        after = os.fstat(f)
        linked = os.stat(parts[-1], dir_fd=fd, follow_symlinks=False)
        if (
            count != pin["bytes"]
            or h.hexdigest() != pin["sha256"]
            or any(
                getattr(before, k) != getattr(after, k) or getattr(before, k) != getattr(linked, k)
                for k in ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
            )
        ):
            raise BackendError("preparation_input_changed")
        check_deadline(deadline, "input_hash_complete", path=name, bytes=count)
        return dict(sha256=h.hexdigest(), bytes=count, dev=before.st_dev, ino=before.st_ino)
    except BaseException as exc:
        primary = exc
        raise
    finally:
        errors = []
        for handle in reversed(handles):
            if handle is not None:
                try:
                    os.close(handle)
                except OSError as e:
                    errors.append(type(e).__name__)
        if errors:
            if primary is not None:
                primary.cleanup_errors = tuple(getattr(primary, "cleanup_errors", ())) + tuple(errors)
            else:
                raise BackendError("preparation_file_close_unknown", unknown=True, cleanup_errors=errors)


class TaskPreparationRights:
    """Reuse canonical Task/grant and revocation, never an ad hoc ready flag."""

    def __init__(self, store, task_id, grant_id, plan_digest):
        self.store, self.task_id, self.grant_id, self.plan_digest = store, task_id, grant_id, plan_digest

    def check(self, plan, *, cleanup=False):
        from .restore15 import require_new

        require_new(self.store.home, "task", self.task_id)
        if (
            digest(plan) != self.plan_digest
            or plan["owner_id"] != self.store.owner_id
            or plan["installation_id"] != self.store.installation_id
        ):
            raise BackendError("preparation_grant_plan_changed")
        with self.store.transaction() as c:
            row = self.store._task_row(c, self.task_id)
            snap = json.loads(row["snapshot"])
            g = c.execute("SELECT body FROM grants WHERE id=? AND task_id=?", (self.grant_id, self.task_id)).fetchone()
            if g is None:
                raise BackendError("preparation_grant_missing")
            grant = json.loads(g[0])
            if (
                snap["payload"]["text"] != "Trusted environment preparation73:" + self.plan_digest
                or grant["owner_id"] != plan["owner_id"]
                or grant["installation_id"] != plan["installation_id"]
                or grant["output_namespace"] != "task:" + self.task_id
                or grant["effects"] != "read_selected_write_task"
                or grant["context"] != snap["context"]
                or grant["root_task_id"] != self.task_id
                or grant["issuer_id"] != self.store.owner_id
                or grant["caller_id"] != self.store.owner_id
                or grant["input_refs"] != snap["scope"]["input_refs"]
                or snap["scope"]["output_policy"] != "new_task_owned"
            ):
                raise BackendError("preparation_grant_foreign")
            if not cleanup:
                self.store._start_guards(c, row)
                if row["state"] not in {"queued", "running", "waiting_resources"}:
                    raise BackendError("preparation_task_terminal")
        return True

    def reserve(self, key, active_ms):
        return self.store.reserve_action(self.task_id, key, tokens=0, active_ms=active_ms)

    @property
    def prefix(self):
        return self.store.home / "tasks" / self.task_id / "environment73"


class PreparationRuntime:
    """Input profile only. No fake OCI/backend identity before its first build."""

    evidence_kind = KIND

    def __init__(self, plan):
        self.owner_id = plan["owner_id"]
        self.installation_id = plan["installation_id"]
        l = plan["limits"]
        self.profile = dict(
            generation=plan["generation"],
            platform=plan["platform"],
            limits=dict(
                overhead_bytes=l["memory_bytes"],
                overhead_cpu_millicores=l["cpu_millicores"],
                overhead_processes=l["processes"],
                overhead_disk_bytes=l["disk_bytes"],
            ),
        )
        if digest(self.profile) != plan["profile_digest"]:
            raise BackendError("preparation_profile_changed")
        self.infrastructure = None

    def bind(self, host):
        scope = "qualification12infra:" + self.installation_id
        g = self.profile["generation"]
        keys = {k: "sandbox12infra:" + g + ":" + k for k in ("process", "storage")}
        self.infrastructure = dict(
            authority_id=host.authority_id,
            scope=scope,
            keys=keys,
            generation=g,
            profile_digest=digest(self.profile),
            evidence_kind=KIND,
            allocations={},
        )
        l = self.profile["limits"]
        for kind, key in keys.items():
            d = dict(
                schema_version=1,
                resource_class="tool" if kind == "process" else "retained_storage",
                resident_bytes=0,
                scratch_bytes=0,
                loading_bytes=l["overhead_bytes"] if kind == "process" else 0,
                tool_bytes=0,
                vram_bytes=0,
                cpu_millicores=l["overhead_cpu_millicores"] if kind == "process" else 0,
                processes=l["overhead_processes"] if kind == "process" else 0,
                disk_bytes=l["overhead_disk_bytes"] if kind == "storage" else 0,
                required_enforcement="admission_monitoring",
            )
            row = host.request(scope, key, d, consumer=dict(kind="qualification12_infrastructure_" + kind, role="tool"))
            host.link(key, g)
            self.infrastructure["allocations"][kind] = row["digest"]
            if row["state"] not in {"reserved", "active"}:
                raise BackendError("preparation_admission_" + row["reason"])
        return self.infrastructure


def retire_unstarted(host, plan):
    """Addressed rollback of admission only, never an infrastructure end claim."""
    keys = {k: "sandbox12infra:" + plan["generation"] + ":" + k for k in ("process", "storage")}
    with host.transaction() as c:
        allocations = {
            k: c.execute("SELECT digest FROM allocations WHERE key=?", (v,)).fetchone() for k, v in keys.items()
        }
        if children(
            c,
            dict(keys=keys, allocations={k: r[0] if r else None for k, r in allocations.items()}),
            plan["installation_id"],
        ):
            raise BackendError("infrastructure_children_live")
        if c.execute("SELECT 1 FROM preparation_events WHERE allocation=?", (keys["process"],)).fetchone():
            raise BackendError("preparation_effect_history_requires_owned_cleanup")
        for kind, key in keys.items():
            row = c.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
            if row is None:
                continue
            meta = json.loads(row["consumer"])
            demand = json.loads(row["demand"])
            l = plan["limits"]
            if (
                row["scope"] != "qualification12infra:" + plan["installation_id"]
                or meta.get("kind") != "qualification12_infrastructure_" + kind
                or row["link"] not in {None, plan["generation"]}
                or row["prep"]
                or row["process"]
                or row["uncertainty"] is not None
                or not row["no_start_proven"]
                or row["state"] not in {"reserved", "queued", "cancelled", "released"}
            ):
                raise BackendError("preparation_admission_owner_unknown")
            if demand["disk_bytes"] != (l["disk_bytes"] if kind == "storage" else 0) or demand["loading_bytes"] != (
                l["memory_bytes"] if kind == "process" else 0
            ):
                raise BackendError("preparation_admission_foreign")
            # Match ordinary Host no-start release reasoning; generic public
            # infrastructure release remains refused. No physical proof issued.
            c.execute(
                "UPDATE allocations SET state='released',reason='preparation73_no_effect_admission_retired' WHERE key=?",
                (key,),
            )
    return dict(state="unstarted_admission_retired", ready=False, physical_end=False)


def close_owned_guard(guard):
    """Attempt every new wrapper-owned descriptor, preserving first+all errors."""
    if not hasattr(guard, "fd") or not hasattr(guard, "root_fd"):
        return guard.close()
    errors = []
    for field in ("fd", "root_fd"):
        fd = getattr(guard, field)
        if fd < 0:
            continue
        setattr(guard, field, -1)  # consume ownership once, even close outcome unknown
        try:
            os.close(fd)
        except BaseException as exc:
            errors.append((field, exc))
    if errors:
        first = errors[0][1]
        first.cleanup_errors = tuple(getattr(first, "cleanup_errors", ())) + tuple(
            field + ":" + type(exc).__name__ for field, exc in errors[1:]
        )
        first.unknown = True
        raise first


class NativeCommands:
    """Existing owned process/HostIO paths. Used only after a separate actual grant."""

    controlled = False

    def __init__(self, host):
        self.host = host
        self.guard = host_file_io.IOGuard(host.root)
        self.witnesses = []
        try:
            if not self.guard.acquire():
                raise BackendError("preparation_IO_busy")
            host_file_io.recover(host, self.guard)
        except BaseException as primary:
            try:
                close_owned_guard(self.guard)
            except BaseException as cleanup:
                primary.cleanup_errors = (
                    tuple(getattr(primary, "cleanup_errors", ()))
                    + ("guard.fd:" + type(cleanup).__name__,)
                    + tuple(getattr(cleanup, "cleanup_errors", ()))
                )
            raise

    def run(self, driver, step, argv, *, stdin=None, control=False):
        if step == "probe_engine":
            raise BackendError("preparation_probe_is_not_process")
        from . import preparation_accounting74 as accounting

        key = "prep73:" + driver.plan["generation"] + ":" + new_id()
        started = time.monotonic()
        primary = None
        timing = {}
        deadline = started + driver.plan["command_cap_ms"] / 1000
        result = None
        no_go = False

        def secondary(phase, exc):
            nonlocal primary
            code = phase + ":" + str(getattr(exc, "code", type(exc).__name__))
            if primary is None:
                primary = BackendError("preparation_" + phase + "_unknown", unknown=True, cleanup_errors=[code])
            else:
                primary.cleanup_errors = tuple(getattr(primary, "cleanup_errors", ())) + (code,)

        try:
            result = self._run_owned(
                driver, step, argv, stdin=stdin, control=control, key=key, deadline=deadline, timing=timing
            )
        except BaseException as exc:
            primary = exc
        if primary is not None:
            try:
                with self.host.transaction() as c:
                    no_go = any(r["step"] == "command:" + key and r["state"] == "not_started" for r in driver._rows(c))
            except BaseException as exc:
                secondary("command_readback", exc)

        def diagnostic():
            rights = driver.backend.rights
            source = timing.get("result") or primary
            return dict(
                schema_version=1,
                operation_key=key,
                identity=driver.identity,
                task_id=getattr(rights, "task_id", None),
                grant_id=getattr(rights, "grant_id", None),
                step=step,
                argv=list(argv),
                control=control,
                phase=timing.get("phase", "before_runner"),
                exit_code=getattr(source, "returncode", None),
                primary=None if primary is None else error_cause(primary),
                output=bounded_diagnostics(source),
                cleanup_errors=[str(x) for x in getattr(primary, "cleanup_errors", ())],
                cleanup_diagnostics=list(getattr(primary, "cleanup_diagnostics", ())),
                payload_elapsed_ms=max(0, (timing.get("finished", time.monotonic()) - started) * 1000),
                total_elapsed_ms=max(0, (time.monotonic() - started) * 1000),
                process_waited=getattr(source, "process_waited", False),
                pipes_closed=getattr(source, "pipes_closed", False),
                payload_permission_sent=getattr(
                    primary, "payload_permission_sent", True if timing.get("result") is not None else None
                ),
                operation_outcome="not_started" if no_go else "unknown" if primary is not None else "command_success",
                permission_identity81=timing.get("identity81"),
            )

        detail = diagnostic()
        try:
            accounting.settle(
                driver,
                key,
                classification="no_go" if no_go else "unknown" if primary is not None else "success",
                elapsed_ms=detail["payload_elapsed_ms"],
                total_elapsed_ms=detail["total_elapsed_ms"],
                diagnostics=(detail,),
            )
        except BaseException as exc:
            secondary("accounting", exc)
        detail = diagnostic()
        if primary is not None:
            primary.diagnostics = tuple(getattr(primary, "diagnostics", ())) + (detail,)
        try:
            driver.backend._event(driver, "command_result:" + key, "observed", detail)
        except BaseException as exc:
            secondary("diagnostics_write", exc)
            primary.unknown = True
            # Retain the local result even when commit/ACK cannot be confirmed.
            # No retry or false "journaled" claim; step intent still fences GO.
            primary.diagnostics = tuple(getattr(primary, "diagnostics", ())) + (
                dict(**diagnostic(), durable_result_ack=False),
            )
        if primary is not None:
            raise primary
        return result

    def _run_owned(self, driver, step, argv, *, stdin=None, control=False, key, deadline, timing):
        # Unique immutable attempt, including read-only observations. The outer
        # per-effect journal still forbids replaying create/start after lost ACK.
        primary = None
        begun = False
        child = None
        closed = True
        cleanup = []
        entered = False
        from . import preparation_accounting74 as accounting

        started = time.monotonic()
        accounting_unknown = False
        try:
            self.before_command(driver, key, step, argv, control)
            if control:
                from .preparation_control73 import control_fence

                @contextmanager
                def fence():
                    nonlocal entered
                    with control_fence(driver, self.guard, key, step, argv, deadline=deadline) as spawned:
                        entered = True
                        yield spawned
            else:
                profile = dict(
                    version=1,
                    incremental_bytes=16 << 20,
                    cpu_millicores=100,
                    processes=1,
                    scope="environment73_control",
                )
                host_file_io.begin(self.host, self.guard, key, 0, profile=profile)
                begun = True
                demand = dict(
                    schema_version=1,
                    resource_class="tool",
                    resident_bytes=0,
                    scratch_bytes=0,
                    loading_bytes=16 << 20,
                    tool_bytes=0,
                    vram_bytes=0,
                    cpu_millicores=100,
                    processes=1,
                    disk_bytes=0,
                    required_enforcement="admission_monitoring",
                )
                row = self.host.request(
                    "qualification12:" + driver.plan["installation_id"],
                    key,
                    demand,
                    consumer=dict(kind="qualification12", role="tool", infrastructure12=driver.binding),
                )
                self.host.link(key, key)
                if row["state"] != "reserved":
                    raise BackendError("preparation_command_admission_" + row["reason"])
                pinned = {r["step"]: r for r in driver.readback()["events"]}

                def verify():
                    from .preparation_recovery79 import creator_guard

                    creator_guard(driver)
                    driver.backend.authorize(driver)
                    if argv and argv[0] == driver.backend.ctl(driver):
                        driver.backend.verify_lima(driver, rows=pinned, deadline=deadline)
                    from .preparation_staging73 import verify_home

                    verify_home(driver, deadline=deadline, rows=pinned)
                    check_deadline(deadline, "command_permission")

                @contextmanager
                def fence():
                    nonlocal entered
                    with self.host.start_fence(key, before_start=verify) as bind:

                        def spawned(proc):
                            nonlocal child
                            from .preparation_identity81 import observe

                            child, transient = observe(
                                proc, next(a for a in argv if 1 <= len(a) <= 128), deadline=deadline
                            )
                            bind(child)
                            self.witnesses.append(child)
                            timing["identity81"] = dict(
                                witness=child,
                                prior_observations=transient,
                                one_Popen=True,
                                payload_permission_sent=False,
                            )
                            from .preparation_recovery79 import CREATORS

                            if step in CREATORS:
                                from .preparation_recovery79 import verify_creator_session

                                verify_creator_session(driver, key, child)
                            from .preparation_staging73 import verify_home

                            verify_home(driver, deadline=deadline, rows=pinned)

                        entered = True
                        yield spawned

            check_deadline(deadline, "command_before_runner")
            accounting.attempted(driver, key)
            if not control:
                driver.backend.verify_inputs(driver, deadline=deadline)
                driver.backend.verify_lima(driver, deadline=deadline)
                if step == "stage_guest":
                    stage = driver.backend._saved(driver)["stage_inputs"]["receipt"]
                    checked_file(Path(driver.identity["prefix"]), "bundle.tar", stage["bundle"], deadline=deadline)
            timing["phase"] = "command_runner"
            result = run_process_tree(
                argv,
                cwd=Path(driver.identity["prefix"]),
                env=self.environment(driver),
                timeout=check_deadline(deadline, "command_runner"),
                max_output_bytes=65536,
                permission_gate=True,
                start_context=fence,
                stdin_source=stdin if stdin is not None else subprocess.DEVNULL,
            )
            timing["result"] = result
            timing["phase"] = "command_exit"
            timing["finished"] = time.monotonic()
            if result.returncode:
                exc = BackendError("preparation_command_exit_" + str(result.returncode), unknown=True)
                exc.bounded_output = bounded_diagnostics(result, complete=True)
                exc.returncode = result.returncode
                raise exc
            timing["finished"] = time.monotonic()
            check_deadline(deadline, "command_result")
            return result.stdout
        except BaseException as e:
            primary = e
            if not entered or getattr(e, "payload_permission_sent", None) is False:
                try:
                    driver.backend._event(
                        driver,
                        "command:" + key,
                        "not_started",
                        dict(
                            step=step,
                            primary=str(getattr(e, "code", type(e).__name__)),
                            permission_sent=False,
                            process_created=getattr(e, "process_created", None),
                            boundary="before_permission",
                            operation_key=key,
                        ),
                    )
                    if not control:
                        with self.host.transaction() as c:
                            r = c.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
                            if r and r["process"] is None and r["prep"] is None:
                                c.execute(
                                    "UPDATE allocations SET state='cancelled',uncertainty=NULL,no_start_proven=1,reason='preparation73_no_GO' WHERE key=?",
                                    (key,),
                                )
                except BaseException as diagnostic:
                    e.cleanup_errors = tuple(getattr(e, "cleanup_errors", ())) + (type(diagnostic).__name__,)
            raise
        finally:
            timing.setdefault("finished", time.monotonic())  # payload interval; cleanup is separately retained
            if control:
                try:
                    from .preparation_control73 import finish_control

                    finish_control(driver, self.guard, key, primary)
                except BaseException as exc:
                    if primary is not None:
                        primary.cleanup_errors = tuple(getattr(primary, "cleanup_errors", ())) + (type(exc).__name__,)
                    else:
                        raise
            else:
                closed = not bool(getattr(primary, "cleanup_errors", ()))
                try:
                    if child is None or ended(child):
                        absent_no_go = False
                        if child is None and not entered:
                            with self.host.transaction() as c:
                                absent_no_go = (
                                    c.execute("SELECT 1 FROM allocations WHERE key=?", (key,)).fetchone() is None
                                )
                        if not absent_no_go and self.host.release(key) is False:
                            closed = False
                            cleanup.append("process_end_unknown")
                    else:
                        closed = False
                except BaseException as exc:
                    closed = False
                    cleanup.append(type(exc).__name__)
                if begun:
                    try:
                        if not host_file_io.finish(self.host, self.guard, key, handles_closed=closed):
                            cleanup.append("io_end_unknown")
                    except BaseException as exc:
                        cleanup.append(type(exc).__name__)
            if cleanup:
                if primary is not None:
                    primary.cleanup_errors = tuple(getattr(primary, "cleanup_errors", ())) + tuple(cleanup)
                else:
                    raise BackendError("preparation_IO_end_unknown", unknown=True, cleanup_errors=cleanup)

    def before_command(self, d, key, step, argv, control):
        if control and argv != d.backend.control_command(d, step):
            raise BackendError("preparation_control_not_compiled")
        if control and isinstance(d.backend.rights, TaskPreparationRights):
            from .preparation_allowance80 import check_if_authorized, check

            (check if step.endswith("80") else check_if_authorized)(d, step)
        from . import preparation_accounting74 as accounting

        accounting.begin(d, key, step, control=control)
        with self.host.transaction() as c:
            d.backend.authorize(d, cleanup=control, rows=d._rows(c))
            d.backend._parents(d, c, pending=control)
            if not control:
                from .preparation_recovery79 import creator_guard

                creator_guard(d, c)
            attempts = [r for r in d._rows(c) if r["step"].startswith("command:") and r["state"] == "intent"]
            cleanup = step in {"stop_VM", "close_forward"}
            if len(attempts) >= d.plan["max_actions"] - (0 if cleanup else 4):
                raise BackendError("preparation_action_budget")
            d._append(c, d._rows(c), "command:" + key, "intent", dict(step=step, argv=argv, control=control))
            from .preparation_recovery79 import CREATORS

            if not control and step in CREATORS:
                from .os_session import session_witness

                witness = session_witness()
                body = dict(
                    operation_key=key,
                    os_session=witness,
                    argv_digest=digest(argv),
                    task_id=d.backend.rights.task_id,
                    grant_id=d.backend.rights.grant_id,
                    step=step,
                )
                d._append(c, d._rows(c), "launch_creator80:" + key, "observed", body)
                if step == "forward_engine":
                    d._append(
                        c,
                        d._rows(c),
                        "forward_creator79:" + key,
                        "observed",
                        {k: v for k, v in body.items() if k != "step"},
                    )

    def stage(self, d, function):
        from . import preparation_accounting74 as accounting

        key = "prep73:" + d.plan["generation"] + ":stage:" + new_id()
        started = time.monotonic()
        primary = None
        begun = False
        attempted = False
        finished = None
        deadline = started + d.plan["command_cap_ms"] / 1000
        try:
            accounting.begin(d, key, "stage_inputs")
            host_file_io.begin(
                self.host,
                self.guard,
                key,
                768 << 20,
                profile=dict(
                    version=1, incremental_bytes=32 << 20, cpu_millicores=200, processes=1, scope="environment73_stage"
                ),
            )
            begun = True
            d.backend.authorize(d)
            check_deadline(deadline, "stage_before_IO")
            accounting.attempted(d, key)
            attempted = True
            d.backend.verify_inputs(d, deadline=deadline)
            result = function(d, deadline=deadline)
            finished = time.monotonic()
            check_deadline(deadline, "stage_result")
            return result
        except BaseException as exc:
            primary = exc
            finished = time.monotonic()
            raise
        finally:
            errors = []
            if begun:
                try:
                    if not host_file_io.finish(
                        self.host, self.guard, key, handles_closed=not getattr(primary, "cleanup_errors", ())
                    ):
                        errors.append("stage_IO_end_unknown")
                except BaseException as exc:
                    errors.append(str(getattr(exc, "code", type(exc).__name__)))
            try:
                accounting.settle(
                    d,
                    key,
                    classification="unknown"
                    if errors or primary is not None and attempted
                    else "no_go"
                    if not attempted
                    else "success",
                    elapsed_ms=((finished or time.monotonic()) - started) * 1000,
                    total_elapsed_ms=(time.monotonic() - started) * 1000,
                    diagnostics=getattr(primary, "diagnostics", ()),
                )
            except BaseException as exc:
                errors.append("accounting:" + str(getattr(exc, "code", type(exc).__name__)))
            if errors:
                if primary is not None:
                    primary.cleanup_errors = tuple(getattr(primary, "cleanup_errors", ())) + tuple(errors)
                else:
                    raise BackendError("stage_IO_end_unknown", unknown=True, cleanup_errors=errors)

    def engine(self, d, expected, socket_binding, helper, owners):
        from . import preparation_accounting74 as accounting
        from .preparation_socket73 import verify_engine_channel
        from .preparation_control73 import control_fence

        key = "prep73:" + d.plan["generation"] + ":" + new_id()
        started = time.monotonic()
        primary = None
        begun = False
        finished = None
        deadline = started + d.plan["command_cap_ms"] / 1000
        try:
            self.before_command(d, key, "probe_engine", d.backend.control_command(d, "probe_engine"), True)
            check_deadline(deadline, "engine_before_IO")
            accounting.attempted(d, key)
            with control_fence(
                d, self.guard, key, "probe_engine", d.backend.control_command(d, "probe_engine"), io_only=True
            ):
                begun = True
                result = verify_engine_channel(
                    control_root(d),
                    expected,
                    socket_binding=socket_binding,
                    helper=helper,
                    vm_witnesses=owners,
                    deadline=deadline,
                )
                finished = time.monotonic()
                check_deadline(deadline, "engine_result")
                return result
        except BaseException as exc:
            primary = exc
            finished = time.monotonic()
            partial = getattr(exc, "partial", None)
            if isinstance(partial, bytes):
                # Bounded wire summary survives Host readback/reopen, while the
                # original exception prefix remains available to its consumer.
                exc.diagnostics = tuple(getattr(exc, "diagnostics", ())) + (
                    dict(
                        phase="engine_partial",
                        partial_bytes=len(partial),
                        partial_sha256=hashlib.sha256(partial).hexdigest(),
                    ),
                )
            if not begun:
                try:
                    driver_event = dict(
                        step="probe_engine",
                        primary=str(getattr(exc, "code", type(exc).__name__)),
                        permission_sent=False,
                        boundary="before_IO",
                        operation_key=key,
                    )
                    d.backend._event(d, "command:" + key, "not_started", driver_event)
                except BaseException as cleanup:
                    exc.cleanup_errors = tuple(getattr(exc, "cleanup_errors", ())) + (type(cleanup).__name__,)
            raise
        finally:
            errors = []
            if begun:
                try:
                    if not host_file_io.finish(
                        self.host, self.guard, key, handles_closed=not getattr(primary, "cleanup_errors", ())
                    ):
                        errors.append("engine_probe_IO_end_unknown")
                except BaseException as exc:
                    errors.append(str(getattr(exc, "code", type(exc).__name__)))
            try:
                accounting.settle(
                    d,
                    key,
                    classification="no_go" if not begun else "unknown" if primary is not None or errors else "success",
                    elapsed_ms=((finished or time.monotonic()) - started) * 1000,
                    total_elapsed_ms=(time.monotonic() - started) * 1000,
                    diagnostics=getattr(primary, "diagnostics", ()),
                )
            except BaseException as exc:
                errors.append("accounting:" + str(getattr(exc, "code", type(exc).__name__)))
            if errors:
                if primary is not None:
                    primary.cleanup_errors = tuple(getattr(primary, "cleanup_errors", ())) + tuple(errors)
                else:
                    raise BackendError("preparation_engine_close_unknown", unknown=True, cleanup_errors=errors)

    def recovery(self, d, purpose, callback, *, binding=None, operation_id=None):
        """Finite metadata/ownership read, old safety slots, never a workload GO."""
        from .preparation_control73 import control_fence, RECOVERY_STEPS
        from . import preparation_accounting74 as accounting

        if purpose not in RECOVERY_STEPS:
            raise BackendError("preparation_recovery_kind")
        if operation_id is not None:
            from .validation import validate

            validate("personal_id", operation_id)
        if purpose.endswith("80") and operation_id is None:
            raise BackendError("preparation80_operation_id_required")
        event = ("recovery80:" + purpose + ":" + operation_id) if operation_id is not None else "recovery79:" + purpose
        old = d.backend._saved(d).get(event)
        if old:
            if old["receipt"].get("binding") != binding:
                raise BackendError("preparation79_recovery_binding_changed", unknown=True)
            if old["state"] == "observed":
                return old["receipt"]["result"]
            # Only resolve a previously committed checkpoint/end, never repeat a
            # mux read, create new effects or allocate another action after ACK loss.
            with self.host.transaction() as c:
                return callback(c, True)
        key = "prep73:" + d.plan["generation"] + ":" + (operation_id or new_id())
        started = time.monotonic()
        deadline = started + d.plan["command_cap_ms"] / 1000
        d.backend._event(d, event, "intent", dict(operation_key=key, purpose=purpose, binding=binding))
        primary = None
        value = None
        begun = False
        rollback_proven = False

        def metadata(c):
            keys = tuple(d.binding["keys"].values())
            return digest(
                dict(
                    checkpoints=[
                        dict(r)
                        for r in c.execute("SELECT * FROM os_session_checkpoints WHERE allocation IN (?,?)", keys)
                    ],
                    ends=[
                        dict(r)
                        for r in c.execute("SELECT * FROM physical_reconciliations WHERE allocation IN (?,?)", keys)
                    ],
                    parents=[
                        dict(r) for r in c.execute("SELECT * FROM allocations WHERE key IN (?,?) ORDER BY key", keys)
                    ],
                    events=d._rows(c),
                )
            )

        try:
            self.before_command(d, key, purpose, d.backend.control_command(d, purpose), True)
            accounting.attempted(d, key)
            with control_fence(
                d, self.guard, key, purpose, d.backend.control_command(d, purpose), io_only=True, deadline=deadline
            ) as c:
                begun = True
                c.execute("BEGIN IMMEDIATE")
                d._recovery79_key = key
                d._recovery80_deadline = deadline
                before_metadata = (
                    metadata(c) if purpose in {"checkpoint_current_session80", "recover_current_session80"} else None
                )
                try:
                    try:
                        value = callback(c, False)
                        check_deadline(deadline, "recovery_metadata_result")
                    except BaseException as error:
                        if purpose in {"checkpoint_current_session80", "recover_current_session80"}:
                            try:
                                c.rollback()
                                rollback_proven = metadata(c) == before_metadata
                            except BaseException as cleanup:
                                error.cleanup_errors = tuple(getattr(error, "cleanup_errors", ())) + (
                                    "metadata_rollback:" + str(getattr(cleanup, "code", type(cleanup).__name__)),
                                )
                                error.cleanup_diagnostics = tuple(getattr(error, "cleanup_diagnostics", ())) + (
                                    error_dto(cleanup),
                                )
                        raise
                finally:
                    del d._recovery79_key
                    del d._recovery80_deadline
        except BaseException as exc:
            primary = exc
        finally:
            if begun:
                try:
                    if not host_file_io.finish(
                        self.host, self.guard, key, handles_closed=not getattr(primary, "cleanup_errors", ())
                    ):
                        raise BackendError("preparation_recovery_IO_unknown", unknown=True)
                except BaseException as cleanup:
                    if primary is None:
                        primary = cleanup
                    else:
                        primary.cleanup_errors = tuple(getattr(primary, "cleanup_errors", ())) + (
                            str(getattr(cleanup, "code", type(cleanup).__name__)),
                        )
                        primary.cleanup_diagnostics = tuple(getattr(primary, "cleanup_diagnostics", ())) + (
                            error_dto(cleanup),
                        )
            elapsed = (time.monotonic() - started) * 1000
            detail = dict(
                operation_key=key,
                identity=d.identity,
                task_id=d.backend.rights.task_id,
                grant_id=d.backend.rights.grant_id,
                step=purpose,
                phase="bounded_recovery_metadata",
                primary=error_dto(primary) if primary else None,
                result=value,
                payload_elapsed_ms=elapsed,
                total_elapsed_ms=elapsed,
                physical_launch=False,
                metadata_transaction_rolled_back=rollback_proven,
            )
            try:
                accounting.settle(
                    d,
                    key,
                    classification="observed_no_effect" if rollback_proven else "unknown" if primary else "success",
                    elapsed_ms=elapsed,
                    diagnostics=(detail,),
                )
            except BaseException as cleanup:
                if primary is None:
                    primary = cleanup
                else:
                    primary.cleanup_errors = tuple(getattr(primary, "cleanup_errors", ())) + (
                        "accounting:" + str(getattr(cleanup, "code", type(cleanup).__name__)),
                    )
            try:
                d.backend._event(d, "command_result:" + key, "observed", detail)
            except BaseException as cleanup:
                if primary is None:
                    primary = cleanup
                else:
                    primary.cleanup_errors = tuple(getattr(primary, "cleanup_errors", ())) + (
                        "diagnostics_write:" + type(cleanup).__name__,
                    )
            if primary is not None:
                primary.diagnostics = tuple(getattr(primary, "diagnostics", ())) + (detail,)
                primary.unknown = True
            else:
                d.backend._event(d, event, "observed", dict(operation_key=key, result=value, binding=binding))
        if primary is not None:
            raise primary
        return value

    def environment(self, d):
        p = Path(d.identity["prefix"])
        return dict(
            HOME=str(control_root(d) / "home"),
            PATH="/usr/bin:/bin:/usr/sbin:/sbin",
            LIMA_HOME=str(control_root(d) / "lima"),
            LIMA_CACHE_HOME=str(control_root(d) / "cache"),
            DOCKER_CONFIG=str(p / "docker-client"),
            LANG="C",
            LC_ALL="C",
            SSH_AUTH_SOCK="",
            PYTHONNOUSERSITE="1",
        )

    def close(self):
        close_owned_guard(self.guard)

    def capture(self, driver, raw):
        value = json.loads(raw)
        p = Path(driver.identity["prefix"])
        g = driver.plan["generation"]
        if (
            value.get("name") != g
            or value.get("dir") != str(control_root(driver) / "lima" / g)
            or value.get("vmType") != "vz"
            or value.get("status") != "Running"
            or type(value.get("sshLocalPort")) is not int
            or not 1024 <= value["sshLocalPort"] <= 65535
        ):
            raise BackendError("preparation_VM_identity", unknown=True)
        owners = []
        for pid in set([value.get("hostAgentPID"), value.get("driverPID")]):
            if type(pid) is not int or pid < 2:
                raise BackendError("preparation_VM_identity", unknown=True)
            argv = native_argv(pid)
            root = control_root(driver) / "lima" / g
            if (
                not argv
                or argv[0] != driver.backend.ctl(driver)
                or argv[1:2] != ["hostagent"]
                or argv[-1] != g
                or "--pidfile" not in argv
                or "--socket" not in argv
                or argv[argv.index("--pidfile") + 1] != str(root / "ha.pid")
                or argv[argv.index("--socket") + 1] != str(root / "ha.sock")
            ):
                raise BackendError("preparation_VM_foreign", unknown=True)
            w = identity(pid, next(a for a in argv if 1 <= len(a) <= 128))
            if not alive(w):
                raise BackendError("preparation_VM_unknown", unknown=True)
            owners.append(w)
        candidate = dict(vm=value, witnesses=owners, physical=False)
        driver.backend._event(driver, "owner_candidate", "observed", candidate)
        argv = driver.backend.control_command(driver, "observe_SSH_port")
        port_raw = self.run(driver, "observe_SSH_port", argv, control=True)
        if (
            "p" + str(value["hostAgentPID"]) not in port_raw.splitlines()
            or "n127.0.0.1:" + str(value["sshLocalPort"]) not in port_raw.splitlines()
        ):
            raise BackendError("preparation_SSH_peer_foreign", unknown=True)
        return dict(
            vm=value,
            witnesses=owners,
            ssh_owner=dict(pid=value["hostAgentPID"], port=value["sshLocalPort"], address="127.0.0.1"),
            physical=True,
        )


class TrustedPreparationBridge:
    """Only this concrete bridge is accepted by v2 PreparationDriver."""

    def __init__(self, rights, *, commands):
        self.rights = rights
        self.commands = commands

    def authorize(self, d, cleanup=False, rows=None):
        if Path(d.identity["prefix"]) != self.rights.prefix or d.runtime.evidence_kind != KIND:
            raise BackendError("preparation_grant_foreign")
        self.rights.check(d.plan, cleanup=cleanup)
        try:
            checked_file(
                Path(d.identity["prefix"]), "plan.json", dict(bytes=len(canonical(d.plan)), sha256=digest(d.plan))
            )
        except FileNotFoundError:
            if not cleanup:
                raise
            events = d.readback()["events"] if rows is None else list(rows.values()) if isinstance(rows, dict) else rows
            latest = {r["step"]: r for r in events}
            intents = [r for r in events if r["step"] == "cleanup" and r["state"] == "intent"]
            if "remove_storage" not in latest or not any(r.get("receipt", {}).get("plan") == d.plan for r in intents):
                raise BackendError("preparation_cleanup_binding_missing")

    def verify_inputs(self, d, *, deadline=None):
        p = Path(d.identity["prefix"])
        for group in ("inputs", "artifacts"):
            for name, pin in d.plan[group].items():
                checked_file(p, group + "/" + name, pin, deadline=deadline)

    def _parents(self, d, c, pending=False):
        dependency(
            d.host,
            c,
            "qualification12:" + d.plan["installation_id"],
            dict(kind="qualification12", infrastructure12=d.binding),
            allowed_uncertainty=frozenset({"preparation73_unknown"}) if pending else frozenset(),
            allowed_states=frozenset({"reserved", "active", "quarantined", "released"})
            if pending
            else frozenset({"reserved", "active"}),
        )
        if pending:
            for kind, key in d.binding["keys"].items():
                state = c.execute("SELECT state FROM allocations WHERE key=?", (key,)).fetchone()[0]
                if state == "released":
                    proof = c.execute("SELECT body FROM physical_reconciliations WHERE allocation=?", (key,)).fetchone()
                    if not proof:
                        raise BackendError("preparation_released_parent_unproven", unknown=True)
                    proof = json.loads(proof[0])
                    if kind == "process" and proof.get("kind") in {
                        "preparation80_current_session_cut_end_only",
                        "preparation79_prior_session_end",
                        "preparation79_saved_owner_end",
                    }:
                        from .preparation_recovery79 import verified_end

                        if not verified_end(d, c):
                            raise BackendError("preparation_released_parent_unproven", unknown=True)
                    elif proof.get("identity") != d.identity:
                        raise BackendError("preparation_released_parent_foreign", unknown=True)

    def _saved(self, d):
        return {r["step"]: r for r in d.readback()["events"]}

    def _event(self, d, step, state, receipt=None):
        with d.host.transaction() as c:
            d._append(c, d._rows(c), step, state, receipt)

    def _unknown(self, d, step, exc):
        try:
            with d.host.transaction() as c:
                d._append(
                    c,
                    d._rows(c),
                    step,
                    "unknown",
                    dict(
                        primary=str(getattr(exc, "code", type(exc).__name__)),
                        cause=type(exc).__name__,
                        message=str(exc)[:2048],
                        errno=getattr(exc, "errno", None),
                        cleanup=list(getattr(exc, "cleanup_errors", ())),
                        admission=error_cause(exc)["admission_refusal"],
                        boundary=error_cause(exc)["resource_refusal"],
                        diagnostics=error_dto(exc)["diagnostics"],
                        primary_error=error_dto(exc),
                    ),
                )
                c.execute(
                    "UPDATE allocations SET uncertainty='preparation73_unknown',reason='preparation73_unknown' WHERE key IN (?,?) AND state!='released'",
                    tuple(d.binding["keys"].values()),
                )
        except BaseException as write:
            exc.cleanup_errors = tuple(getattr(exc, "cleanup_errors", ())) + (
                "unknown_write:" + str(getattr(write, "code", type(write).__name__)),
            )
            exc.unknown = True

    def advance(self, d):
        self.authorize(d)
        rows = self._saved(d)
        if "cleanup" in rows:
            raise BackendError("preparation_cleanup_started")
        step = next((s for s in STEPS if rows.get(s, {}).get("state") != "observed"), None)
        if step is None:
            return dict(state="trusted_prepared_not_qualified", ready=False)
        if step in rows and rows[step]["state"] == "not_started":
            return dict(state="refused", step=step, reason="definitive_no_GO_observed", ready=False)
        if step in rows:
            # A plain readback never launches. Explicit recovery only observes
            # saved addressed receipts; there is no alternate create/GO branch.
            return dict(state="unknown", step=step, reason="explicit_observation_required_no_replay", ready=False)
        if self.commands.controlled:
            self.verify_inputs(d)
        d.host.require_boundary("environment73.prepare")
        with d.host.transaction() as c:
            self._parents(d, c)
            self.authorize(d)
            d._append(c, d._rows(c), step, "intent")
            c.commit()
        try:
            output = self.perform(d, step)
            self._event(d, step, "observed", output)
            return dict(
                state="observed",
                step=step,
                ready=False,
                scope="CONTROLLED_TEST_ONLY" if self.commands.controlled else KIND,
            )
        except BaseException as exc:
            self._unknown(d, step, exc)
            raise

    def ctl(self, d):
        return str(Path(d.identity["prefix"]) / "components/lima/bin/limactl")

    def _run(self, d, step, argv, stdin=None, control=False):
        return self.commands.run(d, step, argv, stdin=stdin, control=control)

    def verify_lima(self, d, rows=None, *, deadline=None):
        if isinstance(rows, list):
            rows = {r["step"]: r for r in rows}
        rows = self._saved(d) if rows is None else rows
        stage = rows.get("stage_inputs", rows.get("stage_outputs", {})).get("receipt")
        if not stage:
            raise BackendError("preparation_staged_executable_missing")
        p = Path(d.identity["prefix"])
        for name, pin in stage["inventory"].items():
            checked_file(p, "components/lima/" + name, pin, mode=pin["mode"], deadline=deadline)
        checked_file(p, "lima-rendered.yaml", stage["config"], deadline=deadline)

    def _vm(self, d):
        rows = self._saved(d)
        r = rows.get("start_vm", {}).get("receipt", {})
        if r.get("physical") is not True and not self.commands.controlled:
            raise BackendError("preparation_VM_ownership_missing", unknown=True)
        return r

    def ssh(self, d, remote, *, forward=False):
        p = Path(d.identity["prefix"])
        v = self._vm(d)["vm"]
        g = d.plan["generation"]
        cp = control_root(d)
        key = cp / "lima/_config/user"
        st = key.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise BackendError("preparation_SSH_key_foreign")
        args = [
            "/usr/bin/ssh",
            "-F",
            "/dev/null",
            "-i",
            str(key),
            "-p",
            str(v["sshLocalPort"]),
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "ForwardAgent=no",
            "-o",
            "GlobalKnownHostsFile=/dev/null",
            "-o",
            "UserKnownHostsFile=" + str(cp / "known_hosts"),
            "-o",
            "StrictHostKeyChecking=" + ("yes" if (cp / "known_hosts").exists() else "accept-new"),
            "-o",
            "ProxyCommand=none",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=5",
            "-o",
            "ServerAliveInterval=5",
            "-o",
            "ServerAliveCountMax=2",
        ]
        if forward:
            args += [
                "-M",
                "-S",
                str(control_root(d) / "engine-control.sock"),
                "-o",
                "StreamLocalBindMask=0177",
                "-o",
                "ExitOnForwardFailure=yes",
                "-fN",
                "-L",
                str(control_root(d) / "docker.sock") + ":/run/splime73/engine.sock",
            ]
        else:
            args += ["-o", "ClearAllForwardings=yes"]
        args += ["splime73@127.0.0.1"]
        if remote:
            args += [shlex.join(remote)]
        return args

    def perform(self, d, step):
        p = Path(d.identity["prefix"])
        g = d.plan["generation"]
        ctl = self.ctl(d)
        if step == "stage_inputs":
            from .preparation_staging73 import stage

            if self.commands.controlled:
                return self.commands.stage(d)
            return self.commands.stage(d, stage)
        # Executable is a pinned archive-derived immutable staging output.
        stage = self._saved(d)["stage_inputs"]["receipt"]
        if self.commands.controlled:
            for name, pin in stage["inventory"].items():
                checked_file(p, "components/lima/" + name, pin, mode=pin["mode"])
            checked_file(p, "lima-rendered.yaml", stage["config"])
        if step == "create_vm":
            self._run(d, step, [ctl, "create", "--tty=false", "--name", g, str(p / "lima-rendered.yaml")])
            return dict(generation=g, created=True)
        if step == "start_vm":
            self._run(d, step, [ctl, "start", "--tty=false", g])
            raw = self._run(d, "observe_VM", [ctl, "list", "--json", g])
            return self.commands.capture(d, raw)
        if step == "stage_guest":
            from .preparation_staging73 import BOOTSTRAP

            bundle = p / "bundle.tar"
            pin = stage["bundle"]
            if self.commands.controlled:
                checked_file(p, "bundle.tar", pin)
            command = [
                "sudo",
                "-n",
                "/usr/bin/python3",
                "-c",
                BOOTSTRAP,
                g,
                d.identity["plan_digest"],
                pin["sha256"],
                str(pin["bytes"]),
            ]
            with bundle.open("rb") as f:
                raw = self._run(d, step, self.ssh(d, command), stdin=f)
        elif step in {"prepare_guest", "start_engine", "materialize_image"}:
            command = [
                "sudo",
                "-n",
                "/usr/bin/python3",
                "/opt/splime-inputs/"
                + g
                + "/inputs/guest_"
                + ("prepare73.py" if step == "prepare_guest" else "control73.py"),
                step,
                g,
                d.identity["plan_digest"],
            ]
            raw = self._run(d, step, self.ssh(d, command))
        else:
            self._run(d, step, self.ssh(d, [], forward=True))
            st = (control_root(d) / "docker.sock").lstat()
            if not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o600:
                raise BackendError("preparation_socket_foreign", unknown=True)
            from .preparation_socket73 import bind_forward

            helper = (
                bind_forward(control_root(d), operation=d.identity["plan_digest"])
                if not self.commands.controlled
                else None
            )
            if helper:
                from .preparation_recovery79 import save_owner

                save_owner(d, helper)
            socket_binding = dict(
                path=str(control_root(d) / "docker.sock"),
                uid=st.st_uid,
                mode=stat.S_IMODE(st.st_mode),
                dev=st.st_dev,
                ino=st.st_ino,
            )
            candidate = dict(socket=socket_binding, helper=helper, physical=not self.commands.controlled)
            self._event(d, "forward_candidate", "observed", candidate)
            expected = self._saved(d)["start_engine"]["receipt"]["output"]["daemon"]
            channel = self.commands.engine(d, expected, socket_binding, helper, self._vm(d)["witnesses"])
            return dict(**candidate, channel=channel, backend_qualified=False)
        result = json.loads(raw)
        if (
            type(result) is not dict
            or result.get("generation") != g
            or result.get("plan_digest") != d.identity["plan_digest"]
            or result.get("step") != step
            or result.get("status") != "prepared"
        ):
            raise BackendError("preparation_output_foreign", unknown=True)
        return dict(output=result, physical=False, backend_qualified=False)

    def recover_forward(self, d):
        from .preparation_recovery79 import recover_owner

        return self.commands.recovery(
            d, "recover_forward_owner", lambda c, resolve: recover_owner(d, c, resolve_only=resolve)
        )

    def checkpoint_recovery(self, d, stop_binding):
        from .preparation_recovery79 import checkpoint

        return self.commands.recovery(
            d,
            "checkpoint_os_session",
            lambda c, resolve: checkpoint(d, c, stop_binding, resolve_only=resolve),
            binding=dict(STOP=stop_binding),
        )

    def recover_session(self, d, checkpoint_id):
        from .preparation_recovery79 import recover_session, verify_session_change

        verify_session_change(d, checkpoint_id)
        return self.commands.recovery(
            d,
            "recover_os_session",
            lambda c, resolve: recover_session(d, c, checkpoint_id, resolve_only=resolve),
            binding=dict(checkpoint_id=checkpoint_id),
        )

    def observe(self, d, step):
        # Explicit local/guest receipt observation, never repeats an effect.
        self.authorize(d, cleanup=True)
        saved = self._saved(d).get(step)
        if not saved or saved["state"] not in {"intent", "unknown"}:
            return d.readback()
        output = self.commands.observe(d, step) if self.commands.controlled else self._observe_native(d, step)
        if output is None:
            return dict(state="unknown", ready=False)
        self._event(d, step, "not_started" if output.get("no_start_proven") else "observed", output)
        from .preparation_accounting74 import reconcile

        reconcile(d, step)
        with d.host.transaction() as c:
            for key in d.binding["keys"].values():
                c.execute(
                    "UPDATE allocations SET uncertainty=NULL,state=CASE WHEN state='quarantined' THEN 'reserved' ELSE state END,reason='preparation73_observed' WHERE key=? AND uncertainty='preparation73_unknown'",
                    (key,),
                )
        return d.readback()

    def control_command(self, d, step):
        p = Path(d.identity["prefix"])
        g = d.plan["generation"]
        if step == "observe_qualification81":
            if g in {"prep85a", "prep85b", "prep85c"}:
                from .solution_read85 import command
            else:
                from .qualification_read81 import command
            return command(d)
        if step == "observe_qualification_end81":
            if g in {"prep85a", "prep85b", "prep85c"}:
                from .solution_end85 import command
            else:
                from .qualification_end81 import command
            return command(d)
        if step in {"checkpoint_current_session80", "recover_current_session80", "cleanup_storage80"}:
            return ["PREPARATION_RECOVERY80", step, d.identity["plan_digest"]]
        if step in {"recover_forward_owner", "checkpoint_os_session", "recover_os_session", "recover_forward_end"}:
            return ["PREPARATION_RECOVERY79", step, d.identity["plan_digest"]]
        if step == "probe_engine":
            return ["HTTP_GET_OWN_ENGINE", str(control_root(d) / "docker.sock"), "/v1.47/version", "/v1.47/info"]
        if step == "observe_SSH_port":
            v = self._saved(d)["owner_candidate"]["receipt"]["vm"]
            return [
                "/usr/sbin/lsof",
                "-nP",
                "-a",
                "-p",
                str(v["hostAgentPID"]),
                "-iTCP:" + str(v["sshLocalPort"]),
                "-sTCP:LISTEN",
                "-Fpn",
            ]
        if step == "recovery_VM":
            return [self.ctl(d), "list", "--json", g]
        if step == "stop_VM":
            return [self.ctl(d), "stop", "--tty=false", g]
        if step == "close_forward":
            return [
                "/usr/bin/ssh",
                "-F",
                "/dev/null",
                "-S",
                str(control_root(d) / "engine-control.sock"),
                "-O",
                "exit",
                "splime73@127.0.0.1",
            ]
        if step.startswith("observe_") and step[8:] in {
            "stage_guest",
            "prepare_guest",
            "start_engine",
            "materialize_image",
        }:
            return self.ssh(
                d, ["sudo", "-n", "/bin/cat", "/opt/splime-inputs/" + g + "/receipts/" + step[8:] + ".json"]
            )
        raise BackendError("preparation_control_not_compiled")

    def no_go(self, d, step):
        # Latest state of EVERY saved attempt must positively attest that the
        # permission boundary was not crossed. Absence of rows/ACK/PID is not
        # evidence; a single possibly-sent attempt keeps the owner unknown.
        attempts = {r["step"]: r for r in d.readback()["events"] if r["step"].startswith("command:")}
        matches = [r for r in attempts.values() if (r.get("receipt") or {}).get("step") == step]
        if not matches or any(
            r["state"] != "not_started" or r["receipt"].get("permission_sent") is not False for r in matches
        ):
            return None
        return dict(permission_sent=False, command_keys=[r["step"].removeprefix("command:") for r in matches])

    def forward_no_go(self, d):
        proof = self.no_go(d, "forward_engine")
        if proof is None:
            return None
        if self._saved(d).get("forward_candidate"):
            raise BackendError("preparation_forward_no_GO_contradiction", unknown=True)
        for name in ("docker.sock", "engine-control.sock"):
            try:
                (control_root(d) / name).lstat()
            except FileNotFoundError:
                continue
            raise BackendError("preparation_forward_no_GO_endpoint_present", unknown=True)
        return dict(no_start_proven=True, command_no_go=proof, witnesses=[], physical=False)

    def _observe_native(self, d, step):
        if step == "stage_inputs":
            value = self._saved(d).get("stage_outputs", {}).get("receipt")
            if value is None:
                return None  # local JSON alone is never authority
            p = Path(d.identity["prefix"])
            for name, pin in value["inventory"].items():
                checked_file(p, "components/lima/" + name, pin, mode=pin["mode"])
            checked_file(p, "lima-rendered.yaml", value["config"])
            checked_file(p, "bundle.tar", value["bundle"])
            return value
        if step == "create_vm":
            proof = self.no_go(d, step)
            if proof:
                return dict(no_start_proven=True, command_no_go=proof, physical=False)
            raw = self._run(d, "recovery_VM", self.control_command(d, "recovery_VM"), control=True)
            value = json.loads(raw)
            p = Path(d.identity["prefix"])
            if (
                value.get("name") != d.plan["generation"]
                or value.get("dir") != str(control_root(d) / "lima" / d.plan["generation"])
                or value.get("status") != "Stopped"
                or value.get("vmType") != "vz"
                or value.get("hostAgentPID", 0) != 0
                or value.get("driverPID", 0) != 0
            ):
                raise BackendError("preparation_create_observation_unknown", unknown=True)
            c = value.get("config", {})
            if (
                c.get("mounts")
                or c.get("provision")
                or not c.get("images")
                or c["images"][0].get("location") != str(p / "artifacts/ubuntu.img")
            ):
                raise BackendError("preparation_create_observation_foreign", unknown=True)
            return dict(generation=d.plan["generation"], created=True, observed_only=True, physical=False)
        if step == "forward_engine":
            proof = self.forward_no_go(d)
            if proof:
                return proof
            prior = self._saved(d).get("forward_candidate", {}).get("receipt")
            if not prior:
                return None
            from .preparation_socket73 import bind_forward

            helper = bind_forward(control_root(d))
            if helper != prior["helper"]:
                raise BackendError("preparation_forward_foreign", unknown=True)
            expected = self._saved(d)["start_engine"]["receipt"]["output"]["daemon"]
            channel = self.commands.engine(d, expected, prior["socket"], helper, self._vm(d)["witnesses"])
            return dict(**prior, channel=channel, backend_qualified=False)
        if step == "start_vm":
            raw = self._run(d, "recovery_VM", [self.ctl(d), "list", "--json", d.plan["generation"]], control=True)
            proof = self.no_go(d, step)
            if proof:
                value = json.loads(raw)
                config = value.get("config", {})
                if (
                    value.get("name") != d.plan["generation"]
                    or value.get("dir") != str(control_root(d) / "lima" / d.plan["generation"])
                    or value.get("status") != "Stopped"
                    or value.get("vmType") != "vz"
                    or value.get("hostAgentPID", 0) != 0
                    or value.get("driverPID", 0) != 0
                    or config.get("mounts")
                    or config.get("provision")
                    or not config.get("images")
                    or config["images"][0].get("location") != str(Path(d.identity["prefix"]) / "artifacts/ubuntu.img")
                ):
                    raise BackendError("preparation_no_GO_observation_unknown", unknown=True)
                return dict(no_start_proven=True, command_no_go=proof, vm=value, witnesses=[], physical=False)
            return self.commands.capture(d, raw)
        # No ACK for create/copy/import is NOT proof of absence/no-start.
        # Read only exact guest journals, never recopy/recreate.
        if step in {"stage_guest", "prepare_guest", "start_engine", "materialize_image"}:
            path = "/opt/splime-inputs/" + d.plan["generation"] + "/receipts/" + step + ".json"
            raw = self._run(d, "observe_" + step, self.ssh(d, ["sudo", "-n", "/bin/cat", path]), control=True)
            result = json.loads(raw)
            if (
                result.get("plan_digest") != d.identity["plan_digest"]
                or result.get("generation") != d.plan["generation"]
                or result.get("step") != step
                or result.get("status") != "prepared"
            ):
                raise BackendError("preparation_observation_foreign", unknown=True)
            return dict(output=result, physical=False, backend_qualified=False)
        return None

    def cleanup(self, d):
        rows = self._saved(d)
        if rows.get("cleanup", {}).get("state") == "retired":
            from .preparation_accounting74 import reconcile

            reconcile(d, finished=True)
            return d.readback()
        self.authorize(d, cleanup=True)
        if "process_end79" in rows:
            from .preparation_recovery79 import verified_end

            with d.host.transaction() as c:
                proof = verified_end(d, c)
            if proof is None:
                raise BackendError("preparation79_end_proof_missing", unknown=True)
            return self.remove_storage(d)
        owners = rows.get("start_vm", {}).get("receipt", {}).get("witnesses", []) or rows.get(
            "owner_candidate", {}
        ).get("receipt", {}).get("witnesses", [])
        if (
            not self.commands.controlled
            and "start_vm" in rows
            and not owners
            and not rows["start_vm"].get("receipt", {}).get("no_start_proven")
        ):
            raise BackendError("preparation_observe_owner_before_cleanup", unknown=True)
        with d.host.transaction() as c:
            if children(c, d.binding, d.plan["installation_id"]):
                raise BackendError("infrastructure_children_live", unknown=True)
            if "cleanup" not in rows:
                d._append(c, d._rows(c), "cleanup", "intent", dict(plan=d.plan))
                c.commit()
        if self.commands.controlled:
            return dict(state="unknown", reason="controlled_receipt_not_physical_end", ready=False)
        p = Path(d.identity["prefix"])
        g = d.plan["generation"]
        # Durable per-command intents distinguish not sent from unknown. A
        # group cleanup intent alone never implies both independent stops ran.
        errors = []

        def sent(step):
            attempts = {r["step"]: r for r in d.readback()["events"] if r["step"].startswith("command:")}
            return any(r["state"] != "not_started" and r["receipt"].get("step") == step for r in attempts.values())

        if not sent("close_forward") and (control_root(d) / "engine-control.sock").exists():
            try:
                from .preparation_socket73 import bind_forward

                saved = rows.get("forward_owner79", {}).get("receipt")
                if saved:
                    from .preparation_storage73 import check_control

                    check_control(control_root(d), saved["lineage"]["control_tree"]["binding"])
                    node = (control_root(d) / "engine-control.sock").lstat()
                    bound = saved.get("endpoint_binding")
                    if bound and (node.st_dev, node.st_ino) != (bound["dev"], bound["ino"]):
                        raise BackendError("preparation_mux_replaced", unknown=True)
                    helper = saved["helper"]
                    if not ended(helper) and not alive(helper):
                        raise BackendError("preparation_forward_unknown", unknown=True)
                else:
                    helper = bind_forward(control_root(d))
                    from .preparation_recovery79 import save_owner

                    save_owner(d, helper)
                if not ended(helper):
                    self._run(d, "close_forward", self.control_command(d, "close_forward"), control=True)
            except BaseException as exc:
                errors.append(exc)
        if owners and not sent("stop_VM"):
            try:
                self._run(d, "stop_VM", self.control_command(d, "stop_VM"), control=True)
            except BaseException as exc:
                errors.append(exc)
        if errors:
            first = errors[0]
            first.cleanup_errors = tuple(getattr(first, "cleanup_errors", ())) + tuple(
                str(getattr(e, "code", type(e).__name__)) for e in errors[1:]
            )
            try:
                self._event(
                    d,
                    "cleanup_diagnostics",
                    "unknown",
                    dict(
                        primary=str(getattr(first, "code", type(first).__name__)),
                        cleanup=list(first.cleanup_errors),
                        diagnostics=list(getattr(first, "diagnostics", ())),
                        other_diagnostics=[list(getattr(e, "diagnostics", ())) for e in errors[1:]],
                        primary_error=error_dto(first),
                        other_errors=[error_dto(e) for e in errors[1:]],
                    ),
                )
            except BaseException as write:
                first.cleanup_errors = tuple(first.cleanup_errors) + (
                    "cleanup_diagnostics_write:" + type(write).__name__,
                )
            raise first
        rows = self._saved(d)
        if rows.get("forward_owner79"):
            from .preparation_recovery79 import live_end

            self.commands.recovery(d, "recover_forward_end", lambda c, resolve: live_end(d, c, resolve_only=resolve))
            return self.remove_storage(d)
        forward = rows.get("forward_engine", {}).get("receipt", {}).get("helper") or rows.get(
            "forward_candidate", {}
        ).get("receipt", {}).get("helper")
        if forward:
            owners = owners + [forward]
        elif "forward_engine" in rows and self.forward_no_go(d) is None:
            raise BackendError("preparation_forward_owner_end_unknown", unknown=True)
        if any(w.get("boot") != boot_identity() or not ended(w) for w in owners):
            raise BackendError("preparation_physical_end_unknown", unknown=True)
        # Distinct saved proof precedes process release. Storage still charged.
        with d.host.transaction() as c:
            if children(c, d.binding, d.plan["installation_id"]):
                raise BackendError("infrastructure_children_live", unknown=True)
            key = d.binding["keys"]["process"]
            row = c.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
            if not row or row["digest"] != d.binding["allocations"]["process"]:
                raise BackendError("preparation_parent_foreign")
            proof = dict(kind="trusted_preparation73_owned_VZ_process_end", identity=d.identity, witnesses=owners)
            c.execute("INSERT OR IGNORE INTO physical_reconciliations VALUES(?,?)", (key, json.dumps(proof)))
            c.execute(
                "UPDATE allocations SET state='released',uncertainty=NULL,reason='preparation73_process_end' WHERE key=?",
                (key,),
            )
        return self.remove_storage(d)

    def remove_storage(self, d):
        if isinstance(self.rights, TaskPreparationRights):
            from .preparation_allowance80 import check_if_authorized

            if check_if_authorized(d, "cleanup_storage80"):
                from .preparation_storage80 import cleanup

                result = self.commands.recovery(
                    d,
                    "cleanup_storage80",
                    lambda c, resolve: cleanup(d, c, resolve_only=resolve),
                    operation_id=new_id(),
                )
                from .preparation_accounting74 import reconcile

                reconcile(d, finished=True)
                return d.readback()
        # Control-tree ownership/absence is verified and durably saved BEFORE
        # deleting the canonical input copies needed to recover other phases.
        self.authorize(d, cleanup=True)
        p = Path(d.identity["prefix"])
        rows = self._saved(d)
        from .preparation_storage73 import remove_owned, remove_control, check_control

        control = None
        for name in ("stage_inputs", "stage_outputs", "control_root_created"):
            row = rows.get(name, {})
            if (
                row.get("state") == "observed"
                and isinstance(row.get("receipt"), dict)
                and row["receipt"].get("control_binding")
            ):
                control = row["receipt"]["control_binding"]
                break
        previous = rows.get("remove_control", {})
        from .preparation_recovery79 import addressed_control_absence

        addressed = addressed_control_absence(d, control) if "process_end79" in rows else None
        if previous.get("state") == "observed":
            # Saved absence survives ACK recovery, but does not authorize a
            # newly appeared tree at the deterministic name.
            try:
                control_root(d).lstat()
            except FileNotFoundError:
                pass
            else:
                raise BackendError("preparation_control_storage_reappeared", unknown=True)
        elif addressed is None:
            check_control(control_root(d), control, already_intended=bool(previous))
        with d.host.transaction() as c:
            process = c.execute("SELECT state FROM allocations WHERE key=?", (d.binding["keys"]["process"],)).fetchone()
            if not process or process[0] != "released" or children(c, d.binding, d.plan["installation_id"]):
                raise BackendError("preparation_storage_owner_live")
            if not previous and addressed is None:
                d._append(c, d._rows(c), "remove_control", "intent", dict(binding=control))
                c.commit()
        if previous.get("state") == "observed":
            control_absence = previous["receipt"]
        elif addressed is not None:
            control_absence = addressed
            self._event(d, "remove_control", "observed", control_absence)
        else:
            control_absence = remove_control(control_root(d), control, already_intended=bool(previous))
            self._event(d, "remove_control", "observed", control_absence)
        rows = self._saved(d)
        try:
            control_root(d).lstat()
        except FileNotFoundError:
            pass
        else:
            raise BackendError("preparation_control_storage_reappeared", unknown=True)
        with d.host.transaction() as c:
            if "remove_storage" not in rows:
                d._append(c, d._rows(c), "remove_storage", "intent")
                c.commit()
        inventory = remove_owned(p, already_intended="remove_storage" in rows, binding=d.identity["prefix_binding"])
        inventory["control"] = control_absence
        with d.host.transaction() as c:
            try:
                control_root(d).lstat()
            except FileNotFoundError:
                pass
            else:
                raise BackendError("preparation_control_storage_reappeared", unknown=True)
            key = d.binding["keys"]["storage"]
            row = c.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
            if row["digest"] != d.binding["allocations"]["storage"]:
                raise BackendError("preparation_parent_foreign")
            c.execute(
                "INSERT OR IGNORE INTO physical_reconciliations VALUES(?,?)",
                (
                    key,
                    json.dumps(
                        dict(kind="preparation73_addressed_storage_absence", inventory=inventory, identity=d.identity)
                    ),
                ),
            )
            c.execute(
                "UPDATE allocations SET state='released',uncertainty=NULL,reason='preparation73_storage_removed' WHERE key=?",
                (key,),
            )
            d._append(
                c,
                d._rows(c),
                "cleanup",
                "retired",
                dict(
                    process_end=True,
                    storage_removed=True,
                    retained_history=[
                        "canonical Task/grant and immutable Host preparation_events, including plan and step outputs"
                    ],
                ),
            )
        from .preparation_accounting74 import reconcile

        reconcile(d, finished=True)
        return d.readback()
