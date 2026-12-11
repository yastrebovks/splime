from .test_chat_ui2 import js


def test_catalog_query_survives_view_click_before_debounce_and_exact_profile_transition():
    js("""const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');
globalThis.document={visibilityState:'hidden'};globalThis.location={hash:'#library/models'};
globalThis.history={replaceState:(a,b,hash)=>{location.hash=hash}};
const owner={};const s=new TaskWorkspace({call:async(path)=>path==='/experience/preferences'?{}:path.startsWith('/local-ai/catalog')?{profiles:[]}:[]},{route:()=> 'models',owner:()=>owner,owns:()=>true,render:()=>{}});
s.input({id:'task-model-query',dataset:{},value:'ocr russian commercial'});await s.action('view','table');
if(new URLSearchParams(location.hash.split('?')[1]).get('q')!=='ocr russian commercial')throw Error('View lost pending query');
await s.enter('models');if(s.query!=='ocr russian commercial')throw Error('Route reload lost query');
const m={id:'my-flux',title:'My Flux',tasks:{'image.generate':{}},ready_tasks:['image.generate'],languages:['en'],state:'ready'};
if(!s.modelCard(m).includes('#studio/image.generate?profile=my-flux'))throw Error('Try is not model-specific');
location.hash='#studio/image.generate?profile=my-flux';await s.enter('studio/image.generate');if(s.profile!=='my-flux')throw Error('Exact profile not selected');s.retire();""")


def test_question_in_chat_is_editable_answer_data_and_never_approval():
    js("""const {agentTurn}=await import(ROOT_URI+'/chat-agent.js');const {ChatScreen}=await import(ROOT_URI+'/chat.js');
globalThis.document={visibilityState:'hidden'};const owner={},calls=[];const s=new ChatScreen({call:async(p,o)=>{calls.push([p,o]);return []},isSessionLoss:()=>false},{route:()=> 'chat/chat1',owner:()=>owner,owns:()=>true,render:()=>{}});
s.enter=async()=>{};s.current={id:'chat1',messages:[{id:'m1',agent_run_id:'run1',approval_run:{id:'run1',revision:4,pending:{kind:'question',id:'q1',digest:'digest',question:'Which colour?',options:['Blue','Green']}}}]};
let html=agentTurn(s.current.messages[0],s);if(!html.includes('Which colour?')||!html.includes('Your answer')||html.includes('Approval needed')||html.includes('Waiting for approval')||html.includes('>Deny</button>'))throw Error('Question rendered as approval');
await s.action('question-option','m1',{dataset:{pendingId:'q1',option:'1'}});if(s.questionDrafts.q1.text!=='Green')throw Error('Option not editable');
s.input({dataset:{chatQuestion:'q1'},value:'Green with white'});await s.action('answer-question','m1',{dataset:{pendingId:'q1'}});
if(calls.length!==1||calls[0][0]!=='/chats/chat1/answer'||calls[0][1].body.text!=='Green with white'||'decision' in calls[0][1].body)throw Error('Answer approved a call');s.retire();""")


def test_task_bundle_preview_uses_exact_adapter_and_all_components_without_chat_template():
    js("""const {ModelImportScreen}=await import(ROOT_URI+'/model-import.js');let sent;
const owner={},s=new ModelImportScreen({call:async(p,o)=>{sent=o.body;return {id:'review',files:[{filename:'weights.gguf'}],license:'Owner supplied'};}},{owner:()=>owner,owns:()=>true,render:()=>{}});
s.draft={...s.draft,kind:'bundle',bundle_profile:'flux',bundle_task:'image.generate'};s.contracts=[{id:'flux',title:'Flux architecture',engine:{id:'stable-diffusion.cpp'},tasks:['image.generate'],components:[{role:'weights',format:'gguf',name:'flux.gguf',sha256:'weights',cached:true},{role:'encoder',format:'gguf',name:'encoder.gguf',sha256:'encoder',cached:true},{role:'vae',format:'safetensors',name:'vae.safetensors',sha256:'vae',cached:true}]}];
s.bundleComponents.weights={mode:'local',path:'/models/my-flux.gguf'};await s.preview();
if(sent.bundle?.task!=='image.generate'||sent.bundle.contract_profile!=='flux'||sent.bundle.components.weights.path!=='/models/my-flux.gguf'||sent.bundle.components.encoder.cached_sha256!=='encoder'||'template' in sent||'repo' in sent)throw Error('Bundle routed as chat or lost a component');
if(!s.page().includes('Task adapter bundle'))throw Error('No bundle UI');""")


