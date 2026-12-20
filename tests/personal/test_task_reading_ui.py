from .test_chat_ui2 import js


def test_page_error_is_described_at_pages_once_and_survives_render_until_fixed():
    js(r'''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');
globalThis.document={visibilityState:'hidden'};
const s=new TaskWorkspace({isSessionLoss:()=>false},{owner:()=>1,owns:()=>true,route:()=> 'studio/ocr.document',render:()=>{}});
s.activeTask='ocr.document';s.definitions=[{id:'ocr.document',ready_profiles:['glm']}];s.media=[{media_ref:'one',filename:'one.pdf',media_type:'application/pdf',bytes:12,pages:2}];
for(const range of ['3-1','1-3']){s.options.pages=range;
for(let repeat=0;repeat<2;repeat++){const html=s.executor('ocr.document');const local=html.match(/<p id="studio-pages-error"[^>]*>(.*?)<\/p>/)[1];const global=html.match(/<p id="studio-input-error"[^>]*>(.*?)<\/p>/)[1];
if(!local.startsWith('Pages:')||global||!html.includes('aria-invalid="true"'))throw Error('Pages error lost its field association or was duplicated');}}
s.options.pages='1-2';let html=s.executor('ocr.document');if(!html.includes('aria-invalid="false"')||s.pageError()||s.runDisabled('ocr.document')||s.media[0].media_ref!=='one')throw Error('Corrected range did not preserve reusable source');s.retire();''')


def test_reading_controls_send_the_selected_options_and_keep_task_drafts():
    js(r'''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');
const owner={};let route='studio/asr.transcribe',sent;
globalThis.document={getElementById:()=>null,querySelector:()=>null};globalThis.history={replaceState:()=>{}};
const s=new TaskWorkspace({call:async(path,options)=>{sent=options.body;return {id:'run',end_confirmed:true};}},{owner:()=>owner,owns:()=>true,route:()=>route,render:()=>{}});s.schedule=()=>{};
s.selectTask('asr.transcribe');s.definitions=[{id:'asr.transcribe',ready_profiles:['whisper-small'],profile_options:{'whisper-small':{}},languages:{'whisper-small':['en']}}];s.profile='whisper-small';s.media=[{media_ref:'input',media_type:'audio/wav',bytes:12}];
s.options.timestamps='word';s.options.vad=false;s.options.glossary='Splime\nlocal models';await s.run(owner);
if(sent.options.timestamps!=='word'||sent.options.vad!==false||sent.options.glossary.length!==2)throw Error('Selected ASR controls were discarded');
s.saveDraft();s.selectTask('ocr.document');s.selectTask('asr.transcribe');if(s.options.timestamps!=='word'||s.options.glossary!=='Splime\nlocal models')throw Error('Changing executors lost controls');
s.current=null;s.options.glossary='a'.repeat(129);sent=null;await s.run(owner);if(sent||!s.error.includes('Glossary'))throw Error('Invalid glossary reached dispatch');
s.selectTask('vision.describe');s.options.schema='[1,2]';if(!s.inputError('vision.describe').includes('schema'))throw Error('Non-object schema was accepted');''')


def test_transcript_search_pagination_escaping_word_seek_and_anonymous_rttm():
    js(r'''const {transcriptView,rttm}=await import(ROOT_URI+'/task-transcript.js');
const result={segments:Array.from({length:250},(_,i)=>({start:i,end:i+1,text:i===249?'needle <script>':'text',words:[{start:i,text:'word'}]}))};
let html=transcriptView(result,'needle',0,false);if(!html.includes('1 of 250 segments')||html.includes('<script>')||!html.includes('&lt;script&gt;'))throw Error('Search result was wrong or unsafe');
html=transcriptView(result,'',1,true);if(!html.includes('Page 2 of 3')||!html.includes('data-id="100"')||html.includes('data-tm="seek" data-id="0"'))throw Error('Pagination or word seek lost original timing');
const text=rttm({turns:[{start:1.25,end:2.5,speaker:'S1'}],speakers:[{id:'S1',label:'Private name'}]});if(text!=='SPEAKER recording 1 1.250 1.250 <NA> <NA> S1 <NA> <NA>\n'||text.includes('Private'))throw Error('RTTM identity or duration was wrong');''')


