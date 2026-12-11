"""Review06 regression oracles: synthetic authority, real SQLite/files."""

from __future__ import annotations
from spl.personal.migrations import SCHEMA_VERSION

import hashlib
import os
import shutil
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

from spl.personal import ErrorCode, PersonalError, PersonalStore, digest, new_id
from spl.personal.migrations import STATEMENTS
from .conftest import CORE_ID, accepted_task, context, proof
from .test_schedule_metadata import schedule_pair
from .test_files import upload


def solution(store, *, dependencies=None, prop=None):
    body = {
        "id": new_id(),
        "revision": 1,
        "object_version_ids": [CORE_ID],
        "input_schema": {
            "type": "object",
            "properties": {"x": prop or {"type": "integer"}},
            "required": ["x"],
            "additionalProperties": False,
        },
        "output_schema": {"type": "string"},
        "dependency_digests": dependencies or [],
        "effect_class": "read_selected_write_task",
        "visibility": "private",
    }
    body["digest"] = digest(body)
    body.update(state="approved", test_evidence_refs=[new_id()], approval_digest=body["digest"])
    return store.put_metadata("solution", body)


def solution_context(body):
    ctx = context()
    ctx.update(route="approved_solution", solution_ref={k: body[k] for k in ("id", "revision", "digest")})
    return ctx


def run(store, task_id):
    return store.transition(
        task_id,
        expected_revision=store.task(task_id)["revision"],
        state="running",
        reason="synthetic_start",
        proof=proof("start_guards"),
    )


def test_s0201_recovery_question_history_rollback(store):
    tid, _, _ = accepted_task(store)
    initial = run(store, tid)
    old = store.ask(tid, expected_revision=initial["revision"], text="Old?", proof=proof("compute_released"))
    awaiting = store.task(tid)
    store.fault = lambda point: (
        (_ for _ in ()).throw(RuntimeError("rollback")) if point == "task_after_state_before_event" else None
    )
    with pytest.raises(RuntimeError):
        store.transition(tid, expected_revision=awaiting["revision"], state="cancel_requested", reason="stop")
    store.fault = lambda _: None
    assert store.task(tid) == awaiting
    store.transition(tid, expected_revision=awaiting["revision"], state="cancel_requested", reason="stop")
    hold = store.add_hold(tid, expected_revision=store.task(tid)["revision"], evidence_digest="e" * 64)
    store.resolve_hold(hold, proof=proof("authoritative_reconciliation"))
    store.reconcile_task(
        tid, expected_revision=store.task(tid)["revision"], state="queued", proof=proof("authoritative_reconciliation")
    )
    running = run(store, tid)
    fresh = store.ask(tid, expected_revision=running["revision"], text="New?", proof=proof("compute_released"))
    revision = store.task(tid)["revision"]
    with pytest.raises(PersonalError) as error:
        store.answer(
            tid,
            expected_revision=revision,
            question_id=old["id"],
            question_revision=1,
            operation_key=new_id(),
            text="stale",
        )
    assert error.value.code == ErrorCode.STALE_QUESTION
    args = dict(
        expected_revision=revision, question_id=fresh["id"], question_revision=1, operation_key=new_id(), text="yes"
    )
    answer = store.answer(tid, **args)
    assert store.answer(tid, **args) == answer
    with store.transaction() as conn:
        retired = conn.execute(
            "SELECT answered,lifecycle,retired_event_seq FROM questions WHERE id=?", (old["id"],)
        ).fetchone()
        assert tuple(retired)[:2] == (0, "retired")
        event = conn.execute("SELECT body FROM task_events WHERE task_id=? AND seq=?", (tid, retired[2])).fetchone()
        assert old["id"] in event[0]
    task = store.task(tid)
    assert task["context"] == initial["context"] and task["budget"] == initial["budget"]
    assert [e["seq"] for e in store.events(tid)] == list(range(1, task["event_seq"] + 1))


