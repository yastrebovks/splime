from .test_chat_ui2 import js


def test_cancelled_permission_never_records_a_late_microphone_grant():
    js('''const {Microphone}=await import(ROOT_URI+'/microphone.js');
let resolve,stops=0,files=0;globalThis.document={visibilityState:'visible'};
Object.defineProperty(globalThis,'navigator',{value:{mediaDevices:{getUserMedia:()=>new Promise(r=>resolve=r)}},configurable:true});
globalThis.MediaRecorder=class{static isTypeSupported(t){return t==='audio/webm;codecs=opus';}constructor(){throw Error('Cancelled microphone grant reached recording');}};
const mic=new Microphone(()=>{},()=>files++),pending=mic.start();
if(mic.state!=='permission')throw Error('Permission wait has no explicit state');mic.cancel();resolve({getTracks:()=>[{stop:()=>stops++}]});await pending;
if(stops!==1||files||mic.state!=='idle')throw Error('Late microphone grant was not discarded');''')


def test_denied_and_unsupported_microphone_have_a_working_next_step():
    js('''const {Microphone,recorderType}=await import(ROOT_URI+'/microphone.js');
for(const type of ['audio/webm;codecs=opus','audio/ogg;codecs=opus','audio/mp4'])if(recorderType({isTypeSupported:t=>t===type})!==type)throw Error('Missing recorder fallback');
Object.defineProperty(globalThis,'navigator',{value:{mediaDevices:{getUserMedia:async()=>{const e=new Error();e.name='NotAllowedError';throw e;}}},configurable:true});
globalThis.MediaRecorder={isTypeSupported:()=>true};const mic=new Microphone(()=>{},()=>{throw Error('Denied microphone created a file');});await mic.start();
if(mic.state!=='error'||!mic.error.includes('denied')||!mic.error.includes('audio file'))throw Error('Permission error is not actionable');
globalThis.MediaRecorder={isTypeSupported:()=>false};await mic.start();if(!mic.error.includes('unsupported'))throw Error('Unsupported recorder has no explanation');''')


def test_chat_speech_controls_are_lazy_and_offer_local_voice_and_wav():
    js('''const {ChatSpeech}=await import(ROOT_URI+'/chat-speech.js');
let calls=0;const screen={client:{call:()=>{calls++;throw Error('Rendering speech must not request inference');}},current:{id:'chat',backend:'local',speech_settings:{auto_send:false,speed:1,tts_profile:'auto',dictation_profile:'auto',voice:''},read_aloud_cards:[]},h:{render:()=>{}}};
const speech=new ChatSpeech(screen);speech.configure({profiles:[{id:'asr',state:'ready',tasks:{'asr.transcribe':{}}},{id:'tts',title:'Local English',state:'ready',tasks:{'tts.speak':{voices:[{id:'alloy',title:'Alloy',locale:'en-US'}]}}}]});
if(!speech.controls().includes('Record dictation')||!speech.controls().includes('Automatic sending is off'))throw Error('Dictation default is wrong');
if(!speech.settings().includes('Alloy')||!speech.settings().includes('Send dictated text automatically'))throw Error('Missing speech settings');
const message={id:'reply',role:'assistant',content:'Synthetic answer',end_confirmed:true};if(!speech.message(message).includes('Read aloud'))throw Error('No speech action on completed response');
screen.current.read_aloud_cards=[{id:'speech',message_id:'reply',end_confirmed:true,state:'succeeded',profile_id:'tts',engine:'sherpa-onnx',engine_version:'2.0.3',placement:'host',task:'tts.speak',result:{audio:'media:'+'a'.repeat(64),duration_s:1}}];
const html=speech.message(message);if(!html.includes('audio controls')||!html.includes('Download WAV')||calls)throw Error('Missing audio or rendering caused work');speech.retire();''')



