"""Memory evidence, recoverable waits, exact risk decisions, and pressure."""
from copy import deepcopy
from threading import RLock
from types import SimpleNamespace
import time

import pytest

from spl.personal.local_python.service import PythonFailure
from spl.personal.memory_admission import assessment,preflight,accept_risk,gb
from spl.personal.personal_admission import check
from .test_local_python import python_service as python_service

GIB=1<<30


def test_assessment_proposes_a_budget_without_claiming_a_live_reservation():
    info=assessment(service(),{'memory_bytes':4*GIB})
    assert info['planned_reservation_bytes']==4*GIB
    assert info['reservation_confirmed'] is False
    assert 'estimated reservation' in info['message']


def service(*,cap=24,available=26,total=32,owned=0,vm=16):
    resources={'policy':{'revision':1,'limits':{'memory_cap_bytes':cap*GIB,
        'os_reserve_bytes':2*GIB,'cpu_millicores':8000,'processes':64,'disk_reserve_bytes':0}},
        'usage':{'committed_memory_bytes':0,'cpu_millicores':0,'processes':0},
        'inventory':{'sampled_at':time.time(),'max_age_seconds':5,'hardware':{'physical_memory_bytes':total*GIB},
            'readings':{'available_memory':{'value':available*GIB},'disk_free':{'value':100*GIB}}}}
    zero=lambda:{'memory_bytes':0,'cpu_millicores':0,'processes':0}
    resident=SimpleNamespace(loaded={'profile_id':'Other model','vram_bytes':0,'gpu_plan':{}},slots=[])
    owner=SimpleNamespace(reservation=lambda:{**zero(),'memory_bytes':owned*GIB},_members=lambda:[resident] if owned else [],
        _queue_reason=lambda resource:'Waiting for '+resource+'. Used by Other model. Unload in Resources.')
    decisions={}
    experience=SimpleNamespace(read=lambda key,default:deepcopy(decisions.get(key,default)),write=lambda key,value:decisions.update({key:deepcopy(value)}))
    return SimpleNamespace(host=SimpleNamespace(resources=lambda:resources),local_python=SimpleNamespace(usage=zero),
        local_ai=owner,native_models=None,task_models=None,placements=SimpleNamespace(docker=lambda:{'memory_bytes':vm*GIB}),experience=experience)


@pytest.mark.parametrize('which,kwargs,demand',[
    ('Personal memory limit',{'cap':8},{'memory_bytes':12*GIB}),
    ('physical memory after the OS reserve',{'cap':64},{'memory_bytes':31*GIB,'physical_minimum_bytes':31*GIB,'physical_minimum_verified':True}),
    ('Docker VM memory',{'vm':4},{'memory_bytes':5*GIB,'docker_memory_bytes':5*GIB})])
def test_impossible_demand_refuses_immediately_with_numbers_breakdown_and_actions(which,kwargs,demand):
    demand={**demand,'profile_id':'big','memory_terms':{'weights_bytes':16*GIB,'kv_bytes':2*GIB,'workspace_bytes':GIB,'uncertainty_bytes':4*GIB}}
    with pytest.raises(PythonFailure) as caught:preflight(service(**kwargs),demand)
    error=caught.value
    assert error.code=='model_exceeds_memory_limit'
    assert which in error.public_message and 'weights:' in error.public_message
    assert error.details['memory_terms']==demand['memory_terms'] and 'Reduce context' in error.details['actions']
    assert not error.details['waitable'] and not error.details['risk_required']


def test_in_budget_request_waits_for_named_occupant_then_can_start_after_release():
    app=service(cap=24,available=10,owned=12)
    demand={'memory_bytes':14*GIB,'cpu_millicores':1000,'processes':2}
    with pytest.raises(PythonFailure) as caught:check(app,demand)
    assert caught.value.code=='resource_wait' and 'Other model' in caught.value.public_message
    assert 'GB' in caught.value.public_message and 'Unload' in caught.value.public_message
    app.host.resources()['inventory']['readings']['available_memory']['value']=22*GIB
    app.local_ai.reservation=lambda:{'memory_bytes':0,'cpu_millicores':0,'processes':0}
    assert check(app,demand)['demand']==demand


