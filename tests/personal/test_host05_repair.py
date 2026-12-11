"""Repair14 regression contracts: settlement and bounded physical ownership."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import time

import pytest

from spl.daemon.host_resources import HostAuthority, tool_demand
from spl.personal.dispatch_recovery import same_process
from spl.personal.errors import ErrorCode, PersonalError
from spl.personal.validation import new_id

from .test_dispatch04 import accepted, dispatch_service as dispatch_service


@pytest.mark.parametrize(
    ("action", "boundary"),
    [
        ("stop", "dispatch_after_B_before_C"),
        ("stop", "dispatch_after_C"),
        ("pause", "dispatch_after_C"),
        ("stop", "dispatch_after_prepare"),
    ],
)
def test_no_start_cancel_settles_while_gate_closed(dispatch_service, monkeypatch, action, boundary):
    service, version, profile = dispatch_service
    task = accepted(service, version)

    def no_process(*args, **kwargs):
        pytest.fail("Cancellation of this positively unstarted action must not spawn")

    # All process calls below are ps telemetry, not execution; instrument only
    # the dispatch module's supervisor call after B/C via the existing fault.
    reached = []

    def fault(name):
        if name == boundary and not reached:
            life = service.host.lifecycle()
            reached.append(
                service.host.mutate(
                    "lifecycle",
                    {
                        "schema_version": 1,
                        "operation_id": new_id(),
                        "expected_revision": life["revision"],
                        "action": action,
                    },
                )
            )
            service.sync_host_gates()

    service.engine.fault = fault
    service.dispatch_task(
        task["id"],
        {
            "expected_revision": task["revision"],
            "capability_version": 1,
            "profile_digest": profile,
        },
    )
    assert reached
    monkeypatch.setattr(service.engine, "_spawn", no_process)
    service.engine.fault = lambda _: None
    run_id = service.store.dispatch(task["id"])["run_id"]
    service.engine.cancel(task["id"], service.store.task(task["id"])["revision"])
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: service.engine.reconcile(task["id"]), range(12)))
    for result in results:
        assert result["task"]["state"] == "cancelled"
        assert result["task"]["budget"]["used_actions"] == 1
        assert result["task"]["budget"]["reserved_actions"] == 0
        assert result["task"]["budget"]["active_ms"] == 0
    assert service.store.dispatch(task["id"])["run_id"] == run_id
    assert len(service.registry.store.list_runs()) == int(run_id is not None)
    life = service.host.lifecycle()
    assert not life["execution_enabled"] if action == "stop" else life["queue_paused"]


@pytest.mark.parametrize("legacy", [False, True])
def test_full_fifo_refuses_renew_atomically_then_renews_same_receipt(tmp_path, legacy):
    if legacy:
        import hashlib
        import json
        import os
        import sqlite3
        from pathlib import Path

        fixtures = Path(__file__).parent / "fixtures"
        raw = (fixtures / "historical-host10.sql").read_bytes()
        provenance = json.loads((fixtures / "historical-host10-provenance.json").read_text())
        assert hashlib.sha256(raw).hexdigest() == provenance["fixture_sha256"]
        assert (
            hashlib.sha256((fixtures / provenance["producer_file"]).read_bytes()).hexdigest()
            == provenance["producer_sha256"]
        )
        root = Path(os.environ["SPL_PERSONAL_HOST_ROOT"])
        root.mkdir(mode=0o700)
        with sqlite3.connect(root / "host.sqlite3") as conn:
            conn.executescript(raw.decode())
        (root / "host.sqlite3").chmod(0o600)
    host = HostAuthority.open(tmp_path / "home")
    try:
        if legacy:
            first = host.lookup("expired")
        else:
            first = host.request("regression", "expired", tool_demand(), wait_seconds=1)
            time.sleep(1.05)
        for index in range(32):
            host.request(f"regression-{index // 16}", f"waiting-{index}", tool_demand())
        before = host.lookup("expired")
        assert before["state"] == "expired"
        if legacy:
            with pytest.raises(PersonalError) as refused:
                host.request("regression", "expired", tool_demand(), renew=True)
            assert refused.value.code == ErrorCode.QUEUE_FULL
        else:
            assert host.request("regression", "expired", tool_demand(), renew=True) == before
        assert host.lookup("expired") == before
        assert len(host.resources()["waiting"]) == 32
        host.cancel_wait("waiting-0")
        renewed = host.request("regression", "expired", tool_demand(), renew=True)
        if legacy:
            assert renewed["state"] == "queued" and renewed["seq"] == first["seq"]
            assert len(host.resources()["waiting"]) == 32
        else:
            assert renewed == before and len(host.resources()["waiting"]) == 31
    finally:
        host.close()


def test_stop_retains_admitted_capacity_without_consuming_fifo(tmp_path):
    host = HostAuthority.open(tmp_path / "home")
    try:
        host.mutate(
            "lifecycle", {"schema_version": 1, "operation_id": new_id(), "expected_revision": 1, "action": "start"}
        )
        admitted = host.request("regression", "admitted", tool_demand())
        assert admitted["state"] == "reserved"
        life = host.lifecycle()
        host.mutate(
            "lifecycle",
            {"schema_version": 1, "operation_id": new_id(), "expected_revision": life["revision"], "action": "pause"},
        )
        for index in range(32):
            host.request(f"regression-{index // 16}", f"waiting-{index}", tool_demand())
        life = host.lifecycle()
        host.mutate(
            "lifecycle",
            {"schema_version": 1, "operation_id": new_id(), "expected_revision": life["revision"], "action": "stop"},
        )
        assert host.lookup("admitted")["state"] == "reserved"
        snapshot = host.resources()
        assert snapshot["usage"]["reserved_memory_bytes"] > 0
        assert len(snapshot["waiting"]) == 32
        assert snapshot["lifecycle"]["drain"] == "stopped"
    finally:
        host.close()


def test_process_witness_allows_executable_alias_but_not_changed_identity(tmp_path):
    alias = tmp_path / "python-alias"
    alias.symlink_to(Path(sys.executable).resolve())
    left = {
        "pid": 123,
        "pgid": 123,
        "ppid": 99,
        "start": "fixed",
        "boot": "boot",
        "nonce": "nonce",
        "command": f"{alias} -m owned.worker --nonce nonce",
    }
    right = {**left, "command": f"{Path(sys.executable).resolve()} -m owned.worker --nonce nonce"}
    assert same_process(left, right)
    if sys.platform == "darwin":
        assert same_process(
            {**left, "command": f"{sys.executable} -m owned.worker --nonce nonce"},
            {
                **right,
                "command": f"{sys.base_prefix}/Resources/Python.app/Contents/MacOS/Python -m owned.worker --nonce nonce",
            },
        )
    assert not same_process(left, {**right, "command": f"{tmp_path}/foreign-python -m owned.worker --nonce nonce"})
    for key, value in [
        ("pid", 124),
        ("start", "later"),
        ("nonce", "other"),
        ("boot", "rebooted"),
        ("command", f"{sys.executable} -m other.worker --nonce nonce"),
    ]:
        assert not same_process(left, {**right, key: value})
