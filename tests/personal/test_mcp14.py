"""Stage14: real shared store/controller, explicit METADATA_ONLY runtime seam.

No guest, physical Host, qualification, external effect or approval proof.
Actual installed stdio is tested separately from this software fixture.
"""

import asyncio
import copy
import json
from datetime import timedelta
from types import SimpleNamespace
from pathlib import Path

import pytest
from .test_qualification_attempts12 import setup as setup
from spl.personal import new_id, digest, PersonalError
from spl.personal.database import encode, decode
from spl.personal.local_auth import LocalAuth, LocalFailure
from spl.personal.control import create_local_app
from spl.personal.task_executor import TaskExecutor
from spl.personal.validation import utc_now, timestamp


@pytest.fixture
def mcp(setup, monkeypatch):
    s, wire, doc, suite, req, profile, runtime = setup
    # Match the installed launcher contract for the private AF_UNIX control.
    monkeypatch.chdir(s.store.home)
    evidence = dict(
        suite_ref={k: suite[k] for k in ("id", "revision", "digest")}, runtime={"fixture": "METADATA_ONLY14"}
    )
    approval = dict(
        solution_ref=dict(id=doc["solution"]["id"], revision=1, digest=doc["digest"]),
        evidence=evidence,
        actor=s.store.owner_id,
        scope="private_exact_revision",
        grants_created=0,
    )
    approval["digest"] = digest(approval)
    event = dict(
        state="approved",
        ordinal=1,
        manifest_digest=doc["digest"],
        approval=approval,
        evidence=evidence,
        actor=s.store.owner_id,
        recorded_at=utc_now(),
    )
    with s.store.transaction() as c:
        c.execute("INSERT INTO solution12_lifecycle VALUES(?,?,?,?)", (doc["solution"]["id"], 1, 1, encode(event)))
    s.engine.close()
    s.engine = TaskExecutor(s)  # No thread: accepted Tasks remain queued.
    fake = SimpleNamespace(
        profile=profile,
        identity=lambda: evidence["runtime"],
        require_current=lambda: None,
        require_solution=lambda *a, **kw: None,
    )
    s.solution_environment85 = SimpleNamespace(for_ref=lambda ref: fake, runtimes={})

    class MemorySecrets:
        def __init__(self):
            self.data = {}

        def put(self, key, value):
            self.data["file:" + key] = value
            return "file:" + key

        def get(self, ref):
            return self.data[ref]

        def delete(self, ref):
            self.data.pop(ref, None)

    s.mcp._secrets = MemorySecrets()
    ref = approval["solution_ref"]
    body = dict(
        operation_id=new_id(),
        id=new_id(),
        name="Software MCP14",
        exports=[
            dict(
                solution_ref=ref,
                argument_constraints={
                    "type": "object",
                    "properties": {"text": {"type": "string", "enum": ["second"]}},
                    "required": ["text"],
                    "additionalProperties": False,
                },
            )
        ],
        budget_limits=dict(max_tokens=1, max_actions=6, max_active_ms=180000, wall_seconds=600),
        expires_at=(timestamp(utc_now()) + timedelta(hours=1)).isoformat().replace("+00:00", "Z"),
    )
    return s, wire, body


def connect(s, body):
    view = s.mcp.create(body)
    d = s.mcp.credential_descriptor(body["id"])
    token = s.mcp.exchange(body["id"], d["generation"], s.mcp.secrets.get(d["secret_ref"]), source="harness")
    return view, token


def call(body):
    return dict(operation_key=new_id(), solution_ref=body["exports"][0]["solution_ref"], arguments={"text": "second"})


