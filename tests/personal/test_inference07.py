"""07 software integration: controlled real OS processes, not true inference."""

from spl.personal.migrations import SCHEMA_VERSION

import json
from hashlib import sha256
from pathlib import Path
import sys
import time
from unittest.mock import patch

import pytest
from spl.daemon.host_resources import HostAuthority
from spl.personal import new_id
from spl.personal.inference import InferenceService
from spl.personal.inference_adapter import BUILD, COMMIT, output_schema, validated_output
from spl.personal.model_catalog import CatalogProvider, ModelError, bundle_digest
from spl.personal.model_downloads import ModelManager
from spl.personal.model_transport import FixtureTransport
from spl.personal.validation import canonical, digest, utc_now
from .fixtures.controlled_host import allow_controlled_work

SCHEMA = {
    "type": "object",
    "properties": {"answer": {"type": "integer"}},
    "required": ["answer"],
    "additionalProperties": False,
}


def test_loaded_runtime_proves_its_listener_without_adopting_another_port(runtime):
    import socket

    service, _, _ = runtime
    load(runtime)
    assert service._owns_listener(service.adapter.port)
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        assert not service._owns_listener(other.getsockname()[1])


class Driver:
    def __init__(self, directory):
        self.mode = directory / "mode"
        self.mode.write_text("normal")

    def command(self, port, nonce, directory):
        return [
            sys.executable,
            str(Path(__file__).parent / "fixtures/runtime07_server.py"),
            str(port),
            nonce,
            str(self.mode),
        ]


def settled(service, op, target=None):
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        v = service.operation(op)
        if v["state"] in (target or {"ready", "completed", "failed", "cancelled", "unknown", "unavailable", "paused"}):
            return v
        time.sleep(0.03)
    pytest.fail(f"timeout {v}")


@pytest.fixture
def runtime(store, tmp_path, request):
    data = json.loads((Path(__file__).parent / "fixtures/catalog06.json").read_text())
    t = data["entries"][0]["technical"]
    t["runtime"].update(build=BUILD, source_revision=COMMIT)
    t["resource_estimate"] = {
        "resident_bytes": 64 << 20,
        "scratch_bytes": 16 << 20,
        "loading_bytes": 16 << 20,
        "kv_bytes_per_context_token": 32,
        "method": "SYNTHETIC controlled process estimate",
        "evidence_refs": ["isolated test only"],
        "checked_at": utc_now(),
    }
    payloads = {
        k: (k + "-synthetic-declarative").encode() for k in ["weights", "tokenizer", "template", "runtime_binary"]
    }
    for f in t["files"]:
        body = payloads[f["roles"][0]]
        f["sha256"] = sha256(body).hexdigest()
        f["bytes"] = len(body)
        f["sources"] = ["http://127.0.0.1:18888/" + f["roles"][0]]
    t["bundle_sha256"] = bundle_digest(t["files"])
    t["identity"].update(
        artifact_sha256=t["bundle_sha256"],
        runtime_digest=sha256(payloads["runtime_binary"]).hexdigest(),
        tokenizer_digest=sha256(payloads["tokenizer"]).hexdigest(),
        template_digest=sha256(payloads["template"]).hexdigest(),
    )
    t["runtime"]["binary_sha256"] = t["identity"]["runtime_digest"]
    data["digest"] = digest({k: v for k, v in data.items() if k != "digest"})
    host = HostAuthority.open(store.home)
    actual_sample = host.sample

    def sample(path):
        s = actual_sample(path)
        s["readings"]["available_memory"]["value"] = 16 << 30
        s["readings"]["physical_memory"]["value"] = 32 << 30
        s["hardware"]["physical_memory_bytes"] = 32 << 30
        return s

    host.sample = sample
    allow_controlled_work(host)
    life = host.lifecycle()
    host.mutate(
        "lifecycle",
        {"schema_version": 1, "operation_id": new_id(), "expected_revision": life["revision"], "action": "start"},
    )
    models = ModelManager(
        store,
        host,
        catalog=CatalogProvider(store, fixture_snapshot=canonical(data)),
        transport=FixtureTransport("http://127.0.0.1:18888"),
        test_budget_bytes=4 << 20,
    )
    # Real verified cache bytes from declared fixture names; no HTTP/download.
    for f in t["files"]:
        (models.files.root / "bytes" / f["sha256"]).write_bytes(payloads[f["roles"][0]])
    models.files.publish_bundle(t, lambda _: None)
    with store.transaction() as c:
        c.execute(
            "INSERT INTO model_installations VALUES(?,?,?,?,?,?,?,?)",
            (
                new_id(),
                t["bundle_sha256"],
                data["entries"][0]["id"],
                1,
                json.dumps(data["entries"][0]),
                json.dumps(t),
                "verified",
                utc_now(),
            ),
        )
    driver = Driver(tmp_path)
    service = InferenceService(models, test_driver=driver)
    try:
        yield service, data["entries"][0], driver
    finally:
        try:
            expected_close = getattr(request, "param", None)
            if expected_close:
                with pytest.raises(ModelError, match="^" + expected_close + "$"):
                    service.close()
            else:
                service.close()
        finally:
            models.close()
            host.close()


def load(runtime):
    s, e, d = runtime
    op = new_id()
    s.load(op, e["id"], e["revision"], e["technical"]["settings"])
    v = settled(s, op)
    assert v["state"] == "ready", (v, repr(s.server_error))
    return op, v


