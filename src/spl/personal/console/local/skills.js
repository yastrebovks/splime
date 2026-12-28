import {escapeText as e,operationKey,hasContent} from './client.js';
import {isRu} from './ui-copy.js';
import {ownerDialog} from './dialog.js';

const t=(en,ru)=>isRu()?ru:en;
export function promptError(text,limit){
 if(/[\uD800-\uDFFF]/u.test(text))return t('Invalid Unicode text.','Некорректная кодировка текста.');
 if(limit&&new TextEncoder().encode(text).length>limit)return t('Shorten the request to fit the byte limit.','Сократите запрос до лимита в байтах.');
 return hasContent(text)?'':t('Enter a request with visible text.','Введите запрос с видимым текстом.');
}
const label=state=>({
 proposed:t('Review required','Нужна проверка'),reviewed:t('Reviewed','Проверено'),
 revoked:t('Revoked','Отозвано'),manual:t('Manual','Вручную'),paused:t('Paused','Приостановлено')
})[state]||'';
const button=(name,id,text,disabled=false,recovered=false)=>`<button ${recovered?'data-recovered="yes"':''} type="button" ${disabled?'disabled':''} class="button secondary" data-agent-action="skill-${name}" data-id="${e(id)}">${e(text)}</button>`;
const title=row=>`${e(row.fields.name)} · v${e(row.version)} · ${e(row.family.slice(0,6))}`;
function scope(screen,agent,id){
 const s=screen.client.session;
 return [s?.installation_id,s?.project_id,s?.owner_id,s?.generation,agent,id];
}
function buffer(screen,agent,id){
 const key=JSON.stringify([...scope(screen,agent,id),screen.skills?.items.find(r=>r.id===id)?.fingerprint]);
 if(!screen.skillDrafts.has(key))screen.skillDrafts.set(key,{text:'',generation:0});
 return screen.skillDrafts.get(key);
}
export function restore(screen,root){
 if(!screen.current)return;
 for(const status of root.querySelectorAll('[data-skill-recovery]')){
   const draft=buffer(screen,screen.current.id,status.dataset.skillRecovery);
   if(draft.focused!==status.dataset.operation&&!screen.busy){
     draft.focused=status.dataset.operation;
     const owner=screen.h.owner();
     requestAnimationFrame(()=>{
       if(screen.h.owns(owner)&&status.isConnected)focusRecovery(status);
     });
     break;
   }
 }
 for(const target of root.querySelectorAll('textarea[id^="skill-prompt-"]')){
   const id=target.id.slice('skill-prompt-'.length);
   const draft=buffer(screen,screen.current.id,id);
   if(target.value!==draft.text)target.value=draft.text;
 }
}
export function input(screen,target){
 if(!target?.id?.startsWith('skill-prompt-')||!screen.current)return false;
 const id=target.id.slice('skill-prompt-'.length),b=buffer(screen,screen.current.id,id);
 // WebKit can deliver pasted CRLF before the HTML parser folds line endings.
 if(target.value.includes('\r')){
   const raw=target.value,offset=i=>raw.slice(0,i).replace(/\r\n?/g,'\n').length;
   const range=[offset(target.selectionStart),offset(target.selectionEnd),target.selectionDirection];
   target.value=raw.replace(/\r\n?/g,'\n');
   target.setSelectionRange?.(...range);
 }
 if(target.value!==b.text){b.text=target.value;b.generation++;}
 const button=target.closest('article')?.querySelector('[data-agent-action="skill-run"]');
 const row=screen.skills?.items.find(row=>row.id===id);
 const binding=row?.bindings.find(x=>x.agent===screen.current.id);
 const mode=decision(b,lookup(screen.skills,screen.current.id,id),row,binding,screen.skills?.prompt_bytes);
 const reason=promptError(b.text,screen.skills?.prompt_bytes);
 if(button)button.disabled=screen.busy||!!b.sending||mode.disabled;
 const another=target.closest('article')?.querySelector('[data-agent-action="skill-new"]');
 if(another&&another!==button)another.disabled=!mode.separate||mode.invalid||screen.busy;
 const hint=target.closest('article')?.querySelector('[data-skill-hint]');
 if(hint)hint.textContent=reason;
 return true;
}
const requirement=value=>({'external resources':t('External resources','Внешние ресурсы'),
 'unsupported link notation':t('Link notation is unsupported, including internal links','Разметка ссылок не поддерживается, включая ссылки на заголовки')})[value]||value;
