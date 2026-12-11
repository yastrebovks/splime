"""Repair61 distinguishing software boundaries. Synthetic capacity, own SQLite/processes."""

import json
import time
import threading
from contextlib import nullcontext
import pytest
from spl.personal import new_id, PersonalError, ErrorCode
from spl.personal.model_catalog import ModelError
from spl.daemon import admission11
from .test_admission11 import capacity as capacity, quiet as quiet, initial, go, demand, service as service
from .test_inference07 import runtime as runtime, load, settled, SCHEMA


def turn(s, key, scope):
    method = getattr(admission11, "task_turn", None)
    return method(s.host, key, scope) if method else nullcontext()


@pytest.mark.parametrize("bypasses", [0, 1, 2])
def test_owner_dependency_chain_and_unrelated_fairness(quiet, bypasses):
    s = quiet
    go(s)
    tid = new_id()
    parent = s.host.request("task-home", "parent", demand(0), consumer=dict(kind="task11", task_id=tid))
    other = s.host.request("other-home", "head", demand(0), consumer=dict(kind="task11", task_id=new_id()))
    with s.host.transaction() as c:
        c.execute("UPDATE allocations SET bypasses=? WHERE key=?", (bypasses, "head"))
    with turn(s, "parent", "task-home"):
        for key, role in [("retrieval", "tool"), ("load", "residency"), ("request", "request")]:
            child = s.host.request(
                "dep-home",
                key,
                demand(1 << 20, role),
                consumer=dict(kind={"tool": "xerj_lexical09", "residency": "model07", "request": "inference07"}[role]),
            )
            assert child["state"] == "reserved", child
            assert json.loads(child["admission11"]).get("dependency11", {}).get("key") == "parent"
            s.host.cancel_wait(key)
    # Unrelated consumers cannot borrow a Task ID to get the dependency exemption.
    with s.host.transaction() as c:
        c.execute("UPDATE allocations SET bypasses=2 WHERE key='head'")
    outsider = s.host.request(
        "task-home", "outsider", demand(1 << 20, "request"), consumer=dict(kind="inference07", task_id=tid)
    )
    assert outsider["state"] == "queued" and outsider["reason"] == "fairness_head_wait"
    assert s.host.lookup("head")["wait_deadline"] == other["wait_deadline"]
    s.host.cancel_wait("parent")
    s.host.cancel_wait("outsider")
    assert (
        s.host.request("other-home", "head", demand(0), consumer=json.loads(other["consumer"]))["state"] == "reserved"
    )


def test_dependency_current_caps_cancel_expiry_and_foreign_turn(quiet, monkeypatch):
    s = quiet
    go(s)
    tid = new_id()
    parent = s.host.request("A", "parent", demand(0), consumer=dict(kind="task11", task_id=tid))
    with pytest.raises(PersonalError):
        with turn(s, "parent", "foreign-home"):
            pass
    with turn(s, "parent", "A"):
        too_large = s.host.request(
            "models", "impossible", demand(2 << 30, "request"), consumer=dict(kind="inference07")
        )
        assert too_large["state"] == "expired" and too_large["reason"].startswith("configuration_required:")
        s.host.cancel_wait("parent")
        with pytest.raises(PersonalError):
            s.host.request("models", "after-cancel", demand(0, "request"))
    assert s.host.lookup("after-cancel") is None


