import {ui as interfaceText} from './ui-copy.js';
import {controlLocale} from './ui-copy.js';
import {escapeText as e,operationKey} from './client.js';
import {ownerDialog} from './dialog.js';
import {chatService} from './chat-controls.js';

const bytes=n=>Number.isFinite(n)?(n/2**30).toFixed(1)+' GiB':'Unknown';
/** A memory estimate needing a decision is distinct from occupied resources. */
export function agentQueueReview(row,{chat=false,busy=false,ru=false,stop}={}){
 if(!row?.queue_review_digest)return '';
 const memory=row.memory_assessment,actions=row.queue_actions||[],review=!!memory?.risk_required;
 const button=(action,label)=>`<button type="button" class="button ${action==='try'?'primary':'secondary'}" ${chat?'data-chat="agent-queue-'+action+'"':'data-agent-action="queue-'+action+'"'} data-id="${e(row.id)}" ${busy?'disabled':''}>${e(label)}</button>`;
 if(ru){
  const info=Number.isFinite(memory?.estimated_bytes)?`<p>Оценка памяти · ${e(bytes(memory.estimated_bytes))}. Доступно · ${e(bytes(memory.available_bytes))}.</p>`:'';
  return chatService(`<h4>${review?'Нужно проверить оценку памяти':'Ожидание ресурсов'}</h4>${info}
   ${review?'<p>Оценка неполная. Фактический расход может быть выше. Без вашего решения модель не запустится.</p>':''}
   <div class="local-actions">${actions.includes('try')?button('try','Проверить и попробовать'):''}${actions.includes('extend')?button('extend','Продлить на 30 минут'):''}<a href="#settings/resources">Ресурсы</a></div>`,{level:review?'warning':'info',role:'status',key:'agent-queue-'+row.id});
 }
 const heading=memory?.blocked?memory.title:'Waiting for the selected runtime';
 const text=memory?.blocked?memory.summary:row.queue_reason;
 const content=`<h4>${e(heading||'Review model memory')}</h4><p>${e(text||'Resources are checked before work starts.')}</p>${review?'<p><strong>This needs your decision; more free memory will not resolve an incomplete estimate.</strong></p>':''}<details><summary>${interfaceText("Memory details")}</summary><dl class="chat-memory"><dt>${interfaceText("Planned model reservation")}</dt><dd>${e(bytes(memory?.memory_bytes))}</dd><dt>${interfaceText("Available now")}</dt><dd>${e(bytes(memory?.available_bytes))}</dd><dt>${interfaceText("Personal limit")}</dt><dd>${e(bytes(memory?.limits?.['Personal memory limit']))}</dd></dl><p>${e(memory?.message||'')}</p></details><div class="local-actions">${actions.includes('try')?button('try','Review and try this configuration'):''}${actions.includes('extend')?button('extend','Extend wait by 30 minutes'):''}${chat?(stop??`<button type="button" class="button secondary" data-chat="stop" data-request-id="${e(row.id)}">${interfaceText("Cancel queued request")}</button>`):''}<a class="button secondary" href="#settings/resources">${interfaceText("Resources")}</a></div>`;
 return chatService(content,{level:memory?.hard_exceeded?.length?'error':review?'warning':'info',role:'status',key:'agent-queue-'+row.id});
}

/** Keep the exact operation on uncertain transport; repeat cannot run twice. */
export async function agentQueueCommand(screen,row,action,valid=()=>true){
 if(!row?.queue_review_digest||screen.agentQueueBusy)return;
 screen.agentQueueCommands??=new Map();
 const prior=screen.agentQueueCommands.get(row.id);
 if(prior&&prior.action!==action)throw new Error('Read or repeat the unconfirmed resource action before choosing another.');
 const command=prior||{action,operation_id:operationKey(),review_digest:row.queue_review_digest};
 screen.agentQueueBusy=true;screen.h.render();
 try{
  if(action==='try'&&!command.confirmed){
   if(!await ownerDialog(controlLocale(screen.current?.dialogue?.response_language)==='ru'?{title:'Проверка оценки памяти',message:'Расход памяти может оказаться выше оценки. Решение действует только для этой модели, среды и размера контекста. Ограничения Personal сохранятся.',action:'Принять риск и попробовать'}:{title:'Review this model’s memory estimate',message:(row.memory_assessment?.message||'Some memory costs are not known.')+' Your decision applies only to this exact model, runtime and context. Actual memory use may exceed the estimate. Personal limits and monitoring still apply.',action:'Accept risk and try'}))return;
   if(!valid())return;
   command.confirmed=true;command.confirmations=['memory_pressure_risk'];
  }
  if(action==='extend')command.seconds=1800;
  screen.agentQueueCommands.set(row.id,command);
  const {confirmed,...body}=command;await screen.client.call('/agents/runs/'+row.id+'/queue',{method:'POST',body});screen.agentQueueCommands.delete(row.id);
 }
 catch(error){if(error.status>=400&&error.status<500)screen.agentQueueCommands.delete(row.id);throw error;}
 finally{screen.agentQueueBusy=false;if(valid())screen.h.render();}
}
