"""Exact, local model choices survive the return path without executing work."""
from .browser_test_support import chrome_options
from .test_chat_ui2 import js


COMMON = r'''
import assert from 'node:assert/strict';
const selector=await import(ROOT_URI+'/model-selector.js');
globalThis.document={visibilityState:'hidden'};
globalThis.location={hash:'#chat'};
globalThis.history={replaceState(a,b,hash){location.hash=hash;}};
const storage=new Map();globalThis.sessionStorage={getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)};
const session={installation_id:'installation',project_id:'project'};
const ready={id:'ready',title:'Ready local variant',kind:'chat',tasks:{chat:{}},state:'ready',ready_tasks:['chat'],library:{member:true}};
const unready={...ready,id:'missing-runtime',title:'My saved weights',state:'needs_setup',ready_tasks:[],readiness:{ready_tasks:[],reason:'The runtime is not installed.'}};
const ocr={id:'ocr',title:'Saved OCR model',kind:'task',tasks:{'ocr.document':{}},state:'ready',ready_tasks:['ocr.document']};
'''


def test_return_context_is_allowlisted_and_keeps_the_exact_consumer_and_task():
    js(COMMON + r'''
const original='library/agents?new=1&version_of=exact-version';
const link=selector.modelLibraryURL({consumer:'agent',task:'chat',returnTo:original,model:'exact-profile'});
const context=selector.selectorContext(new URLSearchParams(link.split('?')[1]));
assert.deepEqual(context,{consumer:'agent',task:'chat',returnTo:original,model:'exact-profile'});
const returned=selector.modelReturnURL(context,'new-profile');
const p=new URLSearchParams(returned.split('?')[1]);
assert.equal(p.get('version_of'),'exact-version');
assert.equal(selector.returnedModel({consumer:'agent',task:'chat',parameters:p}),'new-profile');
assert.equal(selector.returnedModel({consumer:'studio',task:'chat',parameters:p}),null);
assert.equal(selector.returnedModel({consumer:'agent',task:'ocr.document',parameters:p}),null);
for(const target of ['https://example.org','//example.org','settings/resources','agent/approved','chat#settings']){
 assert.equal(selector.selectorContext(new URLSearchParams({consumer:'agent',task:'chat',return:target})),null);
}
assert.equal(selector.modelReturnURL({consumer:'studio',task:'ocr.document',returnTo:'studio/image.generate'},'new-profile'),null);
location.hash=returned;selector.clearReturnedModel();assert.equal(location.hash,'#'+original);
''')


def test_local_inventory_reads_every_page_and_never_uses_discover_as_the_library():
    js(COMMON + r'''
const calls=[],profiles=Array.from({length:205},(_,n)=>({...ready,id:'saved-'+n}));
const result=await selector.readLocalModels({call:async path=>{
 calls.push(path);const p=new URLSearchParams(path.split('?')[1]),offset=Number(p.get('offset'));
 assert.equal(p.get('scope'),'my');assert.equal(p.has('task'),false);assert.equal(p.has('commercial'),false);
 return {profiles:profiles.slice(offset,offset+100),offset,total:205,has_more:offset+100<205};
}});
assert.equal(calls.length,3);assert.equal(result.profiles.length,205);assert.equal(result.profiles.at(-1).id,'saved-204');
await assert.rejects(selector.readLocalModels({call:async()=>({profiles:[],offset:0,has_more:true})}),/did_not_advance/);
''')


def test_choices_keep_unready_and_pending_models_but_exclude_incompatible_tasks():
    js(COMMON + r'''
const pending={...ready,id:'partial-import',pending_import:true,readiness:{ready_tasks:['chat']}};
const html=selector.modelSelector({profiles:[ocr,unready,ready,pending],task:'chat',value:'missing-runtime',consumer:'chat',returnTo:'chat'});
assert.match(html,/value="ready"/);assert.doesNotMatch(html,/value="ocr"/);
assert.match(html,/My saved weights/);assert.match(html,/runtime is not installed/);assert.match(html,/Prepare selected model/);
assert.doesNotMatch(html,/Saved OCR model|Not compatible/);
assert.equal(selector.modelStatus(pending,'chat').ready,false);
assert.equal(selector.modelStatus({...ready,ready_tasks:['ocr.document']},'chat').ready,false);
const missing=selector.modelSelector({profiles:[ready],task:'chat',value:'unavailable-exact-id',consumer:'chat',returnTo:'chat'});
assert.match(missing,/value="unavailable-exact-id" selected/);assert.match(missing,/Unavailable model/);
assert.equal(selector.modelStatus(undefined,'chat').ready,false);
assert.equal(selector.modelStatus({...ready,residency:{loaded:false}},'chat').ready,true);
''')


