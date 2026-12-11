"""Managed Core writers: metadata/file effects only; no workload execution."""

from pathlib import Path
from contextlib import closing
import json
import os
import select
import sqlite3
import subprocess
import sys
import threading
from types import SimpleNamespace
import pytest
from spl.personal.deployment15 import (
    Manager,
    Refusal,
    ManagedCoreBoundaryError,
    write,
    read,
    database_digest,
    core_maintenance15,
)
from spl.daemon.store import RegistryStore
from spl.daemon.lifecycle import LifecycleController
from spl.daemon.server import DaemonRuntime
from spl.daemon_client import Client

if __package__:
    from .environment_helper94 import HelperEnvironmentManager
else:
    from environment_helper94 import HelperEnvironmentManager

YAML = "- !DFunction\n  name: local_constant\n  inputs: []\n  outputs:\n  - name: default\n    type: int\n  body: return 17\n"


def manager(path):
    m = Manager(path.resolve())
    m.home.mkdir(parents=True, mode=0o700)
    m.host.mkdir(mode=0o700)
    write(m.config_path, dict(format=15, uid=os.getuid(), destination=str(m.root), instance_id="f" * 32, port=18925))
    write(m.home / "deployment15.json", dict(format=15))
    return m


def client(store):
    runtime = object.__new__(DaemonRuntime)
    runtime.store = store
    runtime.lifecycle = LifecycleController(None)
    c = object.__new__(Client)

    def invoke(method, url, body):
        assert (method, url) == ("POST", "/envs")
        return runtime.register_env(body["name"], body.get("python"))

    c._json_request = invoke
    return c


def register_object(store, name="metadata", **kw):
    store._storage.managed_no_interpreter_probes = True
    return store.register_object(name, entrypoint="local_constant", env="test", yaml_text=YAML, **kw)


def test_public_client_quiesce_and_old_new_moved_handles(tmp_path):
    m = manager(tmp_path / "source")
    s = RegistryStore(m.home / "core")
    c = client(s)
    c.register_env("test", sys.executable)
    before = database_digest(s.db_path)
    with m.quiesce(lambda *a, **k: None):
        with pytest.raises(ManagedCoreBoundaryError, match="maintenance"):
            c.register_env("during", sys.executable)
        assert database_digest(s.db_path) == before
        write(m.home / "moved15.json", dict(destination=str(tmp_path / "dest"), backup_digest="a" * 64))
        config = read(m.config_path)
        config["moved_to"] = str(tmp_path / "dest")
        write(m.config_path, config)
        with pytest.raises(ManagedCoreBoundaryError, match="source_moved"):
            c.register_env("old", sys.executable)
        with pytest.raises(ManagedCoreBoundaryError, match="source_moved"):
            RegistryStore(m.home / "core")
        s.close()  # END remains available while ordinary access is fenced.
    assert database_digest(m.home / "core/daemon.sqlite3") == before


def test_file_and_DB_producer_refuses_before_partial_effects(tmp_path):
    m = manager(tmp_path / "source")
    with RegistryStore(m.home / "core") as s:
        s.register_env("test", sys.executable)
        registered = register_object(s)
        files = {str(p.relative_to(s.home)): p.read_bytes() for p in s.objects_dir.rglob("*") if p.is_file()}
        before = database_digest(s.db_path)
        with m.quiesce(lambda *a, **k: None):
            with pytest.raises(ManagedCoreBoundaryError):
                register_object(s, "refused")
            with pytest.raises(ManagedCoreBoundaryError):
                s.create_run("metadata", args=[], kwargs={})
            with pytest.raises(ManagedCoreBoundaryError):
                s.secret_store.put("own-canary", "synthetic")
            assert files == {
                str(p.relative_to(s.home)): p.read_bytes() for p in s.objects_dir.rglob("*") if p.is_file()
            }
            assert database_digest(s.db_path) == before
            assert not list(s.runs_dir.iterdir()) and not (s.home / "daemon-secrets.json").exists()
        assert registered["version_id"]


