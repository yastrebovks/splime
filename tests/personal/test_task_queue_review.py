"""Studio's exact memory review continues its accepted task without replay."""
from copy import deepcopy
from threading import Event
import time

import pytest

from spl.personal.database import encode
from spl.personal.generation_identity import resolved
from spl.personal.local_python.service import PythonFailure
from spl.personal.memory_admission import assessment, risk_key
from spl.personal.validation import new_id
from .test_local_python import python_service as python_service
from .test_memory_admission import service as memory_service, GIB


@pytest.fixture
def waiting_task(python_service,monkeypatch):
    s=python_service.service;tasks=s.task_models;profile=s.local_ai.profile('qwen3.5-4b')
    placement=s.placements.choose('llama.cpp',{'placement':'host','risk_tier':'A','engine_version':'b12722','confirmations':['host_not_isolated'],'scope':'engine'})
    resources=memory_service(cap=64,available=50,total=64).host.resources()
    monkeypatch.setattr(s.host,'resources',lambda:resources)
    config={'context_tokens':8192,'run_on':'cpu','gpu_layers':0}
    demand={'profile_id':profile['id'],'profile_revision':profile['revision'],'runtime_sha256':'a'*64,'backend':'CPU','placement':'host',
            'configuration':{**config,'slots':1},'unified_memory':False,'memory_bytes':40*GIB,
            'memory_terms':{'weights_bytes':20*GIB,'uncertainty_bytes':4*GIB,'recurrent_bytes':None,'resident_bytes':20*GIB,'unknown_memory_terms':['recurrent_bytes']}}
    entity=new_id();row={'id':entity,'operation_id':new_id(),'request_digest':'fixture','profile_id':profile['id'],'profile_revision':profile['revision'],
        'profile_title':profile['title'],'task':'vision.describe','engine':'llama.cpp','placement':'host','placement_id':placement['id'],
        'state':'waiting_resources','end_confirmed':False,'exit_confirmed':False,'dispatched':True,'input':{'images':[]},'input_media':[],
        'accepted_configuration':config,'accepted_model_identity':resolved(profile),'queue_stage':'model_admission',
        'created_at':time.time(),'queue_deadline_at':time.time()+1800,'memory_demand':demand,'memory_assessment':assessment(s,demand),'usage':{}}
    with s.store.transaction() as conn:conn.execute('INSERT INTO task_model_runs VALUES(?,?,?)',(entity,row['operation_id'],encode(row)))
    tasks.cancels[entity]=Event()
    import spl.personal.chat_settings as settings
    monkeypatch.setattr(settings,'runtime_plan',lambda *a:{'memory_demand':deepcopy(demand),'memory_assessment':assessment(s,demand)})
    yield s,tasks,entity,demand,resources
    tasks._update(entity,state='cancelled',end_confirmed=True,exit_confirmed=True)
    tasks.holds.pop(entity,None)  # Synthetic unknown-END hold has no process.


def review_value(tasks,entity,action='try'):
    row=tasks.status(entity)
    return {'action':action,'operation_id':new_id(),'review_digest':row['queue_review_digest'],**({'confirmations':['memory_pressure_risk']} if action=='try' else {})}


def test_unknown_memory_with_free_capacity_exposes_review_without_self_ownership(waiting_task):
    s,tasks,entity,demand,_=waiting_task
    row=tasks.status(entity)
    assert row['memory_assessment']['reason_code']=='memory_estimate_unknown'
    assert row['memory_assessment']['available_bytes']>row['memory_assessment']['planned_reservation_bytes']
    assert row['queue_actions']==['extend','wait','try']
    assert row['queue_stage']=='model_admission' and row['native_dispatch_started'] is False
    assert row['queue_review_digest'] and 'Starts automatically' not in row['queue_reason']
    assert not s.experience.read(risk_key(demand),{})


def test_review_is_explicit_exact_idempotent_and_keeps_same_task(waiting_task):
    s,tasks,entity,demand,_=waiting_task;value=review_value(tasks,entity)
    before=tasks._read(entity);result=tasks.queue_action(entity,value)
    assert result['id']==entity and not result['end_confirmed']
    assert s.experience.read(risk_key(demand),{})['accepted']
    assert tasks.queue_action(entity,value)['queue_review_operations']==result['queue_review_operations']
    after=tasks._read(entity)
    for key in ('input','input_media','profile_id','accepted_configuration','accepted_model_identity','operation_id'):
        assert after[key]==before[key]
    with pytest.raises(PythonFailure) as caught:tasks.queue_action(entity,{k:('wait' if k=='action' else v) for k,v in value.items() if k!='confirmations'})
    assert caught.value.code=='operation_conflict'


