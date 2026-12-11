from .test_chat_ui2 import js


def test_final_report_precedes_collapsed_intermediate_results_and_keeps_trace():
    js(r"""import assert from 'node:assert/strict';const {StudioPresets}=await import(ROOT_URI+'/studio-presets.js');
const s=new StudioPresets({client:{},h:{}});s.run={id:'run',name:'Report',state:'succeeded',end_confirmed:true,usage:{tokens:10,calls:2},snapshot:{version:2,config:{kind:'workflow',budgets:{tokens:100,calls:5},steps:[{kind:'function',name:'Data'},{kind:'function',name:'Final'}]}},steps:[{state:'succeeded',end_confirmed:true,child_id:'first',result:{intermediate:42},actual_input:{secret:'kept'}},{state:'succeeded',end_confirmed:true,child_id:'last',result:'Final report',actual_input:{data:42}}]};
const html=s.runPage();assert.match(html,/<section class="sp-final-result"[^>]*>[\s\S]*?Final report[\s\S]*?<\/section>/);assert.ok(html.indexOf('Final report')<html.indexOf('intermediate'));assert.equal(html.split('Final report').length-1,1);assert.match(html,/<details[^>]*><summary>1\. Data/);assert.match(html,/accepted_inputs/);assert.match(html,/secret/);assert.match(html,/#task\/last/);assert.ok(html.indexOf('Final report')<html.indexOf('Total token budget'));""")


def test_successful_single_steps_promote_actual_results_before_details_without_changing_lifecycle():
    js(r"""import assert from 'node:assert/strict';const {StudioPresets}=await import(ROOT_URI+'/studio-presets.js');
for(const [kind,task,link] of [['function',null,'#task/child'],['text',null,'#chat/child'],['native','ocr.document','#studio/ocr.document?run=child'],['agent',null,'#agent-run/child']]){
 const s=new StudioPresets({client:{},h:{}});s.run={id:'run',name:'Saved task',state:'succeeded',end_confirmed:true,usage:{tokens:0,calls:1},snapshot:{version:1,config:{kind,task,budgets:{tokens:1024,calls:2}}},steps:[{state:'succeeded',end_confirmed:true,child_id:'child',result:'Hello Personal',actual_input:{name:'Personal'},provenance:{profile_revision:'exact'}}]};
 const before=JSON.stringify(s.run),html=s.runPage(),start=html.indexOf('<section class="sp-final-result"'),end=html.indexOf('</section>',start),final=html.slice(start,end);
 assert.ok(start>=0);assert.match(final,/Hello Personal/);assert.ok(final.includes(link));assert.ok(start<html.indexOf('Execution details and budgets'));assert.ok(start<html.indexOf('class="sp-run-step"'));assert.equal(html.split('Hello Personal').length-1,1);assert.match(html,/accepted_inputs/);assert.match(html,/profile_revision/);assert.equal(JSON.stringify(s.run),before);
}""")


def test_final_result_requires_success_and_confirmed_run_and_child_end_but_keeps_legacy_success():
    js(r"""import assert from 'node:assert/strict';const {StudioPresets}=await import(ROOT_URI+'/studio-presets.js');
const base={id:'run',name:'Report',state:'succeeded',end_confirmed:true,usage:{tokens:0,calls:1},snapshot:{version:1,config:{kind:'function',budgets:{tokens:1024,calls:2}}},steps:[{state:'succeeded',end_confirmed:true,child_id:'child',result:'Saved output'}]};
for(const [state,stepState] of [['succeeded','succeeded'],['completed','completed'],['answer_completed_action_failed','succeeded'],['answer_completed_action_denied','succeeded']]){const s=new StudioPresets({client:{},h:{}});s.run={...structuredClone(base),state};s.run.steps[0].state=stepState;assert.match(s.runPage(),/class="sp-final-result"/);if(state.startsWith('answer_'))assert.equal(s.run.state,state);}
for(const [state,end,childState,childEnd]of [['succeeded',false,'succeeded',true],['succeeded',true,'succeeded',false],['unknown',false,'succeeded',true],['failed',true,'succeeded',true],['succeeded',true,'failed',true]]){const s=new StudioPresets({client:{},h:{}});s.run={...structuredClone(base),state,end_confirmed:end};Object.assign(s.run.steps[0],{state:childState,end_confirmed:childEnd});const html=s.runPage();assert.doesNotMatch(html,/class="sp-final-result"/);assert.match(html,/Saved output/);assert.match(html,/#task\/child/);}
""")


