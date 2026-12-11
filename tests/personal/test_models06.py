"""Real bounded loopback, SQLite and files. Synthetic artifacts never execute."""

from copy import deepcopy
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from threading import Thread
import time

import pytest

from spl.daemon.host_resources import HostAuthority
from spl.personal import new_id
from spl.personal.model_catalog import CatalogProvider, ModelError, bundle_digest, validate_catalog
from spl.personal.model_downloads import ModelManager
from spl.personal.model_transport import FixtureTransport
from spl.personal.validation import digest
from .fixtures.controlled_host import allow_controlled_work


def seal(value):
    value["digest"] = digest({k: v for k, v in value.items() if k != "digest"})
    return json.dumps(value).encode()


@pytest.fixture
def models(store):
    payloads = {
        k: (k + " synthetic bytes\0").encode() * 16 for k in ["weights", "tokenizer", "template", "runtime_binary"]
    }
    requests = []
    mode = ["normal"]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            requests.append((self.path, self.headers.get("Range")))
            body = payloads[self.path[1:]]
            start = int(self.headers.get("Range", "bytes=0-").split("=")[1].split("-")[0])
            self.send_response(206 if start else 200)
            self.send_header("Content-Length", str(len(body) - start))
            self.send_header("ETag", '"stable"')
            if start:
                self.send_header("Content-Range", f"bytes {start}-{len(body) - 1}/{len(body)}")
            self.end_headers()
            self.wfile.write((b"x" * len(body) if mode[0] == "corrupt" else body)[start:])

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    actor = Thread(target=http.serve_forever, daemon=True)
    actor.start()
    origin = f"http://127.0.0.1:{http.server_port}"
    data = json.loads((Path(__file__).parent / "fixtures/catalog06.json").read_text())
    tech = data["entries"][0]["technical"]
    tech["files"] = [
        {
            "name": k + ".bin",
            "roles": [k],
            "sha256": sha256(v).hexdigest(),
            "bytes": len(v),
            "format": "raw",
            "upstream_revision": "fixture-v1",
            "sources": [origin + "/" + k],
        }
        for k, v in payloads.items()
    ]
    tech["bundle_sha256"] = bundle_digest(tech["files"])
    tech["identity"].update(
        artifact_sha256=tech["bundle_sha256"],
        tokenizer_digest=sha256(payloads["tokenizer"]).hexdigest(),
        template_digest=sha256(payloads["template"]).hexdigest(),
        runtime_digest=sha256(payloads["runtime_binary"]).hexdigest(),
    )
    tech["runtime"]["binary_sha256"] = tech["identity"]["runtime_digest"]
    host = HostAuthority.open(store.home)
    allow_controlled_work(host)
    host.select_execution_profile(
        dict(
            schema_version=1,
            operation_id=new_id(),
            expected_revision=0,
            mode="native_admission_monitoring",
            decision_ref="Synthetic model-file tests",
        )
    )
    life = host.lifecycle()
    host.mutate(
        "lifecycle", dict(schema_version=1, operation_id=new_id(), expected_revision=life["revision"], action="start")
    )
    catalog = CatalogProvider(store, fixture_snapshot=seal(data))
    manager = ModelManager(store, host, catalog=catalog, transport=FixtureTransport(origin), test_budget_bytes=4 << 20)
    try:
        yield manager, data, requests, mode
    finally:
        manager.close()
        host.close()
        http.shutdown()
        http.server_close()
        actor.join(3)


def done(m, op):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        view = m.operation(op)
        if view["state"] in {"completed", "failed", "cancelled", "rejected"}:
            return view
        time.sleep(0.01)
    pytest.fail("operation never settled")


def plan(m, data, **settings):
    entry = data["entries"][0]
    return m.plan(entry["id"], 1, {**entry["technical"]["settings"], **settings})


def accept(m, p):
    op = new_id()
    m.accept(op, p["id"], p["digest"])
    return op


