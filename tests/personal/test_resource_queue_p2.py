"""Resource ownership races use controlled states and the real loopback wire."""
from copy import deepcopy
from threading import Barrier, Event, RLock, Thread
from types import SimpleNamespace
import time
from uuid import uuid4

import pytest

from .test_local_python import python_service
from .test_stage2_b3_wire import native_wire
from spl.personal.generation_identity import loaded
from spl.personal.local_python.service import PythonFailure
from spl.personal.model_catalog import ModelError


def request(ai,**kwargs):
    return ai.chat({'profile_id':ai.bound_profile,'session_id':'queue-test',
        'messages':[{'role':'user','content':'Return a short neutral note.'}],
        'tools':[],'max_tokens':32,'cache':False},**kwargs)


def settled(ai,entity,seconds=4):
    deadline=time.monotonic()+seconds
    while time.monotonic()<deadline:
        row=ai.generation(entity)
        if row['state'] in {'succeeded','failed','cancelled','unknown','interrupted'}:return row
        time.sleep(.01)
    raise AssertionError(row)


def test_wait_extension_is_idempotent_and_cancelled_attempt_cannot_restart(native_wire):
    ai,wire=native_wire
    with ai.request_lock:
        row=request(ai,queue_seconds=.1)
        operation={'action':'extend','operation_id':str(uuid4()),'seconds':60}
        extended=ai.queue_action(row['id'],operation)
        assert extended['queue_deadline_at']>=row['queue_deadline_at']+60
        assert ai.queue_action(row['id'],operation)['queue_deadline_at']==extended['queue_deadline_at']
        with pytest.raises(PythonFailure) as error:ai.queue_action(row['id'],{**operation,'seconds':120})
        assert error.value.code=='operation_conflict'
        time.sleep(.15)
        assert ai.generation(row['id'])['state']=='queued'
        assert ai.cancel(row['id'])['state']=='cancelling'
        assert ai.cancel(row['id'])['state']=='cancelling'
    final=settled(ai,row['id'])
    assert final['state']=='cancelled' and final['request_end_confirmed'] and not wire['requests']
    ai._generation(row['id'],state='generating',request_end_confirmed=False)
    assert ai.generation(row['id'])['state']=='cancelled'
    with pytest.raises(PythonFailure) as error:ai.queue_action(row['id'],{'action':'wait','operation_id':str(uuid4())})
    assert error.value.code=='queue_action_unavailable'


def test_cancel_during_prompt_preparation_waits_for_its_end_and_never_dispatches(native_wire):
    ai,wire=native_wire;entered=Event();release=Event()
    def prepare(_ai,value):
        entered.set();assert release.wait(3)
        return value['messages']
    row=request(ai,prepare_messages=prepare)
    try:
        assert entered.wait(2)
        active=ai.generation(row['id'])
        assert active['prepare_started'] and not active['preparation_end_confirmed'] and not active['native_dispatch_started']
        cancelled=ai.cancel(row['id'])
        assert cancelled['state']=='cancelling' and not cancelled['request_end_confirmed']
    finally:release.set()
    final=settled(ai,row['id'])
    assert final['state']=='cancelled' and final['request_end_confirmed'] and final['preparation_end_confirmed']
    assert not wire['requests'] and not ai.slots[0]['busy']


def test_loading_cancel_with_unproven_end_keeps_reservation(native_wire,monkeypatch):
    ai,wire=native_wire;resident=deepcopy(ai.loaded);ai.loaded=None;entered=Event()
    def load(value,**kwargs):
        ai.loaded={**resident,'state':'unknown'}
        ai._generation(kwargs['request_id'],prepare_started=True,preparation_end_confirmed=False)
        entered.set()
        assert ai.cancels[kwargs['request_id']].wait(3)
        raise ModelError('model_load_aborted')
    monkeypatch.setattr(ai,'load',load)
    row=request(ai)
    assert entered.wait(2)
    assert ai.cancel(row['id'])['state']=='cancelling'
    final=settled(ai,row['id'])
    assert final['state']=='unknown' and not final['request_end_confirmed'] and not final['native_dispatch_started']
    assert ai.reservation()['memory_bytes']==resident['memory_bytes'] and not wire['requests']
    ai.loaded=resident


