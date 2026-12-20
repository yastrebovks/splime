"""UI protocol races with controlled transport; real HTTP evidence is separate."""
from .test_chat_ui2 import js


def test_binary_upload_recovers_lost_finish_without_cancel_or_reupload():
    js('''const {ModelImportScreen}=await import(ROOT_URI+'/model-import.js');
const calls=[],owner={},raw=new Uint8Array(2*1024*1024);raw.set(new TextEncoder().encode('GGUF'));
const file=new Blob([raw]);Object.assign(file,{name:'chosen.gguf',lastModified:123});
let uploaded=false,finished=false;const review={id:'review',digest:'digest',license:'Unknown',files:[{path:'/managed/input.gguf',filename:'input.gguf',uploaded_filename:'chosen.gguf'}]};
const client={isSessionLoss:()=>false,call:async(p,o={})=>{calls.push([p,o]);if(p==='/local-ai/imports/uploads')return {id:'up',completed_bytes:0,max_chunk_bytes:33554432};if(p.includes('/chunks?')){if(!(o.raw instanceof Blob)||o.method!=='PUT'||o.body||o.raw.size!==raw.length||o.sha256.length!==64)throw Error('Not bounded binary');uploaded=true;return {id:'up',bytes:raw.length,completed_bytes:raw.length,state:'uploading'};}if(p.endsWith('/finish')){finished=true;throw Error('Lost finish response');}if(p==='/local-ai/imports/uploads/up')return {id:'up',bytes:raw.length,completed_bytes:uploaded?raw.length:0,state:finished?'uploaded':'uploading',...(finished?{review}:{})};throw Error(p);}};
const s=new ModelImportScreen(client,{owner:()=>owner,owns:()=>true,render:()=>{}});await s.upload(file);
if(s.review!==review||s.busy||calls.some(([p])=>p.endsWith('/cancel'))||calls.filter(([p])=>p.includes('/chunks?')).length!==1)throw Error('Finish loss restarted or cancelled accepted bytes');
const html=s.page();if(!html.includes('chosen.gguf')||html.includes('name="path"')||html.includes('fakepath')||!html.includes('File received'))throw Error('Picker requires a manual path');''')


def test_reload_recovers_saved_upload_by_installation_and_reads_without_replay():
    js('''const {ModelImportScreen}=await import(ROOT_URI+'/model-import.js');const values=new Map();globalThis.sessionStorage={getItem:k=>values.get(k),setItem:(k,v)=>values.set(k,v)};
const owner={},calls=[],review={id:'r',digest:'d',files:[{filename:'received.gguf'}],license:'Unknown'},client={session:{installation_id:'home-a'},isSessionLoss:()=>false,call:async(p)=>{calls.push(p);if(p==='/local-ai/imports'||p.endsWith('/contracts'))return [];if(p.endsWith('/up'))return {id:'up',state:'uploaded',bytes:32,completed_bytes:32,review};throw Error(p);}};
const first=new ModelImportScreen(client,{owner:()=>owner,owns:()=>true,render:()=>{}});first.uploadId='up';first.selectedFile={name:'source.gguf',bytes:32,modified:1};first.remember();
const restored=new ModelImportScreen(client,first.h);restored.open=true;await restored.enter();if(restored.review!==review||!restored.page().includes('source.gguf')||calls.some(p=>p.includes('finish')||p.includes('chunks')))throw Error('Reload replayed upload or lost review');
const other=new ModelImportScreen({...client,session:{installation_id:'home-b'}},first.h);other.restore();if(other.uploadId)throw Error('Upload crossed installations');''')


