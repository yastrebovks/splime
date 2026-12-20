from .test_chat_ui2 import js


def test_vision_component_action_is_available_only_for_ready_installed_gguf_chat_weights():
    js(r'''const {canAddVision}=await import(ROOT_URI+'/model-import.js');
const valid={id:'exact-profile',origin:'imported',state:'ready',tasks:{chat:{}},components:[{role:'weights',format:'gguf'}]};
if(!canAddVision(valid))throw Error('Ready imported chat weights cannot add a vision component');
for(const patch of [{state:'needs_setup'},{tasks:{'image.generate':{}}},{components:[{role:'weights',format:'safetensors'}]},{components:[{role:'projector',format:'gguf'}]},{deleted:true}])if(canAddVision({...valid,...patch}))throw Error('Ineligible model offered a vision component');''')


def test_selected_profile_beyond_library_page_opens_its_own_vision_import_without_dispatch():
    js(r'''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');
globalThis.location={hash:'#library/models?scope=my&model=exact-outside-page'};globalThis.history={replaceState:(_,__,value)=>location.hash=value};globalThis.document={visibilityState:'hidden'};
const calls=[],model={id:'exact-outside-page',title:'Readable Q8 model',origin:'imported',state:'ready',tasks:{chat:{}},components:[{role:'weights',format:'gguf'}]},w=new TaskWorkspace({call:async(path,o)=>{calls.push([path,o]);return [];}},{owner:()=>1,owns:()=>true,route:()=> 'models',render:()=>{}});w.catalog={profiles:[],selected_profile:model};w.preferences={};
await w.action('add-vision',model.id);if(w.imports.visionSource?.id!==model.id||!w.imports.open||!location.hash.includes('add=vision')||calls.some(([,o])=>o?.method==='POST'))throw Error('Opening source preview selected another model or started work');
const html=w.models();if(!html.includes('Add vision component')||!html.includes('Readable Q8 model')||!html.includes('Choose vision component file')||html.includes('Choose model file')||html.includes('name="path"')||!html.includes('original profile, chats and settings are kept'))throw Error('Vision import requires weights/path again or hides preserved source');w.retire();''')


def test_explicit_projector_upload_is_not_a_weights_review_and_preview_uses_only_the_owned_handle():
    js(r'''const {ModelImportScreen}=await import(ROOT_URI+'/model-import.js');
const calls=[],raw=new Uint8Array(64);raw.set(new TextEncoder().encode('GGUF'));const file=new Blob([raw]);Object.assign(file,{name:'matching-mmproj.gguf',lastModified:99});
const uploaded={id:'p-upload',purpose:'projector',state:'uploaded',bytes:64,completed_bytes:64,metadata:{architecture:'clip'}},review={id:'vision-review',digest:'digest',license:'Apache-2.0',total_bytes:64,reused_bytes:100000,files:[{kind:'cached_component',role:'weights',filename:'existing-q8.gguf',bytes:100000},{kind:'local_file',role:'projector',filename:'matching-mmproj.gguf',bytes:64}]};let finished=false;
const client={isSessionLoss:()=>false,call:async(path,o={})=>{calls.push([path,o]);if(path==='/local-ai/imports/uploads'){if(o.body.purpose!=='projector'||o.body.task)throw Error('Projector masqueraded as weights or task upload');return {id:'p-upload',purpose:'projector',state:'uploading',bytes:64,completed_bytes:0};}if(path.includes('/chunks?'))return {id:'p-upload',purpose:'projector',state:'uploading',bytes:64,completed_bytes:64};if(path.endsWith('/finish')){finished=true;throw Error('Lost metadata finish response');}if(path==='/local-ai/imports/uploads/p-upload')return finished?uploaded:{id:'p-upload',purpose:'projector',state:'uploading',bytes:64,completed_bytes:64};if(path==='/local-ai/imports/preview')return review;throw Error(path);}};
const s=new ModelImportScreen(client,{owner:()=>1,owns:()=>true,render:()=>{}});s.visionSourceFor({id:'exact-source',title:'Q8 original',origin:'imported',state:'ready',tasks:{chat:{}},components:[{role:'weights',format:'gguf'}]});await s.upload(file);
if(s.review||s.uploadState!==uploaded||s.uploadStage.includes('review before importing')||calls.some(([p])=>p.endsWith('/cancel')))throw Error('Projector became a standalone weights review or accepted transfer was cancelled');
await s.preview();const body=calls.find(([p])=>p==='/local-ai/imports/preview')[1].body;
if(body.existing_profile_id!=='exact-source'||body.projector_upload_id!=='p-upload'||body.upload_id||body.path||body.projector_path||s.review!==review)throw Error('Preview did not bind the exact installed weights and explicit projector');
const html=s.page();if(!html.includes('verified files reused')||!html.includes('Reused verified component')||!html.includes('Create separate vision model')||!html.includes('matching-mmproj.gguf'))throw Error('Separate variant review hides reuse or confirmation');
await s.upload(file);if(calls.filter(([p])=>p==='/local-ai/imports/uploads').length!==1)throw Error('Rechoosing the same ready projector started another upload');''')


