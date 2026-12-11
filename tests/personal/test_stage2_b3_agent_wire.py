"""Draft Agent history/phase budgets; fake native data is not model qualification."""

from copy import deepcopy
from threading import RLock
from types import SimpleNamespace
from uuid import uuid4
import json
import pytest
from .test_local_python import python_service as python_service, source
from .test_agents import publish, approve
from spl.personal.agents import DEFAULTS, StopAgent
from spl.personal.validation import new_id

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["color"],
    "properties": {"color": {"type": "string", "enum": ["violet-739"]}},
}


def prepared(p, **changes):
    s = p.service
    f = p.save(source(source="def get_note() -> int:\n    return 7\n"))
    f = p.approve(f["id"], {"operation_id": str(uuid4()), "source_digest": f["source_digest"]})
    a = approve(
        s,
        publish(
            s,
            tools=[{"name": "get_note", "engine": "native", "function_ref": f["function_ref"], "approval": "ask"}],
            **changes,
        ),
    )
    r = s.agents._new_run(s.agents._pin(a), "Read the note.", caller={"kind": "owner"})
    r["state"] = "running"
    s.agents._save(r)
    return s, r


def native(monkeypatch, s, answers):
    requests = []
    generations = {}

    def chat(value, **kwargs):
        answer = deepcopy(answers[len(requests)])
        requests.append(deepcopy(value))
        g = {
            "id": new_id(),
            "state": "succeeded",
            "request_end_confirmed": True,
            "text": "",
            "reasoning": "",
            "tool_calls": [],
            "error": None,
            "input_tokens": 3,
            "output_tokens": 7,
            "usage_confirmed": True,
            **answer,
        }
        generations[g["id"]] = g
        return deepcopy(g)

    ai = SimpleNamespace(
        request_lock=RLock(),
        loaded={"context_tokens": 4096},
        load=lambda *a, **k: None,
        _queue_reason=s.local_ai._queue_reason,
        _json=lambda method, path, value: {"prompt": "bounded"} if path == "/apply-template" else {"tokens": [1, 2, 3]},
        count_prompt=lambda _: 7,
        chat=chat,
        generation=lambda entity: deepcopy(generations[entity]),
    )
    monkeypatch.setattr(s.local_ai, "runtime_for", lambda _: ai)
    return requests


def test_reasoning_is_preserved_separately_in_assistant_tool_history(python_service, monkeypatch):
    s, r = prepared(python_service, thinking="on")
    reasoning = "The note is private; call its declared Function."
    requests = native(
        monkeypatch,
        s,
        [{"reasoning": reasoning, "tool_calls": [{"id": "native-call", "name": "get_note", "arguments": {}}]}],
    )
    s.agents._model(r["id"])
    saved = s.agents._read(r["id"])
    message = saved["messages"][-1]
    assert len(requests) == 1 and message["role"] == "assistant" and message["content"] == ""
    assert message["reasoning_content"] == reasoning
    assert message["tool_calls"][0]["function"]["name"] == "get_note"
    assert json.loads(message["tool_calls"][0]["function"]["arguments"]) == {}
    assert saved["phase"] == "tools" and saved["state"] == "running" and saved["pending"] is None


def test_tool_agent_final_structured_response_is_an_explicit_second_budgeted_step(python_service, monkeypatch):
    s, r = prepared(python_service, thinking="off", output_schema=SCHEMA)
    requests = native(
        monkeypatch,
        s,
        [
            {"text": "A generic unconstrained answer."},
            {"text": '{"color":"violet-739"}', "result": {"color": "violet-739"}},
        ],
    )
    s.agents._model(r["id"])
    first = s.agents._read(r["id"])
    assert first["phase"] == "structured_final" and first["state"] != "succeeded" and first["usage"]["steps"] == 1
    assert "schema" not in requests[0] and requests[0]["tools"]
    assert any(t["type"] == "structured_final" for t in first["trace"])
    s.agents._model(r["id"])
    final = s.agents.status(r["id"])
    assert len(requests) == 2 and requests[1]["tools"] == [] and requests[1]["schema"] == SCHEMA
    assert final["state"] == "succeeded" and final["result"] == {"color": "violet-739"} and final["end_confirmed"]
    assert final["usage"] == {"steps": 2, "tokens": 20, "tool_calls": 0}
    assert "violet-739" not in json.dumps(requests[1]["messages"])


def test_final_step_never_bypasses_the_existing_step_budget(python_service, monkeypatch):
    s, r = prepared(python_service, output_schema=SCHEMA, budgets={**DEFAULTS, "steps": 1})
    requests = native(monkeypatch, s, [{"text": "Do not accept this unconstrained prose."}])
    s.agents._model(r["id"])
    with pytest.raises(StopAgent) as exc:
        s.agents._model(r["id"])
    assert exc.value.state == "budget_steps" and len(requests) == 1
    saved = s.agents._read(r["id"])
    assert saved["state"] != "succeeded" and saved["answer"] == ""


def test_structured_final_is_a_new_turn_not_an_assistant_prefill(python_service, monkeypatch):
    s, r = prepared(python_service, output_schema=SCHEMA)
    requests = native(
        monkeypatch,
        s,
        [
            {"text": "The tool-derived answer is violet."},
            {"text": '{"color":"violet-739"}', "result": {"color": "violet-739"}},
        ],
    )
    s.agents._model(r["id"])
    s.agents._model(r["id"])
    final = requests[1]["messages"]
    assert final[-2] == {"role": "assistant", "content": "The tool-derived answer is violet."}
    assert final[-1] == {
        "role": "user",
        "content": "Tool use is complete. Return the final answer using the required JSON object schema.",
    }
    assert final == s.agents._read(r["id"])["messages"][:-1]
    assert s.agents._read(r["id"])["usage"]["steps"] == 2


def test_empty_final_answer_never_becomes_success(python_service, monkeypatch):
    s, r = prepared(python_service)
    native(monkeypatch, s, [{"text": "  ", "reasoning": "I considered the task."}])
    with pytest.raises(StopAgent) as error:
        s.agents._model(r["id"])
    assert error.value.state == "failed" and "empty_model_answer" in str(error.value)
    assert s.agents.status(r["id"])["state"] != "succeeded"


def test_invalid_generation_diagnostic_is_preserved_in_agent_trace(python_service, monkeypatch):
    s, r = prepared(python_service)
    diagnostic = {
        "raw_response": {"text": "", "finish_reason": "length", "tool_calls": [], "usage": {"completion_tokens": 1024}},
        "rendered_prompt": "<actual template>user: Read the note.</actual template>",
        "slot_id": 0,
        "slot_state": [{"id": 0, "is_processing": False}],
    }
    native(
        monkeypatch,
        s,
        [
            {
                "state": "failed",
                "error": "Output limit reached",
                "error_code": "model_output_limit",
                "diagnostic": diagnostic,
            }
        ],
    )
    with pytest.raises(StopAgent):
        s.agents._model(r["id"])
    event = next(e for e in s.agents.status(r["id"])["trace"] if e["type"] == "model_diagnostic")
    assert event["diagnostic"] == diagnostic
