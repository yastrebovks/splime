"""End-only HTTP control reserve in the existing Host/FileIO ledger.

No process/GO capability. This mirrors preparation_control73's finite ownership
fence for the exact enrolled child. Unknown child is retained; unrelated unknown
and every current cap/reserve/pending policy still refuse.
"""

import json
import time
from spl.daemon import host_file_io, host_nested81, admission11
from spl.daemon.resource_modes import current
from .sandbox_adapter12 import BackendError


def begin(q, doc, guard, key):
    from .qualification_budget81 import check

    check(q, doc, cleanup=True)
    h = q.service.host
    # Ordinary require_launch rejects the very retained own unknown this finite
    # end-only path must reconcile. The same current mode/caps/parent/foreign
    # uncertainty guards are checked below inside the Host transaction; no GO.
    witness = host_file_io.controller()
    owner = guard.owner()
    from spl.daemon.host_telemetry import command

    rss = command(["/bin/ps", "-p", str(witness["pid"]), "-o", "rss="])
    if not rss or not rss.isdigit() or host_file_io.observation(witness) != "live":
        raise BackendError("qualification81_control_telemetry_unknown")
    extra = int(rss) * 1024 + (32 << 20)
    if extra > 256 << 20:
        raise BackendError("qualification81_control_reserve_exceeded")
    sample = h.sample(h.root)
    with h.transaction() as c:
        row = c.execute("SELECT * FROM allocations WHERE key=?", ("sandbox12:" + doc["id"],)).fetchone()
        if row is None or row["state"] == "released":
            raise BackendError("qualification81_control_child_missing")
        relation = host_nested81.proof(h, c, row)
        if relation is None or relation["enrolment"]["profile_digest"] != doc["profile_digest"]:
            raise BackendError("qualification81_control_foreign")
        own = {row["key"], relation["parent"]["key"], relation["storage"]["key"]}
        if any(
            r[0] not in own
            for r in c.execute("SELECT key FROM allocations WHERE uncertainty IS NOT NULL OR state='quarantined'")
        ):
            raise BackendError("qualification81_unrelated_unknown")
        if c.execute("SELECT 1 FROM file_io WHERE state!='ended'").fetchone():
            raise BackendError("qualification81_IO_busy")
        mode = current(h, c)
        if not mode["selected"] or mode["mode"] != "native_admission_monitoring":
            raise BackendError("qualification81_resource_mode")
        totals = h._totals(c)
        limits = h._policy(c)["limits"]
        read = sample["readings"]
        physical = sample["hardware"]["physical_memory_bytes"]
        available = read["available_memory"]["value"]
        disk = read["disk_free"]["value"]
        disk_total = read["disk_total"]["value"]
        if (
            not 0 <= time.time() - sample["sampled_at"] <= 5
            or type(available) is not int
            or type(physical) is not int
            or not 0 <= available <= physical
            or type(disk) is not int
            or type(disk_total) is not int
            or not 0 <= disk <= disk_total
        ):
            raise BackendError("qualification81_control_telemetry_unknown")
        foreign = [
            r[0]
            for r in c.execute(
                "SELECT key FROM allocations WHERE state IN ('reserved','preparing','starting','active','quarantined','draining')"
            )
            if r[0] != row["key"]
        ]
        if h._totals(c, allocation_keys=foreign)["unknown_observation_allocations"]:
            raise BackendError("qualification81_unrelated_unknown")
        if (
            totals["committed_memory_bytes"] + extra > limits["memory_cap_bytes"]
            or available < extra + limits["os_reserve_bytes"]
            or disk < totals["disk_bytes"] + (2 << 20) + limits["disk_reserve_bytes"]
            or totals["cpu_millicores"] + 100 > limits["cpu_millicores"]
            or totals["processes"] + 1 > limits["processes"]
        ):
            raise BackendError("qualification81_control_cap")
        _, pending = admission11.policy(c)
        if pending:
            raise BackendError("qualification81_policy_pending")
        for _, cap, _ in admission11.caps(h, c, dict(role="tool", model=None)):
            if any(
                totals[k]
                + (
                    extra
                    if k == "committed_memory_bytes"
                    else 100
                    if k == "cpu_millicores"
                    else 1
                    if k == "processes"
                    else 2 << 20
                    if k == "disk_bytes"
                    else 0
                )
                > v
                for k, v in cap.items()
            ):
                raise BackendError("qualification81_control_group_cap")
        demand = dict(
            schema_version=1,
            resource_class="tool",
            resident_bytes=0,
            scratch_bytes=0,
            loading_bytes=0,
            tool_bytes=extra,
            vram_bytes=0,
            cpu_millicores=100,
            processes=1,
            disk_bytes=2 << 20,
            required_enforcement="admission_monitoring",
        )
        c.execute(
            "INSERT INTO file_io VALUES(?,?,?,?,?,?,?,?)",
            (
                key,
                h.epoch,
                json.dumps(owner),
                json.dumps(witness),
                json.dumps(demand),
                "running",
                "qualification81_end_only_control",
                h._policy(c)["revision"],
            ),
        )
        c.execute(
            "INSERT INTO file_io_requests VALUES(?,?)",
            (
                key,
                json.dumps(
                    host_file_io.requested_profile(
                        2 << 20,
                        dict(
                            version=1,
                            incremental_bytes=32 << 20,
                            cpu_millicores=100,
                            processes=1,
                            scope="qualification81_control",
                        ),
                    )
                ),
            ),
        )
    return dict(key=key, state="running", scope="end_only_no_GO")
