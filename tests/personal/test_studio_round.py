"""Directed regressions from the owner's build-76 rehearsal; no inference mocks presented as real UI acceptance."""

import io
import struct
import json
import os
import subprocess
from copy import deepcopy
from pathlib import Path
import pytest
from .test_local_python import python_service as python_service
from .test_local_control import local as local, login
from spl.personal.validation import new_id


def test_create_uses_same_gguf_context_as_settings(python_service, monkeypatch, tmp_path):
    s = python_service.service
    profile = deepcopy(s.local_ai.profile("qwen3.5-4b"))
    profile.pop("context_tokens", None)

    def string(value):
        b = value.encode()
        return struct.pack("<Q", len(b)) + b

    rows = [
        ("general.architecture", 8, string("llama")),
        ("llama.context_length", 4, struct.pack("<I", 16384)),
        ("tokenizer.ggml.tokens", 9, struct.pack("<IQ", 8, 1) + string("a")),
    ]
    raw = (
        b"GGUF"
        + struct.pack("<IQQ", 3, 1, len(rows))
        + b"".join(string(k) + struct.pack("<I", t) + v for k, t, v in rows)
    )
    path = tmp_path / "model.gguf"
    path.write_bytes(raw)
    monkeypatch.setattr(s.local_ai, "profile", lambda _: deepcopy(profile))
    monkeypatch.setattr(s.local_ai, "_artifact", lambda _: path)
    monkeypatch.setattr(s.local_ai, "model", lambda _: {"state": "ready"})
    chat = s.chats.create({"backend": "local", "model": "qwen3.5-4b", "context_window": 8192})
    assert chat["settings"]["context_tokens"] == 8192 and s.chats._profile(chat["model"])["context_tokens"] == 16384
    from spl.personal.local_python.service import PythonFailure

    with pytest.raises(PythonFailure):
        s.chats.create({"backend": "local", "model": "qwen3.5-4b", "context_window": 32768})


def test_failed_empty_answer_does_not_break_role_alternation(python_service):
    s = python_service.service
    saved = {
        "system_prompt": "Rules",
        "messages": [
            {"role": "user", "content": "First CSV\r\nα"},
            {"role": "assistant", "state": "failed", "content": "", "end_confirmed": True},
            {"role": "user", "content": "Retry after consent"},
        ],
    }
    before = deepcopy(saved)
    messages = s.chats._messages(saved)
    assert (
        messages
        == [
            {"role": "system", "content": "Rules"},
            {"role": "user", "content": "First CSV\r\nα\n\nRetry after consent"},
        ]
        and saved == before
    )


def test_remembered_placement_is_a_preference_without_cross_engine_consent(python_service):
    s = python_service.service
    profiles = s.local_ai.all_profiles()
    first = next(p for p in profiles if p["engine"]["id"] == "llama.cpp")
    other = next(p for p in profiles if p["engine"]["id"] != "llama.cpp")
    decision = s.placements.choose(
        first["engine"]["id"],
        {
            "placement": "host",
            "risk_tier": first["risk"]["engine_tier"],
            "engine_version": first["engine"]["min_release"],
            "confirmations": ["host_not_isolated"],
            "scope": "engine",
        },
    )
    assert (
        s.placements.preferred(first) == "host"
        and s.placements.preferred(other) == "host"
        and s.placements.resolve(other) is None
    )
    s.placements.choose(
        first["engine"]["id"],
        {
            "placement": "docker",
            "risk_tier": first["risk"]["engine_tier"],
            "engine_version": first["engine"]["min_release"],
            "confirmations": [],
            "scope": "profile:" + first["id"],
        },
    )
    assert s.placements.preferred(first) == "docker" and s.placements.preferred(other) == "host"


def node(js):
    subprocess.run(
        [os.environ["SPL_NODE"], "--input-type=module", "-e", js], check=True, capture_output=True, text=True
    )


def module(name):
    return json.dumps((Path(__file__).parents[2] / "src/spl/personal/console/local" / name).as_uri())


