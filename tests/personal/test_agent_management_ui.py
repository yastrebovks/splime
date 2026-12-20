"""Management UI scope and provenance; actual backend execution has separate tests."""
from .browser_test_support import chrome_options
from .test_chat_ui2 import js


def test_management_is_opt_in_and_scope_changes_require_fresh_auto_confirmation():
    js(r'''const {AgentScreen}=await import(ROOT_URI+'/agents.js');const {managementEditor}=await import(ROOT_URI+'/agent-management.js');
const s=new AgentScreen({},{render(){},route:()=> 'agents'});s.edit={};let loads=0;s.loadManagement=()=>{loads++;};
if(managementEditor(s).includes('data-management-field="approval"'))throw Error('Old Agent silently received rights');
s.input({name:'enable_splime_management',checked:true});const p=s.edit.manage_splime;
if(loads!==1||p.approval!=='ask'||p.allow_run||p.allow_automation||Object.values(p).some(v=>Array.isArray(v)&&v.length))throw Error('Initial grant widened');
s.input({dataset:{managementField:'approval'},value:'auto'});s.input({dataset:{managementField:'auto_confirmed'},checked:true});
s.input({dataset:{managementScope:'functions'},value:'"exact-version"',checked:true});if(p.auto_confirmed||p.functions[0]!=='exact-version')throw Error('Changed scope retained Auto confirmation');
s.input({name:'enable_splime_management',checked:false});if(s.edit.manage_splime)throw Error('Disable retained capability');''')


def test_scope_catalog_pages_are_read_only_and_retired_editor_ignores_response():
    js(r'''const {loadManagementCatalog}=await import(ROOT_URI+'/agent-management.js');let release;const calls=[];
const s={edit:{},editorIntent:'first',h:{owner:()=>1,owns:()=>true,render(){}},client:{isSessionLoss:()=>false,call:async(p,o)=>{calls.push([p,o]);return new Promise(r=>release=r);}}};
const pending=loadManagementCatalog(s,'sources');s.edit={};s.editorIntent='other';release({sources:[{id:'late',revision:3}],has_more:false});await pending;
if(s.managementCatalog.sources.length||calls.some(([,o])=>o))throw Error('Late metadata applied or discovery mutated');''')


def test_scope_catalog_pagination_preserves_selected_exact_older_versions():
    js(r'''const {emptyManagement,managementEditor,loadManagementCatalog}=await import(ROOT_URI+'/agent-management.js');const p=emptyManagement();p.processes=[{id:'p',version:1}];
const s={edit:{manage_splime:p},functions:[],items:[],h:{owner:()=>1,owns:()=>true,render(){}},client:{isSessionLoss:()=>false,call:async path=>({items:[{id:'p',name:'Current',saved_version:2}],has_more:true})}};
await loadManagementCatalog(s,'processes');const html=managementEditor(s);if(!html.includes('Current')||!html.includes('Previously selected exact version')||!html.includes('management-more')||p.processes[0].version!==1)throw Error('Page changed selection or hid pagination');''')


def test_management_preview_escapes_data_and_has_no_phantom_task_link():
    js(r'''const {managementReview}=await import(ROOT_URI+'/agent-management.js');const {traceStep}=await import(ROOT_URI+'/agent-trace.js');
const id='00000000-0000-7000-8000-000000000001',p={kind:'process_change',name:'splime_process',expected_revision:4,review:{summary:'<img src=x onerror=bad()>',process_id:id,requirements:{network:'none',budget:20}},arguments:{action:'change'}};
const html=managementReview(p);if(html.includes('<img')||!html.includes('&lt;img')||!html.includes('Code, environment')||!html.includes('#studio/process/'+id))throw Error('Unsafe or incomplete review');
const trace=traceStep({type:'tool_result',seq:1,at:0,process_id:id,process_run_id:id,tool_view:{content:'Saved',is_error:false}},'r');
if(trace.includes('#task/undefined')||!trace.includes('#studio/process/'+id+'?run='+id))throw Error('Process result mislabeled as Function');''')


