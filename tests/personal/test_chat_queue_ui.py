from .test_chat_ui2 import js


def test_queue_cancel_is_always_visible_and_correlated_in_both_places():
    js('''const {queueDetails,stopControl}=await import(ROOT_URI+'/chat-queue.js');
const m={id:'message',role:'assistant',request_id:'request-a',state:'queued',queue_reason:'Waiting for 2 GiB RAM',wait_started_at:Date.now()/1000-20,queue_deadline_at:Date.now()/1000+1800};
const c={backend:'local',id:'chat',active:'request-a',messages:[m]},s={stopRequests:new Map(),queueCommands:new Map()};
const card=queueDetails(m,c,s),composer=stopControl(c,s);
for(const html of [card,composer])if(!html.includes('Cancel queued request')||!html.includes('data-request-id="request-a"'))throw Error('Queue cancellation lost accepted target');
if(card.includes('chat-message-actions')||!card.includes('Waiting for 2 GiB RAM')||!card.includes('Release time is not known'))throw Error('Hidden action or invented ETA');
m.state='loading';if(!stopControl(c,s).includes('Stop response'))throw Error('Loading incorrectly presented as queued');
c.active=null;m.state='cancelled';m.end_confirmed=true;if(stopControl(c,s)||!queueDetails(m,c,s).includes('Cancelled'))throw Error('Terminal request still cancellable');''')


def test_double_cancel_and_lost_ack_reconcile_without_claiming_terminal_or_erasing_draft():
    js('''const {ChatScreen}=await import(ROOT_URI+'/chat.js');globalThis.document={visibilityState:'hidden'};
const calls=[],c={id:'a',active:'req',messages:[{id:'m',request_id:'req',role:'assistant',state:'queued',content:'partial'}]};let reject;
const s=new ChatScreen({isSessionLoss:()=>false,call:async(p,o)=>{calls.push([p,o]);if(o)await new Promise((_,r)=>reject=r);return {...c,active:null,messages:[{...c.messages[0],state:'cancelled',end_confirmed:true}]};}},{owner:()=>1,owns:()=>true,route:()=> 'chat/a',render:()=>{}});
s.current=c;s.message='next unsent draft';s.attachments=[{media_ref:'private-image'}];s.schedule=()=>{};
const first=s.stopRequest(c,'req');await Promise.resolve();await s.stopRequest(c,'req');if(calls.length!==1||calls[0][1].body.request_id!=='req'||s.stopRequests.get('a:req')!=='sending')throw Error('Duplicate stop or wrong target');
reject({code:'connection_lost'});await first;if(s.stopRequests.get('a:req')!=='unconfirmed'||s.current.messages[0].state==='cancelled')throw Error('Lost acknowledgement became false success');
await s.stopRequest(c,'req',true);if(calls.filter(x=>x[1]).length!==1||s.stopRequests.has('a:req')||s.current.messages[0].state!=='cancelled'||s.message!=='next unsent draft'||s.attachments.length!==1)throw Error('Reconciliation repeated cancellation or lost input');s.retire();''')


def test_cancel_reply_from_old_chat_cannot_replace_new_chat_or_cancel_its_request():
    js('''const {ChatScreen}=await import(ROOT_URI+'/chat.js');globalThis.document={visibilityState:'hidden'};let done;const calls=[];
const old={id:'old',active:'old-request',messages:[]},fresh={id:'new',active:'new-request',messages:[]};
const s=new ChatScreen({call:async(p,o)=>{calls.push([p,o]);if(o)await new Promise(r=>done=r);return {...old,active:null,messages:[{request_id:'old-request',end_confirmed:true}]};}},{owner:()=>1,owns:()=>true,route:()=> 'chat/'+s.current.id,render:()=>{}});
s.current=old;s.schedule=()=>{};const pending=s.stopRequest(old,'old-request');await Promise.resolve();s.current=fresh;s.seq++;done();await pending;
if(s.current!==fresh||calls.some(([p,o])=>p.includes('/new'))||calls[0][1].body.request_id!=='old-request')throw Error('Late cancellation affected another conversation');s.retire();''')