def test_shared_recorder_keeps_chat_and_studio_filenames_after_real_stop_event():
    js('''const {Microphone}=await import(ROOT_URI+'/microphone.js');globalThis.document={visibilityState:'visible',getElementById:()=>null};globalThis.requestAnimationFrame=()=>1;globalThis.cancelAnimationFrame=()=>{};
Object.defineProperty(globalThis,'navigator',{value:{mediaDevices:{getUserMedia:async()=>({getTracks:()=>[{stop:()=>{}}]})}},configurable:true});
globalThis.MediaRecorder=class{static isTypeSupported(t){return t==='audio/webm;codecs=opus';}constructor(){this.state='inactive';}start(){this.state='recording';}stop(){this.state='inactive';this.ondataavailable({data:new Blob(['audio'])});this.onstop();}};
for(const prefix of ['dictation','microphone']){let file;const mic=new Microphone(()=>{},f=>file=f,prefix);await mic.start();mic.stop();if(file?.name!==prefix+'.webm'||file.type!=='audio/webm;codecs=opus'||mic.state!=='idle')throw Error('Recorder output changed its surface name/type or was discarded');}''')


def test_empty_dictation_finishes_only_after_end_and_never_sends_or_replaces_draft():
    js(r'''const {ChatSpeech}=await import(ROOT_URI+'/chat-speech.js');
for(const state of ['succeeded','cancelled','failed'])for(const text of ['', ' \n ']){
 let calls=0,renders=0;const row={id:'empty',task:'asr.transcribe',state,end_confirmed:false,result:{text,segments:[]}};
 const screen={message:'Existing draft',settingsNotice:'Transcribing dictation. Your existing draft is kept.',current:{id:'chat',speech_settings:{auto_send:true},dictation_cards:[row]},client:{call:async()=>{calls++;throw Error('Empty speech must not be delivered');},isSessionLoss:()=>false},h:{owner:()=>1,owns:()=>true,render:()=>renders++},schedule:()=>{}};
 const speech=new ChatSpeech(screen);speech.configure({profiles:[]});speech.pending.set(row.id,true);
 await speech.completed();if(!speech.pending.has(row.id)||!screen.settingsNotice.startsWith('Transcribing')||renders)throw Error('Unconfirmed END was treated as complete');
 row.end_confirmed=true;await speech.completed();
 if(calls||speech.pending.size||screen.message!=='Existing draft'||screen.settingsNotice.startsWith('Transcribing')||!renders)throw Error('Empty terminal dictation kept a spinner, changed the draft or dispatched delivery');
 const html=speech.cards();if(html.includes('Insert dictated text'))throw Error('Empty speech offers an insertion');
 if(state==='succeeded'&&(!html.includes('No speech detected')||!screen.settingsNotice.includes('No speech detected')))throw Error('Silence has no persistent actionable result');
 speech.retire();
}''')


def test_dictation_double_click_and_reconnect_insert_only_once_into_same_chat():
    js('''const {ChatSpeech}=await import(ROOT_URI+'/chat-speech.js');
const store=new Map();globalThis.sessionStorage={getItem:k=>store.get(k)||null,setItem:(k,v)=>store.set(k,v),removeItem:k=>store.delete(k)};
let resolve,calls=0;const chat={id:'chat',speech_settings:{auto_send:false},dictation_cards:[]},screen={message:'Existing draft',attachments:[],current:chat,client:{session:{installation_id:'one',project_id:'project'},call:async()=>{calls++;return new Promise(r=>resolve=r);},isSessionLoss:()=>false},h:{owner:()=>1,owns:()=>true,render:()=>{}},schedule:()=>{}};
const speech=new ChatSpeech(screen);speech.configure({profiles:[]});const first=speech.deliver('dictation',false);await speech.deliver('dictation',false);
if(calls!==1)throw Error('Double click submitted duplicate delivery');resolve({chat,delivery:{text:'Recognized words',status:'editable',sent:false}});await first;await speech.deliver('dictation',false);
if(screen.message!=='Existing draft\\n\\nRecognized words'||calls!==1)throw Error('Dictation replaced draft or inserted twice');
speech.retire();speech.configure({profiles:[]});await speech.deliver('dictation',false);if(calls!==1)throw Error('Reconnect inserted already delivered text');''')


