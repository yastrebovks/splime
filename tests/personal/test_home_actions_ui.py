"""Actual Home controller with a strict CAS transport fixture; no browser or effects."""

import os
from pathlib import Path
import shutil
import subprocess

import spl.personal


COMMON = r"""
import assert from 'node:assert/strict';
globalThis.document={documentElement:{lang:'en'},querySelector:selector=>({focus(){globalThis.focused=selector;}})};
const {HomeActions,setPresetHomeShortcut,homeShortcutPinned,homeShortcutError}=await import(process.argv[1]+'/home-actions.js');
const clone=value=>structuredClone(value);
function fixture(){
 const presets=['native','text','function','agent','workflow'].map((kind,i)=>({id:'preset-'+i,name:'Scenario '+kind,description:'Saved '+kind,revision:1,archived:false,config:{kind,fields:[],settings:{exact:true}}}));
 const defaults=[{kind:'internal',id:'chat',name:null},{kind:'internal',id:'run',name:null},{kind:'preset',id:presets[0].id,name:'Transcribe'}];
 let saved={schema_version:1,revision:0,customized:false,actions:clone(defaults),defaults:clone(defaults),setup_hint_hidden:false};
 const calls=[];let owner=1,renders=0;
 const response=()=>({...clone(saved),items:saved.actions.map(a=>{const p=presets.find(p=>p.id===a.id);return {...a,title:p?.name||({chat:'Start a chat',run:'Run a Function or Agent'})[a.id]||a.id,description:p?.description||'',preset_kind:p?.config.kind||null,status:a.kind==='internal'?'ready':!p?'missing':p.archived?'archived':'ready'};})});
 const client={isSessionLoss:()=>false,async call(path,options){calls.push({path,body:clone(options?.body)});
  if(path.startsWith('/studio/presets?')){const p=new URLSearchParams(path.split('?')[1]),offset=Number(p.get('offset')),q=p.get('q').toLowerCase(),items=presets.filter(x=>!x.archived&&x.name.toLowerCase().includes(q));return {items:clone(items.slice(offset,offset+2)),offset,has_more:items.length>offset+2};}
  if(path.startsWith('/studio/presets/')){const id=path.split('/')[3],preset=presets.find(p=>p.id===id);assert.ok(preset);if(options){assert.deepEqual(options.body,{action:'restore',expected_revision:preset.revision});preset.archived=false;preset.revision++;}return clone(preset);}
  assert.equal(path,'/experience/home');if(!options)return response();const b=options.body;assert.equal(b.expected_revision,saved.revision,'CAS expected revision');
  if(b.action==='save'){assert.deepEqual(Object.keys(b).sort(),['action','actions','expected_revision']);for(const a of b.actions)assert.deepEqual(Object.keys(a).sort(),['id','kind','name']);saved.actions=clone(b.actions);saved.customized=true;}
  else if(b.action==='restore_defaults'){saved.actions=clone(defaults);saved.customized=false;}
  else if(b.action==='dismiss_setup')saved.setup_hint_hidden=true;
  else if(b.action==='pin'||b.action==='unpin'){const found=saved.actions.some(a=>a.kind==='preset'&&a.id===b.preset_id);if(found===(b.action==='pin'))return response();saved.actions=b.action==='pin'?[...saved.actions,{kind:'preset',id:b.preset_id,name:null}]:saved.actions.filter(a=>a.kind!=='preset'||a.id!==b.preset_id);saved.customized=true;}
  else assert.fail('Unexpected mutation '+b.action);saved.revision++;return response();
 }};
 const hooks={owner:()=>owner,owns:o=>o===owner,render:()=>{renders++;},setupIncomplete:()=>true};
 return {client,presets,calls,hooks,response,external(actions){saved.actions=clone(actions);saved.revision++;},retire(){owner++;},get saved(){return saved;},get renders(){return renders;}};
}
"""


