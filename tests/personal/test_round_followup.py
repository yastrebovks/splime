"""Cold resource contention must be queued and pre-dispatch refusals known."""

from threading import Event, RLock, Thread
from types import SimpleNamespace
from uuid import uuid4
import time
import pytest
from spl.personal.local_ai import LocalAI
from spl.personal.generation_identity import loaded, resolved
from spl.personal.local_python.service import PythonFailure
from .test_local_python import python_service as python_service, source
from .test_agents import publish, approve


def test_load_waits_for_transient_admission_and_can_be_cancelled():
    ai = object.__new__(LocalAI)
    ai.request_lock = RLock()
    ai.stopping = Event()
    waiting = Event()
    cancel = Event()
    out = []

    def load(*args, **kw):
        raise PythonFailure("resource_wait", 409, "Resources occupied")

    ai._load = load

    def run():
        try:
            ai.load({"profile_id": "4b"}, aborted=cancel.is_set, on_wait=waiting.set)
        except Exception as exc:
            out.append(exc)

    thread = Thread(target=run)
    thread.start()
    try:
        assert waiting.wait(2), out
        assert not out
        cancel.set()
        thread.join(2)
        assert not thread.is_alive() and str(out[0]) == "model_load_aborted"
    finally:
        cancel.set()
        thread.join(2)


def test_generation_resource_contention_stays_queued_then_dispatches_once():
    ai = object.__new__(LocalAI)
    ai.request_lock = RLock()
    ai.lock = RLock()
    ai.stopping = Event()
    ai.service = SimpleNamespace(
        local_python=SimpleNamespace(lock=RLock()),
        store=SimpleNamespace(installation_id="i", owner_id="o"),
        host=SimpleNamespace(policy=lambda: {"limits": {"memory_cap_bytes": 256 << 20}}),
    )
    # Supply the immutable acceptance/load snapshots that an actual submitted
    # generation has; resource contention must not bypass profile pin checks.
    profile = {"id": "4b", "revision": "fixture-revision", "engine": {"id": "llama.cpp"}, "files": []}
    ai.profile = lambda _: profile
    identity = loaded(profile, {"release": "unit-runtime", "sha256": "b" * 64}, backend="CPU", placement="host")
    config = {"context_tokens": 4096, "run_on": "cpu", "gpu_layers": 0}
    ai.loaded = {
        "state": "loaded",
        "profile_id": "4b",
        "process_identity": {},
        "threads": 4,
        "metal": False,
        "offloaded_layers": 0,
        "load_seconds": 0,
        "model_identity": identity,
        "context_tokens": 4096,
        "configuration": config,
        "memory_bytes": 64 << 20,
    }
    ai.slots = [{"busy": False, "namespace": None}]
    ai.cancels = {"g": Event()}
    ai.guards = {"g": None}
    record = {"state": "queued", "resolved_model_identity": resolved(profile), "submitted_monotonic": time.monotonic()}
    ai.generations = {"g": record}
    ai._generation = lambda _, **kw: record.update(kw)
    waiting = Event()
    release = Event()
    effects = []

    def admit():
        waiting.set()
        if not release.is_set():
            raise PythonFailure("resource_wait", 409, "Other model is using CPU")

    ai._admit_request = admit
    ai._chat = lambda *args: effects.append("dispatch")
    thread = Thread(target=ai._queued_chat, args=("g", {"profile_id": "4b", "session_id": "s"}))
    thread.start()
    try:
        assert waiting.wait(2)
        time.sleep(0.1)
        assert record["state"] == "queued", record
        assert not effects
        release.set()
        thread.join(2)
        assert not thread.is_alive() and effects == ["dispatch"]
        assert record["model_identity"] == identity and record["state"] == "generating"
    finally:
        release.set()
        thread.join(2)


def test_resident_models_reserve_memory_once_not_a_fraction_of_policy():
    ai = object.__new__(LocalAI)
    ai.lock = RLock()
    ai.loaded = {"state": "loaded", "memory_bytes": 22 << 30, "threads": 8}
    ai.slots = [{"busy": False}]
    embedding = object.__new__(LocalAI)
    embedding.lock = ai.lock
    embedding.loaded = {"state": "loaded", "memory_bytes": 3 << 30, "threads": 4}
    embedding.slots = [{"busy": False}]
    embedding.embedding = None
    ai.embedding = embedding
    reservation = ai.reservation()
    assert reservation["memory_bytes"] == 25 << 30
    assert reservation["memory_bytes"] < 65 << 30
    assert reservation["cpu_millicores"] == 0


