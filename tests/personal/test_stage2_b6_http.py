"""Text API auth namespaces, closed parameters and disconnect before SSE iteration."""

import asyncio
import json
from uuid import uuid4
import pytest
from .test_local_python import python_service as python_service
from .test_stage2_b6_scopes import api_owner as api_owner, create
from spl.personal.local_auth import LocalAuth
from spl.personal.control import create_local_app
from spl.personal.validation import new_id


def application(s):
    auth = LocalAuth(s.store.installation_id, new_id(), "http://127.0.0.1:18903")
    return create_local_app(s, auth), auth


@pytest.mark.asyncio
async def test_model_token_cannot_authenticate_browser_or_mcp_and_errors_are_standard(api_owner):
    p, s, api = api_owner
    saved = create(api)
    app, auth = application(s)
    client = app.test_client()
    token = api.config(saved["id"], auth.origin)["api_key"]
    headers = {"Host": "127.0.0.1:18903", "Authorization": "Bearer " + token}
    response = await client.get("/v1/models", headers=headers)
    assert response.status_code == 200 and (await response.get_json())["object"] == "list"
    response = await client.get("/personal/v1/model-api/connections", headers=headers)
    assert response.status_code == 401
    response = await client.post(
        "/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    )
    assert response.status_code == 401
    response = await client.get("/v1/models", headers={"Host": "127.0.0.1:18903"})
    body = await response.get_json()
    assert response.status_code == 401 and set(body) == {"error"}
    assert body["error"]["type"] == "authentication_error" and "token" in body["error"]["message"].lower()
    assert "installation_id" not in body and "data" not in body


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra",
    [{"Origin": "https://outside.invalid"}, {"X-Forwarded-Host": "outside.invalid"}, {"Sec-Fetch-Site": "cross-site"}],
)
async def test_api_keeps_loopback_host_origin_and_forwarding_boundary(api_owner, extra):
    p, s, api = api_owner
    saved = create(api)
    app, auth = application(s)
    token = api.config(saved["id"], auth.origin)["api_key"]
    response = await app.test_client().get(
        "/v1/models", headers={"Host": "127.0.0.1:18903", "Authorization": "Bearer " + token, **extra}
    )
    assert response.status_code == 403 and set(await response.get_json()) == {"error"}


@pytest.mark.asyncio
@pytest.mark.parametrize("after_body", [False, True])
async def test_disconnect_cancels_before_response_cleanup(api_owner, monkeypatch, after_body):
    p, s, api = api_owner
    saved = create(api)
    app, auth = application(s)
    token = api.config(saved["id"], auth.origin)["api_key"]
    generation = {
        "id": new_id(),
        "profile_id": "qwen3.5-4b",
        "state": "queued",
        "request_end_confirmed": False,
        "created_at": 1,
        "text": "A note",
        "reasoning": "",
        "tool_calls": [],
    }
    s.local_ai.generations[generation["id"]] = generation
    cancelled = []
    accepted = asyncio.Event()

    def chat(value, **kw):
        kw["on_accepted"](generation)
        return generation

    monkeypatch.setattr(s.local_ai, "chat", chat)
    monkeypatch.setattr(s.local_ai, "generation", lambda entity: dict(generation))

    def cancel(entity):
        cancelled.append(entity)
        generation.update(state="cancelled", request_end_confirmed=True)
        return dict(generation)

    monkeypatch.setattr(s.local_ai, "cancel", cancel)
    body = json.dumps(
        {"model": "qwen3.5-4b", "messages": [{"role": "user", "content": "A note"}], "stream": True}
    ).encode()
    first = True

    async def receive():
        nonlocal first
        if first:
            first = False
            return {"type": "http.request", "body": body, "more_body": False}
        await accepted.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            assert message["status"] == 200
            if after_body:
                return
        elif not after_body:
            pytest.fail("The disconnect fixture must happen before response iteration")
        elif b'"content": "A note"' not in message.get("body", b""):
            return
        accepted.set()
        try:
            await asyncio.Event().wait()
        finally:
            assert generation["id"] in cancelled, (
                "Disconnect must cancel native work before waiting for response cleanup"
            )

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/v1/chat/completions",
        "raw_path": b"/v1/chat/completions",
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"127.0.0.1:18903"),
            (b"authorization", ("Bearer " + token).encode()),
            (b"content-type", b"application/json"),
        ],
        "client": ("127.0.0.1", 30000),
        "server": ("127.0.0.1", 18903),
    }
    await asyncio.wait_for(app(scope, receive, send), 3)
    assert generation["id"] in cancelled and generation["request_end_confirmed"]
    s.local_ai.generations.pop(generation["id"], None)