def test_docker_capacity_shortfall_refuses_but_other_work_still_queues():
    app=service(vm=4);demand={'memory_bytes':5*GIB,'docker_memory_bytes':5*GIB}
    with pytest.raises(PythonFailure) as caught:check(app,demand)
    assert caught.value.code=='model_exceeds_memory_limit' and 'Docker VM memory' in caught.value.details['hard_exceeded']
    held=SimpleNamespace(loaded={'docker_memory_bytes':2*GIB},slots=[])
    app.local_ai._members=lambda:[held];demand={'memory_bytes':2*GIB,'docker_memory_bytes':2*GIB}
    with pytest.raises(PythonFailure) as caught:check(app,demand)
    assert caught.value.code=='resource_wait'
    app.local_ai._members=lambda:[]
    assert check(app,demand)['demand']==demand


def test_explicit_risk_decision_only_overrides_sustainable_estimate():
    app=service(available=21);demand={'profile_id':'big','configuration':{'run_on':'cpu'},'memory_bytes':23*GIB,'memory_terms':{'uncertainty_bytes':4*GIB}}
    with pytest.raises(PythonFailure):accept_risk(app,demand,[])
    accepted=accept_risk(app,demand,['memory_pressure_risk'])
    assert accepted['risk_accepted'] and not accepted['blocked']
    assert preflight(app,demand)['risk_accepted']
    with pytest.raises(PythonFailure):preflight(app,{**demand,'configuration':{'run_on':'gpu'}})
    app.host.resources()['policy']['limits']['memory_cap_bytes']=20*GIB
    with pytest.raises(PythonFailure) as caught:preflight(app,demand)
    assert caught.value.details['hard_exceeded']==['Personal memory limit']


def test_function_demand_uses_the_same_fail_fast_sum():
    with pytest.raises(PythonFailure) as caught:check(service(cap=1),{'resident_bytes':GIB,'scratch_bytes':GIB})
    assert caught.value.code=='model_exceeds_memory_limit'


def test_cpu_backend_refresh_never_opens_cuda_artifacts(monkeypatch):
    from spl.personal.local_ai import LocalAI
    owner=object.__new__(LocalAI);owner.lock=RLock();owner.snapshot={'runtime':{'backend':'CPU'}}
    owner.official_cuda=SimpleNamespace(selection={'backend':'auto'},rejected=lambda _:[],state={'end_confirmed':True},
        installed=lambda *a,**k:pytest.fail('CPU accessed CUDA artifacts'))
    owner.service=SimpleNamespace(host=SimpleNamespace(policy=lambda:{'limits':{'gpu_use':'off'}}))
    monkeypatch.setattr('spl.personal.gpu_runtime.runtime_choice',lambda *a,**k:({'backend':'CPU'},'CPU selected'))
    owner.refresh_backend({},verify_cuda=True)
    assert owner.snapshot['runtime']['backend']=='CPU'


def test_linux_pressure_is_sustained_or_immediately_low_available_memory():
    from spl.personal.linux_memory import MemoryPressure
    clock=[0.];sample={'total':32*GIB,'available':8*GIB,'some':25,'full':12}
    pressure=MemoryPressure(sample=lambda:sample,clock=lambda:clock[0])
    assert not pressure.stop_requested()
    clock[0]=1;assert not pressure.stop_requested()
    clock[0]=2.1
    with pytest.raises(PythonFailure) as caught:pressure.check()
    assert caught.value.code=='system_memory_pressure' and 'Use GPU' in caught.value.public_message
    clock[0]=3;sample.update(some=0,full=0)
    assert not pressure.stop_requested()
    clock[0]=4;sample['available']=256<<20
    assert pressure.stop_requested()


