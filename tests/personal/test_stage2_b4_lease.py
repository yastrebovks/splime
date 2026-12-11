"""Draft qualification lease boundaries. A simulated runtime is not a qualification PASS."""

from spl.personal.local_python.service import PythonFailure
from uuid import uuid4
import time
import pytest
from .test_local_python import python_service as python_service
from .test_stage2_b3_wire import native_wire as native_wire


@pytest.fixture
def qualifying_wire(native_wire, monkeypatch):
    ai, wire = native_wire
    monkeypatch.setattr(
        ai.owner,
        "model",
        lambda profile: {
            "state": "ready" if profile == "qwen3.5-4b" else "not_downloaded",
            "hash_verified": profile == "qwen3.5-4b",
        },
    )
    return ai, wire


def wait(read, predicate, seconds=3):
    deadline = time.monotonic() + seconds
    while True:
        value = read()
        if predicate(value):
            return value
        assert time.monotonic() < deadline, value
        time.sleep(0.01)


def test_qualification_waits_for_an_agent_between_steps_and_cancels_without_eviction(qualifying_wire, monkeypatch):
    ai, wire = qualifying_wire
    root = ai.owner
    owner = "unit-pinned-agent"
    with root.pin_lock:
        root.pins[owner] = {"profile_id": "qwen3.5-4b", "name": "Private note reader", "state": "waiting_for_answer"}

    def forbidden():
        pytest.fail("Qualification evicted an Agent between its steps")

    original_unload = ai._unload
    monkeypatch.setattr(ai, "_unload", forbidden)
    try:
        job = root.qualifications.start("qwen3.5-4b", {"operation_id": str(uuid4())})
        queued = wait(
            lambda: root.qualifications.get(job["id"]), lambda q: q["state"] == "queued" and bool(q.get("queue_reason"))
        )
        assert "Private note reader" in queued["queue_reason"] and "Starts automatically" in queued["queue_reason"]
        root.qualifications.cancel(job["id"])
        final = wait(lambda: root.qualifications.get(job["id"]), lambda q: q["state"] == "cancelled")
        assert final["end_confirmed"] and final.get("status") not in {"Runs well", "Runs slowly"}
        assert not wire["requests"] and ai.loaded["profile_id"] == "qwen3.5-4b"
        assert root.pinned("qwen3.5-4b")
    finally:
        monkeypatch.setattr(ai, "_unload", original_unload)
        with root.pin_lock:
            root.pins.pop(owner, None)


def test_queued_qualification_does_not_block_the_pinned_agents_next_step(qualifying_wire):
    ai, wire = qualifying_wire
    root = ai.owner
    owner = "pinned-agent-next-step"
    with root.pin_lock:
        root.pins[owner] = {"profile_id": "qwen3.5-4b", "name": "Note reader", "state": "running"}
    try:
        job = root.qualifications.start("qwen3.5-4b", {"operation_id": str(uuid4())})
        wait(lambda: root.qualifications.get(job["id"]), lambda q: q["state"] == "queued")
        assert not root.qualifications.blocked("qwen3.5-4b")
        g = ai.chat(
            {
                "profile_id": "qwen3.5-4b",
                "session_id": "pinned-agent",
                "messages": [{"role": "user", "content": "Return an object."}],
                "tools": [],
                "max_tokens": 64,
                "cache": False,
            }
        )
        final = wait(lambda: ai.generation(g["id"]), lambda x: x["state"] in {"succeeded", "failed", "unknown"})
        assert final["state"] == "succeeded" and final["request_end_confirmed"] and len(wire["requests"]) == 1
        root.qualifications.cancel(job["id"])
        wait(lambda: root.qualifications.get(job["id"]), lambda q: q["state"] == "cancelled")
    finally:
        with root.pin_lock:
            root.pins.pop(owner, None)


