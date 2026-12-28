import {ui as interfaceText} from './ui-copy.js';
import {filePicker} from './file-picker.js';
/** Personal projection over the trusted Local API. Never a target executor. */
import { escapeText as e } from './client.js';
import { validateConsole, validateIntent, decodeResult, reason112, targetKey, selectionDigest } from '../domain/fleetConsole112.js';
import { OfflineOwner114 } from '../domain/offlineOwner114.js';
import { renderOffline114, renderOfflineOwner114 } from '../components/fleetOffline114.js';
import { TerminalRecovery115 } from '../domain/terminalRecovery115.js';
import { renderTerminal115 } from '../components/terminalRecovery115.js';
import { createOperationFeedback119, focusOperationResult119 } from '../components/fleetDelivery112.js';

const keyPattern = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/;
const clone = value => JSON.parse(JSON.stringify(value));
const stamp = value => value ? e(value) : "unconfirmed";
const usage = value => value === null || value === undefined ? "Unknown; conservative resource holds remain." : `${e(value.actions)} actions · ${e(value.tokens)} tokens · ${e(value.canonical_ms)} ms canonical Core time; not full OS elapsed time.`;
const phase = value => ({prepared:"Prepared, not delivered",server_accepted:"Accepted by server",target_accepted:"Accepted by target",running:"Running",result_committed:"Result saved on server",cancelled:"Cancellation confirmed",failed:"Failed",unknown:"Outcome unknown"})[value] || "Status needs checking";
const cancel = value => ({none:"Not requested",requested:"Requested; stopping unconfirmed",delivered:"Delivered; completion checked separately",effective:"Confirmed"})[value] || "Unknown";
const end = value => ({unobserved:"END not observed",unknown:"END unknown; physical holds remain",confirmed:"Completion proof saved"})[value] || "END unconfirmed";
const number = (value, min, max) => /^\d+$/.test(String(value)) && Number.isSafeInteger(Number(value)) && Number(value)>=min && Number(value)<=max;
const sameRecord = (a,b) => a&&b&&Object.keys(a).sort().join(',')===Object.keys(b).sort().join(',')&&Object.keys(a).every(k=>a[k]===b[k]);
const connectionView = value => {
  if(!value||Object.keys(value).sort().join(',')!=='connections,generation,selected_connection_id'||!Array.isArray(value.connections)||value.connections.length>10||!/^[a-f0-9]{64}$/.test(value.generation)||value.selected_connection_id!==null&&!keyPattern.test(value.selected_connection_id))throw {code:'fleet_invalid_schema'};
  for(const c of value.connections)if(!c||Object.keys(c).sort().join(',')!=='account_id,authority,id,status'||!keyPattern.test(c.id)||!keyPattern.test(c.account_id)||typeof c.authority!=='string'||c.authority.length>2048||typeof c.status!=='string'||c.status.length>64)throw {code:'fleet_invalid_schema'};
  return value;
};

