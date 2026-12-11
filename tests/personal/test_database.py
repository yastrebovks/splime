from __future__ import annotations

import hashlib
import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

from spl.personal import ErrorCode, PersonalError, PersonalStore
from spl.personal.migrations import SCHEMA_VERSION


def test_fresh_supported_empty_upgrade_repeat_health(tmp_path, ids):
    home = tmp_path / "personal"
    home.mkdir()
    sqlite3.connect(home / "personal.sqlite3").close()  # only supported predecessor: empty version0
    for _ in range(2):
        with PersonalStore(home, *ids, reserve_bytes=0) as store:
            assert store.health() == {
                "schema_version": SCHEMA_VERSION,
                "journal_mode": "wal",
                "foreign_keys": 1,
                "synchronous": 2,
                "foreign_key_check": [],
                "integrity_check": "ok",
            }
    assert not (home / "daemon.sqlite3").exists()


def test_two_concurrent_opens(tmp_path, ids):
    def opened(_):
        with PersonalStore(tmp_path / "shared", *ids, reserve_bytes=0) as store:
            return store.health()

    with ThreadPoolExecutor(2) as pool:
        assert all(x["integrity_check"] == "ok" for x in pool.map(opened, range(2)))


def test_checkpoint_unlinks_opened_wal_before_preflight_stat(tmp_path, ids, monkeypatch):
    import os
    from spl.personal import database

    home = tmp_path / "checkpoint-race"
    first = PersonalStore(home, *ids, reserve_bytes=0)
    assert (home / "personal.sqlite3-wal").stat().st_size > 0
    opened = os.open
    checkpoints = []

    def checkpoint(path, flags, *args, **kwargs):
        fd = opened(path, flags, *args, **kwargs)
        if path == "personal.sqlite3-wal" and not checkpoints:
            checkpoints.append(fd)
            # Real SQLite checkpoint/unlink, exactly after the other opener
            # acquired a descriptor. No sleeps, repeated trials or fake stat.
            first.close()
            assert os.fstat(fd).st_nlink == 0
        return fd

    monkeypatch.setattr(database.os, "open", checkpoint)
    try:
        with PersonalStore(home, *ids, reserve_bytes=0) as second:
            assert second.health()["integrity_check"] == "ok"
        assert len(checkpoints) == 1
        assert not list(home.glob(".preflight-*"))
    finally:
        first.close()


def test_interrupted_migration_transaction(tmp_path, ids):
    def fail(point):
        if point == "migration_before_version":
            raise RuntimeError("injected")

    with pytest.raises(RuntimeError):
        PersonalStore(tmp_path / "broken", *ids, fault=fail, reserve_bytes=0)
    conn = sqlite3.connect(tmp_path / "broken/personal.sqlite3")
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0] == 0
    conn.close()
    with PersonalStore(tmp_path / "broken", *ids, reserve_bytes=0) as store:
        assert store.health()["schema_version"] == SCHEMA_VERSION


def test_real_process_death_during_migration(tmp_path, ids):
    home = tmp_path / "killed"
    code = """import os,sys
from pathlib import Path
from spl.personal import PersonalStore
def fault(p):
 if p=='migration_before_version': os._exit(77)
PersonalStore(Path(sys.argv[1]),*sys.argv[2:],fault=fault,reserve_bytes=0)
"""
    proc = subprocess.run([sys.executable, "-c", code, str(home), *ids], capture_output=True)
    assert proc.returncode == 77
    with PersonalStore(home, *ids, reserve_bytes=0) as store:
        assert store.health()["integrity_check"] == "ok"


def test_future_version_refusal_byte_preservation(tmp_path, ids):
    home = tmp_path / "future"
    home.mkdir()
    db = home / "personal.sqlite3"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE future(x)")
    conn.execute(f"PRAGMA user_version={SCHEMA_VERSION + 1}")
    conn.commit()
    conn.close()
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    with pytest.raises(PersonalError) as exc:
        PersonalStore(home, *ids, reserve_bytes=0)
    assert exc.value.code == ErrorCode.SCHEMA_TOO_NEW
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before
    assert sorted(p.name for p in home.iterdir()) == ["personal.sqlite3"]


def test_busy_bounded_and_constraint_rollback(store, ids):
    with store.transaction() as conn:
        with pytest.raises(PersonalError) as exc:
            PersonalStore(store.home, *ids, reserve_bytes=0, busy_timeout_ms=20)
        assert exc.value.code == ErrorCode.STORAGE_BUSY
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    with pytest.raises(PersonalError):
        with store.transaction() as conn:
            conn.execute("INSERT INTO drafts VALUES('fake',1)")
            conn.execute("INSERT INTO grants VALUES('fake','missing','{}')")
    with store.transaction() as conn:
        assert conn.execute("SELECT count(*) FROM drafts").fetchone()[0] == 0


def test_identity_and_link_guards(store, ids, tmp_path):
    with pytest.raises(PersonalError) as exc:
        PersonalStore(store.home, ids[1], ids[0], ids[2], reserve_bytes=0)
    assert exc.value.code == ErrorCode.IDENTITY_MISMATCH
    alias = tmp_path / "alias"
    alias.symlink_to(store.home, target_is_directory=True)
    with pytest.raises(PersonalError):
        PersonalStore(alias, *ids, reserve_bytes=0)
    other = tmp_path / "hardlink"
    other.mkdir()
    os.link(store.db_path, other / "personal.sqlite3")
    with pytest.raises(PersonalError):
        PersonalStore(other, *ids, reserve_bytes=0)


