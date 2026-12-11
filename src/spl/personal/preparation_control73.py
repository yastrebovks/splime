"""Internal finite observe/stop fence using the existing Host gate and I/O ledger.

Not a workload launch API. Only the compiler's exact read/stop commands can enter;
no prepare/create/start/import, no public skip-uncertainty switch. Existing parent
unknowns remain charged and persisted. All unrelated uncertainty refuses control.
"""

from contextlib import contextmanager
import json
import time
from spl.daemon import host_file_io
from spl.daemon.resource_modes import current
from spl.daemon.resource_boundary import ResourceLaunchRefusal
from .sandbox_adapter12 import BackendError
from .dispatch_process import identity

RECOVERY_STEPS = frozenset(
    {
        "recover_forward_owner",
        "checkpoint_os_session",
        "recover_os_session",
        "recover_forward_end",
        "checkpoint_current_session80",
        "recover_current_session80",
        "cleanup_storage80",
    }
)


@contextmanager
def control_fence(d, guard, key, step, argv, *, io_only=False, deadline=None):
    h = d.host
    proof = host_file_io.controller()
    owner = guard.owner()
    witness = []
    primary = None
    cleanup = []
    created = False
    if io_only != (step == "probe_engine" or step in RECOVERY_STEPS):
        raise BackendError("preparation_control_kind")
    if argv != d.backend.control_command(d, step):
        raise BackendError("preparation_control_not_compiled")
    try:
        # Same gate spans current ownership/caps -> durable I/O/command intent ->
        # Popen witness. Rights for cleanup remain ownership-only after revocation.
        with h.transaction() as c:
            d.backend.authorize(d, cleanup=True, rows=d._rows(c))
            d.backend._parents(d, c, pending=True)
            from .preparation_bridge73 import TaskPreparationRights

            if isinstance(d.backend.rights, TaskPreparationRights):
                from .preparation_allowance80 import check_if_authorized, check

                (check if step.endswith("80") else check_if_authorized)(d, step)
            pinned_home = {r["step"]: r for r in d._rows(c)}
            if argv[0] == d.backend.ctl(d):
                d.backend.verify_lima(d, rows=d._rows(c), deadline=deadline)
            p = current(h, c)
            if not p["selected"] or p["mode"] != "native_admission_monitoring":
                raise ResourceLaunchRefusal(h, "preparation73.control")
            own = set(d.binding["keys"].values())
            if step in {"observe_qualification81", "observe_qualification_end81"}:
                from .qualification_read81 import own_children

                own.update(own_children(d, c))
            if any(
                r["key"] not in own
                for r in c.execute("SELECT key FROM allocations WHERE uncertainty IS NOT NULL OR state='quarantined'")
            ):
                raise BackendError("preparation_unrelated_unknown")
            if c.execute("SELECT 1 FROM file_io WHERE state!='ended'").fetchone():
                raise BackendError("preparation_IO_busy")
            if step in {"stop_VM", "close_forward"}:
                from spl.daemon.host_dependencies12 import children

                if children(c, d.binding, d.plan["installation_id"]):
                    raise BackendError("infrastructure_children_live")
            from spl.daemon.host_telemetry import command

            rss = command(["/bin/ps", "-p", str(proof["pid"]), "-o", "rss="])
            if not rss or not rss.isdigit() or host_file_io.observation(proof) != "live":
                raise BackendError("preparation_control_telemetry_unknown")
            incremental = (16 << 20) + int(rss) * 1024
            if incremental > d.plan["limits"]["control_bytes"]:
                raise BackendError("preparation_control_reserve_exceeded")
            demand = dict(
                schema_version=1,
                resource_class="tool",
                resident_bytes=0,
                scratch_bytes=0,
                loading_bytes=0,
                tool_bytes=incremental,
                vram_bytes=0,
                cpu_millicores=100,
                processes=1,
                disk_bytes=0,
                required_enforcement="admission_monitoring",
            )
            # No reservation is removed or masked. Retain all parent's unknown
            # charge; assess finite control overhead against current hard totals.
            sample = h.sample(h.root)
            totals = h._totals(c)
            limits = h._policy(c)["limits"]
            readings = sample["readings"]
            physical = sample["hardware"]["physical_memory_bytes"]
            available = readings["available_memory"]["value"]
            disk = readings["disk_free"]["value"]
            disk_total = readings["disk_total"]["value"]
            if (
                not 0 <= time.time() - sample["sampled_at"] <= 5
                or type(available) is not int
                or type(physical) is not int
                or not 0 <= available <= physical
                or physical <= 0
                or type(disk) is not int
                or type(disk_total) is not int
                or not 0 <= disk <= disk_total
            ):
                raise BackendError("preparation_control_telemetry_unknown")
            if totals["unknown_observation_allocations"] > len(own):
                raise BackendError("preparation_unrelated_unknown")
            if step in {"observe_qualification81", "observe_qualification_end81"}:
                foreign = [
                    r[0]
                    for r in c.execute(
                        "SELECT key FROM allocations WHERE state IN('reserved','preparing','starting','active','quarantined','draining')"
                    )
                    if r[0] not in own
                ]
                if h._totals(c, allocation_keys=foreign)["unknown_observation_allocations"]:
                    raise BackendError("preparation_unrelated_unknown")
            if (
                totals["committed_memory_bytes"] + incremental > limits["memory_cap_bytes"]
                or available < incremental + limits["os_reserve_bytes"]
                or disk < limits["disk_reserve_bytes"]
                or totals["cpu_millicores"] + 100 > limits["cpu_millicores"]
                or totals["processes"] + 1 > limits["processes"]
            ):
                raise BackendError("preparation_control_cap")
            from spl.daemon import admission11

            _, pending = admission11.policy(c)
            if pending:
                raise BackendError("preparation_control_policy_pending")
            for label, cap, _ in admission11.caps(h, c, dict(role="tool", model=None)):
                if any(
                    totals[field]
                    + (
                        incremental
                        if field == "committed_memory_bytes"
                        else 100
                        if field == "cpu_millicores"
                        else 1
                        if field == "processes"
                        else 0
                    )
                    > limit
                    for field, limit in cap.items()
                ):
                    raise BackendError("preparation_control_group_cap")
            c.execute(
                "INSERT INTO file_io VALUES(?,?,?,?,?,?,?,?)",
                (
                    key,
                    h.epoch,
                    json.dumps(owner),
                    json.dumps(proof),
                    json.dumps(demand),
                    "running",
                    "preparation73_control",
                    h._policy(c)["revision"],
                ),
            )
            c.execute(
                "INSERT INTO file_io_requests VALUES(?,?)",
                (
                    key,
                    json.dumps(
                        host_file_io.requested_profile(
                            0,
                            dict(
                                version=1,
                                incremental_bytes=16 << 20,
                                cpu_millicores=100,
                                processes=1,
                                scope="environment73_control",
                            ),
                        )
                    ),
                ),
            )
            c.commit()
            created = True

            def spawned(proc):
                from .preparation_identity81 import observe

                w, observations = observe(proc, next(a for a in argv if 1 <= len(a) <= 128), deadline=deadline)
                witness.append(w)
                c.execute("BEGIN IMMEDIATE")
                d._append(
                    c,
                    d._rows(c),
                    "command:" + key,
                    "bound",
                    dict(witness=w, step=step, permission_observations81=observations),
                )
                c.commit()
                from .preparation_staging73 import verify_home

                verify_home(d, deadline=deadline, rows=pinned_home)

            from .preparation_deadline75 import check

            check(deadline, "control_permission")
            from .preparation_staging73 import verify_home

            if step not in RECOVERY_STEPS:
                verify_home(d, deadline=deadline, rows=pinned_home)
            yield c if step in RECOVERY_STEPS else spawned
    except BaseException as exc:
        primary = exc
        raise
    finally:
        # Fence ends immediately after spawn. Completion/pipe ownership belongs
        # to run_process_tree, so do not finish the I/O lease here. Caller closes
        # it only after bounded read/wait/close. A lost ACK retains it for recover.
        pass


