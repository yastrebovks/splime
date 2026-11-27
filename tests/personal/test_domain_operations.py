from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest

from spl.personal import ErrorCode, PersonalError, PersonalStore, digest, new_id, validate
from .conftest import CORE_ID, accepted_task, context, proof, register, snapshot


def peer(store):
    return PersonalStore(
        store.home,
        store.installation_id,
        store.project_id,
        store.owner_id,
        core_version_exists=lambda v: v == CORE_ID,
        reserve_bytes=0,
    )


def test_full_draft_restart_cas_original_immutable(store):
    draft, snap = snapshot(store)
    assert store.save_draft(draft, expected_revision=0) == draft
    other = peer(store)
    assert other.draft(draft["id"]) == draft
    key, hashed = register(store, snap)
    receipt = store.admit(store.owner_id, "admit", key, hashed)
    original = store.task(receipt["task_id"])
    validate("task", original)
    draft2 = deepcopy(draft)
    draft2.update(revision=2, launch_summary_digest=None)
    draft2["payload"]["text"] = "Другое задание"
    store.save_draft(draft2, expected_revision=1)
    with pytest.raises(PersonalError):
        other.save_draft(draft2, expected_revision=1)
    assert other.task(original["id"])["accepted_snapshot"] == snap
    assert other.task(original["id"])["original_request"] == original["original_request"]
    other.close()


def test_operation_replay_conflict_unknown_lost_ack_no_phantoms(store):
    draft, snap = snapshot(store)
    store.save_draft(draft, expected_revision=0)
    key, hashed = register(store, snap)
    result = store.lookup_operation(store.owner_id, "admit", new_id(), "a" * 64)
    assert result["status"] == "unknown" and result["task_id"] is None
    store.mark_operation_unknown(store.owner_id, "admit", key, hashed, observed_revision=1)
    assert store.lookup_operation(store.owner_id, "admit", key, hashed)["observation"] == "unknown"

    def lost(point):
        if point == "admission_ack":
            raise OSError("SYNTHETIC_SECRET_CANARY_LOST_ACK")

    store.fault = lost
    with pytest.raises(PersonalError):
        store.admit(store.owner_id, "admit", key, hashed)
    store.fault = lambda _: None
    result = store.lookup_operation(store.owner_id, "admit", key, hashed)
    assert result["status"] == "accepted"
    assert store.admit(store.owner_id, "admit", key, hashed) == result
    assert store.close_operation(store.owner_id, "admit", key, hashed) == result
    store.purge_operation_payload(store.owner_id, "admit", key, hashed)
    assert store.admit(store.owner_id, "admit", key, hashed) == result
    assert store.mark_operation_unknown(store.owner_id, "admit", key, hashed, observed_revision=1) == result
    with pytest.raises(PersonalError) as exc:
        store.lookup_operation(store.owner_id, "admit", key, "b" * 64)
    assert exc.value.code == ErrorCode.IDEMPOTENCY_CONFLICT
    with store.transaction() as conn:
        assert conn.execute("SELECT count(*) FROM tasks").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM grants").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM outbox").fetchone()[0] == 1


@pytest.mark.parametrize("decision", ["registration_refused", "rejected"])
def test_refusal_or_close_no_accept_later_and_next_explicit_intent(store, decision):
    draft, snap = snapshot(store)
    store.save_draft(draft, expected_revision=0)
    key, hashed = new_id(), digest(snap)
    store.record_intent(store.owner_id, "admit", key, hashed, draft_id=draft["id"], draft_revision=1)
    if decision == "registration_refused":
        result = store.refuse_registration(store.owner_id, "admit", key, hashed, reason="summary_changed")
    else:
        result = store.close_operation(store.owner_id, "admit", key, hashed)
    assert result["status"] == decision
    assert store.register_operation(store.owner_id, "admit", key, snap) == result
    assert store.admit(store.owner_id, "admit", key, hashed) == result
    assert store.pending_intent(store.owner_id, "admit")["key"] == key
    with pytest.raises(PersonalError):
        register(store, snap)
    assert store.settle_intent(
        store.owner_id, "admit", key, hashed, commit_id=result["commit_id"], revision=result["revision"]
    )
    key2, hashed2 = register(store, snap)
    result2 = store.admit(store.owner_id, "admit", key2, hashed2)
    assert result2["status"] == "accepted"
    # A late old response cannot clear the new pending or roll its revision back.
    assert not store.settle_intent(
        store.owner_id, "admit", key, hashed, commit_id=result["commit_id"], revision=result["revision"]
    )
    assert store.pending_intent(store.owner_id, "admit")["key"] == key2


