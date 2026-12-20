"""Iteration 2: closed sampling options and safe per-conversation runtime changes."""
from types import SimpleNamespace
from copy import deepcopy
import pytest
from .test_local_python import python_service as python_service
from spl.personal.chat_settings import checked_settings,defaults,runtime_plan
from spl.personal.local_ai import completion_options
from spl.personal.generation_identity import resolved
from spl.personal.local_python.service import PythonFailure
from threading import Event,RLock

def test_sampling_reaches_the_native_options_without_silent_loss():
    value={'temperature':.2,'top_p':.9,'top_k':30,'min_p':.05,'repeat_penalty':1.1,'presence_penalty':.3,'frequency_penalty':.4,'seed':42,'stop':['END']}
    assert all(completion_options(value,[])[k]==v for k,v in value.items())

@pytest.mark.parametrize('bad',[{'temperature':float('nan')},{'top_k':1.2},{'min_p':2},{'seed':True},{'stop':['']},{'run_on':'surprise'},{'context_tokens':99999999}])
def test_settings_refuse_unsupported_or_unbounded_values(bad):
    with pytest.raises(PythonFailure):checked_settings(bad,{'context_tokens':32768},'local')

def test_defaults_are_bounded_and_publisher_recommendations_win():
    p={'context_tokens':32768,'recommended_sampling':{'temperature':.6,'top_p':.95}}
    s=defaults(p,'local')
    assert s['temperature']==.6 and s['max_tokens']>1024 and s['max_tokens']<s['context_tokens']
    assert s['run_on']=='auto'

def test_remote_subset_never_promises_llama_specific_controls():
    s=defaults({},'remote')
    assert not {'top_k','min_p','repeat_penalty','run_on','gpu_layers','thinking'}&s.keys()
    with pytest.raises(PythonFailure):checked_settings({'gpu_layers':2},{},'remote')

def test_runtime_plan_reuses_fit_and_warns_before_reloading_a_held_model():
    profile={'id':'fixture','bytes':2<<30,'kv_bytes_per_token':1024,'quantization':'Q4_K_M','layers':32,'context_tokens':32768}
    host={'memory':{'total_bytes':16<<30,'available_bytes':8<<30},'gpus':[]}
    ai=SimpleNamespace(profile=lambda _:profile,hardware_view=lambda:host,loaded={'profile_id':'fixture','context_tokens':4096,'backend':'CPU','load_seconds':2},slots=[{'busy':False}])
    ai.owner=SimpleNamespace(pinned=lambda _:True)
    limits={'model_slots':1,'gpu_device':-1,'memory_cap_bytes':8<<30,'os_reserve_bytes':2<<30}
    resources={'policy':{'limits':limits},'inventory':{'hardware':{'physical_memory_bytes':16<<30},'readings':{'available_memory':{'value':8<<30}}}}
    zero=lambda:{'memory_bytes':0,'cpu_millicores':0,'processes':0}
    service=SimpleNamespace(local_ai=SimpleNamespace(runtime_for=lambda _:ai,reservation=zero),
        local_python=SimpleNamespace(usage=zero),host=SimpleNamespace(policy=lambda:{'limits':limits},resources=lambda:resources))
    plan=runtime_plan(service,'fixture',{**defaults(profile,'local'),'context_tokens':8192})
    assert plan['requires_reload'] and plan['blocked'] and plan['memory_bytes']>profile['bytes']
    assert 'reloading' in plan['notice'] and 'Agent' in plan['reason']
    assert plan['memory_assessment']['limits']['Personal memory limit']==8<<30


