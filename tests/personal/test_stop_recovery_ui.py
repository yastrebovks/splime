"""Regression checks for one correlated cancellation, including a disconnected client."""
from .test_chat_ui2 import js

SETUP=r"""
const {ChatScreen}=await import(ROOT_URI+'/chat.js');
const {stopControl,queueDetails}=await import(ROOT_URI+'/chat-queue.js');
globalThis.document={visibilityState:'hidden'};
const m={role:'assistant',request_id:'req',state:'queued',end_confirmed:false,id:'m'};
const chat={backend:'local',id:'a',active:'req',messages:[m]};
const terminal={...chat,active:null,messages:[{...m,state:'cancelled',end_confirmed:true}]};
let gets=0,posts=0,respond;
const s=new ChatScreen({isSessionLoss:()=>false,call:async(path,opts)=>{
 if(opts){if(opts.body.request_id!=='req'||path!=='/chats/a/stop')throw Error('wrong stop');posts++;}
 else gets++;
 return respond(opts);
}},{owner:()=>1,owns:()=>true,route:()=> 'chat/a',render:()=>{}});
s.current=chat;s.message='draft';s.schedule=()=>{};
const check=(ok,msg)=>{if(!ok)throw Error(msg);};
const retryable=()=>{
 const html=stopControl(chat,s),status=queueDetails(m,chat,s);
 check(s.stopRequests.get('a:req')==='unconfirmed','GET cannot acknowledge Stop');
 check(html.includes('data-request-id="req"')&&!html.includes('disabled')&&!html.includes('Cancelling'),'Stop unavailable');
 check(status.includes('data-chat="stop-check"')&&!status.includes('Cancelling'),'Lost warning or false confirmation');
};
"""

def test_recheck_cannot_acknowledge_lost_request_and_retry_is_explicit():
    js(SETUP+r"""
respond=()=>Promise.reject(new Error('offline'));
await s.stopRequest(chat,'req');
await s.stopRequest(chat,'req',true);
check(posts===1&&gets===1,'auto repeat');
respond=()=>chat;
await s.stopRequest(chat,'req',true);
retryable();
let release;
respond=opts=>opts?new Promise(r=>release=r):terminal;
const first=s.stopRequest(chat,'req');await s.stopRequest(chat,'req');
check(posts===2&&gets===2,'duplicate or lost retry');
release(terminal);await first;
check(!s.stopRequests.size&&s.current.active===null&&s.message==='draft','terminal not reconciled');
s.retire();
""")

def test_late_get_cannot_reactivate_or_replace_next_request():
    js(SETUP+r"""
s.stopRequests.set('a:req','unconfirmed');
let release;respond=()=>new Promise(r=>release=r);
const pending=s.stopRequest(chat,'req',true);
const next={...chat,active:'b',messages:[...terminal.messages,{...m,id:'n',request_id:'b'}]};
s.current=next;s.reconcileStops(next);release(chat);await pending;
check(s.current===next&&!s.stopRequests.size&&posts===0,'late GET reactivated old request');
s.retire();
""")

def test_cancel_status_error_and_concurrent_checks_remain_correlated():
    js(SETUP+r"""
s.stopRequests.set('a:req','unconfirmed');
let release;respond=()=>new Promise(r=>release=r);
const pending=s.stopRequest(chat,'req',true);
const other=s.stopRequest(chat,'req',true);
check(gets===1&&posts===0,'duplicate status checks');
release(chat);await Promise.all([pending,other]);retryable();
const next={...chat,active:'new',messages:[{...m,request_id:'new'}]};
s.current=next;await s.stopRequest(chat,'req');
check(posts===0,'stale retry');
s.retire();
""")


def test_agent_memory_stop_notice_is_independent_of_resource_actions():
    js(SETUP+r"""
const {agentTurn}=await import(ROOT_URI+'/chat-agent.js');
const review={id:'child',queue_review_digest:'review',queue_actions:['extend'],memory_assessment:{}};
Object.assign(m,{agent_run_id:'req',agent_queue_review:review,trace:[],usage:{},budgets:{}});
const card=()=>agentTurn(m,s);
const details=()=>queueDetails(m,chat,s);
check(!details()&&card().includes('agent-queue-extend'),'duplicate resource notice');
respond=()=>Promise.reject(new Error('offline'));
await s.stopRequest(chat,'req');
retryable();
check(details().includes('Cancellation is not confirmed'),'no warning');
check(!details().includes('extend')&&!details().includes('queue-try'),'duplicate actions');
check(card().includes('Retry stop')&&card().includes('data-request-id="req"'),'uncorrelated card Stop');
check(!card().includes('data-request-id="child"'),'wrong agent target');
respond=()=>chat;
await s.stopRequest(chat,'req',true);
retryable();
check(posts===1&&gets===1,'automatic Stop');
respond=()=>terminal;
await s.stopRequest(chat,'req');
check(posts===2&&!s.stopRequests.size&&!details(),'stop did not finish');
s.retire();
""")


def test_memory_stop_never_rebinds_stale_cards_or_exposes_terminal_actions():
    js(SETUP+r"""
const {agentTurn}=await import(ROOT_URI+'/chat-agent.js');
m.agent_run_id='req';
m.agent_queue_review={id:'req',queue_review_digest:'review',queue_actions:['extend']};
s.stopRequests.set('a:req','unconfirmed');
for(const locale of ['en','ru','de']){
 chat.dialogue={response_language:locale};
 const html=queueDetails(m,chat,s);
 check(html.includes('data-chat="stop-check" data-request-id="req"'),'missing check');
 check(!html.includes('data-chat="queue-'),'duplicate resource action');
}
for(const next of [{...chat,active:'next'},terminal]){
 s.current=next;
 check(!queueDetails(m,next,s),'stale stop notice');
 check(!agentTurn(m,s).includes('data-chat="stop"'),'stale Stop button');
}
m.end_confirmed=true;s.current=chat;
check(!queueDetails(m,chat,s)&&!agentTurn(m,s).includes('data-chat="stop"'),'terminal action');
s.retire();
""")