def test_oldest_request_across_profiles_prevents_small_request_bypass(native_wire):
    ai,wire=native_wire;release=Event();waiting=Event()
    def guard():
        waiting.set()
        if not release.is_set():raise PythonFailure('resource_wait',409,'Waiting for controlled memory pressure.')
    first=request(ai,guard=guard)
    assert waiting.wait(2)
    other=ai.owner.runtime_for('qwen3.5-0.8b')
    other.loaded={**deepcopy(ai.loaded),'profile_id':other.bound_profile,
        'model_identity':loaded(other.profile(other.bound_profile),{'release':'wire-fixture','sha256':'b'*64},backend='CPU',placement='host')}
    other.slots=[{'busy':False,'namespace':None}];other.port=ai.port;other.headers=ai.headers;other.server=ai.server
    try:
        second=request(other)
        time.sleep(.2)
        assert not wire['requests']
        assert ai.generation(first['id'])['queue_position']==1
        assert other.generation(second['id'])['queue_position']==2
        release.set();ai._wake_resources()
        assert settled(ai,first['id'])['state']=='succeeded'
        assert settled(other,second['id'])['state']=='succeeded'
        assert len(wire['requests'])==2
    finally:
        release.set();ai._wake_resources()
        for runtime in (ai,other):
            for thread in tuple(runtime.threads.values()):thread.join(3)
        other.loaded=other.server=None;other.slots=[]


def test_runtime_revision_change_before_dispatch_preserves_request_and_never_substitutes(native_wire):
    ai,wire=native_wire
    with ai.request_lock:
        row=request(ai)
        ai.loaded['runtime_sha256']='c'*64
    final=settled(ai,row['id'])
    assert final['state']=='failed' and final['request_end_confirmed']
    assert final['error_code']=='model_runtime_changed' and not wire['requests']
    assert final['requested_configuration']['context_tokens']==4096


def test_pre_dispatch_failure_records_its_real_time_without_dispatching(native_wire):
    ai,wire=native_wire;before=time.time()
    def refuse():raise PythonFailure('personal_memory_limit',409,'Controlled memory limit.')
    row=request(ai,guard=refuse)
    final=settled(ai,row['id']);after=time.time()
    assert final['state']=='failed' and final['request_end_confirmed']
    assert final['error_code']=='personal_memory_limit' and not final['native_dispatch_started']
    assert before<=final['error_recorded_at']<=final['ended_at']<=after
    assert not wire['requests']


def test_recovery_does_not_release_prepare_only_from_native_dispatch_false(python_service):
    ai=python_service.service.local_ai;entity=str(uuid4())
    row={'id':entity,'state':'interrupted','request_end_confirmed':False,'native_dispatch_started':False,
        'prepare_started':True,'preparation_end_confirmed':False,'process_identity':{'pid':123,'started_at':1},
        'preparation_process_directory':'/owned/process-exact'}
    ai.generations[entity]=row;ai._generation(entity);ai._recovered_generations.add(entity)
    ai._recover_generation_ends()
    assert not ai.generation(entity)['request_end_confirmed']
    ai._recover_generation_ends({'pid':124,'started_at':1})
    assert not ai.generation(entity)['request_end_confirmed']
    ai._recover_generation_ends({'pid':123,'started_at':1},'/owned/process-exact')
    assert ai.generation(entity)['request_end_confirmed'] and ai.generation(entity)['preparation_end_confirmed']


