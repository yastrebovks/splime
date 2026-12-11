"""Owner/authority boundaries; mock issuance is not collector DB acceptance."""

import hashlib
import base64
import time
import pytest
from .test_telemetry_delivery import env as env
from .test_local_control import local as local
from spl.personal import telemetry_account as account
from spl.personal.database import encode
from spl.personal.local_python.service import PythonFailure
from spl.personal.telemetry_local_runs import local_runs


@pytest.fixture
def authority(monkeypatch):
    issued = {}
    calls = []
    approved = False

    def request(origin, path, body=None):
        nonlocal approved
        calls.append((origin, path, body))
        if path.endswith("/discovery"):
            return {
                "issuer": "registered",
                "authorization": {
                    "contract": account.CONTRACT,
                    "start_path": "/telemetry-authority/v1/authorize",
                    "console_url": origin + "/console/",
                    "code_challenge_method": "S256",
                    "scopes": list(account.SCOPES.values()),
                },
            }
        if path.endswith("/authorize"):
            rid = "r" * 32
            issued.update(body)
            return {
                "request_id": rid,
                "authorization_url": origin + "/console/#telemetry-connect/" + rid,
                "expires_in": 300,
            }
        assert path.endswith("/exchange")
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(body["code_verifier"].encode()).digest()).rstrip(b"=").decode()
        )
        assert issued["code_challenge"] == challenge
        if not approved:
            return {"status": "awaiting_authorization"}
        return {
            "status": "approved",
            "issuer": "registered",
            "request_id": "r" * 32,
            "scope": issued["scope"],
            "capability": "signed-account-capability",
            "account": {"display_name": "Account A", "subject": "A"},
        }

    monkeypatch.setattr(account, "request", request)

    def approve():
        nonlocal approved
        approved = True

    return calls, approve


def test_pkce_keeps_proofs_native_requires_approval_and_is_replay_safe(env, authority):
    db, t, collector = env
    calls, approve = authority
    t.privacy({"enabled": False, "expected_revision": t.status()["revision"]})
    flow = account.start(t, {"server_origin": "https://server.example"})
    assert set(flow) == {"request_id", "authorization_url", "action", "status"}
    assert "nonce" not in flow["authorization_url"] and "capability" not in str(flow)
    assert t.status()["enabled"] is False
    assert account.complete(t, {"request_id": flow["request_id"]})["status"] == "awaiting_authorization"
    assert not any(path == "/claims" for _, path, *_ in collector.calls)
    approve()
    result = account.complete(t, {"request_id": flow["request_id"]})
    assert (
        result["status"] == "completed" and result["privacy"]["association"]["account"]["display_name"] == "Account A"
    )
    assert result["privacy"]["enabled"] is False
    count = len(collector.calls)
    assert account.complete(t, {"request_id": flow["request_id"]}) == result
    assert len(collector.calls) == count
    assert not any(path in {"/events", "/history"} for _, path, *_ in collector.calls)
    with pytest.raises(PythonFailure, match="account_linked"):
        account.start(t, {"server_origin": "https://server.example"})


def test_expired_or_changed_binding_cannot_redeem_and_history_needs_explicit_consent(env, authority):
    db, t, _ = env
    flow = account.start(t, {"server_origin": "https://server.example"})
    with db.transaction() as c:
        s = t._read(c)
        s.update(binding={"issuer": "registered", "subject": "B"}, binding_revision=1)
        t._write(c, s)
    with pytest.raises(PythonFailure, match="binding_conflict"):
        account.complete(t, {"request_id": flow["request_id"]})
    with pytest.raises(PythonFailure, match="invalid_schema"):
        account.start(t, {"server_origin": "https://server.example", "action": "history"})
    t.account_pending[flow["request_id"]]["expires_at"] = 0
    with pytest.raises(PythonFailure, match="expired"):
        account.complete(t, {"request_id": flow["request_id"]})


def test_older_server_is_unsupported_without_collector_registration(env, monkeypatch):
    _, t, collector = env
    monkeypatch.setattr(account, "request", lambda *a: {"issuer": "registered"})
    with pytest.raises(PythonFailure, match="unsupported"):
        account.start(t, {"server_origin": "https://server.example"})
    assert collector.calls == []


@pytest.mark.parametrize("sharing_enabled", [True, False])
def test_unconfigured_collector_explains_account_setup_before_any_transport(env, monkeypatch, sharing_enabled):
    db, t, collector = env
    if not sharing_enabled:
        t.privacy({"enabled": False, "expected_revision": t.status()["revision"]})
    with db.transaction() as c:
        state = t._read(c)
        state["collector_origin"] = None
        t._write(c, state)
    before = t.status()
    monkeypatch.setattr(account, "request", lambda *a: pytest.fail("Unconfigured account flow reached authority"))
    with pytest.raises(PythonFailure, match="collector_not_configured") as error:
        account.start(t, {"server_origin": "https://server.example"})
    assert error.value.status == 409
    assert "Advanced diagnostics" in error.value.public_message
    assert "collector" in error.value.public_message
    assert t.status() == before and not t.credentials
    assert collector.calls == [] and not getattr(t, "account_pending", {})


