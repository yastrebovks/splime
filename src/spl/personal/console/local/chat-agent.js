import {ui as interfaceText} from './ui-copy.js';
import {questionCard,questionText,readableQuestion,say} from './chat-question.js';
import {taskActions} from './plan-controls.js';
import {agentQueueReview} from './agent-queue.js';
import {stopControl} from './chat-queue.js';
import {answerView} from './answer-view.js';
import {chatService,serviceDisclosure} from './chat-controls.js';
import {managementReview,isManagementPending,managementLinks,isManagementTool} from './agent-management.js';
import {t} from './studio-messages.js';
import {tokenLimit,tokenLabel} from './token-limits.js';
import {pendingTaskReview,externalCall} from './task-access.js';
import {escapeText as e} from './client.js';
import {traceStep,ownerMediaResults,activeSeconds,waitTimes,actionOutcome,toolFailureReason} from './agent-trace.js';
import {agentResponseProgress} from './agent-responses-ui.js';
const decisionLabel=value=>value==='approve'?'Approved by you':value==='approve_host'?'Approved by you · On this computer':value==='deny'?'Denied by you':'Decision recorded';
export function agentTurn(m,screen,{includeResponses=true}={}){
 if(!m.agent_run_id)return '';
 const chat=screen?.current;
 const stop=m.agent_queue_review?.queue_review_digest&&m.request_id&&m.request_id===chat?.active&&!m.end_confirmed
  ?stopControl(chat,screen):'';
 const serviceLabel=e(t('chat.serviceLabel'));
 const run=m.approval_run,p=run?.pending,trace=m.trace||[],tools=[...new Set(trace.filter(t=>t.type==='tool_start').map(t=>t.name))],decisions=trace.filter(t=>t.type==='approval_decision'),approvals=trace.filter(t=>t.type==='approval_requested').length;
 const used=k=>k==='seconds'?activeSeconds(m):(m.usage?.[k]??0),label=k=>k==='seconds'?'active seconds':k.replaceAll('_',' ');
 const near=Object.entries(m.budgets||{}).filter(([k,v])=>v>0&&used(k)!==null&&used(k)>=v*.85),steps=m.usage?.steps||0;
 const failures=trace.filter(t=>t.type==='tool_result'&&t.tool_view?.is_error);
 const summary=`${p?(p.kind==='question'?'Waiting for your answer':'Waiting for approval'):m.state==='succeeded'?'Completed':tokenLabel(m)||(['failed','interrupted','cancelled','revoked','denied'].includes(m.state)?'Agent stopped':tools.length?'Agent activity · '+tools.join(', '):'Agent turn')} · ${approvals} approval${approvals===1?'':'s'} · ${steps} step${steps===1?'':'s'}`;
 const failureView=failures.map(t=>`<section class="local-message chat-service-notice chat-service-error" aria-label="${interfaceText("Tool failure")}"><span class="chat-service-label">${serviceLabel}</span><p role="status"><strong>Tool failed · ${e(t.display_name||t.name||'Function')}</strong></p>${t.tool_view?.limit_reason?tokenLimit({limit_reason:t.tool_view.limit_reason}):`<p>${e(toolFailureReason(t))}</p><p>${interfaceText("Review the saved result before explicitly trying another action.")}</p>`}<div class="local-actions">${(t.model_profiles||[]).map(id=>`<a class="button secondary" href="#library/models?model=${e(id)}">${interfaceText("Review selected model")}</a>`).join('')}${t.task_id?`<a class="button secondary" href="#task/${e(t.task_id)}">${interfaceText("Full Function result")}</a>`:managementLinks(t)}</div></section>`).join('');
 const questionView=questionCard(m,screen);
 const review=p&&p.kind!=='question'?`<section class="local-message chat-approval chat-service-notice chat-service-warning" aria-label="${interfaceText("Agent approval")}" data-render-key="chat-approval-${e(p.id)}"><span class="chat-service-label">${serviceLabel}</span><h4>${interfaceText("Approval needed")}</h4><p>${e(isManagementPending(p)?t('management.pendingHelp'):externalCall(p)?interfaceText('Only these arguments will be sent to the tool.'):interfaceText('Only this pinned Function call is being approved.'))}</p>${managementReview(p)}${isManagementPending(p)?'':pendingTaskReview(p)}${externalCall(p)?'':`<p><strong>${e(p.name||p.kind?.replaceAll('_',' ')||'Function call')}</strong></p>${p.arguments?`<pre class="local-text" tabindex="0" aria-label="${interfaceText("Tool arguments")}">${e(JSON.stringify(p.arguments,null,2))}</pre>`:''}`}<details><summary>${interfaceText("Approval details")}</summary><pre class="local-text" tabindex="0" aria-label="${interfaceText("Pending tool call")}">${e(JSON.stringify(p,null,2))}</pre></details><div class="local-actions">${['sandbox_code','sandbox_dependencies'].includes(p.kind)?`<a href="#agent-run/${e(run.id)}">${interfaceText("Open full code and dependency review")}</a>`:p.kind==='question'?`<a href="#agent-run/${e(run.id)}">${interfaceText("Answer this question in the Agent run")}</a>`:`<button class="button primary" data-chat="approve-tool" data-id="${e(m.id)}" data-pending-id="${e(p.id)}">${externalCall(p)?interfaceText('Send once'):interfaceText("Approve")}</button>`}<button class="button secondary" data-chat="deny-tool" data-id="${e(m.id)}" data-pending-id="${e(p.id)}" ${p.kind==='question'?'disabled':''}>${interfaceText("Deny")}</button></div></section>`:'';
 if(screen?.current?.task_mode){
  const c=screen.current;
  const history=trace.filter(v=>v.type==='question_requested'&&v.pending_id!==p?.id).map(v=>{
   const answer=c.task.answers?.find(a=>a.id===v.pending_id);
   if(!answer)return '';
   return `<details class="question-history" data-render-key="history-${e(v.pending_id)}"><summary>${e(answer.text)}</summary>
     <div class="question-text">${questionText(readableQuestion(c,v.question))}</div>
     <button type="button" class="button secondary" data-chat="amend-answer" data-pending-id="${e(v.pending_id)}">${say(c,'Изменить ответ','Edit answer')}</button></details>`;
  }).join('');
  return taskActions(m,c)+history+questionView+review+agentQueueReview(m.agent_queue_review,{chat:true,stop,busy:screen?.agentQueueBusy,ru:say(c,true,false)});
 }
 return `<section aria-label="${interfaceText("Agent turn")}">${includeResponses?agentResponseProgress(m,{key:'chat:'+(screen?.current?.id||'saved')+':'+m.id,feedback:screen?.feedback}).html:''}${managementLinks(m)}${ownerMediaResults(m.owner_results)}${serviceDisclosure(actionOutcome(m,{chat:true})+failureView,{summary:'Saved tool outcomes'+(failures.length?' · '+failures.length+' failed call'+(failures.length===1?'':'s'):''),key:'outcomes:'+m.id})}${decisions.length?chatService(`<p>${decisions.map(t=>decisionLabel(t.decision)).join(' · ')}</p>`,{className:'chat-decision'}):''}${near.length?serviceDisclosure(chatService(`<p>Turn limit near or reached: ${e(near.map(([k])=>label(k)).join(', '))}. <span>${interfaceText("Review turn details.")}</span></p>`,{level:'warning',role:'status'}),{summary:'Turn budget usage',key:'near-budget:'+m.id}):''}<details class="chat-turn" data-render-key="chat-turn-${e(m.id)}"><summary aria-label="${e(summary)} · Agent turn details">${e(summary)}</summary><dl class="chat-turn-budget">${Object.entries(m.budgets||{}).map(([k,v])=>`<div><dt>${e(label(k))}</dt><dd>${used(k)===null?'Not recorded':e(k==='seconds'?used(k).toFixed(1):used(k))} / ${e(v)}</dd></div>`).join('')}</dl><p>${e(waitTimes(m))}</p><details><summary>${interfaceText("Model calls and effective configuration")}</summary><ol class="agent-trace">${trace.filter(t=>t.type==='model').map(t=>traceStep(t,m.agent_run_id,{chat:true,agentId:screen?.current?.agent_id,chatId:screen?.current?.id})).join('')}</ol></details><ol class="agent-trace">${trace.filter(t=>!['model','answer'].includes(t.type)).map(t=>traceStep(t,m.agent_run_id,{chat:true,agentId:screen?.current?.agent_id,chatId:screen?.current?.id})).join('')}</ol></details>${agentQueueReview(m.agent_queue_review,{chat:true,stop,busy:screen?.agentQueueBusy})}${questionView}${review}</section>`;
}
export function budgetPanel(c,draft,open=false){
 const b=draft||c.turn_budget;
 if(c.task_mode){
  const tr=(ru,en)=>say(c,ru,en);
  const labels={steps:tr('Шаги','Steps'),tool_calls:tr('Вызовы инструментов','Tool calls'),seconds:tr('Время, с','Time, s'),tokens:tr('Токены','Tokens'),depth:tr('Глубина','Depth'),fanout:tr('Дочерние агенты','Child agents')};
  return `<details id="chat-turn-budget" ${open?'open':''}><summary>${tr('Лимиты попытки','Attempt limits')}</summary><div class="chat-settings-grid">${Object.entries(b).map(([key,v])=>`<label>${e(labels[key])}<input inputmode="numeric" data-chat-budget="${e(key)}" value="${e(v)}" ${c.active?'disabled':''}></label>`).join('')}</div><button class="button secondary" data-chat="budget-save" ${c.active?'disabled':''}>${tr('Сохранить лимиты','Save limits')}</button></details>`;
 }
 return `<details id="chat-turn-budget" ${open?'open':''}><summary>${interfaceText("Per-turn budget")}</summary><p>Each message uses this finite budget, bounded by the approved Agent definition. Increase approved limits through a new Agent version and review. A new message starts a new turn; it does not resume a stopped run.</p><div class="chat-settings-grid">${Object.entries(b||{}).map(([k,v])=>`<label>Per-turn ${e(k.replaceAll('_',' '))}<input type="text" inputmode="numeric" data-chat-budget="${e(k)}" value="${e(v)}" ${c.active?'disabled':''}></label>`).join('')}</div><button class="button secondary" data-chat="budget-save" ${c.active?'disabled':''}>${interfaceText("Save per-turn budget")}</button></details>`;
}
