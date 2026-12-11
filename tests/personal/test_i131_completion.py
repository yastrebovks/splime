"""Frozen native provenance and MCP form validation; no model-quality claims."""

from copy import deepcopy
import hashlib
import json
import time
from uuid import uuid4
import pytest
from .test_local_python import python_service as python_service
from .test_stage2_b3_wire import native_wire as native_wire
from .test_stage2_b6_scopes import api_owner as api_owner, create
from .test_stage2_b6_http import application
from .test_chat_ui2 import js
from spl.personal import generation_identity as identity
from spl.personal.validation import new_id
from spl.personal.model_api import ModelAPIError


def prepared(ai, *, imported=False):
    p = deepcopy(ai.profile("qwen3.5-4b"))
    if imported:
        p.update(
            id="import-" + new_id(),
            origin="imported",
            revision="a" * 64,
            source_identity={"kind": "local", "sha256": p["files"][0]["sha256"]},
        )
        ai.owner.imports.profile_snapshot = {p["id"]: p}
        ai.owner.runtimes[p["id"]] = ai
    else:
        p = ai.profile(p["id"])
    ai.loaded.update(
        profile_id=p["id"],
        context_tokens=4096,
        configuration={"context_tokens": 4096, "run_on": "cpu", "gpu_layers": 0},
        model_identity=identity.loaded(
            p, {"release": "pinned-runtime", "sha256": "b" * 64}, backend="CPU", placement="host"
        ),
    )
    return p


def submit(ai, p, **kw):
    return ai.chat(
        {
            "profile_id": p["id"],
            "session_id": "metadata-test",
            "messages": [{"role": "user", "content": "A note"}],
            "tools": [],
            "max_tokens": 64,
            "cache": False,
        },
        **kw,
    )


def settled(ai, g):
    deadline = time.monotonic() + 5
    while not g["request_end_confirmed"]:
        assert time.monotonic() < deadline, g
        time.sleep(0.01)
        g = ai.generation(g["id"])
    return g


@pytest.mark.parametrize("imported", [False, True])
def test_actual_identity_is_persisted_and_does_not_follow_changed_profile(native_wire, imported):
    ai, wire = native_wire
    p = prepared(ai, imported=imported)
    connection = new_id()
    g = settled(ai, submit(ai, p, api_connection=connection))
    assert g["state"] == "succeeded" and len(wire["requests"]) == 1, json.dumps(g, ensure_ascii=False)
    frozen = deepcopy(g["model_identity"])
    assert frozen["profile_revision"] == p["revision"] and frozen["artifacts"][0]["sha256"] == p["files"][0]["sha256"]
    assert frozen["engine"]["archive_sha256"] == "b" * 64 and g["model_api_connection_id"] == connection
    assert set(ai.generations[g["id"]]) == {
        "id",
        "state",
        "profile_id",
        "request_end_confirmed",
        "_history_payload_on_disk",
    }
    p["revision"] = "changed-profile"
    p["files"][0]["sha256"] = "c" * 64
    assert ai.generation(g["id"])["model_identity"] == frozen
    assert json.loads((ai.root / ("generation-" + g["id"] + ".json")).read_text())["model_identity"] == frozen


def test_engine_identity_distinguishes_archives_artifact_sets_and_local_builds():
    p = {"id": "custom", "engine": {"id": "llama.cpp"}}
    built = identity.loaded(
        p,
        {"sha256": "a" * 64, "built": True, "source_commit": "commit", "source_tree_sha1": "tree"},
        backend="CUDA",
        placement="host",
    )["engine"]
    assert built["runtime_sha256"] == "a" * 64 and built["identity_kind"] == "local_build_fingerprint"
    assert built["archive_sha256"] is None and built["source_tree"] == "tree"
    files = [
        {"name": "one.tar.gz", "sha256": "b" * 64, "bytes": 4},
        {"name": "two.tar.gz", "sha256": "c" * 64, "bytes": 5},
    ]
    bundle = identity.loaded(p, {"sha256": "d" * 64, "artifacts": files}, backend="CUDA", placement="host")["engine"]
    assert (
        bundle["identity_kind"] == "artifact_set" and bundle["archive_sha256"] is None and bundle["artifacts"] == files
    )


def test_changed_queued_profile_is_not_dispatched_or_silently_substituted(native_wire):
    ai, wire = native_wire
    p = prepared(ai)
    with ai.request_lock:
        g = submit(ai, p)
        resolved = deepcopy(g["resolved_model_identity"])
        p["revision"] = "new-revision"
    g = settled(ai, g)
    assert g["state"] == "failed" and g["error_code"] == "model_profile_changed" and not wire["requests"]
    assert g["resolved_model_identity"] == resolved and g["model_identity"]["status"] == "unknown"
    assert not g["native_dispatch_started"]


