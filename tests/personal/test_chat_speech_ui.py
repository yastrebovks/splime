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
