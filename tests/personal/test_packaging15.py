"""Stage15 lifecycle boundaries; no VM/Core/model execution."""

from __future__ import annotations
from spl.personal.migrations import SCHEMA_VERSION
import asyncio
from pathlib import Path
import socket
from types import SimpleNamespace
import pytest
from spl.personal import launcher


def test_busy_port_precedes_service_constructor(tmp_path, monkeypatch):
    calls = []
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    monkeypatch.chdir(home)
    monkeypatch.setattr(
        launcher,
        "LocalService",
        lambda *a, **k: calls.append("constructed") or SimpleNamespace(close=lambda: None, engine=None),
    )
    with socket.socket() as foreign:
        foreign.bind(("127.0.0.1", 0))
        foreign.listen()
        with pytest.raises(OSError):
            asyncio.run(launcher._run(home, foreign.getsockname()[1], 0, False))
        assert foreign.getsockname()[1] > 0
    assert calls == [], "busy port must refuse before compute-capable construction"


def test_unix_setup_failure_closes_created_service(tmp_path, monkeypatch):
    calls = []
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    monkeypatch.chdir(home)
    monkeypatch.setattr(
        launcher, "LocalService", lambda *a, **k: SimpleNamespace(close=lambda: calls.append("closed"), engine=None)
    )

    async def fail(*a, **k):
        raise OSError("fixture unix failure")

    monkeypatch.setattr(asyncio, "start_unix_server", fail)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with pytest.raises(OSError):
        asyncio.run(launcher._run(home, port, 0, False))
    assert calls == ["closed"]
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", port))


from spl.personal.deployment15 import Manager, Refusal, write, read, sha, composition, compatible, extract_wheel
import sqlite3
import zipfile
import os
from .test_local_control import local as local_fixture15, login


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("SPL_PERSONAL_HOST_ROOT", str(tmp_path / "host-authority"))
    monkeypatch.setenv("SPL_DAEMON_SECRET_BACKEND", "file")
    generator = local_fixture15.__wrapped__(tmp_path)
    try:
        yield next(generator)
    finally:
        try:
            next(generator)
        except StopIteration:
            pass


def test_http_diagnostics_reports_actual_installed_sdk_version(local):
    from importlib.metadata import version

    service, auth, _, app = local

    async def observe():
        client, headers = await login(app, auth)
        response = await client.get("/personal/v1/capabilities", headers=headers)
        assert response.status_code == 200
        value = (await response.get_json())["data"]
        assert value["version"] == version("splime")
        assert len(value["static_build"]) == 64 and value["storage_schema"] == SCHEMA_VERSION

    asyncio.run(observe())


def fixture_manager(tmp_path):
    m = Manager(tmp_path / "destination")
    m.home.mkdir(parents=True, mode=0o700)
    m.host.mkdir(mode=0o700)
    write(m.config_path, dict(format=15, uid=os.getuid(), destination=str(m.root), instance_id="a" * 32, port=18915))
    write(m.root / "CURRENT.json", dict(release="a" * 64))
    launcher.identity(m.home)
    return m


def test_composition_refuses_total_and_does_not_raise_caps():
    p = composition(cpu_millicores=2250, memory_bytes=3 << 30, processes=40)
    assert p["state"] == "refused" and p["required"]["cpu_millicores"] == 2900
    assert p["required"]["memory_bytes"] == 2944 << 20 and p["required"]["processes"] == 20
    assert p["available"]["cpu_millicores"] == 2250 and not p["authorizes_execution"]
    assert composition(cpu_millicores=3000, memory_bytes=3 << 30, processes=40)["state"] == "admissible"


@pytest.mark.parametrize("free,reason", [(None, "observation_unknown"), (1, "headroom_insufficient")])
def test_maintenance_refuses_unknown_or_low_memory_without_activation(tmp_path, monkeypatch, free, reason):
    import spl.personal.deployment15 as d

    m = fixture_manager(tmp_path)
    before = (m.root / "CURRENT.json").read_bytes()
    monkeypatch.setattr(d, "available_memory", lambda: free)
    with pytest.raises(Refusal, match=reason):
        m.maintenance_admission(lambda *a, **k: pytest.fail("no admission"))
    assert before == (m.root / "CURRENT.json").read_bytes()


def test_fifo_metadata_refuses_without_waiting_for_a_writer(tmp_path):
    import spl.personal.deployment15 as d
    import subprocess
    import sys

    fifo = tmp_path / "metadata.json"
    os.mkfifo(fifo, 0o600)
    code = "import runpy,sys;from pathlib import Path;n=runpy.run_path(sys.argv[1]);\ntry:n['read'](Path(sys.argv[2]))\nexcept n['Refusal']:sys.exit(0)\nsys.exit(2)"
    p = subprocess.run([sys.executable, "-I", "-B", "-c", code, d.__file__, str(fifo)], capture_output=True, timeout=2)
    assert p.returncode == 0, p.stderr


