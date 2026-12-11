"""Cross-model delegation retains one lineage, one budget and fresh rights."""

from uuid import uuid4
import pytest
from .test_local_python import python_service as python_service
from .test_agents import publish, approve
from spl.personal.agents import StopAgent, COUNTERS


def pair(s):
    child = approve(s, publish(s, name="large worker", model_profile="qwen3.6-35b-a3b"))
    parent = approve(
        s, publish(s, name="small coordinator", delegates=[{"name": "helper", "agent_ref": child["agent_ref"]}])
    )
    pinned = s.agents._pin(parent)
    p = s.agents._new_run(pinned, "delegate", caller={"kind": "owner", "owner_id": s.store.owner_id})
    c = s.agents._new_run(pinned["definition"]["delegates"][0]["pinned"], "work", caller=p["caller"], parent=p)
    return parent, child, p, c


def test_cross_model_child_keeps_root_caller_and_pinned_models(python_service):
    s = python_service.service
    _, _, p, c = pair(s)
    assert p["model_profile"] == "qwen3.5-4b" and c["model_profile"] == "qwen3.6-35b-a3b"
    assert c["root_run_id"] == p["id"] and c["parent_run_id"] == p["id"] and c["caller"] == p["caller"]
    s.agents._save(p)
    s.agents._save(c)
    assert {v["profile_id"] for v in s.local_ai.pins.values()} == {p["model_profile"], c["model_profile"]}


def test_cross_model_cancel_accounts_child_once_and_releases_carve(python_service):
    s = python_service.service
    _, _, p, c = pair(s)
    own = {"steps": 1, "tokens": 150, "tool_calls": 1}
    spent = {"steps": 2, "tokens": 700, "tool_calls": 1}
    carved = {"steps": 4, "tokens": 2000, "tool_calls": 2}
    c.update(state="cancelled", end_confirmed=True, usage=spent)
    p.update(
        state="cancelling",
        stop_reason="cancelled",
        children=[c["id"]],
        active={"kind": "agent", "id": c["id"], "carved": carved},
        allocation=carved.copy(),
        usage=own.copy(),
    )
    s.agents._save(c)
    s.agents._save(p)
    s.agents._loop(p["id"])
    final = s.agents.status(p["id"])
    assert final["state"] == "cancelled" and final["end_confirmed"]
    assert final["usage"] == {k: own[k] + spent[k] for k in COUNTERS}
    assert all(v == 0 for v in final["reserved_for_children"].values())
    s.agents._loop(p["id"])
    assert s.agents.status(p["id"])["usage"] == final["usage"]


def test_cross_model_child_rechecks_revoked_ancestor_and_self(python_service):
    s = python_service.service
    parent, child, p, c = pair(s)
    s.agents._save(p)
    s.agents._save(c)
    s.agents.approval(
        child["id"], {"operation_id": str(uuid4()), "definition_digest": child["definition_digest"]}, approve=False
    )
    with pytest.raises(StopAgent) as err:
        s.agents._check(c["id"])
    assert err.value.state == "revoked"
    approve(s, child)
    s.agents.approval(
        parent["id"], {"operation_id": str(uuid4()), "definition_digest": parent["definition_digest"]}, approve=False
    )
    with pytest.raises(StopAgent) as err:
        s.agents._check(c["id"])
    assert err.value.state == "revoked"


def test_cross_model_delegate_trace_retains_the_exact_request(python_service, monkeypatch):
    s = python_service.service
    _, _, p, _ = pair(s)
    p["state"] = "running"
    s.agents._save(p)

    def complete(entity):
        s.agents._update(entity, state="succeeded", answer="done", end_confirmed=True)

    monkeypatch.setattr(s.agents, "_loop", complete)
    call = {"name": "helper", "arguments": {"prompt": "Read the current marker from its approved Function."}}
    s.agents._delegate(p["id"], p["pinned"]["definition"]["delegates"][0], call)
    event = next(e for e in s.agents.status(p["id"])["trace"] if e["type"] == "delegate_start")
    assert event["arguments"] == call["arguments"]
    assert event["model_profile"] == "qwen3.6-35b-a3b"


def test_parent_explains_a_delegates_queue_and_clears_it_when_running(python_service):
    s = python_service.service
    _, _, p, c = pair(s)
    p.update(state="running", queue_reason=None, active={"kind": "agent", "id": c["id"]})
    s.agents._save(p)
    s.agents._save(c)
    s.agents._update(c["id"], state="running", queue_reason=None)
    first = "Waiting for memory held by another model. Starts automatically."
    s.agents._update(c["id"], state="queued", queue_reason=first)
    parent = s.agents.status(p["id"])
    assert parent["state"] == "queued" and first in (parent["queue_reason"] or "")
    assert c["name"] in parent["queue_reason"]
    second = "Waiting for CPU threads held by another Agent. Starts automatically."
    s.agents._update(c["id"], state="queued", queue_reason=second)
    assert second in s.agents.status(p["id"])["queue_reason"]
    s.agents._update(c["id"], state="running", queue_reason=None)
    parent = s.agents.status(p["id"])
    assert parent["state"] == "running" and parent["queue_reason"] is None
    s.agents._update(c["id"], state="queued", queue_reason=second)
    s.agents._update(p["id"], state="cancelling")
    assert s.agents.status(p["id"])["queue_reason"] is None
    s.agents._update(p["id"], state="cancelled", end_confirmed=True)
    assert s.agents.status(p["id"])["queue_reason"] is None
