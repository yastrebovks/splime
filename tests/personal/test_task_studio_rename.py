"""Chat edits of reviewed Studio drafts. Real Personal jobs, controlled planner."""
from copy import deepcopy

import pytest

from spl.personal.local_python.service import PythonFailure
from spl.personal.task_chat import command, same_data
from spl.personal.task_process import preview
from spl.personal.validation import new_id
from .test_task_corrections import python_service, count_case, register, decide, propose, wait_review, file
from .test_task_roundtrip import edit_task, more_steps


def change_draft(s,pid,*changes):
    item=s.processes.get(pid)
    return s.processes.command(pid,dict(operation_id=new_id(),expected_revision=item['draft_revision'],
                                        changes=list(changes)))


def guarded_plan(p,monkeypatch):
    s,c,_=count_case(p,monkeypatch)
    pid=c['task']['process_id']
    graph=s.processes.get(pid)['graph']
    add=register(p,'Adjust','def plus(n: int, delta: int) -> int:\n    return n+delta\n')
    other=register(p,'Adjust alternative','def shift(n: int, delta: int) -> int:\n    return n+delta+1\n')
    field=dict(id='offset',label='Поправка',type='number',value_schema={'type':'integer'},default=4)
    step=dict(id='disabled',kind='function',entity=add['entity'],version=add['version'],
              bindings=dict(n={'step':{'id':'count','output':'result'}},delta={'field':'offset'}),
              when={'value':False},reuse='never')
    change_draft(s,pid,dict(op='set_fields',fields=graph['fields']+[field]),dict(op='add_step',step=step),
                 dict(op='set_budgets',budgets=dict(calls=3,tokens=4096,seconds=90)))
    ready=decide(s,decide(s,c,'studio'),'approve')
    selected=decide(s,decide(s,ready,'reselect',key='disabled'),'use',key=other['key'])
    assert selected['task']['choices']['disabled']['entity']==other['entity']
    return s,selected,pid


def finish_review(s,c):
    c=wait_review(s,c)
    while c['task']['phase']=='paused':
        c=wait_review(s,decide(s,c,'continue'))
    assert c['task']['phase']=='succeeded'
    return c


def test_rename_keeps_guard_public_parameter_manual_choice_and_outputs(python_service,monkeypatch):
    p=python_service
    s,c,pid=guarded_plan(p,monkeypatch)
    before=preview(s,c['task'])
    step=before['steps'][-1]
    assert step['bindings']['delta']=={'field':'offset'} and step['reuse']=='never'
    assert step['when']=={'value':False} and list(before['outputs'])==['count']
    assert before['fields'][0]['file_contract']['mode']=='table'
    first=edit_task(s,c,title='Новое имя')
    plan=deepcopy(first['task']['plan'])
    plan['title']='Итоговое имя'
    row=plan['steps'][-1]
    row['bindings']=dict(reversed(list(row['bindings'].items())))
    review=propose(s,first,plan,'Поменяй только заголовок')
    assert review['task']['title_only'] and review['task']['phase']=='review'
    assert [h['plan']['title'] for h in review['task']['history'][-2:]]==[c['task']['plan']['title'],'Новое имя']
    ready=decide(s,review,'approve')
    assert ready['task']['phase']=='ready' and preview(s,ready['task'])==before
    assert ready['task']['choices']['disabled']['key']==c['task']['choices']['disabled']['key']
    assert len(s.studio.history())==len(p.list('tasks'))==1
    done=finish_review(s,decide(s,ready,'run'))
    run=s.processes.run(done['task']['run_id'])
    assert [r['state'] for r in run['steps']]==['reused','skipped_condition']
    assert run['usage']['calls']==0 and len(p.list('tasks'))==1
    saved=s.processes.get(pid,done['task']['version'])
    assert saved['name']==plan['title'] and before==saved['graph']==run['snapshot']['graph']
    # A successful commit advances the draft. The next rename must use that
    # exact recorded version, without losing the guard or the manual override.
    again=decide(s,edit_task(s,done,title='Следующее название'),'approve')
    assert preview(s,again['task'])==before
    final=finish_review(s,decide(s,again,'run'))['task']
    second=s.processes.run(final['run_id'])
    assert second['id']!=run['id'] and second['usage']['calls']==0
    assert second['steps'][-1]['state']=='skipped_condition' and len(p.list('tasks'))==1
    assert s.processes.get(pid,final['version'])['graph']==before
    assert s.processes.get(pid,done['task']['version'])['name']==plan['title']


