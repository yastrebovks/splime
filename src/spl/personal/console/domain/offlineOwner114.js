import { targetKey } from './fleetConsole112.js';
import { validateOffline114, validateOfflineReceipt114, validateOfflinePending114, validateOfflineGrant114, offlineReason114, offlineDigest114 } from './fleetOffline114.js';

const clone = v => structuredClone(v);
const id = v => typeof v === 'string' && /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/.test(v);
const defaults = () => ({schedule_id:'',grant_id:'',grant_key:'',owner_kind:'server',kind:'once',timezone:'',date:'',time:'10:00',count:'1',max_occurrences:'1',expires_at:'',confirm:false,manual_confirm:false,handoff_kind:'server'});
const REJECTED=new Set('fleet_invalid_schema fleet_invalid_identity fleet_revision_conflict fleet_offline_command_conflict fleet_offline_fence_required fleet_offline_not_eligible fleet_offline_capacity fleet_offline_expired fleet_offline_binding_changed fleet_policy_expired fleet_authorization_revision_changed fleet_remote_execution_disabled fleet_account_allowance_exhausted fleet_retention_invalid fleet_observation_required fleet_observation_stale fleet_go_denied fleet_target_mismatch fleet_code_pin_mismatch fleet_profile_unsupported fleet_billing_profile_unsupported fleet_blob_expired fleet_blob_scope_denied fleet_native_owner_policy_required fleet_native_owner_policy_revoked revoked'.split(' '));
const integer = (v,min,max) => /^\d+$/.test(String(v)) && Number.isSafeInteger(Number(v)) && Number(v)>=min && Number(v)<=max;
function calendar(form) {
  if(!['once','daily'].includes(form.kind)||typeof form.timezone!=='string'||!form.timezone.trim()||form.timezone.length>128||!/^\d{4}-\d{2}-\d{2}$/.test(form.date)||!/^([01]\d|2[0-3]):[0-5]\d$/.test(form.time))throw {code:'fleet_invalid_schema'};
  const value={kind:form.kind,timezone:form.timezone.trim(),local_time:form.time};
  if(form.kind==='once')value.local_date=form.date;
  else {if(!integer(form.count,1,100000))throw {code:'fleet_invalid_schema'};value.start_date=form.date;value.end={kind:'count',max_occurrences:Number(form.count)};}
  return value;
}

