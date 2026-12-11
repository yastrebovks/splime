"""Review40 repair: independent expected invariants over real own resources."""

import json
import os
from pathlib import Path
from threading import Event
from unittest.mock import patch
import subprocess
import sys

import pytest
from spl.personal import PersonalStore, new_id
from spl.personal.inference import InferenceService
from spl.personal.model_catalog import ModelError, CatalogProvider
from spl.personal.model_downloads import ModelManager
from spl.personal.model_transport import FixtureTransport
from spl.daemon import host_file_io
from spl.daemon.host_resources import HostAuthority
from .fixtures.controlled_host import allow_controlled_work
from . import test_inference07 as base
from .test_inference07 import load, settled
from .test_inference07 import (
    test_production_spawn_branch_with_owned_controlled_executable_never_real_evidence as setup_native,
)


@pytest.fixture
def runtime(store, tmp_path, request):
    yield from base.runtime.__wrapped__(store, tmp_path, request)


def capture(tmp_path, name, value):
    (tmp_path / (name + ".json")).write_text(json.dumps(value, indent=2, default=str))


@pytest.mark.parametrize("kind", ["load", "preparation"])
@pytest.mark.parametrize("cancel", [False, True])
def test_worker_before_resident_reconcile_keeps_ownership(runtime, monkeypatch, tmp_path, kind, cancel):
    s, e, d = runtime
    entered, release = Event(), Event()
    if kind == "load":
        original = s._load

        def gate(*a, **kw):
            entered.set()
            assert release.wait(8)
            return original(*a, **kw)

        monkeypatch.setattr(s, "_load", gate)
        op = new_id()
        s.load(op, e["id"], 1, e["technical"]["settings"])
    else:
        p = s.plan(e["id"], 1, e["technical"]["settings"], None)
        original = s._check
        once = [True]

        def gate(*a, **kw):
            if once[0] and kw.get("files", True):
                once[0] = False
                entered.set()
                assert release.wait(8)
            return original(*a, **kw)

        monkeypatch.setattr(s, "_check", gate)
        op = new_id()
        s.prepare(op, p["plan_id"], p["digest"])
    try:
        assert entered.wait(4)
        before = s.operation(op)
        for _ in range(2):
            observed = s.reconcile()
            assert s.operation(op) == before
            assert observed["slot"]["operation_id"] == op
        with pytest.raises(ModelError, match="runtime_busy"):
            s.load(new_id(), e["id"], 1, e["technical"]["settings"])
        if cancel:
            assert s.cancel(op)["state"] == "cancelled"
        release.set()
        s.workers[op].join(8)
        assert not s.workers[op].is_alive()
        expected = "cancelled" if cancel else "ready" if kind == "load" else "completed"
        assert s.operation(op)["state"] == expected
        if cancel:
            assert s.child is None and not s.view()["qualifications"]
        if kind == "load" and not cancel:
            assert s.cancel(op)["state"] == "cancelled"
        assert s.view()["runtime_state"] == "unloaded"
        capture(
            tmp_path,
            "worker-ownership",
            {"before": before, "final": s.operation(op), "view": s.view(), "leases": s.host.reconcile()},
        )
    finally:
        release.set()


def native(runtime):
    setup_native(runtime)
    s, e, d = runtime
    return InferenceService(s.models), s.models.catalog.current()["entries"][0], d


def test_disk_plan_and_repeated_cycles(runtime, tmp_path):
    s, e, d = native(runtime)
    try:
        size = next(f["bytes"] for f in e["technical"]["files"] if "runtime_binary" in f["roles"])
        p = s.plan(e["id"], 1, e["technical"]["settings"], None)
        assert p["runtime_storage"]["copy_bytes"] == size
        assert p["runtime_storage"]["peak_extra_disk_bytes"] == size + 65536
        assert p["peak_extra_disk_bytes"] >= size + 65536
        assert p["disk_reserve_bytes"] == s.host.policy()["limits"]["disk_reserve_bytes"]
        records = []
        for _ in range(3):
            op = new_id()
            s.load(op, e["id"], 1, e["technical"]["settings"])
            v = settled(s, op)
            assert v["state"] == "ready", v
            io = host_file_io.lookup(s.host, s.models.guard, s.materialization.key(op))
            assert io["state"] == "running" and json.loads(io["demand"])["disk_bytes"] == size + 65536
            assert s.unload(new_id(), v["generation"])["state"] == "completed"
            assert not list((s.store.home / "runtime07").glob("*/llama-server"))
            assert host_file_io.lookup(s.host, s.models.guard, s.materialization.key(op))["state"] == "ended"
            records.append({"operation": s.operation(op), "io": io})
        assert s.models.current_file_state(e["technical"], "verified") == "verified"
        capture(tmp_path, "disk-cycles", {"plan": p, "records": records, "allocations": s.host.reconcile()})
    finally:
        s.close()