@pytest.mark.parametrize('partial',[True,False],ids=['revise_task','plan_task'])
def test_rename_keeps_refused_studio_budget(python_service,monkeypatch,partial):
    p=python_service
    s,c,pid=more_steps(p,monkeypatch)
    old=c['task']['run_id']
    draft=s.processes.get(pid)
    before=preview(s,c['task'])
    rejected=decide(s,c,'run')
    title='Только название'
    plan=dict(c['task']['plan'],title=title)
    review=edit_task(s,rejected,title=title) if partial else propose(s,rejected,plan,'Новое имя')
    assert review['task']['studio_budgets']==before['budgets'] and review['task']['title_only']
    ready=decide(s,review,'approve')
    assert ready['task']['phase']=='ready' and preview(s,ready['task'])==before
    task=decide(s,ready,'run')['task']
    error=task['launch_error']
    assert error==rejected['task']['launch_error']
    assert (error['code'],error['required'],error['available'])==('process_call_budget',2,1)
    assert task['run_id']==old and task['phase']=='ready'
    assert s.processes.get(pid)==draft and len(s.studio.history())==len(p.list('tasks'))==1
    assert s.processes.results(old)['outputs']['count']['value']==3


def test_step_comparison_distinguishes_types_and_sequence():
    rows=[{'id':'a','bindings':{'n':{'value':1}}},{'id':'b','output':'result'}]
    assert same_data(rows,[dict(reversed(list(row.items()))) for row in rows])
    assert not same_data(rows,rows[::-1])
    for value in (True,1.0,'1'):
        assert not same_data(rows,[dict(rows[0],bindings={'n':{'value':value}}),rows[1]])


def test_stale_studio_revision_then_limit_repair_keeps_chat_title(python_service,monkeypatch):
    p=python_service
    s,c,pid=more_steps(p,monkeypatch)
    old=c['task']['run_id']
    refused=decide(s,c,'run')
    title='Строки по каналам'
    ready=decide(s,edit_task(s,refused,title=title),'approve')
    approved=preview(s,ready['task'])
    limits=dict(approved['budgets'],calls=2)
    modified=change_draft(s,pid,dict(op='set_budgets',budgets=limits))
    current=s.chats.get(c['id'])
    assert current['task']['revision']==ready['task']['revision']
    with pytest.raises(PythonFailure) as conflict:
        decide(s,current,'run')
    assert conflict.value.code=='process_conflict'
    assert s.processes.get(pid)==modified and s.chats.get(c['id'])['task']['run_id']==old
    review=decide(s,current,'studio')
    assert review['task']['phase']=='review' and review['task']['plan']['title']==title
    assert review['task']['studio_budgets']==limits and not review['task']['title_only']
    ready=decide(s,review,'approve')
    assert ready['task']['phase']=='ready' and ready['task']['run_id']==old
    assert preview(s,ready['task'])==dict(approved,budgets=limits)
    assert s.processes.get(pid)==modified and len(p.list('tasks'))==len(s.studio.history())==1
    request=dict(operation_id=new_id(),revision=ready['task']['revision'],action='run')
    started=command(s.chats,c['id'],request)
    done=finish_review(s,started)['task']
    run=s.processes.run(done['run_id'])
    assert command(s.chats,c['id'],request)['task']['run_id']==run['id']!=old
    assert run['state']=='succeeded' and run['usage']['calls']==2
    first,*rest=run['steps']
    assert first['state']=='reused' and first['reused_from']['run_id']==old
    assert [r['id'] for r in rest]==['second','third'] and len({r['child_id'] for r in rest if r['child_id']})==2
    saved=s.processes.get(pid,done['version'])
    assert saved['name']==title and saved['graph']==dict(approved,budgets=limits)
    assert len(s.studio.history())==2 and len(p.list('tasks'))==3
    assert s.processes.results(old)['outputs']['count']['value']==3


