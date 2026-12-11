"""Home shortcuts use saved Studio state without overwriting an owner draft."""

from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess

import pytest

from .test_local_python import python_service as python_service
from .test_local_control import local as local, login
from .test_studio_presets import text_config
from spl.personal.validation import new_id


ROOT = Path(__file__).parents[2] / "src/spl/personal/console/local"


def node(body):
    subprocess.run(
        [
            os.environ["SPL_NODE"],
            "--input-type=module",
            "-e",
            'import assert from "node:assert/strict";\n'
            "import {StudioPresets} from "
            + json.dumps((ROOT / "studio-presets.js").as_uri())
            + ";\n"
            + HARNESS
            + "\n"
            + body,
        ],
        check=True,
        capture_output=True,
        text=True,
    )


HARNESS = r"""
globalThis.document={documentElement:{lang:'en'},visibilityState:'visible',querySelector:()=>null,querySelectorAll:()=>[]};
globalThis.location={hash:'#studio/preset/card?from=home'};
globalThis.history={replaceState:(_a,_b,url)=>location.hash=url};
const copy=x=>structuredClone(x);
const config={kind:'text',profile:'exact',prompt:'Saved {{text}}',fields:[{id:'text',label:'Text',type:'multiline'}],settings:{context_tokens:4096,max_tokens:256},budgets:{seconds:300,tokens:32768,calls:8}};
let card={id:'card',revision:2,config_version:2,name:'Saved',description:'Purpose',tags:[],pinned:false,archived:false,config:copy(config)};
const records=new Map(),calls=[];
let home={revision:3,actions:[]};
const client={session:'owner',isSessionLoss:()=>false,call:async(path,request={})=>{
 calls.push({path,request:copy(request)});
 const method=request.method||'GET',base=path.split('?')[0];
 if(base==='/experience/home'){
  if(method==='POST'){if(request.body.expected_revision!==home.revision)throw {code:'home_revision_conflict',status:409};const b=request.body;home={revision:home.revision+1,actions:b.action==='save'?copy(b.actions):b.action==='pin'?[...home.actions,{kind:'preset',id:b.preset_id,name:null}]:home.actions.filter(a=>a.kind!=='preset'||a.id!==b.preset_id)};}
  return copy(home);
 }
 if(base==='/local-ai/tasks'||base==='/functions'||base==='/agents'||base==='/native-schedules')return [];
 if(base.startsWith('/studio/drafts/')){
  const id=base.slice('/studio/drafts/'.length),old=records.get(id)||{revision:0,value:null};
  if(method==='POST'){assert.equal(request.body.expected_revision,old.revision);const saved={revision:old.revision+1,value:copy(request.body.value)};records.set(id,saved);return copy(saved);}
  return copy(old);
 }
 if(base==='/studio/presets'&&method==='POST'){card={...card,...copy(request.body),revision:card.revision+1,config_version:card.config_version+1};return copy(card);}
 if(base==='/studio/presets/card')return copy(card);
 if(base==='/studio/runs')return method==='POST'?{id:'accepted-run'}:[];
 throw Error('Unexpected request '+path);
}};
const hooks={owner:()=>1,owns:()=>true,render:()=>{},route:()=>location.hash.split('?')[0].replace(/^#/, '')};
const screen=()=>new StudioPresets({client,h:hooks});
const writes=()=>calls.filter(c=>c.request.method==='POST');
const runWrites=()=>writes().filter(c=>c.path==='/studio/runs');
"""