def test_queue_action_retries_same_operation_after_lost_response():
    js('''const {ChatScreen}=await import(ROOT_URI+'/chat.js');globalThis.document={visibilityState:'hidden'};const calls=[];let fail=true;
const s=new ChatScreen({isSessionLoss:()=>false,call:async(p,o)=>{calls.push([p,o]);if(fail)throw {code:'connection_lost'};return {};}},{owner:()=>1,owns:()=>true,route:()=> 'chat/a',render:()=>{}});
const c={id:'a',active:'r',messages:[]};s.current=c;s.enter=async()=>{};s.message='kept';
await s.queueAction(c,'r','extend');fail=false;await s.queueAction(c,'r','extend');
if(calls.length!==2||calls[0][1].body.operation_id!==calls[1][1].body.operation_id||calls[1][1].body.request_id!=='r'||calls[1][1].body.seconds!==1800||s.message!=='kept')throw Error('Queue retry changed identity or input');s.retire();''')


def test_late_poll_does_not_overwrite_chat_after_navigation():
    js('''const {ChatScreen}=await import(ROOT_URI+'/chat.js');globalThis.document={visibilityState:'visible'};let callback,read;const s=new ChatScreen({call:async()=>await new Promise(r=>read=r)},{owner:()=>1,owns:()=>true,route:()=> 'chat/'+s.current.id,render:()=>{throw Error('Stale poll rendered');}});
const old={id:'old',active:'r',messages:[]},fresh={id:'fresh',active:null,messages:[]};s.current=old;const native=globalThis.setTimeout;globalThis.setTimeout=f=>{callback=f;return 1};s.schedule();globalThis.setTimeout=native;
const running=callback();await Promise.resolve();s.current=fresh;s.seq++;read({...old,active:null});await running;if(s.current!==fresh)throw Error('Old poll replaced newly selected chat');s.retire();''')


def test_memory_warning_and_hard_limit_have_distinct_actions():
    js('''const {queueDetails}=await import(ROOT_URI+'/chat-queue.js');const c={backend:'local',id:'c',active:'r'},s={stopRequests:new Map(),queueCommands:new Map()};const m={id:'m',request_id:'r',state:'queued',role:'assistant',memory_assessment:{memory_bytes:8*2**30,available_bytes:6*2**30,risk_required:true,hard_exceeded:[],memory_terms:{uncertainty_bytes:2*2**30},limits:{'Personal memory limit':12*2**30},message:'Soft uncertainty estimate'}};c.messages=[m];
let html=queueDetails(m,c,s);if(!html.includes('Try with memory warning')||!html.includes('Extend wait')||!html.includes('2.00 GiB'))throw Error('Soft decision or breakdown missing');
c.active=null;m.state='failed';m.end_confirmed=true;m.memory_assessment.hard_exceeded=['Personal memory limit'];html=queueDetails(m,c,s);if(html.includes('Try with memory warning')||html.includes('Wait for resources'))throw Error('Hard limit promised automatic progress');''')


def test_memory_review_reason_is_visible_without_opening_technical_details():
    js('''const {queueDetails}=await import(ROOT_URI+'/chat-queue.js');
const a={memory_bytes:5*2**30,available_bytes:26*2**30,risk_required:true,can_try:true,hard_exceeded:[],title:'Part of this model’s memory use is unknown',summary:'Recurrent state is unknown. More free memory alone will not complete this estimate.',message:'Technical assessment',memory_terms:{recurrent_bytes:null,uncertainty_bytes:2**30,kv_method:'internal recipe',context_tokens:8192}};
const m={id:'m',request_id:'r',role:'assistant',state:'queued',queue_reason:'Waiting for Technical assessment. Used by another model.',memory_assessment:a},c={backend:'local',id:'c',active:'r',messages:[m]};
const html=queueDetails(m,c,{stopRequests:new Map(),queueCommands:new Map()}),visible=html.slice(0,html.indexOf('<details>'));
for(const text of [a.title,a.summary,'chat-service-warning','Personal'])if(!visible.includes(text))throw Error('Hidden explanation '+text);
for(const text of ['Recurrent state','Unknown','Uncertainty reserve','Try with memory warning','Used by another model'])if(!html.includes(text))throw Error('Lost memory fact '+text);
for(const text of ['internal recipe','context tokens','kv method'])if(html.includes(text))throw Error('Internal fit metadata presented as memory');
a.title='<script>';a.summary='<img src=x onerror=alert(1)>';const safe=queueDetails(m,c,{stopRequests:new Map()});
if(safe.includes('<script>')||safe.includes('<img src=x'))throw Error('Assessment text was not escaped');''')


