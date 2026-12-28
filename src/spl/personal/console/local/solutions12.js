import {ui as interfaceText} from './ui-copy.js';
import {solutionTable,masterDetail} from './density.js';
import {input85,sourcePage85,runtimePage85,action85} from './solutions85.js';
import {checkInput,checksView} from './solution-flow.js';
import { escapeText as e,operationKey } from './client.js';
import {reason13,boundedText13} from './console13.js';
// Data-only editor. Session/navigation owners fence all asynchronous mutations.
const emptySchema=()=>({type:'object',properties:{},required:[],additionalProperties:false});
const extra=()=>({input_schema:emptySchema(),output_schema:emptySchema(),dependencies:[],resource_policy:{max_tokens:512,max_active_ms:30000,max_actions:2},effect_policy:'none',model_constraints:[],prompt_constraints:[],validator_refs:[],artifact_refs:[],evidence_refs:[]});
// Reject ambiguous editor JSON before JSON.stringify could erase duplicate keys
// or convert non-finite numbers to null. Server independently validates raw API.
export function parseCriteriaJSON(raw){
 if(new TextEncoder().encode(raw).length>69632)throw new Error('input_too_large');
 const value=JSON.parse(raw,(_k,v)=>{if(typeof v==='number'&&(!Number.isFinite(v)||Math.abs(v)>9007199254740991))throw new Error('invalid_number');return v;});
 const stack=[];const tokens=raw.match(/"(?:\\.|[^"\\])*"|[{}\[\]:,]/g)||[];
 for(const t of tokens){
  if(t==='{'||t==='['){stack.push({object:t==='{',key:true,keys:new Set()});if(stack.length>16)throw new Error('input_too_large');}
  else if(t==='}'||t===']')stack.pop();
  else if(t===':'){if(stack.at(-1))stack.at(-1).key=false;}
  else if(t===','){if(stack.at(-1)?.object)stack.at(-1).key=true;}
  else if(stack.at(-1)?.object&&stack.at(-1).key){const key=JSON.parse(t),frame=stack.at(-1);if(frame.keys.has(key))throw new Error('duplicate_key');frame.keys.add(key);}
 }
 return value;
}
export class SolutionDraftScreen {
 constructor(client,callbacks){this.client=client;this.cb=callbacks;this.reset();}
 reset(){this.epoch=(this.epoch||0)+1;this.items=[];this.options=[];this.buffers=new Map();this.newDraftId=null;this.edit=null;this.message='';this.read=0;this.target=null;this.phase='idle';this.readOwner=null;this.source85=null;this.search85=null;}
 retire(){this.read++;this.edit=null;this.target=null;this.phase='idle';this.readOwner=null;}
 routeMatches(){return !this.cb.route||this.cb.route()===this.target;}
 current(b=this.edit){return !!b&&this.edit===b&&this.phase==='open'&&this.routeMatches()&&this.cb.owns(this.readOwner)&&(this.target==='solution/'+b.id||(this.target==='solutions'&&b.id===this.newDraftId&&!b.saved));}
 reading(owner,seq,epoch,target){return this.epoch===epoch&&seq===this.read&&this.target===target&&this.routeMatches()&&this.cb.owns(owner);}
 async enter(route){
  const owner=this.cb.owner(),seq=++this.read,epoch=this.epoch;
  // Retire the old editor synchronously. Its private buffer/command survives.
  this.target=route;this.readOwner=owner;this.edit=null;this.phase='loading';this.message='';this.cb.render();
  try{
   const [options,items,view,criteria]=await Promise.all([this.client.call('/solution-drafts/options'),this.client.call('/solution-drafts'),route.startsWith('solution/')?this.client.call('/solution-drafts/'+route.slice(9)):Promise.resolve(null),route.startsWith('solution/')?this.client.call('/solution-drafts/'+route.slice(9)+'/criteria'):Promise.resolve(null)]);
   if(!this.reading(owner,seq,epoch,route))return;
   this.options=options.core_refs;this.items=items;
   if(view){
    const id=view.manifest.solution.id;if(route!=='solution/'+id)throw Object.assign(new Error('identity_mismatch'),{code:'identity_mismatch'});
    if(!this.buffers.has(id))this.adopt(view);
    else {this.edit=this.buffers.get(id);this.phase='open';}
    this.criteria(this.edit,criteria);
   }else{this.edit=this.buffers.get(this.newDraftId)||null;this.phase=this.edit?'open':'list';}
  }catch(error){
   if(this.cb.auth(error,owner)||!this.reading(owner,seq,epoch,route))return;
   this.edit=null;this.phase='error';this.message="Could not open this draft: "+error.code;this.cb.render();
  }
 }
 adopt(view){
  const doc=view.manifest,{title,applicability,core_refs,...metadata}=doc.manifest;
  const edit={id:doc.solution.id,revision:doc.solution.revision,title,applicability,core:core_refs[0],core_refs:core_refs,text:JSON.stringify(metadata,null,2),saved:view,dirty:false,pending:null,busy:false,message:''};
  if(this.buffers.size>=16&&!this.buffers.has(edit.id))throw new Error('buffer_capacity');
  this.buffers.set(edit.id,edit);this.edit=edit;this.target='solution/'+edit.id;this.phase='open';this.readOwner=this.cb.owner();
 }
 input(target){
  if(checkInput(this,target))return true;
  if(input85(this,target))return true;
  const field=target.dataset.solutionField;if(!field||!this.current())return false;
  if(field==='cases'){const q=this.criteria(this.edit);if(!q.pending&&!q.busy&&!this.edit.pending&&!this.edit.busy&&!this.edit.dirty&&!this.edit.saved?.archived){q.text=target.value;q.dirty=true;}return true;}
  if(this.edit.pending||this.edit.busy||this.edit.q?.pending||this.edit.q?.busy)return true;
  if(field==='core')this.edit.core=this.options.find(c=>c.version_id===target.value)?.pin;
  else this.edit[field]=target.value;
  this.edit.dirty=true;return true;
 }
 page(){
  const creating=new URLSearchParams(globalThis.location?.hash?.split('?')[1]||'').get('new')==='1';
  const list=creating?sourcePage85(this):`<section class="local-card"><div class="personal-section-heading"><h2>${interfaceText("Solutions")}</h2><a class="button ${this.edit?'secondary':'primary'}" href="#library/solutions?new=1">${interfaceText("New solution")}</a></div>${solutionTable(this.items,this.edit?.id)}<details><summary>${interfaceText("Advanced")}</summary><button type="button" class="button secondary" data-solution-action="new" ${this.routeMatches()&&['open','list'].includes(this.phase)?'':'disabled'}>${interfaceText("Create from an existing object")}</button></details></section>`;
  const b=this.current()?this.edit:null;if(!b)return `${this.phase==='loading'?`<p role="status">Opening selected draft ${e(this.target)}…</p>`:''}${this.message?`<p role="alert">${e(this.message)}</p>`:''}${list}`;
  const options=[...(b.saved?.manifest.core_metadata||[]),...this.options].filter((c,i,a)=>a.findIndex(x=>x.version_id===c.version_id)===i);
  const disabled=b.pending||b.busy||b.saved?.archived;
  return masterDetail(list,`<a href="#library/solutions">${interfaceText("Back to solutions")}</a><section class="local-card"><h2>${e(b.title||'Solution')}</h2><p role="status">${e(b.saved?.state||'draft')}; tests and execution need its prepared environment.</p><p>Private solution · version ${b.revision||"not saved yet"}${b.dirty?" · unsaved changes":''}</p>${b.message||this.message?`<p role="alert">${e(b.message||this.message)}</p>`:''}<label for="solution-title">${interfaceText("Name")}<input id="solution-title" data-solution-field="title" maxlength="200" value="${e(b.title)}" ${disabled?'disabled':''}></label><label for="solution-applicability">${interfaceText("Description")}<textarea id="solution-applicability" data-solution-field="applicability" maxlength="2048" ${disabled?'disabled':''}>${e(b.applicability)}</textarea></label><details><summary>${interfaceText("Advanced")}</summary><label for="solution-core">${interfaceText("Registered object version")}<select id="solution-core" data-solution-field="core" ${disabled?'disabled':''}>${options.map(c=>`<option value="${e(c.version_id)}" ${b.core?.version_id===c.version_id?'selected':''}>${e(c.kind)} · ${e(c.version_id.slice(0,8))}…</option>`).join('')}</select></label><p>${interfaceText("Bounded JSON metadata and exact references only. Declarations do not install dependencies, grant access or run checks.")}</p><label for="solution-metadata">${interfaceText("Manifest metadata")}<textarea id="solution-metadata" data-solution-field="text" rows="18" maxlength="49152" ${disabled?'disabled':''}>${e(b.text)}</textarea></label></details><div class="local-actions"><button type="button" class="button ${b.saved&&!b.dirty?'secondary':'primary'}" data-solution-action="save" ${b.busy||b.saved?.archived?'disabled':''}>${b.pending?"Check previous save":b.busy?"Saving…":"Save solution"}</button>${b.saved?`<button type=\"button\" class=\"button secondary\" data-solution-action=\"reload\">${interfaceText("Open saved version")}</button>`:''}</div>${b.saved?`<p>${interfaceText("Draft saved. Previous versions are immutable. Saving creates no task, permission or test.")}</p><details><summary>${interfaceText("Exact references and solution checksum")}</summary><p>${interfaceText("SHA256:")} <code>${e(b.saved.manifest.digest)}</code></p><p>${e(b.saved.manifest.manifest.core_refs.map(r=>r.version_id).join(", "))}</p></details>`:''}</section>${b.saved?checksView(this,b)+`<details class="local-card"><summary>${interfaceText("Advanced tests and execution")}</summary>`+this.criteriaPage(b)+runtimePage85(this,b)+'</details>':''}`,{kind:'solutions',selected:true});
 }
 criteria(b,records){
  if(!b.q){
   const cases=[{id:operationKey(),name:"Successful example",input:{},expected:{kind:'success',output:{}}},{id:operationKey(),name:"Invalid input example",input:{unexpected:true},expected:{kind:'rejection',stage:'input_validation',contract:'solution_input_schema',code:'invalid_schema'}}];
   b.q={id:operationKey(),revision:0,suite:null,text:JSON.stringify(cases,null,2),dirty:false,pending:null,busy:false,message:'',suites:[],requests:[]};
  }
  const q=b.q;
  if(records){
   if(!Array.isArray(records.suites)||!Array.isArray(records.requests)||records.suites.some(x=>x.solution_ref?.id!==b.id)||records.requests.some(x=>x.request?.solution_ref?.id!==b.id))throw Object.assign(new Error('identity_mismatch'),{code:'identity_mismatch',status:503});
   q.suites=records.suites;q.requests=records.requests;
   if(!q.suite&&!q.dirty&&!q.pending){
    const suite=records.suites.filter(x=>x.solution_ref.digest===b.saved.manifest.digest).at(-1);
    if(suite){q.suite=suite;q.id=suite.id;q.revision=suite.revision;q.text=JSON.stringify(suite.cases,null,2);}
   }
  }
  return q;
 }
 criteriaPage(b){
  const q=this.criteria(b),disabled=q.busy||q.pending||b.pending||b.busy||b.dirty||b.saved.archived;
  return `<section class="local-card"><h2>${interfaceText("Checks")}</h2><p>For saved solution version ${b.revision}. You define the expected examples. The server records you as the owner and keeps an immutable version.</p><p>One to sixteen examples: expected success or input-schema rejection. Saving does not run tests; results appear separately below.</p>${b.dirty?`<p role=\"status\">${interfaceText("Save solution changes first. Tests belong to the saved version.")}</p>`:''}<label for="solution-cases">${interfaceText("Positive and negative cases (JSON)")}<textarea id="solution-cases" rows="12" maxlength="65536" data-solution-field="cases" ${disabled?'disabled':''}>${e(q.text)}</textarea></label><p role="status">${q.pending?"Save outcome unconfirmed. Check the same operation.":q.busy?"Saving…":q.dirty?"Unsaved test changes.":q.suite?`Tests saved · version ${q.suite.revision}. Test history appears below.`:"Tests not saved yet."}</p><div class="local-actions"><button type="button" class="button secondary" data-solution-action="suite-save" ${q.busy||b.pending||b.busy||b.dirty||b.saved.archived?'disabled':''}>${q.pending?.kind==='suite-save'?"Check previous test save":"Save tests"}</button><button type="button" class="button secondary" data-solution-action="request-create" ${q.busy||b.pending||b.busy||b.dirty||q.dirty||!q.suite||q.suite.solution_ref.digest!==b.saved.manifest.digest||b.saved.archived?'disabled':''}>${q.pending?.kind==='request-create'?"Check previous request":"Save test request"}</button></div>${q.message?`<p role="alert">${e(q.message)}</p>`:''}<p>${interfaceText("Saving a request stores metadata only. Running tests uses the exact prepared environment, separate resource checks and an ordinary task.")}</p><details><summary>Exact test versions (${q.suites.length})</summary><p>Solution SHA256: ${e(b.saved.manifest.digest)}. Owner: ${e(b.saved.manifest.owner_id)}.</p>${q.suites.map(x=>`<p>${e(x.id)} v${x.revision}, solution v${x.solution_ref.revision}, <code>${e(x.digest)}</code> · ${e(x.provenance.source)}</p>`).join('')}</details><button type="button" class="button secondary" data-solution-action="criteria-refresh" ${q.busy||q.pending?'disabled':''}>${interfaceText("Refresh saved tests and keep input")}</button><h3>Saved requests (${q.requests.length})</h3>${q.requests.map(v=>`<article class="local-request"><h4>Request saved · test version ${v.request.suite_ref.revision}</h4><p>Solution version ${v.request.solution_ref.revision}. ${e(v.latest_attempt?.observation?.verdict||v.state)}. Editing a new version does not change this request.</p><ul>${[...new Set(v.current_blockers)].map(x=>`<li>${e(reason13(x))}</li>`).join('')}</ul><details><summary>${interfaceText("Request status, reasons and references")}</summary><p>${e(v.state)} · ${e(v.request.id)}</p><p>Solution ${e(v.request.solution_ref.digest)} · tests ${e(v.request.suite_ref.digest)}</p><p>Source ${e(v.request.provenance.source)} / ${e(v.request.owner_id)}. Test availability: ${v.capabilities?.test?"available with a separate resource check":"unavailable"}. Approval and tasks require separate actions.</p><p>${interfaceText("This immutable observation records the request at creation. Current readiness and reasons appear above.")}</p><pre>${boundedText13(JSON.stringify(v.observation,null,2))}</pre><p>${e(v.current_blockers.join(', '))}</p></details></article>`).join('')||`<p>${interfaceText("No requests yet. Saving a request does not run tests.")}</p>`}</section>`;
 }
 async criteriaAction(action,b){
  const q=this.criteria(b);if(b.pending||b.dirty||b.saved.archived)return;
  if(q.pending&&q.pending.kind!==action){q.message="Check the previous operation first.";this.cb.render();return;}
  const owner=this.cb.owner(),seq=this.read,epoch=this.epoch,target=this.target;
  const current=()=>this.reading(owner,seq,epoch,target)&&this.current(b);
  if(action==='criteria-refresh'){
   if(q.pending)return;
   q.busy=true;this.cb.render();
   try{
    const records=await this.client.call('/solution-drafts/'+b.id+'/criteria');if(!current())return;
    this.criteria(b,records);
    const suite=records.suites.filter(x=>x.id===q.id).at(-1);
    if(suite){q.revision=suite.revision;q.suite=suite;try{q.dirty=q.dirty||JSON.stringify(JSON.parse(q.text))!==JSON.stringify(suite.cases);}catch{q.dirty=true;}}
    q.message="Saved version refreshed. Your input is kept; save a new version explicitly.";
   }catch(error){if(!this.cb.auth(error,owner)&&current())q.message="Refresh unconfirmed: "+error.code+". Your input is kept.";}
   finally{q.busy=false;if(current())this.cb.render();}return;
  }
  if(!q.pending){
   const ref={id:b.id,revision:b.revision,digest:b.saved.manifest.digest};
   if(action==='suite-save'){
    let cases;try{cases=parseCriteriaJSON(q.text);}catch{q.message="Invalid tests JSON. Your input is kept.";this.cb.render();return;}
    q.pending={kind:action,path:'/solution-suites',body:{operation_id:operationKey(),id:q.id,expected_revision:q.revision,solution_ref:ref,cases}};
   }else{
    if(q.dirty||!q.suite||q.suite.solution_ref.digest!==ref.digest)return;
    q.pending={kind:action,path:'/solution-qualification-requests',body:{operation_id:operationKey(),id:operationKey(),solution_ref:ref,suite_ref:{id:q.suite.id,revision:q.suite.revision,digest:q.suite.digest},backend_intent:{kind:'unselected'},planned_resources:{max_tokens:512,max_active_ms:30000,max_actions:2}}};
   }
  }
  q.busy=true;q.message="Saving metadata…";this.cb.render();
  try{
   const pending=q.pending,answer=await this.client.call(pending.path,{method:'POST',body:pending.body});
   if(!current())return;
   const doc=action==='suite-save'?answer:answer.request;
   if(doc.id!==pending.body.id||doc.solution_ref.id!==b.id||doc.solution_ref.digest!==pending.body.solution_ref.digest||doc.solution_ref.revision!==pending.body.solution_ref.revision||(action==='suite-save'&&doc.revision!==pending.body.expected_revision+1)||(action==='request-create'&&(doc.suite_ref.id!==pending.body.suite_ref.id||doc.suite_ref.digest!==pending.body.suite_ref.digest||doc.suite_ref.revision!==pending.body.suite_ref.revision)))throw Object.assign(new Error('identity_mismatch'),{code:'identity_mismatch',status:503});
   if(action==='suite-save'){q.suite=answer;q.revision=answer.revision;q.dirty=false;q.suites=[...q.suites.filter(x=>x.id!==answer.id||x.revision!==answer.revision),answer];q.message="Tests saved. They have not run yet";}
   else{q.requests=[...q.requests.filter(x=>x.request.id!==answer.request.id),answer];q.message="Tests and request saved. Tests have not run yet";}
   q.pending=null;
  }catch(error){
   if(this.cb.auth(error,owner)||!current())return;
   q.message="Save unconfirmed: "+error.code+". Your input is kept.";
   if(error.status>=400&&error.status<500&&!['receipt_pending','storage_busy'].includes(error.code))q.pending=null;
  }finally{q.busy=false;if(current())this.cb.render();}
 }
 async action(action,options={}){
  if(action.startsWith('s85-'))return action85(this,action.slice(4));
  if(action==='new'){
   if(!this.routeMatches()||!['open','list'].includes(this.phase)||!this.cb.owns(this.readOwner))return;
   if(this.edit?.pending||this.edit?.q?.pending||this.edit?.q?.busy){this.edit.message="Check the previous save first.";this.cb.render();return;}
   if(!this.options.length){this.message="No registered object version. Creating a solution needs an exact existing reference.";this.cb.render();return;}
   if(this.buffers.size>=16){this.message="Editor memory is full. Save your input and refresh.";this.cb.render();return;}
   const edit={id:operationKey(),revision:0,title:'',applicability:'',core:this.options[0].pin,text:JSON.stringify(extra(),null,2),saved:null,dirty:false,pending:null,busy:false,message:''};
   this.buffers.set(edit.id,edit);this.newDraftId=edit.id;this.edit=edit;this.target='solutions';this.phase='open';this.readOwner=this.cb.owner();if(!options.keepRoute)location.hash='solutions';this.cb.render();return;
  }
  const b=this.edit;if(!this.current(b)||b.busy||b.q?.busy)return;
  if(['suite-save','request-create','criteria-refresh'].includes(action))return this.criteriaAction(action,b);const owner=this.cb.owner(),seq=this.read,epoch=this.epoch,target=this.target;
  const current=()=>this.reading(owner,seq,epoch,target)&&this.current(b);
  if(action==='reload'){
   if(b.pending||b.q?.pending){b.message="Check the previous save first.";this.cb.render();return;}
   const read=++this.read;this.edit=null;this.phase='loading';this.message='';this.cb.render();
   try{
    const [view,criteria]=await Promise.all([this.client.call('/solution-drafts/'+b.id),this.client.call('/solution-drafts/'+b.id+'/criteria')]);
    if(!this.reading(owner,read,epoch,target))return;
    if(view.manifest.solution.id!==b.id)throw Object.assign(new Error('identity_mismatch'),{code:'identity_mismatch'});
    this.adopt(view);this.criteria(this.edit,criteria);this.cb.render();
   }catch(error){if(!this.cb.auth(error,owner)&&this.reading(owner,read,epoch,target)){this.phase='error';this.message="Could not open this draft: "+error.code;this.cb.render();}}return;
  }
  if(action!=='save')return;
  if(b.q?.pending){b.message="Check the previous tests or request save first.";this.cb.render();return;}
  if(!b.pending){
   let metadata;try{metadata=JSON.parse(b.text);}catch{b.message="Check the metadata JSON. Your input is kept.";this.cb.render();return;}
   b.pending={operation_id:operationKey(),id:b.id,expected_revision:b.revision,manifest:{...metadata,title:b.title,applicability:b.applicability,core_refs:[b.core,...(b.core_refs||[]).slice(1)]}};
  }
  b.busy=true;b.message='';this.cb.render();
  try{
   const saved=await this.client.call('/solution-drafts',{method:'POST',body:b.pending});
   if(!current())return;
   if(saved.manifest.solution.id!==b.id)throw Object.assign(new Error('identity_mismatch'),{code:'identity_mismatch',status:503});
   b.pending=null;b.saved=saved;b.revision=saved.manifest.solution.revision;b.dirty=false;b.message="Saved locally; solution untested.";
   this.items=[saved,...this.items.filter(x=>x.manifest.solution.id!==b.id)];location.hash='solution/'+b.id;
  }catch(error){
   if(this.cb.auth(error,owner)||!current())return;
   b.message="Save unconfirmed: "+error.code+". Your input is kept.";
   if(error.status>=400&&error.status<500&&!['receipt_pending','storage_busy'].includes(error.code))b.pending=null;
  }finally{b.busy=false;if(current())this.cb.render();}
 }
}
