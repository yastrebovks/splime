"""An Agent reviews its accepted wait without a replay or a broad trial flag."""
from copy import deepcopy
import time

import pytest

from spl.personal.generation_identity import resolved
from spl.personal.local_python.service import PythonFailure
from spl.personal.memory_admission import assessment, risk_key
from spl.personal.personal_admission import check
from spl.personal.validation import new_id
from .test_local_python import python_service as python_service
from .test_agents import publish,approve
from .test_memory_admission import service as memory_service,GIB


@pytest.fixture
def waiting_agent(python_service,monkeypatch):
    s=python_service.service;agents=s.agents;profile=s.local_ai.profile('qwen3.5-4b')
    placement=s.placements.choose('llama.cpp',{'placement':'host','risk_tier':'A','engine_version':'b12722','confirmations':['host_not_isolated'],'scope':'engine'})
    resources=memory_service(cap=64,available=50,total=64).host.resources()
    monkeypatch.setattr(s.host,'resources',lambda:resources)
    config={'context_tokens':8192,'run_on':'cpu','gpu_layers':0}
    demand={'profile_id':profile['id'],'profile_revision':profile['revision'],'runtime_sha256':'a'*64,'backend':'CPU','placement':'host',
        'configuration':{**config,'slots':1},'unified_memory':False,'memory_bytes':40*GIB,
        'memory_terms':{'weights_bytes':20*GIB,'uncertainty_bytes':4*GIB,'recurrent_bytes':None,'resident_bytes':20*GIB,'unknown_memory_terms':['recurrent_bytes']}}
    agent=approve(s,publish(s));row=agents._new_run(agents._pin(agent),'Synthetic review',caller={'kind':'owner'})
    row.update(queue_configuration=config,queue_model_identity=resolved(profile),queue_placement_id=placement['id'],
        active={'kind':'model_load','id':profile['id']},queue_deadline_at=time.time()+1800)
    agents._save(row)
    import spl.personal.chat_settings as settings
    monkeypatch.setattr(settings,'runtime_plan',lambda *a:{'memory_demand':deepcopy(demand),'memory_assessment':assessment(s,demand)})
    yield s,agents,row['id'],demand,resources
    agents._update(row['id'],state='cancelled',end_confirmed=True,active=None)


def review_value(agents,entity,action='try'):
    row=agents.status(entity)
    return {'action':action,'operation_id':new_id(),'review_digest':row['queue_review_digest'],**({'confirmations':['memory_pressure_risk']} if action=='try' else {})}


def test_unknown_estimate_with_ample_memory_needs_decision_not_automatic_wait(waiting_agent):
    s,agents,entity,demand,_=waiting_agent;row=agents.status(entity)
    assert row['memory_assessment']['reason_code']=='memory_estimate_unknown'
    assert row['memory_assessment']['available_bytes']>row['memory_assessment']['memory_bytes']
    assert row['queue_actions']==['extend','try'] and not row['starts_automatically']
    assert 'Starts automatically' not in row['queue_reason'] and 'Close other apps' not in row['queue_reason']
    assert not s.experience.read(risk_key(demand),{})


def test_exact_review_is_idempotent_retains_same_run_and_never_dispatches(waiting_agent):
    s,agents,entity,demand,_=waiting_agent;value=review_value(agents,entity);before=agents._read(entity)
    result=agents.queue_action(entity,value)
    assert result['id']==entity and result['state']=='queued' and not result['end_confirmed']
    assert s.experience.read(risk_key(demand),{})['accepted']
    assert result['starts_automatically'] and not result['memory_assessment']['risk_required']
    assert agents.queue_action(entity,value)['queue_review_operations']==result['queue_review_operations']
    after=agents._read(entity)
    for key in ('messages','usage','active','queue_configuration','agent_version_id','pinned'):assert after[key]==before[key]
    assert not s.local_ai.generations and entity not in agents.threads
    with pytest.raises(PythonFailure) as caught:
        agents.queue_action(entity,{**{k:v for k,v in value.items() if k!='confirmations'},'seconds':600,'action':'extend'})
    assert caught.value.code=='operation_conflict'


@pytest.mark.parametrize('change',['hard','shortage','stale','unknown_unbounded'])
def test_review_cannot_bypass_actual_limits_and_unbounded_unknown(waiting_agent,change):
    s,agents,entity,demand,resources=waiting_agent;value=review_value(agents,entity)
    if change=='hard':resources['policy']['limits']['memory_cap_bytes']=10*GIB
    if change=='shortage':resources['inventory']['readings']['available_memory']['value']=10*GIB
    if change=='stale':resources['inventory']['sampled_at']=time.time()-60
    if change=='unknown_unbounded':demand['memory_terms'].pop('resident_bytes')
    assert 'try' not in agents.status(entity)['queue_actions']
    with pytest.raises(PythonFailure):agents.queue_action(entity,value)
    assert not s.experience.read(risk_key(demand),{})


