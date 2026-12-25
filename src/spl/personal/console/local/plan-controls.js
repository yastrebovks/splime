/** Outcome-first task history. Never show raw proposals, traces or arguments. */
import {escapeText as e} from './client.js';
import {icon} from '../icons.js';
import {language} from './chat-question.js';

const ru=c=>language(c).split('-')[0]==='ru';
const tr=c=>(r,en,de)=>ru(c)?r:de&&language(c).split('-')[0]==='de'?de:en;
// Edition numbers restart in each new task. Unbound legacy events must
// never borrow the current plan when there is more than one candidate.
function eventTask(c,a){
 const task=c.task;
 if(!a.task_id)return task?.archives?.length?undefined:task;
 return a.task_id===task?.id?task:task?.archives?.find(v=>v.id===a.task_id);
}
const number=n=>Number.isSafeInteger(n)&&n>0?n:null;
const positions=values=>(values||[]).map(number).filter(Boolean).join(', ');
const seconds=(v,c)=>Number.isFinite(v)?v.toLocaleString(ru(c)?'ru':'en',{maximumFractionDigits:1})+tr(c)(' с',' s'):'';
const marker=(name)=>`<span class="plan-symbol">${icon(name)}</span>`;

function outcome(m,c){
 const t=tr(c),a=m.task_event||{},n=number(a.edition),v=n?' №'+n:'';
 const ok=m.state==='succeeded'&&m.end_confirmed!==false,draft=['draft','agent'].includes(a.kind)||m.action==='create';
 const task=eventTask(c,a),step=number(a.position),rows=task?.plan?.steps||[];
 const prior=(task?.history||[]).find(x=>x.edition===n);
 const snapshot=n===task?.edition?rows:prior?.plan?.steps||[];
 const goal=step?snapshot[step-1]?.goal:'';
 if(!ok){
  if(m.state==='waiting_for_answer')return ['wait','chat',t('Нужно уточнение','Clarification requested'),t('Модель задала вопрос','The model asked a question')];
  if(m.state==='cancelled')return ['past','close',t('Попытка остановлена','Attempt stopped'),t('План не изменён','No plan change')];
  if(['running','generating','loading','queued','cancelling'].includes(m.state)||m.end_confirmed===false)
   return ['wait','pulse',m.state==='unknown'||m.end_confirmed===false&&['interrupted','failed','revoked','timed_out'].includes(m.state)?t('Проверяем состояние','Checking status'):t('Запрос обрабатывается','Request in progress'),draft?t('Подготовка инструмента','Preparing a tool'):t('Работа с планом','Working on the plan')];
  return ['failed','close',draft?t('Инструмент не подготовлен','Tool not prepared'):a.kind==='edit'?t('Правка не применена','Edit not applied'):t('План не подготовлен','Plan not prepared'),
   a.reason==='language'?t('Не пройдена проверка языка','Language check failed'):t('Попытка завершилась с ошибкой','Attempt failed')];
 }
 if(draft){
  const kind=a.kind==='agent'?t('Создан черновик помощника','Assistant drafted'):t('Создан черновик функции','Function drafted');
  return ['ok','adapter',kind+(step?t(' для шага ',' for step ')+step:''),(n?t('План','Plan')+v+' · ':'')+(goal||t('Без запуска процесса','No process run'))];
 }
 if(a.count){
  const changed=positions(a.changed),title=a.kind==='edit'?t('Подготовлена правка плана','Plan revised','Plan geändert'):t('Подготовлен план','Plan prepared','Plan erstellt');
  const detail=changed&&a.kind==='edit'&&a.changed.length<a.count?
   (a.changed.length===1?t('Изменён шаг ','Changed step ','Geänderter Schritt '):t('Изменены шаги ','Changed steps ','Geänderte Schritte '))+changed:
   t('Шагов в плане · ','Steps in plan · ','Schritte im Plan · ')+number(a.count);
  return ['ok','edit',title+v,detail+(prior||n===task?.edition?' · '+(task?.decisions?.some(d=>d.action==='approve'&&d.edition===n)?t('согласован','approved','genehmigt'):t('предложен','proposed','vorgeschlagen')):'')];
 }
 return ['ok','chat',t('Обработка запроса завершена','Request processed'),t('Подробности запроса','Request details')];
}

