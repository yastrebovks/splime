import {repeatKey,formKey,replayFiles} from './chat-drafts.js';
import {flowText as flow,stepFlow,stepTitle,showValue} from './process-flow.js';
import {icon} from '../icons.js';
import {ui} from './ui-copy.js';
import {fileRule,inputFailure,fieldSchema,valueControl,parseValue} from './process-inputs.js';
import {renderResults} from './result-renderer.js';
import {modelSelector,readLocalModels} from './model-selector.js';
import {HostCodeChoice} from './host-code.js';
import {escapeText as e,operationKey} from './client.js';
import {t,withDialogue} from './studio-messages.js';
import {recoveryCard,recoveryAction} from './task-recovery.js';

import {guidance,decisions} from './plan-controls.js';
import {language} from './chat-question.js';
const translate=c=>(ru,en)=>language(c).split('-')[0]==='ru'?ru:en;
import {decisionRows,parameterPanel,parameterPatch,sources} from './task-parameters.js';
const text=k=>e(t('solve.'+k));
const btn=(action,label,primary=false,key='')=>`<button type="button" class="button ${primary?'primary':'secondary'}" data-chat="solve-${action}" data-key="${e(key)}">${text(label)}</button>`;
export function taskContext(screen){
 const enabled=screen.agentMode==='model'&&(screen.backend==='remote'?screen.newDraft.remote_task_mode===true:screen.newDraft.task_mode!==false);
 const toggle=screen.agentMode==='model'?`<label class="solve-toggle"><input type="checkbox" name="task_mode" id="solve-mode" aria-describedby="solve-context" ${enabled?'checked':''}>${text('mode')}</label>`:'';
 const input=enabled?`<div class="solve-context" role="textbox" aria-readonly="true" tabindex="0" aria-label="${text('context')}">${text('standard')}</div>`:`<label>${ui('System prompt (optional)')}<textarea name="system_prompt" rows="3" placeholder="${ui('How should the model respond?')}">${e(screen.newDraft.system_prompt||'')}</textarea></label>`;
 return `<div class="solve-field">${toggle}<div id="solve-context">${input}${toggle?`<p>${text(enabled?(screen.backend==='remote'?'remote':'tools'):'off')}</p>`:''}</div></div>`;
}
function toolLabel(item){
 if(item.name!=='Private operation')return e(item.name);
 return text(item.kind==='text'||item.kind==='native'?'protectedModel':'protectedName');
}
function toolName(item){
 return toolLabel(item)+(Number.isSafeInteger(item.version)?' · v'+item.version:'');
}
function conditions(req,proposed=[]){
 if(!req)return '';
 const list=value=>Array.isArray(value)?value.join(' · '):value;
 const rows=['population','horizon','aggregation','exclusions','missing','split','group_rule'].filter((k,i,keys)=>list(req[k])&&keys.findIndex(a=>req[a]===req[k])===i);
 const columns=Object.entries(req.columns||{}).filter(([,cols])=>cols?.length);
 if(!rows.length&&!columns.length)return '';
 return `<div class="task-conditions"><strong>${text(proposed.length?'terms':'confirmedFact')}</strong><dl>${rows.map(k=>`<dt>${text('term_'+k)}${proposed.includes(k)?' · '+text('proposal'):''}</dt><dd>${e(list(req[k]))}</dd>`).join('')}</dl>
 ${columns.length?`<details><summary>${text('term_columns')}</summary>${columns.map(([id,cols])=>`<p>${e(cols.join(', '))}</p>`).join('')}</details>`:''}</div>`;
}
function expectedLabel(label){
 return ['integer','number','boolean','string'].includes(label)?text('type_'+label):e(label);
}
function stages(plan,prior,record={}){
 const before=prior?.plan;
 const removed=(before?.steps||[]).filter(old=>!plan.steps.some(step=>old.id===step.id));
 const titleChanged=before&&plan.title!==before.title;
 const title=before&&record.phase!=='review'?`<div class="solve-plan-title">${titleChanged?`<small>${text('previousTitle')} · ${e(before.title)}</small>`:''}
  <strong>${e(plan.title)}</strong></div>`:'';
 const rename=titleChanged&&record.title_only&&!record.validation_code;
 const confirmed=record.studio_revision&&plan.steps.every(s=>record.choices?.[s.id]);
 return title+conditions(plan.requirements,record.phase==='review'?record.policy?.proposed_terms:[])+(rename?`<p>${text(confirmed?'titleOnly':'sameTools')}</p>`:'')+`<ol class="plan-outline">${plan.steps.map((s,i)=>{
  const old=before?.steps.find(p=>p.id===s.id);
  const changed=before&&(record.edited_steps?.includes(s.id)??JSON.stringify(old)!==JSON.stringify(s));
  
  const previous=prior?.choices?.[s.id],selected=record.choices?.[s.id],suggestion=record.suggestions?.[s.id];
  const replacement=previous&&s.recommendation!==old?.recommendation&&s.recommendation!==previous.key;
  const tool=selected||previous;
  const showSuggestion=suggestion&&(!tool||replacement||!before&&tool.key!==s.recommendation);
  return `<li><span class="stage-index" aria-hidden="true">${i+1}</span><div class="stage-copy"><strong>${e(s.goal)}</strong>${changed?' · '+text('changed'):''}${s.expected&&s.expected!==s.goal?`<div class="stage-output">${text('resultOf')} · ${expectedLabel(s.expected)}</div>`:''}
    ${tool?`<div>${text(changed&&!selected?'earlierTool':'selectedTool')} · ${toolName(tool)}</div>`:''}
    ${!s.depends&&!s.recommendation&&!tool?`<small>${text('gap')}</small>`:''}
    ${showSuggestion?`<div>${text(replacement?'substitute':'suggestedTool')} · ${e(suggestion)}</div>`:''}
    ${record.studio_disabled?.includes(s.id)?`<div>${text('disabledByGuard')}</div>`:''}
    ${replacement?`<p>${text('chooseAfter')}</p>`:''}
    ${s.depends?.length?`<small>${text('previousSteps')} · ${s.depends.map(id=>plan.steps.findIndex(v=>v.id===id)+1).filter(Boolean).join(', ')}</small>`:''}
    ${s.role==='compare'&&s.capability==='options'&&record.policy?.thresholds?`<small>${text(record.policy.thresholds.origin==='owner'?'confirmedFact':'proposal')} · ${text('atRead')}</small>`:''}
    ${s.role==='compute'&&plan.requirements?.group_rule?`<small>${e(plan.requirements.group_rule)}</small>`:''}
    </div>${record.phase==='review'?`<button class="stage-edit" type="button" data-chat="solve-edit" data-step-id="${e(s.id)}" data-key="${e(plan.steps.filter(row=>row.goal===s.goal).length>1?(i+1)+'. '+s.goal+' · '+s.expected:s.goal)}" aria-label="${text('editStep')} ${i+1}" title="${text('editStep')} ${i+1}">${icon('edit')}</button>`:''}</li>`;
 }).join('')}</ol>${removed.map(row=>`<p>${text('stepRemoved')} · ${e(row.goal)}</p>`).join('')}`;
}
function warning(item,c){
 const tr=translate(c);
 switch(item.condition_issue){
  case 'sign':return tr('Знак числа не совпадает.','The sign of the number differs.');
  case 'boundary':return tr('Условия на границе различаются. Проверьте направление и включение границы.','Check the comparison and whether it includes the boundary value.');
  case 'unit':return tr('Единицы измерения различаются.','The units differ.');
  case 'quantity':return tr('Не все величины и их привязки подтверждены.','Some quantities or their subjects could not be confirmed.');
  default:return tr('Не удалось подтвердить совпадение условий.','Could not confirm matching conditions.');
 }
}
function option(item,first,task,c){
 const unsupported=c.task_guidance?.ports?.some(k=>!Object.hasOwn(item.outputs,k));
 if(unsupported)return `<div class="solve-option"><strong>${e(item.name)}</strong><p>${translate(c)('Нет нужного результата для следующего шага или всего процесса.','Missing an output required by the next step or the process.')}</p></div>`;
 const problems=item.issues||[],limits=item.allowance||{};
 const specifics=(item.verify||[]).filter(k=>['period','units','purpose'].includes(k));
 const label=({agent:'useAgent',function:'useFunction',process:'useProcess',text:'selectModel'})[item.kind]||'useTool';
 const details=`${item.selected_output?`<p>${text('wanted')} · ${e(item.selected_output)}</p>`:''}<p>${e(Object.keys(item.inputs).join(', ')||'—')} → ${e(Object.keys(item.outputs).join(', '))}</p>
  ${item.operations?`<p>${text('runsAlso')} (${item.steps}) · ${item.operations.map(e).join(' → ')}</p>`:''}
  ${item.extra_outputs?.length?`<p>${text('moreOutputs')} · ${e(item.extra_outputs.join(', '))}</p>`:''}
  ${['calls','tokens'].filter(k=>limits[k]!=null).map(k=>`<div>${text('limit'+k)} · ${e(limits[k])}</div>`).join('')}
  <p>${text('costUnknown')}</p>`;
 return `<div class="solve-option" data-render-key="option-${e(item.key)}"><div class="option-title">${icon('adapter')}<strong>${e(item.name)}</strong>${Number.isSafeInteger(item.version)?`<small>v${item.version}</small>`:''}</div>
 ${item.scope_conflict?`<p class="warning">${item.scope_conflict==='goal'?translate(c)('Есть противоречие с целью шага. Условия включения или исключения различаются. Можно уточнить запрос или создать новый инструмент.','This option conflicts with the step goal. Inclusion or exclusion differs. Refine the search or create a new tool.'):translate(c)('Есть противоречие с фильтром.','This option conflicts with the filter.')}</p>`:''}
 ${item.scope_uncertain?`<p class="warning">${warning(item,c)} ${translate(c)('Уточните запрос или создайте свой инструмент. Этот вариант необязателен.','Refine your search or create a tool. This option is optional.')}</p>`:''}
 ${item.match_reason?`<p>${item.match_reason==='summary'?translate(c)('По описанию','Matched by description'):translate(c)('По входам и выходам','Matched by inputs and outputs')}</p>`:''}
 ${problems.length?problems.map(i=>`<p>${text(i.kind==='parameterConflict'?'fixedInput':i.kind)} · ${e(i.port)}${i.expected?' ('+e(i.expected)+')':''}</p>`).join(''):item.available?(item.scope_conflict||item.scope_uncertain?'':
 `<p>${text(item.match==='partial'?'fitsPartial':'fits')}${specifics.length?' '+text('measure')+' '+specifics.map(text).join(', ')+'.':''}</p>`):text('permission')}

 ${item.effects?`<p>${text('effects')}</p>`:''}${item.loads_models?`<p>${text('modelCost')}</p>`:''}
 ${item.steps||item.match==='broader'?details:`<details><summary>${text('optionDetails')}</summary>${details}</details>`}
 ${item.available?sources(item,task):''}${item.available?btn('use',item.file_free?'useWithoutFiles':label,first&&!item.file_free&&!item.scope_conflict&&!item.scope_uncertain,item.key):''}</div>`;
}
function handoff(row,task){
 const ids=(row.depends||[]).map(id=>task.plan.steps.findIndex(x=>x.id===id)+1).filter(Boolean);
 const files=Object.values(row.bindings||{}).filter(x=>x.field).map(x=>task.files.find(f=>f.field===x.field)?.name).filter(Boolean);
 const args=[...new Set(files)].map(e);
 if(ids.length)args.push(text('previousSteps')+' · '+ids.join(', '));
 const prompt=row.bindings?.task?.value;
 const note=task.choices[row.id]?.kind==='text'&&typeof prompt==='string'&&prompt!==row.goal?
  `<details class="step-prompt"><summary>${text('instructionView')}</summary><p>${e(prompt)}</p></details>`:'';
 return (args.length?`<small>${args.join(' · ')}</small>`:'')+note;
}
function chosen(task){
 if(task.replacing)return '';
 return task.plan.steps.flatMap((r,i)=>!task.choices[r.id]?[]:`<div class="solve-choice"><span class="stage-index">${i+1}</span><span><strong>${e(r.goal)}</strong><small>${toolName(task.choices[r.id])}</small>${handoff(r,task)}${task.studio_disabled?.includes(r.id)?`<br><small>${text('disabledByGuard')}</small>`:''}</span>
 <button type="button" class="button secondary" data-chat="solve-reselect" data-key="${e(r.id)}" aria-label="${text('switchTool')} · ${e(r.goal)}">${text('switchTool')}</button></div>`).join('');
}
export function codeReview(screen){
 return new HostCodeChoice(screen.client,{...screen.h,
  function:id=>screen.current?.task_review?.id===id?screen.current.task_review:null,
  approved:async value=>taskAction(screen,'connect',{dataset:{key:value.id}})
 });
}
function models(c,screen){
 const id=screen.stepModel||c.model,profiles=screen.profiles||[],p=profiles.find(v=>v.id===id);
 const facts=[p?.quantization,p?.revision?.slice(0,10),p?.fit?.status].filter(Boolean).map(e);
 return `${modelSelector({profiles,task:'chat',value:id,consumer:'chat',returnTo:'chat/'+c.id,id:'solve-model',label:t('solve.executor')})}
 <details data-render-key="step-model-${e(c.id)}"><summary>${text('modelFacts')}</summary>
 <p>${[...facts,text(p?.qualification?.checks?.tools?.passed&&!p.qualification.stale?'verified':'unverified')].join(' · ')}</p>${btn('models','refresh')}</details>`;
}
function draft(c,screen){
 const item=c.task_review;
 if(!item)return '';
 if(item.definition)return `<h3>${e(item.name)}</h3><p>${e(c.task.draft?.description||'')}</p><details><summary>${text('agentDefinition')}</summary><pre>${e(JSON.stringify(item.definition,null,2))}</pre></details>${btn('approve_agent','approveAgent',true)}${btn('back','back')}`;
 return `<h3>${e(item.name)}</h3><p>${e(Object.keys(item.input_schema.properties).join(', '))} → ${e(item.output_schema?.type||'?')}</p>
 ${c.task.draft?.adapter==='table'?'<p>'+text('tableDraft')+'</p>':c.task.draft?.adapter==='export'?'<p>'+text('exportDraft')+'</p>':''}
 <details data-render-key="code-${e(item.id)}"><summary>${text('code')}</summary><pre tabindex="0">${e(item.source)}</pre>
 <p>${e(item.dependencies.join(', ')||t('solve.stdlib'))}</p>${screen.taskCode.panel(item)}</details>
 <a href="#function/${e(item.id)}">${text('library')}</a>${btn('back','back')}`;
}
// A search refresh changes task.revision, not the approved edition.
function notes(screen){
 const s=screen.client?.session;
 const scope=JSON.stringify([s?.installation_id,s?.generation,s?.owner_id]);
 if(screen.noteScope!==scope){screen.noteScope=scope;screen.stepNotes=new Map();}
 return screen.stepNotes;
}
function noteKey(c,step,field='feedback'){
 return JSON.stringify([c.id,c.task.id,c.task.edition,step,field]);
}
export function rememberNote(screen,field){
 const c=screen.current;
 if(!c?.task||!field?.dataset?.stepNote)return;
 const entries=notes(screen),key=noteKey(c,field.dataset.stepNote);
 let item=entries.get(key);
 if(!item||item.text!==field.value){
   item={text:field.value};
   entries.set(key,item);
 }
 item.range=[field.selectionStart,field.selectionEnd,field.selectionDirection];
 return item;
}
export function restoreNote(screen,field){
 if(!field?.dataset?.stepNote||!screen.current?.task||field===document.activeElement)return;
 const item=notes(screen).get(noteKey(screen.current,field.dataset.stepNote));
 if(!item)return;
 if(field.value!==item.text)field.value=item.text;
 if(item.range)field.setSelectionRange?.(...item.range);
}
function searchTools(screen,c,step,page){
 const tr=translate(c),entry=notes(screen).get(noteKey(c,step.id,'query'));
 const value=entry?.text??page.query??'',dirty=value!==(page.query??'');
 const nav=(direction,title)=>`<button type="button" class="button secondary" data-chat="solve-page" data-key="${direction}" data-proof="${e(page.proof)}">${title}</button>`;
 const controls=page.proof&&!page.stale?[
  page.offset?nav('previous',text('backPage')):'',
  page.has_more?nav('next',text('more')):'',
  page.query!=null?nav('auto',tr('К вариантам шага','Step suggestions')):''
 ].join(''):'';
 const mode=page.query==null?tr('Варианты шага','Step suggestions'):page.query||tr('Вся библиотека','All tools');
 const positions=page.count&&page.items.length?` · ${page.offset+1}–${page.offset+page.items.length} / ${page.count}`:'';
 return `<div data-search-tools data-render-key="search-${e(step.id)}">
  ${controls?`<p class="field-help">${e(mode)}${positions}</p><div data-navigation ${dirty?'hidden':''}>${controls}</div>`:''}
  <details data-render-key="solve-browse" class="choice-search" ${dirty||page.query!=null?'open':''}><summary>${text('browse')}</summary>
  <label>${text('search')}<input id="solve-query" data-step-query="${e(step.id)}" type="search" maxlength="160" value="${e(value)}"></label>
  <button type="button" class="button secondary" data-chat="solve-browse" data-key="">${dirty?tr('Найти с начала','Search from start'):text('search')}</button>
  <button type="button" class="button secondary" data-chat="solve-reset-query" ${dirty?'':'hidden'}>${tr('Сбросить правку','Discard edit')}</button>
  ${!page.stale&&page.proof?btn('refresh','refreshOptions'):''}</details></div>`;
}
function editQuery(screen,field){
 const c=screen.current,id=field.dataset.stepQuery,page=c.task.searches[id];
 const key=noteKey(c,id,'query'),entries=notes(screen),dirty=field.value!==(page.query??'');
 if(dirty||screen.taskBusy)entries.set(key,{text:field.value});
 else entries.delete(key);
 const root=field.closest('[data-search-tools]'),nav=root.querySelector('[data-navigation]');
 if(nav)nav.hidden=dirty;
 root.querySelector('[data-chat=solve-reset-query]').hidden=!dirty;
 root.querySelector('[data-chat=solve-browse]').textContent=dirty?translate(c)('Найти с начала','Search from start'):t('solve.search');
}
function selection(task,c,screen){
 const step=task.plan.steps.find(s=>task.replacing?s.id===task.replacing.id:!task.choices[s.id]),page=task.searches[step.id];
 const [first,...rest]=page.items,known=page.usable_count??page.count,replacing=task.replacing;
 const affected=replacing?.affected.map(id=>task.plan.steps.find(r=>r.id===id)?.goal||id);
 const tr=translate(c),index=task.plan.steps.indexOf(step)+1,ports=c.task_guidance?.ports||[];
 const wantText=ports.includes('text');
 const selectionTitle=`<div class="choice-intro">
  <span class="plan-step-label">${tr('Шаг ','Step ')}${index}${tr(' из ',' of ')}${task.plan.steps.length}</span>
  <h3 tabindex="-1" class="solve-stage" dir="auto">${e(step.goal)}</h3>
  ${step.expected&&step.expected!==step.goal?`<p>${text('resultOf')} · ${expectedLabel(step.expected)}</p>`:''}
 </div>`;
 const cloud=c.backend==='remote'&&(!screen.stepModel||screen.stepModel===c.model);
 const allowHelper=!ports.includes('result')&&c.backend==='local'&&(!task.files.length||step.depends?.length||Object.keys(step.bindings).length||step.role==='other')&&!Object.entries(step.bindings).some(([k,b])=>b.field||k!=='task'&&'value' in b);
 const select=!page.proof?'':c.backend==='remote'?`<label>${text('executor')}<select id="solve-model"><option value="${e(c.model)}">${e(c.provider_name||'API')} · ${e(c.model)}</option>${(screen.profiles||[]).filter(v=>v.kind==='chat'&&v.id!==c.model&&v.state==='ready').map(v=>`<option value="${e(v.id)}" ${v.id===screen.stepModel?'selected':''}>${e(v.display_name||v.title||v.id)}</option>`).join('')}</select></label>${cloud?`<p>${text('externalDraft')}</p>`:''}`:models(c,screen);
 const creation=`${known?`<p class="warning">${tr('При создании вы отклоните доступные варианты этого шага.','Creating a new tool declines the available options for this step.')}</p>`:''}${wantText?'':`<p>${text('newReview')}</p>${btn('create','createFn',!allowHelper&&!known,'function')}`}
  ${cloud?'':btn('create','createAgent',false,'agent')}`;
 const alternatives=page.proof&&(c.backend==='local'||c.allow_remote_tools)?`<details class="solve-create" data-proof="${e(page.proof)}" data-choice="${known?'decline':'new'}" data-render-key="make-${e(step.id)}" ${!known?'open':''}>
  <summary>${text(allowHelper?'createMethod':'buildInstead')}</summary>
  <div class="choice-model">${select}
   <label>${text(allowHelper?'instructionEdit':'feedback')}<textarea id="solve-feedback" data-step-note="${e(step.id)}"  rows="2" maxlength="2000">
${e(notes(screen).get(noteKey(c,step.id))?.text||'')}</textarea></label>
   ${allowHelper?`<p>${text('instructionHint')}</p>${step.bindings?.task?.value?`<details class="choice-extra"><summary>${tr('Текущая инструкция','Current instruction')}</summary><p class="flow-value">${e(step.bindings.task.value)}</p><button type="button" class="button secondary" data-chat="solve-keep-instruction" data-key="${e(step.id)}">${tr('Вставить в поле','Use this instruction')}</button></details>`:''}${btn('helper','selectModel',!known||wantText)}
   <details class="choice-extra"><summary>${text('buildInstead')}</summary>${creation}</details>`:creation}
  </div>
 </details>`:'';
 const search=searchTools(screen,c,step,page);
 return selectionTitle+`${replacing?`<p>${text('replacing')} · ${toolLabel(replacing.prior)}${affected.length?' · '+text('influence')+' — '+e(affected.join(', ')):''}</p>${btn('back','retain')}`:''}
 ${task.choice_issue?.[step.id]?`<p role="status">${e(task.choice_issue[step.id])} · ${text('reviewChoice')}</p>`:''}
 ${page.stale&&page.proof?`<div class="solve-stale" role="status"><p>${page.unavailable_choice?e(page.unavailable_choice)+' · '+text('choiceGone'):page.description_changed?translate(c)('Описание изменилось. Проверьте варианты ещё раз.','A description changed. Review the choices again.'):text('fresh')}</p>${btn('refresh','refreshOptions')}</div>`:''}
 ${page.page_changed?`<p role="status">${tr('Список изменился. Показаны актуальные совпадения.','The list changed. Showing current matches.')}</p>`:''}
 ${page.query===''?`<p class="field-help">${tr('Просмотр каталога не добавляет обязательных альтернатив.','Browsing alone does not add alternatives you must decline.')}</p>`:''}
 ${page.proof?(first?option(first,true,task,c):page.suppressed==='conflict'?`<div class="solve-option" role="status"><p class="warning">${tr('Есть противоречие с целью шага. Исключённые варианты не предложены. Можно уточнить запрос или создать новый инструмент.','Some options conflict with this step and were excluded. Refine your search or create a new tool.')}</p></div>`:`<p class="choice-empty">${page.offset&&page.count?tr('Вернитесь на предыдущую страницу.','Go back to the previous page.'):text(page.query!=null?'noMatches':'empty')}</p>`):(page.review_required?tr('Основания выбора изменились. Обновите список и заново проверьте прежние фильтры.','The choice criteria changed. Refresh the list and review the previous filters again.'):text('incomplete'))+btn('refresh','refreshOptions',true)}
 ${page.proof&&rest.length?`<details><summary>${text('other')} · ${rest.length}</summary>${rest.map(x=>option(x,false,task,c)).join('')}</details>`:''}
 ${page.proof&&page.remembered?.length?`<details><summary>${text('otherFound')}</summary>${page.remembered.map((x,i)=>option(x,!first?.available&&i===0,task,c)).join('')}</details>`:''}
 ${page.query!=null?search+alternatives:alternatives+search}`;
}
export function rememberSave(screen,target){
 if(target.id==='solve-query'){editQuery(screen,target);return true;}
 if(target.dataset?.solveInput&&target.closest?.('.solve-replay')){
  const task=screen.current.task;
  const key=repeatKey(task);
  if(screen.repeatDraft?.key!==key)screen.repeatDraft={key,values:{}};
  screen.repeatDraft.values[target.dataset.solveInput]=target.value;
  screen.drafts?.queue(formKey(task),JSON.stringify(screen.repeatDraft.values));
  return true;
 }
 const form=target.closest?.('.solve-save');
 if(!form)return false;
 const run=form.dataset.saveRun;
 if(screen.saveDraft?.run!==run)screen.saveDraft={run,values:{}};
 const key=target.id||target.dataset.solveContract||target.dataset.parameterLabel&&'label:'+target.dataset.parameterLabel||target.name+':'+target.value;
 screen.saveDraft.values[key]=target.type==='checkbox'?target.checked:target.value;
 screen.drafts?.queue('save-'+run,JSON.stringify(screen.saveDraft.values));
 if(target.name==='solve-output'){
  const empty=!form.querySelector('[name="solve-output"]:checked');
  form.querySelector('[data-chat="solve-save"]').disabled=empty;
  form.querySelector('[data-flow-required]').hidden=!empty;
 }
 if(target.dataset.solveContract)target.closest('fieldset').querySelector('details').hidden=target.value==='any';
 return true;
}
function requirementControls(task,form,values){
 if(!form.files.length)return '';
 const used=new Set(form.files.map(f=>f.id));
 const extra=task.files.filter(f=>!used.has(f.field));
 const fields=form.files.map(field=>{
  const file=task.files.find(f=>f.field===field.id);
  const id=e(field.id),name=file?.name||field.label,opts=file?.source?.options||{};
  const label=`<legend>${e(name)}</legend>`;
  if(field.rules.length)return `<fieldset class="solve-contract">${label}${field.rules.map(file_contract=>fileRule({file_contract})).join('')}</fieldset>`;
  const book=/\.xls[mx]$/i.test(name);
  if(!book&&!/\.(csv|tsv)$/i.test(name))return `<p>${e(name)} · ${text('fileInput')}</p>`;
  const any=(values[field.id]??field.contract?.mode)==='any';
  const sep=values['sep-'+field.id]??(opts.separator==='\t'?'tab':opts.separator);
  return `<fieldset class="solve-contract">${label}
   <label>${text('fieldsNeeded')}<select data-solve-contract="${id}"><option value="table">${text('keepHeader')}</option><option value="any" ${any?'selected':''}>${text('anyFile')}</option></select></label>
   <details ${any?'hidden':''}><summary>${text('fileHelp')}</summary><p>${text('ruleInfo')}</p>
   <label>${text('columnList')}<textarea rows="2" id="required-${id}">${e(values['required-'+field.id]??'')}</textarea></label>
   <label>${text('header')}<input type="number" id="row-${id}" min="1" step="1" value="${e(values['row-'+field.id]??(Number(opts.header_row||0)+1))}"></label>
   ${book?`<label>${text('sheet')}<input id="book-${id}" value="${e(values['book-'+field.id]??opts.sheet??file?.preview?.selected_sheet??'')}"></label>`:
     `<label>${text('delimiter')}<select id="sep-${id}"><option value="">${text('autoRead')}</option>${[',',';','tab','|'].map(v=>`<option ${sep===v?'selected':''}>${v}</option>`).join('')}</select></label>`}
   </details></fieldset>`;
 }).join('');
 return `<section class="solve-repeat-files"><h4>${text('repeatFiles')}</h4>${fields}${extra.map(f=>`<p>${e(f.name)} ${text('referenceOnly')}</p>`).join('')}</section>`;
}
function readRequirements(){
 return Object.fromEntries([...document.querySelectorAll('[data-solve-contract]')].map(el=>{
  const id=el.dataset.solveContract;
  if(el.value==='any')return [id,{mode:'any'}];
  const val=k=>document.getElementById(k+'-'+id)?.value;
  const columns=val('required').split(/\r?\n/).filter(x=>x.trim()),sep=val('sep'),sheet=val('book');
  return [id,{mode:'table',...(columns.length?{columns}:{}),options:{header_row:Number(val('row'))-1,...(sheet?{sheet}:{}),...(sep?{separator:sep==='tab'?'\t':sep}:{})}}];
 }));
}
function formConflict(screen,task){
 if(!screen.drafts?.hasError?.(formKey(task)))return '';
 return `<p role="alert">${translate(screen.current)('Черновик формы не сохранён. Проверьте изменения в другой вкладке и скопируйте свои правки перед обновлением.','Form draft not saved. Check the other tab and copy your changes before reloading.')}</p>`;
}
function savePanel(task,screen){
 const form=task.save_form;
 if(!form||form.run_id!==task.run_id)return `<p role="status">${text('staleSave')}</p>`;
 const values=screen.saveDraft?.run===form.run_id?screen.saveDraft.values:{};
 const rows=task.plan.steps;
 const constants=rows.flatMap(s=>Object.entries(s.bindings||{}).filter(([,b])=>'value' in b).map(([k,b])=>{
  const key=s.id+'.'+k;
  if(!form.parameters.includes(key)||!['number','boolean','string'].includes(typeof b.value))return '';
  const name=k==='task'?t('flow.instruction'):k.replaceAll('_',' ');
  return `<div class="flow-param" data-render-key="param-${e(key)}">
   <label class="flow-check"><input type="checkbox" name="solve-param" data-flow-field="${e(key)}" value="${e(key)}" ${values['solve-param:'+key]?'checked':''}><span>${stepTitle(rows,s.id)}<small>${e(name)}</small></span></label>
   <label class="flow-label">${text('paramLabel')}<input data-parameter-label="${e(key)}" maxlength="128" value="${e(values['label:'+key]??'')}" placeholder="${e(name)}"></label>
   <details><summary>${flow('more')}</summary><div class="flow-value">${showValue(b.value)}</div></details></div>`;
 })).filter(Boolean);
 const selected=id=>values['solve-output:'+id]!==false;
 const empty=form.outputs.length!==1&&!form.outputs.some(selected);
 const order=new Map(rows.map((row,i)=>[row.id,i]));
 const outputs=[...form.outputs].sort((a,b)=>(order.get(a)??rows.length)-(order.get(b)??rows.length)).map(id=>`<label class="flow-output flow-check" data-render-key="output-${e(id)}"><input name="solve-output" data-flow-output="${e(id)}" value="${e(id)}" type="checkbox" ${selected(id)?'checked':''}><span>${stepTitle(rows,id)}${task.choices[id]?.name&&task.choices[id].name!==rows.find(x=>x.id===id)?.goal?`<small>${e(task.choices[id].name)}</small>`:''}</span></label>`);
 return `<details ${screen.pendingTask?.action==='save'?'inert':''} class="solve-save flow-form" data-render-key="save-${e(form.run_id)}" data-save-run="${e(form.run_id)}"><summary>${icon('studio')}${text('save')}${icon('chevron')}</summary>
 <div class="flow-fields"><p class="flow-hint">${text(outputs.length===1?'saveOne':'saveHelp')}</p>
 ${formConflict(screen,task)}
 <label>${text('name')}<input ${screen.pendingTask?.action==='save'?'disabled':''} id="solve-name" maxlength="512" value="${e(values['solve-name']??task.plan.title)}"></label>
 ${requirementControls(task,form,values)}
 <fieldset class="flow-outputs"><legend>${text('outputs')}</legend>
 ${outputs.length===1?`<p class="flow-hint">${text('includedOutput')} · ${stepTitle(rows,form.outputs[0])}</p>`:`<p class="flow-hint">${flow('pick')}</p>`}
 ${outputs.length>1?`<div class="flow-tools"><button type="button" class="button secondary" data-chat="solve-final-only">${flow('lastOnly')}</button><button type="button" class="button secondary" data-chat="solve-select-all">${flow('all')}</button></div>`:''}
 ${outputs.length===1?`<input hidden type="checkbox" name="solve-output" value="${e(form.outputs[0])}" checked>`:outputs.join('')}<p role="alert" data-flow-required ${empty?'':'hidden'}>${flow('choose')}</p></fieldset>
 ${constants.length?`<fieldset class="flow-parameters"><legend>${text('parametersLater')}</legend><p class="flow-hint">${flow('fixed')}</p>${constants.join('')}</fieldset>`:''}
 <details class="flow-notes"><summary>${text('reviewNotes')}</summary>${(task.requests||[]).map(r=>`<p>${e(r.text)}</p>`).join('')}${stages(task.plan,null,task)}${Object.values(task.choices).map(x=>`<p>${toolName(x)}</p>`).join('')}</details>
 <p class="flow-hint">${text('refine')}</p>
 ${screen.saveDraft?.run===form.run_id&&screen.saveDraft.issue?`<p role="alert" tabindex="-1">${e(screen.saveDraft.issue)}</p>`:''}
 <button type="button" class="button primary" data-chat="solve-save" data-key="${e(form.run_id)}" ${empty?'disabled':''}>${text('confirmSave')}</button></div></details>`;
}
// Names can repeat when several stages share an operation. Keep the
// number of stages visible without duplicating long model identifiers.
export function replaySummary(steps){
 const counts=new Map();
 for(const name of steps)counts.set(name,(counts.get(name)||0)+1);
 return [...counts].map(([name,n])=>n>1?`${name} × ${n}`:name).join(', ');
}