def test_vision_manual_path_preview_requires_explicit_component_and_preserves_standard_confirmation():
    js(r'''const {ModelImportScreen}=await import(ROOT_URI+'/model-import.js');const calls=[],review={id:'r',digest:'d',license:'Apache-2.0',files:[{filename:'weights.gguf'}],total_bytes:32,reused_bytes:1024};const s=new ModelImportScreen({call:async(path,o)=>{calls.push([path,o]);if(path.endsWith('/preview'))return review;if(path==='/local-ai/imports'&&o)return {id:'new-import',operation_id:o.body.operation_id,name:o.body.name,state:'copying',completed_bytes:0,total_bytes:32};return [];}},{owner:()=>1,owns:()=>true,render:()=>{}});
s.visionSourceFor({id:'source',title:'Existing',origin:'imported',state:'ready',tasks:{chat:{}},components:[{role:'weights',format:'gguf'}]});await s.preview();if(calls.length||!s.error.includes('Choose the matching'))throw Error('Missing projector started preview');
await s.action('manual');s.input({dataset:{importField:'projector_path'},value:'/chosen/mmproj.gguf'});s.draft.template='Explicit Jinja';await s.preview();const sent=calls[0][1].body;if(sent.projector_path!=='/chosen/mmproj.gguf'||sent.existing_profile_id!=='source'||sent.path||sent.template!=='Explicit Jinja')throw Error('Manual source or template was changed');
s.draft.placement='host';s.draft.host_confirmed=true;await s.create();const creates=calls.filter(([p,o])=>p==='/local-ai/imports'&&o?.method==='POST');if(creates.length!==1||creates[0][1].body.preview_id!=='r'||creates[0][1].body.preview_digest!=='d'||!creates[0][1].body.consent||!creates[0][1].body.confirmations.includes('host_not_isolated')||s.job?.id!=='new-import')throw Error('Vision variant bypassed existing explicit import confirmation');''')


def test_vision_upload_restore_is_scoped_to_installation_and_exact_base_profile():
    js(r'''const {ModelImportScreen}=await import(ROOT_URI+'/model-import.js');const store=new Map();globalThis.sessionStorage={getItem:key=>store.get(key)||null,setItem:(key,value)=>store.set(key,value)};
const model={id:'source-a',title:'Source A',origin:'imported',state:'ready',tasks:{chat:{}},components:[{role:'weights',format:'gguf'}]},calls=[],client={session:{installation_id:'home'},call:async path=>{calls.push(path);if(path==='/local-ai/imports/uploads/projector')return {id:'projector',purpose:'projector',state:'uploaded',bytes:64,completed_bytes:64,metadata:{}};return [];}},hooks={owner:()=>1,owns:()=>true,render:()=>{}};
const normal=new ModelImportScreen(client,hooks);normal.uploadId='weights';normal.selectedFile={name:'weights.gguf',bytes:100};normal.remember();
const one=new ModelImportScreen(client,hooks);one.visionSourceFor(model);one.uploadId='projector';one.selectedFile={name:'mmproj.gguf',bytes:64};one.remember();
const reload=new ModelImportScreen(client,hooks);reload.visionSourceFor(model);await reload.enter();if(reload.uploadId!=='projector'||reload.selectedFile.name!=='mmproj.gguf'||reload.uploadState?.purpose!=='projector'||calls.some(path=>path.endsWith('/finish')))throw Error('Reload lost projector or replayed finish');
const other=new ModelImportScreen(client,hooks);other.visionSourceFor({...model,id:'source-b'});other.restore();if(other.uploadId)throw Error('Projector upload crossed base model scope');
reload.ordinarySource();reload.restore();if(reload.uploadId!=='weights'||reload.visionSource)throw Error('Vision flow overwrote ordinary model upload');''')


