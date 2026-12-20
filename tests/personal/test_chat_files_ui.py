from .test_chat_ui2 import js


def test_native_chooser_accepts_arbitrary_files_and_opaque_cards_do_not_offer_transcription():
    js(r'''const {ChatScreen}=await import(ROOT_URI+'/chat.js');
const s=new ChatScreen({}, {render:()=>{}});s.current={id:'c',backend:'local',model:'text-only',messages:[]};s.profiles=[{id:'text-only',tasks:{chat:{}}}];
s.attachments=[{media_ref:'exact-ref',name:'project <report>.zip',media_type:'application/zip',bytes:0}];
const html=s.attachmentPanel(),input=html.match(/<input[^>]*id="chat-attachment"[^>]*>/)?.[0];
if(!input||!input.includes('type="file"')||!input.includes('multiple')||/\baccept=/.test(input))throw Error('Native chooser still filters file types');
if(!html.includes('project &lt;report&gt;.zip')||!html.includes('data-chat-remove-media="exact-ref"')||html.includes('data-chat-media=')||html.includes('Transcribe'))throw Error('Opaque attachment lost identity or offered an unrelated media task');
if(html.includes('cannot see')||html.includes('Choose a vision model'))throw Error('Client blocks based on model metadata');s.retire();''')


def test_arbitrary_and_empty_file_uploads_use_explicit_chat_purpose_without_affecting_other_uploads():
    js(r'''const {ChatScreen}=await import(ROOT_URI+'/chat.js');const {uploadMedia}=await import(ROOT_URI+'/media-upload.js');
const calls=[],s=new ChatScreen({isSessionLoss:()=>false,call:async(path,options)=>{calls.push([path,options]);if(path==='/media/uploads')return {id:'upload',offset:0};if(path.endsWith('/finish'))return {media_ref:'media:'+'a'.repeat(64),media_type:'application/octet-stream',bytes:0};return {};}},{owner:()=>1,owns:()=>true,render:()=>{}});s.current={id:'c',messages:[]};s.message='';
const file=new Blob([],{type:'application/octet-stream'});file.name='empty.custom-extension';await s.attach(file);
if(s.attachments.length!==1||s.attachments[0].name!==file.name||s.message!==''||calls.length!==2||calls[0][1].body.purpose!=='chat_attachment'||calls[0][1].body.bytes!==0||calls[1][1].body.sha256!=='e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855')throw Error('Chat rejected or altered an empty opaque file');
let blocked=false;try{await uploadMedia(s.client,file);}catch(error){blocked=true;}if(!blocked||calls.length!==2)throw Error('Chat-specific permission leaked to ordinary media uploads');s.retire();''')


def test_attachment_only_submit_and_enter_preserve_empty_text_and_exact_media():
    js(r'''const {ChatScreen}=await import(ROOT_URI+'/chat.js');const {conversation}=await import(ROOT_URI+'/chat-layout.js');globalThis.document={visibilityState:'hidden'};
const calls=[],c={id:'c',title:'Attachment chat',backend:'local',model:'text-only',messages:[],context:{}},s=new ChatScreen({isSessionLoss:()=>false,call:async(path,options)=>{calls.push([path,options]);return c;}},{owner:()=>1,owns:()=>true,route:()=> 'chat/c',render:()=>{}});s.current=c;s.schedule=()=>{};
const media={media_ref:'media:'+'a'.repeat(64),name:'notes.bin',media_type:'application/octet-stream'};s.message='';s.attachments=[media];
let submits=0,prevented=0;const event={key:'Enter',target:{id:'chat-message',value:'',form:{requestSubmit:()=>submits++}},preventDefault:()=>prevented++};
s.keydown(event);if(submits!==1||prevented!==1)throw Error('Attachment-only Enter was ignored');
let html=conversation(c,s),textarea=html.match(/<textarea id="chat-message"[^>]*>/)[0];if(/\brequired\b/.test(textarea))throw Error('Native validity still rejects attachment-only Send');
await s.submit({id:'chat-send'});const write=calls.find(([,o])=>o?.method==='POST');
if(!write||write[1].body.text!==''||write[1].body.attachments.length!==1||write[1].body.attachments[0]!==media.media_ref||!write[1].body.operation_id||s.attachments.length)throw Error('Submit lost empty text or exact file');
s.keydown(event);await s.submit({id:'chat-send'});if(submits!==1||calls.filter(([,o])=>o?.method==='POST').length!==1)throw Error('Empty message without attachment dispatched');
html=conversation(c,s);if(!/\brequired\b/.test(html.match(/<textarea id="chat-message"[^>]*>/)[0]))throw Error('Empty normal message no longer has native validity');
s.attachments=[media];s.uploads.set('pending',{chat:'c',state:'uploading'});s.keydown(event);await s.submit({id:'chat-send'});if(submits!==1||calls.filter(([,o])=>o?.method==='POST').length!==1)throw Error('Attachment-only path bypassed in-flight upload gate');s.retire();''')


