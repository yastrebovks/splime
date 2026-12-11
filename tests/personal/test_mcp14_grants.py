"""Finite grant fixture on own SQLite only: no actual permission or payload."""

import copy
import json
import time
import pytest
from .test_mcp14 import mcp as mcp, setup as setup, connect, call
from spl.personal import new_id, digest, PersonalError
from spl.personal.mcp_grants14 import checked, KIND
from spl.personal.model_catalog import ModelError
from spl.daemon import solution_scope85 as scope


def grant(s, b, request):
    source = dict(
        kind=KIND,
        pre_actual_sha256="a" * 64,
        component_digest="b" * 64,
        candidate_wheel_sha256="c" * 64,
        calls=[
            dict(
                operation_key=request["operation_key"],
                kind="ordinary",
                caller_id=b["id"],
                owner_id=s.store.owner_id,
                installation_id=s.store.installation_id,
                solution_ref=request["solution_ref"],
                arguments_digest=digest(request["arguments"]),
                preparation_plan_digest=None,
            )
        ],
    )
    return dict(
        id=new_id(),
        authority_id=s.host.authority_id,
        grant_digest="d" * 64,
        implementation_digest="e" * 64,
        source=source,
        homes={
            str(s.store.home): dict(
                installation_id=s.store.installation_id,
                owner_id=s.store.owner_id,
                project_id=s.store.project_id,
                baseline_tasks=[],
            )
        },
        preparation_plans=["f" * 64],
        limits=copy.deepcopy(scope.LIMITS),
        expires_at=time.time() + 600,
    )


def test_new_exact_finite_source_preserves_caller_one_slot_and_no_old_scope_widening(mcp, monkeypatch):
    s, w, b = mcp
    _, token = connect(s, b)
    request = call(b)
    g = grant(s, b, request)
    monkeypatch.setattr("spl.personal.mcp_wrapper14.verify_component", lambda: dict(digest="b" * 64))
    scope.enrol(s.host, g)
    out = s.mcp.invoke(token, request)
    assert out["status"] == "accepted" and s.mcp.invoke(token, request) == out
    with s.host.transaction() as c:
        rows = c.execute(
            "SELECT body FROM completion_intents11 WHERE trial_id=? AND kind='solution85_candidate'", (g["id"],)
        ).fetchall()
    assert len(rows) == 1 and json.loads(rows[0][0])["caller_id"] == b["id"]
    task = s.store.task(out["task_id"])
    snap = task["accepted_snapshot"]
    with s.store.transaction() as c:
        with pytest.raises(ModelError):
            s.store.solution85_guard(c, s.store.owner_id, "admit", request["operation_key"], snap)
    with pytest.raises(ModelError):
        s.mcp.invoke(token, call(b))
    assert len(s.tasks()) == 1 and not w.calls
    s.mcp.cancel(token, out["handle"], task["revision"])
    scope.close(s.host, g["id"])
    with pytest.raises(ModelError):
        scope.enrol(s.host, g)


def test_new_finite_component_pin_refuses_before_reservation(mcp, monkeypatch):
    s, w, b = mcp
    _, token = connect(s, b)
    request = call(b)
    g = grant(s, b, request)
    monkeypatch.setattr("spl.personal.mcp_wrapper14.verify_component", lambda: dict(digest="0" * 64))
    scope.enrol(s.host, g)
    with pytest.raises(ModelError):
        s.mcp.invoke(token, request)
    with s.host.transaction() as c:
        assert not c.execute("SELECT 1 FROM completion_intents11 WHERE trial_id=?", (g["id"],)).fetchone()
    assert not s.tasks() and not w.calls


def test_counted_connection_caller_funds_same_canonical_container_intent(mcp, monkeypatch):
    s, w, b = mcp
    _, token = connect(s, b)
    request = call(b)
    g = grant(s, b, request)
    monkeypatch.setattr("spl.personal.mcp_wrapper14.verify_component", lambda: dict(digest="b" * 64))
    scope.enrol(s.host, g)
    out = s.mcp.invoke(token, request)
    task = s.store.task(out["task_id"])
    with s.store.transaction() as c:
        row = s.store._task_row(c, task["id"])
        s.store._change(
            c,
            row,
            "explicit_software_state_fixture",
            dict(payload_executed=False),
            state="running",
            reason="SOFTWARE metadata state only",
        )
    doc = dict(
        id=new_id(),
        digest="a" * 64,
        request_digest="b" * 64,
        installation_id=s.store.installation_id,
        owner_id=s.store.owner_id,
        task_key=request["operation_key"],
        runtime={"fixture": "NO CONTAINER"},
    )
    first = scope.reserve_container(s.host, doc)
    assert scope.reserve_container(s.host, doc) == first
    with pytest.raises(ModelError):
        scope.reserve_container(s.host, dict(doc, id=new_id(), task_key=new_id()))
    with s.host.transaction() as c:
        assert (
            c.execute(
                "SELECT count(*) FROM completion_intents11 WHERE trial_id=? AND kind='solution85_container'", (g["id"],)
            ).fetchone()[0]
            == 1
        )
    assert not w.calls  # Intent only; never a physical CREATE.


@pytest.mark.parametrize("field", ["caller_id", "operation_key", "arguments_digest", "component_digest", "extra"])
def test_closed_physical_source_schema(mcp, field):
    s, w, b = mcp
    request = call(b)
    g = grant(s, b, request)
    source = g["source"]
    if field == "component_digest":
        source[field] = "not-a-hash"
    elif field == "extra":
        source[field] = True
    else:
        source["calls"][0][field] = True
    with pytest.raises((PersonalError, ModelError)):
        checked(source)
    assert not s.tasks() and not w.calls
