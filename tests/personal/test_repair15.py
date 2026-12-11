"""Exact-bundle repair and its failure boundaries; own metadata-only installs."""

from pathlib import Path
import os
import socket
import sqlite3
import pytest
from spl.personal import deployment15 as d
from .test_bundle15 import bundle15 as bundle15, variant, seed


def retained(m):
    return {name: d.database_digest(m.home / name) for name in ("personal.sqlite3", "core/daemon.sqlite3")}


def user_rows(m):
    with sqlite3.connect(m.home / "personal.sqlite3") as c:
        rows = {
            table: c.execute("SELECT * FROM " + table + " ORDER BY 1").fetchall()
            for table in ("drafts", "artifacts", "tasks", "action_ledger")
        }
    with sqlite3.connect(m.home / "core/daemon.sqlite3") as c:
        rows["Core_proof"] = c.execute("SELECT * FROM proof").fetchall()
    return rows


def test_install_foreign_port_refuses_before_staging(tmp_path, bundle15, monkeypatch):
    b, pin = bundle15
    m = d.Manager(tmp_path / "port")
    monkeypatch.setattr(m, "stage", lambda *a, **k: pytest.fail("port must precede expansion"))
    with socket.socket() as foreign:
        foreign.bind(("127.0.0.1", 0))
        foreign.listen()
        with pytest.raises(d.Refusal, match="local_port_unavailable"):
            m.install(b, pin, port=foreign.getsockname()[1])
        assert foreign.fileno() > 0
    assert not (m.root / "CURRENT.json").exists()


@pytest.mark.parametrize("damage", ["helper", "python", "pyvenv", "bootstrap", "shortcut"])
def test_same_pin_repairs_derived_code_preserving_data_and_lkg(tmp_path, bundle15, damage):
    b, pin = bundle15
    m = d.Manager(tmp_path / "repair")
    m.install(b, pin)
    seed(m)
    b2, pin2 = variant(tmp_path, b, repair_generation=2)
    m.install(b2, pin2)
    before = retained(m)
    lkg = d.read(m.root / "LKG.json")
    release = m.current()[1]
    target = {
        "helper": release / "bundle/native-carrier15.py",
        "python": release / "env/bin/python",
        "pyvenv": release / "env/pyvenv.cfg",
        "bootstrap": m.root / "bootstrap15.py",
        "shortcut": m.root / "SPLime Personal.app/Contents/MacOS/applet",
    }[damage]
    target.unlink()
    assert m.install(b2, pin2)["state"] == "installed"
    assert retained(m) == before and d.read(m.root / "LKG.json") == lkg
    m.verify_release(m.current()[1])
    m.probe(m.current()[1])
    assert target.exists()
    assert not (m.home / "maintenance15.json").exists()


def test_fake_interpreter_refused_before_execution(tmp_path, bundle15, monkeypatch):
    b, pin = bundle15
    m = d.Manager(tmp_path / "fake")
    m.install(b, pin)
    release = m.current()[1]
    python = release / "env/bin/python"
    python.unlink()
    python.symlink_to("/usr/bin/true")
    monkeypatch.setattr(d.subprocess, "run", lambda *a, **k: pytest.fail("untrusted interpreter executed"))
    with pytest.raises(d.Refusal, match="installed_python_invalid"):
        m.probe(release)


def test_corrupt_current_update_and_rollback_keep_valid_lkg(tmp_path, bundle15):
    b, pin = bundle15
    m = d.Manager(tmp_path / "rollback")
    m.install(b, pin)
    seed(m)
    b2, pin2 = variant(tmp_path, b, repair_generation=2)
    m.install(b2, pin2)
    before = retained(m)
    (m.current()[1] / "bundle/native-carrier15.py").write_bytes(b"corrupt current")
    assert m.rollback()["state"] == "rolled_back_code"
    assert m.current()[0] == pin and retained(m) == before
    assert d.read(m.root / "LKG.json")["release"] == pin
    m.install(b2, pin2)
    (m.current()[1] / "bundle/native-carrier15.py").unlink()
    b3 = tmp_path / "third"
    __import__("shutil").copytree(b, b3)
    os.chmod(b3, 0o700)
    manifest = d.read(b3 / "manifest.json")
    manifest["repair_generation"] = 3
    d.write(b3 / "manifest.json", manifest)
    pin3 = d.sha(b3 / "manifest.json")
    assert m.install(b3, pin3)["state"] == "installed"
    assert d.read(m.root / "LKG.json")["release"] == pin and retained(m) == before


@pytest.mark.parametrize("fault", ["stage_verified", "repair_quarantined"])
def test_quarantine_crash_exact_retry_preserves_evidence(tmp_path, bundle15, fault):
    b, pin = bundle15
    m = d.Manager(tmp_path / "interrupted")
    m.install(b, pin)
    seed(m)
    before = retained(m)
    (m.current()[1] / "env/bin/python").unlink()

    def fail(phase):
        if phase == fault:
            raise RuntimeError("repair_interrupted")

    m.fault = fail
    with pytest.raises(RuntimeError, match="repair_interrupted"):
        m.install(b, pin)
    assert bool(list((m.root / "releases").glob(".corrupt-" + pin + "-*"))) == (fault == "repair_quarantined")
    assert m.current()[1].exists() == (fault == "stage_verified") and retained(m) == before
    with pytest.raises((d.Refusal, OSError)):
        m.start()
    m.fault = lambda _: None
    assert m.install(b, pin)["state"] == "installed" and retained(m) == before


