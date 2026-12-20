"""Targeted golden-harness regressions; no real hardware or daemon fake PASS."""
import gzip
import importlib.util
import json
from pathlib import Path
import sys
import pytest
from copy import deepcopy

GOLDEN=Path(__file__).resolve().parents[2]/'qa/golden'


def load(name):
    if str(GOLDEN) not in sys.path:sys.path.insert(0,str(GOLDEN))
    spec=importlib.util.spec_from_file_location(name,GOLDEN/(name+'.py'));module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);return module


def row(kind):
    limits={'Personal memory limit':100,'physical memory after the OS reserve':100,'sustainably available memory':80}
    hard=[];risk=False
    if kind=='configured_budget':limits['Personal memory limit']=10;hard=['Personal memory limit']
    elif kind=='hardware_capacity':limits['physical memory after the OS reserve']=10;limits['sustainably available memory']=8;hard=['physical memory after the OS reserve']
    elif kind=='temporary_pressure':limits['sustainably available memory']=10;risk=True
    labels={'configured_budget':'Exceeds configured memory budget','hardware_capacity':"Won't fit on this computer",'temporary_pressure':'Needs memory pressure review'}
    minimum=20 if kind=='hardware_capacity' else None
    memory={'memory_bytes':20,'planned_reservation_bytes':20,'reserved_bytes':20,'reservation_confirmed':False,
        'physical_minimum_bytes':minimum,'known_lower_bound_bytes':minimum,
        'limits':limits,'blocked':True,'hard_exceeded':hard,'risk_required':risk,'risk_accepted':False,'physical_memory_bytes':128,'actions':['Review Resources'],'message':'Precise assessment',
        'title':'Review the memory reserve','summary':'Precise assessment','memory_terms':{'uncertainty_bytes':12},'unknown_memory_terms':[],
        'classification':'soft_estimate' if risk else 'hard_user_limit','reason_code':'soft_memory_estimate' if risk else 'personal_memory_limit'}
    return {'id':'fixture','bytes':12,'fit':{'status':'Tight' if risk else "Won't fit",'estimate_placement':'host','memory_class_bytes':128,'terms':{'resident_bytes':20,'weights_bytes':12},'capacity':{'status':labels[kind],'bytes':min(limits.values())},'availability':{'status':memory['message'],'hint':'Review Resources'},'memory_assessment':memory,'reason':'test','speed':'Not measured on this computer'}}


@pytest.mark.parametrize('kind',['configured_budget','hardware_capacity','temporary_pressure'])
def test_fit_golden_checks_distinct_typed_constraints(kind):
    golden=load('gp17_hardware');assert golden.validate_fit(row(kind))['blocking_constraints']==[kind]


def test_fit_golden_refuses_a_policy_label_without_its_numeric_limit():
    golden=load('gp17_hardware');data=row('configured_budget');data['fit']['memory_assessment']['limits']['Personal memory limit']=100
    with pytest.raises(AssertionError):golden.validate_fit(data)


def docker_row(demand=12<<30,*,vm=8<<30,personal=65<<30):
    from spl.personal.catalog_fit import project
    data=row('configured_budget');fit=data['fit'];memory=fit['memory_assessment']
    memory.update(memory_bytes=demand,planned_reservation_bytes=demand,reserved_bytes=demand,
        physical_memory_bytes=128<<30,physical_minimum_bytes=None,known_lower_bound_bytes=None,
        hard_exceeded=['Personal memory limit'] if demand>personal else [],blocked=demand>personal)
    memory['limits']={'Personal memory limit':personal,'physical memory after the OS reserve':100<<30,'sustainably available memory':80<<30}
    fit.update(status="Won't fit" if memory['blocked'] else 'Fits',terms={'resident_bytes':demand,'reserved_bytes':demand,'weights_bytes':12,'physical_minimum_bytes':None,'unknown_memory_terms':[]})
    fit['capacity']={'status':'Exceeds configured memory budget' if memory['blocked'] else 'Fits on this computer','bytes':min(memory['limits'].values())}
    data['fit']=project(fit,'docker',{'available':True,'memory_bytes':vm},128<<30,personal)
    return data


