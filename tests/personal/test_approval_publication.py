"""The first committed owner prompt must already carry its final revision."""
import pytest

from spl.personal.local_python.service import PythonFailure
from spl.personal.validation import new_id
from .test_local_python import python_service
from .test_stage2_b8_agents import seed
from .test_agent_process import manager_run, grant, call
from .test_process_graph import function, graph, saved, step


@pytest.mark.parametrize("kind", ["sandbox_code", "process_change"])
def test_first_published_approval_is_decidable(python_service, monkeypatch, kind):
    service = python_service.service
    agents = service.agents
    if kind == "sandbox_code":
        _, run, _ = seed(python_service, monkeypatch)
    else:
        func = function(python_service)
        process = saved(service, graph([step("square", func, 3)]))
        config = grant(functions=[func["id"]], processes=[{"id": process["id"], "version": 1}])
        manager, run = manager_run(service, config, monkeypatch)
        change = call(service, run, {
            "action": "change", "process_id": process["id"], "expected_revision": 1,
            "changes": [{"op": "rename", "name": "Do not apply"}],
        })

    # Observe the real status at the commit boundary. No timing assumptions.
    visible = []
    set_pin = service.local_ai.set_pin

    def observe(record):
        set_pin(record)
        if record["id"] == run["id"] and record["state"] == "waiting_for_answer":
            visible.append(agents.status(record["id"]))

    monkeypatch.setattr(service.local_ai, "set_pin", observe)
    if kind == "sandbox_code":
        agents._tools(run["id"])
    else:
        assert manager.execute(run["id"], change) is None

    first = visible[0]
    pending = first["pending"]
    assert pending["kind"] == kind
    assert first["revision"] == agents.status(run["id"])["revision"]
    events = [event for event in first["trace"] if event["type"] == "approval_requested"]
    assert [event["proposal"]["id"] for event in events] == [pending["id"]]
    denial = dict(operation_id=new_id(), expected_revision=first["revision"],
                  pending_id=pending["id"], pending_digest=pending["digest"], decision="deny")
    with pytest.raises(PythonFailure) as error:
        agents.decision(run["id"], dict(denial, operation_id=new_id(),
                                         expected_revision=first["revision"] - 1))
    assert error.value.code == "proposal_changed"
    agents.decision(run["id"], denial)
    agents.decision(run["id"], denial)
    end = agents.status(run["id"])
    assert end["pending"] is None
    assert [t["decision"] for t in end["trace"] if t["type"] == "approval_decision"] == ["deny"]
    assert not python_service.list("tasks")
    if kind == "process_change":
        assert service.processes.get(process["id"])["draft_revision"] == 1
