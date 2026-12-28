import {ui as interfaceText} from './ui-copy.js';
/** Explicit saved-version management scope; never inferred from a model reply. */
import {escapeText as e} from './client.js';
import {t} from './studio-messages.js';
import {modelStatus} from './model-selector.js';
import {editorHelp} from './agent-editor-help.js';

export const emptyManagement=()=>({version:1,approval:'ask',auto_confirmed:false,allow_create:false,allow_run:false,allow_automation:false,allow_agent_drafts:false,functions:[],agents:[],processes:[],sources:[],models:[]});
const key=(kind,value)=>kind==='processes'?`${value.id}:${value.version}`:kind==='sources'?`${value.source_id}:${value.revision}`:kind==='models'?`${value.profile}:${value.revision}`:value;
const kinds=['functions','agents','processes','sources','models'];
export const isManagementTool=name=>['splime_catalog','splime_process','spl_propose_agent','spl_pin_home','spl_schedules','spl_schedule_create','spl_schedule_change'].includes(name);
const names={functions:'management.functions',agents:'management.agents',processes:'management.processes',sources:'management.sources',models:'management.models'};
const ref=(kind,row)=>kind==='functions'||kind==='agents'?row.id:kind==='processes'?{id:row.id,version:row.saved_version}:kind==='sources'?{source_id:row.id,revision:row.revision}:{profile:row.profile,revision:row.version};
/** Executable saved local variants, not the public catalogue or another runtime. */
export function managementModelRows(screen){
 return [...new Map((screen.models||[]).filter(p=>p.revision&&!p.pending_import&&p.task_runtime_available!==false&&
  (p.kind==='chat'?['chat']:Object.keys(p.tasks||{})).some(task=>task!=='text.embed'&&modelStatus(p,task).ready))
  .map(p=>[p.id,{profile:p.id,version:p.revision,name:p.display_name||p.title||p.name||p.id}])).values()];
}
export function useCodeManagementDefaults(screen){
 const d=screen.edit,p=d.manage_splime||(d.manage_splime=emptyManagement());
 p.approval='ask';p.auto_confirmed=false;p.allow_create=true;p.allow_run=true;
 const main=managementModelRows(screen).find(row=>row.profile===d.model_profile);
 if(main&&!p.models.some(value=>key('models',value)===key('models',ref('models',main))))p.models.push(ref('models',main));
 for(const tool of d.tools||[]){const f=(screen.functions||[]).find(f=>f.function_ref?.version_id===tool.function_ref?.version_id);if(f&&!p.functions.includes(f.id))p.functions.push(f.id);}
 screen.managementDefaultsNotice=true;screen.loadManagement?.();
}
function choices(screen,kind){
 const c=screen.managementCatalog||{},rows=kind==='models'?managementModelRows(screen):kind==='functions'?screen.functions||[]:kind==='agents'?(screen.items||[]).filter(a=>a.state==='approved'):c[kind]||[];
 const available=rows.filter(row=>kind!=='processes'||row.saved_version>0).map(row=>({value:ref(kind,row),
  label:(row.name||row.title||row.profile||t('management.savedSelection'))+(kind==='models'?'':' · '+t('management.version')+' '+(row.saved_version||row.revision||row.version||'')),
  main:kind==='models'&&row.profile===screen.edit?.model_profile,
  detail:kind==='sources'?[...(row.kind==='file'?[row.artifact?.display_filename||row.artifact?.filename]:row.kind==='files'?(row.items||[]).map(item=>item.display_filename||item.filename):[]),row.id?.slice(-8)].filter(Boolean).join(' · '):null}));
 if(kind==='models')available.sort((a,b)=>Number(b.main)-Number(a.main)||a.label.localeCompare(b.label));
 const selected=screen.edit?.manage_splime?.[kind]||[];
 for(const value of selected)if(!available.some(row=>key(kind,row.value)===key(kind,value)))available.push({value,label:t('management.savedSelection'),retained:true});
 return available;
}

