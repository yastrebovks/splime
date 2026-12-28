import {ui as interfaceText} from './ui-copy.js';
import * as fleetChat from './fleet-chat.js';
import {activity,activityTab} from './chat-activity.js';
import {icon} from '../icons.js';
import {ui,isRu} from './ui-copy.js';
import {answer,waiting,reveal,choiceAction,revealChoice,observeEditor,releaseEditor,measure,say,readableQuestion} from './chat-question.js';
import {taskContext,taskAction,codeReview,rememberSave,rememberNote,restoreNote} from './task-chat.js';
import {agentQueueCommand} from './agent-queue.js';
import {chatService} from './chat-controls.js';
import {ChatWorkspace} from './chat-workspace.js';
import {ChatFeedback} from './chat-feedback.js';
import {modelName} from './chat-message-view.js';
import {t} from './studio-messages.js';
import {ChatDrafts,replayFiles,restorableFile} from './chat-drafts.js';
import {filePicker} from './file-picker.js';
import {ChatSpeech} from './chat-speech.js';
import {uploadMedia} from './media-upload.js';
/** Owner conversations; only visible active requests are observed. */
import {escapeText as e,operationKey} from './client.js';
import {conversation,conversationListItem,attachmentView,nearLatest} from './chat-layout.js';
import {attemptKey,activeMessage} from './chat-queue.js';
import {ownerDialog} from './dialog.js';
import {shouldSend,presetSettings,settingsValidationError} from './chat-settings.js';
import {modelSelector,modelStatus,modelLibraryURL,readLocalModels,returnedModel,clearReturnedModel,saveModelDraft,readModelDraft,clearModelDraft} from './model-selector.js';
const active=c=>!!c?.active;
import {markdown} from './markdown.js';
export {markdown} from './markdown.js';
function turnAnchor(chat){
 const user=chat.messages.findLast(m=>m.role==='user');
 return user?{user:user.id,tail:chat.messages.at(-1).id}:null;
}
export class ChatScreen {
 finishEdit(){
  const old=this.suspendedDraft;
  this.message=old?.text||'';this.attachments=old?.files||[];
  this.editPrefix=old?.prefix||null;this.editStep=old?.step||null;
  this.editing=false;this.editTarget=null;this.suspendedDraft=null;
 }

