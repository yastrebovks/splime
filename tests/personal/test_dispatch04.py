"""Stage04: real SQLite/Registry/Core subprocess, closed HTTP and ledger boundaries."""

import asyncio
import os
from pathlib import Path
import sys
import time

import pytest

from spl.personal.control import create_local_app
from spl.personal.dispatch_contract import data_schema, document
from spl.personal.errors import PersonalError
from spl.personal.migrations import SCHEMA_VERSION
from spl.personal.launcher import identity
from spl.personal.local_auth import LocalAuth
from spl.personal.local_service import LocalService
from spl.personal.validation import new_id

YAML = """- !DFunction
  name: dispatch04
  inputs:
  - name: text
    type: str
  outputs:
  - name: default
    type: dict
  body: |-
    import os
    return {"text": text, "pid": os.getpid()}
"""
SCHEMA = {
    "type": "object",
    "properties": {"text": {"type": "string", "maxLength": 4096}, "pid": {"type": "integer", "minimum": 1}},
    "required": ["text", "pid"],
    "additionalProperties": False,
}


@pytest.fixture
def dispatch_service(tmp_path):
    home = tmp_path / "service"
    home.mkdir(mode=0o700)
    ids = identity(home)
    s = LocalService(home, ids, reserve_bytes=0)
    s.registry.store.register_env("test", sys.executable)
    obj = s.registry.store.register_object("dispatch04", "dispatch04", "test", yaml_text=YAML)
    version = obj["version_id"]
    profile = s.store.configure_profile(s.registry.store.get_object_version(version), result_schema=SCHEMA)
    s.host.select_execution_profile(
        dict(
            schema_version=1,
            operation_id=new_id(),
            expected_revision=0,
            mode="native_admission_monitoring",
            decision_ref="Synthetic owned dispatch regression",
        )
    )
    life = s.host.lifecycle()
    s.host.mutate(
        "lifecycle",
        dict(
            schema_version=1,
            operation_id=new_id(),
            expected_revision=life["revision"],
            action="start",
        ),
    )
    s.close()
    s = LocalService(home, ids, reserve_bytes=0, dispatch_profile=profile)
    # Stage05 lifecycle starts disabled; trusted fixture explicitly starts execution.
    s.engine.enable()
    yield s, version, profile
    s.close()


def accepted(s, version, text="SYNTHETIC real Core fixture"):
    v = s.save({"id": None, "expected_revision": 0, "text": text, "core_version_id": version})
    key = new_id()
    s.intent(
        {
            "request_key": key,
            "request_digest": v["request_digest"],
            "draft_id": v["draft"]["id"],
            "draft_revision": 1,
            "core_version_id": version,
            "summary_digest": v["summary"]["summary_digest"],
        }
    )
    return s.admit(key, v["request_digest"])["task"]


def test_actual_core_result_bound_before_terminal(dispatch_service):
    s, v, p = dispatch_service
    t = accepted(s, v)
    result = s.dispatch_task(
        t["id"], {"expected_revision": t["revision"], "capability_version": 1, "profile_digest": p}
    )
    assert result["execution"]["run_id"]
    for _ in range(200):
        result = s.engine.reconcile(t["id"])
        if result["task"]["state"] in {"succeeded", "failed", "needs_review"}:
            break
        time.sleep(0.05)
    assert result["task"]["state"] == "succeeded"
    output = s.task_result(t["id"])
    assert output["value"]["pid"] != os.getpid()
    assert output["value"]["text"] == t["original_request"]
    d = s.store.dispatch(t["id"])
    run = s.registry.store.get_run(d["run_id"])
    assert run["status"] == "succeeded"
    assert Path(run["run_dir"], "personal-core-done.json").is_file()
    assert (
        s.dispatch_task(t["id"], {"expected_revision": t["revision"], "capability_version": 1, "profile_digest": p})[
            "task"
        ]
        == result["task"]
    )
    assert len(s.registry.store.list_runs()) == 1
    with s.store.transaction() as c:
        assert c.execute("SELECT count(*) FROM action_ledger WHERE task_id=?", (t["id"],)).fetchone()[0] == 1
        assert c.execute("SELECT state FROM outbox WHERE task_id=?", (t["id"],)).fetchone()[0] == "acked"


