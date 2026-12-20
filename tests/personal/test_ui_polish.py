"""Owner UI polish: latest attempt, progressive disclosure and scroll intent."""
from .test_chat_ui2 import js


def test_server_result_changes_immediately_and_only_latest_attempt_wins():
    js('''const {ExperienceScreen}=await import(ROOT_URI+'/experience.js');
globalThis.FormData=class{get(k){return k==='server_url'?'http://127.0.0.1:9/api':'synthetic'}};
const form={querySelectorAll:()=>[]};let calls=[],views=[];
const screen=new ExperienceScreen({session:{},call:()=>new Promise(resolve=>calls.push(resolve))},{render:()=>views.push(screen.serverForm())});
screen.serverResult={ok:false,message:'Old account token error'};
const first=screen.server(form);
if(!views.at(-1)?.includes('Testing connection')||views.at(-1).includes('Old account token error'))throw Error('Stale result remains during new attempt');
const second=screen.server(form);calls[1]({ok:false,message:'Server could not be reached'});await second;
calls[0]({ok:false,message:'Older response'});await first;
if(!screen.serverForm().includes('Server could not be reached')||screen.serverForm().includes('Older response'))throw Error('Late response overwrote latest attempt');''')


def test_chat_scroll_respects_reading_older_messages():
    js('''const {nearLatest}=await import(ROOT_URI+'/chat-layout.js');
if(!nearLatest({scrollTop:700,clientHeight:250,scrollHeight:1000}))throw Error('Near bottom should follow');
if(nearLatest({scrollTop:100,clientHeight:250,scrollHeight:1000}))throw Error('Reading old messages must not jump');''')


def test_agent_summary_keeps_pending_approval_outside_collapsed_steps():
    js('''const {agentTurn}=await import(ROOT_URI+'/chat-agent.js');
const html=agentTurn({id:'m',agent_run_id:'run',trace:[{type:'approval_decision',decision:'deny',seq:1,at:0}],budgets:{steps:8},usage:{steps:2}});
if(!html.includes('Denied by you')||!html.includes('Agent turn details')||html.includes('<p>Agent Version'))throw Error('Agent turn exposes raw controller counters or decision');''')

def test_old_conversation_controls_cannot_act_during_navigation():
    js('''const {ChatScreen}=await import(ROOT_URI+'/chat.js');let calls=[];
const screen=new ChatScreen({call:async(...a)=>calls.push(a)},{route:()=> 'chat/new',owner:()=>({}),owns:()=>true});
screen.current={id:'old'};await screen.action('delete');await screen.action('settings-open');
if(calls.length||screen.settingsOpen)throw Error('Stale conversation received an action');''')


def test_next_draft_survives_http_acceptance_and_a_failed_send():
    js('''const {ChatScreen}=await import(ROOT_URI+'/chat.js');
let accept,reject;const owner={};
const screen=new ChatScreen({isSessionLoss:()=>false,call:(_path,options)=>options?new Promise((resolve,fail)=>{accept=resolve;reject=fail}):Promise.resolve({id:'a',active:null,messages:[]})},{route:()=> 'chat/a',owner:()=>owner,owns:o=>o===owner,render:()=>{}});
screen.current={id:'a',active:null};screen.enter=async()=>{};screen.message='First message';
let sent=screen.submit({id:'chat-send'});
if(screen.message!=='')throw Error('Submitted text was not cleared synchronously');
screen.input({id:'chat-message',value:'Next draft'});accept({});await sent;
if(screen.message!=='Next draft')throw Error('HTTP acceptance dropped new typing');
sent=screen.submit({id:'chat-send'});screen.input({id:'chat-message',value:'More typing'});reject({status:422,publicMessage:'Not accepted'});await sent;
if(!screen.message.includes('Next draft')||!screen.message.includes('More typing'))throw Error('Failed request dropped a draft');
let prevented=false,submitted=false;screen.current.active='generating';
screen.keydown({key:'Enter',target:{id:'chat-message',value:screen.message,form:{requestSubmit:()=>submitted=true}},preventDefault:()=>prevented=true});
if(!prevented||submitted)throw Error('Enter submitted a concurrent turn or changed the draft');''')
