"""Narrow transport-control permit in the existing Host allocator.

The in-memory permit cannot be supplied through a wire DTO. It admits only the
verified wrapper and its single stdio child, including while execution is OFF.
It never authorizes a Solution, model, preparation command or arbitrary worker.
All ordinary Host capacity, policy, epoch, uncertainty and end checks remain.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
import sys
from typing import Any

from .dispatch_process import alive, identity
from .dispatch_argv import same_argv
from .errors import ErrorCode, PersonalError
from .validation import digest, integer, validate

DEMAND = dict(
    schema_version=1,
    resource_class="tool",
    resident_bytes=0,
    scratch_bytes=0,
    loading_bytes=0,
    tool_bytes=256 << 20,
    vram_bytes=0,
    cpu_millicores=250,
    processes=2,
    disk_bytes=65536,
    required_enforcement="admission_monitoring",
)


def control_permitted(host: Any, token: Any, scope: str, key: str, demand: dict, consumer: Any) -> bool:
    # Identity, not a caller-controlled boolean/serialized shape. Even an
    # otherwise valid permit cannot be reused for a different demand/process.
    if type(token) is not ControlPermit or getattr(host, "_mcp_control14", None) is not token or token.closed:
        return False
    item = token.entries.get(key)
    return bool(
        item and scope == item["scope"] and demand == DEMAND and consumer == item["consumer"] and alive(item["wrapper"])
    )


class ControlPermit:
    def __init__(self, connections: Any):
        self.connections = connections
        self.host = connections.service.host
        self.entries: dict[str, dict[str, Any]] = {}
        self.closed = False
        if getattr(self.host, "_mcp_control14", None) is not None:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        self.host._mcp_control14 = self

    def prepare(self, connection_id: str, pid: int, bootstrap_key: str, *, harness: bool) -> dict[str, Any]:
        validate("personal_id", bootstrap_key)
        integer(pid, minimum=2, maximum=2**31 - 1)
        descriptor = self.connections.credential_descriptor(connection_id)
        from .mcp_wrapper14 import verify_component

        component = verify_component()
        proof = identity(pid, connection_id)
        argv = proof["argv"]
        expected = [
            "-I",
            "-B",
            "-m",
            "spl.personal.mcp_wrapper14",
            "--home",
            str(self.connections.store.home),
            "--connection",
            connection_id,
        ]
        if harness:
            expected += ["--harness"]
        if proof["pgid"] != pid or not same_argv(argv, [sys.executable, *expected]):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        key = "mcp14:" + bootstrap_key
        scope = "personal:" + self.connections.store.installation_id
        consumer = dict(
            kind="mcp14_transport_control",
            connection_id=connection_id,
            component_digest=component["digest"],
            wrapper_digest=digest(proof),
            bootstrap_key=bootstrap_key,
            workload_execution=False,
        )
        prior = self.entries.get(key)
        entry = dict(
            scope=scope,
            consumer=consumer,
            wrapper=proof,
            descriptor=descriptor,
            source="harness" if harness else "external",
            child=None,
        )
        if prior is not None:
            if any(prior[k] != entry[k] for k in ("scope", "consumer", "wrapper", "descriptor", "source")):
                raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
            return prior
        # A lost open reply cannot allocate the same physical wrapper twice.
        if any(x["wrapper"] == proof for x in self.entries.values()):
            raise PersonalError(ErrorCode.RECEIPT_PENDING)
        if len(self.entries) >= 8:
            raise PersonalError(ErrorCode.QUEUE_FULL)
        self.entries[key] = entry
        try:
            row = self.host.request(scope, key, copy.deepcopy(DEMAND), consumer=consumer, _control14=self)
            if row["state"] != "reserved":
                self.host.release(key)
                raise PersonalError(ErrorCode.RESOURCE_WAIT)
            self.host.attach_ready(key, proof)
        except BaseException:
            # No child GO, but the verified wrapper still exists. The reserved
            # allocation, if any, is not freed merely because opening failed.
            raise
        return entry

    def child(self, key: str, pid: int, nonce: str) -> dict[str, Any]:
        entry = self.entries[key]
        proof = identity(pid, nonce)
        argv = proof["argv"]
        if (
            proof["ppid"] != entry["wrapper"]["pid"]
            or proof["pgid"] != entry["wrapper"]["pid"]
            or not same_argv(argv, [sys.executable, "-I", "-B", "-m", "spl.personal.mcp_stdio14", "--nonce", nonce])
        ):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        entry["child"] = proof
        return proof

    def require(self, key: str) -> dict[str, Any]:
        entry = self.entries.get(key)
        if (
            entry is None
            or self.closed
            or not alive(entry["wrapper"])
            or entry["child"] is None
            or not alive(entry["child"])
        ):
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        with self.host.transaction() as c:
            row = c.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
            if (
                row is None
                or row["epoch"] != self.host.epoch
                or row["state"] != "active"
                or row["uncertainty"] is not None
                or json.loads(row["consumer"]) != entry["consumer"]
            ):
                raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        return entry

    def reap(self) -> None:
        # Host.release checks the exact whole process group and boot identity.
        # EOF, timeout or a dead leader alone is not proof of the child's end.
        from spl.daemon.host_resources import ended

        for key, entry in list(self.entries.items()):
            if not ended(entry["wrapper"]):
                continue
            with self.host.transaction() as c:
                exists = c.execute("SELECT 1 FROM allocations WHERE key=?", (key,)).fetchone()
            if exists is None or self.host.release(key):
                del self.entries[key]

    def close(self) -> None:
        from .dispatch_process import terminate_owned

        errors = []
        for key, entry in list(self.entries.items()):
            try:
                from spl.daemon.host_resources import ended

                with self.host.transaction() as c:
                    exists = c.execute("SELECT 1 FROM allocations WHERE key=?", (key,)).fetchone()
                if exists is None:
                    if not ended(entry["wrapper"]) and not terminate_owned(entry["wrapper"]):
                        raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
                    del self.entries[key]
                    continue
                if not self.host.release(key):
                    if not terminate_owned(entry["wrapper"]):
                        raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
                    if not self.host.release(key):
                        raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
                del self.entries[key]
            except BaseException as exc:
                errors.append(exc)
        if errors:
            raise BaseExceptionGroup("MCP transport process end unproven", errors)
        self.closed = True
        if getattr(self.host, "_mcp_control14", None) is self:
            self.host._mcp_control14 = None