def test_catalog_table_detail_preserves_pending_query_and_unicode_history_route_stays_bounded():
    js("""const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');const {routeInfo13}=await import(ROOT_URI+'/console13.js');globalThis.document={visibilityState:'hidden'};globalThis.location={hash:'#library/models?q=ocr&view=table'};
const s=new TaskWorkspace({},{});s.query='ocr';s.catalog={profiles:[{id:'tesseract',title:'OCR',tasks:{'ocr.document':{}},languages:['ru'],state:'ready'}]};s.preferences={};if(!s.models().includes('model=tesseract'))throw Error('Table title lost exact model detail');s.retire();
const q=new URLSearchParams({q:'Русская встреча '.repeat(10),cursor:'a'.repeat(200)});if(routeInfo13('#tasks?'+q).route!=='tasks')throw Error('Encoded Unicode query was counted as ASCII escape characters');if(routeInfo13('#tasks?q='+'a'.repeat(1024)).route!=='missing'||routeInfo13('#tasks?q=%ZZ').route!=='missing')throw Error('Route content bound weakened');""")


def test_open_imported_task_closes_import_ui_loads_exact_profile_and_labels_data_readiness():
    js("""const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');const {ModelImportScreen}=await import(ROOT_URI+'/model-import.js');
globalThis.document={visibilityState:'hidden'};globalThis.location={hash:'#library/models?model=import-one'};globalThis.history={replaceState:(a,b,hash)=>{location.hash=hash}};
const owner={};const w=new TaskWorkspace({call:async(p)=>p.startsWith('/local-ai/catalog')?{profiles:[{id:'import-one'}]}:p==='/experience/preferences'?{}:[]},{owner:()=>owner,owns:()=>true,route:()=> 'models',render:()=>{}});w.imports.open=true;w.catalog={profiles:[]};await w.action('open-imported','import-one');if(w.imports.open||w.catalog.profiles[0].id!=='import-one')throw Error('Imported task link stayed in Import or selected another model');w.imports.open=true;await w.enter('models');if(w.imports.open)throw Error('Returning from Studio to an exact model kept stale Import UI');w.retire();
const s=new ModelImportScreen({},{});s.job={name:'Imported',state:'ready',completed_bytes:0,total_bytes:0,profile:{id:'import-one',kind:'task',license:{name:'Apache-2.0'}}};s.jobs=[s.job];const html=s.page();if(html.includes(' · Ready</li>')||html.includes('[object Object]')||!html.includes('License: Apache-2.0')||!html.includes('Files imported')||!html.includes('data-tm="open-imported"'))throw Error('Data import readiness or license is misleading');""")


def test_running_agent_hides_stale_pending_decision_controls():
    js("""const {AgentScreen}=await import(ROOT_URI+'/agents.js');const s=new AgentScreen({},{});
s.run={id:'run',name:'Agent',state:'running',model_profile:'model',usage:{},budgets:{},duration_seconds:0,waiting_seconds:{},pending:{id:'old',name:'tool',arguments:{}},trace:[],children:[]};
if(s.runDetail().includes('Pending approval')||s.runDetail().includes('data-agent-action="allow"'))throw Error('Already submitted approval remained active during Function execution');s.run.state='waiting_for_answer';if(!s.runDetail().includes('Pending approval'))throw Error('Real pending approval hidden');s.retire();""")


def test_background_model_progress_preserves_open_setup_review_and_placement():
    js("""const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');globalThis.document={visibilityState:'visible'};globalThis.location={hash:'#library/models?model=second'};const owner={};
const w=new TaskWorkspace({call:async()=>({profiles:[{id:'first',state:'ready'},{id:'second',state:'in_cache'}]})},{route:()=> 'models',owner:()=>owner,owns:()=>true,render:()=>{}});w.catalog={profiles:[{id:'first',state:'setting_up'}]};const wizard={id:'second',step:3,placement:'host',host_confirmed:true};w.wizard=wizard;await w.refreshModels();if(w.wizard!==wizard||!w.wizard.host_confirmed||w.wizard.placement!=='host'||w.catalog.profiles[0].state!=='ready')throw Error('Background setup polling discarded another model review');w.retire();""")


def test_explicit_unready_profile_only_offers_its_own_setup():
    js(
        """const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');const w=new TaskWorkspace({},{});w.selectTask('ocr.document');w.profile='tesseract';w.definitions=[{id:'ocr.document',ready_profiles:[],recommended:'other-ocr',profile_titles:{tesseract:'Selected Tesseract'}}];const html=w.executor('ocr.document');if(!html.includes('Selected Tesseract')||!html.includes('model=tesseract')||html.includes('Set up other-ocr'))throw Error('Explicit non-ready choice offered another setup instead');w.retire();"""
    )