def test_resources_name_holders_and_memory_provenance_remain_distinct():
    js('''const {runtimeResourcesView}=await import(ROOT_URI+'/presentation.js');
const state={resources:{model_pool:{models:[{profile_id:'opaque-profile',profile_name:'Chosen Qwen Q8',state:'loaded',backend:'Metal',memory:{estimated_bytes:12*2**30,reserved_bytes:14*2**30,observed_bytes:9*2**30},unload_allowed:false,unload_reason:'Held by Agent review',holders:[{hard:true,message:'Agent: document review',url:'#tasks/agent'}]}]}}};
const html=runtimeResourcesView(state);
for(const text of ['Chosen Qwen Q8','14.00 GiB','12.00 GiB','9.00 GiB','Held by Agent review','Agent: document review','data-profile="opaque-profile"'])if(!html.includes(text))throw Error('Missing runtime fact '+text);
if(!/data-runtime-model-action="unload"[^>]*disabled/.test(html))throw Error('Held runtime offered ordinary unload');
state.resources.model_pool.models=[];if(!runtimeResourcesView(state).includes('There is no idle runtime to unload'))throw Error('No resident runtime still implied evictable memory');''')


def test_settings_can_save_waitable_configuration_without_irrelevant_limit_or_gpu_advice():
    js('''const {settingsPanel}=await import(ROOT_URI+'/chat-settings.js');
const settings={temperature:.2,top_p:.9,context_tokens:8192,max_tokens:128,run_on:'gpu',gpu_layers:41,stop:[]};
const c={id:'c',active:null,system_prompt:''},memory={blocked:true,waitable:true,risk_required:true,can_try:true,hard_exceeded:[],message:'Uncertain memory estimate',actions:['Wait for resources','Try with warning']},info={settings,defaults:settings,maximum_context:32768,plan:{memory_assessment:memory,gpu_ready:true}};
let html=settingsPanel(c,info);if(/data-chat="settings-save"[^>]*disabled/.test(html)||html.includes('Raise limit')||html.includes('Use GPU above')||!html.includes('next request'))throw Error('Temporary wait blocks saving settings or advises unrelated change');
memory.hard_exceeded=['Personal memory limit'];memory.waitable=false;memory.actions=['Review Personal limit'];html=settingsPanel(c,info);
if(!/data-chat="settings-save"[^>]*disabled/.test(html)||!html.includes('Review Personal limit'))throw Error('Hard limit no longer blocks an invalid saved configuration');''')


def test_changed_settings_offer_an_explicit_linked_attempt_and_unload_cause_is_readable():
    js('''const {queueDetails}=await import(ROOT_URI+'/chat-queue.js');const {runtimeResourcesView}=await import(ROOT_URI+'/presentation.js');
const m={id:'m',request_id:'cancelled-r',role:'assistant',state:'cancelled',end_confirmed:true,accepted_request:{conversation:{settings:{context_tokens:32768}}}},c={id:'c',active:null,backend:'local',settings:{context_tokens:8192},messages:[m]};
let html=queueDetails(m,c,{stopRequests:new Map(),queueCommands:new Map()});if(!html.includes('Retry with saved settings')||!html.includes('data-request-id="cancelled-r"'))throw Error('Changed configuration has no explicit new-attempt action');
c.settings={context_tokens:32768};if(queueDetails(m,c,{stopRequests:new Map()}).includes('Retry with saved settings'))throw Error('Unchanged configuration offered misleading action');
html=runtimeResourcesView({resources:{model_pool:{models:[{profile_id:'old',profile_name:'Old model',state:'unloaded',last_unload:{reason:'resource_reclamation',initiator:{kind:'model',profile_id:'new'}}},{profile_id:'new',profile_name:'Chosen Q8',state:'loaded',slots:[]}]}}});
if(html.includes('[object Object]')||!html.includes('Freed resources for another request')||!html.includes('Chosen Q8'))throw Error('Unload cause replaced by raw object or guess');''')