const preview=(doc,standalone=false)=>doc?`<div class="local-section-stack" tabindex="-1" id="skill-review">
 ${standalone?`<h4>${title(doc)}</h4><p>${e(doc.fields.description)}</p>`:''}
 ${doc.requirements.length?`<p role="alert">${t('Unsupported requirements','Неподдерживаемые требования')} · ${e(doc.requirements.map(requirement).join(', '))}</p>`:''}
 ${Object.entries(doc.fields).filter(([k])=>!['name','description'].includes(k)).map(([k,v])=>`<p>${e(k)} · ${e(v)}</p>`).join('')}<pre class="local-text">${e(doc.body)}</pre>
 ${doc.changes?`<details><summary>${t('Changes','Изменения')}</summary><pre class="local-text">${e(doc.changes==='format_only'?t('Only the file formatting changed','Изменилось только оформление файла'):doc.changes)}</pre></details>`:''}
 </div>`:'';

function focusRecovery(status){
 const active=document.activeElement;
 if(!status||active?.matches('input,textarea,[contenteditable=true]'))return;
 const button=status.querySelector('button');
 const target=button&&!button.disabled?button:status;
 target.focus({preventScroll:true});
 target.scrollIntoView({block:'center',behavior:'instant'});
}
const lookup=(list,agent,id)=>list?.intents?.find(item=>item.agent_id===agent&&item.selection.id===id);
const unresolved=entry=>entry?.state==='accepted'||entry?.state==='prepared';
const supported=list=>list?.intent_version===1&&Array.isArray(list.intents)&&Array.isArray(list.items);
const canUse=agent=>agent?.state==='approved'&&!agent.hub_origin&&!agent.definition?.manage_splime&&
 !agent.definition?.propose_function&&!agent.definition?.delegates?.length&&agent.definition?.tools?.every(tool=>tool.engine==='native');
function sameReceipt(a,b){
 return a===b||!!a&&!!b&&sameSelection(a.selection,b.selection)&&
   ['agent_id','operation_id','generation','state','run_id','run_unavailable'].every(k=>a[k]===b[k]);
}
function complete(entry){
 return entry.operation_id&&Number.isSafeInteger(entry.generation)&&entry.generation>0&&
   (unresolved(entry)||terminal(entry))&&entry.selection?.fingerprint&&
   (entry.state!=='accepted'||entry.run_id&&!entry.run_unavailable);
}
function matches(intent,receipt){
 const {body,expected}=intent;
 return receipt?.operation_id===body.operation_id&&receipt.agent_id===body.agent_id&&
   receipt.generation===expected+1&&['id','revision','fingerprint'].every(k=>body.selection[k]===receipt.selection?.[k])&&
   ['prepared','accepted','closed','seen'].includes(receipt.state);
}
function terminal(entry){return entry?.state==='closed'||entry?.state==='seen';}

function sameSelection(a,b){
 return !!a&&!!b&&['id','revision','fingerprint'].every(k=>a[k]===b[k]);
}
function sameSlot(intent,fact){
 return fact?.agent_id===intent.body.agent_id&&fact.generation===intent.expected+1&&
   sameSelection(intent.body.selection,fact.selection);
}
function resolve(pending,entry,proof){
 if(!pending)return 'idle';
 if(!entry||entry.generation<=pending.expected)return 'retry';
 if(matches(pending,entry))return terminal(entry)?'done':'retry';
 if(sameSlot(pending,entry)&&entry.operation_id&&entry.operation_id!==pending.body.operation_id&&
      (terminal(entry)||unresolved(entry)))return 'displaced';
 if(entry.generation>pending.expected+1){
   if(matches(pending,proof)&&terminal(proof))return 'done';
   if(sameSlot(pending,proof)&&proof.operation_id===pending.body.operation_id&&proof.state==='occupied')return 'displaced';
 }
 return 'unknown';
}

