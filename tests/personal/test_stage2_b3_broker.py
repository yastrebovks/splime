"""Draft task capability/budget boundaries. Fake wire never counts as model qualification."""
from copy import deepcopy
from pathlib import Path
from threading import RLock
from types import SimpleNamespace
from uuid import uuid4
import hashlib,json
import pytest
from .test_local_python import python_service,source
from .test_agents import publish,approve
from spl.personal.validation import new_id
from spl.model_client import write_private

ACCESS={'profiles':['qwen3.5-4b'],'calls':2,'tokens':2048}

@pytest.fixture
def model_task(python_service):
    p=python_service;f=p.save(source(model_access=ACCESS))
    f=p.approve(f['id'],{'operation_id':str(uuid4()),'source_digest':f['source_digest']})
    entity=new_id();directory=p.root/entity;directory.mkdir()
    context=p.model_calls.prepare(f,entity,directory)
    task={'id':entity,'solution_id':f['id'],'name':f['name'],'state':'running','revision':1,
          'model_usage':{'calls':0,'tokens':0},'model_calls':[],'exit_confirmed':False}
    p._put('tasks',task)
    return p,entity,context

def request(p,entity,context,*,profile='qwen3.5-4b',cap=None,**changes):
    op=str(uuid4());folder=Path(context['directory'])/op;folder.mkdir()
    value={'operation_id':op,'capability':context['capability'] if cap is None else cap,
           'value':{'profile_id':profile,'prompt':'Return a note.','max_tokens':64,'thinking':'off'},'main_thread':True,**changes}
    write_private(folder/'request.json',value)
    return op,folder

@pytest.mark.parametrize('case',['wrong_capability','outside_profile','profile_override','finished_task','missing_originating_mcp'])
def test_task_scope_is_checked_before_any_model_load(model_task,monkeypatch,case):
    p,entity,context=model_task
    def forbidden(*a,**k):pytest.fail('A refused task capability reached model load/dispatch')
    monkeypatch.setattr(p.service.local_ai,'runtime_for',forbidden)
    options={'cap':'wrong'} if case=='wrong_capability' else {'profile':'gpt-oss-20b'} if case=='outside_profile' else {}
    op,folder=request(p,entity,context,**options)
    if case=='profile_override':
        value=json.loads((folder/'request.json').read_text());value['value']['model_access']=ACCESS;write_private(folder/'request.json',value)
    if case=='finished_task':
        task=p._get('tasks',entity);task.update(state='succeeded',exit_confirmed=True);p._put('tasks',task)
    if case=='missing_originating_mcp':
        task=p._get('tasks',entity);task['mcp_connection_id']=new_id();p._put('tasks',task)
    p.model_calls.pump(entity)
    response=json.loads((folder/'response.json').read_text())
    assert response['state']=='failed' and response['request_end_confirmed']
    assert p._get('tasks',entity)['model_usage']=={'calls':0,'tokens':0}
    assert not p._get('tasks',entity)['model_calls']

def test_one_request_file_registers_once_and_finite_call_budget_is_enforced(model_task,monkeypatch):
    import spl.personal.model_calls as module
    p,entity,context=model_task;started=[]
    class ThreadProbe:
        def __init__(self,**kw):self.kw=kw
        def start(self):started.append(self.kw)
        def join(self,*a):pass
    monkeypatch.setattr(module,'Thread',ThreadProbe)
    op,folder=request(p,entity,context);p.model_calls.pump(entity);p.model_calls.pump(entity)
    assert len(started)==1 and p._get('tasks',entity)['model_usage']['calls']==1
    request(p,entity,context);p.model_calls.pump(entity)
    third,folder=request(p,entity,context);p.model_calls.pump(entity)
    assert len(started)==2 and p._get('tasks',entity)['model_usage']['calls']==2
    denied=json.loads((folder/'response.json').read_text())
    assert denied['state']=='failed' and 'budget' in denied['error'].lower()
    assert len(p._get('tasks',entity)['model_calls'])==2