 get current(){return this.conversation;}
 set current(next){
  const prev=this.conversation;
  if(prev?.id!==next?.id&&this.drafts)this.drafts.readyChat=null;
  if(prev?.id!==next?.id||prev?.task?.id!==next?.task?.id){
   this.planTip=null;this.editPrefix=null;this.editStep=null;this.preparedRun=null;
   this.rejectedDraft=null;this.incompleteFiles=false;this.suspendedDraft=null;this.editTarget=null;this.repeatDraft=null;this.saveDraft=null;
  }
  if(prev?.task?.revision!==next?.task?.revision)this.planTip=null;
  if(prev?.task?.id&&prev.id===next?.id&&prev.task.id!==next.task?.id){
   // Also runs when reconciliation or another tab reveals a new task.
   this.drafts?.snapshot();
   this.message='';this.attachments=[];this.editing=false;this.pendingInsert=null;
   this.stepModel=null;this.inlineResults=null;
   this.saveDraft=null;this.repeatDraft=null;this.studioIssue=null;
   this.pendingAttachmentTasks?.clear();
   for(const [id,row] of this.uploads||[]){
    if(row.chat===prev.id){row.abort?.abort();this.uploads.delete(id);this.fileUploads.delete(row.file);}
   }
  }
  this.conversation=next;
 }
 constructor(client,h){this.client=client;this.h=h;this.markdown=markdown;this.reset();}
 reset(){this.noteScope=null;this.stepNotes=new Map();this.fleetScope=null;this.fleetBuffers=new Map();this.fleetCatalog='idle';this.fleetModels=null;this.fleetDraft=null;this.repeatDraft=null;this.saveDraft=null;this.drafts?.dispose();this.retire();this.taskCode=codeReview(this);this.stepModel=null;this.feedback=new ChatFeedback(this);this.workspace=new ChatWorkspace(this);this.retryCommands=new Map();this.sendReceipts=new Map();this.uploads=new Map();this.fileUploads=new WeakMap();this.settingsSection='model';this.stopRequests=new Map();this.queueCommands=new Map();this.items=[];this.current=null;this.profiles=[];this.providers=[];this.agents=[];this.agentMode='model';this.budgetDraft=null;this.error='';this.message='';this.search='';this.busy=false;this.creating=false;this.editing=false;this.backend='local';this.provider='';this.newDraft={};this.newDraftRestored=false;this.newDraftIntent=null;this.newChatSettings=null;this.questionDrafts={};this.answering=false;this.settingsInfo=null;this.settingsDraft=null;this.settingsReview=null;this.saveDefault=false;this.systemDraft=null;this.settingsOpen=false;this.settingsFocus=null;this.settingsError='';this.settingsNotice='';this.settingsSaving=false;this.composerHeight='';this.followLatest=true;this.attachments=[];this.pendingAttachmentTasks=new Set();this.speech=new ChatSpeech(this);this.drafts=new ChatDrafts(this);}
 storeModelDraft(){if(this.newDraftRestored&&this.newDraft&&!this.current)saveModelDraft(this.client,'chat',this.newDraftIntent||'new',{newDraft:this.newDraft,backend:this.backend,provider:this.provider,agentMode:this.agentMode,message:this.message,attachments:this.attachments});if(this.current&&this.settingsDraft&&this.settingsOpen&&readModelDraft(this.client,'chat','settings:'+this.current.id)?.settings)saveModelDraft(this.client,'chat','settings:'+this.current.id,{settings:this.settingsDraft});}
 restoreModelDraft(){if(this.newDraftRestored)return;this.newDraftRestored=true;const saved=readModelDraft(this.client,'chat','new');if(!saved)return;this.newDraft=saved.newDraft||{};this.backend=['local','remote'].includes(saved.backend)?saved.backend:'local';this.provider=saved.provider||'';this.agentMode=saved.agentMode==='agent'?'agent':'model';this.message=typeof saved.message==='string'?saved.message:'';this.attachments=Array.isArray(saved.attachments)?saved.attachments:[];}
 retire(){fleetChat.retire(this);this.hiddenDone=false;this.progressMark=null;this.activityOffline=false;this.pollOwner=null;this.revealRequest=null;this.returnSelection=null;this.scrollNode?.removeEventListener?.('wheel',this.cancelReveal);this.scrollNode?.removeEventListener?.('touchmove',this.cancelReveal);this.scrollNode?.removeEventListener?.('scroll',this.scrollUpdate);this.scrollNode=null;this.scrollUpdate=null;releaseEditor(this);this.storeModelDraft();this.speech?.retire();this.feedback?.retire();for(const row of this.uploads?.values()||[])if(['queued','uploading'].includes(row.state)){row.state='cancelled';row.abort?.abort();}this.settingsOpen=false;this.detailsSequence=(this.detailsSequence||0)+1;clearTimeout(this.previewTimer);this.settingsSeq=(this.settingsSeq||0)+1;clearTimeout(this.timer);this.timer=null;this.seq=(this.seq||0)+1;}
 chooseModelForNewChat(){
  const c=this.current;if(!c||c.agent_id||c.active||this.busy)return;
  const input={newDraft:{model:c.model,system_prompt:this.systemDraft??c.system_prompt,settings:structuredClone(this.settingsDraft||this.settingsInfo?.settings||c.settings||{}),source_chat:{id:c.id,title:c.title}},backend:'local',provider:'',agentMode:'model',message:this.message,attachments:structuredClone(this.attachments)};
  saveModelDraft(this.client,'chat','from:'+c.id,input);
  this.h.open(modelLibraryURL({consumer:'chat',task:'chat',returnTo:'chat/'+c.id,model:c.backend==='local'?c.model:undefined}));
 }
 restoreConversationModelDraft(c,model){
  const intent='from:'+c.id,saved=readModelDraft(this.client,'chat',intent);
  this.newDraft=saved?.newDraft||{system_prompt:c.system_prompt,settings:structuredClone(c.settings||{}),source_chat:{id:c.id,title:c.title}};
  if(model)this.newDraft.model=model;
  this.newDraftIntent=intent;this.newDraftRestored=true;this.current=null;this.creating=true;this.backend='local';this.provider='';this.agentMode='model';
  this.message=saved?.message||'';this.attachments=saved?.attachments||[];this.editing=false;this.settingsDraft=null;this.settingsReview=null;this.systemDraft=null;this.settingsOpen=false;
  const p=new URLSearchParams(location.hash.split('?')[1]||'');p.set('new_model_chat','1');history.replaceState(null,'','#chat/'+c.id+'?'+p);clearReturnedModel();this.storeModelDraft();
 }
 handles(r){return r==='chat'||r.startsWith('chat/');}
 async enter(r){const owner=this.h.owner(),seq=++this.seq;
  try{const [items,catalog,providers,agents,local]=await Promise.all([this.client.call('/chats'),this.client.call('/local-ai/catalog'),this.client.call('/chat-providers'),this.client.call('/agents'),readLocalModels(this.client)]);
   if(!this.h.owns(owner)||seq!==this.seq)return;
   this.items=items;this.profiles=local.profiles;this.providers=providers;this.agents=agents.filter(a=>a.state==='approved');
   const previous=this.current?.id,next=r.startsWith('chat/')?await this.client.call('/chats/'+r.slice(5)):null;if(!this.h.owns(owner)||seq!==this.seq)return;this.current=next;if(next)this.creating=false;this.workspace.enter();
   if(previous!==this.current?.id){this.stepModel=null;this.settingsNotice='';this.settingsError='';this.settingsDraft=null;this.settingsReview=null;this.systemDraft=null;this.budgetDraft=null;this.settingsOpen=false;this.followLatest=true;}
   if(next?.backend==='fleet'){this.error='';this.h.render();return;}
   const selected=returnedModel({consumer:'chat',task:'chat'}),query=new URLSearchParams(location.hash.split('?')[1]||'');
   if(this.current?.task_mode&&selected){this.stepModel=selected;clearReturnedModel();}else if(this.current&&!this.current.agent_id&&(selected||query.get('new_model_chat')==='1'))this.restoreConversationModelDraft(this.current,selected);
   else if(!this.current){if(this.newDraftIntent){this.newDraftRestored=false;this.newDraftIntent=null;}this.restoreModelDraft();const wanted=selected||query.get('model');this.creating=!!wanted||query.get('view')!=='list'||!!this.pendingInsert;if(wanted){this.newDraft.model=wanted;this.backend='local';this.agentMode='model';clearReturnedModel();}this.storeModelDraft();}
   this.speech.configure(local);
   const nextSettings=this.current?await this.client.call('/chats/'+this.current.id+'/settings'):null;if(!this.h.owns(owner)||seq!==this.seq)return;this.settingsInfo=nextSettings;
   if(!this.h.owns(owner)||seq!==this.seq)return;if(this.current){if(previous!==this.current.id||this.drafts.readyChat!==this.current.id){if(this.newChatDraft!==this.current.id){this.message='';this.attachments=[];this.editing=false;}await this.drafts.restore(this.current,()=>this.h.owns(owner)&&seq===this.seq,this.newChatDraft===this.current.id);if(this.h.owns(owner)&&seq===this.seq)this.newChatDraft=null;}else await this.drafts.questions(this.current,()=>this.h.owns(owner)&&seq===this.seq);}if(!this.h.owns(owner)||seq!==this.seq)return;
   if(this.current){const id=this.current.id,saved=readModelDraft(this.client,'chat','send:'+id);if(saved&&!this.sendReceipts.has(id))this.sendReceipts.set(id,{...saved,busy:false,unconfirmed:true});const row=this.sendReceipts.get(id);if(row&&this.current.messages.some(m=>m.operation_id===row.operation_id)){this.sendReceipts.delete(id);clearModelDraft(this.client,'chat','send:'+id);}}
   await this.speech.consumeSelection();if(!this.h.owns(owner)||seq!==this.seq)return;
   const carried=this.current&&(this.newChatSettings?.id===this.current.id?this.newChatSettings:readModelDraft(this.client,'chat','settings:'+this.current.id));
   if(carried?.settings){this.settingsDraft=carried.settings;this.newChatSettings=null;this.settingsOpen=true;this.settingsNotice='Preserved model settings are unsaved. Review and Save them before sending this draft.';}
   this.error='';
   this.h.render();if(carried?.settings)globalThis.document?.querySelector?.('[data-chat=settings-close]')?.focus();this.schedule();
  }catch(err){if(this.h.owns(owner)&&seq===this.seq&&!this.client.isSessionLoss(err)){this.error=err.publicMessage||'Chat could not be read.';this.h.render();}}
 }
 schedule(){
  clearTimeout(this.timer);
  const chat=this.current;
  if(!chat||this.pollOwner)return;
  const run=active(chat)||['running','cancelling'].includes(chat.task?.phase);
  const hidden=globalThis.document?.visibilityState==='hidden';
  // One existing read loop. In another tab track only an active request,
  // never start work, play audio, or poll an idle or paused conversation.
  if(!hidden)this.hiddenDone=false;
  if(hidden&&(!run||this.activityOffline||this.hiddenDone||!document.querySelector?.('.chat-activity')||
     ['answer','review','unconfirmed'].includes(activity(chat,this).code)))return;
  if(!run&&![...(chat.attachment_cards||[]),...(chat.dictation_cards||[]),...(chat.read_aloud_cards||[])].some(r=>!r.end_confirmed)&&!this.speech.pending.size)return;
  const id=chat.id,seq=this.seq;
  this.timer=setTimeout(async()=>{
   const owner=this.h.owner(),ticket={};
   const valid=()=>this.h.owns(owner)&&seq===this.seq&&this.current?.id===id&&this.h.route()==='chat/'+id;
   if(!valid()||this.pollOwner)return;
   const previous=this.current,request=previous.active;
   this.pollOwner=ticket;
   try{
    const c=await this.client.call('/chats/'+id);
    if(!valid()||c.id!==id||this.current.active!==request||this.current!==previous)return;
    // A hidden tab needs only the badge. Reconcile drafts, focus and audio
    // with one fresh visible read, even if a question arrived while hidden.
    if(document.visibilityState==='hidden'){
     const view=activity(c,this);
     this.hiddenDone=(!c.active&&!['running','cancelling'].includes(c.task?.phase))||
        ['answer','review','unconfirmed'].includes(view.code);
     activityTab(null,view.icon,c);
     return;
    }
    const recovered=this.activityOffline;
    this.activityOffline=false;
    this.reconcileStops(c);
    const changed=JSON.stringify(c)!==JSON.stringify(previous);
    if(changed){
     this.current=c;
     await this.drafts.questions(c,valid);
     if(!valid())return;
     this.insertCompletedAttachments();
    }
    const shown=document.querySelector?.('.chat-activity')?.dataset.activity;
    if(recovered||changed||shown&&shown!==activity(c,this).code)this.h.render();
    if(document.visibilityState==='visible')await this.speech.completed();
   }catch(err){
    if(valid()&&this.current.active===request&&!this.client.isSessionLoss?.(err)){
     this.activityOffline=true;
     if(document.visibilityState==='hidden'){activityTab(null,'alert',previous);return;}
     if(!run)this.error=err.publicMessage||'Could not check response status.';
     this.h.render();
    }
   }finally{
    if(this.pollOwner===ticket){
     this.pollOwner=null;
     if(valid()&&(!this.activityOffline||run))this.schedule();
    }
   }
  },hidden?5000:this.activityOffline?3000:500);
 }
 reconcileStops(c){for(const m of c.messages||[])if(m.end_confirmed)this.stopRequests.delete(attemptKey(c.id,m.request_id));}
 focusComposer(){globalThis.document?.getElementById?.('chat-message')?.focus?.({preventScroll:true});}
 async stopRequest(c,request,check=false){
  if(!request||this.current?.id!==c.id||this.current.active!==c.active||(c.active&&request!==c.active))return;
  const key=attemptKey(c.id,request),owner=this.h.owner(),seq=this.seq;
  const stops=this.stopRequests,previous=stops.get(key);
  if(previous&&previous!=='unconfirmed')return;
  if((previous||check)&&activeMessage(c)?.request_id!==request)return;
  const phase=check?'checking':'sending';
  const pending=()=>this.stopRequests===stops&&stops.get(key)===phase;
  const visible=()=>this.h.owns(owner)&&seq===this.seq&&this.current?.id===c.id&&this.current.active===c.active;
  if(!check)this.focusComposer();
  stops.set(key,phase);this.h.render();
  try{
   if(!check)await this.client.call('/chats/'+c.id+'/stop',{method:'POST',body:{request_id:request}});
   const next=await this.client.call('/chats/'+c.id);
   // A poll may already have observed END or moved to the next request.
   if(!pending())return;
   const message=next.id===c.id&&next.messages.find(m=>m.request_id===request);
   if(!message){stops.set(key,'unconfirmed');}
   else{
    if(message.end_confirmed)stops.delete(key);
    // A successful status read alone never acknowledges a lost Stop.
    else stops.set(key,!check||message.state==='cancelling'?'accepted':'unconfirmed');
    if(visible())this.current=next;
   }
  }catch(err){
   if(!pending())return;
   stops.set(key,'unconfirmed');
   if(this.client.isSessionLoss(err))return;
  }
  if(this.h.owns(owner)&&seq===this.seq&&this.current?.id===c.id){this.h.render();this.schedule();}
 }
 async queueAction(c,request,action,target=globalThis.document?.activeElement){
  const key=attemptKey(c.id,request),owner=this.h.owner(),seq=this.seq;
  const returnInPanel=!!target?.closest?.('#chat-model-settings');let reviewCancelled=false;
  const prior=this.queueCommands.get(key);if(prior?.busy)return;
  if(prior&&prior.action!==action){this.error='The previous queue action is unconfirmed. Check or repeat that action before choosing another one.';this.h.render();return;}
  const command=prior||{action,operation_id:operationKey()};command.busy=true;this.queueCommands.set(key,command);this.h.render();
  try{
   if(action==='reconfigure'&&!command.confirmed){
    const old=c.messages.find(m=>m.request_id===request)?.accepted_request?.conversation?.settings||{},next=c.settings;
    if(!await ownerDialog({title:'Retry with saved settings?',message:'A new attempt will use the saved context '+next.context_tokens+' and '+(next.run_on||c.backend)+' backend selection (previous context '+(old.context_tokens??'not recorded')+'). The original input and earlier attempt are kept. It will not repeat Agent tool actions.',action:'Retry with saved settings'})){reviewCancelled=true;this.queueCommands.delete(key);return;}
    if(!this.h.owns(owner)||seq!==this.seq||this.current?.id!==c.id){this.queueCommands.delete(key);return;}command.confirmed=true;command.settings=structuredClone(next);
   }
   if(action==='try'&&!command.confirmed){
    const m=c.messages.find(m=>m.request_id===request),memory=m?.memory_assessment;
    if(!await ownerDialog({title:'Try this model with memory risk?',message:(memory?.message||'The estimate includes uncertain memory costs.')+' This decision applies to this exact model configuration. Actual allocation may fail and the desktop may become unresponsive. Hard limits and monitoring still apply.',action:'Accept risk and try'})){this.queueCommands.delete(key);return;}
    if(!this.h.owns(owner)||seq!==this.seq||this.current?.id!==c.id){this.queueCommands.delete(key);return;}
   }
   if(action==='try')command.confirmed=true;
   await this.client.call('/chats/'+c.id+'/queue',{method:'POST',body:{request_id:request,operation_id:command.operation_id,action,...(action==='extend'?{seconds:1800}:action==='reconfigure'?{settings:command.settings}:{})}});
   this.queueCommands.delete(key);
   if(this.h.owns(owner)&&seq===this.seq&&this.current?.id===c.id)await this.enter('chat/'+c.id);
  }catch(err){if(this.h.owns(owner)&&seq===this.seq&&this.current?.id===c.id&&!this.client.isSessionLoss(err)){this.error=err.publicMessage||'Queue action is unconfirmed. Check its saved status before retrying the same action.';}}
  finally{command.busy=false;if(this.h.owns(owner)&&this.current?.id===c.id){this.h.render();if(reviewCancelled&&seq===this.seq){const scope=globalThis.document?.getElementById?.(returnInPanel?'chat-model-settings':'chat-transcript'),back=target?.isConnected&&!target.disabled?target:[...scope?.querySelectorAll?.('[data-chat]')||[]].find(n=>n.dataset.chat==='queue-'+action&&n.dataset.requestId===request&&!n.disabled);back?.focus({preventScroll:true});}}}
 }
 settingsDirty(){return !!this.settingsDraft&&JSON.stringify(this.settingsDraft)!==JSON.stringify(this.settingsInfo?.settings)||this.systemDraft!=null&&this.systemDraft!==this.current?.system_prompt;}
 async closeSettings(){const model=this.settingsSection==='model';if(model&&this.settingsDirty()&&!await ownerDialog({title:'Discard unsaved settings?',message:'Your current chat settings will stay unchanged.',action:'Discard changes'}))return;if(model){if(this.current)clearModelDraft(this.client,'chat','settings:'+this.current.id);this.settingsDraft=null;this.settingsReview=null;this.systemDraft=null;}this.settingsOpen=false;this.settingsFocus=null;this.settingsError='';clearTimeout(this.previewTimer);this.settingsSeq=(this.settingsSeq||0)+1;this.detailsSequence=(this.detailsSequence||0)+1;this.h.render();const back=this.settingsReturn;this.settingsReturn=null;if(back?.isConnected)back.focus({preventScroll:true});else globalThis.document?.querySelector?.('[data-chat=settings-open]')?.focus({preventScroll:true});}
 async messageInformation(id,diagnostic=false,target){const c=this.current;if(!c||!c.messages.some(m=>m.id===id))return;const owner=this.h.owner(),seq=this.detailsSequence=(this.detailsSequence||0)+1;if(!this.settingsOpen||!target?.closest?.('#chat-model-settings'))this.settingsReturn=target||this.settingsReturn;this.settingsOpen=true;this.settingsSection='attempt';clearTimeout(this.previewTimer);this.settingsSeq++;this.messageDetails={id,loading:true,diagnostic};this.h.render();globalThis.document?.querySelector?.('[data-chat=settings-close]')?.focus({preventScroll:true});try{const data=await this.client.call('/chats/'+c.id+'/messages/'+id+'/details');if(!this.h.owns(owner)||this.current?.id!==c.id||seq!==this.detailsSequence||!this.settingsOpen||this.settingsSection!=='attempt')return;this.messageDetails={id,data,diagnostic};}catch(error){if(!this.h.owns(owner)||this.current?.id!==c.id||seq!==this.detailsSequence||this.client.isSessionLoss(error))return;this.messageDetails={id,error:error.status===404?t('chat.detailsMissing'):error.publicMessage||'This attempt’s saved details could not be read. Check again.',diagnostic};}this.h.render();}
 async retryAttempt(c,id,check=false){const m=c.messages.find(m=>m.id===id);if(!m||c.agent_id||c.active||c.messages.at(-1)!==m||!m.end_confirmed||!['failed','cancelled','interrupted'].includes(m.state))return;const key=c.id+':'+(m.request_id||m.id),prior=this.retryCommands.get(key);if(prior?.busy)return;if(!check)this.focusComposer();const row=prior||{operation_id:operationKey()};row.busy=true;this.retryCommands.set(key,row);const owner=this.h.owner(),seq=this.seq;this.h.render();try{let next;if(check){next=await this.client.call('/chats/'+c.id);if(!next.messages.some(x=>x.operation_id===row.operation_id)){row.unconfirmed=false;this.settingsNotice='No accepted retry is recorded. Retry can safely send the same saved request.';}else this.retryCommands.delete(key);}else{await this.client.call('/chats/'+c.id+'/send',{method:'POST',body:{retry:true,...(m.request_id?{request_id:m.request_id}:{}),operation_id:row.operation_id}});this.retryCommands.delete(key);next=await this.client.call('/chats/'+c.id);}if(this.h.owns(owner)&&seq===this.seq&&this.current?.id===c.id){this.current=next;this.h.render();this.schedule();}}catch(error){row.unconfirmed=true;if(this.h.owns(owner)&&seq===this.seq&&this.current?.id===c.id&&!this.client.isSessionLoss(error)){this.settingsNotice='Retry acceptance is unconfirmed. Check status before sending it again.';this.h.render();}}finally{row.busy=false;if(this.h.owns(owner)&&seq===this.seq&&this.current?.id===c.id)this.h.render();}}
 chatTitle(c){if(this.current?.id===c.id)c=this.current;
  if(c.title==='New chat')return c.task?.goal?.split('\n')[0]||say(c,'Новый чат','New chat');
  return c.title===c.model||/^import-[a-f0-9-]+$/i.test(c.title||'')?modelName(c,this):c.title;}

