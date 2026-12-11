"""New stage15 MOVE consumers: isolated software, no physical workload."""

import asyncio
import json
import os
import socket
import sqlite3
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace as NS
import pytest
from spl.personal import new_id, PersonalError, digest
from spl.personal.deployment15 import write
from spl.personal.database import encode


def marker(home, **fields):
    write(home / "restore15.json", dict(state="rebound_execution_stopped", **fields))


@pytest.mark.parametrize(
    "entry",
    [
        "solution_cancel",
        "solution_settle",
        "attempt_admission",
        "attempt_settle",
        "task_cancel",
        "task_execute",
        "task_resume",
        "runtime_stop",
    ],
)
def test_archived_entry_refuses_before_consuming_history(tmp_path, entry):
    from spl.personal.solution_execution85 import SolutionExecution
    from spl.personal.qualification_attempts12 import QualificationAttempts
    from spl.personal.task_executor import TaskExecutor
    from spl.personal.inference import InferenceService

    op = new_id()
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    marker(home, task_ids=[op], attempt_ids=[op], runtime_ids=[op])
    store = NS(home=home, transaction=lambda: pytest.fail("guard must precede history write/read repair"))
    classes = {
        "solution": SolutionExecution,
        "attempt": QualificationAttempts,
        "task": TaskExecutor,
        "runtime": InferenceService,
    }
    value = object.__new__(classes[entry.split("_")[0]])
    value.store = store
    calls = {
        "solution_cancel": lambda: value._cancel(op, 1),
        "solution_settle": lambda: value.settle_admission(op),
        "attempt_admission": lambda: value._admission_settle(dict(id=op)),
        "attempt_settle": lambda: value._settle(dict(id=op), 0, "failed"),
        "task_cancel": lambda: value._cancel(op, 1),
        "task_execute": lambda: value.execute(op, {}),
        "task_resume": lambda: value.resume(op, 1),
        "runtime_stop": lambda: value._stop(op),
    }
    if entry == "runtime_stop":
        assert calls[entry]() is False
    else:
        with pytest.raises(PersonalError, match="revoked"):
            calls[entry]()


def test_context_parent_and_owning_task_fenced(store):
    from spl.personal.context_accounting import ContextAccounting

    op = new_id()
    old = new_id()
    marker(store.home, context_ids=[old], task_ids=[old])
    value = ContextAccounting(NS(store=store, service=NS()))
    with pytest.raises(PersonalError, match="revoked"):
        value.link(op, old, {})
    with pytest.raises(PersonalError, match="revoked"):
        value.attach_task(op, old, {}, tokens=1, active_ms=1)
    with pytest.raises(PersonalError, match="revoked"):
        value.check(old)
    with store.transaction() as c:
        value.settle(c, old, "failed", "test", None)


def test_schedule_old_auth_not_revived_by_pause_revision(store):
    from spl.personal.schedules10 import Schedules

    sid = new_id()
    aid = new_id()
    marker(store.home, schedule_revisions={sid: 1}, schedule_authorizations=[aid])
    s = Schedules(NS(store=store))
    # No runner/Host required. A copied authorization cannot become fresh by
    # changing pause/cursor metadata to a higher Schedule revision.
    with store.transaction() as c:
        c.execute("INSERT INTO schedules VALUES(?,2,1,0,0)", (sid,))
        c.execute(
            "INSERT INTO schedule_versions VALUES(?,?,?)",
            (sid, 2, encode(dict(authorization_template_ref=dict(id=aid, revision=1)))),
        )
    assert s._restored(sid, 1) and s._restored(sid, 2)
    assert not s._restored(new_id(), 1)
    write(store.home / "restore15.json", dict(state="rebind_required"))
    assert s.tick() == dict(state="restore_rebind_required", bounded_slots=0)
    assert s.thread is None and s.fd == -1


