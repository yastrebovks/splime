/** Explicit context selection; navigation never sends a message or grants tools. */
import {chatService} from './chat-controls.js';
import {escapeText as e,operationKey} from './client.js';
import {t} from './studio-messages.js';
import {saveModelDraft,readModelDraft,clearModelDraft} from './model-selector.js';
const uuid=v=>typeof v==='string'&&/^[a-f0-9-]{36}$/.test(v);
export function workspaceIntent(hash=globalThis.location?.hash||''){
 const q=new URLSearchParams(hash.split('?')[1]||''),id=q.get('process');if(!uuid(id))return null;
 const raw=q.get('version'),version=raw&&/^[1-9]\d*$/.test(raw)?Number(raw):null,run=q.get('run');
 if(raw&&!Number.isSafeInteger(version)||run&&!uuid(run))return null;
 return {process_id:id,version,run_id:run||null,output:q.get('output')||null};
}
export function workspaceURL(chat,context){const q=new URLSearchParams({process:context.process_id});if(context.version)q.set('version',context.version);if(context.run_id)q.set('run',context.run_id);if(context.output)q.set('output',context.output);return '#chat'+(chat?'/'+chat:'')+'?'+q;}
export function processURL(context,chat){const q=new URLSearchParams();if(context.version)q.set('version',context.version);if(context.run_id)q.set('run',context.run_id);if(chat)q.set('chat',chat);return '#studio/process/'+context.process_id+(q.size?'?'+q:'');}
export function conversationPanel(context){const value={process_id:context.processId,version:context.version||null,run_id:context.runId||null,output:context.outputId||context.output||null},chat=context.chatId||new URLSearchParams(globalThis.location?.hash?.split('?')[1]||'').get('chat');return `<section class="local-card process-conversation"><h3>${e(t('workspace.conversation'))}</h3><p>${e(t('workspace.conversationHelp'))}</p><p>${e(t('workspace.version'))} ${e(value.version||'Draft')}${value.output?' · '+e(value.output):''}</p><a class="button secondary" href="${e(workspaceURL(uuid(chat)?chat:null,value))}">${e(t('workspace.openConversation'))}</a></section>`;}
export class ChatWorkspace {
 constructor(screen){this.s=screen;this.intent=null;this.pending=null;this.error='';}
 enter(){const next=workspaceIntent();if(next)this.intent=next;this.pending=readModelDraft(this.s.client,'chat','workspace:'+this.s.current?.id)||null;}
 link(chat){return this.intent?workspaceURL(chat,this.intent):'#chat/'+chat;}
 async attach(clear=false,check=false){const s=this.s,c=s.current;if(!c||this.pending?.busy)return;const owner=s.h.owner(),seq=s.seq;
  const prior=this.pending;const selection=clear?{process_id:null,version:null,run_id:null,output:null}:this.intent;
  if(!check&&!prior&&!selection)return;
  const row=prior||{body:{operation_id:operationKey(),expected_revision:c.workspace?.revision||0,...selection}};
  row.busy=true;this.pending=row;saveModelDraft(s.client,'chat','workspace:'+c.id,{body:row.body,unconfirmed:!!row.unconfirmed});s.h.render();
  try{if(!check)await s.client.call('/chats/'+c.id+'/workspace',{method:'POST',body:row.body});const value=await s.client.call('/chats/'+c.id+'/workspace');
   if(!s.h.owns(owner)||seq!==s.seq||s.current?.id!==c.id)return;
   c.workspace=value;this.error='';
   const matching=['process_id','version','run_id','output'].every(k=>k==='version'&&row.body.version===null&&row.body.run_id||((value[k]??null)===(row.body[k]??null)));
   if(matching){this.pending=null;clearModelDraft(s.client,'chat','workspace:'+c.id);this.intent=null;const q=new URLSearchParams(globalThis.location?.hash?.split('?')[1]||'');for(const k of ['process','version','run','output'])q.delete(k);globalThis.history?.replaceState?.(null,'','#chat/'+c.id+(q.size?'?'+q:''));}else{row.checked=true;this.error=t('workspace.selectionNotConfirmed');}
  }catch(err){if(s.h.owns(owner)&&seq===s.seq&&!s.client.isSessionLoss(err)){row.unconfirmed=true;this.error=err.publicMessage||t('workspace.selectionUnknown');saveModelDraft(s.client,'chat','workspace:'+c.id,{body:row.body,unconfirmed:true});}}
  finally{row.busy=false;if(s.h.owns(owner)&&seq===s.seq)s.h.render();}
 }
 panel(){const s=this.s,c=s.current,w=c?.workspace,p=this.intent; if(!p&&!w?.process_id&&!this.pending)return '';
  return `<section class="chat-workspace-context local-card" aria-label="${e(t('workspace.context'))}"><h3>${e(t('workspace.context'))}</h3>${w?.process_id?`<p>${e(w.process_name||t('workspace.process'))}${w.version?' · '+e(t('workspace.version'))+' '+e(w.version):''}${w.output?' · '+e(w.output):''}</p><a class="button secondary" href="${e(processURL(w,c.id))}">${e(t('workspace.openProcess'))}</a><button class="button secondary" data-chat="workspace-clear" ${this.pending?'disabled':''}>${e(t('workspace.detach'))}</button>`:''}${p?`<p>${e(t('workspace.selectionHelp'))}</p>${c?`<button class="button" data-chat="workspace-attach" ${this.pending?'disabled':''}>${e(t('workspace.useSelection'))}</button>`:`<p>${e(t('workspace.chooseChat'))}</p>`}`:''}${this.error?chatService(`<p>${e(this.error)}</p>`,{level:'error',role:'alert'}):''}${this.pending?`${chatService(`<p>${e(t('workspace.selectionUnknown'))}</p>`,{level:'warning',role:'status'})}<button class="button secondary" data-chat="workspace-check" ${this.pending.busy?'disabled':''}>${e(t('workspace.checkSelection'))}</button>${this.pending.checked?`<button class="button secondary" data-chat="workspace-resend">${e(t('workspace.repeatSelection'))}</button>`:''}`:''}</section>`;
 }
}