def test_default_create_secret_projection_no_task_and_replay(mcp):
    s, w, b = mcp
    assert s.mcp.list() == [] and not s.mcp.sessions
    view, token = connect(s, b)
    assert s.mcp.create(b) == view and not s.tasks() and not w.calls
    assert "secret_ref" not in str(view) and "credential_hash" not in str(view)
    assert all(v not in str(view) for v in s.mcp.secrets.data.values())
    assert s.mcp.config(b["id"])["available"] is False
    assert s.mcp.options()["exports"][0]["solution_ref"] == b["exports"][0]["solution_ref"]
    assert s.mcp.handshake(token, dict(name="fixture", version="1"))["tasks_created"] == 0
    assert s.mcp.get(b["id"])["last_handshake"]["source"] == "harness" and not s.tasks()


def test_shared_accept_duplicate_ledger_cancel_scope_and_disconnect(mcp):
    s, w, b = mcp
    view, token = connect(s, b)
    request = call(b)
    out = s.mcp.invoke(token, request)
    assert out["status"] == "accepted"
    assert s.mcp.invoke(token, request) == out
    lookup = s.mcp.operation(b["id"], request["operation_key"])
    assert lookup["task_id"] == out["task_id"] and lookup["handle"] == out["handle"]
    with s.store.transaction() as c:
        assert c.execute("SELECT count(*) FROM tasks").fetchone()[0] == 1
        assert c.execute("SELECT count(*) FROM action_ledger").fetchone()[0] == 1
        grant = decode(c.execute("SELECT body FROM grants").fetchone()[0])
    assert (
        grant["caller_id"] == b["id"] and grant["parent_authorization_ref"] and grant["root_task_id"] == out["task_id"]
    )
    s.solution_execution.guard(out["task_id"])
    with pytest.raises(PersonalError):
        s.mcp.invoke(token, dict(request, arguments={"text": "other"}))
    other = copy.deepcopy(b)
    other.update(id=new_id(), operation_id=new_id(), name="Other")
    _, other_token = connect(s, other)
    with pytest.raises(PersonalError):
        s.mcp.status(other_token, out["handle"])
    s.mcp.sessions.pop(token)
    assert s.store.task(out["task_id"])["state"] == "queued"
    _, token = connect(s, b)
    before = s.mcp.status(token, out["handle"])
    after = s.mcp.cancel(token, out["handle"], before["revision"])
    assert after["state"] == "cancelled" and not w.calls


@pytest.mark.parametrize(
    "extra", ["root_task_id", "hops", "caller_id", "effects", "targets", "expected_output", "grant"]
)
def test_untrusted_authority_fields_refused(mcp, extra):
    s, w, b = mcp
    _, token = connect(s, b)
    with pytest.raises(PersonalError):
        s.mcp.invoke(token, dict(call(b), **{extra: new_id()}))
    assert not s.tasks() and not w.calls


def test_disable_rebind_revoked_session_accepted_grant_separate(mcp):
    s, w, b = mcp
    view, token = connect(s, b)
    out = s.mcp.invoke(token, call(b))

    def change(action):
        return s.mcp.change(
            b["id"], action, dict(operation_id=new_id(), expected_revision=s.mcp.get(b["id"])["revision"])
        )

    change("disable")
    with pytest.raises(LocalFailure):
        s.mcp.invoke(token, call(b))
    s.solution_execution.guard(out["task_id"])
    change("rebind")
    with pytest.raises(LocalFailure):
        s.mcp.session(token)
    s.solution_execution.guard(out["task_id"])
    change("revoke-execution")
    with pytest.raises(PersonalError):
        s.solution_execution.guard(out["task_id"])
    assert s.store.task(out["task_id"])["state"] == "queued" and not w.calls


def test_missing_wrong_expired_binding(mcp):
    s, w, b = mcp
    _, token = connect(s, b)
    d = s.mcp.credential_descriptor(b["id"])
    with pytest.raises(LocalFailure):
        s.mcp.exchange(b["id"], 1, "x" * 43, source="harness")
    s.mcp.secrets.delete(d["secret_ref"])
    with pytest.raises(LocalFailure):
        s.mcp.exchange(b["id"], 1, "x" * 43, source="harness")
    s.mcp.sessions[token]["until"] = 0
    with pytest.raises(LocalFailure):
        s.mcp.session(token)
    assert not s.tasks()


