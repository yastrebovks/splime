import {ui} from './ui-copy.js';
import {fileRule,inputFailure,fieldSchema,valueControl,parseValue} from './process-inputs.js';
import {renderResults} from './result-renderer.js';
import {modelSelector,readLocalModels} from './model-selector.js';
import {HostCodeChoice} from './host-code.js';
import {escapeText as e,operationKey} from './client.js';
import {t,withDialogue} from './studio-messages.js';
import {recoveryCard,recoveryAction} from './task-recovery.js';

import {decisionRows,parameterPanel,parameterPatch,sources} from './task-parameters.js';
const text=k=>e(t('solve.'+k));
const btn=(action,label,primary=false,key='')=>`<button type="button" class="button ${primary?'primary':'secondary'}" data-chat="solve-${action}" data-key="${e(key)}">${text(label)}</button>`;
export function taskContext(screen){
 const enabled=screen.agentMode==='model'&&(screen.backend==='remote'?screen.newDraft.remote_task_mode===true:screen.newDraft.task_mode!==false);
 const toggle=screen.agentMode==='model'?`<label class="solve-toggle"><input type="checkbox" name="task_mode" id="solve-mode" aria-describedby="solve-context" ${enabled?'checked':''}>${text('mode')}</label>`:'';
 const input=enabled?`<div class="solve-context" role="textbox" aria-readonly="true" tabindex="0" aria-label="${text('context')}">${text('standard')}</div>`:`<label>${ui('System prompt (optional)')}<textarea name="system_prompt" rows="3" placeholder="${ui('How should the model respond?')}">${e(screen.newDraft.system_prompt||'')}</textarea></label>`;
 return `<div class="solve-field">${toggle}<div id="solve-context">${input}${toggle?`<p>${text(enabled?(screen.backend==='remote'?'remote':'tools'):'off')}</p>`:''}</div></div>`;
}
function toolName(item){
 return e(item.name)+(item.version==null?'':' · v'+e(String(item.version).slice(0,10)));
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
function stages(plan,prior,record={}){
 const before=prior?.plan;
 const removed=(before?.steps||[]).filter(old=>!plan.steps.some(step=>old.id===step.id));
 const titleChanged=before&&plan.title!==before.title;
 const title=before&&record.phase!=='review'?`<div class="solve-plan-title">${titleChanged?`<small>${text('previousTitle')} · ${e(before.title)}</small>`:''}
  <strong>${e(plan.title)}</strong></div>`:'';
 const rename=titleChanged&&record.title_only&&!record.validation_code;
 const confirmed=record.studio_revision&&plan.steps.every(s=>record.choices?.[s.id]);
 return title+conditions(plan.requirements,record.phase==='review'?record.policy?.proposed_terms:[])+(rename?`<p>${text(confirmed?'titleOnly':'sameTools')}</p>`:'')+`<ol>${plan.steps.map(s=>{
  const old=before?.steps.find(p=>p.id===s.id);
  const changed=before&&(record.edited_steps?.includes(s.id)??JSON.stringify(old)!==JSON.stringify(s));
  
  const previous=prior?.choices?.[s.id],selected=record.choices?.[s.id],suggestion=record.suggestions?.[s.id];
  const replacement=previous&&s.recommendation!==old?.recommendation&&s.recommendation!==previous.key;
  const tool=selected||previous;
  const showSuggestion=suggestion&&(!tool||replacement||!before&&tool.key!==s.recommendation);
  return `<li><strong>${e(s.goal)}</strong>${changed?' · '+text('changed'):''}<div>${e(s.expected)}</div>
    ${tool?`<div>${text(changed&&!selected?'earlierTool':'selectedTool')} · ${toolName(tool)}</div>`:''}
    ${!s.depends&&!s.recommendation&&!tool?`<small>${text('gap')}</small>`:''}
    ${showSuggestion?`<div>${text(replacement?'substitute':'suggestedTool')} · ${e(suggestion)}</div>`:''}
    ${record.studio_disabled?.includes(s.id)?`<div>${text('disabledByGuard')}</div>`:''}
    ${replacement?`<p>${text('chooseAfter')}</p>`:''}
    ${s.depends?.length?`<small>${text('sourceStages')} · ${s.depends.map(id=>e(plan.steps.find(v=>v.id===id)?.goal||'')).join(' · ')}</small>`:''}
    ${s.role==='compare'&&s.capability==='options'&&record.policy?.thresholds?`<small>${text(record.policy.thresholds.origin==='owner'?'confirmedFact':'proposal')} · ${text('atRead')}</small>`:''}
    ${s.role==='compute'&&plan.requirements?.group_rule?`<small>${e(plan.requirements.group_rule)}</small>`:''}
    ${record.phase==='review'?btn('edit','clarifyThis',false,s.goal):''}</li>`;
 }).join('')}</ol>${removed.map(row=>`<p>${text('stepRemoved')} · ${e(row.goal)}</p>`).join('')}`;
}
function option(item,first,task){
 const problems=item.issues||[],limits=item.allowance||{};
 const specifics=(item.verify||[]).filter(k=>['period','units','purpose'].includes(k));
 const details=`<p>${e(Object.keys(item.inputs).join(', ')||'—')} → ${e(Object.keys(item.outputs).join(', '))}</p>
  ${item.operations?`<p>${text('runsAlso')} (${item.steps}) · ${item.operations.map(e).join(' → ')}</p>`:''}
  ${item.extra_outputs?.length?`<p>${text('moreOutputs')} · ${e(item.extra_outputs.join(', '))}</p>`:''}
  ${['calls','tokens'].filter(k=>limits[k]!=null).map(k=>`<div>${text('limit'+k)} · ${e(limits[k])}</div>`).join('')}
  <p>${text('costUnknown')}</p>`;
 return `<div class="solve-option" data-render-key="option-${e(item.key)}"><div><strong>${e(item.name)}</strong> · v${e(String(item.version).slice(0,10))}</div>
 ${problems.length?problems.map(i=>`<p>${text(i.kind==='parameterConflict'?'fixedInput':i.kind)} · ${e(i.port)}${i.expected?' ('+e(i.expected)+')':''}</p>`).join(''):item.available?
 `<p>${text(item.match==='partial'?'fitsPartial':'fits')}${specifics.length?' '+text('measure')+' '+specifics.map(text).join(', ')+'.':''}</p>`:text('permission')}
 ${item.selected_output?`<small>${text('wanted')} · ${e(item.selected_output)}</small>`:''}
 ${item.effects?`<p>${text('effects')}</p>`:''}${item.loads_models?`<p>${text('modelCost')}</p>`:''}
 ${item.steps||item.match==='broader'?details:`<details><summary>${text('mapping')}</summary>${details}</details>`}
 ${item.available?sources(item,task):''}${item.available?btn('use',item.file_free?'useWithoutFiles':'use',first&&!item.file_free,item.key):''}</div>`;
}
function chosen(task){
 if(task.replacing)return '';
 return task.plan.steps.filter(r=>task.choices[r.id]).map(r=>`<div class="solve-choice"><span>${r.goal!==task.choices[r.id].name?e(r.goal)+' · ':''}<strong>${toolName(task.choices[r.id])}</strong>${task.studio_disabled?.includes(r.id)?`<br><small>${text('disabledByGuard')}</small>`:''}</span>
 <button type="button" class="button secondary" data-chat="solve-reselect" data-key="${e(r.id)}" aria-label="${text('chooseAgain')} · ${e(r.goal)}">${text('chooseAgain')}</button></div>`).join('');
}
export function codeReview(screen){
 return new HostCodeChoice(screen.client,{...screen.h,
  function:id=>screen.current?.task_review?.id===id?screen.current.task_review:null,
  approved:async value=>taskAction(screen,'connect',{dataset:{key:value.id}})
 });
}
function models(c,screen){
 const id=screen.stepModel||c.model,p=screen.profiles.find(v=>v.id===id);
 return `<details data-render-key="step-model-${c.id}"><summary>${text('executor')} · ${e(p?.display_name||p?.title||id)}</summary>
 ${modelSelector({profiles:screen.profiles,task:'chat',value:id,consumer:'chat',returnTo:'chat/'+c.id,id:'solve-model'})}
 <p>${e(p?.quantization)} · ${e(p?.revision?.slice(0,10))} · ${e(p?.fit?.status||'')} · ${text(p?.qualification?.checks?.tools?.passed&&!p.qualification.stale?'verified':'unverified')}</p>${btn('models','refresh')}</details>`;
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
function selection(task,c,screen){
 const step=task.plan.steps.find(s=>task.replacing?s.id===task.replacing.id:!task.choices[s.id]),page=task.searches[step.id];
 const [first,...rest]=page.items,known=page.usable_count??page.count,replacing=task.replacing;
 const affected=replacing?.affected.map(id=>task.plan.steps.find(r=>r.id===id)?.goal||id);
 const selectionTitle=`<h3 tabindex="-1" class="solve-stage">${e(step.goal)}</h3>`;
 const cloud=c.backend==='remote'&&(!screen.stepModel||screen.stepModel===c.model);
 const alternatives=page.proof&&(c.backend==='local'||c.allow_remote_tools)?`<details class="solve-create" ${!known?'open':''}><summary>${text('showCreate')}</summary>
 ${c.backend==='remote'?`<label>${text('executor')}<select id="solve-model"><option value="${e(c.model)}">↗ ${e(c.provider_name||'API')} · ${e(c.model)}</option>${screen.profiles.filter(v=>v.kind==='chat'&&v.id!==c.model&&v.state==='ready').map(v=>`<option value="${e(v.id)}" ${v.id===screen.stepModel?'selected':''}>${e(v.display_name||v.title||v.id)}</option>`).join('')}</select></label>${cloud?`<p>${text('externalDraft')}</p>`:''}`:models(c,screen)}<label>${text('feedback')}<textarea id="solve-feedback" rows="2" maxlength="2000">${e(screen.stepNotes?.[step.id]||'')}</textarea></label>
 <p>${text('newReview')}</p>${btn('create',known?'instead':'create',!known,'function')}
 ${c.backend==='local'&&(!task.files.length||step.depends?.length||Object.keys(step.bindings).length||step.role==='other')&&!Object.entries(step.bindings).some(([k,b])=>b.field||k!=='task'&&'value' in b)?`<p>${text('once')}</p>${btn('helper','helper')}`:''}
 ${cloud?'':btn('create',known?'insteadAgent':'assistant',false,'agent')}</details>`:'';
 return chosen(task)+selectionTitle+`${replacing?`<p>${text('replacing')} · ${e(replacing.prior.name)}${affected.length?' · '+text('influence')+' — '+e(affected.join(', ')):''}</p>${btn('back','retain')}`:''}
 ${task.choice_issue?.[step.id]?`<p role="status">${e(task.choice_issue[step.id])} · ${text('reviewChoice')}</p>`:''}
 ${page.stale&&page.proof?`<div class="solve-stale" role="status"><p>${page.unavailable_choice?e(page.unavailable_choice)+' · '+text('choiceGone'):text('fresh')}</p>${btn('refresh','refreshOptions')}</div>`:''}
 ${page.proof?(first?option(first,true,task):text(page.query!=null?'noMatches':'empty')):text('incomplete')+btn('refresh','refreshOptions',true)}
 ${page.proof&&rest.length?`<details><summary>${text('other')} · ${rest.length}</summary>${rest.map(x=>option(x,false,task)).join('')}</details>`:''}
 ${page.proof&&page.remembered?.length?`<details><summary>${text('otherFound')}</summary>${page.remembered.map((x,i)=>option(x,!first?.available&&i===0,task)).join('')}</details>`:''}
 <details data-render-key="solve-browse" ${page.query!=null?'open':''}><summary>${text('browse')}</summary><label>${text('search')}<input id="solve-query" type="search" maxlength="160" value="${e(page.query||'')}"></label>${btn('browse','search')}${page.offset?btn('browse','backPage',false,String(Math.max(0,page.offset-8))):''}${page.has_more?btn('browse','more',false,String(page.offset+8)):''}${!page.stale&&page.proof?btn('refresh','refreshOptions'):''}</details>
 ${alternatives}`;
}
export function rememberSave(screen,target){
 const form=target.closest?.('.solve-save');
 if(!form)return false;
 const run=form.dataset.saveRun;
 if(screen.saveDraft?.run!==run)screen.saveDraft={run,values:{}};
 const key=target.id||target.dataset.solveContract||target.dataset.parameterLabel&&'label:'+target.dataset.parameterLabel||target.name+':'+target.value;
 screen.saveDraft.values[key]=target.type==='checkbox'?target.checked:target.value;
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
function savePanel(task,screen){
 const form=task.save_form;
 if(!form||form.run_id!==task.run_id)return `<p role="status">${text('staleSave')}</p>`;
 const values=screen.saveDraft?.run===form.run_id?screen.saveDraft.values:{};
 const rows=task.plan.steps;
 const constants=rows.flatMap(s=>Object.entries(s.bindings).filter(([,b])=>'value' in b).map(([k,b])=>{
  const key=s.id+'.'+k;
  if(!form.parameters.includes(key)||!['number','boolean','string'].includes(typeof b.value))return '';
  const name=k.replaceAll('_',' ');
  return `<div class="solve-parameter"><label class="solve-toggle"><input type="checkbox" name="solve-param" value="${e(key)}" ${values['solve-param:'+key]?'checked':''}>${e(s.goal)} · ${e(name)} = ${e(JSON.stringify(b.value))}</label>
   <label>${text('paramLabel')}<input data-parameter-label="${e(key)}" maxlength="128" value="${e(values['label:'+key]??'')}" placeholder="${e(name)}"></label></div>`;
 }));
 return `<details class="solve-save" data-render-key="save-${e(form.run_id)}" data-save-run="${e(form.run_id)}"><summary>${text('save')}</summary>
 <label>${text('name')}<input id="solve-name" maxlength="512" value="${e(values['solve-name']??task.plan.title)}"></label>
 ${requirementControls(task,form,values)}
 <fieldset><legend>${text('outputs')}</legend>${form.outputs.map(id=>`<label class="solve-toggle"><input name="solve-output" value="${e(id)}" type="checkbox" ${values['solve-output:'+id]===false?'':'checked'}>${e(task.choices[id]?.name||id)}</label>`).join('')}</fieldset>
 ${constants.length?`<fieldset><legend>${text('params')}</legend>${constants.join('')}</fieldset>`:''}
 <p>${text('refine')}</p><details><summary>${text('reviewNotes')}</summary>${(task.requests||[]).map(r=>`<p>${e(r.text)}</p>`).join('')}${stages(task.plan,null,task)}${Object.values(task.choices).map(x=>`<p>${e(x.name)} · ${e(x.version)}</p>`).join('')}</details>
 ${screen.saveDraft?.run===form.run_id&&screen.saveDraft.issue?`<p role="alert" tabindex="-1">${e(screen.saveDraft.issue)}</p>`:''}${btn('save','confirmSave',true,form.run_id)}</details>`;
}
// Names can repeat when several stages share an operation. Keep the
// number of stages visible without duplicating long model identifiers.
export function replaySummary(steps){
 const counts=new Map();
 for(const name of steps)counts.set(name,(counts.get(name)||0)+1);
 return [...counts].map(([name,n])=>n>1?`${name} × ${n}`:name).join(', ');
}
function savedPanel(task,screen){
 const v=task.published;
 const controls=v.fields.filter(f=>'default' in f).map(f=>`<label>${e(f.label)}${valueControl(fieldSchema(f),f.default,`data-solve-input="${e(f.id)}"`)}</label>`).join('');
 return `<h3>${e(v.name)} · v${v.version}</h3>${v.pinned?text('pinned'):btn('pin','pin')}
 ${v.replay?.known?`<p class="local-message">${v.replay.model_steps.length?text('replayModels')+' · '+e(replaySummary(v.replay.model_steps)):text('replayFunctions')}</p>`:''}
 ${Object.keys(v.columns).length?`<p>${text('attach')} ${e(v.fields.filter(f=>f.type==='file').map(f=>task.files.find(file=>file.field===f.id)?.name||f.label).join(', '))}</p>${btn('files','openFile')}${screen.attachments.length?`<p>${screen.attachments.map(a=>e(a.name)).join(', ')}</p>`:''}`:''}
 ${v.fields.filter(f=>f.type==='file').map(fileRule).join('')}${controls}${btn('repeat','repeat',true)}
 ${screen.current.backend==='local'&&['saved','succeeded'].includes(task.phase)?`<details><summary>${text('observer')}</summary>
 <p>${text('observerDesc')}</p>${v.observer?`<a href="#agent/${e(v.observer)}">${text('observerOpen')}</a>`:models(screen.current,screen)+btn('observer','observerNew')}</details>`:''}`;
}
function studioLink(run,c){
 return '#studio/process/'+run.process_id+'?run='+run.id+'&version='+run.version+'&chat='+c.id;
}
function summary(task,c,screen){
 const run=task.runs.at(-1),list=task.summary,done=list.filter(s=>s.end_confirmed).length;
 const view=screen.inlineResults,open=view?.id===run.id&&view.count===done;
 const names=Object.fromEntries(task.plan.steps.map(row=>[row.id,task.choices[row.id]?.name||row.goal]));
 return `<div class="solve-progress"><progress value="${done}" max="${list.length}"></progress> ${done} / ${list.length}</div>
 <ol>${list.map((s,i)=>{
  const goal=names[s.id]||s.id;
  const params=Object.entries(s.parameters||{}).map(([k,v])=>e(k)+' = '+e(JSON.stringify(v))).join(' · ');
  const state=s.state==='skipped_condition'?text('skippedCondition'):s.state==='skipped_dependency'?text('skippedDependency'):
   ['pending','reused','running','failed','cancelled'].includes(s.state)?text(s.state):s.state==='succeeded'?text('sourced'):e(s.state);
  const title=`<strong>${e(goal)}</strong> · ${state}${params?`<div><small>${params}</small></div>`:''}`;
  const problem=['task_output_mismatch','task_output_unverified','task_result_shape'].includes(s.error_code)?e(s.error)+(s.comparison?' '+text('expectedValue')+' '+e(s.comparison.expected)+' · '+text('actualValue')+' '+e(s.comparison.actual):''):text('stepFailure');
  const queue=s.review_chat?`<a href="#chat/${e(s.review_chat)}">${text('reviewText')}</a>`:s.queue_chat?`<p role="status">${s.queue_memory?text('queueMemory'):''} <a class="button secondary" href="#chat/${e(s.queue_chat)}">${text('queueLink')}</a></p>`:'';
  const value=s.excerpt?`<pre tabindex="0">${e(s.excerpt)}</pre>`:'';
  return `<li>${s.excerpt&&i<done-1?`<details><summary>${title}</summary>${value}</details>`:title+value}${queue}${s.error?`<p role="alert">${problem}</p>`:''}</li>`;
 }).join('')}</ol>${task.run_error?`<p role="alert">${text('stepFailure')}</p>`:''}
 ${done?open?btn('hide','hide'):btn('details','details'):''}<a href="${e(studioLink(run,c))}">${text('results')}</a>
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
function budgetMessage(issue){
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
 if(task.unresolved&&task.phase!=='clarify')return `<section class="solve-panel plan-panel" data-review-anchor="${e(task.id)}-${task.revision}"><h3>${text('draftTitle')}</h3>${unresolved(task)}<details><summary>${text('whole')}</summary>${stages(task.plan,task.history.at(-1),task)}</details></section>`;
 if(task.phase==='clarify'||c.recovery?.reason==='unknown')return recoveryCard(c,screen);
 const archive=task.archives?.length?`<details><summary>${text('archive')}</summary>${task.archives.map(a=>`<p>${e(a.plan?.title||a.goal)}</p>${a.runs.map(r=>`<a href="${e(studioLink(r,c))}">v${r.version} · ${e((r.files||[]).join(', '))}</a>`).join(' ')}`).join('')}</details>`:'';
 if(task.phase==='new')return archive?`<section class="solve-panel"><p>${text('isolated')}</p>${archive}</section>`:'';
 const {phase,plan,edition,history}=task,review=phase==='review';
 const withoutFiles=task.files?.length&&plan?.steps?.length===1&&!plan.steps[0].role&&
  !Object.hasOwn(plan.steps[0],'depends')&&!Object.keys(plan.steps[0].bindings||{}).length;
 const local=screen.studioIssue;
 const code=local?.id===task.id&&local.revision===task.revision?local.code:task.validation_code;
 const conflict=code==='process_conflict';
 const blocked=(review||phase==='ready')&&(conflict||code==='task_studio_edit');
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
  const actions=btn('edit','refine')+(pending?btn('undo','undoOne')+(task.undo?.length>1?btn('discard','undoAll'):''):'');
  const body=`<details class="all-plan" ${pending?'':'open'}><summary>${text('whole')} · ${plan.steps.length}</summary>${stages(plan,history.at(-1),task)}</details>`;
  content=`<div class="decision-block">
   <h4>${heading}</h4>
   ${!pending?body:more?`<details open><summary class="param-open">${text('reviewAll')} · ${summary.count}</summary>${rows}${approve}</details>`:summary.count?rows:''}
   <div class="decision-buttons">${more?'':approve}${actions}</div></div>
   ${changeCard(task)}${pending?body:''}${recs}${limits(task.studio_budgets)}`;
 }
 if(phase==='choose')content=pickStages(task,screen)+selection(task,c,screen);
 if(task.selection&&['choose','review','succeeded','saved'].includes(phase))content+=btn('restore_plan','fullBack');

 if(phase==='draft')content=draft(c,screen);
 if(phase==='ready'){
  const changes=task.changes;
  content=`<h4>${e(plan.title)}</h4>`+chosen(task)+limits(task.studio_budgets)+`<details><summary>${text('mapping')}</summary>${stages(plan)}</details>`;
  if(changes){
   const names=ids=>ids.filter(id=>!task.studio_disabled?.includes(id)).map(id=>plan.steps.find(s=>s.id===id)?.goal||'').join(', ');
   const changed=names(changes.changed),eligible=names(changes.eligible);
   if(changed)content+=`<p>${text('updated')} · ${e(changed)}</p>`;
   if(eligible)content+=`<p>${text('eligible')} · ${e(eligible)}</p>`;
  }
  if(!blocked)content+=(!issue&&task.validation_error?`<p role="alert">${text(task.process_id?'reviewFailure':'reviewInputs')}</p>`:issue?.resource?'':`<p>${text('access')}</p>`+btn('run',withoutFiles?'runWithoutFiles':task.runs.length&&task.parameter_changes?.items?.length?'recalculate':'run',true));
 }
 if(blocked){
  const edit=conflict?'':`<a class="button secondary" href="#studio/process/${e(task.process_id)}">${text('openStudioDraft')}</a>`;
  content+=`<div class="solve-refusal" tabindex="-1" role="alert"><strong>${text(conflict?'draftConflict':'studioEdit')}</strong>
   <p>${text(conflict?'draftHint':'studioEditHint')}</p>${edit}${btn('studio','studio',conflict)}</div>`;
 }else if(issue){
  const unit=['calls','tokens'].includes(issue.resource)?issue.resource:null;
  const detail=budgetMessage(issue);
  const link=task.process_id&&unit?`<a class="button primary" href="#studio/process/${e(task.process_id)}?chat=${e(c.id)}&amp;limit=${unit}">${text('changeLimit')}</a>`:'';
  content+=`<div class="solve-refusal" tabindex="-1" role="alert"><strong>${text(unit==='calls'?'budgetShort':'notStarted')}</strong><p>${detail}</p>${link}</div>`;
 }
 if(phase==='starting')content=`<p>${text('unknownLaunch')}</p>`+btn('resume','resume',true);
 if(task.summary?.length&&phase!=='starting'&&!issue)content+=summary(task,c,screen);
 if(phase==='paused')content=content+btn('continue','continue',true)+btn('edit','stopEdit');
 if(phase==='failed'||phase==='recovery_required')content+=btn('retry','retry',true);
 if(phase==='succeeded'&&!task.published)content+=savePanel(task,screen);
 if(['saved','succeeded','failed','cancelled'].includes(phase)&&task.published)content+=savedPanel(task,screen);
 if(task.runs?.length>1||task.runs?.length&&(!task.summary?.length||issue||phase==='starting'))content+=`<details><summary>${text('prior')}</summary>${task.runs.map((r,i)=>`<p><a href="${e(studioLink(r,c))}">${i+1} · v${r.version} · ${e((r.files||[]).join(', '))}</a></p>`).join('')}</details>`;
 if(!blocked&&task.process_id&&['saved','succeeded','failed','cancelled','review','ready'].includes(phase))content+=btn('studio',issue?'checkDraft':'studio');
 const observed=task.observations?.length?task.runs?.find(r=>r.id===task.observations[0].run):null;
 const editable=['review','choose','ready','clarify','failed','succeeded','cancelled','saved'].includes(phase);
 const previous=history.length?`<details><summary>${text('history')}</summary>${history.map(h=>`<strong>${e(h.plan.title)} · ${h.edition}</strong>${stages(h.plan,null,h)}`).join('')}</details>`:'';
 return `<section class="solve-panel plan-panel" ${review||blocked||issue||task.turn_answer?`data-review-anchor="${e(task.id)}-${task.revision}"`:''} aria-label="${text('task')}" data-render-key="solve-${task.id}-${task.revision}" aria-busy="${!!screen.taskBusy}">
 <h3 role="status" tabindex="-1">${screen.taskBusy?text('waiting'):review?text('draftTitle'):text(blocked?'review':issue?'notStarted':phase)}${review?' · '+edition:''}</h3>
 ${withoutFiles?`<p class="solve-refusal" role="note">${text('referenceOnly')}</p>`:''}
 ${task.turn_answer?`<p class="decision-answer" role="status">${e(task.turn_answer)}${observed?` <a href="${e(studioLink(observed,c))}">${text('inspectRun')}</a>`:''}</p>`:''}
 ${task.edit_notice&&task.edit_notice!=='answered'?`<p class="plan-latest" role="status">${task.edit_notice==='equivalent'?text('equivalent').replace('{n}',e(task.notice_rule.minimum)):text('unchanged')}</p>`:''}${task.pending_review?.published?.pinned?`<small>${text('pinnedBefore')}</small>`:''}${review?'':task.files.map(f=>attachment(f,editable)).join('')+parameterPanel(task)}
 <div class="solve-actions">${content}${editable&&!review?btn('edit',phase==='clarify'?'clarifyAction':'edit'):''}${['review','ready','choose','running','paused'].includes(phase)?review&&task.pending_review?.plan?'':btn('cancel',['running','paused'].includes(phase)?'stop':'cancel'):''}</div>${review?parameterPanel(task)+(task.draft_files||task.files).map(f=>attachment(f,editable)).join(''):''}${previous}${archive}
 ${editable?`<details class="solve-more"><summary>${text('additional')}</summary><p>${text('isolated')}</p>${btn('new','new')}</details>`:''}</section>`;
}
export async function taskAction(screen,action,target){
 if(screen.taskBusy)return;
 if(action==='manual'){
  await taskAction(screen,'withdraw',target);
  const details=document.querySelector('.param-open')?.closest('details');
  if(details){details.open=true;details.querySelector('[data-edit-param]')?.focus();}
  return;
 }
 if(['replan','replace_input','model-menu','other-menu'].includes(action)||action.startsWith('retry-'))return recoveryAction(screen,action);
 const c=screen.current,owner=screen.h.owner(),revision=c.task.revision;
 if(action==='edit'&&c.task.phase!=='paused'){screen.focusComposer();const input=document.getElementById('chat-message');if(input){input.placeholder=t('solve.refineHint',c.dialogue?.response_language);if(target.dataset.key){input.value=target.dataset.key+' — '+input.value;input.dispatchEvent(new Event('input',{bubbles:true}));}}return;}
 if(action==='hide'){screen.inlineResults=null;screen.h.render();return;}
 if(action==='files'){document.getElementById('chat-attachment').click();return;}
 const checked=name=>Array.from(document.querySelectorAll('[name="solve-'+name+'"]:checked'),el=>el.value);
 const labels=()=>Object.fromEntries(Array.from(document.querySelectorAll('[data-parameter-label]'))
  .filter(el=>el.value.trim()&&checked('param').includes(el.dataset.parameterLabel))
  .map(el=>[el.dataset.parameterLabel,el.value.trim()]));
 const parameters={};
 if(action==='repeat')for(const el of document.querySelectorAll('[data-solve-input]')){
  const id=el.dataset.solveInput,f=c.task.published.fields.find(f=>f.id===id);
  try{parameters[id]=parseValue(el.value,fieldSchema(f));}
  catch(err){screen.error=f.label+' · '+err.message;screen.h.render();el.focus();return;}
 }
 const key=target.dataset.key;
 const step=c.task.plan?.steps.find(s=>c.task.replacing?s.id===c.task.replacing.id:!c.task.choices?.[s.id]);
 const page=step&&c.task.searches?.[step.id];
 const feedback=document.getElementById('solve-feedback')?.value||'';
 if(step&&page){screen.stepNotes??={};screen.stepNotes[step.id]=feedback;}
 const model=screen.stepModel||c.model;
 let patch;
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
  action==='repeat'?{files:screen.attachments.map(a=>a.media_ref),parameters}:action==='browse'?{query:document.getElementById('solve-query').value,offset:Number(key||0)}:
  ['switch','observer'].includes(action)?{model,model_revision:screen.profiles.find(p=>p.id===model)?.revision}:
  ['create','helper'].includes(action)?{kind:key,...(action==='create'?{proof:page?.proof,decline_reuse:(page?.usable_count??page?.count)>0}:{}),feedback,model,model_revision:c.backend==='remote'&&model===c.model?undefined:screen.profiles.find(p=>p.id===model)?.revision}
  :action==='connect'?{entity:key}:action==='approve_agent'?{definition_digest:c.task_review.definition_digest}:{});
 if(action==='models'){const data=await readLocalModels(screen.client);if(screen.h.owns(owner)){screen.profiles=data.profiles;screen.h.render();}return;}
 screen.taskBusy=true;screen.error='';screen.h.render();
 try{
  if(action==='details'){
   const id=c.task.run_id,count=c.task.summary.filter(s=>s.end_confirmed).length;
   const data=await screen.client.call('/process-runs/'+id+'/presentation?offset='+Number(key||0)+'&limit=12');
   if(screen.h.owns(owner)&&screen.current?.id===c.id)screen.inlineResults={id,count,data};
   return;
  }
  const next=await screen.client.call('/chats/'+c.id+'/task',{method:'POST',body:{operation_id:operationKey(),revision,action,key,...(['approve','subset','parameter'].includes(action)?{task_id:c.task.id,base:c.task.accepted,edition:c.task.edition}:{}),...extra}});
  if(screen.h.owns(owner)&&screen.current?.id===c.id){if(next.task?.phase==='review')screen.revealRequest={id:c.id,revision};screen.current=next;if(['new','save'].includes(action))screen.saveDraft=null;if(action==='new'){screen.stepNotes={};screen.stepModel=null;screen.inlineResults=null;}if(action==='repeat'){screen.attachments=[];screen.drafts.snapshot();}screen.schedule();}
 }catch(err){
  if(screen.h.owns(owner)&&!screen.client.isSessionLoss(err)){
   const lookup=id=>t(id,c.dialogue?.response_language);
   const issue=['task_revision_changed','task_save_stale'].includes(err.code)?lookup('solve.staleSave'):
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
   if(err.code==='task_revision_changed'){
    const fresh=await screen.client.call('/chats/'+c.id);
    if(screen.h.owns(owner)&&screen.current?.id===c.id){screen.current=fresh;screen.error=issue;screen.schedule();}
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
   if(['run','repeat','resume'].includes(action)&&!err.status&&screen.current?.id===c.id){
    const latest=await screen.client.call('/chats/'+c.id);
    if(screen.h.owns(owner)&&screen.current?.id===c.id){screen.current=latest;screen.schedule();if(latest.task.revision!==revision||latest.task.phase==='starting')screen.error='';}
   }
  }
 }finally{screen.taskBusy=false;if(screen.h.owns(owner)){screen.h.render();if(action==='edit')screen.focusComposer();
  else if(screen.current?.id===c.id&&screen.studioIssue?.id===c.task.id&&screen.studioIssue.revision===screen.current.task.revision){
   document.querySelector('.solve-refusal')?.focus();
  }else if(action==='save'&&screen.current?.id===c.id&&screen.saveDraft?.issue){
   document.querySelector('.solve-save [role=alert]')?.focus();
  }else if(action!=='details'&&screen.current?.id===c.id&&screen.current.task.revision!==revision){
   const focusKey=c.task.replacing?.id;
   const changed=focusKey&&[...document.querySelectorAll('[data-chat="solve-reselect"]')].find(b=>b.dataset.key===focusKey);
   const nextAction=action==='save'?'repeat':action==='use'&&screen.current.task.phase==='ready'&&!focusKey?'run':null;
   const el=(screen.current.task.phase==='review'&&document.querySelector('.solve-panel>h3'))||(nextAction&&document.querySelector(`[data-chat="solve-${nextAction}"]`))||document.querySelector('.solve-refusal')||document.querySelector('.solve-stage')||changed||document.querySelector('.solve-actions .primary')||document.querySelector('.solve-actions button');
   if(screen.current.task.phase==='review'){
    const panel=el?.closest?.('[data-review-anchor]'),pane=document.getElementById('chat-transcript');
    if(panel&&pane)pane.scrollTop+=panel.getBoundingClientRect().top-pane.getBoundingClientRect().top-12;
   }else if(!['approve','use'].includes(action)){el?.focus({preventScroll:true});el?.scrollIntoView({block:'nearest'});}
  }}}
}