def run(script):
    node = os.environ.get("SPL_NODE") or shutil.which("node")
    assert node
    root = (Path(spl.personal.__file__).parent / "console/local").as_uri()
    result = subprocess.run(
        [node, "--input-type=module", "--eval", COMMON + script, root], capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0, result.stderr


def test_home_reads_once_and_links_saved_presets_without_native_execution_or_polls():
    run(r"""
const f=fixture(),h=new HomeActions(f.client,f.hooks);await h.enter();const before=f.calls.length;
for(let n=0;n<20;n++)h.page();assert.equal(f.calls.length,before);
const html=h.page();assert.match(html,/#studio\/preset\/preset-0\?from=home/);assert.doesNotMatch(html,/#studio\/asr\.transcribe|data-home-action="(?:run|execute)"/);
assert.match(html,/Customize Home/);assert.match(html,/Finish setup/);assert.match(html,/Dismiss reminder/);
assert.deepEqual(f.calls.map(c=>c.path),['/experience/home']);
""")


def test_rename_keyboard_order_save_reload_and_shortcut_only_undo():
    run(r"""
const f=fixture(),h=new HomeActions(f.client,f.hooks);await h.enter();const originals=clone(f.presets);await h.action('customize');
h.input({dataset:{homeName:'preset:preset-0'},value:'My recording'});
let prevented=false;assert.equal(h.keydown({altKey:true,key:'ArrowUp',preventDefault(){prevented=true;},target:{closest:()=>({dataset:{homeRow:'preset:preset-0'}})}}),true);
assert.equal(prevented,true);assert.equal(h.draft[1].id,'preset-0');assert.match(globalThis.focused,/home-name="preset:preset-0"/);
await h.action('save');assert.equal(f.saved.actions[1].name,'My recording');assert.deepEqual(f.presets,originals);
const again=new HomeActions(f.client,f.hooks);await again.enter();assert.equal(again.value.actions[1].name,'My recording');assert.equal(again.value.actions[1].id,'preset-0');
await h.action('customize');await h.action('remove','preset:preset-0');assert.equal(f.saved.actions.length,3,'Draft removal is not an implicit mutation');
await h.action('undo-local');assert.equal(h.draft.length,3);await h.action('remove','preset:preset-0');await h.action('save');assert.equal(f.saved.actions.length,2);
await h.action('undo');assert.equal(f.saved.actions.length,3);assert.equal(f.saved.actions[1].name,'My recording');assert.deepEqual(f.presets,originals);
assert.ok(f.calls.filter(c=>c.body).every(c=>c.path==='/experience/home'));
""")


def test_explicit_empty_is_preserved_and_defaults_do_not_replace_presets_or_setup_choice():
    run(r"""
const f=fixture(),h=new HomeActions(f.client,f.hooks);await h.enter();await h.action('dismiss-setup');const presets=clone(f.presets);await h.action('customize');
for(const a of [...h.draft])await h.action('remove',a.kind+':'+a.id);await h.action('save');assert.deepEqual(f.saved.actions,[]);
const reloaded=new HomeActions(f.client,f.hooks);await reloaded.enter();const html=reloaded.page();assert.match(html,/Home has no shortcuts/);assert.match(html,/Add action/);assert.match(html,/Restore defaults/);assert.doesNotMatch(html,/Finish setup|Transcribe/);
await reloaded.action('defaults');assert.equal(f.saved.actions.length,3);assert.equal(f.saved.setup_hint_hidden,true);assert.deepEqual(f.presets,presets);
""")


def test_two_tab_conflict_and_stale_undo_keep_local_list_until_explicit_compare():
    run(r"""
const f=fixture(),h=new HomeActions(f.client,f.hooks);const original=f.client.call;f.client.call=async(path,opts)=>{if(opts&&path==='/experience/home'&&opts.body.expected_revision!==f.saved.revision){f.calls.push({path,body:clone(opts.body)});throw {code:'home_revision_conflict',status:409};}return original(path,opts);};
await h.enter();await h.action('customize');h.input({dataset:{homeName:'internal:chat'},value:'Keep my tab'});const local=clone(h.draft);
f.external([{kind:'internal',id:'run',name:'Other tab'}]);await h.action('save');assert.equal(h.conflict,true);assert.deepEqual(h.draft,local);assert.equal(f.saved.actions[0].name,'Other tab');
const requests=f.calls.length;h.page();assert.equal(f.calls.length,requests);await h.action('reload');assert.deepEqual(h.draft,local);assert.equal(h.value.actions[0].name,'Other tab');assert.match(h.page(),/Current saved Home/);
await h.action('save');assert.equal(f.saved.actions[0].name,'Keep my tab');f.external([{kind:'internal',id:'chat',name:'New external'}]);await h.action('undo');assert.equal(h.conflict,true);assert.equal(f.saved.actions[0].name,'New external');assert.equal(h.draft[0].name,'Other tab');
""")


def test_picker_paginates_all_five_types_and_duplicates_do_not_copy_configuration():
    run(r"""
const f=fixture(),h=new HomeActions(f.client,f.hooks);await h.enter();await h.action('add');assert.equal(h.choices.length,2);assert.equal(h.hasMore,true);
await h.action('more');await h.action('more');assert.deepEqual(h.choices.map(c=>c.config.kind),['native','text','function','agent','workflow']);
const html=h.pickerView();for(const kind of ['native','text','function','agent','workflow'])assert.match(html,new RegExp('value="'+kind+'"'));
for(const p of f.presets)await h.action('select',p.id);assert.equal(h.draft.filter(a=>a.kind==='preset').length,5);
assert.equal(h.title(h.draft.find(a=>a.id==='preset-4')),'Scenario workflow');
await h.action('select','preset-0');assert.equal(h.draft.filter(a=>a.id==='preset-0').length,1);await h.action('save');for(const a of f.saved.actions)assert.deepEqual(Object.keys(a).sort(),['id','kind','name']);
assert.ok(f.calls.filter(c=>c.path.startsWith('/studio/presets?')).every(c=>!c.body));
""")


def test_removed_internal_actions_can_be_added_without_resetting_other_shortcuts():
    run(r"""
const f=fixture();f.external([{kind:'preset',id:'preset-0',name:'Keep alias'}]);const h=new HomeActions(f.client,f.hooks);await h.enter();await h.action('add');
assert.match(h.pickerView(),/data-home-action="select-internal" data-home-id="chat"/);assert.match(h.pickerView(),/data-home-action="select-internal" data-home-id="run"/);
await h.action('select-internal','chat');await h.action('select-internal','run');await h.action('select-internal','arbitrary');await h.action('save');
assert.deepEqual(f.saved.actions,[{kind:'preset',id:'preset-0',name:'Keep alias'},{kind:'internal',id:'chat',name:null},{kind:'internal',id:'run',name:null}]);
assert.doesNotMatch(h.page(),/Restore defaults/);assert.match(h.page(),/>Start a chat</);assert.match(h.page(),/>Run a Function or Agent</);
""")


def test_missing_archived_and_long_names_have_safe_actions_and_restore_presets_explicitly():
    run(r"""
const f=fixture();f.presets[0].archived=true;const long='<img src=x onerror=alert(1)> '+ 'Очень длинное имя '.repeat(30);f.external([{kind:'preset',id:'preset-0',name:long},{kind:'preset',id:'gone',name:'Unavailable'}]);const h=new HomeActions(f.client,f.hooks);await h.enter();
const html=h.page();assert.match(html,/scenario is archived/);assert.match(html,/scenario is unavailable/);assert.match(html,/Restore scenario/);assert.match(html,/Remove shortcut/);assert.match(html,/&lt;img/);assert.doesNotMatch(html,/<img src=x|href="#studio\/preset\/gone/);
await h.action('restore-preset','preset-0');assert.equal(f.presets[0].archived,false);assert.equal(h.busy,false);assert.match(h.page(),/#studio\/preset\/preset-0\?from=home/);
await h.action('remove','preset:gone');assert.equal(f.saved.actions.length,1);assert.equal(f.presets.length,5);
""")


def test_shared_studio_pin_helper_is_idempotent_and_conflict_never_retries():
    run(r"""
const f=fixture();let state=await setPresetHomeShortcut(f.client,f.presets[1],{pinned:true});assert.equal(homeShortcutPinned(state,'preset-1'),true);const revision=state.revision;
state=await setPresetHomeShortcut(f.client,'preset-1',{pinned:true,state});assert.equal(state.revision,revision);state=await setPresetHomeShortcut(f.client,'preset-1',{pinned:false,state});assert.equal(homeShortcutPinned(state,'preset-1'),false);
const client={call:async()=>{throw {code:'home_revision_conflict'};}};await assert.rejects(setPresetHomeShortcut(client,'x',{state}),e=>e.code==='home_revision_conflict');assert.match(homeShortcutError({code:'home_revision_conflict'}),/changes are kept/);assert.doesNotMatch(homeShortcutError({code:'home_layout_unsupported',publicMessage:'home_layout_unsupported'}),/home_layout_unsupported/);
""")


def test_retired_read_or_save_cannot_replace_new_home_and_busy_input_is_fenced():
    run(r"""
const f=fixture();let resolve;const delayed={call:()=>new Promise(r=>resolve=r),isSessionLoss:()=>false},h=new HomeActions(delayed,f.hooks);const read=h.enter();h.retire();resolve(f.response());await read;assert.equal(h.value,null);
const actual=new HomeActions(f.client,f.hooks);await actual.enter();await actual.action('customize');actual.input({dataset:{homeName:'internal:chat'},value:'Before save'});const prior=clone(actual.value);actual.client={call:()=>new Promise(r=>resolve=r),isSessionLoss:()=>false};const save=actual.action('save');assert.equal(actual.busy,true);actual.input({dataset:{homeName:'internal:chat'},value:'Must not race'});assert.equal(actual.draft[0].name,'Before save');actual.retire();resolve({...f.response(),revision:8});await save;assert.deepEqual(actual.value,prior);
""")


def test_home_wiring_has_no_poll_fetch_and_uses_scoped_responsive_focus_tokens():
    base = Path(spl.personal.__file__).parent / "console/local"
    app = (base / "app.js").read_text()
    python = (base / "python.js").read_text()
    css = (base / "density.css").read_text()
    controller = (base / "home-actions.js").read_text()
    assert "homeActions.enter()" in app and "homeActions.input(ev.target)" in app and "homeActions.keydown(ev)" in app
    assert "this.h.homeActions?.page()" in python and "/experience/home" not in python
    assert '#studio/asr.transcribe">Transcribe' not in python and "studio.createScenario" in python
    assert "setTimeout" not in controller and "setInterval" not in controller
    assert ".route-overview .home-action-grid" in css and "outline:2px solid var(--cyan)" in css
    assert "@media(max-width:600px){.route-overview .home-action-grid{grid-template-columns:minmax(0,1fr)}" in css


def test_function_detail_offers_exact_version_studio_scenario_creation():
    run(r"""
const {PythonScreen}=await import(process.argv[1]+'/python.js');
const s=new PythonScreen({},{});s.solutions=[{id:'exact-function-version',name:'Calculate',version:3,state:'approved',trust_mode:'owner',dependencies:[],source:'def main(): return 1',input_schema:{type:'object',properties:{}},function_ref:{version_id:'exact-function-version'}}];
const html=s.page('solution/exact-function-version');assert.match(html,/Create Studio scenario/);assert.match(html,/#studio\/presets\/new\?function=exact-function-version/);assert.match(html,/does not run or approve this version/);assert.match(html,/Version 3/);s.retire();
""")


def test_rename_typing_keeps_stable_focus_caret_and_horizontal_scroll():
    run(r"""
const {captureRenderContinuity,restoreRenderContinuity}=await import(process.argv[1]+'/../ui/renderContinuity.js');
const f=fixture(),h=new HomeActions(f.client,f.hooks);await h.enter();await h.action('customize');
const markup=h.page(),id=markup.match(/<input id="([^"]+)" data-home-name="preset:preset-0"/)[1];
let active={id,selectionStart:4,selectionEnd:4,selectionDirection:'none',scrollLeft:24,scrollTop:0};
const doc={activeElement:active,querySelector:selector=>selector==='#'+id?active:null};globalThis.document=doc;
const win={scrollX:0,scrollY:80,scrollTo(){}};
h.h.render=()=>{const saved=captureRenderContinuity(doc,win);active={id,focus(){doc.activeElement=this;},setSelectionRange(start,end,direction){this.selectionStart=start;this.selectionEnd=end;this.selectionDirection=direction;}};restoreRenderContinuity(doc,win,saved);};
for(const value of ['Long name','LongX name','LongXY name','LongXY Русский name']){active.selectionStart=active.selectionEnd=6;active.scrollLeft=24;h.input({dataset:{homeName:'preset:preset-0'},value});assert.equal(doc.activeElement,active);assert.equal(active.selectionStart,6);assert.equal(active.selectionEnd,6);assert.equal(active.scrollLeft,24);assert.equal(h.draft.find(a=>a.id==='preset-0').name,value);assert.match(h.page(),new RegExp('id="'+id+'"'));}
""")


def test_home_edit_target_is_separate_named_and_cancel_discards_move_notice():
    run(r"""
const f=fixture(),h=new HomeActions(f.client,f.hooks);await h.enter();
const html=h.page();assert.match(html,/class="home-action-edit"[^>]+aria-label="Edit Transcribe"[^>]+title="Edit Transcribe"/);
assert.match(html,/<\/a><div class="local-actions"><a class="home-action-edit"/);
await h.action('customize');h.move('preset:preset-0',-1);assert.match(h.notice,/Shortcut moved/);
assert.match(h.page(),/aria-label="Remove Transcribe from Home"/);
await h.action('cancel');assert.doesNotMatch(h.page(),/Shortcut moved|Save Home to apply the order/);assert.equal(h.dirty,false);
assert.deepEqual(h.draft,f.saved.actions);
""")
