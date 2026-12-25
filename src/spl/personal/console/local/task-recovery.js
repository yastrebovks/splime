import {escapeText as e,operationKey} from './client.js';
import {say} from './chat-question.js';
import {modelStatus,readLocalModels} from './model-selector.js';
import {icon} from '../icons.js';

const label=p=>p?.display_name||p?.title;
const ready=p=>modelStatus(p,'chat').ready&&p.tools_supported!==false;
function state(screen,c){
 if(screen.recoveryUI?.attempt!==c.recovery.attempt)screen.recoveryUI={attempt:c.recovery.attempt,model:c.model};
 return screen.recoveryUI;
}
export function recoveryCard(c,screen){
 const r=c.recovery,t=(ru,en)=>say(c,ru,en);
 if(!r)return '';
 const ui=state(screen,c),remote=c.backend==='remote',profiles=screen.profiles||[];
 const models=profiles.filter(p=>p.kind==='chat'||p.tasks?.chat),choice=models.find(p=>p.id===ui.model);
 const changed=ui.model!==c.model,busy=screen.taskBusy,disabled=busy?'disabled':'';
 const reasons={
  timeout:t('Истекло время ожидания.','The request timed out.'),
  limit:t('Достигнут лимит запроса. Проверьте настройки перед повтором.','A request limit was reached. Review settings before retrying.'),
  cancelled:t('Составление плана остановлено.','Planning stopped.'),
  unavailable:t('Модель недоступна. Проверьте список моделей.','Model unavailable. Review the list of models.'),
  unknown:t('Завершение запроса ещё не подтверждено. Проверьте состояние.','The previous request has no confirmed outcome. Check its status.'),
  working:t('Запрос ещё выполняется.','The request is still active.')
 };
 const issues=Array.from(new Map((r.issues||[]).map(v=>[v.code+'-'+(v.stage||v.path?.split('.bindings.')[0]),v])).values()),conflicts=issues.filter(v=>v.code==='source_conflict').length;
 const malformed=issues.some(i=>/^(invalid_json|schema_|duplicate_key|tool_schema|incomplete_json|no_action|mixed_action|step_order)/.test(i.code));
 const field=i=>({
  expected:t('Ожидаемый результат','Expected result'),goal:t('Задание','Goal'),title:t('Название','Title'),
  question:t('Вопрос','Question'),label:t('Подпись','Label')
 })[i.path?.split('.').at(-1)];
 const position=i=>{
  if(i.step_number)return i.step_number;
  const index=i.path?.match(/^\$\.(?:steps|stages)\[(\d+)\]/);
  return index?Number(index[1])+1:null;
 };
 const locations=issues.filter(i=>i.code==='language');
 const first=locations[0];
 const numbers=[...new Set(locations.filter(i=>field(i)===field(first)).map(position).filter(Boolean))];
 const languageError=first&&field(first)?t('Проверка языка не пройдена. Поле «','Language check failed for “')+field(first)+t('»','”')+(numbers.length?' · '+(numbers.length===1?t('шаг ','step '):t('шаги ','steps '))+numbers.join(', '):'')+'.':'';
 const cause=issues.find(i=>i.code==='semantic_discard'||i.code==='semantic_selection_conflict'||i.code==='semantic_custom_instruction'||i.code==='semantic_text_capability');
 const explain=i=>{
  if(i.code==='semantic_discard'&&i.source_number&&position(i)&&i.source_number!==position(i))
   return t('Шаг ','Step ')+i.source_number+t(' исключает записи, которые нужны на шаге ',' removes records needed in step ')+position(i)+'.';
  return ({
   semantic_discard:t('План исключает нужные записи. Проверьте условие отбора.','The plan removes required records. Review the filter.'),
   semantic_selection_conflict:t('Отбор или метка расходятся с последней правкой.','The selection or marker conflicts with the latest edit.'),
   semantic_custom_instruction:t('У шага есть ручная инструкция. Проверьте её в Studio.','Review the custom instruction for this step in Studio.'),
   semantic_text_capability:t('Проверьте длину инструкции и возможность выполнить шаг только с текстом.','Check the instruction length and whether this step requires more than text.')
  })[i.code];
 };
 const why=reasons[r.reason]||(cause&&explain(cause))||languageError||(malformed?t('Модель передала некорректный план.','The model returned an invalid plan.'):conflicts?t('Для одного входа указано несколько источников. Таких связей — ','Multiple sources for one input. Affected bindings · ')+conflicts:
 issues.some(i=>i.code==='requirement_aggregation')?t('В плане не подтверждена формула расчёта.','The proposed formula could not be verified.'):
 issues.some(i=>i.code==='missing_training')?t('В плане отсутствует запрошенный этап обучения.','The requested training stage is missing.'):
 issues.some(i=>i.code==='language')?t('Модель ответила на другом языке.','The model used the wrong language.'):
 t('План не прошёл проверку.','The plan did not pass validation.'));
 const saved=[r.files&&t('файлы','files'),r.answers&&!malformed&&t('ответы','answers'),r.corrections&&t('правки','edits')].filter(Boolean);
 const details=issues.length?`<details data-render-key="faults-${e(r.attempt)}"><summary>${t('Подробности','Details')}</summary><ol>${issues.map(i=>{
  const pos=position(i),port=i.path?.split('.bindings.')[1]?.split('.')[0];
  const name=explain(i)||(i.code==='language'&&field(i))||{source_conflict:t('Нужен один источник','Choose one source'),unknown_file:t('Нет такого файла','Unknown file'),language:t('Язык ответа','Response language'),unknown_port:t('Неизвестный выход','Unknown output'),wrong_type:t('Несовместимый тип','Incompatible type'),missing_input:t('Пропущен вход','Missing input'),unknown_input:t('Неизвестный вход','Unknown input'),
    requirement_aggregation:t('Проверьте формулу, порядок величин и дату расчёта','Check the formula, operand order and date'),
    requirement_group_rule:t('Уточните границу для небольших групп','Check the group size boundary'),
    requirement_exclusions:t('Включено поле, которое вы исключили','An excluded field was used'),
    requirement_horizon:t('Проверьте период наблюдения','Check the observation period'),
    requirement_columns:t('Проверьте обязательные столбцы','Check required columns'),
    requirement_split:t('Проверьте разделение данных','Review the data split'),
    unverified_source:t('Нужен проверенный вход файла или результат предыдущего шага. Выберите другой инструмент или добавьте чтение файла.','Choose a verified file reader or connect an earlier result.'),
    semantic_arithmetic:t('Уточните, на сколько изменить значение или каким оно должно стать.','Specify the change or the new value.'),
    semantic_turn:t('Часть сообщения не удалось однозначно связать с изменениями.','Part of the request could not be matched to an edit.'),
    missing_training:t('Пропущен этап обучения','The training step is missing'),missing_report:t('Пропущен отчёт','The report is missing')}[i.code]||t('Ошибка в предложении модели','Invalid model proposal');
  return `<li>${Number.isFinite(pos)?t('Шаг ','Step ')+pos+' · ':''}${e(port||i.reference||'')} ${name}</li>`;
 }).join('')}</ol>${r.remaining?'+'+r.remaining:''}
  ${r.draft?.length?`<p>${t('Шаги черновика','Draft steps')} · ${e(r.draft.map(v=>v.id).join(' → '))}</p>`:''}</details>`:'';
 const button=(action,title,main=false,off=false)=>`<button type="button" data-chat="solve-${action}" class="button ${main?'primary':'secondary'}" ${off?'disabled':disabled}>${e(title)}</button>`;
 const menu=(panel,action,title,symbol)=>`<button type="button" class="button secondary recovery-toggle" data-chat="solve-${action}" aria-expanded="${ui.panel===panel}" aria-controls="retry-panel" ${disabled}>${icon(symbol)}${title}${icon('chevron')}</button>`;
 const editing=ui.panel==='edit',can=r.actions.includes('replan');
 let panel='';
 if(ui.panel==='model'){
  panel=`<p>${t('Новая модель получит цель, описание вложений, ответы, правки и черновик. Расчёты требуют отдельного подтверждения.','The new model receives the goal, file previews, answers, edits and draft. Execution needs separate approval.')}</p>
   <label>${t('Модель для новой попытки','Model for this attempt')}<select id="retry-model">${models.map(p=>`<option value="${e(p.id)}" ${p.id===ui.model?'selected':''} ${ready(p)?'':'disabled'}>${e(label(p))} · ${p.id===c.model?t('текущая · ','current · '):''}${!modelStatus(p,'chat').ready?t('не готова','not ready'):p.tools_supported===false?t('без инструментов','no tools'):t('готова, с инструментами','ready with tools')}</option>`).join('')}</select></label>
   ${models.some(p=>p.id!==c.model&&ready(p))?'':`<p>${t('Других готовых моделей нет.','No other ready models.')}</p>`}
   ${button('retry-refresh',t('Обновить список','Refresh list'))}${button('retry-cancel',t('Отмена','Cancel'))}`;
 }else if(ui.panel==='other'){
  panel=`<p>${t('Измените условия в этом чате или начните с чистого листа. Предыдущая задача останется в истории.','Edit this request or start fresh. The previous task stays in history.')}</p>${button('retry-edit',t('Изменить условия','Edit requirements'))}${button('new',t('Новая задача','New task'))}`;
 }else if(editing){
  panel=`<p>${t('Уточнение добавится к задаче. Прежние сообщения и согласованный план сохранятся.','An amendment will be added. Earlier messages and the approved plan are kept.')}</p>
   <label>${t('Что изменить','What should change')}<textarea rows="3" id="retry-edit">${e(ui.text||'')}</textarea></label>${button('retry-cancel',t('Отмена','Cancel'))}`;
 }
 const title=editing?t('Применить и составить план','Apply and plan'):changed?t('Повторить с ','Retry with ')+(label(choice)||'…'):t('Повторить составление плана','Retry planning');
 const main=can?button('replan',busy?t('Отправка…','Sending…'):title,true,remote?!ui.confirm:!ready(choice)):
  r.missing?.length?`<p>${t('Нужно заменить файл','Replace missing file')} · ${e(c.task.files.find(f=>f.field===r.missing[0])?.name)}</p>${screen.attachments.length===1?button('replace_input',t('Использовать выбранный файл','Use selected file'),true):button('files',t('Выбрать файл','Choose file'),true)}`:button('retry-check',t('Проверить состояние','Check status'),true);
 return `<section class="solve-panel recovery" data-review-anchor="retry-${e(r.attempt)}" aria-busy="${!!busy}" data-render-key="retry-${e(r.attempt)}">
  <h3>${r.reason==='unknown'?t('Проверяем состояние','Checking status'):r.reason==='cancelled'?t('Составление плана остановлено','Planning stopped'):c.task?.plan&&r.reason==='invalid'?t('Правка не применена','Edit not applied'):t('Не удалось составить план','Could not prepare a plan')}</h3>
  ${r.reason==='cancelled'?'':`<p>${why}</p>`}${details}
  <p>${malformed&&r.answers?t('Ваши ответы сохранены. ','Your answers are saved. '):''}${t('Сохранили цель','Saved the goal')}${saved.length?', '+saved.join(', '):''}. ${r.runs||r.reason==='unknown'?'':t('Расчёты не запускались.','No calculations ran.')}</p>
  <small class="retry-current">${t('Текущая модель','Current model')} · ${e(c.model_name||label(models.find(p=>p.id===c.model))||'—')}</small>
  ${r.reason==='limit'?`<button class="button secondary" data-chat="settings-open" data-chat-limit-focus="budget">${t('Изменить лимит','Review limits')}</button>`:''}
  ${remote&&can?`<label><input type="checkbox" id="retry-consent" ${ui.confirm?'checked':''}>${t('Передать цель, образцы файлов и ответы облачной модели для этой попытки','Send task, previews and answers to this provider for this attempt')}</label>`:''}
  ${can&&!remote&&!ready(choice)?`<p>${t('Модель не готова к работе с инструментами. Выберите другую или обновите список.','Select a ready tool-capable model or refresh the list.')}</p>`:''}
  <div id="retry-panel" ${panel?'':'hidden'}>${panel}</div>
  ${ui.error?`<p role="alert">${e(ui.error)}</p>`:''}
  <div class="local-actions">${c.task?.unresolved?button('withdraw',t('Отозвать правку','Withdraw edit')):''}${c.task?.unresolved&&c.task?.conditions?.length?button('manual',t('Отозвать и задать вручную','Withdraw and edit manually')):''}${main}${can&&!editing?(!remote?menu('model','model-menu',t('Сменить модель','Change model'),'settings'):'')+menu('other','other-menu',t('Другие действия','More actions'),'more'):''}</div></section>`;
}