def test_speech_selection_returns_exact_asr_to_same_chat_with_draft_and_no_recording():
    js('''const {ChatSpeech}=await import(ROOT_URI+'/chat-speech.js');const {selectorContext,modelReturnURL}=await import(ROOT_URI+'/model-selector.js');
const store=new Map();globalThis.sessionStorage={getItem:k=>store.get(k)||null,setItem:(k,v)=>store.set(k,v),removeItem:k=>store.delete(k)};
globalThis.location={hash:'#chat/chat-1'};globalThis.history={replaceState:(_a,_b,hash)=>location.hash=hash};let path='',calls=[];
const chat={id:'chat-1',model:'original-chat-model',speech_settings:{dictation_profile:'auto',tts_profile:'auto',auto_send:false}},screen={current:chat,message:'Unsent words',attachments:[{media_ref:'media:source',name:'source.png'}],settingsDraft:{temperature:.5},client:{session:{installation_id:'one',project_id:'project'},call:async(p,o)=>{calls.push([p,o]);return {...chat.speech_settings,...o.body};},isSessionLoss:()=>false},h:{owner:()=>1,owns:()=>true,render:()=>{},open:p=>path=p}};
const speech=new ChatSpeech(screen);speech.configure({profiles:[{id:'asr-exact',title:'ASR',state:'ready',tasks:{'asr.transcribe':{}}},{id:'original-chat-model',kind:'chat',state:'ready',tasks:{chat:{}}}]});speech.draft.speed=1.25;speech.mic.start=()=>{throw Error('Choosing model started recording');};
await speech.choose('asr.transcribe');const context=selectorContext(new URLSearchParams(path.split('?')[1]));if(context?.task!=='asr.transcribe'||context.returnTo!=='chat/chat-1?speech=asr')throw Error('ASR lost exact return');
screen.message='';screen.attachments=[];location.hash=modelReturnURL(context,'asr-exact');await speech.consumeSelection();
if(calls.length!==1||calls[0][0]!=='/chats/chat-1/speech/settings'||calls[0][1].body.dictation_profile!=='asr-exact'||chat.model!=='original-chat-model')throw Error('Selection changed wrong model or ran work');
if(screen.message!=='Unsent words'||screen.attachments[0].name!=='source.png'||screen.settingsDraft.temperature!==.5||!screen.settingsOpen||screen.settingsSection!=='speech')throw Error('ASR return lost chat draft or panel context');
if(location.hash.includes('selected_model')||speech.draft.speed!==1.25)throw Error('Speech return would replay on reload or lost unsaved speech values');''')


def test_unprepared_exact_asr_explains_next_step_without_using_other_ready_profile():
    js('''const {ChatSpeech}=await import(ROOT_URI+'/chat-speech.js');
const screen={current:{id:'chat',speech_settings:{dictation_profile:'missing',auto_send:false}},h:{owner:()=>1,owns:()=>true,render:()=>{}},client:{}};const speech=new ChatSpeech(screen);speech.configure({profiles:[{id:'missing',state:'needs_setup',tasks:{'asr.transcribe':{}}},{id:'ready-other',state:'ready',tasks:{'asr.transcribe':{}}}]});speech.mic.start=()=>{throw Error('Unprepared ASR used another model');};await speech.action('dictation-record');
if(!screen.settingsOpen||screen.settingsSection!=='speech'||!screen.settingsNotice.includes('dictation model'))throw Error('Unprepared ASR has no working explanation');
if(!speech.controls().includes('aria-label="Dictate"')||speech.settings().includes('<details')||!speech.settings().includes('speech-choose-asr'))throw Error('Mic or explicit settings disappeared');''')


