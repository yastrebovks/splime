import sqlite3
import pytest
from spl.personal import PersonalStore, PersonalError


@pytest.mark.parametrize("fail", ("inference_before_statement", "inference_after_statement", "inference_after_version"))
def test_step_migration(tmp_path, ids, fail):
    home = tmp_path/"data"
    with PersonalStore(home, *ids, reserve_bytes=0):
        pass
    path = home/"personal.sqlite3"
    with sqlite3.connect(path) as db:
        db.executescript("DROP TABLE skill_bindings; DROP TABLE skill_versions; DROP TABLE skill_commands; DROP TABLE inference_steps; PRAGMA user_version=31;")
    db.close()

    def fault(name):
        if name == fail:
            raise RuntimeError("power loss")

    with pytest.raises(RuntimeError, match="power loss"):
        PersonalStore(home, *ids, reserve_bytes=0, fault=fault)
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (31,)
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='inference_steps'").fetchall()
    db.close()
    for _ in range(2):
        with PersonalStore(home, *ids, reserve_bytes=0) as store, store.transaction() as db:
            assert db.execute("SELECT * FROM inference_steps").fetchall() == []
            from spl.personal.migrations import FLEET_DELETE_GUARD
            assert db.execute("PRAGMA user_version").fetchone()[0] == 35
            assert db.execute("SELECT * FROM skill_intents").fetchall() == []
            assert db.execute("SELECT sql FROM sqlite_master WHERE name='protect_fleet_delivery'").fetchone()[0] == FLEET_DELETE_GUARD
    with sqlite3.connect(path) as db:
        db.execute("ALTER TABLE inference_steps ADD COLUMN extra TEXT")
    db.close()
    with pytest.raises(PersonalError, match="invalid_schema"):
        PersonalStore(home, *ids, reserve_bytes=0)


@pytest.mark.parametrize(("version", "table", "insert"), [
    (30, "function_info_heads", "INSERT INTO function_info_heads VALUES ('unbound',1,1)"),
    (31, "inference_steps", "INSERT INTO inference_steps(authority,side,step,binding,phase) VALUES('x','origin','s','b','intent')"),
    (32, "skill_commands", "INSERT INTO skill_commands VALUES('old','f','{}')"),
])
def test_migration_never_adopts_preexisting_rows_from_future_schema(tmp_path, ids, version, table, insert):
    from contextlib import closing

    home = tmp_path / "data"
    with PersonalStore(home, *ids, reserve_bytes=0):
        pass
    path = home / "personal.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(f"PRAGMA user_version={version}")
        db.execute(insert)
        before = db.execute(f"SELECT * FROM {table}").fetchall()
    with pytest.raises(PersonalError, match="invalid_schema"):
        PersonalStore(home, *ids, reserve_bytes=0)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (version,)
        assert db.execute(f"SELECT * FROM {table}").fetchall() == before


def test_restart_only_replays_saved_rejection(tmp_path, ids):
    import json
    import subprocess
    import sys
    from spl.fleet import fingerprint
    home = tmp_path/"data"
    receipt = dict(run_id="run", attempt="attempt", reason="queue_full", ticket="ticket")
    with PersonalStore(home, *ids, reserve_bytes=0) as store, store.transaction() as db:
        db.execute("""INSERT INTO inference_steps(authority,side,step,binding,attempt,phase,terminal)
                      VALUES(?,'target','run','binding','attempt','ended',?)""",
                   (fingerprint("https://example.invalid"), json.dumps(receipt)))
    script = """
import sys, json
from types import SimpleNamespace
from spl.personal import PersonalStore
from spl.personal.fleet_inference import Receiver
from pathlib import Path
with PersonalStore(Path(sys.argv[1]), *sys.argv[2:], reserve_bytes=0) as store:
    wire = SimpleNamespace(authority="https://example.invalid", inference=lambda token,v,payload:[v,payload])
    result = Receiver(SimpleNamespace(store=store), wire, "test").reconcile(dict(run_id="run",attempt="attempt"))
    print(json.dumps(result))
"""
    output = subprocess.check_output([sys.executable, "-B", "-c", script, str(home), *ids], text=True)
    assert json.loads(output) == ["queue_refused", receipt]