def test_s0202_schedule_cross_object_atomicity(store):
    a, b = solution(store), solution(store)
    schedule, auth, _ = schedule_pair(store)
    ctx = solution_context(b)
    schedule["context"] = auth["exports"][0]["context"] = ctx
    schedule["payload"].update(
        kind="solution",
        solution_ref=solution_context(a)["solution_ref"],
        input_schema_digest=digest(a["input_schema"]),
        arguments={"x": {"type": "integer", "value": 2}},
    )
    auth["exports"][0]["argument_schema_digest"] = schedule["payload"]["input_schema_digest"]
    with pytest.raises(PersonalError) as error:
        store.save_schedule(schedule, expected_revision=0, authorization=auth)
    assert error.value.code == ErrorCode.PIN_MISSING
    with store.transaction() as conn:
        for table in (
            "schedules",
            "schedule_versions",
            "authorizations",
            "authorization_current",
            "operations",
            "task_events",
        ):
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    schedule["payload"]["solution_ref"] = ctx["solution_ref"]
    assert store.save_schedule(schedule, expected_revision=0, authorization=auth) == schedule


def test_s0203_unknown_dependency_never_disappears(store):
    body = solution(store, dependencies=["9" * 64])
    with store.transaction() as conn:
        with pytest.raises(PersonalError) as error:
            store._resolve_context(conn, solution_context(body))
        assert error.value.code == ErrorCode.PIN_MISSING
    assert solution(store)["state"] == "approved"


@pytest.mark.parametrize(
    "prop",
    [
        {"type": "string", "$ref": "#/$defs/missing"},
        {"type": "string", "$ref": "https://invalid.example/schema"},
        {"type": "array", "items": {"type": "integer", "$ref": "https://invalid.example/item"}},
        {"$ref": "#/$defs/missing"},
        {"type": "integer", "items": {"type": "string", "$ref": "#/$defs/missing"}},
        {
            "type": "array",
            "items": {"type": "integer", "items": {"type": "string", "$ref": "https://invalid.example/nested"}},
        },
    ],
)
def test_s0204_schema_refs_rejected_at_ingestion(store, prop):
    with pytest.raises(PersonalError) as error:
        solution(store, prop=prop)
    assert error.value.code == ErrorCode.UNSUPPORTED_FORMAT
    with store.transaction() as conn:
        assert conn.execute("SELECT count(*) FROM metadata").fetchone()[0] == 0


@pytest.mark.parametrize("value", [2**63, 10**100, -1, True])
@pytest.mark.parametrize("field", ["tokens", "active_ms", "epoch"])
def test_s0205_numeric_front_door_no_partial_change(store, field, value):
    tid, _, _ = accepted_task(store)
    before = run(store, tid)
    key = new_id()
    with pytest.raises(PersonalError) as error:
        if field == "epoch":
            store.create_attempt(tid, key, epoch=value, dispatch_digest="a" * 64)
        else:
            costs = {"tokens": 0, "active_ms": 0, field: value}
            store.reserve_action(tid, key, **costs)
    assert error.value.code == ErrorCode.INVALID_SCHEMA
    assert store.task(tid) == before


def test_s0206_fifo_import_bounded_and_followup_writer(store, tmp_path):
    fifo = tmp_path / "source-fifo"
    os.mkfifo(fifo)
    code = """import sys
from pathlib import Path
from spl.personal import PersonalStore,PersonalError
s=PersonalStore(Path(sys.argv[1]),*sys.argv[2:5],reserve_bytes=0)
try:
 s.import_file(Path(sys.argv[5]),media_type='text/plain')
except PersonalError as e:
 assert e.code.value=='artifact_unavailable', e
else:
 raise AssertionError('FIFO accepted')
finally:
 s.close()
"""
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            code,
            str(store.home),
            store.installation_id,
            store.project_id,
            store.owner_id,
            str(fifo),
        ],
        capture_output=True,
        text=True,
        timeout=8,
    )
    assert proc.returncode == 0, proc.stderr
    assert store.health()["integrity_check"] == "ok"