def test_recording_permission_stop_cancel_and_empty_release_tracks_without_duplicate_start():
    js('''const {Microphone}=await import(ROOT_URI+'/microphone.js');globalThis.document={visibilityState:'visible',getElementById:()=>null};globalThis.requestAnimationFrame=()=>1;globalThis.cancelAnimationFrame=()=>{};let granted=0,stops=0,files=0,pendingStop;
Object.defineProperty(globalThis,'navigator',{value:{mediaDevices:{getUserMedia:async()=>{granted++;return {getTracks:()=>[{stop:()=>stops++}]};}}},configurable:true});
globalThis.MediaRecorder=class{static isTypeSupported(){return true;}constructor(){this.state='inactive';}start(){this.state='recording';}stop(){this.state='inactive';pendingStop=()=>this.onstop();}};
const mic=new Microphone(()=>{},()=>files++);await Promise.all([mic.start(),mic.start()]);if(granted!==1||mic.state!=='recording')throw Error('Double microphone request');mic.stop();if(mic.state!=='stopping')throw Error('Missing stop state');await mic.start();if(granted!==1)throw Error('Stop allowed second recorder');pendingStop();if(stops!==1||files||mic.state!=='error'||!mic.error.includes('No audio'))throw Error('Empty recording was submitted');
await mic.start();mic.cancel();pendingStop();if(stops<2||files||mic.state!=='idle')throw Error('Cancel retained microphone or delivered recording');''')


def test_global_speech_settings_are_lazy_and_save_defaults_only():
    js('''const {SpeechDefaults}=await import(ROOT_URI+'/speech-defaults.js');let calls=[];const session={installation_id:'one',project_id:'project'},client={session,call:async(p,o)=>{calls.push([p,o]);return p.startsWith('/local-ai/')?{profiles:[],has_more:false}:{auto_send:false,speed:1,dictation_profile:'auto',tts_profile:'auto',voice:''};},isSessionLoss:()=>false};
const settings=new SpeechDefaults(client,{render:()=>{}});settings.render();if(calls.length)throw Error('Opening shell requested speech work');await settings.enter();if(calls.length!==2)throw Error('Settings repeated hidden reads');settings.input({dataset:{speechDefaults:'auto_send'},type:'checkbox',checked:true});await settings.action('save');
if(calls.length!==3||calls[2][0]!=='/speech/defaults'||!calls[2][1].body.auto_send||!settings.render().includes('Existing chats'))throw Error('Defaults write targeted chat or lost scope explanation');''')


def test_late_cancelled_recorder_events_cannot_release_the_next_recording():
    js('''const {Microphone}=await import(ROOT_URI+'/microphone.js');globalThis.document={visibilityState:'visible',getElementById:()=>null};globalThis.requestAnimationFrame=()=>1;globalThis.cancelAnimationFrame=()=>{};let stopped=[],recorders=[];
Object.defineProperty(globalThis,'navigator',{value:{mediaDevices:{getUserMedia:async()=>{const id=recorders.length;return {getTracks:()=>[{stop:()=>stopped.push(id)}]};}}},configurable:true});
globalThis.MediaRecorder=class{static isTypeSupported(){return true;}constructor(){this.state='inactive';recorders.push(this);}start(){this.state='recording';}stop(){this.state='inactive';}};
const mic=new Microphone(()=>{},()=>{throw Error('Cancelled recorder delivered');});await mic.start();mic.cancel();await mic.start();
recorders[0].ondataavailable({data:new Blob(['late'])});recorders[0].onstop();recorders[0].onerror();
if(mic.state!=='recording'||mic.parts.length||stopped.includes(1))throw Error('Old recorder events changed the next capture');mic.cancel();''')