def test_chat_and_agent_show_same_management_review_with_existing_decision_actions():
    js(r'''const {agentTurn}=await import(ROOT_URI+'/chat-agent.js');const {AgentScreen}=await import(ROOT_URI+'/agents.js');const p={id:'p',kind:'process_change',name:'splime_process',arguments:{action:'run'},review:{summary:'Run pinned process',requirements:{calls:3}}};
const html=agentTurn({id:'m',agent_run_id:'r',approval_run:{id:'r',pending:p},trace:[]},{});
if(!html.includes('Review proposed SPLIME action')||!html.includes('data-chat="approve-tool"')||html.includes('Only this pinned Function call')||html.includes('#function/'))throw Error('Chat has wrong approval');
const s=new AgentScreen({},{});s.run={id:'r',name:'Manager',state:'waiting_for_answer',pending:p,usage:{},budgets:{},trace:[],children:[]};
const detail=s.runDetail();if(!detail.includes('Review proposed SPLIME action')||!detail.includes('data-agent-action="allow"')||detail.includes('This approves only the exact Function call.')||detail.includes('#function/'))throw Error('Agent review differs');''')


def test_home_process_shortcut_opens_pinned_version_and_customize_keeps_it():
    js(r'''const {HomeActions}=await import(ROOT_URI+'/home-actions.js');const id='00000000-0000-7000-8000-000000000001',a={kind:'process',id,version:2,name:'Kept'};let sent;
const value={revision:7,actions:[a],items:[{...a,title:'Document flow',status:'ready',preset_kind:'process'}]},h=new HomeActions({call:async(p,o)=>{sent=o?.body;return value;}},{owner:()=>1,owns:()=>true,render(){}});h.value=value;
if(!h.page().includes('#studio/process/'+id+'?version=2&amp;from=home'))throw Error('Shortcut opens latest version');
h.draft=structuredClone(value.actions);await h.commit(h.draft);if(sent.actions[0].version!==2)throw Error('Customize removed saved version');''')


def test_process_saved_view_runs_exact_selected_version_without_mutating_draft():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');globalThis.document={visibilityState:'hidden'};const calls=[],s=new ProcessScreen({isSessionLoss:()=>false,call:async(p,o)=>{calls.push([p,o]);return {id:'run',state:'running',end_confirmed:false};}},{route:()=> 'studio/process/p',owner:()=>1,owns:()=>true,render(){}});
s.selectedVersion=2;s.card={id:'p',draft_revision:10,saved_version:5};s.name='Pinned';s.graph={fields:[],steps:[],outputs:{},budgets:{}};s.inputs={text:'new input'};
if(!s.editorPage().includes('exact saved version')||s.editorPage().includes('data-process="apply"'))throw Error('Pinned view edits latest draft');
await s.action('save');if(calls.length)throw Error('Saved history mutated draft');await s.action('run');if(calls[0][1].body.version!==2)throw Error('Ran latest instead of selected');s.retire();''')


def test_process_entry_fetches_selected_version_and_rejects_invalid_version():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');const paths=[],id='00000000-0000-7000-8000-000000000001';globalThis.location={hash:'#studio/process/'+id+'?version=2'};
const s=new ProcessScreen({isSessionLoss:()=>false,call:async path=>{paths.push(path);return path.startsWith('/processes/'+id)?{id,name:'Saved',graph:{steps:[],fields:[],outputs:{},budgets:{}},selected_version:2}:{items:[],sources:[]};}},{route:()=> 'studio/process/'+id,owner:()=>1,owns:()=>true,render(){}});
await s.enter();if(!paths.includes('/processes/'+id+'?version=2')||s.intentKey!==id+':version:2')throw Error('Selected version or tab scope lost');s.retire();paths.length=0;globalThis.location.hash='#studio/process/'+id+'?version=-1';await s.enter();if(paths.length||!s.error)throw Error('Invalid saved version reached transport');s.retire();''')