def test_draft_comparison_explains_changed_settings_without_rewriting_either():
    js(
        r"""import assert from 'node:assert/strict';const {StudioPresets}=await import(ROOT_URI+'/studio-presets.js');const s=new StudioPresets({client:{},h:{}});s.card={id:'preset',name:'Report',config_version:3,revision:4,updated_at:1796850000,config:{kind:'text',profile:'saved',settings:{max_tokens:100},fields:[]}};s.homeDraftChoice={sourceId:'draft',draft:{revision:8,updated_at:1796850010,value:{editor:{...structuredClone(s.card),config:{...s.card.config,profile:'draft',settings:{max_tokens:200}}}}}};const before=JSON.stringify([s.card,s.homeDraftChoice]);const html=s.homeChoicePage();assert.match(html,/Model/);assert.match(html,/Response settings/);assert.match(html,/Version 3/);assert.match(html,/Updated/);assert.equal(JSON.stringify([s.card,s.homeDraftChoice]),before);"""
    )


def test_mobile_navigation_keeps_all_sections_in_primary_and_more():
    js(
        r"""import assert from 'node:assert/strict';const {navigation13}=await import(ROOT_URI+'/console13.js');const html=navigation13('privacy').sidebar;assert.match(html,/<details class="personal-nav-more">/);assert.match(html,/summary aria-label="More" class="is-current"/);for(const path of ['home','chat','studio','tasks','hub','library/functions','settings/general'])assert.ok(html.includes('href="#'+path+'"'));assert.match(html,/<nav aria-label="More sections">/);"""
    )


def test_guided_hub_links_resolve_through_the_real_personal_route_boundary():
    js(
        r"""import assert from 'node:assert/strict';import {readFile}from'node:fs/promises';const {routeInfo13,hubTitle13}=await import(ROOT_URI+'/console13.js');for(const [path,title]of [['hub/trust','Hub trust'],['hub/publish?kind=agent&id=01a25cea-04ac-7b9a-a686-dbf78b8d220a','Publish to Hub'],['hub/plan/01a25edf-30ed-7af4-a9a4-94e1f98fbafa','Installation review']]){const route=routeInfo13('#'+path).route;assert.notEqual(route,'missing');assert.equal(hubTitle13(route),title);}assert.equal(routeInfo13('#hub/arbitrary').route,'missing');assert.equal(hubTitle13('remote/example'),null);const app=await readFile(new URL(ROOT_URI+'/app.js'),'utf8');assert.match(app,/const title=hubTitle13(r)||/);const {registerUsageLocale}=await import(ROOT_URI+'/usage-i18n.js');registerUsageLocale('test',{ 'hub.route.trust':'Localized trust','hub.route.publish':'Localized publishing','hub.route.plan':'Localized installation review'});globalThis.document={documentElement:{lang:'test'}};assert.equal(hubTitle13('hub/trust'),'Localized trust');assert.equal(hubTitle13('hub/publish'),'Localized publishing');assert.equal(hubTitle13('hub/plan/01a25edf-30ed-7af4-a9a4-94e1f98fbafa'),'Localized installation review');"""
    )