def test_home_saved_choice_keeps_original_draft_and_reloads_isolated_inputs():
    node(r"""
const original={revision:7,value:{editor:{...copy(card),name:'Draft name',config:{...copy(config),prompt:'Unsaved {{text}}'}},values:{text:'α\r\nβ',removed:'kept in original'},remember:true,pendingSave:{operation_id:'accepted-save'}}};
records.set('card',copy(original));const s=screen();await s.enter();
assert.ok(s.homeDraftChoice);assert.equal(s.editor,null);assert.equal(writes().length,0);
assert.ok(calls.some(c=>c.path==='/studio/drafts/card?read_only=1'));
assert.match(s.page(),/Use saved configuration/);assert.match(s.page(),/Use draft configuration/);
await s.action('run');assert.equal(runWrites().length,0);assert.equal(writes().length,0);
await s.action('home-use-saved');const isolated=s.draftId;
assert.notEqual(isolated,'card');assert.deepEqual(s.editor.config,config);assert.deepEqual(s.values,{text:'α\r\nβ'});
assert.equal(s.pendingSave,null);assert.deepEqual(records.get('card'),original);
assert.equal(records.get(isolated).value.homeSource.source_draft_id,'card');
const reloaded=screen();await reloaded.enter();assert.equal(reloaded.draftId,isolated);assert.equal(reloaded.homeDraftChoice,null);assert.deepEqual(reloaded.values,s.values);
await reloaded.action('run');const accepted=runWrites()[0].request.body;
assert.equal(accepted.preset_id,'card');assert.equal(accepted.version,2);assert.equal(accepted.configuration,undefined);
assert.deepEqual(accepted.inputs,{text:'α\r\nβ'});assert.deepEqual(records.get('card'),original);
s.retire();reloaded.retire();
""")


def test_home_draft_choice_and_later_save_never_replace_source_record():
    node(r"""
const original={revision:4,value:{editor:{...copy(card),config:{...copy(config),prompt:'Draft {{text}}'}},values:{text:'retained input'},variantValues:{mask:'media:kept'},remember:true}};
records.set('card',copy(original));const s=screen();await s.enter();await s.action('home-use-draft');
const isolated=s.draftId;assert.equal(s.editor.config.prompt,'Draft {{text}}');assert.equal(s.values.text,'retained input');
assert.equal(s.variantValues.mask,'media:kept');assert.deepEqual(records.get('card'),original);
const reloaded=screen();await reloaded.enter();assert.equal(reloaded.homeDraftChoice,null);assert.equal(reloaded.editor.config.prompt,'Draft {{text}}');
await reloaded.save();assert.equal(reloaded.draftId,isolated);assert.deepEqual(records.get('card'),original);
assert.ok(writes().filter(c=>c.path.startsWith('/studio/drafts/')).every(c=>c.path!=='/studio/drafts/card'));
assert.equal(runWrites().length,0);s.retire();reloaded.retire();
""")


@pytest.mark.parametrize("kind", ["native", "text", "function", "agent", "workflow"])
def test_home_opens_latest_saved_config_for_every_kind_and_reuses_inputs(kind):
    node(
        "card.config.kind="
        + json.dumps(kind)
        + r""";if(card.config.kind==='workflow')card.config.steps=[];
records.set('card',{revision:2,value:{editor:copy(card),values:{text:'typed but not run'},remember:true}});
const original=copy(records.get('card')),s=screen();await s.enter();
assert.equal(s.homeDraftChoice,null);assert.equal(s.editor.config.kind,card.config.kind);assert.equal(s.values.text,'typed but not run');
assert.notEqual(s.draftId,'card');assert.deepEqual(records.get('card'),original);assert.equal(runWrites().length,0);
assert.match(s.homeButton(card),/data-sp="home-pin"/);s.retire();
"""
    )


def test_edit_scenario_preserves_normal_existing_editor_behavior():
    node(r"""
location.hash='#studio/presets/edit/card';records.set('card',{revision:8,value:{editor:{...copy(card),name:'Existing edit'},values:{text:'original input'}}});
const s=screen();await s.enter();assert.equal(s.editor.name,'Existing edit');assert.equal(s.draftId,'card');
assert.equal(s.values.text,'original input');assert.equal(s.homeDraftChoice,null);assert.equal(writes().length,0);s.retire();
""")


