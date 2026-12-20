from .test_chat_ui2 import js


def test_comparison_keeps_selected_models_across_searches_and_refreshes_when_opened():
    js('''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');
globalThis.location={hash:'#library/models?q=second'};const owner={};let reads=0;
const profile=(id,title)=>({id,title,tasks:{'asr.transcribe':{}},fit:{capacity:{status:'Fits'},terms:{resident_bytes:100}},license:'MIT',languages:['en'],placement:{host:{cpu:true}},bytes:10,components:[]});
const first=profile('first','First selected model'),second=profile('second','Second selected model');
const s=new TaskWorkspace({call:async()=>{reads++;return {profiles:[{...first,title:'First current model'},second]};}},{owner:()=>owner,owns:()=>true,render:()=>{}});
s.catalog={profiles:[first]};s.input({dataset:{tmCompare:'first'},checked:true});
s.catalog={profiles:[second]};s.input({dataset:{tmCompare:'second'},checked:true});await s.action('compare');
const html=s.models();if(reads!==1||!html.includes('First current model')||!html.includes('Second selected model')||s.compared.length!==2)throw Error('Search removed a selected model from comparison or kept stale facts');
await s.action('compare');if(reads!==1)throw Error('Closing Compare performed an unnecessary read');''')


def test_model_detail_measures_each_task_explicitly_and_shows_actual_references():
    js('''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');globalThis.document={visibilityState:'hidden'};let sent;const calls=[];
const owner={},job={id:'accepted-measurement',state:'queued',end_confirmed:false},s=new TaskWorkspace({isSessionLoss:()=>false,call:async(path,options)=>{calls.push([path,options]);sent={path,body:options.body};return job; }},{route:()=> 'models',owner:()=>owner,owns:()=>true,render:()=>{}});s.enter=async()=>{};
const m={id:'flux',title:'Flux',display_name:'My image model',description:'Full original model purpose',source_identity:{repo:'owner/original',revision:'pinned-source',filename:'exact-weights.gguf'},state:'ready',publisher:'Publisher',tasks:{'image.edit':{},'image.generate':{}},revision:'fixed-revision',engine:{id:'stable-diffusion.cpp',min_release:'fixed'},placement:{host:{metal:true}},languages:['en'],good_for:[],limitations:[],components:[],license_details:{summary:'License',url:'https://example.test/license'},used_by:[{kind:'Function',title:'Approved creator',version:2,url:'#function/real',reason:'Approved task profile'}]};
let html=s.modelDetail(m);if(!html.includes('My image model')||!html.includes('Original name</dt><dd>Flux')||!html.includes('Full original model purpose')||!html.includes('owner/original')||!html.includes('exact-weights.gguf')||!html.includes('Supported tasks: Edit image, Create image'))throw Error('Rename hid original purpose, task scope or source identity');if(!html.includes('Measure Create image on this computer')||!html.includes('Measure Edit image on this computer')||!html.includes('Approved creator')||!html.includes('fixed-revision'))throw Error('Detail hid task choice, real use or identity');
await s.action('qualify-task','flux|image.generate');if(sent.body.task!=='image.generate'||sent.path!=='/local-ai/models/flux/qualify')throw Error('Generate qualification silently selected alphabetic Edit');if(calls.length!==1||typeof sent.body.operation_id!=='string'||s.measurementFor('flux','image.generate')!==job||s.measurementFor('flux','image.edit'))throw Error('Accepted task-specific receipt was lost or an extra measurement was started');s.retire();''')


def test_recognized_filter_can_be_removed_without_losing_query_or_sort():
    js('''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');globalThis.location={hash:'#library/models?q=ocr+russian&sort=size_asc'};
const s=new TaskWorkspace({},{owner:()=>({}),owns:()=>true,render:()=>{}});await s.action('facet-dismiss','language');const query=new URLSearchParams(location.hash.split('?')[1]);
if(query.get('q')!=='ocr russian'||query.get('ignore')!=='language'||query.get('sort')!=='size_asc')throw Error('Removing one recognized facet erased the search');''')