def test_task_reason_change_expiry_once_resume_reopen(quiet, monkeypatch):
    s = quiet
    go(s)
    b, _ = initial(s)
    tid = s.scheduler.inbox(b)["task_id"]
    original = s.store.task(tid)
    s.host.request("other", "owner", demand(0), consumer=dict(kind="task11", task_id=new_id()))
    s.engine._step(tid)
    with s.host.transaction() as c:
        r = dict(
            c.execute(
                "SELECT * FROM allocations WHERE scope=? AND json_extract(consumer,'$.task_id')=? ORDER BY seq DESC LIMIT 1",
                (s.engine.bridge.resource_scope, tid),
            ).fetchone()
        )
    s.host.cancel_wait("owner")
    # New refusal of SAME immutable intent, no host-wide/system policy changes.
    with monkeypatch.context() as m:
        m.setattr(s.host, "_availability", lambda *a, **k: "telemetry_unknown")
        s.engine._step(tid)
    assert s.store.task(tid)["reason"] == "telemetry_unknown"
    with monkeypatch.context() as m:
        m.setattr(time, "time", lambda: r["wait_deadline"] + 1)
        s.host.pending(s.engine.bridge.resource_scope)
        s.engine._step(tid)
        task = s.store.task(tid)
        rev = task["revision"]
        assert task["reason"] == "resource_wait_expired"
        for _ in range(3):
            s.engine._step(tid)
        assert s.store.task(tid)["revision"] == rev
        s.engine._recover()
        assert s.store.task(tid)["revision"] == rev
        hit = []
        m.setattr(s.engine, "_step11", lambda task: hit.append(task))
        s.engine.resume(tid, rev)
        s.engine._step(tid)
        assert hit == [tid]
    final = s.store.task(tid)
    assert final["context"] == original["context"] and final["budget"] == original["budget"]
    assert not s.inference.operations() and not s.registry.store.list_runs()
    # Successful turn's service cancel must not be projected to Task cancellation.
    assert final["state"] == "queued" and final["reason"] == "explicit_resource_resume"


@pytest.mark.parametrize("mode", ["cancel", "admitted", "expire", "reject", "legacy"])
def test_terminal_queue_interval_is_durable(quiet, monkeypatch, mode):
    s = quiet
    go(s)
    start = time.time()
    with monkeypatch.context() as m:
        m.setattr(time, "time", lambda: start)
        if mode in ("cancel", "expire", "legacy"):
            s.host.request("busy", "busy", demand(0, "request"), consumer=dict(kind="inference07"))
        row = s.host.request(
            "wait", "wait", demand(2 << 30 if mode == "reject" else 0, "request"), consumer=dict(kind="inference07")
        )
        m.setattr(time, "time", lambda: start + 2)
        if mode in ("cancel", "admitted"):
            s.host.cancel_wait("wait")
        elif mode == "legacy":
            s.host.cancel_wait("wait")
            with s.host.transaction() as c:
                meta = json.loads(c.execute("SELECT admission11 FROM allocations WHERE key='wait'").fetchone()[0])
                meta["ended_at"] = None
                c.execute("UPDATE allocations SET admission11=? WHERE key='wait'", (json.dumps(meta),))
        elif mode == "expire":
            m.setattr(time, "time", lambda: row["wait_deadline"] + 1)
            s.host.pending("wait")

        def projection():
            return next(x for x in s.host.resources()["admission11"]["allocations"] if x["allocation_id"] == "wait")

        before = projection()
        m.setattr(time, "time", lambda: start + 100)
        after = projection()
    assert before["queue_ms"] == after["queue_ms"]
    if mode == "cancel":
        assert before["queue_ms"] == 2000
    if mode == "legacy":
        assert before["queue_ms"] is None and before["queue_ms_state"] == "unknown"
    if mode == "expire":
        assert before["queue_ms"] == 30000
    if mode in ("admitted", "reject"):
        assert before["queue_ms"] == 0
    # A fresh read-only HostAccess sees the same stored endpoint.
    from spl.daemon.host_resources import HostAccess

    access = HostAccess(s.host.root, s.host.authority_id, s.host.epoch, sample=s.host.sample)
    again = next(x for x in access.resources()["admission11"]["allocations"] if x["allocation_id"] == "wait")
    assert again["queue_ms"] == before["queue_ms"]


def test_reserved_before_start_cancel_preserves_resident(runtime, monkeypatch):
    s, e, d = runtime
    _, loaded = load(runtime)
    entered = threading.Event()
    release = threading.Event()
    original = s._await_lease11

    def pause(*a, **k):
        result = original(*a, **k)
        entered.set()
        assert release.wait(4)
        return result

    with monkeypatch.context() as m:
        m.setattr(s, "_await_lease11", pause)
        op = new_id()
        s.infer(op, loaded["generation"], "SYNTHETIC reserved", SCHEMA, 64)
        try:
            assert entered.wait(3)
            before = s.resident
            assert s.cancel(op)["state"] == "cancelling"
            assert s.cancel(op)["state"] == "cancelling"
            assert s.resident == before and s.host.lookup(s._get(op)["lease"])["state"] == "cancelled"
        finally:
            release.set()
            s.workers[op].join(4)
    assert s.operation(op)["state"] == "cancelled" and s.resident == before
    assert s.unload(new_id(), loaded["generation"])["state"] == "completed"


