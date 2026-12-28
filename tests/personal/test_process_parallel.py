"""Bounded branches use the real Python executor and durable Studio receipts."""
import sys
import time
import pytest
from .test_process_graph import python_service, source, saved, graph, step, finish, PythonFailure, new_id


def make(service, code, effects=False):
    item = service.save(source(source=code, side_effects=effects))
    return service.approve(item['id'], {'operation_id':new_id(),'source_digest':item['source_digest']})


def branch(p, monkeypatch, effects=False):
    p.setup({'operation_id':new_id()})
    monkeypatch.setattr(p.environment,'function',lambda _: (sys.executable,[],None))
    producer=make(p,'''def train(n: int) -> int:
    import time
    print(time.monotonic())
    time.sleep(0.8)
    print(time.monotonic())
    if n < 0:
        raise ValueError('bad dataset')
    return n * n
''',effects)
    compare=make(p,'''def best(a: int, b: int) -> int:
    return max(a, b)
''')
    return [step('left',producer,2),step('right',producer,3),
            dict(id='join',kind='function',entity=compare['id'],bindings={
            k:{'step':{'id':sid,'output':'result'}} for k,sid in [('a','left'),('b','right')]})]


@pytest.mark.parametrize('case',['parallel','default','effect','error','cancel'])
def test_join(python_service,monkeypatch,case):
    p=python_service
    s=p.service
    steps=branch(p,monkeypatch,case=='effect')
    if case=='error': steps[0]['bindings']['n']['value']=-1
    item=saved(s,graph(steps))
    args={'operation_id':new_id()}
    if case!='default':args['parallelism']=2
    r=s.processes.start(item['id'],args)
    assert r['id']==s.processes.start(item['id'],args)['id']
    if case=='cancel':
        for _ in range(2):s.studio.tick()
        assert all(x['child_id'] for x in s.processes.run(r['id'])['steps'][:2])
        s.processes.cancel(r['id'])
    done=finish(s,r['id'])
    a,b,j=done['steps']
    if case=='cancel':
        assert done['state']=='cancelled' and not j['child_id']
        assert all(p.task(x['child_id'])['exit_confirmed'] for x in (a,b))
        return
    assert (b['started_at']<a['finished_at']) == (case not in ('effect','default'))
    if case=='error':
        assert b['result']==9 and j['state']=='skipped_dependency' and not j['child_id']
        return
    assert done['state']=='succeeded' and j['result']==9
    assert j['started_at']>=max(a['finished_at'],b['finished_at'])
    assert done['usage']['calls']==3
    if case=='parallel':
        left,right=[p.task(x['child_id']) for x in (a,b)]
        intervals = [list(map(float,r['stdout'].split())) for r in (left,right)]
        print('timings',intervals)
        assert max(a for a,b in intervals)<min(b for a,b in intervals)


def test_limits(python_service,monkeypatch):
    p=python_service
    item=saved(p.service,graph(branch(p,monkeypatch)))
    for bad in [0,True,5,'2',-3,None,1.5]:
        with pytest.raises(PythonFailure,match='process_parallelism'):
            p.service.processes.snapshot(item['id'],{'parallelism':bad})


def test_scheduling_cap_and_review(python_service,monkeypatch):
    p=python_service
    s=p.service
    steps=branch(p,monkeypatch)
    steps.insert(2,{**steps[0],'id':'third'})
    item=saved(s,graph(steps))
    with pytest.raises(PythonFailure,match='process_parallelism'):
        s.processes.snapshot(item['id'],{'parallelism':2,'step_review':True})
    with pytest.raises(PythonFailure,match='process_parallelism'):
        s.processes.snapshot(item['id'],{'parallelism':2},scheduled=True)
    r=s.processes.start(item['id'],{'operation_id':new_id(),'parallelism':2})
    done=finish(s,r['id'])
    assert done['state']=='succeeded'
    assert done['usage']['calls']==4
    for step_run in done['steps']:
        assert sum(other['started_at']<=step_run['started_at']<other['finished_at'] for other in done['steps'])<=2
