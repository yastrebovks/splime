import {ui as interfaceText} from './ui-copy.js';
import {chatService} from './chat-controls.js';
import {escapeText as e,operationKey} from './client.js';
import {uploadMedia} from './media-upload.js';
import {Microphone} from './microphone.js';
import {t} from './studio-messages.js';
import {speechFields} from './speech-fields.js';
import {modelStatus,modelLibraryURL,returnedModel,clearReturnedModel,saveModelDraft,readModelDraft,clearModelDraft} from './model-selector.js';
const url=ref=>'/personal/v1/media/'+encodeURIComponent(ref);
const icon=name=>`<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true" focusable="false">${name==='mic'?'<rect x="9" y="2" width="6" height="12" rx="3"/><path d="M5 10v2a7 7 0 0 0 14 0v-2M12 19v3M8 22h8"/>':name==='stop'?'<rect x="6" y="6" width="12" height="12" rx="1"/>':'<path d="m6 6 12 12M18 6 6 18"/>'}</svg>`;
import {composerDraft} from './chat-drafts.js';
export class ChatSpeech {
 constructor(screen){this.screen=screen;this.profiles=[];this.pending=new Map();this.delivering=new Set();this.inserted=new Set();this.mic=new Microphone(()=>screen.h.render(),file=>this.transcribe(file));}
 configure(catalog){this.profiles=catalog.profiles||[];const id=this.screen.current?.id;if(this.chat!==id){this.retire();this.chat=id;this.draft={...this.screen.current?.speech_settings};this.inserted=new Set(readModelDraft(this.screen.client,'chat','dictation:'+id)?.inserted||[]);}}
 ready(task){return this.profiles.filter(p=>modelStatus(p,task).ready);}
 selectedReady(task){const key=task==='asr.transcribe'?'dictation_profile':'tts_profile',id=this.screen.current?.speech_settings?.[key]||'auto';return id==='auto'?this.ready(task).length>0:modelStatus(this.profiles.find(p=>p.id===id),task).ready;}
 retire(){this.pending.clear();this.delivering.clear();this.inserted.clear();this.transfer?.abort();this.uploading=false;this.uploadPhase=null;this.mic?.cancel(false);this.chat=null;}
 async choose(task){const s=this.screen,c=s.current;if(!c||this.busy()||this.uploading)return;saveModelDraft(s.client,'chat','speech:'+c.id,{message:s.message,attachments:s.attachments||[],speechDraft:this.draft,settingsDraft:s.settingsDraft,systemDraft:s.systemDraft});const key=task==='asr.transcribe'?'dictation_profile':'tts_profile';if(globalThis.history?.replaceState)history.replaceState(null,'','#chat/'+c.id+'?speech='+(task==='asr.transcribe'?'asr':'tts'));s.h.open(modelLibraryURL({consumer:'chat',task,returnTo:'chat/'+c.id+'?speech='+(task==='asr.transcribe'?'asr':'tts'),model:this.draft?.[key]==='auto'?undefined:this.draft?.[key]}));}
 async consumeSelection(){const s=this.screen,c=s.current;if(!c)return;this.restoreDeliveryDraft();const query=new URLSearchParams((globalThis.location?.hash||'').split('?')[1]||''),kind=query.get('speech');if(!['asr','tts'].includes(kind))return;const task=kind==='asr'?'asr.transcribe':'tts.speak',selected=returnedModel({consumer:'chat',task}),saved=readModelDraft(s.client,'chat','speech:'+c.id);if(saved){s.message=saved.message||'';s.attachments=saved.attachments||[];s.settingsDraft=saved.settingsDraft??s.settingsDraft;s.systemDraft=saved.systemDraft??s.systemDraft;this.draft={...c.speech_settings,...saved.speechDraft};}s.settingsOpen=true;s.settingsSection='speech';if(!selected)return;const status=modelStatus(this.profiles.find(p=>p.id===selected),task);if(!status.compatible){s.settingsNotice=status.reason;return;}const owner=s.h.owner(),settings=await s.client.call('/chats/'+c.id+'/speech/settings',{method:'POST',body:{[kind==='asr'?'dictation_profile':'tts_profile']:selected,...(kind==='tts'?{voice:''}:{})}});if(!s.h.owns(owner)||s.current?.id!==c.id)return;c.speech_settings=settings;this.draft={...settings,...this.draft,[kind==='asr'?'dictation_profile':'tts_profile']:selected,...(kind==='tts'?{voice:''}:{})};s.settingsNotice=status.ready?'Speech model selected for this chat.':'Speech model selected. Prepare this exact variant before recording.';clearReturnedModel();if(globalThis.history?.replaceState){const [route,q='']=location.hash.split('?'),p=new URLSearchParams(q);p.delete('speech');history.replaceState(null,'',route+(p.size?'?'+p:''));}clearModelDraft(s.client,'chat','speech:'+c.id);}
 input(target){if(!target.dataset?.chatSpeech)return false;const key=target.dataset.chatSpeech;this.draft={...this.screen.current.speech_settings,...this.draft,[key]:target.type==='checkbox'?target.checked:key==='speed'?Number(target.value):target.value};if(key==='tts_profile'){this.draft.voice='';this.screen.h.render();}return true;}
 async action(action,id){
  if(!['dictation-record','dictation-stop','dictation-cancel','dictation-upload-cancel','dictation-insert','speech-save','speech-reset','speech-choose-asr','speech-choose-tts','read-aloud'].includes(action))return false;
  const s=this.screen,owner=s.h.owner(),chat=s.current.id;
  try{
   if(action.startsWith('speech-choose-')){await this.choose(action.endsWith('asr')?'asr.transcribe':'tts.speak');return true;}
   if(action==='dictation-record'){if(this.uploading||s.current?.dictation_cards?.some(r=>!r.end_confirmed))return true;if(!this.selectedReady('asr.transcribe')){s.settingsOpen=true;s.settingsSection='speech';s.settingsNotice='Choose and prepare a dictation model. The chat model is not used for speech recognition.';s.h.render();return true;}this.recordAuto=!!s.current.speech_settings?.auto_send;await this.mic.start();return true;}
   if(action==='dictation-stop'){this.mic.stop();return true;}
   if(action==='dictation-cancel'){this.mic.cancel();return true;}
   if(action==='dictation-upload-cancel'){if(this.uploadPhase==='upload'){this.transfer?.abort();s.settingsNotice='Recording upload cancelled. Your draft is kept.';}return true;}
   if(action==='speech-save'||action==='speech-reset'){if(this.saving)return true;this.saving=true;s.h.render();try{const settings=await s.client.call('/chats/'+chat+'/speech/settings',{method:'POST',body:action==='speech-reset'?{reset:true}:this.draft});if(s.h.owns(owner)&&s.current?.id===chat){s.current.speech_settings=settings;this.draft={...settings};s.settingsError='';s.settingsNotice=action==='speech-reset'?'Current defaults copied to this chat.':'Speech settings saved for this chat.';}}finally{this.saving=false;if(s.h.owns(owner)&&s.current?.id===chat)s.h.render();}return true;}
   if(action==='dictation-insert'){await this.deliver(id,false);return true;}
   if(action==='read-aloud'){const current=await s.client.call('/chats/'+chat+'/speech/read-aloud',{method:'POST',body:{message_id:id,operation_id:operationKey()}});if(s.h.owns(owner)&&s.current?.id===chat){s.current=current;s.h.render();s.schedule();}return true;}
  }catch(error){if(s.h.owns(owner)&&s.current?.id===chat&&!s.client.isSessionLoss(error)){const message=error.publicMessage||error.message||'The speech action could not be confirmed. Check its saved task.';if(s.settingsOpen&&s.settingsSection==='speech')s.settingsError=message;else s.error=message;s.h.render();}}
  return true;
 }
 async transcribe(file){
  const s=this.screen,owner=s.h.owner(),chat=this.chat,auto=this.recordAuto;
  if(!chat||s.current?.id!==chat)return;
  if(this.uploading)return;
  this.uploading=true;this.uploadPhase='upload';this.transfer=new AbortController();s.settingsNotice='Uploading recorded dictation…';s.h.render();
  try{
   const media=await uploadMedia(s.client,file,{signal:this.transfer.signal});
   if(!s.h.owns(owner)||s.current?.id!==chat||this.chat!==chat)return;
   this.uploadPhase='starting';s.h.render();
   const current=await s.client.call('/chats/'+chat+'/speech/dictation',{method:'POST',body:{media_ref:media.media_ref,operation_id:operationKey()}});
   if(!s.h.owns(owner)||s.current?.id!==chat||this.chat!==chat)return;
   s.current=current;this.pending.set(current.dictation_cards.at(-1).id,auto);s.settingsNotice='Transcribing dictation. Your existing draft is kept.';s.h.render();s.schedule();
  }catch(error){if(s.h.owns(owner)&&s.current?.id===chat&&!s.client.isSessionLoss(error)&&error.name!=='AbortError'){s.error=error.publicMessage||'The dictation could not start. Check its task before trying again.';s.h.render();}}
  finally{if(s.current?.id===chat&&this.chat===chat){this.uploading=false;this.uploadPhase=null;s.h.render();}}
 }
 async completed(){for(const row of this.screen.current?.dictation_cards||[])if(row.end_confirmed&&this.pending.has(row.id)){
  const auto=this.pending.get(row.id);this.pending.delete(row.id);
  if(row.result?.text?.trim())await this.deliver(row.id,auto&&row.state==='succeeded');
  else{this.screen.settingsNotice=row.state==='succeeded'?'No speech detected. Check the recording and microphone level, then try again. Your existing draft is kept.':row.state==='cancelled'?'Dictation stopped without transcribed text. Your existing draft is kept.':'Dictation could not finish. Open its saved task for details. Your existing draft is kept.';this.screen.h.render();}
 }}
 async deliver(id,send){
  if(this.delivering.has(id)||this.inserted.has(id))return;
  const s=this.screen,owner=s.h.owner(),chat=s.current.id;
  this.delivering.add(id);s.h.render();
  try{const response=await s.client.call('/chats/'+chat+'/speech/deliver',{method:'POST',body:{task_id:id,send}});
   if(!s.h.owns(owner)||s.current?.id!==chat||this.chat!==chat)return;
   s.current=response.chat;const d=response.delivery;
   if(d.sent)s.settingsNotice='Dictated text sent once. Your other draft is kept.';
   else if(d.status==='send_unconfirmed')s.settingsNotice='Automatic send is unconfirmed and will not be repeated. Check the conversation; the saved dictation remains available.';
   else{s.message+=(s.message?'\n\n':'')+d.text;s.drafts?.snapshot();s.settingsNotice='Dictation inserted as editable text. Choose Send when ready.';}
   this.inserted.add(id);const receipt={...readModelDraft(s.client,'chat','dictation:'+chat),inserted:[...this.inserted]};if(!d.sent&&d.status!=='send_unconfirmed'){const record=s.drafts?.records?.get(s.drafts.scope('text',chat));receipt.draft={text:s.message,revision:record?.revision??null};}saveModelDraft(s.client,'chat','dictation:'+chat,receipt);
   s.h.render();s.schedule();
  }catch(error){if(s.h.owns(owner)&&s.current?.id===chat&&!s.client.isSessionLoss(error)){s.error=error.publicMessage||'Dictation delivery is unconfirmed. Check the saved task; it will not be sent again automatically.';s.h.render();}}finally{this.delivering.delete(id);if(s.h.owns(owner)&&s.current?.id===chat)s.h.render();}
 }
 restoreDeliveryDraft(){const s=this.screen,c=s.current,receipt=readModelDraft(s.client,'chat','dictation:'+c.id),draft=receipt?.draft,record=s.drafts?.records?.get(s.drafts.scope('text',c.id));if(draft&&typeof draft.text==='string'&&record?.loaded&&!record.dirty&&record.revision===draft.revision&&s.message!==draft.text){s.message=draft.text;s.drafts.queue('text',composerDraft(s),c.id);}}
 busy(){return ['permission','recording','stopping'].includes(this.mic.state);}
 controls(){
  const state=this.mic.state,running=this.uploading||this.screen.current?.dictation_cards?.some(r=>!r.end_confirmed),button=(action,label,glyph,disabled=false)=>`<button type="button" class="button secondary chat-tool-button chat-compact-control" data-chat="${action}" title="${e(label)}" aria-label="${e(label)}" ${disabled?'disabled':''}>${icon(glyph)}</button>`;
  if(state==='permission')return button('dictation-cancel',t('chat.micCancelPermission'),'cancel');
  if(state==='recording')return button('dictation-stop',t('chat.micStop'),'stop')+button('dictation-cancel',t('chat.micCancelRecording'),'cancel');
  if(state==='stopping')return button('dictation-stop',t('chat.micFinishing'),'stop',true);
  return button('dictation-record',t('chat.dictate'),'mic',running)+`<span class="personal-sr-only">Record dictation. ${this.screen.current?.speech_settings?.auto_send?'Automatic sending is enabled for this chat.':'Automatic sending is off.'}</span>`;
 }
 status(){
  const state=this.mic.state;
  if(state==='permission')return chatService(`<p>${e(t('chat.micWaiting'))}</p>`,{className:'chat-dictation-status',role:'status'});
  if(state==='recording'){const elapsed=Math.max(0,Math.floor((Date.now()-this.mic.started)/1000));return chatService(`<p role="status">${e(t('chat.micRecording'))} <output id="dictation-time" aria-live="off">${Math.floor(elapsed/60)}:${String(elapsed%60).padStart(2,'0')}</output> · ${e(t('chat.micLimit'))}</p><meter id="dictation-level" min="0" max="1" value="0" aria-label="${interfaceText("Microphone level")}"></meter>`,{className:'chat-dictation-status'});}
  if(state==='stopping')return chatService(`<p>${e(t('chat.micFinishingStatus'))}</p>`,{className:'chat-dictation-status',role:'status'});
  if(state==='error')return chatService(`<p>${e(this.mic.error)}</p>`,{className:'chat-dictation-status',level:'error',role:'alert'});
  if(this.uploading)return chatService(`<p>${this.uploadPhase==='upload'?`${e(t('chat.dictationUploading'))} <button type="button" class="button secondary" data-chat="dictation-upload-cancel">${e(t('chat.dictationCancelUpload'))}</button>`:e(t('chat.dictationStarting'))}</p>`,{className:'chat-dictation-status',role:'status'});
  if(this.screen.current?.dictation_cards?.some(r=>!r.end_confirmed))return chatService(`<p>${e(t('chat.dictationTranscribing'))}</p>`,{className:'chat-dictation-status',role:'status'});
  return this.screen.current?.speech_settings?.auto_send?chatService(`<p>${e(t('chat.dictationAutoEnabled'))}</p>`,{className:'chat-dictation-status',role:'status'}):'';
 }
 settings(){
  const prefs={...this.screen.current?.speech_settings,...this.draft};
  return `<section class="chat-speech-settings local-section" aria-labelledby="chat-speech-title"><h3 id="chat-speech-title" tabindex="-1">${e(t('chat.speechHeading'))}</h3><p>${e(t('chat.speechChatScope'))}</p>${speechFields(prefs,this.profiles,{remote:this.screen.current?.backend==='remote'})}<div class="local-actions"><button type="button" class="button secondary" data-chat="speech-choose-asr" ${this.busy()||this.uploading?'disabled':''}>${e(t('chat.speechChooseASR'))}</button><button type="button" class="button secondary" data-chat="speech-choose-tts" ${this.busy()||this.uploading?'disabled':''}>${e(t('chat.speechChooseTTS'))}</button></div><div class="local-actions"><button type="button" class="button secondary" data-chat="speech-save" ${this.saving?'disabled':''}>${e(t('chat.speechSave'))}</button><button type="button" class="button secondary" data-chat="speech-reset" ${this.saving?'disabled':''}>${e(t('chat.speechReset'))}</button></div><p><a href="#general">${interfaceText("Speech defaults for new chats in Settings")}</a></p></section>`;
 }
 facts(row){
  const label=row.end_confirmed?({succeeded:'Completed',partial:'Partial result',cancelled:'Cancelled',failed:'Could not finish',interrupted:'Interrupted'})[row.state]||'Check saved task':({queued:'Queued',waiting_resources:'Waiting for resources',cancelling:'Stopping recognition…',unknown:'Check stop status',loading:'Preparing model'})[row.state]||'Working…';
  return chatService(`<p role="status">${e(label)}</p>${row.error?`<p role="alert">${e(String(row.error).slice(0,500))}</p>`:''}`,{level:row.error?'error':['unknown','partial','cancelled','interrupted'].includes(row.state)?'warning':'info'});
 }
 stopControls(row,label){return row.end_confirmed?'':`<button type="button" class="button secondary" data-chat-task-stop="${e(row.id)}" ${row.state==='cancelling'?'disabled':''}>${e(label)}</button>${['unknown','cancelling'].includes(row.state)?`<details><summary>${interfaceText("Stop options")}</summary><p>${interfaceText("Use only if the normal stop cannot be confirmed. This can affect other work sharing the model.")}</p><button type="button" class="button secondary" data-chat-task-stop="${e(row.id)}" data-chat-task-force="true">${interfaceText("Force stop model")}</button></details>`:''}`;}
 cards(){return (this.screen.current?.dictation_cards||[]).map(row=>`<article class="local-card chat-task-card" data-render-key="dictation-${e(row.id)}"><h3>${interfaceText("Dictation")}</h3>${this.facts(row)}${this.stopControls(row,'Stop recognition')}${row.end_confirmed&&row.result?.text?.trim()?`<button type="button" class="button secondary" data-chat="dictation-insert" data-id="${e(row.id)}" ${this.inserted.has(row.id)||this.delivering.has(row.id)?'disabled':''}>${this.inserted.has(row.id)?'Dictation inserted':'Insert dictated text'}</button>`:row.end_confirmed&&row.state==='succeeded'?chatService(`<p>${interfaceText("No speech detected. Check the recording and microphone level, then try again.")}</p>`,{level:'warning'}):''}<a href="#studio/asr.transcribe?run=${e(row.id)}">${interfaceText("Open dictation task")}</a></article>`).join('');}
 message(message){
  if(message.role!=='assistant'||!message.content||!message.end_confirmed)return '';
  const rows=(this.screen.current?.read_aloud_cards||[]).filter(r=>r.message_id===message.id),row=rows.at(-1),result=row?.result,ready=this.selectedReady('tts.speak');
  if(!ready&&!row)return '';
  return `${ready?`<button type="button" class="button secondary chat-icon" data-chat="read-aloud" data-id="${e(message.id)}" aria-label="${interfaceText("Read aloud")}" title="${interfaceText("Read aloud")}" ${(this.screen.current?.read_aloud_cards||[]).some(r=>!r.end_confirmed)?'disabled':''}><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M4 9h4l5-5v16l-5-5H4Z M17 8a6 6 0 0 1 0 8 M20 5a10 10 0 0 1 0 14"/></svg></button>`:''}${row?`<section class="chat-read-aloud" aria-label="${interfaceText("Read aloud result")}">${this.facts(row)}${this.stopControls(row,'Stop read aloud')}${result?`<audio controls preload="metadata" data-render-key="chat-speech-${e(row.id)}" src="${e(url(result.audio))}" aria-label="${interfaceText("Read aloud audio")}"></audio><a href="${e(url(result.audio))}" download="speech.wav">${interfaceText("Download WAV")}</a>`:''}<a href="#studio/tts.speak?run=${e(row.id)}">${interfaceText("Open speech task")}</a></section>`:''}`;
 }
}