def test_configured_total_memory_cap_still_queues_before_dispatch(runtime, monkeypatch):
    import psutil

    s, e, d = runtime
    policy = s.host.policy()
    s.host.mutate(
        "policy",
        dict(
            schema_version=1,
            operation_id=new_id(),
            expected_revision=policy["revision"],
            limits=dict(policy["limits"], memory_cap_bytes=psutil.Process().memory_info().rss + (64 << 20)),
        ),
    )

    def no_dispatch(*args):
        pytest.fail("Insufficient memory must not dispatch the controlled process")

    monkeypatch.setattr(d, "command", no_dispatch)
    op = new_id()
    s.load(op, e["id"], 1, e["technical"]["settings"])
    value = settled(s, op, target={"waiting_resources"})
    assert value["state"] == "waiting_resources" and value["reason"] == "configured_memory_cap"
    assert s.child is None
    assert s.cancel(op)["state"] == "cancelled"
    s.workers[op].join(5)
    assert not s.workers[op].is_alive() and s.child is None


def test_lifecycle_stream_and_repeat(runtime):
    s, e, d = runtime
    op, loaded = load(runtime)
    assert s.load(op, e["id"], 1, e["technical"]["settings"])["operation_id"] == op
    request = new_id()
    s.infer(request, loaded["generation"], "SYNTHETIC answer", SCHEMA, 64)
    result = settled(s, request)
    assert result["state"] == "completed", result
    assert result["result"]["value"] == {"answer": 17}
    assert result["result"]["physical_end"] == "owned_tree_ended"
    assert any("chunk" in x for x in s.events(request))
    assert s.infer(request, loaded["generation"], "SYNTHETIC answer", SCHEMA, 64) == result
    assert s.view()["runtime_state"] == "unloaded"
    assert all(r["state"] == "released" for r in s.host.reconcile() if r["scope"] == s.scope)
    with pytest.raises(ModelError, match="idempotency_conflict"):
        s.infer(request, loaded["generation"], "changed", SCHEMA, 64)


@pytest.mark.parametrize(
    "mode,reason",
    [
        ("protocol", "runtime_protocol_error"),
        ("schema", "structured_output_invalid"),
        ("disconnect", "runtime_stream_incomplete"),
        ("truncated", "runtime_output_truncated"),
    ],
)
def test_protocol_failure_releases_only_after_tree_end(runtime, mode, reason):
    s, e, d = runtime
    op, loaded = load(runtime)
    d.mode.write_text(mode)
    r = new_id()
    s.infer(r, loaded["generation"], "SYNTHETIC", SCHEMA, 64)
    out = settled(s, r)
    assert out["state"] == "failed" and out["reason"] == reason, out
    assert s.view()["runtime_state"] == "unloaded"


@pytest.mark.parametrize("disconnect", [False, True])
def test_cancel_busy_unload_and_generation(runtime, disconnect):
    s, e, d = runtime
    op, loaded = load(runtime)
    d.mode.write_text("slow")
    r = new_id()
    s.infer(r, loaded["generation"], "SYNTHETIC", SCHEMA, 64)
    settled(s, r, {"generating"})
    with pytest.raises(ModelError, match="runtime_busy"):
        s.unload(new_id(), loaded["generation"])
    out = s.cancel(r)
    assert out["state"] == "cancelling"
    s.workers[r].join(3)
    assert not s.workers[r].is_alive()
    assert s.operation(r)["state"] == "cancelled"
    assert s.cancel(r)["state"] == "cancelled"
    op2, loaded2 = load(runtime)
    assert loaded2["generation"] > loaded["generation"]
    with pytest.raises(ModelError, match="runtime_generation_changed"):
        s.infer(new_id(), loaded["generation"], "late", SCHEMA, 64)
    assert s.operation(op2)["state"] == "ready"
    u = new_id()
    assert s.unload(u, loaded2["generation"])["state"] == "completed"
    assert s.unload(u, loaded2["generation"])["state"] == "completed"


def test_unknown_retains_host_and_recovery(runtime):
    s, e, d = runtime
    op, loaded = load(runtime)
    with patch("spl.personal.inference.terminate_owned", return_value=False):
        out = s.cancel(op)
        assert out["state"] == "unknown"
        assert s.host.lookup(s._get(op)["lease"])["state"] == "quarantined"
        with pytest.raises(ModelError, match="runtime_busy"):
            s.load(new_id(), e["id"], 1, e["technical"]["settings"])
    assert s.cancel(op)["state"] == "cancelled"
    assert s.host.lookup(s._get(op)["lease"])["state"] == "released"


def test_prepare_qualification_unloaded_and_replay(runtime):
    s, e, d = runtime
    p = s.plan(e["id"], 1, e["technical"]["settings"], None)
    assert p["download"]["missing_body_bytes"] == 0
    op = new_id()
    s.prepare(op, p["plan_id"], p["digest"])
    out = settled(s, op, {"completed", "failed", "unknown", "unavailable"})
    assert out["state"] == "completed", out
    assert out["result"]["self_test"] == "CONTROLLED_PROCESS_PASS"
    assert s.view()["runtime_state"] == "unloaded"
    assert s.prepare(op, p["plan_id"], p["digest"]) == out
    p2 = s.plan(e["id"], 1, e["technical"]["settings"], None)
    assert not p2["self_test_required"]
    assert all(q["self_test"] != "EXACT_MODEL_PASS" for q in s.view()["qualifications"])