def test_existing_schedule_history_links_to_real_process_run():
    js(r'''const {NativeScheduleEditor}=await import(ROOT_URI+'/native-schedules.js');const x=new NativeScheduleEditor({client:{},h:{}}),id='00000000-0000-7000-8000-000000000001';
x.items=[{id:'schedule',snapshot:{kind:'process',entity:id,version:2,name:'Saved process',inputs:{},budgets:{}},calendar:{timezone:'Europe/Moscow'},occurrences:[{run_id:id,state:'running',end_confirmed:false}],preview:[]}];
const html=x.view();if(!html.includes('#studio/process/'+id+'?version=2&run='+id)||html.includes('#task/'+id))throw Error('Scheduled process linked as Function');''')


def test_schedule_review_shows_timezone_future_times_and_expiry_before_decision():
    js(r'''const {managementReview}=await import(ROOT_URI+'/agent-management.js');const html=managementReview({kind:'process_change',review:{summary:'Create schedule',target:{name:'Report',version:2,budgets:{calls:4},timeout:120},calendar:{kind:'daily',timezone:'Europe/Moscow',local_time:'10:30'},preview:[{local:'2026-12-17 10:30',timezone:'Europe/Moscow',offset:'+03:00'}],expires_at:'2026-12-23T10:30:00+03:00',operations:[{name:'Approved transform',version:1,source:'<script>bad()</script>'}]}});
for(const text of ['Report','Version 2','calls: 4','Europe/Moscow','2026-12-17 10:30','2026-12-23T10:30:00+03:00','Approved transform','Exact proposal'])if(!html.includes(text))throw Error('Missing review '+text);
if(html.includes('<script>')||html.indexOf('Approved transform')>html.indexOf('<details>'))throw Error('Unsafe source or hidden operation summary');''')


def test_management_scope_uses_existing_tab_draft_without_changing_saved_version():
    js(r'''const {AgentScreen}=await import(ROOT_URI+'/agents.js');const {emptyManagement}=await import(ROOT_URI+'/agent-management.js');const {readModelDraft}=await import(ROOT_URI+'/model-selector.js');const data=new Map();globalThis.sessionStorage={getItem:k=>data.get(k)||null,setItem:(k,v)=>data.set(k,v),removeItem:k=>data.delete(k)};
const client={session:{installation_id:'i',project_id:'p'},call:()=>{throw Error('Draft dispatched a request');}},s=new AgentScreen(client,{render(){},route:()=> 'agents'});s.editorIntent='new';s.edit={name:'Unsaved manager',manage_splime:emptyManagement()};s.edit.manage_splime.processes=[{id:'saved-process',version:2}];s.storeModelDraft();s.edit.manage_splime.processes[0].version=3;
const saved=readModelDraft(client,'agent','new');if(saved.edit.manage_splime.processes[0].version!==2||data.size!==1)throw Error('Scope draft changed prior version or shared another tab');s.retire();''')


def test_management_models_are_ready_local_exact_versions_main_first_and_old_pins_retained():
    js(r'''const {emptyManagement,managementEditor,managementModelRows}=await import(ROOT_URI+'/agent-management.js');
const ready=(id,title,tasks={chat:{}},extra={})=>({id,title,revision:id+'-exact',state:'ready',tasks,ready_tasks:Object.keys(tasks),...extra});
const models=[ready('second','A tool model'),ready('main','Z main model'),ready('speech','Speech',{'asr.transcribe':{}}),ready('embed','Embeddings',{'text.embed':{}}),ready('missing','Missing files',{chat:{}},{state:'needs_setup',ready_tasks:[]}),ready('runtime','Missing runtime',{chat:{}},{task_runtime_available:false}),ready('importing','Importing',{chat:{}},{pending_import:true})];
const before=JSON.stringify(models),p=emptyManagement();p.models=[{profile:'main',revision:'main-old'},{profile:'missing',revision:'missing-exact'}];
const s={models,edit:{model_profile:'main',manage_splime:p},functions:[],items:[],managementCatalog:{models:[{profile:'catalog-only',name:'Public catalogue model',version:'x'}]}};
const rows=managementModelRows(s);if(rows.length!==3||new Set(rows.map(r=>r.profile)).size!==3)throw Error('Unavailable or duplicate model choices');
const html=managementEditor(s),main=html.indexOf('Z main model'),second=html.indexOf('A tool model');
if(main<0||main>second||!html.includes('Agent’s main model')||!html.includes('Additional models the Agent may use inside processes')||!html.includes('Previously selected · unavailable'))throw Error('Missing addressed scope guidance');
if(html.includes('Public catalogue model')||html.includes('Missing runtime')||html.includes('Embeddings')||html.includes('Importing'))throw Error('Public or unavailable model offered');
if(p.models.length!==2||p.models[0].revision!=='main-old'||JSON.stringify(models)!==before)throw Error('Scope or inventory changed during render');
if(!html.includes('main-old')||!html.includes('missing-exact'))throw Error('Old exact pins hidden');''')


