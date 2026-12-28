import {escapeText as e} from './client.js';
import {isRu} from './ui-copy.js';
import {ownerDialog} from './dialog.js';

const t=(en,ru)=>isRu()?ru:en;
export function fleetTime(value){
 const date=new Date(value);
 if(!Number.isFinite(date.getTime()))return t('Unknown expiry','Срок неизвестен');
 return new Intl.DateTimeFormat(isRu()?'ru-RU':'en-US',{day:'numeric',month:'short',year:'numeric',hour:'2-digit',minute:'2-digit',second:'2-digit',timeZoneName:'short'}).format(date);
}
const button=(action,text,key='')=>`<button type="button" class="button secondary" data-model-access="${action}" data-id="${e(key)}">${text}</button>`;
const modelList=(id,list)=>`<label class="local-field">${t('Model and revision','Модель и версия')}<select id="${id}">${list.map((m,i)=>`<option value="${i}">${e(m.profile)} · ${e(m.revision)}</option>`).join('')}</select></label>`;
function status(row){
 if(row.acknowledged&&row.terminal?.outcome==='succeeded')return t('Completed, receipt confirmed','Завершено, получение подтверждено');
 if(row.delivery==='available')return t('Completed, waiting for receipt','Завершено, ожидается подтверждение получения');
 if(row.usage_pending)return t('Unconfirmed usage, reservation held','Расход не подтверждён, резерв сохранён');
 if(row.terminal?.delivery==='cancelled')return t('Computation completed, delivery cancelled','Вычисление завершено, доставка отменена');
 if(row.terminal?.outcome==='succeeded'&&row.delivery==='unavailable')return t('Completed, answer unavailable','Вычисление завершено, ответ недоступен');
 const code=row.terminal?.outcome||row.state;
 return ({no_start:t('Did not start','Запуск не состоялся'),succeeded:t('Completed','Завершено'),
  cancelled:t('Cancelled','Отменено'),failed:t('Failed','Ошибка выполнения'),pending:t('Invitation pending','Ожидает принятия'),
  active:t('Active','Действует'),running:t('In progress','Выполняется'),reserved:t('Reserved','Зарезервировано'),
  accepted:t('Preparing','Подготовка'),go:t('Authorized','Запуск разрешён'),cancelling:t('Stopping','Остановка')})[code]||t('Check the receipt','Проверьте квитанцию');
}
export function panel(screen){
 const v=screen.modelAccess;
 const note=screen.modelNotice||'';
 const last=v?.pool?.latest;
 const details=v?`<p class="local-text">${e(v.authority)} · ${e(v.owner)} · ${e(v.machine)}</p>
 <p>${t('The Server and this device process the message. The device owner supplies the quota.','Server и это устройство обрабатывают текст. Квоту предоставляет владелец устройства.')}</p>
 ${last?`<p role="status">${last.previous_window?t('Previous window','Предыдущее окно'):t('Last request','Последний запрос')} · ${e(status(last))} · ${e(last.terminal?.usage?.tokens??'…')} ${t('tokens','токенов')}</p>${button('check',t('Check receipt','Сверить квитанцию'))}`:''}
 ${v.pool?.unread_result?`<p role="status">${t('Unread answer. Wait for receipt or expiry before opening a new window. Revoking access discards the answer.','Есть непрочитанный ответ. Дождитесь получения или истечения срока перед сменой окна. При отзыве доступа ответ будет удалён.')}</p>`:''}
 ${v.pool?`<p class="local-text">${e(v.pool.models.map(m=>m.profile+' · '+m.revision).join(', '))} · ${e(v.pool.ceilings.tasks)} ${t('requests','запросов')} · ${e(v.pool.ceilings.tokens)} ${t('tokens','токенов')} · ${e(fleetTime(v.pool.expires_at))}</p>`:''}
 ${v.ready.length&&!v.accepting&&!v.pool?.unread_result?`${modelList('receiver-model',v.ready)}
 <p>${t('One request in 15 minutes. Up to 256 input and 96 output tokens, 60 seconds.','Один запрос за 15 минут. До 256 входных и 96 выходных токенов, 60 секунд.')}</p>
 ${v.pool?`<p>${t('Opening a new window revokes earlier invitations.','Новое окно приёма отменяет прежние приглашения.')}</p>`:''}
 ${button('open',t('Allow reception','Разрешить приём'))}`:''}
 ${v.accepting?`<p class="local-text">${t('Allowed until','Доступ до')} ${e(fleetTime(v.pool.expires_at))}</p>
 <div class="local-actions">${button('wait',t('Wait up to 20 seconds','Ждать до 20 секунд'))}${button('pause',t('Pause','Пауза'))}${button('revoke',t('Stop and revoke','Остановить и отозвать'))}</div>
 ${v.sharing?`${modelList('shared-model',v.pool.models)}
 <label class="local-field">${t('Recipient account ID','ID аккаунта получателя')}<input id="fleet-recipient" autocomplete="off"></label>
 <p>${t('One request from my quota','Один запрос из моей квоты')} · ${e(v.pool.limits.input_tokens)} + ${e(v.pool.limits.output_tokens)} ${t('tokens','токенов')}</p>
 ${button('invite',t('Review invitation','Проверить приглашение'))}`:''}`:v.pool&&v.pool.state!=='revoked'?button('revoke',t('Revoke','Отозвать')):''}
 ${v.invites.map(i=>{
 const owner=i.owner===v.owner;
 return `<article class="local-card"><h4>${e(i.owner)} → ${e(i.recipient)}</h4>
 <p class="local-text">${e(i.target.machine_id)} · ${e(i.target.installation_id.slice(-8))} · ${i.availability==='paused'?t('Reception paused','Приём приостановлен'):e(status(i))} · ${e(fleetTime(i.expires_at))}</p>
 ${i.state==='pending'?`<p>${t('Accept by','Принять до')} ${e(fleetTime(i.accept_by))}</p>`:''}
 <p>${e(i.terms.models.map(m=>m.profile+' · '+m.revision).join(', '))}</p>
 <p>${t('Paid from the quota of','Из квоты аккаунта')} ${e(i.owner)} · ${e(i.terms.ceilings.tasks)} ${t('requests','запросов')} · ${e(i.terms.ceilings.tokens)} ${t('tokens','токенов')}</p>
 ${owner?button('withdraw',t('Revoke access','Отозвать доступ'),i.id):i.state==='pending'?(i.confirmation&&!i.availability?button('accept_invite',t('Accept on this device','Принять на этом устройстве'),i.id):'')+button('decline',t('Decline','Отклонить'),i.id):button('leave',t('Leave','Отказаться от доступа'),i.id)}</article>`;
 }).join('')}`:'';
 return `<section class="local-card skill-library"><h2>${t('Fleet model access','Доступ к моделям Fleet')}</h2>${button('view',t('Read access and invitations','Проверить доступ и приглашения'))}${note?`<p role="status">${e(note)}</p>`:''}${details}</section>`;
}
export async function act(screen,node,valid,render){
 const verb=node.dataset.modelAccess,v=screen.modelAccess;
 const invite=v?.invites.find(i=>i.id===node.dataset.id);
 let body={};
 if(verb==='open')body={subject:v.subject,expected_revision:v.pool?.pool_revision||0,model:v.ready[document.getElementById('receiver-model').selectedIndex]};
 else if(invite)body={id:invite.id,revision:invite.revision,...(verb==='accept_invite'?{confirmation:invite.confirmation}:{})};
 else if(verb!=='view'){
  body={subject:v.subject,pool_id:v.pool.pool_id,pool_revision:v.pool.pool_revision};
  if(verb==='invite'){
   body.recipient=document.getElementById('fleet-recipient').value;
   body.model=v.pool.models[document.getElementById('shared-model').selectedIndex];
   if(!await ownerDialog({title:t('Share one request?','Разрешить один запрос?'),message:v.owner+' → '+body.recipient+' · '+body.model.profile+' · '+body.model.revision+' · '+fleetTime(v.pool.expires_at),action:t('Invite','Пригласить')})||!valid())return;
  }
 }
 const call=(action,data)=>screen.client.call('/fleet-access/'+action,{method:'POST',body:data});
 const seq=screen.accessSeq=(screen.accessSeq||0)+1;
 try{
  if(verb==='wait'){screen.modelNotice=t('Waiting for one request…','Ожидание одного запроса…');render();}
  const result=await call(verb,body);
  const fresh=verb==='view'?result:await call('view',{});
  if(valid()&&seq===screen.accessSeq){
   screen.modelAccess=fresh;
   screen.modelNotice=verb==='wait'?(result.terminal?t('Receipt confirmed','Квитанция подтверждена'):t('No completion confirmed','Завершение не подтверждено')):'';
  }
 }catch(error){
  if(valid()&&seq===screen.accessSeq&&!screen.client.isSessionLoss(error)){
   screen.modelNotice=error.code==='fleet_unread_result'?t('Wait for the unread answer to be received or expire.','Дождитесь получения непрочитанного ответа или истечения срока.'):t('Unconfirmed. Read access again.','Нет подтверждения. Проверьте доступ ещё раз.');
  }
 }finally{if(valid())render();}
}
