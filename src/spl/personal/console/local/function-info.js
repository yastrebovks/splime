import {escapeText as e,operationKey,hasContent} from './client.js';
import {isRu} from './ui-copy.js';

const t=(en,ru)=>isRu()?ru:en;
const empty=()=>({summary:'',inputs:{},outputs:{},examples:[]});

export function preview(inspection){
  const proposal=inspection?.functions.find(f=>f.name===inspection.selected)?.preview;
  return proposal?`<p>${t('Suggested description','Предложенное описание')} · ${e(proposal.body.summary||'—')}</p>
    <p>${t('Save code only. Review the description on the version page.','Сохранится только код. Описание можно проверить на странице версии.')}</p>`:'';
}

// Python str.split() also separates U+001C..1F and does not strip U+FEFF.
const compact=value=>(value??'').split(/[\p{White_Space}\u001c-\u001f]+/u).filter(Boolean).join(' ');
const populated=ex=>compact(ex?.label)||compact(ex?.expected);
function projection(values){
 const ports=side=>Object.fromEntries(Object.entries(side||{}).map(([key,text])=>[key,compact(text)]).filter(([,v])=>v));
 return {summary:compact(values?.summary),inputs:ports(values?.inputs),outputs:ports(values?.outputs),
   examples:(values?.examples||[]).filter(populated).map(ex=>({label:compact(ex.label),expected:compact(ex.expected)}))};
}