def test_native_history_exposes_cursor_pages_and_preserves_filters():
    js(
        """const {PythonScreen}=await import(ROOT_URI+'/python.js');const query=new URLSearchParams({q:'old meeting',kind:'studio',status:'failed',sort:'oldest',cursor:'previous'});const s=new PythonScreen({}, {query:()=>query});s.historyNext='next+cursor';s.taskKind='studio';let html=s.page('tasks');if(!html.includes('Next page')||!html.includes('First page'))throw Error('Saved cursor has no visible pagination');const links=[...html.matchAll(/href="([^"]+)"/g)].map(m=>m[1].replaceAll('&amp;','&')).filter(x=>x.startsWith('#tasks?'));const next=links.map(x=>new URLSearchParams(x.split('?')[1])).find(x=>x.get('cursor')==='next+cursor');if(!next||next.get('q')!=='old meeting'||next.get('kind')!=='studio'||next.get('sort')!=='oldest'||next.get('status')!=='failed')throw Error('Page link lost filters');s.historyNext=null;if(!s.page('tasks').includes('End of saved history'))throw Error('No end-of-history state');s.retire();"""
    )


def test_new_studio_task_has_neutral_validation_even_after_another_task_was_edited():
    js(
        """const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');const w=new TaskWorkspace({},{});w.selectTask('image.generate');w.touched=true;w.saveDraft();w.selectTask('tts.speak');if(w.touched||!w.executor('tts.speak').includes('role="status" class="local-muted"'))throw Error('Fresh tool inherited red validation from a different task');w.saveDraft();w.selectTask('image.generate');if(!w.touched)throw Error('Existing draft forgot user interaction');w.retire();"""
    )


def test_context_review_success_response_has_human_blocker_in_top_status():
    js(
        """const {ContextScreen}=await import(ROOT_URI+'/context09.js');const s=new ContextScreen({call:async()=>({available:false,blocked_reason:'xerj_component_not_prepared',manifest:{sources:[]}})},()=>{},()=> 'rules',()=>{});s.buffer={sources:[]};await s.action('corpus-preview');if(s.message.includes('xerj_component_not_prepared')||!s.message.includes('XERJ')||!s.message.includes('snapshots are saved'))throw Error('Successful blocked preview leaked raw reason into top status');if(!s.corpusReview().includes('Read a document in Studio'))throw Error('Missing concrete next action');s.retire();"""
    )


def test_studio_audio_language_uses_same_human_names_as_model_facets():
    js(
        """const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');const w=new TaskWorkspace({},{});w.selectTask('asr.transcribe');w.profile='speech';w.definitions=[{id:'asr.transcribe',ready_profiles:['speech'],languages:{speech:['bo','ba']}}];const html=w.executor('asr.transcribe');if(!html.includes('>Tibetan</option>')||!html.includes('>Bashkir</option>')||html.includes('>bo</option>')||html.includes('>ba</option>'))throw Error('Raw language tags leaked into Studio');w.retire();"""
    )


def test_visible_resource_refresh_updates_modern_runtime_cards_without_resetting_editor():
    js(r"""import fs from 'node:fs';const source=fs.readFileSync(new URL(ROOT_URI+'/app.js'),'utf8');const body=source.slice(source.indexOf('async function refreshResources('),source.indexOf('function resourceInput()',source.indexOf('async function refreshResources('))).trim();
const owner={},editor={dirty:true,values:{memory:'unsaved'}},state={resources:{model_pool:{models:[{state:'loading'}]}},resourceEditor:editor};let resourceRead,draws=0;const client={call:async()=>({policy:{revision:1},model_pool:{models:[{state:'loaded',holders:[]}]}})},resultOwner=()=>({session:owner}),ownsNavigation=()=>true,route=()=> 'resources',document={getElementById:()=>null},render=()=>{draws++},transportAuthFailure=()=>false,showError=e=>{throw e};
const refresh=eval('('+body+')');await refresh(false);if(draws!==1||state.resources.model_pool.models[0].state!=='loaded'||state.resourceEditor!==editor||editor.values.memory!=='unsaved')throw Error('Live resource response left stale runtime cards or discarded a dirty editor');
const {runtimeResourcesView}=await import(ROOT_URI+'/presentation.js');if(!runtimeResourcesView(state).includes('Refresh runtime status'))throw Error('No explicit runtime refresh action');""")