def test_attachment_only_lost_acceptance_and_reload_reuse_the_identical_saved_request():
    js(r'''const {ChatScreen}=await import(ROOT_URI+'/chat.js');globalThis.document={visibilityState:'hidden'};const store=new Map();globalThis.sessionStorage={setItem:(k,v)=>store.set(k,v),getItem:k=>store.get(k)||null,removeItem:k=>store.delete(k)};
const calls=[],c={id:'c',messages:[]};let fail=true;const client={session:{installation_id:'home',project_id:'p'},isSessionLoss:()=>false,call:async(path,o)=>{calls.push([path,o]);if(o&&fail)throw {code:'connection_lost'};return c;}};
const hooks={owner:()=>1,owns:()=>true,route:()=> 'chat/c',render:()=>{}},s=new ChatScreen(client,hooks);s.current=c;s.schedule=()=>{};s.attachments=[{media_ref:'exact-file',name:'archive.zip'}];await s.submit({id:'chat-send'});
const original=s.pendingSend();if(original?.text!==''||original.media[0].media_ref!=='exact-file'||!original.unconfirmed||!s.sendReceiptPanel().includes('archive.zip'))throw Error('Lost acceptance discarded attachment-only input');
const {readModelDraft}=await import(ROOT_URI+'/model-selector.js');const restored=readModelDraft(client,'chat','send:c');if(restored.body.text!==''||restored.body.attachments[0]!=='exact-file')throw Error('Reload receipt did not retain attachment-only payload');
const next=new ChatScreen(client,hooks);next.current=c;next.schedule=()=>{};next.sendReceipts.set('c',{...restored,busy:false,unconfirmed:true});next.message='New independent draft';next.attachments=[{media_ref:'next-file'}];await next.checkSend();fail=false;await next.action('send-resume');
const writes=calls.filter(([,o])=>o);if(writes.length!==2||JSON.stringify(writes[0][1].body)!==JSON.stringify(writes[1][1].body)||next.message!=='New independent draft'||next.attachments[0].media_ref!=='next-file'||next.pendingSend())throw Error('Resuming attachment-only send replayed a new request or erased the next draft');s.retire();next.retire();''')


def test_service_failures_resources_and_limits_are_distinct_from_actual_model_markdown():
    js(r'''const {messageView}=await import(ROOT_URI+'/chat-message-view.js');const {queueDetails}=await import(ROOT_URI+'/chat-queue.js');const {settingsPanel}=await import(ROOT_URI+'/chat-settings.js');const {ChatScreen}=await import(ROOT_URI+'/chat.js');const {markdown}=await import(ROOT_URI+'/markdown.js');
const screen={markdown,stopRequests:new Map(),retryCommands:new Map(),speech:{message:()=>''}},m={id:'m',role:'assistant',request_id:'r',state:'failed',end_confirmed:true,content:'',error:'Not enough available memory <8 GiB>'},c={id:'c',title:'Test',backend:'local',messages:[m],settings:{},context:{}};
let html=messageView(m,c,screen);if(!html.includes('chat-service-message')||!html.includes('<h3>Personal</h3>')||!html.includes('chat-service-error')||!html.includes('Not enough available memory &lt;8 GiB&gt;')||html.includes('<h3>Assistant</h3>'))throw Error('Application failure is still presented as a model answer');
m.content='The model says: error handling is useful.';html=messageView(m,c,screen);if(!html.includes('<h3>Assistant</h3>')||!html.includes('class="chat-markdown"><p>The model says: error handling is useful.</p>')||html.includes('chat-service-message'))throw Error('A partial model answer was classified as a service notice');
m.state='unknown';m.content=m.error='The runtime stop could not be confirmed.';html=messageView(m,c,screen);if(!html.includes('The runtime stop could not be confirmed.')||!html.includes('chat-service-warning')||html.includes('<h3>Assistant</h3>'))throw Error('Uncertain runtime reason was hidden or attributed to model');m.content='A saved partial answer';m.state='length_limit';m.limit_reason={kind:'response_limit',message:'The response allowance was reached.'};html=messageView(m,c,screen);if(!html.includes('token-limit chat-service-notice chat-service-warning')||!html.includes('chat-service-label'))throw Error('Response limit lacks a distinct application notice');
c.active='r';m.state='queued';m.memory_assessment={hard_exceeded:['Personal memory limit'],message:'Hard memory limit'};html=queueDetails(m,c,screen);if(!html.includes('chat-service-error')||!html.includes('chat-service-label')||!html.includes('data-request-id="r"'))throw Error('Resource notice lost severity or accepted target');
const settings={temperature:.2,top_p:.9,context_tokens:8192,max_tokens:128,stop:[]};html=settingsPanel({...c,active:null},{settings,defaults:settings,maximum_context:32768,plan:{notice:'Model will reload',memory_assessment:m.memory_assessment}},{...settings},null,null,{error:'Invalid setting'});if(!html.includes('role="alert"')||!html.includes('chat-service-error')||!html.includes('Hard memory limit'))throw Error('Settings memory or validation issue is unmarked');
const app=new ChatScreen({}, {render:()=>{}});app.error='Transport <error>';html=app.page();if(!html.startsWith('<section class="chat-service-notice chat-service-error')||!html.includes('role="alert"')||!html.includes('Transport &lt;error&gt;'))throw Error('Top-level service failure is unmarked or unescaped');app.retire();''')