def test_safe_gfm_tables_preserve_cells_and_contain_html():
    node(
        "import assert from 'node:assert/strict';import {markdown} from "
        + module("markdown.js")
        + ";const html=markdown('| Item | Total |\\n| :--- | ---: |\\n| **α** | 42 |\\n| a\\\\|b | <img src=x onerror=alert(1)> |');assert.ok(html.includes('<table>'));assert.ok(html.includes('<strong>α</strong>'));assert.ok(html.includes('a|b'));assert.ok(html.includes('&lt;img'));assert.ok(!html.includes('<img'));assert.ok(html.includes('align-right'));assert.ok(markdown('```txt\\n| a | b |\\n| --- | --- |\\n```').includes('<code>| a | b |'));assert.ok(!markdown('a|b\\nc|d').includes('<table>'));"
    )


def test_result_geometry_uses_cssom_and_restores_position():
    node(
        "import assert from 'node:assert/strict';import {applyResultGeometry} from "
        + module("task-result.js")
        + ";const turn={dataset:{timelineLeft:'25',timelineWidth:'50'},style:{}},full={dataset:{timelineLeft:'0',timelineWidth:'100'},style:{}},comparison={dataset:{comparePosition:'73'},style:{}};const root={querySelectorAll:s=>s==='[data-timeline-left]'?[turn,full]:[comparison]};applyResultGeometry(root);assert.equal(turn.style.left,'25%');assert.equal(turn.style.width,'50%');assert.equal(full.style.width,'100%');assert.equal(comparison.style.clipPath,'inset(0 0 0 73%)');comparison.style.clipPath='';applyResultGeometry(root);assert.equal(comparison.style.clipPath,'inset(0 0 0 73%)');"
    )


def test_saving_speech_configuration_preserves_numeric_speed_and_voice():
    node(
        "import assert from 'node:assert/strict';import {StudioPresets} from "
        + module("studio-presets.js")
        + ";globalThis.location={hash:''};let saved;const definition={id:'tts.speak',title:'Read aloud',contract:{properties:{input:{properties:{text:{type:'string'}},required:['text']},options:{properties:{speed:{type:'number'},voice:{type:'string'}}}}}};const w={client:{call:async(path,request)=>saved=request.body.value},h:{render:()=>{}},activeTask:'tts.speak',definitions:[definition],profile:'kokoro',options:{speed:'1.1',voice:'bm_daniel'},current:null};const screen=new StudioPresets(w);await screen.saveTask();assert.equal(saved.editor.config.options.speed,1.1);assert.equal(saved.editor.config.options.voice,'bm_daniel');assert.deepEqual(saved.values,{});assert.ok(location.hash.startsWith('studio/presets/new?draft='));"
    )


def test_workflow_kind_change_keeps_stable_step_identity():
    node(
        "import assert from 'node:assert/strict';import {StudioPresets} from "
        + module("studio-presets.js")
        + ";const screen=new StudioPresets({client:{},h:{render:()=>{}}});screen.editor={config:{kind:'workflow',steps:[{id:'read',name:'Read document',kind:'text'}]}};screen.input({dataset:{spKey:'config.steps.0.kind'},value:'native',type:'select-one',tagName:'SELECT'});clearTimeout(screen.draftTimer);assert.equal(screen.editor.config.steps[0].id,'read');assert.equal(screen.editor.config.steps[0].name,'Read document');assert.equal(screen.editor.config.steps[0].kind,'native');"
    )


def test_starter_uses_the_effective_docker_fit_and_explains_a_refusal():
    from spl.personal.experience import starter_models, starter_status

    p = {
        "id": "chat",
        "title": "Example chat",
        "kind": "chat",
        "downloadable": True,
        "bytes": 100,
        "state": "in_cache",
        "selected_execution": {"placement": "docker"},
        "fit": {
            "capacity": {"status": "Fits in this Docker VM"},
            "availability": {"status": "Enough free memory now"},
            "terms": {},
        },
    }
    assert starter_models([p])[0]["id"] == "chat"
    p["fit"]["availability"] = {
        "status": "Not enough free memory now",
        "hint": "Free VM memory or choose host placement.",
    }
    status = starter_status([p])
    assert status["models"] == [] and "docker" in status["message"] and "Free VM memory" in status["message"]