def test_s0207_unknown_database_unchanged(tmp_path, ids):
    home = tmp_path / "unknown"
    home.mkdir()
    path = home / "personal.sqlite3"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE sentinel(value)")
        conn.execute("INSERT INTO sentinel VALUES('keep')")
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(PersonalError) as error:
        PersonalStore(home, *ids, reserve_bytes=0)
    assert error.value.code == ErrorCode.INVALID_SCHEMA
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert sorted(p.name for p in home.iterdir()) == [path.name]


@pytest.mark.parametrize("value", [2**63, 10**100, -1, True])
@pytest.mark.parametrize("api", ["draft", "metadata", "events", "schedule", "cas", "settlement", "observation"])
def test_s0205_neighbor_integer_inputs(store, api, value):
    tid, key, hashed = accepted_task(store)
    before = store.task(tid)
    with pytest.raises(PersonalError) as error:
        if api == "draft":
            store.draft(new_id(), value)
        elif api == "metadata":
            store.metadata("solution", new_id(), value)
        elif api == "events":
            store.events(tid, after=value)
        elif api == "schedule":
            store.schedule(new_id(), value)
        elif api == "cas":
            store.transition(tid, expected_revision=value, state="cancel_requested", reason="bad revision")
        elif api == "settlement":
            store.settle_intent(store.owner_id, "admit", key, hashed, commit_id=new_id(), revision=value)
        else:
            store.mark_operation_unknown(store.owner_id, "admit", key, hashed, observed_revision=value)
    assert error.value.code == ErrorCode.INVALID_SCHEMA
    assert store.task(tid) == before


def test_s0205_cost_bounds_and_budget_semantics(store):
    tid, _, _ = accepted_task(store)
    initial = store.task(tid)
    for costs in ({"tokens": 65537, "active_ms": 0}, {"tokens": 0, "active_ms": 3600001}):
        with pytest.raises(PersonalError) as error:
            store.reserve_action(tid, new_id(), **costs)
        assert error.value.code == ErrorCode.INVALID_SCHEMA
        with pytest.raises(PersonalError) as error:
            store.settle_action(tid, new_id(), **costs)
        assert error.value.code == ErrorCode.INVALID_SCHEMA
    for costs in ({"tokens": 65536, "active_ms": 0}, {"tokens": 0, "active_ms": 3600000}):
        with pytest.raises(PersonalError) as error:
            store.reserve_action(tid, new_id(), **costs)
        assert error.value.code == ErrorCode.BUDGET_EXHAUSTED
    assert store.task(tid) == initial
    key = new_id()
    store.reserve_action(tid, key, tokens=1, active_ms=1)
    with pytest.raises(PersonalError) as error:
        store.settle_action(tid, key, tokens=2, active_ms=1)
    assert error.value.code == ErrorCode.BUDGET_EXHAUSTED
    store.settle_action(tid, key, tokens=0, active_ms=0)


def v1_home(home, ids):
    home.mkdir()
    task_id, question_id = new_id(), new_id()
    with sqlite3.connect(home / "personal.sqlite3") as conn:
        for statement in STATEMENTS:
            conn.execute(statement)
        conn.execute("INSERT INTO identity VALUES(?,?,?)", ids)
        conn.execute("INSERT INTO contexts VALUES('synthetic-context','{}')")
        conn.execute(
            "INSERT INTO tasks VALUES(?,1,1,'synthetic legacy','{}','[]','synthetic-context','awaiting_input','clarify','question','{}','2026-11-02T00:00:00Z')",
            (task_id,),
        )
        conn.execute("INSERT INTO task_events VALUES(?,1,'legacy','{}','2026-11-02T00:00:00Z')", (task_id,))
        conn.execute("INSERT INTO questions VALUES(?,?,1,'unanswered synthetic',0)", (question_id, task_id))
        conn.execute("INSERT INTO questions VALUES(?,?,1,'answered synthetic',1)", (new_id(), task_id))
        conn.execute("PRAGMA user_version=1")
    return question_id