def test_hf_analysis_pins_selected_variant_and_does_not_download_weights():
    js('''const {ModelImportScreen}=await import(ROOT_URI+'/model-import.js');const owner={},calls=[];
const discovery={repo:'owner/repo',revision:'a'.repeat(40),metadata:{title:'Model',license:null,architecture:null},notice:'Pinned',selected_variant_id:'q4',variants:[{id:'q4',title:'Q4',can_preview:true,files:[{filename:'q4.gguf',bytes:32}],total_bytes:32,new_bytes:32,reused_bytes:0,issues:[],pinned_source:{repo:'owner/repo',revision:'a'.repeat(40),filename:'q4.gguf'}},{id:'q8',title:'Q8',can_preview:true,files:[],issues:[],pinned_source:{repo:'owner/repo',revision:'a'.repeat(40),filenames:['q8-00001-of-00002.gguf','q8-00002-of-00002.gguf']}}]};
const s=new ModelImportScreen({call:async(p,o)=>{calls.push([p,o.body]);return p.endsWith('analyze')?discovery:{id:'review',files:[{filename:'q8-00001-of-00002.gguf'}],license:'Unknown'};}},{owner:()=>owner,owns:()=>true,render:()=>{}});s.draft.kind='hf';s.draft.repo='https://huggingface.co/owner/repo';await s.preview();
if(calls.length!==1||!calls[0][0].endsWith('/analyze')||s.draft.variant!=='q4'||s.review)throw Error('Analysis started transfer or skipped variant');
s.input({dataset:{importField:'variant'},value:'q8'});await s.preview();const sent=calls[1][1];if(sent.revision!==discovery.revision||sent.filenames.length!==2||sent.filename)throw Error('Explicit shard variant lost pin or downloaded unrelated variant');
if(s.page().includes('Exact commit (40'))throw Error('Manual SHA required');''')


def test_lost_import_acceptance_is_reconciled_before_another_create():
    js('''const {ModelImportScreen}=await import(ROOT_URI+'/model-import.js');const owner={},jobs=[];let creates=0;
const client={isSessionLoss:()=>false,call:async(p,o)=>{if(p==='/local-ai/imports'&&o?.method==='POST'){creates++;jobs.push({id:'accepted',operation_id:o.body.operation_id,name:'Chosen',state:'copying',completed_bytes:0,total_bytes:32});throw Error('Lost response');}if(p==='/local-ai/imports')return jobs;if(p.endsWith('/contracts'))return [];throw Error(p);}};
const s=new ModelImportScreen(client,{owner:()=>owner,owns:()=>true,render:()=>{}});s.open=true;s.review={id:'r',digest:'d',files:[{filename:'m.gguf'}]};s.draft.name='Chosen';await s.create();if(creates!==1||s.job?.id!=='accepted'||s.review||s.error)throw Error('Lost acceptance not reconciled');''')


def test_cancel_during_lost_start_does_not_reselect_late_upload():
    js('''const {ModelImportScreen}=await import(ROOT_URI+'/model-import.js');const owner={},calls=[];let release;
const file=new Blob([new Uint8Array(64)]);Object.assign(file,{name:'m.gguf',lastModified:1});
const s=new ModelImportScreen({call:async(p,o)=>{calls.push(p);if(p==='/local-ai/imports/uploads')return new Promise(resolve=>{release=resolve});if(p.includes('?operation_id='))return [];if(p.endsWith('/cancel'))return {state:'cancelled'};throw Error('Unexpected '+p);}},{owner:()=>owner,owns:()=>true,render:()=>{}});
const pending=s.upload(file);await Promise.resolve();await s.action('upload-cancel');release({id:'late',completed_bytes:0});await pending;
if(s.uploadId||s.selectedFile||s.busy||calls.some(p=>p.includes('/chunks'))||!calls.includes('/local-ai/imports/uploads/late/cancel'))throw Error('Late start restored cancelled source');''')


def test_leaving_screen_preserves_receipt_and_does_not_leave_busy_lock():
    js('''const {ModelImportScreen}=await import(ROOT_URI+'/model-import.js');const owner={};let owns=true,release;const file=new Blob([new Uint8Array(64)]);Object.assign(file,{name:'m.gguf',lastModified:1});
const s=new ModelImportScreen({call:async(p)=>{if(p==='/local-ai/imports/uploads')return new Promise(resolve=>{release=resolve});throw Error('Unexpected request after route left');}},{owner:()=>owner,owns:()=>owns,render:()=>{}});
const pending=s.upload(file);await Promise.resolve();owns=false;release({id:'accepted',completed_bytes:0});await pending;if(s.busy||!s.uploadOperation)throw Error('Leaving lost operation receipt or kept busy lock');''')