def test_saved_result_readable_without_execution_profile(dispatch_service):
    s, v, profile = dispatch_service
    t = accepted(s, v)
    s.dispatch_task(t["id"], {"expected_revision": t["revision"], "capability_version": 1, "profile_digest": profile})
    for _ in range(200):
        s.engine.reconcile(t["id"])
        if s.store.task(t["id"])["state"] == "succeeded":
            break
        time.sleep(0.05)
    original = s.task_result(t["id"])
    home, ids = s.store.home, (s.store.installation_id, s.store.project_id, s.store.owner_id)
    # A second read-only composition has no engine and cannot start/retry.
    s.close()
    with_service = LocalService(home, ids, reserve_bytes=0, task_executor=False)
    try:
        assert with_service.engine is None
        assert with_service.task_result(t["id"]) == original
        assert with_service.task_view(t["id"])["execution"]["allowed_actions"] == []
    finally:
        with_service.close()


@pytest.mark.parametrize(
    "mutation", ["capability", "extra", "bool_revision", "foreign_profile", "text_size", "paused", "revoked"]
)
def test_prepare_refusal_preserves_admission(dispatch_service, mutation):
    s, v, p = dispatch_service
    t = accepted(s, v, "x" * 4097 if mutation == "text_size" else "SYNTHETIC")
    body = {"expected_revision": t["revision"], "capability_version": 1, "profile_digest": p}
    if mutation == "capability":
        body["capability_version"] = 99
    if mutation == "extra":
        body["grant"] = {}
    if mutation == "bool_revision":
        body["expected_revision"] = True
    if mutation == "foreign_profile":
        body["profile_digest"] = "f" * 64
    if mutation == "paused":
        s.store.set_execution_gates(enabled=True, paused=True)
    if mutation == "revoked":
        s.store.set_profile_permission(p, expected_revision=1, revoked=True)
    before = s.store.task(t["id"])
    with pytest.raises(PersonalError):
        s.dispatch_task(t["id"], body)
    assert s.store.task(t["id"]) == before
    assert s.store.dispatch(t["id"]) is None
    assert s.registry.store.list_runs() == []


def test_enable_preserves_persistent_paused_gate(dispatch_service):
    s, _, _ = dispatch_service
    s.store.set_execution_gates(enabled=True, paused=True)
    s.engine.enable()
    with s.store.transaction() as c:
        assert c.execute("SELECT paused FROM dispatch_control").fetchone()[0] == 1


def test_cancel_queued_and_terminal_repeat(dispatch_service):
    s, v, _ = dispatch_service
    t = accepted(s, v)
    out = s.engine.cancel(t["id"], t["revision"])
    assert out["task"]["state"] == "cancelled"
    assert s.registry.store.list_runs() == []
    assert s.engine.cancel(t["id"], t["revision"]) == out
    assert s.engine.reconcile(t["id"]) == out


@pytest.mark.parametrize(
    "schema",
    [
        {"$ref": "https://example.test"},
        {"type": "object", "additionalProperties": True, "properties": {}},
        {"type": "array", "items": {"type": "string"}},
    ],
)
def test_result_schema_cannot_retrieve_or_grow_unbounded(schema):
    with pytest.raises(PersonalError):
        data_schema(schema)


def test_dispatch_schema_is_closed_and_packaged(dispatch_service):
    s, v, p = dispatch_service
    t = accepted(s, v)
    d = s.store.prepare_dispatch(t["id"], p, expected_revision=t["revision"])
    assert document("dispatch_document", d["document"]) == d["document"]
    for bad in [
        dict(d["document"], unexpected=True),
        dict(d["document"], key=new_id()),
        dict(d["document"], arguments={"text": "ok", "path": "/tmp"}),
    ]:
        with pytest.raises(PersonalError):
            if "unexpected" in bad or "path" in bad["arguments"]:
                document("dispatch_document", bad)
            else:
                s.engine.admission.admit(bad)


