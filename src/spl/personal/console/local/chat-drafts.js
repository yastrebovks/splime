/** Event-driven owner drafts in the existing private, revisioned input store. */
export class ChatDrafts {
 constructor(screen){this.s=screen;this.records=new Map();this.readyChat=null;this.disposed=false;}
 enabled(){const id=this.s.client.session?.installation_id;if(!this.installation&&id)this.installation=id;return !this.disposed&&!!id&&id===this.installation;}
 scope(kind,chat=this.s.current?.id){return chat?'chat-'+chat+'-'+kind:null;}
 record(scope){if(!this.records.has(scope))this.records.set(scope,{scope,text:'',revision:0,loaded:false,dirty:false,saving:false,error:'',timer:null});return this.records.get(scope);}
 async read(scope){const row=this.record(scope);if(!this.enabled()||row.loaded)return row;if(row.reading)return row.reading;
  row.reading=(async()=>{const saved=await this.s.client.call('/input-drafts/'+encodeURIComponent(scope));if(typeof saved?.text!=='string'||!Number.isInteger(saved.revision))throw Error('draft_read_unconfirmed');row.revision=saved.revision;if(!row.dirty)row.text=saved.text;row.loaded=true;return row;})();
  try{return await row.reading;}finally{row.reading=null;}
 }
 meta(){return JSON.stringify({editing:!!this.s.editing,attachments:this.s.attachments.map(m=>Object.fromEntries(['media_ref','name','filename','media_type','bytes','duration_s','width','height'].filter(k=>m[k]!=null).map(k=>[k,m[k]])))});}
 queue(kind,text,chat=this.s.current?.id){if(!this.enabled()||!chat)return;const row=this.record(this.scope(kind,chat));if(kind==='media'&&text==='{'+'"editing":false,"attachments":[]}'&&row.loaded&&!row.text)return;if(row.text===text&&(row.dirty||row.loaded))return;row.text=text;row.dirty=true;clearTimeout(row.timer);row.timer=setTimeout(()=>{row.timer=null;this.save(row);},180);this.notify(chat);}
 notify(chat){if(this.redraw)return;this.redraw=true;queueMicrotask(()=>{this.redraw=false;if(this.enabled()&&this.s.current?.id===chat&&this.s.h.route?.().startsWith('chat/'))this.s.h.render();});}
 snapshot(){if(!this.enabled()||this.s.current?.id!==this.readyChat||this.s.busy)return;this.queue('text',this.s.message);this.queue('media',this.meta());}
 async save(row){if(!this.enabled()||!row.dirty||row.saving)return;clearTimeout(row.timer);row.timer=null;row.saving=true;const installation=this.s.client.session.installation_id;
  try{await this.read(row.scope);if(!this.enabled()||this.s.client.session?.installation_id!==installation)return;const text=row.text;
   const saved=await this.s.client.call('/input-drafts/'+encodeURIComponent(row.scope),{method:'PUT',body:{expected_revision:row.revision,text}});
   if(!Number.isInteger(saved?.revision))throw Error('draft_save_unconfirmed');row.revision=saved.revision;row.error='';row.dirty=row.text!==text;
   if(!this.disposed&&row.scope===this.scope('text')&&!row.dirty){
    clearTimeout(this.hideSaved);this.savedScope=text?row.scope:null;
    if(text)this.hideSaved=setTimeout(()=>{this.savedScope=null;if(!this.disposed&&row.scope===this.scope('text'))this.notify(this.readyChat);},2200);
   }
  }catch(error){row.error=error.code==='revision_conflict'?'This draft changed in another tab. Copy your text before reloading; the saved version was kept.':error.publicMessage||'Draft save is unconfirmed. Keep this tab open or copy your text before reloading.';}
  finally{row.saving=false;if(!this.disposed){if(row.dirty&&!row.error&&!row.timer)row.timer=setTimeout(()=>{row.timer=null;this.save(row);},0);if(this.s.current?.id===this.readyChat&&this.s.h.route?.().startsWith('chat/'))this.s.h.render();}}
 }
 async restore(chat,valid=()=>true,preserve=false){if(!this.enabled())return;
  try{const [text,media]=await Promise.all([this.read(this.scope('text',chat.id)),this.read(this.scope('media',chat.id))]);if(!valid())return;
   if(!preserve){this.s.message=text.text;let value={};try{value=JSON.parse(media.text||'{}');}catch(error){if(!(error instanceof SyntaxError))throw error;media.error='The saved attachment draft is unreadable. Your conversation is unchanged.';}
    if(!value||typeof value!=='object'||Array.isArray(value))throw Error('draft_read_unconfirmed');this.s.editing=value.editing===true;this.s.attachments=(Array.isArray(value.attachments)?value.attachments:[]).filter(m=>typeof m.media_ref==='string'&&/^media:[a-f0-9]{64}(?:\.[a-f0-9-]{36})?$/.test(m.media_ref)&&typeof m.media_type==='string'&&typeof (m.name||m.filename)==='string').slice(0,16);
   }
   this.readyChat=chat.id;this.snapshot();await this.questions(chat,valid);
  }catch(error){if(!error.code&&!error.status&&error.message!=='draft_read_unconfirmed')throw error;if(valid()){this.s.settingsNotice='Saved draft could not be read. Keep any text in this tab before reloading.';}}
 }
 async questions(chat,valid=()=>true){if(!this.enabled())return;for(const message of chat.messages||[]){const pending=message.approval_run?.pending;if(pending?.kind!=='question')continue;const scope=this.scope('question-'+pending.id,chat.id),record=this.record(scope);const row=record.loaded?record:await this.read(scope);if(valid()&&!this.s.questionDrafts[pending.id])this.s.questionDrafts[pending.id]={text:row.text};}}
 hasError(kind='text'){return (kind==='text'?['text','media']:[kind]).some(k=>this.records.get(this.scope(k))?.error);}
 status(kind='text'){if(!this.enabled()||!this.s.current)return '';const rows=kind==='text'?['text','media'].map(k=>this.records.get(this.scope(k))):[this.records.get(this.scope(kind))];const error=rows.find(r=>r?.error);if(error)return error.error;if(rows.some(r=>r?.dirty||r?.saving))return 'Saving draft on this computer…';return rows.some(r=>r?.text&&r.text!=='{"editing":false,"attachments":[]}')?'Draft saved on this computer.':'';}
 recentlySaved(){return !!this.savedScope&&this.savedScope===this.scope('text')&&this.status()==='Draft saved on this computer.';}
 dispose(){clearTimeout(this.hideSaved);this.disposed=true;for(const row of this.records.values())clearTimeout(row.timer);}
}