async function priorReceipt(screen,pending,valid){
 const {operation_id,selection,agent_id}=pending.body;
 const path='/skills/intents/'+encodeURIComponent(operation_id);
 try{return await screen.client.call(path);}
 catch(err){
   if(screen.client.isSessionLoss(err)||err.status!==409||!valid())throw err;
   const params=new URLSearchParams({agent:agent_id,skill:selection.id,revision:selection.revision,
     fingerprint:selection.fingerprint,generation:pending.expected+1});
   return screen.client.call(path+'/slot?'+params);
 }
}
export async function readCatalog(screen,agent,valid=()=>true){
 const list=await screen.client.call('/skills');
 if(list?.enabled&&!supported(list))throw new Error('Unsupported Skill receipt protocol');
 if(list?.enabled&&agent){
   list.proofs=new Map();
   for(const draft of screen.skillDrafts.values()){
     const pending=draft.pending;
     if(!pending||pending.body.agent_id!==agent||!valid())continue;
     const ref=pending.body.selection,row=list.items.find(r=>r.id===ref.id);
     if(row?.fingerprint!==ref.fingerprint||!row?.bindings.some(b=>b.agent===agent&&b.mode==='manual'&&b.revision===ref.revision))continue;
     const current=lookup(list,agent,ref.id);
     if(current?.generation>pending.expected+1){
       try{list.proofs.set(pending,await priorReceipt(screen,pending,valid));}
       catch(err){
         if(screen.client.isSessionLoss(err))throw err;
         // No proof. Keep both local texts and block only this request.
         list.proofs.set(pending,null);
       }
     }
   }
 }
 return list;
}

