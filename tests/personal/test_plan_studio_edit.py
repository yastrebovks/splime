from copy import deepcopy
import pytest
from spl.personal import task_process,task_projection
from spl.personal.task_discovery import project
from spl.personal.dialogue import resolve
from spl.personal.local_python.service import PythonFailure
from .test_task_corrections import python_service,decide,setup,register
from .test_task_fixes4 import capture,send
from .test_process_graph import graph,saved

@pytest.mark.parametrize('legacy',[False,True,'retry'])
def test_studio_edit_and_approval(python_service,monkeypatch,legacy):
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
    if legacy:
        chat=s.chats._read(c['id'])
        for row in chat['task']['plan']['steps']:
            row.update(goal=choices[row['id']]['name'],expected='text, json_text')
            row.pop('depends')
        s.chats._save(chat)
    profile=s.local_ai.profile
    monkeypatch.setattr(s.local_ai,'profile',lambda *a,**kw:dict(profile(*a,**kw),structured_output=True))
    edit=dict(stage='summary',role='report',action='update',after='',goal='Включить записи со статусом Архив в конец списка',
              expected='Новые заявки, затем архивные заявки',sources=[])
    correction='Включи записи со статусом Архив в конец списка.'
    if legacy=='retry':
        from .test_task_fixes4 import retry_body
        from spl.personal.task_chat import command
        wrong=dict(edit,goal='Исключить записи со статусом Архив')
        rejected=dict(result=dict(question='',edits=[wrong],suggestions=[]))
        capture(s,monkeypatch,[deepcopy(rejected) for i in range(3)])
        key=send(s,view,correction)
        s.agents._loop(key)
        view=s.chats.get(c['id'])
        assert view['task']['phase']=='clarify' and 'replan' in view['recovery']['actions']
        assert view['recovery']['issues'][0]['code']=='semantic_discard'
        assert view['recovery']['issues'][0]['step_number']==2
        assert view['task']['plan']['steps'][-1]['bindings']==last['bindings']
        assert not s.studio.history()
        body=retry_body(s,view)
    wire=capture(s,monkeypatch,[dict(result=dict(question='',edits=[edit],suggestions=[])),
                                  dict(result=dict(verdict='consistent',discrepancies=[]))])
    if legacy=='retry':
        key=command(s.chats,c['id'],body)['active']
        assert command(s.chats,c['id'],body)['active']==key
    else:
        key=send(s,view,correction)
    s.agents._loop(key)
    reviewed=s.chats.get(c['id'])
    t=reviewed['task']
    run=s.agents._read(key)
    assert len(wire)==2 and t['phase']=='review', (len(wire),t['phase'],run.get('error'),run.get('plan_diagnostic'))
    assert run['chat_context']['studio_draft']
    assert not t.get('validation_error')
    new=task_process.studio_draft(s,t)
    assert new['steps'][1]['bindings']['task']==dict(value=edit['goal']+'\n'+edit['expected'])
    assert new['steps'][1]['bindings']['events']==last['bindings']['events']
    ready=decide(s,reviewed,'approve')
    if ready['task']['phase']=='choose':
        ready=decide(s,ready,'helper',model=c['model'],model_revision=choices['summary']['version'])
    assert ready['task']['phase']=='ready' and not ready['task'].get('validation_error')
    assert task_process.preview(s,ready['task'])['steps'][1]['bindings']==new['steps'][1]['bindings']
    assert s.processes.get(proc['id'])['graph']['steps']==steps
    assert not s.studio.history() and not python_service.list('tasks')
    broken=deepcopy(ready['task'])
    broken['plan']['steps'][1]['depends']=[]
    with pytest.raises(PythonFailure) as err:task_process.studio_draft(s,broken)
    assert err.value.code=='task_studio_edit'
