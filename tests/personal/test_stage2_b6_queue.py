"""Draft native queue bounds across profiles, using only the loopback fake wire."""

import pytest
from .test_local_python import python_service as python_service
from .test_stage2_b3_wire import native_wire as native_wire
from spl.personal.local_python.service import PythonFailure


def test_native_owner_bounds_pending_requests_across_all_profiles(native_wire):
    ai, wire = native_wire
    root = ai.owner
    other = root.runtime_for("qwen3.6-35b-a3b")
    for runtime in [ai, other]:
        for i in range(64):
            entity = "filled-" + str(i)
            runtime.generations[entity] = {
                "id": entity,
                "state": "queued",
                "profile_id": runtime.bound_profile,
                "created_at": i,
                "request_end_confirmed": False,
            }
    with pytest.raises(PythonFailure) as error:
        ai.chat(
            {
                "profile_id": "qwen3.5-4b",
                "session_id": "overflow",
                "messages": [{"role": "user", "content": "Return a note."}],
                "tools": [],
                "max_tokens": 64,
                "cache": False,
            }
        )
    assert error.value.status == 429 and error.value.code == "queue_full"
    assert len(ai.generations) == 64 and len(other.generations) == 64 and not wire["requests"]


def test_task_transport_refuses_a_65th_operation_without_creating_an_unpolled_folder(tmp_path):
    from spl.model_client import TaskTransport, ModelGenerationError

    root = tmp_path / "control"
    root.mkdir()
    client = TaskTransport({"directory": str(root), "capability": "synthetic-test-scope"})
    for _ in range(64):
        client.call("/local-ai/generate", {"prompt": "A note."})
    with pytest.raises(ModelGenerationError, match="limit"):
        client.call("/local-ai/generate", {"prompt": "A note."})
    assert len(list(root.iterdir())) == 64 and len(client.operations) == 64


def test_embedding_queue_cancellation_never_dispatches_and_retires_its_guard(python_service, monkeypatch):
    import time

    ai = python_service.service.local_ai.runtime_for("qwen3-embedding-0.6b")

    def no_load(*args, **kwargs):
        pytest.fail("A cancelled queued embedding must never load a model")

    monkeypatch.setattr(ai, "load", no_load)
    with ai.request_lock:
        g = ai.embed_async({"profile_id": "qwen3-embedding-0.6b", "texts": ["A private note"]}, guard=lambda: None)
        assert g["state"] == "queued" and not g["native_dispatch_started"]
        assert ai.cancel(g["id"])["state"] == "cancelling"
    deadline = time.monotonic() + 3
    while g["state"] != "cancelled":
        assert time.monotonic() < deadline, g
        time.sleep(0.01)
        g = ai.generation(g["id"])
    assert g["request_end_confirmed"] and not g["native_dispatch_started"]
    assert g["id"] not in ai.guards