@pytest.mark.parametrize('change',['hard','shortage','stale','unknown_unbounded'])
def test_review_cannot_bypass_limits_current_reading_or_unbounded_unknown(waiting_task,change):
    s,tasks,entity,demand,resources=waiting_task;value=review_value(tasks,entity)
    if change=='hard':resources['policy']['limits']['memory_cap_bytes']=10*GIB
    if change=='shortage':resources['inventory']['readings']['available_memory']['value']=10*GIB
    if change=='stale':resources['inventory']['sampled_at']=time.time()-60
    if change=='unknown_unbounded':
        demand['memory_terms'].pop('resident_bytes');tasks._update(entity,memory_demand=deepcopy(demand))
    assert 'try' not in tasks.status(entity)['queue_actions']
    with pytest.raises(PythonFailure):tasks.queue_action(entity,value)
    assert not s.experience.read(risk_key(demand),{})


@pytest.mark.parametrize('change',['model','runtime','configuration','placement','cancel','terminal'])
def test_review_refuses_changed_scope_and_never_restarts(waiting_task,monkeypatch,change):
    s,tasks,entity,demand,_=waiting_task;value=review_value(tasks,entity)
    if change=='model':
        profile=s.local_ai.profile(demand['profile_id']);profile['revision']='different'
        monkeypatch.setattr(s.local_ai,'profile',lambda _:deepcopy(profile))
    if change=='runtime':demand['runtime_sha256']='b'*64
    if change=='configuration':demand['configuration']['context_tokens']=4096
    if change=='placement':s.placements.revoke(tasks._read(entity)['placement_id'])
    if change=='cancel':tasks.cancels[entity].set();tasks._update(entity,state='cancelling')
    if change=='terminal':tasks._update(entity,state='cancelled',end_confirmed=True)
    with pytest.raises(PythonFailure):tasks.queue_action(entity,value)
    assert not s.experience.read(risk_key(demand),{})


def test_extension_uses_existing_deadline_once_and_historical_task_gets_no_review(waiting_task):
    _,tasks,entity,_,_=waiting_task;before=tasks._read(entity)['queue_deadline_at']
    value={**review_value(tasks,entity,'extend'),'seconds':600}
    assert tasks.queue_action(entity,value)['queue_deadline_at']==before+600
    assert tasks.queue_action(entity,value)['queue_deadline_at']==before+600
    tasks._update(entity,accepted_configuration=None)
    historical=tasks.status(entity)
    assert historical['queue_actions']==[]
    assert historical['queue_review_unavailable_reason'] and historical['queue_stage']=='model_admission'
    assert not historical['native_dispatch_started'] and historical['media_preparation_end_confirmed']
    assert not historical['starts_automatically'] and 'Starts automatically' not in historical['queue_reason']


@pytest.mark.parametrize('cancel',[False,True])
def test_same_preload_continues_after_explicit_review_or_cancels_without_dispatch(waiting_task,monkeypatch,cancel):
    from threading import Thread
    import spl.personal.local_ai as local_ai
    from spl.personal.memory_admission import preflight
    s,tasks,entity,demand,_=waiting_task;entered=Event();out=[];dispatched=[];loads=[]
    tasks._update(entity,name='Describe image',options={'max_tokens':32},limits={})
    runtime=s.local_ai.runtime_for(demand['profile_id'])
    def load(value,**kwargs):
        loads.append(deepcopy(value))
        until=time.monotonic()+4
        while True:
            kwargs['guard']()
            try:preflight(s,demand)
            except PythonFailure as error:
                if error.code!='resource_wait':raise
                kwargs['on_resource_wait'](error.public_message);entered.set()
                assert time.monotonic()<until
                tasks.cancels[entity].wait(.01)
            else:return
    generation={'id':new_id(),'state':'succeeded','text':'Reviewed scene.','request_end_confirmed':True,'native_dispatch_started':True,'usage_confirmed':True,'input_tokens':1,'output_tokens':2}
    def chat(value,**kwargs):
        dispatched.append(deepcopy(value));kwargs['on_accepted'](generation);return deepcopy(generation)
    monkeypatch.setattr(runtime,'load',load);monkeypatch.setattr(s.local_ai,'chat',chat)
    monkeypatch.setattr(local_ai,'count_prompt',lambda *a:1)
    def worker():
        try:out.append(tasks._vision(entity,tasks._read(entity),[],'Describe a scene.'))
        except PythonFailure as error:out.append(error)
    thread=Thread(target=worker);thread.start()
    try:
        assert entered.wait(2) and not dispatched
        if cancel:tasks.cancels[entity].set()
        else:tasks.queue_action(entity,review_value(tasks,entity))
        thread.join(3);assert not thread.is_alive()
        assert len(loads)==1
        if cancel:
            assert len(out)==1 and out[0].code=='task_cancelled' and not dispatched
            assert not s.experience.read(risk_key(demand),{})
        else:
            assert out==[{'text':'Reviewed scene.'}] and len(dispatched)==1
            assert dispatched[0]['session_id']=='studio:'+entity
            assert tasks._read(entity)['generation_id']==generation['id']
    finally:
        tasks.cancels[entity].set();thread.join(3)