def test_installed_controller_reserve_is_in_existing_global_totals(tmp_path, monkeypatch):
    import spl.daemon.host_resources as hr
    import spl.daemon.host_file_io as io
    import spl.daemon.host_telemetry as telemetry

    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    write(home / "deployment15.json", dict(format=15))
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE allocations(key,state)")
    c.execute("CREATE TABLE authority(id,home,owner,active)")
    own = dict(pid=123, start="exact", command="owned", pgid=123, boot="boot", state="S")
    c.execute("INSERT INTO authority VALUES(1,?,?,1)", (str(home), json.dumps(own)))
    monkeypatch.setattr(hr, "controller_live", lambda _: True)
    monkeypatch.setattr(hr, "snapshot", lambda _: own)
    monkeypatch.setattr(telemetry, "command", lambda _: "1024")
    monkeypatch.setattr(io, "totals", lambda _: {})
    host = object.__new__(hr.HostAccess)
    result = host._totals(c)
    assert result["cpu_millicores"] == 550 and result["processes"] == 5
    assert result["reserved_memory_bytes"] == 576 << 20 and result["observed_owned_bytes"] == 1 << 20
    assert result["committed_memory_bytes"] == 576 << 20 and result["unknown_observation_allocations"] == 0
    assert host._totals(c, allocation_keys=[])["cpu_millicores"] == 0
    (home / "deployment15.json").unlink()
    assert host._totals(c)["cpu_millicores"] == 0
    c.close()


def test_index_rebuild_supersedes_tombstone_only_after_positive_end(store, monkeypatch):
    from spl.personal.context_retrieval import Retrieval
    from spl.personal.context_retention15 import deleted
    from threading import RLock

    generation = "b" * 64
    deleted_op = new_id()
    op = new_id()
    source = new_id()
    manifest = dict(
        generation=generation,
        project_id=store.project_id,
        sources=[dict(id=source, revision=1, sha256="a" * 64, artifact=dict(id=source))],
    )
    descriptor = dict(executable_sha256="f" * 64)
    with store.transaction() as c:
        c.execute("INSERT INTO context09_components VALUES(?,?)", (digest(descriptor), encode(descriptor)))
        c.execute(
            "INSERT INTO context09_corpora VALUES(?,?,?)", (generation, 1, encode(dict(id=generation, revision=1)))
        )
        c.execute(
            "INSERT INTO context09_commands VALUES(?,?,?,?)",
            (
                deleted_op,
                "context15_delete",
                "0" * 64,
                encode(dict(operation_id=deleted_op, kind="index", target=generation)),
            ),
        )
        c.execute(
            "INSERT INTO context09_commands VALUES(?,?,?,?)",
            (new_id(), "context15_delete_end", "0" * 64, encode(dict(operation_id=deleted_op))),
        )
    accounting = NS(begin=lambda *a, **k: new_id(), check=lambda _: False, settle=lambda *a: None)
    value = object.__new__(Retrieval)
    value.store = store
    value.lock = RLock()
    value.descriptor = descriptor
    value.context = NS(
        sources=NS(manifest=lambda _: manifest, check_manifest=lambda _: None, check_current=lambda *a: None),
        accounting=accounting,
    )
    value.host = NS(execution_profile=lambda: {})
    value.root = store.home / "context09/corpora"
    value.root.mkdir(parents=True, mode=0o700)
    value.server_exception = None
    value.server_error = None
    value.cleanup_errors = []
    value.unresolved = False
    value._require_owner_available = lambda: None

    def start(key, path):
        path.mkdir(mode=0o700)
        value._current_sources(key)
        with store.transaction() as c:
            assert deleted(c, "index", generation)

    value._start = start
    value._call = lambda *a, **k: {}
    value._request = lambda *a, **k: (401, {})
    value._stop = lambda: True
    monkeypatch.setattr(store, "read_artifact", lambda _: b"SELECTED")
    result = value.prepare(dict(operation_id=op, sources=[], manifest_digest=generation))
    assert result["state"] == "completed" and result["result"]["revision"] == 2
    with store.transaction() as c:
        assert not deleted(c, "index", generation)
        assert c.execute("SELECT count(*) FROM context09_corpora WHERE id=?", (generation,)).fetchone()[0] == 2
        assert c.execute("SELECT count(*) FROM context09_commands WHERE kind='context15_delete'").fetchone()[0] == 1