def test_reopening_active_saved_import_starts_existing_visible_model_scheduler():
    js('''const {NativeModelScreen}=await import(ROOT_URI+'/native-models.js');const owner={};globalThis.document={visibilityState:'visible'};
const s=new NativeModelScreen({call:async(p)=>p==='/local-ai/imports'?[{id:'active',state:'copying',name:'Model'}]:[]},{owner:()=>owner,owns:()=>true,render:()=>{}});
await s.action('import-open');if(!s.timer||s.pollDelay()!==300)throw Error('Saved active import has no progress refresh');s.retire();''')


def test_new_hf_variant_keeps_its_review_when_an_old_import_is_polled():
    js('''const {ModelImportScreen}=await import(ROOT_URI+'/model-import.js');const owner={};
const old={id:'local-old',operation_id:'old-command',name:'Existing Q8',state:'ready',profile:{id:'old-profile',files:[{sha256:'old-weights'}]}};
const variant={id:'bf16',title:'Other BF16',quantization:'BF16',can_preview:true,total_bytes:64000,new_bytes:64000,reused_bytes:0,files:[{filename:'new-bf16.gguf',bytes:64000}],issues:[],warnings:[{code:'import_projector_not_selected',message:'Text chat only; projector was not selected.'}],pinned_source:{repo:'owner/repo',revision:'a'.repeat(40),filename:'new-bf16.gguf'}};
const review={id:'new-review',digest:'new-digest',files:[{filename:'new-bf16.gguf'}],license:'apache-2.0'};const creates=[];let newJob;
const client={isSessionLoss:()=>false,call:async(p,o)=>{if(p==='/local-ai/imports/preview'){if(o.body.filename!=='new-bf16.gguf')throw Error('Wrong weights');return review;}if(p==='/local-ai/imports'&&o?.method==='POST'){creates.push(o.body);newJob={id:'separate-import',operation_id:o.body.operation_id,name:o.body.name,state:'downloading',completed_bytes:0,total_bytes:64000};return newJob;}if(p==='/local-ai/imports')return [old,...(newJob?[newJob]:[])];if(p.endsWith('/contracts'))return [];throw Error(p);}};
const s=new ModelImportScreen(client,{owner:()=>owner,owns:()=>true,render:()=>{}});s.open=true;s.restored=true;s.draft.kind='hf';s.draft.repo='owner/repo';s.job=old;s.savedJobId=old.id;s.command={operation_id:'old-command'};s.jobs=[old];s.discovery={repo:'owner/repo',revision:'a'.repeat(40),metadata:{title:'Model'},variants:[variant]};
s.input({dataset:{importField:'variant'},value:'bf16'});await s.preview();await s.enter();
if(s.job||s.command||s.savedJobId||s.review!==review)throw Error('Polling restored old import over new variant review');
const html=s.page();if(!html.includes('Review download · 62.5 KiB')||!html.includes('Download as a new model')||!html.includes('Text chat only; projector was not selected.'))throw Error('New model download path is hidden or missing warning');
if(html.indexOf('data-import-review-download')>html.indexOf('<summary>Import options'))throw Error('Primary download action is buried below advanced options');
await s.create();if(creates.length!==1||creates[0].preview_id!=='new-review'||creates[0].operation_id==='old-command'||s.job.id===old.id||old.profile.files[0].sha256!=='old-weights')throw Error('New variant replaced the previous model or receipt');''')


def test_hf_blocking_variant_still_explains_why_download_cannot_be_reviewed():
    js('''const {ModelImportScreen}=await import(ROOT_URI+'/model-import.js');const s=new ModelImportScreen({},{});s.draft.kind='hf';s.draft.variant='missing';s.discovery={repo:'owner/repo',metadata:{},variants:[{id:'missing',title:'Incomplete shards',total_bytes:64,files:[],can_preview:false,issues:[{code:'import_shards_missing',message:'The complete matching shard set is required.'}],warnings:[]}]};
const html=s.page();if(!html.includes('The complete matching shard set is required.')||!html.includes('data-import-review-download disabled'))throw Error('Real safety blocker was bypassed');''')