@pytest.mark.parametrize('change',['model','runtime','configuration','placement','cancel','terminal'])
def test_review_refuses_changed_model_context_runtime_or_authority(waiting_agent,monkeypatch,change):
    s,agents,entity,demand,_=waiting_agent;value=review_value(agents,entity)
    if change=='model':
        profile=s.local_ai.profile(demand['profile_id']);profile['revision']='different'
        monkeypatch.setattr(s.local_ai,'profile',lambda _:deepcopy(profile))
    if change=='runtime':demand['runtime_sha256']='b'*64
    if change=='configuration':demand['configuration']['context_tokens']=4096
    if change=='placement':s.placements.revoke(agents._read(entity)['queue_placement_id'])
    if change=='cancel':agents._update(entity,state='cancelling')
    if change=='terminal':agents._update(entity,state='cancelled',end_confirmed=True)
    with pytest.raises(PythonFailure):agents.queue_action(entity,value)
    assert not s.experience.read(risk_key(demand),{})


def test_extension_changes_only_this_wait_and_is_idempotent(waiting_agent):
    _,agents,entity,_,_=waiting_agent;before=agents._read(entity)
    value={**review_value(agents,entity,'extend'),'seconds':600}
    row=agents.queue_action(entity,value)
    assert row['wait_timeouts']['queue_seconds']==before['wait_timeouts']['queue_seconds']+600
    assert row['queue_deadline_at']==before['timing']['period_started_at']+row['wait_timeouts']['queue_seconds']
    assert agents.queue_action(entity,value)['queue_deadline_at']==row['queue_deadline_at']


def test_structured_unknown_refusal_keeps_its_reason_in_shared_admission():
    s=memory_service(cap=64,available=50,total=64)
    with pytest.raises(PythonFailure) as caught:
        check(s,{'profile_id':'synthetic','memory_bytes':40*GIB,'memory_terms':{'recurrent_bytes':None,'resident_bytes':40*GIB}})
    error=caught.value
    assert error.details['reason_code']=='memory_estimate_unknown'
    assert error.public_message==error.details['message']
    assert 'Starts automatically' not in error.public_message and 'Other model' not in error.public_message


def test_native_wait_keeps_same_generation_and_does_not_set_a_broad_trial_flag(waiting_agent,monkeypatch):
    s,agents,entity,demand,_=waiting_agent;calls=[]
    generation={'id':new_id(),'state':'queued','request_end_confirmed':False,'native_dispatch_started':False,
        'memory_demand':deepcopy(demand)}
    agents._update(entity,active={'kind':'model','id':generation['id']})
    monkeypatch.setattr(s.local_ai,'generation',lambda _:deepcopy(generation))
    monkeypatch.setattr(s.local_ai,'queue_action',lambda id,value:calls.append((id,deepcopy(value))))
    value=review_value(agents,entity)
    generation['memory_demand']['runtime_sha256']='b'*64
    with pytest.raises(PythonFailure):agents.queue_action(entity,value)
    assert not calls and not s.experience.read(risk_key(demand),{})
    generation['memory_demand']=deepcopy(demand)
    agents.queue_action(entity,value)
    assert calls==[(generation['id'],{'action':'wait','operation_id':value['operation_id']})]


@pytest.mark.asyncio
async def test_review_http_requires_owner_origin_csrf_and_closed_schema(waiting_agent):
    from .test_stage2_b6_http import application
    from .test_local_control import login
    s,agents,entity,demand,_=waiting_agent;app,auth=application(s);client,headers=await login(app,auth)
    path='/personal/v1/agents/runs/'+entity+'/queue';value=review_value(agents,entity)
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


@pytest.mark.parametrize('cancel',[False,True])
def test_same_preload_wait_is_reviewable_without_creating_a_second_request(waiting_agent,monkeypatch,cancel):
    from threading import Event,Thread
    from spl.personal.memory_admission import preflight
    from spl.personal.model_catalog import ModelError
    s,agents,entity,demand,_=waiting_agent;entered=Event();loads=[];out=[]
    runtime=s.local_ai.runtime_for(demand['profile_id'])
    def load(value,**kwargs):
        loads.append(deepcopy(value));until=time.monotonic()+4
        while True:
            if kwargs['aborted']():raise ModelError('model_load_aborted')
            try:preflight(s,demand)
            except PythonFailure as error:
                if error.code!='resource_wait':raise
                kwargs['on_resource_wait'](error.public_message);entered.set()
                assert time.monotonic()<until
                time.sleep(.01)
            else:raise PythonFailure('controlled_after_review',409,'The existing preload passed its memory review.')
    monkeypatch.setattr(runtime,'load',load)
    def worker():
        try:agents._model(entity)
        except (PythonFailure,ModelError) as error:out.append(error)
    thread=Thread(target=worker);thread.start()
    try:
        assert entered.wait(2) and not s.local_ai.generations
        if cancel:agents._update(entity,state='cancelling')
        else:agents.queue_action(entity,review_value(agents,entity))
        thread.join(3);assert not thread.is_alive()
        assert len(loads)==1 and len(out)==1
        assert out[0].code==('model_load_aborted' if cancel else 'controlled_after_review')
        assert bool(s.experience.read(risk_key(demand),{}).get('accepted')) is (not cancel)
        assert not s.local_ai.generations and agents._read(entity)['usage']['steps']==0
    finally:
        agents._update(entity,state='cancelling');thread.join(3)