def test_native_wait_uses_same_generation_and_refuses_changed_demand_before_consent(waiting_task,monkeypatch):
    s,tasks,entity,demand,_=waiting_task;generation={'id':new_id(),'state':'queued','request_end_confirmed':False,
        'native_dispatch_started':False,'memory_demand':deepcopy(demand),'queue_deadline_at':time.time()+1800}
    tasks._update(entity,generation_id=generation['id']);calls=[]
    monkeypatch.setattr(s.local_ai,'generation',lambda _:deepcopy(generation))
    monkeypatch.setattr(s.local_ai,'queue_action',lambda id,value:calls.append((id,deepcopy(value))))
    value=review_value(tasks,entity)
    generation['memory_demand']['runtime_sha256']='b'*64
    with pytest.raises(PythonFailure):tasks.queue_action(entity,value)
    assert not s.experience.read(risk_key(demand),{}) and not calls
    generation['memory_demand']=deepcopy(demand)
    tasks.queue_action(entity,value)
    assert calls==[(generation['id'],{'action':'wait','operation_id':value['operation_id']})]
    assert s.experience.read(risk_key(demand),{})['accepted']


@pytest.mark.asyncio
async def test_review_http_keeps_owner_origin_csrf_and_closed_schema(waiting_task):
    from .test_stage2_b6_http import application
    from .test_local_control import login
    s,tasks,entity,demand,_=waiting_task;app,auth=application(s);client,headers=await login(app,auth)
    path='/personal/v1/task-models/'+entity+'/queue';value=review_value(tasks,entity)
    response=await app.test_client().post(path,headers={'Host':headers['Host']},json=value)
    assert response.status_code in {401,403}
    for supplied in ({**headers,'Origin':'https://outside.invalid'},{k:v for k,v in headers.items() if k!='X-CSRF-Token'}):
        response=await client.post(path,headers=supplied,json=value)
        assert response.status_code==403
    assert not s.experience.read(risk_key(demand),{})
    for invalid in ({**value,'confirmations':[]},{**value,'profile':'different'},{**value,'operation_id':'invalid'},{**value,'seconds':60}):
        response=await client.post(path,headers=headers,json=invalid)
        assert response.status_code in {400,403,422}
    response=await client.post(path,headers=headers,json=value)
    assert response.status_code==200 and (await response.get_json())['data']['id']==entity
    assert s.experience.read(risk_key(demand),{})['accepted']


def test_review_digest_survives_fresh_measurements_but_changes_with_current_runtime(waiting_task):
    _,tasks,entity,demand,resources=waiting_task
    before=tasks.status(entity)['queue_review_digest']
    resources['inventory']['sampled_at']=time.time()
    resources['inventory']['readings']['available_memory']['value']+=GIB
    assert tasks.status(entity)['queue_review_digest']==before
    demand['runtime_sha256']='c'*64
    assert tasks.status(entity)['queue_review_digest']!=before


def test_run_freezes_selected_configuration_before_wait_and_keeps_it_when_resident_changes(waiting_task,monkeypatch):
    from .test_chat_files import upload,png
    s,tasks,_,_,_=waiting_task
    obj=upload(s.media,png(),'accepted-scene.png',('owner',s.store.owner_id))
    runtime=s.local_ai.runtime_for('qwen3.5-4b');original=runtime.loaded
    config={'context_tokens':4096,'run_on':'cpu','gpu_layers':0}
    runtime.loaded={'context_tokens':4096,'configuration':deepcopy(config)}
    monkeypatch.setattr(tasks,'_run',lambda *a:None)
    monkeypatch.setattr(s.local_ai,'model',lambda _:{'state':'ready','hash_verified':True,'placement':'host'})
    try:
        request={'task':'vision.describe','profile':'qwen3.5-4b','input':{'images':[obj['media_ref']],'prompt':'Describe this image.'},'options':{'max_tokens':32},'operation_id':new_id()}
        row=tasks.run(request)
        assert row['accepted_configuration']==config
        assert row['accepted_model_identity']==resolved(s.local_ai.profile('qwen3.5-4b'))
        runtime.loaded={'context_tokens':8192,'configuration':{'context_tokens':8192,'run_on':'gpu','gpu_layers':-1}}
        assert tasks._configuration(tasks.status(row['id']))==config
        assert tasks.run(request)['id']==row['id']
        tasks._update(row['id'],state='cancelled',end_confirmed=True)
    finally:runtime.loaded=original


