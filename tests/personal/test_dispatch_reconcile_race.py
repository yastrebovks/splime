"""A worker's exact terminal commit is an idempotent public reconcile read."""

from copy import deepcopy

import pytest

from spl.personal.errors import ErrorCode, PersonalError
from spl.personal.validation import new_id
from .test_dispatch04 import accepted, dispatch_service as dispatch_service, http_client


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        "same_commit",
        "writer_changed",
        "attempt_changed",
        "digest_changed",
        "run_changed",
        "epoch_changed",
        "outcome_changed",
        "still_pending",
    ],
)
async def test_http_reconcile_terminal_commit_race(dispatch_service, monkeypatch, case):
    service, version, profile = dispatch_service
    engine = service.engine
    # Fix the interleaving explicitly; no real child or timing-dependent wait.
    assert engine.thread is None
    monkeypatch.setattr(engine, "_spawn", lambda *args, **kwargs: None)
    task = accepted(service, version)
    service.dispatch_task(
        task["id"],
        {
            "expected_revision": task["revision"],
            "capability_version": 1,
            "profile_digest": profile,
        },
    )

    def interrupt_after_core_commit(phase):
        if phase == "no_start_cancel_after_daemon_commit":
            raise RuntimeError("synthetic_core_commit_boundary")

    monkeypatch.setattr(engine, "fault", interrupt_after_core_commit)
    with pytest.raises(RuntimeError, match="synthetic_core_commit_boundary"):
        engine.cancel(task["id"], service.store.task(task["id"])["revision"])
    monkeypatch.setattr(engine, "fault", lambda phase: None)
    dispatch = service.store.dispatch(task["id"])
    core = engine._admission_for(dispatch).required(dispatch["attempt_id"], dispatch["digest"])
    assert core["outcome"]["status"] == "cancelled"
    assert core["outcome"]["active_ms"] == 0
    assert dispatch["result"] is None
    assert not engine.children

    original_adopt = service.store.adopt_dispatch
    original_dispatch = service.store.dispatch
    original_finish = service.store.finish_dispatch
    interleavings = []
    finishes = []
    committed_revisions = []

    def counted_finish(*args, **kwargs):
        finishes.append((args, kwargs))
        return original_finish(*args, **kwargs)

    def commit_before_adoption(task_id, attempt_id, writer, owns_writer):
        interleavings.append(attempt_id)
        assert owns_writer()
        if case == "still_pending":
            raise PersonalError(ErrorCode.REVISION_CONFLICT)
        # The separately owned worker can commit after reconcile's Core read.
        service.store.finish_dispatch(task_id, attempt_id, writer_token=writer, outcome=core["outcome"])
        committed_revisions.append(service.store.task(task_id)["revision"])
        return original_adopt(task_id, attempt_id, writer, owns_writer)

    def current_dispatch(*args, **kwargs):
        value = original_dispatch(*args, **kwargs)
        if interleavings and value is not None and value["result"] is not None:
            value = deepcopy(value)
            if case == "writer_changed":
                value["writer_token"] = new_id()
            elif case == "attempt_changed":
                value["attempt_id"] = new_id()
            elif case == "digest_changed":
                value["digest"] = "f" * 64
            elif case == "run_changed":
                value["run_id"] = new_id()
            elif case == "epoch_changed":
                value["epoch"] += 1
            elif case == "outcome_changed":
                value["result"]["reason"] = "different_committed_outcome"
        return value

    monkeypatch.setattr(service.store, "adopt_dispatch", commit_before_adoption)
    monkeypatch.setattr(service.store, "dispatch", current_dispatch)
    monkeypatch.setattr(service.store, "finish_dispatch", counted_finish)
    client, headers = await http_client(service)
    response = await client.post(f"/personal/v1/tasks/{task['id']}/reconcile", headers=headers, json={})
    assert len(interleavings) == 1
    payload = await response.get_json()
    if case == "same_commit":
        assert response.status_code == 200, payload
        assert payload["data"]["task"]["state"] == "cancelled"
        assert original_dispatch(task["id"])["result"] == core["outcome"]
    else:
        assert response.status_code == 412, payload
        assert payload["error"]["code"] == "revision_conflict"
    if case == "still_pending":
        assert not finishes
        assert original_dispatch(task["id"])["result"] is None
        assert service.store.task(task["id"])["state"] == "cancel_requested"
    else:
        assert len(finishes) == 1
        assert service.store.task(task["id"])["revision"] == committed_revisions[0]
    assert len(service.registry.store.list_runs()) == 1
    with service.store.transaction() as connection:
        assert (
            connection.execute("SELECT count(*) FROM action_ledger WHERE task_id=?", (task["id"],)).fetchone()[0] == 1
        )
    assert not engine.children