def test_studio_hub_filters_tools_and_displays_only_actual_ready_counts():
    js(r'''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');const s=new TaskWorkspace({},{});s.definitions=[{id:'asr.transcribe',ready_profiles:['one','two']}];s.hubReady=true;
let html=s.hub();if(!html.includes('2 Ready models')||html.includes('<h3>Read aloud</h3>'))throw Error('Ready filter invented model availability');s.hubQuery='image';if(!s.hub().includes('No tools match'))throw Error('Hub search ignored its filter');''')


def test_studio_pending_microphone_can_cancel_and_late_permission_cannot_replace_input():
    js(r'''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');
let grant,stopped=0;globalThis.document={visibilityState:'visible',getElementById:()=>null};Object.defineProperty(globalThis,'navigator',{value:{mediaDevices:{getUserMedia:()=>new Promise(resolve=>{grant=resolve;})}},configurable:true});
globalThis.MediaRecorder=class{static isTypeSupported(){return true;}};
const s=new TaskWorkspace({isSessionLoss:()=>false},{owner:()=>({}),owns:()=>true,route:()=> 'studio/asr.transcribe',render:()=>{}});s.selectTask('asr.transcribe');s.files=[{name:'kept.wav'}];
const request=s.action('record');if(s.microphone.state!=='permission'||!s.recording||!s.microphoneControls().includes('Cancel microphone request'))throw Error('Pending recording cannot be cancelled');
await s.action('record-cancel');grant({getTracks:()=>[{stop:()=>stopped++}]});await request;
if(stopped!==1||s.recording||s.files[0].name!=='kept.wav')throw Error('Late microphone permission retained capture or replaced a saved input');
s.current={end_confirmed:false};let asked=0;navigator.mediaDevices.getUserMedia=()=>{asked++;};await s.action('record');if(asked)throw Error('Active ASR allowed another microphone request');''')


def test_auto_keeps_speech_settings_and_offers_the_ready_languages_and_voices():
    js(r'''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');const {readingError}=await import(ROOT_URI+'/task-transcript.js');
const s=new TaskWorkspace({},{owner:()=>({}),owns:()=>true,render:()=>{}});s.definitions=[{id:'asr.transcribe',recommended:'giga',ready_profiles:['giga','whisper'],profile_options:{giga:{chunk_seconds:20},whisper:{}}},{id:'tts.speak',recommended:'en',ready_profiles:['en','ru'],profile_options:{en:{default_voice:'english',voices:[{id:'english',locale:'en-US'}]},ru:{voices:[{id:'russian',locale:'ru-RU'}]}}}];s.profile='auto';
if(s.taskSettings('asr.transcribe').chunk_seconds||s.speechSettings().voices.length!==2)throw Error('Auto silently inherited only the first model’s speech controls');
s.profile='giga';s.options.glossary='Term';if(!readingError('asr.transcribe',s.options,s.taskSettings('asr.transcribe')))throw Error('Unsupported glossary was silently discarded');
await s.action('reading-reset');if(s.options.glossary||!s.options.vad)throw Error('Explicit reset did not restore supported settings');''')


def test_empty_asr_is_readable_without_claiming_silence_before_end():
    js(r'''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');const s=new TaskWorkspace({},{});
const row={id:'silence',source:'Studio',task:'asr.transcribe',state:'succeeded',end_confirmed:true,result:{text:'',segments:[],duration_s:2,language:'en'}};
let html=s.result(row);if(!html.includes('No speech detected')||!html.includes('Check the recording')||html.includes('&quot;segments&quot;')||html.includes('"segments"'))throw Error('Empty successful ASR displays raw JSON or no next step');
if(!html.includes('Reuse input and settings'))throw Error('Silence lost its reusable source');
html=s.result({...row,state:'running',end_confirmed:false});if(html.includes('No speech detected')||!html.includes('No speech transcribed yet'))throw Error('An unfinished recording was declared silent');''')


def test_identified_speakers_show_seek_controls_with_transcript():
    js(r'''import assert from 'node:assert/strict';
const {transcriptView}=await import(ROOT_URI+'/task-transcript.js');
const result={text:'Ready',segments:[{start:5,end:6,speaker:'A',text:'Ready'}]};
assert.doesNotMatch(transcriptView(result),/<details[^>]* open/);
result.speakers=[{id:'A',label:'Presenter'}];
const html=transcriptView(result);
assert.match(html,/<details class="task-transcript-timing" open>/);
assert.match(html,/data-tm="seek" data-id="5"/);
assert.match(html,/<strong>Presenter<\/strong>/);''')
