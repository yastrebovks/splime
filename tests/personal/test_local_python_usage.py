"""Real SQLite resource accounting without materializing completed history."""

import tracemalloc
import pytest
from spl.personal.database import Database
from spl.personal.local_python.service import LocalPython
from spl.personal.validation import new_id


@pytest.fixture
def usage_owner(tmp_path):
    store = Database(tmp_path / "home", *[new_id() for _ in range(3)], reserve_bytes=0)
    with store.transaction() as c:
        c.execute("CREATE TABLE IF NOT EXISTS python_tasks(id TEXT PRIMARY KEY, body TEXT NOT NULL)")
    owner = object.__new__(LocalPython)
    owner.store = store
    yield owner
    store.close()


def put(owner, body):
    owner._put("tasks", {"id": new_id(), **body})


def test_usage_keeps_old_active_and_unknown_holds_beyond_presentation_window(usage_owner):
    owner = usage_owner
    put(
        owner,
        {
            "state": "running",
            "admission": {"demand": {"memory_bytes": 100, "cpu_millicores": 20, "processes": 1}},
            "memory_bytes": 150,
        },
    )
    put(
        owner,
        {
            "state": "unknown",
            "admission": {"demand": {"resident_bytes": 70, "scratch_bytes": 30, "cpu_millicores": 15, "processes": 1}},
            "processes": 2,
        },
    )
    for _ in range(201):
        put(owner, {"state": "succeeded", "result": "complete", "exit_confirmed": True})
    assert len(owner.list("tasks")) == 200
    assert all(t["state"] == "succeeded" for t in owner.list("tasks"))
    assert owner.usage() == {"memory_bytes": 250, "cpu_millicores": 35, "processes": 3}


def test_usage_does_not_materialize_or_change_completed_history(usage_owner):
    owner = usage_owner
    entity = new_id()
    terminal = {
        "id": entity,
        "state": "succeeded",
        "result": "x" * (512 * 1024),
        "source": "original complete source",
        "exit_confirmed": True,
    }
    owner._put("tasks", terminal)
    with owner.store.transaction() as c:
        before = c.execute("SELECT body FROM python_tasks WHERE id=?", (entity,)).fetchone()[0]
    tracemalloc.start()
    try:
        assert owner.usage() == {"memory_bytes": 0, "cpu_millicores": 0, "processes": 0}
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 256 * 1024, "Resource usage decoded a completed payload unrelated to active reservations"
    with owner.store.transaction() as c:
        after = c.execute("SELECT body FROM python_tasks WHERE id=?", (entity,)).fetchone()[0]
    assert after == before
    assert owner._get("tasks", entity) == terminal


@pytest.mark.parametrize(
    "state",
    ["succeeded", "failed", "cancelled", "timed_out", "interrupted", "unknown", "running", "queued", "cancelling"],
)
@pytest.mark.parametrize("end", [True, False, None])
def test_only_confirmed_terminal_end_releases_reservations(usage_owner, state, end):
    task = {
        "state": state,
        "admission": {"demand": {"memory_bytes": 100, "cpu_millicores": 50, "processes": 1}},
        "memory_bytes": 150,
    }
    if end is not None:
        task["exit_confirmed"] = end
    put(usage_owner, task)
    released = end is True and state in {"succeeded", "failed", "cancelled", "timed_out", "interrupted"}
    assert usage_owner.usage() == (
        {"memory_bytes": 0, "cpu_millicores": 0, "processes": 0}
        if released
        else {"memory_bytes": 150, "cpu_millicores": 50, "processes": 1}
    )


@pytest.mark.parametrize("admission", [None, {}, {"demand": {}}, {"demand": None}])
def test_missing_or_empty_demand_keeps_existing_tool_fallback(usage_owner, admission):
    from spl.daemon.host_resources import tool_demand
    from spl.personal.personal_admission import amounts

    task = {"state": "running"}
    if admission is not None:
        task["admission"] = admission
    put(usage_owner, task)
    assert usage_owner.usage() == amounts(tool_demand())


@pytest.mark.parametrize("end", [1, "true"])
def test_only_boolean_true_is_confirmed_end(usage_owner, end):
    put(
        usage_owner,
        {
            "state": "failed",
            "exit_confirmed": end,
            "admission": {"demand": {"memory_bytes": 17, "cpu_millicores": 3, "processes": 1}},
        },
    )
    assert usage_owner.usage() == {"memory_bytes": 17, "cpu_millicores": 3, "processes": 1}


def test_missing_state_is_conservatively_unknown_even_with_worker_end(usage_owner):
    put(
        usage_owner,
        {"exit_confirmed": True, "admission": {"demand": {"memory_bytes": 17, "cpu_millicores": 3, "processes": 1}}},
    )
    assert usage_owner.usage() == {"memory_bytes": 17, "cpu_millicores": 3, "processes": 1}
