"""Resident models share one budget; pins and unresolved END cannot be evicted."""

from uuid import uuid4
import json
import sys
import time
import pytest
from .test_local_python import python_service as python_service
from .test_agents import publish, approve
from spl.personal.local_ai import LocalAI
from spl.personal.local_python.supervisor import OwnedProcess


def test_models_have_distinct_request_owners_and_reserve_once(python_service):
    owner = python_service.service.local_ai
    big = owner.runtime_for("qwen3.6-35b-a3b")
    small = owner.runtime_for("qwen3.5-4b")
    assert big is not small and big.request_lock is not small.request_lock
    assert owner.runtime_for("qwen3.5-4b") is small
    for runtime, size in ((big, 22 << 30), (small, 3 << 30)):
        runtime.loaded = {"state": "loaded", "profile_id": runtime.bound_profile, "memory_bytes": size, "threads": 4}
        runtime.slots = [{"busy": False, "namespace": None}]
    try:
        assert owner.reservation() == {"memory_bytes": 25 << 30, "cpu_millicores": 0, "processes": 4}
        small.slots[0]["busy"] = True
        assert owner.reservation()["cpu_millicores"] == 4000
        small.loaded["state"] = "unknown"
        small.slots[0]["busy"] = False
        assert owner.reservation()["cpu_millicores"] == 4000
    finally:
        big.loaded = small.loaded = None
        big.slots = small.slots = []


def test_agent_between_steps_and_waiting_pins_its_model(python_service):
    s = python_service.service
    agent = approve(s, publish(s))
    r = s.agents._new_run(s.agents._pin(agent), "test", caller={"kind": "owner"})
    r.update(state="waiting_for_answer", pending={"id": "question"})
    s.agents._save(r)
    assert s.local_ai.pinned("qwen3.5-4b")
    s.agents._update(r["id"], state="running", pending=None)
    assert s.local_ai.pinned("qwen3.5-4b")
    s.agents._update(r["id"], state="succeeded", end_confirmed=True)
    assert not s.local_ai.pinned("qwen3.5-4b")


def test_rolled_back_agent_cannot_leave_a_phantom_model_pin(python_service):
    s = python_service.service
    a = approve(s, publish(s))
    r = s.agents._new_run(s.agents._pin(a), "test", caller={"kind": "owner"})
    with pytest.raises(ValueError, match="rollback"):
        with s.agents.transaction() as c:
            s.agents._save(r, c)
            raise ValueError("rollback")
    assert not s.local_ai.pinned(r["model_profile"])


def test_rolled_back_approval_cannot_change_automatic_model_choices(python_service):
    s = python_service.service
    a = publish(s)
    with pytest.raises(ValueError, match="rollback"):
        with s.agents.transaction():
            approve(s, a)
            raise ValueError("rollback")
    assert a["id"] not in s.local_ai.agent_models


def test_unresolved_owned_process_keeps_reservation_until_reaped(python_service):
    s = python_service.service
    root = s.local_ai.root
    process = OwnedProcess(
        root / "process-recovery-case", [sys.executable, "-c", "import time;time.sleep(60)"], timeout=90
    )
    checkpoint = {
        "state": "loaded",
        "profile_id": "qwen3.5-4b",
        "memory_bytes": 3 << 30,
        "threads": 4,
        "process_identity": process.identity,
        "process_directory": str(process.directory),
        "exit_confirmed": False,
    }
    (root / "runtime.json").write_text(json.dumps(checkpoint))
    recovered = None
    try:
        recovered = LocalAI(s)
        assert recovered.reservation()["memory_bytes"] == 3 << 30
        assert recovered.runtime()["exit_confirmed"] is False
        assert recovered.runtime()["state"] == "unknown"
        assert process.close()
        deadline = time.monotonic() + 2
        while not recovered.runtime()["exit_confirmed"] and time.monotonic() < deadline:
            time.sleep(0.025)
        assert recovered.runtime()["exit_confirmed"]
        assert recovered.reservation()["memory_bytes"] == 0
    finally:
        if recovered:
            recovered.close()
        assert process.close()


def test_resident_limit_automatic_and_manual_policy(python_service, monkeypatch):
    s = python_service.service
    ai = s.local_ai
    sample = s.host.sample(s.host.root)
    sample["hardware"].update(physical_memory_bytes=128 << 30, logical_cpus=8)
    sample["readings"]["available_memory"]["value"] = 100 << 30
    monkeypatch.setattr(s.host, "sample", lambda _: sample)
    ai.select("qwen3.6-35b-a3b")
    ai.select("qwen3.5-4b")
    p = s.host.policy()
    limits = {
        **p["limits"],
        "memory_cap_bytes": 65 << 30,
        "os_reserve_bytes": 8 << 30,
        "cpu_millicores": 8100,
        "model_cpu_threads": 8,
        "model_resident_limit": 0,
    }
    s.host.mutate(
        "policy",
        {"schema_version": 1, "operation_id": str(uuid4()), "expected_revision": p["revision"], "limits": limits},
    )
    assert ai.resident_limit() == 2
    p = s.host.policy()
    limits["model_resident_limit"] = 1
    s.host.mutate(
        "policy",
        {"schema_version": 1, "operation_id": str(uuid4()), "expected_revision": p["revision"], "limits": limits},
    )
    assert ai.resident_limit() == 1


def test_physical_memory_pressure_evicts_idle_model_even_below_policy_and_n(python_service, monkeypatch):
    s = python_service.service
    ai = s.local_ai
    big = ai.runtime_for("qwen3.6-35b-a3b")
    small = ai.runtime_for("qwen3.5-4b")
    big.loaded = {
        "state": "loaded",
        "profile_id": "qwen3.6-35b-a3b",
        "memory_bytes": 22 << 30,
        "threads": 4,
        "last_used": 1,
    }
    big.slots = [{"busy": False, "namespace": None}]
    sample = s.host.sample(s.host.root)
    sample["hardware"]["physical_memory_bytes"] = 128 << 30
    sample["readings"]["available_memory"]["value"] = 3 << 30
    monkeypatch.setattr(s.host, "sample", lambda _: sample)
    monkeypatch.setattr(ai, "resident_limit", lambda **_: 2)
    evicted = []
    original_unload = big._unload

    def unload():
        evicted.append(big.loaded["profile_id"])
        big.loaded = None
        big.slots = []
        sample["readings"]["available_memory"]["value"] = 25 << 30
        return {"exit_confirmed": True}

    monkeypatch.setattr(big, "_unload", unload)
    try:
        small._make_room(4 << 30, 0, {"memory_cap_bytes": 65 << 30})
        assert evicted == ["qwen3.6-35b-a3b"]
    finally:
        big.loaded = None
        big.slots = []
        monkeypatch.setattr(big, "_unload", original_unload)