def test_scope_attaches_exact_pid_without_changing_parent_or_launching_runtime(monkeypatch,tmp_path):
    from spl.personal import linux_memory
    calls=[]
    monkeypatch.setattr(linux_memory.sys,'platform','linux')
    monkeypatch.setattr(linux_memory.shutil,'which',lambda name:'/usr/bin/busctl')
    monkeypatch.setattr(linux_memory.Path,'exists',lambda self:True)
    monkeypatch.setattr(linux_memory.subprocess,'run',lambda command,**kwargs:calls.append(command) or SimpleNamespace(returncode=0))
    result=linux_memory.attach_scope(tmp_path,role='model',memory_bytes=2*GIB,pid=1234)
    assert result['available'] and result['memory_max_bytes']>result['memory_high_bytes']>2*GIB
    command=calls[0]
    assert command[command.index('PIDs')+1:command.index('PIDs')+4]==['au','1','1234']
    assert 'MemoryHigh' in command and 'MemoryMax' in command and 'app.slice' in command


def test_memory_numbers_are_locale_independent():
    assert gb(23_400_000_000)=='23.4 GB'


def test_per_chat_runtime_selection_keeps_catalog_identity_and_cpu_does_no_cuda_io(monkeypatch):
    from spl.personal.local_ai import LocalAI
    owner=object.__new__(LocalAI);owner.lock=RLock();owner.snapshot={'runtime':{'backend':'Vulkan','sha256':'global'}};owner.digest='catalog-before'
    owner.service=SimpleNamespace(host=SimpleNamespace(policy=lambda:{'limits':{'gpu_use':'auto'}}))
    owner.official_cuda=SimpleNamespace(selection={'backend':'auto'},rejected=lambda _:[],installed=lambda *a,**k:pytest.fail('CPU accessed CUDA artifacts'))
    monkeypatch.setattr('spl.personal.gpu_runtime.runtime_choice',lambda *a,**k:({'backend':'CPU','sha256':'request'},'CPU selected'))
    runtime,_=owner.request_runtime({'memory':{}},{'gpu_use':'off'})
    assert runtime['backend']=='CPU' and owner.snapshot['runtime']['sha256']=='global' and owner.digest=='catalog-before'


def test_owned_task_reservations_are_already_in_local_ai_aggregate_and_count_once():
    app=service(available=10,owned=12)
    app.task_models=SimpleNamespace(reservation=lambda:{'memory_bytes':12*GIB})
    result=assessment(app,{'memory_bytes':20*GIB})
    assert result['limits']['sustainably available memory']==10*GIB and result['blocked']
    assert result['classification']=='transient'  # proposed idle release is not available yet


def test_per_chat_runtime_reuses_verified_weights_but_keeps_other_setup_refusals():
    from spl.personal.local_ai import LocalAI
    owner=object.__new__(LocalAI);owner.models={'ready':{'state':'ready','hash_verified':True}}
    original={'state':'needs_setup','hash_verified':True,'error_code':'runtime_backend_changed'}
    owner.model=lambda entity:dict(original)
    assert owner.request_model('ready')['state']=='ready' and original['state']=='needs_setup'
    original['error_code']='placement_consent_required'
    assert owner.request_model('ready')['state']=='needs_setup'
    original['error_code']='runtime_backend_changed';owner.models['ready']['hash_verified']=False
    assert owner.request_model('ready')['state']=='needs_setup'


def test_explicit_chat_gpu_can_choose_prepared_gpu_without_changing_global_cpu(monkeypatch):
    from spl.personal.local_ai import LocalAI
    calls=[];owner=object.__new__(LocalAI)
    owner.service=SimpleNamespace(host=SimpleNamespace(policy=lambda:{'limits':{'gpu_use':'off'}}))
    owner.official_cuda=SimpleNamespace(selection={'backend':'CPU'},rejected=lambda _:[],installed=lambda *a,**k:calls.append(k) or {'backend':'CUDA'})
    def choice(*args,**kwargs):
        assert kwargs['preference']=='auto' and kwargs['installed_cuda']['backend']=='CUDA'
        return {'backend':'CUDA'},'Prepared request runtime'
    monkeypatch.setattr('spl.personal.gpu_runtime.runtime_choice',choice)
    assert owner.request_runtime({'memory':{}},{'gpu_use':'on'},preference='auto')[0]['backend']=='CUDA'
    assert calls==[{'verify':False}] and owner.official_cuda.selection['backend']=='CPU'


