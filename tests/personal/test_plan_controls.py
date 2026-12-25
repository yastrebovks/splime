from copy import deepcopy
import pytest
from spl.personal import task_process,task_projection
from spl.personal.task_discovery import project
from spl.personal.dialogue import resolve
from spl.personal.local_python.service import PythonFailure
from .test_task_corrections import python_service,decide,setup,register
from .test_task_fixes4 import capture,send
from .test_process_graph import graph,saved

def studio_task(python_service,monkeypatch):
    s,c=setup(python_service,monkeypatch)
    op=register(python_service,'Tickets','def read() -> str:\n    return "hold"\n')
    first=dict(id='read',kind='function',entity=op['entity'],version=op['version'],bindings={},reuse='never')
    last=dict(id='summary',kind='text',profile=c['model'],reuse='never',prompt='{{task}}\n{{events}}',
        bindings={'events':dict(step=dict(id='read',output='result')),
                  'task':dict(value='Удалить записи со статусом Архив\nСписок новых заявок')})
    proc=saved(s,graph([first,last],outputs=dict(text=dict(schema=dict(type='string'),binding=dict(step=dict(id='summary',output='text'))))))
    steps=s.processes.get(proc['id'])['graph']['steps']
    choices={v['id']:project(s,s.processes._describe(v)) for v in steps}
    rows=[dict(id=v['id'],role=role,goal=goal,expected=expected,bindings=deepcopy(v['bindings']),
               recommendation=choices[v['id']]['key'],depends=task_projection.dependencies(v['bindings']))
          for v,role,goal,expected in zip(steps,['prepare','report'],['Прочитать заявки','Удалить записи со статусом Архив'],
                                          ['Исходные записи','Список новых заявок'])]
    chat=s.chats._read(c['id'])
    owner='Собрать список заявок'
    chat['task'].update(phase='ready',edition=1,accepted=1,dialogue=resolve(locale='ru'),goal=owner,requests=[dict(text=owner)],
        choices=choices,plan=dict(title=owner,steps=rows),process_id=proc['id'],version=1,draft_revision=proc['draft_revision'])
    s.chats._save(chat)
    view=decide(s,s.chats.get(c['id']),'studio')
    assert [v['goal'] for v in view['task']['plan']['steps']]==[v['goal'] for v in rows]
    assert view['task']['plan']['steps'][-1]['depends']==['read']
    return s,c,view,proc,steps
from spl.personal import task_controls
from spl.personal.task_chat import command
from spl.personal.validation import new_id


@pytest.mark.parametrize('text,kind',[
    ('Все верно, приступай.','start'),('Всё верно! Приступайте к выполнению.','start'),
    ('Запусти план №6','start'),('да, запускай','start'),('выполни план','start'),
    ('Утверждаю','agree'),('Подтверждаю план','agree'),('Продолжай','start'),
    ('Looks good, go ahead.','start'),('Please run the plan','start'),
    ('Einverstanden','agree'),('Что сейчас происходит?','status'),('Status?','status'),
    ('Да, но поменяй формат',None),('Удали записи со словом «запусти»',None),
    ('Продолжай с новым файлом',None),('Запусти план и измени шаг 2',None),
    ('Все верно, добавь дату',None),('Не запускай',None),('foo.csv',None)])
def test_local_control(text,kind):
    data=dict(messages=[dict(role='user')],task=dict(plan=dict(title='t'),edition=7,accepted=7,revision=4,phase='ready'))
    old=deepcopy(data)
    assert task_controls.local_control(data,text)==bool(kind)
    if kind:
        meta=data['messages'][0].pop('task_control')
        assert meta['edition']==7 and meta['kind']==kind
        data['task']['revision']-=1
    assert data==old
    data['messages'][0]['attachments']=['file']
    assert not task_controls.local_control(data,text)
    data['messages'][0].pop('attachments')
    data['task']['plan']=None
    assert not task_controls.local_control(data,text)