@pytest.mark.parametrize("point", ["migration_statement", "migration_before_version"])
def test_v1_upgrade_interruption_retains_original_and_reopens(tmp_path, ids, point):
    home = tmp_path / "v1"
    question = v1_home(home, ids)

    def fault(actual):
        if actual == point:
            raise RuntimeError("upgrade interrupted")

    with pytest.raises(RuntimeError):
        PersonalStore(home, *ids, reserve_bytes=0, fault=fault)
    with sqlite3.connect(home / "personal.sqlite3") as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
        assert len(conn.execute("PRAGMA table_info(questions)").fetchall()) == 5
        assert conn.execute("SELECT answered FROM questions WHERE id=?", (question,)).fetchone()[0] == 0
    with PersonalStore(home, *ids, reserve_bytes=0) as store:
        assert store.health()["schema_version"] == SCHEMA_VERSION
        with store.transaction() as conn:
            assert [
                tuple(r)
                for r in conn.execute("SELECT answered,lifecycle,retired_event_seq FROM questions ORDER BY answered")
            ] == [(0, "open", None), (1, "answered", None)]


def test_v1_concurrent_upgrade_and_question_guards(tmp_path, ids):
    home = tmp_path / "v1-concurrent"
    question = v1_home(home, ids)

    def opened(_):
        with PersonalStore(home, *ids, reserve_bytes=0) as store:
            return store.health()

    with ThreadPoolExecutor(2) as pool:
        assert all(
            v["schema_version"] == SCHEMA_VERSION and v["integrity_check"] == "ok" for v in pool.map(opened, range(2))
        )
    with PersonalStore(home, *ids, reserve_bytes=0) as store:
        for sql in (
            "UPDATE questions SET text='replacement' WHERE id=?",
            "DELETE FROM questions WHERE id=?",
            "UPDATE questions SET lifecycle='retired',retired_event_seq=1 WHERE id=?",
        ):
            with pytest.raises(PersonalError):
                with store.transaction() as conn:
                    conn.execute(sql, (question,))


def file_snapshot(home):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "directory" for p in home.iterdir()}


@pytest.mark.parametrize("case", ["unknown", "future", "identity"])
@pytest.mark.parametrize("uncheckpointed", [False, True])
def test_s0207_wal_refusal_preserves_all_files(tmp_path, ids, case, uncheckpointed):
    producer = tmp_path / "producer"
    if case == "identity":
        v1_home(producer, ids)
    else:
        producer.mkdir()
    conn = sqlite3.connect(producer / "personal.sqlite3")
    conn.execute("PRAGMA journal_mode=WAL")
    if case != "identity":
        conn.execute("CREATE TABLE sentinel(value)")
        conn.execute("INSERT INTO sentinel VALUES('keep')")
    conn.execute(f"PRAGMA user_version={99 if case == 'future' else 1 if case == 'identity' else 0}")
    conn.commit()
    home = producer
    if uncheckpointed:
        home = tmp_path / "missing-shm"
        home.mkdir()
        for name in ("personal.sqlite3", "personal.sqlite3-wal"):
            shutil.copyfile(producer / name, home / name)
    conn.close()
    before = file_snapshot(home)
    caller_ids = (new_id(), ids[1], ids[2]) if case == "identity" else ids
    with pytest.raises(PersonalError) as error:
        PersonalStore(home, *caller_ids, reserve_bytes=0)
    assert (
        error.value.code
        == {
            "unknown": ErrorCode.INVALID_SCHEMA,
            "future": ErrorCode.SCHEMA_TOO_NEW,
            "identity": ErrorCode.IDENTITY_MISMATCH,
        }[case]
    )
    assert file_snapshot(home) == before


def wal_task_clone(store, tmp_path):
    artifact = upload(store)
    tid, key, hashed = accepted_task(store, [artifact])
    home = tmp_path / "wal-clone"
    home.mkdir()
    for name in ("personal.sqlite3", "personal.sqlite3-wal"):
        shutil.copyfile(store.home / name, home / name)
    shutil.copytree(store.home / "blobs", home / "blobs")
    return home, tid, key, hashed, artifact