def test_code_workflow_defaults_are_visible_ask_scoped_and_only_follow_an_explicit_draft_choice():
    js(r'''const {AgentScreen}=await import(ROOT_URI+'/agents.js');const {emptyManagement,managementEditor}=await import(ROOT_URI+'/agent-management.js');
const s=new AgentScreen({},{render(){},route:()=> 'agents'});let loads=0;s.loadManagement=()=>{loads++;};
s.models=[{id:'main',title:'Main',revision:'exact-r1',kind:'chat',tasks:{chat:{}},state:'ready',ready_tasks:['chat']}];
s.functions=[{id:'f1',function_ref:{version_id:'fv1'}}];s.edit={model_profile:'main',tools:[{function_ref:{version_id:'fv1'}}]};
s.sandboxDefaults={profile:{mounts:[]}};const before=JSON.stringify(s.edit);s.proposalEditor();if(JSON.stringify(s.edit)!==before||s.edit.manage_splime)throw Error('Rendering added permissions');
s.input({name:'enable_code_proposals',checked:true});const p=s.edit.manage_splime;
if(p.approval!=='ask'||p.auto_confirmed||!p.allow_create||!p.allow_run||p.allow_automation||p.allow_agent_drafts||p.sources.length||p.models.length!==1||p.models[0].revision!=='exact-r1'||p.functions[0]!=='f1'||loads!==1)throw Error('Default scope not exact or safe');
if(!managementEditor(s).includes('Code workflow defaults added to this draft'))throw Error('Draft defaults not disclosed');
s.input({dataset:{managementScope:'models'},value:JSON.stringify(p.models[0]),checked:false});if(p.models.length||s.managementDefaultsNotice)throw Error('Explicit scope edit overridden');
s.input({dataset:{agentField:'model_profile'},value:'other'});if(p.models.length)throw Error('Model change silently added grant');
s.input({name:'enable_code_proposals',checked:false});if(!p.allow_create||!p.allow_run)throw Error('Unrelated process permissions silently revoked');
s.retire();''')


def test_management_refresh_uses_complete_local_inventory_without_public_operation_catalogue():
    js(r'''const {emptyManagement,loadManagementCatalog}=await import(ROOT_URI+'/agent-management.js');const calls=[];
const s={models:[{id:'ready',title:'Ready',revision:'r1',kind:'chat',state:'ready',ready_tasks:['chat']}],edit:{manage_splime:emptyManagement()},editorIntent:'new',h:{owner:()=>1,owns:()=>true,render(){}},client:{isSessionLoss:()=>false,call:async(path,options)=>{calls.push(path);if(options)throw Error('Mutation');return {items:[],has_more:false};}}};
await loadManagementCatalog(s);if(calls.some(p=>p.includes('operations'))||calls.length!==2||s.managementCatalog.models[0].profile!=='ready')throw Error('Public catalogue used as executable inventory');
await loadManagementCatalog(s,'models');if(calls.length!==2)throw Error('Model list reread unrelated operations');''')