export function managementInput(screen,target){
 const d=screen.edit;if(!d)return false;
 if(target.name==='enable_splime_management'){
  screen.managementDefaultsNotice=false;
  if(target.checked){d.manage_splime=emptyManagement();screen.loadManagement?.();}else delete d.manage_splime;
  screen.h.render();return true;
 }
 const p=d.manage_splime,field=target.dataset?.managementField,kind=target.dataset?.managementScope;
 if(!p||!field&&!kind)return false;
 if(kind){
  if(!kinds.includes(kind))return false;
  const value=JSON.parse(target.value),selected=p[kind].filter(v=>key(kind,v)!==key(kind,value));
  if(target.checked)selected.push(value);p[kind]=selected;p.auto_confirmed=false;screen.managementDefaultsNotice=false;
 }else if(field==='approval'){
  if(!['ask','auto'].includes(target.value))return false;
  p.approval=target.value;p.auto_confirmed=false;
 }else if(['allow_create','allow_run','allow_automation','allow_agent_drafts','auto_confirmed'].includes(field)){
  p[field]=target.checked;if(field!=='auto_confirmed')p.auto_confirmed=false;screen.managementDefaultsNotice=false;
 }else return false;
 screen.h.render();return true;
}

/** One page per explicit request, only metadata. A retired editor cannot accept it. */
export async function loadManagementCatalog(screen,kind){
 const c=screen.managementCatalog||(screen.managementCatalog={processes:[],sources:[],models:[],offsets:{},more:{}});
 if(c.loading)return;
 const edit=screen.edit,owner=screen.h.owner?.(),intent=screen.editorIntent;
 const valid=()=>screen.edit===edit&&screen.editorIntent===intent&&screen.h.owns(owner)&&screen.managementCatalog===c;
 c.loading=true;c.error='';screen.h.render();
 try{
  c.models=managementModelRows(screen);c.more.models=false;
  const requested=(kind?[kind]:['processes','sources']).filter(name=>name!=='models');
  const pages=await Promise.all(requested.map(async name=>{
   const offset=c.offsets[name]||0,path=name==='sources'?'/sources':'/processes';
   return {name,offset,page:await screen.client.call(path+'?limit=24&offset='+offset)};
  }));
  if(!valid())return;
  for(const {name,offset,page} of pages){
   const rows=page.items||page.sources||page.operations||[];
   const additions=name==='models'?rows.filter(row=>['text','native'].includes(row.kind)):rows;
   const merged=new Map(c[name].map(row=>[key(name,ref(name,row)),row]));
   for(const row of additions)merged.set(key(name,ref(name,row)),row);
   c[name]=[...merged.values()];c.offsets[name]=offset+rows.length;c.more[name]=Boolean(page.has_more);
   if(page.has_more&&!rows.length)throw Error('management_page_did_not_advance');
  }
 }catch(error){if(valid()&&!screen.client.isSessionLoss(error))c.error=error.publicMessage||t('management.loadFailed');}
 finally{c.loading=false;if(valid())screen.h.render();}
}

