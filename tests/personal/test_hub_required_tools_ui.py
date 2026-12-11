"""Owner review is separate from import and mapping; route retirement preserves isolation."""

from .test_chat_ui2 import js


BASE = r"""import assert from 'node:assert/strict';const {HubScreen}=await import(ROOT_URI+'/hub.js');const owner={};const hooks={owner:()=>owner,owns:()=>true,render(){},auth:()=>false,open(){}};const distribution={manifest_hash:'signed',manifest:{identity:{release_id:'release'},dependencies:[{kind:'function',ref:'fetch'}]}};const review={id:'review',digest:'exact-review',name:'Fetch evidence',dependency:distribution.manifest.dependencies[0],signature:{key_id:'key'},license:'MIT',source:{source:'def run(value: int):\n    return value',dependencies:['splime==0.6.3'],effective_side_effects:false},exact_candidates:[],conflicts:[]};const draft={id:'external',name:'Fetch evidence',version:1,provenance:'external',source_digest:'source',state:'draft'};const chosen={...draft,id:'owner',version:2,provenance:'owner',source_digest:'adopted'};const approved={...chosen,state:'approved'};const input=(s,key,value)=>s.input({dataset:{hubField:'required:'+key+':fetch'},type:key==='consent'?'checkbox':'select-one',checked:value,value});"""


def test_review_import_approval_and_mapping_are_separate_and_keep_all_inputs():
    js(
        BASE
        + r"""const calls=[],s=new HubScreen({async call(path,options){calls.push({path,body:options.body});if(path==='/hub/tools/review')return review;if(path==='/hub/tools/import')return draft;if(path.endsWith('/adopt'))return chosen;if(path.endsWith('/approve'))return approved;if(path==='/hub/tools/bind')return{function_id:'owner',approved:true};throw Error(path);}},hooks);s.selected={distribution};s.inputs='{"request":"keep"}';s.models='{"model":"exact"}';s.functions='{"other":"saved"}';const html=s.page();assert.match(html,/Review required tools/);assert.equal(calls.length,0);await s.perform('required:review:fetch');assert.equal(calls.length,1);assert.match(s.page(),/splime==0.6.3/);assert.doesNotMatch(s.page(),/data-hub-action="required:approve:fetch"/);await s.perform('required:import:fetch');assert.equal(calls.length,2);assert.equal(calls[1].body.choice,'create_separate');await s.perform('required:approve:fetch');assert.equal(calls.length,2);assert.match(s.error,/Review the exact source/);input(s,'consent',true);await s.perform('required:approve:fetch');assert.deepEqual(calls.slice(2).map(c=>c.path),['/functions/external/adopt','/functions/owner/approve']);assert.equal(calls[2].body.confirm_manual_review,true);assert.equal(calls[3].body.source_digest,'adopted');assert.equal(JSON.parse(s.functions).fetch,undefined);await s.perform('required:bind:fetch');assert.deepEqual(JSON.parse(s.functions),{other:'saved',fetch:'owner'});assert.equal(s.inputs,'{"request":"keep"}');assert.equal(s.models,'{"model":"exact"}');assert.equal(calls.some(c=>c.path.includes('/run')||c.path.includes('/install')),false);"""
    )


def test_exact_reuse_conflicts_and_lost_approval_ack_preserve_chosen_version():
    js(
        BASE
        + r"""const calls=[],s=new HubScreen({async call(path,options){calls.push({path,body:options.body});if(path==='/hub/tools/review')return{...review,exact_candidates:[{...draft,id:'existing'}],conflicts:[{id:'custom',name:'My unfinished draft'}]};if(path==='/hub/tools/import')return{...draft,id:'existing'};if(path.endsWith('/adopt'))return chosen;if(path.endsWith('/approve')){if(calls.filter(c=>c.path.endsWith('/approve')).length===1)throw{code:'connection_lost'};return approved;}throw Error(path);}},hooks);s.selected={distribution};await s.perform('required:review:fetch');assert.match(s.page(),/It is preserved/);await s.perform('required:import:fetch');assert.equal(calls[1].body.choice,'reuse_exact');assert.equal(calls[1].body.function_id,'existing');input(s,'consent',true);await s.perform('required:approve:fetch');assert.equal(s.requiredTools.entry('fetch').function.id,'owner');assert.equal(s.requiredTools.entry('fetch').consent,true);await s.perform('required:approve:fetch');const approvals=calls.filter(c=>c.path.endsWith('/approve'));assert.equal(approvals.length,2);assert.deepEqual(approvals[0],approvals[1]);assert.equal(calls.filter(c=>c.path.endsWith('/adopt')).length,1);assert.equal(s.requiredTools.entry('fetch').function.state,'approved');"""
    )


def test_late_review_cannot_write_across_home_or_retired_route():
    js(
        BASE
        + r"""let finish;const s=new HubScreen({call:()=>new Promise(r=>finish=r)},hooks);s.selected={distribution};const pending=s.perform('required:review:fetch');s.retire();finish(review);await pending;assert.equal(s.requiredTools.entries.size,0);"""
    )


def test_mapping_revises_saved_plan_without_discarding_drafts_or_other_bindings():
    js(
        BASE
        + r"""const s=new HubScreen({call:async()=>({function_id:'owner',approved:true})},hooks),plan={id:'old-plan',variant_id:'balanced',distribution,requested_bindings:{models:{model:'saved-model'},functions:{old:'old-function'}}};s.plan=plan;s.inputs='{"request":"original"}';s.models='{"model":"my-model-draft"}';s.functions='{"other":"my-function-draft"}';s.requiredTools.entries.set(s.requiredTools.key('fetch'),{review,function:approved});await s.perform('required:bind:fetch');assert.equal(s.plan,null);assert.equal(s.selected.distribution,distribution);assert.equal(s.variant,'balanced');assert.equal(s.models,'{"model":"my-model-draft"}');assert.deepEqual(JSON.parse(s.functions),{old:'old-function',other:'my-function-draft',fetch:'owner'});assert.equal(s.inputs,'{"request":"original"}');assert.equal(plan.id,'old-plan');assert.deepEqual(plan.requested_bindings.functions,{old:'old-function'});"""
    )


def test_saved_plan_json_key_order_keeps_the_exact_source_review_and_selected_function():
    js(
        BASE
        + r"""distribution.manifest.identity={owner:'@publisher',release_id:'release',version:1};const stored=structuredClone(distribution);stored.manifest.identity={version:1,release_id:'release',owner:'@publisher'};const calls=[],s=new HubScreen({call:async(path,options)=>{calls.push(path);if(path==='/hub/tools/review')return{...review,exact_candidates:[approved]};if(path==='/hub/tools/import')return approved;if(path==='/hub/preview')return{id:'plan',state:'needs_setup',distribution:stored};if(path==='/hub/tools/bind')return{function_id:'owner',approved:true};throw Error(path);}},hooks);s.selected={distribution};await s.perform('required:review:fetch');await s.perform('required:import:fetch');const original=s.requiredTools.entry('fetch');await s.perform('preview');assert.equal(s.requiredTools.entry('fetch'),original);assert.match(s.page(),/Use this tool in recipe/);await s.perform('required:bind:fetch');assert.equal(JSON.parse(s.functions).fetch,'owner');assert.equal(calls.filter(p=>p==='/hub/tools/review').length,1);"""
    )
