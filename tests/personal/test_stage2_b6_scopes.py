"""Draft model API credential boundaries; no external API or model download."""

import json
from uuid import uuid4
import pytest
from .test_local_python import python_service as python_service, source


@pytest.fixture
def api_owner(python_service, monkeypatch):
    p = python_service
    s = p.service
    monkeypatch.setattr(s.local_ai, "model", lambda profile: {"state": "ready", "hash_verified": True})
    return p, s, s.model_api


def create(api, **changes):
    return api.create(
        {
            "operation_id": str(uuid4()),
            "name": "Local API client",
            "profiles": ["qwen3.5-4b"],
            "operations": ["chat"],
            "expires_seconds": 300,
            **changes,
        }
    )


def test_connection_has_own_scope_secret_and_exact_lifetime(api_owner):
    p, s, api = api_owner
    connection = create(api)
    config = api.config(connection["id"], "http://127.0.0.1:12345")
    assert config["base_url"] == "http://127.0.0.1:12345/v1"
    assert len(config["api_key"]) >= 32 and api.authenticate("Bearer " + config["api_key"])["id"] == connection["id"]
    assert connection["profiles"] == ["qwen3.5-4b"] and connection["operations"] == ["chat"]
    assert "api_key" not in connection and "secret_ref" not in connection and "token_hash" not in connection
    assert "api_key" not in json.dumps(api.list())
    assert 299 <= connection["expires_at"] - connection["created_at"] <= 301


def test_model_and_mcp_tokens_are_not_interchangeable(api_owner):
    from spl.personal.model_api import ModelAPIError
    from spl.personal.local_auth import LocalFailure

    p, s, api = api_owner
    connection = create(api)
    config = api.config(connection["id"], "http://127.0.0.1:12345")
    with pytest.raises(LocalFailure):
        s.registry_mcp.authenticate("Bearer " + config["api_key"])
    f = p.save(source())
    f = p.approve(f["id"], {"operation_id": str(uuid4()), "source_digest": f["source_digest"]})
    mcp = s.registry_mcp.create(
        {
            "operation_id": str(uuid4()),
            "name": "Separate tool client",
            "exports": [f["function_ref"]],
            "expires_seconds": 300,
        }
    )
    mcp_config = s.registry_mcp.config(mcp["id"], "http://127.0.0.1:12345")
    with pytest.raises(ModelAPIError) as error:
        api.authenticate(mcp_config["headers"]["Authorization"])
    assert error.value.status == 401
    with pytest.raises(ModelAPIError) as error:
        api.authenticate("Bearer wrong")
    assert error.value.status == 401


def test_revocation_and_expiry_refuse_the_previously_valid_token(api_owner):
    from spl.personal.model_api import ModelAPIError

    p, s, api = api_owner
    for action in ["revoke", "expire"]:
        saved = create(api)
        token = api.config(saved["id"], "http://127.0.0.1:12345")["api_key"]
        if action == "revoke":
            api.revoke(saved["id"], {"operation_id": str(uuid4())})
        else:
            with api.store.transaction() as c:
                row = c.execute("SELECT body FROM model_api_connections WHERE id=?", (saved["id"],)).fetchone()
                value = json.loads(row[0])
                value["expires_at"] = 0
                c.execute("UPDATE model_api_connections SET body=? WHERE id=?", (json.dumps(value), saved["id"]))
        with pytest.raises(ModelAPIError) as error:
            api.authenticate("Bearer " + token)
        assert error.value.status == 401


@pytest.mark.parametrize(
    "changes",
    [
        {"profiles": ["qwen3.5-4b"], "exports": ["owner-function"]},
        {"operations": ["chat", "functions"]},
        {"operations": []},
        {"profiles": []},
        {"expires_seconds": 0},
        {"expires_seconds": 86401},
        {"sandbox_profile": {"network": "full"}},
    ],
)
def test_model_connection_cannot_grant_function_or_sandbox_authority(api_owner, changes):
    from spl.personal.model_api import ModelAPIError

    p, s, api = api_owner
    with pytest.raises(ModelAPIError) as error:
        create(api, **changes)
    assert error.value.status == 400
    assert not api.list()