def test_lost_ack_same_task_budget_and_read_lookup_no_dispatch(mcp):
    s, w, b = mcp
    _, token = connect(s, b)
    request = call(b)
    seen = []

    def fault(point):
        if point == "mcp14_invocation_ack" and not seen:
            seen.append(point)
            raise OSError("fixture ACK lost")

    s.store.fault = fault
    with pytest.raises(PersonalError):
        s.mcp.invoke(token, request)
    s.store.fault = lambda _: None
    found = s.mcp.operation(b["id"], request["operation_key"])
    again = s.mcp.invoke(token, request)
    assert found["task_id"] == again["task_id"] and found["handle"] == again["handle"] and len(s.tasks()) == 1
    assert s.mcp.operation(b["id"], new_id())["status"] == "unknown" and not w.calls


def test_stopped_refusal_lookup_settles_exact_lane_without_replaying(mcp, monkeypatch):
    s, w, b = mcp
    _, token = connect(s, b)
    request = call(b)
    s.host.mutate(
        "lifecycle",
        dict(schema_version=1, operation_id=new_id(), expected_revision=s.host.lifecycle()["revision"], action="stop"),
    )
    original = s.store.settle_intent

    def lost_settlement(*args, **kwargs):
        raise OSError("owned interruption after durable refusal, before settlement")

    monkeypatch.setattr(s.store, "settle_intent", lost_settlement)
    with pytest.raises(OSError):
        s.mcp.invoke(token, request)
    assert s.store.pending_intent(b["id"], "admit")["key"] == request["operation_key"]
    monkeypatch.setattr(s.store, "settle_intent", original)
    found = s.mcp.operation(b["id"], request["operation_key"])
    assert found["status"] == "rejected" and found["reason"] == "runtime_unavailable" and found["handle"] is None
    assert s.store.pending_intent(b["id"], "admit") is None
    # Mutable readiness is irrelevant to replay of a saved terminal refusal.
    monkeypatch.setattr(s.solution_execution, "compose", lambda *a, **kw: pytest.fail("replayed compose"))
    assert s.mcp.invoke(token, request)["reason"] == "runtime_unavailable"
    assert not s.tasks() and not w.calls


def test_mcp_stop_committed_before_host_gate_prevents_commitA(mcp, monkeypatch):
    from contextlib import contextmanager

    s, w, b = mcp
    _, token = connect(s, b)
    request = call(b)
    original = s.host.transaction
    original_life = s.host.lifecycle
    armed = True
    reading = False

    def provisional_life():
        nonlocal reading
        reading = True
        try:
            return original_life()
        finally:
            reading = False

    monkeypatch.setattr(s.host, "lifecycle", provisional_life)

    @contextmanager
    def stop_before_gate(*args, **kwargs):
        nonlocal armed
        if armed and not reading:
            armed = False
            s.host.mutate(
                "lifecycle",
                dict(
                    schema_version=1,
                    operation_id=new_id(),
                    expected_revision=s.host.lifecycle()["revision"],
                    action="stop",
                ),
            )
        with original(*args, **kwargs) as c:
            yield c

    monkeypatch.setattr(s.host, "transaction", stop_before_gate)
    out = s.mcp.invoke(token, request)
    assert out["status"] == "rejected" and out["reason"] == "runtime_unavailable"
    assert s.store.pending_intent(b["id"], "admit") is None
    assert not s.tasks() and not w.calls