def test_active_qualification_keeps_a_normal_request_queued_and_cancellable(qualifying_wire, monkeypatch):
    from threading import Event

    ai, wire = qualifying_wire
    root = ai.owner
    manager = root.qualifications
    ready = Event()
    release = Event()

    def hold(entity):
        assert manager._take(entity, ai)
        ready.set()
        assert release.wait(3)
        with root.lock:
            manager.active.pop("qwen3.5-4b", None)
            manager._update(entity, state="cancelled", end_confirmed=True)

    monkeypatch.setattr(manager, "_run", hold)
    job = manager.start("qwen3.5-4b", {"operation_id": str(uuid4())})
    try:
        assert ready.wait(2)
        g = ai.chat(
            {
                "profile_id": "qwen3.5-4b",
                "session_id": "another-owner-request",
                "messages": [{"role": "user", "content": "Return an object."}],
                "tools": [],
                "max_tokens": 64,
                "cache": False,
            }
        )
        wait(
            lambda: ai.generation(g["id"]),
            lambda x: x["state"] == "queued" and "qualification" in x["queue_reason"].lower(),
        )
        assert not wire["requests"] and not ai.slots[0]["busy"]
        ai.cancel(g["id"])
        final = wait(lambda: ai.generation(g["id"]), lambda x: x["state"] == "cancelled")
        assert final["request_end_confirmed"] and not final["native_dispatch_started"]
    finally:
        release.set()
        manager.threads[job["id"]].join(2)
        assert not manager.threads[job["id"]].is_alive()


def test_qualification_identity_ignores_free_ram_but_changes_with_resources(qualifying_wire):
    from copy import deepcopy
    from spl.hardware import hardware

    ai, wire = qualifying_wire
    manager = ai.owner.qualifications
    host = hardware()
    limits = ai.service.host.policy()["limits"]
    original, _ = manager.identity("qwen3.5-4b", host, limits)
    volatile = deepcopy(host)
    volatile["memory"]["available_bytes"] = 1
    volatile["disk"]["free_bytes"] = 1
    volatile["sampled_at"] = "later"
    assert manager.identity("qwen3.5-4b", volatile, limits)[0] == original
    changed = {**limits, "model_context_tokens": limits["model_context_tokens"] * 2}
    assert manager.identity("qwen3.5-4b", host, changed)[0] != original
    host["memory"]["total_bytes"] *= 2
    assert manager.identity("qwen3.5-4b", host, limits)[0] != original


def test_qualification_rejects_profile_changes_and_embedding_before_start(qualifying_wire, monkeypatch):
    ai, wire = qualifying_wire
    manager = ai.owner.qualifications
    with pytest.raises(PythonFailure) as error:
        manager.start("qwen3.5-4b", {"operation_id": str(uuid4()), "profile_id": "gpt-oss-20b"})
    assert error.value.code == "invalid_schema"
    with pytest.raises(PythonFailure) as error:
        manager.start("qwen3-embedding-0.6b", {"operation_id": str(uuid4())})
    assert error.value.code == "qualification_kind"
    assert not manager.jobs and not wire["requests"]


def test_recovery_requires_qualification_identity_not_just_an_idle_runtime(qualifying_wire):
    from spl.personal.validation import new_id

    ai, wire = qualifying_wire
    manager = ai.owner.qualifications
    entity = new_id()
    manager.jobs[entity] = {
        "id": entity,
        "profile_id": "qwen3.5-4b",
        "state": "unknown",
        "end_confirmed": False,
        "lease_acquired": True,
        "revision": 0,
        "created_at": time.time(),
        "status": None,
    }
    manager.active["qwen3.5-4b"] = entity
    ai.last_runtime = {"exit_confirmed": True, "qualification_id": new_id()}
    manager.reconcile()
    assert manager.blocked("qwen3.5-4b") and manager.get(entity)["state"] == "unknown"
    ai.last_runtime["qualification_id"] = entity
    manager.reconcile()
    final = manager.get(entity)
    assert final["state"] == "interrupted" and final["end_confirmed"] and final["status"] == "Failed qualification"
    assert not manager.blocked("qwen3.5-4b") and not wire["requests"]