def test_cleanup_storage_error_never_releases_capacity_or_kills_expiry_watcher(api_owner, monkeypatch):
    import time
    from spl.personal.validation import new_id

    p, s, api = api_owner
    connection = create(api)
    request = api.new_request(connection["id"], "qwen3.5-4b", "chat")
    request.update(generation_id=new_id(), accepted=True, transport_closed=True)
    observed = {"state": "unknown", "request_end_confirmed": False}
    s.local_ai.generations[request["generation_id"]] = observed
    request["expires_at"] = 0
    calls = []
    original = s.local_ai.cancel

    def unavailable(entity):
        calls.append(entity)
        if len(calls) == 1:
            raise OSError("controlled cleanup write failure")
        return observed

    monkeypatch.setattr(s.local_ai, "cancel", unavailable)
    monkeypatch.setattr(s.local_ai, "generation", lambda entity: dict(observed))
    try:
        with api.store.transaction() as c:
            row = c.execute("SELECT body FROM model_api_connections WHERE id=?", (connection["id"],)).fetchone()
            value = json.loads(row[0])
            value["expires_at"] = 0
            c.execute("UPDATE model_api_connections SET body=? WHERE id=?", (json.dumps(value), connection["id"]))
        deadline = time.monotonic() + 3
        while len(calls) < 2:
            assert time.monotonic() < deadline
            assert api.watcher.is_alive()
            time.sleep(0.02)
        assert request["id"] in api.requests and request["cancel"].is_set()
        observed.update(state="cancelled", request_end_confirmed=True)
        while request["id"] in api.requests:
            assert time.monotonic() < deadline
            time.sleep(0.02)
        assert api.watcher.is_alive()
    finally:
        monkeypatch.setattr(s.local_ai, "cancel", original)
        with api.lock:
            api.requests.pop(request["id"], None)
        s.local_ai.generations.pop(request["generation_id"], None)


def test_a_readiness_recheck_does_not_revoke_an_accepted_request_scope(api_owner, monkeypatch):
    p, s, api = api_owner
    connection = create(api)
    request = api.new_request(connection["id"], "qwen3.5-4b", "chat")
    monkeypatch.setattr(s.local_ai, "model", lambda profile: {"state": "verifying", "hash_verified": False})
    try:
        api.guard(request)
    finally:
        api.cancel(request)


def test_embedding_only_scope_does_not_fabricate_an_openclaw_chat_provider(api_owner):
    p, s, api = api_owner
    saved = create(api, profiles=["qwen3-embedding-0.6b"], operations=["embeddings"])
    before = set(s.local_ai.runtimes)
    config = api.config(saved["id"], "http://127.0.0.1:12345")
    assert config["openclaw"] is None and config["scope"]["operations"] == ["embeddings"]
    assert config["api_key"] and config["base_url"].endswith("/v1")
    assert set(s.local_ai.runtimes) == before


@pytest.mark.parametrize(
    "profiles,operations",
    [(["qwen3.5-4b"], ["embeddings"]), (["qwen3-embedding-0.6b"], ["chat"]), (["qwen3.5-4b"], ["chat", "embeddings"])],
)
def test_connection_scope_cannot_advertise_an_operation_without_a_matching_model(api_owner, profiles, operations):
    from spl.personal.model_api import ModelAPIError

    p, s, api = api_owner
    with pytest.raises(ModelAPIError) as error:
        create(api, profiles=profiles, operations=operations)
    assert error.value.status == 400 and not api.list()


def test_openclaw_compatibility_is_per_model_and_disables_unsupported_request_fields(api_owner):
    # Primary OpenClaw custom-provider contract: compat belongs to models[*].
    p, s, api = api_owner
    connection = create(api)
    config = api.config(connection["id"], "http://127.0.0.1:12345")
    provider = config["openclaw"]["models"]["providers"]["splime"]
    assert "compat" not in provider
    assert provider["timeoutSeconds"] == 2400
    model = provider["models"][0]
    compat = model["compat"]
    assert compat["toolSchemaProfile"] == "llamacpp" and compat["supportsTools"]
    assert compat["supportsStore"] is False and compat["supportsPromptCacheKey"] is False
    assert compat["supportsReasoningEffort"] is False and compat["supportsUsageInStreaming"] is True
    assert compat["maxTokensField"] == "max_tokens" and model["input"] == ["text"]
