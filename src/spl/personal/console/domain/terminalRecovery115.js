import {targetKey,selectionDigest} from './fleetConsole112.js';

export const TERMINAL115='spl.device_fleet.terminal/v1';
const modes=['current','automatic_late','owner_required','owner_window','revoked','disabled','epoch_mismatch'];
const actions=['continue_original_receipts','owner_authorize_original_receipts','repair_original_binding','revoke_then_reenroll_when_settled','contact_owner'];
const id=v=>typeof v==='string'&&/^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/.test(v);
const sha=v=>typeof v==='string'&&/^[a-f0-9]{64}$/.test(v);
const clone=v=>structuredClone(v);
const fail=code=>{throw {code};};
const closed=(v,keys)=>{if(!v||typeof v!=='object'||Array.isArray(v)||Object.keys(v).sort().join()!==[...keys].sort().join())fail('fleet_terminal_recovery_invalid');return v;};
const same=(a,b)=>selectionDigest(a)===selectionDigest(b);
const instant=v=>typeof v==='string'&&v.length<=40&&/^\d{4}-\d\d-\d\dT([01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d{1,6})?(?:Z|\+00:00)$/.test(v)&&Number.isFinite(Date.parse(v))&&new Date(v.slice(0,10)+'T00:00:00Z').toISOString().slice(0,10)===v.slice(0,10);
const errorCode=e=>{const code=e?.serverCode||e?.code;return typeof code==='string'&&/^[a-zA-Z0-9_:-]{1,128}$/.test(code)?code:'fleet_terminal_recovery_unknown';};

export function validateTerminal115(value,expected){
 const v=closed(clone(value),['contract','operation_key','run_id','attempt_id','digest','target','mode','expires_at','next_action','execution_authorized']);
 if(v.contract!==TERMINAL115||![v.operation_key,v.run_id,v.attempt_id].every(id)||!sha(v.digest)||!modes.includes(v.mode)||!actions.includes(v.next_action)||v.execution_authorized!==false||v.expires_at!==null&&!instant(v.expires_at))fail('fleet_terminal_recovery_invalid');
 targetKey(v.target);
 if(expected&&(!same(v.target,expected.target)||v.operation_key!==expected.key||v.run_id!==expected.run_id||v.attempt_id!==expected.attempt_id||v.digest!==expected.digest))fail('fleet_binding_changed');
 return v;
}
function body(value,expected){
 const v=closed(clone(value),['command_id','run_id','attempt_id','digest','target']);
 if(!id(v.command_id)||v.run_id!==expected.run_id||v.attempt_id!==expected.attempt_id||v.digest!==expected.digest||!same(v.target,expected.target))fail('fleet_binding_changed');targetKey(v.target);return v;
}

/** Current-user metadata owner only. Never receives device credentials or grants GO. */
export class TerminalRecovery115{
 constructor({call,context,render=()=>{},settled=()=>{},makeId=()=>crypto.randomUUID(),storage={getItem:k=>globalThis.sessionStorage.getItem(k),setItem:(k,v)=>globalThis.sessionStorage.setItem(k,v),removeItem:k=>globalThis.sessionStorage.removeItem(k)}}){Object.assign(this,{call,context,render,settled,makeId,storage});this.scope='';this.generation=0;this.serial=0;this.reset();}
 reset(){this.generation++;this.serial++;this.status=null;this.pending=null;this.busy=false;this.error='';this.storageBlocked=false;}
 sync(){const c=this.context();const scope=c?selectionDigest([c.scope,c.key,c.run_id,c.attempt_id,c.digest,c.target]):'';if(scope!==this.scope){this.scope=scope;this.reset();this.expected=c?clone(c):null;this.storageKey=c?'splime.terminal115.pending.v1.'+selectionDigest([c.storage_scope,c.account_id,c.key,c.run_id,c.attempt_id,c.digest,c.target]):'';if(c)this.restore();}return c;}
 record(p){return {version:1,binding:selectionDigest([this.expected.storage_scope,this.expected.account_id,this.expected.key,this.expected.run_id,this.expected.attempt_id,this.expected.digest,this.expected.target]),body:clone(p.body)};}
 checkedRecord(v){closed(v,['version','binding','body']);if(v.version!==1||v.binding!==this.record({body:{}}).binding)fail('fleet_terminal_storage_corrupt');return {body:body(v.body,this.expected)};}
 restore(){let raw;try{raw=this.storage.getItem(this.storageKey);}catch{this.storageBlocked=true;this.error='fleet_terminal_storage_unavailable';return;}try{if(raw===null)return;if(typeof raw!=='string'||new TextEncoder().encode(raw).length>4096)fail('fleet_terminal_storage_corrupt');this.pending={...this.checkedRecord(JSON.parse(raw)),state:'unknown'};}catch{this.storageBlocked=true;this.error='fleet_terminal_storage_corrupt';}}
 save(p){try{const prior=this.storage.getItem(this.storageKey);if(prior!==null&&!same(this.checkedRecord(JSON.parse(prior)).body,p.body))fail('fleet_terminal_storage_corrupt');const raw=JSON.stringify(this.record(p));if(new TextEncoder().encode(raw).length>4096)fail('fleet_terminal_storage_corrupt');this.storage.setItem(this.storageKey,raw);if(this.storage.getItem(this.storageKey)!==raw)fail('fleet_terminal_storage_unavailable');this.storageBlocked=false;}catch(e){this.storageBlocked=true;throw {code:e?.code==='fleet_terminal_storage_corrupt'?e.code:'fleet_terminal_storage_unavailable'};}}
 clear(p){try{const prior=this.storage.getItem(this.storageKey);if(prior!==null){if(!same(this.checkedRecord(JSON.parse(prior)).body,p.body))fail('fleet_terminal_storage_corrupt');this.storage.removeItem(this.storageKey);if(this.storage.getItem(this.storageKey)!==null)fail('fleet_terminal_storage_unavailable');}this.storageBlocked=false;}catch{this.storageBlocked=true;fail('fleet_terminal_storage_unavailable');}}
 capture(){this.sync();return {scope:this.scope,generation:this.generation,serial:++this.serial};}
 owns(t){this.sync();return t.scope===this.scope&&t.generation===this.generation&&t.serial===this.serial;}
 view(){this.sync();return {hasContext:Boolean(this.scope),generation:this.generation,status:this.status?clone(this.status):null,pending:this.pending?clone(this.pending):null,busy:this.busy,error:this.error,storageBlocked:this.storageBlocked};}
 async read(){this.sync();if(!this.scope||this.busy)return false;const t=this.capture(),expected=clone(this.expected);this.busy=true;this.error='';this.render();try{const raw=await this.call(expected.key,{method:'GET'});if(!this.owns(t))return false;this.status=validateTerminal115(raw,expected);return true;}catch(e){if(this.owns(t))this.error=errorCode(e);return false;}finally{if(this.owns(t)){this.busy=false;this.render();this.settled(Boolean(this.error));}}}
 async authorize(retry=false){
  this.sync();if(!this.scope||this.busy||!retry&&(this.pending||this.storageBlocked||this.status?.mode!=='owner_required'))return false;
  let p=this.pending;if(!retry){try{const c=this.expected;p={body:body({command_id:this.makeId(),run_id:c.run_id,attempt_id:c.attempt_id,digest:c.digest,target:c.target},c),state:'pending'};this.pending=p;}catch(e){this.error=errorCode(e);this.render();this.settled(true);return false;}}
  if(!p)return false;try{this.save(p);}catch(e){p.state='not_sent';this.error=e.code;this.render();this.settled(true);return false;}
  const t=this.capture(),expected=clone(this.expected);this.busy=true;this.error='';this.render();
  try{const raw=await this.call(expected.key,{method:'POST',body:clone(p.body)});if(!this.owns(t)||this.pending!==p)return false;const next=validateTerminal115(raw,expected);if(!['owner_window','owner_required'].includes(next.mode)||next.expires_at===null)fail('fleet_terminal_recovery_invalid');this.status=next;this.clear(p);this.pending=null;return true;}
  catch(e){if(this.owns(t)&&this.pending===p){p.state='unknown';this.error=errorCode(e);}return false;}
  finally{if(this.owns(t)){this.busy=false;this.render();this.settled(Boolean(this.error));}}
 }
 action(action,node){this.sync();if(String(this.generation)!==node?.dataset?.terminal115Generation)return false;if(action==='read')return this.read();if(action==='authorize')return this.authorize();if(action==='retry')return this.authorize(true);return false;}
}