def test_home_reload_reviews_new_saved_revision_and_preserves_prior_branch():
    node(r"""
const s=screen();await s.enter();const branch=s.draftId,original=copy(records.get(branch));
card.name='New saved name';card.revision++;  // rename keeps config_version unchanged
const renamed=screen();await renamed.enter();assert.ok(renamed.homeDraftChoice);await renamed.action('home-use-saved');
assert.equal(renamed.editor.name,'New saved name');assert.notEqual(renamed.draftId,branch);assert.deepEqual(records.get(branch),original);
const priorId=renamed.draftId,prior=copy(records.get(priorId));card.config.prompt='New saved {{text}}';card.config_version++;card.revision++;
const changed=screen();await changed.enter();assert.ok(changed.homeDraftChoice);await changed.action('home-use-saved');
assert.equal(changed.editor.config.prompt,'New saved {{text}}');assert.deepEqual(records.get(priorId),prior);
assert.equal(runWrites().length,0);s.retire();renamed.retire();changed.retire();
""")


def test_home_pin_is_separate_from_studio_pin_and_conflict_keeps_inputs():
    node(r"""
const s=screen();s.editor=copy(card);s.values={text:'do not lose'};s.homeState=copy(home);
await s.action('home-pin','card');assert.equal(card.pinned,false);assert.equal(s.homeState.actions[0].id,'card');
assert.match(s.homeButton(card),/Unpin from Home/);await s.action('home-unpin','card');assert.equal(home.actions.length,0);
assert.ok(writes().every(c=>c.path==='/experience/home'));assert.equal(runWrites().length,0);
home.revision++;const count=writes().length;await s.action('home-pin','card');
assert.equal(writes().length,count+1);assert.match(s.homeError,/another tab/);assert.equal(s.values.text,'do not lose');assert.equal(s.editor.name,'Saved');s.retire();
""")


def test_save_and_pin_saves_configuration_before_shortcut_without_execution():
    node(r"""
location.hash='#studio/presets/new?draft=new';const s=screen();s.draftId='new';s.draftRevision=0;s.editor=copy(card);s.card=null;s.values={text:'input kept'};s.homeState=copy(home);
await s.action('save-pin');const saved=writes().findIndex(c=>c.path==='/studio/presets'),pinned=writes().findIndex(c=>c.path==='/experience/home');
assert.ok(saved>=0&&pinned>saved);assert.equal(runWrites().length,0);assert.equal(s.values.text,'input kept');assert.match(location.hash,/studio\/preset\//);s.retire();
""")


def test_studio_unpin_undo_restores_exact_order_and_alias_without_preset_mutation():
    node(r"""
home.actions=[{kind:'internal',id:'chat',name:'Talk'},{kind:'preset',id:'card',name:'My middle action'},{kind:'preset',id:'another',name:null}];
const original=copy(home.actions),s=screen();s.homeState=copy(home);s.editor=copy(card);s.card=copy(card);s.values={text:'my input'};s.undoId='separate-archive';
await s.action('home-unpin','card');assert.deepEqual(home.actions,[original[0],original[2]]);
assert.deepEqual(s.homeUndo,{actions:original,revision:home.revision});assert.equal(s.undoId,'separate-archive');
assert.match(s.page(),/Undo Home removal/);const expected=s.homeUndo.revision;
await s.action('home-undo');assert.deepEqual(home.actions,original);assert.equal(s.homeUndo,null);
const last=writes().at(-1);assert.equal(last.request.body.action,'save');assert.equal(last.request.body.expected_revision,expected);
assert.deepEqual(last.request.body.actions,original);assert.equal(s.values.text,'my input');assert.equal(card.pinned,false);assert.equal(s.undoId,'separate-archive');
assert.ok(writes().every(c=>c.path==='/experience/home'));assert.equal(runWrites().length,0);s.retire();
""")


def test_studio_home_undo_conflict_keeps_snapshot_and_local_inputs_without_retry():
    node(r"""
home.actions=[{kind:'internal',id:'chat',name:null},{kind:'preset',id:'card',name:'Middle'},{kind:'preset',id:'another',name:'Last'}];
const s=screen();s.homeState=copy(home);s.editor={...copy(card),name:'Unsaved edit'};s.values={text:'α\r\nβ'};
await s.action('home-unpin','card');const receipt=copy(s.homeUndo),afterRemoval=copy(s.homeState);
home={revision:home.revision+1,actions:[...home.actions,{kind:'internal',id:'run',name:null}]};const foreign=copy(home),count=writes().length;
await s.action('home-undo');assert.equal(writes().length,count+1);assert.deepEqual(home,foreign);assert.deepEqual(s.homeUndo,receipt);
assert.deepEqual(s.homeState,afterRemoval);assert.equal(s.editor.name,'Unsaved edit');assert.equal(s.values.text,'α\r\nβ');assert.match(s.homeError,/another tab/);
assert.ok(writes().every(c=>c.path==='/experience/home'));assert.equal(runWrites().length,0);s.retire();
""")