@pytest.mark.parametrize('demand,vm,personal,expected',[
    (12<<30,8<<30,65<<30,['docker_allocation']),
    (12<<30,32<<30,10<<30,['configured_budget']),
    (12<<30,8<<30,10<<30,['configured_budget','docker_allocation']),
])
def test_fit_golden_checks_actual_reservation_against_each_placement_limit(demand,vm,personal,expected):
    golden=load('gp17_hardware');data=docker_row(demand,vm=vm,personal=personal)
    assert golden.validate_fit(data)['blocking_constraints']==expected
    assert data['fit']['terms']['physical_minimum_bytes'] is None


@pytest.mark.parametrize('fault',['capacity','reservation','availability','old_label','forged_hard_limit'])
def test_fit_golden_rejects_reservation_labels_without_matching_typed_facts(fault):
    golden=load('gp17_hardware');data=docker_row();fit=data['fit']
    if fault=='capacity':fit['capacity']['bytes']+=1
    elif fault=='reservation':fit['terms']['reserved_bytes']-=1
    elif fault=='availability':fit['availability']['status']='Needs more memory'
    elif fault=='old_label':fit['capacity']['status']="Won't fit in this Docker VM"
    else:fit['memory_assessment']['hard_exceeded']=['Personal memory limit']
    with pytest.raises(AssertionError):golden.validate_fit(data)


def test_fit_golden_requires_verified_lower_bound_for_hardware_refusal():
    golden=load('gp17_hardware');data=row('hardware_capacity')
    data['fit']['memory_assessment'].update(physical_minimum_bytes=None,known_lower_bound_bytes=None)
    with pytest.raises(AssertionError):golden.validate_fit(data)
    # An estimate above physical capacity may require review, but it is not a
    # verified physical minimum and must not acquire a hardware hard refusal.
    memory=data['fit']['memory_assessment'];memory.update(hard_exceeded=[],risk_required=True,classification='soft_estimate',reason_code='soft_memory_estimate')
    data['fit']['status']='Tight'
    data['fit']['capacity']['status']='Needs memory pressure review'
    assert golden.validate_fit(data)['blocking_constraints']==['temporary_pressure']


def test_fit_golden_keeps_unknown_geometry_unknown_and_runtime_unavailable_explicit():
    from spl.personal.catalog_fit import project
    golden=load('gp17_hardware');data={'id':'unknown','fit':{'status':'Unknown',
        'terms':{'resident_bytes':None,'reserved_bytes':12,'physical_minimum_bytes':None,'unknown_memory_terms':['recurrent_bytes']},
        'capacity':{'status':'Not assessed: incomplete GGUF memory geometry','bytes':100},
        'availability':{'status':'Not assessed: incomplete GGUF memory geometry','hint':'Inspect supported runtime geometry.'}}}
    data['fit']=project(data['fit'],'docker',{'available':True,'memory_bytes':8},128,65)
    assert golden.validate_fit(data)['blocking_constraints']==['estimate_incomplete']
    dishonest=deepcopy(data);dishonest['fit']['status']='Fits'
    with pytest.raises(AssertionError):golden.validate_fit(dishonest)
    data['fit']=project(data['fit'],'docker',{'available':False},128,65)
    assert golden.validate_fit(data)['blocking_constraints']==['runtime_unavailable']


def typed_wait(kind):
    from spl.personal.memory_admission import assessment
    from types import SimpleNamespace
    import time
    resources={'policy':{'limits':{'memory_cap_bytes':100,'os_reserve_bytes':0}},
        'inventory':{'hardware':{'physical_memory_bytes':128},'sampled_at':time.time(),
            'readings':{'available_memory':{'value':None if kind=='unavailable' else 5 if kind=='pressure' else 80}}}}
    if kind=='stale':resources['inventory']['sampled_at']-=100
    demand={'memory_bytes':20,'memory_terms':{'weights_bytes':12,'resident_bytes':20,'uncertainty_bytes':2}}
    if kind=='unknown':demand['memory_terms'].update(recurrent_bytes=None,unknown_memory_terms=['recurrent_bytes'])
    memory=assessment(SimpleNamespace(),demand,resources=resources)
    capacities={'unknown':'Not assessed: incomplete GGUF memory geometry','pressure':'Waiting for available memory',
        'unavailable':'Not assessed: memory reading unavailable','stale':'Not assessed: memory reading stale'}
    return {'id':'typed-'+kind,'fit':{'status':'Tight' if kind=='pressure' else 'Unknown','estimate_placement':'host',
        'terms':{**demand['memory_terms'],'reserved_bytes':20},'memory_assessment':memory,
        'capacity':{'status':capacities[kind],'bytes':min(n for n in memory['limits'].values() if type(n) is int)},
        'availability':{'status':memory['message'],'hint':memory['summary']}}}


