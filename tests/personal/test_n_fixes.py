"""Directed independent build119 regressions; no full component runner."""

from copy import deepcopy
import json
import pytest
from .test_local_python import python_service as python_service
from .test_studio_round import node, module
from .test_studio_presets import text_config
from spl.personal.studio_presets import native_config
from spl.personal.local_python.service import PythonFailure
from spl.personal.validation import new_id


def test_native_contract_alternatives_and_optional_media_are_preserved():
    remove = native_config("image.remove_background")
    assert remove["bindings"] == {"image": {"field": "image"}}
    assert remove["fields"][0]["type"] == "file" and remove["fields"][0]["required"]
    edit = native_config("image.edit")
    fields = {f["id"]: f for f in edit["fields"]}
    assert fields["mask"]["type"] == "file" and not fields["mask"]["required"]
    assert fields["references"]["type"] == "files" and not fields["references"]["required"]
    assert edit["bindings"]["references"] == {"field": "references"}


def test_native_missing_alternative_is_refused_before_acceptance(python_service, monkeypatch):
    s = python_service.service
    config = native_config("image.remove_background")
    config.update(fields=[], bindings={})
    card = s.studio.save({"name": "Old broken form", "config": config})
    monkeypatch.setattr(
        s.studio, "resolve_models", lambda *a: pytest.fail("Missing image must be rejected before model dispatch")
    )
    with pytest.raises(PythonFailure) as error:
        s.studio.snapshot(card["id"], {})
    assert "Check inputs" in error.value.public_message and s.studio.history(card["id"]) == []


def test_json_workflow_requires_explicit_serialization(python_service):
    s = python_service.service
    first = text_config()
    first.update(id="json", output_format="json", prompt="Return JSON")
    second = text_config()
    second.update(
        id="copy", prompt="Use {{source_text}}", bindings={"source_text": {"step": {"id": "json", "output": "text"}}}
    )
    config = {
        "kind": "workflow",
        "fields": [],
        "steps": [first, second],
        "budgets": {"seconds": 300, "tokens": 32768, "calls": 8},
    }
    with pytest.raises(PythonFailure) as error:
        s.studio.checked(config)
    assert "unavailable" in error.value.public_message
    second["bindings"]["source_text"]["step"]["output"] = "result"
    with pytest.raises(PythonFailure) as error:
        s.studio.checked(config)
    assert "expects text" in error.value.public_message
    second["bindings"]["source_text"]["step"]["output"] = "json_text"
    s.studio.checked(config)
    result = s.studio.bound(
        second, {"snapshot": {"inputs": {}}, "steps": [{"id": "json", "result": {"price": 32, "sku": "HW-21"}}]}
    )
    assert json.loads(result["source_text"]) == {"price": 32, "sku": "HW-21"}


def test_needs_setup_precedes_unknown_context_and_keeps_settings(python_service, monkeypatch):
    s = python_service.service
    c = text_config()
    c.update(profile="qwen3.5-2b", settings={"context_tokens": 8192, "max_tokens": 512})
    before = deepcopy(c)
    monkeypatch.setattr(s.local_ai, "model", lambda _: {"state": "not_downloaded"})
    monkeypatch.setattr(s.chats, "_profile", lambda _: pytest.fail("Do not infer a maximum for missing weights"))
    with pytest.raises(PythonFailure) as error:
        s.studio.resolve_models(c)
    assert error.value.code == "preset_needs_setup" and c == before