def test_eviction_stops_after_sufficient_oldest_idle_set_and_keeps_busy_holder(python_service,monkeypatch):
    root=python_service.service.local_ai
    incoming=root.runtime_for('qwen3.6-35b-a3b')
    runtimes=[root.runtime_for(p) for p in ('qwen3.5-0.8b','qwen3.5-4b','qwen3-embedding-0.6b')]
    evicted=[];originals=[runtime._unload for runtime in runtimes]
    for index,(runtime,size) in enumerate(zip(runtimes,(2,3,3))):
        runtime.loaded={'state':'loaded','profile_id':runtime.bound_profile,'memory_bytes':size<<30,'threads':1,'last_used':index}
        runtime.slots=[{'busy':index==2,'namespace':None}]
        def unload(r=runtime):
            evicted.append(r.bound_profile);r.loaded=None;r.slots=[]
            return {'exit_confirmed':True}
        monkeypatch.setattr(runtime,'_unload',unload)
    monkeypatch.setattr(root,'resident_limit',lambda **_:8)
    try:
        incoming._make_room(6<<30,0,{'memory_cap_bytes':10<<30})
        assert evicted==[r.bound_profile for r in runtimes[:2]]
        assert runtimes[2].loaded and runtimes[2].slots[0]['busy']
        assert root.reservation()['memory_bytes']==3<<30
    finally:
        for runtime,original in zip(runtimes,originals):runtime.loaded=None;runtime.slots=[];monkeypatch.setattr(runtime,'_unload',original)


def test_unproven_idle_unload_stays_waitable_and_reserved(python_service,monkeypatch):
    root=python_service.service.local_ai;idle=root.runtime_for('qwen3.5-4b');incoming=root.runtime_for('qwen3.5-0.8b')
    idle.loaded={'state':'loaded','profile_id':idle.bound_profile,'memory_bytes':4<<30,'threads':1,'last_used':0}
    idle.slots=[{'busy':False,'namespace':None}]
    original=idle._unload
    monkeypatch.setattr(idle,'_unload',lambda:{'exit_confirmed':False})
    try:
        with pytest.raises(PythonFailure) as error:incoming._make_room(4<<30,0,{'memory_cap_bytes':6<<30})
        assert error.value.code=='resource_wait' and 'confirm END' in error.value.public_message
        assert root.reservation()['memory_bytes']==4<<30
    finally:idle.loaded=None;idle.slots=[];monkeypatch.setattr(idle,'_unload',original)


def test_existing_studio_queue_projection_orders_native_without_store_lock(native_wire):
    ai,wire=native_wire;tasks=ai.service.task_models
    task={'id':str(uuid4()),'profile_id':'whisper-base','state':'waiting_resources','created_at':time.time()-10,'hold':{},'end_confirmed':False}
    tasks._project_queue(task)
    try:
        row=request(ai)
        time.sleep(.15)
        assert not wire['requests'] and ai.generation(row['id'])['queue_position']==2
        tasks._project_queue({**task,'state':'running','hold':{'memory_bytes':1}})
        assert settled(ai,row['id'])['state']=='succeeded' and len(wire['requests'])==1
    finally:tasks._project_queue({**task,'state':'cancelled','end_confirmed':True})


def test_preparing_child_inherits_parent_queue_order_without_a_second_ticket(native_wire):
    ai,wire=native_wire;tasks=ai.service.task_models
    parent={'id':str(uuid4()),'profile_id':ai.bound_profile,'state':'running','created_at':time.time()-10,'hold':{'memory_bytes':128<<20}}
    tasks._project_queue(parent)
    assert not tasks._queue_projection  # Already admitted preparation can finish.
    with ai.request_lock:
        row=request(ai)
        ai._generation(row['id'],queue_order_at=parent['created_at'],resource_parent_id=parent['id'])
        later={'id':str(uuid4()),'profile_id':'whisper-base','state':'queued','created_at':time.time(),'hold':{}}
        tasks._project_queue(later)
        assert ai._queue_rows()[0]['id']==row['id']
        tasks._project_queue({**later,'state':'cancelled','end_confirmed':True})
    assert settled(ai,row['id'])['state']=='succeeded'


