"""Readable exact Hub review from a captured public recipe; no runtime execution."""

from .test_chat_ui2 import js


FIXTURE = r"""import assert from 'node:assert/strict';import {readFile}from'node:fs/promises';const {HubScreen}=await import(ROOT_URI+'/hub.js');const manifest=JSON.parse(await readFile(new URL('../../../../../tests/personal/fixtures/recipe_regressions/published-zero-function-memory.json',ROOT_URI+'/'),'utf8'));const owner={};const screen=()=>new HubScreen({call(){assert.fail('Rendering must not fetch metadata.');}},{owner:()=>owner,owns:()=>true,render(){},auth:()=>false});const primary=html=>html.replace(/<details\b[^>]*>[\s\S]*?<\/details>/g,'');"""


def test_captured_workflow_renders_typed_step_bindings_without_model_limits_or_opaque_names():
    js(
        FIXTURE
        + r"""const s=screen(),original=JSON.stringify(manifest),flow=s.flow(manifest);assert.doesNotMatch(flow,/\[object Object\]/);assert.match(primary(flow),/payload ← Step validate · result/);assert.match(primary(flow),/payload ← Step calculate · result/);assert.match(s.requirementRows(manifest,{}),/Python standard library; no model/);assert.doesNotMatch(s.requirementRows(manifest,{}),/Context|Maximum response/);assert.equal(JSON.stringify(manifest),original);
const derived=structuredClone(manifest),opaque='ledger_dependency_immutable_reviewed_source_'+ 'a'.repeat(64),dep=derived.dependencies[0],previous=dep.ref;dep.ref=opaque;for(const step of derived.recipe.steps)if(step.ref===previous)step.ref=opaque;
const unnamed=s.flow(derived)+s.accessRows(derived);assert.doesNotMatch(primary(unnamed),new RegExp(opaque));assert.match(primary(unnamed),/Function/);assert.ok(unnamed.includes(opaque));s.value={functions:[{id:'exact-local',name:'Ledger calculations',source_digest:dep.source_digest}]};assert.match(primary(s.flow(derived)+s.accessRows(derived)),/Ledger calculations/);s.value.functions[0].source_digest='different';assert.doesNotMatch(primary(s.accessRows(derived)),/Ledger calculations/);assert.equal(JSON.stringify(manifest),original);"""
    )


def test_setup_guidance_matches_missing_functions_models_and_changed_bindings():
    js(
        FIXTURE
        + r"""const s=screen(),base={id:'plan',state:'needs_setup',distribution:{manifest},missing:[],permissions:[],definitions:{},bindings:{},allowed_actions:['diff']};for(const missing of [[{kind:'function',ref:'function_1'}],[{kind:'function_approval',ref:'function_1'}],[{kind:'binding_changed',ref:'exact-pins'}]]){s.plan={...base,missing};const html=s.planPage();assert.match(html,/Review revised bindings/);assert.doesNotMatch(html,/href="#library\/models"/);assert.doesNotMatch(html,/Set up the missing exact models/);}s.plan={...base,missing:[{kind:'model_setup',ref:'weights'}]};assert.match(s.planPage(),/href="#library\/models"/);s.plan={...base,missing:[{kind:'function',ref:'function_1'},{kind:'model',ref:'weights'}]};assert.match(s.planPage(),/href="#library\/models"/);assert.match(s.planPage(),/Review revised bindings/);"""
    )


def test_exact_release_enter_clears_stale_plan_before_loading_and_preserves_input_and_binding_drafts():
    js(
        FIXTURE
        + r"""const s=screen(),release=manifest.identity.release_id,origin='http://127.0.0.1:57433',calls=[];globalThis.location={hash:'#hub?'+new URLSearchParams({origin,release})};const old={id:'old-plan',state:'needs_setup',distribution:{manifest:{...manifest,title:'Old release'}}};s.plan=old;s.selected={id:'old-release'};s.inputs='{"task":"keep"}';s.manifest='saved import draft';s.models='{"weights":"keep"}';s.functions='{"function_1":"keep"}';const draft=JSON.stringify([s.inputs,s.manifest,s.models,s.functions]);let finish;s.client.call=async path=>{calls.push(path);if(path.startsWith('/hub?'))return new Promise(resolve=>finish=resolve);if(path.startsWith('/hub/release?'))return{manifest};throw Error(path);};const pending=s.enter('hub');assert.equal(s.plan,null);assert.equal(s.selected,null);assert.equal(JSON.stringify([s.inputs,s.manifest,s.models,s.functions]),draft);finish({source:{status:'available',origin},items:[]});await pending;assert.equal(s.selected.id,release);assert.equal(s.plan,null);assert.match(s.page(),/How it works/);assert.doesNotMatch(s.page(),/<p>Saved installation plan<\/p>|<h2>Old release/);assert.equal(calls.length,2);assert.equal(old.distribution.manifest.title,'Old release');assert.equal(JSON.stringify([s.inputs,s.manifest,s.models,s.functions]),draft);
s.plan=old;s.client.call=async()=>{throw{code:'connection_lost'};};await s.enter('hub');assert.equal(s.plan,null);assert.equal(s.selected,null);assert.doesNotMatch(s.page(),/<p>Saved installation plan<\/p>|<h2>Old release/);assert.equal(JSON.stringify([s.inputs,s.manifest,s.models,s.functions]),draft);"""
    )