def test_disk_denial_precedes_materialization(runtime, tmp_path):
    s, e, d = native(runtime)
    original = s.host.sample

    def sample(path):
        v = original(path)
        v["readings"]["disk_free"]["value"] = s.host.policy()["limits"]["disk_reserve_bytes"]
        return v

    s.host.sample = sample
    try:
        op = new_id()
        s.load(op, e["id"], 1, e["technical"]["settings"])
        v = settled(s, op)
        assert v["state"] in {"failed", "unavailable"} and s.child is None
        assert not (s.store.home / "runtime07" / op).exists()
        assert s.view()["runtime_state"] == "unloaded"
        capture(tmp_path, "disk-denial", v)
    finally:
        s.host.sample = original
        s.close()


@pytest.mark.parametrize("fault", ["reader_open", "writer_open", "read_eio", "fsync_eio", "partial_enospc"])
def test_known_copy_failures_close_and_remove(runtime, monkeypatch, tmp_path, fault):
    s, e, d = native(runtime)
    actual_open = s.models.files.open
    actual_path_open = Path.open
    actual_read = os.read
    actual_fsync = os.fsync
    reader = []
    writer = []
    injected = []
    active = [False]
    actual_start = s._start_server

    def start(*a, **kw):
        active[0] = True
        try:
            return actual_start(*a, **kw)
        finally:
            active[0] = False

    monkeypatch.setattr(s, "_start_server", start)

    def open_reader(*a, **kw):
        if active[0] and a[0] == "bytes" and a[1] == e["technical"]["runtime"]["binary_sha256"]:
            if fault == "reader_open":
                injected.append("reader_open")
                raise OSError(13, "fixture")
            fd = actual_open(*a, **kw)
            reader.append(fd)
            return fd
        return actual_open(*a, **kw)

    class Writer:
        def __init__(self, real):
            self.real = real

        def __getattr__(self, k):
            return getattr(self.real, k)

        def write(self, value):
            if fault == "partial_enospc":
                self.real.write(value[:7])
                injected.append("partial_enospc")
                raise OSError(28, "fixture")
            return self.real.write(value)

    def open_writer(path, *a, **kw):
        if path.name == "llama-server" and a and a[0] == "xb":
            if fault == "writer_open":
                injected.append("writer_open")
                raise OSError(13, "fixture")
            real = actual_path_open(path, *a, **kw)
            writer.append(real)
            return Writer(real)
        return actual_path_open(path, *a, **kw)

    def read(fd, n):
        if active[0] and reader and fd == reader[0] and fault == "read_eio":
            injected.append("read")
            raise OSError(5, "fixture")
        return actual_read(fd, n)

    def fsync(fd):
        if writer and not writer[0].closed and fd == writer[0].fileno() and fault == "fsync_eio":
            injected.append("fsync")
            raise OSError(5, "fixture")
        return actual_fsync(fd)

    monkeypatch.setattr(s.models.files, "open", open_reader)
    monkeypatch.setattr(Path, "open", open_writer)
    monkeypatch.setattr(os, "read", read)
    monkeypatch.setattr(os, "fsync", fsync)
    try:
        op = new_id()
        s.load(op, e["id"], 1, e["technical"]["settings"])
        v = settled(s, op)
        assert injected and v["state"] == "failed", v
        assert s.child is None and s.view()["runtime_state"] == "unloaded"
        assert all(w.closed for w in writer)
        if reader:
            with pytest.raises(OSError):
                os.fstat(reader[0])
        assert not (s.store.home / "runtime07" / op).exists()
        io = host_file_io.lookup(s.host, s.models.guard, s.materialization.key(op))
        assert io["state"] == "ended"
        assert v["result"]["materialization"]["primary"]["errno"] in {5, 13, 28}
        capture(tmp_path, "known-copy-fault", {"receipt": v, "io": io})
    finally:
        s.close()