CHILD = """import sys,json
from pathlib import Path
from spl.daemon.store import RegistryStore
s=RegistryStore(Path(sys.argv[1]));s._storage.managed_no_interpreter_probes=True
def accepted():
 print('ADMITTED',flush=True)
 assert sys.stdin.readline().strip()=='FINISH'
try:
 value=s.register_object('accepted',entrypoint='local_constant',env='test',yaml_text=sys.argv[2],remote_signature_cache_writer=accepted)
 print(json.dumps(value),flush=True)
finally:s.close()
"""


def test_interprocess_accepted_writer_finishes_DB_and_file_before_snapshot(tmp_path):
    m = manager(tmp_path / "source")
    with RegistryStore(m.home / "core") as s:
        s.register_env("test", sys.executable)
    command = [sys.executable, "-B"]
    if not os.environ.get("SPL_TEST_SOURCE_ROOT94"):
        command += ["-I"]
    p = subprocess.Popen(
        command + ["-c", CHILD, str(m.home / "core"), YAML],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert select.select([p.stdout], [], [], 15)[0], "child did not reach producer barrier"
        assert p.stdout.readline().strip() == "ADMITTED"
        with pytest.raises(Refusal, match="managed_core_writer_busy"):
            with m.quiesce(lambda *a, **k: pytest.fail("snapshot before admitted writer END")):
                pass
        out, err = p.communicate("FINISH\n", timeout=15)
        assert p.returncode == 0, err
        record = json.loads(out.strip())
        with m.quiesce(lambda *a, **k: None):
            with closing(sqlite3.connect((m.home / "core/daemon.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
                assert (
                    db.execute("SELECT yaml_text FROM object_versions WHERE id=?", (record["version_id"],)).fetchone()[
                        0
                    ]
                    == YAML
                )
            assert Path(record["yaml_path"]).read_text() == YAML
    finally:
        if p.poll() is None:
            # Release our deterministic metadata barrier; never kill by PID.
            p.communicate("FINISH\n", timeout=15)


def test_managed_and_standalone_normal_operation_and_exception_release(tmp_path):
    m = manager(tmp_path / "managed")
    for home in (m.home / "core", tmp_path / "standalone" / "core"):
        with RegistryStore(home) as s:
            c = client(s)
            c.register_env("test", sys.executable)

            def fail():
                raise ValueError("owner callback refused")

            before = database_digest(s.db_path)
            with pytest.raises(ValueError, match="owner callback"):
                register_object(s, remote_signature_cache_writer=fail)
            assert database_digest(s.db_path) == before
            assert not list(s.objects_dir.rglob("*.yaml"))
            assert register_object(s)["version_id"]
        if home == m.home / "core":
            with m.quiesce(lambda *a, **k: None):
                pass


def test_path_or_marker_replacement_does_not_downgrade_to_standalone(tmp_path):
    m = manager(tmp_path / "managed")
    s = RegistryStore(m.home / "core")
    other = tmp_path / "other"
    other.mkdir(mode=0o700)
    old = m.home / "old-core"
    s.home.rename(old)
    s.home.symlink_to(other, target_is_directory=True)
    try:
        with pytest.raises(Refusal):
            s.register_env("denied", sys.executable)
        assert not list(other.iterdir())
    finally:
        s.close()
        s.home.unlink()
        old.rename(s.home)


def test_missing_descriptor_retains_managed_and_moved_identity(tmp_path):
    m = manager(tmp_path / "managed")
    s = RegistryStore(m.home / "core")
    try:
        (m.home / "deployment15.json").unlink()
        with pytest.raises(ManagedCoreBoundaryError, match="identity_missing"):
            s.register_env("denied", sys.executable)
        with pytest.raises(ManagedCoreBoundaryError, match="identity_missing"):
            RegistryStore(m.home / "core")
        # A retained handle also latches identity even if all anchors vanish.
        m.config_path.unlink()
        with pytest.raises(ManagedCoreBoundaryError, match="identity_missing"):
            s.register_env("denied", sys.executable)
        write(m.home / "deployment15.json", dict(format=15))
        write(m.config_path, dict(format=15, moved_to=str(tmp_path / "destination")))
        with pytest.raises(ManagedCoreBoundaryError, match="source_moved"):
            s.register_env("denied", sys.executable)
        with pytest.raises(ManagedCoreBoundaryError, match="source_moved"):
            RegistryStore(m.home / "core")
    finally:
        s.close()


def test_lifecycle_ticket_spans_thread_and_descendant_until_END(tmp_path):
    m = manager(tmp_path / "managed")
    c = LifecycleController(None)
    c.bind_managed_core(m.home / "core")
    root = c.reserve_root("local_run")
    root.activate()
    root.attach_current_thread()
    child = c.reserve_current_or_root("terminal_commit")
    root.detach_current_thread()
    root.complete(seal_lineage=True)
    with pytest.raises(Refusal, match="managed_core_writer_busy"):
        with m.quiesce(lambda *a, **k: pytest.fail("descendant still owns files")):
            pass
    errors = []

    def finish():
        try:
            with child:
                with RegistryStore(m.home / "core") as s:
                    s.register_env("accepted_lineage", sys.executable)
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=finish)
    thread.start()
    thread.join(10)
    assert not thread.is_alive() and not errors
    with m.quiesce(lambda *a, **k: None):
        pass


def test_failed_lifecycle_attach_releases_only_own_reservation(tmp_path):
    m = manager(tmp_path / "managed")
    c = LifecycleController(None)
    c.bind_managed_core(m.home / "core")
    root = c.reserve_root("local_run")
    root.attach_current_thread()
    conflicting = c.reserve_root("local_run")
    with pytest.raises(Exception, match="thread_lineage_conflict"):
        with conflicting:
            pytest.fail("conflicting lease attached")
    root.detach_current_thread()
    root.complete(seal_lineage=True)
    with m.quiesce(lambda *a, **k: None):
        pass


@pytest.mark.skipif(not hasattr(os, "fork"), reason="POSIX directory flock profile")
def test_inherited_ticket_child_close_cannot_unlock_parent(tmp_path):
    from spl.personal.deployment15 import acquire_core_lease15

    m = manager(tmp_path / "managed")
    ticket = acquire_core_lease15(m.home / "core")
    ticket._mutex.acquire()  # inherited locked mutex must never be entered
    child = os.fork()
    if child == 0:
        import signal

        signal.alarm(3)
        try:
            ticket.release()
        finally:
            os._exit(0)
    assert os.waitpid(child, 0) == (child, 0)
    ticket._mutex.release()
    try:
        with pytest.raises(Refusal, match="managed_core_writer_busy"):
            with m.quiesce(lambda *a, **k: None):
                pytest.fail("child unlocked parent")
    finally:
        ticket.release()
    with m.quiesce(lambda *a, **k: None):
        pass


def test_unknown_lifecycle_completion_retains_boundary(tmp_path):
    m = manager(tmp_path / "managed")
    c = LifecycleController(None)
    c.bind_managed_core(m.home / "core")
    root = c.reserve_root("local_run")
    c.record_unknown_work()
    root.complete(seal_lineage=True)
    with pytest.raises(Refusal, match="managed_core_writer_busy"):
        with m.quiesce(lambda *a, **k: None):
            pytest.fail("unknown became END")
    # Test-only descriptor cleanup after the assertion. No product settlement,
    # reconciliation or positive END is inferred from this fixture's disposal.
    for ticket in c._unknown_core_boundaries15:
        ticket.release()


def test_zero_lineage_and_late_exit_unknown_retain_boundary(tmp_path):
    from spl.daemon.home_lock import DaemonInstanceIdentity
    from datetime import datetime, timezone

    for late in (False, True):
        m = manager(tmp_path / str(late))
        observed = threading.Event()

        def fail():
            observed.set()
            raise RuntimeError("self-exit callback failed")

        identity = DaemonInstanceIdentity("a" * 32, "b" * 64, 7, 6, os.getpid(), "2026-11-17T00:00:00+00:00")
        c = LifecycleController(
            identity, supervisor_id="own", supervisor_proof="own-proof", binding_id="own", exit_callback=fail
        )
        c.bind_managed_core(m.home / "core")
        if late:
            c.request_drain(
                dict(
                    schema="spl.daemon.lifecycle-drain-request",
                    schema_version=1,
                    expected_instance_id=identity.instance_id,
                    expected_generation=7,
                    expected_admission_revision=c.admission_revision,
                    request_id="own-request",
                    mode="when_idle",
                    deadline_ms=30000,
                ),
                supervisor_proof="own-proof",
            )
            c.mark_claim_boundary_not_required()
            assert observed.wait(5)
            with c._condition:
                assert c._condition.wait_for(lambda: c._permanent_outcome_unknown == 1, timeout=5)
        else:
            c.record_unknown_work()
        try:
            with pytest.raises(Refusal, match="managed_core_writer_busy"):
                with m.quiesce(lambda *a, **k: None):
                    pytest.fail("zero-lineage unknown became END")
        finally:
            for ticket in c._unknown_core_boundaries15:
                ticket.release()


def test_admitted_self_exit_continuation_finishes_after_maintenance_marker(tmp_path):
    from spl.daemon.home_lock import DaemonInstanceIdentity

    m = manager(tmp_path / "managed")
    entered = threading.Event()
    finish = threading.Event()

    def callback():
        entered.set()
        assert finish.wait(10)

    identity = DaemonInstanceIdentity("a" * 32, "b" * 64, 7, 6, os.getpid(), "2026-11-17T00:00:00+00:00")
    c = LifecycleController(
        identity, supervisor_id="own", supervisor_proof="own-proof", binding_id="own", exit_callback=callback
    )
    c.bind_managed_core(m.home / "core")
    root = c.reserve_root("local_run")
    c.request_drain(
        dict(
            schema="spl.daemon.lifecycle-drain-request",
            schema_version=1,
            expected_instance_id=identity.instance_id,
            expected_generation=7,
            expected_admission_revision=c.admission_revision,
            request_id="own-request",
            mode="when_idle",
            deadline_ms=30000,
        ),
        supervisor_proof="own-proof",
    )
    c.mark_claim_boundary_not_required()
    with pytest.raises(Refusal, match="managed_core_writer_busy"):
        with m.quiesce(lambda *a, **k: None):
            pass
    try:
        root.complete(seal_lineage=True)
        assert entered.wait(5)
        worker = next(t for t in threading.enumerate() if t.name == "spl-daemon-self-exit-request")
        with pytest.raises(Refusal, match="managed_core_writer_busy"):
            with m.quiesce(lambda *a, **k: None):
                pytest.fail("callback live")
    finally:
        finish.set()
    worker.join(10)
    assert not worker.is_alive()
    with m.quiesce(lambda *a, **k: None):
        pass


def test_self_exit_thread_constructor_refusal_releases_exact_tickets(tmp_path, monkeypatch):
    from spl.daemon.home_lock import DaemonInstanceIdentity

    m = manager(tmp_path / "managed")
    identity = DaemonInstanceIdentity("a" * 32, "b" * 64, 7, 6, os.getpid(), "2026-11-17T00:00:00+00:00")
    c = LifecycleController(
        identity, supervisor_id="own", supervisor_proof="own-proof", binding_id="own", exit_callback=lambda: None
    )
    c.bind_managed_core(m.home / "core")
    root = c.reserve_root("local_run")
    c.request_drain(
        dict(
            schema="spl.daemon.lifecycle-drain-request",
            schema_version=1,
            expected_instance_id=identity.instance_id,
            expected_generation=7,
            expected_admission_revision=c.admission_revision,
            request_id="own-request",
            mode="when_idle",
            deadline_ms=30000,
        ),
        supervisor_proof="own-proof",
    )
    c.mark_claim_boundary_not_required()

    def fail(**kwargs):
        raise RuntimeError("own Thread constructor refused")

    with monkeypatch.context() as patch:
        patch.setattr(threading, "Thread", fail)
        with pytest.raises(RuntimeError, match="own Thread constructor refused"):
            root.complete(seal_lineage=True)
    assert not c._stopping and not c._exit_requested
    assert not c._lineages and not c._unknown_core_boundaries15
    with m.quiesce(lambda *a, **k: None):
        pass


def test_async_file_producer_ticket_and_failed_start_cleanup(tmp_path, monkeypatch):
    # The helper implements the production BaseEnvironmentManager protocol with
    # a deterministic text-file producer; no interpreter/venv/package build.
    m = manager(tmp_path / "managed")
    entered = threading.Event()
    finish = threading.Event()
    with RegistryStore(m.home / "core") as s:

        class Producer(HelperEnvironmentManager):
            def _build_environment(self, spec):
                entered.set()
                assert finish.wait(10)
                path = Path(spec["install_log_path"])
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("whole metadata producer finished")

        p = Producer(s)
        assert p.ensure_ready({"spec_hash": "own-text"}, wait=False)["status"] == "creating"
        assert entered.wait(10)
        worker = next(t for t in threading.enumerate() if t.name == "helper-env-own-text")
        try:
            with pytest.raises(Refusal, match="managed_core_writer_busy"):
                with m.quiesce(lambda *a, **k: None):
                    pytest.fail("async producer live")
        finally:
            finish.set()
        worker.join(10)
        assert not worker.is_alive()
        (m.home / "maintenance15.json").unlink()
        record = s.get_environment_build("own-text")
        assert record["status"] == "ready"
        assert Path(record["install_log_path"]).read_text() == "whole metadata producer finished"
        with m.quiesce(lambda *a, **k: None):
            pass


def test_no_start_settlement_cannot_rewrite_unpublished_or_newer_record(tmp_path, monkeypatch):
    m = manager(tmp_path / "managed")
    with RegistryStore(m.home / "core") as s:
        p = HelperEnvironmentManager(s)
        spec = p.build_spec({"spec_hash": "retained"})
        p._upsert_creating_record(spec)
        s.update_environment_build("retained", status="ready")
        before = s.get_environment_build("retained")

        def refuse(spec):
            raise RuntimeError("upsert refused before commit")

        with monkeypatch.context() as patch:
            patch.setattr(p, "_upsert_creating_record", refuse)
            with pytest.raises(RuntimeError, match="upsert refused before commit"):
                p.rebuild("retained", wait=False)
        assert s.get_environment_build("retained") == before
        newer = []

        def changed_before_thread(thread):
            s.update_environment_build("newer", status="ready")
            newer.append(s.get_environment_build("newer"))
            raise RuntimeError("known no-start after another metadata writer")

        with monkeypatch.context() as patch:
            patch.setattr(threading.Thread, "start", changed_before_thread)
            with pytest.raises(RuntimeError, match="changed_before_no_start_settlement"):
                p.ensure_ready({"spec_hash": "newer"}, wait=False)
        assert s.get_environment_build("newer") == newer[0]
        with m.quiesce(lambda *a, **k: None):
            pass
        (m.home / "maintenance15.json").unlink()

        def no_thread(thread):
            raise RuntimeError("known Thread.start refusal")

        with monkeypatch.context() as patch:
            patch.setattr(threading.Thread, "start", no_thread)
            with pytest.raises(RuntimeError, match="known Thread.start refusal"):
                p.ensure_ready({"spec_hash": "not-started"}, wait=False)
        assert "not-started" not in p._active_builds
        assert s.get_environment_build("not-started")["status"] == "failed"
        with m.quiesce(lambda *a, **k: None):
            pass


def test_creating_publication_returns_own_transaction_snapshot(tmp_path, monkeypatch):
    m = manager(tmp_path / "managed")
    with RegistryStore(m.home / "core") as a, RegistryStore(m.home / "core") as b:
        b._conn.execute("PRAGMA busy_timeout=0")  # deterministic nonwaiting actor
        p = HelperEnvironmentManager(a)
        original = a.envs.get_environment_build
        attempts = []

        def readback(key):
            try:
                b.update_environment_build(key, status="creating", error="other producer")
                attempts.append("other_committed_in_own_publication")
            except sqlite3.OperationalError as exc:
                assert "locked" in str(exc)
                attempts.append("other_refused_until_own_commit")
            return original(key)

        with monkeypatch.context() as patch:
            patch.setattr(a.envs, "get_environment_build", readback)
            own = p._upsert_creating_record(p.build_spec({"spec_hash": "publication"}))
        assert attempts == ["other_refused_until_own_commit"]
        assert own["error"] is None
        b.update_environment_build("publication", status="creating", error="other producer")
        newer = b.get_environment_build("publication")
        with pytest.raises(RuntimeError, match="changed_before_no_start_settlement"):
            a.update_environment_build("publication", status="failed", expected_creating_updated_at=own["updated_at"])
        assert b.get_environment_build("publication") == newer


def test_core_startup_identity_and_endpoint_are_full_file_producers(tmp_path):
    from spl.daemon.home_lock import DaemonHomeLock
    from spl.daemon_client import write_daemon_endpoint, clear_daemon_endpoint

    m = manager(tmp_path / "managed")
    home = m.home / "core"
    with RegistryStore(home):
        pass
    before = {p.name: p.read_bytes() for p in home.iterdir() if p.is_file()}
    with m.quiesce(lambda *a, **k: None):
        with pytest.raises(ManagedCoreBoundaryError):
            DaemonHomeLock(home).acquire()
        with pytest.raises(ManagedCoreBoundaryError):
            write_daemon_endpoint(home, bind_host="127.0.0.1", host="127.0.0.1", port=18927)
        assert before == {p.name: p.read_bytes() for p in home.iterdir() if p.is_file()}
    (m.home / "maintenance15.json").unlink()
    owner = DaemonHomeLock(home)
    owner.acquire()
    try:
        with pytest.raises(Refusal, match="managed_core_writer_busy"):
            with m.quiesce(lambda *a, **k: None):
                pytest.fail("Core daemon ownership live")
        # Positive ownership cleanup remains possible behind the new marker.
    finally:
        owner.release()
    with m.quiesce(lambda *a, **k: None):
        pass
    (m.home / "maintenance15.json").unlink()
    write_daemon_endpoint(home, bind_host="127.0.0.1", host="127.0.0.1", port=18927)
    with m.quiesce(lambda *a, **k: None):
        with pytest.raises(ManagedCoreBoundaryError):
            clear_daemon_endpoint(home)
        assert (home / "daemon-endpoint.json").exists()


def test_live_server_owner_does_not_admit_late_requests_on_event_loop_thread(tmp_path, monkeypatch):
    import spl.daemon.server as server

    m = manager(tmp_path / "managed")
    calls = []

    def app(store, **options):
        return SimpleNamespace(store=store, runtime=SimpleNamespace(shutdown=lambda: calls.append("shutdown")))

    def event_loop(app, **options):
        write(m.home / "maintenance15.json", dict(format=15))
        with pytest.raises(ManagedCoreBoundaryError, match="maintenance"):
            client(app.store).register_env("late-request", sys.executable)
        calls.append("late_request_refused")

    monkeypatch.setattr(server, "create_app", app)
    monkeypatch.setattr(server, "_run_daemon_app", event_loop)
    server.serve(home=m.home / "core", port=18928, auto_port=False)
    assert calls == ["late_request_refused", "shutdown"]
    assert not (m.home / "core/daemon-endpoint.json").exists()
    with m.quiesce(lambda *a, **k: None):
        pass


def test_active_durable_Core_state_refuses_without_rewriting_or_PID_guess(tmp_path):
    m = manager(tmp_path / "managed")
    with RegistryStore(m.home / "core") as s:
        s.register_env("test", sys.executable)
        register_object(s)
        run = s.create_run("metadata", args=[], kwargs={})
        # Queued metadata is snapshot-safe; no runnable worker is started.
        with m.quiesce(lambda *a, **k: None):
            pass
        (m.home / "maintenance15.json").unlink()
        s.update_run(run["id"], status="starting")
        before = database_digest(s.db_path)
        with pytest.raises(Refusal, match="core_runtime_end_unknown"):
            with m.quiesce(lambda *a, **k: None):
                pytest.fail("unknown cannot become END")
        assert database_digest(s.db_path) == before


def test_real_restore_freshness_fence_exact_resume_and_destination_history(tmp_path):
    bundle = os.environ.get("SPL_TEST_BUNDLE15")
    if not bundle:
        pytest.skip("final assembled bundle required")
    from spl.personal.deployment15 import sha
    from spl.personal import PersonalStore
    from spl.personal.launcher import identity

    b = Path(bundle)
    pin = sha(b / "manifest.json")
    src = Manager(tmp_path / "source")
    src.install(b, pin, port=18926)
    ids = identity(src.home)
    with PersonalStore(src.home, *ids, core_version_exists=lambda _: True, reserve_bytes=0):
        pass
    with RegistryStore(src.home / "core") as s:
        s.register_env("test", sys.executable)
        object_record = register_object(s)
        retained_run = s.create_run("metadata", args=[], kwargs={})
    backed = src.backup(tmp_path / "backup")
    dst = Manager(tmp_path / "destination")
    seen = []
    old = RegistryStore(src.home / "core")
    old_client = client(old)

    def fault(phase):
        if phase == "restore_source_freshness_checked":
            before = database_digest(old.db_path)
            with pytest.raises(ManagedCoreBoundaryError, match="maintenance"):
                old_client.register_env("late", sys.executable)
            assert database_digest(old.db_path) == before
            seen.append("freshness_gap_refused")
        if phase == "restore_file_copied":
            raise RuntimeError("exact-copy-interruption")

    dst.fault = fault
    try:
        with pytest.raises(RuntimeError, match="exact-copy-interruption"):
            dst.restore(Path(backed["path"]), backed["digest"], bundle=b, bundle_digest=pin, source=src.root)
        with pytest.raises(ManagedCoreBoundaryError, match="source_moved"):
            old_client.register_env("after_move", sys.executable)
        with pytest.raises(ManagedCoreBoundaryError, match="source_moved"):
            RegistryStore(src.home / "core")
        assert read(dst.home / "restore15.json")["state"] == "copying"
        dst.fault = lambda phase: None
        assert (
            dst.restore(Path(backed["path"]), backed["digest"], bundle=b, bundle_digest=pin, source=src.root)["state"]
            == "restored_rebind_required"
        )
        assert seen == ["freshness_gap_refused"]
        assert dst.rebind()["state"] == "rebound_execution_stopped"
        with RegistryStore(dst.home / "core") as restored:
            assert restored.get_object_version(object_record["version_id"])["yaml"] == YAML
            restored.register_env("new_owned", sys.executable)
            before = database_digest(restored.db_path)
            with pytest.raises(RuntimeError, match="read_only_history"):
                restored.update_run(retained_run["id"], status="failed")
            assert before == database_digest(restored.db_path)
        with dst.quiesce(lambda *a, **k: None):
            pass
    finally:
        old.close()
