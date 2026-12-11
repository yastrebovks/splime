"""Real C3 file DB -> schema11; controlled failure, no product actual home."""

from pathlib import Path
import json
import sys
import subprocess
import sqlite3
import hashlib
import zipfile
import pytest
from spl.personal import PersonalStore, PersonalError, ErrorCode
from spl.personal.migrations import SCHEMA_VERSION

FIXTURES = Path(__file__).parent / "fixtures"


def old_home(tmp_path):
    home = tmp_path / "legacy"
    home.mkdir(mode=0o700)
    raw = (FIXTURES / "legacy_schedule.sql").read_bytes()
    provenance = json.loads((FIXTURES / "historical-schedule10-provenance.json").read_text())
    assert hashlib.sha256(raw).hexdigest() == provenance["fixture_sha256"]
    assert (
        hashlib.sha256((FIXTURES / provenance["producer_file"]).read_bytes()).hexdigest()
        == provenance["producer_sha256"]
    )
    with sqlite3.connect(home / "personal.sqlite3") as c:
        c.executescript(raw.decode())
    (home / "personal.sqlite3").chmod(0o600)
    return home, json.loads((FIXTURES / "legacy_schedule_expected.json").read_text())


@pytest.mark.parametrize("fault", [False, True])
def test_existing_history_and_migration_rollback(tmp_path, fault):
    home, old = old_home(tmp_path)
    if fault:

        def stop(name):
            if name == "schedule10_migration_statement":
                raise RuntimeError("CONTROLLED migration stop")

        with pytest.raises(RuntimeError):
            PersonalStore(home, *old["ids"], core_version_exists=lambda _: True, reserve_bytes=0, fault=stop)
        with sqlite3.connect(home / "personal.sqlite3") as c:
            assert (
                c.execute("PRAGMA user_version").fetchone()[0] == 10
                and c.execute("SELECT count(*) FROM occurrences").fetchone()[0] == 1
            )
            assert c.execute("SELECT count(*) FROM sqlite_master WHERE name='occurrences10_legacy'").fetchone()[0] == 0
    with PersonalStore(home, *old["ids"], core_version_exists=lambda _: True, reserve_bytes=0) as s:
        assert (
            s.health()["schema_version"] == SCHEMA_VERSION
            and s.health()["integrity_check"] == "ok"
            and s.task(old["task"]["id"]) == old["task"]
        )
        assert (
            s.schedule(old["schedule"]["id"])["authorization_template_ref"]
            == old["schedule"]["authorization_template_ref"]
        )
        with s.transaction() as c:
            assert dict(c.execute("SELECT * FROM occurrences").fetchone()) == old["occurrence"]
    archive = FIXTURES / "historical-schema10.zip"
    provenance = json.loads((FIXTURES / "historical-schema10-provenance.json").read_text())
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == provenance["archive_sha256"]
    with zipfile.ZipFile(archive) as frozen:
        assert set(frozen.namelist()) == set(provenance["payload"])
        assert all(
            hashlib.sha256(frozen.read(name)).hexdigest() == expected
            for name, expected in provenance["payload"].items()
        )
    before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in home.iterdir() if p.is_file()}
    code = """import sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from spl.personal import PersonalStore,PersonalError,ErrorCode
import spl.personal.database as database
from spl.personal.migrations import SCHEMA_VERSION
assert SCHEMA_VERSION==10
assert '.zip/' in database.__file__,database.__file__
try:PersonalStore(Path(sys.argv[2]),*sys.argv[3:6],reserve_bytes=0)
except PersonalError as e:
 assert e.code==ErrorCode.SCHEMA_TOO_NEW
 print('genuine predecessor refused current database')
else:raise AssertionError('historical reader accepted a future schema')
"""
    child = subprocess.run(
        [sys.executable, "-I", "-B", "-c", code, str(archive), str(home), *old["ids"]], capture_output=True, timeout=10
    )
    assert child.returncode == 0 and b"genuine predecessor refused" in child.stdout, child.stderr.decode()
    assert {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in home.iterdir() if p.is_file()} == before
