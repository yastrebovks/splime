"""Closed original-Task observer through prepared watchdog live-root reader.

No archive, exec, path/PID input, mutable transport reuse, GO or END. Eight
seconds include canonical reads, requests, parsing and durable receipt save.
"""
import time
from operator_guard100 import require
WINDOW_SECONDS=8
MAX_POLLS=40
MAX_WATCHDOG_REQUESTS=MAX_POLLS
MAX_ENGINE_REQUESTS=2*MAX_POLLS  # internal read-only exact before/after
MAX_WIRE_BYTES=MAX_POLLS*16384

def original(q,doc,n,cid=None):
 from spl.personal.validation import digest
 row=q.get(doc['id']);h=row['observation'];runtime=q.runtime;r=runtime.enrolment['registration'];ex=doc.get('execution85',{})
 require(row['attempt']==doc and ex.get('task_id')==h.get('task_id')and ex.get('arguments')==dict(n=n)and ex.get('case_id'),'observer_original_Task_attempt_changed')
 require(runtime.identity()==doc['runtime']and digest(runtime.enrolment)==doc['runtime']['enrolment_digest']and r['solution_ref']==doc['solution_ref'],'observer_original_source_changed')
 current=h.get('container_id')
 require(type(current)is str and len(current)==64 and all(c in'0123456789abcdef'for c in current)and h.get('start_sent')is True and h.get('end')is None and (cid is None or cid==current),'observer_original_CID_start_missing')
 return h,r,current

def observe_body(q,doc,*,n,nonce,save):
 from spl.personal.solution_runtime85 import SolutionWatchdog,SolutionAdapter
 from spl.personal.body_witness100 import MAX_BUDGET_MS
 from spl.personal.sandbox_adapter12 import OwnedUnixTransport
 started=time.monotonic();deadline=started+WINDOW_SECONDS;trace=[];cid=None;ex=None;state='IDENTITY_MISMATCH';stage='canonical_before';code='original_binding';calls=0
 def within(where):
  nonlocal stage
  stage=where
  require(time.monotonic()<deadline,'body_deadline_exceeded',stage=where)
 try:
  h,r,cid=original(q,doc,n);within(stage);a=q.runtime.adapter
  require(type(a)is SolutionAdapter and type(a.watchdog)is SolutionWatchdog and type(a.transport)is OwnedUnixTransport,'observer_original_adapter_type')
  cfg=q.runtime.enrolment['guest']['config']
  context=dict(registration_digest=r['digest'],core_version_id=r['core_ref']['version_id'],cgroup=cfg['cgroup'],deadline_ms=doc['limits']['max_active_ms'],boot_id=cfg['boot_id'],watchdog_source=cfg['source_sha256'],cgroup_identity=cfg['cgroup_identity'])
  ex=dict(task_id=h['task_id'],attempt_digest=doc['digest'],case_id=doc['execution85']['case_id'],source_sha256=r['source_sha256'],n=n,nonce=nonce)
  for ordinal in range(1,MAX_POLLS+1):
   stage='poll_before';within(stage);original(q,doc,n,cid);within(stage)
   watchdog=SolutionWatchdog(a.watchdog.prefix);watchdog.deadline=deadline
   require(watchdog.endpoint==a.watchdog.endpoint,'observer_endpoint_changed')
   remaining=int((deadline-time.monotonic())*1000);require(remaining>0,'body_deadline_exceeded',stage='request')
   item=dict(poll=ordinal,elapsed=time.monotonic()-started);trace.append(item);calls+=1;stage='body100_request'
   sent_mono=time.monotonic()
   value=watchdog.call('body100',a.binding(doc),cid,body_witness=ex,budget_ms=min(MAX_BUDGET_MS,remaining),body_context=context)
   within('after_parser');w=value['body_witness'];state,stage,code=w['status'],w['stage'],w['code'];item.update(status=state,stage=stage,code=code)
   if state=='NOT_YET_PUBLISHED':time.sleep(min(.1,max(0,deadline-time.monotonic())));continue
   require(state=='LIVE_BODY','body_live_witness_refused',state=state,stage=stage,reason_code=code)
   stage='canonical_after';original(q,doc,n,cid);within(stage)
   age=w['proof']['observed_mono']-w['proof']['marker']['entered_mono_ns']/1e9;dwell=4 if n==7 else 8
   stage='active_window'
   require(0<=age<dwell,'body_source_window_expired')
   active_window=dict(n=n,minimum_source_seconds=dwell,expires_mono=sent_mono+dwell-age,request_started_mono=sent_mono,guest_age_seconds=age)
   result=dict(active_window=active_window,kind='ORIGINAL_LIVE_BODY100',attempt_id=doc['id'],attempt_digest=doc['digest'],task_id=ex['task_id'],container_id=cid,source_sha256=r['source_sha256'],body=w['proof']['marker'],receipt=value,trace=trace,counters=dict(watchdog_body_POSTs=calls,internal_Engine_GET_max=2*calls,archive_GETs=0,response_bytes_max=calls*16384),observation_window_seconds=WINDOW_SECONDS,observed_seconds=time.monotonic()-started,physical_END=False,new_GO=False,evidence='function-owned fixed marker via original live root, pinned worker/cwd/source/registration and before-after kernel identity; body entry only')
   within('before_save');save(result);within('after_save');return result
  state,stage,code='NOT_YET_PUBLISHED','poll_limit','finite_call_budget';raise RuntimeError('body_not_observed_no_new_key')
 except BaseException as exc:
  local_code=str(exc).partition(':')[0]
  if time.monotonic()>=deadline or 'deadline'in str(getattr(exc,'code','')).lower()or isinstance(exc,TimeoutError):state,code='DEADLINE_EXCEEDED','absolute_deadline'
  elif getattr(exc,'diagnostics',None):
   d=exc.diagnostics[0];state=d.get('state','READ_UNAVAILABLE');stage=d.get('stage',stage);code=d.get('code',str(getattr(exc,'code','transport'))[:100])
  elif hasattr(exc,'code'):state,code='READ_UNAVAILABLE',str(exc.code)[:100]
  elif local_code.startswith('observer_original_')or local_code=='observer_endpoint_changed':state,code='IDENTITY_MISMATCH',local_code[:100]
  elif local_code=='body_source_window_expired':state,code='DEADLINE_EXCEEDED','body_source_window_expired'
  elif state=='LIVE_BODY':state,code='READ_UNAVAILABLE','post_proof_failure'
  save(dict(kind='BODY_NOT_OBSERVED100',attempt_id=doc.get('id'),attempt_digest=doc.get('digest'),task_id=(ex or{}).get('task_id'),container_id=cid,expectation=ex,status=state,stage=stage,code=code,trace=trace,counters=dict(watchdog_body_POSTs=calls,internal_Engine_GET_max=2*calls,archive_GETs=0),physical_END=False,new_GO=False,error_type=type(exc).__name__,observed_seconds=time.monotonic()-started))
  raise


def require_active_body(value,*,n,stage):
 """Conservative host deadline from bounded RTT and pinned minimum dwell."""
 window=value['active_window'];expected=4 if n==7 else 8
 require(window['n']==n and window['minimum_source_seconds']==expected and 0<=window['guest_age_seconds']<expected and window['expires_mono']==window['request_started_mono']+expected-window['guest_age_seconds']and time.monotonic()<window['expires_mono'],'original_body_window_expired',stage=stage)
 return window['expires_mono']
