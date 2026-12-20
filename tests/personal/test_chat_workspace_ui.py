from .test_chat_ui2 import js


def test_selection_navigation_is_bounded_correlated_and_never_sends():
    js(r'''const {workspaceIntent,workspaceURL,processURL,conversationPanel}=await import(ROOT_URI+'/chat-workspace.js');
const p='00000000-0000-7000-8000-000000000001',r='00000000-0000-7000-8000-000000000002',c='00000000-0000-7000-8000-000000000003';
const selected={process_id:p,version:2,run_id:r,output:'<script>result</script>'},u=workspaceURL(c,selected),v=workspaceIntent(u);
if(JSON.stringify(v)!==JSON.stringify(selected)||workspaceIntent('#chat?process=https://evil.test')||workspaceIntent('#chat?process='+p+'&version=2.5'))throw Error('Unsafe or lost selection');
const back=processURL(selected,c);if(!back.includes('version=2')||!back.includes('run='+r)||!back.includes('chat='+c))throw Error('Lost revision/run/conversation');globalThis.location={hash:back};
const html=conversationPanel({processId:p,version:2,runId:r});if(!html.includes('#chat/'+c)||!html.includes('Open conversation')||html.includes('data-chat="send"'))throw Error('Navigation gained execution');''')


def test_unknown_selection_ack_reads_before_explicit_same_body_repeat_and_keeps_draft():
    js(r'''const {ChatWorkspace}=await import(ROOT_URI+'/chat-workspace.js');const storage=new Map();globalThis.sessionStorage={getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)};
const process='00000000-0000-7000-8000-000000000001',chat='00000000-0000-7000-8000-000000000002';globalThis.location={hash:'#chat/'+chat+'?process='+process};globalThis.history={replaceState:()=>{}};const calls=[];let saved={schema_version:1,revision:0,process_id:null,version:null,run_id:null,output:null};
const s={seq:1,current:{id:chat},message:'Unsent newer draft',client:{session:{installation_id:'home',project_id:'project'},isSessionLoss:()=>false,call:async(p,o)=>{calls.push([p,o]);if(o){saved={...o.body,revision:1,schema_version:1};throw {code:'connection_lost'};}return saved;}},h:{owner:()=>1,owns:()=>true,render:()=>{}}},w=new ChatWorkspace(s);w.enter();if(calls.length)throw Error('Navigation wrote context');await w.attach();if(!w.pending?.unconfirmed||s.message!=='Unsent newer draft')throw Error('Unknown ACK erased draft');await w.attach(false,true);if(w.pending||calls.filter(x=>x[1]).length!==1||s.current.workspace.process_id!==process||s.message!=='Unsent newer draft')throw Error('Read recovery replayed or changed context');''')


def test_late_context_read_cannot_change_another_chat_and_current_cas_conflict_is_visible():
    js(r'''const {ChatWorkspace}=await import(ROOT_URI+'/chat-workspace.js');const storage=new Map();globalThis.sessionStorage={getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)};let release;
const p='00000000-0000-7000-8000-000000000001';const s={seq:1,current:{id:'chat'},message:'Kept',client:{session:{installation_id:'home',project_id:'project'},isSessionLoss:()=>false,call:async(path,o)=>o?{}:new Promise(r=>release=r)},h:{owner:()=>1,owns:()=>true,render:()=>{}}};const w=new ChatWorkspace(s);w.intent={process_id:p,version:1,run_id:null,output:null};const a=w.attach();await Promise.resolve();await Promise.resolve();s.seq++;s.current={id:'new-chat'};release({revision:1,process_id:p});await a;if(s.current.workspace||s.message!=='Kept')throw Error('Late selected result changed another conversation');
s.seq++;s.current={id:'chat'};s.client.call=async(path,o)=>o?{}:{revision:9,process_id:'different',version:2,run_id:null,output:null};w.pending=null;await w.attach();if(!w.pending?.checked||!w.error||s.current.workspace.revision!==9)throw Error('Stale receipt overwrote actual current selection');''')


def test_historical_result_conversation_hook_keeps_its_own_version_and_output():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');const {conversationPanel}=await import(ROOT_URI+'/chat-workspace.js');let observed;
const s=new ProcessScreen({},{route:()=> 'studio/process/p',render:()=>{},owner:()=>1,owns:()=>true,conversationPanel:context=>{observed=context;return 'Conversation';}});s.acceptedCard({id:'p',name:'Current process',draft_revision:4,saved_version:3,graph:{schema_version:1,fields:[],steps:[],outputs:{},budgets:{seconds:60,tokens:100,calls:3}}});s.workspaceTab='conversation';s.selectedResult={processId:'p',version:1,runId:'old-run',outputId:'historical output'};s.editorPage();if(observed.version!==1||observed.runId!=='old-run'||observed.outputId!=='historical output')throw Error('Conversation silently used current graph version');globalThis.location={hash:'#studio/process/p'};const id='00000000-0000-7000-8000-000000000001',run='00000000-0000-7000-8000-000000000002';const html=conversationPanel({processId:id,version:1,runId:run,outputId:'old result'});if(!html.includes('output=old+result')||!html.includes('version=1')||!html.includes('old result'))throw Error('Historical result missing in choose-conversation path');''')