def test_saved_incompatible_selection_is_kept_without_becoming_a_choice_or_auto_switch():
    js(COMMON + r'''
const profiles=[ready,ocr,unready],before=JSON.stringify(profiles);
const options=selector.localModelOptions(profiles,{task:'chat',value:'ocr'});
assert.match(options,/<option value="ocr" selected disabled hidden>Choose a model for this task<\/option>/);
assert.doesNotMatch(options,/Saved OCR model|Not compatible/);
assert.equal((options.match(/selected/g)||[]).length,1);
const html=selector.modelSelector({profiles,task:'chat',value:'ocr',consumer:'chat',returnTo:'chat'});
assert.match(html,/Saved OCR model/);assert.match(html,/does not support Chat/);assert.match(html,/Review selected model/);
assert.equal(selector.modelStatus(ocr,'chat').ready,false);
assert.equal(JSON.stringify(profiles),before);
for(const task of ['chat','vision.describe','asr.transcribe','tts.speak','text.embed','text.rerank']){
 const matching={id:'matching',title:'Correct task',tasks:{[task]:{}},state:'needs_setup',ready_tasks:[]};
 const wrong={id:'wrong',title:'Different task',tasks:{other:{}},state:'ready',ready_tasks:['other']};
 const html=selector.localModelOptions([wrong,matching],{task,value:'matching'});
 assert.match(html,/Correct task · Needs setup/);assert.doesNotMatch(html,/Different task|Not compatible/);
}
const both={id:'multi',title:'Multi task',kind:'task',tasks:{chat:{},'vision.describe':{}},ready_tasks:['vision.describe'],state:'ready'};
assert.equal(selector.modelStatus(both,'chat').compatible,true);
assert.equal(selector.modelStatus(both,'chat').ready,false);
assert.equal(selector.modelStatus(both,'vision.describe').ready,true);
assert.match(selector.localModelOptions([{id:'legacy',kind:'chat',title:'Legacy chat',state:'ready'}],{task:'chat',value:''}),/Legacy chat/);
''')


def test_speech_and_task_selectors_share_the_same_task_filtered_choices():
    js(COMMON + r'''
const {speechFields}=await import(ROOT_URI+'/speech-fields.js');
const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');
const asr={id:'asr',title:'Speech recognizer',tasks:{'asr.transcribe':{}},ready_tasks:[],state:'needs_setup'};
const tts={id:'tts',title:'Voice model',tasks:{'tts.speak':{}},ready_tasks:['tts.speak'],state:'ready'};
const vision={id:'vision',title:'Image model',tasks:{'vision.describe':{}},ready_tasks:['vision.describe'],state:'ready'};
const profiles=[ready,ocr,asr,tts,vision];
let html=speechFields({dictation_profile:'asr',tts_profile:'tts'},profiles);
const selects=[...html.matchAll(/<select[^>]*>(.*?)<\/select>/g)].map(m=>m[1]);
assert.match(selects[0],/Speech recognizer · Needs setup/);assert.doesNotMatch(selects[0],/Voice model|Image model|Ready local variant|Saved OCR model/);
assert.match(selects[1],/Voice model/);assert.doesNotMatch(selects[1],/Speech recognizer|Image model|Saved OCR model/);
const screen=new TaskWorkspace({},{});screen.profile='auto';screen.localModels=profiles;
screen.definitions=[{id:'vision.describe',profiles:['vision'],profile_titles:{vision:'Image model'},ready_profiles:['vision']}];
html=screen.studioModelSelector('vision.describe');assert.match(html,/Auto · pinned/);assert.match(html,/Image model/);assert.doesNotMatch(html,/Speech recognizer|Voice model|Ready local variant|Saved OCR model|Not compatible/);
assert.equal(screen.profile,'auto');screen.retire();
''')