def test_model_details_exposes_vision_action_with_the_exact_source_identity():
    js(r'''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');globalThis.location={hash:'#library/models?model=base'};
const s=new TaskWorkspace({},{}),m={id:'base',title:'Original Q8',origin:'imported',state:'ready',tasks:{chat:{}},publisher:'Publisher',revision:'revision',engine:{id:'llama.cpp',min_release:'pinned'},placement:{host:{metal:true}},languages:['en'],good_for:[],limitations:[],components:[{role:'weights',name:'base.gguf',format:'gguf',bytes:1024,sha256:'a'.repeat(64)}],license_details:{summary:'License',url:'https://example.test/license'}};
let html=s.modelDetail(m);if(!html.includes('data-tm="add-vision" data-id="base"')||!html.includes('Add vision component'))throw Error('Selected model details hide the ordinary vision component action');m.files=m.components;m.components=null;html=s.modelDetail(m);if(!html.includes('data-tm="add-vision" data-id="base"')||!html.includes('Files</h3>'))throw Error('Legacy model details cannot render their vision action');m.state='needs_setup';html=s.modelDetail(m);if(html.includes('data-tm="add-vision"'))throw Error('Unverified model offered an incompatible component flow');''')


def test_deep_link_reopens_the_selected_vision_source_without_posting_or_selecting_another_model():
    js(r'''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');globalThis.location={hash:'#library/models?scope=my&model=exact-source&add=vision'};globalThis.document={visibilityState:'hidden'};globalThis.history={replaceState:(_,__,value)=>location.hash=value};
const model={id:'exact-source',title:'Saved Q8',origin:'imported',state:'ready',tasks:{chat:{}},components:[{role:'weights',format:'gguf'}]},calls=[],w=new TaskWorkspace({isSessionLoss:()=>false,call:async(path,o)=>{calls.push([path,o]);if(path.startsWith('/local-ai/catalog?'))return {profiles:[],selected_profile:model};if(path==='/experience/preferences')return {};return [];}},{owner:()=>1,owns:()=>true,route:()=> 'models',render:()=>{}});
await w.enter('models');if(w.error||!w.imports.open||w.imports.visionSource?.id!=='exact-source'||calls.some(([,o])=>o?.method==='POST'))throw Error('Deep link lost the exact source, used another page entry, or dispatched a model operation');w.retire();''')


def test_legacy_imported_weights_without_components_keep_the_ordinary_vision_path():
    js(r'''const {canAddVision,ModelImportScreen}=await import(ROOT_URI+'/model-import.js');const base={id:'legacy-source',title:'Legacy imported Q8',origin:'imported',state:'ready',tasks:{chat:{}},components:null,files:[{name:'weights.gguf',format:'gguf',bytes:1024,sha256:'a'.repeat(64)}]};
if(!canAddVision(base)||!canAddVision({...base,files:[{name:'weights.gguf'}]}))throw Error('Legacy installed weight manifest hides vision component action');
for(const files of [[{name:'mmproj.gguf',format:'gguf'}],[{name:'vision-projector.gguf',format:'gguf'}],[{name:'weights.gguf',format:'gguf'},{name:'other.onnx',format:'onnx'}]])if(canAddVision({...base,files}))throw Error('Legacy projector or mixed-format files were treated as verified chat weights');
const s=new ModelImportScreen({},{});if(!s.visionSourceFor(base)||s.visionSource.id!=='legacy-source'||s.draft.kind!=='vision')throw Error('Legacy source cannot open the ordinary vision import');''')


def test_leaving_during_vision_review_does_not_attach_late_review_or_leave_busy_lock():
    js(r'''const {ModelImportScreen}=await import(ROOT_URI+'/model-import.js');let resolve,owns=true;const client={call:async()=>await new Promise(done=>resolve=done)},s=new ModelImportScreen(client,{owner:()=>1,owns:()=>owns,render:()=>{}});s.visionSourceFor({id:'source',title:'Original',origin:'imported',state:'ready',tasks:{chat:{}},files:[{name:'weights.gguf',format:'gguf'}]});s.manualPath=true;s.draft.projector_path='/chosen/mmproj.gguf';
const pending=s.preview();await Promise.resolve();owns=false;resolve({id:'late-review',files:[{filename:'weights.gguf'}]});await pending;if(s.busy||s.review)throw Error('Late vision review became current or left a permanent busy lock');''')


