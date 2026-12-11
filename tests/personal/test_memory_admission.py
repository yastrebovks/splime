"""Fail-fast, sustainable memory, owner risk decisions, and Linux pressure."""

from copy import deepcopy
from threading import RLock
from types import SimpleNamespace

import pytest

from spl.personal.local_python.service import PythonFailure
from spl.personal.memory_admission import assessment, preflight, accept_risk, gb
from spl.personal.personal_admission import check

GIB = 1 << 30


def service(*, cap=24, available=26, total=32, owned=0, vm=16):
    resources = {
        "policy": {
            "revision": 1,
            "limits": {
                "memory_cap_bytes": cap * GIB,
                "os_reserve_bytes": 2 * GIB,
                "cpu_millicores": 8000,
                "processes": 64,
                "disk_reserve_bytes": 0,
            },
        },
        "usage": {"committed_memory_bytes": 0, "cpu_millicores": 0, "processes": 0},
        "inventory": {
            "hardware": {"physical_memory_bytes": total * GIB},
            "readings": {"available_memory": {"value": available * GIB}, "disk_free": {"value": 100 * GIB}},
        },
    }
    zero = lambda: {"memory_bytes": 0, "cpu_millicores": 0, "processes": 0}
    resident = SimpleNamespace(loaded={"profile_id": "Other model", "vram_bytes": 0, "gpu_plan": {}}, slots=[])
    owner = SimpleNamespace(
        reservation=lambda: {**zero(), "memory_bytes": owned * GIB},
        _members=lambda: [resident] if owned else [],
        _queue_reason=lambda resource: "Waiting for " + resource + ". Used by Other model. Unload in Resources.",
    )
    decisions = {}
    experience = SimpleNamespace(
        read=lambda key, default: deepcopy(decisions.get(key, default)),
        write=lambda key, value: decisions.update({key: deepcopy(value)}),
    )
    return SimpleNamespace(
        host=SimpleNamespace(resources=lambda: resources),
        local_python=SimpleNamespace(usage=zero),
        local_ai=owner,
        native_models=None,
        task_models=None,
        placements=SimpleNamespace(docker=lambda: {"memory_bytes": vm * GIB}),
        experience=experience,
    )


@pytest.mark.parametrize(
    "which,kwargs,demand",
    [
        ("Personal memory limit", {"cap": 8}, {"memory_bytes": 12 * GIB}),
        ("physical memory after the OS reserve", {"cap": 64}, {"memory_bytes": 31 * GIB}),
        ("Docker VM memory", {"vm": 4}, {"memory_bytes": 5 * GIB, "docker_memory_bytes": 5 * GIB}),
        ("sustainably available memory", {}, {"memory_bytes": 23 * GIB}),
    ],
)
def test_impossible_demand_refuses_immediately_with_numbers_breakdown_and_actions(which, kwargs, demand):
    demand = {
        **demand,
        "profile_id": "big",
        "memory_terms": {
            "weights_bytes": 16 * GIB,
            "kv_bytes": 2 * GIB,
            "workspace_bytes": GIB,
            "uncertainty_bytes": 4 * GIB,
        },
    }
    with pytest.raises(PythonFailure) as caught:
        preflight(service(**kwargs), demand)
    error = caught.value
    assert error.code == "model_exceeds_memory_limit"
    assert which in error.public_message and "weights:" in error.public_message and "Use GPU" in error.public_message
    assert error.details["memory_terms"] == demand["memory_terms"] and "Reduce context" in error.details["actions"]


def test_in_budget_request_waits_for_named_occupant_then_can_start_after_release():
    app = service(cap=24, available=10, owned=12)
    demand = {"memory_bytes": 14 * GIB, "cpu_millicores": 1000, "processes": 2}
    with pytest.raises(PythonFailure) as caught:
        check(app, demand)
    assert caught.value.code == "resource_wait" and "Other model" in caught.value.public_message
    assert "GB" in caught.value.public_message and "Unload" in caught.value.public_message
    app.host.resources()["inventory"]["readings"]["available_memory"]["value"] = 22 * GIB
    app.local_ai.reservation = lambda: {"memory_bytes": 0, "cpu_millicores": 0, "processes": 0}
    assert check(app, demand)["demand"] == demand