def test_inherited_scope_cancellation_fences_existing_queue_and_budget_cannot_expand(native_wire):
    from spl.personal.resource_scope import ResourceScope
    ai,wire=native_wire;cancel=Event()
    parent=ResourceScope('process-owner',(('memory_bytes',8<<30),),cancelled=(cancel.is_set,))
    child=parent.child('model-step',limits={'memory_bytes':16<<30})
    assert dict(child.limits)['memory_bytes']==8<<30 and child.snapshot()['parent_id']=='process-owner'
    with ai.request_lock:
        row=request(ai,resource_scope=child)
        assert row['resource_scope']['owner_id']=='model-step'
        cancel.set()
    final=settled(ai,row['id'])
    assert final['state']=='cancelled' and final['request_end_confirmed'] and not wire['requests']
    with pytest.raises(PythonFailure):child.guard({'memory_bytes':9<<30})


def test_child_cannot_wait_on_unconfirmed_parent_permit_or_enlarge_budget():
    from spl.personal.resource_scope import ResourceScope
    parent=ResourceScope('parent',(('processes',2),))
    with pytest.raises(PythonFailure) as error:
        parent.child('child',parent_hold={'processes':1},child_demand={'processes':1})
    assert error.value.code=='parent_resource_yield_required'
    child=parent.child('child',limits={'processes':4},parent_hold={'processes':1},child_demand={'processes':1},parent_end_confirmed=True)
    assert dict(child.limits)=={'processes':2}
    with pytest.raises(PythonFailure) as error:child.guard({'processes':3})
    assert error.value.code=='resource_scope_limit'


def test_two_contenders_publish_only_one_memory_commitment_atomically(python_service,monkeypatch):
    from spl.personal.personal_admission import check
    service=python_service.service;owner=service.local_ai
    resources=service.host.resources();resources['policy']['limits']['memory_cap_bytes']=4<<30
    resources['inventory']['readings']['available_memory']['value']=10<<30
    resources['inventory']['sampled_at']=time.time()
    monkeypatch.setattr(service.host,'resources',lambda:deepcopy(resources))
    runtimes=[owner.runtime_for(p) for p in ('qwen3.5-4b','qwen3.5-0.8b')]
    barrier=Barrier(2);results=[]
    def contender(runtime):
        barrier.wait(2)
        try:
            with service.local_python.lock:
                check(service,{'memory_bytes':3<<30,'processes':2,'cpu_millicores':1000})
                runtime.loaded={'state':'loading','profile_id':runtime.bound_profile,'memory_bytes':3<<30,'threads':1}
                results.append('admitted')
        except PythonFailure as error:results.append(error.code)
    threads=[Thread(target=contender,args=(runtime,)) for runtime in runtimes]
    try:
        for thread in threads:thread.start()
        for thread in threads:thread.join(3);assert not thread.is_alive()
        assert sorted(results)==['admitted','resource_wait']
        assert owner.reservation()['memory_bytes']==3<<30
    finally:
        for runtime in runtimes:runtime.loaded=None;runtime.slots=[]


