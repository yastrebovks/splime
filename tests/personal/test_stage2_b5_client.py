"""The public owner client answers a question, never a tool approval."""

from copy import deepcopy
import pytest
from spl.agent_client import AgentClient


def client(snapshot):
    calls = []

    class Transport:
        def call(self, path, body=None):
            calls.append((path, body))
            return {"state": "queued"} if body else deepcopy(snapshot)

    c = object.__new__(AgentClient)
    c.client = Transport()
    return c, calls


def test_sdk_answer_accepts_run_id_and_resolves_a_delegated_question():
    q = {
        "run_id": "child",
        "id": "question",
        "digest": "d" * 64,
        "revision": 9,
        "question": "Which color?",
        "options": [],
    }
    c, calls = client({"id": "root", "state": "waiting_for_answer", "pending_question": q})
    c.answer("root", "Violet", operation_id="operation")
    assert [(path, body) for path, body in calls if body] == [
        (
            "/agents/runs/child/answer",
            {
                "operation_id": "operation",
                "expected_revision": 9,
                "pending_id": "question",
                "pending_digest": "d" * 64,
                "text": "Violet",
            },
        )
    ]
    assert calls[-1] == ("/agents/runs/root", None)
    assert not any("/decision" in path for path, _ in calls)


def test_sdk_run_snapshot_binds_its_exact_question_without_replacing_it():
    old = {"run_id": "root", "id": "old-question", "digest": "a" * 64, "revision": 2, "question": "Old?", "options": []}
    new = {**old, "id": "new-question", "revision": 5}
    c, calls = client({"id": "root", "pending_question": new})
    c.answer({"id": "root", "pending_question": old}, "Old answer", operation_id="operation")
    assert calls[-1][1]["pending_id"] == "old-question" and calls[-1][1]["expected_revision"] == 2


def test_sdk_answer_refuses_an_approval_without_posting_a_decision():
    c, calls = client({"id": "root", "state": "waiting_for_answer", "pending": {"kind": "approval", "id": "proposal"}})
    with pytest.raises(ValueError, match="question"):
        c.answer("root", "approve")
    assert all(body is None for _, body in calls)
