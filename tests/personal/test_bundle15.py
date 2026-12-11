"""New15 offline install flows against exact shipped bundle, no VM/model work."""

from pathlib import Path
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import pytest
from spl.personal.deployment15 import Manager, Refusal, read, write, sha, verify_bundle
from spl.personal import PersonalStore, new_id
from spl.personal.launcher import identity


@pytest.fixture
def bundle15():
    path = os.environ.get("SPL_TEST_BUNDLE15")
    if not path:
        pytest.skip("explicit own bundle required")
    b = Path(path).absolute()
    return b, sha(b / "manifest.json")


def variant(tmp_path, bundle, **fields):
    p = tmp_path / "variant"
    shutil.copytree(bundle, p)
    os.chmod(p, 0o700)
    value = read(p / "manifest.json")
    value.update(fields)
    write(p / "manifest.json", value)
    return p, sha(p / "manifest.json")


def seed(m):
    ids = identity(m.home)
    with PersonalStore(m.home, *ids, core_version_exists=lambda _: True, reserve_bytes=0) as s:
        draft = dict(
            id=new_id(),
            installation_id=ids[0],
            project_id=ids[1],
            owner_id=ids[2],
            revision=1,
            payload=dict(kind="freeform", text="Retained stage15 fixture", input_refs=[]),
            lineage=None,
            launch_summary_digest=None,
        )
        s.save_draft(draft, expected_revision=0)
        s.upload(
            io.BytesIO(b"EXACT_RETAINED_BYTES"),
            sha256=__import__("hashlib").sha256(b"EXACT_RETAINED_BYTES").hexdigest(),
            size=20,
            media_type="text/plain",
        )
    core = m.home / "core"
    core.mkdir(exist_ok=True, mode=0o700)
    with sqlite3.connect(core / "daemon.sqlite3") as c:
        c.execute("CREATE TABLE IF NOT EXISTS proof(value)")
        c.execute("INSERT INTO proof VALUES('Core registry retained')")
    return ids, draft["id"]


def test_first_repeat_update_compatible_rollback_retain_data(tmp_path, bundle15):
    b, pin = bundle15
    m = Manager(tmp_path / "owned")
    assert m.install(b, pin)["state"] == "installed"
    assert m.install(b, pin)["state"] == "already_installed"
    ids, did = seed(m)
    before = (m.home / "personal.sqlite3").read_bytes()
    b2, pin2 = variant(tmp_path, b, release_note="new software fixture generation")
    assert m.install(b2, pin2)["state"] == "installed" and m.current()[0] == pin2
    # New data after update must survive a code-only rollback.
    with sqlite3.connect(m.home / "personal.sqlite3") as c:
        c.execute("CREATE TABLE stage15_new_data(value)")
        c.execute("INSERT INTO stage15_new_data VALUES('post update')")
    assert m.rollback()["state"] == "rolled_back_code" and m.current()[0] == pin
    with sqlite3.connect(m.home / "personal.sqlite3") as c:
        assert c.execute("SELECT value FROM stage15_new_data").fetchone()[0] == "post update"
    assert m.uninstall()["state"] == "uninstalled_data_retained"
    assert (m.home / "personal.sqlite3").exists() and read(m.home / "installation.json")["installation_id"] == ids[0]
    assert m.install(b, pin)["state"] == "installed"
    with sqlite3.connect(m.home / "personal.sqlite3") as c:
        assert c.execute("SELECT id FROM drafts").fetchone()[0] == did


@pytest.mark.parametrize("fault", ["staged", "quiesced", "backed_up", "activation_pending", "activated"])
def test_interrupted_update_keeps_recoverable_current(tmp_path, bundle15, fault):
    b, pin = bundle15
    m = Manager(tmp_path / "owned")
    m.install(b, pin)
    seed(m)
    b2, pin2 = variant(tmp_path, b, release_note="interruption fixture")

    def fail(phase):
        if phase == fault:
            raise RuntimeError("injected_stage15_interruption")

    m.fault = fail
    with pytest.raises(RuntimeError, match="injected_stage15_interruption"):
        m.install(b2, pin2)
    assert m.current()[0] in {pin, pin2}
    m.fault = lambda _: None
    assert m.recover()["state"] == "recovered"
    assert not (m.home / "maintenance15.json").exists()
    with sqlite3.connect(m.home / "personal.sqlite3") as c:
        assert c.execute("SELECT count(*) FROM drafts").fetchone()[0] == 1


def test_restore_move_partial_crash_same_backup_resume_rebind(tmp_path, bundle15):
    b, pin = bundle15
    src = Manager(tmp_path / "source")
    src.install(b, pin)
    ids, did = seed(src)
    backed = src.backup(tmp_path / "backup")
    dst = Manager(tmp_path / "restored")
    counter = [0]

    def fail(phase):
        if phase == "restore_file_copied":
            counter[0] += 1
            if counter[0] == 1:
                raise RuntimeError("restore_interrupted")

    dst.fault = fail
    with pytest.raises(RuntimeError, match="restore_interrupted"):
        dst.restore(Path(backed["path"]), backed["digest"], bundle=b, bundle_digest=pin, source=src.root)
    assert read(dst.home / "restore15.json")["state"] == "copying"
    with pytest.raises(Refusal, match="restore_incomplete_resume_exact_backup"):
        dst.recover()
    with pytest.raises(Refusal, match="installation_moved_source_retained"):
        src.start()
    dst.fault = lambda _: None
    assert (
        dst.restore(Path(backed["path"]), backed["digest"], bundle=b, bundle_digest=pin, source=src.root)["state"]
        == "restored_rebind_required"
    )
    assert read(dst.home / "installation.json")["installation_id"] == ids[0]
    assert dst.config()["instance_id"] != read(src.config_path)["instance_id"]
    assert not (dst.host / "host.sqlite3").exists()
    assert dst.rebind()["state"] == "rebound_execution_stopped"
    with sqlite3.connect(dst.home / "personal.sqlite3") as c:
        assert c.execute("SELECT id FROM drafts").fetchone()[0] == did
    assert (src.home / "personal.sqlite3").exists() and (src.home / "moved15.json").exists()


