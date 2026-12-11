"""Distinguishing regression against accepted C3: no answer after deadline."""

import pytest
from .conftest import accepted_task, proof
from spl.personal import PersonalError, ErrorCode, new_id
from spl.personal.database import decode, encode


def test_deadline_before_answer_is_definitive_rejection(store):
    tid, _, _ = accepted_task(store)
    t = store.task(tid)
    store.transition(
        tid, expected_revision=t["revision"], state="running", reason="test start", proof=proof("start_guards")
    )
    t = store.task(tid)
    q = store.ask(tid, expected_revision=t["revision"], text="numbers?", proof=proof("compute_released"))
    t = store.task(tid)
    with store.transaction() as c:
        budget = decode(c.execute("SELECT budget FROM tasks WHERE id=?", (tid,)).fetchone()[0])
        budget["wall_deadline"] = "2026-01-01T00:00:00Z"
        c.execute("UPDATE tasks SET budget=? WHERE id=?", (encode(budget), tid))
    with pytest.raises(PersonalError) as exc:
        store.answer(
            tid,
            expected_revision=t["revision"],
            question_id=q["id"],
            question_revision=1,
            operation_key=new_id(),
            text="[1]",
        )
    assert exc.value.code == ErrorCode.BUDGET_EXHAUSTED and store.task(tid)["state"] == "awaiting_input"
    with store.transaction() as c:
        assert c.execute("SELECT count(*) FROM messages").fetchone()[0] == 0