def test_completed_reviews_do_not_block_next_action_and_export_pages_keep_proof(env, authority, monkeypatch):
    _, t, _ = env
    _, approve = authority
    t.account_pending = {
        str(i) * 24: {"expires_at": time.time() + 300, "receipt": {"status": "completed"}} for i in range(8)
    }
    flow = account.start(t, {"server_origin": "https://server.example", "action": "export"})
    approve()
    calls = []

    def manage(t, value):
        calls.append(value)
        return {"events": [{"value": 1}], "next_cursor": "page2" if value.get("cursor") is None else None}

    monkeypatch.setattr(account, "manage", manage)
    first = account.complete(t, {"request_id": flow["request_id"]})
    pending = t.account_pending[flow["request_id"]]
    assert first["result"]["next_cursor"] == "page2" and not pending["completed"]
    assert pending["proof"]["capability"] == "signed-account-capability" and "receipt" not in pending
    last = account.complete(t, {"request_id": flow["request_id"], "cursor": "page2"})
    pending = t.account_pending[flow["request_id"]]
    assert last["result"]["next_cursor"] is None and pending["completed"]
    assert "proof" in pending and "receipt" not in pending
    assert len(t.account_pending) == 8 and calls[-1]["cursor"] == "page2"
    assert (
        account.start(t, {"server_origin": "https://server.example", "action": "export"})["status"]
        == "awaiting_authorization"
    )


def test_unfinished_reviews_still_enforce_the_existing_concurrency_limit(env, authority):
    _, t, _ = env
    t.account_pending = {
        str(i) * 24: {"expires_at": time.time() + 300, "action": "export", "completed": False} for i in range(8)
    }
    with pytest.raises(PythonFailure, match="authorization_busy"):
        account.start(t, {"server_origin": "https://server.example", "action": "export"})


def test_local_runs_are_period_outcomes_not_transition_totals_or_nested_calls(env):
    db, t, _ = env
    now = time.time()
    records = [
        ("agent_runs", "a", {"state": "succeeded", "end_confirmed": True, "created_at": now, "parent_run_id": None}),
        (
            "agent_runs",
            "delegate",
            {"state": "succeeded", "end_confirmed": True, "created_at": now, "parent_run_id": "a"},
        ),
        ("agent_runs", "old", {"state": "succeeded", "end_confirmed": True, "created_at": now - 91 * 86400}),
        ("python_tasks", "f", {"state": "failed", "exit_confirmed": True, "created_at": now}),
        (
            "python_tasks",
            "child",
            {"state": "succeeded", "exit_confirmed": True, "created_at": now, "agent_run_id": "a"},
        ),
        ("python_tasks", "unknown", {"state": "cancelled", "exit_confirmed": False, "created_at": now}),
    ]
    with db.transaction() as c:
        for table, entity, body in records:
            c.execute(f"INSERT INTO {table} VALUES(?,?)", (entity, encode({"id": entity, **body})))
    result = local_runs(t)
    by = {r["kind"]: r for r in result["categories"]}
    assert by["agent"]["completed"] == 1 and by["function"]["failed"] == 1
    assert by["function"]["cancelled"] == 0 and by["function"]["unconfirmed"] == 1
    assert result["source"] == "local_operational_history"


@pytest.mark.parametrize(
    "value",
    [None, {}, {"request_id": []}, {"request_id": "short"}, {"request_id": "r" * 32, "capability": "untrusted"}],
)
def test_invalid_completion_is_rejected_before_transport(env, monkeypatch, value):
    _, t, _ = env
    monkeypatch.setattr(account, "request", lambda *a: pytest.fail("Invalid local request reached authority"))
    with pytest.raises(PythonFailure, match="invalid_schema"):
        account.complete(t, value)


@pytest.mark.asyncio
async def test_account_routes_keep_owner_origin_csrf_and_do_not_register_on_denial(local, monkeypatch):
    from .test_local_control import login

    _, auth, _, app = local
    calls = []
    monkeypatch.setattr(account, "start", lambda t, v: calls.append(v) or {"status": "awaiting_authorization"})
    path = "/personal/v1/telemetry/account/start"
    headers = {"Host": "127.0.0.1:18903", "Origin": "http://127.0.0.1:18903"}
    response = await app.test_client().post(path, headers=headers, json={"server_origin": "https://server.example"})
    assert response.status_code == 401
    client, headers = await login(app, auth)
    for altered in (
        {**headers, "Origin": "https://other.example"},
        {k: v for k, v in headers.items() if k != "X-CSRF-Token"},
    ):
        response = await client.post(path, headers=altered, json={"server_origin": "https://server.example"})
        assert response.status_code == 403
    assert calls == []
    response = await client.post(path, headers=headers, json={"server_origin": "https://server.example"})
    assert response.status_code == 200 and len(calls) == 1