def test_upload_speech_and_workspace_service_notices_keep_exact_actions_and_accessible_status():
    js(r'''const {ChatScreen}=await import(ROOT_URI+'/chat.js');const {ChatSpeech}=await import(ROOT_URI+'/chat-speech.js');
const s=new ChatScreen({}, {render:()=>{}});s.current={id:'c',messages:[]};s.uploads.set('u',{id:'u',chat:'c',name:'Failed file.zip',state:'failed',error:'Disk limit reached'});
let html=s.attachmentPanel();if(!html.includes('chat-service-error')||!html.includes('Disk limit reached')||!html.includes('data-chat="attachment-upload-retry" data-id="u"'))throw Error('Upload failure lost notice or exact retry');
s.speech.mic.state='error';s.speech.mic.error='Microphone denied';html=s.speech.status();if(!html.includes('chat-service-error')||!html.includes('role="alert"')||!html.includes('Microphone denied'))throw Error('Speech failure is unmarked');
html=s.speech.facts({state:'unknown',end_confirmed:false});if(!html.includes('chat-service-warning')||!html.includes('role="status"'))throw Error('Unknown speech status is unmarked');
s.workspace.intent={process_id:'saved-selection'};s.workspace.error='The selected process could not be read';html=s.workspace.panel();if(!html.includes('chat-service-error')||!html.includes('role="alert"'))throw Error('Context error is unmarked');s.retire();''')


def test_attachment_only_draft_reload_keeps_generic_file_and_sent_message_names():
    js(r'''const {ChatScreen}=await import(ROOT_URI+'/chat.js');const {messageView}=await import(ROOT_URI+'/chat-message-view.js');const {markdown}=await import(ROOT_URI+'/markdown.js');globalThis.document={visibilityState:'hidden'};
const ref='media:'+'a'.repeat(64),chat={id:'c',messages:[]},saved=new Map(),client={session:{installation_id:'home'},call:async(path,o)=>{const row=saved.get(path)||{text:'',revision:0};if(o)saved.set(path,{text:o.body.text,revision:row.revision+1});return saved.get(path)||row;}},hooks={route:()=> 'chat/c',render:()=>{}};
const one=new ChatScreen(client,hooks);one.current=chat;await one.drafts.restore(chat);one.message='';one.attachments=[{media_ref:ref,name:'archive <final>.zip',media_type:'application/zip',bytes:0}];one.drafts.snapshot();for(const row of one.drafts.records.values())await one.drafts.save(row);one.drafts.dispose();
const two=new ChatScreen(client,hooks);two.current=chat;await two.drafts.restore(chat);if(two.message!==''||two.attachments[0].media_ref!==ref||two.attachments[0].media_type!=='application/zip')throw Error('Reload dropped an attachment-only generic file');
const m={id:'u',role:'user',content:'',attachments:[ref],attachment_metadata:{[ref]:{filename:'archive <final>.zip'}}};chat.messages=[m];const html=messageView(m,chat,{markdown});if(!html.includes('archive &lt;final&gt;.zip')||!html.includes('aria-label="Attached files"')||html.includes('data-chat-remove-media'))throw Error('Sent file lost readable identity or became an editable draft');two.drafts.dispose();''')


def test_chat_action_outcomes_are_marked_without_changing_non_chat_agent_views():
    js(r'''const {actionOutcome}=await import(ROOT_URI+'/agent-trace.js');
for(const [outcome,severity] of [[{failed_calls:1,completed_calls:0},'error'],[{denied_calls:1,completed_calls:0},'warning']]){
 const row={action_outcome:outcome},plain=actionOutcome(row),chat=actionOutcome(row,{chat:true});
 if(plain.includes('chat-service-notice')||!chat.includes('chat-service-'+severity)||!chat.includes('chat-service-label')||!chat.includes('role="status"'))throw Error('Action outcome notice lost severity or changed other screens');
}''')


def test_editing_attachment_only_message_restores_its_exact_files_and_cancel_clears_the_edit():
    js(r'''const {ChatScreen}=await import(ROOT_URI+'/chat.js');globalThis.document={getElementById:()=>null};const ref='media:'+'b'.repeat(64),user={id:'u',role:'user',content:'',attachments:[ref],attachment_metadata:{[ref]:{filename:'readme.txt',media_type:'text/plain',bytes:7}}},c={id:'c',messages:[user]},s=new ChatScreen({},{owner:()=>1,owns:()=>true,route:()=> 'chat/c',render:()=>{}});s.current=c;s.attachments=[{media_ref:'unrelated-draft'}];
await s.action('edit','u');if(!s.editing||s.message!==''||s.attachments.length!==1||s.attachments[0].media_ref!==ref||s.attachments[0].name!=='readme.txt')throw Error('Edit did not restore the original attachment-only message');
await s.action('cancel-edit');if(s.editing||s.message!==''||s.attachments.length)throw Error('Cancelled edit left original files in a new draft');s.retire();''')
