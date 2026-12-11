"""Transport/scopes tests; real native execution is covered by task goldens."""

import base64
import io
import json
import time
from uuid import uuid4
import pytest
from werkzeug.datastructures import FileStorage
from .test_local_python import python_service as python_service, source
from .test_stage2_b6_scopes import api_owner as api_owner, create
from .test_stage2_b6_http import application
from .test_task_media import wav, uploaded
from spl.personal.model_api import ModelAPIError
from spl.personal.local_python.service import PythonFailure
from spl.personal.validation import new_id


def connection(api, **changes):
    return create(
        api, **{"profiles": [], "operations": [], "tasks": {"text.rerank": ["qwen3-reranker-0.6b-q8"]}, **changes}
    )


def test_task_scope_is_an_explicit_pair_and_cannot_grant_chat_embed_or_other_task(api_owner):
    p, s, api = api_owner
    row = connection(api)
    assert row["tasks"] == {"text.rerank": ["qwen3-reranker-0.6b-q8"]}
    assert api.require(row["id"], "qwen3-reranker-0.6b-q8", "text.rerank")
    for profile, operation in [
        ("qwen3-reranker-0.6b-q8", "embeddings"),
        ("qwen3.5-4b", "chat"),
        ("qwen3-reranker-0.6b-q8", "image.generate"),
    ]:
        with pytest.raises(ModelAPIError) as error:
            api.require(row["id"], profile, operation)
        assert error.value.status == 403
    with pytest.raises(ModelAPIError):
        create(api, profiles=["qwen3-reranker-0.6b-q8"], operations=["embeddings"])
    with pytest.raises(ModelAPIError):
        connection(api, tasks={"image.generate": ["qwen3-reranker-0.6b-q8"]})


def test_task_revoke_keeps_request_capacity_until_positive_end(api_owner, monkeypatch):
    from spl.personal.model_api_tasks import start

    p, s, api = api_owner
    row = connection(api)
    request = api.new_request(row["id"], "qwen3-reranker-0.6b-q8", "text.rerank")
    task = {"id": new_id(), "state": "unknown", "end_confirmed": False}
    cancelled = []
    monkeypatch.setattr(s.task_models, "run", lambda *a, **kw: dict(task))
    monkeypatch.setattr(s.task_models, "status", lambda id: dict(task))
    monkeypatch.setattr(s.task_models, "cancel", lambda id: cancelled.append(id) or dict(task))
    start(api, request, {})
    api.revoke(row["id"], {"operation_id": str(uuid4())})
    assert cancelled and request["cancel"].is_set() and request["id"] in api.requests
    time.sleep(0.15)
    assert request["id"] in api.requests
    task.update(state="cancelled", end_confirmed=True)
    deadline = time.monotonic() + 2
    while request["id"] in api.requests:
        assert time.monotonic() < deadline
        time.sleep(0.02)


@pytest.mark.asyncio
async def test_http_rerank_preserves_scores_indices_and_unknown_parameters_fail_before_accept(api_owner, monkeypatch):
    p, s, api = api_owner
    row = connection(api)
    app, auth = application(s)
    client = app.test_client()
    headers = {"Host": "127.0.0.1:18903", "Authorization": "Bearer " + api.config(row["id"], auth.origin)["api_key"]}
    accepted = []

    def run(value, **kwargs):
        accepted.append((value, kwargs))
        return {
            "id": new_id(),
            "state": "succeeded",
            "end_confirmed": True,
            "result": {"results": [{"index": 1, "score": 0.9}, {"index": 0, "score": 0.1}]},
            "usage": {"tokens": 42},
        }

    monkeypatch.setattr(s.task_models, "run", run)
    monkeypatch.setattr(s.task_models, "cancel", lambda id: {"end_confirmed": True})
    value = {
        "model": "qwen3-reranker-0.6b-q8",
        "query": "capital",
        "documents": [{"text": "Bananas"}, {"text": "Paris"}],
        "return_documents": True,
        "top_n": 1,
    }
    response = await client.post("/v1/rerank", headers=headers, json=value)
    body = await response.get_json()
    assert response.status_code == 200 and body["results"] == [
        {"index": 1, "relevance_score": 0.9, "document": {"text": "Paris"}}
    ]
    assert accepted[0][1]["scope"] == ("mcp", "model-api:" + row["id"])
    response = await client.post("/v1/rerank", headers=headers, json={**value, "truncate": True})
    assert response.status_code == 400 and len(accepted) == 1
    api.requests.clear()


