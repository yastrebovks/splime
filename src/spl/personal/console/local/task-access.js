import {ui as interfaceText} from './ui-copy.js';
import {ui} from './ui-copy.js';
import {escapeText as e} from './client.js';
import {humanBytes} from './density.js';
const names={'asr.transcribe':'Transcribe','audio.diarize':'Find speakers','ocr.document':'Read text','vision.describe':'Describe image','tts.speak':'Read aloud','image.remove_background':'Remove background','image.generate':'Create image','image.edit':'Edit image','image.upscale':'Upscale','text.rerank':'Rerank'};
const limitNames={max_calls:'Calls',max_audio_seconds:'Audio seconds',max_pages:'Pages',max_images:'Images',max_pixels:'Pixels',max_tokens:'Tokens',max_characters:'Text characters',max_documents:'Documents'};
export function executionMode(f){return f?.trust_mode==='docker_sandbox'?'Docker sandbox · no host fallback':f?.trust_mode==='host_consented_code'?'On this computer · exact version consent · not isolated':f?.trust_mode==='trusted_local'?'On this computer · owner Function · not isolated':'Execution mode needs review';}
export function taskAccessReview(access,models=[],tool={}){
 if(!access)return `<p>${interfaceText("No model access.")}</p>`;
 const profile=id=>{if(id==='auto')return 'Auto · resolved and pinned when the run starts';const m=models.find(m=>m.id===id),execution=m?.selected_execution,where=execution?.placement==='docker'?'Docker':execution?.placement==='host'?'On this computer':'';return (m?.title||id)+(where?' · '+where+(execution.runtime_backend?' · '+execution.runtime_backend:''):'');};
 const rules=Object.entries(access.tasks||{}).map(([task,rule])=>{
  const selected=tool.task_profile&&tool.task_profile!=='auto'?[tool.task_profile]:rule.profiles;
  return `<section><h4>${e(names[task]||task)}</h4><p>Profiles: ${e(selected.map(profile).join(', '))}</p><p>${Object.entries(rule).filter(([k])=>k in limitNames).map(([k,v])=>e(limitNames[k])+': '+e(Math.min(v,tool.task_limits?.[k]??v))).join(' · ')}</p></section>`;
 }).join('');
 return `<div aria-label="${interfaceText("Approved model access")}"><p>Total model calls: ${e(access.max_calls??access.calls)} · total tokens: ${e(access.max_tokens??access.tokens)}</p>${(access.profiles||[]).length?`<p>Chat profiles: ${e(access.profiles.map(profile).join(', '))}</p>`:''}${rules}<p>${interfaceText("Profiles and revisions are fixed before execution. These permissions do not authorize a new placement.")}</p></div>`;
}
export function toolReview(tools,functions,models){return tools.map(t=>{
 if(t.engine==='mcp')return `<article><h4>${e(t.name)} · MCP</h4><p>${e(ui('Review each call before sending data.'))}</p></article>`;
 const f=functions.find(f=>f.function_ref?.version_id===t.function_ref?.version_id);
 return `<article><h4>${e(t.name)}</h4><p>${t.approval==='auto'?'Allow automatically':'Ask each time'}</p>${f?`<p><a href="#function/${e(f.id)}">${e(f.name)} · Version ${e(f.version)}</a></p><p>${e(executionMode(f))}</p>${taskAccessReview(f.model_access,models,t)}<details><summary>${interfaceText("Exact Function identity")}</summary><p>${e(f.function_ref.version_id)} · source ${e(f.source_digest||f.source_sha256||'See Function source')}</p></details>`:`<p>${e(t.engine==='worker'?'Advanced VM tool · exact approved profile required':'This Function version is unavailable. Review it before running this Agent.')}</p>`}</article>`;
 }).join('')||`<p>${e(ui('No declared Functions.'))}</p>`;}
export function externalCall(p){return !!(p?.engine==='mcp'||p?.review?.destination);}
export function pendingTaskReview(p){const r=p?.review;if(!r)return '';if(externalCall(p))return `<section class="process-mcp-review"><h4>${e(r.name)}</h4><p>${e(ui('Destination'))} · <bdi>${e(r.destination)}</bdi></p>
 <pre class="local-text" tabindex="0" aria-label="${e(ui('Tool arguments'))}">${e(JSON.stringify(p.arguments||{},null,2))}</pre></section>`;return `<section aria-label="${interfaceText("Pinned Function access")}"><p><a href="#function/${e(r.version_id)}">${e(r.name)} · Version ${e(r.version)}</a></p><p>${e(executionMode(r))}</p>${taskAccessReview(r.model_access,r.profiles)}${(r.profiles||[]).map(m=>`<p>${e(m.title)} · ${m.placement==='host'?'On this computer · not isolated':m.placement==='docker'?'Docker':'Placement needs consent'} · revision <code>${e(m.revision)}</code></p>`).join('')}<p>${interfaceText("Source")} <code>${e(r.source_digest||'See exact Function source')}</code></p></section>`;}