export function applyCatalog(screen,list,checkedIntent){
 if(list?.enabled){
   const receipts=screen.skillReceipts??=new Map();
   for(const [i,entry] of list.intents.entries()){
     const key=JSON.stringify(scope(screen,entry.agent_id,entry.selection.id));
     const prior=receipts.get(key);
     // A slow response cannot undo a terminal state within this session.
     if(prior&&(prior.generation>entry.generation||prior.generation===entry.generation&&
         (prior.operation_id!==entry.operation_id||terminal(prior)||prior.state==='accepted'&&entry.state==='prepared'))){
       list.intents[i]=prior;
     }else receipts.set(key,entry);
   }
   for(const draft of screen.skillDrafts.values()){
     if(!draft.pending)continue;
     const {agent_id,selection}=draft.pending.body;
     const fact=lookup(list,agent_id,selection.id);
     const outcome=resolve(draft.pending,fact,list.proofs?.get(draft.pending));
     if(outcome==='displaced')draft.displaced=draft.pending.body;
     if(outcome==='done'||outcome==='displaced')draft.pending=null;
     else if(draft.pending===checkedIntent&&fact?.state==='accepted'&&matches(checkedIntent,fact))checkedIntent.confirmed=true;
   }
   if(!list.items.some(item=>item.id===screen.skillDoc?.id&&item.revision===screen.skillDoc.revision))screen.skillDoc=null;
 }
 screen.skills=list;
}
const notice=()=>t('Could not verify earlier requests. Check again before sending.','Не удалось проверить предыдущие запросы. Сверьте состояние перед отправкой.');
// Only an explicit check converts a local replay into an open action.
function decision(draft,entry,row,binding,limit){
 const original=draft?.pending;
 const accepted=entry?.state==='accepted';
 const ready=draft&&binding?.mode==='manual';
 const changed=original&&original.body.selection.revision!==binding?.revision;
 const unknown=original&&(changed||resolve(original,entry)!=='retry');
 const unavailable=accepted&&(entry.run_unavailable||!entry.run_id);
 const pending=!unknown&&!(accepted&&original?.confirmed)?original:null;
 const occupied=unresolved(entry)&&draft?.displaced&&!original;
 const invalid=!ready||!!promptError(draft.text,limit);
 const bound=ready&&entry?.agent_id===binding.agent&&entry?.operation_id&&
   Number.isSafeInteger(entry.generation)&&entry.generation>0&&
   sameSelection(entry.selection,{id:row.id,revision:binding.revision,fingerprint:row.fingerprint});
 const retryPrepared=bound&&entry.state==='prepared'&&!occupied;
 // Replay needs the original bytes. A separate operation only needs an
 // acknowledged previous run and the same live manual binding.
 const recovered=accepted&&bound&&!occupied&&row.state==='reviewed';
 const run=unknown||unavailable?null:pending?'retry':accepted?'open':
   !ready?null:retryPrepared?'verify':!unresolved(entry)?'start':null;
 return {run,pending,unknown,unavailable,invalid,
   disabled:!run||((run==='start'||run==='verify')&&invalid),
   close:!unknown&&entry?.state==='prepared',open:accepted&&!unknown&&!unavailable,
   separate:!!(ready&&!unknown&&!unavailable&&(original||recovered))};
}
const originalText=body=>`<pre class="local-text">\n${e(body.prompt).replaceAll('\r','&#13;')}</pre>`;
function recovery(screen,row,binding,draft,entry){
 const {id}=row,accepted=entry?.state==='accepted';
 const mode=decision(draft,entry,row,binding,screen.skills.prompt_bytes),{pending}=mode;
 const busy=screen.busy||draft?.sending;
 const prior=draft?.displaced?`<div data-skill-displaced><p role="status">${t('Another request took this slot. Your earlier text was not sent.','Место занял другой запрос. Ваш прежний текст не отправлен.')}</p>${originalText(draft.displaced)}</div>`:'';
 if(mode.run==='start')return prior+button('run',id,t('Run once with this text','Запустить с этим текстом один раз'),mode.disabled||busy)+
   (screen.error?button('check',id,t('Check status','Сверить состояние'),busy):'');
 if(mode.unknown||mode.unavailable)return prior+`<div tabindex="-1" data-skill-recovery="${e(id)}" data-operation="${e(draft?.pending?.body.operation_id||entry.operation_id)}">
 <p role="alert">${mode.unknown?notice():t('Previous run unavailable. Check access.','Прошлый запуск недоступен. Проверьте доступ.')}</p>
 ${draft?.pending?originalText(draft.pending.body):''}${button('check',id,t('Check status','Сверить состояние'),busy)}</div>`;
 const open=t('Open previous run','Открыть прошлый запуск');
 const summary=draft?.sending?t('Sending…','Отправка…'):accepted?
   t('Personal accepted the previous request. Open its run to check the result.','Personal принял прошлый запрос. Откройте запуск, чтобы проверить результат.'):
   entry?.state==='prepared'?t('Prepared, not yet accepted. Verify the original request or cancel it.','Запрос подготовлен, но ещё не принят. Сверьте исходный текст или отмените подготовку.'):
   t('No confirmation. Check run history before starting another request.','Нет подтверждения. Перед новым запуском проверьте историю запусков.');
 const state=accepted?({queued:t('Queued','В очереди'),running:t('Running','Выполняется'),interrupted:t('Interrupted','Прервано'),
   failed:t('Failed','Ошибка'),cancelled:t('Cancelled','Отменено'),succeeded:t('Completed','Выполнено'),
   waiting_for_answer:t('Waiting for an answer','Ожидает ответа')})[entry.run_state]:null;
 return prior+`<div tabindex="-1" data-skill-recovery="${e(id)}" data-operation="${e(entry?.operation_id||pending.body.operation_id)}">
 <p role="status">${summary}${state?' · '+e(state):''}</p>
 <div class="local-actions">
 ${button('check',id,t('Check status','Сверить состояние'),busy)}
 ${accepted&&pending?button('open',id,open,busy,true):''}
 ${pending?button('run',id,accepted?t('Retry without a second run','Повторить без нового запуска'):t('Retry original request','Повторить исходный запрос'),busy):
   accepted?button('run',id,open,busy,true):
   mode.run==='verify'?button('run',id,t('Verify text and retry','Сверить текст и повторить'),busy||mode.disabled):t('Review the previous preparation first.','Сначала проверьте прежнюю подготовку.')}
 ${mode.close?button('close',id,t('Cancel preparation','Отменить подготовку'),busy):''}
 ${mode.separate&&!draft.sending?button('new',id,t('Start a separate run…','Начать отдельный запуск…'),mode.invalid||busy):''}
 </div>
 ${pending?`<p>${t('Original request for retry','Исходный запрос для повтора')}</p>${originalText(pending.body)}
 <p>${t('The editor above holds your current text for a separate run.','В поле выше остаётся текущая правка для отдельного запуска.')}</p>`:''}
 </div>`;
}