/** Presentation/receipt owner only. Never allocates occurrences, grants GO or stores credentials. */
export class OfflineOwner114 {
  constructor({call,context,render=()=>{},settled=()=>{},openOperation=()=>false,makeId=()=>crypto.randomUUID(),storage={getItem:k=>globalThis.sessionStorage.getItem(k),setItem:(k,v)=>globalThis.sessionStorage.setItem(k,v),removeItem:k=>globalThis.sessionStorage.removeItem(k)}}) {Object.assign(this,{call,context,render,settled,openOperation,makeId,storage});this.sequence=0;this.namespace='';this.generation=0;this.retired=[];this.reset();}
  reset(){this.generation++;this.sequence++;this.snapshot=null;this.originalGrant=null;this.form=defaults();this.calendarEdited=false;this.pending=null;this.receipt=null;this.error='';this.storageError='';this.storageBlocked=false;this.busy=false;this.remaining=0;this.next=0;}
  sync(){const c=this.context();const scope=c?.scope&&c?.target&&id(c.account_id)?JSON.stringify([c.scope,c.account_id,targetKey(c.target)]):'';if(scope!==this.namespace){if(this.pending)this.retired=[...this.retired,{command_id:this.pending.body.command_id,scope:this.namespace}].slice(-8);this.namespace=scope;this.reset();this.storageBinding=scope?{scope:offlineDigest114([c.storage_scope||c.scope,c.account_id,targetKey(c.target)]),target_key:targetKey(c.target),account_id:c.account_id}:null;this.storageKey=this.storageBinding?'splime.offline114.pending.v1.'+this.storageBinding.scope:'';if(scope)this.restore();}return c;}
  storageFailure(code='fleet_offline_storage_unavailable'){this.storageBlocked=true;this.storageError=code;}
  restore(){try{const raw=this.storage.getItem(this.storageKey);if(raw===null){this.storageBlocked=false;this.storageError='';return;}if(typeof raw!=='string'||new TextEncoder().encode(raw).length>8192)throw {code:'fleet_offline_storage_corrupt'};let value;try{value=validateOfflinePending114(JSON.parse(raw),this.storageBinding);}catch{throw {code:'fleet_offline_storage_corrupt'};}this.pending={...value,state:value.state==='pending'?'unknown':value.state,namespace:this.namespace};this.storageBlocked=false;this.storageError='';}catch(error){this.storageFailure(error?.code==='fleet_offline_storage_corrupt'?error.code:undefined);}}
  record(p){return {version:1,scope:this.storageBinding.scope,target_key:p.target_key,account_id:p.account_id,kind:p.kind,resource_id:p.resource_id,path:p.path,body:clone(p.body),request_digest:p.request_digest,plan_digest:p.plan_digest,state:p.state};}
  persist(p){try{const value=validateOfflinePending114(this.record(p),this.storageBinding),raw=this.storage.getItem(this.storageKey);if(raw!==null){let prior;try{prior=validateOfflinePending114(JSON.parse(raw),this.storageBinding);}catch{throw {code:'fleet_offline_storage_corrupt'};}if(prior.request_digest!==value.request_digest||prior.body.command_id!==value.body.command_id)throw {code:'fleet_offline_storage_corrupt'};}const text=JSON.stringify(value);this.storage.setItem(this.storageKey,text);if(this.storage.getItem(this.storageKey)!==text)throw {code:'fleet_offline_storage_unavailable'};this.storageBlocked=false;this.storageError='';}catch(error){this.storageFailure(error?.code==='fleet_offline_storage_corrupt'?error.code:undefined);throw {code:this.storageError};}}
  clearPending(p){try{const raw=this.storage.getItem(this.storageKey);if(raw!==null){let prior;try{prior=validateOfflinePending114(JSON.parse(raw),this.storageBinding);}catch{throw {code:'fleet_offline_storage_corrupt'};}if(prior.request_digest!==p.request_digest||prior.body.command_id!==p.body.command_id)throw {code:'fleet_offline_storage_corrupt'};this.storage.removeItem(this.storageKey);if(this.storage.getItem(this.storageKey)!==null)throw {code:'fleet_offline_storage_unavailable'};}this.storageBlocked=false;this.storageError='';}catch(error){this.storageFailure(error?.code==='fleet_offline_storage_corrupt'?error.code:undefined);throw {code:this.storageError};}}
  capture(){this.sync();return {scope:this.namespace,generation:this.generation,sequence:++this.sequence};}
  owns(token){this.sync();return token.scope===this.namespace&&token.generation===this.generation&&token.sequence===this.sequence;}
  rows(kind){const c=this.sync(),rows=(this.snapshot?.[kind]||[]).map(r=>kind==='grants'&&this.originalGrant?.id===r.id&&this.originalGrant.revision>=r.revision?this.originalGrant:r);const extra=kind==='grants'&&this.originalGrant&&!rows.some(g=>g.id===this.originalGrant.id)?[this.originalGrant]:[];return [...rows,...extra].filter(r=>c?.target&&targetKey(r.target||r.delivery?.submission?.request?.target)===targetKey(c.target));}
  schedule(){return this.rows('schedules').find(x=>x.id===this.form.schedule_id)||null;}
  grant(){return this.rows('grants').find(x=>x.id===this.form.grant_id)||null;}
  exactPlan(){const c=this.sync(),s=this.schedule(),p=c?.plan;return this.namespace&&p&&!p.cancelled_before_delivery&&p.delivery===null&&targetKey(p.submission.request.target)===targetKey(c.target)&&(!s||s.plan_key===p.key&&s.plan_digest===p.digest)?p:null;}
  view(){const c=this.sync(),error=this.error||this.storageError;return {snapshot:this.snapshot,form:clone(this.form),calendarEdited:this.calendarEdited,pending:this.pending?clone(this.pending):null,receipt:this.receipt,error,errorMessage:offlineReason114(error),storageBlocked:this.storageBlocked,storageError:this.storageError,busy:this.busy,generation:this.generation,hasContext:Boolean(this.namespace),target:c?.target||null,plan:this.exactPlan(),schedules:this.rows('schedules'),grants:this.rows('grants'),occurrences:this.rows('occurrences'),deviceObservations:this.rows('device_observations'),retired:clone(this.retired)};}
  fail(error){const code=error?.serverCode||error?.code;this.error=typeof code==='string'&&/^[A-Za-z0-9_]{1,128}$/.test(code)?code:'fleet_transport_unknown';if(['fleet_binding_changed','fleet_offline_binding_changed','fleet_origin_history_missing','fleet_connection_changed'].includes(this.error))this.snapshot=null;}
  async refresh(automatic=false){
    this.sync();if(!this.namespace||this.busy)return false;
    const token=this.capture();if(!automatic){this.busy=true;this.error='';this.render();}
    try{const raw=await this.call('',{method:'GET'});if(!this.owns(token))return false;const checked=validateOffline114(raw,this.snapshot,this.context());if(!this.owns(token))return false;this.snapshot=checked;this.error='';if(!automatic){this.remaining=8;this.next=Date.now()+2000;}return true;}
    catch(error){if(this.owns(token))this.fail(error);return false;}
    finally{if(this.owns(token)){this.busy=false;this.render();if(!automatic)this.settled(Boolean(this.error));}}
  }
  async readGrant(){this.sync();if(!this.namespace||this.busy)return false;const key=this.form.grant_key;if(!id(key)){this.fail({code:'fleet_offline_grant_required'});this.render();return false;}const token=this.capture(),c=this.context();this.busy=true;this.error='';this.render();try{const raw=await this.call('/grants/'+encodeURIComponent(key),{method:'GET'});if(!this.owns(token))return false;const value=validateOfflineGrant114(raw,{id:key,account_id:c.account_id,target_key:targetKey(c.target)},this.rows('grants').find(g=>g.id===key)||null);if(!this.owns(token))return false;this.originalGrant=value;this.form.grant_id=key;return true;}catch(error){if(this.owns(token))this.fail(error);return false;}finally{if(this.owns(token)){this.busy=false;this.render();this.settled(Boolean(this.error));}}}
  input(field){
    if(field?.dataset?.offline114Field===undefined)return false;
    this.sync();if(String(this.generation)!==field.dataset.offline114Generation||this.busy||this.pending)return true;
    const key=field.dataset.offline114Field;if(!Object.hasOwn(this.form,key))return true;
    const value=field.type==='checkbox'?field.checked:field.value;
    if(key==='schedule_id'){
      if(value&&!this.rows('schedules').some(r=>r.id===value))return true;
      this.generation++;this.sequence++;this.form.schedule_id=value;const s=this.schedule();this.calendarEdited=false;this.form.confirm=false;this.form.manual_confirm=false;
      if(s){this.form.owner_kind=s.owner_kind;this.form.kind=s.calendar.kind;this.form.timezone=s.calendar.timezone;this.form.date=s.calendar.local_date||s.calendar.start_date;this.form.time=s.calendar.local_time;this.form.count=String(s.calendar.end?.max_occurrences||1);}this.form.grant_id='';
    }else if(key==='grant_id'){if(value&&!this.rows('grants').some(g=>g.id===value))return true;this.generation++;this.sequence++;this.form.grant_id=value;}
    else {this.form[key]=value;if(['kind','timezone','date','time','count'].includes(key)){this.calendarEdited=true;this.form.confirm=false;this.form.manual_confirm=false;}if(['max_occurrences','expires_at'].includes(key))this.form.confirm=false;}
    this.error='';return true;
  }
  prepare(action){
    const c=this.sync(),s=this.schedule(),g=this.grant();
    if(this.storageBlocked)throw {code:this.storageError};
    if(!this.namespace||!this.snapshot||this.pending)throw {code:'fleet_offline_snapshot_required'};
    if(this.calendarEdited&&['grant','resume','run_now','handoff'].includes(action))throw {code:'fleet_offline_unsaved_calendar'};
    const command_id=this.makeId();if(!id(command_id))throw {code:'fleet_invalid_identity'};
    if(action==='save'){
      const p=this.exactPlan();if(!s&&(!p||!id(p.key)))throw {code:'fleet_offline_plan_required'};
      const schedule_id=s?.id||this.makeId();if(!id(schedule_id))throw {code:'fleet_invalid_identity'};
      const body={command_id,schedule_id,expected_revision:s?.revision||0,expected_epoch:s?.authority_epoch??null,plan_key:s?.plan_key||p.key,calendar:calendar(this.form),owner_kind:s?.owner_kind||this.form.owner_kind,paused:s?.paused??true};
      if(!['server','device'].includes(body.owner_kind))throw {code:'fleet_invalid_schema'};
      return {kind:'save_schedule',resource_id:schedule_id,path:'/schedules',body};
    }
    if(action==='grant'){
      if(!s)throw {code:'fleet_offline_schedule_required'};
      if(!this.exactPlan())throw {code:'fleet_offline_plan_required'};
      if(this.form.confirm!==true||!integer(this.form.max_occurrences,1,8)||!/^\d{4}-\d\d-\d\dT.*(?:Z|[+-]\d\d:\d\d)$/.test(this.form.expires_at)||!Number.isFinite(Date.parse(this.form.expires_at)))throw {code:'fleet_offline_confirmation_required'};
      const grant_id=this.makeId();if(!id(grant_id))throw {code:'fleet_invalid_identity'};
      return {kind:'issue_grant',resource_id:grant_id,path:'/grants',body:{command_id,grant_id,schedule_id:s.id,expected_revision:s.revision,expected_epoch:s.authority_epoch,max_occurrences:Number(this.form.max_occurrences),expires_at:this.form.expires_at,confirm:true}};
    }
    if(action==='revoke'){
      if(!g)throw {code:'fleet_offline_grant_required'};
      return {kind:'revoke_grant',resource_id:g.id,path:`/grants/${encodeURIComponent(g.id)}/revoke`,body:{command_id,expected_revision:g.revision}};
    }
    if(!s||!['pause','resume','run_now','handoff'].includes(action))throw {code:'fleet_offline_schedule_required'};
    const body={command_id,expected_revision:s.revision,expected_epoch:s.authority_epoch,action};
    if(action==='run_now'){if(!this.exactPlan())throw {code:'fleet_offline_plan_required'};if(this.form.manual_confirm!==true)throw {code:'fleet_offline_confirmation_required'};body.confirm=true;}
    if(action==='handoff'){if(!['server','device'].includes(this.form.handoff_kind))throw {code:'fleet_invalid_schema'};body.owner_kind=this.form.handoff_kind;}
    return {kind:'schedule_command',resource_id:s.id,path:`/schedules/${encodeURIComponent(s.id)}/command`,body};
  }
  async send(action){
    this.sync();if(this.busy||!this.namespace)return false;
    let pending=this.pending;
    try{
      if(action!=='retry'){if(pending)return false;const value=this.prepare(action),c=this.context();pending={...clone(value),request_digest:offlineDigest114({kind:value.kind,resource_id:value.resource_id,body:value.body}),state:'pending',namespace:this.namespace,target_key:targetKey(c.target),account_id:c.account_id,plan_digest:value.kind==='revoke_grant'?this.grant()?.plan_digest:this.schedule()?.plan_digest||this.exactPlan()?.digest||null};this.pending=pending;}
      if(!pending||pending.namespace!==this.namespace)return false;
      if(action==='retry'&&pending.state==='rejected')return false;
      this.persist(pending);
    }catch(error){if(pending&&this.pending===pending&&pending.state==='pending')pending.state='not_sent';this.fail(error);this.render();this.settled(true);return false;}
    const token=this.capture();this.busy=true;this.error='';this.render();
    let validating=false;
    try{
      const raw=await this.call(pending.path,{method:'POST',body:clone(pending.body)});
      if(!this.owns(token)||this.pending!==pending)return false;
      validating=true;
      const receipt=validateOfflineReceipt114(raw,pending);
      if(!this.owns(token)||this.pending!==pending)return false;
      this.receipt=receipt;this.clearPending(pending);this.pending=null;
      if(receipt.result.schedule)this.form.schedule_id=receipt.result.schedule.id;
      if(receipt.result.grant)this.form.grant_id=receipt.result.grant.id;
      this.form.confirm=false;this.form.manual_confirm=false;if(receipt.kind==='save_schedule')this.calendarEdited=false;this.remaining=8;this.next=Date.now()+2000;
      // Receipt is the original command outcome, not a freshness claim. Read before another mutation.
      this.snapshot=null;return true;
    }catch(error){if(this.owns(token)&&this.pending===pending){const code=error?.serverCode||error?.code;pending.state=!validating&&error?.status>=400&&error?.status<500&&REJECTED.has(code)?'rejected':'unknown';this.fail(error);try{this.persist(pending);}catch{/* Keep the original memory copy; no further effect. */}}return false;}
    finally{if(this.owns(token)){this.busy=false;this.render();this.settled(Boolean(this.error));}}
  }
  async action(action,node){this.sync();if(node?.dataset?.offline114Generation!==String(this.generation))return false;if(action==='storage-recheck'){if(this.busy||!this.namespace)return false;try{if(this.pending)this.persist(this.pending);else this.restore();}catch{/* Read-only remediation; no POST. */}this.error='';this.render();return !this.storageBlocked;}if(action==='refresh')return this.refresh();if(action==='read-grant')return this.readGrant();if(action==='open'){const key=node.dataset.offline114Operation;if(!this.rows('occurrences').some(o=>o.operation_key===key))return false;return this.openOperation(key);}if(action==='review-rejected'){if(this.busy||this.pending?.state!=='rejected')return false;try{this.clearPending(this.pending);}catch(error){this.fail(error);this.render();return false;}this.retired=[...this.retired,{command_id:this.pending.body.command_id,scope:this.namespace}].slice(-8);this.pending=null;this.snapshot=null;this.receipt=null;this.generation++;this.sequence++;this.form.confirm=false;this.form.manual_confirm=false;this.error='';this.render();return this.refresh();}if(action==='new'){if(this.busy||this.pending)return false;this.generation++;this.sequence++;this.form=defaults();this.calendarEdited=false;this.error='';this.render();return true;}return this.send(action);}
  async tick(visible=true){this.sync();if(!visible||this.busy||!this.remaining||Date.now()<this.next)return;this.remaining--;this.next=Date.now()+2000;await this.refresh(true);}
}