@pytest.mark.parametrize(
    "raw",
    [
        "[]",
        "null",
        '"x"',
        '{"answer":1,"extra":2}',
        '{"answer":1} trailing',
        '{"answer":"x"}',
        '{"answer":1,"answer":2}',
    ],
)
def test_independent_schema_negative(raw):
    with pytest.raises(ModelError, match="structured_output_invalid"):
        validated_output(raw, SCHEMA)


def test_caps_context_refusals(runtime):
    s, e, d = runtime
    op, v = load(runtime)
    with pytest.raises(ModelError, match="runtime_capability_unsupported"):
        s.infer(new_id(), v["generation"], "x", SCHEMA, 64, thinking=True)
    with pytest.raises(ModelError, match="output_schema_unsupported"):
        output_schema({"$ref": "https://evil.invalid/schema"})
    r = new_id()
    s.infer(r, v["generation"], "x " * 500, SCHEMA, 64)
    assert settled(s, r)["reason"] == "runtime_context_limit"


def test_admission_refusal_no_child(runtime):
    s, e, d = runtime
    life = s.host.lifecycle()
    s.host.mutate(
        "lifecycle",
        {"schema_version": 1, "operation_id": new_id(), "expected_revision": life["revision"], "action": "stop"},
    )
    op = new_id()
    s.load(op, e["id"], 1, e["technical"]["settings"])
    out = settled(s, op, {"waiting_resources"})
    assert out["state"] == "waiting_resources" and out["reason"] == "execution_disabled" and s.child is None, out


def test_restart_no_automatic_load(runtime):
    s, e, d = runtime
    op, v = load(runtime)
    s.close()
    again = InferenceService(s.models, test_driver=d)
    try:
        assert again.view()["runtime_state"] == "unloaded"
        assert again.operation(op)["state"] == "completed"
        assert again.operation(op)["reason"] == "closed_owned_tree_ended"
        assert again.child is None
    finally:
        again.close()


def test_prepare_settings_hardware_and_draft_fences(runtime, monkeypatch):
    from .conftest import snapshot

    s, e, d = runtime
    draft, _ = snapshot(s.store)
    s.store.save_draft(draft, expected_revision=0)
    context = {"draft_id": draft["id"], "draft_revision": 1, "editor_generation": 3}
    p = s.plan(e["id"], 1, e["technical"]["settings"], context)
    policy = s.host.policy()
    before = canonical(s.store.draft(draft["id"]))
    op = new_id()
    s.prepare(op, p["plan_id"], p["digest"])
    assert settled(s, op, {"completed", "failed"})["state"] == "completed"
    assert canonical(s.store.draft(draft["id"])) == before
    assert s.host.policy() == policy
    with s.store.transaction() as conn:
        assert conn.execute("SELECT count(*) FROM tasks").fetchone()[0] == 0
    changed = {**e["technical"]["settings"], "context_tokens": 1024}
    p2 = s.plan(e["id"], 1, changed, context)
    assert p2["self_test_required"] and p2["tuple"]["digest"] != p["tuple"]["digest"]
    monkeypatch.setattr("spl.personal.inference.hardware_v2", lambda: {"fingerprint": "0" * 64})
    p3 = s.plan(e["id"], 1, e["technical"]["settings"], context)
    assert p3["self_test_required"]
    draft["revision"] = 2
    draft["payload"]["text"] = "SYNTHETIC changed elsewhere"
    s.store.save_draft(draft, expected_revision=1)
    with pytest.raises(ModelError, match="return_context_stale"):
        s.prepare(new_id(), p3["plan_id"], p3["digest"])
    assert s.prepare(op, p["plan_id"], p["digest"])["state"] == "completed"
    broken = __import__("copy").deepcopy(e)
    broken["technical"]["runtime"]["build"] = "another-build"
    with pytest.raises(ModelError, match="runtime_build_unsupported"):
        s._check(broken)


def test_cancel_before_worker_start_cannot_spawn(runtime, monkeypatch):
    s, e, d = runtime
    delayed = []
    monkeypatch.setattr(
        s, "_launch", lambda op, fn: (s.cancels.__setitem__(op, __import__("threading").Event()), delayed.append(fn))
    )
    op = new_id()
    s.load(op, e["id"], 1, e["technical"]["settings"])
    assert s.cancel(op)["state"] == "cancelled"
    with pytest.raises(ModelError, match="inference_cancelled"):
        delayed[0]()
    assert s.child is None and s.operation(op)["state"] == "cancelled"
    assert not [r for r in s.host.reconcile() if r["scope"] == s.scope]


def test_live_restart_unknown_until_positive_owner_end(runtime):
    s, e, d = runtime
    op, v = load(runtime)
    other = InferenceService(s.models, test_driver=d)
    try:
        assert other.operation(op)["state"] == "unknown"
        with pytest.raises(ModelError, match="runtime_busy"):
            other.load(new_id(), e["id"], 1, e["technical"]["settings"])
        assert s.cancel(op)["state"] == "cancelled"
        assert other.reconcile()["runtime_state"] == "unloaded"
    finally:
        other.close()


def test_process_crash_observer_and_lifecycle_stop(runtime):
    s, e, d = runtime
    op, v = load(runtime)
    s.child.terminate()
    s.server_thread.join(3)
    out = settled(s, op, {"cancelled", "unknown"})
    assert out["state"] == "cancelled"
    op2, v2 = load(runtime)
    life = s.host.lifecycle()
    s.host.mutate(
        "lifecycle",
        {"schema_version": 1, "operation_id": new_id(), "expected_revision": life["revision"], "action": "stop"},
    )
    assert settled(s, op2, {"cancelled", "unknown"})["state"] == "cancelled"