def test_close_accept_race_and_cas_race(store):
    task_id, key, hashed = accepted_task(store)
    # First create a second legitimate intent after settling first.
    outcome = store.lookup_operation(store.owner_id, "admit", key, hashed)
    store.settle_intent(
        store.owner_id, "admit", key, hashed, commit_id=outcome["commit_id"], revision=outcome["revision"]
    )
    draft, snap = snapshot(store)
    store.save_draft(draft, expected_revision=0)
    key2, hash2 = register(store, snap)
    other = peer(store)
    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(store.close_operation, store.owner_id, "admit", key2, hash2)
        b = pool.submit(other.admit, store.owner_id, "admit", key2, hash2)
        results = [a.result(), b.result()]
    assert results[0] == results[1]
    assert results[0]["status"] in {"accepted", "rejected"}
    rev = store.task(task_id)["revision"]
    before = store.task(task_id)["event_seq"]

    def update(s):
        try:
            return s.transition(
                task_id, expected_revision=rev, state="running", reason="ready", proof=proof("start_guards")
            )["state"]
        except PersonalError as exc:
            return exc.code

    with ThreadPoolExecutor(2) as pool:
        states = list(pool.map(update, [store, other]))
    assert states.count("running") == 1
    assert states.count(ErrorCode.REVISION_CONFLICT) == 1
    assert store.task(task_id)["event_seq"] == before + 1
    other.close()


def test_question_two_concurrent_answers_replay_stale_atomic(store):
    task_id, _, _ = accepted_task(store)
    task = store.task(task_id)
    task = store.transition(
        task_id, expected_revision=task["revision"], state="running", reason="start", proof=proof("start_guards")
    )
    question = store.ask(
        task_id, expected_revision=task["revision"], text="Какой формат?", proof=proof("compute_released")
    )
    task = store.task(task_id)
    original_budget = task["budget"]
    other = peer(store)
    keys = [new_id(), new_id()]

    def answer(pair):
        s, key = pair
        try:
            return s.answer(
                task_id,
                expected_revision=task["revision"],
                question_id=question["id"],
                question_revision=1,
                operation_key=key,
                text="CSV",
            )
        except PersonalError as exc:
            return exc.code

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(answer, [(store, keys[0]), (other, keys[1])]))
    messages = [r for r in results if isinstance(r, dict)]
    assert len(messages) == 1
    msg = messages[0]
    assert (
        store.answer(
            task_id,
            expected_revision=task["revision"],
            question_id=question["id"],
            question_revision=1,
            operation_key=msg["operation_key"],
            text="CSV",
        )
        == msg
    )
    assert store.task(task_id)["event_seq"] == task["event_seq"] + 1
    assert store.task(task_id)["budget"] == original_budget
    with pytest.raises(PersonalError):
        store.answer(
            task_id,
            expected_revision=task["revision"],
            question_id=question["id"],
            question_revision=2,
            operation_key=new_id(),
            text="stale",
        )
    other.close()


@pytest.mark.parametrize("point", ["task_after_state_before_event", "before_commit", "admission_before_commit"])
def test_state_related_rollback_no_receipt(store, point):
    draft, snap = snapshot(store)
    store.save_draft(draft, expected_revision=0)
    key, hashed = register(store, snap)

    def fail(p):
        if p == point:
            raise OSError("injected EIO")

    store.fault = fail
    with pytest.raises(PersonalError):
        store.admit(store.owner_id, "admit", key, hashed)
    store.fault = lambda _: None
    assert store.lookup_operation(store.owner_id, "admit", key, hashed)["status"] == "pending"
    with store.transaction() as conn:
        for table in ["tasks", "task_events", "grants", "outbox", "action_ledger"]:
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0