async def http_client(s):
    auth = LocalAuth(s.store.installation_id, new_id(), "http://127.0.0.1:18904")
    app = create_local_app(s, auth)
    client = app.test_client()
    response = await client.post(
        "/personal/v1/bootstrap/exchange",
        headers={"Host": "127.0.0.1:18904", "Origin": auth.origin},
        json={"code": auth.issue_code(), "installation_id": auth.installation, "generation": auth.generation},
    )
    value = (await response.get_json())["data"]
    return client, {
        "Host": "127.0.0.1:18904",
        "Origin": auth.origin,
        "X-CSRF-Token": value["csrf"],
        "X-SPL-Generation": auth.generation,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["csrf", "origin", "capability", "extra", "unauth", "foreign_task"])
async def test_http_dispatch_closed_authority(dispatch_service, bad):
    s, v, p = dispatch_service
    t = accepted(s, v)
    client, headers = await http_client(s)
    body = {"expected_revision": t["revision"], "capability_version": 1, "profile_digest": p}
    tid = t["id"]
    if bad == "csrf":
        headers["X-CSRF-Token"] = "bad"
    if bad == "origin":
        headers["Origin"] = "http://other.invalid"
    if bad == "capability":
        body["capability_version"] = 990
    if bad == "extra":
        body["controller_epoch"] = 1
    if bad == "unauth":
        client = create_local_app(
            s, LocalAuth(s.store.installation_id, new_id(), "http://127.0.0.1:18904")
        ).test_client()
    if bad == "foreign_task":
        tid = new_id()
    response = await client.post(f"/personal/v1/tasks/{tid}/dispatch", headers=headers, json=body)
    assert response.status_code in {400, 401, 403, 404}
    assert s.store.task(t["id"]) == t
    assert not s.registry.store.list_runs()


@pytest.mark.asyncio
async def test_http_real_dispatch_result_and_cancel_intent(dispatch_service):
    s, v, p = dispatch_service
    t = accepted(s, v)
    client, headers = await http_client(s)
    caps = (await (await client.get("/personal/v1/capabilities", headers=headers)).get_json())["data"]
    assert (caps["http_design_revision"], caps["storage_schema"]) == (9, SCHEMA_VERSION)
    r = await client.post(
        f"/personal/v1/tasks/{t['id']}/dispatch",
        headers=headers,
        json={"expected_revision": t["revision"], "capability_version": 1, "profile_digest": p},
    )
    assert r.status_code == 200
    for _ in range(200):
        await client.post(f"/personal/v1/tasks/{t['id']}/reconcile", headers=headers, json={})
        view = (await (await client.get(f"/personal/v1/tasks/{t['id']}", headers=headers)).get_json())["data"]
        if view["task"]["state"] == "succeeded":
            break
        await asyncio.sleep(0.05)
    assert view["task"]["state"] == "succeeded"
    result = await client.get(f"/personal/v1/tasks/{t['id']}/result", headers=headers)
    assert result.status_code == 200
    assert (await result.get_json())["data"]["value"]["text"] == t["original_request"]
    await client.post(f"/personal/v1/tasks/{t['id']}/cancel", headers=headers, json={"expected_revision": 1})
    assert s.store.task(t["id"]) == view["task"]