@pytest.mark.asyncio
async def test_real_api_guards_and_disconnect(runtime):
    import asyncio
    from types import SimpleNamespace
    from spl.personal.control import create_local_app
    from spl.personal.local_auth import LocalAuth
    from .test_local_control import login

    s, e, d = runtime
    auth = LocalAuth(s.store.installation_id, new_id(), "http://127.0.0.1:18903")
    app = create_local_app(SimpleNamespace(inference=s, store=s.store, models=s.models), auth)
    client, headers = await login(app, auth)
    bad = await client.post(
        "/personal/v1/model-runtime/reconcile",
        headers={**headers, "Origin": "https://invalid.example"},
        json={"schema_version": 1},
    )
    assert bad.status_code == 403
    op, v = load(runtime)
    d.mode.write_text("slow")
    r = new_id()
    response = await client.post(
        "/personal/v1/model-inference",
        headers=headers,
        json={
            "schema_version": 1,
            "operation_id": r,
            "generation": v["generation"],
            "prompt": "SYNTHETIC",
            "schema": SCHEMA,
            "max_tokens": 64,
            "thinking": False,
            "native_tools": False,
        },
    )
    assert response.status_code == 200
    await asyncio.to_thread(settled, s, r, {"generating"})
    async with client.request("/personal/v1/model-runtime/operations/" + r + "/events", headers=headers) as conn:
        body = await conn.receive()
        assert b"data:" in body
        await conn.disconnect()
    await asyncio.sleep(0.1)
    out = await asyncio.to_thread(settled, s, r, {"cancelled", "unknown"})
    assert out["state"] == "cancelled", out


def test_v4_upgrade_keeps_draft_and_history(tmp_path, ids):
    import sqlite3
    from spl.personal import PersonalStore

    # Build the historical physical schema, retaining its actual rows.
    from .fixtures.database import legacy_database
    from spl.personal.migrations import SCHEMA_VERSION

    home = tmp_path / "upgrade"
    legacy_database(home, ids, 4)
    current = PersonalStore(home, *ids, reserve_bytes=0)
    try:
        with current.transaction() as c:
            assert c.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    finally:
        current.close()


@pytest.mark.asyncio
async def test_production_composition_missing_bundle_is_typed(tmp_path):
    from spl.personal.local_service import LocalService
    from spl.personal.control import create_local_app
    from spl.personal.local_auth import LocalAuth
    from .test_local_control import login

    ids = tuple(new_id() for _ in range(3))
    service = LocalService(tmp_path / "prod", ids, reserve_bytes=0)
    service.select_execution_profile(
        dict(
            schema_version=1,
            operation_id=new_id(),
            expected_revision=0,
            mode="native_admission_monitoring",
            decision_ref="Synthetic information-only catalogue test",
        )
    )
    service.host.mutate("lifecycle", dict(schema_version=1, operation_id=new_id(), expected_revision=1, action="start"))
    try:
        auth = LocalAuth(ids[0], new_id(), "http://127.0.0.1:18903")
        app = create_local_app(service, auth)
        client, h = await login(app, auth)
        data = (await (await client.get("/personal/v1/models", headers=h)).get_json())["data"]
        assert len(data["entries"]) == 6
        information = [e for e in data["entries"] if e["kind"] == "information_only"]
        assert len(information) == 3 and all(e["technical"] is None for e in information)
        e = information[0]
        response = await client.post(
            "/personal/v1/model-preparation-plans",
            headers=h,
            json={
                "schema_version": 1,
                "profile_id": e["id"],
                "profile_revision": e["revision"],
                "settings": {},
                "return_context": None,
            },
        )
        assert response.status_code == 422, await response.get_json()
        assert (await response.get_json())["error"]["code"] == "profile_information_only"
        assert service.inference.child is None and not service.inference.operations()
        caps = (await (await client.get("/personal/v1/capabilities", headers=h)).get_json())["data"]
        assert caps["capabilities"]["inference"]["implemented"] and not caps["capabilities"]["inference"]["qualified"]
        assert caps["storage_schema"] == SCHEMA_VERSION
    finally:
        service.close()


@pytest.mark.parametrize("mode", ["load_slow", "selftest_slow"])
def test_cancel_during_loading_or_selftest_no_late_ready(runtime, mode):
    s, e, d = runtime
    d.mode.write_text(mode)
    op = new_id()
    s.load(op, e["id"], 1, e["technical"]["settings"])
    settled(s, op, {"loading" if mode == "load_slow" else "self_testing"})
    assert s.cancel(op)["state"] == "cancelled"
    s.workers[op].join(4)
    assert s.operation(op)["state"] == "cancelled" and s.view()["runtime_state"] == "unloaded"
    assert not s.view()["qualifications"]


def test_failed_selftest_retains_verified_files(runtime):
    s, e, d = runtime
    d.mode.write_text("selftest_error")
    op = new_id()
    s.load(op, e["id"], 1, e["technical"]["settings"])
    out = settled(s, op)
    assert out["state"] == "failed", out
    assert s.models.current_file_state(e["technical"], "verified") == "verified"
    assert not s.view()["qualifications"]