 schedulePreview(delay=180){clearTimeout(this.previewTimer);if(!this.settingsOpen||!this.current||document.visibilityState!=='visible')return;this.previewTimer=setTimeout(()=>this.previewSettings(),delay);}
 async previewSettings(){if(!this.settingsOpen||!this.current)return;const id=this.current.id,owner=this.h.owner(),seq=this.settingsSeq=(this.settingsSeq||0)+1,settings=this.settingsDraft||this.settingsInfo.settings,error=settingsValidationError(settings,this.settingsInfo,this.current.backend);if(error){this.settingsReview=null;this.settingsError=error;this.h.render();return;}try{const info=await this.client.call('/chats/'+id+'/settings/preview',{method:'POST',body:settings});if(!this.h.owns(owner)||this.current?.id!==id||seq!==this.settingsSeq)return;this.settingsReview=info;this.settingsError='';this.h.render();if(info.plan.blocked||info.plan.holders?.length||this.current.active)this.schedulePreview(800);}catch(error){if(this.h.owns(owner)&&seq===this.settingsSeq){this.settingsError=error.publicMessage||'These settings could not be checked.';this.h.render();}}}
 captureScroll(){const node=document.getElementById('chat-transcript'),focus=document.activeElement,composer=document.getElementById('chat-message');if(!node)return null;const top=node.getBoundingClientRect?.().top||0,anchor=[...node.querySelectorAll?.('[data-message-id]')||[]].find(el=>el.getBoundingClientRect().bottom>top);return {composer,height:composer?.style?.height,id:node.dataset.chatId,top:node.scrollTop,review:node.reviewKey,question:node.questionId,selection:composer&&focus===composer?{start:composer.selectionStart,end:composer.selectionEnd,value:composer.value}:null,follow:nearLatest(node)||this.followLatest&&!!node.reviewKey,anchor:anchor?{id:anchor.dataset.messageId,offset:anchor.getBoundingClientRect().top-top}:null,focusNode:focus,composerFocus:focus?.id==='chat-message'};}
 afterRender(previous){
  this.storeModelDraft();this.drafts.snapshot();
  const editor=document.getElementById('chat-message'),node=document.getElementById('chat-transcript');
  if(editor&&previous?.composer===editor&&previous.height&&previous.id===node?.dataset.chatId)editor.style.height=previous.height;
  restoreNote(this,document.getElementById('solve-feedback'));
  observeEditor(this,editor);
  if(!node)return;
  const question=waiting(this.current)?.approval_run.pending.id,opening=previous?.id!==node.dataset.chatId;
  const review=node.querySelector?.('[data-review-anchor]')?.dataset.reviewAnchor;
  const intent=this.revealRequest;
  const fresh=intent&&intent.id===this.current?.id&&(question&&question!==intent.question||review&&this.current.task.revision>intent.revision);
  if(fresh)this.revealRequest=null;
  if(question&&!previous?.question&&previous?.selection)this.returnSelection=previous.selection;
  if(!question&&previous?.question&&this.returnSelection&&editor){
   const saved=this.returnSelection;this.returnSelection=null;
   if(editor.value===saved.value)editor.setSelectionRange?.(saved.start,saved.end);
  }
  const arrived=question?(opening||node.questionId!==question):review&&(opening||previous?.review!==review);
  node.reviewKey=review;
  node.questionId=question;
  const focus=document.activeElement;
  if(!opening&&previous?.composerFocus&&(!focus||focus===document.body||focus===previous.focusNode))editor?.focus?.({preventScroll:true});
  if(fresh||arrived&&(opening||previous?.follow)){
   reveal(node);
   const y=node.scrollTop;
   globalThis.requestAnimationFrame?.(()=>{if(node.isConnected&&node.questionId===question&&node.reviewKey===review&&Math.abs(node.scrollTop-y)<2)reveal(node);});
  }else if(!question&&!review&&(opening||previous?.follow)){
   node.scrollTop=node.scrollHeight;
   // Keep the final output in view even when the commands below it fill a phone screen.
   const settled=node.querySelector?.('.task-journey:is([data-phase="saved"],[data-phase="succeeded"])');
   if(settled&&!settled.querySelector('.solve-results,.solve-replay[open],.solve-save[open],.plan-footer>details[open]')){
    const result=settled.querySelector('.flow-list li:last-child .flow-step[open] pre');
    if(result)node.scrollTop+=Math.min(0,result.getBoundingClientRect().top-node.getBoundingClientRect().top-8);
   }
  }
  else if(!opening&&previous){
   node.scrollTop=previous.top;
   if(previous.anchor){
    const anchor=[...node.querySelectorAll?.('[data-message-id]')||[]].find(el=>el.dataset.messageId===previous.anchor.id);
    if(anchor)node.scrollTop+=anchor.getBoundingClientRect().top-node.getBoundingClientRect().top-previous.anchor.offset;
   }
  }

  const update=()=>{
   const jump=document.querySelector('[data-chat=jump]'),card=node.querySelector?.('.chat-question')||node.querySelector?.('[data-review-anchor]');
   const frame=node.getBoundingClientRect?.();
   const row=card?.querySelector?.('.decision-summary .term-line,.decision-output');
   const button=card?.querySelector?.('[data-chat="solve-approve"]');
   const pick=choiceAction(card);
   const rect=pick?.getBoundingClientRect()||(row?.getClientRects?.().length?row:card)?.getBoundingClientRect?.();
   const end=pick?rect.bottom:row&&button?.getClientRects?.().length?button.getBoundingClientRect().bottom:rect?.top+44;
   const inView=rect&&frame&&rect.top>=frame.top-2&&end<=frame.bottom+1;
   this.followLatest=nearLatest(node)||!!inView;
   if(jump)jump.hidden=card?!!inView:this.followLatest;
  };
  if(this.scrollNode!==node){
   this.scrollNode?.removeEventListener?.('wheel',this.cancelReveal);
   this.scrollNode?.removeEventListener?.('touchmove',this.cancelReveal);
   this.scrollNode?.removeEventListener?.('toggle',this.showSection,true);
   this.scrollNode?.removeEventListener?.('focusin',this.showChoice);
   this.showChoice=({target})=>{
    if(target.matches?.('.task-journey[data-phase="choose"] :is(button,summary)')){
     globalThis.requestAnimationFrame?.(()=>{
      if(target.isConnected&&document.activeElement===target)revealChoice(node,target);
     });
    }
   };
   node.addEventListener('focusin',this.showChoice);
   this.showSection=({target})=>{
    if(!target.open||!target.matches?.('.task-journey :is(.solve-replay,.solve-save,.solve-create,.plan-footer>details)')||
       target.querySelector(':scope>summary')!==document.activeElement)return;
    const r=target.getBoundingClientRect(),frame=node.getBoundingClientRect();
    const room=r.top-frame.top-8;
    node.scrollTop+=Math.max(0,r.height>frame.height/2?room:Math.min(room,r.bottom-frame.bottom+8));
   };
   node.addEventListener('toggle',this.showSection,true);
   this.cancelReveal=()=>{this.revealRequest=null;};
   node.addEventListener('wheel',this.cancelReveal,{passive:true});
   node.addEventListener('touchmove',this.cancelReveal,{passive:true});
   this.scrollNode?.removeEventListener?.('scroll',this.scrollUpdate);
   node.addEventListener('scroll',update,{passive:true});this.scrollNode=node;this.scrollUpdate=update;
  }
  update();
 }
 keydown(ev){
  if(ev.target?.id==='solve-query'&&!ev.isComposing&&['Enter','Escape'].includes(ev.key)){
   ev.preventDefault();
   if(!ev.repeat)ev.target.closest('details').querySelector(ev.key==='Enter'?'[data-chat=solve-browse]':'[data-chat=solve-reset-query]').click();
   return true;
  }
  // A held key can follow focus to a different command after a rerender.
  if(ev.key==='Enter'&&ev.repeat&&ev.target.closest?.('button[data-chat],.plan-panel button')){
   ev.preventDefault();return true;
  }
  if(ev.key==='Escape'&&!this.settingsOpen&&this.recoveryUI?.panel){
   ev.preventDefault();const panel=this.recoveryUI.panel;this.recoveryUI.panel=null;this.h.render();
   document.querySelector('[data-chat=solve-'+(panel==='model'?'model-menu':'other-menu')+']')?.focus({preventScroll:true});return true;
  }
  if(this.settingsOpen){const panel=document.getElementById('chat-model-settings');if(ev.key==='Escape'){ev.preventDefault();this.closeSettings();return true;}if(ev.key==='Tab'&&panel){const nodes=[...panel.querySelectorAll('button:not(:disabled),input:not(:disabled),select:not(:disabled),textarea:not(:disabled),summary,a[href]')].filter(n=>n.getClientRects().length);if(ev.shiftKey&&(!panel.contains(document.activeElement)||document.activeElement===nodes[0])){ev.preventDefault();nodes.at(-1)?.focus();}else if(!ev.shiftKey&&(!panel.contains(document.activeElement)||document.activeElement===nodes.at(-1))){ev.preventDefault();nodes[0]?.focus();}return true;}}if(ev.target.id==='chat-message'&&shouldSend(ev)){ev.preventDefault();
   if(ev.target.dataset?.chatQuestion){if(!this.answering)ev.target.form.requestSubmit();return true;}
   if(!this.busy&&!active(this.current)&&!this.current?.provider_removed&&(ev.target.value.trim()||this.attachments.length)&&!this.hasUploading()&&!this.pendingSend())ev.target.form.requestSubmit();return true;}return false;}
 input(t){if(fleetChat.input(this,t))return true;const handled=this.draftInput(t);this.storeModelDraft();return handled;}
 draftInput(t){if(rememberSave(this,t))return true;if(t.id==='solve-feedback'){
   rememberNote(this,t);
   return true;
  }
  if(t.id==='solve-model'){this.stepModel=t.value;this.h.render();return true;}if(t.id==='chat-new-message'){this.message=t.value;return true;}if(t.dataset?.chatNewSetting){const key=t.dataset.chatNewSetting;this.newDraft.settings={...this.newDraft.settings,[key]:key==='automatic_tokens'?t.checked:['run_on','thinking'].includes(key)?t.value:key==='stop'?t.value.split('\n').filter(Boolean):Number(t.value.replace(',','.'))};return true;}if(t.id==='retry-edit'){this.recoveryUI.text=t.value;return true;}
  if(t.id==='retry-model'){this.recoveryUI.model=t.value;this.h.render();return true;}
  if(t.id==='retry-consent'){this.recoveryUI.confirm=t.checked;this.h.render();return true;}
  if(t.dataset?.pickStage){
   const ids=new Set(this.stagePick.ids);
   if(t.checked)ids.add(t.dataset.pickStage);else ids.delete(t.dataset.pickStage);
   this.stagePick.ids=[...ids];this.h.render();return true;
  }
  if(t.dataset?.chatQuestion){const draft=this.questionDrafts[t.dataset.chatQuestion]??={};draft.text=t.value;draft.error='';measure(t);this.drafts.queue('question-'+t.dataset.chatQuestion,t.value);return true;}if(this.speech.input(t))return true;if(t.id==='solve-mode'){this.newDraft[this.backend==='remote'?'remote_task_mode':'task_mode']=t.checked;this.h.render();return true;}if(t.id==='chat-kind'){this.agentMode=t.value;this.h.render();return true;}if(t.name==='agent_id'){this.newDraft.agent_id=t.value;this.h.render();return true;}if(t.dataset?.chatBudget){this.budgetDraft={...(this.budgetDraft||this.current.turn_budget),[t.dataset.chatBudget]:Number(t.value)};return true;}if(t.dataset?.chatSetting){this.settingsDraft={...(this.settingsDraft||this.settingsInfo.settings),[t.dataset.chatSetting]:t.dataset.chatSetting==='automatic_tokens'?t.checked:['run_on','thinking'].includes(t.dataset.chatSetting)?t.value:t.dataset.chatSetting==='stop'?t.value.split('\n').filter(Boolean):Number(t.value.replace(',','.'))};this.settingsReview=null;this.settingsError='';this.settingsSeq=(this.settingsSeq||0)+1;this.schedulePreview();return true;}if(t.id==='chat-system'){this.systemDraft=t.value;return true;}if(t.form?.id==='chat-create'&&t.name){this.newDraft[t.name]=t.value;if(t.name==='model'&&this.backend==='local'){this.h.render();return true;}}if(t.id==='chat-message'){if(this.editPrefix&&!t.value.startsWith(this.editPrefix)){this.editPrefix=null;this.editStep=null;}
   this.message=t.value;measure(t);this.drafts.snapshot();return true;}if(t.id==='chat-search'){this.search=t.value;this.h.render();return true;}if(t.id==='chat-backend'){
   if(this.backend!==t.value){
    // A local instruction draft must never follow the provider switch.
    const draft=this.newDraft;
    [draft.system_prompt,draft.other_system_prompt]=[draft.other_system_prompt||'',draft.system_prompt||''];
    this.backend=t.value;
   }
   this.h.render();return true;
  }if(t.id==='chat-provider'){this.provider=t.value;this.h.render();return true;}return false;}
 stage(text,media=[]){this.message=(this.message?this.message+'\n\n':'')+text;this.pendingInsert=this.message;for(const m of media)if(!this.attachments.some(a=>a.media_ref===m.media_ref))this.attachments.push({...m,name:m.filename||m.name||'Source image'});this.h.open(this.current?'chat/'+this.current.id:'chat');}
 ownsUpload(row){
  return row.chat===this.current?.id&&row.task===this.current?.task?.id&&row.edit===this.editTarget?.tail;
 }
 hasUploading(){return [...this.uploads.values()].some(r=>this.ownsUpload(r)&&['queued','uploading'].includes(r.state));}
 async attach(file){if(file)await this.attachBatch([file]);}
 async attachBatch(files){
  if(this.pendingTask?.action==='repeat'||this.pendingTask?.action==='new')return;
  const pending=[];
  for(const file of files){
   const existing=this.fileUploads.get(file);
   if(existing&&this.ownsUpload(existing)&&['queued','uploading','ready'].includes(existing.state))continue;
   const selection=Math.max(this.selection||0,...this.attachments.map(a=>a.selection||0))+1;
   this.selection=selection;
   const row={id:operationKey(),chat:this.current?.id,task:this.current?.task?.id,edit:this.editTarget?.tail,
    selection,file,name:file.name,state:'queued',done:0,total:file.size};
   this.uploads.set(row.id,row);this.fileUploads.set(file,row);pending.push(row);
  }
  replayFiles(this.current?.task,[...this.attachments,...[...this.uploads.values()].filter(r=>this.ownsUpload(r)&&['queued','uploading'].includes(r.state))]);
  this.incompleteFiles=false;
  await this.drafts.flushComposer();
  for(const row of pending){
   if(!this.ownsUpload(row)||this.uploads.get(row.id)!==row||row.state!=='queued')break;
   await this.uploadAttachment(row);
  }
 }
 async uploadAttachment(row){
  if(row.state==='uploading'||!this.ownsUpload(row))return;
  const owner=this.h.owner(),current=()=>this.uploads.get(row.id)===row&&this.h.owns(owner)&&this.ownsUpload(row);
  row.abort=new AbortController();row.state='uploading';row.error='';this.h.render();
  try{
   const media=await uploadMedia(this.client,row.file,{operation:row.id,purpose:'chat_attachment',signal:row.abort.signal,
    progress:(done,total)=>{row.done=done;row.total=total;if(current())this.h.render();}});
   if(!current()||row.abort.signal.aborted){row.state='cancelled';return;}
   row.state='ready';
   if(!this.attachments.some(m=>m.media_ref===media.media_ref)){
    const {inputField,inputVersion,selection,name}=row;
    this.attachments.push({...media,inputField,inputVersion,selection,name});
    this.attachments.sort((a,b)=>(a.selection||0)-(b.selection||0));
    // The composer, replay card and request must agree even when the
    // replacement for the first field was the last file selected.
    const {fields,slots,extra}=replayFiles(this.current?.task,this.attachments);
    if(fields.length)this.attachments=[...fields.map(f=>slots.get(f.id)).filter(Boolean),...extra];
   }
   this.drafts.snapshot();this.h.render();
  }catch(error){
   row.state=error.name==='AbortError'?'cancelled':'failed';
   row.error=error.name==='AbortError'?'Upload cancelled. Your file and message draft are kept.':error.publicMessage||error.message||t('chat.fileFailed');
   if(current()&&!this.client.isSessionLoss(error))this.h.render();
  }
 }