const mediaLimit=t=>t==='ocr.document'?'max_pages':t==='text.rerank'?'max_documents':t==='tts.speak'?'max_characters':t==='vision.describe'||t.startsWith('image.')?'max_images':'max_audio_seconds';
export function accessInput(target,access){
 const task=target.dataset?.accessTask,key=target.dataset?.accessKey;if(!task||!access)return false;
 access.tasks=access.tasks||{};
 if(key==='enabled'){if(target.checked)access.tasks[task]={profiles:['auto'],max_calls:1,[mediaLimit(task)]:task==='text.rerank'?64:task==='tts.speak'?32768:task==='ocr.document'?5:task==='vision.describe'||task.startsWith('image.')?1:120,...(['vision.describe','ocr.document','text.rerank'].includes(task)?{max_tokens:8192}:{}),...(task.startsWith('image.')?{max_pixels:16777216}:{}),...(task==='text.rerank'?{max_characters:65536}:{})};else delete access.tasks[task];if(target.checked&&['vision.describe','ocr.document','text.rerank'].includes(task))access.tokens=Math.max(access.tokens||0,8192);return 'render';}
 const rule=access.tasks[task];if(!rule)return false;
 rule[key]=key==='profiles'?Array.from(target.selectedOptions).map(o=>o.value):Number(target.value);return true;
}
export function accessFields(access,models){return `<fieldset><legend>${interfaceText("Task permissions")}</legend>${Object.entries(names).map(([task,name])=>{const rule=access.tasks?.[task];return `<details ${rule?'open':''}><summary>${name}</summary><label><input type="checkbox" data-access-task="${task}" data-access-key="enabled" ${rule?'checked':''}>Allow ${name.toLowerCase()}</label>${rule?`<label>${interfaceText("Allowed profiles (select one or more)")}<select multiple data-access-task="${task}" data-access-key="profiles"><option value="auto" ${rule.profiles.includes('auto')?'selected':''}>${interfaceText("Auto · resolved and pinned when the Function starts")}</option>${models.filter(m=>task in (m.tasks||{})).map(m=>`<option value="${e(m.id)}" ${rule.profiles.includes(m.id)?'selected':''}>${e(m.title)} · ${e(({ready:'Ready',in_cache:'In cache',not_downloaded:'Not downloaded',needs_setup:'Needs setup',verifying:'Verifying',setting_up:'Setting up',failed:'Needs attention'})[m.state]||'Not ready')}</option>`).join('')}</select></label>${['max_calls',mediaLimit(task),...(task.startsWith('image.')?['max_pixels']:task==='text.rerank'?['max_characters']:[]),...(['vision.describe','ocr.document','text.rerank'].includes(task)?['max_tokens']:[])].map(key=>`<label>${e(limitNames[key])}<input type="number" min="1" step="1" data-access-task="${task}" data-access-key="${key}" value="${rule[key]||1}"></label>`).join('')}`:''}</details>`;}).join('')}<p>Task calls share the total call and token budgets. Auto is pinned before execution; it cannot expand these approved permissions.</p></fieldset>`;}
export function taskToolFields(functions,models,definition,visible){
 return `<fieldset id="agent-task-tools" role="tabpanel" aria-labelledby="agent-task-tab" ${visible?'':'hidden'}><legend>${interfaceText("Task tools")}</legend><p>${interfaceText("Select approved Task Functions. Profiles and their revisions are pinned when this Agent starts.")}</p>${functions.filter(f=>Object.keys(f.model_access?.tasks||{}).length).map(f=>{
  const selected=definition.tools.find(t=>t.function_ref?.version_id===f.function_ref.version_id),rules=Object.values(f.model_access.tasks);let profiles=rules[0].profiles.filter(p=>rules.every(r=>r.profiles.includes(p)||r.profiles.includes('auto')));profiles=[...new Set(['auto',...profiles,...(rules.every(r=>r.profiles.includes('auto'))?models.filter(m=>Object.keys(f.model_access.tasks).every(t=>t in (m.tasks||{}))).map(m=>m.id):[])])];
  const keys=['max_calls','max_audio_seconds','max_pages','max_images','max_pixels','max_characters','max_documents','max_tokens'].filter(k=>rules.every(r=>r[k]));
  return `<section class="local-card"><label><input type="checkbox" name="function" value="${e(f.id)}" ${selected?'checked':''}>${e(f.name)} · Version ${f.version}${f.code_placement?' · Outside sandbox':''}</label><p>${e(Object.keys(f.model_access.tasks).map(t=>names[t]||t).join(' → '))}</p><label>Approval for ${e(f.name)}<select name="policy-${e(f.id)}"><option value="ask" ${selected?.approval!=='auto'?'selected':''}>${interfaceText("Ask each time")}</option><option value="auto" ${selected?.approval==='auto'?'selected':''}>${interfaceText("Allow automatically")}</option></select></label>${selected?`<label>${interfaceText("Task profile")}<select data-agent-task-profile="${e(f.id)}">${profiles.map(p=>`<option value="${e(p)}" ${(selected.task_profile||'auto')===p?'selected':''}>${e(p==='auto'?'Auto · pinned at run start':models.find(m=>m.id===p)?.title||p)}</option>`).join('')}</select></label>${keys.map(k=>`<label>${e(limitNames[k]||k)}<input type="number" min="1" max="${Math.min(...rules.map(r=>r[k]))}" value="${selected.task_limits?.[k]||Math.min(...rules.map(r=>r[k]))}" data-agent-task-limit="${k}" data-agent-task-function="${e(f.id)}"></label>`).join('')}<p>${interfaceText("Memory is checked against the shared pool before each model starts. Shared profiles reuse a resident instance.")}</p>`:''}${selected?.approval==='auto'&&f.side_effects!==false?`<label><input type="checkbox" name="confirm-auto-${e(f.id)}">I confirm that ${e(f.name)} may cause side effects and may run automatically.</label>`:''}</section>`;
 }).join('')||'<p>No approved Task Functions. Add a recipe from Library → Recipes, review its model access and approve the Function first.</p>'}</fieldset>`;
}
export function taskToolInput(target,screen){
 const id=target.dataset?.agentTaskProfile||target.dataset?.agentTaskFunction;if(!id)return false;
 const f=screen.functions.find(f=>f.id===id),tool=screen.edit.tools.find(t=>t.function_ref?.version_id===f.function_ref.version_id);if(!tool)return false;
 if(target.dataset.agentTaskProfile)tool.task_profile=target.value;else tool.task_limits={...tool.task_limits,[target.dataset.agentTaskLimit]:Number(target.value)};return true;
}