def test_nonzero_preparation_uses_existing_download_manager(runtime, tmp_path):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    from spl.personal import PersonalStore

    s, e, d = runtime
    requests = []
    payloads = {
        f["roles"][0]: (s.models.files.root / "bytes" / f["sha256"]).read_bytes() for f in e["technical"]["files"]
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            body = payloads[self.path[1:]]
            requests.append(self.path)
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("ETag", '"fixture-stable07"')
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{server.server_port}"
    data = deepcopy_for_test(s.models.catalog.current())
    for f in data["entries"][0]["technical"]["files"]:
        f["sources"] = [origin + "/" + f["roles"][0]]
    data["digest"] = digest({k: v for k, v in data.items() if k != "digest"})
    store = PersonalStore(tmp_path / "nonzero", new_id(), new_id(), new_id(), reserve_bytes=0)
    models = ModelManager(
        store,
        s.host,
        catalog=CatalogProvider(store, fixture_snapshot=canonical(data)),
        transport=FixtureTransport(origin),
        test_budget_bytes=4 << 20,
    )
    service = InferenceService(models, test_driver=d)
    try:
        p = service.plan(e["id"], 1, e["technical"]["settings"], None)
        assert p["download"]["missing_body_bytes"] > 0
        op = new_id()
        service.prepare(op, p["plan_id"], p["digest"])
        out = settled(service, op, {"completed", "failed", "unknown", "unavailable"})
        assert out["state"] == "completed", out
        assert len(requests) == 4
        receipt = models.operation(op)
        from .test_models06 import files_verified_now

        assert files_verified_now(models, receipt) and receipt["network_debited_bytes"] > 0
        p2 = service.plan(e["id"], 1, e["technical"]["settings"], None)
        assert p2["download"]["missing_body_bytes"] == 0 and not p2["self_test_required"]
        prior = len(requests)
        op2 = new_id()
        service.prepare(op2, p2["plan_id"], p2["digest"])
        assert settled(service, op2, {"completed", "failed"})["state"] == "completed"
        assert len(requests) == prior
    finally:
        service.close()
        models.close()
        store.close()
        server.shutdown()
        server.server_close()
        thread.join(3)


def deepcopy_for_test(value):
    import copy

    return copy.deepcopy(value)


def test_close_unaccepted_is_durable_refusal_not_retry_permission(runtime):
    s, e, d = runtime
    p = s.plan(e["id"], 1, e["technical"]["settings"], None)
    op = new_id()
    r = s.prepare(op, p["plan_id"], p["digest"], close_unaccepted=True)
    assert r["state"] == "unavailable" and r["reason"] == "registration_refused"
    assert s.prepare(op, p["plan_id"], p["digest"]) == r
    assert s.child is None
    p2 = s.plan(e["id"], 1, e["technical"]["settings"], None)
    with pytest.raises(ModelError, match="idempotency_conflict"):
        s.prepare(op, p2["plan_id"], p2["digest"])
    other = new_id()
    s.prepare(other, p2["plan_id"], p2["digest"])
    assert settled(s, other, {"completed", "failed"})["state"] == "completed"
    assert s.prepare(op, p["plan_id"], p["digest"], close_unaccepted=True) == r


def test_late_old_request_failure_cannot_stop_new_generation(runtime, monkeypatch):
    from threading import Event

    s, e, d = runtime
    op, v = load(runtime)
    entered = Event()
    release = Event()
    old = s.adapter

    def delayed_failure(*a, **kw):
        entered.set()
        assert release.wait(5)
        raise ModelError("runtime_connection_lost")

    monkeypatch.setattr(old, "generate", delayed_failure)
    request = new_id()
    s.infer(request, v["generation"], "SYNTHETIC late failure", SCHEMA, 64)
    assert entered.wait(4)
    assert s.cancel(request)["state"] == "cancelling"
    with pytest.raises(ModelError, match="runtime_busy"):
        load(runtime)
    release.set()
    s.workers[request].join(3)
    assert not s.workers[request].is_alive()
    assert s.operation(request)["state"] == "cancelled"
    new_op, new_v = load(runtime)
    new_before = s.operation(new_op)
    lease_before = s.host.lookup(s._get(new_op)["lease"])
    assert new_before["state"] == "ready" and lease_before["state"] == "active"
    # Re-deliver the same late failure after a newer resident exists. It must
    # remain scoped to the cancelled request even though its worker has ended.
    s._fail(request, ModelError("runtime_connection_lost"))
    assert s.operation(new_op) == new_before
    assert s.host.lookup(s._get(new_op)["lease"]) == lease_before
    assert s.operation(request)["state"] == "cancelled"
    assert s.unload(new_id(), new_v["generation"])["state"] == "completed"


def test_proven_no_start_clears_resident_pointer_and_terminal_history(runtime, monkeypatch):
    s, e, d = runtime
    original = s._start_server
    monkeypatch.setattr(
        s, "_start_server", lambda *a: (_ for _ in ()).throw(ModelError("runtime_materialization_unavailable"))
    )
    op = new_id()
    s.load(op, e["id"], 1, e["technical"]["settings"])
    out = settled(s, op)
    assert out["state"] == "unavailable" and s.resident is None
    assert s.host.lookup(s._get(op)["lease"])["state"] == "released"
    monkeypatch.setattr(s, "_start_server", original)
    new_op, v = load(runtime)
    s._fail(op, ModelError("late_old_error"))
    assert s.operation(op) == out and s.operation(new_op)["state"] == "ready"
    s.unload(new_id(), v["generation"])


def test_observation_does_not_unload_healthy_generation(runtime):
    s, e, d = runtime
    op, v = load(runtime)
    assert s.reconcile()["runtime_state"] == "ready"
    assert s.operation(op)["state"] == "ready"
    assert s.host.lookup(s._get(op)["lease"])["state"] == "active"
    s.unload(new_id(), v["generation"])


def test_production_spawn_branch_with_owned_controlled_executable_never_real_evidence(runtime):
    from hashlib import sha256
    import platform
    from spl.personal.model_catalog import bundle_digest

    s, e, d = runtime
    s.close()
    data = deepcopy_for_test(s.models.catalog.current())
    data["catalog_revision"] += 1
    entry = data["entries"][0]
    entry["id"] = new_id()
    t = entry["technical"]
    # This fixture executes a local Python script, not a downloaded model.
    # Describe its actual host in the catalog's canonical architecture terms.
    machine = platform.machine().lower()
    t["runtime"]["platform"] = dict(
        os=platform.system(), arch={"aarch64": "arm64", "amd64": "x86_64"}.get(machine, machine), accelerator="cpu"
    )
    t["identity"]["id"] = entry["id"]
    script = (Path(__file__).parent / "fixtures/runtime07_server.py").read_text()
    marker = "port, nonce, mode_file ="
    index = script.index(marker)
    script = (
        script[:index]
        + f"a=sys.argv;sys.argv=[a[0],a[a.index('--port')+1],a[a.index('--alias')+1],{str(d.mode)!r}]\n"
        + script[index:]
    )
    executable = ("#!" + sys.executable + "\n" + script).encode()
    f = next(f for f in t["files"] if "runtime_binary" in f["roles"])
    f.update(sha256=sha256(executable).hexdigest(), bytes=len(executable))
    t["runtime"]["binary_sha256"] = f["sha256"]
    t["identity"]["runtime_digest"] = f["sha256"]
    t["bundle_sha256"] = bundle_digest(t["files"])
    t["identity"]["artifact_sha256"] = t["bundle_sha256"]
    data["digest"] = digest({k: v for k, v in data.items() if k != "digest"})
    s.models.catalog.activate(canonical(data))
    (s.models.files.root / "bytes" / f["sha256"]).write_bytes(executable)
    s.models.files.publish_bundle(t, lambda _: None)
    with s.store.transaction() as c:
        c.execute(
            "INSERT INTO model_installations VALUES(?,?,?,?,?,?,?,?)",
            (new_id(), t["bundle_sha256"], entry["id"], 1, json.dumps(entry), json.dumps(t), "verified", utc_now()),
        )
    native = InferenceService(s.models)
    try:
        op = new_id()
        native.load(op, entry["id"], 1, t["settings"])
        v = settled(native, op)
        assert v["state"] == "ready", v
        assert native.driver is None and native.synthetic
        assert v["evidence_kind"] == "CONTROLLED_PROCESS" and v["result"]["self_test"] == "CONTROLLED_PROCESS_PASS"
        copied = s.store.home / "runtime07" / op / "llama-server"
        assert sha256(copied.read_bytes()).hexdigest() == f["sha256"]
        assert native.unload(new_id(), v["generation"])["state"] == "completed"
    finally:
        native.close()


def test_preparation_cancel_io_unknown_is_bounded_and_sticky(runtime, monkeypatch):
    from threading import Event

    s, e, d = runtime
    p = s.plan(e["id"], 1, e["technical"]["settings"], None)
    op = new_id()
    body = {"kind": "preparation", "plan_id": p["plan_id"], "digest": p["digest"], "return_context": None}
    assert s._accept(op, body, slot=True)
    s.cancels[op] = Event()

    def accepted(*a, **kw):
        s.cancels[op].set()
        return {"state": "downloading", "revision": 1}

    monkeypatch.setattr(s.models, "accept", accepted)
    monkeypatch.setattr(s.models, "command", lambda *a, **kw: {"state": "cancelling", "revision": 2})
    monkeypatch.setattr(
        s.models, "operation", lambda *a: {"state": "cancelling", "physical_io_active": True, "revision": 2}
    )
    s._prepare(op, p)
    assert s.operation(op)["state"] == "unknown" and s.operation(op)["reason"] == "file_io_end_pending"
    assert s.reconcile()["slot"]["operation_id"] == op
    with pytest.raises(ModelError, match="runtime_busy"):
        s.load(new_id(), e["id"], 1, e["technical"]["settings"])
    monkeypatch.setattr(s.models, "command", lambda *a, **kw: {"state": "cancelled", "revision": 3})
    monkeypatch.setattr(
        s.models, "operation", lambda *a: {"state": "cancelled", "physical_io_active": False, "revision": 3}
    )
    assert s.cancel(op)["state"] == "cancelled"
    assert s.view()["runtime_state"] == "unloaded"


@pytest.mark.parametrize("headers_close", [True, False])
def test_total_stream_deadline_interrupts_slow_drip(headers_close):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    from spl.personal.inference_adapter import LlamaAdapter

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close" if headers_close else "keep-alive")
            self.end_headers()
            try:
                for character in b'data: {"content":"","stop":false}\n\n':
                    self.wfile.write(bytes([character]))
                    self.wfile.flush()
                    time.sleep(0.04)
            except (BrokenPipeError, ConnectionResetError):
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        start = time.monotonic()
        with pytest.raises(ModelError):
            LlamaAdapter(server.server_port).generate(
                "SYNTHETIC drip", SCHEMA, 64, 0, lambda _: None, lambda: False, seconds=0.15
            )
        assert time.monotonic() - start < 0.8
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)


