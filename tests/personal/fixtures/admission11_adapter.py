"""TEST ONLY: bounded own file knobs, NOT kernel enforcement or launch authority."""

from pathlib import Path
import json
import os
import copy
from spl.daemon.resource_contract import vector, UNITS
from spl.personal.validation import new_id


def limits(mem, pids, cpu, disk, ino):
    return dict(
        memory_bytes=mem,
        swap_bytes=0,
        cpu_quota_us=cpu,
        cpu_period_us=100000,
        cpu_burst_us=0,
        pids=pids,
        storage_bytes=disk,
        inodes=ino,
        gpu="deny",
    )


class FileAdapter:
    evidence_kind = "synthetic_fixture"
    software_operations = True

    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = self.root / "knobs.json"
        self.generation = 1
        self.busy = False
        self.physical_end = "proven_ended"
        self.writes = 0
        self.fail = None
        self.cleanup_errors = []
        self.boot_override = None
        self.role_override = None
        self.stale = False

    def initial_policy(self, authority, installation):
        p = dict(
            schema_version=1,
            authority_id=authority,
            installation_id=installation,
            policy_id=new_id(),
            control_scope_id=new_id(),
            workload_scope_id=new_id(),
            revision=1,
            required_scope="strict_host_total",
            root=limits(16 << 20, 64, 100000, 64 << 20, 4096),
            control_reserve=limits(4 << 20, 16, 20000, 16 << 20, 1024),
            workload=limits(12 << 20, 48, 80000, 48 << 20, 3072),
            models=[],
        )
        if not self.path.exists():
            self.save([dict(scope_id=s, field=k, value=v) for (s, k), v in vector(p).items()])
        return p

    def save(self, rows):
        raw = json.dumps(rows).encode()
        assert len(raw) < 65536
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
        try:
            os.write(fd, raw)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, self.path)

    def observe(self, binding, policy, now):
        b = dict(binding)
        if self.role_override:
            b["role"] = self.role_override
        boot = self.boot_override or binding["boot_id"]
        stamp = now - 100000 if self.stale else now
        actual = [
            dict(
                scope_id=a["scope_id"],
                field=a["field"],
                unit=UNITS[a["field"]],
                value=a["value"],
                status="confirmed",
                boot_id=boot,
                generation=self.generation,
                observed_at_ms=stamp,
                evidence_ref="1" * 64,
            )
            for a in json.loads(self.path.read_text())
        ]
        return dict(
            available=True,
            reason="synthetic_fixture_only",
            binding=b,
            generation=self.generation,
            boot_id=boot,
            observed_at_ms=stamp,
            actual=actual,
            min_control=limits(4 << 20, 16, 20000, 16 << 20, 1024),
            usage={a["scope_id"] + ":" + a["field"]: 0 for a in actual},
            busy=self.busy,
            physical_end=self.physical_end,
        )

    def write(self, step):
        if self.fail:
            raise self.fail
        rows = json.loads(self.path.read_text())
        for a in rows:
            if (a["scope_id"], a["field"]) == (step["scope_id"], step["field"]):
                a["value"] = step["new_value"]
        self.save(rows)
        self.writes += 1

    def stop_owned(self):
        if self.physical_end == "proven_ended":
            self.busy = False

    def cleanup(self):
        return copy.deepcopy(self.cleanup_errors)