def test_queue_names_task_holder_with_open_stop_and_unknown_end_action():
    from spl.personal.local_ai import LocalAI
    owner=object.__new__(LocalAI);owner.lock=RLock();owner.loaded=None;owner.generations={}
    row={'name':'Transcribe','profile_id':'whisper-base','state':'running'}
    owner.service=SimpleNamespace(task_models=SimpleNamespace(holds={'one':{}},status=lambda entity:row))
    message=owner._queue_reason('memory')
    assert 'Transcribe (whisper-base)' in message and 'Open in Studio' in message and 'Stop task' in message
    row['state']='unknown'
    assert 'Force stop model' in owner._queue_reason('memory')


def test_current_memory_is_not_reduced_by_an_universal_machine_percentage():
    app=service();result=preflight(app,{'memory_bytes':23*GIB})
    assert not result['blocked'] and result['pressure_cushion_bytes']==0
    assert result['available_bytes']==26*GIB and result['known_lower_bound_bytes'] is None


def test_upper_estimate_is_not_a_verified_physical_minimum():
    app=service(cap=64,available=29)
    demand={'memory_bytes':34*GIB,'memory_terms':{'weights_bytes':20*GIB,'uncertainty_bytes':8*GIB}}
    with pytest.raises(PythonFailure) as caught:preflight(app,demand)
    info=caught.value.details
    assert caught.value.code=='resource_wait' and info['classification']=='soft_estimate'
    assert not info['hard_exceeded'] and info['waitable'] and info['risk_required']
    assert info['known_lower_bound_bytes'] is None
    assert preflight(app,demand,capacity_only=True)['reason_code']=='soft_memory_estimate'


def test_consent_cannot_ignore_current_shortage_or_stale_unknown_readings():
    app=service(available=21)
    demand={'profile_id':'big','memory_bytes':23*GIB,'memory_terms':{'uncertainty_bytes':4*GIB}}
    assert accept_risk(app,demand,['memory_pressure_risk'])['admission_available_bytes']==19*GIB
    resources=app.host.resources();resources['inventory']['readings']['available_memory']['value']=18*GIB
    with pytest.raises(PythonFailure) as caught:preflight(app,demand)
    assert caught.value.code=='resource_wait' and caught.value.details['classification']=='transient'
    resources['inventory']['sampled_at']=time.time()-10
    with pytest.raises(PythonFailure) as caught:preflight(app,demand)
    assert caught.value.details['classification']=='measurement_stale'
    resources['inventory']['readings']['available_memory']['value']=None
    with pytest.raises(PythonFailure) as caught:preflight(app,demand)
    assert caught.value.details['classification']=='measurement_unavailable'
    assert caught.value.details['available_bytes'] is None


@pytest.mark.parametrize('field,value',[('profile_revision','new-revision'),('runtime_sha256','other-build'),
    ('backend','Metal'),('placement','docker'),('configuration',{'context_tokens':8192,'slots':2})])
def test_soft_consent_is_for_the_exact_configuration(field,value):
    app=service(available=21)
    demand={'profile_id':'one','profile_revision':'revision','runtime_sha256':'runtime','backend':'CPU',
        'placement':'host','configuration':{'context_tokens':4096,'slots':1},'memory_bytes':23*GIB,
        'memory_terms':{'uncertainty_bytes':4*GIB}}
    assert accept_risk(app,demand,['memory_pressure_risk'])['risk_accepted']
    changed=assessment(app,{**demand,field:value})
    assert not changed['risk_accepted'] and changed['risk_required']
    app.host.resources()['inventory']['readings']['available_memory']['value']=20*GIB
    assert assessment(app,demand)['risk_accepted']  # a fresh sample is not a new configuration


def test_unknown_components_are_not_zero_and_a_warning_keeps_the_bounded_reservation():
    app=service();demand={'profile_id':'hybrid','memory_bytes':20*GIB,
        'memory_terms':{'recurrent_bytes':None,'resident_bytes':20*GIB,'uncertainty_bytes':GIB}}
    info=assessment(app,demand)
    assert info['memory_terms']['recurrent_bytes'] is None and info['classification']=='soft_estimate'
    assert 'unknown' in info['message'] and 'Try with warning' in info['actions']
    accepted=accept_risk(app,demand,['memory_pressure_risk'])
    assert not accepted['blocked'] and accepted['reserved_bytes']==20*GIB