def test_home_archived_and_missing_presets_do_not_run_or_drop_drafts():
    node(r"""
card.archived=true;const s=screen();await s.enter();assert.match(s.page(),/archived/);await s.action('run');assert.equal(runWrites().length,0);s.retire();
location.hash='#studio/preset/card?from=home';records.set('card',{revision:9,value:{editor:copy(card),values:{text:'missing input'}}});
const saved=copy(records.get('card')),originalCall=client.call;client.call=async(path,request)=>{if(path==='/studio/presets/card')throw {status:404,code:'preset_missing'};return originalCall(path,request);};
const missing=screen();await missing.enter();assert.ok(missing.homeUnavailable);assert.match(missing.page(),/Open existing draft/);
assert.deepEqual(records.get('card'),saved);assert.equal(runWrites().length,0);missing.retire();
""")


def test_agent_create_scenario_and_model_review_do_not_bypass_version_approval():
    node(
        "const {AgentScreen}=await import("
        + json.dumps((ROOT / "agents.js").as_uri())
        + r""");
const agent=new AgentScreen(client,hooks);agent.current={id:'approved',name:'Agent',version:1,state:'approved',definition:{name:'Agent',model_profile:'exact',instructions:'Instructions',thinking:'off',tools:[],delegates:[],budgets:{tokens:100},max_output_tokens:16}};
assert.match(agent.detail(),/Create Studio scenario/);assert.match(agent.detail(),/studio\/presets\/new\?agent=approved/);
const s=screen();s.agents=[agent.current];s.functions=[];s.editor={config:{kind:'agent',fields:[],bindings:{},entity:'approved'}};
const html=s.stepEditor(s.editor.config,'config');assert.match(html,/new Agent version/);assert.match(html,/#agent\/approved/);assert.ok(!html.includes('data-sp-key="config.profile"'));
assert.equal(writes().length,0);s.retire();agent.retire();
"""
    )


def test_read_only_draft_keeps_accepted_save_correlation_and_revision(python_service):
    studio = python_service.service.studio
    entity = new_id()
    request = {
        "operation_id": new_id(),
        "id": new_id(),
        "expected_revision": 0,
        "name": "Saved",
        "config": text_config(),
    }
    value = {
        "editor": {"name": "Untouched draft", "config": text_config()},
        "values": {"product": "α\r\nβ"},
        "pendingSave": deepcopy(request),
    }
    original = studio.draft(entity, {"expected_revision": 0, "value": value})
    studio.save(request)
    assert studio.draft(entity, reconcile=False) == original
    assert studio.read("studio-draft/" + entity) == original
    ordinary = studio.draft(entity)
    assert ordinary["revision"] == original["revision"] + 1 and ordinary["value"]["pendingSave"] is None
    assert ordinary["value"]["values"] == value["values"]


@pytest.mark.asyncio
async def test_read_only_draft_route_stays_authenticated_and_does_not_reconcile(local):
    s, auth, _, app = local
    client, headers = await login(app, auth)
    entity = new_id()
    request = {
        "operation_id": new_id(),
        "id": new_id(),
        "expected_revision": 0,
        "name": "Saved",
        "config": text_config(),
    }
    original = s.studio.draft(
        entity, {"expected_revision": 0, "value": {"pendingSave": request, "values": {"product": "kept"}}}
    )
    s.studio.save(request)
    response = await client.get("/personal/v1/studio/drafts/" + entity + "?read_only=1", headers=headers)
    assert response.status_code == 200 and (await response.get_json())["data"] == original
    assert s.studio.read("studio-draft/" + entity) == original
    anonymous = app.test_client()
    denied = await anonymous.get("/personal/v1/studio/drafts/" + entity + "?read_only=1")
    assert denied.status_code in (401, 403)
