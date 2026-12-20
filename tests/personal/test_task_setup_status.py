"""Durable setup acceptance and controlled failure, without artifact downloads."""
from copy import deepcopy
from threading import RLock
from types import SimpleNamespace
import pytest
from spl.personal.model_catalog import ModelError
from spl.personal.local_python.service import PythonFailure
from spl.personal.validation import new_id
from spl.personal.task_setup import TaskSetup


@pytest.fixture
def setup(tmp_path,monkeypatch):
    import spl.personal.task_setup as module
    import spl.personal.personal_admission as admission
    cache=tmp_path/'cache';cache.mkdir();root=tmp_path/'owner';root.mkdir()
    owner=SimpleNamespace(root=root,cache=cache,lock=RLock(),models={},digest='catalog')
    owner.model=lambda entity:deepcopy(owner.models[entity])
    decisions=[]
    def choose(engine,value):
        decisions.append(value);return {**deepcopy(value),'id':'consent','accelerator':'cpu'}
    service=SimpleNamespace(local_ai=owner,local_python=SimpleNamespace(lock=RLock(),_mutation=lambda:None),placements=SimpleNamespace(choose=choose,resolve=lambda profile:None))
    monkeypatch.setattr(admission,'check',lambda *a:None)
    class Thread:
        def __init__(self,**kwargs):pass
        def start(self):pass
        def is_alive(self):return False
    monkeypatch.setattr(module,'Thread',Thread)
    setup=TaskSetup(service);setup.plan=lambda p:{'runtime_support':{}}
    profile={'id':'model','task_runtime_available':True,'engine':{'id':'stable-diffusion.cpp','min_release':'v1'},'license_details':{'commercial':'allowed'},'risk':{'engine_tier':'A'},'components':[{'role':'weights','bytes':2,'sources':['https://huggingface.co/owner/model/resolve/commit/weights']}]}
    yield setup,profile,decisions


def request():return {'operation_id':new_id(),'catalog_digest':'catalog','placement':'host','confirmations':[]}


def test_accepted_setup_replay_and_restart_do_not_duplicate_or_reconfirm(setup):
    manager,profile,decisions=setup;body=request()
    accepted=manager.start(profile,body)
    assert accepted['phase']=='Setup accepted; waiting for the file cache' and not accepted['end_confirmed']
    assert manager.start(profile,body)['id']==accepted['id'] and len(decisions)==1
    assert manager.operation(body['operation_id'])['id']==accepted['id']
    manager._state(state='failed',error_code='transfer_io',error='Connection lost.',end_confirmed=True)
    # Replaying an accepted action is a status read, even after a catalog update.
    manager.owner.digest='changed'
    assert manager.start(profile,body)['state']=='failed' and len(decisions)==1
    again=TaskSetup(manager.service)
    assert again.operation(body['operation_id'])['error']=='Connection lost.'
    assert again.start(profile,body)['id']==accepted['id'] and len(decisions)==1
    with pytest.raises(PythonFailure) as conflict:again.start(profile,{**body,'placement':'docker'})
    assert conflict.value.code=='idempotency_conflict'


def test_retry_gets_a_new_operation_and_old_receipt_stays_queryable(setup):
    manager,profile,decisions=setup;body=request();first=manager.start(profile,body)
    manager._state(state='failed',end_confirmed=True)
    retry=manager.start(profile,request())
    assert retry['id']!=first['id'] and len(decisions)==2
    assert manager.start(profile,body)['id']==first['id'] and len(decisions)==2
    assert manager.operation(body['operation_id'])['state']=='failed'


def test_failed_download_has_saved_reason_stage_and_safe_source_host(setup):
    manager,profile,_=setup;body=request();manager.start(profile,body)
    manager._guard=lambda:None
    def fail(component):raise ModelError('source_dns_limit')
    manager.component=fail;manager._run(profile,{'placement':'host'})
    saved=manager.operation(body['operation_id'])
    assert saved['state']=='failed' and saved['end_confirmed'] and not saved['dispatched']
    assert saved['error_code']=='source_dns_limit' and 'DNS' in saved['error']
    assert saved['source_host']=='huggingface.co' and saved['error_phase']=='Preparing model file'
    assert 'https://' not in saved['error']


def test_missing_operation_does_not_start_work(setup):
    manager,_,decisions=setup
    with pytest.raises(PythonFailure) as missing:manager.operation(new_id())
    assert missing.value.code=='missing_entity' and not decisions and manager.current is None


def test_connection_lost_during_body_read_keeps_network_reason(setup):
    manager,profile,_=setup;body=request();manager.start(profile,body);manager._guard=lambda:None
    def fail(component):raise ConnectionResetError('controlled socket body loss')
    manager.component=fail;manager._run(profile,{'placement':'host'})
    saved=manager.operation(body['operation_id'])
    assert saved['error_code']=='transfer_io' and 'connection' in saved['error'] and saved['end_confirmed']