const scopeHelp={
 functions:'Approved Functions that this Agent may put into a process. Calling a Function in conversation is configured under Functions above.',
 agents:'Other approved Agents that may be used as process operations. This does not replace the main Agent model.',
 processes:'Saved processes this Agent may inspect and run. Select exact versions; creating a new draft does not approve its code.',
 sources:'Saved files and values this Agent may read. Each selected source version stays fixed for reproducible runs.',
 models:'Additional models the Agent may use inside processes, for example image understanding or speech. The main model above still reasons and replies. Select several only when the workflow needs them; this selection does not load them into memory.'
};
function scopeChoices(screen,kind,p){
 const rows=choices(screen,kind),available=rows.filter(row=>!row.retained),retained=rows.filter(row=>row.retained);
 const choice=row=>`<label class="agent-choice agent-scope-choice"><input type="checkbox" data-management-scope="${kind}" value="${e(JSON.stringify(row.value))}" ${p[kind].some(v=>key(kind,v)===key(kind,row.value))?'checked':''}><span>${e(row.label)}${row.detail?`<small>${e(row.detail)}</small>`:''}${row.main?`<small class="agent-main-model">${interfaceText("Agent’s main model")}</small>`:''}${kind==='models'?`<small class="agent-scope-revision">Revision ${e(String(row.value.revision).slice(0,12))}…</small>`:''}${row.retained?`<small>${e(JSON.stringify(row.value))}</small>`:''}</span></label>`;
 return `${available.map(choice).join('')||`<p class="field-help">${e(kind==='models'?'No ready local models. Set up a model in My models, then refresh this list.':t('management.none'))}</p>`}${retained.length?`<section class="agent-retained-scope"><h4>${interfaceText("Previously selected · unavailable")}</h4><p class="field-help">These exact versions are retained from this draft. Clear a checkbox to remove one; no replacement is chosen automatically.</p>${retained.map(choice).join('')}</section>`:''}`;
}
export function managementEditor(screen){
 const p=screen.edit?.manage_splime,c=screen.managementCatalog||{};
 return `<fieldset class="agent-management"><legend>${e(t('management.title'))}</legend>${editorHelp('management','Process permissions','Let this Agent assemble and run workflows using only the exact objects selected below. Ask each time keeps proposed changes reviewable. Saving and approving an Agent are separate actions.')}<label class="agent-choice"><input type="checkbox" name="enable_splime_management" ${p?'checked':''}>${e(t('management.enable'))}</label><p class="field-help">${e(t('management.help'))}</p>${p?`${screen.managementDefaultsNotice?`<p class="agent-permission-notice" role="status">${interfaceText("Code workflow defaults added to this draft: create process drafts and run processes, with Ask each time. Review the exact model and Function selections below, and choose source versions explicitly. Review this scope before creating and approving the Agent version.")}</p>`:''}<label for="management-approval">${e(t('management.approval'))}</label><select id="management-approval" data-management-field="approval"><option value="ask" ${p.approval==='ask'?'selected':''}>${e(t('management.ask'))}</option><option value="auto" ${p.approval==='auto'?'selected':''}>${e(t('management.auto'))}</option></select><div class="local-section-stack">${[['allow_create','management.create'],['allow_run','management.run'],['allow_automation','management.automation'],['allow_agent_drafts','management.agentDrafts']].map(([field,label])=>`<label class="agent-choice"><input type="checkbox" data-management-field="${field}" ${p[field]?'checked':''}>${e(t(label))}</label>`).join('')}</div>${p.approval==='auto'?`<label class="agent-choice"><input type="checkbox" data-management-field="auto_confirmed" ${p.auto_confirmed?'checked':''}>${e(t('management.autoConsent'))}</label>`:''}<p class="field-help">${e(t('management.scopeHelp'))}</p>${c.error?`<p role="alert">${e(c.error)}</p>`:''}${kinds.map(kind=>`<details data-render-key="management-${kind}" class="agent-scope"><summary>${e(kind==='models'?'Models available to processes':t(names[kind]))}<span class="agent-selection-count">${e(p[kind].length)} ${e(t('management.selected'))}</span></summary><p class="field-help">${e(scopeHelp[kind])}</p>${scopeChoices(screen,kind,p)}${c.more?.[kind]?`<button class="button secondary" type="button" data-agent-action="management-more" data-id="${kind}" ${c.loading?'disabled':''}>${e(t('management.more'))}</button>`:''}</details>`).join('')}<button class="button secondary" type="button" data-agent-action="management-refresh" ${c.loading?'disabled':''}>${e(c.loading?t('management.loading'):t('management.load'))}</button>${managementSummary(p)}</fieldset>`:''}`;
}

export function managementSummary(p){
 if(!p)return '';
 return `<section aria-label="${e(t('management.scope'))}"><h3>${e(t('management.title'))}</h3><p>${e(p.approval==='auto'?t('management.auto'):t('management.ask'))}. ${e(t('management.summaryHelp'))}</p><ul>${kinds.map(kind=>`<li>${e(t(names[kind]))}: ${e(p[kind]?.length||0)}</li>`).join('')}</ul><p>${[['allow_create','management.create'],['allow_run','management.run'],['allow_automation','management.automation'],['allow_agent_drafts','management.agentDrafts']].filter(([field])=>p[field]).map(([,label])=>e(t(label))).join(' · ')||e(t('management.readOnly'))}</p><details><summary>${e(t('management.exactScope'))}</summary><pre class="local-text">${e(JSON.stringify(p,null,2))}</pre></details></section>`;
}