def test_retry_keeps_old_partial_media_with_its_identity(python_service):
    s = python_service.service
    s.scheduler.close()
    entity = new_id()
    child = new_id()
    media = [{"media_ref": "media:" + "0" * 64, "media_type": "audio/wav"}]
    saved = {
        "id": "speech",
        "operation_id": new_id(),
        "state": "partial",
        "child_id": child,
        "end_confirmed": True,
        "result": {"audio": media[0]["media_ref"]},
        "media": media,
        "provenance": {"profile_id": "exact-voice", "profile_revision": "old-revision"},
        "settled": True,
    }
    run = {
        "id": entity,
        "state": "failed",
        "end_confirmed": True,
        "steps": [saved],
        "usage": {"tokens": 0, "calls": 1},
        "snapshot": {"config": native_config("tts.speak"), "models": [], "dependencies": []},
    }
    s.studio.write("studio-run/" + entity, run)
    r = s.studio.retry(entity, {})
    current = r["steps"][0]
    old = current["attempts"][0]
    assert (
        old["state"] == "partial"
        and old["child_id"] == child
        and old["media"] == media
        and old["provenance"]["profile_revision"] == "old-revision"
    )
    assert (
        current["child_id"] is None
        and current["result"] is None
        and "media" not in current
        and "provenance" not in current
    )


def test_measurement_operation_lookup_is_read_only(python_service):
    q = python_service.service.local_ai.qualifications
    operation = new_id()
    entity = new_id()
    q.jobs[entity] = {
        "id": entity,
        "operation_id": operation,
        "profile_id": "exact-model",
        "end_confirmed": True,
        "state": "succeeded",
    }
    before = deepcopy(q.jobs)
    assert q.operation(operation)["id"] == entity and q.jobs == before
    with pytest.raises(PythonFailure):
        q.operation(new_id())
    assert q.jobs == before


def test_success_without_end_keeps_root_active_and_reserve(python_service, monkeypatch):
    import time

    s = python_service.service
    s.scheduler.close()
    studio = s.studio
    entity = new_id()
    child = {"state": "succeeded", "end_confirmed": False, "result": None, "usage": {"tokens": 41}}
    saved = {"id": "step", "state": "succeeded", "child_id": new_id(), "end_confirmed": False, "result": None}
    run = {
        "id": entity,
        "state": "running",
        "end_confirmed": False,
        "cancel_requested": False,
        "created_at": time.time(),
        "steps": [saved],
        "usage": {"tokens": 0, "calls": 1},
        "snapshot": {"config": native_config("tts.speak")},
    }
    studio.write("studio-run/" + entity, run)
    studio.active.add(entity)
    monkeypatch.setattr(studio, "_status", lambda *args: deepcopy(child))
    studio.tick()
    pending = studio.run(entity)
    assert not pending["end_confirmed"] and entity in studio.active
    assert pending["active_token_reserve"] == 41 and pending["usage"]["tokens"] == 0
    assert not pending["steps"][0].get("settled")
    child["end_confirmed"] = True
    studio.tick()
    studio.tick()
    finished = studio.run(entity)
    assert finished["end_confirmed"] and finished["steps"][0]["end_confirmed"]
    assert finished["active_token_reserve"] == 0 and finished["usage"]["tokens"] == 41
    assert finished["steps"][0]["settled"] and entity not in studio.active


def test_option_controls_keep_numbers_null_and_clear_values():
    node(
        "import assert from 'node:assert/strict';import {StudioPresets} from "
        + module("studio-presets.js")
        + ";import {optionValue} from "
        + module("studio-schema.js")
        + ";globalThis.document={documentElement:{lang:'en'},querySelector:()=>null};const screen=new StudioPresets({client:{},h:{render:()=>{}}});screen.editor={config:{kind:'native',task:'image.upscale',options:{},fields:[]}};screen.definitions=[{id:'image.upscale',contract:{properties:{options:{properties:{scale:{enum:[2,4]},strength:{anyOf:[{type:'number',minimum:0,maximum:1},{type:'null'}]}}}}}}];screen.input({dataset:{spKey:'config.options.scale',spCodec:'json'},value:'4',type:'select-one',tagName:'SELECT'});assert.equal(screen.editor.config.options.scale,4);let html=screen.options(screen.editor.config,'config');assert.match(html,/value=\"4\" selected/);assert.match(html,/step=\"any\" data-number/);screen.input({dataset:{spKey:'config.options.strength',number:''},value:'0.7',type:'number',tagName:'INPUT'});assert.equal(screen.editor.config.options.strength,.7);screen.input({dataset:{spKey:'config.options.strength',number:''},value:'',type:'number',tagName:'INPUT'});assert.ok(!Object.hasOwn(screen.editor.config.options,'strength'));assert.equal(optionValue('42',{anyOf:[{type:'integer'},{type:'null'}]}),42);screen.retire();"
    )