def test_stale_backup_refuses_new_data_replay_and_preserves_source(tmp_path, bundle15):
    b, pin = bundle15
    src = Manager(tmp_path / "source")
    src.install(b, pin)
    seed(src)
    backed = src.backup(tmp_path / "backup")
    with sqlite3.connect(src.home / "personal.sqlite3") as c:
        c.execute("CREATE TABLE after_backup(value)")
        c.execute("INSERT INTO after_backup VALUES('new data')")
    dst = Manager(tmp_path / "destination")
    with pytest.raises(Refusal, match="backup_source_advanced_reconciliation_required"):
        dst.restore(Path(backed["path"]), backed["digest"], bundle=b, bundle_digest=pin, source=src.root)
    assert not (src.home / "moved15.json").exists()
    with sqlite3.connect(src.home / "personal.sqlite3") as c:
        assert c.execute("SELECT value FROM after_backup").fetchone()[0] == "new data"
    assert src.recover()["state"] == "recovered"


def test_wrong_platform_corrupt_missing_bundle_refuses_before_activation(tmp_path, bundle15):
    b, pin = bundle15
    bad, wrong = variant(tmp_path, b, platform=["linux", "x86_64"])
    with pytest.raises(Refusal, match="platform_runtime_incompatible"):
        Manager(tmp_path / "wrong-platform").install(bad, wrong)
    m = read(bad / "manifest.json")
    m["platform"] = read(b / "manifest.json")["platform"]
    write(bad / "manifest.json", m)
    new_pin = sha(bad / "manifest.json")
    wheel = bad / m["wheels"][0]
    wheel.write_bytes(b"corrupt")
    with pytest.raises(Refusal, match="bundle_component_corrupt"):
        Manager(tmp_path / "corrupt").install(bad, new_pin)
    wheel.unlink()
    with pytest.raises(Refusal, match="bundle_component_missing_or_extra"):
        Manager(tmp_path / "missing").install(bad, new_pin)


def test_sdk_only_import_has_no_runtime_network_or_home_side_effects(tmp_path):
    code = "import sys;sys.addaudithook(lambda e,a: (_ for _ in ()).throw(RuntimeError('forbidden:'+e)) if e in {'socket.connect','subprocess.Popen','os.mkdir'} else None);import spl,json;from spl.core.json_contract import dumps;assert json.loads(dumps({'x':1}))=={'x':1};print(spl.__file__)"
    p = subprocess.run([sys.executable, "-I", "-B", "-c", code], cwd=tmp_path, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    assert "site-packages" in p.stdout


def test_stable_native_carrier_survives_interrupted_update(tmp_path, bundle15):
    b, pin = bundle15
    m = Manager(tmp_path / "stable")
    m.install(b, pin)
    seed(m)
    app = m.root / "SPLime Personal.app"
    before = {str(p.relative_to(app)): sha(p) for p in app.rglob("*") if p.is_file()}
    inode = app.stat().st_ino
    assert read(app / "Contents/Info.json")["carrier_format"] == 15
    b2, pin2 = variant(tmp_path, b, release_note="stable carrier interruption")

    def fail(phase):
        if phase == "shortcut_bootstrap_published":
            raise RuntimeError("carrier_update_interrupted")

    m.fault = fail
    with pytest.raises(RuntimeError, match="carrier_update_interrupted"):
        m.install(b2, pin2)
    assert app.stat().st_ino == inode
    assert before == {str(p.relative_to(app)): sha(p) for p in app.rglob("*") if p.is_file()}
    assert (m.root / "bootstrap15.py").exists() and m.current()[0] == pin2
    m.fault = lambda _: None
    assert m.recover()["state"] == "recovered"
    assert app.stat().st_ino == inode


def test_support_output_is_allowlisted_and_excludes_canaries(tmp_path, bundle15):
    b, pin = bundle15
    m = Manager(tmp_path / "support")
    m.install(b, pin)
    seed(m)
    (m.home / "daemon-secrets.json").write_text("PROVIDER_SECRET_CANARY_15")
    (m.home / "worker.log").write_text("REQUEST_TEXT_CANARY_15")
    target = m.root / "support.json"
    result = m.support(target)
    text = target.read_text()
    assert result["state"] == "support_written"
    assert "CANARY" not in text
    assert "REQUEST_TEXT" not in text and "PROVIDER_SECRET" not in text and "Retained stage15 fixture" not in text
    value = read(target)
    assert value["content_policy"] == "allowlisted_counts_and_pins_only" and value["execution_consent"] is False