def test_outcome_allowlist_and_step_numbers():
    rows=[dict(id='a',goal='a'),dict(id='b',goal='b')]
    attempt=dict(chat_context=dict(edition=9,previous_plan=dict(steps=rows)),
        task_plan=dict(steps=[rows[0],dict(id='b',goal='secret')]),
        state='succeeded',trace=[dict(type='model',prompt='secret'),dict(type='plan_repair')])
    assert task_controls.event(attempt)==dict(kind='edit',edition=10,changed=[2],count=2,repairs=1)
    attempt['chat_context']['authoring']=dict(step=dict(id='a',bindings={'secret':None}),kind='function')
    assert task_controls.event(attempt)==dict(kind='draft',edition=9,step_id='a',position=1,repairs=1)
    del attempt['chat_context']['authoring']
    attempt.update(state='failed',plan_diagnostic=dict(issues=[dict(code='language')]))
    assert task_controls.event(attempt)==dict(kind='edit',edition=9,repairs=1,reason='language')


def test_step_connection_guard():
    edge=dict(step=dict(id='producer',output='text'))
    graph=dict(steps=[dict(id='producer'),dict(id='consumer',when=edge)],outputs={})
    assert task_controls.mismatch(graph,dict(producer=dict(outputs=dict(result='array'))))==dict(
        position=1,consumer=2,kind='port',actual='array',expected='text')
    assert not task_controls.mismatch(graph,dict(producer=dict(outputs=dict(text='string'))))
    with pytest.raises(PythonFailure):
        task_controls.check_text(dict(kind='text',bindings={'data':edge},prompt='{{task}}'))


def test_control_repair_and_stale_guard(python_service,monkeypatch):
    s,c,view,proc,steps=studio_task(python_service,monkeypatch)
    chat=s.chats._read(c['id'])
    t=chat['task']
    t.update(phase='ready',accepted=t['edition'],validation_code='task_studio_edit',validation_error='Review')
    t['choices']['summary']=deepcopy(t['choices']['read'])
    t['studio_overrides']=['summary']
    t['plan']['steps'][1]['bindings']['task']={'value':'Только записи за сегодня'}
    s.chats._save(chat)
    def unexpected(*a,**kw):raise AssertionError('Model request or launch')
    monkeypatch.setattr(s.agents,'_launch',unexpected)
    view=s.chats.get(c['id'])
    initial=view['task_guidance']
    assert initial['restore']==[2] and initial['issue']['consumer'] is None
    with pytest.raises(PythonFailure) as bad:decide(s,view,'run')
    assert bad.value.code=='task_studio_edit'
    body=dict(operation_id=new_id(),text='Все верно, приступай.')
    result=s.chats.send(c['id'],body)
    assert result['messages'][-1]['task_control']['kind']=='start'
    assert not result['active']
    assert s.chats.send(c['id'],body)['messages']==result['messages']
    assert result['task']==dict(t,revision=t['revision']+1)
    assert 'task_guidance' not in s.chats._read(c['id'])
    with pytest.raises(PythonFailure) as stale:decide(s,result,'restore_helpers',proof=initial['proof'])
    assert stale.value.code=='task_revision_changed'
    with pytest.raises(PythonFailure) as wrong:decide(s,result,'restore_helpers',proof=result['task_guidance']['proof'],edition=t['edition']+1)
    assert wrong.value.code=='task_revision_changed'
    cmd=dict(action='restore_helpers',operation_id=new_id(),revision=result['task']['revision'],proof=result['task_guidance']['proof'])
    ready=command(s.chats,c['id'],cmd)
    assert command(s.chats,c['id'],cmd)['task']==ready['task']
    assert ready['task']['phase']=='ready' and not ready['task'].get('validation_error')
    assert ready['task']['decisions'][-1]['positions']==[2]
    assert 'restore' not in ready['task_guidance']
    restored=task_process.preview(s,ready['task'])['steps'][-1]
    assert restored['prompt']==steps[1]['prompt']
    assert restored['bindings']['task']=={'value':'Только записи за сегодня'}
    assert restored['bindings']['events']==steps[1]['bindings']['events']
    assert s.processes.get(proc['id'])['graph']['steps']==steps
    choose=decide(s,ready,'reselect',key='summary')
    assert choose['task_guidance']['ports']==['text'] and not choose['task_guidance'].get('restore')
    with pytest.raises(PythonFailure) as bad:decide(s,choose,'create',kind='function')
    assert bad.value.code=='task_output_required'
    assert not s.studio.history() and not python_service.list('tasks')