def test_old_generation_identity_is_unknown_without_catalog_lookup(python_service, monkeypatch):
    ai = python_service.service.local_ai
    entity = new_id()
    ai.generations[entity] = {"id": entity, "profile_id": "old", "state": "succeeded", "request_end_confirmed": True}
    monkeypatch.setattr(ai, "profile", lambda _: pytest.fail("Historical read consulted current catalog"))
    assert ai.generation(entity)["model_identity"]["status"] == "unknown"
    assert "model_identity" not in ai.generations[entity]


@pytest.mark.asyncio
async def test_metadata_route_is_scoped_and_excludes_response_or_secrets(api_owner):
    p, s, api = api_owner
    connection = create(api)
    other = create(api)
    entity = new_id()
    app, auth = application(s)
    generation = {
        "id": entity,
        "profile_id": "qwen3.5-4b",
        "state": "succeeded",
        "kind": "chat",
        "model_api_connection_id": connection["id"],
        "text": "Private response",
        "diagnostic": {"secret": "never returned"},
        "request_end_confirmed": True,
        "model_identity": {
            "status": "recorded",
            "profile_revision": "old-revision",
            "engine": {"archive_sha256": "b" * 64},
        },
    }
    s.local_ai.generations[entity] = generation
    s.local_ai._generation(entity)
    client = app.test_client()
    assert set(s.local_ai.generations[entity]) == {
        "id",
        "state",
        "profile_id",
        "request_end_confirmed",
        "_history_payload_on_disk",
    }
    assert s.local_ai.generation(entity)["text"] == generation["text"]
    headers = {
        "Host": "127.0.0.1:18903",
        "Authorization": "Bearer " + api.config(connection["id"], auth.origin)["api_key"],
    }
    response = await client.get("/v1/generations/" + entity + "/metadata", headers=headers)
    body = await response.get_json()
    assert response.status_code == 200
    assert body["model_identity"]["profile_revision"] == "old-revision" and body["request_end_confirmed"]
    assert not {"text", "diagnostic", "model_api_connection_id"} & body.keys() and "never returned" not in json.dumps(
        body
    )
    headers["Authorization"] = "Bearer " + api.config(other["id"], auth.origin)["api_key"]
    assert (await client.get("/v1/generations/" + entity + "/metadata", headers=headers)).status_code == 404
    api.revoke(other["id"], {"operation_id": str(uuid4())})
    assert (await client.get("/v1/generations/" + entity + "/metadata", headers=headers)).status_code == 401


def test_legacy_api_metadata_uses_saved_caller_namespace_but_never_current_revision(api_owner, monkeypatch):
    p, s, api = api_owner
    connection = create(api)
    entity = new_id()
    namespace = hashlib.sha256(
        (str(s.store.installation_id) + "\0" + str(s.store.owner_id) + "\0model-api-" + connection["id"]).encode()
    ).hexdigest()
    s.local_ai.generations[entity] = {
        "id": entity,
        "profile_id": "qwen3.5-4b",
        "state": "succeeded",
        "owner_session_digest": namespace,
        "request_end_confirmed": True,
    }
    s.local_ai._generation(entity)
    assert "owner_session_digest" not in s.local_ai.generations[entity]
    monkeypatch.setattr(s.local_ai, "profile", lambda _: pytest.fail("Historical read consulted current catalog"))
    assert api.metadata(connection["id"], entity)["model_identity"]["status"] == "unknown"


def test_mcp_empty_scope_is_local_and_errors_keep_the_complete_draft():
    js("""const {ApprovedToolsScreen}=await import(ROOT_URI+'/approved-tools.js');let calls=0;
const s=new ApprovedToolsScreen({call:async()=>{calls++;throw {code:'invalid_schema'};},isSessionLoss:()=>false},{owner:()=>1,owns:()=>true,render:()=>{}});
s.functions=[{id:'one',name:'Example',version:1,function_ref:{id:'pin'}}];let selected=[];
globalThis.FormData=class{get(k){return {name:'Kept & reviewed',expires:'86400'}[k];}getAll(){return selected;}};
await s.create({id:'registry-mcp-create'});if(calls||!s.formError.includes('Select 1–16')||s.draft.name!=='Kept & reviewed')throw Error('Empty scope was sent or draft lost');
let html=s.page();if(!html.includes('registry-mcp-scope-help')||!html.includes('value="Kept &amp; reviewed"')||!html.includes('value="86400" selected'))throw Error('Draft not rendered');
selected=['one'];await s.create({id:'registry-mcp-create'});html=s.page();if(calls!==1||html.includes('invalid_schema')||!html.includes('value="one" checked')||!html.includes('Your entries are kept'))throw Error('Backend error lost fields or raw code leaked');
let submit={disabled:true},hint={textContent:''},error={};const form={id:'registry-mcp-create',querySelector:selector=>selector.startsWith('button')?submit:selector.includes('scope-help')?hint:error};
s.input({closest:()=>form,name:'version',value:'one',checked:false});if(!submit.disabled||!hint.textContent.includes('Select at least one'))throw Error('Unchecked scope remains actionable');
s.input({closest:()=>form,name:'version',value:'one',checked:true});if(submit.disabled)throw Error('Valid keyboard selection cannot create');""")