 insertCompletedAttachments(){for(const row of this.current?.attachment_cards||[])if(row.end_confirmed&&this.pendingAttachmentTasks.has(row.id)){this.pendingAttachmentTasks.delete(row.id);if(row.result?.text){this.message+=(this.message?'\n\n':'')+row.result.text;this.settingsNotice='Attachment result inserted. Edit it, then choose Send.';}}}
 async attachmentTask(ref,task){const owner=this.h.owner();try{const current=await this.client.call('/chats/'+this.current.id+'/attachment-task',{method:'POST',body:{media_ref:ref,task,operation_id:operationKey()}});if(!this.h.owns(owner))return;this.current=current;this.pendingAttachmentTasks.add(current.attachment_cards.at(-1).id);this.attachments=this.attachments.filter(m=>m.media_ref!==ref);this.insertCompletedAttachments();this.h.render();this.schedule();}catch(error){if(this.h.owns(owner)&&!this.client.isSessionLoss(error)){this.error=error.publicMessage||'This attachment task could not start.';this.h.render();}}}
 async attachmentStop(id,force=false){const owner=this.h.owner(),chat=this.current?.id;try{await this.client.call('/task-models/'+id+(force?'/force-stop':'/cancel'),{method:'POST',body:{},timeoutMs:30000});if(this.h.owns(owner)&&this.current?.id===chat)await this.enter('chat/'+chat);}catch(error){if(this.h.owns(owner)&&this.current?.id===chat&&!this.client.isSessionLoss(error)){this.error=error.publicMessage||'The attachment runtime could not be stopped. Check its status before trying again.';this.h.render();}}}
 attachmentCards(){return (this.current?.attachment_cards||[]).map(r=>`<article class="local-card chat-task-card chat-service-notice ${r.error?'chat-service-error':'chat-service-info'}" data-render-key="attachment-task-${e(r.id)}"><span class="chat-service-label">${e(t('chat.serviceLabel'))}</span><h3>${e({'asr.transcribe':'Transcribe','ocr.document':'Read text','vision.describe':'Describe image'}[r.task])}</h3><p role="status">${e(r.phase||r.state)}${r.total_units?' · '+r.completed_units+'/'+r.total_units:''}${r.queue_reason?' · '+e(r.queue_reason):''}</p>${r.error?`<p role="alert">${e(r.error)}</p>`:''}${!r.end_confirmed?`<button type="button" class="button secondary" data-chat-task-stop="${e(r.id)}">${interfaceText("Stop")}</button>${['unknown','cancelling'].includes(r.state)?`<button type="button" class="button secondary" data-chat-task-stop="${e(r.id)}" data-chat-task-force="true">${interfaceText("Force stop model")}</button>`:''}`:r.result?.text?`<button type="button" class="button secondary" data-chat-task-insert="${e(r.id)}">${interfaceText("Insert editable text")}</button>`:''}<a href="#studio/${r.task}?run=${e(r.id)}">${interfaceText("Open in Studio")}</a></article>`).join('');}
 attachmentPanel(){const profile=this.profiles.find(p=>p.id===this.current?.model),vision=!!profile?.tasks?.['vision.describe'];return filePicker(`id="chat-attachment" hidden multiple aria-label="Attach file"`)+`<div class="chat-attachments">${[...this.uploads.values()].filter(r=>this.ownsUpload(r)&&r.state!=='ready').map(r=>`<div class="chat-attachment-chip chat-service-notice ${r.state==='failed'?'chat-service-error':r.state==='cancelled'?'chat-service-warning':'chat-service-info'}" data-render-key="upload-${e(r.id)}"><span class="chat-service-label">${e(t('chat.serviceLabel'))}</span><span>${e(r.name)}</span><span role="${r.state==='failed'?'alert':'status'}">${r.state==='uploading'?e(t('chat.fileUploading'))+' '+Math.floor(r.done/Math.max(1,r.total)*100)+'%':e(r.error)}</span>${r.state==='uploading'?`<button type="button" class="personal-row-link" data-chat="attachment-upload-cancel" data-id="${e(r.id)}">${interfaceText("Cancel upload")}</button>`:`<button type="button" class="personal-row-link" data-chat="attachment-upload-retry" data-id="${e(r.id)}">${e(t('chat.retryUpload'))}</button><button type="button" class="personal-row-link" data-chat="attachment-upload-dismiss" data-id="${e(r.id)}">${e(t('chat.dismiss'))}</button>`}</div>`).join('')}${this.attachments.map((m,index)=>attachmentView(m,this.current,vision,index)).join('')}</div>`;}


