// A single compare-and-set covers text, attachments, the edit target and
// the suspended next message. Plain text retains its full byte budget.
import {clearModelDraft} from './model-selector.js';
const marker='@splime/composer/2:';
function files(list){
 return (list||[]).map(m=>Object.fromEntries(['media_ref','name','filename','media_type','bytes','duration_s','width','height','inputField','inputVersion','selection'].filter(k=>m[k]!=null).map(k=>[k,m[k]])));
}
export function restorableFile(m){
 return !!m&&typeof m.media_ref==='string'&&/^media:[a-f0-9]{64}(?:\.[a-f0-9-]{36})?$/.test(m.media_ref)
  &&typeof m.media_type==='string'&&typeof (m.name||m.filename)==='string';
}
function checkedFiles(list){
 if(!Array.isArray(list)||list.length>16||list.some(m=>!restorableFile(m)))throw Error('draft_read_unconfirmed');
 return files(list);
}
export function composerDraft(s){
 const text=s.message||'',pending=!!(s.hasUploading?.()||s.incompleteFiles);
 if(!pending&&!s.editing&&!s.attachments?.length&&!s.editPrefix&&!text.startsWith(marker))return text;
 return marker+JSON.stringify({text,pending,files:files(s.attachments),edit:s.editing?s.editTarget:null,
  previous:s.editing?s.suspendedDraft:null,prefix:s.editPrefix||null,step:s.editStep||null});
}
function unpack(raw){
 if(!raw.startsWith(marker))return {text:raw,files:[]};
 const data=JSON.parse(raw.slice(marker.length));
 if(typeof data?.text!=='string'||(data.edit&&(!data.edit.user||!data.edit.tail||typeof data.previous?.text!=='string')))throw Error('draft_read_unconfirmed');
 data.files=checkedFiles(data.files);
 if(data.previous)data.previous.files=checkedFiles(data.previous.files);
 return data;
}
export function repeatKey(task){return JSON.stringify([task.id,task.published.version,task.run_id]);}
// Reserve a field when the file is chosen, independent of completion order.
// Legacy unlabelled files are assigned once in the order shown.
export function replayFiles(task,items){
 const version=task?.published?.version;
 const fields=(task?.published?.fields||[]).filter(f=>f.type==='file');
 const slots=new Map(),extra=[];
 for(const item of items){
  if(item.inputField&&item.inputVersion===version&&fields.some(f=>f.id===item.inputField)&&!slots.has(item.inputField))slots.set(item.inputField,item);
  else extra.push(item);
 }
 for(const file of [...extra]){
  if(file.inputField)continue;
  const free=fields.find(f=>!slots.has(f.id));
  if(!free)break;
  file.inputField=free.id;file.inputVersion=version;
  slots.set(free.id,file);extra.splice(extra.indexOf(file),1);
 }
 return {fields,slots,extra};
}
export function formKey(task){
 if(task?.published)return 'repeat-'+task.published.version+'-'+task.run_id;
 return task?.save_form?.run_id?'save-'+task.save_form.run_id:null;
}
/** Event-driven owner drafts in the existing private, revisioned input store. */
export class ChatDrafts {
 constructor(screen){this.gone=new Set();this.s=screen;this.records=new Map();this.readyChat=null;this.disposed=false;}
 enabled(){const id=this.s.client.session?.installation_id;if(!this.installation&&id)this.installation=id;return !this.disposed&&!!id&&id===this.installation;}
 scope(kind,chat=this.s.current?.id){
  if(kind==='text')kind='composer-v2';
  else if(kind==='legacy-text')kind='text';
  const task=chat===this.s.current?.id&&this.s.current?.task?.draft_scope;
  return chat?'chat-'+chat+'-'+(task?task+'-':'')+kind:null;
 }
 record(scope){if(!this.records.has(scope))this.records.set(scope,{scope,text:'',revision:0,loaded:false,dirty:false,saving:false,error:'',timer:null});return this.records.get(scope);}
 async read(scope){const row=this.record(scope);if(!this.enabled()||row.loaded)return row;if(row.reading)return row.reading;
  row.reading=(async()=>{const saved=await this.s.client.call('/input-drafts/'+encodeURIComponent(scope));if(typeof saved?.text!=='string'||!Number.isInteger(saved.revision))throw Error('draft_read_unconfirmed');row.revision=saved.revision;if(!row.dirty)row.text=saved.text;row.loaded=true;return row;})();
  try{return await row.reading;}finally{row.reading=null;}
 }
 deleted(chat){
  this.gone.add(chat);
  for(const k of ['from','dictation','settings','speech','send','workspace'])clearModelDraft(this.s.client,'chat',k+':'+chat);
  this.s.sendReceipts?.delete(chat);
  for(const row of this.records.values())if(row.scope.startsWith('chat-'+chat+'-')){
   clearTimeout(row.timer);row.timer=null;row.deleted=true;row.error='Chat deleted. Copy the text to keep it.';row.compare=null;
   if(row.scope===this.savedScope)this.savedScope=null;
  }
 }
 issue(){return this.records.get(this.scope('text'));}
 queue(kind,text,chat=this.s.current?.id){if(!this.enabled()||!chat||this.gone.has(chat))return;const row=this.record(this.scope(kind,chat));if(row.text===text&&(row.dirty||row.loaded))return;row.text=text;row.dirty=true;if(row.conflict)return;clearTimeout(row.timer);row.timer=setTimeout(()=>{row.timer=null;this.save(row);},180);this.notify(chat);}
 notify(chat){if(this.redraw)return;this.redraw=true;queueMicrotask(()=>{this.redraw=false;if(this.enabled()&&this.s.current?.id===chat&&this.s.h.route?.().startsWith('chat/'))this.s.h.render();});}
 async flushComposer(){
  this.snapshot();
  const row=this.records.get(this.scope('text'));
  if(row)await this.save(row);
 }
 snapshot(){if(!this.enabled()||this.s.current?.id!==this.readyChat||this.s.busy)return;this.queue('text',composerDraft(this.s));}
 async save(row){if(!this.enabled()||!row.dirty||row.saving||row.conflict||row.deleted)return;clearTimeout(row.timer);row.timer=null;row.saving=true;const installation=this.s.client.session.installation_id;
  try{const unseen=!row.loaded;
   await this.read(row.scope);
   // A form created since the initial page read has no known base revision.
   if(unseen&&row.revision&&row.dirty)throw {code:'revision_conflict'};
   if(!this.enabled()||row.deleted||this.s.client.session?.installation_id!==installation)return;const text=row.text;
   const saved=await this.s.client.call('/input-drafts/'+encodeURIComponent(row.scope),{method:'PUT',body:{expected_revision:row.revision,text}});
   if(row.deleted||!this.enabled())return;
   if(!Number.isInteger(saved?.revision))throw Error('draft_save_unconfirmed');row.revision=saved.revision;row.error='';row.dirty=row.text!==text;
   if(!this.disposed&&row.scope===this.scope('text')&&!row.dirty){
    clearTimeout(this.hideSaved);this.savedScope=text?row.scope:null;
    if(text)this.hideSaved=setTimeout(()=>{this.savedScope=null;if(!this.disposed&&row.scope===this.scope('text'))this.notify(this.readyChat);},2200);
   }
  }catch(error){
   const chat=row.scope.slice(5,41);
   if(error.code==='missing_entity'||error.status===404)this.deleted(chat);
   else if(error.code==='revision_conflict'||[409,412].includes(error.status)){
    row.conflict=true;clearTimeout(row.timer);row.timer=null;
    row.error='This draft changed in another tab. Copy your text before reloading.';
    try{
     const saved=await this.s.client.call('/input-drafts/'+encodeURIComponent(row.scope));
     if(!row.deleted&&this.enabled())row.compare=unpack(saved.text).text;
    }catch(readError){
     if(readError.code==='missing_entity'||readError.status===404)this.deleted(chat);
     else if(!readError.code&&!readError.status&&!(readError instanceof SyntaxError)&&readError.message!=='draft_read_unconfirmed')throw readError;
    }
   }else row.error=error.publicMessage||'Draft save is unconfirmed. Keep this tab open or copy your text before reloading.';
  }
  finally{row.saving=false;if(!this.disposed){if(row.dirty&&!row.error&&!row.timer)row.timer=setTimeout(()=>{row.timer=null;this.save(row);},0);if(this.s.current?.id===this.readyChat&&this.s.h.route?.().startsWith('chat/'))this.s.h.render();}}
 }
 async restore(chat,valid=()=>true,preserve=false){
  if(!this.enabled())return;
  const scope=this.scope('text',chat.id),key=formKey(chat.task);
  try{
   const [row,form]=await Promise.all([this.read(scope),key?this.read(this.scope(key,chat.id)):null]);
   let draft;
   if(!row.revision&&!row.dirty&&!preserve){
    // Legacy drafts have no shared revision. Never infer an edit target or
    // silently merge a separately persisted file into a text submission.
    const old=this.scope('legacy-text',chat.id);
    const [text,media]=await Promise.all([this.read(old),this.read(this.scope('media',chat.id))]);
    draft={text:text.text,files:[]};
    if(media.text){
     const prior=JSON.parse(media.text);
     if(prior?.editing||prior?.attachments?.length)draft.needsReview=true;
    }
   }
   if(!valid()||scope!==this.scope('text'))return;
   const screen=this.s;
   if(form?.text&&key===formKey(screen.current?.task)){
    const values=JSON.parse(form.text);
    if(!values||typeof values!=='object'||Array.isArray(values))throw Error('draft_read_unconfirmed');
    if(chat.task.published)screen.repeatDraft={key:repeatKey(chat.task),values};
    else screen.saveDraft={run:chat.task.save_form.run_id,values};
   }else if(!form?.revision&&chat.task?.save_form&&!chat.task.published){
    const run=chat.task.save_form.run_id,name=await this.read(this.scope('name-'+run,chat.id));
    if(!valid()||scope!==this.scope('text'))return;
    if(name.revision)screen.saveDraft={run,values:{'solve-name':name.text}};
   }
   if(!preserve){
    const value=draft||unpack(row.text);
    screen.message=value.text;screen.attachments=value.files;
    screen.editTarget=value.edit||null;screen.editing=!!value.edit;
    screen.suspendedDraft=value.previous||null;
    screen.editPrefix=value.prefix||null;screen.editStep=value.step||null;
    screen.incompleteFiles=!!(value.needsReview||value.pending);
   }
   this.readyChat=chat.id;this.snapshot();await this.questions(chat,valid);
  }catch(error){
   if(!error.code&&!error.status&&error.message!=='draft_read_unconfirmed'&&!(error instanceof SyntaxError))throw error;
   if(valid())this.s.settingsNotice='Saved draft could not be read. Keep any text in this tab before reloading.';
  }
 }
 async questions(chat,valid=()=>true){if(!this.enabled())return;for(const message of chat.messages||[]){const pending=message.approval_run?.pending;if(pending?.kind!=='question')continue;const scope=this.scope('question-'+pending.id,chat.id),record=this.record(scope);const row=record.loaded?record:await this.read(scope);if(valid()&&!this.s.questionDrafts[pending.id])this.s.questionDrafts[pending.id]={text:row.text};}}
 hasError(kind='text'){return ([kind]).some(k=>this.records.get(this.scope(k))?.error);}
 status(kind='text'){if(!this.enabled()||!this.s.current)return '';const rows=kind==='text'?['text','media'].map(k=>this.records.get(this.scope(k))):[this.records.get(this.scope(kind))];const error=rows.find(r=>r?.error);if(error)return error.error;if(rows.some(r=>r?.dirty||r?.saving))return 'Saving draft on this computer…';return rows.some(r=>r?.text&&r.text!=='{"editing":false,"attachments":[]}')?'Draft saved on this computer.':'';}
 recentlySaved(){return !!this.savedScope&&this.savedScope===this.scope('text')&&this.status()==='Draft saved on this computer.';}
 dispose(){clearTimeout(this.hideSaved);this.disposed=true;for(const row of this.records.values())clearTimeout(row.timer);}
}