def test_privacy_ordinary_connect_hides_protocol_fields_and_requires_console_approval():
    js(
        r"""import assert from 'node:assert/strict';const {PrivacyUsageScreen}=await import(ROOT_URI+'/privacy-usage.js');let calls=[];const owner={};globalThis.window={open(){}};const s=new PrivacyUsageScreen({call:async(path,options)=>{calls.push([path,options]);if(path.endsWith('/start'))return {request_id:'review',authorization_url:'https://server.example/console/#telemetry-connect/review'};if(path.endsWith('/complete'))return {status:'awaiting_authorization'};throw Error(path);}},{owner:()=>owner,owns:()=>true,render(){},auth:()=>false});s.value={enabled:false,collector_origin:'https://collector.example',association:{state:'anonymous'},counters:[{event_type:'request_transition',status:'queued',count:3}],delivery:{state:'disabled'}};s.form.server='https://server.example';const html=s.page();assert.ok(html.indexOf('Connect account')<html.indexOf('Advanced diagnostics'));assert.ok(html.indexOf('Advanced diagnostics')<html.indexOf('One-time challenge nonce'));assert.ok(html.indexOf('Runs on this computer')<html.indexOf('Lifecycle transitions'));assert.equal(s.form.historical,false);await s.action('account-claim');assert.deepEqual(calls[0],["/telemetry/account/start",{method:'POST',body:{server_origin:'https://server.example',action:'claim'}}]);await s.action('account-complete');assert.match(s.message,/pending/);assert.equal(s.value.enabled,false);assert.equal(calls.length,2);"""
    )


def test_privacy_missing_collector_explains_prerequisite_and_opens_existing_advanced_input():
    js(
        r"""import assert from 'node:assert/strict';const {PrivacyUsageScreen}=await import(ROOT_URI+'/privacy-usage.js');const calls=[],events=[],owner={};let s;globalThis.document={documentElement:{lang:'en'},getElementById(id){events.push(['focus',id]);assert.match(s.page(),/<details class="local-card" open><summary>Advanced diagnostics/);return{focus(){events.push('focused');}};}};s=new PrivacyUsageScreen({call:async(path,options)=>{calls.push([path,options]);return{enabled:false,collector_origin:options.body.collector_origin};}},{owner:()=>owner,owns:()=>true,render(){events.push('render');},auth:()=>false});s.value={enabled:false,collector_origin:null,revision:7,association:{state:'anonymous'},counters:[],delivery:{state:'not_configured'}};s.form.server='https://my-server.example';s.form.origin='https://my-collector.example';const before=JSON.stringify(s.form),html=s.page();assert.match(html,/Configure a statistics collector in Advanced diagnostics before connecting an account/);assert.match(html,/data-usage-action="account-claim" disabled/);assert.match(html,/Configure statistics collector/);assert.doesNotMatch(html,/<details class="local-card" open>/);assert.ok(html.indexOf('Advanced diagnostics')<html.indexOf('data-usage-field="origin"'));await s.action('account-claim');assert.equal(calls.length,0);assert.match(s.error,/Configure a statistics collector/);await s.action('collector-setup');assert.equal(calls.length,0);assert.equal(JSON.stringify(s.form),before);assert.deepEqual(events.slice(-3),['render',['focus','usage-collector-origin'],'focused']);assert.equal(s.value.enabled,false);assert.equal(s.form.historical,false);await s.action('configure');assert.deepEqual(calls,[['/telemetry/configure',{method:'POST',body:{collector_origin:'https://my-collector.example'}}]]);assert.equal(s.value.enabled,false);assert.equal(s.form.server,'https://my-server.example');assert.equal(s.form.historical,false);assert.match(s.page(),/data-usage-action="account-claim" >Connect account/);"""
    )


def test_privacy_collector_not_configured_error_has_actionable_fallback_without_changing_inputs():
    js(
        r"""import assert from 'node:assert/strict';const {PrivacyUsageScreen}=await import(ROOT_URI+'/privacy-usage.js');const calls=[],owner={};const s=new PrivacyUsageScreen({call:async(path,options)=>{calls.push([path,options]);throw{code:'collector_not_configured',status:409,publicMessage:'Statistics service error'};}},{owner:()=>owner,owns:()=>true,render(){},auth:()=>false});s.value={enabled:false,collector_origin:'https://previous-collector.example',association:{state:'anonymous'},counters:[],delivery:{state:'disabled'}};s.form.server='https://my-server.example';const before=JSON.stringify(s.form);await s.action('account-claim');assert.equal(calls.length,1);assert.match(s.error,/Configure a statistics collector in Advanced diagnostics/);assert.doesNotMatch(s.error,/Statistics service error|collector_not_configured/);assert.equal(JSON.stringify(s.form),before);assert.equal(s.value.enabled,false);assert.equal(s.form.historical,false);assert.equal(s.accountRequest,null);"""
    )