def resident_preview(tmp_path,monkeypatch):
    from spl.personal.generation_identity import loaded
    from spl.personal.local_python.environment import write_json
    import spl.personal.runtime_recovery as recovery
    profile={'id':'fixture','revision':'one','bytes':2<<30,'kv_bytes_per_token':1024,'quantization':'Q4_K_M','layers':32,'context_tokens':32768,'files':[]}
    settings={**defaults(profile,'local'),'context_tokens':4096}
    config={key:settings[key] for key in ('context_tokens','run_on','gpu_layers')}
    runtime={'sha256':'a'*64,'release':'controlled'};identity={'pid':1234,'started_at':100}
    record={'profile_id':'fixture','state':'loaded','exit_confirmed':False,'context_tokens':4096,'configuration':config,
        'runtime_sha256':runtime['sha256'],'backend':'CPU','placement':'host','process_identity':identity,
        'process_directory':str(tmp_path),'model_identity':loaded(profile,runtime,backend='CPU',placement='host')}
    ai=SimpleNamespace(lock=RLock(),profile=lambda _:profile,hardware_view=lambda:{'memory':{'total_bytes':16<<30,'available_bytes':1<<30},'gpus':[]},
        loaded=record,server=SimpleNamespace(identity=deepcopy(identity),directory=tmp_path),slots=[{'busy':False}],
        _own_reservation=lambda:{'memory_bytes':3<<30,'cpu_millicores':0,'processes':2})
    ai.owner=SimpleNamespace(pinned=lambda _:False,models={'fixture':{'state':'ready','hash_verified':True,'placement':'host','runtime_sha256':runtime['sha256']}})
    limits={'model_slots':1,'gpu_device':-1,'memory_cap_bytes':8<<30,'os_reserve_bytes':2<<30}
    resources={'policy':{'limits':limits},'inventory':{'hardware':{'physical_memory_bytes':16<<30},'readings':{'available_memory':{'value':1<<30}}}}
    app=SimpleNamespace(local_ai=SimpleNamespace(runtime_for=lambda _:ai),host=SimpleNamespace(policy=lambda:{'limits':limits},resources=lambda:resources))
    write_json(tmp_path/'status.json',{'state':'running','exit_confirmed':False})
    write_json(tmp_path/'worker-identity.json',{'pid':1235,'started_at':100})
    monkeypatch.setattr(recovery,'process_state',lambda _: 'alive')
    monkeypatch.setattr(recovery,'matches_worker',lambda _:True)
    return app,ai,settings


def test_exact_live_resident_preview_does_not_request_a_second_copy_of_model_memory(tmp_path,monkeypatch):
    app,ai,settings=resident_preview(tmp_path,monkeypatch)
    plan=runtime_plan(app,'fixture',settings);memory=plan['memory_assessment']
    assert memory['classification']=='resident_reuse' and memory['runtime_reused']
    assert not memory['blocked'] and not memory['risk_required'] and memory['required_additional_bytes']==0
    assert memory['existing_reservation_bytes']==3<<30 and 'CPU, request slots' in memory['summary']
    assert plan['memory_demand']['memory_bytes']>memory['available_bytes']
    assert plan['memory_bytes']==plan['memory_demand']['memory_bytes'] and not plan['requires_reload']
    assert ai._own_reservation()['memory_bytes']==3<<30  # no credit, release or owner mutation


@pytest.mark.parametrize('fault',['loading','unknown','stopping','ended','profile','revision','config','runtime','backend','placement','slots','reservation','server_identity','process_dead','worker_unproven','status_ended','not_ready','engine_mismatch'])
def test_resident_preview_requires_exact_current_identity_and_positive_live_ownership(tmp_path,monkeypatch,fault):
    from spl.personal.local_python.environment import write_json
    import spl.personal.runtime_recovery as recovery
    app,ai,settings=resident_preview(tmp_path,monkeypatch)
    if fault in {'loading','unknown','stopping'}:ai.loaded['state']=fault
    elif fault=='ended':ai.loaded['exit_confirmed']=True
    elif fault=='profile':ai.loaded['profile_id']='other'
    elif fault=='revision':ai.loaded['model_identity']['profile_revision']='changed'
    elif fault=='config':ai.loaded['configuration']={**ai.loaded['configuration'],'context_tokens':8192}
    elif fault=='runtime':ai.loaded['runtime_sha256']='b'*64
    elif fault=='backend':ai.loaded['backend']='Metal'
    elif fault=='placement':ai.loaded['placement']='docker'
    elif fault=='slots':ai.slots.append({'busy':False})
    elif fault=='reservation':ai._own_reservation=lambda:{'memory_bytes':0}
    elif fault=='server_identity':ai.server.identity={**ai.server.identity,'started_at':101}
    elif fault=='process_dead':monkeypatch.setattr(recovery,'process_state',lambda _: 'absent')
    elif fault=='worker_unproven':monkeypatch.setattr(recovery,'matches_worker',lambda _:False)
    elif fault=='status_ended':write_json(tmp_path/'status.json',{'state':'succeeded','exit_confirmed':True})
    elif fault=='not_ready':ai.owner.models['fixture']['hash_verified']=False
    else:ai.loaded['model_identity']['engine']['runtime_sha256']='b'*64
    plan=runtime_plan(app,'fixture',settings)
    assert not plan['memory_assessment'].get('runtime_reused')
    assert plan['memory_assessment']['classification']=='transient' and plan['memory_assessment']['blocked']