export class FleetScreen112 {
  constructor(client, hooks) { this.client=client; this.h=hooks; this.feedback119=createOperationFeedback119({id:'fleet112-local-status119',language:'ru'}); this.reset(); }
  reset() { this.modelAccess=null;this.modelNotice='';this.accessSeq=(this.accessSeq||0)+1;
    this.feedback119.reset();
    this.generation=(this.generation||0)+1;this.seq=0;this.busy=null;this.mode='local';
    this.connections=null;this.console=null;this.intent=null;this.intentContext=null;this.readKey='';this.keyInput='';this.preparing=null;
    this.retiredReferences=[];this.requireExplicitKey=false;this.activeReference=null;
    this.resultText=null;this.error='';this.fileName='';this.readingFile=null;this.remaining=0;this.next=0;this.mustRead=false;
    this.form={target:'',workload:'',include_input:false,canonical_ms:'15000',deadline_seconds:'300',retention_seconds:'3600',max_output_bytes:'16384'};
    this.offline=new OfflineOwner114({
      call:(suffix,options={})=>this.client.call('/fleet/v1/offline'+suffix,{...options,fleetGeneration:this.connections?.generation}),
      context:()=>{
        if(!this.client.session||!this.connections?.selected_connection_id)return null;
        const selected=this.connections.connections.find(c=>c.id===this.connections.selected_connection_id),app=this.h.owner();
        if(!selected)return null;
        return {scope:JSON.stringify([this.context(),this.generation,this.client.epoch,this.client.session.installation_id,this.client.session.generation,app?.editor,app?.navigation,app?.route,this.intent?.key||this.preparing?.body.operation_key||null]),storage_scope:selectionDigest([this.client.session.installation_id,this.context()]),account_id:selected.account_id,target:this.intent?.submission.request.target||this.targetRow()?.target,plan:this.intent};
      },
      render:()=>renderOfflineOwner114(()=>this.h.render()),openOperation:key=>this.openOriginalKey(key),storage:this.h.storage,
    });
    this.terminal=new TerminalRecovery115({
      call:(key,options={})=>this.call('/intents/'+encodeURIComponent(key)+'/terminal-recovery',options),
      context:()=>{
        const i=this.intent,d=i?.delivery,app=this.h.owner();
        if(!this.client.session||!d||this.intentContext!==this.context())return null;
        return {scope:JSON.stringify([this.context(),this.generation,this.client.epoch,this.client.session.installation_id,this.client.session.generation,app?.editor,app?.navigation,app?.route,i.key]),storage_scope:selectionDigest([this.client.session.installation_id,this.context()]),account_id:i.account_id,key:i.key,run_id:d.run_id,attempt_id:d.attempt_id,digest:i.digest,target:i.submission.request.target};
      },render:()=>this.h.render(),storage:this.h.storage,
    });
  }
  offlinePanel(){return renderOffline114(this.offline.view(),{local:true,interfaceText});}
  clearSession() { const mode=this.mode;this.reset();this.mode=mode; }
  retire() { this.seq++;this.busy=null;this.remaining=0;this.feedback119.reset(); }
  isRemote() { return this.mode==='remote'; }
  owner() { return {app:this.h.owner(),generation:this.generation,sequence:++this.seq,context:this.context()}; }
  context(view=this.connections) {
    const selected=view?.connections?.find(c=>c.id===view.selected_connection_id);
    return JSON.stringify([view?.generation||null,view?.selected_connection_id||null,selected?.authority||null,selected?.account_id||null]);
  }
  retireBinding(reason='fleet_connection_changed') {
    const selected=this.connections?.connections?.find(c=>c.id===this.connections.selected_connection_id);
    const keys=[this.activeReference,this.intent?.key,this.preparing?.body.operation_key,this.readKey].filter(k=>keyPattern.test(k||''));
    for(const key of new Set(keys)){
      const ref={key,connection_id:selected?.id||null,authority:selected?.authority||null,account_id:selected?.account_id||null,generation:this.connections?.generation||null};
      if(!this.retiredReferences.some(x=>x.key===key&&x.authority===ref.authority&&x.connection_id===ref.connection_id))this.retiredReferences.push(ref);
    }
    this.retiredReferences=this.retiredReferences.slice(-10);
    this.generation++;this.retire();this.console=null;this.intent=null;this.intentContext=null;this.preparing=null;
    this.readKey='';this.keyInput='';this.activeReference=null;this.resultText=null;this.form.target='';this.form.workload='';this.fileName='';this.mustRead=true;
    this.requireExplicitKey=true;this.error=reason;
    try{(this.h.storage||globalThis.sessionStorage)?.removeItem('splime.fleet112.reference.v1');}catch{}
  }
  rememberKey(key) {
    const selected=this.connections?.connections.find(c=>c.id===this.connections.selected_connection_id);
    const reference={installation_id:this.client.session?.installation_id,connection_id:selected?.id,authority:selected?.authority,account_id:selected?.account_id,generation:this.connections?.generation,key};
    try { const storage=this.h.storage||globalThis.sessionStorage;if(!reference.installation_id||!reference.connection_id||!reference.authority||!reference.account_id||!reference.generation||!storage)throw new Error();storage.setItem('splime.fleet112.reference.v1',JSON.stringify(reference)); }
    catch { throw {code:'fleet_reference_storage_unavailable'}; }
  }
  restoreKey() {
    if(this.requireExplicitKey)return;
    try { const storage=this.h.storage||globalThis.sessionStorage,v=JSON.parse(storage?.getItem('splime.fleet112.reference.v1')||'null');if(!v)return;const selected=this.connections?.connections.find(c=>c.id===this.connections.selected_connection_id);if(v.installation_id===this.client.session?.installation_id&&v.connection_id===selected?.id&&v.authority===selected?.authority&&v.account_id===selected?.account_id&&v.generation===this.connections?.generation&&keyPattern.test(v.key)){this.readKey=this.readKey||v.key;this.keyInput=this.readKey;}else{storage?.removeItem('splime.fleet112.reference.v1');if(v.installation_id===this.client.session?.installation_id&&keyPattern.test(v.key)){this.retiredReferences.push({key:v.key,connection_id:v.connection_id||null,authority:v.authority||null,account_id:v.account_id||null,generation:v.generation||null});this.requireExplicitKey=true;}} }catch{}
  }
  owns(owner) { return owner.generation===this.generation && owner.sequence===this.seq && owner.context===this.context() && this.h.owns(owner.app); }
  feedbackScope119() { return JSON.stringify([this.client.epoch,this.client.session?.installation_id,this.client.session?.generation,this.context(),this.generation,this.intent?.key||this.preparing?.body.operation_key||this.readKey]); }
  announce119() { this.feedback119.publish(this.feedbackScope119(),this.intent,{error:Boolean(this.error),uncertain:this.mustRead,resultRead:this.resultText!==null}); }
  fail(error, owner) {
    if(this.h.auth(error,owner?.app)||owner&&!this.owns(owner))return;
    this.error=error?.code||'fleet_transport_unknown';
    if(['fleet_binding_changed','fleet_origin_history_missing'].includes(this.error)){
      // Preserve the original reference, but retire an untrustworthy success or
      // cancelled snapshot. The trusted owner retains Run/history/usage.
      this.intent=null;this.intentContext=null;this.resultText=null;this.console=null;
      this.mustRead=true;this.remaining=0;
    }
    this.announce119();
    this.h.render();
  }
  async call(suffix, options={}) { return this.client.call('/fleet/v1/console'+suffix,suffix==='/connections'?options:{...options,fleetGeneration:this.connections?.generation}); }
  async enter(key=null) {
    if(key&&key!==this.readKey){this.readKey=key;this.intent=null;this.resultText=null;}
    this.retire();const owner=this.owner();this.busy=owner;this.error='';this.h.render();
    try {
      const connections=connectionView(await this.call('/connections'));
      if(!this.owns(owner))return;
      const changed=this.connections!==null&&this.context(connections)!==this.context();
      if(changed){this.retireBinding();key=null;}
      this.connections=connections;owner.context=this.context();owner.generation=this.generation;owner.sequence=this.seq;this.busy=owner;
      this.restoreKey();
      if(!connections.selected_connection_id){this.console=null;return;}
      const view=validateConsole(await this.call(''));
      if(!this.owns(owner))return;
      const selected=connections.connections.find(c=>c.id===connections.selected_connection_id);
      if(!selected||selected.account_id!==view.account_id)throw {code:'fleet_account_mismatch'};
      this.console=view;
      if(key&&!this.requireExplicitKey){this.readKey=key;this.keyInput=key;await this.read(key);}
    } catch(error) { this.fail(error,owner); }
    finally { if(this.busy===owner){this.busy=null;if(this.owns(owner))this.h.render();} }
  }
  async selectConnection(id) {
    if(this.busy||!this.connections?.connections.some(c=>c.id===id))return;
    // Invalidate old account/authority callbacks before the trusted selection.
    this.retireBinding();
    const owner=this.owner();this.busy=owner;this.h.render();
    try { const connections=connectionView(await this.call('/select',{method:'POST',body:{connection_id:id}}));if(!this.owns(owner))return;this.connections=connections;owner.context=this.context();this.busy=null;await this.enter(); }
    catch(error){this.fail(error,owner);}
    finally{if(this.busy===owner){this.busy=null;if(this.owns(owner))this.h.render();}}
  }
  targetRow() { return this.console?.targets.find(t=>targetKey(t.target)===this.form.target); }
  workloadRow() { return this.console?.workloads.find(w=>w.id===this.form.workload); }
  blocked() {
    if(!this.connections?.selected_connection_id)return 'fleet_server_connection_required';
    if(!this.console)return 'fleet_console_unavailable';
    const t=this.targetRow(),w=this.workloadRow(),p=this.console.policy;
    if(!t)return 'fleet_target_required';
    if(t.blocked_reason)return t.blocked_reason;
    if(!t.observation)return 'fleet_observation_required';
    if(!p?.enabled||!t.observation.remote_enabled||t.observation.drained||!t.observation.host_enabled||t.observation.queue_paused)return 'fleet_remote_execution_disabled';
    if(!w)return 'fleet_workload_required';
    if(w.code_sha256!==t.observation.code_sha256||p.profile_digest!==t.observation.profile_digest||w.bytes<1||w.bytes>16384)return 'fleet_profile_unsupported';
    return null;
  }
  input(field) {
    if(this.offline.input(field))return true;
    if(field.id==='fleet-key112'){
      this.keyInput=field.value;
      if(field.value!==this.intent?.key){this.generation++;this.retire();this.intent=null;this.intentContext=null;this.resultText=null;this.readKey='';this.mustRead=true;}
      return true;
    }
    if(!field.dataset?.fleetField)return false;
    const name=field.dataset.fleetField;
    if(!Object.hasOwn(this.form,name))return false;
    if(this.intent||this.preparing)return true;
    if(['target','workload'].includes(name))this.generation++;
    this.form[name]=field.type==='checkbox'?field.checked:field.value;
    this.seq++;this.busy=null;this.resultText=null;this.error='';
    return true;
  }
  async chooseMode(mode) {
    this.generation++;this.mode=mode==='remote'?'remote':'local';this.retire();this.error='';this.h.render();
    if(this.isRemote()&&!this.console)await this.enter();
  }
  async chooseTarget(value) { this.generation++;this.mode='remote';this.form.target=value;this.form.workload='';this.retire();this.h.compose(); }
  selector() {
    return `<section class="local-card"><label for="fleet-mode112">${interfaceText("Run on")}<select id="fleet-mode112"><option value="local" ${this.isRemote()?'':'selected'}>${interfaceText("This computer, locally")}</option><option value="remote" ${this.isRemote()?'selected':''}>${interfaceText("Another device through your server")}</option></select></label><p>${this.isRemote()?"Remote target stays selected after errors. Local execution is never substituted automatically.":"Local tasks need no account, network or device registration."} <a href="#devices">${interfaceText("Devices")}</a></p></section>`;
  }
  connectionControls() {
    const rows=this.connections?.connections||[];
    return `<label for="fleet-connection112">${interfaceText("Server and account")}<select id="fleet-connection112" ${this.busy?'disabled':''}><option value="">${interfaceText("Choose an existing connection")}</option>${rows.map(c=>`<option value="${e(c.id)}" ${c.id===this.connections.selected_connection_id?'selected':''}>${e(c.authority)} · ${e(c.account_id||"account unconfirmed")} · ${e(c.status)} · ${e(c.id)}</option>`).join('')}</select></label>${!rows.length?`<p>${interfaceText("No connections. Enter account and worker tokens only in the trusted connection form below; they are stored in the secret store. Local work is available without a server.")}</p>`:''}${this.console?`<p>${interfaceText("Account:")} <code>${e(this.console.account_id)}</code>. Source: server gateway <code>${e(this.console.origin_id)}</code>, is not the browser or physical target. Reading: ${stamp(this.console.observed_at)}.</p>`:''}`;
  }
  errorPanel() { return this.error?`<p id="fleet-error112" tabindex="-1" class="local-message local-error" role="alert">${e(reason112(this.error))} <code>${e(this.error)}</code>. Original input and request key are kept. No target switch or local fallback.</p>`:''; }
  deviceFacts(row) {
    const t=row.target,o=row.observation;
    return `<p><strong>${e(row.name)}</strong> · machine <code>${e(t.machine_id)}</code><br>${interfaceText("installation")} <code>${e(t.installation_id)}</code> · connection <code>${e(t.connection_id)}</code> · epoch <code>${e(t.connection_epoch)}</code></p><p>Connection: ${e(row.connection_status)}. Last seen: ${stamp(row.last_seen_at)}; lease: ${stamp(row.lease_expires_at)}. Heartbeat does not imply readiness.</p>${o?`<p>Reported status received by server: ${stamp(o.received_at)}. Resources measured: ${stamp(o.resource_sampled_at)} · ${e(o.resource_state)}. ${e(o.environment.os)} / ${e(o.environment.arch)} / ${e(o.environment.runtime)}; profile <code>${e(o.profile_digest)}</code>; code <code>${e(o.code_sha256)}</code>. Remote ${o.remote_enabled?"allowed by policy":'OFF/report-only'}, Host ${o.host_enabled?"enabled":'OFF'}, drain ${o.drained?"yes":"no"}, pause ${o.queue_paused?"yes":"no"}. Enforcement: ${e(o.enforcement_grade)}. Profile access: ${e(o.permission_state||'unknown')}.</p>`:`<p>${interfaceText("Device and resource status are unavailable. Readiness is unknown.")}</p>`}<p>${row.blocked_reason?e(reason112(row.blocked_reason)):"This is a reported snapshot, not execution authority or hardware qualification. Current account and local checks still apply before starting."}</p>`;
  }
  retiredPanel() {
    if(!this.retiredReferences.length)return '';
    return `<section class="local-card"><h2>${interfaceText("References from a previous connection")}</h2><p>${interfaceText("The server, account or connection generation changed. These old keys are for reference only. They will not be sent through the new connection. Select the original connection and enter its key explicitly.")}</p>${this.retiredReferences.map(r=>`<p>${interfaceText("Key")} <code>${e(r.key)}</code> · original server <code>${e(r.authority||"not saved")}</code> · account <code>${e(r.account_id||"not saved")}</code> · connection <code>${e(r.connection_id||"not saved")}</code></p>`).join('')}</section>`;
  }
  keyControls() {
    return `<label for="fleet-key112">${interfaceText("Original request key from another Console")}<input id="fleet-key112" maxlength="128" value="${e(this.keyInput)}" aria-describedby="fleet-error112"></label><button class="button secondary" data-fleet-action="open-key" ${this.busy?'disabled':''}>${interfaceText("Open the previous operation through this connection")}</button>`;
  }
  operations() {
    const rows=this.console?.operations||[];
    return `<section class="local-card"><h2>${interfaceText("Tasks → Remote tasks")}</h2><p>${interfaceText("These references point to existing server operations, not a new local queue. History may be limited.")}</p>${rows.map(o=>`<p><a href="#remote/${encodeURIComponent(o.key)}" data-fleet-action="open-known" data-fleet-key="${e(o.key)}" data-fleet-generation="${e(this.connections?.generation)}" data-fleet-ui-generation="${e(this.generation)}">${e(o.key)}</a> · ${e(phase(o.phase))} · ${e(cancel(o.cancel))} · ${e(end(o.resource_end))}<br>Usage: ${usage(o.usage)}</p>`).join('')||`<p>${interfaceText("No operations in the received list. An unavailable server does not imply empty history.")}</p>`}${this.console?.more?.operations?`<p>${interfaceText("Showing a limited list. Open older operations using their original key.")}</p>`:''}${this.keyControls()}</section>`;
  }
  localTaskLink() { return this.console?this.errorPanel()+this.operations():`<section class=\"local-card\"><h2>${interfaceText("Remote operations")}</h2><p>${interfaceText("Open your server operations and results here, separately from local tasks.")}</p><a href=\"#devices\">${interfaceText("My devices and previous remote operations")}</a></section>`; }
  page() {
    return `<section class="local-card"><h2>${interfaceText("Devices")}</h2>${this.connectionControls()}${this.errorPanel()}<button class="button secondary" data-fleet-action="refresh" ${this.busy?'disabled':''}>${interfaceText("Refresh devices and history")}</button><p role="status">${this.busy?"Reading status…":!this.connections?.connections?.length?interfaceText("No server connection. Local work is ready without a server."):!this.console?"No device response has been received. Connect and refresh to check status.":this.error?"The last successful response is shown; the current request failed.":"Last received device response. Refresh to check for changes."}</p></section>${(this.console?.targets||[]).map(row=>`<section class="local-card">${this.deviceFacts(row)}<button class="button primary" data-fleet-action="compose-target" data-fleet-target="${e(targetKey(row.target))}">New task on ${e(row.name)}</button></section>`).join('')}${this.console&&!this.console.targets.length?`<section class=\"local-card\"><p>${interfaceText("No linked devices. Pairing and permissions do not enable execution.")}</p></section>`:''}${this.retiredPanel()}${this.operations()}`;
  }
  composer(text) {
    const blocked=this.blocked(),row=this.targetRow();
    return this.selector()+this.retiredPanel()+`<section class="local-card"><h2>${interfaceText("Remote draft")}</h2>${this.connectionControls()}${this.errorPanel()}<button class="button secondary" data-fleet-action="refresh" ${this.busy?'disabled':''}>${interfaceText("Refresh devices and readiness")}</button><form id="fleet-compose112" class="local-form" data-fleet-ui-generation="${e(this.generation)}"><fieldset class="fleet-fields112" ${this.intent||this.preparing?'disabled':''}><legend>${interfaceText("Remote request settings")}</legend><label for="fleet-target112">${interfaceText("Exact target")}<select id="fleet-target112" data-fleet-field="target"><option value="">${interfaceText("Choose your device")}</option>${(this.console?.targets||[]).map(t=>`<option value="${e(targetKey(t.target))}" ${targetKey(t.target)===this.form.target?'selected':''}>${e(t.name)} · ${e(t.target.installation_id)} · ${e(t.target.connection_epoch)}</option>`).join('')}</select></label><label for="fleet-workload112">${interfaceText("Allowed workload version")}<select id="fleet-workload112" data-fleet-field="workload"><option value="">${interfaceText("Choose a version")}</option>${(this.console?.workloads||[]).map(w=>`<option value="${e(w.id)}" ${w.id===this.form.workload?'selected':''}>${e(w.name)} · ${e(w.version)} · ${e(w.code_sha256)}</option>`).join('')}</select></label><p>${interfaceText("Only trusted_owner_text_v1 with no model. Arbitrary shell, remote inference and unsupported solutions are unavailable.")}</p><label for="fleet-text112">${interfaceText("Text for this workload")}<textarea id="fleet-text112" maxlength="4096" aria-describedby="fleet-input-note112 fleet-error112">${e(text)}</textarea></label><label for="fleet-file112">Or choose one small UTF-8 file${filePicker(`id="fleet-file112"  accept="text/plain,.txt"`)}</label><p role="status">${this.readingFile?"Reading the selected UTF-8 file. Preparation is temporarily unavailable.":''}</p><p id="fleet-input-note112">Only this text is sent, up to 4,096 UTF-8 bytes. ${this.fileName?`Selected file ${e(this.fileName)}; the path is not sent.`:''} Other files, history and secrets are not synced. The server sees the selected code and text.</p><label for="fleet-include112"><input id="fleet-include112" type="checkbox" data-fleet-field="include_input" ${this.form.include_input?'checked':''}> ${interfaceText("Also send these selected UTF-8 bytes as one input file")}</label>${[['canonical_ms','fleet-ms112',"Canonical Core time, ms",15000,300000],['deadline_seconds','fleet-deadline112',"Operation lifetime, seconds",30,3600],['retention_seconds','fleet-retention112',"Result retention, seconds",60,86400],['max_output_bytes','fleet-output112',"Maximum result size, bytes",1,16384]].map(([name,id,label,min,max])=>`<label for="${id}">${label}<input id="${id}" data-fleet-field="${name}" type="number" min="${min}" max="${max}" value="${e(this.form[name])}"></label>`).join('')}<p>${interfaceText("One task, one action, zero tokens. These are ceilings, not measured full OS usage. Preparation saves the exact plan and payloads without starting work.")}</p>${blocked?`<p id="fleet-block112" role="status">Preparation unavailable: ${e(reason112(blocked))} · ${e(blocked)}. Refresh or choose an eligible target explicitly. There is no automatic fallback.</p>`:''}<button class="button primary" type="submit" ${blocked||this.busy||this.readingFile||this.preparing||this.intent?'disabled':''} aria-describedby="fleet-block112 fleet-error112">${interfaceText("Prepare request")}</button></fieldset></form>${row?this.deviceFacts(row):''}</section>${this.preparing?this.pendingCard():''}${this.intent?this.intentPanel():''}`;
  }
  pendingCard() {
    return `<section class="local-card"><h2>Technical details → Original request</h2><p>${interfaceText("Operation key:")} <a href="#remote/${encodeURIComponent(this.preparing.body.operation_key)}">${e(this.preparing.body.operation_key)}</a>. Text, target and limits are already fixed for this request. A missing response does not prove it was rejected.</p><button class="button secondary" data-fleet-action="read-pending" ${this.busy?'disabled':''}>${interfaceText("Check previous request")}</button><button class="button secondary" data-fleet-action="prepare-same" ${this.busy?'disabled':''}>${interfaceText("Continue the same preparation and key")}</button></section>`;
  }
  intentPanel() {
    const v=this.intent;if(!v)return '';
    const s=v.submission,r=s.request,d=v.delivery,c=r.authorization.ceilings;
    return `<section class="local-card"><h2>${v.cancelled_before_delivery?"Cancelled before delivery":e(phase(d?.phase||'prepared'))}</h2><p>${interfaceText("Recorded origin")} <code>${e(v.origin_id)}</code>; delivery through server · account <code>${e(v.account_id)}</code>. Key <code>${e(v.key)}</code><br>${interfaceText("Digest")} <code>${e(v.digest)}</code> · selection <code>${e(v.selection_digest||"not applicable to the previous DF-B operation")}</code></p><p>${interfaceText("Target: machine")} <code>${e(r.target.machine_id)}</code>, installation <code>${e(r.target.installation_id)}</code>, connection <code>${e(r.target.connection_id)}</code>, epoch <code>${e(r.target.connection_epoch)}</code>.</p><p>${interfaceText("Workload")} <code>${e(r.workload.object_version_id)}</code>, code <code>${e(s.spec.code.sha256)}</code> · ${e(s.spec.code.bytes)} bytes. Selected text ${new TextEncoder().encode(s.spec.text).length} UTF-8 bytes; input files ${e(s.spec.inputs.reduce((n,x)=>n+x.bytes,0))} bytes. The server sees only these selected payloads.</p><p>Profile ${e(s.spec.profile)} / <code>${e(s.spec.profile_digest)}</code>; ${e(s.spec.environment.os)}/${e(s.spec.environment.arch)}/${e(s.spec.environment.runtime)}, Python <code>${e(s.spec.environment.python_sha256)}</code>. Model=null.</p><details><summary>${interfaceText("Saved text and input pins")}</summary><pre class="local-text">${e(s.spec.text)}</pre>${s.spec.inputs.map(b=>`<p>${interfaceText("Input")} <code>${e(b.id)}</code> · ${e(b.bytes)} UTF-8 bytes · SHA256 <code>${e(b.sha256)}</code></p>`).join('')||`<p>${interfaceText("Input blobs unavailable.")}</p>`}</details><p>Ceilings: ${e(c.tasks)} Task / ${e(c.actions)} action / ${e(c.tokens)} tokens / ${e(c.canonical_ms)} canonical ms. Deadline ${e(s.spec.deadline)}; output up to${e(s.spec.output.max_bytes)} bytes, retention ${e(s.spec.output.retention_seconds)} seconds. Policy revision ${e(r.authorization.revision)}. Current resource checks still apply before execution. Preparation reserves no runtime capacity.</p><p>Reserved deliveries: ${e(v.send_count)} of 3. ${d?`Server Run ${e(d.run_id)} · attempt ${e(d.attempt_id)} · revision ${e(d.revision)}; target Task ${e(d.target_task_id||"not yet")} / Run ${e(d.target_run_id||"not yet")}. Cancellation: ${e(cancel(d.cancel))}. ${e(end(d.resource_end))}. Usage: ${usage(d.usage)}`:"Delivery is unconfirmed. Preparation does not imply a run, task or allowance."}</p><div class="local-actions">${!d&&!v.cancelled_before_delivery?`<button class="button primary" data-fleet-action="deliver" data-fleet-key="${e(v.key)}" data-fleet-digest="${e(v.digest)}" data-fleet-generation="${e(this.connections?.generation)}" data-fleet-ui-generation="${e(this.generation)}" ${this.busy||this.mustRead||v.send_count>=3?'disabled':''} aria-describedby="fleet-delivery-note112">${interfaceText("Confirm delivery of this plan")}</button>`:''}<button class="button secondary" data-fleet-action="read" ${this.busy?'disabled':''}>${interfaceText("Read original status")}</button><button class="button secondary" data-fleet-action="cancel" data-fleet-key="${e(v.key)}" data-fleet-digest="${e(v.digest)}" data-fleet-generation="${e(this.connections?.generation)}" data-fleet-ui-generation="${e(this.generation)}" ${this.busy||this.mustRead||v.cancelled_before_delivery||d?.cancel==='effective'?'disabled':''}>${interfaceText("Request cancellation of original operation")}</button><button class="button secondary" data-fleet-action="result" data-fleet-key="${e(v.key)}" data-fleet-digest="${e(v.digest)}" data-fleet-generation="${e(this.connections?.generation)}" data-fleet-ui-generation="${e(this.generation)}" ${this.busy||!d?.result?'disabled':''} aria-describedby="fleet-result-note112">${interfaceText("Read saved result")}</button></div><button class="button secondary" data-fleet-action="new" data-fleet-key="${e(v.key)}" data-fleet-digest="${e(v.digest)}" data-fleet-generation="${e(this.connections?.generation)}" data-fleet-ui-generation="${e(this.generation)}" ${this.busy?'disabled':''}>Create a separate draft and clear input; original history and holds stay</button><p id="fleet-delivery-note112">${this.mustRead?"The previous command is unconfirmed. Read the original operation first; new delivery or cancellation is blocked.":v.send_count>=3?"All three deliveries were used. Only status checks are allowed; no new key is substituted.":"Every delivery uses this original key and fixed plan."}</p><p id="fleet-result-note112">${d?.result?"Commit for the result is saved. Availability and digest are checked when reading it.":"No saved result confirmed yet."} Cancel pending does not prove completion. Closing Personal does not stop the target.</p>${this.resultText!==null?`<h3 id="fleet-result-title119" tabindex="-1">${interfaceText("Result")}</h3><pre class="local-text" tabindex="0">${e(this.resultText)}</pre>`:''}<details><summary>${interfaceText("Original operation history")}</summary><ol>${v.intent_history.map(h=>`<li>Event ${e(h.seq)} · ${e(h.phase)}${h.code?` · ${e(reason112(h.code))} (${e(h.code)})`:''}</li>`).join('')}</ol>${v.history.map(h=>`<p>Revision ${e(h.revision)} · ${e(phase(h.phase))} · ${e(cancel(h.cancel))} · ${e(end(h.resource_end))}<br>${usage(h.usage)}</p>`).join('')}<p>${interfaceText("Showing up to 20 summaries, not a complete physical log.")}</p></details></section>`+renderTerminal115(this.terminal.view(),{local:true});
  }
  detail() { return `<section class="local-card"><h2>${interfaceText("Remote operation")}</h2>${this.connectionControls()}<p>${interfaceText("Reading original key")} <code>${e(this.readKey)}</code>. Another Console reads the same server operation, not a new local task.</p>${this.errorPanel()}${this.keyControls()}<button class="button secondary" data-fleet-action="read" ${this.busy?'disabled':''}>${interfaceText("Refresh original operation")}</button><a href="#devices">${interfaceText("My devices and history")}</a></section>${this.retiredPanel()}${this.intent?this.intentPanel():this.preparing?this.pendingCard():`<section class=\"local-card\"><p>${interfaceText("Status has not been read. No response is not rejection, zero usage or permission to use a new key.")}</p></section>`}`; }
  accept(value,key) {
    if(this.preparing?.body.operation_key===key){if(this.preparing.context!==this.context())throw {code:'fleet_connection_changed'};this.validatePrepared(value,this.preparing);}
    const old=this.intent?.key===key?this.intent:null,v=validateIntent(value,old);
    if(v.key!==key||this.console&&v.account_id!==this.console.account_id)throw {code:'fleet_binding_changed'};
    if(!old||JSON.stringify(old.delivery?.result)!==JSON.stringify(v.delivery?.result))this.resultText=null;
    this.intent=v;this.intentContext=this.context();this.activeReference=key;this.readKey=key;this.keyInput=key;this.error='';
    if(this.preparing?.body.operation_key===key)this.preparing=null;
    return v;
  }
  expectedSelection() {
    const t=this.targetRow(),w=this.workloadRow();
    return clone({account_id:this.console.account_id,origin_id:this.console.origin_id,policy:this.console.policy,
      observation:t.observation,workload:w});
  }
  validatePrepared(value,pending) {
    const v=validateIntent(value),b=pending.body,x=pending.expected,r=v.submission.request,s=v.submission.spec;
    const ceilings={tasks:1,actions:1,tokens:0,canonical_ms:b.canonical_ms};
    const created=Date.parse(v.created_at),deadline=Date.parse(s.deadline),policyExpiry=Date.parse(x.policy.expires_at);
    if(v.key!==b.operation_key||v.selection_digest!==pending.digest||v.account_id!==x.account_id||v.origin_id!==x.origin_id||
       targetKey(r.target)!==targetKey(b.target)||r.workload.object_version_id!==b.object_version_id||
       r.workload.code_sha256!==x.workload.code_sha256||s.code.sha256!==x.workload.code_sha256||s.code.bytes!==x.workload.bytes||
       s.code.sha256!==x.observation.code_sha256||s.text!==b.text||s.inputs.length!==(b.include_input?1:0)||
       s.profile!=='trusted_owner_text_v1'||s.profile_digest!==x.observation.profile_digest||s.profile_digest!==x.policy.profile_digest||
       !sameRecord(s.environment,x.observation.environment)||r.authorization.revision!==x.policy.revision||
       r.authorization.action_class!==x.policy.action_class||!sameRecord(r.authorization.ceilings,ceilings)||
       Object.keys(ceilings).some(k=>ceilings[k]>x.policy.ceilings[k])||
       s.output.max_bytes!==b.max_output_bytes||s.output.retention_seconds!==b.retention_seconds||
       !sameRecord(s.resources,{memory_bytes:448*2**20,cpu_millicores:1250,processes:3,disk_bytes:9*2**20+32768})||
       v.created_at===null||!Number.isFinite(created)||!Number.isFinite(deadline)||deadline<=created||
       deadline-created>b.deadline_seconds*1000||deadline>policyExpiry)throw {code:'fleet_binding_changed'};
    return v;
  }
  async prepare(same=false) {
    if(this.busy||this.readingFile)return;
    let pending=this.preparing;
    if(!same){
      if(pending||this.intent||this.blocked())return;
      const text=this.h.text();
      if(!new TextEncoder().encode(text).length){this.error='fleet_console_text_required';this.h.render();return;}
      if(new TextEncoder().encode(text).length>4096){this.error='fleet_input_too_large';this.h.render();return;}
      for(const [name,min,max] of [['canonical_ms',15000,300000],['deadline_seconds',30,3600],['retention_seconds',60,86400],['max_output_bytes',1,16384]])if(!number(this.form[name],min,max)){this.error='fleet_invalid_schema';this.h.render();return;}
      pending={context:this.context(),body:{schema_version:1,operation_key:globalThis.crypto.randomUUID(),target:clone(this.targetRow().target),object_version_id:this.form.workload,text,include_input:this.form.include_input,canonical_ms:Number(this.form.canonical_ms),deadline_seconds:Number(this.form.deadline_seconds),retention_seconds:Number(this.form.retention_seconds),max_output_bytes:Number(this.form.max_output_bytes)}};
      pending.expected=this.expectedSelection();
      pending.digest=selectionDigest(pending.body);
      // Bind and expose original key/deep link before the first request.
      this.preparing=pending;this.readKey=pending.body.operation_key;
      try{this.rememberKey(this.readKey);}catch(error){this.error=error.code;this.preparing=null;this.h.render();return;}
    }
    if(!pending||pending.context!==this.context())return;
    const owner=this.owner();this.busy=owner;this.error='';this.h.render();
    try { const value=await this.call('/intents',{method:'POST',body:clone(pending.body)});if(!this.owns(owner)||this.preparing!==pending)return;this.validatePrepared(value,pending);this.accept(value,pending.body.operation_key);this.mustRead=false;this.requireExplicitKey=false;this.announce119();this.h.open(pending.body.operation_key); }
    catch(error){this.fail(error,owner);}
    finally{if(this.busy===owner){this.busy=null;if(this.owns(owner))this.h.render();}}
  }
  async read(key=this.readKey, automatic=false, explicit=false) {
    if(this.requireExplicitKey&&!explicit){this.error='fleet_connection_changed';this.h.render();return;}
    if(!keyPattern.test(key)){this.error='fleet_operation_key_required';this.h.render();return;}
    if(this.intent?.key!==key){this.intent=null;this.intentContext=null;this.resultText=null;}
    const owner=this.owner();this.busy=owner;this.readKey=key;this.error='';if(!automatic)this.h.render();
    try {const value=await this.call('/intents/'+encodeURIComponent(key));if(!this.owns(owner))return;this.accept(value,key);this.mustRead=false;this.requireExplicitKey=false;this.announce119();if(!automatic){this.remaining=8;this.next=Date.now()+2000;}}
    catch(error){if(automatic&&this.busy===owner&&this.owns(owner))this.busy=null;this.fail(error,owner);}
    finally{if(this.busy===owner){this.busy=null;if(this.owns(owner))this.h.render();}}
  }
  async command(action) {
    if(this.busy||!this.intent)return;
    if(this.intentContext!==this.context()){this.error='fleet_connection_changed';this.h.render();return;}
    const key=this.intent.key,ref=this.intent.delivery?.result;
    if(this.mustRead&&action!=='result')return;
    if(action==='result'&&!ref)return;
    if(action==='result')this.resultText=null;
    if(action==='deliver'&&(this.intent.delivery||this.intent.cancelled_before_delivery||this.intent.send_count>=3))return;
    const owner=this.owner(),document119=globalThis.document,initiator119=document119?.activeElement;this.busy=owner;this.error='';this.h.render();
    try {
      const value=await this.call('/intents/'+encodeURIComponent(key)+'/'+action,{method:'POST',body:{}});
      if(!this.owns(owner)||this.intent?.key!==key)return;
      if(action==='result'){const text=await decodeResult(value,ref);if(!this.owns(owner)||this.intent?.key!==key)return;this.resultText=text;this.announce119();}
      else{this.accept(value,key);this.announce119();this.remaining=8;this.next=Date.now()+2000;}
    } catch(error){if(this.owns(owner)&&action!=='result')this.mustRead=true;this.fail(error,owner);}
    finally{if(this.busy===owner){this.busy=null;if(this.owns(owner)){const active119=document119?.activeElement,moved119=active119&&active119!==document119.body&&active119!==initiator119&&(!initiator119?.id||active119.id!==initiator119.id);this.h.render();if(action==='result'&&this.resultText!==null&&!moved119&&document119?.body&&document119.activeElement===document119.body)focusOperationResult119(document119.getElementById('fleet-result-title119'));}}}
  }
  async tick() {
    if(['devices','new'].includes(this.h.route())||this.h.route().startsWith('remote/'))await this.offline.tick();
    if(!this.h.route().startsWith('remote/')||this.busy||!this.remaining||Date.now()<this.next)return;
    const d=this.intent?.delivery;
    if(d&&['result_committed','cancelled','failed'].includes(d.phase)&&d.resource_end==='confirmed'&&d.usage!==null){this.remaining=0;return;}
    this.remaining--;this.next=Date.now()+2000;await this.read(this.readKey,true);
  }
  async openOriginalKey(key) {
    this.requireExplicitKey=false;this.keyInput=key;this.readKey=key;
    if(this.h.route()===`remote/${key}`)return this.read(key,false,true);
    // Navigation owns its one original-key read. Do not race a second GET
    // against the hashchange/enter generation, which retires the old request.
    this.retire();this.intent=null;this.intentContext=null;this.resultText=null;
    this.h.open(key);
  }
  async action(action,node) {
    if(action.startsWith('terminal-'))return this.terminal.action(action.slice(9),node);
    if(action.startsWith('offline-'))return this.offline.action(action.slice(8),node);
    if(action==='refresh')return this.enter(this.h.route().startsWith('remote/')?this.readKey:null);
    if(action==='compose-target')return this.chooseTarget(node.dataset.fleetTarget);
    if(action==='open-known'){
      const key=node?.dataset?.fleetKey;
      if(this.busy||node?.dataset?.fleetGeneration!==this.connections?.generation||node?.dataset?.fleetUiGeneration!==String(this.generation)||!this.console?.operations.some(o=>o.key===key))return;
      // This deliberate click is bound to the freshly read current namespace.
      // Retired references and raw deep links still require explicit key input.
      await this.openOriginalKey(key);return;
    }
    if(action==='open-key'){const key=this.keyInput;if(keyPattern.test(key)){await this.openOriginalKey(key);}else{this.error='fleet_operation_key_required';this.h.render();}return;}
    if(action==='read-pending')return this.read(this.preparing?.body.operation_key);
    if(action==='prepare-same')return this.prepare(true);
    if(action==='read')return this.read();
    if(['deliver','cancel','result','new'].includes(action)&&(!node||node.dataset.fleetKey!==this.intent?.key||node.dataset.fleetDigest!==this.intent?.digest||node.dataset.fleetGeneration!==this.connections?.generation||node.dataset.fleetUiGeneration!==String(this.generation)))return;
    if(action==='new'){
      if(this.busy||!this.intent)return;
      // Explicit distinct Draft, not replay of the prior unknown payload.
      this.h.clearText();
      this.intent=null;this.intentContext=null;this.resultText=null;this.preparing=null;this.readKey='';this.keyInput='';this.activeReference=null;this.mustRead=false;this.retire();this.h.compose();return;
    }
    if(['deliver','cancel','result'].includes(action))return this.command(action);
  }
}