def test_docker_capacity_shortfall_refuses_but_other_work_still_queues():
    app = service(vm=4)
    demand = {"memory_bytes": int(3.7 * GIB), "docker_memory_bytes": int(3.7 * GIB)}
    with pytest.raises(PythonFailure) as caught:
        check(app, demand)
    assert (
        caught.value.code == "model_exceeds_memory_limit"
        and "Docker VM memory" in caught.value.details["hard_exceeded"]
    )
    held = SimpleNamespace(loaded={"docker_memory_bytes": 2 * GIB}, slots=[])
    app.local_ai._members = lambda: [held]
    demand = {"memory_bytes": 2 * GIB, "docker_memory_bytes": 2 * GIB}
    with pytest.raises(PythonFailure) as caught:
        check(app, demand)
    assert caught.value.code == "resource_wait"
    app.local_ai._members = lambda: []
    assert check(app, demand)["demand"] == demand


def test_explicit_risk_decision_only_overrides_sustainable_estimate():
    app = service()
    demand = {"profile_id": "big", "configuration": {"run_on": "cpu"}, "memory_bytes": 23 * GIB}
    with pytest.raises(PythonFailure):
        accept_risk(app, demand, [])
    accepted = accept_risk(app, demand, ["memory_pressure_risk"])
    assert accepted["risk_accepted"] and not accepted["blocked"]
    assert preflight(app, demand)["risk_accepted"]
    with pytest.raises(PythonFailure):
        preflight(app, {**demand, "configuration": {"run_on": "gpu"}})
    app.host.resources()["policy"]["limits"]["memory_cap_bytes"] = 20 * GIB
    with pytest.raises(PythonFailure) as caught:
        preflight(app, demand)
    assert caught.value.details["hard_exceeded"] == ["Personal memory limit"]


def test_function_demand_uses_the_same_fail_fast_sum():
    with pytest.raises(PythonFailure) as caught:
        check(service(cap=1), {"resident_bytes": GIB, "scratch_bytes": GIB})
    assert caught.value.code == "model_exceeds_memory_limit"


def test_cpu_backend_refresh_never_opens_cuda_artifacts(monkeypatch):
    from spl.personal.local_ai import LocalAI

    owner = object.__new__(LocalAI)
    owner.lock = RLock()
    owner.snapshot = {"runtime": {"backend": "CPU"}}
    owner.official_cuda = SimpleNamespace(
        selection={"backend": "auto"},
        rejected=lambda _: [],
        state={"end_confirmed": True},
        installed=lambda *a, **k: pytest.fail("CPU accessed CUDA artifacts"),
    )
    owner.service = SimpleNamespace(host=SimpleNamespace(policy=lambda: {"limits": {"gpu_use": "off"}}))
    monkeypatch.setattr("spl.personal.gpu_runtime.runtime_choice", lambda *a, **k: ({"backend": "CPU"}, "CPU selected"))
    owner.refresh_backend({}, verify_cuda=True)
    assert owner.snapshot["runtime"]["backend"] == "CPU"


def test_linux_pressure_is_sustained_or_immediately_low_available_memory():
    from spl.personal.linux_memory import MemoryPressure

    clock = [0.0]
    sample = {"total": 32 * GIB, "available": 8 * GIB, "some": 25, "full": 12}
    pressure = MemoryPressure(sample=lambda: sample, clock=lambda: clock[0])
    assert not pressure.stop_requested()
    clock[0] = 1
    assert not pressure.stop_requested()
    clock[0] = 2.1
    with pytest.raises(PythonFailure) as caught:
        pressure.check()
    assert caught.value.code == "system_memory_pressure" and "Use GPU" in caught.value.public_message
    clock[0] = 3
    sample.update(some=0, full=0)
    assert not pressure.stop_requested()
    clock[0] = 4
    sample["available"] = 256 << 20
    assert pressure.stop_requested()


def test_scope_attaches_exact_pid_without_changing_parent_or_launching_runtime(monkeypatch, tmp_path):
    from spl.personal import linux_memory

    calls = []
    monkeypatch.setattr(linux_memory.sys, "platform", "linux")
    monkeypatch.setattr(linux_memory.shutil, "which", lambda name: "/usr/bin/busctl")
    monkeypatch.setattr(linux_memory.Path, "exists", lambda self: True)
    monkeypatch.setattr(
        linux_memory.subprocess, "run", lambda command, **kwargs: calls.append(command) or SimpleNamespace(returncode=0)
    )
    result = linux_memory.attach_scope(tmp_path, role="model", memory_bytes=2 * GIB, pid=1234)
    assert result["available"] and result["memory_max_bytes"] > result["memory_high_bytes"] > 2 * GIB
    command = calls[0]
    assert command[command.index("PIDs") + 1 : command.index("PIDs") + 4] == ["au", "1", "1234"]
    assert "MemoryHigh" in command and "MemoryMax" in command and "app.slice" in command


