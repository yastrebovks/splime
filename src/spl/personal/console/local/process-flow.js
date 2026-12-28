/** Shared, read-only execution timeline. Only a confirmed end can be green. */
import {escapeText as e} from './client.js';
import {icon} from '../icons.js';
import {t} from './studio-messages.js';

export const flowText=key=>e(t('flow.'+key));
const tr=flowText;
export function stepState(row){
 const state=row.state;
 if(state==='succeeded'||state==='reused'){
  if(!row.end_confirmed)return ['active','finishing'];
  return ['complete',state==='reused'?'reused':'complete'];
 }
 if(['running','executing','preparing','starting','loading','generating'].includes(state))return ['active','running'];
 if(state==='awaiting_approval')return ['waiting','decision'];
 if(['queued','waiting_resources','waiting_for_answer','paused','cancelling','waiting'].includes(state))
  return ['waiting',state==='cancelling'?'stopping':state==='paused'?'paused':state==='waiting_for_answer'?'decision':'queued'];
 if(['failed','timed_out','interrupted','recovery_required','unknown','outcome_unknown'].includes(state))
  return ['error',['failed','timed_out','interrupted'].includes(state)?'failed':'unknown'];
 if(state==='cancelled')return ['skipped','cancelled'];
 if(state?.startsWith('skipped'))return ['skipped','skipped'];
 return ['future',state==='pending'?'pending':''];
}
export function stepTitle(rows,id){
 const i=rows.findIndex(x=>x.id===id);
 return i<0?e(id):`${i+1}. ${e(rows[i].goal||rows[i].name||id)}`;
}
export function showValue(value){
 return e(typeof value==='string'?value:JSON.stringify(value,null,2)??'');
}
export function stepFlow(rows,runId){
 if(!rows?.length)return '';
 const completed=rows.filter(r=>stepState(r)[0]==='complete').length;
 const latest=rows.findLastIndex(r=>stepState(r)[0]==='complete'&&r.excerpt!=null);
 const showLatest=!rows.some(r=>['active','waiting','error'].includes(stepState(r)[0]));
 const progress=`<div class="flow-progress"><span>${tr('progress')}</span><progress aria-label="${tr('progress')}" value="${completed}" max="${rows.length}"></progress><strong>${completed} / ${rows.length}</strong></div>`;
 const steps=rows.map((row,i)=>{
  const [tone,label]=stepState(row);
  const name=row.title||row.name||row.id;
  const executor=row.executor&&row.executor!==name?row.executor:'';
  const sub=executor?`<span class="flow-meta">${e(executor)}</span>`:'';
  const status=`<span class="flow-status">${label?tr(label):e(row.state)}</span>`;
  const title=`<span class="flow-step-no" aria-hidden="true">${i+1}</span><span class="flow-step-text"><strong>${e(name)}</strong>${sub}</span>${status}`;
  const value=row.excerpt!=null&&row.excerpt!==''?`<pre tabindex="0" aria-label="${tr('result')}">${showValue(row.excerpt)}</pre>`:'';
  const fields=Object.entries(row.parameters||{});
  const params=fields.length?`<dl class="flow-values">${fields.map(([k,v])=>`<div><dt>${k==='task'?tr('instruction'):e(k)}</dt><dd>${showValue(v)}</dd></div>`).join('')}</dl>`:'';
  const reason=row.state==='skipped_condition'?'skippedCondition':row.state==='skipped_dependency'?'skippedDependency':null;
  const contents=value+(value&&params?`<details class="flow-inputs"><summary>${tr('inputs')}</summary>${params}</details>`:params);
  const key='flow-'+runId+'-'+row.id;
  const body=contents?`<details class="flow-step" data-render-key="${e(key)}-${tone}" ${showLatest&&i===latest?'open':''}>
   <summary class="flow-head">${title}${icon('chevron')}</summary><div class="flow-body">${contents}</div></details>`
   :`<div class="flow-head" tabindex="-1">${title}</div>`;
  return `<li data-render-key="${e(key)}" data-tone="${tone}" ${tone==='active'?'aria-current="step"':''}>${body}${reason?`<p>${e(t('solve.'+reason))}</p>`:''}${row.extras||''}</li>`;
 }).join('');
 return `<div class="flow-timeline">${progress}<ol class="flow-list" role="list">${steps}</ol></div>`;
}
