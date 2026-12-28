import {ui as interfaceText} from './ui-copy.js';
import {humanBytes,licenseNote,modelStatus,masterDetail} from './density.js';
/** Data-only Model Hub06; all authority remains in the existing Local API. */
import { PreparationScreen } from "./preparation.js";
import { escapeText as e, operationKey } from "./client.js";
const META = "splime.local.models.v1";
const terminal = x => ["completed", "failed", "cancelled", "rejected"].includes(x);
const bytes = humanBytes;
const reason = code => ({ source_expiry_unknown_or_stale: "A previous version stopped before contacting the CDN. History is kept; review a new plan explicitly.", download_consent_required: "Approve this download plan explicitly first.", plan_changed: "The plan changed. Review a new plan.", return_context_stale: "The draft changed in another tab. Return and review its saved version.", download_budget_disabled: "The download budget is zero. Model weights will not be downloaded.", model_files_busy: "Another owner is using the files. Wait for completion, then check again.", network_budget_exhausted: "The transfer budget is used up. Another request does not reset usage.", model_references_active: "Tasks, policies or preparation still reference these files. Review their references.", revision_conflict: "Status changed elsewhere. Refresh first.", receipt_pending: "The outcome is unknown. Check the previous request or explicitly close an unaccepted request.", connection_lost: "No response received. Check the previous request before creating another.", source_http_refused: "The source refused access. Transfer stopped without reading the body or retrying automatically.", source_identity_changed: "The source changed. Chunks were not combined; review the source.", response_range_invalid: "The source returned an invalid range. Transfer stopped.", file_hash_mismatch: "Checksum mismatch. Files are unverified; check the source and review a new plan.", profile_information_only: "The full runtime package is unconfirmed. Download unavailable." })[code] || "The action is not confirmed. Check its diagnostic code and refresh before continuing.";
const stateLabel = code => ({accepted:"Accepted",downloading:"Downloading",verifying:"Checking files",pausing:"Pausing",paused:"Paused",cancelling:"Cancelling",cancelled:"Cancelled",completed:"Download completed",failed:"Download failed",rejected:"Closed without download",verified:"Files verified",absent:"Files missing",corrupt:"Integrity check failed",unknown:"Status unknown"})[code] || "Status needs checking";
const fitLabel = code => ({compatible:"supported",supported:"supported",unsupported:"unsupported",unknown:"unknown",fits:"estimated to fit",exceeds:"exceeds limit",available:"available",waiting:"waiting for resources",estimated:"estimated; execution untested",unqualified:"untested",estimated_unqualified:"estimated; execution untested",exceeds_cap:"exceeds limit",waiting_resources:"waiting for resources"})[code] || "unconfirmed";
const settingLabel = code => ({context_tokens:"Context length, tokens",batch_tokens:"Batch size, tokens",parallel_requests:"Parallel requests",gpu_layers:"GPU layers",temperature:"Temperature"})[code] || code;
const roleLabel = code => ({weights:"Weights",runtime_binary:"Runtime executable",runtime_dependency:"Runtime dependency",tokenizer:"Tokenizer",template:"Chat template",config:"Configuration",projector:"Projector"})[code] || code;
// Publisher model cards, checked 2026-11-24. These are declared languages,
// separate from this installation's runtime and quality measurements.
function languageLabel(entry) {
  return entry.family==='Qwen2.5' && /^Qwen\/Qwen2\.5-(?:0\.5|1\.5|3)B-Instruct$/.test(entry.provenance?.base_model||'')
    ? 'Multilingual: English, Chinese, French, Spanish, Portuguese, German, Italian, Russian, Japanese, Korean, Vietnamese, Thai, Arabic and more (publisher-declared)'
    : entry.languages.map(v=>v==='en'?'English':v).join(', ');
}
function commandMessage(action, receipt) {
  if (receipt.state === "completed") return receipt.files_verified === true && receipt.current_file_state === "verified" ? "Files verified. Download completed; runtime has not been checked." : `Download completion is saved in history. Current files: ${stateLabel(receipt.current_file_state)}; check again before use. Runtime has not been tested.`;
  if (receipt.state === "failed") return "The operation failed. See its history for the reason and next step.";
  if (receipt.state === "rejected") return "Request closed without download.";
  if (receipt.state === "cancelled") return "Cancellation confirmed. Verified files are kept." + (receipt.physical_io_active ? " Shared transfers for other requests continue." : "");
  if (action === "pause") return receipt.state === "paused" ? "Paused. Continue explicitly when ready." + (receipt.physical_io_active ? " Shared transfers for other requests continue." : "") : "Pause accepted. Waiting for owned I/O completion.";
  if (action === "cancel") return "Cancellation accepted. Waiting for owned I/O completion.";
  return receipt.state === "paused" ? "Continuation paused. Check the reason in history." : "Continuation accepted. Watching transfer and file verification.";
}
export class ModelScreen {
  constructor(client, { render, owner, owns, authFailure, returnContext }) {
    Object.assign(this, { client, redraw: render, owner, owns, authFailure, returnContext }); this.preparation = new PreparationScreen(this); this.reset();
  }
  reset() { this.preparation?.reset(); this.generation = (this.generation || 0) + 1; this.data = null; this.selected = null; this.settings = {}; this.plan = null; this.message = ""; this.commandNotice = null; this.diagnostic = ""; this.busy = null; this.read = null; this.pending = null; this.detailOpen=false; this.filter = "all"; this.query = ""; this.compatibility = "all"; this.recommendations = null; this.deletePlan = null; this.ticks = 0; }
  retire() { this.preparation?.retire(); this.commandNotice = null; this.read = null; this.generation++; this.busy = null; }
  saveMeta() {
    // Opaque identifiers/settings only; never prompt, URL, source path or credentials.
    const value = { installation_id: this.client.session?.installation_id, project_id: this.client.session?.project_id, selected: this.selected, settings: this.settings, pending: this.pending };
    try { sessionStorage.setItem(META, JSON.stringify(value)); } catch { /* server operation history is authoritative */ }
  }
  restoreMeta() {
    try {
      const v = JSON.parse(sessionStorage.getItem(META));
      if (v?.installation_id !== this.client.session?.installation_id || v?.project_id !== this.client.session?.project_id) return;
      const entry = this.data.entries.find(x => x.id === v.selected);
      if (entry) { this.selected = entry.id; if (entry.technical && Object.keys(v.settings || {}).length === 4 && Object.entries(v.settings).every(([k,x]) => entry.technical.supported_settings[k]?.includes(x))) this.settings = v.settings; }
      const p = v.pending;
      if (p && /^[a-f0-9-]{36}$/.test(p.operation_id) && /^[a-f0-9-]{36}$/.test(p.plan_id) && /^[a-f0-9]{64}$/.test(p.digest)) this.pending = { operation_id:p.operation_id, plan_id:p.plan_id, digest:p.digest, return_context:p.return_context || null };
    } catch { /* malformed local metadata grants no permission */ }
  }
  provenReceipt(value, pending) {
    return !!value && value.schema_version === 1 && value.installation_id === this.client.session?.installation_id && value.project_id === this.client.session?.project_id
      && value.operation_id === pending.operation_id && value.plan_id === pending.plan_id && value.plan_digest === pending.digest
      && ["accepted","downloading","verifying","pausing","paused","cancelling","completed","failed","cancelled","rejected"].includes(value.state)
      && Number.isSafeInteger(value.revision) && value.revision >= 1 && (value.return_context == null && pending.return_context == null || value.return_context && pending.return_context && ["draft_id","draft_revision","editor_generation"].every(k => value.return_context[k] === pending.return_context[k]));
  }
  token(selection = true) { return { owner: this.owner(), generation: this.generation, selected: selection ? this.selected : null, settings: selection ? JSON.stringify(this.settings) : null }; }
  current(t) { return this.owns(t.owner) && t.generation === this.generation && (t.selected === null || t.selected === this.selected && t.settings === JSON.stringify(this.settings)); }
  fail(err, t) { if (this.authFailure(err, t.owner) || !this.current(t)) return; if (err.code !== "stale_response") { this.commandNotice = null; this.diagnostic = err.code || "unknown"; this.message = reason(err.code); this.redraw(); } }
  async enter() { this.retire(); const params=new URLSearchParams(globalThis.location?.hash?.split('?')[1]||'');if(['all','installed','recommended'].includes(params.get('view')))this.filter=params.get('view');if(['all','supported','unsupported','unknown'].includes(params.get('compatibility')))this.compatibility=params.get('compatibility');this.routeModel=params.get('model');this.detailOpen=Boolean(this.routeModel);this.ticks = 60; await this.refresh(true); }
  async refresh(initial = false) {
    if (this.read) return;
    const t = this.token(false); this.read = t;
    try {
      const [catalog,recommendations] = await Promise.allSettled([this.client.call("/models"),this.client.call('/model-recommendations',{method:'POST',body:{purpose:'answer',language:'en',manual:null}})]);
      if (recommendations.status==='rejected'&&this.authFailure(recommendations.reason,t.owner))return;
      if (catalog.status==='rejected')throw catalog.reason;
      const value=catalog.value;
      if (!this.current(t))return;
      this.recommendations=recommendations.status==='fulfilled'?recommendations.value:null;
      if (this.read !== t || !this.current(t)) return;
      const oldDigest = this.data?.catalog_digest; this.data = value;
      if (initial && !this.selected) this.restoreMeta();
      if(initial&&this.routeModel&&value.entries.some(x=>x.id===this.routeModel))this.select(this.routeModel,false);
      if (!this.selected || !value.entries.some(x => x.id === this.selected)) this.select(value.entries[0]?.id, false);
      if (oldDigest && oldDigest !== value.catalog_digest) { this.plan = null; this.commandNotice = null; this.message = "Catalog updated. Review a new plan before changing anything. Existing files and pins are kept."; }
      if (this.pending && value.operations.some(x => this.provenReceipt(x, this.pending))) { this.pending = null; this.saveMeta(); }
      if (this.commandNotice) {
        const n = this.commandNotice, receipt = value.operations.find(x => this.provenReceipt(x, n) && x.revision >= n.revision);
        if (receipt) this.message = commandMessage(n.action, receipt);
      }
      const renderOwner = this.token(false);
      this.preparation.refresh().then(() => { if (this.current(renderOwner)) this.redraw(); });
      if (this.current(renderOwner)) this.redraw();
    } catch (err) { this.fail(err, t); }
    finally { if (this.read === t) this.read = null; }
  }
  select(id, redraw = true) {
    this.preparation.retire(); this.generation++; this.read = null; this.busy = null; this.selected = id; this.plan = null; this.deletePlan = null; this.message = ""; this.commandNotice = null; this.diagnostic = "";
    if(redraw)this.detailOpen=true;
    this.settings = { ...(this.data?.entries.find(x => x.id === id)?.technical?.settings || {}) }; this.saveMeta(); if (redraw) {this.viewURL();this.redraw();globalThis.document?.querySelector?.('[data-model-detail-title]')?.focus?.({preventScroll:true});}
  }
  input(target) {
    if(target.id==='model-query13'){this.query=target.value.slice(0,256);return true;}
    if(target.id==='model-compatibility13'){this.compatibility=target.value;this.viewURL();this.redraw();return true;}
    if (!target.dataset.modelSetting) return false;
    this.preparation.retire(); this.settings[target.dataset.modelSetting] = Number(target.value); this.generation++; this.read = null; this.busy = null; this.plan = null; this.commandNotice = null; this.message = "Settings changed. Review a new plan."; this.saveMeta(); this.redraw(); return true;
  }
  viewURL(){if(globalThis.history&&globalThis.location){const p=new URLSearchParams(globalThis.location.hash?.split('?')[1]||'');p.set('view',this.filter);p.set('compatibility',this.compatibility);if(this.detailOpen&&this.selected)p.set('model',this.selected);else p.delete('model');history.replaceState(null,'','#library/models?'+p);}}