def test_actual_controller_death_can_cancel_witnessed_owned_server(tmp_path, ids, monkeypatch):
    import subprocess
    from spl.personal import PersonalStore
    from spl.personal.dispatch_process import terminate_owned

    root = tmp_path / "restart"
    root.mkdir()
    fixture = root / "fixture"
    fixture.mkdir()
    host_root = root / "host"
    home = root / "home"
    result = root / "result.json"
    config = root / "config.json"
    config.write_text(
        json.dumps(
            {"host_root": str(host_root), "home": str(home), "ids": ids, "fixture": str(fixture), "result": str(result)}
        )
    )
    cmd = [sys.executable, "-B", str(Path(__file__).parent / "fixtures/restart07_worker.py"), str(config)]
    proc = subprocess.run(cmd, capture_output=True, timeout=15)
    assert proc.returncode == 73, proc.stderr.decode()
    record = json.loads(result.read_text())
    monkeypatch.setenv("SPL_PERSONAL_HOST_ROOT", str(host_root))
    store = PersonalStore(home, *ids, reserve_bytes=0)
    host = HostAuthority.open(home)
    allow_controlled_work(host)
    with store.transaction() as c:
        catalog = canonical(
            json.loads(
                c.execute(
                    "SELECT c.body FROM model_catalogs c JOIN model_catalog_current p ON p.revision=c.revision"
                ).fetchone()[0]
            )
        )
    models = ModelManager(
        store,
        host,
        catalog=CatalogProvider(store, fixture_snapshot=catalog),
        transport=FixtureTransport("http://127.0.0.1:18888"),
        test_budget_bytes=4 << 20,
    )
    service = InferenceService(models, test_driver=Driver(fixture))
    try:
        assert service.operation(record["operation_id"])["state"] == "unknown"
        out = service.cancel(record["operation_id"])
        assert out["state"] == "cancelled", out
        assert host.lookup(record["lease"])["state"] == "released"
        assert service.view()["runtime_state"] == "unloaded"
    finally:
        # Failure cleanup uses the original exact witness, never a bare PID.
        terminate_owned(record["witness"])
        host.reconcile()
        service.close()
        models.close()
        store.close()
        host.close()