def test_native_select_keeps_unsupported_saved_value_until_an_explicit_choice():
    import mimetypes
    from pathlib import Path
    from urllib.parse import urlsplit
    from playwright.sync_api import sync_playwright, expect

    console = Path(__file__).parents[2] / 'src/spl/personal/console'
    module = '''import {modelSelector} from '/console/local/model-selector.js';
const profiles=[{id:'wrong',title:'OCR only',tasks:{'ocr.document':{}},ready_tasks:['ocr.document'],state:'ready'},{id:'ready',title:'Ready chat',kind:'chat',tasks:{chat:{}},ready_tasks:['chat'],state:'ready'},{id:'setup',title:'Chat weights',kind:'chat',tasks:{chat:{}},ready_tasks:[],state:'needs_setup'}];
window.saved='wrong';window.changes=0;
window.renderChoice=()=>document.querySelector('main').innerHTML='<form>'+modelSelector({profiles,task:'chat',value:window.saved,consumer:'chat',returnTo:'chat',selectAttrs:'name="model"'})+'</form>';
document.querySelector('main').addEventListener('change',event=>{window.changes++;window.saved=event.target.value;});renderChoice();'''

    def serve(route):
        path = urlsplit(route.request.url).path
        if path == '/':
            return route.fulfill(content_type='text/html', body='<main></main><script type="module" src="/fixture.js"></script>')
        if path == '/fixture.js':
            return route.fulfill(content_type='text/javascript', body=module)
        target = (console / path.removeprefix('/console/')).resolve()
        if path.startswith('/console/') and target.is_relative_to(console.resolve()) and target.is_file():
            return route.fulfill(content_type=mimetypes.guess_type(target.name)[0] or 'application/octet-stream', body=target.read_bytes())
        return route.fulfill(status=404, body='Missing fixture asset')

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, **chrome_options())
        try:
            page = browser.new_page(viewport={'width': 375, 'height': 800})
            page.route('http://model-choice.test/**', serve)
            page.goto('http://model-choice.test/')
            choice = page.locator('select[name="model"]')
            expect(choice).to_have_value('wrong')
            assert choice.locator('option:not([hidden]):not([disabled])').all_text_contents() == ['Ready chat · Ready', 'Chat weights · Needs setup']
            expect(page.get_by_role('status')).to_contain_text('OCR only')
            assert page.evaluate('new FormData(document.querySelector("form")).get("model")') is None
            page.evaluate('renderChoice()')
            expect(choice).to_have_value('wrong')
            assert page.evaluate('changes') == 0
            choice.select_option('setup')
            page.evaluate('renderChoice()')
            expect(choice).to_have_value('setup')
            assert page.evaluate('changes') == 1
            expect(page.get_by_role('status')).to_contain_text('Needs setup')
            assert choice.locator('option[value="wrong"]').count() == 0
        finally:
            browser.close()


def test_chat_add_prepare_return_and_reload_preserve_draft_and_do_not_create_or_send():
    js(COMMON + r'''
const {ChatScreen}=await import(ROOT_URI+'/chat.js');const calls=[];let own=true;
const client={session,isSessionLoss:()=>false,call:async(path,options)=>{
 calls.push([path,options]);assert.equal(options,undefined);
 if(path.startsWith('/local-ai/catalog'))return {profiles:[ready,unready,ocr],has_more:false};
 return [];
}};
const hooks={owner:()=>1,owns:()=>own,route:()=> 'chat',render(){},open(){assert.fail('Selection navigated to an executing conversation');}};
const first=new ChatScreen(client,hooks);await first.enter('chat');
first.newDraft={model:'missing-runtime',system_prompt:'Preserve exact instructions',context_window:'16384'};
first.message='Unsent neutral request';first.attachments=[{media_ref:'media:'+'a'.repeat(64),name:'neutral.png',media_type:'image/png'}];
first.retire();
location.hash=selector.modelReturnURL({consumer:'chat',task:'chat',returnTo:'chat'},'ready');
const reloaded=new ChatScreen(client,hooks);reloaded.retire();await reloaded.enter('chat');
assert.equal(reloaded.newDraft.model,'ready');assert.equal(reloaded.newDraft.system_prompt,'Preserve exact instructions');
assert.equal(reloaded.newDraft.context_window,'16384');assert.equal(reloaded.message,'Unsent neutral request');assert.equal(reloaded.attachments[0].name,'neutral.png');
assert.equal(location.hash,'#chat');assert.equal(calls.some(([,o])=>o?.method),false);
reloaded.input({form:{id:'chat-create'},name:'model',value:'missing-runtime',dataset:{}});
assert.match(reloaded.page(),/runtime is not installed/);assert.match(reloaded.page(),/disabled>Start chat/);
assert.equal(reloaded.newDraft.model,'missing-runtime');first.retire();reloaded.retire();
''')