def test_context_failure_offers_reviewed_settings_in_message_and_details_without_memory_queue():
    js('''const {messageView,informationPanel}=await import(ROOT_URI+'/chat-message-view.js');
const m={id:'m',request_id:'r',role:'assistant',state:'failed',end_confirmed:true,error_code:'chat_context_full',error:'The last input does not fit.',content:'',queue_actions:[],accepted_request:{conversation:{settings:{context_tokens:4096,max_tokens:1365,run_on:'auto'}}}},
c={id:'c',backend:'local',active:null,settings:{context_tokens:8192,max_tokens:1365,run_on:'auto'},messages:[m]},
s={markdown:()=>'',stopRequests:new Map(),queueCommands:new Map(),retryCommands:new Map(),settingsSection:'attempt',messageDetails:{id:'m',data:{diagnostics:{error_details:{native_input_tokens:3264,input_budget_tokens:2731,attachments_included:true,note:'<script>'}}}}};
const card=messageView(m,c,s);
if((card.match(/data-chat="queue-reconfigure"/g)||[]).length!==1||!card.includes('Retry with saved settings')||!card.includes('data-request-id="r"'))throw Error('Confirmed context failure hides reviewed-settings retry in the message');
if((card.match(/data-chat="retry"/g)||[]).length!==1)throw Error('Ordinary frozen retry was lost or duplicated');
const details=informationPanel(c,s);
if((details.match(/data-chat="queue-reconfigure"/g)||[]).length!==1||!details.includes('data-request-id="r"'))throw Error('Context failure still hides reviewed-settings retry in response details');
if(card.includes('Try with memory warning')||details.includes('Try with memory warning'))throw Error('Context failure invented memory risk');
for(const text of ['error details','native_input_tokens','3264','input_budget_tokens','2731','attachments_included','&lt;script&gt;'])if(!details.includes(text))throw Error('Saved input budget detail missing: '+text);
if(details.includes('<script>'))throw Error('Error details were not escaped');''')


def test_reviewed_retry_requires_a_latest_confirmed_attempt_and_an_actual_saved_settings_change():
    js('''const {messageView}=await import(ROOT_URI+'/chat-message-view.js');const {queueDetails}=await import(ROOT_URI+'/chat-queue.js');
const original={id:'m',request_id:'r',role:'assistant',state:'failed',end_confirmed:true,error_code:'chat_context_full',content:'',queue_actions:[],accepted_request:{conversation:{settings:{context_tokens:4096,max_tokens:1365,run_on:'auto'}}}},screen={markdown:()=>'',stopRequests:new Map(),queueCommands:new Map(),retryCommands:new Map()};
for(const fault of ['active','unconfirmed','agent','not-latest','succeeded','unknown','no-snapshot','unchanged','key-order']){
 const m=structuredClone(original),c={id:'c',backend:'local',active:null,settings:{context_tokens:8192,max_tokens:1365,run_on:'auto'},messages:[m]};
 if(fault==='active')c.active='another-request';else if(fault==='unconfirmed')m.end_confirmed=false;else if(fault==='agent')c.agent_id='agent';else if(fault==='not-latest')c.messages.push({id:'new',role:'user',content:'next'});else if(['succeeded','unknown'].includes(fault))m.state=fault;else if(fault==='no-snapshot')delete m.accepted_request;else if(fault==='unchanged')c.settings=structuredClone(m.accepted_request.conversation.settings);else c.settings={run_on:'auto',max_tokens:1365,context_tokens:4096};
 for(const html of [messageView(m,c,screen),queueDetails(m,c,screen)])if(html.includes('data-chat="queue-reconfigure"'))throw Error('Unsafe or unnecessary reviewed retry: '+fault);
}
for(const code of ['chat_context_full','chat_attachment_too_large','model_queue_timeout','native_request_failed']){
 const m={...structuredClone(original),error_code:code},c={id:'c',backend:'local',active:null,settings:{context_tokens:8192,max_tokens:1365,run_on:'auto'},messages:[m]};
 if(!messageView(m,c,screen).includes('data-chat="queue-reconfigure"'))throw Error('Compatible failure lost reviewed retry '+code);
 screen.queueCommands.set('c:r',{busy:true});if(!/data-chat="queue-reconfigure"[^>]*disabled/.test(messageView(m,c,screen)))throw Error('Pending reconfiguration remained clickable');screen.queueCommands.clear();
}''')