def test_title_and_real_parameter_edit_preserve_studio_wiring(python_service,monkeypatch):
    p=python_service
    s,c,_=count_case(p,monkeypatch)
    pid=c['task']['process_id']
    graph=s.processes.get(pid)['graph']
    op=register(p,'Add','def add(n: int, delta: int) -> int:\n    return n+delta\n')
    offset=dict(id='offset',label='Поправка',type='number',value_schema={'type':'integer'},default=1)
    calc=dict(id='add',kind='function',entity=op['entity'],version=op['version'],reuse='never',
              bindings={'n':{'step':{'id':'count','output':'result'}},'delta':{'field':'offset'}})
    change_draft(s,pid,dict(op='set_fields',fields=graph['fields']+[offset]),dict(op='add_step',step=calc),
                 dict(op='set_budgets',budgets=dict(calls=1,tokens=2048,seconds=60)))
    c=decide(s,decide(s,c,'studio'),'approve')
    before=preview(s,c['task'])
    review=edit_task(s,c,title='Добавить четыре',changes=[dict(id='add',bindings={'delta':{'value':4}})])
    assert not review['task']['title_only']
    ready=decide(s,review,'approve')
    expected=deepcopy(before)
    expected['fields'][-1]['default']=4
    assert preview(s,ready['task'])==expected
    # Refreshing just the limits must also keep this approved input edit.
    expected['budgets']['seconds']=75
    change_draft(s,pid,dict(op='set_budgets',budgets=expected['budgets']))
    ready=decide(s,decide(s,ready,'studio'),'approve')
    assert preview(s,ready['task'])==expected
    done=finish_review(s,decide(s,ready,'run'))
    run=s.processes.run(done['task']['run_id'])
    assert run['usage']['calls']==1 and run['steps'][1]['result']==7
    assert run['snapshot']['graph']==expected==s.processes.get(pid)['graph']


def test_unsafe_structural_edit_cannot_fall_back_to_chat_defaults(python_service,monkeypatch):
    p=python_service
    s,c,pid=more_steps(p,monkeypatch)
    original=s.processes.get(pid)
    replacement=deepcopy(c['task']['plan'])
    replacement['title']='Другой порядок'
    replacement['steps'].reverse()
    review=propose(s,c,replacement,'Поменяй только название')
    assert review['task']['validation_code']=='task_studio_edit' and not review['task']['title_only']
    with pytest.raises(PythonFailure) as exc:decide(s,review,'approve')
    assert exc.value.code=='task_studio_edit'
    assert s.processes.get(pid)==original and len(p.list('tasks'))==len(s.studio.history())==1
    assert decide(s,review,'studio')['task']['plan']['steps']==c['task']['plan']['steps']


def test_studio_revision_is_checked_again_at_commit(python_service,monkeypatch):
    p=python_service
    s,c,pid=guarded_plan(p,monkeypatch)
    approved=decide(s,edit_task(s,c,title='Изменить только имя'),'approve')
    original=s.processes.get(pid)
    write=s.processes.command
    concurrent=[]

    def change_between_preview_and_write(entity,body):
        other=dict(original['graph']['steps'][-1],when={'value':True})
        changed=write(entity,dict(operation_id=new_id(),expected_revision=original['draft_revision'],
                                  changes=[dict(op='replace_step',id='disabled',step=other)]))
        concurrent.append(changed)
        return write(entity,body)

    monkeypatch.setattr(s.processes,'command',change_between_preview_and_write)
    with pytest.raises(PythonFailure) as exc:decide(s,approved,'run')
    assert exc.value.code=='process_conflict' and concurrent==[s.processes.get(pid)]
    assert concurrent[0]['saved_version']==original['saved_version']
    assert len(s.studio.history())==len(p.list('tasks'))==1
    assert s.chats.get(c['id'])['task']['run_id']==c['task']['run_id']


def test_rename_with_new_attachment_recomputes_only_the_enabled_step(python_service,monkeypatch):
    p=python_service
    s,c,pid=guarded_plan(p,monkeypatch)
    old=c['task']['run_id']
    before=preview(s,c['task'])
    proposal=dict(c['task']['plan'],title='Подсчёт за новый месяц')
    review=propose(s,c,proposal,'Обновить название и данные',[file(s,b'id,name\n5,apple\n')])
    assert review['task']['files_changed'] and not review['task']['title_only']
    ready=decide(s,review,'approve')
    done=finish_review(s,decide(s,ready,'run'))
    run=s.processes.run(done['task']['run_id'])
    assert run['usage']['calls']==1 and run['steps'][0]['result']==1
    assert run['steps'][1]['state']=='skipped_condition' and s.processes.get(pid)['graph']==before
    assert s.processes.results(old)['outputs']['count']['value']==3