export function isManagementPending(p){return Boolean(p&&(p.kind?.startsWith('process_')||p.kind?.startsWith('splime_')||p.kind==='agent_draft'||p.review?.management));}
function requirementsView(requirements,operations){
 if(!requirements&&!operations?.length)return '';
 const r=requirements||{},rows=[];
 for(const [key,label] of [['functions','management.functions'],['agents','management.agents'],['models','management.models'],['sources','management.sources']])if(Array.isArray(r[key]))rows.push(`<li>${e(t(label))}: ${e(r[key].length)}</li>`);
 for(const key of ['code','environment','network','inputs','models'])if(typeof r[key]==='string')rows.push(`<li>${e(r[key].slice(0,360))}${r[key].length>360?'…':''}</li>`);
 for(const operation of operations||[])rows.push(`<li>${e(operation.name||operation.kind||t('management.savedSelection'))}${operation.version!==undefined?' · '+e(t('management.version'))+' '+e(operation.version):''}</li>`);
 return `<h5>${e(t('management.requirements'))}</h5><ul>${rows.join('')}</ul><p>${e(t('management.requirementDetails'))}</p>`;
}
export function managementReview(p){
 if(!isManagementPending(p))return '';
 const review=p.review||{},target=review.target,calendar=review.calendar,definition=review.definition;
 return `<section class="agent-management-review" aria-label="${e(t('management.review'))}"><h4>${e(t('management.review'))}</h4><p>${e(review.summary||p.summary||p.name||t('management.proposal'))}</p><p>${e(t('management.reviewHelp'))}</p>${target&&typeof target==='object'?`<p>${e(target.name||target.kind||'')} · ${e(t('management.version'))} ${e(target.version??'')}</p>${target.timeout?`<p>${e(t('management.timeCap'))}: ${e(target.timeout)} s</p>`:''}${target.budgets?`<p>${e(t('management.budgets'))}: ${e(Object.entries(target.budgets).map(([key,value])=>key.replaceAll('_',' ')+': '+value).join(' · '))}</p>`:''}`:''}${calendar?`<p>${e(t('management.calendar'))}: ${e(calendar.kind)} · ${e(calendar.timezone)} · ${e(calendar.local_time)}</p>`:''}${review.preview?`<p>${e(t('management.nextTimes'))}</p><ul>${review.preview.map(slot=>`<li>${e(slot.local)} · ${e(slot.timezone)} · UTC${e(slot.offset)}</li>`).join('')}</ul>`:''}${review.expires_at?`<p>${e(t('management.expires'))}: ${e(review.expires_at)}</p>`:''}${definition?`<p>${e(t('management.unapprovedDraft'))}: ${e(definition.name)} · ${e(definition.model_profile)}</p>${managementSummary(definition.manage_splime)}`:''}${requirementsView(review.requirements,review.operations)}${managementLinks(p)}<details><summary>${e(t('management.exactProposal'))}</summary><pre class="local-text">${e(JSON.stringify({base_revision:p.expected_revision??review.expected_revision,arguments:p.arguments,...review,changes:p.changes??review.changes},null,2))}</pre></details></section>`;
}

const uuid=value=>typeof value==='string'&&/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/.test(value);
export function managementLinks(value={}){
 const process=value.process_id||value.review?.process_id,run=value.process_run_id;
 return `${uuid(process)?`<a class="button secondary" href="#studio/process/${e(process)}${uuid(run)?'?run='+e(run):''}">${e(t('management.openProcess'))}</a>`:''}${uuid(value.agent_draft_id)?`<a class="button secondary" href="#agent/${e(value.agent_draft_id)}">${e(t('management.openAgentDraft'))}</a>`:''}${uuid(value.schedule_id)?`<a class="button secondary" href="#schedules">${e(t('management.openSchedules'))}</a>`:''}`;
}