def test_palette_primary_opens_action_secondary_opens_details_and_all_tasks_remain():
    js('''const {CommandPalette}=await import(ROOT_URI+'/command-palette.js');const {matchLabels}=await import(ROOT_URI+'/search-labels.js');globalThis.location={hash:''};const s=new CommandPalette({});s.close=()=>{};
s.results=[{id:'rank',kind:'model_profile',url:'#library/models?model=rank',profile:{state:'ready',tasks:{'text.rerank':{}}}}];s.choose(0,false);if(location.hash!=='#studio/text.rerank')throw Error('Primary action failed');s.choose(0,true);if(location.hash!=='#library/models?model=rank')throw Error('Secondary action did not open details');
const label=matchLabels(['task:tts.speak','language:ru','task_names']);if(label!=='task Read aloud · language Russian · task keywords')throw Error('Technical match labels leaked into UI');''')


def test_vision_chat_continuation_stages_server_granted_image_and_editable_source():
    js('''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');const {ChatScreen}=await import(ROOT_URI+'/chat.js');let inserted,opened,calls=[];const owner={};
const chat=new ChatScreen({},{open:path=>{opened=path;}});chat.current={id:'conversation'};chat.message='Existing draft';
const s=new TaskWorkspace({call:async(path,options)=>{calls.push([path,options.body]);return {text:'Source: saved image task\\n\\nDescription',media:[{media_ref:'owner-granted-ref',filename:'original.png',media_type:'image/png'}]};},isSessionLoss:()=>false},{owner:()=>owner,owns:()=>true,render:()=>{},insert:(text,media)=>chat.stage(text,media)});
s.current={id:'saved-vision',task:'vision.describe',end_confirmed:true,result:{text:'Description'}};await s.action('chat');
if(calls.length!==1||calls[0][0]!=='/task-models/saved-vision/continue'||calls[0][1].task!=='chat'||chat.attachments[0].media_ref!=='owner-granted-ref'||!chat.message.startsWith('Existing draft\\n\\nSource:')||opened!=='chat/conversation')throw Error('Vision continuation lost its saved source or original image, or sent the draft');''')



def test_model_detail_route_requests_real_reference_projection():
    js('''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');globalThis.document={visibilityState:'hidden'};globalThis.location={hash:'#library/models?model=chosen'};
const owner={},calls=[];const s=new TaskWorkspace({call:async path=>{calls.push(path);return path.startsWith('/local-ai/catalog?')?{profiles:[]}:[];},isSessionLoss:()=>false},{owner:()=>owner,owns:()=>true,route:()=> 'models',render:()=>{}});
await s.enter('models');if(!calls.includes('/local-ai/catalog?model=chosen'))throw Error('Detail used catalog without selected references/shared component projection');s.retire();''')


def test_catalog_preserves_ungrouped_keys_and_uses_unique_keys_for_each_task():
    js('''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');globalThis.location={hash:'#library/models'};
const m={id:'shared',title:'Shared model',tasks:{chat:{},'vision.describe':{}},fit:{status:'Fits'},languages:['en'],license:'MIT',bytes:12};
const s=new TaskWorkspace({},{});s.catalog={profiles:[m]};s.preferences={model_group:'none'};
let html=s.models();if((html.match(/data-render-key="model-shared"/g)||[]).length!==1)throw Error('Ungrouped model identity changed');
s.preferences.model_group='task';html=s.models();const keys=[...html.matchAll(/data-render-key="([^"]+)"/g)].map(m=>m[1]);
if(keys.length!==2||new Set(keys).size!==2||!keys.includes('model-chat-shared')||!keys.includes('model-vision.describe-shared'))throw Error('Grouped shared model has duplicate or missing identities');''')


def test_hide_unfit_covers_host_and_docker_but_keeps_tight_and_unknown():
    js('''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');globalThis.location={hash:'#library/models'};
const model=(id,status,capacity)=>({id,title:id,tasks:{chat:{}},fit:{status,capacity:{status:capacity}},languages:['en'],license:'MIT',bytes:12});
const s=new TaskWorkspace({},{});s.preferences={hide_unfit:true};s.catalog={profiles:[model('host-fail',"Won't fit","Won't fit on this computer"),model('vm-fail',"Won't fit","Won't fit in this Docker VM"),model('tight','Tight','Fits in this Docker VM'),model('unknown','Unknown','Not assessed: Docker is unavailable')]};
const html=s.models();if(!html.includes('2 models hidden')||html.includes('data-id="host-fail"')||html.includes('data-id="vm-fail"')||!html.includes('data-id="tight"')||!html.includes('data-id="unknown"'))throw Error('Fit filter confuses placement, pressure or unknown capacity');''')
