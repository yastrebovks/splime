"""One shared headless control allocation in the existing Host allocator.

No task_id: controller residency is shared, not another canonical Task. A live
controller is never reported END by close/EOF. Unknown stays quarantined.
"""

from __future__ import annotations
import json
import time
from pathlib import Path

from spl.fleet import FleetError, fingerprint

CONTROL_DEMAND = dict(
    schema_version=1,
    resource_class="tool",
    resident_bytes=192 << 20,
    scratch_bytes=0,
    loading_bytes=0,
    tool_bytes=0,
    vram_bytes=0,
    cpu_millicores=250,
    processes=1,
    disk_bytes=8 << 20,
    required_enforcement="admission_monitoring",
)
STORAGE_LIMIT = 8 << 20
CONTROL_MANIFEST = dict(
    memory_bytes=192 << 20,
    cpu_millicores=250,
    processes=1,
    disk_bytes=STORAGE_LIMIT,
    max_requests_per_cycle=64,
    max_request_seconds=5,
    max_cycles=128,
    max_controller_seconds=3600,
    max_cleanup_seconds=24,
    canonical_ms_scope="core_dispatch_only",
    physical_enforcement="NOT_QUALIFIED",
)


class HeadlessControl:
    def __init__(self, host, installation_id, home, witness):
        from .dispatch_process import process_argv

        argv = process_argv(witness, legacy_run_path=True)
        if argv is None or witness["pid"] != witness["pgid"]:
            raise FleetError("fleet_dedicated_controller_session_required", 409)
        self.host, self.home, self.witness = host, Path(home), dict(witness)
        self.started = time.monotonic()
        self.key = "headless110:" + fingerprint(dict(installation=installation_id, birth=witness))
        self.scope = "headless110:" + installation_id
        self.consumer = dict(
            kind="fleet_headless_control110",
            installation_id=installation_id,
            controller_digest=fingerprint(witness),
            workload_execution=False,
        )

    def admit(self):
        from spl.daemon.host_resources import alive

        if time.monotonic() - self.started >= CONTROL_MANIFEST["max_controller_seconds"]:
            raise FleetError("fleet_controller_budget_exhausted", 409)
        if not alive(self.witness):
            raise FleetError("fleet_controller_identity_unknown", 409)
        old = self.host.lookup(self.key)
        if old is not None:
            if (
                old["scope"] != self.scope
                or old["epoch"] != self.host.epoch
                or json.loads(old["demand"]) != CONTROL_DEMAND
                or json.loads(old["consumer"]) != self.consumer
            ):
                raise FleetError("fleet_controller_identity_unknown", 409)
            if old["state"] in ("reserved", "active") and old["process"] is not None:
                if json.loads(old["process"]) != self.witness:
                    raise FleetError("fleet_controller_identity_unknown", 409)
                # Existing residency authorizes readback only. Every new Core
                # request/physical GO still passes its own current Host gate.
                return old
        row = self.host.request(self.scope, self.key, dict(CONTROL_DEMAND), consumer=self.consumer)
        if row["state"] != "reserved":
            raise FleetError("fleet_control_resource_wait", 409)
        if row["process"] is None:
            self.host.attach_ready(self.key, self.witness)
        elif json.loads(row["process"]) != self.witness:
            raise FleetError("fleet_controller_identity_unknown", 409)
        return row

    def require_new_storage(self):
        # Only this owned home. No deletion of history, pinned or foreign data.
        total = 0
        for index, p in enumerate(self.home.rglob("*")):
            if index >= 2048:
                raise FleetError("fleet_storage_backpressure", 507)
            if p.is_symlink():
                raise FleetError("fleet_storage_scope_denied", 403)
            if p.is_file():
                total += p.stat().st_size
            if total + (1 << 20) > STORAGE_LIMIT:
                raise FleetError("fleet_storage_backpressure", 507)
        return total

    def close(self):
        # While caller/controller is alive this deliberately returns false and
        # retains/quarantines the allocation. A later positive END reconcile is
        # the existing Host owner's authority to release it, never a timeout.
        return self.host.release(self.key)