def test_reviewed_retry_keeps_the_existing_confirmation_and_preserves_frozen_retry_and_unsent_input():
    js('''const {ChatScreen}=await import(ROOT_URI+'/chat.js');
let dialog;globalThis.window={addEventListener:()=>{},removeEventListener:()=>{}};
globalThis.document={visibilityState:'hidden',activeElement:null,getElementById:()=>null,querySelector:()=>null,dispatchEvent:()=>{},body:{append:node=>dialog=node},createElement:()=>({innerHTML:'',events:new Map(),querySelector:()=>null,querySelectorAll:()=>[{focus:()=>{}},{focus:()=>{}}],addEventListener(type,fn){this.events.set(type,fn)},remove(){}})};
const m={id:'m',request_id:'r',role:'assistant',state:'failed',end_confirmed:true,error_code:'chat_context_full',accepted_request:{conversation:{settings:{context_tokens:4096,max_tokens:1365,run_on:'auto'}}}},c={id:'c',backend:'local',active:null,settings:{context_tokens:8192,max_tokens:1365,run_on:'auto'},messages:[m]},calls=[];
const s=new ChatScreen({call:async(path,options)=>{calls.push([path,options]);return c},isSessionLoss:()=>false},{owner:()=>1,owns:()=>true,route:()=> 'chat/c',render:()=>{}});s.current=c;s.enter=async()=>{};s.schedule=()=>{};s.message='Next unsent draft';s.attachments=[{media_ref:'next-file'}];
const cancel=s.queueAction(c,'r','reconfigure');await Promise.resolve();if(calls.length||!dialog.innerHTML.includes('saved context 8192')||!dialog.innerHTML.includes('previous context 4096')||!dialog.innerHTML.includes('original input and earlier attempt are kept'))throw Error('Reconfigured retry was not explicitly reviewed');
dialog.events.get('click')({target:{closest:()=>({dataset:{decision:'no'}})}});await cancel;if(calls.length||s.queueCommands.size)throw Error('Cancelling confirmation dispatched or left stale command');
const accept=s.queueAction(c,'r','reconfigure');await Promise.resolve();dialog.events.get('click')({target:{closest:()=>({dataset:{decision:'yes'}})}});await accept;
const reviewed=calls[0];if(calls.length!==1||reviewed[0]!=='/chats/c/queue'||reviewed[1].body.action!=='reconfigure'||reviewed[1].body.request_id!=='r'||reviewed[1].body.settings.context_tokens!==8192)throw Error('Confirmed retry lost reviewed target/settings');
await s.retryAttempt(c,'m');const frozen=calls.find(([path,options])=>path==='/chats/c/send'&&options);
if(!frozen||!frozen[1].body.retry||frozen[1].body.settings||frozen[1].body.retry_mode)throw Error('Ordinary Retry stopped using the frozen attempt');
if(s.message!=='Next unsent draft'||s.attachments[0].media_ref!=='next-file')throw Error('Retry discarded the next unsent input');s.retire();''')