export function library(screen,agent){
 const list=screen.skills;
 if(screen.skillReadError)return `<p role="alert">${notice()}</p>${button('check','',t('Check again','Проверить снова'))}`;
 if(!list?.enabled)return '';
 const selected=screen.skillDoc;
 const usable=canUse(agent);
 return `<section class="local-section-stack skill-library"><h3>${t('Text skills','Текстовые методики')}</h3>
 <p class="field-help">${t('Optional for one local Agent run. Only the text is used. Review any required tools and files before approval.','Для одного локального запуска Agent по вашему выбору. Будет использован только текст. До одобрения проверьте требования к инструментам и файлам.')}</p>
 ${agent?'':`<label class="local-field">${t('Absolute path to the folder containing SKILL.md','Абсолютный путь к папке с SKILL.md')}<input id="skill-folder" autocomplete="off" spellcheck="false"></label>${button('import','',t('Read snapshot','Прочитать снимок'))}`}
 ${agent?list.intents?.filter(entry=>entry.agent_id===agent.id&&unresolved(entry)&&
    !list.items.some(row=>row.id===entry.selection.id&&row.fingerprint===entry.selection.fingerprint))
   .map(entry=>`<article class="local-card"><h4>${t('Earlier request · text unavailable','Предыдущий запрос · текст недоступен')}</h4>
     ${recovery(screen,entry.selection,null,null,entry)}</article>`).join('')||'':''}
 ${list.items.map(row=>{
   const id=row.id,doc=selected?.id===id&&row.revision===selected.revision?selected:null;
   const binding=row.bindings.find(b=>b.agent===agent?.id);
   const fact=lookup(list,agent?.id,id);
   const entry=fact?.selection.fingerprint===row.fingerprint?fact:null;
   const manual=binding?.mode==='manual',draft=manual&&usable?buffer(screen,agent.id,id):null;
   return `<article class="local-card" data-render-key="skill-${e(id)}"><h4>${title(row)}</h4><p>${e(row.fields.description)}</p>
    <p>${label(row.state)}${binding?' · '+label(binding.mode):''}</p>
    ${button('review',id,t('View text','Посмотреть текст'))}${preview(doc)}
    <div class="local-actions">
    ${doc&&!agent&&row.state==='proposed'&&!row.requirements.length?button('approve',id,t('Approve text','Одобрить текст')):''}
    ${!agent&&row.state!=='revoked'?button('revoke',id,t('Revoke','Отозвать')):''}
    ${!agent?button('delete',id,t('Delete','Удалить')):''}
    ${usable&&row.state==='reviewed'?(manual?button('pause',id,t('Pause','Приостановить')):button('bind',id,t('Allow manual use for this version','Разрешить ручной выбор для этой версии'))):''}
    </div>
    ${manual&&usable?`<label class="local-field">${t('Request for this run','Запрос на один запуск')}<textarea id="skill-prompt-${e(id)}" aria-describedby="hint-${e(id)}" rows="3">
${e(draft.text)}</textarea></label><span id="hint-${e(id)}" data-skill-hint role="status">${e(promptError(draft.text,list.prompt_bytes))}</span>
    ${recovery(screen,row,binding,draft,entry)}`:unresolved(entry)?recovery(screen,row,binding,null,entry):''}
   </article>`;
 }).join('')}
 ${!agent&&list.items.length?`<p>${t('Open an approved local Agent to allow manual use.','Чтобы разрешить ручной выбор, откройте одобренную локальную версию Agent.')}</p>`:''}
 </section>`;
}