def test_agent_model_return_keeps_exact_version_instructions_tools_and_explicit_save_only():
    js(COMMON + r'''
const {AgentScreen}=await import(ROOT_URI+'/agents.js');let query=new URLSearchParams({new:'1',version_of:'original-version'});const calls=[];
const definition={name:'Owner draft',instructions:'Keep these instructions',model_profile:'ready',tools:[{name:'keep_tool',engine:'worker'}],delegates:[],budgets:{steps:8,tokens:32768,seconds:120,tool_calls:6,depth:2,fanout:2},max_output_tokens:2048,repair_attempts:1};
const client={session,isSessionLoss:()=>false,call:async(path,options)=>{
 calls.push([path,options]);assert.equal(options,undefined);
 if(path.startsWith('/local-ai/catalog'))return {profiles:[ready,unready,ocr],has_more:false};
 if(path==='/agents/original-version')return {id:'original-version',definition};
 return [];
}};
const hooks={owner:()=>1,owns:()=>true,query:()=>query,route:()=> 'agents',render(){},supported:()=>true};
const first=new AgentScreen(client,hooks);await first.enter('agents');first.edit.instructions='Edited unsaved instructions';first.toolsTab='tasks';first.retire();
query=new URLSearchParams({new:'1',version_of:'original-version',selected_model:'missing-runtime',selected_task:'chat',model_consumer:'agent'});
location.hash='#library/agents?'+query;
const reloaded=new AgentScreen(client,hooks);await reloaded.enter('agents');
assert.equal(reloaded.edit.agent_id,'original-version');assert.equal(reloaded.edit.model_profile,'missing-runtime');assert.equal(reloaded.edit.instructions,'Edited unsaved instructions');
assert.deepEqual(reloaded.edit.tools,[{name:'keep_tool',engine:'worker'}]);assert.equal(reloaded.toolsTab,'tasks');
assert.equal(calls.some(([,o])=>o?.method),false);assert.match(reloaded.editor(),/Creating and approving an Agent version remain separate/);
assert.equal(definition.model_profile,'ready');assert.equal(definition.instructions,'Keep these instructions');first.retire();reloaded.retire();
''')


def test_agent_stale_catalog_response_cannot_replace_a_newer_draft_or_local_inventory():
    js(COMMON + r'''
const {AgentScreen}=await import(ROOT_URI+'/agents.js');let release,reads=0;
const client={session,isSessionLoss:()=>false,call:async path=>{
 if(path==='/local-ai/catalog')return {profiles:[ready]};
 if(path.startsWith('/local-ai/catalog?')){reads++;return reads===1?new Promise(r=>release=r):{profiles:[unready]};}
 return [];
}};
const screen=new AgentScreen(client,{owner:()=>1,owns:()=>true,query:()=>new URLSearchParams({new:'1'}),route:()=> 'agents',render(){}});
const old=screen.enter('agents');await new Promise(r=>setImmediate(r));
await screen.enter('agents');screen.edit.instructions='Newer edits';release({profiles:[ready]});await old;
assert.equal(screen.models[0].id,'missing-runtime');assert.equal(screen.edit.instructions,'Newer edits');screen.retire();
''')


def test_model_return_draft_buffer_is_scoped_to_installation_project_and_consumer():
    js(COMMON + r'''
const client={session};selector.saveModelDraft(client,'agent','new',{edit:{instructions:'Private draft'}});
assert.equal(selector.readModelDraft(client,'agent','new').edit.instructions,'Private draft');
assert.equal(selector.readModelDraft(client,'chat','new'),null);
assert.equal(selector.readModelDraft({session:{...session,project_id:'different'}},'agent','new'),null);
assert.equal(selector.readModelDraft({session:{...session,installation_id:'different'}},'agent','new'),null);
selector.saveModelDraft(client,'agent','new',{sandboxProfile:{limits:{memory_bytes:NaN,processes:null}}});
const invalid=selector.readModelDraft(client,'agent','new');assert.notEqual(invalid.sandboxProfile.limits.memory_bytes,null);assert.equal(invalid.sandboxProfile.limits.processes,null);
selector.clearModelDraft(client,'agent','new');assert.equal(selector.readModelDraft(client,'agent','new'),null);
''')


