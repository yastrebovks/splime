from uuid import uuid4
import pytest
from .test_local_python import python_service as python_service, source
from .test_stage2_b8_agents import seed
from .test_agents import publish, approve
from spl.personal.local_python.service import PythonFailure
from spl.personal.registry_mcp_service import export_tools


def test_mcp_agent_alias_is_readable_persistent_and_maps_exact_version(python_service):
    s = python_service.service
    a = approve(s, publish(s, name="Coordinator"))
    items = export_tools(s)
    t = next(t for t in items if t.get("agent_id") == a["id"])
    assert (
        t["name"] == "agent_coordinator"
        and "Version 1" in t["description"]
        and a["agent_ref"]["version_id"] in t["description"]
    )
    b = approve(s, publish(s, name="Coordinator"))
    other = next(t for t in export_tools(s) if t.get("agent_id") == b["id"])
    assert other["name"].startswith("agent_coordinator_") and len(other["name"]) <= 64
    assert next(t["name"] for t in export_tools(s) if t.get("agent_id") == a["id"]) == t["name"]


def test_generated_draft_group_and_confirmation_bound_bulk_delete(python_service, monkeypatch):
    p = python_service
    s = p.service
    _, r, _ = seed(p, monkeypatch)
    s.agents._tools(r["id"])
    pending = s.agents.status(r["id"])["pending"]
    f = p.functions.get(pending["solution_id"])
    assert f["generated_by"]["run_id"] == r["id"] and f["generated_by"]["agent_name"] == r["name"]
    assert not p.functions.draft_cleanup_preview()["candidates"], "A pending proposal is still in use"
    s.agents.cancel(r["id"])
    review = p.functions.draft_cleanup_preview()
    assert [x["id"] for x in review["candidates"]] == [f["id"]]
    with pytest.raises(PythonFailure):
        p.functions.delete_drafts(
            {"operation_id": str(uuid4()), "preview_digest": review["digest"], "ids": [f["id"]], "consent": False}
        )
    command = {"operation_id": str(uuid4()), "preview_digest": review["digest"], "ids": [f["id"]], "consent": True}
    p.functions.delete_drafts(command)
    assert p.functions.delete_drafts(command)["deleted"] == [f["id"]]
    with pytest.raises(PythonFailure):
        p.approve_sandbox(
            f["id"],
            {
                "operation_id": str(uuid4()),
                "source_digest": f["source_digest"],
                "sandbox_digest": f["sandbox_digest"],
                "confirmations": [],
            },
        )
    assert not p.functions.list() and p.functions.get(f["id"])["state"] == "deleted"
    assert p.functions.get(f["id"])["source"] == f["source"], "Historical immutable source remains inspectable"
    owner = p.save(source())
    assert p.functions.get(owner["id"])["state"] == "draft"
    assert p.functions.draft_cleanup_preview()["candidates"] == [], "Owner drafts are never bulk-deleted"
