"""Waiting retains an idle model softly, without monopolising the resident slot."""

from copy import deepcopy
import sys
import time

from .test_local_python import python_service as python_service
from .test_agents import approve, publish
from .test_runtime_recovery import wait_for
from spl.personal.agents import Agents
from spl.personal.local_python.supervisor import OwnedProcess


def waiting_run(service, *, completed_configuration=None):
    approved = approve(service, publish(service))
    run = service.agents._new_run(service.agents._pin(approved), "test", caller={"kind": "owner"})
    if completed_configuration is not None:
        # This synthetic waiting state skips _model; explicitly supply the
        # runtime-confirmed snapshot that _model records before asking approval.
        run.update(model_configuration=deepcopy(completed_configuration), configuration_status="runtime_confirmed")
    run.update(state="waiting_for_answer", pending={"id": "question"})
    service.agents._save(run)
    return run


def test_waiting_agent_soft_pin_allows_eviction_with_end_and_keeps_configuration(python_service, monkeypatch):
    service = python_service.service
    owner = service.local_ai
    native = owner.runtime_for("qwen3.5-4b")
    other = owner.runtime_for("qwen3.5-0.8b")
    ready = native.root / "short-model-ready"
    process = OwnedProcess(
        native.root / "process-soft-pin",
        [sys.executable, "-c", f"import time;from pathlib import Path;Path({str(ready)!r}).touch();time.sleep(60)"],
        stop_grace=1,
    )
    wait_for(ready.exists)
    config = {"context_tokens": 4096, "run_on": "cpu", "gpu_layers": 0}
    native.server = process
    native.loaded = {
        "state": "loaded",
        "profile_id": "qwen3.5-4b",
        "memory_bytes": 32 << 20,
        "threads": 1,
        "last_used": time.monotonic(),
        "idle_seconds": 3600,
        "process_identity": process.identity,
        "context_tokens": 4096,
        "configuration": config,
    }
    native.slots = [{"busy": False, "namespace": None}]
    requested = service.agents._model_configuration("qwen3.5-4b")
    assert requested["run_on"] == "auto" and requested["gpu_layers"] == -1
    run = waiting_run(service, completed_configuration=config)
    assert run["initial_model_configuration"] == requested and run["requested_model_configuration"] == requested
    assert run["configuration_status"] == "runtime_confirmed"
    monkeypatch.setattr(owner, "resident_limit", lambda **_: 1)
    try:
        assert owner.pinned("qwen3.5-4b") and not owner.hard_pinned("qwen3.5-4b")
        holder = owner.holders("qwen3.5-4b")[0]
        assert "waiting for your approval" in holder["message"] and holder["actions"] == ["Open", "Cancel run"]
        other._make_room(16 << 20, 0, service.host.policy()["limits"])
        assert native.loaded is None and native.last_runtime["exit_confirmed"] and native.slots == []
        saved = service.agents._read(run["id"])
        assert saved["model_configuration"] == config
        assert saved["requested_model_configuration"] == requested and saved["initial_model_configuration"] == requested
        assert saved["configuration_status"] == "runtime_confirmed"
        assert owner.pinned("qwen3.5-4b")  # The waiting run still exists.
    finally:
        assert process.close(force=True)
        native.server = native.loaded = None
        native.slots = []


def test_queued_agent_does_not_borrow_another_resident_configuration(python_service, monkeypatch):
    service = python_service.service
    owner = service.local_ai
    approved = approve(service, publish(service))
    requested = service.agents._model_configuration("qwen3.5-4b")
    resident = {"context_tokens": 4096, "run_on": "cpu", "gpu_layers": 0}
    assert requested != resident
    native = owner.runtime_for("qwen3.5-4b")
    monkeypatch.setattr(native, "loaded", {"context_tokens": 4096, "configuration": resident})
    queued = service.agents._new_run(service.agents._pin(approved), "test", caller={"kind": "owner"})
    assert queued["state"] == "queued" and queued["configuration_status"] == "requested"
    assert queued["model_configuration"] == requested
    assert queued["initial_model_configuration"] == requested and queued["requested_model_configuration"] == requested


def test_only_active_model_call_hard_pins_and_recovery_of_waiting_is_soft(python_service):
    service = python_service.service
    owner = service.local_ai
    run = waiting_run(service)
    assert not owner.hard_pinned(run["model_profile"])
    service.agents._update(run["id"], state="running", active={"kind": "model", "id": "request"})
    assert owner.hard_pinned(run["model_profile"])
    service.agents._update(run["id"], state="waiting_for_answer", active=None)
    owner.pins.clear()
    recovered = Agents(service)
    try:
        assert owner.pinned(run["model_profile"]) and not owner.hard_pinned(run["model_profile"])
        assert run["id"] in recovered.waiting
        assert recovered._read(run["id"])["model_configuration"] == run["model_configuration"]
    finally:
        recovered.close()


def test_one_shot_admission_can_evict_the_idle_root_runtime(python_service, monkeypatch):
    from threading import RLock
    from types import SimpleNamespace
    import pytest
    from spl.personal.task_models import TaskModels

    service = python_service.service
    owner = service.local_ai
    native = owner.runtime_for("qwen3.5-4b")
    assert native is owner
    ready = native.root / "task-eviction-ready"
    process = OwnedProcess(
        native.root / "process-task-eviction",
        [sys.executable, "-c", f"import time;from pathlib import Path;Path({str(ready)!r}).touch();time.sleep(60)"],
        stop_grace=1,
    )
    wait_for(ready.exists)
    native.server = process
    native.loaded = {
        "state": "loaded",
        "profile_id": "qwen3.5-4b",
        "memory_bytes": 32 << 20,
        "threads": 1,
        "last_used": time.monotonic(),
        "idle_seconds": 3600,
        "process_identity": process.identity,
        "context_tokens": 4096,
        "configuration": {"context_tokens": 4096, "run_on": "cpu", "gpu_layers": 0},
    }
    native.slots = [{"busy": False, "namespace": None}]
    task = object.__new__(TaskModels)
    task.service = service
    task.owner = owner
    task.lock = RLock()
    task.holds = {}
    task.cancels = {
        "incoming": SimpleNamespace(
            wait=lambda _: pytest.fail("An idle root model must be evicted instead of waiting for its own slot.")
        )
    }
    task._guard = lambda _: None
    task._read = lambda _: {"profile_id": "whisper-base"}
    updates = []
    task._update = lambda _, **value: updates.append(value)
    monkeypatch.setattr(owner, "resident_limit", lambda **_: 1)
    demand = {"memory_bytes": 16 << 20, "cpu_millicores": 1000, "processes": 2}
    try:
        task._admit("incoming", demand)
        assert native.loaded is None and native.last_runtime["exit_confirmed"] and native.slots == []
        assert process.ended() and task.holds["incoming"]["memory_bytes"] == 16 << 20
        assert updates[-1]["state"] == "running" and not updates[-1]["queue_reason"]
    finally:
        assert process.close(force=True)
        native.server = native.loaded = None
        native.slots = []