def test_unknown_geometry_explains_why_free_memory_does_not_remove_review():
    app=service(available=26)
    demand={'profile_id':'hybrid','memory_bytes':5*GIB,
        'memory_terms':{'recurrent_bytes':None,'resident_bytes':5*GIB,'uncertainty_bytes':GIB}}
    info=assessment(app,demand)
    assert info['reason_code']=='memory_estimate_unknown' and info['risk_required'] and info['can_try']
    assert info['title']=='Part of this model’s memory use is unknown'
    assert 'recurrent state is unknown' in info['summary'] and 'More free memory alone will not complete' in info['summary']
    app.host.resources()['inventory']['readings']['available_memory']['value']=28*GIB
    assert assessment(app,demand)['risk_required']
    accepted=accept_risk(app,demand,['memory_pressure_risk'])
    assert accepted['title']=='Memory warning accepted for this configuration' and not accepted['blocked']
    assert accepted['unknown_memory_terms']==['recurrent_bytes'] and accepted['reserved_bytes']==5*GIB


@pytest.mark.parametrize('kwargs,demand,reason,title,try_allowed',[
    ({'available':21},{'memory_bytes':23*GIB,'memory_terms':{'uncertainty_bytes':4*GIB}},'soft_memory_estimate','Review the memory reserve',True),
    ({'available':18},{'memory_bytes':23*GIB,'memory_terms':{'uncertainty_bytes':4*GIB}},'transient_memory_pressure','Waiting for memory',False),
    ({'cap':8},{'memory_bytes':12*GIB},'personal_memory_limit','Memory limit reached',False),
])
def test_memory_review_copy_distinguishes_uncertainty_current_shortage_and_hard_limit(kwargs,demand,reason,title,try_allowed):
    info=assessment(service(**kwargs),{'profile_id':'model',**demand})
    assert info['reason_code']==reason and info['title']==title
    assert ('Try with warning' in info['actions']) is try_allowed and info['can_try'] is try_allowed
    assert info['message'].startswith(info['summary'])
    if reason=='transient_memory_pressure':assert 'cannot bypass this shortage' in info['summary']
    if reason=='personal_memory_limit':assert 'cannot override this limit' in info['summary']


@pytest.mark.parametrize('kind,status,reason',[
    ('unknown','Unknown','memory_estimate_unknown'),
    ('unavailable','Unknown','memory_measurement_unavailable'),
    ('stale','Unknown','memory_measurement_stale'),
    ('pressure','Tight','transient_memory_pressure'),
    ('reserve','Tight','soft_memory_estimate'),
    ('hard',"Won't fit",'personal_memory_limit'),
])
def test_catalog_preserves_typed_unknown_pressure_and_hard_memory_reasons(python_service,monkeypatch,kind,status,reason):
    app=python_service.service;ai=app.local_ai
    profile={**ai.profile('qwen3.5-4b'),'recurrent_bytes':0,'unknown_memory_terms':[]}
    if kind=='unknown':profile.update(recurrent_bytes=None,unknown_memory_terms=['recurrent_bytes'])
    if kind=='reserve':profile['estimate_margin_bytes']=6*GIB
    available=None if kind=='unavailable' else GIB if kind=='pressure' else 6*GIB if kind=='reserve' else 26*GIB
    resources=service(cap=1 if kind=='hard' else 24).host.resources()
    resources['inventory']['readings']['available_memory']['value']=available
    if kind=='stale':resources['inventory']['sampled_at']=time.time()-100
    resources['policy']['limits']={**app.host.policy()['limits'],**resources['policy']['limits']}
    host={**ai.hardware_view(),'memory':{'total_bytes':32*GIB,'available_bytes':available},'gpus':[]}
    monkeypatch.setattr(app.host,'policy',lambda:deepcopy(resources['policy']))
    monkeypatch.setattr(app.host,'resources',lambda:deepcopy(resources))
    monkeypatch.setattr(ai,'hardware_view',lambda:deepcopy(host))
    monkeypatch.setattr(ai,'all_profiles',lambda:[deepcopy(profile)])
    monkeypatch.setattr(ai,'refresh_backend',lambda *args:None)
    value=ai.catalog(placement='host')['profiles'][0];fit=value['fit']
    assert fit['status']==status and fit['memory_assessment']['reason_code']==reason
    assert fit['capacity']['bytes']==min(n for n in fit['memory_assessment']['limits'].values() if type(n) is int)
    assert fit['availability']['status']==fit['memory_assessment']['message']
    assert fit['availability']['hint']==fit['memory_assessment']['summary']
    assert fit['memory_assessment']['unknown_memory_terms']==(['recurrent_bytes'] if kind=='unknown' else [])
    if kind=='unavailable':assert fit['memory_assessment']['available_bytes'] is None
    if kind=='hard':assert fit['memory_assessment']['hard_exceeded']==['Personal memory limit']
    else:assert not fit['memory_assessment']['hard_exceeded']