def test_launcher_socket_cleanup_error_still_closes_service(tmp_path, monkeypatch):
    from spl.personal import launcher

    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    monkeypatch.chdir(home)
    calls = []
    monkeypatch.setattr(
        launcher, "LocalService", lambda *a, **k: NS(close=lambda: calls.append("service_closed"), engine=None)
    )
    original = asyncio.start_unix_server

    async def start(*a, **k):
        server = await original(*a, **k)

        async def fail():
            raise OSError("fixture server close error")

        server.wait_closed = fail
        return server

    monkeypatch.setattr(asyncio, "start_unix_server", start)
    monkeypatch.setattr(launcher, "create_local_app", lambda *a: None)
    monkeypatch.setattr(launcher, "_show", lambda *a: None)

    async def serve(*a, **k):
        pass

    monkeypatch.setattr(launcher, "serve", serve)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    with pytest.raises(BaseExceptionGroup, match="cleanup incomplete"):
        asyncio.run(launcher._run(home, port, 0, False))
    assert calls == ["service_closed"]


def test_archived_core_getters_and_writers_do_not_touch_source(tmp_path, monkeypatch):
    from spl.daemon.repositories.run import RunRepository

    home = tmp_path / "restored"
    home.mkdir(mode=0o700)
    core = home / "core"
    core.mkdir(mode=0o700)
    rid = "retained-run"
    marker(home, core_run_ids=[rid])
    old = tmp_path / "oldsource"
    old.mkdir()
    (old / "worker-runtime.json").write_text('{"worker_runtime":"must not read"}')
    # A current managed archive fixture needs its descriptor as well as the
    # restore history; an incomplete managed identity now refuses even earlier.
    write(home / "deployment15.json", dict(format=15))
    value = RunRepository(NS(home=core))
    state = dict(id=rid, run_dir=str(old), manifest=None)
    assert value._worker_runtime_marker(state) == {}
    assert value._run_list_fields(state)["disk_size_bytes"] is None
    assert value._run_list_fields(state)["restored_history"]
    value._write_run_state_file(state)
    assert not (old / "state.json").exists()
    with pytest.raises(RuntimeError, match="read_only_history"):
        value.update_run(rid, status="failed")


def test_archived_core_environment_refuses_before_spec_or_interpreter_probe(tmp_path):
    from spl.daemon.environment import EnvironmentManager, EnvironmentBuildError

    home = tmp_path / "restored"
    home.mkdir(mode=0o700)
    core = home / "core"
    core.mkdir(mode=0o700)
    vid = "retained-version"
    spec = "b" * 64
    marker(home, core_object_ids=[vid], core_build_ids=[spec])
    value = object.__new__(EnvironmentManager)
    value.store = NS(home=core)
    record = dict(version_id=vid, env_python="/must/not/probe")
    assert value.status_for_object(record)["status"] == "absent"
    for call in [
        lambda: value.ensure_ready(record, wait=True),
        lambda: value.build_spec(record),
        lambda: value._resolve_interpreter(record),
        lambda: value.rebuild(spec, wait=True),
    ]:
        with pytest.raises(EnvironmentBuildError, match="restored_"):
            call()
    assert not value._is_ready(dict(spec_hash=spec, status="ready", python_path="/must/not/read"))