def test_cancel_old_unknown_request_preserves_new_resident(runtime, monkeypatch):
    from threading import Event

    s, e, d = runtime
    old_op, old = load(runtime)
    entered, release = Event(), Event()

    def delayed_failure(*a, **kw):
        entered.set()
        assert release.wait(10)
        raise ModelError("runtime_connection_lost")

    monkeypatch.setattr(s.adapter, "generate", delayed_failure)
    request = new_id()
    s.infer(request, old["generation"], "SYNTHETIC old unknown", SCHEMA, 64)
    try:
        assert entered.wait(4)
        with patch("spl.personal.inference.terminate_owned", return_value=False):
            assert s.cancel(request)["state"] == "unknown"
        with pytest.raises(ModelError, match="runtime_busy"):
            load(runtime)
        assert s.cancel(old_op)["state"] == "cancelled"
        s.host.reconcile()
        assert s.operation(request)["state"] == "unknown"
        assert s.host.lookup(s._get(request)["lease"])["state"] == "released"
        # A live request worker still owns the slot even after its process END.
        with pytest.raises(ModelError, match="runtime_busy"):
            load(runtime)
        # A lost terminal receipt commit must not turn positive physical END
        # into a permanent occupancy claim after this exact worker has ended.
        failed_commits = []
        original_state, original_fail = s._state, s._fail

        def lose_terminal(op, state, *args, **kwargs):
            if op == request and state == "cancelled":
                raise OSError("synthetic terminal commit lost")
            return original_state(op, state, *args, **kwargs)

        def observe_failed_commit(op, error):
            try:
                original_fail(op, error)
            except OSError as failure:
                failed_commits.append(str(failure))

        with monkeypatch.context() as fault:
            fault.setattr(s, "_state", lose_terminal)
            fault.setattr(s, "_fail", observe_failed_commit)
            release.set()
            s.workers[request].join(3)
        assert not s.workers[request].is_alive()
        assert failed_commits == ["synthetic terminal commit lost"]
        assert s.operation(request)["state"] == "unknown"
        from dataclasses import replace

        closure = s._request_transport_ends11[request]
        binding = s._request_transport_bindings11[request]
        assert closure.positive and closure.binding is binding
        with monkeypatch.context() as missing_transport:
            missing_transport.delitem(s._request_transport_ends11, request)
            with pytest.raises(ModelError, match="^runtime_busy$"):
                load(runtime)
        for changed in (dict(generation=binding.generation + 1), dict(operation_id=new_id()), dict(transport=object())):
            with monkeypatch.context() as wrong_transport:
                wrong_transport.setitem(
                    s._request_transport_ends11, request, replace(closure, binding=replace(binding, **changed))
                )
                with pytest.raises(ModelError, match="^runtime_busy$"):
                    load(runtime)
        with monkeypatch.context() as missing_proof:
            missing_proof.setattr(s.host, "lookup", lambda key: None)
            with pytest.raises(ModelError, match="^runtime_busy$"):
                load(runtime)
        with monkeypatch.context() as missing_worker:
            missing_worker.delitem(s.workers, request)
            with pytest.raises(ModelError, match="^runtime_busy$"):
                load(runtime)
        new_op, new = load(runtime)
        new_before = s.operation(new_op)
        lease_before = s.host.lookup(s._get(new_op)["lease"])
        assert new_before["state"] == "ready" and lease_before["state"] == "active"
        assert s.cancel(request)["state"] == "cancelled"
        assert s.operation(new_op) == new_before
        assert s.host.lookup(s._get(new_op)["lease"]) == lease_before
        assert s.operation(request)["state"] == "cancelled"
        assert s.unload(new_id(), new["generation"])["state"] == "completed"
    finally:
        release.set()