export function taskActions(m,c){
 const t=tr(c),a=m.task_event||{};
 const labels={model:t('Ответ модели','Model response'),task_search:t('Поиск инструментов','Tool search'),
  question_requested:t('Запрос уточнения','Clarification requested'),question_answered:t('Получен ответ','Answer received'),
  plan_review:t('Проверка плана','Plan review'),function_draft:t('Сохранён черновик функции','Function draft saved'),
  plan_repair:t('Исправление после проверки','Correction after validation'),stop:t('Завершение запроса','Request ended')};
 const entries=(m.trace||[]).filter(v=>Object.hasOwn(labels,v.type));
 if(!entries.length&&!m.task_event)return '';
 const [state,symbol,title,detail]=outcome(m,c);
 const lines=entries.map(v=>`<li><span>${labels[v.type]}${Number.isInteger(v.count)?' · '+v.count:''}</span><span>${seconds(v.elapsed_seconds,c)}</span></li>`).join('');
 const task=eventTask(c,a);
 const steps=number(a.edition)===task?.edition?task?.plan?.steps:task?.history?.find(v=>v.edition===a.edition)?.plan?.steps;
 const plan=a.count&&steps?.length?`<ol class="plan-past-steps">${steps.map(r=>`<li>${e(r.goal)}</li>`).join('')}</ol>`:'';
 return `<details class="task-events plan-event is-${state}" data-render-key="events-${e(m.id)}">
  <summary>${marker(symbol)}<span class="plan-caption"><strong>${e(title)}</strong><span>${e(detail)}</span></span>
  <span class="plan-time">${seconds(m.duration_seconds,c)}</span>${icon('chevron')}</summary>
  <div class="plan-event-body">${plan}${lines?`<strong>${t('Ход запроса','Request activity','Aktivität')}</strong><ul>${lines}</ul>`:e(detail)}</div></details>`;
}

export function controlNote(m,c){
 const d=m.task_control,t=tr(c);
 if(!d||!c.task_mode||m.role!=='user')return '';
 if(d.mismatch)return `<div class="plan-control-note" role="status"><strong>${e(t('Номер плана отличается','Plan number differs'))}</strong> · ${e(t('Запрошен','Requested'))} №${e(d.requested_edition)}, ${e(t('текущий','current'))} №${number(d.edition)}. ${e(t('Проверьте версию перед запуском.','Check the version before launch.'))}</div>`;
 const state=d.blocked?t('Нужно проверить связи шагов','Step connections need review'):({
  review:t('Ожидает согласования','Awaiting approval'),choose:t('Нужно выбрать исполнителя','Choose an executor'),
  ready:t('Ожидает отдельного запуска','Waiting for explicit launch'),paused:t('Выполнение приостановлено','Paused'),
  succeeded:t('Выполнение завершено','Run completed'),running:t('Выполняется','Running'),
  saved:t('Процесс сохранён','Process saved'),draft:t('Ожидается проверка инструмента','Tool review pending'),
  clarify:t('Нужно уточнение','Clarification needed'),failed:t('Ошибка выполнения','Run failed'),
  cancelled:t('Остановлено','Stopped')})[d.phase]||t('Проверьте состояние процесса','Check process status');
 return `<div class="plan-control-note" data-render-key="control-${e(m.id)}">${marker('chat')}<div><strong>${t('План','Plan')} №${number(d.edition)} · ${e(state)}</strong>
 <span>${d.kind==='status'?t('Статус на момент запроса','Status when requested'):t('Команда в чате не меняет план и не запускает его.','Chat commands do not edit or launch the plan.')}</span></div></div>`;
}

