import {ui as interfaceText} from './ui-copy.js';
/** Owner lifecycle and explicit ordinary Tasks; no browser-created ready flag. */
import {escapeText as e,operationKey} from './client.js';
const KEY='splime.solution85.intent.v1',SOURCE_KEY='splime.solution85.source.v1';
const DEFINITIVE=new Set(['revision_conflict','invalid_schema','pin_missing','scope_denied','summary_changed','solution_archived','solution_not_tested','solution_approval_stale','solution_not_approved']);
const definitive=err=>[409,422].includes(err.status)&&DEFINITIVE.has(err.code);
const ref=b=>({id:b.id,revision:b.revision,digest:b.saved.manifest.digest});
function scope(s){const x=s.client.session;return x&&[x.installation_id,x.project_id,x.owner_id].join(':');}
function search(s){
 const x=s.client.session,key=JSON.stringify([s.client.epoch,x?.installation_id,x?.project_id,x?.owner_id,x?.generation,x?.session_nonce]);
 if(s.search85?.scope!==key)s.search85={scope:key,query:'',arguments:'{}',busy:false,message:'',result:null};
 return s.search85;
}
function persist(key,value){try{sessionStorage.setItem(key,JSON.stringify(value));}catch{throw {code:'local_intent_storage_unavailable',status:503};}}
function source(s){
 if(s.source85)return s.source85;
 let b={entry:'',name:'',nameAuto:true,text:'',description:'',inspection:null,message:'',pending:null,busy:false,guided:null,task:null};
 try{const v=JSON.parse(sessionStorage.getItem(SOURCE_KEY));if(v&&v.version!==2)sessionStorage.removeItem(SOURCE_KEY);else if(v?.scope===scope(s)&&v.version===2){b.recover85=v.operations?.length?v.operations:null;if(v.source_receipt){b.sourceRef85=v.source_receipt;b.recover85=[...(b.recover85||[]).filter(x=>x.id!==v.source_receipt),{kind:'source',id:v.source_receipt}];}b.task=v.task||null;b.restoreGuideIntent85=v.guide_intent||null;b.guideOutcome85=v.guide_outcome||null;}}catch{try{sessionStorage.removeItem(SOURCE_KEY);}catch{}}
 return s.source85=b;
}
function saveSource(s,b){
 const operations=[b.pending&&{kind:'source',id:b.pending.operation_id},b.importPending&&{kind:'source',id:b.importPending.operation_id},b.guidePending&&{kind:'guide',id:b.guidePending.operation_id}].filter(Boolean);
 if(b.guided?.draft?.id)operations.push({kind:'guide',id:b.guided.draft.id});if(b.recover85)operations.push(...b.recover85);
 persist(SOURCE_KEY,{version:2,scope:scope(s),operations:[...new Map(operations.map(x=>[x.id,x])).values()],guide_intent:b.guideIntent?{key:b.guideIntent.key,draft_id:b.guideIntent.preview.draft.id}:b.restoreGuideIntent85||null,guide_outcome:b.guideOutcome85||null,source_receipt:b.sourceRef85||null,task:b.task||null});
}
function save(s,b){
 const p=b.pending85;
 const pending=p?.kind==='recover-correlation'?p.correlation:p?{kind:p.kind,index:p.index,progress:1,submitted:p.submitted??null,test:p.test||null,attempt:p.attempt||null,key:p.key||null,draft:p.preview?{id:p.preview.draft.id,revision:p.preview.draft.revision,digest:p.preview.request_digest}:null,operations:(p.steps||[]).map(x=>x.body.operation_id)}:null;
 persist(KEY,{version:2,scope:scope(s),id:b.id,digest:b.saved.manifest.digest,pending,attempt:b.attempt85?.attempt?.id||null,last:b.lastOutcome85||null});
}
function restore(s,b){try{const v=JSON.parse(sessionStorage.getItem(KEY));if(v?.version===2&&v.scope===scope(s)&&v.id===b.id&&v.digest===b.saved.manifest.digest){if(v.pending)b.pending85={kind:'recover-correlation',correlation:v.pending};if(v.last)b.lastOutcome85=v.last;}}catch{}}
const refusedAdmission=r=>['rejected','registration_refused'].includes(r?.outcome?.status)&&r.settled===true;
function admissionTask(r){const id=r.task?.id||r.outcome?.task_id;if(r.outcome?.status!=='accepted'||!id||r.settled===false||(r.task?.id&&r.outcome.task_id&&r.task.id!==r.outcome.task_id))throw {code:'receipt_pending',status:503};return id;}
function settledRun(b,p,r){b.lastOutcome85={kind:'run',key:p.key,status:r.outcome.status,reason:r.outcome.reason||null,task_id:r.outcome.task_id||null};b.pending85=null;}
function testSteps(b,p,receipts){
 const request=receipts[0]?.request,meta=p.test;
 if(!Array.isArray(p.operations)||p.operations.length!==3||!p.attempt)throw {code:'identity_mismatch'};
 const id=request?.id||meta?.request,suite=request?.suite_ref||meta?.suite,profile=request?.backend_intent?.profile_digest||meta?.profile;
 if(!id||!suite||!profile||(request&&(request.solution_ref?.id!==b.id||request.solution_ref.revision!==b.revision||request.solution_ref.digest!==b.saved.manifest.digest||request.backend_intent?.family!=='docker-engine-v1.47'||request.planned_resources?.max_tokens!==0||request.planned_resources?.max_active_ms!==30000||request.planned_resources?.max_actions!==6))||(meta&&(meta.request!==id||meta.suite?.id!==suite.id||meta.suite?.revision!==suite.revision||meta.suite?.digest!==suite.digest||meta.profile!==profile)))throw {code:'identity_mismatch'};
 const attempt=receipts[1]?.attempt;
 if(attempt&&(attempt.id!==p.attempt||attempt.request_id!==id))throw {code:'identity_mismatch'};
 return [{path:'/solution-qualification-requests',body:{operation_id:p.operations[0],id,solution_ref:ref(b),suite_ref:suite,backend_intent:{kind:'desired',family:'docker-engine-v1.47',profile_digest:profile},planned_resources:{max_tokens:0,max_active_ms:30000,max_actions:6}}},{path:'/solution-qualification-attempts',body:{operation_id:p.operations[1],id:p.attempt,request_id:id}},{path:'/solution-qualification-attempts/'+p.attempt+'/advance',body:{operation_id:p.operations[2],expected_revision:1}}];
}
export function input85(s,t){
 const f=t.dataset.solutionField;
 if(['search-query85','search-arguments85'].includes(f)){const b=search(s);if(!b.busy){b[f==='search-query85'?'query':'arguments']=t.value;b.result=null;}return true;}
 if(f?.startsWith('source-')){const b=source(s);if(!b.busy&&!b.pending&&!b.guidePending&&!b.importPending){b[f.slice(7)]=t.value;if(f==='source-name')b.nameAuto=false;if(f==='source-text'||f==='source-entry'){void inspectSource85(s,b);}try{saveSource(s,b);}catch{b.message="Could not keep input in this tab.";}}return true;}
 if(['runInput85','runExpected85'].includes(f)){if(s.current()&&!s.edit.busy85&&!s.edit.pending85){s.edit[f]=t.value;s.edit.preview85=null;};return true;}
 return false;
}
async function inspectSource85(s,b){
 const text=b.text,entrypoint=b.entry||null,seq=(b.inspectSequence||0)+1;b.inspectSequence=seq;
 const owner=s.cb.owner(),read=s.read,epoch=s.epoch,target=s.target;
 try{const value=await s.client.call('/solution-sources/inspect',{method:'POST',body:{text,entrypoint}});
 if(b.inspectSequence!==seq||b.text!==text||!s.reading(owner,read,epoch,target))return;
 b.inspection=value;b.entry=value.selected||'';
 if(b.nameAuto)b.name=b.entry;
 s.cb.render();
 }catch(error){if(!s.cb.auth(error,owner)&&b.inspectSequence===seq&&s.reading(owner,read,epoch,target)){b.message='Could not inspect the source. Try again before saving.';s.cb.render();}}
}
export function sourcePage85(s){const b=source(s),functions=b.inspection?.functions||[],selected=functions.find(f=>f.name===b.entry);return `<section class="local-card personal-new-solution"><h2>${interfaceText("New solution")}</h2><p>${interfaceText("Start with a Python function that returns a JSON object.")}</p><div class="local-form"><label for="source-name">${interfaceText("Name")}<input id="source-name" data-solution-field="source-name" maxlength="200" value="${e(b.name)}" placeholder="${interfaceText("From your function name")}" ${b.busy||b.pending?'disabled':''}></label><label for="source-text">${interfaceText("Python source")}<textarea id="source-text" rows="8" maxlength="16384" data-solution-field="source-text" placeholder="def double(n: int = 2) -> dict:\n    return {'value': n * 2}" ${b.busy||b.pending?'disabled':''}>${e(b.text)}</textarea></label>${functions.length>1?`<label for="source-function">${interfaceText("Function to use")}<select id="source-function" data-solution-field="source-entry"><option value="">${interfaceText("Choose a function")}</option>${functions.map(f=>`<option value="${e(f.name)}" ${b.entry===f.name?'selected':''}>${e(f.name)}</option>`).join('')}</select></label>`:''}${selected&&!selected.supported?`<p role="alert">${interfaceText("These parameters are outside the supported input types. Use strings, numbers, booleans or lists of those values.")}</p>`:''}${selected&&!selected.output_supported?'<p>Define a clear dictionary result, such as return {"value": n * 2}, or set the output schema in Advanced after importing.</p>':''}<div class="local-actions"><button class="button primary" type="button" data-solution-action="s85-source" ${b.busy||!b.text.trim()?'disabled':''}>${b.pending?'Check previous import':b.busy?'Importing…':'Create solution'}</button><a href="#library/solutions">${interfaceText("Cancel")}</a></div>${b.recover85?`<button type="button" class="button secondary" data-solution-action="s85-source-recover">${interfaceText("Check previous source import")}</button>`:''}${b.message?`<p role="status">${e(b.message)}</p>`:''}</div><details><summary>${interfaceText("Advanced")}</summary><p>${interfaceText("Import only parses the source. Setup, tests and approval are separate steps before a solution can run.")}</p>${searchPage85(s)}<details><summary>${interfaceText("Local model assistance")}</summary><p>${interfaceText("Creates an ordinary task with exact model and prompt versions. Replies up to 64 tokens remain untrusted. You supply tests and approval separately.")}</p><label>${interfaceText("Description")}<textarea maxlength="512" data-solution-field="source-description" ${b.busy||b.pending?'disabled':''}>${e(b.description)}</textarea></label><button type="button" data-solution-action="s85-guide" ${b.busy||b.pending?'disabled':''}>${interfaceText("Prepare authoring task")}</button>${b.guided?`<p>Prepared task: ${e(b.guided.summary.context.model_pin?.id||"model unavailable")} · policy v${e(b.guided.summary.context.policy_ref?.revision)}. ${e(b.guided.launch.blocked_reason||"Start explicitly to continue")}</p><button type="button" data-solution-action="s85-guide-start" ${b.busy||!b.guideIntent||b.guided.launch.blocked_reason?'disabled':''}>${interfaceText("Run authoring task")}</button>`:''}${b.task?`<p><a href="#task/${e(b.task)}">Task authoring ${e(b.task)}</a></p><button type="button" data-solution-action="s85-guide-import" ${b.busy?'disabled':''}>${interfaceText("Read reply as untrusted source")}</button>`:''}</details>${b.guideOutcome85?`<p>Previous authoring request ${e(b.guideOutcome85.key)}: ${e(b.guideOutcome85.status)} · ${e(b.guideOutcome85.reason)}. Review a new plan explicitly for a corrected request.</p>`:''}</details></section>`;}
function searchPage85(s){const b=search(s),r=b.result;return `<section class="local-card"><h2>Solutions → Search solutions</h2><label>${interfaceText("Search names and descriptions")}<input maxlength="256" data-solution-field="search-query85" value="${e(b.query)}" ${b.busy?'disabled':''}></label><label>${interfaceText("Arguments to validate (JSON)")}<textarea data-solution-field="search-arguments85" rows="2" ${b.busy?'disabled':''}>${e(b.arguments)}</textarea></label><button type="button" data-solution-action="s85-search" ${b.busy?'disabled':''}>${interfaceText("Search without running")}</button>${b.message?`<p role="alert">${e(b.message)}</p>`:''}${r?`<p role="status">Showing ${r.matches.length} · maximum ${r.limits.matches} · response up to ${r.limits.response_bytes} bytes.${r.truncated?" Results truncated. Refine the query.":''}${r.scan_truncated?" Only the latest "+r.limits.scanned_revisions+" solutions were checked.":''} Automatic selection and execution are disabled.</p>${r.matches.map(v=>`<p><a href="#solution/${e(v.solution_ref.id)}">${e(v.title)} · v${e(v.solution_ref.revision)}</a> · ${e(v.state)} · ${e(v.reason||"compatible; needs a separate explicit task")}</p>`).join('')}`:''}</section>`;}
export function runtimePage85(s,b){
 if(!b.saved)return '';if(!b.restored85){restore(s,b);b.restored85=true;}
 const v=b.saved,q=s.criteria(b),h=b.attempt85?.observation,dirty=b.dirty||q.dirty,disabled=b.busy||b.busy85||b.q?.busy||dirty||b.pending||b.pending85||v.archived;
 const lifecycle=v.lifecycle||{state:v.state,ordinal:0};
 return `<section class="local-card"><h2>${interfaceText("Check / Use")}</h2><p role="status">Status: ${e(v.state)} · version ${e(b.revision)} · lifecycle ${e(lifecycle.ordinal)}. ${e(v.environment?.reason||"Exact offline bundle registered. Resources are checked again before execution.")}</p><p>Approval grants no task access and raises no limits. Guest validation is supplemental; the host independently compares output with owner-fixed expectations and schema.</p><div class="local-actions"><button type="button" data-solution-action="s85-test" ${disabled||(!b.pending85&&(!v.capabilities.test||!q.suite))?'disabled':''}>${b.pending85?.kind==='test'?"Continue previous test":"Run saved tests"}</button><button type="button" data-solution-action="s85-read" ${b.busy85?'disabled':''}>${interfaceText("Refresh status and keep input")}</button>${h&&!['completed','failed','cancelled','blocked'].includes(h.state)?`<button type="button" data-solution-action="s85-reconcile" ${b.busy85?'disabled':''}>${interfaceText("Read test outcome")}</button><button type="button" data-solution-action="s85-cancel" ${b.busy85?'disabled':''}>${interfaceText("Stop test")}</button>${h.end?`<button type=\"button\" data-solution-action=\"s85-finalize\">${interfaceText("Finalize and save test")}</button>`:''}`:''}<button type="button" data-solution-action="s85-approve" ${disabled||!v.capabilities.approve?'disabled':''}>${interfaceText("Approve tested version")}</button><button type="button" data-solution-action="s85-retire" ${disabled||!['approved','tested'].includes(v.state)?'disabled':''}>${interfaceText("Revoke new starts")}</button></div>${h?`<p>Test ${e(b.attempt85.attempt.id)}: ${e(h.state)} · ${e(h.reason)} · ${e(h.verdict||"outcome unconfirmed")}</p><details><summary>${interfaceText("Outcomes, first error and completion proof")}</summary><pre>${e(JSON.stringify(h,null,2).slice(0,65536))}</pre></details>`:''}<label>${interfaceText("Task arguments (JSON)")}<textarea rows="3" data-solution-field="runInput85" ${disabled?'disabled':''}>${e(b.runInput85??JSON.stringify(q.suite?.cases.find(c=>c.expected.kind==='success')?.input||{}))}</textarea></label><label>${interfaceText("Expected result (JSON)")}<textarea rows="3" data-solution-field="runExpected85" ${disabled?'disabled':''}>${e(b.runExpected85??JSON.stringify(q.suite?.cases.find(c=>c.expected.kind==='success')?.expected.output??{}))}</textarea></label><button type="button" data-solution-action="s85-compose" ${disabled||!v.capabilities.run?'disabled':''}>${interfaceText("Prepare task from approved solution")}</button>${b.preview85?`<p>Exact preview: solution v${e(b.preview85.solution85.solution_ref.revision)}; input ${e(JSON.stringify(b.preview85.solution85.arguments))}; expected ${e(JSON.stringify(b.preview85.solution85.expected_output))}. Access is limited to this new task result. Up to 6 actions / 180,000 ms; no model or network.</p><button type="button" data-solution-action="s85-run" ${disabled?'disabled':''}>${interfaceText("Confirm and run task")}</button>`:''}${b.pending85?`<p role="status">Previous request saved: ${e(b.pending85.kind)}. For unknown outcomes, continue the same operation. No new key is created.</p><button type="button" data-solution-action="s85-continue" ${b.busy85?'disabled':''}>${interfaceText("Continue previous request")}</button>`:''}${b.lastOutcome85?`<details><summary>${interfaceText("Previous request outcome")}</summary><p>${e(b.lastOutcome85.status)} · ${e(b.lastOutcome85.reason||"result saved")} · ${e(b.lastOutcome85.key||b.lastOutcome85.attempt||'')}</p></details>`:''}${b.message85?`<p role="alert">${e(b.message85)}</p>`:''}</section>`;
}
async function read(s,b){
 const view=await s.client.call('/solution-drafts/'+b.id+'/revisions/'+b.revision),q=await s.client.call('/solution-drafts/'+b.id+'/criteria');
 if(view?.manifest?.solution?.id!==b.id||view.manifest.solution.revision!==b.revision||view.manifest.digest!==b.saved.manifest.digest)throw {code:'identity_mismatch',status:503};
 return {view,q,attempts:await Promise.all(q.requests.filter(x=>x.request.solution_ref.digest===b.saved.manifest.digest).slice(-1).map(x=>s.client.call('/solution-qualification-requests/'+x.request.id+'/attempts')))};
}
async function taskStart(s,p){
 const b=p.preview,request={request_key:p.key,request_digest:b.request_digest,draft_id:b.draft.id,draft_revision:b.draft.revision,core_version_id:b.summary.context.object_version_ids[0],summary_digest:b.summary.summary_digest};
 let r=await s.client.call('/task-intents',{method:'POST',body:request});
 if(r.outcome.status==='pending')r=await s.client.call('/operations/'+p.key+'/admit',{method:'POST',body:{digest:b.request_digest}});
 if(refusedAdmission(r))throw {code:r.outcome.reason||r.outcome.status,status:409,admission:r.outcome};
 return admissionTask(r);
}
function preparedRequest(b){return {schema:'splime.prepare-source-request/v1',schema_version:1,sources:[{logical_path:'solution.py',language:'python',text:b.text}],proposal_ir:{schema:'splime.generated-plan/v1',schema_version:1,kind:'function',name:b.entry,nodes:[],edges:[],outputs:[],dependencies:[],adapters:[]},entrypoints:[b.entry],environment_request:null,runtime_request:{mode:'venv'},target:{python_language:'3.13',spl_ir_schema:'splime.object-ir/v1',preparation_protocol:1},base:null};}
export async function action85(s,action){
 const owner=s.cb.owner(),seq=s.read,epoch=s.epoch,target=s.target;
 const current=()=>s.reading(owner,seq,epoch,target);
 if(action==='search'){
  const b=search(s),owns=()=>current()&&search(s)===b;if(b.busy||!s.routeMatches())return;b.busy=true;b.message='';s.cb.render();
  try{const result=await s.client.call('/solution-resolver/search',{method:'POST',body:{query:b.query,arguments:JSON.parse(b.arguments)}});if(owns())b.result=result;}
  catch(err){if(!s.cb.auth(err,owner)&&owns())b.message="Search unconfirmed: "+(err.code||'invalid_json');}
  finally{b.busy=false;if(owns())s.cb.render();}return;
 }

 if(action==='source-recover'){
  const b=source(s);if(b.busy||!b.recover85)return;b.busy=true;
  try{for(const op of [...b.recover85]){const value=await s.client.call('/solution-operations/'+op.id);if(!current())return;if(op.kind==='source'){if(value.operation_id!==op.id||!value.source_request?.sources?.[0]||!value.source_request.entrypoints?.[0])throw {code:'identity_mismatch'};b.text=value.source_request.sources[0].text;b.entry=value.source_request.entrypoints[0];b.provenance={kind:'owner_correction',predecessor_operation_id:op.id};b.sourceRef85=op.id;}else {if(value.draft?.id!==op.id)throw {code:'identity_mismatch'};b.guided=value;if(b.restoreGuideIntent85?.draft_id===value.draft.id)b.guideIntent={key:b.restoreGuideIntent85.key,preview:value};}b.recover85=b.recover85.filter(x=>x!==op);if(!b.recover85.length)b.recover85=null;saveSource(s,b);}b.message="Previous receipts read without replay. Choose the next action explicitly.";saveSource(s,b);}
  catch(err){if(!s.cb.auth(err,owner)&&current())b.message="Outcome unconfirmed: "+(err.code||'connection_lost')+". No new key was created.";}
  finally{b.busy=false;if(current())s.cb.render();}return;
 }
 if(['source','guide','guide-start','guide-import'].includes(action)){
  const b=source(s);if(b.busy||b.recover85||!s.routeMatches())return;b.busy=true;b.message='';s.cb.render();
  try{
   if(action==='guide'){
    if(!b.guidePending){
     const routing=await s.client.call('/model-recommendations',{method:'POST',body:{purpose:'answer',language:'en',manual:null}});if(!current())return;
     if(!routing.selected?.reference)throw {code:'model_unavailable'};
     b.guidePending={operation_id:operationKey(),description:b.description,model_ref:routing.selected.reference};saveSource(s,b);
    }
    const guided=await s.client.call('/solution-authoring/preview',{method:'POST',body:b.guidePending});if(!current())return;b.guided=guided;b.guidePending=null;
    b.guideIntent={preview:b.guided,key:operationKey()};b.message="Preview authoring saved. Start explicitly.";saveSource(s,b);
   }else if(action==='guide-start'){
    if(!b.guideIntent)return;saveSource(s,b);const task=await taskStart(s,b.guideIntent);if(!current())return;b.task=task;b.message="Task authoring accepted. Read its result separately.";saveSource(s,b);
   }else if(action==='guide-import'){
    if(!b.importPending){
     const r=await s.client.call('/tasks/'+b.task+'/result');if(!current())return;
     if(typeof r.value?.answer!=='string')throw {code:'source_reply_invalid'};
     let text=r.value.answer.trim();if(text.startsWith('```python\n')&&text.endsWith('```'))text=text.slice(10,-3).trim();
     b.text=text;b.importPending={operation_id:operationKey(),request:preparedRequest(b),provenance:{kind:'guided_task',task_id:b.task,result_sha256:r.artifact.sha256}};saveSource(s,b);
    }
    const original=await s.client.call('/solution-sources',{method:'POST',body:b.importPending});if(!current())return;b.importPending=null;b.sourceRef85=original.operation_id;b.provenance={kind:'owner_correction',predecessor_operation_id:original.operation_id};b.message="Original reply saved as an immutable untrusted draft ("+original.outcome.status+"). Manual editing creates a separate owner correction. No code was executed.";saveSource(s,b);
   }else{
    if(!b.pending){
     const inspection=await s.client.call('/solution-sources/inspect',{method:'POST',body:{text:b.text,entrypoint:b.entry||null}});if(!current())return;
     b.inspection=inspection;b.entry=inspection.selected||'';if(b.nameAuto)b.name=b.entry;
     const signature=inspection.functions.find(f=>f.name===b.entry);
     if(!signature||!signature.supported){b.message='Choose a function with supported typed parameters before importing.';return;}
     b.pending={operation_id:operationKey(),request:preparedRequest(b),provenance:b.provenance||{kind:'owner_source'}};
    }
    saveSource(s,b);const answer=await s.client.call('/solution-sources',{method:'POST',body:b.pending});if(!current())return;
    const original=b.pending.operation_id;b.pending=null;b.sourceRef85=original;saveSource(s,b);
    if(!answer.outcome.core_ref){b.provenance={kind:'owner_correction',predecessor_operation_id:original};b.message="The original reply is saved as an unprepared draft. Correct the source explicitly to create a new owner version. "+JSON.stringify(answer.outcome.diagnostics);saveSource(s,b);return;}
    const options=await s.client.call('/solution-drafts/options');if(!current())return;s.options=options.core_refs;
    await s.action('new',{keepRoute:true});if(!s.current())return;
    s.edit.core=answer.outcome.core_ref;s.edit.title=b.name||b.entry;s.edit.applicability=b.description||('Run '+b.entry+' with typed inputs.');s.edit.dirty=true;
    const m=JSON.parse(s.edit.text);m.input_schema=answer.outcome.signature.input_schema;m.output_schema=answer.outcome.signature.output_schema||{type:'object',properties:{},required:[],additionalProperties:false};m.resource_policy={max_tokens:0,max_active_ms:30000,max_actions:6};s.edit.text=JSON.stringify(m,null,2);
    await s.action('save');
   }
  }catch(err){if(!s.cb.auth(err,owner)&&current()){b.message="Action unconfirmed: "+(err.code||'invalid_source')+". Original keys and source are kept.";if(err.admission){b.guideOutcome85={key:b.guideIntent?.key,status:err.admission.status,reason:err.admission.reason};b.guideIntent=null;b.restoreGuideIntent85=null;b.message="Task authoring was not accepted: "+err.admission.reason+". Review a new preview explicitly.";saveSource(s,b);}else if(definitive(err)){b.pending=null;b.guidePending=null;b.importPending=null;try{saveSource(s,b);}catch{}}}}
  finally{b.busy=false;if(current())s.cb.render();}return;
 }
 const b=s.edit;if(!s.current(b)||!b.saved||b.busy85)return;
 if(action==='continue')action=b.pending85?.kind;if(!action)return;
 b.busy85=true;b.message85='';s.cb.render();
 const owns=()=>current()&&s.current(b);
 try{
  if(action==='recover-correlation'){
   const p=b.pending85.correlation;
   if(p.kind==='run'&&p.key&&p.draft){const r=await s.client.call('/operations/'+p.key+'?digest='+p.draft.digest);if(!owns())return;if(refusedAdmission(r)){settledRun(b,p,r);b.message85="Task was not accepted: "+r.outcome.reason+". The original request stays in history. Choose a corrected action explicitly.";save(s,b);return;}const tid=admissionTask(r);settledRun(b,p,r);save(s,b);location.hash='task/'+tid;return;}
   const count=p.operations?.length;
   if(!Number.isInteger(p.index)||p.index<0||!count||count>3||p.index>count||(p.progress===1&&p.submitted!==null&&p.submitted!==p.index))throw {code:'correlation_invalid'};
   const through=p.progress===1?(p.submitted===null?p.index-1:p.submitted):Math.min(p.index,count-1),receipts=[];
   for(let i=0;i<=through;i++){receipts.push(await s.client.call('/solution-operations/'+p.operations[i]));if(!owns())return;}
   if(p.kind==='compose'&&receipts[0])b.preview85=receipts[0];
   if(p.kind==='test'&&through+1<count){
    const steps=testSteps(b,p,receipts);b.pending85={kind:'test',steps,index:through+1,submitted:null,attempt:p.attempt,test:p.test||{request:steps[0].body.id,suite:steps[0].body.suite_ref,profile:steps[0].body.backend_intent.profile_digest}};
    b.message85="Submitted steps are confirmed. Remaining steps were not sent; continue explicitly using their original keys.";save(s,b);return;
   }
   const r=await read(s,b);if(!owns())return;b.saved=r.view;s.criteria(b,r.q);b.attempt85=r.attempts.flat().at(-1)||b.attempt85||null;b.lastOutcome85={kind:p.kind,status:through<0?'not_submitted':'recorded',operations:p.operations,attempt:p.attempt||null};b.pending85=null;b.message85=through<0?"The command was not sent. Choose the next action explicitly.":"Saved receipts and outcome read. No new execution occurred.";save(s,b);return;
  }
  if(action==='read'){
   const r=await read(s,b);if(!owns())return;b.saved=r.view;s.criteria(b,r.q);b.attempt85=r.attempts.flat().at(-1)||b.attempt85;save(s,b);return;
  }
  if(b.pending85&&b.pending85.kind!==action)throw {code:'previous_intent_pending'};
  if(!b.pending85){
   const q=s.criteria(b),sr=ref(b);let steps=[];
   if(action==='test'){
    if(b.dirty||q.dirty||!q.suite||!b.saved.environment?.available)return;
    const request=operationKey(),attempt=operationKey();
    steps=[{path:'/solution-qualification-requests',body:{operation_id:operationKey(),id:request,solution_ref:sr,suite_ref:{id:q.suite.id,revision:q.suite.revision,digest:q.suite.digest},backend_intent:{kind:'desired',family:'docker-engine-v1.47',profile_digest:b.saved.environment.profile_digest},planned_resources:{max_tokens:0,max_active_ms:30000,max_actions:6}}},{path:'/solution-qualification-attempts',body:{operation_id:operationKey(),id:attempt,request_id:request}},{path:'/solution-qualification-attempts/'+attempt+'/advance',body:{operation_id:operationKey(),expected_revision:1}}];
    b.pending85={kind:action,steps,index:0,attempt,test:{request,suite:steps[0].body.suite_ref,profile:steps[0].body.backend_intent.profile_digest}};
   }else if(['reconcile','cancel','finalize'].includes(action)){
    if(!b.attempt85)return;steps=[{path:'/solution-qualification-attempts/'+b.attempt85.attempt.id+'/'+action,body:{operation_id:operationKey(),expected_revision:b.attempt85.observation.revision}}];b.pending85={kind:action,steps,index:0,attempt:b.attempt85.attempt.id};
   }else if(['approve','retire'].includes(action)){
    steps=[{path:'/solution-drafts/'+b.id+'/'+action,body:{operation_id:operationKey(),expected_revision:b.revision,manifest_digest:sr.digest,expected_state_revision:b.saved.lifecycle.ordinal}}];b.pending85={kind:action,steps,index:0};
   }else if(action==='compose'){
    const first=q.suite?.cases.find(c=>c.expected.kind==='success');
    steps=[{path:'/solution-drafts/'+b.id+'/compose',body:{operation_id:operationKey(),solution_ref:sr,arguments:JSON.parse(b.runInput85??JSON.stringify(first?.input||{})),expected_output:JSON.parse(b.runExpected85??JSON.stringify(first?.expected.output??{})),effect_consent:true}}];b.pending85={kind:action,steps,index:0};
   }else if(action==='run'){if(!b.preview85)return;b.pending85={kind:action,preview:b.preview85,key:operationKey()};}
   else return;save(s,b);
  }
  const p=b.pending85;
  if(action==='run'){
   const tid=await taskStart(s,p);if(!owns())return;b.pending85=null;save(s,b);location.hash='task/'+tid;return;
  }
  // At most three finite commands per explicit action. No implicit retries.
  for(let i=0;i<3&&p.index<p.steps.length;i++){
   const step=p.steps[p.index];p.submitted=p.index;save(s,b);const r=await s.client.call(step.path,{method:'POST',body:step.body});if(!owns())return;
   if(action==='compose')b.preview85=r;
   p.index++;p.submitted=null;save(s,b);
  }
  if(p.attempt)b.attempt85=await s.client.call('/solution-qualification-attempts/'+p.attempt);if(!owns())return;
  const r=await read(s,b);if(!owns())return;b.pending85=null;b.saved=r.view;s.criteria(b,r.q);b.attempt85=r.attempts.flat().at(-1)||b.attempt85;b.message85="Action saved. Its outcome appears below.";save(s,b);
 }catch(err){if(!s.cb.auth(err,owner)&&owns()){
  b.message85="Action unconfirmed: "+(err.code||'invalid_json')+". The unknown request is retained.";
  if(err.admission&&b.pending85?.kind==='run'){const p=b.pending85;settledRun(b,p,{outcome:err.admission});b.message85="Task was not accepted: "+err.admission.reason+". Choose a new corrected action explicitly.";save(s,b);}else if(definitive(err)){b.pending85=null;save(s,b);}
 }}finally{b.busy85=false;if(owns())s.cb.render();}
}