def test_memory_numbers_are_locale_independent():
    assert gb(23_400_000_000) == "23.4 GB"


def test_per_chat_runtime_selection_keeps_catalog_identity_and_cpu_does_no_cuda_io(monkeypatch):
    from spl.personal.local_ai import LocalAI

    owner = object.__new__(LocalAI)
    owner.lock = RLock()
    owner.snapshot = {"runtime": {"backend": "Vulkan", "sha256": "global"}}
    owner.digest = "catalog-before"
    owner.service = SimpleNamespace(host=SimpleNamespace(policy=lambda: {"limits": {"gpu_use": "auto"}}))
    owner.official_cuda = SimpleNamespace(
        selection={"backend": "auto"},
        rejected=lambda _: [],
        installed=lambda *a, **k: pytest.fail("CPU accessed CUDA artifacts"),
    )
    monkeypatch.setattr(
        "spl.personal.gpu_runtime.runtime_choice",
        lambda *a, **k: ({"backend": "CPU", "sha256": "request"}, "CPU selected"),
    )
    runtime, _ = owner.request_runtime({"memory": {}}, {"gpu_use": "off"})
    assert (
        runtime["backend"] == "CPU"
        and owner.snapshot["runtime"]["sha256"] == "global"
        and owner.digest == "catalog-before"
    )


def test_owned_task_reservations_are_already_in_local_ai_aggregate_and_count_once():
    app = service(available=10, owned=12)
    app.task_models = SimpleNamespace(reservation=lambda: {"memory_bytes": 12 * GIB})
    result = assessment(app, {"memory_bytes": 20 * GIB})
    assert result["limits"]["sustainably available memory"] < 16 * GIB and result["blocked"]


def test_per_chat_runtime_reuses_verified_weights_but_keeps_other_setup_refusals():
    from spl.personal.local_ai import LocalAI

    owner = object.__new__(LocalAI)
    owner.models = {"ready": {"state": "ready", "hash_verified": True}}
    original = {"state": "needs_setup", "hash_verified": True, "error_code": "runtime_backend_changed"}
    owner.model = lambda entity: dict(original)
    assert owner.request_model("ready")["state"] == "ready" and original["state"] == "needs_setup"
    original["error_code"] = "placement_consent_required"
    assert owner.request_model("ready")["state"] == "needs_setup"
    original["error_code"] = "runtime_backend_changed"
    owner.models["ready"]["hash_verified"] = False
    assert owner.request_model("ready")["state"] == "needs_setup"


def test_explicit_chat_gpu_can_choose_prepared_gpu_without_changing_global_cpu(monkeypatch):
    from spl.personal.local_ai import LocalAI

    calls = []
    owner = object.__new__(LocalAI)
    owner.service = SimpleNamespace(host=SimpleNamespace(policy=lambda: {"limits": {"gpu_use": "off"}}))
    owner.official_cuda = SimpleNamespace(
        selection={"backend": "CPU"},
        rejected=lambda _: [],
        installed=lambda *a, **k: calls.append(k) or {"backend": "CUDA"},
    )

    def choice(*args, **kwargs):
        assert kwargs["preference"] == "auto" and kwargs["installed_cuda"]["backend"] == "CUDA"
        return {"backend": "CUDA"}, "Prepared request runtime"

    monkeypatch.setattr("spl.personal.gpu_runtime.runtime_choice", choice)
    assert owner.request_runtime({"memory": {}}, {"gpu_use": "on"}, preference="auto")[0]["backend"] == "CUDA"
    assert calls == [{"verify": False}] and owner.official_cuda.selection["backend"] == "CPU"


def test_queue_names_task_holder_with_open_stop_and_unknown_end_action():
    from spl.personal.local_ai import LocalAI

    owner = object.__new__(LocalAI)
    owner.lock = RLock()
    owner.loaded = None
    owner.generations = {}
    row = {"name": "Transcribe", "profile_id": "whisper-base", "state": "running"}
    owner.service = SimpleNamespace(task_models=SimpleNamespace(holds={"one": {}}, status=lambda entity: row))
    message = owner._queue_reason("memory")
    assert "Transcribe (whisper-base)" in message and "Open in Studio" in message and "Stop task" in message
    row["state"] = "unknown"
    assert "Force stop model" in owner._queue_reason("memory")