@pytest.mark.parametrize(
    "fault_point", [None, "preflight_copy_chunk", "preflight_snapshot_ready", "preflight_after_query"]
)
def test_s0207_wal_missing_shm_recovery_fault_cleanup(store, tmp_path, ids, fault_point):
    home, tid, key, hashed, artifact = wal_task_clone(store, tmp_path)
    before = file_snapshot(home)

    def fault(point):
        if point == fault_point:
            raise OSError("synthetic preflight IO failure")

    if fault_point:
        with pytest.raises(PersonalError) as error:
            PersonalStore(home, *ids, reserve_bytes=0, fault=fault)
        assert error.value.code == ErrorCode.STORAGE_IO
        assert file_snapshot(home) == before
    with PersonalStore(home, *ids, core_version_exists=lambda v: v == CORE_ID, reserve_bytes=0) as reopened:
        assert reopened.task(tid)["id"] == tid
        assert reopened.admit(ids[2], "admit", key, hashed)["task_id"] == tid
        assert reopened.read_artifact(artifact["id"])
        assert reopened.health()["integrity_check"] == "ok"
    assert not list(home.glob(".preflight-*"))


def test_s0207_preflight_scratch_budget_and_next_open(store, tmp_path, ids, monkeypatch):
    from spl.personal import database

    home, tid, _, _, _ = wal_task_clone(store, tmp_path)
    before = file_snapshot(home)
    with monkeypatch.context() as limited:
        limited.setattr(database.os, "fstatvfs", lambda fd: type("Space", (), {"f_bavail": 0, "f_frsize": 4096})())
        with pytest.raises(PersonalError) as error:
            PersonalStore(home, *ids, reserve_bytes=0)
        assert error.value.code == ErrorCode.STORAGE_RESERVE
    assert file_snapshot(home) == before
    with PersonalStore(home, *ids, reserve_bytes=0) as reopened:
        assert reopened.task(tid)["id"] == tid


def test_s0207_preflight_process_death_orphan_cleanup(store, tmp_path, ids):
    home, tid, _, _, _ = wal_task_clone(store, tmp_path)
    code = """import os,sys
from pathlib import Path
from spl.personal import PersonalStore
def fault(point):
 if point=='preflight_snapshot_ready': os._exit(78)
PersonalStore(Path(sys.argv[1]),*sys.argv[2:],reserve_bytes=0,fault=fault)
"""
    proc = subprocess.run([sys.executable, "-c", code, str(home), *ids], capture_output=True, timeout=8)
    assert proc.returncode == 78
    assert len(list(home.glob(".preflight-*"))) == 1
    with PersonalStore(home, *ids, reserve_bytes=0) as reopened:
        assert reopened.task(tid)["id"] == tid
    assert not list(home.glob(".preflight-*"))


def test_s0207_failed_same_process_open_keeps_active_writer_locked(store, ids):
    code = """import sqlite3,sys
c=sqlite3.connect(sys.argv[1],timeout=.05,isolation_level=None)
try:
 c.execute('BEGIN IMMEDIATE')
except sqlite3.OperationalError as e:
 assert 'locked' in str(e)
else:
 c.execute('ROLLBACK')
 raise AssertionError('active writer lost its lock')
finally:
 c.close()
"""
    with store.transaction() as conn:
        conn.execute("INSERT INTO drafts VALUES(?,1)", (new_id(),))
        for second_open in (False, True):
            if second_open:
                with pytest.raises(PersonalError) as error:
                    PersonalStore(store.home, *ids, reserve_bytes=0, busy_timeout_ms=20)
                assert error.value.code == ErrorCode.STORAGE_BUSY
            result = subprocess.run(
                [sys.executable, "-c", code, str(store.db_path)], capture_output=True, text=True, timeout=8
            )
            assert result.returncode == 0, result.stderr
    with PersonalStore(store.home, *ids, reserve_bytes=0) as reopened:
        assert reopened.health()["integrity_check"] == "ok"
