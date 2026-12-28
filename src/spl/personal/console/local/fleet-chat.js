import {ui as interfaceText} from './ui-copy.js';
import {escapeText as e,operationKey} from './client.js';
import {promptError} from './skills.js';
import {ownerDialog} from './dialog.js';
import {fleetTime} from './fleet-access.js';
import {isRu} from './ui-copy.js';
const t=(en,ru)=>isRu()?ru:en;
const button=(name,text,disabled=false,attempt='')=>`<button ${attempt?`data-attempt="${e(attempt)}"`:''} ${disabled?'disabled':''} type="button" class="button secondary" data-chat="fleet-${name}">${text}</button>`;
const title=item=>[item.owner,item.target.machine_id,item.target.installation_id.slice(-8),item.model.profile,item.model.revision].map(e).join(' · ');

const why=reason=>({
 busy:t('Device busy','Устройство занято'),quota_exceeded:t('Quota exhausted','Квота исчерпана'),
 unverified:t('Cannot check access','Не удалось проверить доступ')
})[reason]||t('Access paused, expired or changed','Приём приостановлен, срок истёк или доступ изменился');
// HTML removes one initial LF in pre and normalizes literal CR.
const literal=value=>'\n'+e(value).replaceAll('\r','&#13;');
const choose=()=>t('Choose the recipient again','Выберите получателя заново');
// Editing identity, source conversation and the idempotency key have different lifetimes.
function buffers(screen){
 const s=screen.client.session,scope=JSON.stringify([s?.installation_id,s?.project_id,s?.owner_id,s?.generation]);
 if(scope!==screen.fleetScope){
   screen.fleetScope=scope;screen.fleetBuffers=new Map();
   screen.fleetDraft=null;screen.fleetCatalog='idle';screen.fleetModels=null;
 }
 return screen.fleetBuffers;
}
function fresh(text='',origin=null){
 return {id:operationKey(),root:!origin,origin,text,revision:0,selection:'',terms:null,operation_id:operationKey()};
}
function save(screen,draft){
 buffers(screen).set(draft.id,draft);
 screen.fleetDraft=draft;
}
function activate(screen,draft){
 screen.fleetModels=null;screen.fleetCatalog='idle';
 if(draft)save(screen,{...draft,selection:''});
 else screen.fleetDraft=null;
}
function root(screen){
 return [...buffers(screen).values()].find(item=>item.root);
}
function recipient(item){
 // A new selector is not a new decision. Compare all the server's terms.
 const {selection,availability,...terms}=item;
 // An opaque ticket alone is no evidence that two recipients coincide.
 if(!terms.model)return JSON.stringify({selection});
 return JSON.stringify(terms,(_,value)=>value&&typeof value==='object'&&!Array.isArray(value)?
   Object.fromEntries(Object.keys(value).sort().map(k=>[k,value[k]])):value);
}
function switches(screen,all){
 const current=screen.fleetDraft;
 if(!current)return '';
 const links=[];
 let n=0;
 for(const draft of all.values()){
   const name=draft.root?t('New conversation','Новый чат'):t('Draft ','Черновик ')+(++n);
   if(draft.id!==current.id)links.push(`<button class="button secondary" type="button" data-chat="fleet-resume" data-buffer="${draft.id}">${name}</button>`);
 }
 if(!current.root&&!root(screen))links.push(button('resume',t('New conversation','Новый чат')));
 const detached=!current.origin&&!current.root;
 return `${detached?`<p role="status">${t('Your edit was kept in this session. Choose a recipient again.','Правка осталась в этом сеансе. Выберите получателя заново.')}</p>`:''}
 <div class="local-actions">${links.join('')}${detached?button('forget',t('Discard this edit…','Сбросить эту правку…')):''}</div>`;
}
export function deleted(screen,conversation){
 const all=buffers(screen);
 for(const draft of all.values()){
   if(draft.origin!==conversation.id)continue;
   const active=screen.fleetDraft?.id===draft.id;
   const keep=draft.text!==conversation.messages[0].content;
   const edit=keep?revise(draft,{origin:null,selection:'',terms:null}):null;
   if(edit)all.set(edit.id,edit);else all.delete(draft.id);
   if(active)activate(screen,edit||root(screen)||[...all.values()][0]);
   return;
 }
}
export function retire(screen){
 if(screen.fleetCommand){
   screen.fleetCommand=null;
   screen.busy=false;
   if(screen.fleetCatalog==='loading'){screen.fleetModels=null;screen.fleetCatalog='idle';}
 }
}
function revise(draft,change){
 // Keep only a link to the last outcome. Never retain a list of old messages.
 return {...draft,...change,revision:draft.revision+1,operation_id:operationKey(),
    earlier:draft.pending?.outcome||draft.earlier,pending:null};
}
function selected(items,id){
 return items?.find(item=>item.selection===id&&!item.availability);
}
function preparation(screen,draft,body){
 // All fields authorizing reuse are immutable. Only the reply cell is
 // shared with a subsequent draft. It retains no input text or selector.
 const outcome={};
 return Object.freeze({scope:screen.fleetScope,id:draft.id,revision:draft.revision,
   recipient:draft.terms,body:Object.freeze(body),outcome,
   get result(){return outcome.result;}});
}
function review(screen){
 const draft=screen.fleetDraft;
 const error=promptError(draft?.text||'',8192);
 const item=selected(screen.fleetModels,draft?.selection);
 const terms=item&&recipient(item);
 const allowed=screen.fleetCatalog==='ready'&&item&&terms===draft.terms&&!error;
 const pending=draft?.pending;
 const retry=!!pending&&pending.scope===screen.fleetScope&&pending.id===draft.id&&
   pending.revision===draft.revision&&pending.recipient===draft.terms&&
   pending.body.operation_id===draft.operation_id&&pending.body.text===draft.text;
 const earlier=!pending&&draft?.earlier;
 const link=retry?pending.result:earlier?.result;
 const status=retry?(pending.result?t('Review saved.','Предпросмотр сохранён.'):
   t('The review may have been saved.','Предпросмотр мог сохраниться.')):
   earlier?(earlier.result?t('A separate review will be created. Your previous review was saved.','Будет создан отдельный предпросмотр. Предыдущий сохранён.'):
   t('A separate review will be created. The previous one may have been saved.','Будет создан отдельный предпросмотр. Предыдущий мог сохраниться.')):'';
 const caption=retry?t('Retry preparation for this request','Повторить подготовку этого запроса'):
   earlier?t('Create a separate review','Создать отдельный предпросмотр'):
   t('Review before sending','Проверить перед отправкой');
 const body=allowed&&(!pending||retry)?(retry?pending.body:{text:draft.text,selection:draft.selection,operation_id:draft.operation_id}):null;
 const linkTitle=retry?t('Open saved review','Открыть предпросмотр'):t('Open previous review','Открыть предыдущий предпросмотр');
 return {error,status,caption,link,linkTitle,body,retry,attempt:draft?.operation_id,disabled:screen.busy||!body};
}
function controls(view,busy){
 return `${view.status?`<p role="status">${view.status}</p>`:''}
 ${view.link?`<a data-chat="fleet-review" data-attempt="${e(view.attempt)}" data-id="${e(view.link)}" href="#chat/${e(view.link)}">${view.linkTitle}</a>`:''}
 <div class="local-actions">${button('prepare',view.caption,view.disabled,view.attempt)}
 ${view.retry?button('separate',t('Prepare separately…','Подготовить отдельно…'),busy,view.attempt):''}</div>`;
}
function catalogMessage(screen){
 if(screen.fleetCatalog==='loading')return t('Loading models…','Загрузка моделей…');
 if(screen.fleetCatalog==='error')return t('Cannot check recipients. Reload models.','Не удалось проверить получателей. Обновите список моделей.');
 if(screen.fleetCatalog==='stale')return t('Access changed. Reload models and choose again.','Доступ изменился. Обновите список и выберите модель заново.');
 if(!screen.fleetModels)return t('Load models and select a recipient.','Загрузите список и выберите получателя.');
 if(!screen.fleetModels.some(i=>!i.availability))return t('No available models. Check device access, then reload models.','Нет доступных моделей. Проверьте доступ к устройству и обновите список.');
 return !screen.fleetDraft?.selection?choose():'';
}
export function input(screen,field){
 if(!['fleet-model','fleet-text'].includes(field.id))return false;
 buffers(screen);
 const draft=screen.fleetDraft||fresh(),key=field.id==='fleet-model'?'selection':'text';
 const before=review(screen);
 if(draft[key]!==field.value){
   if(key==='text')save(screen,revise(draft,{text:field.value}));
   else{
     const item=selected(screen.fleetModels,field.value);
     const terms=item?recipient(item):null;
     const choice={selection:item?.selection||'',terms};
     save(screen,terms===draft.terms?{...draft,...choice}:revise(draft,choice));
   }
 }
 const section=field.closest?.('section');
 const view=review(screen);
 const area=section?.querySelector('#fleet-review');
 if(area&&['attempt','status','caption','link','retry','disabled'].some(k=>before[k]!==view[k])){
   area.innerHTML=controls(view,screen.busy);
 }
 const status=section?.querySelector('#fleet-catalog');
 const message=catalogMessage(screen);
 if(status&&status.textContent!==message)status.textContent=message;
 const hint=section?.querySelector('#fleet-hint');
 if(hint&&hint.textContent!==view.error)hint.textContent=view.error;
 return true;
}
export function chooser(screen){
 if(!screen.h.fleetChat?.())return '';
 const all=buffers(screen),items=screen.fleetModels,draft=screen.fleetDraft,view=review(screen);
 return `<section class="local-section-stack"><h3>${interfaceText("Fleet")}</h3>${switches(screen,all)}${button('models',t('Models on another device','Модели на другом устройстве'),screen.busy)}
 ${items||draft||screen.fleetCatalog==='loading'||screen.fleetCatalog==='error'?`<p role="status" id="fleet-catalog">${e(catalogMessage(screen))}</p>`:''}
 ${items?.length?`<label class="local-field">${t('Recipient and model','Получатель и модель')}<select id="fleet-model">
 ${!draft?.selection?`<option value="">${choose()}</option>`:''}
 ${items.map(item=>`<option value="${e(item.selection)}" ${item.availability?'disabled':''} ${item.selection===draft?.selection?'selected':''}>${title(item)}${item.availability?' · '+why(item.availability):''}</option>`).join('')}</select></label>`:''}
 ${items?.length||draft?`<label class="local-field">${t('One text message','Одно текстовое сообщение')}<textarea id="fleet-text" aria-describedby="fleet-hint" rows="4">
${e(draft?.text||'')}</textarea></label>
 <span id="fleet-hint" role="status">${e(view.error)}</span>
 <div id="fleet-review">${controls(view,screen.busy)}</div>`:''}</section>`;
}
export function turn(c,screen){
 if(screen){
   const all=buffers(screen);
   screen.fleetSubmission=c.fleet_actions?.submit?Object.freeze({
     all,id:c.id,confirmation:c.fleet.confirmation,key:operationKey()
   }):null;
 }
 const f=c.fleet,item=f.recipient,reply=c.messages[1],receipt=f.terminal;
 const allowed=c.fleet_actions||{},reason=f.blocked||f.refusal;
 const state=reason?(f.refusal?t('Declined','Запрос отклонён'):t('Not sent','Не отправлено'))+' · '+why(reason):
   f.usage_pending?t('Generation ended. Usage is unconfirmed. The reservation is held.','Генерация окончена. Расход не подтверждён, резерв сохранён.'):
   allowed.close_missing?t('No confirmed result. A pause does not end guest access. Check again, or ask Server to block a late start if access has ended.','Исход не подтверждён. Пауза не прекращает гостевой доступ. Сверьте запрос или попросите Server запретить поздний запуск, если доступ завершён.'):
   ['cancel_unknown','outcome_unknown'].includes(f.state)?t('Unconfirmed. Check the original request before proceeding.','Нет подтверждения. Сверьте исходный запрос перед продолжением.'):
   f.delivery==='invalid'?t('The answer has no visible text. Usage is recorded.','В ответе нет видимого текста. Расход учтён.'):
   allowed.read?t('Computation completed. The answer is not fully received.','Вычисление завершено. Ответ получен не полностью.'):
   reply.state==='succeeded'?t('Completed','Завершено'):f.state==='draft'?t('Saved draft','Черновик сохранён'):
   f.state==='cancelling'?t('Stop requested','Остановка запрошена'):receipt?.outcome==='no_start'?t('Did not start','Запуск не состоялся'):
   receipt?.delivery==='cancelled'||f.discarded?t('Computation completed, delivery cancelled.','Вычисление завершено, доставка отменена.'):
   receipt?.outcome==='cancelled'?t('Cancelled. Delivery stopped.','Отменено. Доставка остановлена.'):
   receipt?.outcome==='succeeded'&&f.delivery==='unavailable'?t('Computation completed. The answer is unavailable.','Вычисление завершено. Ответ недоступен.'):
   receipt?.outcome==='failed'?t('Request failed','Ошибка при выполнении'):
   t('Waiting. Check the original request.','Ожидание. Проверьте исходный запрос.');
 return `<section class="chat-conversation chat-create-panel"><a href="#chat">← ${t('Conversations','Все чаты')}</a><h2>${interfaceText("Fleet")}</h2>
 <p class="local-text">${e(item.server)} · ${title(item)} · ${e(fleetTime(item.expires_at))}</p>
 <p>${t('Server and device process this message. No history, files or tools. The device owner provides the quota.','Server и устройство обработают одно сообщение без истории, файлов и инструментов. Квоту предоставляет владелец устройства.')}</p>
 <p>${t('Input / output token limits','Лимиты токенов на входе и выходе')} · ${e(item.limits.input_tokens)} / ${e(item.limits.output_tokens)}</p>
 <pre class="local-text">${literal(c.messages[0].content)}</pre>
 <h3 role="status" tabindex="-1" id="fleet-status" class="${f.refusal?'local-error':['outcome_unknown','cancel_unknown'].includes(f.state)?'field-help':''}">${state}</h3>
 ${reply.content&&f.delivery!=='invalid'?`<pre class="local-text">${literal(reply.content)}</pre>`:''}
 ${receipt?`<p>${t('Confirmed usage','Подтверждённый расход')} · ${e(receipt.usage.tokens)} ${t('tokens','токенов')}</p>`:''}
 ${allowed.acknowledge?`<p>${f.delivery==='received'?t('Answer saved locally. Receipt is unconfirmed.','Ответ сохранён на устройстве. Получение ещё не подтверждено.'):t('Receipt is unconfirmed.','Получение ещё не подтверждено.')}</p>`:''}
 <div class="local-actions">
 ${allowed.submit?button('submit',t('Send this message','Отправить это сообщение'),false,screen?.fleetSubmission?.key):''}
 ${allowed.choose?button('choose',choose()):''}
 ${allowed.refresh?button('refresh',allowed.acknowledge?t('Confirm receipt','Подтвердить получение'):allowed.read?t('Continue reading','Продолжить чтение'):t('Check original request','Проверить исходный запрос')):''}
 ${allowed.close_missing?button('close_missing',t('Check access and block if ended…','Проверить доступ и запретить запуск после его окончания…')):''}
 ${allowed.cancel?button('cancel',t('Stop','Остановить')):''}
 ${allowed.discard?button('discard',f.delivery==='invalid'?t('Close without confirming receipt','Завершить без подтверждения получения'):t('Discard unread answer','Отказаться от непрочитанного ответа')):''}
 ${allowed.delete?`<button type="button" class="button secondary" data-chat="delete">${t('Delete conversation','Удалить чат')}</button>`:''}</div></section>`;
}
export async function action(screen,verb,target){
 if(screen.busy||target?.isConnected===false)return;
 const all=buffers(screen);
 if(['prepare','review','separate'].includes(verb)){
   const view=review(screen);
   if(target&&target.dataset?.attempt!==view.attempt)return;
   if(verb==='review'){
     if(view.link&&view.link===target?.dataset.id)screen.h.open('chat/'+view.link);
     return;
   }
 }
 let token;
 const owner=screen.h.owner(),c=screen.current,valid=()=>screen.h.owns(owner)&&buffers(screen)===all&&(!token||screen.fleetCommand===token);
 if(verb==='close_missing'&&(!await ownerDialog({action:t('Block late start','Запретить запуск'),title:t('Block a late request?','Запретить поздний запуск?'),message:t('If access ended, Server can block this missing request without sending the text. An existing run will be checked.','Если доступ закрыт, Server сможет запретить запуск отсутствующего запроса без передачи текста. Уже принятую команду он сверит.'),destructive:true})||!valid()||screen.busy||screen.current!==c))return;
 const invalid=c?.fleet?.delivery==='invalid';
 if(verb==='discard'&&(!await ownerDialog({action:t('Discard','Отказаться'),title:invalid?t('Close without confirming receipt?','Завершить без подтверждения получения?'):t('Discard the unread remainder?','Отказаться от остатка ответа?'),message:invalid?t('The answer is empty. Recorded usage will remain.','Ответ пуст. Учтённый расход сохранится.'):t('Unread text will be lost. Saved text and recorded usage will remain.','Непрочитанная часть будет потеряна. Сохранённый текст и учтённый расход останутся.'),destructive:true})||!valid()||screen.busy||screen.current!==c))return;
 if(verb==='choose'){
  if(!c?.fleet_actions?.choose)return;
  const prior=[...all.values()].find(item=>item.origin===c.id);
  activate(screen,prior||fresh(c.messages[0].content,c.id));
  screen.h.open('chat');
  return;
 }
 if(verb==='resume'||verb==='forget'||verb==='separate'){
  const draft=screen.fleetDraft;
  if(!draft||target?.isConnected===false)return;
  if(verb==='resume'){
   const id=target.dataset.buffer;
   const next=id?all.get(id):root(screen)||fresh();
   if(!next)return;
   activate(screen,next);
  }else{
   const forget=verb==='forget';
   if(!forget&&!review(screen).retry)return;
   target?.focus?.({preventScroll:true});
   if(forget&&(draft.root||draft.origin))return;
   const title=forget?t('Discard this edit?','Сбросить эту правку?'):t('Start a separate review?','Подготовить отдельно?');
   if(!await ownerDialog({title,action:forget?t('Discard','Сбросить'):t('Continue','Продолжить'),destructive:forget,
        message:forget?t('This removes only this session draft.','Будет удалена только эта правка сеанса.'):
          t('The previous draft may already be saved. Neither draft will be sent.','Предыдущий черновик мог сохраниться. Ни один запрос не будет отправлен.')}))return;
   if(!valid()||draft!==screen.fleetDraft||screen.busy)return;
   if(forget){all.delete(draft.id);activate(screen,root(screen)||[...all.values()][0]);}
   else if(review(screen).retry)save(screen,revise(draft,{}));
  }
  screen.error='';screen.h.render();
  document.getElementById('fleet-text')?.focus();
  return;
 }
 token=screen.fleetCommand={};
 screen.busy=true;
 let focus='',attempt;
 try{
  screen.error='';
  if(verb==='models'){
   screen.fleetCatalog='loading';screen.h.render();
   const items=await screen.client.call('/fleet-chat/models');
   if(!valid())return;
   screen.fleetModels=items;screen.fleetCatalog='ready';
   const draft=screen.fleetDraft;
   if(!draft){
     const first=items.find(i=>!i.availability);
     save(screen,{...fresh(),selection:first?.selection||'',terms:first?recipient(first):null});
   }else if(draft.terms){
     const same=items.some(item=>!item.availability&&recipient(item)===draft.terms);
     const active=selected(items,draft.selection);
     if(!same)save(screen,revise(draft,{selection:'',terms:null}));
     else if(!active||recipient(active)!==draft.terms)save(screen,{...draft,selection:''});
     if(!screen.fleetDraft.selection)focus='fleet-model';
   }
  }else if(verb==='prepare'){
   const submitted=screen.fleetDraft;
   for(const id of ['fleet-model','fleet-text']){
    const field=document.getElementById(id);
    if(field)input(screen,field);
   }
   const view=review(screen);
   if(!valid()||target?.isConnected===false||submitted!==screen.fleetDraft||!view.body){
    screen.error=view.error||choose();focus=view.error?'fleet-text':'fleet-model';return;
   }
   const pending=view.retry?submitted.pending:preparation(screen,submitted,view.body);
   attempt=pending;
   save(screen,{...submitted,pending});
   screen.h.render();
   if(!valid()||screen.fleetDraft?.pending!==pending||review(screen).body!==pending.body)return;
   const draft=await screen.client.call('/fleet-chat/prepare',{method:'POST',body:pending.body});
   if(buffers(screen)!==all)return;
   if(!draft?.id||pending.result&&pending.result!==draft.id)return;
   pending.outcome.result=draft.id;
   if(valid()&&screen.fleetDraft?.pending===pending&&review(screen).retry){
    all.delete(submitted.id);
    activate(screen,root(screen)||[...all.values()][0]);
    screen.h.open('chat/'+draft.id);
   }
  }else if(c?.backend==='fleet'){
   if(verb==='submit'){
     const shown=screen.fleetSubmission;
     if(!shown||shown.all!==all||shown.key!==target?.dataset?.attempt||
        !c.fleet_actions?.submit||shown.id!==c.id||shown.confirmation!==c.fleet.confirmation)return;
     // Recheck the displayed row. The server also validates the confirmation,
     // current grants and recipient inside the submit operation.
     const saved=await screen.client.call('/chats/'+c.id);
     if(!valid()||screen.current!==c||screen.fleetSubmission!==shown)return;
     if(saved.id!==shown.id||saved.backend!=='fleet'||saved.fleet?.confirmation!==shown.confirmation||
        saved.messages[0].content!==c.messages[0].content||recipient(saved.fleet.recipient)!==recipient(c.fleet.recipient)||
        !saved.fleet_actions?.submit){
       if(saved.id===shown.id)screen.current=saved;
       screen.error=t('The review changed. Check it again.','Предпросмотр изменился. Проверьте его заново.');
       focus='fleet-status';return;
     }
   }
   const fresh=await screen.client.call('/fleet-chat/'+c.id+'/'+verb,{method:'POST',body:verb==='close_missing'?{confirmation:c.fleet.confirmation,forbid:true}:verb==='discard'?{confirmation:c.fleet.confirmation,attempt:c.fleet.key.attempt,seq:c.fleet.seq}:verb==='submit'?{confirmation:c.fleet.confirmation}:{}});
   if(valid()&&screen.current===c&&fresh?.id===c.id){screen.current=fresh;focus='fleet-status';}
  }
 }catch(err){
  if(valid()&&!screen.client.isSessionLoss(err)){
   if(verb==='prepare'&&screen.fleetDraft?.pending!==attempt)return;
   screen.error=verb==='prepare'?'':t('Could not verify the request. Check its saved state.','Не удалось проверить запрос. Проверьте сохранённое состояние.');
   if(c?.backend==='fleet'){
    if(verb==='close_missing')screen.error=t('Block not confirmed. Guest access may still be active. Check the original request again after expiry or revocation.','Запрет не подтверждён. Гостевой доступ может ещё действовать. Сверьте исходный запрос после истечения срока или отзыва доступа.');
    try{
     const saved=await screen.client.call('/chats/'+c.id);
     if(valid()){screen.current=saved;if(saved.fleet.blocked)screen.error='';focus='fleet-status';}
    }catch(readError){
     if(valid()&&readError.status===404)screen.h.open('chat');
    }
   }else{
    focus=verb==='prepare'?'fleet-text':'fleet-model';
    if(verb==='models'){screen.fleetCatalog='error';screen.fleetModels=null;}
    if(verb==='prepare'&&err.status===409){
     screen.fleetCatalog='stale';screen.fleetModels=null;
     if(screen.fleetDraft)save(screen,revise(screen.fleetDraft,{selection:'',terms:null}));
    }
   }
  }
 }finally{
  const current=valid();
  if(screen.fleetCommand===token){screen.busy=false;screen.fleetCommand=null;}
  if(current){
   screen.h.render();
   if(focus)(document.getElementById(focus)||document.getElementById('fleet-text'))?.focus();
  }
 }
}