def test_conflicting_editor_has_a_server_recovery_copy_before_reload():
    node(
        "import assert from 'node:assert/strict';import {StudioPresets} from "
        + module("studio-presets.js")
        + ";globalThis.location={hash:'#studio/presets/edit/card'};globalThis.history={replaceState:(a,b,url)=>location.hash=url};globalThis.document={documentElement:{lang:'en'},querySelector:()=>null};let recovery;const client={session:'owner',isSessionLoss:()=>false,call:async(path,req)=>{if(path==='/studio/drafts/card')throw {code:'preset_draft_conflict',publicMessage:'Conflict',status:409};recovery={path,body:req.body};return {revision:1};}};const screen=new StudioPresets({client,h:{render:()=>{}}});screen.draftId='card';screen.draftRevision=2;screen.editor={name:'My losing edit',config:{fields:[]}};screen.values={csv:'α,1\\r\\nβ,2'};await screen.persist();assert.notEqual(screen.draftId,'card');assert.equal(recovery.body.expected_revision,0);assert.equal(recovery.body.value.editor.name,'My losing edit');assert.equal(recovery.body.value.values.csv,'α,1\\r\\nβ,2');assert.equal(screen.draftRevision,1);assert.ok(location.hash.includes('?draft='+screen.draftId));assert.equal(screen.conflict,true);clearTimeout(screen.draftTimer);"
    )


@pytest.mark.asyncio
async def test_source_budget_refusal_explains_the_saved_limit_and_can_be_retried(local):
    from spl.personal.workload_limits import current, profiles

    s, auth, _, app = local
    client, h = await login(app, auth)
    text = "def reviewed(text: str) -> str:\n    # " + ("x" * 22000) + "\n    return text\n"
    response = await client.post(
        "/personal/v1/solution-sources/inspect", headers=h, json={"text": text, "entrypoint": None}
    )
    assert response.status_code == 413
    error = (await response.get_json())["error"]
    assert error["code"] == "input_too_large" and "16384" in error["message"] and "Resources" in error["message"]
    limits = current(s)
    limits["source_bytes"] = 65536
    profiles(s, {"name": "Reviewed source budget", "limits": limits})
    response = await client.post(
        "/personal/v1/solution-sources/inspect", headers=h, json={"text": text, "entrypoint": None}
    )
    assert response.status_code == 200 and (await response.get_json())["data"]["selected"] == "reviewed"


def test_failed_chat_retry_is_visible_outside_hover_only_actions():
    node(
        "import assert from 'node:assert/strict';import {conversation} from "
        + module("chat-layout.js")
        + ";const m={id:'failed',role:'assistant',content:'',state:'failed',end_confirmed:true,error:'Review the finite memory budget.'};const c={id:'chat',backend:'local',model:'pinned',context:{},messages:[m]};const screen={providers:[],markdown:x=>x,attachmentCards:()=>'',attachmentPanel:()=>'',attachments:[],message:''};const html=conversation(c,screen);const retry=html.indexOf('data-chat=\"retry\"');assert.ok(retry>0&&retry<html.indexOf('<div class=\"chat-message-actions\">'));assert.equal((html.match(/data-chat=\"retry\"/g)||[]).length,1);c.agent_id='approved-agent';assert.ok(!conversation(c,screen).includes('data-chat=\"retry\"'));"
    )


def test_raising_memory_does_not_warn_about_an_unchanged_storage_quota():
    node(
        "import assert from 'node:assert/strict';import {reducesLimitsBelowUse} from "
        + module("presentation.js")
        + ";const previous={memory_cap_bytes:37,model_storage_quota_bytes:64,processes:32,cpu_millicores:4000,model_resident_limit:0};const r={policy:{limits:previous},usage:{committed_memory_bytes:40,processes:0,cpu_millicores:0},model_storage_bytes:159,model_pool:{models:[{state:'loaded'},{state:'loaded'}]}};assert.equal(reducesLimitsBelowUse({...previous,memory_cap_bytes:64},r),false);assert.equal(reducesLimitsBelowUse({...previous,model_storage_quota_bytes:63},r),true);assert.equal(reducesLimitsBelowUse({...previous,memory_cap_bytes:36},r),true);assert.equal(reducesLimitsBelowUse({...previous,model_resident_limit:1},r),true);assert.equal(reducesLimitsBelowUse({...previous,model_resident_limit:2},r),false);"
    )