export function decisions(task,c,history=''){
 const t=tr(c),labels={
  approve:t('План согласован','Plan approved'),helper:t('Выбран текстовый помощник','Text helper selected'),
  use:t('Выбран инструмент','Tool selected'),create:t('Запрошен новый инструмент','New tool requested'),
  connect:t('Подключена функция','Function connected'),approve_agent:t('Подключён агент','Agent connected'),
  reselect:t('Открыта замена исполнителя','Executor selection opened'),back:t('Возврат к выбору','Back to selection'),
  restore_helpers:t('Восстановлены текстовые шаги','Text steps restored'),run:t('Запрошен запуск','Launch requested'),
  source:t('Сохранён источник данных','Data source saved'),save:t('Процесс сохранён','Process saved'),
  studio:t('Загружен черновик Studio','Studio draft loaded'),repeat:t('Запрошен повтор','Repeat requested'),
  continue:t('Запрошено продолжение','Continuation requested'),cancel:t('Запрошена отмена','Cancellation requested'),
  undo:t('Правка отменена','Edit undone'),discard:t('Правки отменены','Edits discarded'),
  replan:t('Повторно запрошен план','Replanning requested'),retry:t('Повторная попытка','Retry requested')};
 const events=(task.decisions||[]).filter(d=>Object.hasOwn(labels,d.action));
 if(!events.length&&!history)return '';
 let previous;
 const items=events.map(d=>{
  const n=number(d.edition),header=previous!==n&&n?`<li class="plan-version">${t('План','Plan')} №${n}</li>`:'';
  previous=n;
  const plan=n===task.edition?task.plan:task.history?.find(v=>v.edition===n)?.plan;
  const sid=d.step||d.grant?.step?.id||(d.action==='reselect'?d.key:null);
  const i=plan?.steps?.findIndex(x=>x.id===sid);
  const ref=i>=0?t('шаг ','step ')+(i+1):positions(d.positions);
  return header+`<li>${labels[d.action]}${ref?' · '+ref:''}</li>`;
 }).join('');
 return `<details class="plan-decisions" data-render-key="decisions-${e(task.id)}"><summary>${icon('sync')}${t('История','History','Verlauf')}${icon('chevron')}</summary>
  <div class="option-body">${history}${items?`<details ${!history||events.length<=6?'open':''}><summary>${t('История действий','Action history','Aktionen')} · ${events.length}</summary><ol>${items}</ol></details>`:''}</div></details>`;
}

export function guidance(c,screen){
 const t=tr(c),task=c.task,g=c.task_guidance||{},problem=g.issue;
 const can=!!g.restore?.length&&!task.replacing;
 if(!can&&!problem)return '';
 const index=number(problem?.position),next=number(problem?.consumer);
 let head=t('Можно вернуть помощника','Restore the original helper');
 let note='';
 if(problem?.kind==='model'){
  head=t('Модель недоступна','Model unavailable');
  note=t('Настройте модель или выберите другого исполнителя.','Set up the model or choose another tool.');
 }else if(problem?.kind==='stale'){
  head=t('Черновик в Studio изменился','The Studio draft changed');
  note=t('Обновите черновик перед запуском.','Reload the draft before starting.');
 }else if(index){
  head=next?t(`Шаги ${index} и ${next} не связаны`,`Steps ${index} and ${next} are disconnected`):t(`Проверьте результат шага ${index}`,`Check the output of step ${index}`);
  note=problem.actual==='array'&&problem.expected==='text'?
   t(`Шаг ${index} возвращает список. ${next?'Шаг '+next:'Процесс'} ждёт текст.`,`Step ${index} returns a list. ${next?'Step '+next:'The process'} expects text.`):
   t('У выбранного инструмента нет выхода, который нужен процессу.','The selected tool lacks an output required by the process.');
 }
 const ids=positions(g.restore);
 const button=can?`<button type="button" class="button primary" data-chat="solve-restore_helpers" ${screen.taskBusy?'disabled':''}>${t('Вернуть помощника','Restore helper')}</button>`:'';
 const label=can?(g.restore.length>1?t('Шаги ','Steps '):t('Шаг ','Step '))+ids+' · '+g.model:'';
 return `<section class="plan-fix" aria-labelledby="plan-fix-title">
 <strong id="plan-fix-title">${icon('adapter')}${e(head)}</strong>${note?`<p>${e(note)}</p>`:''}
 ${can?`<div class="plan-solution"><b>${e(label)}</b><p>${t('Сохраним последнюю правку. Запуск нужно будет подтвердить отдельно.','Keeps your latest edit. Starting the process requires a separate confirmation.')}</p>${button}</div>`:''}
 </section>`;
}