def files_verified_now(manager, receipt):
    """Historical completion and a fresh ordinary verification are independent."""
    installations = [row for row in manager.installations() if row["bundle"] == receipt["bundle_sha256"]]
    assert installations, installations
    return receipt["files_verified_at_completion"] and all(row["state"] == "verified" for row in installations)


def test_preview_receipt_cache_and_exact_identity(models):
    m, data, requests, _ = models
    life = m.host.lifecycle()
    p = plan(m, data)
    assert not requests
    op = accept(m, p)
    v = done(m, op)
    assert v["state"] == "completed" and files_verified_now(m, v) and v["runtime_self_test"] == "NOT_RUN"
    assert m.accept(op, p["id"], p["digest"])["operation_id"] == op and len(requests) == 4
    q = plan(m, data, context_tokens=1024)
    assert q["network_budget_bytes"] == q["missing_body_bytes"] == 0
    assert q["entry"]["technical"]["identity"]["id"] != p["entry"]["technical"]["identity"]["id"]
    assert done(m, accept(m, q))["state"] == "completed" and len(requests) == 4
    assert life == m.host.lifecycle()
    with m.store.transaction() as c:
        assert c.execute("SELECT count(*) FROM tasks").fetchone()[0] == 0


def test_corruption_is_current_not_historical(models):
    m, data, _, _ = models
    p = plan(m, data)
    op = accept(m, p)
    assert files_verified_now(m, done(m, op))
    artifact = p["files"][0]
    path = m.files.root / "bytes" / artifact["sha256"]
    path.write_bytes(b"X" * artifact["bytes"])
    view = m.operation(op)
    assert not view["files_verified"] and view["files_verified_at_completion"]
    assert m.installations()[0]["state"] == "corrupt"


def test_failed_new_bundle_preserves_verified_old(models):
    m, data, _, mode = models
    op = accept(m, plan(m, data))
    assert done(m, op)["state"] == "completed"
    old = m.installations()[0]
    # Invalid update cannot replace last-known-good publisher or old installation.
    bad = deepcopy(data)
    bad["catalog_revision"] = 2
    bad["entries"][0]["technical"]["files"][0]["bytes"] += 1
    with pytest.raises(ModelError):
        m.catalog.activate(seal(bad))
    assert m.catalog.current()["catalog_revision"] == 1
    assert m.installations()[0]["state"] == "verified" and m.installations()[0]["bundle"] == old["bundle"]


def test_wrong_digest_never_publishes(models):
    m, data, _, mode = models
    mode[0] = "corrupt"
    v = done(m, accept(m, plan(m, data)))
    assert v["state"] == "failed" and not v["files_verified"] and not m.installations()
    assert m.host.resources()["usage"]["committed_memory_bytes"] == 0


def test_close_fence_and_immutable_key(models):
    m, data, requests, _ = models
    p = plan(m, data)
    op = new_id()
    v = m.accept(op, p["id"], p["digest"], close_unaccepted=True)
    assert v["state"] == "rejected"
    assert m.accept(op, p["id"], p["digest"])["state"] == "rejected" and not requests
    q = plan(m, data)
    with pytest.raises(ModelError, match="idempotency_conflict"):
        m.accept(op, q["id"], q["digest"])


def test_full_schema_and_offline_default(store):
    cp = CatalogProvider(store)
    assert len(cp.current()["entries"]) == 6
    assert sorted(e["kind"] for e in cp.current()["entries"]) == ["downloadable_profile"] * 3 + ["information_only"] * 3
    raw = json.loads((Path(__file__).parent / "fixtures/catalog06.json").read_text())
    raw["schema_version"] = 99
    with pytest.raises(ModelError):
        validate_catalog(seal(raw), fixture=True)


def test_close_is_idempotent(models):
    manager, _, _, _ = models
    manager.close()
    manager.close()