def agent_tool(s, python_service):
    fn = python_service.save(source())
    fn = python_service.approve(fn["id"], {"operation_id": str(uuid4()), "source_digest": fn["source_digest"]})
    tool = {"name": fn["entrypoint"], "engine": "native", "function_ref": fn["function_ref"], "approval": "auto"}
    a = approve(s, publish(s, tools=[tool]))
    r = s.agents._new_run(s.agents._pin(a), "test", caller={"kind": "owner"})
    r.update(phase="tools", calls=[{"id": "call", "name": fn["entrypoint"], "arguments": {"n": 1}}])
    s.agents._save(r)
    return r


def test_admission_before_dispatch_is_queued_and_cancelled_with_end_proven(python_service, monkeypatch):
    s = python_service.service
    r = agent_tool(s, python_service)
    attempted = Event()

    def refuse(*args, **kwargs):
        attempted.set()
        raise PythonFailure("resource_wait", 409, "Not enough resources for a new task")

    monkeypatch.setattr(python_service, "run", refuse)
    thread = Thread(target=s.agents._loop, args=(r["id"],))
    thread.start()
    try:
        assert attempted.wait(2)
        time.sleep(0.1)
        current = s.agents.status(r["id"])
        assert current["state"] == "queued", current
        assert not current["active"]
        s.agents.cancel(r["id"])
        thread.join(3)
        final = s.agents.status(r["id"])
        assert final["state"] == "cancelled" and final["end_confirmed"], final
        assert final["usage"]["tool_calls"] == 1
    finally:
        s.agents.cancel(r["id"])
        thread.join(3)


def test_known_pre_dispatch_refusal_is_failed_never_unknown(python_service, monkeypatch):
    s = python_service.service
    r = agent_tool(s, python_service)

    def refuse(*args, **kwargs):
        raise PythonFailure("python_unavailable", 409, "Choose a stable Python interpreter")

    monkeypatch.setattr(python_service, "run", refuse)
    s.agents._loop(r["id"])
    final = s.agents.status(r["id"])
    assert final["state"] == "failed" and final["end_confirmed"], final
    assert "stable Python" in final["error"]


def test_cached_verification_reports_progress_and_observes_cancellation(tmp_path):
    import hashlib
    from spl.personal.native_artifacts import NativeArtifacts

    class Artifacts(NativeArtifacts):
        def _state(self, **kw):
            self.states.append(kw)
            if kw.get("verified_bytes", 0) > 0:
                self.cancel_download.set()

    a = Artifacts()
    a.cache = tmp_path
    a.cancel_download = Event()
    a.states = []
    data = b"local model bytes" * 1000000
    f = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "format": "gguf"}
    a._artifact(f).write_bytes(data)

    def network():
        raise AssertionError("A cached verification must not start network IO")

    a.artifact_transport_factory = network
    assert a._fetch(f, weights=True) is None
    assert any(0 < x["verified_bytes"] < len(data) for x in a.states if "verified_bytes" in x)


def test_side_effect_change_needs_approval_of_its_own_function_version(python_service):
    a = python_service.save(source())
    a = python_service.approve(a["id"], {"operation_id": str(uuid4()), "source_digest": a["source_digest"]})
    b = python_service.save(source(side_effects=False), function_id=a["function_id"])
    assert b["version"] == a["version"] + 1 and b["state"] != "approved"
    assert b["source_digest"] != a["source_digest"] and b["side_effects"] is False
    with pytest.raises(PythonFailure) as exc:
        python_service.approve(b["id"], {"operation_id": str(uuid4()), "source_digest": a["source_digest"]})
    assert exc.value.code == "source_changed"
    assert python_service.functions.get(a["id"])["state"] == "approved"
    b = python_service.approve(b["id"], {"operation_id": str(uuid4()), "source_digest": b["source_digest"]})
    assert b["state"] == "approved" and b["side_effects"] is False