def test_http_auth_config_no_secret_and_closed_DTO(mcp):
    s, w, b = mcp
    auth = LocalAuth(s.store.installation_id, new_id(), "http://127.0.0.1:18798")
    app = create_local_app(s, auth)

    async def check():
        client = app.test_client()
        url = "/personal/v1/mcp/connections"
        h = {"Host": "127.0.0.1:18798", "Origin": auth.origin}
        assert (await client.get(url, headers=h)).status_code in (401, 403)
        r = await client.post(
            "/personal/v1/bootstrap/exchange",
            json=dict(code=auth.issue_code(), installation_id=auth.installation, generation=auth.generation),
            headers=h,
        )
        session = (await r.get_json())["data"]
        h.update({"X-CSRF-Token": session["csrf"], "X-SPL-Generation": session["generation"]})
        assert (await client.post(url, json=dict(b, enabled=True), headers=h)).status_code == 400
        r = await client.post(url, json=b, headers=h)
        assert r.status_code == 200, await r.get_json()
        r = await client.get(url + "/" + b["id"] + "/config", headers=h)
        assert r.status_code == 200
        config = (await r.get_json())["data"]
        installed = "site-packages" in Path(__import__("spl").__file__).parts
        assert config["available"] is installed
        if not installed:
            assert config["reason"] == "mcp_component_install_required" and config["config"] is None
        assert "secret_ref" not in json.dumps(config)
        assert (
            await client.post(url + "/" + b["id"] + "/check", json={}, headers={**h, "Origin": "https://evil.invalid"})
        ).status_code == 403
        assert (await client.get(url + "/" + b["id"], headers=h)).status_code == 200

    asyncio.run(check())
    assert not s.tasks() and not w.calls


def test_valid_but_unauthorized_target_and_same_key_changed_digest(mcp):
    s, w, b = mcp
    b["exports"][0]["argument_constraints"]["properties"]["text"]["enum"] = [
        "second",
        "/etc/passwd https://example.invalid import canary",
    ]
    _, token = connect(s, b)
    request = call(b)
    out = s.mcp.invoke(token, request)
    with pytest.raises(PersonalError) as error:
        s.mcp.invoke(token, dict(request, arguments={"text": "/etc/passwd https://example.invalid import canary"}))
    assert error.value.code.value == "idempotency_conflict"
    # A valid input schema does not widen the exact connection target scope.
    with pytest.raises(PersonalError):
        s.mcp.invoke(token, dict(call(b), arguments={"text": "foreign literal target"}))
    assert len(s.tasks()) == 1 and not w.calls


@pytest.mark.parametrize("state", ["retired", "revoked", "stale"])
def test_new_call_denied_after_solution_state_changes(mcp, state):
    s, w, b = mcp
    _, token = connect(s, b)
    ref = b["exports"][0]["solution_ref"]
    doc = s.solutions.get(ref["id"])["manifest"]
    if state == "stale":
        manifest = copy.deepcopy(doc["manifest"])
        manifest["title"] += " new revision"
        s.solutions.save(dict(operation_id=new_id(), id=ref["id"], expected_revision=1, manifest=manifest))
    else:
        s.solution_lifecycle.change(
            ref["id"],
            "retire" if state == "retired" else "revoke",
            dict(operation_id=new_id(), expected_revision=1, manifest_digest=ref["digest"], expected_state_revision=1),
        )
    with pytest.raises(PersonalError):
        s.mcp.invoke(token, call(b))
    assert not s.tasks() and not w.calls


def test_binding_expiry_checked_for_cached_session(mcp, monkeypatch):
    s, w, b = mcp
    _, token = connect(s, b)
    future = (timestamp(utc_now()) + timedelta(hours=2)).isoformat().replace("+00:00", "Z")
    monkeypatch.setattr("spl.personal.mcp_connections14.utc_now", lambda: future)
    with pytest.raises(LocalFailure) as e:
        s.mcp.invoke(token, call(b))
    assert e.value.code == "mcp_binding_expired" and not s.tasks()