def finish_control(d, guard, key, primary):
    # Called after the bounded runner has independently closed both pipes and
    # waited. VM/helper witnesses remain separate; this only retires control I/O.
    with d.host.transaction() as c:
        rows = d._rows(c)
        commands = [r for r in rows if r["step"] == "command:" + key]
    if not commands or host_file_io.lookup(d.host, guard, key) is None:
        return
    bound = next((r["receipt"]["witness"] for r in reversed(commands) if r["state"] == "bound"), None)
    from spl.daemon.host_resources import ended

    closed = primary is None or not getattr(primary, "cleanup_errors", ())
    # The real permission runner can fail Popen after entering this fence but
    # before creating a process. Its explicit flags plus our operation-bound
    # noGO receipt prove no child, unlike absence of a witness/ACK alone.
    no_child = (
        primary is not None
        and getattr(primary, "process_created", None) is False
        and getattr(primary, "payload_permission_sent", None) is False
        and any(
            r["state"] == "not_started"
            and r["receipt"].get("operation_key") == key
            and r["receipt"].get("permission_sent") is False
            and r["receipt"].get("process_created") is False
            for r in commands
        )
    )
    closed = closed and (bound is not None and ended(bound) or bound is None and no_child)
    if not host_file_io.finish(d.host, guard, key, handles_closed=closed):
        raise BackendError("preparation_control_end_unknown", unknown=True)