@pytest.mark.parametrize("failure", ["disk", "probe"])
def test_stage_failure_keeps_corrupt_release_bytes_and_exact_retry(tmp_path, bundle15, monkeypatch, failure):
    b, pin = bundle15
    m = d.Manager(tmp_path / "disk")
    m.install(b, pin)
    seed(m)
    before = retained(m)
    release = m.current()[1]
    (release / "env/bin/python").unlink()
    original = d.sha(release / "bundle/manifest.json")
    original_space = d.space

    def no_stage_space(path, needed):
        if needed >= 16 << 20:
            raise d.Refusal("disk_reserve_insufficient")
        return original_space(path, needed)

    original_probe = m.probe
    if failure == "disk":
        monkeypatch.setattr(d, "space", no_stage_space)
    else:
        monkeypatch.setattr(m, "probe", lambda _: (_ for _ in ()).throw(d.Refusal("installed_readiness_failed")))
    with pytest.raises(
        d.Refusal, match="disk_reserve_insufficient" if failure == "disk" else "installed_readiness_failed"
    ):
        m.install(b, pin)
    assert release.exists() and d.sha(release / "bundle/manifest.json") == original and retained(m) == before
    monkeypatch.setattr(d, "space", original_space)
    monkeypatch.setattr(m, "probe", original_probe)
    assert m.install(b, pin)["state"] == "installed" and retained(m) == before


def test_incoming_bundle_inside_repaired_release_is_staged_before_rename(tmp_path, bundle15):
    b, pin = bundle15
    m = d.Manager(tmp_path / "inside")
    m.install(b, pin)
    seed(m)
    before = retained(m)
    release = m.current()[1]
    (release / "env/bin/python").unlink()
    assert m.install(release / "bundle", pin)["state"] == "installed"
    assert retained(m) == before and list((m.root / "releases").glob(".corrupt-" + pin + "-*"))


def test_running_corrupt_helper_can_stop_via_captured_callable_and_repair(tmp_path, bundle15):
    b, pin = bundle15
    m = d.Manager(tmp_path / "running")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    m.install(b, pin, port=port)
    seed(m)
    before = user_rows(m)
    try:
        assert m.start()["status"] == "ok"
        release = m.current()[1]
        (release / "env/lib/python3.13/site-packages/spl/personal/launcher_ownership15.py").unlink()
        (release / "bundle/native-carrier15.py").unlink()
        assert m.install(b, pin)["state"] == "installed"
        # First service start legitimately migrates Core/initializes catalog
        # metadata. Retained user rows and canonical spending stay identical.
        assert user_rows(m) == before
        with d.locked(m.home / "control.lock"), d.locked(m.home / "controller11.lock"):
            pass
    finally:
        # Never kill/reclaim on unknown. Exact maintenance retry is diagnostic.
        try:
            m.stop()
        except (d.Refusal, OSError):
            pass


@pytest.mark.parametrize("database", ["personal.sqlite3", "core/daemon.sqlite3"])
@pytest.mark.parametrize("damaged", [False, True])
def test_incompatible_database_install_refuses_before_fastpath_or_repair(tmp_path, bundle15, database, damaged):
    b, pin = bundle15
    m = d.Manager(tmp_path / "schema")
    m.install(b, pin)
    seed(m)
    release = m.current()[1]
    if damaged:
        (release / "env/bin/python").unlink()
    with sqlite3.connect(m.home / database) as c:
        c.execute("PRAGMA user_version=99")
    before = {
        str(p.relative_to(m.root)): d.sha(p)
        for p in m.root.rglob("*")
        if p.is_file() and not p.is_symlink() and "operations" not in p.parts
    }
    with pytest.raises(d.Refusal, match="data_schema_incompatible"):
        m.install(b, pin)
    after = {
        str(p.relative_to(m.root)): d.sha(p)
        for p in m.root.rglob("*")
        if p.is_file() and not p.is_symlink() and "operations" not in p.parts
    }
    assert after == before and not list((m.root / "releases").glob(".corrupt-*"))
    assert (release / "env/bin/python").exists() == (not damaged)


def test_existing_home_symlink_refuses_before_schema_or_temp_access(tmp_path, bundle15, monkeypatch):
    b, pin = bundle15
    m = d.Manager(tmp_path / "symlink")
    m.install(b, pin)
    seed(m)
    foreign = tmp_path / "foreign-home"
    m.home.rename(foreign)
    m.home.symlink_to(foreign, target_is_directory=True)
    before = {p.name for p in foreign.parent.iterdir()}
    monkeypatch.setattr(d, "schema", lambda *a, **k: pytest.fail("foreign DB inspected"))
    with pytest.raises(d.Refusal, match="path_denied"):
        m.install(b, pin)
    assert {p.name for p in foreign.parent.iterdir()} == before
    assert not (foreign / "maintenance15.json").exists()