def test_resident_preview_does_not_hide_a_new_hard_personal_memory_limit(tmp_path,monkeypatch):
    app,_,settings=resident_preview(tmp_path,monkeypatch)
    app.host.policy()['limits']['memory_cap_bytes']=1<<30
    memory=runtime_plan(app,'fixture',settings)['memory_assessment']
    assert memory['classification']=='hard_user_limit' and memory['hard_exceeded']==['Personal memory limit']
    assert memory['blocked'] and not memory.get('runtime_reused') and not memory['can_try']

def test_reusing_a_model_releases_the_pin_lock_before_reading_runtime(python_service,monkeypatch):
    python_service.service.placements.choose('llama.cpp',{'placement':'host','risk_tier':'A','engine_version':'b12722','confirmations':['host_not_isolated'],'scope':'engine'})
    ai=python_service.service.local_ai.runtime_for('qwen3.5-4b')
    config={'context_tokens':4096,'run_on':'auto','gpu_layers':-1}
    ai.loaded={'profile_id':'qwen3.5-4b','state':'loaded','context_tokens':4096,'configuration':config,
        'model_identity':resolved(ai.profile('qwen3.5-4b'))}
    def runtime():
        assert not ai.owner.pin_lock._is_owned(),'Runtime reads Store; holding pin_lock here inverts Agent maintenance lock order.'
        return {'reused':True}
    monkeypatch.setattr(ai,'runtime',runtime)
    try:assert ai._load({'profile_id':'qwen3.5-4b','configuration':config})=={'reused':True}
    finally:ai.loaded=None

@pytest.mark.parametrize('allowance', [122,123])
def test_preset_budget_reserves_tokenized_instructions_and_input_before_dispatch(python_service,monkeypatch,allowance):
    import spl.personal.local_ai as local_ai
    from spl.personal.validation import new_id
    s=python_service.service;monkeypatch.setattr(s.local_ai,'model',lambda _: {'state':'ready'});chat=s.chats.create({'backend':'local','model':'qwen3.5-4b','system_prompt':'Preserve all CSV rows.'});hooks={};generation={'id':new_id(),'profile_id':chat['model'],'state':'queued','text':'','request_end_confirmed':False}
    def accept(payload,**kwargs):
        hooks.update(kwargs);kwargs['on_accepted'](generation);return generation
    monkeypatch.setattr(s.local_ai,'chat',accept);monkeypatch.setattr(s.local_ai,'generation',lambda _:deepcopy(generation));monkeypatch.setattr(s.chats,'settings',lambda _: {'plan':{}})
    observed=[]
    def count(ai,payload):
        observed.append(payload['messages']);return 123
    monkeypatch.setattr(local_ai,'count_prompt',count)
    maximum=chat['settings']['max_tokens']
    s.chats.send(chat['id'],{'text':'α,1\r\nβ,2'},token_limit=maximum+allowance)
    payload={'messages':s.chats._messages(s.chats._read(chat['id'])),'tools':[]}
    runtime=SimpleNamespace(loaded={'context_tokens':4096},cancels={},guards={},stopping=Event())
    if allowance==122:
        with pytest.raises(PythonFailure) as error:hooks['prepare_messages'](runtime,payload)
        assert error.value.code=='preset_token_budget' and str(maximum+123) in error.value.public_message
    else:
        hooks['prepare_messages'](runtime,payload)
        assert s.chats._read(chat['id'])['messages'][-1]['token_reservation']==maximum+123
    assert observed[-1][0]['content']=='Preserve all CSV rows.' and observed[-1][-1]['content']=='α,1\r\nβ,2'
    generation.update(state='cancelled',request_end_confirmed=True);assert s.chats.get(chat['id'])['active'] is None


def test_configuration_conflict_waits_for_existing_work_under_the_original_finite_queue_budget(python_service,monkeypatch):
    s=python_service.service;ai=s.local_ai.runtime_for('qwen3.5-4b');attempts=[];reasons=[]
    def load(value,**kwargs):
        attempts.append(value)
        if len(attempts)<3:raise PythonFailure('model_configuration_busy',409,'Another chat is generating; its accepted context stays in force.')
        return {'reused':False,'context_tokens':8192}
    monkeypatch.setattr(ai,'_load',load)
    assert ai.load({'profile_id':'qwen3.5-4b'},queue_seconds=1,on_resource_wait=reasons.append)['context_tokens']==8192
    assert len(attempts)==3 and len(reasons)==1
    attempts.clear()
    def blocked(value,**kwargs):raise PythonFailure('model_configuration_busy',409,'Another chat is generating.')
    monkeypatch.setattr(ai,'_load',blocked)
    with pytest.raises(PythonFailure) as error:ai.load({'profile_id':'qwen3.5-4b'},queue_seconds=.1)
    assert error.value.code=='model_queue_timeout'