def test_terminal_archive_hold_and_sql_immutability(store):
    task_id, _, _ = accepted_task(store)
    task = store.task(task_id)
    task = store.transition(
        task_id, expected_revision=task["revision"], state="running", reason="start", proof=proof("start_guards")
    )
    hold = store.add_hold(task_id, expected_revision=task["revision"], evidence_digest="f" * 64)
    task = store.task(task_id)
    task = store.transition(task_id, expected_revision=task["revision"], state="cancelled", reason="stop_future_work")
    assert task["effect_hold_refs"] == [hold]
    with pytest.raises(PersonalError):
        store.archive(task_id, archived=True)
    with pytest.raises(PersonalError):
        store.transition(task_id, expected_revision=task["revision"], state="queued", reason="reopen")
    with pytest.raises(PersonalError):
        with store.transaction() as conn:
            conn.execute("UPDATE tasks SET original_request='tampered' WHERE id=?", (task_id,))
    store.resolve_hold(hold, proof=proof("authoritative_reconciliation"))
    assert store.archive(task_id, archived=True)["archived"]
    assert not store.archive(task_id, archived=False)["archived"]
    assert store.task(task_id)["state"] == "cancelled"


def test_budget_reserve_unknown_reconcile_replan_and_attempt_run(store):
    task_id, initial_key, _ = accepted_task(store)
    original = store.task(task_id)
    store.settle_action(task_id, initial_key, tokens=0, active_ms=0)
    key = new_id()
    reserved = store.reserve_action(task_id, key, tokens=100, active_ms=1000)
    assert store.reserve_action(task_id, key, tokens=100, active_ms=1000) == reserved
    unknown = store.settle_action(task_id, key, tokens=None, active_ms=None)
    assert unknown["charged_tokens"] == 100 and unknown["used_actions"] == 2
    known = store.settle_action(task_id, key, tokens=40, active_ms=500)
    assert known["charged_tokens"] == 40 and known["active_ms"] == 500
    with pytest.raises(PersonalError):
        store.settle_action(task_id, key, tokens=39, active_ms=500)
    ctx = context()
    ctx["revision"] = 2
    task = store.task(task_id)
    summary = digest({"task_id": task_id, "task_revision": task["revision"], "context": ctx, "budget": task["budget"]})
    updated = store.replan(task_id, expected_revision=task["revision"], context=ctx, summary_digest=summary)
    assert updated["budget"] == known and updated["accepted_snapshot"] == original["accepted_snapshot"]
    assert store.grant(updated["grant_refs"][0])["budget"] == known
    with pytest.raises(PersonalError):
        store.reserve_action(task_id, new_id(), tokens=8192, active_ms=100)
    task = store.task(task_id)
    task = store.transition(
        task_id, expected_revision=task["revision"], state="running", reason="start", proof=proof("start_guards")
    )
    action = new_id()
    store.reserve_action(task_id, action, tokens=10, active_ms=1000)
    attempt = store.create_attempt(task_id, action, epoch=1, dispatch_digest="c" * 64)
    run_id = "d" * 32
    assert store.map_run(attempt["id"], run_id)["run_id"] == run_id
    assert store.map_run(attempt["id"], run_id)["run_id"] == run_id
    with pytest.raises(PersonalError):
        store.map_run(attempt["id"], new_id())
    assert store.task(task_id)["id"] != run_id


def test_exact_pin_lookup_all_paths_fail_closed(store):
    draft, snap = snapshot(store)
    store.save_draft(draft, expected_revision=0)
    snap["context"]["object_version_ids"] = ["2" * 32]
    snap["summary_digest"] = digest({k: v for k, v in snap.items() if k != "summary_digest"})
    draft["revision"] = 2
    snap["draft_revision"] = 2
    snap["summary_digest"] = digest({k: v for k, v in snap.items() if k != "summary_digest"})
    draft["launch_summary_digest"] = snap["summary_digest"]
    store.save_draft(draft, expected_revision=1)
    with pytest.raises(PersonalError) as exc:
        register(store, snap)
    assert exc.value.code == ErrorCode.PIN_MISSING
