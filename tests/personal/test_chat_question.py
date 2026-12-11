from uuid import uuid4
import pytest
from .test_local_python import python_service as python_service
from .test_stage2_b5 import question, response
from spl.personal.local_python.service import PythonFailure


def test_chat_answer_is_bound_to_conversation_and_exact_question_and_idempotent(python_service, monkeypatch):
    s = python_service.service
    a, r = question(s)
    launched = []
    monkeypatch.setattr(s.agents, "_launch", launched.append)
    monkeypatch.setattr(s.local_ai, "model", lambda _: {"state": "ready"})
    c = s.chats.create({"backend": "local", "model": "qwen3.5-4b", "agent_id": a["id"]})
    c.update(
        active=r["id"],
        messages=[
            {
                "id": str(uuid4()),
                "role": "assistant",
                "agent_run_id": r["id"],
                "content": "",
                "model": "qwen3.5-4b",
                "backend": "local",
            }
        ],
    )
    s.chats._save(c)
    other = s.chats.create({"backend": "local", "model": "qwen3.5-4b", "agent_id": a["id"]})
    value = {"run_id": r["id"], **response(r, "Amber")}
    with pytest.raises(PythonFailure) as error:
        s.chats.answer(other["id"], value)
    assert error.value.code == "question_changed" and not launched
    s.chats.answer(c["id"], value)
    s.chats.answer(c["id"], value)
    saved = s.agents.status(r["id"])
    assert launched == [r["id"]]
    assert saved["pending"] is None and s.agents._read(r["id"])["tool_index"] == 1
    assert len([e for e in saved["trace"] if e["type"] == "question_answered"]) == 1
    assert not [e for e in saved["trace"] if e["type"] == "approval_decision"]
    s.agents._update(r["id"], state="cancelled", end_confirmed=True)


def test_chat_never_exposes_an_answer_control_after_run_resumes(python_service, monkeypatch):
    s = python_service.service
    a, r = question(s)
    monkeypatch.setattr(s.local_ai, "model", lambda _: {"state": "ready"})
    c = s.chats.create({"backend": "local", "model": "qwen3.5-4b", "agent_id": a["id"]})
    c.update(
        active=r["id"],
        messages=[
            {
                "id": str(uuid4()),
                "role": "assistant",
                "agent_run_id": r["id"],
                "content": "",
                "model": "qwen3.5-4b",
                "backend": "local",
            }
        ],
    )
    s.chats._save(c)
    assert s.chats.get(c["id"])["messages"][-1]["approval_run"]["pending"]["kind"] == "question"
    s.agents._update(r["id"], state="running")
    assert s.chats.get(c["id"])["messages"][-1]["approval_run"] is None
    s.agents._update(r["id"], state="cancelled", end_confirmed=True)