def test_native_editor_exposes_variants_and_optional_bindings():
    from spl.personal.task_contracts import contract

    definitions = [{"id": k, "contract": contract(k)} for k in ("image.remove_background", "image.edit")]
    node(
        "import assert from 'node:assert/strict';import {StudioPresets} from "
        + module("studio-presets.js")
        + ";const screen=new StudioPresets({client:{},h:{render:()=>{}}});screen.definitions="
        + json.dumps(definitions)
        + ";screen.editor={config:{kind:'native',fields:[]}};screen.configureNative(screen.editor.config,'image.remove_background');assert.equal(screen.editor.config.fields[0].type,'file');screen.input({dataset:{spVariant:'config'},value:'1'});assert.deepEqual(screen.editor.config.bindings,{images:{field:'images'}});assert.equal(screen.editor.config.fields[0].type,'files');screen.configureNative(screen.editor.config,'image.edit');assert.equal(screen.editor.config.fields.find(f=>f.id==='mask').required,false);assert.equal(screen.editor.config.fields.find(f=>f.id==='references').type,'files');screen.retire();"
    )


def test_readiness_load_failure_keeps_catalog_without_fake_setup():
    node(
        "import assert from 'node:assert/strict';import {StudioPresets} from "
        + module("studio-presets.js")
        + ";import {LocalError} from "
        + module("client.js")
        + ";globalThis.document={documentElement:{lang:'en'}};const card={id:'saved',name:'Saved',tags:[],config:{kind:'text',profile:'exact',fields:[]}};const client={isSessionLoss:()=>false,call:async path=>{if(path==='/local-ai/tasks')throw new LocalError('connection_lost');return {items:[card],has_more:false};}};const screen=new StudioPresets({client,h:{owner:()=>1,owns:()=>true,render:()=>{},route:()=> 'studio'}});await screen.enter('studio');assert.equal(screen.items[0].id,'saved');assert.equal(screen.readiness(card),'Status unavailable');assert.ok(!screen.error.includes('connection_lost'));assert.ok(screen.error.includes('connection'));screen.retire();"
    )


def test_accepted_measure_recovers_by_id_after_loading_error_without_replay():
    node(
        "import assert from 'node:assert/strict';import {TaskWorkspace} from "
        + module("task-workspace.js")
        + ";globalThis.document={documentElement:{lang:'en'},visibilityState:'visible'};let posts=0,broken=true;const id='accepted-id';const w=Object.create(TaskWorkspace.prototype);w.measurements=new Map();w.client={session:null,isSessionLoss:()=>false,call:async(path,req)=>{if(req?.method==='POST'){posts++;return {id,profile_id:'flux',state:'checking',end_confirmed:false};}assert.equal(path,'/local-ai/qualifications/'+id);if(broken)throw {publicMessage:'Status unavailable'};return {id,state:'succeeded',end_confirmed:true,metrics:{probes:[{seconds:15.69}]}};}};w.h={render:()=>{},route:()=> 'models'};w.schedule=()=>{};await w.measure('flux','image.generate');await w.pollMeasurements('flux|image.generate');assert.equal(posts,1);assert.ok(w.measurements.get('flux|image.generate').error);broken=false;await w.pollMeasurements('flux|image.generate');assert.equal(posts,1);assert.equal(w.measurementFor('flux','image.generate').state,'succeeded');assert.ok(w.measurementPanel('flux').includes('15.69'));assert.ok(!w.measurementPanel('flux').includes('connection_lost'));"
    )