def test_privacy_pending_delivery_has_a_human_label_without_changing_sharing_or_sending():
    js(
        r"""import assert from 'node:assert/strict';const {PrivacyUsageScreen}=await import(ROOT_URI+'/privacy-usage.js');const s=new PrivacyUsageScreen({call(){assert.fail('Delivery rendering must not send or poll.');}},{render(){}});for(const [enabled,state,label]of [[true,'pending','Waiting to deliver pending events'],[false,'disabled','Sharing is off']]){s.value={enabled,collector_origin:'https://collector.example',association:{state:'anonymous'},counters:[],delivery:{state,pending_count:2}};const before=JSON.stringify(s.value),html=s.page();assert.ok(html.includes('Delivery: '+label));assert.doesNotMatch(html,/Status unavailable/);assert.equal(JSON.stringify(s.value),before);assert.equal(s.form.historical,false);}"""
    )


def test_structured_array_inputs_keep_numeric_and_object_json_in_the_real_form():
    js(
        r"""import assert from 'node:assert/strict';const {inputField}=await import(ROOT_URI+'/studio-schema.js');const {StudioPresets}=await import(ROOT_URI+'/studio-presets.js');const s=new StudioPresets({client:{},h:{}});for(const [schema,value] of [[{type:'array',items:{type:'number'}},[0.7,4]],[{type:'array',items:{type:'object'}},[{count:2}]],[{type:'array',items:{type:['string','null']}},['a',null]]]){const f=inputField('values',schema,true);assert.equal(f.presentation,undefined);const html=s.form([f],{values:value});assert.ok(!html.includes('[object Object]'));assert.ok(html.includes('[')&&html.includes(']'));}assert.equal(inputField('docs',{type:'array',items:{type:'string'}}).presentation,'document-list');"""
    )


def test_nullable_string_can_be_null_or_literal_null_without_losing_draft_text():
    js(
        r"""import assert from 'node:assert/strict';const {StudioPresets}=await import(ROOT_URI+'/studio-presets.js');const s=new StudioPresets({client:{},h:{render(){}}});s.queueDraft=()=>{};s.refreshPreview=()=>{};const field={id:'note',label:'Note',type:'multiline',value_schema:{anyOf:[{type:'string'},{type:'null'}]}};s.editor={config:{fields:[field]}};s.values={note:'null'};assert.match(s.form([field]),/data-sp-null="note"/);s.input({dataset:{spNull:'note'},checked:true});assert.equal(s.values.note,null);assert.match(s.form([field]),/data-sp-value="note"[^>]*disabled/);assert.equal(s.draftValue().values.note,null);s.input({dataset:{spNull:'note'},checked:false});assert.equal(s.values.note,'null');"""
    )


def test_union_input_distinguishes_number_from_text_and_invalid_json_cannot_run():
    js(
        r"""import assert from 'node:assert/strict';const {StudioPresets}=await import(ROOT_URI+'/studio-presets.js');let calls=0;const s=new StudioPresets({client:{call(){calls++;throw Error('Invalid JSON must not dispatch');},isSessionLoss:()=>false},h:{render(){},route:()=> 'studio/preset/p'}});s.queueDraft=()=>{};s.refreshPreview=()=>{};const f={id:'value',label:'Value',type:'multiline',value_schema:{anyOf:[{type:'string'},{type:'number'}]}};s.editor={config:{fields:[f]}};s.values={value:'3.5'};assert.match(s.form([f]),/JSON value/);s.input({dataset:{spValue:'value'},value:'3.5'});assert.equal(s.values.value,3.5);s.input({dataset:{spValue:'value'},value:'"3.5"'});assert.equal(s.values.value,'3.5');s.input({dataset:{spValue:'value'},value:'"unfinished'});await s.action('run');assert.equal(calls,0);assert.match(s.error,/valid JSON/);assert.match(s.form([f]),/unfinished/);"""
    )
