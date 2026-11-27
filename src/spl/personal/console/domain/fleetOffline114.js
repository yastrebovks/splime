import { targetKey, validateIntent } from './fleetConsole112.js';

/** Offline metadata boundary only. It does not grant permission, enumerate slots or execute. */
export const OFFLINE114='spl.device_fleet.offline/v1';
const LEGACY_FEATURES=['finite_escrow','original_occurrence','fenced_authority','separate_end','controller_continuity'];
const FEATURES=[...LEGACY_FEATURES,'terminal_recovery115'];
const VECTOR=['tasks','actions','tokens','canonical_ms'];
const TARGET=['machine_id','installation_id','connection_id','connection_epoch'];
const fail=(code='fleet_invalid_schema')=>{throw Object.assign(new Error(code),{code});};
const object=v=>v!==null&&typeof v==='object'&&!Array.isArray(v);
const id=v=>typeof v==='string'&&/^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/.test(v);
const sha=v=>typeof v==='string'&&/^[a-f0-9]{64}$/.test(v);
const integer=(v,min=0,max=Number.MAX_SAFE_INTEGER)=>Number.isSafeInteger(v)&&v>=min&&v<=max;
const time=v=>typeof v==='string'&&v.length<=64&&/^\d{4}-\d\d-\d\dT([01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d{1,6})?)?(?:Z|[+-]([01]\d|2[0-3]):[0-5]\d)$/.test(v)&&Number.isFinite(Date.parse(v))&&Number.isFinite(Date.parse(v.slice(0,10)+'T00:00:00Z'))&&new Date(v.slice(0,10)+'T00:00:00Z').toISOString().slice(0,10)===v.slice(0,10);
const closed=(v,keys)=>{if(!object(v)||Object.keys(v).length!==keys.length||keys.some(k=>!Object.hasOwn(v,k)))fail();return v;};
const canonical=v=>Array.isArray(v)?`[${v.map(canonical).join(',')}]`:object(v)?`{${Object.keys(v).sort().map(k=>`${JSON.stringify(k)}:${canonical(v[k])}`).join(',')}}`:JSON.stringify(v);
const equal=(a,b)=>canonical(a)===canonical(b);
function safeJSON(v){
 if(v===null||typeof v==='boolean')return;
 if(typeof v==='number'){if(!integer(v,-Number.MAX_SAFE_INTEGER))fail();return;}
 if(typeof v==='string'){for(let i=0;i<v.length;i++){const c=v.charCodeAt(i);if(c>=0xd800&&c<=0xdbff){const d=v.charCodeAt(++i);if(!(d>=0xdc00&&d<=0xdfff))fail();}else if(c>=0xdc00&&c<=0xdfff)fail();}return;}
 if(Array.isArray(v)){v.forEach(safeJSON);return;}if(object(v)){for(const [k,x]of Object.entries(v)){safeJSON(k);safeJSON(x);}return;}fail();
}
function wire(v){safeJSON(v);const text=canonical(v);if(new TextEncoder().encode(text).length>524288)fail('fleet_offline_wire_too_large');return text;}
// Same SHA-256 algorithm as the existing Console boundary, with the offline wire bound.
function hashBytes(bytes){
 const len=bytes.length,words=[];for(let i=0;i<len;i++)words[i>>2]=(words[i>>2]||0)|(bytes[i]<<(24-(i%4)*8));
 words[len>>2]=(words[len>>2]||0)|(128<<(24-(len%4)*8));words[((len+8>>6)+1)*16-1]=len*8;
 const k=[],h=[],prime=[];for(let n=2;k.length<64;n++){if(prime.some(p=>n%p===0))continue;prime.push(n);if(h.length<8)h.push((Math.sqrt(n)%1*2**32)|0);k.push((Math.cbrt(n)%1*2**32)|0);}
 const r=(v,n)=>(v>>>n)|(v<<(32-n));for(let off=0;off<words.length;off+=16){const w=[],v=h.slice();for(let i=0;i<64;i++){w[i]=i<16?(words[off+i]||0):((r(w[i-2],17)^r(w[i-2],19)^(w[i-2]>>>10))+w[i-7]+(r(w[i-15],7)^r(w[i-15],18)^(w[i-15]>>>3))+w[i-16])|0;const a=(v[7]+(r(v[4],6)^r(v[4],11)^r(v[4],25))+((v[4]&v[5])^(~v[4]&v[6]))+k[i]+w[i])|0,b=((r(v[0],2)^r(v[0],13)^r(v[0],22))+((v[0]&v[1])^(v[0]&v[2])^(v[1]&v[2])))|0;v.pop();v.unshift((a+b)|0);v[4]=(v[4]+a)|0;}for(let i=0;i<8;i++)h[i]=(h[i]+v[i])|0;}
 return h.map(v=>(v>>>0).toString(16).padStart(8,'0')).join('');
}
export const offlineDigest114=v=>hashBytes(new TextEncoder().encode(wire(v)));
export function validateOfflinePending114(v,binding){
 closed(v,['version','scope','target_key','account_id','kind','resource_id','path','body','request_digest','plan_digest','state']);
 if(new TextEncoder().encode(wire(v)).length>8192||v.version!==1||v.scope!==binding.scope||v.target_key!==binding.target_key||v.account_id!==binding.account_id||!id(v.account_id)||!id(v.resource_id)||!sha(v.request_digest)||v.plan_digest!==null&&!sha(v.plan_digest)||!['pending','unknown','rejected','not_sent'].includes(v.state))fail('fleet_offline_storage_corrupt');
 const b=v.body;let path;
 if(v.kind==='save_schedule'){closed(b,['command_id','schedule_id','expected_revision','expected_epoch','plan_key','calendar','owner_kind','paused']);if(!id(b.schedule_id)||b.schedule_id!==v.resource_id||!id(b.plan_key)||!integer(b.expected_revision)||(b.expected_revision===0?b.expected_epoch!==null:!integer(b.expected_epoch,1)))fail('fleet_offline_storage_corrupt');if(!['server','device'].includes(b.owner_kind)||typeof b.paused!=='boolean')fail('fleet_offline_storage_corrupt');const c=b.calendar;if(c?.kind==='once'){closed(c,['kind','timezone','local_time','local_date']);calendar({...c,nominal_utc:null,lateness_seconds:300,dst_missing:'skip',dst_fold:'first_once'});}else{closed(c,['kind','timezone','local_time','start_date','end']);calendar({...c,lateness_seconds:300,dst_missing:'skip',dst_fold:'first_once'});if(c.end.kind!=='count'||c.end.max_occurrences<1)fail('fleet_offline_storage_corrupt');}path='/schedules';}
 else if(v.kind==='schedule_command'){const fields=['command_id','expected_revision','expected_epoch','action'];if(b?.action==='handoff')fields.push('owner_kind');if(b?.action==='run_now')fields.push('confirm');closed(b,fields);if(!integer(b.expected_revision,1)||!integer(b.expected_epoch,1)||!['pause','resume','run_now','handoff'].includes(b.action)||b.action==='handoff'&&!['server','device'].includes(b.owner_kind)||b.action==='run_now'&&b.confirm!==true)fail('fleet_offline_storage_corrupt');path=`/schedules/${encodeURIComponent(v.resource_id)}/command`;}
 else if(v.kind==='issue_grant'){closed(b,['command_id','grant_id','schedule_id','expected_revision','expected_epoch','max_occurrences','expires_at','confirm']);if(b.grant_id!==v.resource_id||!id(b.schedule_id)||!integer(b.expected_revision,1)||!integer(b.expected_epoch,1)||!integer(b.max_occurrences,1,8)||!time(b.expires_at)||b.confirm!==true)fail('fleet_offline_storage_corrupt');path='/grants';}
 else if(v.kind==='revoke_grant'){closed(b,['command_id','expected_revision']);if(!integer(b.expected_revision,1))fail('fleet_offline_storage_corrupt');path=`/grants/${encodeURIComponent(v.resource_id)}/revoke`;}
 else fail('fleet_offline_storage_corrupt');
 if(!id(b.command_id)||v.path!==path||v.request_digest!==offlineDigest114({kind:v.kind,resource_id:v.resource_id,body:b}))fail('fleet_offline_storage_corrupt');return structuredClone(v);
}
function rules(v,zone){closed(v,['provider','version','iana_version','inventory_sha256','zone','tzif_sha256']);if(![v.provider,v.version,v.iana_version,v.zone].every(x=>typeof x==='string'&&x.length>0&&x.length<=128)||v.zone!==zone||!sha(v.inventory_sha256)||!sha(v.tzif_sha256))fail();}
function calendar(v){
 const base=['kind','timezone','local_time','lateness_seconds','dst_missing','dst_fold'];
 if(v?.kind==='once')closed(v,[...base,'local_date','nominal_utc']);else if(v?.kind==='daily')closed(v,[...base,'start_date','end']);else fail();
 const date=x=>typeof x==='string'&&/^\d{4}-\d\d-\d\d$/.test(x)&&x>='1970-01-01'&&x<='2199-12-31'&&Number.isFinite(Date.parse(x+'T00:00:00Z'))&&new Date(x+'T00:00:00Z').toISOString().slice(0,10)===x;
 if(typeof v.timezone!=='string'||!v.timezone||v.timezone.length>128||!/^([01]\d|2[0-3]):[0-5]\d$/.test(v.local_time)||v.lateness_seconds!==300||v.dst_missing!=='skip'||v.dst_fold!=='first_once')fail();
 if(v.kind==='once'){if(!date(v.local_date)||v.nominal_utc!==null&&!time(v.nominal_utc))fail();}
 else {if(!date(v.start_date))fail();if(v.end?.kind==='count'){closed(v.end,['kind','max_occurrences']);if(!integer(v.end.max_occurrences,0,100000))fail();}else if(v.end?.kind==='never')closed(v.end,['kind']);else{closed(v.end,['kind','last_local_date']);if(v.end.kind!=='date'||!date(v.end.last_local_date)||v.end.last_local_date<v.start_date)fail();}}
}
function schedule(v){
 closed(v,['id','revision','authority_epoch','owner_kind','paused','target','plan_key','plan_digest','calendar','calendar_rules','last_nominal_utc','pending_offline','deleted']);
 if(![v.id,v.plan_key].every(id)||!sha(v.plan_digest)||!integer(v.revision,1)||!integer(v.authority_epoch,1)||!['server','device'].includes(v.owner_kind)||['paused','pending_offline','deleted'].some(k=>typeof v[k]!=='boolean')||v.last_nominal_utc!==null&&!time(v.last_nominal_utc))fail();
 targetKey(v.target);calendar(v.calendar);rules(v.calendar_rules,v.calendar.timezone);return v;
}
function delivery(v,old=null){
 const r=v?.submission?.request;if(!r)fail();
 const wrap=d=>({contract:'spl.device_fleet.console/v1',schema_version:1,key:d.submission.request.operation_key,account_id:d.submission.request.account_id,origin_id:d.submission.request.origin_installation_id,digest:d.digest,selection_digest:null,submission:d.submission,created_at:null,send_count:0,delivery:d,history:[Object.fromEntries(['revision','phase','cancel','resource_end','usage'].map(k=>[k,d[k]]))],cancelled_before_delivery:false,intent_history:[],observation:'current'});
 validateIntent(wrap(v));
 if(old){
  for(const k of ['contract','submission','digest','run_id','attempt_id'])if(!equal(v[k],old[k]))fail('fleet_offline_binding_changed');
  if(v.revision<old.revision||v.revision===old.revision&&!equal(v,old))fail('fleet_late_projection');
  for(const k of ['target_task_id','target_run_id','result','usage','go_expires_at'])if(old[k]!==null&&!equal(v[k],old[k]))fail('fleet_offline_binding_changed');
  const phases=['server_accepted','target_accepted','running','result_committed'],cancels=['none','requested','delivered','effective'];
  if(cancels.indexOf(v.cancel)<cancels.indexOf(old.cancel)||old.resource_end==='confirmed'&&v.resource_end!=='confirmed'||old.resource_end==='unknown'&&v.resource_end==='unobserved'||old.go_authorized&&!v.go_authorized||phases.includes(old.phase)&&phases.includes(v.phase)&&phases.indexOf(v.phase)<phases.indexOf(old.phase)||['result_committed','cancelled','failed'].includes(old.phase)&&v.phase!==old.phase||old.phase==='unknown'&&['server_accepted','target_accepted','running'].includes(v.phase))fail('fleet_late_projection');
 }
 return v;
}
function artifact(v){
 closed(v,['ref','body','availability','expires_at']);closed(v.ref,['id','sha256','bytes']);if(!id(v.ref.id)||!sha(v.ref.sha256)||!integer(v.ref.bytes,1,16384)||!time(v.expires_at))fail('fleet_blob_corrupt');
 if(v.availability==='available'){if(typeof v.body!=='string'||v.body.length>21848||!/^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/.test(v.body))fail('fleet_blob_corrupt');let bytes;try{bytes=Uint8Array.from(atob(v.body),c=>c.charCodeAt(0));}catch{fail('fleet_blob_corrupt');}if(bytes.length!==v.ref.bytes||hashBytes(bytes)!==v.ref.sha256)fail('fleet_blob_corrupt');}
 else if(!['expired','unavailable'].includes(v.availability)||v.body!==null)fail('fleet_blob_corrupt');
}
function grantIdentity(v){const copy=structuredClone(v);for(const k of ['digest','revision','status','acked','fenced_permits','eligible_keys','controller_id'])delete copy[k];copy.permits.forEach(p=>{p.delivery=Object.fromEntries(['contract','submission','digest','run_id','attempt_id'].map(k=>[k,p.delivery[k]]));});copy.artifacts={code:{ref:copy.artifacts.code.ref,expires_at:copy.artifacts.code.expires_at},inputs:copy.artifacts.inputs.map(x=>({ref:x.ref,expires_at:x.expires_at}))};return copy;}
export const grantDigest114=v=>offlineDigest114(grantIdentity(v));
function grant(v,old=null){
 closed(v,['contract','schema_version','id','account_id','target','schedule_id','schedule_revision','authority_epoch','owner_kind','plan_key','plan_digest','calendar_rules','issued_at','expires_at','ceilings','byte_limits','resources','permits','artifacts','digest','revision','status','acked','fenced_permits','eligible_keys','controller_id']);
 if(v.contract!==OFFLINE114||v.schema_version!==1)fail('fleet_offline_version_incompatible');
 if(![v.id,v.account_id,v.schedule_id,v.plan_key].every(id)||![v.plan_digest,v.digest].every(sha)||!['schedule_revision','authority_epoch','revision'].every(k=>integer(v[k],1))||!['server','device'].includes(v.owner_kind)||!['active','revoke_pending','fenced','closed'].includes(v.status)||typeof v.acked!=='boolean'||v.controller_id!==null&&!sha(v.controller_id)||!time(v.issued_at)||!time(v.expires_at)||Date.parse(v.expires_at)<=Date.parse(v.issued_at))fail();
 targetKey(v.target);rules(v.calendar_rules,v.calendar_rules?.zone);
 if(!Array.isArray(v.permits)||v.permits.length<1||v.permits.length>8)fail('fleet_offline_capacity');const keys=[],sum=Object.fromEntries(VECTOR.map(k=>[k,0]));
 for(const p of v.permits){closed(p,['operation_key','nominal_utc','not_before','deadline','delivery']);if(!id(p.operation_key)||p.nominal_utc!==null&&!time(p.nominal_utc)||!time(p.not_before)||!time(p.deadline)||Date.parse(p.not_before)<Date.parse(v.issued_at)||Date.parse(p.deadline)<=Date.parse(p.not_before)||Date.parse(p.deadline)>Date.parse(v.expires_at))fail();delivery(p.delivery,old?.permits.find(x=>x.operation_key===p.operation_key)?.delivery);const r=p.delivery.submission.request;if(r.operation_key!==p.operation_key||r.account_id!==v.account_id||targetKey(r.target)!==targetKey(v.target)||p.delivery.submission.spec.deadline!==p.deadline)fail('fleet_offline_binding_changed');keys.push(p.operation_key);for(const k of VECTOR)sum[k]+=r.authorization.ceilings[k];}
 if(new Set(keys).size!==keys.length||!equal(closed(v.ceilings,VECTOR),sum))fail('fleet_offline_binding_changed');
 for(const k of ['eligible_keys','fenced_permits'])if(!Array.isArray(v[k])||new Set(v[k]).size!==v[k].length||v[k].some(x=>!keys.includes(x)))fail();
 if(v.eligible_keys.some(x=>v.fenced_permits.includes(x)))fail('fleet_offline_binding_changed');
 for(const value of Object.values(closed(v.byte_limits,['staging_bytes','output_bytes','protocol_bytes','retained_bytes'])))if(!integer(value,1))fail();
 for(const value of Object.values(closed(v.resources,['memory_bytes','cpu_millicores','processes','disk_bytes'])))if(!integer(value,1))fail();
 closed(v.artifacts,['code','inputs']);if(!Array.isArray(v.artifacts.inputs)||v.artifacts.inputs.length>1)fail();artifact(v.artifacts.code);v.artifacts.inputs.forEach(artifact);
 for(const p of v.permits){const spec=p.delivery.submission.spec;if(!equal(spec.code,v.artifacts.code.ref)||!equal(spec.inputs,v.artifacts.inputs.map(x=>x.ref)))fail('fleet_offline_binding_changed');}
 if(grantDigest114(v)!==v.digest||old&&(old.digest!==v.digest||old.controller_id!==null&&v.controller_id!==old.controller_id||v.revision<old.revision||old.acked&&!v.acked||old.status==='closed'&&v.status!=='closed'||['fenced','closed'].includes(old.status)&&['active','revoke_pending'].includes(v.status)||old.status==='revoke_pending'&&v.status==='active'))fail('fleet_offline_binding_changed');return v;
}
export function validateOfflineGrant114(v,context,old=null){wire(v);grant(v,old);if(v.id!==context.id||v.account_id!==context.account_id||targetKey(v.target)!==context.target_key)fail('fleet_offline_binding_changed');return structuredClone(v);}
export function validateOffline114(v,old=null,context=null){
 wire(v);closed(v,['contract','schema_version','capabilities','schedules','grants','occurrences','accounting','server_time','device_observations']);if(v.contract!==OFFLINE114||v.schema_version!==1)fail('fleet_offline_version_incompatible');
 const c=closed(v.capabilities,['contract','schema_min','schema_max','mandatory_features','offline_default','max_permits','max_live_permits_per_target','max_wire_bytes','qualification','profile']);
 if(c.contract!==OFFLINE114||c.schema_min!==1||c.schema_max!==1||!Array.isArray(c.mandatory_features)||![LEGACY_FEATURES,FEATURES].some(features=>equal([...c.mandatory_features].sort(),[...features].sort()))||c.offline_default!==false||c.max_permits!==8||c.max_live_permits_per_target!==8||c.max_wire_bytes!==524288||c.qualification!=='SOFTWARE_ONLY_NOT_PHYSICAL'||c.profile!=='trusted_owner_text_v1')fail('fleet_offline_feature_unsupported');
 if(!time(v.server_time))fail();for(const [k,n]of [['schedules',8],['grants',4],['occurrences',8],['device_observations',8]])if(!Array.isArray(v[k])||v[k].length>n)fail('fleet_offline_capacity');
 const observed=new Set();for(const o of v.device_observations){closed(o,['target','controller_id','local_enabled','received_at','closing']);const key=targetKey(o.target)+':'+o.controller_id;if(!sha(o.controller_id)||typeof o.local_enabled!=='boolean'||typeof o.closing!=='boolean'||!time(o.received_at)||observed.has(key))fail();observed.add(key);}
 for(const s of v.schedules){schedule(s);const a=old?.schedules.find(x=>x.id===s.id);if(a){const immutable=['owner_kind','paused','target','plan_key','plan_digest','calendar','calendar_rules','deleted'];const changed=['owner_kind','target','plan_key','plan_digest','calendar','calendar_rules'].some(k=>!equal(s[k],a[k]));if(s.revision<a.revision||s.authority_epoch<a.authority_epoch||s.revision===a.revision&&immutable.some(k=>!equal(s[k],a[k]))||changed&&s.authority_epoch<=a.authority_epoch)fail('fleet_offline_binding_changed');}}
 for(const g of v.grants){grant(g,old?.grants.find(x=>x.id===g.id));if(context?.account_id&&g.account_id!==context.account_id)fail('fleet_offline_binding_changed');}
 for(const o of v.occurrences){closed(o,['schedule_id','nominal_utc','grant_id','operation_key','run_id','attempt_id','authority_epoch','state','delivery','result_sync']);if(![o.schedule_id,o.grant_id,o.operation_key,o.run_id,o.attempt_id].every(id)||!integer(o.authority_epoch,1)||o.nominal_utc!==null&&!time(o.nominal_utc)||!['issued','started','fenced'].includes(o.state)||!['pending','server_committed','unavailable'].includes(o.result_sync))fail();const a=old?.occurrences.find(x=>x.operation_key===o.operation_key);delivery(o.delivery,a?.delivery);if(o.delivery.run_id!==o.run_id||o.delivery.attempt_id!==o.attempt_id||o.delivery.submission.request.operation_key!==o.operation_key||context?.account_id&&o.delivery.submission.request.account_id!==context.account_id)fail('fleet_offline_binding_changed');if(a&&['schedule_id','nominal_utc','grant_id','operation_key','run_id','attempt_id','authority_epoch'].some(k=>!equal(o[k],a[k])))fail('fleet_offline_binding_changed');}
 for(const k of ['schedules','grants'])if(new Set(v[k].map(x=>x.id)).size!==v[k].length)fail();if(new Set(v.occurrences.map(x=>x.operation_key)).size!==v.occurrences.length)fail();
 const a=closed(v.accounting,['source','reserved','consumed','unknown','available','measured_usage','observed_at']);if(a.source!=='existing_per_run_reservations'||a.measured_usage!==null||!time(a.observed_at))fail();for(const k of ['reserved','consumed','unknown','available'])if(Object.values(closed(a[k],VECTOR)).some(x=>!integer(x)))fail();
 return structuredClone(v);
}
export function validateOfflineReceipt114(v,p){
 wire(v);closed(v,['command_id','kind','request_digest','result']);if(v.command_id!==p.body.command_id||v.kind!==p.kind||v.request_digest!==p.request_digest||v.request_digest!==offlineDigest114({kind:p.kind,resource_id:p.resource_id,body:p.body}))fail('fleet_offline_binding_changed');
 if(['save_schedule','schedule_command'].includes(v.kind)){closed(v.result,['schedule','grant']);const s=schedule(v.result.schedule);if(s.id!==p.resource_id||p.target_key&&targetKey(s.target)!==p.target_key||p.body.plan_key&&s.plan_key!==p.body.plan_key||p.plan_digest&&s.plan_digest!==p.plan_digest||s.revision!==p.body.expected_revision+1)fail('fleet_offline_binding_changed');
  if(v.kind==='save_schedule'&&(s.paused!==p.body.paused||s.owner_kind!==p.body.owner_kind||Object.entries(p.body.calendar).some(([k,x])=>!equal(s.calendar[k],x))))fail('fleet_offline_binding_changed');
  if(p.body.action==='handoff'&&(s.owner_kind!==p.body.owner_kind||s.authority_epoch!==p.body.expected_epoch+1)||['pause','resume'].includes(p.body.action)&&s.paused!==(p.body.action==='pause')||p.body.action&&p.body.action!=='handoff'&&s.authority_epoch!==p.body.expected_epoch)fail('fleet_offline_binding_changed');
  if(p.body.action==='run_now'&&v.result.grant===null)fail('fleet_offline_binding_changed');
  if(v.result.grant!==null){grant(v.result.grant);if(p.body.action!=='run_now'||v.result.grant.schedule_id!==s.id||v.result.grant.permits.length!==1||v.result.grant.permits[0].nominal_utc!==null)fail('fleet_offline_binding_changed');}}
 else if(['issue_grant','revoke_grant'].includes(v.kind)){closed(v.result,['grant']);grant(v.result.grant);if(v.result.grant.id!==p.resource_id)fail('fleet_offline_binding_changed');}else fail();
 const g=v.result.grant;if(g&&(p.target_key&&targetKey(g.target)!==p.target_key||p.account_id&&g.account_id!==p.account_id||p.body.schedule_id&&g.schedule_id!==p.body.schedule_id||p.plan_digest&&g.plan_digest!==p.plan_digest||v.kind==='issue_grant'&&(g.schedule_revision!==p.body.expected_revision||g.authority_epoch!==p.body.expected_epoch||g.permits.length!==p.body.max_occurrences||g.expires_at!==p.body.expires_at)||v.kind==='revoke_grant'&&(g.revision<p.body.expected_revision||g.status==='active')))fail('fleet_offline_binding_changed');return structuredClone(v);
}
const reasons={fleet_offline_unsaved_calendar:'Calendar edits are unsaved. Save and read the authoritative revision before granting new permission or resuming.',fleet_offline_storage_unavailable:'Original command storage is unavailable. New mutations are blocked. Restore storage access, then explicitly retry the same original request.',fleet_offline_storage_corrupt:'The saved original request is invalid. Retain it for review and restore its exact valid copy; new mutations in this context remain blocked.',fleet_offline_snapshot_required:'Read the current Server snapshot before changing permission or schedules.',fleet_offline_plan_required:'Read the exact prepared plan for this target before allocating a new allowance.',fleet_offline_schedule_required:'Choose an authoritative saved schedule.',fleet_offline_grant_required:'Choose an original grant.',fleet_offline_confirmation_required:'Review the exact finite allowance and confirm it explicitly.',fleet_offline_version_incompatible:'This peer does not support the required offline contract version.',fleet_offline_feature_unsupported:'Required offline safety features are unavailable. New permission is blocked.',fleet_offline_wire_too_large:'The bounded offline response is too large. New permission is blocked.',fleet_offline_capacity:'The finite permit or storage capacity has been reached.',fleet_offline_binding_changed:'The original binding is inconsistent. Preserve the command reference and read the original state.',fleet_offline_expired:'The bounded permission has expired. Expiry alone does not prove END or release.',fleet_offline_revoked:'Permission is revoked. Original reconciliation remains available.',fleet_offline_fence_required:'The previous authority must be positively fenced before a new owner can act.',fleet_offline_not_eligible:'This original occurrence is not eligible for new work.',fleet_offline_clock_unknown:'The clock is uncertain. New work requires online revalidation.',fleet_offline_revalidation_required:'Current authority and time require online revalidation.',fleet_offline_command_conflict:'The original command or CAS revision conflicts. Preserve it and read the current revision.',fleet_offline_occurrence_conflict:'This canonical occurrence already has an original identity.',fleet_transport_unknown:'No authoritative outcome was received. Read current state or retry only the identical original command.',fleet_invalid_schema:'The response or entered fields do not match the supported contract.',fleet_late_projection:'An older or contradictory projection was refused.',fleet_blob_corrupt:'An artifact failed its exact byte and SHA check.',fleet_connection_changed:'The selected trusted connection changed. The old reply was ignored.'};
export function offlineReason114(code){return Object.hasOwn(reasons,code)?reasons[code]:'The action is not confirmed. Keep the original command reference and inspect the typed reason.';}