def test_switching_native_variant_preserves_previous_file_in_draft_only():
    from spl.personal.task_contracts import contract

    node(
        "import assert from 'node:assert/strict';import {StudioPresets} from "
        + module("studio-presets.js")
        + ";const screen=new StudioPresets({client:{},h:{render:()=>{}}});screen.definitions=[{id:'image.remove_background',contract:"
        + json.dumps(contract("image.remove_background"))
        + "}];screen.editor={config:{kind:'native',fields:[]}};screen.configureNative(screen.editor.config,'image.remove_background');screen.values={image:'media:previous'};screen.input({dataset:{spVariant:'config'},value:'1'});assert.deepEqual(screen.values,{});assert.equal(screen.draftValue().variantValues.image,'media:previous');screen.input({dataset:{spVariant:'config'},value:'0'});assert.equal(screen.values.image,'media:previous');screen.retire();"
    )


def test_json_text_binding_choices_are_explicit_and_compatible():
    node(
        "import assert from 'node:assert/strict';import {StudioPresets} from "
        + module("studio-presets.js")
        + ";const screen=new StudioPresets({client:{},h:{}});const earlier={id:'json',kind:'text',output_format:'json'},next={kind:'text',bindings:{source_text:{step:{id:'json',output:'text'}}}};screen.editor={config:{fields:[],steps:[earlier,next]}};const html=screen.sources(next,'config.steps.1',1);assert.ok(html.includes('JSON as text (serialize)'));assert.ok(!html.includes('value=\"step:json:result\"'));assert.ok(html.includes('Saved source is unavailable'));assert.equal(screen.compatibleOutput(next,'source_text',earlier,'result'),false);"
    )


def test_reload_recovers_measurement_even_when_catalog_loading_fails():
    node(
        "import assert from 'node:assert/strict';import {TaskWorkspace} from "
        + module("task-workspace.js")
        + ";globalThis.document={documentElement:{lang:'en'},visibilityState:'visible'};globalThis.location={hash:'#library/models?model=flux'};const w=Object.create(TaskWorkspace.prototype);w.measurements=new Map([['flux|image.generate',{id:'accepted',operation_id:'operation',profile:'flux',task:'image.generate'}]]);w.sequence=0;w.query='';w.presets={handles:()=>false};w.imports={open:false};w.catalog=null;w.retire=()=>w.sequence++;w.schedule=()=>{};w.h={route:()=> 'models',owner:()=>1,owns:()=>true,render:()=>{}};let posts=0;w.client={session:null,isSessionLoss:()=>false,call:async(path,req)=>{if(req?.method==='POST')posts++;if(path==='/local-ai/qualifications/accepted')return {id:'accepted',state:'succeeded',end_confirmed:true,metrics:{probes:[{seconds:15.69}]}};throw {publicMessage:'Catalog unavailable'};}};await w.enter('models');assert.equal(posts,0);assert.ok(w.models().includes('15.69'));assert.ok(w.models().includes('Check measurement status'));assert.ok(w.models().includes('status is unavailable'));"
    )


def test_file_upload_blocks_launch_until_all_refs_are_ready():
    node(
        "import assert from 'node:assert/strict';import {StudioPresets} from "
        + module("studio-presets.js")
        + ";globalThis.document={documentElement:{lang:'en'}};let finish,started,posts=0;const waiting=new Promise(r=>finish=r);const client={isSessionLoss:()=>false,call:async(path)=>{posts++;if(path==='/media/uploads'){started=true;await waiting;return {id:'upload',offset:1};}if(path.endsWith('/finish'))return {media_ref:'media:ready'};throw Error('Unexpected request '+path);}};const screen=new StudioPresets({client,h:{render:()=>{}}});screen.editor={config:{fields:[{id:'images',type:'files'}]}};screen.persist=async()=>{};const upload=screen.change({dataset:{spFile:'images'},files:[Object.assign(new Blob([new Uint8Array([1])]),{name:'a.png'})]});assert.equal(started,true);assert.equal(screen.pendingUploads.size,1);await screen.action('run');assert.equal(posts,1);assert.match(screen.notice,/Uploading/);assert.equal(screen.values.images,undefined);finish();await upload;assert.deepEqual(screen.values.images,['media:ready']);assert.equal(screen.pendingUploads.size,0);assert.equal(posts,2);screen.retire();"
    )