def test_rebind_rollback_preserves_prior_credential_and_cleanup_failure_is_retained(mcp, monkeypatch):
    s, w, b = mcp
    view, token = connect(s, b)
    before = copy.deepcopy(s.mcp.secrets.data)

    def fault(point):
        if point == "mcp14_binding_before_commit":
            raise OSError("fixture rollback")

    s.store.fault = fault
    with pytest.raises(PersonalError):
        s.mcp.change(b["id"], "rebind", dict(operation_id=new_id(), expected_revision=1))
    s.store.fault = lambda _: None
    assert s.mcp.secrets.data == before and s.mcp.session(token)["generation"] == 1
    remove = s.mcp.secrets.delete
    monkeypatch.setattr(s.mcp.secrets, "delete", lambda _: (_ for _ in ()).throw(OSError("fixture backend failure")))
    command = dict(operation_id=new_id(), expected_revision=1)
    ack = s.mcp.change(b["id"], "rebind", command)
    assert s.mcp.change(b["id"], "rebind", command) == ack
    assert s.mcp.get(b["id"])["secret_cleanup_pending"] == 1
    with pytest.raises(LocalFailure):
        s.mcp.session(token)
    monkeypatch.setattr(s.mcp.secrets, "delete", remove)
    s.mcp.change(b["id"], "revoke", dict(operation_id=new_id(), expected_revision=2))
    assert s.mcp.get(b["id"])["secret_cleanup_pending"] == 0 and not s.mcp.secrets.data


def test_restart_read_lookup_preserves_task_handle_and_original_budget(mcp):
    from spl.personal.local_service import LocalService

    s, w, b = mcp
    _, token = connect(s, b)
    request = call(b)
    out = s.mcp.invoke(token, request)
    task = s.store.task(out["task_id"])
    home = s.store.home
    ids = (s.store.installation_id, s.store.project_id, s.store.owner_id)
    s.close()
    again = LocalService(home, ids, reserve_bytes=0, task_executor=False)
    try:
        saved = again.mcp.operation(b["id"], request["operation_key"])
        assert saved["task_id"] == out["task_id"] and saved["handle"] == out["handle"]
        assert again.store.task(out["task_id"])["budget"] == task["budget"] and len(again.tasks()) == 1
    finally:
        again.close()


def test_canonical_commitA_lost_ack_lookup_then_explicit_replay_same_task(mcp):
    from spl.personal.task_tools import work

    s, w, b = mcp
    _, token = connect(s, b)
    request = call(b)
    seen = []

    def fault(point):
        if point == "admission_ack" and not seen:
            seen.append(point)
            raise OSError("CommitA ACK fixture")

    s.store.fault = fault
    with pytest.raises(PersonalError):
        s.mcp.invoke(token, request)
    s.store.fault = lambda _: None
    saved = s.mcp.operation(b["id"], request["operation_key"])
    assert saved["status"] == "accepted"
    assert work(s.store, saved["task_id"]) is None  # Lookup did not dispatch.
    budget = s.store.task(saved["task_id"])["budget"]
    out = s.mcp.invoke(token, request)
    assert out["task_id"] == saved["task_id"] and out["handle"] == saved["handle"]
    assert work(s.store, out["task_id"]) and len(s.tasks()) == 1 and s.store.task(out["task_id"])["budget"] == budget
    assert not w.calls


@pytest.mark.parametrize("point", ["mcp14_after_secret_before_commit", "mcp14_command_ack"])
def test_create_secret_rollback_or_lost_ack_keeps_exact_binding(mcp, point):
    s, w, b = mcp
    seen = []

    def fault(name):
        if name == point and not seen:
            seen.append(name)
            raise OSError("secret command fixture")

    s.store.fault = fault
    with pytest.raises(PersonalError):
        s.mcp.create(b)
    s.store.fault = lambda _: None
    assert len(s.mcp.secrets.data) == (point == "mcp14_command_ack")
    view, token = connect(s, b)
    assert len(s.mcp.secrets.data) == 1 and s.mcp.get(b["id"])["binding_generation"] == 1 and not s.tasks()
