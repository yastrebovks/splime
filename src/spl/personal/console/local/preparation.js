import {ui as interfaceText} from './ui-copy.js';
/** Durable07 preparation. No prompt storage, no auto-run on refresh. */
import { escapeText as e, operationKey } from './client.js';
const META = 'splime.local.preparation07.v1';
const terminal = s => ['completed','cancelled','failed','unavailable','paused'].includes(s);
export class PreparationScreen {
  constructor(screen) { this.screen=screen; this.pending=null; this.reset(); }
  reset() { this.data=null; this.plan=null; this.notice=''; this.busy=false; this.read=null; }
  retire() { this.plan=null; this.busy=false; this.read=null; }
  save() {
    try { sessionStorage.setItem(META,JSON.stringify({installation:this.screen.client.session?.installation_id,project:this.screen.client.session?.project_id,pending:this.pending})); } catch {}
  }
  restore() {
    try {
      const value=JSON.parse(sessionStorage.getItem(META));
      if(value?.installation!==this.screen.client.session?.installation_id || value?.project!==this.screen.client.session?.project_id) {this.pending=null;return;}
      const p=value.pending;
      if(p && ['operation_id','plan_id'].every(k=>/^[a-f0-9-]{36}$/.test(p[k])) && /^[a-f0-9]{64}$/.test(p.digest)) this.pending=p;
    } catch {}
  }
  receipt(r,p) {return r?.schema_version===1 && r.installation_id===this.screen.client.session?.installation_id && r.project_id===this.screen.client.session?.project_id && r.operation_id===p.operation_id && r.kind==='preparation' && r.plan_id===p.plan_id && r.plan_digest===p.digest && Number.isSafeInteger(r.revision) && r.revision>=1 && ['accepted','preparing_files','loading','self_testing','ready','generating','waiting_resources','cancelling','completed','failed','cancelled','unavailable','paused','unknown'].includes(r.state);}
  async refresh() {
    const s=this.screen,t=s.token(); const read={};this.read=read;
    try {
      const data=await s.client.call('/model-runtime');
      if(this.read!==read || !s.current(t)) return;
      this.data=data;this.restore();
      if(this.pending && data.operations.some(r=>this.receipt(r,this.pending))) {this.pending=null;this.save();}
    } catch(err) {s.fail(err,t);}
    finally {if(this.read===read)this.read=null;}
  }
  async action(action,id) {
    const s=this.screen;
    if(this.busy) return;
    const t=s.token(); const busy={};this.busy=busy;this.notice='';
    try {
      const entry=s.data?.entries.find(x=>x.id===s.selected);
      if(action==='preview') {
        if(this.pending)return;
        const result=await s.client.call('/model-preparation-plans',{method:'POST',body:{schema_version:1,profile_id:entry.id,profile_revision:entry.revision,settings:{...s.settings},return_context:s.returnContext()}});
        if(!s.current(t))return;this.plan=result;
      } else if(action==='prepare') {
        if(!this.plan || this.plan.blocked_reason || this.pending)return;
        this.pending={operation_id:operationKey(),plan_id:this.plan.plan_id,digest:this.plan.digest};this.save();
        const p=this.pending;
        const result=await s.client.call('/model-preparations',{method:'POST',body:{schema_version:1,...p}});
        if(!s.current(t))return;
        if(!this.receipt(result,p))throw {code:'receipt_pending'};
        this.pending=null;this.save();this.notice="Preparation accepted. Draft and rules stay unchanged.";
      } else if(action==='lookup' || action==='close') {
        const p=this.pending;if(!p)return;
        const result=await s.client.call(action==='lookup'?`/model-runtime/operations/${p.operation_id}`:`/model-preparations/${p.operation_id}/close-unaccepted`,action==='lookup'?{}:{method:'POST',body:{schema_version:1,plan_id:p.plan_id,digest:p.digest}});
        if(!s.current(t))return;
        if(!this.receipt(result,p))throw {code:'receipt_pending'};
        this.pending=null;this.save();this.notice="Previous outcome found in history.";
      } else if(action==='load') {
        if(this.pending)return;
        await s.client.call('/model-runtime/load',{method:'POST',body:{schema_version:1,operation_id:operationKey(),profile_id:entry.id,profile_revision:entry.revision,settings:{...s.settings}}});
        if(!s.current(t))return;this.notice="Model loading accepted. Watch its generation status.";
      } else if(action==='unload') {
        await s.client.call('/model-runtime/unload',{method:'POST',body:{schema_version:1,operation_id:operationKey(),generation:this.data.slot.generation}});
        if(!s.current(t))return;this.notice="Unload confirmed after physical completion only.";
      } else if(action==='cancel') {
        const result=await s.client.call(`/model-runtime/operations/${id}/cancel`,{method:'POST',body:{schema_version:1}});
        if(!s.current(t))return;this.notice=result.state==='cancelled'?"Cancellation and physical completion confirmed.":"Completion is unconfirmed. New execution is blocked.";
      } else if(action==='reconcile') {
        await s.client.call('/model-runtime/reconcile',{method:'POST',body:{schema_version:1}});
        if(!s.current(t))return;this.notice="Saved completion proof checked. No new model was started.";
      }
      if(s.current(t)){await this.refresh();s.ticks=60;s.redraw();}
    } catch(err) {if(s.current(t)){this.notice=`Action unavailable: ${err.code||'unknown'}. Review the complete package and exact settings. Nothing is installed automatically.`;}s.fail(err,t);}
    finally {if(this.busy===busy){this.busy=false;if(s.current(t))s.redraw();}}
  }
  page() {
    const s=this.screen,p=this.plan,d=this.data;
    const label = r => r.state==='completed' && r.reason==='qualified_unloaded' ? (r.result?.self_test==='EXACT_MODEL_PASS'?"Execution tested · Unloaded":"Test process checked · Not a model · Unloaded") : ({completed:"Operation completed · Unloaded",ready:"Loaded · Bounded self-test passed",unknown:"Physical outcome unknown · Resources held",cancelled:"Cancelled",paused:"Interrupted · Continue explicitly",unavailable:"Unavailable",failed:"Error",loading:"Loading into memory",self_testing:"Checking execution",accepted:"Accepted",waiting_resources:"Waiting for resources · Runtime inactive",preparing_files:"Preparing files",cancelling:"Waiting for physical completion"})[r.state]||r.state;
    return `<section class="local-card" id="runtime07"><h2>${interfaceText("Set up model")}</h2><p>${interfaceText("Files and execution are checked separately. Readiness needs a test of this exact package and settings on this device. Viewing or refreshing starts nothing.")}</p><p>${interfaceText("One local request, followed by unload for confirmed resource release. Native tools and thinking are unavailable.")}</p><button class="button secondary" data-model-action="runtime-preview" ${this.busy||this.pending?'disabled':''}>${interfaceText("Review execution setup")}</button><button class="button secondary" data-model-action="runtime-reconcile" ${this.busy?'disabled':''}>${interfaceText("Check previous completion")}</button>${p && !p.self_test_required && !p.blocked_reason?`<button class="button secondary" data-model-action="runtime-load" ${this.busy||this.pending?"disabled":""}>${interfaceText("Load tested configuration")}</button>`:""}${d?.runtime_state==="ready"?`<button class="button secondary" data-model-action="runtime-unload" ${this.busy?"disabled":""}>${interfaceText("Unload model")}</button>`:""}${this.notice?`<p role="status">${e(this.notice)}</p>`:''}${this.pending?`<p role="status">${interfaceText("Previous request outcome unknown. A new key is blocked.")}</p><button class="button secondary" data-model-action="runtime-lookup">${interfaceText("Check previous status")}</button><button class="button secondary" data-model-action="runtime-close">${interfaceText("Close unaccepted request")}</button>`:''}</section>${p?`<section class="local-card"><h2>${interfaceText("Preparation and test plan")}</h2><p>Download ${(p.download.missing_body_bytes/1e9).toFixed(6)} GB; network budget ${e(p.download.network_budget_bytes)} bytes. Peak extra disk space ${e(p.peak_extra_disk_bytes)} bytes; reserve ${e(p.disk_reserve_bytes)}.</p><p>Local check: one attempt, up to ${e(p.bounds.operation_seconds)} s per operation, ${e(p.bounds.self_test_tokens)} output tokens. The model unloads afterward; no task is created and limits are not increased.</p><details><summary>${interfaceText("Exact configuration and resources")}</summary><code>${e(p.tuple.digest)}</code><p>${e(JSON.stringify(p.settings))}</p><p>${e(JSON.stringify(p.download.entry.technical.resource_estimate))}</p></details>${p.blocked_reason?`<p role="status">Execution unavailable: ${e(p.blocked_reason)}. Installation and execution are never enabled automatically.</p>`:''}<button class="button primary" data-model-action="runtime-prepare" ${p.blocked_reason||this.pending||this.busy?'disabled':''}>${p.download.missing_body_bytes?`Prepare — download ${(p.download.missing_body_bytes/1e9).toFixed(6)} GB`:"Check execution"}</button></section>`:''}<section class="local-card"><h2>${interfaceText("Setup and runtime history")}</h2>${d?.operations.map(r=>`<article><h3>${e(label(r))}</h3><details><summary>${interfaceText("Reason and check scope")}</summary><p>${e(r.reason)}</p></details><p>${r.evidence_kind==='CONTROLLED_PROCESS'?"Synthetic process, not inference":"Exact profile; live acceptance separately"}</p><details><summary>${interfaceText("Identity and version")}</summary><code>${e(r.operation_id)}</code><p>Generation ${e(r.generation)} · version ${e(r.revision)}</p></details>${!terminal(r.state)?`<button class="button secondary" data-model-action="runtime-cancel" data-model-id="${e(r.operation_id)}">${interfaceText("Cancel and wait for completion")}</button>`:''}${r.state==='completed' && r.result?.value && r.result?.validation==='closed-json-v1' && r.result?.physical_end==='owned_tree_ended'?`<h4>${interfaceText("Validated reply")}</h4><pre>${e(JSON.stringify(r.result.value))}</pre>`:''}${r.result?.timing11?`<details><summary>${interfaceText("Wait, load and inference timing")}</summary><pre>${e(JSON.stringify(r.result.timing11,null,2))}</pre><p>${interfaceText("Intervals for this operation, not a promise of faster execution.")}</p></details>`:''}${r.result?.self_test?`<p>Local check: ${e(r.result.self_test)}</p>`:''}${r.return_context?`<a href="#draft/${e(r.return_context.draft_id)}">${interfaceText("Return to the same draft")}</a><p>${interfaceText("If the draft changed or was deleted, review it. Text and settings are not applied automatically.")}</p>`:''}</article>`).join('')||`<p>${interfaceText("No operations yet. Setup is optional for Python-only solutions.")}</p>`}</section>`;
  }
}
