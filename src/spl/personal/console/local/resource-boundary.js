import {ui as interfaceText} from './ui-copy.js';
import { escapeText as e, operationKey } from "./client.js";
export class ResourceBoundaryScreen {
  constructor(client,hooks) {this.client=client;this.hooks=hooks;this.buffers=new Map();this.reset();}
  reset() {if(this.installation&&this.dirty)this.buffers.set(this.installation,{draft:this.draft,dirty:true,sequence:this.sequence,pendingRequest:this.pendingRequest});this.installation=null;this.data=null;this.cap=null;this.events=[];this.draft=null;this.dirty=false;this.preview=null;this.operation=null;this.command=null;this.read=null;this.error="";this.sequence=0;this.pendingRequest=null;this.partitionProposal=null;}
  saveCorrelation(){try{const x=this.client.session;if(!x)return;const key='splime.hr13.intent:'+x.installation_id+':'+x.project_id+':'+x.owner_id;if(this.pendingRequest)sessionStorage.setItem(key,JSON.stringify(this.pendingRequest));else sessionStorage.removeItem(key);}catch{}}
  restoreCorrelation(){try{const x=this.client.session;if(!x)return;const v=JSON.parse(sessionStorage.getItem('splime.hr13.intent:'+x.installation_id+':'+x.project_id+':'+x.owner_id));if(v&&Object.keys(v).sort().join(',')==='expected_revision,grant_id,operation_id,preview_digest,preview_id,request_digest,schema_version'&&v.schema_version===1&&Number.isSafeInteger(v.expected_revision)&&v.expected_revision>0&&['operation_id','preview_id','grant_id'].every(k=>/^[0-9a-f-]{36}$/.test(v[k]))&&['preview_digest','request_digest'].every(k=>/^[0-9a-f]{64}$/.test(v[k])))this.pendingRequest=v;}catch{}}
  current(owner,token) {return this.hooks.owns(owner) && this.command===token;}
  async refresh(options={}) {
    const owner=this.hooks.owner(),token={};this.read=token;
    try {
      const [data,cap,events]=await Promise.all([this.client.call('/resource-boundary/policy'),this.client.call('/resource-boundary/capability'),this.client.call('/resource-boundary/events')]);
      if(this.read!==token||!this.hooks.owns(owner))return;
      if(this.installation!==cap.installation_id) {
        if(this.installation&&this.dirty) {
          if(this.buffers.size>=8&&!this.buffers.has(this.installation))throw new Error('buffer_capacity');
          this.buffers.set(this.installation,{draft:this.draft,dirty:true,sequence:this.sequence,pendingRequest:this.pendingRequest});
        }
        const saved=this.buffers.get(cap.installation_id);this.draft=saved?.draft||null;this.dirty=Boolean(saved?.dirty);this.sequence=saved?.sequence||0;this.pendingRequest=saved?.pendingRequest||null;this.preview=null;this.partitionProposal=null;this.operation=null;this.installation=cap.installation_id;this.restoreCorrelation();
      }
      this.data=data;this.cap=cap;this.events=events;
      if(!this.dirty&&!this.preview&&!this.pendingRequest)this.draft=structuredClone(data.desired);
      if(data.pending||data.last_operation)this.operation=data.pending||data.last_operation;
      if(!options.preserveMessage)this.error="";this.hooks.render();
    } catch(err){if(this.read!==token||!this.hooks.owns(owner))return;if(this.hooks.authFailure(err,owner))return;this.error="Strict-limit status is unconfirmed. Your draft is kept.";this.hooks.render();}
  }
  input(target) {
    if(!this.draft)return;
    const mode=target.dataset.hrMode;
    if(mode){const model=this.draft.models.find(m=>m.model_key===target.dataset.hrGroup);if(!model||!['inherit','cap'].includes(target.value))return;model.limits[mode]=target.value==='inherit'?{mode:'inherit'}:{mode:'cap',value:this.draft.workload[mode]};this.sequence++;this.dirty=true;this.preview=null;this.partitionProposal=null;this.error="Inheritance changed in this draft. Removing a cap expands it to the parent and requires review.";this.hooks.render();return;}
    const field=target.dataset.hrField;if(!field)return;
    // Decimal comma accepted; exact bytes and integer constraints validated again by server.
    const n=Number(target.value.replace(',','.'));const group=target.dataset.hrGroup;
    if(group==='root')this.draft.root[field]=n*(field.includes('bytes')?2**30:field==='cpu_quota_us'?100000:1);
    else {const m=this.draft.models.find(x=>x.model_key===group);if(m)m.limits[field]={mode:'cap',value:n*(field.includes('bytes')?2**30:field==='cpu_quota_us'?100000:1)};}
    this.sequence++;this.dirty=true;this.preview=null;this.partitionProposal=null;this.error="Changes not applied";
  }
  partition(proposed,mode) {
    // This editor changes root/model caps only. Rebuild the uneditable partition
    // from the current committed policy; each lowering needs fresh explicit consent.
    proposed.control_reserve=structuredClone(this.data.desired.control_reserve);
    proposed.workload=structuredClone(this.data.desired.workload);
    const changes=[],conflicts=[],inherited=[];
    for(const field of ['memory_bytes','cpu_quota_us','storage_bytes','pids','inodes']) {
      const root=proposed.root[field],control=proposed.control_reserve[field],work=proposed.workload[field];
      if(!Number.isSafeInteger(root)||root<=control){conflicts.push(`Total limit ${field} must leave finite workload capacity above the saved control reserve.`);continue;}
      if(work>root-control){proposed.workload[field]=root-control;changes.push({field,root,control,from:work,workload:root-control});}
      for(const model of proposed.models) {
        const cap=model.limits[field];
        if(cap.mode==='inherit'){if(work!==proposed.workload[field])inherited.push(`${model.model_key}: ${field} follows the new parent`);}
        else if(cap.value>proposed.workload[field])conflicts.push(`Model ${model.model_key}: explicit ${field}=${cap.value} exceeds new workload limit ${proposed.workload[field]}. Lower the model limit in this editor and review again.`);
      }
    }
    return {proposed,mode,changes,conflicts,inherited,sequence:this.sequence,expectedRevision:this.data.revision};
  }
  partitionView(buttons) {
    const p=this.partitionProposal;if(!p)return '';
    const show=(key,value)=>`${value/(key.includes('bytes')?2**30:key==='cpu_quota_us'?100000:1)} ${key.includes('bytes')?"GiB":key==='cpu_quota_us'?"CPU per 100 ms":key==='pids'?"processes/threads":"inodes"}`;
    return `<section class="local-message" aria-label="${interfaceText("Proposed resource partition")}"><h3>${interfaceText("Proposed resource partition")}</h3><p>${interfaceText("Proposal only. Control reserves are kept and their minimum checked again. No limits or tasks change yet.")}</p><ul>${p.changes.map(x=>`<li>${e(x.field)}: total ${e(show(x.field,x.root))}; control ${e(show(x.field,x.control))}; workload ${e(show(x.field,x.from))} → ${e(show(x.field,x.workload))}</li>`).join('')}</ul><p>Models: ${e(p.inherited.join('; ')||"inherited and explicit caps do not expand; changes are listed below")}.</p>${p.conflicts.map(c=>`<p role="alert">${e(c)}</p>`).join('')}${buttons('confirm-partition',"Confirm partition and review",p.conflicts.length>0||p.sequence!==this.sequence||p.expectedRevision!==this.data.revision)}</section>`;
  }
  render() {
    if(!this.cap||!this.data)return `<section class=\"local-card\"><h2>${interfaceText("Advanced VM strict system limits")}</h2><p role=\"status\">${interfaceText("Checking boundary availability…")}</p><button class=\"button secondary\" data-action=\"hr-refresh\">${interfaceText("Refresh status")}</button></section>`;
    const simulated=this.cap.evidence_kind==='synthetic_fixture',available=this.cap.operations_available;
    const r=this.operation,buttons=(name,label,disabled=false)=>`<button type="button" class="button secondary" data-action="hr-${name}" ${disabled||this.command?'disabled':''}>${label}</button>`;
    const input=(group,key,value)=>`<label for="hr-${e(group)}-${e(key)}">${e(({memory_bytes:"Memory, GiB",cpu_quota_us:"CPU-time per 100 ms, CPU equivalents",storage_bytes:"Storage, GiB",pids:"Processes and threads",inodes:"Inodes"})[key])}<input id="hr-${e(group)}-${e(key)}" name="hr-${e(group)}-${e(key)}" data-hr-field="${e(key)}" data-hr-group="${e(group)}" value="${e(value/(key.includes('bytes')?2**30:key==='cpu_quota_us'?100000:1))}" inputmode="decimal" ${!available||(group!=='root'&&this.draft.models.find(m=>m.model_key===group)?.limits[key]?.mode==='inherit')?'disabled':''}></label>`;
    const form=this.draft?`<div class="local-form">${['memory_bytes','cpu_quota_us','storage_bytes','pids','inodes'].map(k=>input('root',k,this.draft.root[k])).join('')}<details><summary>${interfaceText("Per-model limits")}</summary>${this.draft.models.map(m=>`<p>Model ${e(m.model_key)} · all ${m.membership.length} versions; parent: workload</p>${['memory_bytes','cpu_quota_us','storage_bytes','pids','inodes'].map(k=>`<label for="hr-mode-${e(m.model_key)}-${k}">${e(k)}: inherit or cap<select id="hr-mode-${e(m.model_key)}-${k}" data-hr-mode="${k}" data-hr-group="${e(m.model_key)}" ${!available?'disabled':''}><option value="inherit" ${m.limits[k].mode==='inherit'?'selected':''}>${interfaceText("Within parent limit")}</option><option value="cap" ${m.limits[k].mode==='cap'?'selected':''}>${interfaceText("Set a separate cap")}</option></select></label><p>Parent: ${e(this.draft.workload[k])}; all instances and versions share the model scope. This is a ceiling, not a separate reservation.</p>${input(m.model_key,k,m.limits[k].value??this.draft.workload[k])}`).join('')}`).join('')||`<p>${interfaceText("Model scopes are not tested yet.")}</p>`}</details></div>`:'';
    return `<section class="local-card"><h2>${interfaceText("Advanced VM strict system limits")}</h2><p role="status">${simulated?"SIMULATION — isolated test adapter. Hard limits on Mac are unverified.":"Strict system limits are unavailable: there is no verified shared Mac limit for control, workers and helper processes."}</p><p>${interfaceText("Scope: the managed Advanced VM installation. Native Functions, Agents and Studio continue to use their own admission and runtime checks. Control reserves are included. GPU needs a separate check. Task budgets are separate.")}</p>${form}<p role="status">${e(this.error)}</p><div class="local-actions">${buttons('refresh',"Refresh status")}${this.pendingRequest?buttons('lookup',"Check previous operation"):''}${buttons('draft',"Save draft",!this.draft)}${buttons('preview',"Review changes",!available||!this.draft||Boolean(this.pendingRequest))}${buttons('drain',"Apply after current work finishes",!available||!this.draft||Boolean(this.pendingRequest))}${buttons('force-preview',"Review forced reduction",!available||!this.draft||Boolean(this.pendingRequest))}</div>${this.partitionView(buttons)}<p>${interfaceText("The draft stays in this tab until an operation is confirmed. Closing the tab may lose unsaved input.")}</p>${this.preview?`<p>Preview: ${e(this.preview.blockers.join(', ')||"Plan checked")}; writes ${this.preview.steps.length}. Current version ${this.preview.expected_revision}.</p>${buttons('apply',"Apply",this.preview.blockers.length>0||this.preview.mode==='force'||Boolean(this.pendingRequest))}${this.preview.mode==='force'?`<p role="alert">${interfaceText("Affected work will stop. Partial results and unknown effects stay. A stop acknowledgement does not prove completion.")}</p>${buttons('force-apply',"Confirm stop and apply",this.preview.blockers.length>0||Boolean(this.pendingRequest))}`:''}`:''}<h3>${interfaceText("Desired, effective and actual values")}</h3><p>Version ${this.data.revision}; Advanced VM launches blocked: ${this.data.go_fenced?"yes":"no"}; reasons ${e(this.data.guards.join(', ')||"no")}.</p><details><summary>${interfaceText("Saved target and last confirmed target")}</summary><pre class="local-text">${e(JSON.stringify({desired:this.data.desired,last_fully_effective:this.data.last_fully_effective},null,2))}</pre></details><p>Actual: ${this.data.actual.length?"field confirmations below":"no current confirmed readings"}</p><details><summary>${interfaceText("Latest field readback")}</summary><pre class="local-text">${e(JSON.stringify(this.data.actual,null,2))}</pre></details>${r?`<p role="status">Operation: ${e(r.state)} · ${e(r.reason)}. First write: ${e(r.first_write)}. This is not a complete runtime qualification.</p><div class="local-actions">${buttons('lookup',"Check previous operation")}${buttons('continue',"Continue verified change",['effective','cancelled','refused','failed'].includes(r.state))}${buttons('cancel',"Cancel pending change",['effective','cancelled','refused','failed'].includes(r.state))}${buttons('reconcile',"Check actual outcome",['effective','cancelled','refused','failed'].includes(r.state))}</div>`:''}${buttons('revalidate',"Revalidate boundary",!available)}<h3>${interfaceText("Limits and events")}</h3><ul>${this.events.slice(-12).map(x=>`<li>${e(x.kind)}: ${e(x.reason)}</li>`).join('')||`<li>${interfaceText("No events yet")}</li>`}</ul></section>`;
  }
  async action(action) {
    if(action==='refresh'){await this.refresh();return;}
    if(this.command)return;
    const owner=this.hooks.owner(),token={};this.command=token;this.read=null;const seq=this.sequence;
    const post=(p,body)=>this.client.call('/resource-boundary'+p,{method:'POST',body});
    try {
      if(action==='draft'){this.error="Draft held in this tab. System limits stay unchanged.";return;}
      if(['preview','drain','force-preview','confirm-partition'].includes(action)) {
        if(this.pendingRequest){this.error="Previous outcome unconfirmed. Check its original key; no new request was created.";return;}
        let proposed,mode;
        if(action==='confirm-partition') {
          const p=this.partitionProposal;
          if(!p||p.sequence!==seq||p.expectedRevision!==this.data.revision||p.conflicts.length){this.error="Proposal outdated or conflicting. Your input is kept; review again.";return;}
          proposed=structuredClone(p.proposed);mode=p.mode;this.draft=structuredClone(proposed);this.dirty=true;this.partitionProposal=null;
        } else {
          mode=action==='drain'?'drain':action==='force-preview'?'force':'safe';
          const p=this.partition(structuredClone(this.draft),mode);
          if(p.changes.length||p.conflicts.length){this.partitionProposal=p;this.preview=null;this.error="Review the partition and model impact before submitting the full proposal.";return;}
          proposed=p.proposed;
        }
        proposed.revision=this.data.revision+1;
        const result=await post('/previews',{proposed,expected_revision:this.data.revision,mode});
        if(!this.current(owner,token)||this.sequence!==seq)return;this.preview=result;
      } else if(['apply','force-apply'].includes(action)) {
        if(this.pendingRequest){this.error="Previous outcome unknown. Check the original key; no new request was sent.";return;}
        if(!this.preview){this.error="Input changed. Review a new plan; limits stay unchanged.";return;}
        if(!this.pendingRequest) {
          const request={schema_version:1,operation_id:operationKey(),preview_id:this.preview.preview_id,preview_digest:this.preview.preview_digest,expected_revision:this.preview.expected_revision,grant_id:this.preview.preview_id};
          // Canonical digest is issued through WebCrypto using the closed ASCII-only request fields.
          const raw=JSON.stringify(Object.fromEntries(Object.keys(request).sort().map(k=>[k,request[k]])));
          request.request_digest=[...new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(raw)))].map(x=>x.toString(16).padStart(2,'0')).join('');
          if(!this.current(owner,token)||seq!==this.sequence)return;this.pendingRequest=request;this.saveCorrelation();
        }
        const result=await post(action==='force-apply'?'/force':'/operations',action==='force-apply'?{request:this.pendingRequest,confirmed:true}:this.pendingRequest);
        if(!this.current(owner,token))return;this.operation=result;this.pendingRequest=null;if(this.sequence===seq)this.dirty=false;
      } else if(action==='lookup') {
        const id=this.pendingRequest?.operation_id||this.operation?.operation_id;
        const result=await this.client.call('/resource-boundary/operations/'+id);if(!this.current(owner,token))return;this.operation=result;this.pendingRequest=null;
      } else if(action==='revalidate') {await post('/revalidate',{});}
      else {
        const r=this.operation;const name=action==='cancel'?'cancel-pending':action;
        const result=await post('/operations/'+r.operation_id+'/'+name,action==='cancel'?{schema_version:1,operation_id:r.operation_id,expected_operation_revision:r.operation_revision}:{});
        if(!this.current(owner,token))return;this.operation=result;
      }
      if(this.current(owner,token))this.error="Command result confirmed. The next step still requires current permission.";
    } catch(err) {
      if(this.hooks.authFailure(err,owner)||!this.current(owner,token))return;
      const proof=err.rejection,q=this.pendingRequest;
      const rejected=['apply','force-apply'].includes(action)&&q&&proof?.outcome==='not_accepted'&&proof.operation_id===q.operation_id&&proof.request_digest===q.request_digest;
      if(rejected){this.pendingRequest=null;this.preview=null;this.partitionProposal=null;this.dirty=true;}
      if(err.status===412){this.preview=null;this.partitionProposal=null;this.dirty=true;}
      this.error=rejected?(err.code==='preview_expired'?"Review expired. The request was not accepted. Your input is kept; review again.":err.code==='preview_missing'?"The expired review was removed. The request was not accepted. Your input is kept; get a new review.":"Version conflict. The request was not accepted. Your input is kept; review again."):this.pendingRequest?"Outcome unconfirmed. Check the previous operation; no new key was created.":err.status===412?"Version conflict. Your input is kept; review again.":`Change unconfirmed: ${err.code||"connection error"}`;
    }
    finally {if(this.hooks.owns(owner))this.saveCorrelation();if(this.command===token)this.command=null;if(this.hooks.owns(owner)){this.hooks.render();await this.refresh({preserveMessage:true});}}
  }
}