def test_observations_require_exact_identity_and_never_replace_reservation_with_minimum_rss():
    from spl.personal.memory_admission import configuration_identity
    from spl.personal.validation import digest
    app=service();demand={'profile_id':'one','memory_bytes':20*GIB,'configuration':{'context_tokens':32768}}
    identity=digest(configuration_identity(demand))
    demand['memory_observations']=[{'configuration_digest':identity,'memory_bytes':n*GIB,'end_confirmed':True,'source':'sampled RSS','scope':'process tree'} for n in (8,12)]
    demand['memory_observations'].append({'configuration_digest':'other-runtime','memory_bytes':GIB,'end_confirmed':True})
    info=assessment(app,demand)
    assert [r['memory_bytes'] for r in info['observed']]==[8*GIB,12*GIB]
    assert info['reserved_bytes']==20*GIB and info['known_lower_bound_bytes'] is None


def test_unified_gpu_memory_is_counted_once_and_has_no_irrelevant_gpu_advice():
    app=service();demand={'memory_bytes':23*GIB,'vram_bytes':23*GIB,'unified_memory':True,'can_offload_reduce_ram':True}
    info=preflight(app,demand)
    assert info['reserved_bytes']==23*GIB and info['unified_memory']
    assert 'Use GPU' not in info['actions']