def test_ready_catalog_gguf_details_offer_an_explicit_separate_vision_variant_without_an_import_origin_gate():
    js(r'''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');const {ModelImportScreen,canAddVision}=await import(ROOT_URI+'/model-import.js');globalThis.location={hash:'#library/models?model=catalog-gguf'};
const model={id:'catalog-gguf',title:'Installed catalog GGUF',origin:'catalog',state:'ready',tasks:{chat:{}},publisher:'Publisher',revision:'catalog-revision',engine:{id:'llama.cpp',min_release:'pinned'},placement:{host:{metal:true}},languages:['en'],good_for:[],limitations:[],components:[{role:'weights',name:'catalog.gguf',format:'gguf',bytes:1024,sha256:'a'.repeat(64)}],license_details:{summary:'License',url:'https://example.test/license'}};
const w=new TaskWorkspace({},{}),html=w.modelDetail(model);if(!canAddVision(model)||!html.includes('data-tm="add-vision" data-id="catalog-gguf"'))throw Error('Catalog origin hides the ordinary vision action for installed GGUF weights');
const calls=[],s=new ModelImportScreen({call:async(path,options)=>{calls.push([path,options]);return {id:'review',digest:'digest',license:'Apache-2.0',files:[{filename:'catalog.gguf'}]};}},{owner:()=>1,owns:()=>true,render:()=>{}});if(!s.visionSourceFor(model))throw Error('Catalog source cannot enter the separate variant flow');s.manualPath=true;s.draft.projector_path='/chosen/mmproj.gguf';await s.preview();
if(calls.length!==1||calls[0][0]!=='/local-ai/imports/preview'||calls[0][1].body.existing_profile_id!=='catalog-gguf'||calls[0][1].body.projector_path!=='/chosen/mmproj.gguf'||model.origin!=='catalog'||model.revision!=='catalog-revision')throw Error('Catalog source was replaced, mutated or silently imported');
const other={...model,id:'non-gguf',engine:{id:'transformers'},components:[{role:'weights',name:'model.safetensors',format:'safetensors',bytes:1024}]};if(canAddVision(other)||w.modelDetail(other).includes('data-tm="add-vision"'))throw Error('Non-GGUF catalog weights offered an incompatible vision-component flow');''')


def test_gguf_weights_require_the_llama_cpp_reuse_contract_and_keep_legacy_engine_default():
    js(r'''const {canAddVision,ModelImportScreen}=await import(ROOT_URI+'/model-import.js');const model={id:'other-engine-gguf',title:'Installed GGUF with another engine',origin:'catalog',state:'ready',tasks:{chat:{}},engine:{id:'other-engine'},components:[{role:'weights',name:'weights.gguf',format:'gguf'}]};
if(canAddVision(model)||new ModelImportScreen({},{}).visionSourceFor(model))throw Error('Ready GGUF from another engine offered incompatible llama.cpp vision reuse');
if(!canAddVision({...model,engine:{id:'llama.cpp'}})||!canAddVision({...model,engine:undefined}))throw Error('Explicit llama.cpp or legacy absent-engine weights lost the supported reuse path');''')


