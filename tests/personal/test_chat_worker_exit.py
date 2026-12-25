"""A draft may reference a gap. A failed controller must release its chat."""
import os
from pathlib import Path

import pytest
from spl.personal import agents, task_lineage
from spl.personal.task_chat import checked_plan
from spl.personal.local_python.service import PythonFailure
from .test_task_fixes4 import python_service, setup, register, send, step, plan, call, act


def test_draft_dependency_is_provisional_and_concrete_ports_are_checked(python_service,monkeypatch):
    s,c=setup(python_service,monkeypatch)
    op=register(python_service,'Plus','def plus(n: int) -> int:\n    return n+1\n')
    opts={op['key']:op}
    first=step(0)
    edge={'step':{'id':'s0','output':'result'}}
    consumer=dict(step(1,n=edge),recommendation=op['key'],depends=['s0'])
    draft=checked_plan(plan(first,consumer),[],opts,service=s)
    assert not draft['steps'][0]['recommendation']
    assert draft['steps'][1]['bindings']['n']==edge
    # A provisional binding is never a grant for selecting an executable step.
    assert not task_lineage.allows({'kind':'function'},'n',edge,{'s0':None})
    real=dict(step(0,n={'value':2}),recommendation=op['key'])
    wrong=dict(consumer,bindings={'n':{'step':{'id':'s0','output':'bogus'}}})
    with pytest.raises(PythonFailure) as exc:
        checked_plan(plan(real,wrong),[],opts,service=s)
    assert 'unknown_port' in {v['code'] for v in exc.value.details['issues']}
    assert not python_service.list('tasks') and not s.studio.history()


@pytest.mark.parametrize('fault',[AttributeError,RuntimeError,IndexError])
def test_runner_crash_closes_chat_without_replaying(python_service,monkeypatch,fault):
    if os.environ.get('EXPECTED_SRC'):
        assert Path(agents.__file__).is_relative_to(os.environ['EXPECTED_SRC'])
    s,c=setup(python_service,monkeypatch)
    key=send(s,c,'Составь план проверки')
    a=s.agents
    a._update(key,phase='tools',calls=[call('plan_task',**plan(step(0)))],tool_index=0)
    def fail(entity):
        raise fault('private details')
    monkeypatch.setattr(a,'_tools',fail)
    with pytest.raises(fault,match='private details'):
        a._runner(key)
    r=a._read(key)
    assert r['state']=='failed' and r['end_confirmed'] and not r['active']
    assert key not in a.running and key not in a.threads
    assert r['failure_code']=='agent_worker_failed' and 'private details' not in str(r)
    for _ in range(2):
        saved=s.chats.get(c['id'])
        assert not saved['active'] and saved['messages'][-1]['state']=='failed'
    assert not python_service.list('tasks')
    assert send(s,c,'Другая проверка')!=key


def test_unproven_worker_end_keeps_handle_and_never_retries(python_service,monkeypatch):
    s,c=setup(python_service,monkeypatch)
    key=send(s,c,'Составь план')
    a=s.agents
    handle={'kind':'native','id':key}
    def fail(entity):
        a._update(entity,active=handle)
        raise RuntimeError('broken')
    monkeypatch.setattr(a,'_model',fail)
    monkeypatch.setattr(a,'_end_active',lambda k: False)
    with pytest.raises(RuntimeError,match='broken'):
        a._runner(key)
    r=a._read(key)
    assert r['state']=='unknown' and not r['end_confirmed'] and r['active']==handle
    assert not s.chats.get(c['id'])['active'] and not python_service.list('tasks')


def test_five_step_task_chat_gap_stays_a_draft(python_service,monkeypatch):
    s,c=setup(python_service,monkeypatch)
    op=register(python_service,'Plus','def plus(n: int) -> int:\n    return n+1\n')
    rows=[step(0)]
    for i in range(1,5):
        edge={'step':{'id':'s'+str(i-1),'output':'result'}}
        rows.append(dict(step(i,n=edge),recommendation=op['key'],depends=[edge['step']['id']]))
    key=send(s,c,'Составь план вычислений')
    r=act(s,key,call('plan_task',**plan(*rows)))
    assert r['state']=='succeeded' and r['end_confirmed']
    view=s.chats.get(c['id'])
    assert not view['active'] and view['task']['phase']=='review'
    assert len(view['task']['plan']['steps'])==5 and not view['task']['plan']['steps'][0]['recommendation']
    assert not s.studio.history() and not python_service.list('tasks')