function savedPanel(task,screen){
 const v=task.published,files=v.fields.filter(f=>f.type==='file');
 const attached=screen.attachments||[],key=repeatKey(task);
 const draft=screen.repeatDraft?.key===key?screen.repeatDraft.values:{};
 const controls=v.fields.filter(f=>'default' in f).map(f=>`<label>${e(f.label)}${valueControl(fieldSchema(f),f.default,`data-solve-input="${e(f.id)}"`,draft[f.id])}</label>`).join('');
 const assigned=replayFiles(task,attached);
 const uploading=screen.hasUploading?.(),missing=assigned.slots.size<files.length,extra=!!assigned.extra.length;
 const blocked=screen.taskBusy||missing||extra||uploading;
 const needsChoice=v.fields.some(f=>fieldSchema(f).type==='boolean'&&draft[f.id]==='');
 const remove=(file,i)=>`<button type="button" data-chat-remove-media="${e(file.media_ref)}" class="button secondary plan-remove" aria-label="${text('removeFile')} ${i+1} · ${e(file.name)}">${icon('close')}</button>`;
 const slots=files.map((f,i)=>{
  const prior=task.files.find(file=>file.field===f.id)?.name||f.label;
  const file=assigned.slots.get(f.id);
  return `<div class="flow-slot"><span>${files.length>1?(i+1)+'. ':''}${text('lastFile')} · ${e(prior)}</span>
    ${file?`<strong>${e(file.name)}</strong>${remove(file,i)}`:''}</div>${fileRule(f)}`;
 }).join('');
 const outputs=(v.outputs||[]).map(id=>`<li>${stepTitle(task.plan.steps,id)}</li>`).join('');
 const open=screen.preparedRun!==key&&((!files.length&&controls)||attached.length||screen.repeatDraft?.key===key);
 const modelsUsed=v.replay?.known?v.replay.model_steps:null;
 const note=uploading?text('finishUpload'):extra?flow('excess'):missing?(files.length===1?text('newInput'):flow('order')):files.length?text('reviewFiles'):controls?'':flow('noInput');
 return `<details ${screen.pendingTask?.action==='repeat'?'inert':''} class="solve-replay flow-form" data-render-key="replay-${e(task.id)}-${e(String(v.version))}-${e(task.run_id)}" ${open?'open':''}>
  <summary id="flow-repeat-title">
   <span class="plan-symbol">${icon('studio')}</span>
   <span class="run-name"><span>${flow('saved')} · v${e(v.version)}</span><strong>${e(v.name)}</strong></span>
   <span class="run-toggle"><span>${text('prepareReplay')}</span><span>${text('closeReplay')}</span>${icon('chevron')}</span>
  </summary>
  <div class="flow-fields">
   ${formConflict(screen,task)}
   ${needsChoice?`<p class="flow-hint" role="alert" id="repeat-choice">${translate(screen.current)('Выберите «Да» или «Нет» перед запуском.','Choose Yes or No before starting.')}</p>`:''}
   ${note?`<p class="run-note" id="repeat-help" role="${extra?'alert':'status'}">${note}</p>`:''}
   ${files.length?`<div class="flow-files">
    ${files.length>1?`<div class="flow-pair"><strong>${flow('files')}</strong><span role="status">${attached.length} / ${files.length}</span></div>`:''}
    ${slots}${missing?btn('files',attached.length?'addMore':files.length===1?'addFile':'openFile'):''}</div>`:''}
   ${assigned.extra.map((f,i)=>`<div class="flow-slot"><strong>${e(f.name)}</strong>${remove(f,files.length+i)}</div>`).join('')}
   ${controls?`<fieldset><legend>${flow('parameters')}</legend>${controls}</fieldset>`:''}
   ${modelsUsed||outputs?`<details class="run-config"><summary>${text('replayConfig')}</summary>
    ${modelsUsed?`<p>${modelsUsed.length?text('replayModelsList')+' · '+e(replaySummary(modelsUsed)):text('replayFunctions')}</p>`:''}
    ${outputs?`<h4>${text('resultsKept')} · ${v.outputs.length}</h4><ul>${outputs}</ul>`:''}</details>`:''}
   <button type="button" class="button primary" data-chat="solve-repeat" ${needsChoice?'aria-describedby="repeat-choice"':note?'aria-describedby="repeat-help"':''} ${blocked?'disabled':''}>${needsChoice?translate(screen.current)('Выбрать значение','Choose a value'):icon('play')+text('replayStart')}</button>
  </div>
 </details>`;
}
function processOptions(task,c,screen,studio){
 const v=task.published;
 const pin=v?(v.pinned?`<p>${text('pinned')}</p>`:`<div><p>${text('pinHint')}</p>${btn('pin','pin')}</div>`):'';
 const observer=v&&c.backend==='local'&&['saved','succeeded'].includes(task.phase)?`<details><summary>${text('observerHelp')}</summary>
   <p>${text('observerDesc')}</p>${v.observer?`<a href="#agent/${e(v.observer)}">${text('observerOpen')}</a>`:models(c,screen)+btn('observer','observerNew')}</details>`:'';
 const load=studio?`<div><p>${text('loadHint')}</p>${btn('studio','loadStudio')}</div>`:'';
 if(!pin&&!observer&&!load)return '';
 return `<details class="plan-options"><summary>${icon('settings')}${text('controls')}${icon('chevron')}</summary><div class="option-body">${load}${pin}${observer}</div></details>`;
}
function studioLink(run,c){
 return '#studio/process/'+run.process_id+'?run='+run.id+'&version='+run.version+'&chat='+c.id;
}
function summary(task,c,screen){
 const run=task.runs.at(-1),list=task.summary,done=list.filter(s=>s.end_confirmed).length;
 const view=screen.inlineResults,open=view?.id===run.id&&view.count===done;
 const names=Object.fromEntries(task.plan.steps.map(row=>[row.id,row.goal||task.choices[row.id]?.name]));
 const rows=list.map(s=>{
  const step=task.plan.steps.find(x=>x.id===s.id);
  const problem=['task_output_mismatch','task_output_unverified','task_result_shape'].includes(s.error_code)?e(s.error)+(s.comparison?' '+text('expectedValue')+' '+e(s.comparison.expected)+' · '+text('actualValue')+' '+e(s.comparison.actual):''):text('stepFailure');
  const queue=s.review_chat?`<a href="#chat/${e(s.review_chat)}">${text('reviewText')}</a>`:s.queue_chat?`<p role="status">${s.queue_memory?text('queueMemory'):''} <a class="button secondary" href="#chat/${e(s.queue_chat)}">${text('queueLink')}</a></p>`:'';
  return {...s,title:step?.goal||names[s.id],executor:task.choices[s.id]?.name==='Private operation'?t('solve.'+(['text','native'].includes(task.choices[s.id].kind)?'protectedModel':'protectedName')):task.choices[s.id]?.name,
   extras:queue+(s.error?`<p role="alert">${problem}</p>`:'')};
 });
 return `${stepFlow(rows,run.id)}${task.run_error?`<p role="alert">${text('stepFailure')}</p>`:''}
 <div class="flow-tools result-tools">${done?open?btn('hide','hideSteps'):btn('details','showSteps'):''}<a href="${e(studioLink(run,c))}">${icon('studio')}${text('seeStudio')}</a>${['saved','succeeded','failed','cancelled'].includes(task.phase)?btn('edit','changePlan'):''}</div>
 ${open?`<div class="solve-results">${renderResults({...view.data,entries:view.data.entries.map(r=>({...r,name:names[r.id]||r.name}))},{inline:true,idPrefix:'task-result'})}</div>
 ${view.data.offset?btn('details','previous',false,String(Math.max(0,view.data.offset-12))):''}${view.data.has_more?btn('details','next',false,String(view.data.offset+12)):''}`:''}`;
}
function attachment(f,editable){
 const sample=f.preview||{},table=/\.(csv|tsv|xlsx|xlsm)$/i.test(f.name);
 const key=e(f.field);
 const caption=e(f.name);
 if(!editable)return `<div class="solve-file">${caption}</div>`;
 const options=table?`<p>${text('sourceInfo')}</p>
 ${/\.xls[mx]$/i.test(f.name)?`<label>${text('sheet')}<input id="sheet-${key}" value="${e(sample.selected_sheet||'')}"></label>`:''}
 <label>${text('header')}<input type="number" id="header-${key}" value="1" min="1" step="1"></label>`:'';
 return `<details class="solve-file"><summary>${caption}</summary>
 <p>${sample.complete?text('complete'):text('unread')} ${sample.projection?text('preview')+' · '+e(String(sample.projection.rows_returned)):''}</p>
 ${(sample.issues||[]).map(i=>`<p>${e(i.message)}</p>`).join('')}
 ${f.source?`<p>${text('sourceSaved')} · ${e(f.source.name)} · v${e(f.source.revision)}</p>`:`<label>${text('sourceTitle')}<input id="source-${key}" value="${e(f.name.slice(0,240))}" maxlength="240"></label>${options}${btn('source','source',false,f.field)}`}</details>`;
}
function sourceOptions(key){
 const sheet=document.getElementById('sheet-'+key)?.value,header=document.getElementById('header-'+key)?.value;
 return {name:document.getElementById('source-'+key).value,field:key,options:{...(sheet?{sheet}:{}),...(header?{header_row:Number(header)-1}:{})}};
}
function limits(budget){
 if(!budget)return '';
 return `<div class="solve-limits"><span>${text('limitcalls')} · ${e(budget.calls)}</span>
  <span>${text('limittokens')} · ${e(budget.tokens)}</span>
  <span>${text('limitTime')} · ${e(budget.seconds)} ${text('secondsShort')}</span></div>`;
}
function budgetMessage(issue,task){
 const {resource,required,available,steps}=issue;
 if(resource==='calls'){
  const plural=new Intl.PluralRules(document.documentElement.lang||'en');
  const needed=({one:'needOne',few:'needFew'})[plural.select(required)]||'needMany';
  const left=plural.select(available)==='one'?'availableOne':'availableMany';
  const reserve=steps!=null&&steps!==required?' '+text('stepBudget').replace('{steps}',e(steps))+'.':'';
  return text(needed).replace('{n}',e(required))+', '+text(left).replace('{n}',e(available))+'.'+reserve;
 }
 if(resource==='tokens')return text('limittokens')+' · '+text('budgetError').replace('{required}',e(required)).replace('{available}',e(available));
 return text(task.process_id?'reviewFailure':'reviewInputs');
}
export function taskPanel(c,screen){
 return withDialogue(c,()=>taskContent(c,screen));
}
function pickStages(task,screen){
 const rows=task.plan.steps;
 if(task.phase!=='choose'||task.selection||Object.keys(task.choices).length||rows.length<2||!rows.every(s=>s.depends&&!Object.keys(s.bindings).length))return '';
 const tag=task.id+'-'+task.revision;
 if(screen.stagePick?.tag!==tag)screen.stagePick={tag,ids:rows.map(r=>r.id)};
 const ids=screen.stagePick.ids;
 const pending=rows.filter(r=>!ids.includes(r.id));
 const terms=task.conditions||[];
 return `<details class="pick-stages" data-render-key="pick-${e(tag)}" ${pending.length?'open':''}><summary class="param-open">${text('pick')}</summary>
 ${rows.map(r=>{
  const parent=rows.find(s=>ids.includes(s.id)&&s.depends.includes(r.id)&&(s.role!=='report'||s.depends.filter(k=>ids.includes(k)).length===1));
  const needed=parent?.goal||terms.find(p=>p.scope===r.id)?.label;
  return `<label><input type="checkbox" data-pick-stage="${e(r.id)}" ${ids.includes(r.id)?'checked':''} ${needed?'disabled':''}><span>${e(r.goal)}${needed?`<small>${text(parent?'requiresSource':'bound')} · ${e(needed)}</small>`:''}</span></label>`;
 }).join('')}
 <p role="status">${text('included')} · ${ids.length} &nbsp; ${text('later')} · ${e(pending.map(s=>s.goal).join(', ')||'—')}</p>
 ${pending.length&&ids.length?btn('subset','previewPart',true):''}</details>`;
}
function changeCard(task){
 const delta=task.last_change;
 if(!task.pending_review?.plan||!delta)return '';
 const rows=task.plan.steps,prior=task.history.at(-1)?.plan.steps||task.pending_review.plan.steps;
 const changed=rows.filter(r=>delta.added.includes(r.id)||delta.edited.includes(r.id));
 const removed=prior.filter(r=>delta.removed.includes(r.id));
 if(!changed.length&&!removed.length&&!delta.items.length)return '';
 if(task.undo?.length<=1)return '';
 return `<details><summary>${text('fromLast')}</summary>
 ${delta.items.map(p=>`<p>${e((p.after||p.before).label)} · ${p.before?e(p.before.value)+' → ':''}${p.after?e(p.after.value):text('removedTerm')}</p>`).join('')}
 ${changed.map(s=>`<p>${e(s.goal)} · ${e(s.expected)}${s.depends?.length?`<small>${text('basedOn')} · ${s.depends.map(k=>e(rows.find(r=>r.id===k)?.goal||'')).join(' · ')}</small>`:''}</p>`).join('')}
 ${rows.some(s=>!delta.affected.includes(s.id))?`<p>${text('keptResult')} · ${rows.filter(s=>!delta.affected.includes(s.id)).map(s=>e(s.goal)).join(' · ')}</p>`:''}
 ${removed.map(s=>`<p>${text('later')} · ${e(s.goal)}</p>`).join('')}</details>`;
}
function unresolved(task){
 const p=task.unresolved;
 if(p.reason==='input_constraint')return `<div class="solve-refusal" role="alert"><strong>${text('checkReplacement')}</strong>
  <p>${e(p.text)}</p><p>${text('attachedFiles')} · ${e(p.names.join(', '))}</p>
  <p>${text('replacementHint')}</p>${btn('withdraw','keepInput')}</div>`;
 if(p.reason==='split')return `<div class="solve-refusal" role="alert">${text('splitEdit')}<p>${e(p.remainder)}</p>${btn('edit','refine')}${btn('withdraw','withdraw')}</div>`;
 if(p.reason==='input_slot')return `<div class="input-choice"><h4>${text('inputSlot')}</h4>${p.remainder?`<p class="plan-latest">${e(p.remainder)}</p>`:''}
  ${p.items.map(item=>`<p>${e(item.name)}</p><div class="local-actions">${p.slots.map(slot=>`<button type="button" data-chat="solve-select_input" data-key="${e(slot.id)}" data-ref="${e(item.ref)}" class="button secondary">${e(slot.name)}${p.slots.filter(s=>s.name===slot.name).length>1?' · '+(p.slots.indexOf(slot)+1):''}</button>`).join('')}</div>`).join('')}
  ${btn('withdraw','keepInput')}</div>`;
 return `<div class="solve-refusal" role="alert">${p.reason==='target'&&p.options?.length?text('resolve')+' '+e(p.value)+'?':text(({previous:'previousValue',target:'needsTarget',operator:'unsupportedRule'})[p.reason]||'wrongNumber')}
 <div class="local-actions">${(p.options||[]).map(k=>`<button class="button secondary" type="button" data-chat="solve-resolve" data-key="${e(k)}">${e(task.conditions.find(v=>v.id===k)?.label||'')}</button>`).join('')}
 ${btn('edit','refine')}${btn('withdraw','withdraw')}</div></div>`;
}
function taskContent(c,screen){
 const task=c.task;
 if(task?.plan&&c.active&&task.phase==='planning')return `<section class="solve-panel" role="status">${text('pending')}</section>`;
 if(!task||c.active&&c.recovery?.reason!=='unknown')return '';
 if(task.unresolved&&task.phase!=='clarify')return `<section class="solve-panel plan-panel" data-review-anchor="${e(task.id)}-${task.revision}"><h3>${text('draftTitle')}</h3>${unresolved(task)}<details><summary>${text('fullPlan')}</summary>${stages(task.plan,task.history.at(-1),task)}</details></section>`;
 if(task.phase==='clarify'||c.recovery?.reason==='unknown')return recoveryCard(c,screen);
 const archive=task.archives?.length?`<details><summary>${text('archive')}</summary>${task.archives.map(a=>`<p>${e(a.plan?.title||a.goal)}</p>${a.runs.map(r=>`<a href="${e(studioLink(r,c))}">v${r.version} · ${e((r.files||[]).join(', '))}</a>`).join(' ')}`).join('')}</details>`:'';
 if(task.phase==='new')return archive?`<section class="solve-panel"><p>${text('isolated')}</p>${archive}</section>`:'';
 const {phase,plan,edition,history}=task,review=phase==='review';
 const withoutFiles=task.files?.length&&plan?.steps?.length===1&&!plan.steps[0].role&&
  !Object.hasOwn(plan.steps[0],'depends')&&!Object.keys(plan.steps[0].bindings||{}).length;
 const local=screen.studioIssue;
 const code=local?.id===task.id&&local.revision===task.revision?local.code:task.validation_code;
 const editable=['review','choose','ready','clarify','failed','succeeded','cancelled','saved'].includes(phase);
 const tr=translate(c),guide=c.task_guidance||{},repair=guidance(c,screen),problem=guide.issue;
 const conflict=code==='process_conflict'||problem?.kind==='stale';
 const blocked=conflict||!!problem||(review||phase==='ready')&&code==='task_studio_edit';
 const selectedTools=['choose','ready'].includes(phase)?chosen(task):'';
 const tools=()=>selectedTools?`<details class="plan-tools" ${phase==='ready'&&!repair&&!issue&&plan.steps.length<=2?'open':''}><summary>${text('assignment')} · ${Object.keys(task.choices).length}</summary>${selectedTools}</details>`:'';
 const inputs=(task.draft_files||task.files).map(f=>attachment(f,editable)).join('')+parameterPanel(task);
 const issue=blocked?null:task.launch_error;
 let content='';
 if(review){
  const recs=(task.recommendations||[]).map(v=>`<aside><strong>${text('proposal')}</strong> ${e(v.proposal)}<p>${e(v.reason)}</p>${btn('decline','dismiss',false,v.id)}</aside>`).join('');
  const pending=!!task.pending_review?.plan;
  const summary=pending?decisionRows(task):{count:0,html:''};
  const more=summary.count>3;
  const heading=pending?text('proposed'):task.selection?text('selectedPlan'):e(plan.title);
  const approve=blocked?'':btn('approve','consent',true);
  const rows=`<div class="decision-summary" role="status" aria-atomic="true">${summary.html}</div>`;
  const actions=btn('edit','reviewEdit')+(pending?btn('undo','undoOne')+(task.undo?.length>1?btn('discard','undoAll'):''):'');
  const body=`<details class="all-plan" ${pending?'':'open'}><summary>${text('fullPlan')} · ${plan.steps.length}</summary>${stages(plan,history.at(-1),task)}</details>`;
  content=`<div class="decision-block">
   <h4>${heading}</h4>
   ${!pending?body:more?`<details open><summary class="param-open">${text('reviewAll')} · ${summary.count}</summary>${rows}${approve}</details>`:summary.count?rows:''}
   <div class="decision-buttons">${more?'':approve}${actions}</div></div>
   ${changeCard(task)}${pending?body:''}${recs}${limits(task.studio_budgets)}`;
 }
 if(phase==='choose'&&!conflict){
  const manual=pickStages(task,screen)+selection(task,c,screen);
  content=repair+(repair&&!task.replacing?`<details class="plan-alternatives"><summary>${tr('Другие варианты','Other options')}</summary>${manual}</details>`:manual)+tools();
 }
 if(task.selection&&['choose','review','succeeded','saved'].includes(phase))content+=btn('restore_plan','fullBack');

 if(phase==='draft')content=draft(c,screen);
 if(phase==='ready'){
  const changes=task.changes;
  const restored=task.decisions?.at(-1);
  const receipt=restored?.action==='restore_helpers'&&restored.edition===edition?
   `<p class="plan-receipt">${tr('Восстановлены связи шагов','Step connections restored')} · ${e(restored.positions.join(', '))}</p>`:'';
  const fileNames=task.files.map(f=>f.name).filter(Boolean);
  const inputNames=fileNames.length?`<small>${tr('Файлы','Files')} · ${e(fileNames.join(', '))}</small>`:'';
  content=(conflict?'':repair)+receipt+`<h4>${e(plan.title)}</h4>`+inputNames;
  if(!blocked&&!issue)content+=tools();
  if(changes){
   const names=ids=>ids.filter(id=>!task.studio_disabled?.includes(id)).map(id=>plan.steps.find(s=>s.id===id)?.goal||'').join(', ');
   const changed=names(changes.changed),eligible=names(changes.eligible);
   if(changed)content+=`<p>${text('updated')} · ${e(changed)}</p>`;
   if(eligible)content+=`<p>${text('eligible')} · ${e(eligible)}</p>`;
  }
  if(!blocked)content+=(!issue&&task.validation_error?`<p role="alert">${text(task.process_id?'reviewFailure':'reviewInputs')}</p>`:issue?.resource?'':`<p class="plan-hint">${text('startHint')}</p>`+btn('run',withoutFiles?'runWithoutFiles':task.runs.length&&task.parameter_changes?.items?.length?'recalculate':'run',true));
  content+=limits(task.studio_budgets)+`<details><summary>${text('fullPlan')} · ${plan.steps.length}</summary>${stages(plan)}</details>`+(blocked||issue?tools():'');
 }
 if(blocked&&problem?.kind!=='model'&&(!repair||conflict||!guide.restore?.length)){
  const edit=conflict?'':`<a class="button secondary" href="#studio/process/${e(task.process_id)}">${text('openStudioDraft')}</a>`;
  content+=`<div class="solve-refusal" tabindex="-1" role="alert"><strong>${text(conflict?'draftConflict':'studioEdit')}</strong>
   <p>${text(conflict?'draftHint':'studioEditHint')}</p>${edit}${btn('studio','studio',conflict)}</div>`;
 }else if(issue){
  const unit=['calls','tokens'].includes(issue.resource)?issue.resource:null;
  const detail=issue.code==='process_launch_closed'?
   tr('Запрос закрыт до приёма. Для нового запуска нужно отдельное подтверждение.','Closed before acceptance. A new run needs separate confirmation.'):
   issue.code==='placement_consent_required'?
   tr('Для выбранной модели нужно разрешение на запуск. Проверьте её настройки.','Review execution permission for the selected model.'):
   issue.code==='preset_needs_setup'?tr('Выбранная модель недоступна. Проверьте настройки или выберите другую.','Set up the selected model or choose another.'):
   budgetMessage(issue,task);
  const link=task.process_id&&unit?`<a class="button primary" href="#studio/process/${e(task.process_id)}?chat=${e(c.id)}&amp;limit=${unit}">${text('changeLimit')}</a>`:'';
  content+=`<div class="solve-refusal" tabindex="-1" role="alert"><strong>${text(unit==='calls'?'budgetShort':'notStarted')}</strong><p>${detail}</p>${link}${issue.code==='process_launch_closed'&&phase==='ready'?btn('resume','verifyClosed'):''}</div>`;
 }
 if(phase==='starting')content=`<p>${text('unknownLaunch')}</p>`+btn('resume',task.launch_protocol===3?'settleLaunch':'resume',true)+
  (task.launch_protocol===2?btn('close_launch','closeLaunch'):'');
 if(task.summary?.length&&phase!=='starting'&&!issue)content+=summary(task,c,screen);
 if(phase==='paused')content+=`<div class="pause-review"><p>${text('reviewPause')}</p>${btn('continue','proceed',true)}${btn('cancel','stop')}</div>`;
 if(phase==='failed'||phase==='recovery_required')content+=btn('retry','retry',true);
 if(phase==='succeeded'&&!task.published)content+=savePanel(task,screen);
 if(['saved','succeeded','failed','cancelled'].includes(phase)&&task.published)content+=savedPanel(task,screen);
 const priorRuns=task.runs?.length>1||task.runs?.length&&(!task.summary?.length||issue||phase==='starting')?`<details><summary>${text('allRuns')}</summary>${task.runs.map((r,i)=>`<p><a href="${e(studioLink(r,c))}">${i+1} · v${r.version} · ${e((r.files||[]).join(', '))}</a></p>`).join('')}</details>`:'';
 const observed=task.observations?.length?task.runs?.find(r=>r.id===task.observations[0].run):null;
 const previous=history.length?`<details><summary>${text('history')}</summary>${history.map(h=>`<strong>${e(h.plan.title)} · ${h.edition}</strong>${stages(h.plan,null,{...h,phase:'history'})}`).join('')}</details>`:'';
 const focusPlan=['choose','ready','draft'].includes(phase);
 const stopping=screen.pendingTask?.stopRequested;
 const title=stopping?tr('Запрошена остановка…','Stop requested…'):screen.taskBusy?text('waiting'):review?text('reviewTitle'):blocked?tr('Нужна проверка','Review required'):text(issue?'notStarted':phase==='choose'?'chooseTitle':phase);
 const version=(review||focusPlan)&&edition?`<small>${tr('План','Plan')} №${e(edition)}</small>`:'';
 const last=c.messages?.at(-1)?.task_control;
 const hint=last&&last.edition===edition&&last.phase===phase&&last.kind!=='status'&&!last.mismatch&&!blocked?
  review?tr('Проверьте изменения и согласуйте план кнопкой ниже. Запуск будет отдельным действием.','Review and approve the plan below. Starting it is a separate action.'):
  phase==='ready'?tr('План не изменён. Подтвердите запуск кнопкой ниже.','Plan unchanged. Use the run button to start.'):
  phase==='choose'?tr('План не изменён. Завершите выбор исполнителя.','Plan unchanged. Finish selecting a tool.'):'':'';
 const finished=['succeeded','saved','failed','cancelled'].includes(phase);
 const studio=!blocked&&task.process_id&&(finished||review||phase==='ready');
 const files=(focusPlan||finished)&&inputs?`<details class="plan-files"><summary>${icon('library')}${tr('Данные и параметры','Inputs and settings')}${icon('chevron')}</summary>${inputs}</details>`:'';
 const finalResult=task.summary?.length&&(phase==='succeeded'||phase==='saved');
 const actions=[];
 if(editable&&!review&&!(finished&&task.summary?.length&&!issue))actions.push(btn('edit',phase==='clarify'?'clarifyAction':'changePlan'));
 if((!screen.taskBusy||screen.pendingTask?.action==='run'&&!stopping)&&['review','ready','choose','running'].includes(phase)&&!(review&&task.pending_review?.plan))
  actions.push(btn('cancel',['running','paused'].includes(phase)?'stop':'taskEnd'));
 if(studio&&(!finished||issue))actions.push(btn('studio',issue?'checkDraft':'loadStudio'));
 const options=finished?processOptions(task,c,screen,studio&&!issue):'';
 const log=decisions(task,c,priorRuns+previous+archive);
 const restart=editable?`<details class="solve-more"><summary>${icon('plus')}${text('newTask')}</summary><div class="option-body"><p>${text('isolated')}</p>${btn('new','new')}</div></details>`:'';
 const footer=files+options+log+restart;
 const cue=hint||(!blocked&&!issue&&!screen.taskBusy?(review?text('reviewHelp'):phase==='choose'&&!repair?text('choiceHelp'):phase==='draft'?text('draftHelp'):''):'');
 const status=finalResult&&!screen.taskBusy&&!issue?text('succeeded'):title;
 return `<section class="solve-panel plan-panel task-journey${task.summary?.length?' flow-panel':''}" data-phase="${e(phase)}" ${review||focusPlan||blocked||issue||task.turn_answer?`data-review-anchor="${e(task.id)}-${task.revision}"`:''} aria-label="${text('task')}" data-render-key="solve-${task.id}-${task.revision}" aria-busy="${!!screen.taskBusy}" ${screen.pendingTask?.action==='run'?'data-launch-pending':''}>
 <h3 role="status" tabindex="-1"><span>${status}</span>${version}</h3>
 ${cue?`<p class="plan-hint">${cue}</p>`:''}
 ${withoutFiles?`<p class="solve-refusal" role="note">${text('referenceOnly')}</p>`:''}
 ${task.turn_answer?`<p class="decision-answer" role="status">${e(task.turn_answer)}${observed?` <a href="${e(studioLink(observed,c))}">${text('inspectRun')}</a>`:''}</p>`:''}
 ${task.edit_notice&&task.edit_notice!=='answered'?`<p class="plan-latest" role="status">${task.edit_notice==='equivalent'?text('equivalent').replace('{n}',e(task.notice_rule.minimum)):text('unchanged')}</p>`:''}${task.pending_review?.published?.pinned?`<small>${text('pinnedBefore')}</small>`:''}
 ${focusPlan||finished?'':inputs}
 <div class="solve-actions">${content}${actions.length?`<div class="plan-command-row">${actions.join('')}</div>`:''}</div>
 ${footer?`<div class="plan-footer">${footer}</div>`:''}</section>`;
}
async function stopLaunch(screen,ticket){
 const {chat,task,revision,operation,owner}=ticket;
 const current=()=>screen.pendingTask===ticket&&screen.h.owns(owner)&&screen.current?.id===chat&&screen.current.task?.id===task;
 try{
  const next=await screen.client.call('/chats/'+chat+'/task',{method:'POST',body:{
   operation_id:operationKey(),task_id:task,revision,action:'cancel',cancel_for:operation}});
  if(current()){screen.current=next;screen.schedule();}
 }catch(err){
  if(current()&&!screen.client.isSessionLoss(err)){
   ticket.stopError=translate(screen.current)('Остановка не подтверждена. Проверьте состояние запуска.','Stop unconfirmed. Check the run status.');
   screen.error=ticket.stopError;
  }
 }finally{if(current())screen.h.render();}
}
export async function taskAction(screen,action,target){
 if(screen.taskBusy){
  const ticket=screen.pendingTask;
  if(action==='cancel'&&ticket?.action==='run'&&!ticket.stopRequested&&ticket.task===screen.current?.task?.id){
   ticket.stopRequested=true;screen.h.render();
   ticket.stopped=stopLaunch(screen,ticket);await ticket.stopped;
  }
  return;
 }
 if(action==='jump'){
  const head=document.querySelector('#chat-transcript .flow-list [aria-current="step"] .flow-head');
  if(head){head.focus({preventScroll:true});head.scrollIntoView({block:'center'});}
  return;
 }
 if(action==='manual'){
  await taskAction(screen,'withdraw',target);
  const details=document.querySelector('.param-open')?.closest('details');
  if(details){details.open=true;details.querySelector('[data-edit-param]')?.focus();}
  return;
 }
 if(['replan','replace_input','model-menu','other-menu'].includes(action)||action.startsWith('retry-'))return recoveryAction(screen,action);
 const c=screen.current,owner=screen.h.owner(),revision=c.task.revision;
 if(action==='dismiss_tip'){screen.planTip=null;screen.h.render();screen.focusComposer();return;}
 if(action==='edit'&&c.task.phase!=='paused'){
  screen.planTip=c.task.id+'-'+revision;
  screen.h.render();screen.focusComposer();
  const input=document.getElementById('chat-message');
  if(!input)return;
  input.placeholder=t('solve.refineHint',c.dialogue?.response_language);
  if(target.dataset.key){
   const prefix=target.dataset.key+' — ';
   const draft=screen.editPrefix&&input.value.startsWith(screen.editPrefix)?input.value.slice(screen.editPrefix.length):input.value;
   input.value=prefix+draft;
   screen.editPrefix=prefix;
   screen.editStep=target.dataset.stepId?{id:target.dataset.stepId,edition:c.task.edition}:null;
   input.dispatchEvent(new Event('input',{bubbles:true}));
  }
  return;
 }
 if(action==='keep-instruction'){
  const step=c.task.plan.steps.find(s=>s.id===target.dataset.key);
  const value=step?.bindings?.task?.value,input=document.getElementById('solve-feedback');
  if(input&&typeof value==='string'){
   input.value=value;input.dispatchEvent(new Event('input',{bubbles:true}));input.focus();
  }
  return;
 }
 if(action==='hide'){
  screen.inlineResults=null;screen.h.render();
  document.querySelector('[data-chat="solve-details"]')?.focus();
  return;
 }
 if(action==='files'){document.getElementById('chat-attachment').click();return;}
 if(action==='final-only'||action==='select-all'){
  const inputs=[...target.closest('.solve-save').querySelectorAll('[name="solve-output"]')];
  for(const input of inputs){
   input.checked=action==='select-all'||input===inputs.at(-1);
   rememberSave(screen,input);
  }
  return;
 }
 const checked=name=>Array.from(document.querySelectorAll('[name="solve-'+name+'"]:checked'),el=>el.value);
 const labels=()=>Object.fromEntries(Array.from(document.querySelectorAll('[data-parameter-label]'))
  .filter(el=>el.value.trim()&&checked('param').includes(el.dataset.parameterLabel))
  .map(el=>[el.dataset.parameterLabel,el.value.trim()]));
 const parameters={};
 if(action==='repeat'){
  const selected=replayFiles(c.task,screen.attachments);
  if(screen.hasUploading?.()||selected.extra.length||selected.slots.size!==selected.fields.length){
   screen.error=text('checkRepeat');screen.h.render();return;
  }
 }
 if(action==='repeat')for(const el of document.querySelectorAll('[data-solve-input]')){
  const id=el.dataset.solveInput,f=c.task.published.fields.find(f=>f.id===id);
  try{
   const schema=fieldSchema(f);
   if(!el.value.trim()&&['integer','number'].includes(schema.type))throw Error(translate(c)('Укажите число для повтора.','Enter a number for this run.'));
   if(schema.type==='boolean'&&el.value===''){el.focus();return;}
   parameters[id]=parseValue(el.value,schema);
  }
  catch(err){screen.error=f.label+' · '+err.message;screen.h.render();el.focus();return;}
 }
 const key=target.dataset.key;
 const step=c.task.plan?.steps.find(s=>c.task.replacing?s.id===c.task.replacing.id:!c.task.choices?.[s.id]);
 const page=step&&c.task.searches?.[step.id];
 const queryKey=step&&page&&noteKey(c,step.id,'query');
 const queryEntry=queryKey&&notes(screen).get(queryKey);
 const navigation=action==='page';
 if(action==='reset-query'){
  const input=document.getElementById('solve-query');
  input.value=page.query??'';
  editQuery(screen,input);
  input.focus();
  return;
 }
 if(navigation){
  if(!page?.proof||page.proof!==target.dataset.proof||page.stale||queryEntry&&queryEntry.text!==(page.query??''))return;
  action='browse';
 }
 const field=document.getElementById('solve-feedback');
 const note=field?.value||'';
 const feedback=note.trim()?note:'';
 const submitted=step&&page&&rememberNote(screen,field);
 const keyNote=submitted&&noteKey(c,step.id);
 const entries=screen.stepNotes;
 const model=screen.stepModel||c.model;
 let patch;
 const choice=action==='create'&&target.closest('.solve-create')?.dataset;
 if(action==='create'&&(!page?.proof||choice?.proof!==page.proof))return;
 if(action==='restore_helpers')patch={proof:c.task_guidance?.proof};
 if(action==='select_input')patch={field:key,ref:target.dataset.ref};
 if(action==='resolve')patch={parameter:key};
 if(action==='subset'){
  const ids=screen.stagePick.ids;
  patch={steps:Object.fromEntries(c.task.plan.steps.filter(r=>ids.includes(r.id)).map(r=>[r.id,r.depends.filter(id=>ids.includes(id))]))};
 }
 if(action==='parameter'){
  patch=parameterPatch(c.task,key,target);
  if(!patch)return;
 }
 if(action==='use'){
  patch={sources:{}};
  for(const select of target.closest('.solve-option').querySelectorAll('[data-source-port]')){
   if(!select.reportValidity())return;
   if(select.value)patch.sources[select.dataset.sourcePort]=JSON.parse(select.value);
  }
 }
 const extra=patch|| (action==='source'?sourceOptions(key):action==='save'?{run_id:key,name:document.getElementById('solve-name').value,outputs:checked('output'),parameters:checked('param'),parameter_labels:labels(),file_requirements:readRequirements()}:
  action==='repeat'?{process_version:c.task.published.version,file_inputs:Object.fromEntries([...replayFiles(c.task,screen.attachments).slots].map(([id,file])=>[id,file.media_ref])),parameters}:action==='browse'?(navigation?{navigation:key,proof:page.proof}:{query:document.getElementById('solve-query').value,offset:0}):
  ['switch','observer'].includes(action)?{model,model_revision:screen.profiles.find(p=>p.id===model)?.revision}:
  ['create','helper'].includes(action)?{kind:key,...(action==='create'?{proof:choice.proof,decline_reuse:choice.choice==='decline'}:{}),feedback,...(action==='helper'?{instruction_mode:feedback?'replace':'stage'}:{}),model,model_revision:c.backend==='remote'&&model===c.model?undefined:screen.profiles.find(p=>p.id===model)?.revision}
  :action==='connect'?{entity:key}:action==='approve_agent'?{definition_digest:c.task_review.definition_digest}:{});
 if(action==='models'){const data=await readLocalModels(screen.client);if(screen.h.owns(owner)){screen.profiles=data.profiles;screen.h.render();}return;}
 // Apply both the direct acknowledgement and a recovered response identically.
 const applyResult=(next,accepted)=>{
  if(accepted&&action==='browse'&&entries.get(queryKey)===queryEntry)entries.delete(queryKey);
  if(accepted&&submitted&&['helper','create'].includes(action)&&entries.get(keyNote)===submitted)entries.delete(keyNote);
  if(!screen.h.owns(owner)||screen.current?.id!==c.id||screen.current.task?.id!==c.task.id)return;
  if(['choose','review','ready','draft'].includes(next.task?.phase))screen.revealRequest={id:c.id,revision};
  const draft=screen.repeatDraft;
  screen.current=next;
  if(!accepted&&action==='repeat'&&draft&&c.task.id===next.task?.id&&c.task.published?.version===next.task.published?.version){
   screen.repeatDraft={key:repeatKey(next.task),values:draft.values};
  }
  if(accepted&&['save','repeat'].includes(action))screen.drafts?.queue(formKey(c.task),'',c.id);
  if(accepted&&action==='save'){
   screen.saveDraft=null;
   if(next.task?.published)screen.preparedRun=repeatKey(next.task);
  }
  if(accepted&&action==='repeat'){screen.repeatDraft=null;screen.attachments=[];screen.drafts.snapshot();}
  screen.schedule();
 };
 const operation=operationKey();
 const ticket={action,owner,operation,revision,chat:c.id,task:c.task.id};
 screen.pendingTask=ticket;screen.taskBusy=true;screen.error='';screen.h.render();
 try{
  if(action==='details'){
   const id=c.task.run_id,count=c.task.summary.filter(s=>s.end_confirmed).length;
   const data=await screen.client.call('/process-runs/'+id+'/presentation?offset='+Number(key||0)+'&limit=12');
   if(screen.h.owns(owner)&&screen.current?.id===c.id)screen.inlineResults={id,count,data};
   return;
  }
  const next=await screen.client.call('/chats/'+c.id+'/task',{method:'POST',body:{operation_id:operation,revision,action,key,task_id:c.task.id,base:c.task.accepted,edition:c.task.edition,...extra}});
  if(!ticket.stopRequested)applyResult(next,true);
 }catch(err){
  if(ticket.stopRequested)return;
  if(screen.h.owns(owner)&&!screen.client.isSessionLoss(err)){
   const lookup=id=>t(id,c.dialogue?.response_language);
   const issue=['task_revision_changed','task_save_stale','process_conflict'].includes(err.code)?lookup('solve.staleSave'):
    err.code==='task_output_required'?translate(c)('Этот инструмент не даёт нужный результат. Выберите другого исполнителя.','This tool lacks a required output. Choose another tool.'):
    err.code==='task_text_storage'?lookup('solve.textStorage'):
    err.code==='task_parameter_conflict'?lookup('solve.parameterConflict'):err.code==='task_operation_incompatible'?lookup(action==='helper'?'solve.reviewInputs':'solve.choiceGone'):
    err.code==='task_search_stale'?lookup('solve.searchStale'):
    err.code==='task_decline_required'?lookup('solve.declineRequired'):
    action==='save'&&err.code==='process_columns_missing'&&err.details?.columns?
     `${err.details.filename} — ${lookup('solve.missingColumns')} · ${err.details.columns.join(', ')}. ${lookup('solve.saveColumns')}`:
    err.code==='task_studio_fields'?lookup('solve.studioFields'):
    err.code==='task_save_fields'?lookup('solve.checkSave'):
    err.code==='task_repeat_files'?lookup('solve.checkRepeat'):
    err.code==='process_file_contract'?[(err.details?.filename||''),lookup('solve.checkFileRules')].filter(Boolean).join(' · '):
    inputFailure(err)||lookup('solve.incomplete');
   if(err.code==='task_revision_changed'||err.code==='process_conflict'&&['use','helper','create','restore_helpers'].includes(action)){
    const fresh=await screen.client.call('/chats/'+c.id);
    applyResult(fresh,false);if(screen.h.owns(owner)&&screen.current?.id===c.id)screen.error=issue;
   }else if(action==='parameter'){
    const form=target.closest('.term-editor'),field=form?.querySelector('[data-edit-param]');
    if(field){
     form.querySelector('.param-error').textContent=issue;
     field.setAttribute('aria-invalid','true');
     field.focus();
    }else screen.error=issue;
   }else if(['run','approve'].includes(action)&&['process_conflict','task_studio_edit'].includes(err.code)){
    screen.studioIssue={id:c.task.id,revision,code:err.code};
   }else if(action==='save'){
    screen.saveDraft={run:key,values:screen.saveDraft?.run===key?screen.saveDraft.values:{},issue};
   }else screen.error=issue;
   if(action!=='details'&&!err.status&&screen.current?.id===c.id){
    const latest=await screen.client.call('/chats/'+c.id);
    const accepted=!!latest.task?.receipts?.[operation];
    applyResult(latest,accepted);
    if(accepted&&screen.h.owns(owner)&&screen.current?.id===c.id)screen.error='';
   }
  }
 }finally{
  if(ticket.stopped){
   await ticket.stopped;
   if(screen.h.owns(owner)&&screen.current?.id===c.id&&screen.current.task?.id===ticket.task){
    try{
     const latest=await screen.client.call('/chats/'+c.id);
     if(screen.pendingTask===ticket&&screen.h.owns(owner)&&screen.current?.id===c.id&&screen.current.task?.id===ticket.task){
      screen.current=latest;screen.schedule();screen.error=ticket.stopError||'';
     }
    }catch(err){if(screen.h.owns(owner)&&!screen.client.isSessionLoss(err))screen.error=translate(c)('Проверьте состояние запуска.','Check the run status.');}
   }
  }
  if(screen.pendingTask===ticket){screen.pendingTask=null;screen.taskBusy=false;}
  if(screen.h.owns(owner)){screen.h.render();if(action==='edit')screen.focusComposer();
  else if(screen.current?.id===c.id&&screen.studioIssue?.id===c.task.id&&screen.studioIssue.revision===screen.current.task.revision){
   document.querySelector('.solve-refusal')?.focus();
  }else if(action==='save'&&screen.current?.id===c.id&&screen.saveDraft?.issue){
   document.querySelector('.solve-save [role=alert]:not([hidden])')?.focus();
  }else if(action==='details'&&screen.current?.id===c.id&&screen.inlineResults?.id===c.task.runs.at(-1)?.id){
   const bar=document.querySelector('.task-journey .result-tools');
   bar?.querySelector('[data-chat="solve-hide"]')?.focus({preventScroll:true});
   bar?.scrollIntoView({block:'start'});
  }else if(action!=='details'&&screen.current?.id===c.id&&screen.current.task.revision!==revision){
   const focusKey=c.task.replacing?.id;
   const changed=focusKey&&[...document.querySelectorAll('[data-chat="solve-reselect"]')].find(b=>b.dataset.key===focusKey);
   const nextAction=action==='save'?null:action==='use'&&screen.current.task.phase==='ready'&&!focusKey?'run':null;
   // The next primary button may do the opposite of the previous one.
   // Announce the new state before the user moves on to another action.
   const announce=screen.current.task.phase==='review'||['undo','discard','restore_helpers','run','repeat','resume','close_launch','continue'].includes(action);
   const el=(action==='save'&&document.getElementById('flow-repeat-title'))||(announce&&document.querySelector('.solve-panel>h3'))||(nextAction&&document.querySelector(`[data-chat="solve-${nextAction}"]`))||document.querySelector('.solve-refusal')||document.querySelector('.solve-stage')||changed||document.querySelector('.solve-actions .primary')||document.querySelector('.solve-actions button');
   if(screen.current.task.phase==='review'){
    const panel=el?.closest?.('[data-review-anchor]'),pane=document.getElementById('chat-transcript');
    if(panel&&pane)pane.scrollTop+=panel.getBoundingClientRect().top-pane.getBoundingClientRect().top-12;
   }else if(action==='browse'&&document.activeElement?.id==='solve-query'&&entries.get(queryKey)){
    // An in-flight search may finish after a later edit.
    screen.revealRequest=null;
   }else if(!['approve','use'].includes(action)){el?.focus({preventScroll:true});el?.scrollIntoView({block:action==='save'?'start':'nearest'});}
  }}}
}