@pytest.mark.parametrize("kind", ["load", "preparation", "inference"])
def test_authority_failure_durable_unknown_and_supported_reconcile(runtime, monkeypatch, kind):
    s, e, d = runtime
    op = new_id()
    assert s._accept(op, dict(kind=kind))
    key = s.scope + ":probe:" + op
    s.host.request(s.scope, key, demand(0), consumer=dict(kind="inference07"))
    with s.store.transaction() as c:
        c.execute("UPDATE runtime07_operations SET lease=? WHERE id=?", (key, op))
    s._state(op, "waiting_resources", "synthetic")

    def deny(*a, **k):
        raise PersonalError(ErrorCode.HOST_AUTHORITY_CONFLICT)

    with monkeypatch.context() as m:
        m.setattr(s.host, "lookup", deny)
        s._fail(op, ModelError("runtime_protocol_error"))
    result = s.operation(op)
    assert result["state"] == "unknown"
    assert result["result"]["primary_failure"]["code"] == "runtime_protocol_error"
    assert result["result"]["secondary_failures"][0]["phase"] == "failure_host_lookup"
    assert result["result"]["host_end"]["state"] == "unknown"
    with pytest.raises(ModelError, match="runtime_resource_end_unknown"):
        s._accept(new_id(), dict(kind="load"))
    assert s.operation(op) == result
    assert s.cancel(op) == result  # User cancel is not an authority/end witness.
    # Missing row does not clear this fact (simulate a partial read response,
    # do not edit or delete old SQL receipts).
    with monkeypatch.context() as m:
        m.setattr(s.host, "reconcile", lambda: [])
        s._recover()
    assert s.operation(op) == result
    s.host.cancel_wait(key)
    s._recover()
    recovered = s.operation(op)
    assert (
        recovered["state"] == "paused" and recovered["result"]["primary_failure"] == result["result"]["primary_failure"]
    )
    assert recovered["result"]["host_end"]["state"] == "ended"


def test_observer_host_failure_is_durable(runtime, monkeypatch):
    s, e, d = runtime
    _, loaded = load(runtime)
    op = loaded["operation_id"]
    original = s.host.lifecycle

    def deny():
        raise PersonalError(ErrorCode.HOST_AUTHORITY_CONFLICT)

    with monkeypatch.context() as m:
        m.setattr(s.host, "lifecycle", deny)
        m.setattr(s.host, "lookup", lambda *a: (_ for _ in ()).throw(PersonalError(ErrorCode.HOST_AUTHORITY_CONFLICT)))
        s._watch(op)
    result = s.operation(op)
    assert result["state"] == "unknown" and result["result"]["primary_failure"]["code"] == "host_authority_conflict"
    assert result["result"]["secondary_failures"]
    s.reconcile()


def test_final_protocol_admitted_exact_failure_and_positive_end(runtime, tmp_path):
    s, e, d = runtime
    _, loaded = load(runtime)
    owned_thread = s.server_thread
    d.mode.write_text("protocol")
    op = new_id()
    s.infer(op, loaded["generation"], "SYNTHETIC malformed protocol", SCHEMA, 64)
    result = settled(s, op)
    assert result["state"] == "failed" and result["reason"] == "runtime_protocol_error", result
    events = s.events(op)
    assert any(e.get("state") == "generating" and e.get("reason") == "request_lease_active" for e in events)
    request = s.host.lookup(s._get(op)["lease"])
    owner = s.host.lookup(s._get(loaded["operation_id"])["lease"])
    assert request["state"] == owner["state"] == "released"
    assert request["process"] and owner["process"] and not request["uncertainty"] and not owner["uncertainty"]
    s.workers[op].join(3)
    assert s.resident is None and not owned_thread.is_alive() and not s.workers[op].is_alive()
    assert result["result"]["primary_failure"]["code"] == "runtime_protocol_error"
    assert result["result"].get("protocol_stop") is None or result["result"].get("protocol_stop") != "complete"
    import os
    from pathlib import Path

    path = tmp_path
    (path / "protocol-end.json").write_text(
        json.dumps(
            dict(
                evidence_kind="CONTROLLED_PROCESS_SYNTHETIC_PROTOCOL",
                operation=result,
                events=events,
                request=request,
                owner=owner,
                transport_worker_ended=True,
                server_thread_ended=True,
            ),
            indent=2,
        )
    )