def test_reviewed_retry_cancel_restores_the_same_control_after_dom_replacement_without_crossing_chats():
    js('''const {ChatScreen}=await import(ROOT_URI+'/chat.js');
globalThis.window={addEventListener:()=>{},removeEventListener:()=>{}};
for(const [scope,decision] of [['transcript','cancel'],['transcript','close'],['transcript','escape'],['transcript','backdrop'],['details','cancel'],['transcript','navigation']]){
 let dialog,current,restored=0;const body={append:node=>dialog=node},calls=[],m={id:'m',request_id:'r',role:'assistant',state:'failed',end_confirmed:true,accepted_request:{conversation:{settings:{context_tokens:4096}}}},c={id:'c',backend:'local',active:null,settings:{context_tokens:8192},messages:[m]};
 const transcript={querySelectorAll:()=>scope==='transcript'?[{dataset:{chat:'queue-reconfigure',requestId:'foreign'}},{dataset:{chat:'queue-try',requestId:'r'}},current]:[]},panel={querySelectorAll:()=>scope==='details'?[current]:[]};
 const button=()=>({isConnected:true,disabled:false,dataset:{chat:'queue-reconfigure',requestId:'r'},closest:selector=>selector==='#chat-model-settings'&&scope==='details'?panel:null,focus(options){if(!this.isConnected||this.disabled||options?.preventScroll!==true)throw Error('Restored stale/disabled/scrolled control');restored++;document.activeElement=this;}});
 globalThis.document={visibilityState:'hidden',body,activeElement:body,dispatchEvent:()=>{},querySelector:()=>null,getElementById:id=>id==='chat-transcript'?transcript:id==='chat-model-settings'?panel:null,createElement:()=>({innerHTML:'',events:new Map(),closest:()=>null,querySelector:()=>null,querySelectorAll:()=>[{focus:()=>{}},{focus:()=>{document.activeElement={modal:true};}}],addEventListener(type,fn){this.events.set(type,fn)},remove(){document.activeElement=body;}})};
 current=button();document.activeElement=current;
 let s;const render=()=>{const old=current;old.isConnected=false;current=button();current.disabled=!!s.queueCommands.get('c:r')?.busy;if(document.activeElement===old)document.activeElement=body;};
 s=new ChatScreen({call:async(...args)=>{calls.push(args);return c},isSessionLoss:()=>false},{owner:()=>1,owns:()=>true,route:()=> 'chat/'+s.current.id,render});s.current=c;s.schedule=()=>{};
 const pending=s.queueAction(c,'r','reconfigure');await Promise.resolve();if(!dialog||calls.length)throw Error('Review was skipped');
 if(decision==='navigation'){s.current={id:'other',messages:[]};s.seq++;}
 if(decision==='escape')dialog.events.get('keydown')({key:'Escape',preventDefault:()=>{}});else if(decision==='backdrop')dialog.events.get('click')({target:dialog});else dialog.events.get('click')({target:{closest:()=>({dataset:{decision:'no'}})}});
 await pending;
 if(calls.length||s.queueCommands.size)throw Error('Closing review dispatched a request or left a busy command');
 if(decision==='navigation'){if(restored||document.activeElement===current)throw Error('Old review stole focus after navigation');}
 else if(restored!==1||document.activeElement!==current)throw Error('Review '+decision+' lost the initiating '+scope+' control after rerender');
 s.retire();
}''')


def test_loading_turn_has_distinct_actions_for_one_accepted_target():
    js('''const {queueDetails,stopControl}=await import(ROOT_URI+'/chat-queue.js');
const m={id:'turn',role:'assistant',request_id:'req',state:'loading'};
const c={backend:'remote',id:'chat',active:'req',messages:[m]};
for (const [lang,cardName,composerName] of [['en','Stop this response','Stop response'],['ru','Остановить этот ответ','Остановить ответ'],['de','Diese Antwort stoppen','Antwort stoppen']]) {
 c.dialogue={response_language:lang};
 const card=queueDetails(m,c,{}),composer=stopControl(c,{});
 for(const [html,label] of [[card,cardName],[composer,composerName]])
  if(!html.includes('aria-label="'+label+'"')||!html.includes('title="'+label+'"')||!html.includes('data-request-id="req"'))throw Error('Wrong stop control '+html);
 if(card.includes('aria-label="'+composerName+'"'))throw Error('Ambiguous stop during loading');
}''')
