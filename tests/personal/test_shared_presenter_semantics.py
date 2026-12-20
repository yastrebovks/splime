"""Shared presenters preserve complete values, native controls and read-only navigation."""
from .test_chat_ui2 import js


def test_tables_keep_complete_values_and_named_keyboard_scroll_regions():
    js(r'''import assert from 'node:assert/strict';
const {solutionTable,taskTable}=await import(ROOT_URI+'/density.js');
const name='evaluate_model_'+('long_parameter_'.repeat(30)),input='source_'+('column_'.repeat(30));
const row={manifest:{solution:{id:'function-one'},manifest:{title:name,input_schema:{properties:{[input]:{type:'string'}}}}},function_name:'run',capabilities:{run:true}};
const html=solutionTable([row],'function-one');
assert.match(html,/<div class="personal-table-wrap" tabindex="0" role="region" aria-label="Functions table">/);
assert.match(html,/<table class="personal-data-table personal-functions-table" aria-label="Functions">/);
for(const key of ['name','function','inputs','status']){
 assert.ok(html.includes('scope="col" class="column-'+key+'"'));
 assert.ok(html.includes('<td class="column-'+key+'">'));
}
assert.ok(html.includes('href="#function/function-one">'+name+'</a>'));
assert.ok(html.includes('>'+input+'</span>'));
assert.ok(html.includes('>run</span>'));assert.ok(html.includes('>Ready</span>'));
assert.match(taskTable([{id:'task-one',state:'succeeded',display:{name},created_at:1}],{label:()=> 'Succeeded'}),/tabindex="0" role="region" aria-label="Tasks table"/);''')


def test_hub_presenter_uses_shell_heading_and_keeps_labelled_input_drafts_without_requests():
    js(r'''import assert from 'node:assert/strict';
const {HubScreen}=await import(ROOT_URI+'/hub.js');let calls=0;
const s=new HubScreen({call:async()=>{calls++;throw Error('Rendering must not request access');}},{});
s.route='hub';s.origin='https://example.test';s.filters.query='keep <task>';s.manifest='{"keep":"input"}';
const html=s.page();assert.doesNotMatch(html,/<h1[ >]/);
assert.match(html,/<header class="local-page-head local-section">/);
assert.match(html,/<nav class="local-actions" aria-label="Hub sections">/);
assert.ok(html.includes('<div class="local-field"><label for="hub-query">Your task</label><input id="hub-query"'));
assert.ok(html.includes('value="keep &lt;task&gt;"'));
assert.ok(html.includes('<div class="local-field"><label for="hub-origin">Public Hub origin</label><input id="hub-origin"'));
assert.ok(html.includes('{&quot;keep&quot;:&quot;input&quot;}'));
assert.equal(calls,0);assert.equal(s.filters.query,'keep <task>');assert.equal(s.manifest,'{"keep":"input"}');''')


def test_integration_modes_keep_native_selected_buttons_and_separate_explicit_scopes():
    js(r'''import assert from 'node:assert/strict';
const {ApprovedToolsScreen}=await import(ROOT_URI+'/approved-tools.js');let calls=0;
const s=new ApprovedToolsScreen({call:async()=>{calls++;}},{});
s.functions=[{id:'version-one',name:'Full function',version:3}];s.draft={name:'Keep & review',expires:'86400',versions:['version-one']};
let html=s.page();assert.match(html,/<nav class="local-segments" aria-label="Integration type">/);
assert.match(html,/<button[^>]+data-registry-mcp="tools-tab" aria-pressed="true"/);
assert.match(html,/<button[^>]+data-registry-mcp="api-tab" aria-pressed="false"/);
assert.ok(html.includes('value="Keep &amp; review"'));assert.ok(html.includes('value="version-one" checked'));
s.tab='models';s.api.draft={name:'Only models',expires:'3600',profiles:['chat-one'],operations:['chat'],tasks:{},mcp:''};
s.api.models=[{id:'chat-one',kind:'chat',title:'Chosen chat',ready_tasks:['chat']}];html=s.page();
assert.match(html,/<button[^>]+data-registry-mcp="api-tab" aria-pressed="true"/);
assert.ok(html.includes('name="profile" value="chat-one" checked'));
assert.ok(!html.includes('name="version" value="version-one"'));
assert.equal(s.draft.versions[0],'version-one');assert.equal(calls,0);''')


def test_hub_tab_return_keeps_local_draft_but_honors_explicit_links_and_session_reset():
    js(r'''import assert from 'node:assert/strict';
const {HubScreen}=await import(ROOT_URI+'/hub.js');
const calls=[],s=new HubScreen({call:async path=>{calls.push(path);return {items:[]};}},
 {owner:()=>1,owns:()=>true,render(){}});
globalThis.location={hash:'#hub'};
for(const tab of ['hub/publish','hub/trust']){
 s.input({dataset:{hubField:'filter-query'},value:'draft <test>'});
 s.input({dataset:{hubField:'filter-installed'},type:'checkbox',checked:true});
 await s.enter(tab);assert.equal(s.error,'');
 await s.enter('hub');assert.equal(s.error,'');
 assert.equal(s.filters.query,'draft <test>');assert.equal(s.filters.installed,true);
}
assert.ok(calls.every(path=>path==='/hub'));
const value={items:[],source:{origin:s.origin}};
s.loadedFilters={...s.filters,query:'prior'};s.browseCache={origin:s.origin,filters:{...s.loadedFilters},value};
await s.enter('hub/trust');await s.enter('hub');
assert.equal(s.value,value);assert.equal(s.loadedFilters.query,'prior');assert.equal(s.filters.query,'draft <test>');
await s.enter('hub/publish');globalThis.location.hash='#hub?query=new';
await s.enter('hub');assert.equal(s.filters.query,'new');assert.equal(s.filters.installed,false);
s.reset();assert.equal(s.filters.query,'');assert.equal(s.browseCache,null);
''')