@pytest.mark.parametrize("name", ["../escape", "/tmp/escape", "a/../../escape", "a\\escape"])
def test_archive_traversal_refused(tmp_path, name):
    wheel = tmp_path / "bad.whl"
    with zipfile.ZipFile(wheel, "w") as z:
        z.writestr(name, b"x")
    with pytest.raises(Refusal):
        extract_wheel(wheel, tmp_path / "site")


def test_port_refusal_maintenance_before_service(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    write(home / "maintenance15.json", {})
    monkeypatch.setattr(launcher, "LocalService", lambda *a, **k: pytest.fail("must not construct"))
    with pytest.raises(RuntimeError, match="maintenance_pending"):
        asyncio.run(launcher._run(home, 18999, 0, False))


def test_foreign_destination_preserved(tmp_path):
    root = tmp_path / "foreign"
    root.mkdir(mode=0o700)
    (root / "user.txt").write_text("keep")
    with pytest.raises(Refusal, match="foreign_destination"):
        with Manager(root).operation("test"):
            pass
    assert (root / "user.txt").read_text() == "keep"


def test_busy_control_never_assumed_ended(tmp_path, monkeypatch):
    from spl.personal.deployment15 import locked

    m = fixture_manager(tmp_path)
    monkeypatch.setattr(m, "rpc", lambda _: (_ for _ in ()).throw(Refusal("control_unavailable")))
    with locked(m.home / "control.lock"):
        with pytest.raises(Refusal, match="control_unavailable"):
            with m.quiesce(lambda *a, **k: None):
                pytest.fail("not ended")
    assert (m.home / "maintenance15.json").exists()


def test_backup_wal_dual_store_opaque_sqlite_artifact_and_secret_exclusion(tmp_path):
    m = fixture_manager(tmp_path)
    for name in ["personal.sqlite3", "core/daemon.sqlite3"]:
        p = m.home / name
        p.parent.mkdir(exist_ok=True, mode=0o700)
        c = sqlite3.connect(p)
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("CREATE TABLE proof(value)")
        c.commit()
        c.execute("INSERT INTO proof VALUES('latest committed WAL')")
        c.execute("PRAGMA user_version=18")
        c.commit()
        # Keep a live read connection only: no service or owner process.
        if name.startswith("personal"):
            personal = c
        else:
            core = c
    artifact = m.home / "blobs" / "opaque"
    artifact.parent.mkdir(mode=0o700)
    with sqlite3.connect(artifact) as c:
        c.execute("CREATE TABLE original(value)")
    original = sha(artifact)
    (m.home / "daemon-secrets.json").write_text("CANARY_SECRET_NOT_FOR_BACKUP")
    derived = m.home / "context09/corpora/generation"
    derived.mkdir(parents=True, mode=0o700)
    (derived / "admin.key").write_text("XERJ_CANARY_SECRET")
    backup = tmp_path / "backup"
    result = m.backup(backup)
    try:
        assert result["state"] == "verified_backup"
        for name in ["personal.sqlite3", "core/daemon.sqlite3"]:
            with sqlite3.connect(backup / "home" / name) as c:
                assert c.execute("SELECT value FROM proof").fetchone()[0] == "latest committed WAL"
        assert sha(backup / "home/blobs/opaque") == original == sha(artifact)
        assert not (backup / "home/daemon-secrets.json").exists() and not (backup / "home/context09/corpora").exists()
        assert read(backup / "backup.json")["identity"] == read(m.home / "installation.json")
    finally:
        personal.close()
        core.close()


def test_future_schema_rejected_without_store_constructor_or_data_write(tmp_path):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    p = home / "personal.sqlite3"
    with sqlite3.connect(p) as c:
        c.execute("PRAGMA user_version=99")
    before = p.read_bytes()
    with pytest.raises(Refusal, match="data_schema_incompatible"):
        compatible(home, dict(schema=dict(min=18, max=18)))
    assert p.read_bytes() == before


def test_moved_source_cannot_recover_or_install(tmp_path):
    m = fixture_manager(tmp_path)
    v = read(m.config_path)
    v["moved_to"] = "/owned/new"
    write(m.config_path, v)
    for action in [m.config, m.stop, m.recover]:
        with pytest.raises(Refusal, match="installation_moved_source_retained"):
            action()


def test_unresolved_host_refuses_quiesce(tmp_path):
    m = fixture_manager(tmp_path)
    with sqlite3.connect(m.host / "host.sqlite3") as c:
        c.execute("CREATE TABLE authority(id,active)")
        c.execute("INSERT INTO authority VALUES(1,1)")
    with pytest.raises(Refusal, match="host_controller_end_unknown"):
        with m.quiesce(lambda *a, **k: None):
            pytest.fail("unknown cannot backup")


def test_restore_pending_never_boots_executor_or_replays_context(tmp_path, ids, monkeypatch):
    from spl.personal.local_service import LocalService
    from spl.personal.restore15 import archived
    from spl.personal.database import encode

    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    launcher.identity(home)
    marker = dict(state="rebind_required", context_ids=["b" * 36], runtime_ids=[], task_ids=[])
    write(home / "restore15.json", marker)
    write(home / "deployment15.json", dict(format=15, mode="parent_plus_mcp_and_control", strict_host_total=False))
    service = LocalService(home, ids, reserve_bytes=0)
    try:
        assert service.engine is None and not service.native_selected()
        assert service.host.lifecycle()["execution_enabled"] is False
        assert service.context.retrieval is None
        assert archived(home, "context", "b" * 36)
    finally:
        service.close()


def test_context_retention_ref_race_and_same_key_crash_recovery(store, tmp_path):
    from contextlib import nullcontext
    from spl.personal.context_retention15 import preview, remove, resume, deleted
    from spl.personal.database import encode
    from spl.personal import new_id, digest
    from spl.personal.model_catalog import ModelError

    target = "c" * 64
    path = store.home / "context09/corpora" / target
    path.mkdir(parents=True, mode=0o700)
    (path / "index").write_bytes(b"INDEX_BYTES")
    original = tmp_path / "source.txt"
    original.write_text("ORIGINAL")
    context = SimpleNamespace(
        store=store, retrieval=None, service=SimpleNamespace(models=SimpleNamespace(verification_io=nullcontext))
    )
    with store.transaction() as c:
        c.execute("INSERT INTO context09_corpora VALUES(?,?,?)", (target, 1, encode(dict(id=target))))
    p = preview(context, dict(kind="index", target=target))
    assert p["references"] == [] and p["physical_bytes"] == 11
    command = dict(operation_id=new_id(), preview_id=p["id"], preview_digest=p["digest"])
    # Real ordinary writer adds a retained consumer AFTER preview, before commit.
    with store.transaction() as c:
        c.execute("INSERT INTO contexts VALUES(?,?)", (digest(dict(index=target)), encode(dict(index=target))))
    with pytest.raises(ModelError, match="context_references_active"):
        remove(context, command)
    assert (path / "index").read_bytes() == b"INDEX_BYTES"
    # A different unused generation can be deleted, with a fault after durable
    # tombstone but before any IO. Same operation resumes to positive file END.
    target = "d" * 64
    path = store.home / "context09/corpora" / target
    path.mkdir(mode=0o700)
    (path / "index").write_bytes(b"OTHER_INDEX")
    with store.transaction() as c:
        c.execute("INSERT INTO context09_corpora VALUES(?,?,?)", (target, 1, encode(dict(id=target))))
    p = preview(context, dict(kind="index", target=target))
    command = dict(operation_id=new_id(), preview_id=p["id"], preview_digest=p["digest"])

    def fail(phase):
        if phase == "context15_delete_committed_before_io":
            raise OSError("fixture interruption")

    store.fault = fail
    with pytest.raises(Exception, match="storage_io"):
        remove(context, command)
    assert path.exists()
    with store.transaction() as c:
        assert deleted(c, "index", target)
    store.fault = lambda _: None
    result = resume(context, dict(operation_id=command["operation_id"]))
    assert result["state"] == "deleted" and result["budget_refund"] == 0 and not path.exists()
    assert remove(context, command) == result and original.read_text() == "ORIGINAL"


def test_archived_runtime_stop_never_touches_old_materialization(tmp_path):
    from spl.personal.inference import InferenceService
    from spl.personal import new_id

    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    op = new_id()
    write(home / "restore15.json", dict(state="rebound_execution_stopped", runtime_ids=[op]))
    value = object.__new__(InferenceService)
    value.store = SimpleNamespace(home=home)
    value._get = lambda *a, **k: pytest.fail("must not inspect or clean old owner")
    # addressed decorator needs owner registry; prove raw protected boundary.
    method = InferenceService._stop
    assert method.__wrapped__(value, op) is False


def test_restored_folder_grant_fenced_before_opening_original_path(store):
    from spl.personal.context_folders import FolderSources
    from spl.personal import new_id, PersonalError

    ref = dict(id=new_id(), revision=1)
    write(store.home / "restore15.json", dict(state="rebound_execution_stopped", folder_ids=[ref["id"]]))
    folders = FolderSources(SimpleNamespace(store=store, context=SimpleNamespace(host=None)))
    with pytest.raises(PersonalError, match="revoked"):
        folders._grant(ref)


def test_removed_catalogue_model_uses_retained_exact_pin_without_latest(store):
    from spl.personal.model_catalog import CatalogProvider
    from spl.personal.database import encode
    from spl.personal import new_id, digest

    p = CatalogProvider(store)
    entry = next(e for e in p.current()["entries"] if e["technical"] is not None)
    technical = entry["technical"]
    ident = technical["identity"]
    with store.transaction() as c:
        c.execute(
            "INSERT INTO model_installations VALUES(?,?,?,?,?,?,'verified',?)",
            (
                new_id(),
                technical["bundle_sha256"],
                ident["id"],
                ident["revision"],
                encode(entry),
                encode(technical),
                "2026-11-17T00:00:00Z",
            ),
        )
    original = p.current
    p.current = lambda: {**original(), "entries": []}
    resolved = p.resolve(entry["id"], entry["revision"], technical["settings"])
    assert resolved == entry and resolved["technical"] == technical
    retained = p.usable_entries()
    assert len(retained) == 1 and retained[0]["removed_from_catalog"] is True