def test_qualification_notice_names_the_selected_local_model_and_distinguishes_setup_from_measurement():
    js(r'''const {AgentScreen}=await import(ROOT_URI+'/agents.js');const s=new AgentScreen({},{});
s.catalogModels=[{id:'main',title:'Stale catalogue name',kind:'chat',state:'needs_setup',qualification:{status:'Runs well',stale:false}}];
s.models=[{id:'main',display_name:'My <main>',kind:'chat',state:'ready',ready_tasks:['chat'],tasks:{chat:{}}}];
let html=s.qualificationHint('main');if(!html.includes('My &lt;main&gt;')||!html.includes('Ready to use')||!html.includes('Measurement is optional')||!html.includes('class="button secondary" href="#library/models?model=main"')||html.includes('Stale catalogue')||html.includes('Not qualified'))throw Error('Ambiguous qualification notice');
s.models[0].qualification={status:'Runs slowly',reason:'Measured on CPU',stale:false};html=s.qualificationHint('main');if(!html.includes('Runs slowly')||!html.includes('Measured on CPU')||html.includes('not been measured'))throw Error('Actual qualification discarded');
if(s.qualificationHint('absent')||s.qualificationHint(''))throw Error('Unaddressed warning for missing selection');s.retire();''')


def test_agent_editor_native_disclosures_selects_and_help_are_visible_and_keyboard_operable():
    import mimetypes
    from pathlib import Path
    from urllib.parse import urlsplit
    from playwright.sync_api import sync_playwright, expect

    console = Path(__file__).parents[2] / 'src/spl/personal/console'
    module = '''import {AgentScreen} from '/console/local/agents.js';
import {emptyManagement} from '/console/local/agent-management.js';
const s=new AgentScreen({},{query:()=>new URLSearchParams({new:'1'}),render(){},sandboxSupported:()=>false});
s.models=[{id:'main',title:'Main model',revision:'r1',kind:'chat',tasks:{chat:{}},state:'ready',ready_tasks:['chat']}];s.catalogModels=s.models;
s.edit={name:'Analyst',instructions:'Use Functions',model_profile:'main',tools:[],delegates:[],budgets:{steps:8,tokens:32768,seconds:120,tool_calls:6,depth:2,fanout:2},max_output_tokens:8192,repair_attempts:1,manage_splime:emptyManagement()};
document.querySelector('main').innerHTML=s.editor();window.screenUnderTest=s;'''

    def serve(route):
        path = urlsplit(route.request.url).path
        if path == '/':
            return route.fulfill(content_type='text/html', body='''<html data-theme="dark"><head><style>:root{--text:#e7f2f5;--muted:#aab8c0;--panel:#102027;--panel-soft:#152c34;--bg:#0b171d;--line:#344a53;--line-strong:#4a606a;--cyan:#5eead4}body{background:var(--bg);color:var(--text);font:15px sans-serif;margin:16px}main{max-width:1000px}.local-form{display:grid}</style><link rel="stylesheet" href="/console/local/local.css"></head><body><main class="local-stack"></main><script type="module" src="/fixture.js"></script></body></html>''')
        if path == '/fixture.js':
            return route.fulfill(content_type='text/javascript', body=module)
        target = (console / path.removeprefix('/console/')).resolve()
        if path.startswith('/console/') and target.is_relative_to(console.resolve()) and target.is_file():
            return route.fulfill(content_type=mimetypes.guess_type(target.name)[0] or 'application/octet-stream', body=target.read_bytes())
        return route.fulfill(status=404, body='Missing fixture asset')

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, **chrome_options())
        try:
            for width in (1440, 375):
                page = browser.new_page(viewport={'width': width, 'height': 950})
                page.route('http://agent-editor.test/**', serve)
                page.goto('http://agent-editor.test/')
                limits = page.locator('details[data-render-key="agent-limits"]')
                summary = limits.locator(':scope > summary')
                expect(summary).to_be_visible()
                assert limits.evaluate('(el)=>getComputedStyle(el).borderTopStyle') == 'solid'
                assert summary.evaluate('(el)=>getComputedStyle(el,"::before").content') != 'none'
                summary.focus()
                page.keyboard.press('Enter')
                expect(limits).to_have_attribute('open', '')
                help_button = page.get_by_label('Help: Limits and timeouts', exact=True)
                help_button.focus()
                page.keyboard.press('Enter')
                expect(page.get_by_text('These limits bound one Agent run.', exact=False)).to_be_visible()
                models = page.locator('details[data-render-key="management-models"]')
                models.locator(':scope > summary').click()
                expect(models.get_by_text('Agent’s main model', exact=True)).to_be_visible()
                for choice in page.locator('select:visible').all():
                    assert choice.evaluate('(el)=>getComputedStyle(el).borderTopStyle') == 'solid'
                    assert choice.bounding_box()['width'] <= 610
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                page.close()
        finally:
            browser.close()