def fake_native(monkeypatch,p,*,end,known=True):
    generated=[]
    g={'id':new_id(),'state':'succeeded' if end else 'unknown','text':'Hello','tool_calls':[],
       'request_end_confirmed':end,'native_dispatch_started':True,'usage_confirmed':known,
       'input_tokens':3,'output_tokens':7,'error':None}
    def chat(value,**kw):
        generated.append(deepcopy(value));kw['on_accepted'](g);return deepcopy(g)
    ai=SimpleNamespace(request_lock=RLock(),loaded={'context_tokens':4096},load=lambda *a,**k:None,
        _json=lambda method,path,value:{'prompt':'counted'} if path=='/apply-template' else {'tokens':list(range(10))},
        chat=chat,generation=lambda _:deepcopy(g),cancel=lambda _:None)
    monkeypatch.setattr(p.service.local_ai,'runtime_for',lambda _:ai)
    return ai,g,generated

def registered(model_task,monkeypatch):
    import spl.personal.model_calls as module
    p,entity,context=model_task
    class ThreadProbe:
        def __init__(self,**kw):pass
        def start(self):pass
        def join(self,*a):pass
    monkeypatch.setattr(module,'Thread',ThreadProbe)
    op,folder=request(p,entity,context);p.model_calls.pump(entity)
    return p,entity,op,folder

@pytest.mark.parametrize('end,known,expected',[(False,True,78),(True,False,78),(True,True,10)])
def test_missing_usage_or_unproven_end_never_refunds_as_zero(model_task,monkeypatch,end,known,expected):
    p,entity,op,folder=registered(model_task,monkeypatch);ai,g,generated=fake_native(monkeypatch,p,end=end,known=known)
    p.model_calls._run(entity,op,{'profile_id':'qwen3.5-4b','prompt':'Return a note.','max_tokens':64,'thinking':'off'})
    task=p._get('tasks',entity)
    assert len(generated)==1 and task['model_usage']=={'calls':1,'tokens':expected}
    assert task['model_calls'][0]['billed_tokens']==expected
    assert task['model_calls'][0]['request_end_confirmed'] is end
    assert (task['model_calls'][0]['state']=='unknown') is (not end)

def test_model_call_charges_its_calling_agent_budget_once(model_task,monkeypatch):
    p,entity,op,folder=registered(model_task,monkeypatch);s=p.service
    a=approve(s,publish(s));r=s.agents._new_run(s.agents._pin(a),'Read a note.',caller={'kind':'owner'})
    r['state']='running';s.agents._save(r)
    task=p._get('tasks',entity);task['agent_run_id']=r['id'];p._put('tasks',task)
    ai,g,generated=fake_native(monkeypatch,p,end=True)
    p.model_calls._run(entity,op,{'profile_id':'qwen3.5-4b','prompt':'Return a note.','max_tokens':64,'thinking':'off'})
    after=s.agents._read(r['id']);task=p._get('tasks',entity)
    assert after['usage']=={'steps':1,'tokens':10,'tool_calls':0},after
    assert task['model_usage']=={'calls':1,'tokens':10}
    events=[e for e in after['trace'] if e['type']=='function_model']
    assert len(events)==1 and events[0]['generation_id']==g['id'] and events[0]['billed_tokens']==10

def test_confirmed_usage_above_the_bound_is_reported_and_stops_further_dispatch(model_task,monkeypatch):
    p,entity,op,folder=registered(model_task,monkeypatch)
    ai,g,generated=fake_native(monkeypatch,p,end=True)
    g.update(input_tokens=100,output_tokens=7)
    p.model_calls._run(entity,op,{'profile_id':'qwen3.5-4b','prompt':'Return a note.','max_tokens':64,'thinking':'off'})
    task=p._get('tasks',entity);call=task['model_calls'][0]
    assert len(generated)==1 and call['state']=='failed' and call['request_end_confirmed']
    assert call['billed_tokens']==107 and task['model_usage']['tokens']==107
    assert 'usage' in call['error'].lower() or 'reservation' in call['error'].lower()

