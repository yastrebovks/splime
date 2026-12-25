/** Activity belongs to one visible turn. Never infer progress from the polling clock. */
import {escapeText as escape} from './client.js';
import {controlLocale,translated} from './ui-copy.js';
import {stepState} from './process-flow.js';
import {activeMessage,attemptKey} from './chat-queue.js';

const copy={
 step:['Шаг','Step','Schritt'],
 jump:['Перейти к текущему шагу','Go to current step','Zum aktuellen Schritt'],
 idle:['Готов к сообщению','Ready for a message','Bereit für eine Nachricht'],
 sending:['Отправляю сообщение','Sending message','Nachricht wird gesendet'],
 queued:['В очереди за ресурсами','Waiting for resources','Wartet auf Ressourcen'],
 loading:['Загрузка модели','Loading model','Modell wird geladen'],
 preparing:['Подготовка запроса','Preparing request','Anfrage wird vorbereitet'],
 waiting:['Жду ответа модели','Waiting for model','Wartet auf das Modell'],
 generating:['Модель отвечает','Model responding','Modell antwortet'],
 processing:['Обработка ответа','Processing response','Antwort wird verarbeitet'],
 planning:['Работа над планом','Working on plan','Plan wird bearbeitet'],
 executing:['Выполняется действие','Running action','Aktion läuft'],
 task:['Выполняется задача','Running task','Aufgabe läuft'],
 child:['Жду дочернего агента','Waiting for agent','Wartet auf Agent'],
 answer:['Нужен ваш ответ','Waiting for your answer','Ihre Antwort ist erforderlich'],
 review:['Нужно ваше решение','Waiting for your review','Ihre Entscheidung ist erforderlich'],
 stopping:['Остановка','Stopping','Wird beendet'],
 checking:['Проверка остановки','Checking cancellation','Stopp wird geprüft'],
 unconfirmed:['Остановка не подтверждена','Cancellation not confirmed','Stopp nicht bestätigt'],
 offline:['Статус недоступен','Status unavailable','Status nicht verfügbar'],
 stale:['Нет изменений более 30 с','No progress update for 30s or more','Seit mindestens 30 s kein Fortschritt'],
 unknown:['Исход не подтверждён','Outcome unconfirmed','Ergebnis nicht bestätigt'],
 failed:['Выполнение прервано','Work stopped with an error','Ausführung abgebrochen'],
 cancelled:['Остановлено','Stopped','Angehalten'],
 done:['Ответ готов','Response ready','Antwort bereit'],
 finished:['Задача завершена','Task completed','Aufgabe abgeschlossen']
};
const icons={
 sending:'wait',preparing:'wait',waiting:'wait',processing:'wait',loading:'wait',child:'wait',
 queued:'pause',answer:'pause',review:'pause',stopping:'pause',checking:'pause',
 generating:'model',executing:'run',task:'run',planning:'run',
 unconfirmed:'alert',offline:'alert',stale:'alert',unknown:'alert',failed:'alert',
 done:'done',finished:'done'
};
const watch=new Set(['sending','preparing','waiting','loading','generating','processing','planning','executing','task','child','stopping','checking']);
function phase(c,screen,m,hint){
 const task=c.task, state=m?.state;
 if(screen.activityOffline&&(c.active||['running','cancelling'].includes(task?.phase)))return 'offline';
 if(!c.active){
  const row=screen.sendReceipts?.get(c.id);
  if(row?.busy)return 'sending';
  if(row?.unconfirmed)return 'unknown';
  if(task?.phase==='cancelling')return 'stopping';
  if(task?.phase==='running'){
   const steps=task.summary||[];
   return steps.some(x=>['queued','waiting_resources'].includes(x.state))&&!steps.some(x=>x.state==='running')?'queued':'task';
  }
  if(task?.phase==='cancelled')return 'cancelled';
  if(task?.unresolved)return 'review';
  if(task?.phase==='new')return 'idle';
  if(['unknown','outcome_unknown','starting','recovery_required'].includes(task?.phase)||c.recovery?.reason==='unknown')return 'unknown';
  // Task Chat also reopens clarification after a failed or cancelled turn.
  // Give that actual outcome priority over the recovery form.
  if(task?.phase==='clarify'){
   const outcome=c.messages?.at(-1)?.state;
   if(outcome==='cancelled')return 'cancelled';
   if(['failed','interrupted','revoked','timed_out'].includes(outcome))return 'failed';
  }
  if(['review','ready','paused','choose','draft','clarify'].includes(task?.phase))return 'review';
  if(task?.phase==='succeeded')return 'finished';
  if(task?.phase==='failed')return 'failed';
  const last=c.messages?.at(-1);
  if(last?.role!=='assistant')return 'idle';
  if(last.state==='unknown'||last.end_confirmed===false)return 'unknown';
  if(last.state==='cancelled')return 'cancelled';
  if(['failed','interrupted','revoked','timed_out'].includes(last.state))return 'failed';
  return last.state==='succeeded'?'done':'idle';
 }
 if(!m)return 'preparing';
 const stop=screen.stopRequests?.get(attemptKey(c.id,c.active));
 if(state==='cancelling'||stop==='sending'||stop==='accepted')return 'stopping';
 if(stop==='unconfirmed'||stop==='checking')return stop;
 if(state==='unknown')return 'unknown';
 if(state==='waiting_for_answer'||m.approval_run?.pending)
  return (m.approval_run?.pending||m.pending)?.kind==='question'?'answer':'review';
 if(m.agent_queue_review?.queue_review_digest)return 'review';
 if(['queued','waiting_resources'].includes(state)||hint.state==='queued')return 'queued';
 if(state==='loading'||hint.kind==='model_load'||hint.state==='loading')return 'loading';
 if(hint.kind==='agent'||m.agent_phase==='delegate_wait')return 'child';
 if(hint.kind==='context_summary'||c.active_kind==='context_memory')return 'preparing';
 if(hint.kind==='process'||hint.kind==='native'||hint.kind==='task_model')return 'executing';
 if(m.agent_phase==='tools')return hint.kind==='plan'?'planning':'executing';
 if(m.agent_phase==='answer'||hint.state==='succeeded')return 'processing';
 if(hint.kind==='model'||hint.kind==='remote_model')return hint.produced?'generating':'waiting';
 if(m.agent_phase==='model'||m.agent_phase==='structured_final')return 'waiting';
 if(state==='preparing'||state==='starting')return 'preparing';
 if(m.content||m.reasoning||m.output_tokens>0||m.first_token_at)return 'generating';
 return 'waiting';
}