 async create(form){const data=new FormData(form),backend=data.get('backend'),owner=this.h.owner(),sequence=this.seq,carriedSettings=this.newDraft.settings?structuredClone(this.newDraft.settings):null,intent=this.newDraftIntent||'new';
  const agent=this.agents.find(a=>a.id===data.get('agent_id'));
  // Keep the previous new-chat hint independent of the selected UI catalog.
  // The owner's messages and explicit requests determine the response language.
  const locale=/^ru(?:-|$)/i.test(globalThis.navigator?.language||'')?'ru':'en';
  const body={backend,...(globalThis.document?.documentElement?.lang?{locale}:{}),model:backend==='local'&&agent?agent.definition.model_profile:data.get('model'),...(agent?{agent_id:agent.id}:data.get('task_mode')?{task_mode:true}:{}),system_prompt:data.get('system_prompt')||'',...(backend==='remote'?{provider_id:data.get('provider'),context_window:Number(data.get('context_window')||32768)}:{})};
  if(backend==='local'&&!modelStatus(this.profiles.find(p=>p.id===body.model),'chat').ready)throw {publicMessage:'The selected model is not ready for Chat. Prepare this exact model in My models; your draft is kept.'};
  if(backend==='local'&&carriedSettings){const preview=await this.client.call('/local-ai/models/'+encodeURIComponent(body.model)+'/settings/preview',{method:'POST',body:carriedSettings});if(!this.h.owns(owner)||sequence!==this.seq)return;if(preview.plan?.blocked)throw {publicMessage:preview.plan.reason};}
  const c=await this.client.call('/chats',{method:'POST',body});if(!this.h.owns(owner)||sequence!==this.seq)return;if(carriedSettings){this.newChatSettings={id:c.id,settings:carriedSettings};saveModelDraft(this.client,'chat','settings:'+c.id,{settings:carriedSettings});}clearModelDraft(this.client,'chat',intent);this.newDraft={};this.newDraftIntent=null;this.creating=false;this.message=this.pendingInsert??this.message;this.pendingInsert=null;this.newChatDraft=c.id;this.h.open(this.workspace.link(c.id).slice(1));
 }
 pendingSend(){return this.sendReceipts.get(this.current?.id);}
 async sendSnapshot(row){if(row.busy||row.id!==this.current?.id)return;
  if(this.current.task_mode)this.revealRequest={id:row.id,revision:this.current.task.revision};
  let accepted=false;this.focusComposer();const owner=this.h.owner(),seq=this.seq;row.busy=true;this.busy=true;this.h.render();try{await this.client.call('/chats/'+row.id+'/send',{method:'POST',body:row.body});accepted=true;const next=await this.client.call('/chats/'+row.id);this.sendReceipts.delete(row.id);clearModelDraft(this.client,'chat','send:'+row.id);if(this.h.owns(owner)&&this.current?.id===row.id&&seq===this.seq){this.current=next;this.schedule();}}catch(error){row.unconfirmed=true;row.checked=false;if(this.h.owns(owner)&&this.current?.id===row.id&&seq===this.seq&&!this.client.isSessionLoss(error)){this.error=this.current?.task_mode?say(this.current,'Не удалось подтвердить отправку. Текст и вложения сохранены.','Delivery is unconfirmed. Your text and files are kept.'):error.publicMessage||'Message acceptance is unconfirmed. Your submitted input is kept separately from the next draft.';if(!accepted&&(['task_revision_changed','turn_changed'].includes(error.code)||[400,403,413,422].includes(error.status))){
     const rejected=error.code==='task_revision_changed'||error.code==='turn_changed';
     if(rejected){
      const fresh=await this.client.call('/chats/'+row.id);
      if(!this.h.owns(owner)||this.current?.id!==row.id||seq!==this.seq)return;
      this.current=fresh;
      this.error=say(fresh,'Чат изменился. Проверьте последнее сообщение. Отправки не было.','The chat changed. Review the latest message. Nothing was sent.');
     }
     if(row.body.task_id!==this.current.task?.id||error.code==='turn_changed'){
      this.rejectedDraft=row;
     }else{
      if(row.edit){
       this.suspendedDraft={text:this.message,files:this.attachments};
       this.editTarget=row.body.expected_turn;this.editing=true;
       this.message=row.text;this.attachments=row.media;
      }else if(!this.message&&!this.attachments.length){
       this.message=row.text;this.attachments=row.media;
      }else if(!rejected&&!this.current.task&&!this.current.task_mode&&!this.editing&&!row.media.length&&!this.attachments.length&&!this.hasUploading()&&!this.incompleteFiles){
       // Both fragments are plain, unsent text in this same conversation.
       // A rejected edit, stale operation or file draft must stay separate.
       this.message=row.text+'\n\n'+this.message;
      }else this.rejectedDraft=row;
     }
     this.sendReceipts.delete(row.id);clearModelDraft(this.client,'chat','send:'+row.id);
   }}}finally{row.busy=false;this.busy=false;if(this.h.owns(owner)&&this.current?.id===row.id&&seq===this.seq)this.h.render();}}
 async checkSend(){const row=this.pendingSend();if(!row||row.busy)return;const owner=this.h.owner(),seq=this.seq;row.busy=true;this.h.render();try{const next=await this.client.call('/chats/'+row.id);if(next.messages.some(m=>m.operation_id===row.operation_id)){this.sendReceipts.delete(row.id);clearModelDraft(this.client,'chat','send:'+row.id);}else row.checked=true;if(this.h.owns(owner)&&this.current?.id===row.id&&seq===this.seq){this.current=next;this.error='';this.schedule();}}catch(error){if(this.h.owns(owner)&&this.current?.id===row.id&&!this.client.isSessionLoss(error))this.error=say(this.current,'Не удалось проверить отправку. Сообщение сохранено.',error.publicMessage||'Saved message status could not be read. The submitted input is kept.');}finally{row.busy=false;if(this.h.owns(owner)&&this.current?.id===row.id&&seq===this.seq)this.h.render();}}
 sendReceiptPanel(){
  const failed=this.rejectedDraft;
  if(failed&&failed.id===this.current?.id&&!this.pendingSend())return `<details class="chat-service-notice chat-service-warning"><summary>${say(this.current,'Неотправленный текст · скопировать вручную','Unsent draft · copy manually')}</summary>
   <p>${e(failed.text)}</p><small>${e(failed.media.map(m=>m.name||m.filename).join(' · '))}</small>
   <button type="button" class="button secondary" data-chat="close-draft">${say(this.current,'Закрыть','Dismiss')}</button></details>`;
  const row=this.pendingSend();return row?`<section class="chat-send-receipt chat-service-notice chat-service-warning" aria-label="${say(this.current,'Состояние отправки','Submitted message status')}"><span class="chat-service-label">${e(t('chat.serviceLabel'))}</span><p role="status">${row.busy?t('chat.checkAcceptance'):row.checked?t('chat.noSendReceipt'):t('chat.unknownSend')}</p><div class="local-actions"><button type="button" class="button secondary" data-chat="send-check" ${row.busy?'disabled':''}>${e(t('chat.checkMessage'))}</button>${row.checked?`<button type="button" class="button secondary" data-chat="send-resume" ${row.busy?'disabled':''}>${e(t('chat.sameSavedMessage'))}</button>`:''}</div><details><summary>${e(t('chat.submittedInput'))}</summary><p class="local-text">${e(row.text)}</p>${row.media.map(m=>`<p>${e(m.name||m.filename||'Attachment')}</p>`).join('')}</details></section>`:'';}
 async submit(form){
  if(form.id==='chat-send'&&(waiting(this.current)||form.dataset?.answer)){
   const m=waiting(this.current);
   if(m&&form.dataset?.answer===m.approval_run.pending.id)return answer(this,m,'answer-question',{dataset:{pendingId:form.dataset.answer}});
   return;
  }
  if(this.busy||['new','repeat'].includes(this.pendingTask?.action)||form.id==='chat-send'&&(this.h.route()!=='chat/'+this.current?.id||active(this.current)||this.pendingSend()||this.hasUploading()||this.current?.provider_removed||(!this.message.trim()&&!this.attachments.length)))return;
  if(form.id==='chat-send'){const operation_id=operationKey(),row={id:this.current.id,operation_id,text:this.message,edit:this.editing,media:[...this.attachments],body:{text:this.message,operation_id,...(this.current.task?{task_id:this.current.task.id,task_revision:this.current.task.revision,...(this.editStep?{edit_step:this.editStep}:{})}:{}),...(this.editing||this.attachments.length?{attachments:this.attachments.map(m=>m.media_ref)}:{}),...(this.editing?{edit_last:true,expected_turn:this.editTarget}:{})}};this.incompleteFiles=false;this.sendReceipts.set(row.id,row);saveModelDraft(this.client,'chat','send:'+row.id,row);if(this.editing)this.finishEdit();else{this.message='';this.attachments=[];this.editPrefix=null;this.editStep=null;}await this.sendSnapshot(row);return;}
  const owner=this.h.owner();this.busy=true;try{await this.create(form);}catch(error){if(this.h.owns(owner))this.error=error.publicMessage||'The chat could not be created. Your draft is kept.';}finally{this.busy=false;if(this.h.owns(owner))this.h.render();}
 }