def test_watch_storage_failure_revokes_accepted_model_calls_and_closes_owner_pipe(model_task,monkeypatch):
    import os
    p,entity,op,folder=registered(model_task,monkeypatch)
    generation={'id':new_id(),'state':'generating','request_end_confirmed':False}
    p.model_calls._change(entity,op,generation_id=generation['id'],state='generating')
    p.model_calls.scopes[entity]['operations'][op]['generation_id']=generation['id']
    cancelled=[];cleanup=[]
    revoke=p.model_calls.revoke
    def observe_revoke(identity):
        controls=p.model_calls.scopes[identity]['operations']
        cleanup.append([(key,c.get('generation_id'),c.get('end_confirmed')) for key,c in controls.items()])
        return revoke(identity)
    monkeypatch.setattr(p.model_calls,'revoke',observe_revoke)
    def cancel(identity):
        cancelled.append(identity);generation.update(state='cancelled',request_end_confirmed=True)
    monkeypatch.setattr(p.service.local_ai,'cancel',cancel)
    monkeypatch.setattr(p.service.local_ai,'generation',lambda _:dict(generation))
    def unavailable(*a,**k):raise OSError('controlled watcher storage failure')
    monkeypatch.setattr(p,'_snapshot',unavailable)
    read_fd,write_fd=os.pipe();p.jobs[entity]={'process':None,'pipe':write_fd,'thread':None}
    try:
        with pytest.raises(OSError,match='controlled watcher storage failure'):
            p._watch(entity,SimpleNamespace(poll=lambda:None),write_fd)
        assert os.read(read_fd,1)==b''
        assert cancelled==[generation['id']],cleanup
        assert p.model_calls.scopes[entity]['closed'] and entity not in p.jobs
    finally:os.close(read_fd)


def test_proven_pre_dispatch_failure_has_zero_native_token_usage(model_task,monkeypatch):
    p,entity,op,folder=registered(model_task,monkeypatch)
    ai,g,generated=fake_native(monkeypatch,p,end=True,known=False)
    g.update(state='failed',native_dispatch_started=False,input_tokens=0,output_tokens=0,error='Accepted task storage failed.')
    p.model_calls._run(entity,op,{'profile_id':'qwen3.5-4b','prompt':'Return a note.','max_tokens':64,'thinking':'off'})
    task=p._get('tasks',entity);call=task['model_calls'][0]
    assert len(generated)==1 and call['state']=='failed' and call['request_end_confirmed']
    assert call['billed_tokens']==0 and task['model_usage']=={'calls':1,'tokens':0}


@pytest.mark.parametrize('proof',['request','exact_process','different_process','undispatched','missing_generation'])
def test_recovery_requires_exact_native_end_and_never_restores_a_task_capability(model_task,monkeypatch,proof):
    from spl.personal.model_calls import ModelCalls
    p,entity,op,folder=registered(model_task,monkeypatch)
    task=p._get('tasks',entity);task.update(state='unknown',python_exit_confirmed=True,exit_confirmed=False)
    identity={'pid':111,'started_at':123.0}
    g={'id':new_id(),'state':'interrupted','native_dispatch_started':proof!='undispatched',
       'request_end_confirmed':proof=='request','process_identity':identity}
    task['model_calls'][0]['generation_id']=None if proof=='missing_generation' else g['id']
    task['model_calls'][0]['reserved_tokens']=78;task['model_usage']['tokens']=78
    p._put('tasks',task)
    runtime=SimpleNamespace(last_runtime={'exit_confirmed':proof in {'exact_process','different_process'},
        'process_identity':identity if proof=='exact_process' else {'pid':222,'started_at':124.0}})
    monkeypatch.setattr(p.service.local_ai,'generation',lambda _:deepcopy(g))
    monkeypatch.setattr(p.service.local_ai,'runtime_for',lambda _:runtime)
    recovered=ModelCalls(p)
    pending=recovered.reconcile_recovered();after=p._get('tasks',entity)
    assert not recovered.scopes
    assert after['model_usage']['tokens']==78
    if proof=='different_process':
        assert pending and after['state']=='unknown' and not after['exit_confirmed']
    else:
        assert not pending and after['state']=='interrupted' and after['exit_confirmed']
        assert after['model_calls'][0]['request_end_confirmed']