def test_explicit_chat_create_after_return_uses_only_the_selected_profile_and_keeps_unsent_media():
    js(COMMON + r'''
const {ChatScreen}=await import(ROOT_URI+'/chat.js');const calls=[],opens=[];
const values=new Map([['backend','local'],['model','ready'],['system_prompt','Exact original system prompt']]);
globalThis.FormData=class {get(k){return values.get(k)||null;}};
const screen=new ChatScreen({session,call:async(path,options)=>{calls.push([path,options]);return {id:'new-chat'};}},{owner:()=>1,owns:()=>true,render(){},open:r=>opens.push(r)});
screen.profiles=[ready,unready];screen.message='Unsent draft';screen.attachments=[{media_ref:'media:'+'a'.repeat(64),name:'neutral.png'}];
await screen.create({});assert.deepEqual(calls,[['/chats',{method:'POST',body:{backend:'local',model:'ready',system_prompt:'Exact original system prompt'}}]]);
assert.deepEqual(opens,['chat/new-chat']);assert.equal(screen.message,'Unsent draft');assert.equal(screen.attachments[0].name,'neutral.png');
values.set('model','missing-runtime');await assert.rejects(screen.create({}),error=>error.publicMessage.includes('exact model'));assert.equal(calls.length,1);screen.retire();
''')


def test_agent_input_draft_is_saved_before_reload_without_approving_or_publishing():
    js(COMMON + r'''
const {AgentScreen}=await import(ROOT_URI+'/agents.js');const screen=new AgentScreen({session,call(){assert.fail('Typing made a request');}},{route:()=> 'agents',render(){}});
screen.editorIntent='new';screen.edit={name:'Draft',instructions:'Before',model_profile:'ready',tools:[],delegates:[],budgets:{steps:8}};
screen.input({dataset:{agentField:'instructions'},value:'After typing'});
assert.equal(selector.readModelDraft(screen.client,'agent','new').edit.instructions,'After typing');
screen.retire();
''')


def test_existing_chat_choose_return_creates_an_explicit_new_draft_with_history_and_settings_kept():
    js(COMMON + r'''
const {ChatScreen}=await import(ROOT_URI+'/chat.js');const {conversation}=await import(ROOT_URI+'/chat-layout.js');
const calls=[],opens=[];let route='chat/source';
const settings={context_tokens:8192,max_tokens:512,temperature:.3,top_p:.9,stop:[],run_on:'cpu',gpu_layers:0};
const original={id:'source',title:'Original chat',backend:'local',model:'ready',system_prompt:'Original instructions',settings,context:{},active:null,messages:[{id:'old-user',role:'user',content:'Saved history'}]};
const originalBytes=JSON.stringify(original),client={session,isSessionLoss:()=>false,call:async(path,options)=>{
 calls.push([path,options]);
 if(path.startsWith('/local-ai/catalog'))return {profiles:[ready,unready,ocr],has_more:false};
 if(path==='/chats/source')return structuredClone(original);
 if(path==='/local-ai/models/ready/settings/preview')return {settings:options.body,plan:{}};
 if(path==='/chats'&&options?.method==='POST')return {id:'created-chat'};
 if(path==='/chats/created-chat')return {...structuredClone(original),id:'created-chat',model:'ready',messages:[]};
 if(path==='/chats/created-chat/settings')return {settings:{...settings,temperature:.7},defaults:settings,plan:{},maximum_context:8192};
 if(path.startsWith('/input-drafts/'))return {text:'',revision:0};
 return [];
}};
const hooks={owner:()=>1,owns:()=>true,route:()=>route,render(){},open:value=>opens.push(value)};
const first=new ChatScreen(client,hooks);first.current=structuredClone(original);first.profiles=[ready,unready];first.settingsInfo={settings};first.settingsDraft={...settings,temperature:.25};first.systemDraft='Edited unsaved system';first.message='Keep this unsent message';first.attachments=[{media_ref:'media:'+'a'.repeat(64),name:'neutral.png',media_type:'image/png'}];
assert.match(conversation(first.current,first),/Choose model for a new chat/);
await first.action('choose-model');assert.equal(calls.length,0);
const context=selector.selectorContext(new URLSearchParams(opens[0].split('?')[1]));assert.equal(context.returnTo,'chat/source');
location.hash=selector.modelReturnURL(context,'missing-runtime');
const returned=new ChatScreen(client,hooks);returned.retire();await returned.enter(route);
assert.equal(returned.current,null);assert.equal(returned.newDraft.model,'missing-runtime');assert.equal(returned.newDraft.system_prompt,'Edited unsaved system');assert.equal(returned.newDraft.settings.temperature,.25);
assert.equal(returned.message,'Keep this unsent message');assert.equal(returned.attachments[0].name,'neutral.png');assert.match(returned.page(),/This starts a separate chat/);assert.match(returned.page(),/runtime is not installed/);
assert.match(returned.page(),/disabled>Start chat/);assert.equal(calls.some(([,o])=>o?.method==='POST'),false);assert.equal(JSON.stringify(original),originalBytes);
returned.retire();const reloaded=new ChatScreen(client,hooks);reloaded.retire();await reloaded.enter(route);assert.equal(reloaded.newDraft.model,'missing-runtime');assert.equal(reloaded.message,'Keep this unsent message');
const form=new Map([['backend','local'],['model','ready'],['system_prompt',reloaded.newDraft.system_prompt]]);globalThis.FormData=class{get(k){return form.get(k)||null;}};
await reloaded.create({});assert.equal(calls.filter(([p,o])=>p==='/chats'&&o?.method==='POST').length,1);assert.equal(calls.some(([p])=>p.includes('/send')||p==='/chats/source/settings/preview'),false);
route='chat/created-chat';location.hash='#'+route;await reloaded.enter(route);assert.equal(reloaded.settingsOpen,true);assert.equal(reloaded.settingsDraft.temperature,.25);assert.equal(reloaded.message,'Keep this unsent message');assert.equal(reloaded.attachments[0].name,'neutral.png');assert.equal(JSON.stringify(original),originalBytes);
const afterStartReload=new ChatScreen(client,hooks);await afterStartReload.enter(route);assert.equal(afterStartReload.settingsOpen,true);assert.equal(afterStartReload.settingsDraft.temperature,.25);
first.drafts.dispose();returned.drafts.dispose();reloaded.drafts.dispose();afterStartReload.drafts.dispose();first.retire();returned.retire();reloaded.retire();afterStartReload.retire();
''')