export async function recoveryAction(screen,action){
 const c=screen.current,ui=state(screen,c),owner=screen.h.owner(),path='/chats/'+c.id;
 const owns=()=>screen.h.owns(owner)&&screen.current?.id===c.id;
 const t=(ru,en)=>say(c,ru,en);
 if(action==='model-menu'||action==='other-menu'){
  const panel=action==='model-menu'?'model':'other';
  ui.panel=ui.panel===panel?null:panel;screen.h.render();return;
 }
 if(action==='retry-edit'){
  const previous=c.task.requests?.at(-1)?.text||c.task.goal||'';
  ui.text??=previous;ui.initial=previous;ui.panel='edit';screen.h.render();document.getElementById('retry-edit')?.focus();return;}
 if(action==='retry-cancel'){ui.model=c.model;ui.panel=null;ui.error='';ui.text=null;screen.h.render();return;}
 const set=async next=>{
  if(!owns())return;
  screen.current=next;
  await screen.drafts.questions(next,owns);
  if(owns())screen.schedule();
 };
 screen.taskBusy=true;ui.error='';screen.h.render();
 try{
  if(action==='retry-refresh'){const data=await readLocalModels(screen.client);if(owns())screen.profiles=data.profiles;return;}
  if(ui.uncertain||action==='retry-check'){
   const last=c.messages.at(-1);
   if(action==='retry-check'&&last?.id)await screen.client.call(path+'/messages/'+last.id+'/details');
   const fresh=await screen.client.call(path);
   await set(fresh);
   if(!owns()||fresh.task.revision!==c.task.revision||action==='retry-check')return;
   ui.uncertain=false;
  }
  const edit=ui.panel==='edit',correction=edit?ui.text?.trim():'';
  if(edit&&correction===ui.initial?.trim()){ui.error=t('Измените текст условия перед отправкой.','Change the requirement before sending.');return;}
  if(edit&&(!correction||new TextEncoder().encode(correction).length>8192)){
   ui.error=t('Введите уточнение до 8192 байт.','Enter an amendment up to 8192 bytes.');return;
  }
  const payload={revision:c.task.revision,action,...(action==='replace_input'?{field:c.recovery.missing[0],ref:screen.attachments[0]?.media_ref}:
   {attempt:c.recovery.attempt,model:ui.model,model_revision:screen.profiles.find(p=>p.id===ui.model)?.revision,correction,...(c.backend==='remote'?{confirm_remote:ui.confirm}:{})})};
  const key=JSON.stringify(payload);
  if(ui.request?.key!==key)ui.request={key,operation_id:operationKey()};
  ui.uncertain=true;
  const next=await screen.client.call(path+'/task',{method:'POST',body:{...payload,operation_id:ui.request.operation_id}});
  if(owns()&&action==='replace_input'){screen.attachments=[];screen.drafts.snapshot();}
  await set(next);
  ui.uncertain=false;
 }catch(error){
  if(!owns()||screen.client.isSessionLoss(error))return;
  ui.error=error.code==='model_not_ready'?t('Проверьте доступность выбранной модели.','Check availability of the selected model.'):t('Проверяем статус. Если план не появился, повторите попытку.','Checking status. If no plan appears, try again.');
  try{await set(await screen.client.call(path));}catch(check){if(screen.client.isSessionLoss(check))return;}
 }finally{screen.taskBusy=false;if(owns())screen.h.render();}
}