def test_import_estimates_use_named_allowance_and_keep_unknown_recurrent_state():
    from spl.personal.local_ai import estimate
    from spl.personal.model_import_profile import memory_geometry,import_memory_margin
    metadata={'architecture':'qwen35','facts':{'qwen35.block_count':40,'qwen35.embedding_length':4096,
        'qwen35.attention.head_count':32,'qwen35.attention.head_count_kv':8,'qwen35.ssm.state_size':128}}
    facts=memory_geometry(metadata)
    assert facts['kv_bytes_per_token']>0 and facts['recurrent_bytes'] is None
    profile={'origin':'imported','bytes':36_903_139_392,'metadata':metadata,**facts,
        'estimate_margin_bytes':36_903_139_392//2,'quantization':'Q8_0'}
    host={'memory':{'total_bytes':128*GIB,'available_bytes':77_100_000_000},'gpus':[{'unified_memory':True,'available':True,'backend':'Metal'}]}
    fit=estimate(profile,host,32768)
    assert fit['terms']['uncertainty_bytes']==import_memory_margin(profile)==GIB
    assert fit['terms']['recurrent_bytes'] is None and fit['terms']['loading_peak_bytes'] is None
    assert fit['terms']['physical_minimum_bytes'] is None and fit['status']=='Unknown'
    assert fit['gpu']['vram_bytes']==0 and fit['gpu']['ram_bytes']==fit['terms']['reserved_bytes']
    assert fit['terms']['os_reserve_bytes']==2*GIB


@pytest.mark.parametrize('architecture,extra,recurrent',[
    ('gpt-oss',{},0),
    ('gpt-oss',{'gpt-oss.ssm.state_size':128},None),
    ('gpt-oss',{'gpt-oss.recurrent.state_size':128},None),
    ('gptoss',{},None),
    ('unknown-attention-looking-name',{},None),
    ('qwen35',{},None),
])
def test_exact_gpt_oss_attention_geometry_does_not_guess_unknown_architectures_or_ssm(architecture,extra,recurrent):
    from spl.personal.model_import_profile import memory_geometry
    metadata={'architecture':architecture,'facts':{architecture+'.block_count':36,architecture+'.embedding_length':2880,
        architecture+'.attention.head_count':64,architecture+'.attention.head_count_kv':8,
        architecture+'.attention.key_length':64,architecture+'.attention.value_length':64,**extra}}
    facts=memory_geometry(metadata)
    assert facts['kv_bytes_per_token']==73_728 and facts['recurrent_bytes'] is recurrent
    assert facts['unknown_memory_terms']==([] if recurrent==0 else ['recurrent_bytes'])


def test_existing_import_recomputes_only_derived_unknown_geometry_without_mutating_profile():
    from spl.personal.local_ai import estimate
    metadata={'architecture':'gpt-oss','facts':{'gpt-oss.block_count':36,'gpt-oss.embedding_length':2880,
        'gpt-oss.attention.head_count':64,'gpt-oss.attention.head_count_kv':8,
        'gpt-oss.attention.key_length':64,'gpt-oss.attention.value_length':64}}
    profile={'id':'existing-import','origin':'imported','bytes':63_387_346_208,'metadata':metadata,'kv_bytes_per_token':None,
        'recurrent_bytes':None,'unknown_memory_terms':['kv_bytes','recurrent_bytes','workspace_bytes','future_runtime_bytes'],
        'quantization':'MXFP4_MOE'}
    before=deepcopy(profile)
    host={'memory':{'total_bytes':128*GIB,'available_bytes':96*GIB},'gpus':[]}
    fit=estimate(profile,host,4096)
    assert fit['terms']['kv_bytes']==73_728*4096 and fit['terms']['recurrent_bytes']==0
    assert fit['terms']['unknown_memory_terms']==['workspace_bytes','future_runtime_bytes']
    assert fit['terms']['workspace_bytes']>0 and fit['terms']['uncertainty_bytes']==GIB
    assert profile==before and fit['status']=='Unknown'
    clean={**profile,'unknown_memory_terms':['kv_bytes','recurrent_bytes']}
    corrected=estimate(clean,host,4096)
    assert corrected['terms']['unknown_memory_terms']==[] and corrected['status']=='Fits'


def test_discrete_gpu_estimate_separates_ram_and_vram_and_scales_context_slots():
    from spl.personal.local_ai import estimate
    profile={'bytes':8*GIB,'kv_bytes_per_token':65536,'recurrent_bytes':GIB,'layers':32,'quantization':'Q4'}
    host={'memory':{'total_bytes':32*GIB,'available_bytes':24*GIB},'gpus':[{'discrete':True,'available':True,
        'backend':'CUDA','memory_bytes':16*GIB,'available_memory_bytes':16*GIB}]}
    first=estimate(profile,host,4096,1);second=estimate(profile,host,8192,2)
    assert second['terms']['kv_bytes']==first['terms']['kv_bytes']*4
    assert second['terms']['recurrent_bytes']==first['terms']['recurrent_bytes']*2
    assert first['gpu']['vram_bytes']>0
    assert first['gpu']['ram_bytes']+first['gpu']['vram_bytes']==first['terms']['resident_bytes']


def test_calibration_uses_the_largest_applicable_observation_and_keeps_allowance():
    from spl.personal.memory_admission import calibrate,configuration_identity
    from spl.personal.validation import digest
    demand={'profile_id':'one','memory_bytes':20*GIB,'configuration':{'context_tokens':4096},
        'memory_terms':{'uncertainty_bytes':GIB}}
    identity=digest(configuration_identity(demand))
    demand['memory_observations']=[{'configuration_digest':identity,'memory_bytes':n*GIB,'end_confirmed':True} for n in (5,23)]
    demand['memory_observations'].append({'configuration_digest':'other','memory_bytes':100*GIB,'end_confirmed':True})
    calibrated=calibrate(demand)
    assert calibrated['memory_bytes']==24*GIB
    assert calibrated['memory_calibration']['observed_peak_bytes']==23*GIB
    assert calibrated['memory_terms']['uncertainty_bytes']==GIB
    demand['memory_observations']=demand['memory_observations'][:1]
    assert calibrate(demand)['memory_bytes']==20*GIB
    assert demand['memory_bytes']==20*GIB