def test_completed_import_buttons_and_back_leave_add_mode_without_losing_library_or_consumer_context():
    js(r'''import fs from 'node:fs';const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');
const source=fs.readFileSync(new URL(ROOT_URI+'/app.js'),'utf8'),AsyncFunction=Object.getPrototypeOf(async function(){}).constructor;
const nativeClick=new AsyncFunction('ev','taskWorkspace','nativeModels','route',source.slice(source.indexOf(' const nativeModelAction='),source.indexOf(' const registryAction=')));
const taskClick=new AsyncFunction('ev','taskWorkspace',source.slice(source.indexOf(' const taskAction=ev.target.closest'),source.indexOf(' const removeFunctionMedia=')));
globalThis.document={visibilityState:'hidden'};globalThis.history={replaceState:(_,__,hash)=>location.hash=hash};
const base={id:'original',title:'Original Q8',state:'ready',tasks:{chat:{}},components:[{role:'weights',format:'gguf'}]},imported={...base,id:'new-import',title:'New vision variant'};
function button(html,label){const tag=[...html.matchAll(/<button\b([^>]*)>([^<]*)<\/button>/g)].find(m=>m[2]===label);if(!tag)throw Error('Missing ordinary action '+label);return {dataset:Object.fromEntries([...tag[1].matchAll(/data-([\w-]+)="([^"]*)"/g)].map(m=>[m[1].replace(/-([a-z])/g,(_,c)=>c.toUpperCase()),m[2]]))};}
for(const scope of ['my','discover'])for(const vision of [false,true])for(const consumer of ['', 'studio', 'chat'])for(const label of ['Open imported model',consumer?'Prepare and use selected model':'View in My models','Back to models']){
 const initial=new URLSearchParams({scope,model:base.id,add:vision?'vision':'local',q:'old search',view:'list',page:'4',filter_task:'vision.describe',task:consumer==='chat'?'chat':'vision.describe',return:consumer==='chat'?'chat/exact-draft':'studio/vision.describe',model_draft:'exact-draft'});if(consumer)initial.set('consumer',consumer);globalThis.location={hash:'#library/models?'+initial};
 const calls=[],w=new TaskWorkspace({isSessionLoss:()=>false,call:async(path,options)=>{calls.push([path,options]);if(path.startsWith('/local-ai/catalog?')){const selected=new URL(path,'https://personal.test').searchParams.get('model')===imported.id?imported:base;return {scope:'all',profiles:[],selected_profile:selected};}return path==='/experience/preferences'?{}:[];}},{owner:()=>1,owns:()=>true,route:()=> 'models',render:()=>{}});
 if(vision)w.imports.visionSourceFor(base);else w.imports.open=true;
 w.imports.job={name:'New variant',state:'ready',completed_bytes:64,total_bytes:64,profile:{id:imported.id,kind:'chat',license:'Apache-2.0'}};w.catalog={scope:'all',profiles:[],selected_profile:base};w.preferences={};w.query='old search';w.modelDetail=model=>'<p>Exact details '+model.id+'</p>';
 const target=button(w.imports.page(),label),ev={target:{closest:()=>target},preventDefault:()=>{}};
 if(target.dataset.tm)await taskClick(ev,w);else await nativeClick(ev,w,{action:()=>{throw Error('Task import delegated to retired native screen');}},()=> 'models');
 const params=new URLSearchParams(location.hash.split('?')[1]);if(params.has('add')||w.imports.open)throw Error(label+' kept the add/import mode');
 for(const key of ['scope','view','page','filter_task','consumer','task','return','model_draft'])if(params.get(key)!==initial.get(key))throw Error(label+' lost exact context '+key);
 if(params.get('model')!==(label==='Back to models'?base.id:imported.id)||params.has('q')!==(label==='Back to models'))throw Error(label+' selected another model or retained a stale completed-import search');
 await w.enter('models');if(w.imports.open||w.error||!w.models().includes('Exact details '+params.get('model'))||calls.some(([,o])=>o?.method==='POST'))throw Error(label+' reopened vision/import UI on entry, lost the exact profile or dispatched work');w.retire();
}
let legacy=null;await nativeClick({target:{closest:()=>({dataset:{nativeModel:'select',nativeModelId:'legacy-id'}})},preventDefault:()=>{}},{handles:()=>false},{action:async(...args)=>legacy=args},()=> 'models');if(legacy?.join()!=='select,legacy-id')throw Error('Legacy advanced model navigation changed');''')


def test_cached_candidate_review_does_not_claim_verified_files_and_zero_transfer_progress_is_valid():
    js(r'''const {ModelImportScreen}=await import(ROOT_URI+'/model-import.js');const s=new ModelImportScreen({},{});
s.visionSource={id:'text-base',name:'Existing text base'};s.draft.kind='vision';s.visionChoice='candidate';s.visionRecommendations={recommendations:[{id:'candidate',title:'Exact cached component',license:'Apache-2.0',new_bytes:0,reused_bytes:0,cached_candidate_bytes:512,requires_verification:true,available_profile_id:null,evidence:['Exact bundled pair']}]};let suggestions=s.visionFields();if(!suggestions.includes('Cached · needs verification')||!suggestions.includes('cached · will be verified before setup')||suggestions.includes('0 B download')||suggestions.includes('Open installed vision model'))throw Error('Raw cache discovery claims a download or installed image support');s.review={id:'review',digest:'digest',notice:'Review exact source',license:'Apache-2.0',risk_tier:'A',total_bytes:0,reused_bytes:1024,cached_candidate_bytes:512,files:[{kind:'cached_component',role:'weights',filename:'weights.gguf',bytes:1024},{kind:'cached_component',role:'projector',filename:'mmproj.gguf',bytes:512,requires_verification:true}]};
let html=s.page();if(!html.includes('verified files reused')||!html.includes('already cached; these files will be checked before setup')||!html.includes('Cached component · will be verified before setup')||!html.includes('import stops without downloading replacements')||html.includes('verified installed weights'))throw Error('Unverified cached projector was presented as verified installed data');
const row=html.split('<li>projector')[1]?.split('</li>')[0];if(!row||row.includes('Reused verified component'))throw Error('Raw candidate claimed verified reuse');
s.job={id:'job',name:'Candidate',state:'copying',total_bytes:0,completed_bytes:0};html=s.page();let progress=html.match(/<progress[^>]*>/)?.[0];if(!progress||/max=|value=/.test(progress))throw Error('Zero-byte transfer is not indeterminate');
s.job.verification_total_bytes=512;s.job.verified_bytes=128;html=s.page();progress=html.match(/<progress[^>]*>/)?.[0];if(!progress.includes('max="512"')||!progress.includes('value="128"'))throw Error('Worker verification progress is hidden or has zero maximum');''')