function local(c,id){
 const lang=controlLocale(c.dialogue?.response_language||c.ui_locale);
 const [ru,en,de]=copy[id];
 return translated(en,lang)??({ru,de})[lang.split('-')[0]]??en;
}

export function activity(c,screen,now=performance.now()){
 const m=activeMessage(c);
 const hint=c.active&&c.activity?.request_id===c.active?c.activity:{};
 const name=phase(c,screen,m,hint);
 const key=JSON.stringify([c.id,c.active,c.task?.run_id,name,hint.progress,m?.output_tokens,
  m?.content?.length,m?.reasoning?.length,m?.usage?.steps,m?.trace?.length,
  c.task?.summary?.map(x=>x.state)]);
 if(screen.progressMark?.key!==key)screen.progressMark={key,at:now};
 const quiet=watch.has(name)&&now-screen.progressMark.at>=30000;
 const code=quiet?'stale':name;
 return {code,icon:icons[code]||'idle',label:local(c,code),detail:quiet?local(c,name):''};
}

export function activityBar(c,screen){
 const {code,icon,label,detail}=activity(c,screen);
 const rows=c.task?.phase==='running'?c.task.summary||[]:[];
 const index=rows.findIndex(row=>stepState(row)[0]==='active');
 const position=index<0?'':`${index+1} / ${rows.length}`;
 const jump=position?`<button type="button" class="flow-jump" data-chat="solve-jump" title="${escape(local(c,'jump'))}" aria-label="${escape(local(c,'jump'))} · ${escape(local(c,'step'))} ${position}">${escape(local(c,'step'))} ${position}<span aria-hidden="true">↓</span></button>`:'';
 return `<div class="chat-activity" data-render-key="activity-${escape(c.id)}" data-chat-id="${escape(c.id)}" data-notice="${escape(noticeKey(c))}" data-activity="${code}" data-signal="${icon}" role="status" aria-live="polite" aria-atomic="true"><span aria-hidden="true"></span><strong>${escape(label)}</strong>${detail?`<small>${escape(detail)}</small>`:''}${jump}</div>`;
}


// The transcript owns durable status. The tab owns one short notification.
function noticeKey(c){
 const last=c.messages?.at(-1);
 const id=c.active||(['running','succeeded','cancelling'].includes(c.task?.phase)&&c.task.run_id)||last?.request_id||last?.id||'';
 return JSON.stringify([c.id,id]);
}
let observed=null,notice=null;
function paint(signal){
 const link=document.querySelector('link[rel="icon"]');
 const href=signal&&Object.values(icons).includes(signal)?'/assets/local/activity-'+signal+'.svg':'/assets/assets/favicon.png';
 if(link&&link.getAttribute('href')!==href)link.setAttribute('href',href);
}
function clearNotice(){
 if(notice?.timer!=null)clearTimeout(notice.timer);
 notice=null;
}
export function acknowledgeTab(){
 if(document.visibilityState==='visible'&&notice){
  clearNotice();
  paint(null);
 }
}
export function activityTab(root,override,chat){
 const bar=root?.querySelector('.chat-conversation .chat-activity');
 const signal=override||bar?.dataset.signal;
 const key=chat?noticeKey(chat):bar?.dataset.notice;
 const chatId=chat?.id||bar?.dataset.chatId;
 if(!signal||!key){
  clearNotice();observed=null;paint(signal==='done'?null:signal);return;
 }
 // A hidden status read may be newer than the visible transcript.
 if(!override&&observed?.background&&observed.key===key&&observed.signal==='done'&&signal!=='done')return;
 if(signal==='done'){
  if(observed?.key!==key||observed.signal!=='done'){
   clearNotice();
   // Opening a historical result is not a new completion.
   if((observed?.key===key&&observed.signal!=='idle')||(chatId&&observed?.chatId===chatId&&observed.sending)){
    const ticket={key};
    notice=ticket;
    if(document.visibilityState==='visible'){
     ticket.timer=setTimeout(()=>{
      if(notice===ticket){notice=null;paint(null);}
     },20000);
    }
   }
  }
  paint(notice?.key===key?'done':null);
 }else{
  clearNotice();
  paint(signal);
 }
 observed={key,chatId,signal,background:!!override,sending:bar?.dataset.activity==='sending'};
}