  async action(action, id = null) {
    if (action.startsWith("runtime-")) { await this.preparation.action(action.slice(8),id); return; }
    if(action==='back'){this.detailOpen=false;this.viewURL();this.redraw();globalThis.document?.querySelector?.('[data-model-action="select"][data-model-id="'+this.selected+'"]')?.focus?.();return;}
    if (action === "select") { this.select(id); return; }
    if (action === "filter") { if(['all','installed','recommended'].includes(id))this.filter=id;this.viewURL(); this.redraw(); return; }
    if(action==='search'){this.redraw();return;}
    if(action==='clear-filters'){this.query='';this.compatibility='all';this.filter='all';this.viewURL();this.redraw();return;}
    if (action === "refresh") { this.ticks = 60; await this.refresh(); return; }
    if (this.busy) return;
    const t = this.token(), b = {}; this.busy = b; this.message = ""; this.commandNotice = null; this.diagnostic = "";
    try {
      const entry = this.data?.entries.find(x => x.id === this.selected);
      if (action === "preview") {
        if (!entry?.technical || this.pending) return;
        const result = await this.client.call("/model-download-plans", { method: "POST", body: { schema_version:1, profile_id:entry.id, profile_revision:entry.revision, settings:{...this.settings}, return_context:this.returnContext() } });
        if (!this.current(t)) return; this.plan = result;
      } else if (action === "download") {
        if (!this.plan || this.plan.blocked_reason || this.pending) return;
        const p = this.plan;
        this.pending = { operation_id:operationKey(), plan_id:p.id, digest:p.digest, return_context:p.return_context || null }; this.saveMeta();
        const result = await this.client.call("/model-downloads", { method:"POST", body:{schema_version:1, operation_id:this.pending.operation_id, plan_id:this.pending.plan_id, digest:this.pending.digest} });
        if (!this.current(t)) return;
        if (!this.pending || !this.provenReceipt(result,this.pending)) throw {code:"receipt_pending"};
        this.pending = null; this.saveMeta(); this.message = "Request accepted. Its status appears below; no task was created."; this.ticks = 60;
      } else if (action === "lookup" || action === "close") {
        const p = this.pending; if (!p) return;
        const result = await this.client.call(action === "lookup" ? `/model-downloads/${p.operation_id}` : `/model-downloads/${p.operation_id}/close-unaccepted`, action === "lookup" ? {} : {method:"POST",body:{schema_version:1,plan_id:p.plan_id,digest:p.digest}});
        if (!this.current(t) || this.pending !== p) return;
        if (!this.provenReceipt(result,p)) throw {code:"receipt_pending"};
        this.pending = null; this.saveMeta(); this.message = result.state === "rejected" ? "The previous request is confirmed closed. Start a new download explicitly." : "Previous request found. Its history appears below.";
      } else if (["pause", "resume", "cancel"].includes(action)) {
        const op = this.data.operations.find(x => x.operation_id === id); if (!op) return;
        const result = await this.client.call(`/model-downloads/${id}/commands`, {method:"POST",body:{schema_version:1,command_id:operationKey(),action,expected_revision:op.revision}});
        if (!this.current(t)) return;
        const notice = { action, operation_id:id, plan_id:op.plan_id, digest:op.plan_digest, return_context:op.return_context || null, revision:result?.revision };
        if (!this.provenReceipt(result,notice)) throw {code:"receipt_pending"};
        this.commandNotice = notice; this.message = commandMessage(action,result); this.ticks = 60;
      } else if (action === "delete-preview") {
        const p = await this.client.call(`/model-installations/${id}/delete-preview`, {method:"POST",body:{schema_version:1}});
        if (!this.current(t)) return; this.deletePlan = p;
      } else if (action === "delete") {
        const p = this.deletePlan; if (!p || p.references.length) return;
        await this.client.call("/model-file-deletions", {method:"POST",body:{schema_version:1,operation_id:operationKey(),plan_id:p.id,digest:p.digest}});
        if (!this.current(t)) return; this.deletePlan = null; this.message = "File deletion confirmed. History and technical identities are kept. No model process was started.";
      }
      if (this.current(t)) { this.redraw(); await this.refresh(); }
    } catch (err) { this.fail(err, t); }
    finally { if (this.busy === b) { this.busy = null; if (this.current(t)) this.redraw(); } }
  }
  page() {
    const d = this.data;
    const intro = `<div class="personal-model-intro"><p>${interfaceText("Choose from the local catalog. Installing a model requires your review.")}</p><button class="button secondary" data-model-action="refresh">${interfaceText("Refresh")}</button></div>`;
    if (!d) return intro + (this.message ? `<section class="local-message" role="status">${e(this.message)}${this.diagnostic ? `<details><summary>${interfaceText("Diagnostic code")}</summary><code>${e(this.diagnostic)}</code></details>` : ""}</section>` : "") + `<section class=\"local-card\" role=\"status\">${interfaceText("Loading local catalog…")}</section>`;
    const selected = d.entries.find(x => x.id === this.selected), t = selected?.technical;
    const pending = this.pending ? `<section class="local-message" role="status"><h3>Checking download status → Check status</h3><p>${interfaceText("New requests are blocked. Choosing another card does not allow replay.")}</p><code>${e(this.pending.operation_id)}</code><div class="local-actions"><button class="button secondary" data-model-action="lookup">${interfaceText("Check previous status")}</button><button class="button secondary" data-model-action="close">${interfaceText("Close unaccepted request")}</button></div></section>` : "";
    const recommended=[this.recommendations?.selected,...(this.recommendations?.alternatives||[])].filter(x=>x?.eligible&&x.assessment?.quality?.quality_pass===true);
    const list = d.entries.filter(x => (this.filter !== "installed" || d.installations.some(i => i.metadata.id === x.id && i.state !== "absent"))&&(this.filter!=='recommended'||recommended.some(r=>r.reference.id===x.id&&r.reference.revision===x.revision))&&(this.compatibility==='all'||(x.assessment.static_compatibility==='supported'?'compatible':x.assessment.static_compatibility)===(this.compatibility==='supported'?'compatible':this.compatibility))&&(!this.query||[x.name,x.description,x.family,x.author,humanBytes((x.technical?.files||x.candidate?.files||[]).filter(f=>f.roles.includes('weights')).reduce((n,f)=>n+f.bytes,0))].join(' ').toLocaleLowerCase('en-US').includes(this.query.toLocaleLowerCase('en-US'))));
    const modelBytes=x=>(x.technical?.files||x.candidate?.files||[]).filter(f=>f.roles.includes('weights')).reduce((n,f)=>n+f.bytes,0);
    const cards = `<section class="local-card personal-model-list"><h2>${interfaceText("Catalog")}</h2><div class="personal-model-toolbar"><div class="local-actions" aria-label="${interfaceText("Model filters")}">${[['all','All models'],['installed','Installed'],['recommended','Recommended']].map(([id,label])=>`<button class="button secondary" data-model-action="filter" data-model-id="${id}" aria-pressed="${this.filter===id}">${label}</button>`).join('')}</div><label for="model-query13">${interfaceText("Search models")}<input type="search" id="model-query13" value="${e(this.query)}" maxlength="256"></label><label for="model-compatibility13">${interfaceText("Compatibility")}<select id="model-compatibility13">${[['all','All devices'],['supported','Supported'],['unsupported','Unsupported'],['unknown','Unknown']].map(([id,label])=>`<option value="${id}" ${this.compatibility===id?'selected':''}>${label}</option>`).join('')}</select></label><button class="button secondary" data-model-action="search">${interfaceText("Search")}</button><button class="button secondary" data-model-action="clear-filters">${interfaceText("Clear filters")}</button></div><div class="personal-table-wrap"><table class="personal-data-table personal-models-table" aria-label="${interfaceText("Models")}"><thead><tr><th scope="col" class="column-name">${interfaceText("Model")}</th><th scope="col">${interfaceText("Weights")}</th><th scope="col" class="model-language">${interfaceText("Languages")}</th><th scope="col" class="model-license">${interfaceText("License")}</th><th scope="col">${interfaceText("Status")}</th></tr></thead><tbody>${list.map(x=>`<tr data-model-row="${e(x.id)}" ${this.detailOpen&&this.selected===x.id?'class="selected"':''}><td class="column-name"><a class="personal-row-link" href="#library/models?model=${e(x.id)}">${e(x.name)}</a>${licenseNote(x)}</td><td>${e(bytes(modelBytes(x)))}</td><td class="model-language">${e(languageLabel(x).startsWith('Multilingual')?'Multilingual':languageLabel(x))}</td><td class="model-license">${e(x.provenance.license_name)}</td><td>${e(modelStatus(x,d).name)}</td></tr>`).join('')}</tbody></table></div>${!list.length?`<p>${interfaceText("No matching models. Try another filter.")}</p>`:''}<p class="personal-table-note">${list.length} models · sizes are model weights, not memory use.</p><details><summary>${interfaceText("What do these statuses mean?")}</summary><dl><dt>${interfaceText("Not downloaded")}</dt><dd>Review a download plan to get files; some entries also need a complete runtime package.</dd><dt>${interfaceText("Downloading")}</dt><dd>${interfaceText("A transfer is active or paused. See its history.")}</dd><dt>${interfaceText("Needs setup")}</dt><dd>Files are verified; the current configuration needs a runtime check.</dd><dt>${interfaceText("Ready")}</dt><dd>${interfaceText("The exact current configuration passed its runtime check. Each launch checks resources and permissions.")}</dd></dl></details>${d.fixture?`<p>${interfaceText("Test files are synthetic. They do not demonstrate model inference.")}</p>`:''}</section>`;
    const detail = selected ? `<section class="local-card"><h2>${e(selected.name)}</h2><p>${interfaceText("Publisher catalog metadata. Model setup and checks are shown below.")}</p><p>${e(selected.family)} · ${e(selected.author)} · ${e(selected.modality)}</p><p>Package size: ${selected.technical?e(bytes(selected.technical.files?.reduce((n,f)=>n+f.bytes,0)??null)):"full size unknown"}. <a href="#resources?model=${e(encodeURIComponent(selected.id))}">${interfaceText("Model resources")}</a> · <a href="#rules">${interfaceText("Selection rules for new tasks")}</a></p><p>${interfaceText("Files, runtime readiness, self-test and quality are checked separately. Viewing starts nothing. Resources are checked again before execution.")}</p><p>Behavioral quality: ${selected.behavioral_assessment09?.state==='measured'?"measurements available; review their applicability":"unverified for current conditions"}. This grants no tool access and guarantees no accuracy.</p><details><summary>${interfaceText("Measured / declared / unknown")}</summary><pre>${e(JSON.stringify(selected.behavioral_assessment09||{},null,2))}</pre></details><p>License: ${e(selected.provenance.license_name)} · checked ${e(selected.provenance.checked_at)}</p><details><summary>${interfaceText("Provenance")}</summary><p>Upstream: ${e(selected.provenance.upstream_revision)}</p><p>${e(selected.provenance.model_card)}</p><p>${e(selected.provenance.license_url)}</p></details>${selected.assessment.static_compatibility === "unsupported" ? `<p>${interfaceText("This runtime does not support this device OS or architecture. Files can be retained, but execution is unavailable.")}</p>` : ""}<p>Compatibility: ${e(fitLabel(selected.assessment.static_compatibility))}; configured limit: ${e(fitLabel(selected.assessment.configured_cap_fit))}; current availability: ${e(fitLabel(selected.assessment.temporary_availability))}.</p><p>Estimate: ${e(fitLabel(selected.assessment.evidence))}. File size is not memory use. Shared memory is not counted twice. Changed settings need a separate plan; this estimate uses the original settings.</p><details><summary>${interfaceText("Assessment details")}</summary><p>${e(selected.assessment.evidence)} · ${e(selected.assessment.reason_codes.join(", "))}</p></details>${t ? `<div class="local-form" id="model-settings">${Object.entries(t.supported_settings).map(([k,values]) => `<label for="model-${e(k)}">${e(settingLabel(k))}<select id="model-${e(k)}" data-model-setting="${e(k)}">${values.map(v => `<option value="${e(v)}" ${this.settings[k]===v ? "selected" : ""}>${e(v)}</option>`).join("")}</select></label>`).join("")}</div><button class="button secondary" data-model-action="preview" ${this.busy || this.pending ? "disabled" : ""}>${interfaceText("Review exact plan")}</button>` : `<p>${interfaceText("Catalog information only: the complete runtime package is unconfirmed. Download unavailable.")}</p>${(selected.candidate?.files || []).map(f => `<article>Verified file: ${e(f.name)} · ${e(bytes(f.bytes))}<details><summary>${interfaceText("Checksum")}</summary><code>${e(f.sha256)}</code></details></article>`).join("")}<p>${interfaceText("An archive checksum does not verify its executable. Dependencies, tokenizer, template and settings must be confirmed before downloading a complete runtime package.")}</p><details><summary>${interfaceText("Unconfirmed technical facts")}</summary><p>${e((selected.candidate?.missing_facts || []).join(" "))}</p></details>`}</section>` : "";
    const p = this.plan;
    const preview = p ? `<section class="local-card" id="model-plan"><h2>${interfaceText("Download details")}</h2><p>Missing files: ${e(bytes(p.missing_body_bytes))}. Application budget including retries: ${e(bytes(p.network_budget_bytes))}. Peak extra disk space: ${e(bytes(p.peak_extra_disk_bytes))}; free disk reserve: ${e(bytes(p.disk_reserve_bytes))}.</p><p>${interfaceText("Accounting includes application bytes read and header allowance including retries, not all OS network traffic.")}</p><details><summary>${interfaceText("Accounting method")}</summary><p>${e(p.network_budget_method)}</p></details><p>Estimate for these settings: ${e(fitLabel(p.assessment.configured_cap_fit))}; availability ${e(fitLabel(p.assessment.temporary_availability))}; ${e(fitLabel(p.assessment.evidence))}. Runtime NOT_RUN.</p><details><summary>${interfaceText("Exact plan versions and settings")}</summary><p>Policy ${e(p.policy_revision)}; bundle <code>${e(p.entry.technical.bundle_sha256)}</code>; settings <code>${e(JSON.stringify(p.settings))}</code>.</p></details>${p.files.map(f => `<article>${e(f.roles.map(roleLabel).join(", "))}: ${e(f.name)} · ${e(bytes(f.bytes))} · ${f.cached ? "verified cache" : "transfer required"}<details><summary>${interfaceText("Checksum")}</summary><code>${e(f.sha256)}</code></details><br>${f.sources.map(s=>e(s)).join("<br>")}</article>`).join("")}<p>${interfaceText("Runtime and all dependencies are listed in the required bundle. Downloading verifies files only.")}</p>${p.blocked_reason ? `<p role="status">${e(reason(p.blocked_reason))}</p>` : ""}<button class="button primary" data-model-action="download" ${p.blocked_reason || this.pending || this.busy ? "disabled" : ""}>${selected?.assessment.static_compatibility === "unsupported" ? "Download files" : `Download — ${(p.missing_body_bytes / 1e9).toFixed(6)} GB`}</button></section>` : "";
    const installs = `<section class="local-card"><h2>${interfaceText("Installed")}</h2>${d.installations.map(i => `<article><h3>${e(i.metadata.name)}</h3><p>${i.state === "verified" ? "Files verified" : `Files: ${e(stateLabel(i.state))}`} · runtime and self-test status appear in Setup${i.removed_from_catalog ? " · version removed from catalog; provenance kept" : ""}</p><details><summary>${interfaceText("Exact file identity")}</summary><code>${e(i.bundle)}</code></details>${i.state !== "absent" ? `<button class="button secondary" data-model-action="delete-preview" data-model-id="${e(i.id)}">${interfaceText("Review file deletion")}</button>` : ""}</article>`).join("") || `<p>${interfaceText("No local models. You can use Python solutions without a model.")}</p>`}</section>`;
    const dp = this.deletePlan;
    const del = dp ? `<section class="local-message"><h2>${interfaceText("Remove model files?")}</h2><p>Reclaimable ${e(bytes(dp.reclaimable_bytes))}; shared files kept ${e(bytes(dp.shared_retained_bytes))}. History stays for 30 days. Pins are checked again atomically.</p>${dp.references.map(r=>`<p>Referenced by: ${e(r.kind)} · ${e(r.reference)}</p>`).join("")}<button class="button secondary" data-model-action="delete" ${dp.references.length || this.busy ? "disabled" : ""}>${interfaceText("Delete files in this plan")}</button></section>` : "";
    const ops = `<section class="local-card"><h2>${interfaceText("Operations and confirmed outcomes")}</h2>${d.operations.map(o => `<article id="model-op-${e(o.operation_id)}"><h3>${e(stateLabel(o.state))}</h3><details><summary>${interfaceText("Operation details")}</summary><p>${e(o.state)} · ${e(o.reason)} · ${(o.transfer_reasons || []).map(e).join(", ")}</p><code>${e(o.operation_id)}</code><p>${e(o.network_scope)}</p></details>${o.state === "failed" ? `<p role="status">${e(reason(o.reason))}</p>` : ""}${!terminal(o.state) ? `<p>Status: ${e(stateLabel(o.state))}. I/O: ${o.physical_io_active ? "completion unconfirmed" : "inactive"}. If resources are unavailable, review limits and refresh. Changed plans need a new review.</p>` : ""}<p>State version ${e(o.revision)}</p><p>${e(bytes(o.downloaded_bytes))} / ${e(bytes(o.total_body_bytes))}; charged ${e(bytes(o.network_debited_bytes))}.</p><p>${o.files_verified ? "Files verified" : `Current files: ${e(stateLabel(o.current_file_state))}`} · completion ever confirmed: ${o.files_verified_at_completion ? "yes" : "no"}; runtime status is shown separately.</p>${!terminal(o.state) ? `<div class="local-actions">${(o.state === "paused" ? ["resume","cancel"] : ["pause","cancel"]).map(a=>`<button class="button secondary" data-model-action="${a}" data-model-id="${e(o.operation_id)}" ${this.busy ? "disabled" : ""}>${({pause:"Pause",resume:"Continue",cancel:"Cancel request"})[a]}</button>`).join("")}</div>` : ""}${o.return_context ? `<a href="#draft/${e(o.return_context.draft_id)}">${interfaceText("Return to saved draft")}</a>` : ""}</article>`).join("") || `<p>${interfaceText("No requests yet.")}</p>`}</section>`;
    return intro + (this.message ? `<section class="local-message" role="status">${e(this.message)}${this.diagnostic ? `<details><summary>${interfaceText("Diagnostic code")}</summary><code>${e(this.diagnostic)}</code></details>` : ""}</section>` : "") + pending + masterDetail(cards,this.detailOpen&&selected?`<section class="local-card"><button class="button secondary" data-model-action="back">${interfaceText("Back to models")}</button><h2 data-model-detail-title tabindex="-1">${e(selected.name)}</h2><p><strong>${e(modelStatus(selected,d).name)}</strong> · ${e(modelStatus(selected,d).help)}</p>${licenseNote(selected)}<p>${e(bytes(modelBytes(selected)))} weights · ${e(selected.provenance.license_name)}</p><p>Languages: ${e(languageLabel(selected))}</p><a href="${e(selected.provenance.model_card)}" target="_blank" rel="noopener noreferrer">${interfaceText("Publisher model card")}</a>${t?`<button class="button secondary" data-model-action="preview" ${this.busy||this.pending?'disabled':''}>${interfaceText("Review install")}</button>`:`<p>${interfaceText("This entry has no complete runtime package. Installation is unavailable.")}</p>`}</section>${preview}<details class="local-card"><summary>${interfaceText("Advanced model details and setup")}</summary>${detail}${p?this.preparation.page().replaceAll('button primary','button secondary'):this.preparation.page()}${installs}${del}${ops}</details>`:'',{kind:'models',selected:this.detailOpen&&Boolean(selected)}) + (!this.detailOpen?`<details class="local-card"><summary>${interfaceText("Downloads and advanced details")}</summary>${installs}${del}${ops}</details>`:'');
  }
}