def test_cleanup_failure_holds_disk_then_explicit_recovery(runtime, monkeypatch, tmp_path):
    s, e, d = native(runtime)
    original = Path.unlink
    op = new_id()
    s.load(op, e["id"], 1, e["technical"]["settings"])
    v = settled(s, op)
    assert v["state"] == "ready"

    def denied(path, *a, **kw):
        if path == s.materialization.directory(op) / "llama-server":
            raise OSError(13, "fixture cleanup")
        return original(path, *a, **kw)

    try:
        with monkeypatch.context() as m:
            m.setattr(Path, "unlink", denied)
            out = s.unload(new_id(), v["generation"])
            assert out["state"] == "unknown"
            s.host.reconcile()  # Process end alone must not end disk reservation.
            io = host_file_io.lookup(s.host, s.models.guard, s.materialization.key(op))
            assert io["state"] != "ended" and json.loads(io["demand"])["disk_bytes"] > 0
            assert (s.materialization.directory(op) / "llama-server").exists()
            assert s.view()["slot"]["operation_id"] == op
            with pytest.raises(ModelError, match="runtime_busy"):
                s.load(new_id(), e["id"], 1, e["technical"]["settings"])
            capture(tmp_path, "cleanup-held", {"runtime": s.operation(op), "io": io, "allocations": s.host.reconcile()})
        assert s.cancel(op)["state"] == "cancelled"
        assert s.view()["runtime_state"] == "unloaded" and not s.materialization.directory(op).exists()
        assert host_file_io.lookup(s.host, s.models.guard, s.materialization.key(op))["state"] == "ended"
    finally:
        s.close()


@pytest.mark.parametrize("fault", ["reader_close", "writer_close", "primary_both_close", "cleanup_after_exit"])
def test_actual_unknown_fd_owner_end_recovery(tmp_path, ids, monkeypatch, fault):
    root = tmp_path / "owner"
    root.mkdir()
    (root / "fixture").mkdir()
    config = {"root": str(root), "ids": ids, "fault": fault}
    (root / "config.json").write_text(json.dumps(config))
    cmd = [
        sys.executable,
        "-B",
        str(Path(__file__).parent / "fixtures/materialization40_worker.py"),
        str(root / "config.json"),
    ]
    result = subprocess.run(cmd, capture_output=True, timeout=20)
    capture(tmp_path, "child-exit", {"argv": cmd, "exit": result.returncode, "stderr": result.stderr.decode()})
    assert result.returncode == 73, result.stderr.decode()
    saved = json.loads((root / "proof.json").read_text())
    assert saved["receipt"]["state"] == "unknown"
    assert saved["fds_alive"] == (fault != "cleanup_after_exit")
    assert saved["io"]["state"] != "ended" and saved["refs"] > 0 and saved["slot"]["operation_id"] == saved["op"]
    assert saved["lease"]["state"] != "released"
    assert not saved["child_live"]
    assert len(saved["receipt"]["result"]["materialization"]["cleanup"]) == (2 if fault == "primary_both_close" else 1)
    if fault == "primary_both_close":
        assert saved["receipt"]["result"]["materialization"]["primary"]["errno"] == 5
    monkeypatch.setenv("SPL_PERSONAL_HOST_ROOT", str(root / "host"))
    store = PersonalStore(root / "home", *ids, reserve_bytes=0)
    host = HostAuthority.open(root / "home")
    allow_controlled_work(host)
    models = ModelManager(
        store,
        host,
        catalog=CatalogProvider(store, fixture_snapshot=(root / "catalog.json").read_bytes()),
        transport=FixtureTransport("http://127.0.0.1:18888"),
        test_budget_bytes=4 << 20,
    )
    s = InferenceService(models)
    try:
        assert s.operation(saved["op"])["state"] == "paused"
        assert s.view()["runtime_state"] == "unloaded"
        assert not s.materialization.directory(saved["op"]).exists()
        assert host_file_io.lookup(host, models.guard, s.materialization.key(saved["op"]))["state"] == "ended"
        assert host.lookup(saved["lease"]["key"])["state"] == "released"
        assert (
            s.operation(saved["op"])["result"]["materialization"]["primary"]
            == saved["receipt"]["result"]["materialization"]["primary"]
        )
        entry = models.catalog.current()["entries"][0]
        next_op = new_id()
        s.load(next_op, entry["id"], 1, entry["technical"]["settings"])
        ready = settled(s, next_op)
        assert ready["state"] == "ready" and next_op != saved["op"]
        assert s.unload(new_id(), ready["generation"])["state"] == "completed"
        assert s.operation(saved["op"])["state"] == "paused"
        capture(
            tmp_path, "owner-end-recovery", {"old": saved, "new": s.operation(saved["op"]), "host": host.reconcile()}
        )
    finally:
        s.close()
        models.close()
        store.close()
        host.close()