export function receipt(screen,run){
 const used=run.skill_use;
 return used?`<section><h3>${t('Selected for this run','Выбрано на этот запуск')}</h3>
 <p>${e(used.name)} · v${e(used.version)} · ${e(used.requests)} ${t('requests','запросов')} · ${e(used.tokens)} ${t('extra input tokens','доп. токенов на входе')}</p>
 ${button('review',used.selection.id,t('View text','Посмотреть текст'))}
 ${screen.skillDoc?.id===used.selection.id?preview(screen.skillDoc,true):''}
 <p>${t('Future turns start without this reference.','Следующие запуски начнутся без методики.')}</p></section>`:'';
}

const post=(screen,path,body)=>screen.client.call('/skills/'+path,{method:'POST',body});
const transition=(screen,entry,action)=>post(screen,'intents',{action,version:1,operation_id:entry.operation_id,generation:entry.generation});
async function prepare(screen,intent){
 // Retry the exact same snapshot even if the editor has moved on.
 const {body,expected}=intent;
 intent.preparation??=Object.freeze({...body,action:'prepare',version:1,expected});
 const receipt=await post(screen,'intents',intent.preparation);
 if(!supported(screen.skills)||!matches(intent,receipt))return null;
 return receipt;
}
export function displayed(screen,run){
 const entry=screen.skillArrival;
 if(!entry||!run||entry.run_id!==run.id||!document.querySelector('[data-render-key="agent-run-'+run.id+'"]'))return;
 screen.skillArrival=null;
 // An unconfirmed receipt stays recoverable. Never repeat a start here.
 transition(screen,entry,'seen').catch(error=>{
   if(!screen.client.isSessionLoss(error)&&screen.run?.id===run.id){
     screen.error=notice();screen.h.render();
   }
 });
}