def test_cached_new_source_is_content_reuse_without_new_transfer_permission(models):
    m, data, requests, _ = models
    first = accept(m, plan(m, data))
    assert files_verified_now(m, done(m, first))
    old_pin = m.store.metadata("model", data["entries"][0]["id"], 1)
    before = m.policy()["network_debited"]
    update = deepcopy(data)
    update["catalog_revision"] = 2
    entry = update["entries"][0]
    entry["revision"] = entry["technical"]["identity"]["revision"] = 2
    entry["technical"]["files"][0]["sources"][0] += "?new-source=2"
    m.catalog.activate(seal(update))
    p = m.plan(entry["id"], 2, entry["technical"]["settings"])
    assert p["missing_body_bytes"] == p["network_budget_bytes"] == 0
    op = accept(m, p)
    view = done(m, op)
    assert files_verified_now(m, view) and view["total_body_bytes"] == sum(f["bytes"] for f in p["files"])
    assert view["downloaded_bytes"] == view["total_body_bytes"]
    assert len(requests) == 4 and m.policy()["network_debited"] == before
    assert m.store.metadata("model", data["entries"][0]["id"], 1) == old_pin
    assert m.operation(first)["files_verified_at_completion"]


def test_cached_plan_loss_after_accept_never_spends_old_transfer_budget(models):
    m, data, requests, _ = models
    assert files_verified_now(m, done(m, accept(m, plan(m, data))))
    p = plan(m, data, context_tokens=1024)
    before = m.policy()["network_debited"]
    with m.file_lock:
        op = accept(m, p)
        f = p["files"][0]
        m.files.unlink("bytes", f["sha256"])
    result = done(m, op)
    assert result["state"] == "failed" and not result["files_verified"]
    assert len(requests) == 4 and m.policy()["network_debited"] == before
    with m.store.transaction() as conn:
        assert conn.execute("SELECT count(*) FROM model_interests WHERE operation_id=?", (op,)).fetchone()[0] == 0


def test_binding_failure_ends_exact_no_start_lease_and_explicit_resume(models):
    import errno

    m, data, requests, _ = models
    previous = m.store.fault
    fired = []

    def fault(point):
        if (
            point == "before_commit"
            and not fired
            and m.store._conn.execute(
                "SELECT 1 FROM model_transfers WHERE state='downloading' AND io_key IS NOT NULL"
            ).fetchone()
        ):
            fired.append(point)
            raise OSError(errno.ENOSPC, "owned one-shot binding fault")

    m.store.fault = fault
    try:
        op = accept(m, plan(m, data))
        end = time.monotonic() + 8
        while m.manager_error is None and time.monotonic() < end:
            time.sleep(0.01)
        assert fired == ["before_commit"] and not requests
        assert m.policy()["network_debited"] == 0
        with m.host.transaction() as conn:
            assert conn.execute("SELECT count(*) FROM file_io WHERE state!='ended'").fetchone()[0] == 0
        m.store.fault = previous
        current = m.operation(op)
        m.command(op, new_id(), "resume", current["revision"])
        assert files_verified_now(m, done(m, op)) and len(requests) == 4
    finally:
        m.store.fault = previous


def test_concurrent_exact_delete_returns_same_receipt(models):
    from threading import Barrier

    m, data, _, _ = models
    assert files_verified_now(m, done(m, accept(m, plan(m, data))))
    p = m.delete_preview(m.installations()[0]["id"])
    key = new_id()
    old, gate, results = m.file_lock, Barrier(2), []

    class Overlap:
        def acquire(self, *args, **kwargs):
            gate.wait(3)
            return old.acquire(*args, **kwargs)

        def release(self):
            old.release()

        def __enter__(self):
            return old.__enter__()

        def __exit__(self, *args):
            return old.__exit__(*args)

    def delete():
        try:
            results.append(m.delete_files(key, p["id"], p["digest"]))
        except Exception as exc:
            results.append(exc)

    m.file_lock = Overlap()
    workers = [Thread(target=delete) for _ in range(2)]
    try:
        for t in workers:
            t.start()
        for t in workers:
            t.join(5)
        assert all(not t.is_alive() for t in workers)
        assert len(results) == 2 and isinstance(results[0], dict) and results[0] == results[1]
    finally:
        m.file_lock = old
    assert m.delete_files(key, p["id"], p["digest"]) == results[0]