def test_failed_function_outcome_is_visible_in_agent_and_compact_history(python_service):
    from .test_agents import approve, publish
    from spl.personal.native_history import page

    s = python_service.service
    a = approve(s, publish(s))
    r = s.agents._new_run(s.agents._pin(a), "Generate image", caller={"kind": "owner"})
    r.update(
        state="succeeded",
        end_confirmed=True,
        answer="The selected profile needs a runtime check.",
        trace=[{"type": "tool_result", "tool_view": {"is_error": True}}],
    )
    s.agents._save(r)
    assert s.agents.status(r["id"])["action_outcome"]["failed_calls"] == 1
    summary = next(v for v in page(s, {"view": "summary", "kind": "agent"})["tasks"] if v["id"] == r["id"])
    assert summary["action_outcome"]["failed_calls"] == 1 and summary["action_outcome"]["completed_calls"] == 0
    node(
        "import assert from 'node:assert/strict';import {agentLabel} from "
        + module("agents.js")
        + ";import {actionOutcome} from "
        + module("agent-trace.js")
        + ";const row={action_outcome:{failed_calls:1,completed_calls:0,denied_calls:0}};assert.equal(agentLabel('succeeded',row),'Answer completed · Tool call failed');assert.ok(actionOutcome(row).includes('Action failed'));assert.equal(agentLabel('answer_completed_action_failed',{}),'Answer completed · Tool call failed');"
    )


def test_inline_validation_marks_the_matching_option_without_replacing_input():
    node(
        "import assert from 'node:assert/strict';import {StudioPresets} from "
        + module("studio-presets.js")
        + ";const attributes={},details={tagName:'DETAILS',parentElement:null,open:false},control={dataset:{spKey:'config.steps.2.options.speed'},value:'999',parentElement:details,setAttribute:(k,v)=>attributes[k]=v,removeAttribute:k=>delete attributes[k]},slot={dataset:{spErrorPath:'config.steps.2.options'},textContent:'',parentElement:details},general={textContent:''};globalThis.document={querySelector:s=>general,querySelectorAll:s=>s==='[data-sp-error-path]'?[slot]:s==='[data-sp-invalid]'?(attributes['data-sp-invalid']!==undefined?[control]:[]):[control]};const screen=new StudioPresets({client:{},h:{render:()=>assert.fail('Validation must not replace the active field')}});screen.validation('Speed is unsupported.','steps.2.options.speed');assert.equal(slot.textContent,'Speed is unsupported.');assert.equal(attributes['aria-invalid'],'true');assert.equal(control.value,'999');assert.equal(details.open,true);screen.validation();assert.equal(slot.textContent,'');assert.equal(attributes['aria-invalid'],undefined);"
    )


def test_cleared_number_is_missing_instead_of_silently_becoming_zero():
    node(
        "import assert from 'node:assert/strict';import {StudioPresets} from "
        + module("studio-presets.js")
        + ";const screen=new StudioPresets({client:{},h:{render:()=>{}}});screen.editor={config:{fields:[{id:'quantity',type:'number',required:true}]}};screen.values={quantity:12};screen.refreshPreview=()=>{};screen.input({dataset:{spValue:'quantity'},value:'',type:'number'});clearTimeout(screen.draftTimer);assert.equal(Object.hasOwn(screen.values,'quantity'),false);"
    )


@pytest.mark.asyncio
async def test_studio_option_field_survives_the_http_error_envelope(local):
    from spl.personal.studio_presets import native_config

    s, auth, _, app = local
    client, h = await login(app, auth)
    config = native_config("tts.speak")
    config["options"] = {"speed": 999}
    response = await client.post(
        "/personal/v1/studio/preview", headers=h, json={"config": config, "inputs": {"text": "Check."}}
    )
    error = (await response.get_json())["error"]
    assert response.status_code == 422 and error["details"] == {"field": "options.speed"}
    assert "maximum" in error["message"]


def test_import_review_stays_in_catalog_and_survives_visiting_a_run():
    node(
        "import assert from 'node:assert/strict';import {StudioPresets} from "
        + module("studio-presets.js")
        + ";let route='studio';const screen=new StudioPresets({client:{},h:{route:()=>route}});screen.importOpen=true;screen.importManifest={schema_version:1};assert.ok(screen.importView().includes('Choose Studio manifest'));route='studio/run/saved';assert.equal(screen.importView(),'');route='studio';assert.ok(screen.importView().includes('Choose Studio manifest'));assert.equal(screen.importManifest.schema_version,1);"
    )