def test_unknown_unload_then_parent_end(runtime, tmp_path):
    s, e, d = runtime
    parent, ready = load(runtime)
    op = new_id()
    with patch("spl.personal.inference.terminate_owned", return_value=False):
        first = s.unload(op, ready["generation"])
    ended = s.cancel(parent)
    cancelled = s.cancel(op)
    reconciled = s.reconcile()
    capture(tmp_path, "unknown-unload", dict(first=first, parent=ended, cancelled=cancelled, reconciled=reconciled))
    assert first["state"] == "unknown" and ended["state"] == "cancelled"
    assert cancelled["state"] == "unknown"
    assert s.operation(op)["state"] == "completed"


@pytest.mark.parametrize("state", ["loading", "self_testing", "ready", "generating"])
def test_reconcile_resident_neighbors_preserved(runtime, tmp_path, state):
    s, e, d = runtime
    if state in {"loading", "self_testing"}:
        d.mode.write_text("load_slow" if state == "loading" else "selftest_slow")
        parent = new_id()
        s.load(parent, e["id"], 1, e["technical"]["settings"])
        settled(s, parent, {state})
        op = parent
    else:
        parent, ready = load(runtime)
        op = parent
        if state == "generating":
            from .test_inference07 import SCHEMA

            d.mode.write_text("slow")
            op = new_id()
            s.infer(op, ready["generation"], "SYNTHETIC neighbor", SCHEMA, 64)
            settled(s, op, {"generating"})
    before = s.operation(op)
    view = s.reconcile()
    after = s.operation(op)
    capture(tmp_path, "resident-neighbor", dict(expected=state, before=before, after=after, view=view))
    assert before == after and view["slot"]["operation_id"] == parent
    acknowledgement = s.cancel(op)
    assert acknowledgement["state"] == ("cancelling" if state == "generating" else "cancelled")
    s.workers[op].join(3)
    assert not s.workers[op].is_alive() and s.operation(op)["state"] == "cancelled"


def test_legacy_preview_cannot_authorize_new_runtime_staging(runtime):
    from spl.personal.validation import digest

    s, e, d = runtime
    current = s.plan(e["id"], 1, e["technical"]["settings"], None)
    legacy = {
        k: v
        for k, v in current.items()
        if k not in {"digest", "runtime_storage", "peak_extra_disk_bytes", "disk_reserve_bytes"}
    }
    legacy["plan_id"] = new_id()
    legacy["digest"] = digest(legacy)
    with s.store.transaction() as c:
        c.execute(
            "INSERT INTO runtime07_plans VALUES(?,?,?)", (legacy["plan_id"], legacy["digest"], json.dumps(legacy))
        )
    op = new_id()
    with pytest.raises(ModelError, match="plan_changed"):
        s.prepare(op, legacy["plan_id"], legacy["digest"])
    assert s.child is None and s.view()["runtime_state"] == "unloaded"
    refused = s.prepare(op, legacy["plan_id"], legacy["digest"], close_unaccepted=True)
    assert refused["state"] == "unavailable"
    assert s.prepare(op, legacy["plan_id"], legacy["digest"]) == refused