def test_tab_receipt_recovers_insert_before_server_draft_ack_without_overwriting_newer_draft():
    js('''const {ChatSpeech}=await import(ROOT_URI+'/chat-speech.js');const {saveModelDraft}=await import(ROOT_URI+'/model-selector.js');const store=new Map();globalThis.sessionStorage={getItem:k=>store.get(k)||null,setItem:(k,v)=>store.set(k,v),removeItem:k=>store.delete(k)};
const client={session:{installation_id:'one',project_id:'project'}},screen={client,current:{id:'chat',speech_settings:{}},message:'Old draft',h:{render:()=>{}},drafts:{records:new Map([['text',{loaded:true,dirty:false,revision:4}]]),scope:()=> 'text',queue:(_kind,text)=>{screen.saved=text;}}};saveModelDraft(client,'chat','dictation:chat',{inserted:['task'],draft:{text:'Old draft\\n\\nRecognized words',revision:4}});
const speech=new ChatSpeech(screen);speech.configure({profiles:[]});await speech.consumeSelection();if(screen.message!=='Old draft\\n\\nRecognized words'||screen.saved!==screen.message)throw Error('Reload lost dictation before draft ACK');
screen.message='Newer saved draft';screen.drafts.records.get('text').revision=5;await speech.consumeSelection();if(screen.message!=='Newer saved draft')throw Error('Dictation receipt overwrote a newer draft');''')


def test_unprepared_read_aloud_does_not_repeat_setup_or_technical_footers_in_every_reply():
    js('''const {ChatSpeech}=await import(ROOT_URI+'/chat-speech.js');const screen={current:{id:'chat',speech_settings:{tts_profile:'auto'},read_aloud_cards:[]},client:{},h:{render:()=>{}}},speech=new ChatSpeech(screen);speech.configure({profiles:[]});const message={id:'reply',role:'assistant',content:'Completed text',end_confirmed:true};if(speech.message(message)!=='')throw Error('Unready TTS repeats setup in every reply');
screen.current.read_aloud_cards=[{id:'speech',message_id:'reply',state:'succeeded',end_confirmed:true,profile_id:'private-profile',engine:'private-engine',engine_version:'version',placement:'host',result:{audio:'media:source'}}];const html=speech.message(message);if(!html.includes('Completed')||!html.includes('Open speech task')||html.includes('private-profile')||html.includes('private-engine')||html.includes('END'))throw Error('Speech result leaks technical footer or hides saved trace');''')


def test_hidden_page_releases_microphone_even_when_animation_frames_are_paused():
    js('''const {Microphone}=await import(ROOT_URI+'/microphone.js');let hidden,stops=0,removed=0;globalThis.document={visibilityState:'visible',getElementById:()=>null,addEventListener:(event,handler)=>hidden=handler,removeEventListener:()=>removed++};globalThis.requestAnimationFrame=()=>1;globalThis.cancelAnimationFrame=()=>{};
Object.defineProperty(globalThis,'navigator',{value:{mediaDevices:{getUserMedia:async()=>({getTracks:()=>[{stop:()=>stops++}]})}},configurable:true});globalThis.MediaRecorder=class{static isTypeSupported(){return true;}constructor(){this.state='inactive';}start(){this.state='recording';}stop(){this.state='inactive';}};
const mic=new Microphone(()=>{},()=>{throw Error('Hidden recording submitted');});await mic.start();document.visibilityState='hidden';hidden();if(stops!==1||!removed||mic.state!=='error'||mic.stream)throw Error('Hidden page retained microphone without animation frames');''')


def test_speech_save_failure_is_visible_in_the_open_drawer_and_success_clears_it():
    js('''const {ChatSpeech}=await import(ROOT_URI+'/chat-speech.js');let fail=true;const screen={current:{id:'chat',speech_settings:{auto_send:false}},settingsOpen:true,settingsSection:'speech',error:'',h:{owner:()=>1,owns:()=>true,render:()=>{}},client:{call:async()=>{if(fail)throw {publicMessage:'Choose a compatible speech model.'};return {auto_send:false,speed:1};},isSessionLoss:()=>false}};
const speech=new ChatSpeech(screen);speech.configure({profiles:[]});await speech.action('speech-save');if(screen.settingsError!=='Choose a compatible speech model.'||screen.error)throw Error('Speech error hidden outside modal');fail=false;await speech.action('speech-reset');if(screen.settingsError||!screen.settingsNotice.includes('defaults copied'))throw Error('Successful reset kept stale error');''')