@pytest.mark.asyncio
async def test_real_http_stream_close_cancels_before_native_end(api_owner, monkeypatch):
    import os
    import socket
    from threading import Event
    from hypercorn.asyncio import serve
    from hypercorn.config import Config

    p, s, api = api_owner
    saved = create(api)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    listener.setblocking(False)
    origin = "http://127.0.0.1:" + str(listener.getsockname()[1])
    auth = LocalAuth(s.store.installation_id, new_id(), origin)
    app = create_local_app(s, auth)
    configuration = api.config(saved["id"], origin)
    generation = {
        "id": new_id(),
        "profile_id": "qwen3.5-4b",
        "state": "generating",
        "request_end_confirmed": False,
        "created_at": 1,
        "text": "A note",
        "reasoning": "",
        "tool_calls": [],
    }
    s.local_ai.generations[generation["id"]] = generation
    cancelled = Event()
    shutdown = asyncio.Event()

    def chat(value, **kw):
        kw["on_accepted"](generation)
        return dict(generation)

    def cancel(entity):
        assert entity == generation["id"]
        cancelled.set()
        generation.update(state="cancelled", request_end_confirmed=True)
        return dict(generation)

    monkeypatch.setattr(s.local_ai, "chat", chat)
    monkeypatch.setattr(s.local_ai, "cancel", cancel)
    config = Config()
    config.bind = ["fd://" + str(os.dup(listener.fileno()))]
    config.accesslog = None
    config.errorlog = None
    config.graceful_timeout = 1
    config.keep_alive_timeout = 1
    server = asyncio.create_task(serve(app, config, shutdown_trigger=shutdown.wait))
    namespace = {}
    exec(configuration["python"], namespace)
    client = namespace["client"].with_options(timeout=3)

    def close_stream():
        stream = client.chat.completions.create(
            model="qwen3.5-4b", messages=[{"role": "user", "content": "A note"}], stream=True
        )
        try:
            for chunk in stream:
                if chunk.choices and chunk.choices[0].delta.content:
                    break
            else:
                pytest.fail("No visible stream chunk")
        finally:
            stream.close()

    try:
        await asyncio.wait_for(asyncio.to_thread(close_stream), 4)
        assert await asyncio.to_thread(cancelled.wait, 2), "Actual HTTP disconnect did not cancel native work"
    finally:
        cancel(generation["id"])
        client.close()
        shutdown.set()
        listener.close()
        await asyncio.wait_for(server, 4)
        s.local_ai.generations.pop(generation["id"], None)


@pytest.mark.parametrize(
    "changes",
    [
        {"temperature": True},
        {"stream": 1},
        {"tool_choice": []},
        {"reasoning_effort": {}},
        {"response_format": {"type": "json_object"}},
        {"user": "private-owner"},
        {"stream_options": {"include_usage": True}},
        {
            "messages": [
                {
                    "role": "user",
                    "content": [{"type": "image_url", "image_url": {"url": "http://host.invalid/private"}}],
                }
            ]
        },
    ],
)
def test_unsupported_or_invalid_chat_parameters_are_refused(changes):
    from spl.personal.model_api_http import chat_value
    from spl.personal.model_api import ModelAPIError
    from spl.personal.local_python.service import PythonFailure

    with pytest.raises((ModelAPIError, PythonFailure)):
        chat_value({"model": "qwen3.5-4b", "messages": [{"role": "user", "content": "A note"}], **changes}, new_id())


@pytest.mark.parametrize(
    "changes",
    [{"input": [[1, 2, 3]]}, {"dimensions": 256}, {"encoding_format": []}, {"input": []}, {"input": "x" * 8193}],
)
def test_embedding_parameters_never_silently_slice_or_treat_tokens_as_text(changes):
    from spl.personal.model_api_http import embedding_value
    from spl.personal.model_api import ModelAPIError

    with pytest.raises(ModelAPIError):
        embedding_value({"model": "qwen3-embedding-0.6b", "input": "A note", **changes})


@pytest.mark.asyncio
async def test_legacy_controller_without_native_model_owner_refuses_api_cleanly(api_owner):
    from types import SimpleNamespace

    p, s, api = api_owner
    legacy = SimpleNamespace(store=s.store)
    app, auth = application(legacy)
    response = await app.test_client().get(
        "/v1/models", headers={"Host": "127.0.0.1:18903", "Authorization": "Bearer synthetic-unavailable"}
    )
    body = await response.get_json()
    assert response.status_code == 503 and set(body) == {"error"}
    assert body["error"]["code"] == "model_api_unavailable"