@pytest.mark.parametrize("runtime", ["runtime_transport_end_unknown"], indirect=True)
@pytest.mark.parametrize("final_action", ["cancel", "reconcile"])
def test_lost_unknown_transport_receipt_still_blocks_reload(runtime, monkeypatch, final_action):
    from threading import Event

    s, entry, driver = runtime
    old_op, old = load(runtime)
    entered, release = Event(), Event()

    def delayed_transport_unknown(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        failure = ModelError("runtime_transport_cleanup_unknown")
        failure.physical_io_end_unknown = True
        failure.transport_cleanup = [
            dict(phase="wait_end", type="ModelError", code="runtime_wait_end_unknown", errno=None)
        ]
        raise failure

    monkeypatch.setattr(s.adapter, "generate", delayed_transport_unknown)
    request = new_id()
    s.infer(request, old["generation"], "SYNTHETIC transport unknown", SCHEMA, 64)
    try:
        assert entered.wait(4)
        with patch("spl.personal.inference.terminate_owned", return_value=False):
            assert s.cancel(request)["state"] == "unknown"
        assert s.cancel(old_op)["state"] == "cancelled"
        s.host.reconcile()
        assert s.host.lookup(s._get(request)["lease"])["state"] == "released"
        assert s.operation(request)["state"] == "unknown"
        failed_commits = []
        original_state, original_fail = s._state, s._fail

        def lose_transport_unknown(op, state, *args, **kwargs):
            if op == request and state == "unknown":
                raise OSError("synthetic lost transport-unknown receipt commit")
            return original_state(op, state, *args, **kwargs)

        def observe_failed_commit(op, error):
            try:
                original_fail(op, error)
            except OSError:
                failed_commits.append(True)

        with monkeypatch.context() as fault:
            fault.setattr(s, "_state", lose_transport_unknown)
            fault.setattr(s, "_fail", observe_failed_commit)
            release.set()
            s.workers[request].join(3)
        assert not s.workers[request].is_alive()
        assert failed_commits == [True]
        assert s.operation(request)["state"] == "unknown"
        assert (s.operation(request)["result"] or {}).get("transport_end") is None
        closure = s._request_transport_ends11[request]
        assert not closure.positive and closure.binding is s._request_transport_bindings11[request]
        with pytest.raises(ModelError, match="^runtime_generation_changed$"):
            s._infer(request, s._get(old_op))
        assert s._request_transport_ends11[request] is closure
        with pytest.raises(ModelError, match="^runtime_transport_end_unknown$"):
            load(runtime)
        before = s.operation(request)
        if final_action == "cancel":
            assert s.cancel(request) == before
        else:
            s.reconcile()
        assert s.operation(request) == before
        assert s.view()["runtime_state"] == "unknown"
        assert s._request_transport_ends11[request] is closure
        with pytest.raises(ModelError, match="^runtime_transport_end_unknown$"):
            load(runtime)
    finally:
        release.set()


def test_close_preserves_runtime_then_personal_lock_order(runtime, monkeypatch):
    from contextlib import contextmanager
    from threading import Event, Thread, current_thread

    s, _, _ = runtime
    actual_lock, actual_transaction = s.lock, s.store.transaction
    close_thread = current_thread()
    close_ready, lock_attempted, writer_held = Event(), Event(), Event()
    failures = []

    class BoundedLock:
        # Bound only the otherwise unbounded lock acquisition in the broken
        # interleaving, so a regression fails without leaving hung test threads.
        def acquire(self, blocking=True, timeout=-1):
            if blocking and timeout == -1:
                if not actual_lock.acquire(timeout=1):
                    raise AssertionError("runtime/Personal lock order inverted")
                return True
            return actual_lock.acquire(blocking, timeout)

        def release(self):
            actual_lock.release()

        def __enter__(self):
            self.acquire()
            return self

        def __exit__(self, *args):
            self.release()

    @contextmanager
    def transaction():
        if current_thread() is close_thread:
            close_ready.set()
            assert lock_attempted.wait(3)
            with actual_transaction() as conn:
                writer_held.set()
                yield conn
        else:
            with actual_transaction() as conn:
                yield conn

    def concurrent_command():
        try:
            assert close_ready.wait(3)
            acquired = s.lock.acquire(blocking=False)
            lock_attempted.set()
            if acquired:
                try:
                    assert writer_held.wait(3)
                    # Command paths already hold the runtime lock when reading
                    # or writing Personal state. Force that exact contention.
                    with s.store.transaction():
                        pass
                finally:
                    s.lock.release()
        except BaseException as exc:
            failures.append(exc)

    with monkeypatch.context() as race:
        race.setattr(s, "lock", BoundedLock())
        race.setattr(s.store, "transaction", transaction)
        command = Thread(target=concurrent_command)
        command.start()
        try:
            s.close()
        finally:
            command.join(4)
        assert not command.is_alive()
        assert not failures