export function agentModelMemory(definition,functions,models){
 const main=models.find(m=>m.id===definition.model_profile),size=m=>m?.fit?.terms?.resident_bytes;
 const resident=size(main),candidates=new Map();let unknown=!Number.isFinite(resident)||resident<=0;
 const add=m=>{if(!m){unknown=true;return;}if(m.id!==main?.id)candidates.set(m.id,m);};
 for(const tool of definition.tools||[]){
  const f=functions.find(f=>f.function_ref?.version_id===tool.function_ref?.version_id);
  if(!f){unknown=true;continue;}
  const access=f.model_access||{};
  for(const id of access.profiles||[]){
   if(id==='auto'){const ready=models.filter(m=>m.state==='ready'&&m.tasks?.chat);if(!ready.length)unknown=true;ready.forEach(add);}
   else add(models.find(m=>m.id===id));
  }
  for(const [task,rule] of Object.entries(access.tasks||{})){
   if(tool.task_profile&&tool.task_profile!=='auto')add(models.find(m=>m.id===tool.task_profile));
   else if(rule.profiles.includes('auto')){const ready=models.filter(m=>m.state==='ready'&&m.tasks?.[task]);if(!ready.length)unknown=true;ready.forEach(add);}
   else rule.profiles.forEach(id=>add(models.find(m=>m.id===id)));
  }
 }
 const sizes=[...candidates.values()].map(size);if(sizes.some(n=>!Number.isFinite(n)||n<=0))unknown=true;
 const largest=Math.max(0,...sizes.filter(n=>Number.isFinite(n)&&n>0));
 return {resident_bytes:resident,largest_on_demand_bytes:largest,total_bytes:unknown?null:resident+largest,unknown,profiles:[...candidates.keys()]};
}
export function agentMemoryView(definition,functions,models){
 const estimate=agentModelMemory(definition,functions,models);
 return `<section aria-label="${e(ui('Agent model'))} memory"><h3>${e(ui('Estimated model memory'))}</h3>${estimate.unknown?`<p>${e(ui('Not assessed for every selected profile. Set up the task models and review Resources before running.'))}</p>`:`<p>${e(ui('Agent model'))}: ${humanBytes(estimate.resident_bytes)} + ${e(ui('largest additional on-demand tool model'))}: ${humanBytes(estimate.largest_on_demand_bytes)} = ${humanBytes(estimate.total_bytes)}.</p>`}<p>${e(ui('A shared model is counted once. Auto uses the largest currently Ready allowed candidate in this preview and pins an exact profile at run start. Task inputs and Function workers are checked separately by the shared admission before dispatch.'))}</p></section>`;
}