def test_real_sqlite_full_rolls_back_no_ack(store):
    # Real SQLite SQLITE_FULL, no host disk filling. Separate from I/O fault hooks.
    with store.transaction() as conn:
        count = conn.execute("PRAGMA page_count").fetchone()[0]
        conn.execute(f"PRAGMA max_page_count={count}")
    with pytest.raises(PersonalError) as exc:
        with store.transaction() as conn:
            conn.execute("INSERT INTO drafts VALUES('full',1)")
            conn.execute("INSERT INTO draft_versions VALUES('full',1,?)", ('{"x":"' + "x" * 200000 + '"}',))
    assert exc.value.code == ErrorCode.STORAGE_IO
    with store.transaction() as conn:
        assert conn.execute("SELECT count(*) FROM drafts").fetchone()[0] == 0
    assert store.health()["integrity_check"] == "ok"


def test_import_no_files_threads_processes(tmp_path):
    # Patch effects after startup; importing SDK+Personal must not invoke them.
    code = """import os,threading,subprocess,sqlite3,pathlib
def denied(*a,**k): raise AssertionError('import side effect')
os.mkdir=denied
threading.Thread.start=denied
subprocess.Popen=denied
sqlite3.connect=denied
import spl
import spl.personal
"""
    result = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("point", [None, "workload_migration_statement", "workload_migration_before_version"])
def test_workload_history_upgrade_preserves_exact_records_and_rolls_back(tmp_path, ids, point):
    home = tmp_path / "workload28"
    with PersonalStore(home, *ids, reserve_bytes=0):
        pass
    db = home / "personal.sqlite3"
    conn = sqlite3.connect(db)
    # Construct an actual historical schema28, without later analytics objects.
    for kind, name in conn.execute(
        "SELECT type,name FROM sqlite_master WHERE name LIKE 'telemetry_%' AND type IN ('trigger','table') ORDER BY type DESC"
    ).fetchall():
        conn.execute("DROP " + kind + " " + name)
    body = '{"state":"budget_steps","end_confirmed":true,"input":"a\\r\\nb\\n"}'
    for table in ("chats", "agent_runs"):
        conn.execute("DROP TABLE " + table)
        conn.execute(
            "CREATE TABLE "
            + table
            + "(id TEXT PRIMARY KEY,body TEXT NOT NULL CHECK(json_valid(body) AND length(CAST(body AS BLOB))<=5242880))"
        )
        conn.execute("INSERT INTO " + table + " VALUES(?,?)", ("saved", body))
    conn.execute("PRAGMA user_version=28")
    conn.commit()
    conn.close()
    if point:

        def fault(at):
            if at == point:
                raise RuntimeError("interrupted workload migration")

        with pytest.raises(RuntimeError):
            PersonalStore(home, *ids, reserve_bytes=0, fault=fault)
        conn = sqlite3.connect(db)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 28
        assert conn.execute("SELECT body FROM agent_runs").fetchone()[0] == body
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name IN ('chats29','agent_runs29')").fetchall()
        conn.close()
    with PersonalStore(home, *ids, reserve_bytes=0) as store:
        assert store.health()["schema_version"] == SCHEMA_VERSION
        with store.transaction() as conn:
            for table in ("chats", "agent_runs"):
                assert conn.execute("SELECT body FROM " + table + " WHERE id=?", ("saved",)).fetchone()[0] == body
                with pytest.raises(sqlite3.IntegrityError):
                    conn.execute("INSERT INTO " + table + " VALUES(?,?)", ("invalid", "{broken"))


@pytest.mark.parametrize("point", ["telemetry_migration_statement", "telemetry_migration_before_version"])
def test_telemetry_upgrade_atomicity_keeps_primary_work(tmp_path, ids, point):
    home = tmp_path / "telemetry29"
    with PersonalStore(home, *ids, reserve_bytes=0):
        pass
    db = home / "personal.sqlite3"
    connection = sqlite3.connect(db)
    for kind, name in connection.execute(
        "SELECT type,name FROM sqlite_master WHERE name LIKE 'telemetry_%' AND type IN ('trigger','table') ORDER BY type DESC"
    ).fetchall():
        connection.execute("DROP " + kind + " " + name)
    primary = '{"state":"succeeded","private":"PRIMARY-CANARY"}'
    connection.execute("INSERT INTO agent_runs VALUES(?,?)", ("unchanged", primary))
    connection.execute("PRAGMA user_version=29")
    connection.commit()
    connection.close()

    def fault(at):
        if at == point:
            raise RuntimeError("analytics migration interrupted")

    with pytest.raises(RuntimeError, match="analytics migration interrupted"):
        PersonalStore(home, *ids, reserve_bytes=0, fault=fault)
    connection = sqlite3.connect(db)
    assert connection.execute("PRAGMA user_version").fetchone()[0] == 29
    assert not connection.execute("SELECT name FROM sqlite_master WHERE name LIKE 'telemetry_%'").fetchall()
    assert connection.execute("SELECT body FROM agent_runs").fetchone()[0] == primary
    connection.close()
    with PersonalStore(home, *ids, reserve_bytes=0) as store:
        assert store.health()["schema_version"] == SCHEMA_VERSION
        with store.transaction() as connection:
            assert connection.execute("SELECT body FROM agent_runs").fetchone()[0] == primary
            assert connection.execute("SELECT count(*) FROM telemetry_outbox").fetchone()[0] == 0