def test_qualification_does_not_overtake_a_previously_accepted_queued_generation(qualifying_wire):
    from spl.personal.validation import new_id

    ai, wire = qualifying_wire
    manager = ai.owner.qualifications
    entity = new_id()
    ai.generations[entity] = {
        "id": entity,
        "state": "queued",
        "profile_id": "qwen3.5-4b",
        "request_end_confirmed": False,
    }
    job = manager.start("qwen3.5-4b", {"operation_id": str(uuid4())})
    try:
        final = wait(lambda: manager.get(job["id"]), lambda q: bool(q.get("queue_reason")))
        assert final["state"] == "queued" and not manager.blocked("qwen3.5-4b")
        manager.cancel(job["id"])
        final = wait(lambda: manager.get(job["id"]), lambda q: q["state"] == "cancelled")
        assert final["end_confirmed"] and ai.generations[entity]["state"] == "queued" and not wire["requests"]
    finally:
        ai.generations.pop(entity, None)


def test_repeated_unload_keeps_exact_process_and_qualification_end(qualifying_wire):
    from types import SimpleNamespace
    from spl.personal.validation import new_id

    ai, wire = qualifying_wire
    identity = {"pid": 111, "started_at": 123.0}
    qualification = new_id()
    ai.loaded.update(process_identity=identity, qualification_id=qualification)
    ai.server = SimpleNamespace(close=lambda: True)
    first = ai._unload()
    second = ai._unload()
    assert first["exit_confirmed"] and second["exit_confirmed"]
    assert second["process_identity"] == identity and second["qualification_id"] == qualification
    assert ai.last_runtime["process_identity"] == identity


def test_late_exact_end_releases_qualification_before_the_next_model_request(qualifying_wire):
    from spl.personal.validation import new_id
    from spl.personal.local_python.service import PythonFailure

    ai, wire = qualifying_wire
    manager = ai.owner.qualifications
    entity = new_id()
    manager.jobs[entity] = {
        "id": entity,
        "profile_id": "qwen3.5-4b",
        "state": "unknown",
        "end_confirmed": False,
        "lease_acquired": True,
        "revision": 0,
        "created_at": 0,
        "status": None,
    }
    manager.active["qwen3.5-4b"] = entity
    ai.last_runtime = {"exit_confirmed": False, "qualification_id": entity}
    with pytest.raises(PythonFailure):
        ai._qualification_wait("qwen3.5-4b", None)
    ai.last_runtime["exit_confirmed"] = True
    # No UI, get(), catalog() or explicit reconcile call is needed to admit again.
    ai._qualification_wait("qwen3.5-4b", None)
    assert manager.jobs[entity]["state"] == "interrupted" and manager.jobs[entity]["end_confirmed"]
    assert "qwen3.5-4b" not in manager.active and not wire["requests"]


def test_new_qualification_reconciles_late_end_without_a_prior_ui_read(qualifying_wire, monkeypatch):
    from uuid import uuid4
    from spl.personal.validation import new_id

    ai, wire = qualifying_wire
    manager = ai.owner.qualifications
    entity = new_id()
    manager.jobs[entity] = {
        "id": entity,
        "operation_id": str(uuid4()),
        "profile_id": "qwen3.5-4b",
        "state": "unknown",
        "end_confirmed": False,
        "lease_acquired": True,
        "revision": 0,
        "created_at": 0,
        "status": None,
    }
    manager.active["qwen3.5-4b"] = entity
    ai.last_runtime = {"exit_confirmed": True, "qualification_id": entity}

    def no_effect(new):
        manager._update(new, state="cancelled", end_confirmed=True)

    monkeypatch.setattr(manager, "_run", no_effect)
    new = manager.start("qwen3.5-4b", {"operation_id": str(uuid4())})
    manager.threads[new["id"]].join(2)
    assert (
        new["id"] != entity and manager.jobs[entity]["state"] == "interrupted" and manager.jobs[entity]["end_confirmed"]
    )
    assert manager.jobs[new["id"]]["state"] == "cancelled" and manager.jobs[new["id"]]["end_confirmed"]
    assert not wire["requests"]
