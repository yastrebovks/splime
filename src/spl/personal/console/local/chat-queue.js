import {ui as interfaceText} from './ui-copy.js';
import {controlLocale} from './ui-copy.js';
import {t} from './studio-messages.js';
import {escapeText as e} from './client.js';

export const attemptKey=(chat,request)=>chat+':'+request;
export const activeMessage=c=>c?.messages?.findLast(m=>m.role==='assistant'&&m.request_id===c.active)||null;
/** A reviewed new attempt is separate from Retry's frozen original settings. */
export function savedSettingsRetry(m,c,screen) {
 const old=m.accepted_request?.conversation?.settings,next=c.settings;
 const terminal=m.role==='assistant'&&!c.active&&m.end_confirmed&&['failed','interrupted','cancelled'].includes(m.state)&&c.messages.at(-1)===m&&!c.agent_id;
 if(!terminal||!old||!next||![...new Set([...Object.keys(old),...Object.keys(next)])].some(key=>JSON.stringify(old[key])!==JSON.stringify(next[key])))return '';
 const request=m.request_id||m.id,busy=screen.queueCommands?.get(attemptKey(c.id,request))?.busy;
 return `<button type="button" class="button secondary" data-chat="queue-reconfigure" data-request-id="${e(request)}" data-id="${e(m.id)}" ${busy?'disabled':''}>${interfaceText("Retry with saved settings")}</button>`;
}
const bytes=n=>Number.isFinite(n)?(n/2**30).toFixed(2)+' GiB':'Not measured';
const memoryLabels={weights_bytes:'Model weights',kv_bytes:'Attention cache',workspace_bytes:'Temporary workspace',recurrent_bytes:'Recurrent state',uncertainty_bytes:'Uncertainty reserve',loading_bytes:'Load-time workspace'};
const pending=(c,m,s)=>s.stopRequests?.get(attemptKey(c.id,m.request_id));
function stopCopy(lang){
 if(lang==='ru')return {retry:'Повторить остановку',checking:'Проверяю остановку…',check:'Проверить остановку',title:'Остановка не подтверждена',warning:'Запрос может начаться или продолжить выполнение. Проверьте статус или повторите остановку.'};
 if(lang==='de')return {retry:'Erneut stoppen',checking:'Status wird geprüft…',check:'Status prüfen',title:'Stopp nicht bestätigt',warning:'Der Auftrag kann starten oder weiterlaufen. Prüfe den Status oder stoppe ihn erneut.'};
 return {retry:'Retry stop',checking:'Checking cancellation…',check:'Check cancellation',title:'Cancellation is not confirmed',warning:'The request may start or continue. Check its status or retry stopping it.'};
}
export function stopControl(c,screen,{compact=false}={}) {
 const m=activeMessage(c);if(!m||!c.active)return '';
 const state=pending(c,m,screen),queued=m.state==='queued';
 const lang=controlLocale(c.dialogue?.response_language);
 const label=state==='unconfirmed'?stopCopy(lang).retry:
  state==='checking'?stopCopy(lang).checking:
  compact&&!queued&&!state?(lang==='ru'?'Остановить этот ответ':lang==='de'?'Diese Antwort stoppen':'Stop this response'):
  lang==='de'?(state?'Wird beendet…':queued?'Anfrage abbrechen':'Antwort stoppen'):
  lang==='ru'?(state?'Останавливаю…':queued?'Отменить запрос':'Остановить ответ'):
  state?'Cancelling…':queued?'Cancel queued request':'Stop response';
 return `<button type="button" class="button secondary ${compact?'chat-icon chat-queue-cancel':''}" data-chat="stop" data-request-id="${e(m.request_id)}" aria-label="${e(label)}" title="${e(label)}" ${state&&state!=='unconfirmed'?'disabled':''}>${compact?'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="m6 6 12 12 M18 6 6 18"/></svg>':e(label)}</button>`;
}
function stopWarning(m,copy){
 return `<p role="status">${e(copy.warning)}</p><button type="button" class="button secondary" data-chat="stop-check" data-request-id="${e(m.request_id)}">${e(copy.check)}</button>`;
}
export function queueDetails(m,c,screen) {
 const live=!!c.active&&m.request_id===c.active;
 if(m.agent_queue_review?.queue_review_digest){
  // The agent card owns memory actions. Stop still belongs to the parent Chat request.
  if(!live||m.end_confirmed||pending(c,m,screen)!=='unconfirmed')return '';
  const copy=stopCopy(controlLocale(c.dialogue?.response_language));
  return `<section class="chat-queue chat-service-notice chat-service-warning" data-render-key="stop-${e(m.id)}"><p role="status"><strong>${e(copy.title)}</strong></p>${stopWarning(m,copy)}</section>`;
 }
 const state=pending(c,m,screen),a=m.memory_assessment||(m.error_details?.classification?m.error_details:null);
 const waiting=live&&m.state==='queued';
 const cancelled=m.state==='cancelled'&&m.end_confirmed;
 const reconfigure=savedSettingsRetry(m,c,screen);
 if(!waiting&&!state&&!a&&!cancelled&&!(live&&m.state==='loading'))return reconfigure?`<div class="local-actions">${reconfigure}</div>`:'';
 const started=m.wait_started_at,deadline=m.queue_deadline_at;
 const elapsed=Number.isFinite(started)?Math.max(0,Math.floor(Date.now()/1000-started)):null;
 const remaining=Number.isFinite(deadline)?Math.max(0,Math.ceil((deadline-Date.now()/1000)/60)):null;
 const allowed=name=>Array.isArray(m.queue_actions)?m.queue_actions.includes(name):c.backend==='local'&&!c.agent_id;
 const canTrial=allowed('try')&&a?.can_try!==false&&!!a?.risk_required&&!a?.hard_exceeded?.length;
 const terminal=!live&&m.end_confirmed&&['failed','interrupted','cancelled'].includes(m.state)&&c.messages.at(-1)===m&&!c.agent_id;
 const copy=stopCopy(controlLocale(c.dialogue?.response_language));
 const heading=state==='unconfirmed'?copy.title:state==='checking'?copy.checking:state?'Cancelling…':cancelled?'Cancelled':waiting&&a?.risk_required?(a.title||'Review model memory'):waiting?(a?.title||'Waiting for resources'):live?'Loading model':a?.title||'Resource assessment';
 const action=(name,label)=>`<button type="button" class="button secondary" data-chat="queue-${name}" data-request-id="${e(m.request_id)}" data-id="${e(m.id)}" ${screen.queueCommands?.get(attemptKey(c.id,m.request_id))?.busy?'disabled':''}>${e(label)}</button>`;
 return `<section class="chat-queue chat-service-notice ${a?.hard_exceeded?.length?'chat-service-error':waiting||a?.risk_required||state==='unconfirmed'?'chat-service-warning':'chat-service-info'}" aria-label="${interfaceText("Request resources")}" data-render-key="queue-${e(m.id)}"><span class="chat-service-label">${e(t('chat.serviceLabel'))}</span><div class="chat-queue-heading"><p role="status">${e(heading)}</p>${live?stopControl(c,screen,{compact:true}):''}</div>${waiting?`<p>${e(a?.summary||m.queue_reason||a?.message||'Waiting for the selected runtime. Starts automatically when its resources are available.')}</p>${elapsed!=null?`<p class="chat-meta">Waiting ${elapsed} s${remaining!=null?' · '+remaining+' min remaining':''}. Release time is not known.</p>`:''}`:''}${state==='unconfirmed'?stopWarning(m,copy):''}${a?`<details><summary>${interfaceText("Memory assessment")}</summary><dl class="chat-memory"><dt>${interfaceText("Planned reservation")}</dt><dd>${e(bytes(a.memory_bytes))}</dd>${a.runtime_reused?`<dt>${interfaceText("Additional model memory")}</dt><dd>${e(bytes(a.required_additional_bytes))}</dd>`:''}<dt>${interfaceText("Available at assessment")}</dt><dd>${e(bytes(a.available_bytes))}</dd><dt>${interfaceText("Personal limit")}</dt><dd>${e(bytes(a.limits?.['Personal memory limit']))}</dd>${Object.entries(a.memory_terms||{}).filter(([k])=>k in memoryLabels).map(([k,v])=>`<dt>${e(memoryLabels[k])}</dt><dd>${e(v==null?'Unknown':bytes(v))}</dd>`).join('')}</dl><p>${e(a.message||'This estimate is not a measurement of the runtime peak.')}</p>${m.queue_reason&&a.summary?`<p>${e(m.queue_reason)}</p>`:''}<p>Assessment belongs to this attempt. Available memory can change; reservations remain until completion is confirmed.</p></details>`:''}<div class="local-actions">${waiting&&allowed('extend')?action('extend','Extend wait by 30 minutes'):''}${terminal&&allowed('wait')&&a?.waitable!==false&&!a?.hard_exceeded?.length?action('wait','Wait for resources'):''}${(waiting||terminal)&&canTrial?action('try','Try with memory warning'):''}${reconfigure}<a href="#settings/resources">${interfaceText("Resources")}</a></div></section>`;
}