export async function action(screen,name,id){
 const owner=screen.h.owner(),route=screen.h.route?.(),context=JSON.stringify(scope(screen,screen.current?.id,id));
 const valid=()=>screen.h.owns(owner)&&route===screen.h.route?.()&&context===JSON.stringify(scope(screen,screen.current?.id,id));
 const stale=()=>{
   if(valid()){
     screen.error=t('The request changed. Check its current state.','Запрос изменился. Сверьте его состояние.');
     screen.h.render?.();
   }
 };
 const agent=screen.current?.id;
 const row=screen.skills?.items.find(i=>i.id===id);
 const folder=document.getElementById('skill-folder')?.value;
 const field=document.getElementById('skill-prompt-'+id);
 if(screen.busy)return stale();
 const draft=field?buffer(screen,agent,id):null, binding=row?.bindings.find(b=>b.agent===agent);
 const entry=lookup(screen.skills,agent,id);
 const revision=binding?.revision;
 const fingerprint=row?.fingerprint;
 let expected=entry;
 const unchanged=()=>{
   const item=screen.skills?.items.find(i=>i.id===id);
   const active=item?.bindings.find(b=>b.agent===agent);
   const latest=lookup(screen.skills,agent,id);
   return valid()&&!screen.skillReadError&&sameReceipt(latest,expected)&&
     (!draft||item?.fingerprint===fingerprint&&active?.mode==='manual'&&active.revision===revision&&
      buffer(screen,agent,id)===draft);
 };
 if(name==='check'){await screen.enter(screen.h.route(),draft?.pending);return;}
 let intent,previous,release,opening;
 if(['run','open','new','close'].includes(name)){
   if(!unchanged()||draft?.sending)return stale();
   if(draft)input(screen,field);
   const mode=decision(draft,entry,row,binding,screen.skills.prompt_bytes);
   const pending=draft?.pending;
   if(name==='run'&&mode.disabled||name==='new'&&(!mode.separate||mode.invalid))return stale();
   if(name==='close'){
     if(!mode.close)return stale();
     release=entry;
   }else if(name==='open'||name==='run'&&mode.run==='open'){
     if(!mode.open)return stale();
     // Opening a recovered run also acknowledges it after display.
     opening=entry;
   }else{
     if(!draft)return stale();
     if(name==='new'){
       previous=pending;
       field.closest('article')?.querySelector('[data-agent-action="skill-new"]')?.focus({preventScroll:true});
       const generation=draft.generation;
       if(!await ownerDialog({title:t('Start another run?','Начать отдельный запуск?'),
         action:t('Start another run','Начать отдельный запуск'),
         message:entry?.state==='accepted'?
           t('Keep the previous run in history and start an additional run? This starts another run even if the text is identical.','Оставить предыдущий запуск в истории и начать дополнительный? Даже при одинаковом тексте будет создан ещё один запуск.'):
           t('This closes any unaccepted preparation. The earlier request may already have run. Send the current text separately?','Непринятая подготовка будет закрыта. Предыдущий запрос мог выполниться. Отправить текущий текст отдельно?')}))return;
       if(!unchanged()||screen.busy||previous!==draft.pending||generation!==draft.generation||draft.sending||
          !field.isConnected||field.value!==draft.text||!decision(draft,entry,row,binding,screen.skills.prompt_bytes).separate)return stale();
       if(unresolved(entry))release=entry;
     }
     if(name==='run'&&mode.run==='retry'){
       intent=mode.pending;
     }else{
       const retry=name==='run'&&mode.run==='verify';
       const selection=Object.freeze({id,revision:binding.revision,fingerprint:row.fingerprint});
       const body=Object.freeze({operation_id:retry?entry.operation_id:operationKey(),agent_id:agent,prompt:draft.text,selection});
       intent={generation:draft.generation,body,retyping:retry,expected:retry?entry.generation-1:entry?.generation||0};
     }
   }
 }
 if(name==='delete'||name==='revoke'){
   const ok=await ownerDialog({title:name==='delete'?t('Delete this version?','Удалить эту версию?'):t('Revoke this version?','Отозвать эту версию?'),
     message:t('New requests using this version will stop. Existing results are kept.','Новые запросы с этой версией будут остановлены. Ранее полученные ответы сохранятся.'),destructive:true});
   if(!ok||!valid())return;
 }
 // AgentScreen owns the command token. Navigation reads may finish in any
 // order, but only this read can confirm a write for this decision.
 const localVersion=draft?.generation,original=draft?.pending;
 const current=()=>unchanged()&&draft?.generation===localVersion&&draft?.pending===original;
 const confirm=async token=>{
   const owns=()=>valid()&&token===screen.commandToken;
   try{
     const [list,active]=await Promise.all([readCatalog(screen,agent,owns),
       screen.client.call('/agents/'+encodeURIComponent(agent))]);
     if(!owns())return false;
     // Fence off paints started before this authoritative result.
     screen.skillEpoch={};
     if(!current()||!list?.enabled||!supported(list)||!canUse(active)||active.id!==agent){
       stale();return false;
     }
     const facts=list.intents.filter(x=>x.agent_id===agent&&x.selection?.id===id);
     const fact=facts[0],item=list.items.find(x=>x.id===id);
     const link=item?.bindings.find(b=>b.agent===agent);
     if(facts.length>1||fact&&!complete(fact)||!fact&&entry){
       stale();return false;
     }
     const replay=intent&&original===intent&&matches(intent,fact)&&unresolved(fact);
     const agrees=(sameReceipt(entry,fact)||replay)&&(!draft||
       item?.state==='reviewed'&&item.fingerprint===fingerprint&&item.revision===row.revision&&
       link?.mode==='manual'&&link.revision===revision&&
       (!intent||original===intent||!promptError(intent.body.prompt,list.prompt_bytes)));
     applyCatalog(screen,list);
     expected=fact;
     const ready=!!agrees&&current()&&(name!=='new'||decision(draft,fact,item,link,list.prompt_bytes).separate);
     if(!ready)stale();
     return ready;
   }catch(err){
     if(owns()&&!screen.client.isSessionLoss(err)){
       screen.skillEpoch={};screen.error=notice();
     }
     return false;
   }
 };
 await screen.command(async()=>{
  try{
   if((release||intent||opening)&&!current())return stale();
   if(opening){
     screen.skillArrival=opening;
     screen.h.open('agent-run/'+opening.run_id);
     return;
   }
   if(intent)draft.sending=true;
   if(release){
     const finished=await transition(screen,release,release.state==='prepared'?'close':'seen');
     if(!current()||finished?.state!==(release.state==='prepared'?'closed':'seen')||finished.operation_id!==release.operation_id||
        finished.generation!==release.generation||finished.agent_id!==release.agent_id||finished.run_id!==release.run_id||
        !sameSelection(release.selection,finished.selection))return stale();
     screen.skillEpoch={};
     applyCatalog(screen,{...screen.skills,intents:screen.skills.intents.map(v=>sameReceipt(v,release)?finished:v)});
     expected=finished;
     if(!unchanged())return stale();
     if(draft?.pending&&matches(draft.pending,release))draft.pending=null;
     if(!intent){await screen.enter(screen.h.route());return;}
   }
   if(intent){
     // Retyping a recovered preparation is a comparison until Personal
     // confirms the signature. A mismatch must leave the editor usable.
     if(!intent.retyping)draft.pending=intent;
     screen.h.render?.();
     const receipt=await prepare(screen,intent);
     if(!unchanged()||(intent.retyping?draft.pending:draft.pending!==intent))return stale();
     if(!unresolved(receipt)){
       await screen.enter?.(screen.h.route());
       if(!valid())return;
       if(draft.pending===intent&&(receipt||!supported(screen.skills)&&!screen.skillReadError))draft.pending=null;
       if(!receipt)screen.error=notice();
       return;
     }
     if(draft.generation!==localVersion)return stale();
     draft.pending=intent;
     intent.retyping=false;
     const token={version:1,generation:receipt.generation};
     const run=await post(screen,'runs',{...intent.body,intent:token});
     if(!unchanged()||draft.pending!==intent||!run?.id||receipt.run_id&&receipt.run_id!==run.id)return stale();
     draft.pending=null;
     if(draft.generation===intent.generation)draft.text='';
     screen.skillArrival={...receipt,run_id:run.id};
     screen.skillDoc=null;screen.h.open('agent-run/'+run.id);
     return;
   }
   let key=id;
   if(name!=='review'){
     const target=name==='import'?{folder}:{id,revision:name==='pause'?binding.revision:row.revision,...(['bind','pause'].includes(name)?{agent}:{})};
     const saved=await screen.client.call('/skills',{method:'POST',body:{operation_id:operationKey(),action:name,...target}});
     if(!valid())return;
     key=saved.id;
   }
   const doc=['review','import'].includes(name)?await screen.client.call('/skills/'+key):null;
   if(!valid())return;
   screen.skillDoc=doc;
   await screen.enter(screen.h.route());
  }catch(error){
   if(!valid()||screen.client.isSessionLoss(error))throw error;
   if((intent||release)&&error.status===409){
     await screen.enter(screen.h.route());
     if(!valid())return;
     screen.error=t('The saved request or access differs. Check the original text and status.','Сохранённый запрос или доступ отличаются. Сверьте исходный текст и состояние.');
     return;
   }
   if(error.status!==409||!row){
    screen.error=t('Could not confirm this action. Review the snapshot and access.','Не удалось подтвердить действие. Проверьте снимок и доступ.');
    return;
   }
   const latest=await readCatalog(screen);
   if(!valid())return;
   screen.skills.items=screen.skills.items.filter(item=>item.id!==id||latest.items.some(v=>v.id===id))
    .map(item=>item.id===id?latest.items.find(v=>v.id===id):item);
   screen.skillDoc=null;
   screen.error=t('The binding changed. Review its current state before trying again.','Привязка изменилась. Проверьте текущее состояние перед повтором.');
  }finally{if(intent)draft.sending=false;}
 },intent||release||opening?confirm:null);
 if(valid()&&(!intent||screen.error)){
  if(screen.error&&(intent||release)){
    const status=document.querySelector?.('[data-skill-recovery="'+id+'"]');
    if(status){focusRecovery(status);return;}
  }
  const focus=screen.error?document.querySelector?.('[role=alert]'):document.getElementById('skill-review');
  if(focus){focus.tabIndex=-1;focus.focus();}
 }
}