def test_future_core_schema_refuses_without_sidecar_mutation(tmp_path):
    from spl.personal.deployment15 import compatible, Refusal

    home = tmp_path / "home"
    (home / "core").mkdir(parents=True, mode=0o700)
    with sqlite3.connect(home / "personal.sqlite3") as c:
        c.execute("PRAGMA user_version=18")
    p = home / "core/daemon.sqlite3"
    with sqlite3.connect(p) as c:
        c.execute("PRAGMA user_version=7")
    before = p.read_bytes()
    with pytest.raises(Refusal, match="core_data_schema_incompatible"):
        compatible(home, dict(schema=dict(min=18, max=18), core_schema=dict(min=0, max=6)))
    assert p.read_bytes() == before and not p.with_name(p.name + "-wal").exists()


def test_backup_ref_verification_detects_missing_retained_bytes(store):
    from spl.personal.deployment15 import retained_references, Refusal
    import hashlib
    import io

    raw = b"RETAINED"
    ref = store.upload(io.BytesIO(raw), sha256=hashlib.sha256(raw).hexdigest(), size=len(raw), media_type="text/plain")
    with pytest.raises(Refusal, match="reference_missing_or_corrupt"):
        retained_references(store.home, {})
    files = {"blobs/" + ref["id"]: dict(sha256=ref["sha256"], bytes=len(raw))}
    assert retained_references(store.home, files)[0]["kind"] == "Personal_artifact"


def test_shared_download_worker_does_not_touch_restored_interests(store):
    from spl.personal.model_downloads import ModelManager
    from threading import Event, RLock

    op = new_id()
    plan = new_id()
    sha = "f" * 64
    marker(store.home, download_ids=[op], transfer_ids=[sha])
    with store.transaction() as c:
        c.execute("INSERT INTO model_download_plans VALUES(?,?,?)", (plan, "1" * 64, encode(dict(policy_revision=1))))
        c.execute(
            "INSERT INTO model_download_operations VALUES(?,?,?,'accepted',1,'old','2026-11-17T00:00:00Z')",
            (op, "2" * 64, plan),
        )
        c.execute(
            "INSERT INTO model_transfers VALUES(?,8,?,?,'waiting',0,NULL,100,30,8,1,'old',NULL)",
            (sha, "3" * 64, encode({})),
        )
        c.execute("INSERT INTO model_interests VALUES(?,?,1)", (op, sha))
    m = object.__new__(ModelManager)
    m.store = store
    m.host = NS(policy=lambda: dict(revision=2), require_boundary=lambda *a: None)
    m.stop = Event()
    m.lock = RLock()
    with store.transaction() as c:
        before = [tuple(r) for r in c.execute("SELECT * FROM model_transfers")]
        assert not m._active(c, sha)
    m._drain()
    m._publish_ready()
    with store.transaction() as c:
        assert before == [tuple(r) for r in c.execute("SELECT * FROM model_transfers")]
        row = c.execute("SELECT state,revision,reason FROM model_download_operations WHERE id=?", (op,)).fetchone()
        assert tuple(row) == ("accepted", 1, "old")
        assert c.execute("SELECT active FROM model_interests").fetchone()[0] == 1


def test_new_object_on_copied_environment_binding_is_not_fresh_consent(tmp_path):
    from spl.daemon.environment import EnvironmentManager, EnvironmentBuildError

    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    core = home / "core"
    core.mkdir(mode=0o700)
    marker(home, source="/old-owned/source", core_env_bindings={"default": "/old-owned/source/env/bin/python"})
    m = object.__new__(EnvironmentManager)
    m.store = NS(home=core)
    for record in [
        dict(version_id="new", env="default", env_python="/old-owned/source/env/bin/python"),
        dict(version_id="new", env="new-name", env_python="/old-owned/source/env/bin/python"),
    ]:
        assert m.status_for_object(record)["status"] == "absent"
        with pytest.raises(EnvironmentBuildError):
            m.build_spec(record)
    assert not m._restored_object15(dict(version_id="new", env="new-explicit", env_python="/approved/current/python"))