export function fillEmpty(old,hints){
  const body=structuredClone(old||empty());
  if(!hints)return body;
  if(!compact(body.summary))body.summary=hints.summary;
  for(const side of ['inputs','outputs'])for(const [key,value] of Object.entries(hints[side])){
    if(!Object.hasOwn(body[side],key)||!compact(body[side][key]))body[side][key]=value;
  }
  if(!body.examples.some(populated))body.examples=structuredClone(hints.examples);
  return body;
}
function typeLabel(spec,depth=0){
  if(!spec||depth>5)return '…';
  if(spec.anyOf)return spec.anyOf.map(s=>typeLabel(s,depth+1)).join(' | ');
  if(spec.type==='array'&&spec.items)return 'array<'+typeLabel(spec.items,depth+1)+'>';
  return spec.type||t('unknown','неизвестно');
}
export function problem(info,draft,action){
  if(action==='withdraw')return;
  const v=draft||info.card||info.suggestion.body||empty();
  const fields=[['summary',v.summary,600,action==='approve']];
  for(const side of ['inputs','outputs'])for(const [k,val] of Object.entries(v[side]))fields.push([side+':'+k,val,240]);
  v.examples.forEach((x,i)=>{
    if(populated(x))for(const k of ['label','expected'])fields.push([k+':'+i,x[k]||'',160,true]);
  });
  for(const [key,raw,limit,required] of fields){
    const val=compact(raw);
    const name=caption(key);
    if((required&&!val)||(action==='approve'&&(required||val)&&!hasContent(val)))return {key,text:t('Complete the field','Заполните поле')+' «'+name+'»'};
    if(Array.from(val).length>limit)return {key,text:name+' · '+t('Character limit','Лимит символов')+' '+limit};
    if(/[\p{Cc}\p{Cf}\p{Cs}]/u.test(val))return {key,text:name+' · '+t('Remove invisible control characters','Уберите невидимые управляющие символы')};
  }
  const data=command(info,v,action).body;
  const record={...data,format:info.format,local_version_id:info.local_version_id,
    function_ref:info.function_ref,revision:info.revision+1,state:action==='save'?'draft':'approved',
    provenance:'owner_reviewed',visibility:'local',created_at:'0000-00-00T00:00:00.000000Z'};
  if(new TextEncoder().encode(JSON.stringify(record)).length>16384)
    return {text:t('Shorten the description to fit 16 KiB including metadata.','Сократите описание до 16 КиБ с учётом служебных данных.')};
}
function caption(key){
 const [name,detail]=key.split(':');
 if(name==='summary')return t('Purpose','Назначение');
 if(['label','expected'].includes(name))return (name==='label'?t('Example','Пример'):t('Expected result','Ожидаемый результат'))+' '+(Number(detail)+1);
 return (name==='inputs'?t('Input','Вход'):t('Output','Выход'))+' · '+detail;
}
function warning(code){
 const [name,reason]=code.split(':');
 const value=({empty:t('empty','пустое поле'),truncated:t('shortened','сокращено'),duplicate:t('duplicate','повтор'),unsupported:t('unsupported symbols','недопустимые символы')})[reason];
 if(name==='ambiguous_entrypoint')return t('Choose the entry point','Уточните точку входа');
 return (name==='summary'?caption(name):name)+' · '+(value||t('check port name','проверьте название порта'));
}
function comparison(saved,local){
 const fields=v=>Object.fromEntries([['summary',v?.summary],...['inputs','outputs'].flatMap(side=>
  Object.entries(v?.[side]||{}).map(([name,value])=>[side+':'+name,value])),
  ...(v?.examples||[]).flatMap((ex,i)=>['label','expected'].map(k=>[k+':'+i,ex?.[k]]))]);
 const a=fields(projection(saved)),b=fields(projection(local)),raw=fields(local);
 const display=value=>value?e(value):`<em>${t('Not filled','Не заполнено')}</em>`;
 const differences=[...new Set([...Object.keys(a),...Object.keys(b)])].filter(k=>a[k]!==b[k]).map(k=>
  `<p><b>${e(caption(k))}</b><br>${t('Saved','Сохранено')} · ${display(a[k])}<br>${t('Your edits after saving','Ваши правки после сохранения')} · ${display(b[k])}</p>`
 ).join('');
 const changed=Object.keys(raw).some(k=>(raw[k]||'')!==(b[k]||''));
 const hint=changed?`<p>${t('Saving collapses spaces and removes empty examples.','При сохранении лишние пробелы и пустые примеры убираются.')}</p>`:'';
 return (differences||t('The fields match after saving.','Значения полей совпадают после сохранения.'))+hint;
}
export function updateComparison(buffer,target){
  if(!buffer.conflict||buffer.readFailed)return;
  const view=target.closest?.('[aria-labelledby=info-title]')?.querySelector('[data-info-comparison]');
  // Replace only escaped presentation. Keep the active field, selection, IME
  // and the two decision buttons attached to their original DOM nodes.
  if(view)view.innerHTML=comparison(buffer.info.card,buffer.draft);
}
export function snapshot(info,draft){
  const {summary,inputs,outputs,examples}=draft||info.card||info.suggestion?.body||empty();
  return structuredClone({summary,inputs,outputs,examples});
}
export function editor(info,b){
  const {draft,conflict,invalid,pending,saving}=b;
  if(!info?.enabled)return '';
  const id=e(info.local_version_id);
  const body=draft||info.card||info.suggestion.body||empty();
  const button=(action,label,primary=false)=>`<button type="button" class="button ${primary?'primary':'secondary'}" data-python-action="info-${action}" data-python-id="${id}">${label}</button>`;
  const field=(label,value,key,size=240)=>`<label class="local-field">${e(label)}<input data-info="${e(key)}" ${invalid?.key===key?'aria-invalid="true" aria-describedby="info-error"':''} value="${e(value||'')}"></label>`;
  const ports=(side,keys,specs)=>keys.map(name=>{
    const spec=specs[name];
    const required=side==='inputs'&&info.inputs.required.includes(name);
    return field(name+' · '+typeLabel(spec)+(required?' *':''),body[side][name],side+':'+name);
  }).join('');
  const origin={declared:t('declared','объявлен'),inferred:t('inferred','выведен'),unknown:t('unknown','неизвестен')};
  return `<section class="local-section-stack" aria-labelledby="info-title">
    <h3 id="info-title">${t('Function description','Описание функции')}</h3>
    <p>${t('Search uses the name and approved description. Editing it can change future matches. Code approval is separate.','Поиск использует название и подтверждённое описание. Изменения повлияют на будущую выдачу. Код одобряется отдельно.')}</p>
    <p>${t('Revision','Редакция')} ${info.revision} · ${t('Approved description','Одобрено описание')} ${info.active||'—'}</p>
    ${info.edit_state==='withdrawn'&&info.card?.revision<info.revision?`<p role="status">${t('Withdrawn. Editing content from revision','Публикация снята. Для правки открыта редакция')} ${info.card.revision}</p>`:''}
    ${!info.visibility?`<p role="status">${b.committed?t('Saved. ','Редакция сохранена. '):''}${t('Checking visibility','Статус уточняется')} ${saving?'':button('read',t('Check visibility','Проверить видимость'))}</p>`:
    `<p>${t('Description in palette','Описание в палитре')} · ${info.visibility?.palette?t('yes','да'):t('no','нет')} · Task · ${info.visibility?.task?t('eligible for matching','участвует в подборе'):t('off','не участвует')}</p>`}
    ${info.visibility?.excluded?.some(code=>code!=='inactive')?`<p role="status">${t('Private fields excluded','Исключены закрытые поля')} · ${e(info.visibility.excluded.map(caption).join(', '))}</p>`:''}
    ${info.damaged?`<p role="alert">${t('Cannot read the description. Check it again.','Не удалось прочитать описание. Проверьте его заново.')}</p>`:''}
    ${conflict?`<div role="alert" aria-atomic="false" tabindex="-1" style="overflow-wrap:anywhere"><strong>${t('Another editor saved changes.','Описание изменилось в другой вкладке.')}</strong>
    ${b.readFailed?'':`<div data-info-comparison aria-live="off">${comparison(info.card,body)}</div>`}
    <p>${t('Edit below to merge changes, then choose which draft to keep.','Для объединения отредактируйте поля ниже и выберите, какой текст оставить.')}</p>
    <p>${t('Using the saved version replaces your edits without saving a new revision.','Сохранённая версия заменит ваши правки без записи новой редакции.')}</p>
    <div class="info-resolution">${b.readFailed?button('read',t('Reload to compare','Повторить чтение для сравнения')):button('local',t('Keep my edits','Оставить мои правки'))+button('saved',t('Use saved version','Взять сохранённую версию'))}</div></div>`:''}
    ${invalid||pending&&!saving?`<p role="alert" id="info-error" tabindex="-1">${e(invalid?.text||t('Save is unconfirmed. Retry the same operation.','Нет подтверждения. Повторите ту же операцию.'))}</p>`:''}
    ${field(t('Purpose','Назначение'),body.summary,'summary',600)}
    <div class="function-info-ports">
      <div><h4>${t('Inputs · * required','Входы · * обязательные')}</h4>${ports('inputs',info.input_order,info.inputs.properties)}</div>
      <div><h4>${t('Outputs','Выходы')} · ${origin[info.suggestion.origin]}</h4>${ports('outputs',Object.keys(info.outputs),info.outputs)}</div>
    </div>
    <details ${invalid?.key?.includes(':')?'open':''}><summary>${t('Local examples · excluded from search and models','Локальные примеры · вне поиска и запросов модели')}</summary>
      ${[0,1,2].map(i=>`<div class="function-info-ports">${field(t('Example','Пример')+' '+(i+1),body.examples[i]?.label,'label:'+i,160)}${field(t('Expected result','Ожидаемый результат'),body.examples[i]?.expected,'expected:'+i,160)}</div>`).join('')}
    </details>
    ${info.suggestion.warnings.length?`<p>${t('Check source documentation','Проверьте документацию в коде')} · ${e(info.suggestion.warnings.map(warning).join(', '))}</p>`:''}
    <div class="local-actions">
      ${conflict?'':pending?(saving?t('Saving…','Сохраняю…'):button('retry',t('Check the same save','Проверить сохранение'))):`
      ${info.recovery?button('recover',t('Restore as draft','Восстановить как черновик')):''}
      ${info.suggestion.body?button('suggest',t('Fill empty fields from code','Заполнить пустые поля из кода')):''}
      ${button('save',t('Save draft','Сохранить черновик'))}
      ${info.code_state==='approved'?button('approve',t('Approve for search','Подтвердить для поиска'),true):''}
      ${info.active?button('withdraw',t('Withdraw from search','Убрать из поиска')):''}
    `}
    </div></section>`;
}

export function edit(previous,target){
  const body=structuredClone(previous||empty());
  const key=target.dataset.info;
  const i=key.indexOf(':'),side=key.slice(0,i),name=key.slice(i+1);
  if(key==='summary')body.summary=target.value;
  else if(side==='inputs'||side==='outputs')body[side]={...body[side],[name]:target.value};
  else body.examples[Number(name)]={...body.examples[Number(name)],[side]:target.value};
  return body;
}

export function command(info,draft,action){
  const body={operation_id:operationKey(),format:info.format,function_ref:info.function_ref,expected_revision:info.revision,action};
  if(action==='withdraw')return body;
  const values=draft||info.card||info.suggestion.body||empty();
  body.body=projection(values);
  return body;
}