def test_next_page_preload_clears_only_previous_completed_generation(waiting_task,monkeypatch):
    s,tasks,entity,demand,_=waiting_task
    tasks._update(entity,name='Read document',options={'max_tokens':32},generation_id='completed-page-request')
    runtime=s.local_ai.runtime_for(demand['profile_id'])
    def load(value,**kwargs):
        assert tasks._read(entity)['generation_id'] is None
        kwargs['on_resource_wait']('Waiting for memory.')
        assert 'try' in tasks.status(entity)['queue_actions']
        raise PythonFailure('controlled_before_dispatch',409,'Controlled stop before the next page request.')
    monkeypatch.setattr(runtime,'load',load)
    monkeypatch.setattr(s.local_ai,'generation',lambda _:pytest.fail('The completed prior page was read as the next page controller'))
    with pytest.raises(PythonFailure) as caught:tasks._vision(entity,tasks._read(entity),[],'Read the next page.')
    assert caught.value.code=='controlled_before_dispatch'


@pytest.mark.parametrize('cancel,code,expected',[(True,'model_load_aborted','cancelled'),(False,'model_load_aborted','failed'),(True,'system_out_of_memory','failed'),(True,'task_end_unknown','unknown')])
def test_run_cancelled_preload_preserves_real_failure_and_unknown_end(waiting_task,monkeypatch,cancel,code,expected):
    from spl.personal.model_catalog import ModelError
    s,tasks,entity,demand,_=waiting_task
    tasks._update(entity,name='Describe image',input={'images':[],'prompt':'Describe scene.'},options={},timings={})
    monkeypatch.setattr(s.local_ai,'model',lambda _:{'state':'ready','hash_verified':True,'placement':'host'})
    monkeypatch.setattr(s.local_ai,'hardware_view',lambda:{'gpus':[]})
    monkeypatch.setattr(tasks,'_admit',lambda *a:None)
    def stop(*a):
        if cancel:tasks.cancels[entity].set();tasks._update(entity,state='cancelling')
        if code=='model_load_aborted':raise ModelError(code)
        raise PythonFailure(code,409,'Controlled actual failure.')
    monkeypatch.setattr(tasks,'_vision',stop)
    tasks._run(entity,None)
    final=tasks._read(entity)
    assert final['state']==expected
    assert final['end_confirmed']==(code!='task_end_unknown')
    assert final['exit_confirmed']==(code!='task_end_unknown')
    assert final['error_code']==('task_cancelled' if expected=='cancelled' else code)
    if code=='task_end_unknown':assert tasks.holds[entity]['memory_bytes']==128<<20
    else:assert entity not in tasks.holds


def test_exact_resident_reuse_needs_no_new_memory_warning(waiting_task,monkeypatch):
    import spl.personal.chat_settings as settings
    s,tasks,entity,demand,_=waiting_task
    memory={**assessment(s,demand),'blocked':False,'risk_required':False,'can_try':False,'waitable':False,
        'runtime_reused':True,'classification':'resident_reuse','required_additional_bytes':0}
    monkeypatch.setattr(settings,'runtime_plan',lambda *a:{'memory_demand':deepcopy(demand),'memory_assessment':deepcopy(memory)})
    row=tasks.status(entity)
    assert row['memory_assessment']['runtime_reused'] and row['memory_assessment']['required_additional_bytes']==0
    assert row['queue_actions']==['extend']


def test_unavailable_current_runtime_keeps_saved_task_readable_without_review(waiting_task,monkeypatch):
    import spl.personal.chat_settings as settings
    _,tasks,entity,_,_=waiting_task
    def unavailable(*a):raise PythonFailure('gpu_unavailable',409,'The accepted runtime needs repair.')
    monkeypatch.setattr(settings,'runtime_plan',unavailable)
    row=tasks.status(entity)
    assert row['queue_actions']==[] and row['queue_review_unavailable_reason']=='The accepted runtime needs repair.'
    assert not row['end_confirmed']


def test_restarted_task_has_no_live_queue_controller_and_cannot_replay(waiting_task):
    _,tasks,entity,_,_=waiting_task;value=review_value(tasks,entity)
    tasks.cancels.pop(entity)
    with pytest.raises(PythonFailure) as caught:tasks.queue_action(entity,value)
    assert caught.value.code=='queue_action_unavailable'
