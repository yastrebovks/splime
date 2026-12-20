from .test_chat_ui2 import js


def test_setup_failure_and_stage_are_visible_for_saved_legacy_jobs():
    js('''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');
const s=new TaskWorkspace({},{});const html=s.setupPanel({id:'qwen',setup:{id:'old',state:'failed',error:'The model source could not be found by DNS.',error_code:'source_dns_failed',error_phase:'Downloading model files',source_host:'huggingface.co',end_confirmed:true}});
if(!html.includes('role="alert"')||!html.includes('found by DNS')||!html.includes('Retry setup')||!html.includes('source_dns_failed')||!html.includes('huggingface.co'))throw Error('Saved setup failure hidden');
const progress=s.setupPanel({id:'qwen',setup:{id:'active',state:'downloading',phase:'Downloading model files',downloaded_bytes:50,download_total_bytes:100,transfer_bytes_per_second:20,transfer_eta_seconds:2.5,end_confirmed:false}});
if(!progress.includes('50%')||!progress.includes('20 B/s')||!progress.includes('remaining')||!progress.includes('Stop setup'))throw Error('Accepted setup progress missing');''')


def test_lost_install_response_is_reconciled_once_and_survives_reload():
    js('''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');
globalThis.location={hash:'#library/models'};globalThis.history={replaceState(_a,_b,url){location.hash=url;}};globalThis.document={visibilityState:'hidden'};
const stored=new Map();globalThis.sessionStorage={getItem:k=>stored.get(k),setItem:(k,v)=>stored.set(k,v)};
let posts=0,reads=0,renders=0,saved;const owner={};
const client={session:{installation_id:'installation',project_id:'project'},isSessionLoss:()=>false,call:async(path,options)=>{if(path.endsWith('/install')){posts++;saved=options.body;throw Error('response lost');}if(path.startsWith('/local-ai/setup-operations/')){reads++;return {id:'accepted',operation_id:saved.operation_id,profile_id:'model',state:'downloading',phase:'Downloading model files',end_confirmed:false};}throw Error('Unexpected '+path);}};
const h={owner:()=>owner,owns:()=>true,route:()=> 'models',render:()=>{renders++;}};
const s=new TaskWorkspace(client,h);s.catalog={digest:'catalog',profiles:[]};s.wizard={profile:{id:'model'},placement:'host',host:true,scope:false};
await s.action('install');await s.action('install');
if(posts!==1||reads!==1||s.wizard||!s.setupPanel({id:'model'}).includes('Downloading model files'))throw Error('Lost response was not reconciled or double click duplicated installation');
const reloaded=new TaskWorkspace(client,h);reloaded.restoreSetups();await reloaded.pollSetups();
if(posts!==1||reads!==2||!reloaded.setupPanel({id:'model'}).includes('Accepted setup'))throw Error('Reload replayed setup or lost receipt');
await reloaded.action('setup','model');if(posts!==1||reloaded.wizard)throw Error('Active setup offered duplicate wizard');
if(!renders)throw Error('No immediate setup state rendered');''')


def test_unconfirmed_setup_does_not_claim_success_or_retry_automatically():
    js('''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');
globalThis.document={visibilityState:'hidden'};let posts=0,reads=0;
const client={isSessionLoss:()=>false,call:async(path,options)=>{if(options?.method==='POST'){posts++;throw Error('lost');}reads++;const e=new Error('missing');e.status=404;throw e;}};
const s=new TaskWorkspace(client,{render:()=>{},owner:()=>({}),owns:()=>true,route:()=> 'models'});const receipt={profile:'model',operation_id:'saved',body:{operation_id:'saved'}};s.setupReceipts.set('model',receipt);await s.sendSetup(receipt);
const html=s.setupPanel({id:'model'});if(!html.includes('No accepted setup')||!html.includes('Send saved setup request')||html.includes('Accepted setup'))throw Error('Unknown acceptance was shown as success');
await s.pollSetups();if(posts!==1||reads!==1)throw Error('Unknown acceptance was retried automatically');
await s.action('setup-resend','model');if(posts!==2||reads!==3)throw Error('Explicit resend did not check status before idempotent retry');''')
