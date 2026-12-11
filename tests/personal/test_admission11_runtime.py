"""Owned loopback runtime processes, SYNTHETIC protocol, not actual inference."""

import time
import threading
import pytest
from spl.personal import new_id
from spl.personal.model_catalog import ModelError
from .test_admission11 import capacity as capacity
from .test_inference07 import runtime as runtime, load, settled, SCHEMA


def test_queue_cancel_preserves_active_owner_and_distinct_intervals(runtime):
    s, e, d = runtime
    _, loaded = load(runtime)
    d.mode.write_text("slow")
    first = new_id()
    s.infer(first, loaded["generation"], "SYNTHETIC", SCHEMA, 64)
    end = time.monotonic() + 4
    while s.operation(first)["state"] != "generating" and time.monotonic() < end:
        time.sleep(0.02)
    assert s.operation(first)["state"] == "generating"
    second = new_id()
    s.infer(second, loaded["generation"], "SYNTHETIC queued", SCHEMA, 64)
    end = time.monotonic() + 4
    while s.operation(second)["state"] != "waiting_resources" and time.monotonic() < end:
        time.sleep(0.02)
    assert s.operation(second)["state"] == "waiting_resources"
    with pytest.raises(ModelError):
        s.unload(new_id(), loaded["generation"])
    s.cancel(second)
    r = settled(s, second, {"cancelled", "unknown", "failed"})
    assert r["state"] == "cancelled", r
    assert s.operation(first)["state"] == "generating" and s.resident == loaded["operation_id"]
    s.cancel(first)
    assert settled(s, first)["state"] == "cancelled"
    assert r["result"]["timing11"]["queue_ended_at"] >= r["result"]["timing11"]["queue_started_at"]
    assert all(
        a["state"] in {"released", "cancelled", "expired"}
        for a in [s.host.lookup(s._get(second)["lease"]), s.host.lookup(s._get(first)["lease"])]
    )


def test_wait_is_not_protocol_failure_and_generation_is_not_reloaded(runtime):
    s, e, d = runtime
    _, loaded = load(runtime)
    # Hold the one global request slot in an independent owned producer.
    from .test_admission11 import demand

    owner = s.host.request("independent", "owner", demand(1 << 20, "request"), consumer=dict(kind="inference07"))
    op = new_id()
    s.infer(op, loaded["generation"], "SYNTHETIC queued", SCHEMA, 64)
    end = time.monotonic() + 4
    while s.operation(op)["state"] != "waiting_resources" and time.monotonic() < end:
        time.sleep(0.02)
    assert s.operation(op)["reason"] == "serial_request_busy"
    assert s.infer(op, loaded["generation"], "SYNTHETIC queued", SCHEMA, 64)["operation_id"] == op
    s.host.cancel_wait("owner")
    r = settled(s, op)
    assert r["state"] == "completed", r
    assert r["result"]["value"] == {"answer": 17}
    t = r["result"]["timing11"]
    assert all(k in t for k in ("queue_started_at", "queue_ended_at", "inference_started_at", "inference_ended_at"))
    assert s.resident is None
    assert sum(x["kind"] == "load" for x in s.operations()) == 1


def test_transport_cancel_fences_reload_until_worker_end_and_late_failure_is_fenced(runtime, monkeypatch):
    s, e, d = runtime
    _, loaded = load(runtime)
    entered = threading.Event()
    release = threading.Event()

    def late(*a, **kw):
        entered.set()
        assert release.wait(5)
        raise ModelError("runtime_connection_lost")

    monkeypatch.setattr(s.adapter, "generate", late)
    op = new_id()
    s.infer(op, loaded["generation"], "SYNTHETIC delayed completion", SCHEMA, 64)
    try:
        assert entered.wait(3)
        assert s.cancel(op)["state"] == "cancelling"
        with pytest.raises(ModelError):
            s.load(new_id(), e["id"], e["revision"], e["technical"]["settings"])
    finally:
        release.set()
        s.workers[op].join(4)
    assert not s.workers[op].is_alive() and s.operation(op)["state"] == "cancelled"
    _, current = load(runtime)
    before = s.operation(current["operation_id"])
    s._fail(op, ModelError("runtime_connection_lost"))
    assert s.operation(current["operation_id"]) == before
    assert s.unload(new_id(), current["generation"])["state"] == "completed"