@pytest.mark.parametrize('kind,constraint',[('unknown','estimate_incomplete'),('pressure','temporary_pressure'),('unavailable','measurement_unavailable'),('stale','measurement_stale')])
def test_fit_golden_validates_each_typed_wait_without_claiming_it_cannot_fit(kind,constraint):
    data=typed_wait(kind);golden=load('gp17_hardware')
    assert golden.validate_fit(data)['blocking_constraints']==[constraint]
    data['fit']['status']="Won't fit"
    with pytest.raises(AssertionError):golden.validate_fit(data)


@pytest.mark.parametrize('fault',['missing_reason','missing_explanation','mismatched_classification','false_shortage','false_unknown'])
def test_fit_golden_rejects_unknown_or_tight_without_the_corresponding_typed_evidence(fault):
    data=typed_wait('unknown');memory=data['fit']['memory_assessment']
    if fault=='missing_reason':memory.pop('reason_code')
    elif fault=='missing_explanation':memory.pop('summary')
    elif fault=='mismatched_classification':memory['classification']='transient'
    elif fault=='false_shortage':memory['limits']['sustainably available memory']=5;data['fit']['capacity']['bytes']=5
    else:memory['unknown_memory_terms']=[]
    with pytest.raises(AssertionError):load('gp17_hardware').validate_fit(data)



@pytest.mark.parametrize('fault',['reservation','capacity','physical_minimum','current_vram','review_status'])
def test_gp50_estimate_fixture_rejects_false_capacity_or_memory_claims(fault):
    golden=load('gp50_personal_models');_,soft,partial=golden.fixture_estimates()
    if fault=='reservation':soft['terms']['resident_bytes']-=1
    elif fault=='capacity':soft['capacity']['bytes']+=1
    elif fault=='physical_minimum':soft['terms']['physical_minimum_bytes']=soft['terms']['reserved_bytes']
    elif fault=='current_vram':partial['gpu']['vram_bytes']=1
    else:soft['status']="Won't fit"
    with pytest.raises(AssertionError):golden.validate_estimate_fixtures(soft,partial)


def test_gp50_hard_filter_fixture_requires_verified_numeric_physical_minimum():
    golden=load('gp50_personal_models');_,soft,_=golden.fixture_estimates()
    hard=golden.verified_capacity_fixture(soft)
    assert load('gp17_hardware').validate_fit({'id':'controlled-hard','fit':hard})['blocking_constraints']==['hardware_capacity']
    memory=hard['memory_assessment'];memory['physical_minimum_bytes']=memory['known_lower_bound_bytes']=None
    with pytest.raises(AssertionError):load('gp17_hardware').validate_fit({'id':'false-hard','fit':hard})


def test_uv_diagnostics_keep_exact_cause_longer_than_terminal_summary_and_redact_credentials(tmp_path):
    support=load('support');root=tmp_path/'owned';log=root/'worker/environment-builds/a/install.log';log.parent.mkdir(parents=True)
    text='UV_OFFLINE=1\n'+('resolution detail\n'*180)+'No cached distribution: package==9.4\nhttps://user:password@example.test/simple?token=private-query\nknown-credential\n'
    log.write_text(text);out=tmp_path/'evidence';paths=support.preserve_environment_diagnostics(root,out,['known-credential'])
    assert len(paths)==1
    value=json.loads(gzip.decompress(Path(paths[0]).read_bytes()))
    saved=value['files'][0]
    assert saved['truncated'] is False and 'No cached distribution: package==9.4' in saved['content'] and len(saved['content'])>900
    assert all(secret not in saved['content'] for secret in ('password','private-query','known-credential'))
    assert 'resolution detail' in saved['content']