def test_remote_context_input_renders_the_preserved_numeric_value():
    js(COMMON + r'''
const {ChatScreen}=await import(ROOT_URI+'/chat.js');const screen=new ChatScreen({session},{render(){}});
screen.backend='remote';screen.providers=[{id:'provider',name:'Provider'}];screen.newDraft={context_window:'16384'};
const html=screen.page();assert.match(html,/name="context_window"[^>]+value="16384"/);assert.doesNotMatch(html,/\$\{e\(this\.newDraft/);screen.retire();
''')


def test_approved_agent_conversation_does_not_offer_or_apply_a_model_change():
    js(COMMON + r'''
const {ChatScreen}=await import(ROOT_URI+'/chat.js');const {conversation}=await import(ROOT_URI+'/chat-layout.js');const calls=[];
const screen=new ChatScreen({session,call(){assert.fail('Pinned Agent selection made a request');}},{owner:()=>1,owns:()=>true,route:()=> 'chat/agent-chat',render(){},open:value=>calls.push(value)});
screen.current={id:'agent-chat',title:'Pinned Agent',backend:'local',model:'ready',agent_id:'approved-agent',agent_name:'Approved Agent',agent_version:2,context:{},messages:[]};
assert.doesNotMatch(conversation(screen.current,screen),/Choose model for a new chat/);await screen.action('choose-model');assert.equal(calls.length,0);assert.equal(screen.current.model,'ready');screen.retire();
''')


def test_unavailable_is_a_state_and_not_a_user_title():
    js(COMMON + """
    document.documentElement={lang:'ru'};
    const view=profiles=>selector.modelSelector({profiles,task:'chat',value:'x',consumer:'chat',returnTo:'chat/chat'});
    const missing=view([]);
    assert(!missing.includes('Unavailable model')&&!missing.includes('This exact model'));
    assert(missing.includes('Модель недоступна'));
    const actual=view([{kind:'chat',state:'ready',display_name:'Unavailable model',id:'x'}]);
    assert(actual.includes('Unavailable model'));
    document.documentElement.lang='en';
    assert(view([]).includes('Unavailable model'));
    """)