@pytest.mark.asyncio
async def test_task_body_limit_is_25_mib_before_buffering_and_other_routes_stay_small(api_owner, monkeypatch):
    p, s, api = api_owner
    row = connection(api)
    app, auth = application(s)
    headers = {"Host": "127.0.0.1:18903", "Authorization": "Bearer " + api.config(row["id"], auth.origin)["api_key"]}
    client = app.test_client()
    from spl.personal.task_contracts import validate_request

    def run(value, **kwargs):
        validate_request(value)
        pytest.fail("Oversized task input passed contract validation")

    monkeypatch.setattr(s.task_models, "run", run)
    body = json.dumps({"model": "qwen3-reranker-0.6b-q8", "query": "x" * (2 << 20), "documents": ["a"]}).encode()
    response = await client.post("/v1/rerank", headers={**headers, "Content-Type": "application/json"}, data=body)
    assert response.status_code == 422  # contract, after transport accepted >1MiB
    response = await client.post(
        "/v1/chat/completions", headers={**headers, "Content-Type": "application/json"}, data=body
    )
    assert response.status_code == 413
    response = await client.post(
        "/v1/rerank", headers={**headers, "Content-Type": "application/json"}, data=b"x" * ((25 << 20) + 1)
    )
    assert response.status_code == 413
    api.requests.clear()


def mcp_backend(p):
    from spl.personal.registry_mcp_service import NativeBackend

    f = p.save(source())
    f = p.approve(f["id"], {"operation_id": str(uuid4()), "source_digest": f["source_digest"]})
    row = p.service.registry_mcp.create(
        {
            "operation_id": str(uuid4()),
            "name": "Scoped media client",
            "exports": [f["function_ref"]],
            "expires_seconds": 300,
        }
    )
    return NativeBackend(p.service, row["id"]), f


def test_mcp_media_put_signature_type_scope_retry_and_changed_content(python_service):
    from spl.personal.task_mcp_media import put

    p = python_service
    backend, f = mcp_backend(p)
    raw = wav()
    value = {"operation_id": str(uuid4()), "filename": "clip.wav", "base64": base64.b64encode(raw).decode()}
    row = put(backend, value)
    assert put(backend, value) == row
    assert p.service.media.resolve(row["media_ref"], ("mcp", backend.connection))["media_type"] == "audio/wav"
    with pytest.raises(PythonFailure):
        p.service.media.resolve(row["media_ref"], ("owner", p.store.owner_id))
    changed = bytearray(raw)
    changed[-1] = 1
    with pytest.raises(PythonFailure):
        put(backend, {**value, "base64": base64.b64encode(changed).decode()})
    for invalid in [
        dict(value, base64="!"),
        dict(value, base64="A" * ((10 << 20) + 1)),
        dict(value, filename="../private"),
        dict(value, base64=base64.b64encode(b"<svg>active</svg>").decode(), operation_id=str(uuid4())),
    ]:
        with pytest.raises(PythonFailure):
            put(backend, invalid)


@pytest.mark.asyncio
async def test_expiring_mcp_link_is_exact_ref_scope_range_and_revocation(python_service):
    from urllib.parse import urlencode
    from spl.personal.task_mcp_media import signature

    p = python_service
    s = p.service
    backend, f = mcp_backend(p)
    app, auth = application(s)
    media = uploaded(s.media, scope=("mcp", backend.connection))
    ref = media["media_ref"]
    until = int(time.time()) + 60
    token = signature(s.registry_mcp, backend.connection, ref, until)
    link = "/mcp-media/" + ref + "?" + urlencode({"connection": backend.connection, "until": until, "token": token})
    client = app.test_client()
    headers = {"Host": "127.0.0.1:18903", "Range": "bytes=1-7"}
    response = await client.get(link, headers=headers)
    assert response.status_code == 206 and await response.get_data() == wav()[1:8]
    foreign = uploaded(s.media, scope=("mcp", backend.connection))["media_ref"]
    assert (await client.get(link.replace(ref, foreign), headers=headers)).status_code == 403
    assert (await client.get(link, headers={**headers, "Origin": "https://outside.invalid"})).status_code == 403
    s.registry_mcp.revoke(backend.connection, {"operation_id": str(uuid4())})
    assert (await client.get(link, headers=headers)).status_code == 401