def test_concurrent_commit_B_cancel_returns_original_receipt(dispatch_service):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    s, version, profile = dispatch_service
    t = accepted(s, version)
    d = s.store.prepare_dispatch(t["id"], profile, expected_revision=t["revision"])
    from spl.personal.dispatch_store import DispatchStore
    from spl.personal.dispatch import DispatchEngine
    from types import SimpleNamespace

    # A second SQL connection shares the one controller; two LocalService
    # controllers for the same home are intentionally refused.
    second_store = DispatchStore(
        s.store.home,
        s.store.installation_id,
        s.store.project_id,
        s.store.owner_id,
        core_version_exists=s.registry.exists,
        reserve_bytes=0,
    )
    second_engine = DispatchEngine(second_store, s.registry.store, profile, host=s.host)
    other = SimpleNamespace(engine=second_engine, close=lambda: (second_engine.close(), second_store.close()))
    in_B, release = Event(), Event()

    def fault(point):
        if point == "dispatch_B_before_commit":
            in_B.set()
            assert release.wait(5)

    s.engine.admission.fault = fault
    try:
        with ThreadPoolExecutor(2) as pool:
            delivering = pool.submit(s.engine.admission.admit, d["document"])
            assert in_B.wait(5)
            cancel = pool.submit(other.engine.cancel, t["id"], s.store.task(t["id"])["revision"])
            time.sleep(0.05)
            assert not cancel.done()  # same durable admission fence, another connection
            release.set()
            receipt = delivering.result(timeout=5)
            returned = cancel.result(timeout=5)
            assert returned["execution"]["run_id"] == receipt["run_id"]
        for _ in range(200):
            value = other.engine.reconcile(t["id"])
            if value["task"]["state"] == "cancelled":
                break
            time.sleep(0.025)
        assert value["task"]["state"] == "cancelled"
        assert value["task"]["budget"]["active_ms"] == 0
        assert not value["task"]["effect_hold_refs"]
        run = s.registry.store.get_run(receipt["run_id"])
        assert not Path(run["run_dir"], "personal-start.json").exists()
        assert len(s.registry.store.list_runs()) == 1
    finally:
        release.set()
        other.close()


def test_persisted_cancel_without_dispatch_recovers_once(dispatch_service):
    s, v, _ = dispatch_service
    t = accepted(s, v)
    s.store.request_cancel(t["id"], expected_revision=t["revision"])
    assert s.engine.view(t["id"])["execution"]["allowed_actions"] == ["reconcile"]
    recovered = s.engine.reconcile(t["id"])
    assert recovered["task"]["state"] == "cancelled"
    assert recovered["task"]["budget"]["reserved_actions"] == 0
    events = s.store.events(t["id"])
    for _ in range(3):
        assert s.engine.cancel(t["id"], 1) == recovered
        assert s.engine.reconcile(t["id"]) == recovered
        assert s.store.events(t["id"]) == events
    assert s.registry.store.list_runs() == []
    assert s.store.dispatch(t["id"]) is None


def test_no_dispatch_does_not_prove_no_legacy_start(dispatch_service):
    s, v, _ = dispatch_service
    t = accepted(s, v)
    s.store.transition(
        t["id"],
        expected_revision=t["revision"],
        state="running",
        reason="legacy_start",
        proof={"kind": "start_guards", "digest": "a" * 64},
    )
    current = s.store.task(t["id"])
    s.store.request_cancel(t["id"], expected_revision=current["revision"])
    before = s.store.task(t["id"])
    with pytest.raises(PersonalError, match="receipt_pending"):
        s.engine.reconcile(t["id"])
    assert s.store.task(t["id"]) == before


def test_public_event_projection_is_structural_and_preserves_internal_bytes():
    from copy import deepcopy
    from spl.personal.public_events import public_event

    original = {
        "task_id": new_id(),
        "seq": 12,
        "kind": "process_started",
        "created_at": "2026-11-02T10:00:00Z",
        "body": {
            "attempt_id": new_id(),
            "run_id": "a" * 32,
            "epoch": 7,
            "process": {"command": ["/private/runtime", "--nonce", "secret-witness"], "pid": 123},
            "future_private": {"path": "/private/run"},
        },
    }
    before = deepcopy(original)
    safe = public_event(original)
    assert safe["body"] == {k: original["body"][k] for k in ["attempt_id", "run_id"]}
    assert original == before
    unknown = public_event({**original, "kind": "future_private_kind"})
    assert unknown["kind"] == "unknown" and unknown["body"] == {}
    assert unknown["seq"] == 12
    question = {
        "id": new_id(),
        "task_id": original["task_id"],
        "revision": 1,
        "text": "User text nonce stays unchanged",
        "answered": False,
        "private": {"path": "/private"},
    }
    safe_question = public_event({**original, "kind": "question", "body": {"question": question}})
    assert safe_question["body"]["question"]["text"] == question["text"]
    assert "private" not in safe_question["body"]["question"]
