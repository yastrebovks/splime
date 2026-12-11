"""Embeddings Tasks must use the real generation owner's lifecycle contract."""

from threading import Event
import pytest
from .test_local_python import python_service as python_service
from .test_task_saved_results import saved


@pytest.mark.parametrize("placement", ["host", "docker"])
def test_embedding_task_dispatches_existing_owner_and_settles_exact_usage(python_service, monkeypatch, placement):
    from spl.personal import chat_settings

    service = python_service.service
    tasks = service.task_models
    owner = service.local_ai
    row = saved(
        service,
        task="text.embed",
        profile_id="qwen3-embedding-0.6b",
        engine="llama.cpp",
        placement=placement,
        state="queued",
        end_confirmed=False,
        result=None,
        input={"texts": ["first", "second"]},
        input_media=[],
        usage={},
    )
    tasks.cancels[row["id"]] = Event()
    monkeypatch.setattr(tasks, "_guard", lambda _: None)
    monkeypatch.setattr(owner, "model", lambda _: {})
    monkeypatch.setattr(service.placements, "docker", lambda: {"available": True})
    monkeypatch.setattr(chat_settings, "runtime_plan", lambda *a, **kw: {"memory_demand": {"memory_bytes": 1}})
    holds = []

    def admit(entity, demand):
        holds.append(demand)
        tasks.holds[entity] = demand

    monkeypatch.setattr(tasks, "_admit", admit)
    vectors = [[0.25] * 1024, [-0.5] * 1024]
    calls = []

    def embed(value, **kw):
        calls.append(value)
        assert value["texts"] == ["first", "second"]
        assert holds[-1]["cpu_millicores"] == holds[-1]["processes"] == 0
        assert "docker_memory_bytes" not in holds[-1]
        g = {
            "id": "embedding-generation",
            "request_end_confirmed": True,
            "state": "succeeded",
            "usage_confirmed": True,
            "input_tokens": 6,
            "output_tokens": 0,
            "vectors": vectors,
        }
        kw["on_accepted"](g)
        return g

    monkeypatch.setattr(owner, "embed_async", embed)
    tasks._run(row["id"], None)
    final = tasks.status(row["id"])
    assert final["state"] == "succeeded", final.get("error")
    assert final["result"] == {"vectors": vectors} and final["dispatched"] is True
    assert final["end_confirmed"] is True and final["generation_id"] == "embedding-generation"
    assert final["usage"]["tokens"] == final["usage"]["input_tokens"] == 6
    assert final["usage"]["output_tokens"] == 0 and final["usage"]["usage_confirmed"] is True
    assert len(calls) == 1 and row["id"] not in tasks.holds


def test_embedding_context_total_budget_and_cancel_before_inference():
    from spl.personal.task_embedding import token_budget, checked
    from spl.personal.local_python.service import PythonFailure
    from types import SimpleNamespace

    value = {"texts": ["one", "two"], "_max_total_tokens": 24}
    cancel = Event()
    runtime = SimpleNamespace(loaded={"context_tokens": 32}, _json=lambda *a: {"tokens": [1] * 5})
    with pytest.raises(PythonFailure) as error:
        token_budget(runtime, value, cancel, None)
    assert error.value.code == "task_limit_exceeded" and error.value.limit_reason["kind"] == "function_budget"
    value["_max_total_tokens"] = 100
    runtime.loaded["context_tokens"] = 12
    with pytest.raises(PythonFailure) as error:
        token_budget(runtime, value, cancel, None)
    assert error.value.code == "task_input_too_large"
    cancel.set()
    runtime._json = lambda *a: pytest.fail("Stopped embedding reached tokenizer")
    with pytest.raises(PythonFailure) as error:
        token_budget(runtime, value, cancel, None)
    assert error.value.code == "task_cancelled"
    assert checked(["é"]) == 10
    for invalid in ([], [""], ["\ud800"], [True]):
        with pytest.raises(PythonFailure):
            checked(invalid)


def test_embedding_unknown_end_retains_reservation_until_reconciled(python_service, monkeypatch):
    from types import SimpleNamespace
    from spl.personal import chat_settings

    service = python_service.service
    tasks = service.task_models
    owner = service.local_ai
    row = saved(
        service,
        task="text.embed",
        profile_id="qwen3-embedding-0.6b",
        engine="llama.cpp",
        state="queued",
        end_confirmed=False,
        result=None,
        input={"texts": ["first"]},
        input_media=[],
        usage={},
    )
    tasks.cancels[row["id"]] = Event()
    monkeypatch.setattr(tasks, "_guard", lambda _: None)
    monkeypatch.setattr(owner, "model", lambda _: {})
    monkeypatch.setattr(chat_settings, "runtime_plan", lambda *a, **kw: {"memory_demand": {"memory_bytes": 1}})
    monkeypatch.setattr(tasks.wakeup, "set", lambda: None)
    monkeypatch.setattr(tasks, "_admit", lambda entity, demand: tasks.holds.update({entity: demand}))
    generation = {"id": "uncertain-embedding", "state": "running", "request_end_confirmed": False}

    def embed(value, **kw):
        kw["on_accepted"](generation)
        return generation

    monkeypatch.setattr(owner, "embed_async", embed)
    monkeypatch.setattr(owner, "generation", lambda _: dict(generation))
    monkeypatch.setattr(
        owner,
        "runtime_for",
        lambda _: SimpleNamespace(
            loaded=None, threads={"uncertain-embedding": SimpleNamespace(is_alive=lambda: False)}
        ),
    )
    cancelled = []
    monkeypatch.setattr(owner, "cancel", lambda entity: cancelled.append(entity))
    tasks._run(row["id"], None)
    unknown = tasks.status(row["id"])
    assert unknown["state"] == "unknown" and unknown["end_confirmed"] is False
    assert unknown["generation_id"] == "uncertain-embedding" and row["id"] in tasks.holds
    reserved = unknown["usage"]["tokens"]
    assert reserved > 0
    assert tasks.cancel(row["id"])["end_confirmed"] is False and row["id"] in tasks.holds
    assert tasks.status(row["id"])["usage"]["tokens"] == reserved
    generation.update(state="cancelled", request_end_confirmed=True)
    assert tasks.cancel(row["id"])["end_confirmed"] is True
    assert row["id"] not in tasks.holds and cancelled == ["uncertain-embedding"] * 2