def test_task_admission_cannot_bypass_an_earlier_native_request(python_service):
    from spl.personal.task_models import TaskModels
    service=python_service.service;owner=service.local_ai;actual=service.task_models
    entity=str(uuid4());earlier=str(uuid4())
    owner.generations[earlier]={'id':earlier,'profile_id':'qwen3.5-4b','state':'queued','created_at':time.time()-10,'request_end_confirmed':False}
    owner._generation(earlier)
    row={'id':entity,'profile_id':'whisper-base','state':'queued','created_at':time.time(),'hold':{}}
    actual._project_queue(row)
    task=object.__new__(TaskModels);task.owner=owner;task.service=service;task.lock=RLock();task.holds={}
    task._guard=lambda _:None;task._read=lambda _:row
    changes=[];task._update=lambda _,**value:changes.append(value)
    def stopped(_):raise PythonFailure('task_cancelled',409,'Controlled stop after one queue wait.')
    task.cancels={entity:SimpleNamespace(wait=stopped)}
    demand={'memory_bytes':128<<20,'cpu_millicores':0,'processes':0,'resident_auxiliary':True}
    try:
        with pytest.raises(PythonFailure) as error:task._admit(entity,demand)
        assert error.value.code=='task_cancelled' and not task.holds
        assert changes[-1]['state']=='waiting_resources' and 'earlier accepted' in changes[-1]['queue_reason']
        owner._generation(earlier,state='cancelled',request_end_confirmed=True)
        task.cancels[entity]=Event();task._admit(entity,demand)
        assert task.holds[entity]['memory_bytes']==128<<20 and changes[-1]['state']=='running'
    finally:
        actual._project_queue({**row,'state':'cancelled','end_confirmed':True})
        owner._generation(earlier,state='cancelled',request_end_confirmed=True)


def test_waiting_reload_does_not_hold_the_lock_needed_for_previous_request_end(native_wire,monkeypatch):
    ai,wire=native_wire;entered=Event();ended=Event()
    def waiting_load(*args,**kwargs):
        entered.set();raise PythonFailure('model_configuration_busy',409,'The previous request must confirm END.')
    monkeypatch.setattr(ai,'_load',waiting_load)
    row=request(ai,configuration={'context_tokens':8192,'run_on':'cpu','gpu_layers':0})
    assert entered.wait(2)
    def previous_end():
        with ai.request_lock:ended.set()
    thread=Thread(target=previous_end);thread.start()
    try:
        assert ended.wait(1),'A waiting reload kept the lock required by the active embedding END owner.'
        ai.cancel(row['id'])
        final=settled(ai,row['id'])
        assert final['state']=='cancelled' and final['request_end_confirmed'] and not wire['requests']
    finally:
        ai.cancel(row['id']);thread.join(3)


def test_unknown_geometry_has_typed_accepted_refusal_without_numeric_planning(native_wire,monkeypatch):
    ai,wire=native_wire;ai.loaded=None
    original=ai.profile
    monkeypatch.setattr(ai,'profile',lambda entity:{**original(entity),'compatibility_unknown':True})
    def no_plan(*args,**kwargs):pytest.fail('Unknown geometry must not enter numeric admission planning.')
    monkeypatch.setattr('spl.personal.chat_settings.runtime_plan',no_plan)
    row=request(ai)
    final=settled(ai,row['id'])
    assert final['state']=='failed' and final['error_code']=='model_estimate_unavailable'
    assert final['request_end_confirmed'] and not final['native_dispatch_started'] and not wire['requests']


def test_embedding_acceptance_inherits_actual_saved_parent_order(python_service):
    from .test_task_saved_results import saved
    service=python_service.service;owner=service.local_ai
    parent=saved(service,task='text.embed',profile_id='qwen3-embedding-0.6b',state='running',end_confirmed=False,
                 created_at=time.time()-100,queue_order_at=time.time()-200,hold={'memory_bytes':128<<20})
    runtime=owner.runtime_for(parent['profile_id'])
    with runtime.request_lock:
        row=owner.embed_async({'profile_id':parent['profile_id'],'texts':['A neutral note.']},resource_parent_id=parent['id'])
        assert row['resource_parent_id']==parent['id'] and row['queue_order_at']==parent['queue_order_at']
        owner.cancel(row['id'])
    final=settled(owner,row['id'])
    assert final['state']=='cancelled' and final['request_end_confirmed'] and not final['native_dispatch_started']
    service.task_models._update(parent['id'],state='cancelled',end_confirmed=True,hold={})
