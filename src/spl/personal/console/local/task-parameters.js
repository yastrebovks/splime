import {escapeText as e} from './client.js';
import {t} from './studio-messages.js';
const tr=k=>e(t('solve.'+k));
const operator={lt:'<',le:'≤',gt:'>',ge:'≥',eq:'=',ne:'≠'};
function format(p){
 const symbol=p.effect==='suppress'?'':operator[p.operator]||'';
 const value=p.type==='boolean'?t(p.value?'solve.yes':'solve.no'):p.value;
 const unit=({rub:'₽',RUB:'₽',count:'',percent:'%',seconds:'s'})[p.unit]??p.unit??'';
 return e([symbol,value,unit].filter(v=>v!=='').join(' '));
}
export function savedParameters(context){
 const records=context?.parameters||[];
 const outputs=Object.values(context?.policy?.outputs||{}).filter(s=>s.method&&s.goal);
 if(!records.length&&!outputs.length)return '';
 return `<section class="task-parameters" aria-label="${tr('settingsTitle')}">
 ${records.map(p=>`<div class="term-line"><span>${e(p.label)}</span><b>${format(p)}</b></div>`).join('')}
 ${outputs.length?`<div class="saved-measures"><small>${tr('measures')}</small>${outputs.map(s=>`<span>${e(s.goal)}</span>`).join('')}</div>`:''}</section>`;
}
export function decisionRows(task){
 const last=task.total_change||task.last_change||{},items=last.items||[];
 const earlier=task.pending_review||task.history?.at(-1);
 const lines=items.map(({after:p,before})=>{
  if(!p)return `<div class="term-line">${tr('removedTerm')} · ${e(before.label)} <s>${format(before)}</s></div>`;
  const scoped=p.subject==='presentation.decimals'&&p.result;
  const inherited=scoped&&earlier?.conditions?.find(x=>x.subject===p.subject&&x.scope===p.scope&&!x.result);
  const old=before||inherited;
  const label=scoped?tr('onlyResult')+' '+e(p.result)+' · '+e(p.label.split(' · ')[0]):e(p.label);
  const previous=old&&old.label!==p.label&&!scoped?e(old.label)+' → ':'';
  return `<div class="term-line"><span>${previous}${label}</span><b>${old?`<s>${format(old)}</s> → `:''}${format(p)}</b></div>`;
 });
 for(const input of last.inputs||[]){
  const same=input.before===input.after;
  lines.push(`<div class="decision-output"><strong>${tr('sourceChange')}</strong>
   <div><s>${e(input.before)}${same?' · '+e(input.previous):''}</s> → ${e(input.after)}${same?' · '+e(input.version):''}${input.sheet?' · '+e(input.sheet):''}</div></div>`);
 }
 for(const row of task.plan.steps){
  const spec=task.policy?.outputs?.[row.id];
  const input=spec&&task.plan.steps.find(s=>s.id===spec.inputs?.[0]);
  const file=spec&&(task.draft_files||task.files||[]).find(f=>f.field===spec.file);
  const source=input?`<small>${tr('sourceFor')} · ${e([file?.name,input.goal].filter(Boolean).join(' · '))}</small>`:'';
  if(last.added?.includes(row.id))lines.push(`<div class="decision-output"><strong>${tr('addedResult')}</strong> · ${e(row.expected)}${source}</div>`);
  else if(last.edited?.includes(row.id)&&earlier?.plan.steps.find(s=>s.id===row.id)?.expected!==row.expected)lines.push(`<div>${e(row.expected)}</div>`);
 }
 for(const id of last.removed||[])lines.push(`<div>${tr('later')} · ${e(earlier?.plan.steps.find(r=>r.id===id)?.goal||id)}</div>`);
 const note=items.some(i=>i.after?.selector)?'filteredTerm':items.some(i=>i.after?.subject==='presentation.decimals'&&i.after.result)?'scopedTerm':items.length?'afterRun':'';
 const affected=(last.affected||[]).map(id=>task.plan.steps.find(row=>row.id===id)?.goal).filter(Boolean);
 const protectedTerms=(task.conditions||[]).filter(p=>!items.some(x=>x.id===p.id));
 const files=(task.draft_files||task.files||[]).map(f=>f.name).filter(Boolean);
 const source=!last.inputs?.length&&files.length?`<small>${tr('sourceFor')} · ${files.map(e).join(' · ')}</small>`:'';
 const impact=affected.length?`<details class="decision-impact"><summary>${tr('affectedStages')} · ${affected.length}</summary><small>${affected.map(e).join(' · ')}</small></details>`:'';
 const kept=protectedTerms.length?`<small>${tr('keptSettings')} · ${protectedTerms.map(p=>e(p.label)+' '+format(p)).join(' · ')}</small>`:'';
 return {count:lines.length,html:`${lines.join('')}${source}${kept}${impact}${note?`<small>${tr(note)}</small>`:''}`};
}
export function parameterPanel(task){
 if(!task.conditions?.length||!['review','ready','choose','succeeded','saved'].includes(task.phase))return '';
 const {items=[],affected=[]}=(task.pending_review?.plan?task.total_change:task.parameter_changes)||{};
 const delta=items;
 const precision=delta.find(i=>i.after?.subject==='presentation.decimals');
 const changed=delta.length>0&&['review','ready'].includes(task.phase);
 const focused=task.phase==='review'&&!!task.pending_review?.plan;
 const kept=task.changes?.eligible||[];
 const names=ids=>ids.map(id=>task.plan.steps.find(s=>s.id===id)?.goal||id).map(e).join(' · ');
 const impact=task.changes?.changed||affected;
 const n=impact.length;
 const count=t('solve.partCount')==='этапов'?(n===1?'Пересчитается 1 этап':('Пересчитаются '+n+(n>=2&&n<=4?' этапа':' этапов'))):tr('recalcCount')+' '+n+' '+tr('partCount');
 return `<section class="task-parameters" aria-label="${tr('settingsTitle')}">
 ${task.conditions.filter(p=>!focused).map(p=>{
  const item=changed&&delta.find(i=>i.id===p.id),old=item?.before;
  return `<div class="term-line" role="status"><span>${e(p.label)}${changed&&!item?" "+tr("remains"):""}</span><b>${old?`<s>${format(old)}</s> → `:''}${format(p)}</b></div>`;
 }).join('')}
 ${changed&&precision&&items.length===1&&!task.total_change?.added?.length&&!task.total_change?.removed?.length&&!task.files_changed?`<small>${tr('newFormat')}</small>`:''}
 ${task.phase==='choose'&&task.conditions.some(p=>p.subject==='presentation.decimals'&&task.choice_issue?.[p.scope])?`<p role="status">${tr('replaceFormat')}</p>`:''}
 ${!focused&&changed&&n?`<details><summary>${count}</summary>
 <div>${names(impact)}</div>${kept.length?`<p>${tr('eligible')} · ${names(kept)}</p>`:''}</details>`:''}
 ${task.parameter_conflict?`<p role="alert">${tr('fixedInput')}</p>`:''}
 <details data-render-key="parameters-${task.revision}"><summary class="param-open">${tr('editParameters')}</summary>
 ${task.conditions.map(p=>{
  const numeric=['integer','number'].includes(p.type);
  const value=p.type==='boolean'?`<select data-edit-param><option value="true" ${p.value?'selected':''}>${tr('yes')}</option><option value="false" ${!p.value?'selected':''}>${tr('no')}</option></select>`:
   `<input data-edit-param required type="text" inputmode="${numeric?'decimal':'text'}" aria-describedby="err-${e(p.id)}" value="${e(String(p.value))}">`;
  const canCompare=p.operator_input||p.consumers.some(v=>v.part==='operator');
  const linkChoices=p.allowed_links||[];
  return `<div class="term-editor"><label>${e(p.label)} ${p.effect==='suppress'?'':e(operator[p.operator]||'')} ${p.unit==='count'?tr('labelCount'):e(p.unit||'')}${value}</label><small class="param-error" id="err-${e(p.id)}" role="alert"></small>
   ${canCompare?`<label>${tr('comparison')}<select data-edit-op>${Object.entries(operator).map(([k,v])=>`<option value="${k}" ${k===p.operator?'selected':''}>${e(v)}</option>`).join('')}</select></label>`:''}
   ${linkChoices.length?`<label>${tr('chooseInput')}<select data-edit-link><option value="">—</option>${linkChoices.map(([s,k,n])=>`<option value="${e(s+'.'+k)}">${e(n+' · '+k)}</option>`).join('')}</select></label>`:''}
   <button type="button" class="button secondary" data-chat="solve-parameter" data-key="${e(p.id)}">${tr('viewDelta')}</button></div>`;
 }).join('')}</details></section>`;
}
export function parameterPatch(task,key,target){
 const form=target.closest('.term-editor'),field=form.querySelector('[data-edit-param]');
 if(!field.reportValidity())return null;
 const p=task.conditions.find(v=>v.id===key);
 const patch={value:p.type==='boolean'?field.value==='true':field.value};
 if(['integer','number'].includes(p.type)&&!/^[-+−]?[0-9]+(?:[ \u00a0\u202f][0-9]{3})*(?:[,.][0-9]+)?$/.test(field.value.trim())){
  field.setAttribute('aria-invalid','true');form.querySelector('.param-error').textContent=t('solve.wrongNumber',task.dialogue?.response_language);field.focus();return null;
 }
 const op=form.querySelector('[data-edit-op]'),link=form.querySelector('[data-edit-link]')?.value;
 if(op&&op.value!==p.operator)patch.operator=op.value;
 if(link){const [step,input]=link.split('.');patch.consumers=[{step,input}];}
 return {parameter:key,expected:p.value,patch};
}
function sourceName(task,v){
 if(v.field)return task.files.find(f=>f.field===v.field)?.name||v.field;
 if(v.parameter){
  const p=task.conditions.find(p=>p.id===v.parameter);
  return p?p.label+' · '+(v.part==='operator'?operator[p.operator]:p.value):v.parameter;
 }
 const label=task.plan.steps.find(s=>s.id===v.step.id)?.goal||v.step.id;
 return v.step.output==='result'?label:label+' · '+v.step.output;
}
export function sources(item,task){
 return Object.entries(item.sources||{}).filter(([,options])=>options.length).map(([name,options])=>
  `<label class="term-source">${e(name)}<select data-source-port="${e(name)}" ${item.required.includes(name)?'required':''}>
   ${options.length>1||options[0]?.parameter||!item.required.includes(name)?`<option value="">${tr('chooseInput')}</option>`:''}
   ${options.map(v=>`<option value="${e(JSON.stringify(v))}">${e(sourceName(task,v))}</option>`).join('')}
  </select></label>`).join('');
}