def test_new_agent_reply_ceiling_is_useful_without_rewriting_a_saved_version():
    js(r'''const {AgentScreen}=await import(ROOT_URI+'/agents.js');let query=new URLSearchParams({new:'1'});const calls=[];
const model={id:'main',title:'Main',revision:'r1',kind:'chat',tasks:{chat:{}},state:'ready',ready_tasks:['chat']};
const original={name:'Existing',instructions:'Keep',model_profile:'main',tools:[],delegates:[],budgets:{steps:8,tokens:32768,seconds:120,tool_calls:6,depth:2,fanout:2},max_output_tokens:2048,repair_attempts:1};
const client={isSessionLoss:()=>false,call:async(path,options)=>{calls.push([path,options]);if(path.startsWith('/local-ai/catalog'))return {profiles:[model]};if(path==='/agents/saved')return {id:'saved',definition:original};return [];}};
const h={owner:()=>1,owns:()=>true,query:()=>query,route:()=> 'agents',render(){},supported:()=>true},fresh=new AgentScreen(client,h);await fresh.enter('agents');
if(fresh.edit.max_output_tokens!==8192||!fresh.editor().includes('approved ceiling')||!fresh.editor().includes('Existing versions keep their exact limit'))throw Error('New Agent output ceiling unhelpful');fresh.retire();
query=new URLSearchParams({new:'1',version_of:'saved'});const next=new AgentScreen(client,h);await next.enter('agents');
if(next.edit.max_output_tokens!==2048||original.max_output_tokens!==2048||calls.some(([,options])=>options?.method))throw Error('Saved output authority silently changed');next.retire();''')


def test_new_agent_reply_default_respects_a_smaller_workload_profile():
    js(r'''const {AgentScreen}=await import(ROOT_URI+'/agents.js');const model={id:'main',kind:'chat',state:'ready',ready_tasks:['chat']};
const client={isSessionLoss:()=>false,call:async path=>path==='/workload-profiles'?{active:'small',profiles:{small:{output_tokens:2048}}}:path.startsWith('/local-ai/catalog')?{profiles:[model]}:[]};
const s=new AgentScreen(client,{owner:()=>1,owns:()=>true,query:()=>new URLSearchParams({new:'1'}),route:()=> 'agents',render(){}});await s.enter('agents');
if(s.edit.max_output_tokens!==2048)throw Error('New Agent exceeds active workload profile');s.retire();''')


def test_source_scope_disambiguates_duplicate_names_with_file_names_and_stable_ids():
    js(r'''const {emptyManagement,managementEditor}=await import(ROOT_URI+'/agent-management.js');const p=emptyManagement();
const s={edit:{manage_splime:p},functions:[],items:[],models:[],managementCatalog:{sources:[{id:'source-0001',revision:1,name:'Analytics',kind:'file',artifact:{filename:'Source file',display_filename:'January.xlsx'}},{id:'source-0002',revision:1,name:'Analytics',kind:'file',artifact:{filename:'February.xlsx'}}]}};
const html=managementEditor(s);for(const text of ['January.xlsx','February.xlsx','rce-0001','rce-0002'])if(!html.includes(text))throw Error('Ambiguous source scope '+text);
if(p.sources.length)throw Error('Metadata selected a source');''')
