import {escapeText as e,operationKey} from './client.js';
import {uploadMedia} from './media-upload.js';
import {Microphone} from './microphone.js';
import {taskFacts} from './task-workspace.js';
const url=ref=>'/personal/v1/media/'+encodeURIComponent(ref);
export class ChatSpeech {
 constructor(screen){this.screen=screen;this.profiles=[];this.pending=new Map();this.mic=new Microphone(()=>screen.h.render(),file=>this.transcribe(file));}
 configure(catalog){this.profiles=catalog.profiles||[];const id=this.screen.current?.id;if(this.chat!==id){this.retire();this.chat=id;this.draft={...this.screen.current?.speech_settings};}}
 ready(task){return this.profiles.filter(p=>p.state==='ready'&&(p.ready_tasks||Object.keys(p.tasks)).includes(task));}
 retire(){this.pending.clear();this.transfer?.abort();this.uploading=false;this.mic?.cancel(false);this.chat=null;}
 input(target){if(!target.dataset?.chatSpeech)return false;const key=target.dataset.chatSpeech;this.draft={...this.screen.current.speech_settings,...this.draft,[key]:target.type==='checkbox'?target.checked:key==='speed'?Number(target.value):target.value};if(key==='tts_profile'){this.draft.voice='';this.screen.h.render();}return true;}
 async action(action,id){
  if(!['dictation-record','dictation-stop','dictation-cancel','dictation-insert','speech-save','read-aloud'].includes(action))return false;
  const s=this.screen,owner=s.h.owner(),chat=s.current.id;
  try{
   if(action==='dictation-record'){this.recordAuto=!!s.current.speech_settings?.auto_send;await this.mic.start();return true;}
   if(action==='dictation-stop'){this.mic.stop();return true;}
   if(action==='dictation-cancel'){this.mic.cancel();return true;}
   if(action==='speech-save'){const settings=await s.client.call('/chats/'+chat+'/speech/settings',{method:'POST',body:this.draft});if(s.h.owns(owner)&&s.current?.id===chat){s.current.speech_settings=settings;this.draft={...settings};s.settingsNotice='Speech settings saved.';s.h.render();}return true;}
   if(action==='dictation-insert'){await this.deliver(id,false);return true;}
   if(action==='read-aloud'){const current=await s.client.call('/chats/'+chat+'/speech/read-aloud',{method:'POST',body:{message_id:id,operation_id:operationKey()}});if(s.h.owns(owner)&&s.current?.id===chat){s.current=current;s.h.render();s.schedule();}return true;}
  }catch(error){if(s.h.owns(owner)&&s.current?.id===chat&&!s.client.isSessionLoss(error)){s.error=error.publicMessage||error.message||'The speech action could not be confirmed. Check its saved task.';s.h.render();}}
  return true;
 }
 async transcribe(file){
  const s=this.screen,owner=s.h.owner(),chat=this.chat,auto=this.recordAuto;
  if(!chat||s.current?.id!==chat)return;
  this.uploading=true;this.transfer=new AbortController();s.settingsNotice='Uploading recorded dictation…';s.h.render();
  try{
   const media=await uploadMedia(s.client,file,{signal:this.transfer.signal});
   if(!s.h.owns(owner)||s.current?.id!==chat||this.chat!==chat)return;
   const current=await s.client.call('/chats/'+chat+'/speech/dictation',{method:'POST',body:{media_ref:media.media_ref,operation_id:operationKey()}});
   if(!s.h.owns(owner)||s.current?.id!==chat||this.chat!==chat)return;
   s.current=current;this.pending.set(current.dictation_cards.at(-1).id,auto);s.settingsNotice='Transcribing dictation. Your existing draft is kept.';s.h.render();s.schedule();
  }catch(error){if(s.h.owns(owner)&&s.current?.id===chat&&!s.client.isSessionLoss(error)){s.error=error.publicMessage||'The dictation could not start. Check its task before trying again.';s.h.render();}}
  finally{if(s.current?.id===chat&&this.chat===chat){this.uploading=false;s.h.render();}}
 }
 async completed(){for(const row of this.screen.current?.dictation_cards||[])if(row.end_confirmed&&this.pending.has(row.id)){
  const auto=this.pending.get(row.id);this.pending.delete(row.id);
  if(row.result?.text?.trim())await this.deliver(row.id,auto&&row.state==='succeeded');
  else{this.screen.settingsNotice=row.state==='succeeded'?'No speech detected. Check the recording and microphone level, then try again. Your existing draft is kept.':row.state==='cancelled'?'Dictation stopped without transcribed text. Your existing draft is kept.':'Dictation could not finish. Open its saved task for details. Your existing draft is kept.';this.screen.h.render();}
 }}
 async deliver(id,send){
  const s=this.screen,owner=s.h.owner(),chat=s.current.id;
  try{const response=await s.client.call('/chats/'+chat+'/speech/deliver',{method:'POST',body:{task_id:id,send}});
   if(!s.h.owns(owner)||s.current?.id!==chat||this.chat!==chat)return;
   s.current=response.chat;const d=response.delivery;
   if(d.sent)s.settingsNotice='Dictated text sent once. Your other draft is kept.';
   else if(d.status==='send_unconfirmed')s.settingsNotice='Automatic send is unconfirmed and will not be repeated. Check the conversation; the saved dictation remains available.';
   else{s.message+=(s.message?'\n\n':'')+d.text;s.settingsNotice='Dictation inserted as editable text. Choose Send when ready.';}
   s.h.render();s.schedule();
  }catch(error){if(s.h.owns(owner)&&s.current?.id===chat&&!s.client.isSessionLoss(error)){s.error=error.publicMessage||'Dictation delivery is unconfirmed. Check the saved task; it will not be sent again automatically.';s.h.render();}}
 }
 busy(){return ['permission','recording'].includes(this.mic.state);}
 controls(){
  const ready=this.ready('asr.transcribe'),state=this.mic.state,running=this.uploading||this.screen.current?.dictation_cards?.some(r=>!r.end_confirmed);
  return `<div class="chat-dictation" aria-label="Dictation">${ready.length?state==='permission'?'<p role="status">Waiting for microphone permission. Allow access in the browser or cancel.</p><button type="button" class="button secondary" data-chat="dictation-cancel">Cancel microphone request</button>':state==='recording'?'<p role="status">Recording <output id="dictation-time">0:00</output> · up to 3 minutes</p><meter id="dictation-level" min="0" max="1" value="0" aria-label="Microphone level"></meter><button type="button" class="button secondary" data-chat="dictation-stop">Stop dictation</button><button type="button" class="button secondary" data-chat="dictation-cancel">Cancel recording</button>':`<button type="button" class="button secondary" data-chat="dictation-record" ${running?'disabled':''}>Record dictation</button>${running?'<p>Wait for the current dictation or stop its task below.</p>':''}`:'<a class="button secondary" href="#studio/asr.transcribe">Set up dictation</a>'}${this.mic.error&&state==='error'?`<p role="alert">${e(this.mic.error)}</p>`:''}${this.screen.current?.speech_settings?.auto_send?'<p>Automatic sending is enabled for new dictation in this chat.</p>':'<p>Dictated text stays editable. Automatic sending is off.</p>'}</div>`;
 }
 settings(){
  const prefs={...this.screen.current?.speech_settings,...this.draft},tts=this.ready('tts.speak'),asr=this.ready('asr.transcribe'),chosen=tts.find(p=>p.id===prefs.tts_profile)||tts[0],voices=chosen?.tasks?.['tts.speak']?.voices||[];
  const select=(key,label,profiles)=>`<label>${label}<select aria-label="${label}" data-chat-speech="${key}"><option value="auto">Auto · pinned at task start</option>${profiles.map(p=>`<option value="${e(p.id)}" ${prefs[key]===p.id?'selected':''}>${e(p.title)}</option>`).join('')}</select></label>`;
  return `<details class="chat-speech-settings"><summary>Speech and dictation settings</summary>${select('dictation_profile','Dictation model',asr)}${select('tts_profile','Read aloud model',tts)}<label>Read aloud voice<select aria-label="Read aloud voice" data-chat-speech="voice"><option value="">Model default</option>${[...new Set(voices.map(v=>v.locale))].map(locale=>`<optgroup label="${e(new Intl.DisplayNames(['en'],{type:'language'}).of(locale))}">${voices.filter(v=>v.locale===locale).map(v=>`<option value="${e(v.id)}" ${prefs.voice===v.id?'selected':''}>${e(v.title)}</option>`).join('')}</optgroup>`).join('')}</select></label><label>Read aloud speed<input type="range" min="0.5" max="2" step="0.05" value="${e(prefs.speed||1)}" aria-label="Read aloud speed" data-chat-speech="speed"></label><label><input type="checkbox" data-chat-speech="auto_send" ${prefs.auto_send?'checked':''}>Send dictated text automatically</label><p>Off by default. When enabled, new successful dictation is sent once to this chat’s model${this.screen.current?.backend==='remote'?' and leaves this computer for the remote provider':''}. Reconnect never repeats a send. Changes apply after Save.</p><button type="button" class="button secondary" data-chat="speech-save">Save speech settings</button></details>`;
 }
 cards(){return (this.screen.current?.dictation_cards||[]).map(row=>`<article class="local-card chat-task-card"><h3>Dictation</h3>${taskFacts(row)}${!row.end_confirmed?`<button type="button" class="button secondary" data-chat-task-stop="${e(row.id)}">Stop</button>${['unknown','cancelling'].includes(row.state)?`<button type="button" class="button secondary" data-chat-task-stop="${e(row.id)}" data-chat-task-force="true">Force stop model</button>`:''}`:row.result?.text?.trim()?`<button type="button" class="button secondary" data-chat="dictation-insert" data-id="${e(row.id)}">Insert dictated text</button>`:row.state==='succeeded'?'<p>No speech detected. Check the recording and microphone level, then try again.</p>':''}<a href="#studio/asr.transcribe?run=${e(row.id)}">Open dictation task</a></article>`).join('');}
 message(message){
  if(message.role!=='assistant'||!message.content||!message.end_confirmed)return '';
  const rows=(this.screen.current?.read_aloud_cards||[]).filter(r=>r.message_id===message.id),row=rows.at(-1),result=row?.result;
  return `${this.ready('tts.speak').length?`<button type="button" class="button secondary" data-chat="read-aloud" data-id="${e(message.id)}" ${(this.screen.current?.read_aloud_cards||[]).some(r=>!r.end_confirmed)?'disabled':''}>Read aloud</button>`:'<a href="#studio/tts.speak">Set up read aloud</a>'}${row?`<section class="chat-read-aloud" aria-label="Read aloud result">${taskFacts(row)}${!row.end_confirmed?`<button type="button" class="button secondary" data-chat-task-stop="${e(row.id)}">Stop read aloud</button>${['unknown','cancelling'].includes(row.state)?`<button type="button" class="button secondary" data-chat-task-stop="${e(row.id)}" data-chat-task-force="true">Force stop model</button>`:''}`:''}${result?`<audio controls preload="metadata" data-render-key="chat-speech-${e(row.id)}" src="${e(url(result.audio))}" aria-label="Read aloud audio"></audio><a href="${e(url(result.audio))}" download="speech.wav">Download WAV</a>`:''}<a href="#studio/tts.speak?run=${e(row.id)}">Open speech task</a></section>`:''}`;
 }
}