 async action(action,id,target){const c=this.current,owner=this.h.owner();if(c&&this.h.route().startsWith('chat/')&&this.h.route().slice(5)!==c.id)return;
  if(action.startsWith('fleet-'))return fleetChat.action(this,action.slice(6),target);
  if(action.startsWith('solve-'))return taskAction(this,action.slice(6),target);
  if(action.startsWith('workspace-')){await this.workspace.attach(action==='workspace-clear',action==='workspace-check');return;}
  if(action==='send-check'){await this.checkSend();return;}if(action==='send-resume'){const row=this.pendingSend();if(row?.checked)await this.sendSnapshot(row);return;}
  if(action==='attach-file'){document.getElementById('chat-attachment')?.click();return;}
  if(action.startsWith('attachment-upload-')){const row=this.uploads.get(id);if(!row||!this.ownsUpload(row))return;if(action==='attachment-upload-cancel')row.abort?.abort();if(action==='attachment-upload-retry')await this.uploadAttachment(row);if(action==='attachment-upload-dismiss')this.uploads.delete(id);this.h.render();return;}
  if(['speech-settings','chat-details'].includes(action)){if(!this.settingsOpen||!target?.closest?.('#chat-model-settings'))this.settingsReturn=target;this.settingsSection=action==='speech-settings'?'speech':'details';this.settingsOpen=true;clearTimeout(this.previewTimer);this.settingsSeq++;this.detailsSequence=(this.detailsSequence||0)+1;this.h.render();globalThis.document?.querySelector?.(action==='speech-settings'?'#chat-speech-title':'[data-chat=settings-close]')?.focus({preventScroll:true});return;}
  if(action==='message-details'||action==='diagnostics'){await this.messageInformation(id,action==='diagnostics',target);return;}
  if(action==='retry'||action==='retry-check'){await this.retryAttempt(c,id,action==='retry-check');return;}
  if(action==='dictation-record'&&!this.settingsOpen)this.settingsReturn=target;
  if(await this.speech.action(action,id))return;
  if(action==='choose-model'){this.chooseModelForNewChat();return;}
  if(action==='new-settings-defaults'){delete this.newDraft.settings;this.storeModelDraft();this.h.render();return;}
  if(action==='stop-check'&&target?.dataset?.id){try{await this.client.call('/chats/'+c.id+'/messages/'+target.dataset.id+'/details');if(this.h.owns(owner)&&this.current?.id===c.id)await this.enter('chat/'+c.id);}catch(error){if(this.h.owns(owner)&&this.current?.id===c.id&&!this.client.isSessionLoss(error)){this.error=error.publicMessage||'This attempt’s status could not be confirmed. Your draft is kept.';this.h.render();}}return;}
  if(action==='stop'||action==='stop-check'){await this.stopRequest(c,target?.dataset?.requestId||activeMessage(c)?.request_id,action==='stop-check');return;}
  if(action.startsWith('agent-queue-')){const row=c.messages.map(m=>m.agent_queue_review).find(r=>r?.id===id);try{await agentQueueCommand(this,row,action.slice(12),()=>this.h.owns(owner)&&this.current?.id===c.id);if(this.h.owns(owner)&&this.current?.id===c.id)await this.enter('chat/'+c.id);}catch(error){if(this.h.owns(owner)&&this.current?.id===c.id&&!this.client.isSessionLoss(error)){this.error=error.publicMessage||error.message||'The resource action is unconfirmed. Check status before retrying.';this.h.render();}}return;}
  if(action.startsWith('queue-')){await this.queueAction(c,target.dataset.requestId,action.slice(6),target);return;}
  if(action==='settings-close'){await this.closeSettings();return;}if(action==='settings-open'){if(!this.settingsOpen||!target?.closest?.('#chat-model-settings'))this.settingsReturn=target;this.settingsSection='model';this.settingsOpen=true;this.settingsFocus=['budget','context','output'].includes(target?.dataset?.chatLimitFocus)?target.dataset.chatLimitFocus:null;this.settingsError='';this.h.render();const selector={budget:'[data-chat-budget="tokens"]',context:'[data-chat-setting="context_tokens"]',output:'[data-chat-setting="max_tokens"]'}[this.settingsFocus];const field=selector?document.querySelector(selector):null;if(field){field.focus();field.scrollIntoView?.({block:'center'});}else document.querySelector('[data-chat=settings-close]')?.focus();this.schedulePreview();return;}
  if(action==='amend-answer'){
   const c=this.current,a=c.task?.answers?.find(entry=>entry.id===target.dataset.pendingId);
   if(!a)return;
   const lead=say(c,'Уточняю ответ','Revising my reply');
   const editor=document.getElementById('chat-message');
   if(!editor)return;
   const prefix=(editor.value?editor.value+'\n':'')+lead+' «'+readableQuestion(c,a.question)+'» — ';
   editor.value=prefix+a.text;this.draftInput(editor);
   editor.focus({preventScroll:true});editor.setSelectionRange(prefix.length,editor.value.length);
   return;
  }
  if(action==='jump'){const pane=document.getElementById('chat-transcript');reveal(pane);return;}
  if(action==='copy-code'){await this.feedback.copy(target.dataset.copyKey,target.closest('.chat-code').querySelector('code').textContent);return;}
  if(action==='copy'){await this.feedback.copy(target.dataset.copyKey||c.id+':'+id+':message',c.messages.find(m=>m.id===id)?.content||'');return;}
  if(action==='clear-search'){
   this.search='';this.h.render();
   const input=globalThis.document?.getElementById?.('chat-search');
   if(input){input.value='';input.focus();}
   return;
  }
  if(action==='back-list'){
   this.storeModelDraft();this.creating=false;
   if(location.hash!=='#chat?view=list')this.h.open('chat?view=list');
   else{this.h.render();document.querySelector('.chat-list [data-chat=new]')?.focus();}
   return;
  }
  if(action==='new'){this.creating=true;this.current=null;this.message='';if(this.h.route()!=='chat'||globalThis.location?.hash==='#chat?view=list')this.h.open('chat?new=1');else{this.h.render();globalThis.document?.querySelector?.('#chat-kind')?.focus();}return;}
  if(action==='close-draft'){this.rejectedDraft=null;this.h.render();return;}
  if(action==='acknowledge-files'){this.incompleteFiles=false;this.drafts.snapshot();this.h.render();return;}
  if(action==='cancel-edit'){this.finishEdit();this.h.render();return;}
  if(action==='edit'){
   if(this.editing||this.hasUploading())return;
   const m=c.messages.findLast(m=>m.role==='user');
   if(!m||id&&id!==m.id)return;
   this.suspendedDraft={text:this.message,files:this.attachments.filter(restorableFile),prefix:this.editPrefix,step:this.editStep};
   this.editTarget=turnAnchor(c);this.editPrefix=null;this.editStep=null;
   this.message=m?.content||'';this.attachments=(m?.attachments||[]).map(ref=>({...m.attachment_metadata?.[ref],media_ref:ref,name:m.attachment_metadata?.[ref]?.filename||'Attachment',media_type:m.attachment_metadata?.[ref]?.media_type||'application/octet-stream'}));this.editing=true;this.h.render();document.getElementById('chat-message')?.focus();return;}
  if(action.startsWith('preset-')||action==='settings-reset'){
   this.settingsDraft=action==='settings-reset'?{...this.settingsInfo.defaults}:presetSettings(this.settingsDraft||this.settingsInfo.settings,this.settingsInfo.defaults,action.slice(7));
   this.settingsReview=null;this.settingsError='';this.h.render();this.schedulePreview();return;
  }
  if(action==='settings-cancel'){this.settingsDraft=null;this.settingsReview=null;this.h.render();return;}
  try{
   if(action==='memory-risk'){
    const memory=(this.settingsReview?.plan||this.settingsInfo.plan).memory_assessment;
    if(!await ownerDialog({title:'Allow memory pressure risk?',message:memory.message+' This may make the desktop unresponsive or cause the system to stop the model.',action:'I accept the memory pressure risk'}))return;
    await this.client.call('/local-ai/memory-risk',{method:'POST',body:{profile_id:c.model,settings:this.settingsDraft||this.settingsInfo.settings,confirmations:['memory_pressure_risk']}});await this.previewSettings();return;
   }
   if(action==='holder-stop'){await this.client.call(target.dataset.kind==='agent'?'/agents/runs/'+id+'/cancel':'/local-ai/generations/'+id+'/cancel',{method:'POST',body:{}});await this.previewSettings();return;}
   if(['settings-save','settings-default','settings-confirm'].includes(action)){
    const settings=this.settingsDraft||this.settingsInfo.settings;clearTimeout(this.previewTimer);this.settingsSeq=(this.settingsSeq||0)+1;
    const error=settingsValidationError(settings,this.settingsInfo,c.backend);if(error)throw {publicMessage:error};
    this.settingsSaving=true;this.settingsError='';this.h.render();
    const preview=await this.client.call('/chats/'+c.id+'/settings/preview',{method:'POST',body:settings});this.settingsReview=preview;
    if(preview.plan.blocked||preview.plan.memory_assessment?.hard_exceeded?.length)throw {publicMessage:preview.plan.blocked?preview.plan.reason:preview.plan.memory_assessment.message};
    await this.client.call('/chats/'+c.id,{method:'PATCH',body:{settings,system_prompt:this.systemDraft??c.system_prompt,confirm_reload:true,save_default:action==='settings-default'}});
    clearModelDraft(this.client,'chat','settings:'+c.id);this.settingsDraft=null;this.settingsReview=null;this.systemDraft=null;this.settingsOpen=false;clearTimeout(this.previewTimer);this.settingsSeq=(this.settingsSeq||0)+1;
    this.settingsNotice='Settings saved · applies to the next message';this.settingsSaving=false;
    await this.enter('chat/'+c.id);document.querySelector('[data-chat=settings-open]')?.focus();return;
   }
   if(action==='budget-save'){await this.client.call('/chats/'+c.id,{method:'PATCH',body:{turn_budget:this.budgetDraft||c.turn_budget}});this.budgetDraft=null;}
   if(action==='allow-remote-tools')await this.client.call('/chats/'+c.id,{method:'PATCH',body:{allow_remote_tools:true,confirm_remote_tools:true}});
   if(action==='switch-agent')await this.client.call('/chats/'+c.id,{method:'PATCH',body:{agent_id:c.available_agent_version.id}});
   if(action==='question-option'||action==='answer-question')return answer(this,c.messages.find(m=>m.id===id),action,target);
   if(action==='approve-tool'||action==='deny-tool'){
    const m=c.messages.find(m=>m.id===id),r=m?.approval_run,p=r?.pending;
    if(!p||p.id!==target.dataset.pendingId)throw {publicMessage:'The pending proposal changed. Review it again.'};
    await this.client.call('/chats/'+c.id+'/decision',{method:'POST',body:{operation_id:operationKey(),expected_revision:r.revision,pending_id:p.id,pending_digest:p.digest,decision:action==='approve-tool'?'approve':'deny'}});
   }
   if(action==='continue'){this.focusComposer();await this.client.call('/chats/'+c.id+'/send',{method:'POST',body:{continue:true,expected_turn:turnAnchor(c),operation_id:operationKey()}});}
   if(action==='force-stop')await this.client.call('/local-ai/runtime/force-stop',{method:'POST',body:{profile_id:target?.dataset?.profileId||c.model},timeoutMs:30000});
   if(action==='regenerate'){this.focusComposer();await this.client.call('/chats/'+c.id+'/send',{method:'POST',body:{regenerate:true,expected_turn:turnAnchor(c),operation_id:operationKey()}});}
   if(action==='rename'){const title=await ownerDialog({title:'Rename conversation',value:c.title,action:'Save name'});if(!this.h.owns(owner))return;if(title?.trim())await this.client.call('/chats/'+c.id,{method:'PATCH',body:{title}});}
   if(action==='system'){const system_prompt=document.getElementById('chat-system').value;await this.client.call('/chats/'+c.id,{method:'PATCH',body:{system_prompt}});}
   if(action==='delete'){if(!await ownerDialog({title:isRu()?'Удалить чат?':'Delete conversation?',
     message:isRu()?'Чат и его сообщения будут удалены с этого устройства.':'This removes the saved conversation and its messages from this Personal home.',
     action:isRu()?'Удалить чат':'Delete conversation',destructive:true})||!this.h.owns(owner))return;await this.client.call('/chats/'+c.id,{method:'DELETE',body:{confirm:true}});if(c.backend==='fleet')fleetChat.deleted(this,c);this.drafts.deleted(c.id);if(this.h.owns(owner))this.h.open('chat');return;}
   if(action==='export'){const file=await this.client.call('/chats/'+c.id+'/export'),url=URL.createObjectURL(new Blob([file.content],{type:'text/markdown'})),a=document.createElement('a');a.href=url;a.download=file.filename;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);return;}
   if(action==='summary'){
    const next=await this.client.call('/chats',{method:'POST',body:{backend:c.backend,model:c.model,provider_id:c.provider_id,system_prompt:c.system_prompt}});
    await this.client.call('/chats/'+next.id+'/send',{method:'POST',body:{summary_of:c.id,operation_id:operationKey()}});this.h.open('chat/'+next.id);return;
   }
   if(this.h.owns(owner))await this.enter('chat/'+c.id);
  }catch(err){if(this.h.owns(owner)&&!this.client.isSessionLoss(err)){if(this.settingsOpen)this.settingsError=err.publicMessage||'Settings could not be saved.';else this.error=err.code==='delivery_pending'?(isRu()?'Сначала завершите доставку ответа. Проверьте исходный запрос.':'Finish delivery first. Check the original request.'):err.code==='turn_changed'?say(c,'Ответ изменился. Обновите чат перед повтором.','The answer changed. Refresh the conversation before retrying.'):c?.task_mode?say(c,'Действие не подтверждено. Проверьте состояние задачи.','Action unconfirmed. Check task status.'):err.publicMessage||'The chat action could not be completed.';this.settingsSaving=false;this.h.render();}}
 }
 newModelSettingsFields(){
  const settings=this.newDraft.settings;if(!settings)return '';
  const labels={automatic_tokens:'Automatically fit context and response',context_tokens:'Context size (tokens)',max_tokens:'Max output tokens',temperature:'Temperature',top_p:'Top-p',top_k:'Top-k',min_p:'Min-p',repeat_penalty:'Repeat penalty',presence_penalty:'Presence penalty',frequency_penalty:'Frequency penalty',seed:'Seed',gpu_layers:'GPU layers',run_on:'Run on',thinking:'Thinking / reasoning',stop:'Stop sequences (one per line)'};
  return `<details><summary>${interfaceText("Preserved model settings")}</summary><p>Start chat checks these settings for the selected model. Review and Save them in the new chat before sending. You can explicitly use the selected model's defaults instead.</p><div class="chat-settings-grid">${Object.entries(settings).map(([key,value])=>`<label>${e(labels[key]||key)}${key==='automatic_tokens'?`<input type="checkbox" data-chat-new-setting="automatic_tokens" ${value?'checked':''}>`:['run_on','thinking'].includes(key)?`<select data-chat-new-setting="${e(key)}">${(key==='run_on'?['auto','cpu','gpu']:['off','on']).map(option=>`<option value="${option}" ${option===value?'selected':''}>${option}</option>`).join('')}</select>`:key==='stop'?`<textarea data-chat-new-setting="stop" rows="3">${e((value||[]).join('\n'))}</textarea>`:`<input type="text" inputmode="decimal" data-chat-new-setting="${e(key)}" value="${e(value)}">`}</label>`).join('')}</div><button type="button" class="button secondary" data-chat="new-settings-defaults">${interfaceText("Use selected model defaults")}</button></details>`;
 }
 page(){const c=this.current,ready=this.profiles,agents=this.agents,chosenAgent=agents.find(a=>a.id===this.newDraft.agent_id)||agents[0],agentReady=!!chosenAgent&&ready.some(p=>p.id===chosenAgent.definition.model_profile&&modelStatus(p,'chat').ready),modelReady=modelStatus(ready.find(p=>p.id===this.newDraft.model),'chat').ready,providers=this.providers,provider=providers.find(p=>p.id===this.provider)||providers[0];
  const query=this.search.trim().toLocaleLowerCase();
  const matches=this.items.filter(item=>!query||[item.title,this.chatTitle(item),modelName(item,this)].some(value=>value?.toLocaleLowerCase().includes(query)));
  const empty=query?`<div class="chat-no-matches" role="status"><p>${ui('No matching chats')}</p><button type="button" class="button secondary" data-chat="clear-search">${ui('Clear search')}</button></div>`:`<p>${ui('No conversations yet. Choose New chat to begin.')}</p>`;
  const listing=`<aside class="chat-list" aria-label="${ui('Conversations')}" ${this.settingsOpen?'inert':''}><button class="button primary" data-chat="new">${icon('plus')}${ui('New chat')}</button><label for="chat-search"><span class="sr-only">${ui('Search conversations')}</span><input placeholder="${ui('Search conversations')}" id="chat-search"  type="search" value="${e(this.search)}"></label>${matches.map(c=>conversationListItem(c,this)).join('')||empty}</aside>`;
  const create=`<section class="chat-conversation chat-create-panel" data-render-key="chat-create">${this.creating?`<button type="button" class="button secondary chat-list-return" data-chat="back-list">← ${isRu()?"Все чаты":"All chats"}</button>`:""}<h2>${ui(this.creating?'New chat':'Talk to a model')}</h2><p>${isRu()?'История хранится на этом компьютере. Выберите модель или одобренного агента.':'Conversations stay in this Personal home. Choose a model or an approved Agent.'}</p>${fleetChat.chooser(this)}${this.newDraft.source_chat?`<p class="local-message chat-service-notice chat-service-info" role="status"><span class="chat-service-label">${e(t('chat.serviceLabel'))}</span>${interfaceText("This starts a separate chat with the selected model. The original conversation, its model and saved messages stay in")} <a href="#chat/${e(this.newDraft.source_chat.id)}">${e(this.newDraft.source_chat.title||'the original chat')}</a>. Your unsent message, attachments and settings are kept below.</p>`:''}<form id="chat-create" class="local-form"><label>${ui('Chat with')}<select id="chat-kind" name="kind" aria-label="${ui('Chat with')}"><option value="model" ${this.agentMode==='model'?'selected':''}>${ui('A model')}</option><option value="agent" ${this.agentMode==='agent'?'selected':''}>${ui('An approved Agent')}</option></select></label>${this.agentMode==='agent'?agents.length?`<label>${ui('Approved Agent')}<select name="agent_id" aria-label="${ui('Approved Agent')}">${agents.map(a=>`<option value="${e(a.id)}" ${chosenAgent?.id===a.id?'selected':''}>${e(a.name)} · Version ${e(a.version)}</option>`).join('')}</select></label>`:`<p>${ui('No approved Agent.')} <a href="#library/agents">${ui('Create and approve an Agent')}</a>.</p>`:''}<label for="chat-backend">${ui('Where to run')}<select id="chat-backend" name="backend" aria-label="${ui('Where to run')}"><option value="local" ${this.backend==='local'?'selected':''}>${ui('Local · on this computer')}</option><option value="remote" ${this.backend==='remote'?'selected':''}>${ui('Remote · API provider')}</option></select></label>${this.backend==='local'?this.agentMode==='agent'?`<p>Pinned model: ${e(modelName({model:chosenAgent?.definition.model_profile,backend:'local'},this))}${agentReady?' · Ready':' · Needs setup'}</p>`:modelSelector({profiles:ready,task:'chat',value:this.newDraft.model,consumer:'chat',returnTo:this.newDraft.source_chat?'chat/'+this.newDraft.source_chat.id+'?new_model_chat=1':'chat',id:'chat-local-model',selectAttrs:`name="model" aria-label="${ui('Model')}"`}):providers.length?`<p class="chat-remote">${ui('Remote · messages leave this computer')}</p><label>${ui('Provider')}<select name="provider" id="chat-provider">${providers.map(p=>`<option value="${e(p.id)}" ${provider?.id===p.id?'selected':''}>${e(p.name)}</option>`).join('')}</select></label><label>${ui('Model ID')}<input name="model" required maxlength="256" value="${e(this.newDraft.model||'')}" list="remote-model-ids" placeholder="${ui('Enter a model ID')}"><datalist id="remote-model-ids">${(provider?.models||[]).map(m=>`<option value="${e(m)}">`).join('')}</datalist></label>`:`<p>${ui('No remote provider.')} <a href="#settings/integrations?tab=remote">${ui('Add a remote model provider')}</a>.</p>`}${this.backend==='remote'?`<label>${ui('Model context window (tokens)')}<input name="context_window" type="text" inputmode="numeric" value="${e(this.newDraft.context_window||(this.newDraft.remote_task_mode?32768:8192))}" required><span>${ui('Use the window documented by your provider. Counts are conservative estimates.')}</span></label>`:''}${taskContext(this)}${this.newDraft.source_chat?`<label for="chat-new-message">${ui('Unsent message')}<textarea id="chat-new-message" rows="3">${e(this.message)}</textarea></label>${this.attachments.length?`<p>Preserved attachments: ${this.attachments.map(m=>e(m.name||m.filename||'Attachment')).join(', ')}. They are sent only when you choose Send in the new chat.</p>`:''}`:''}${this.newModelSettingsFields()}<button class="button primary" ${this.busy||(this.backend==='local'?(this.agentMode==='agent'?!agentReady:!modelReady):!providers.length||this.agentMode==='agent'&&!agents.length)?'disabled':''}>${ui('Start chat')}</button></form></section>`;
  const workspace=this.workspace.panel(),detail=c?.backend==='fleet'?fleetChat.turn(c,this):workspace?`<div class="chat-workspace-pane">${workspace}${c?conversation(c,this):create}</div>`:(c?conversation(c,this):create);
  return `${this.error?chatService(`<p>${e(this.error)}</p>`,{level:'error',role:'alert'}):''}<div class="chat-feedback" role="${this.feedback.failed?'alert':'status'}">${this.feedback.notice?chatService(`<p>${e(this.feedback.notice)}</p>`,{level:this.feedback.failed?'error':'info'}):''}</div><div class="personal-chat ${c?'has-conversation':this.creating?'is-creating':''}">${listing}${detail}</div>`;
 }
}
