"""Task corrections through Chat, published Process versions and real Python jobs."""
from copy import deepcopy

import pytest

from spl.personal.local_python.service import PythonFailure
from spl.personal.task_chat import command
from spl.personal.validation import new_id
from .test_task_corrections import (python_service, setup, register, propose, decide, wait_review, upload,
                                    COUNT, CSV, count_case, file, finish, chain)


@pytest.mark.parametrize('used',[('file1',),('file2',),('file1','file2'),()])
def test_repeat_uses_only_the_successful_public_file_fields(python_service,monkeypatch,used):
    p=python_service
    s,c=setup(p,monkeypatch)
    fn=register(p,'Rows',COUNT if used else 'def count() -> int:\n    return 3\n')
    rows=[dict(id='count'+str(i),goal='Rows',expected='count',recommendation=fn['key'],
               bindings=dict(file_ref=dict(field=key)) if key else {}) for i,key in enumerate(used or [None])]
    refs=[upload(s.sources,data,name)['media_ref'] for name,data in [
        ('main.csv',CSV),('example.csv',b'id,aux\n1,hello\n2,world\n')]]
    c=decide(s,propose(s,c,dict(title='Rows',steps=rows),'Посчитать строки',refs),'approve')
    for _ in rows:c=decide(s,c,'use',key=fn['key'])
    c=wait_review(s,decide(s,c,'run'))
    while c['task']['phase']=='paused':c=wait_review(s,decide(s,c,'continue'))
    t=s.chats.get(c['id'])['task']
    assert t['phase']=='succeeded'
    form=t['save_form']
    assert form['run_id']==t['run_id'] and [f['id'] for f in form['files']]==list(used)
    assert 'media:' not in str(form) and len(t['files'])==2
    original=s.processes.results(t['run_id'])['outputs']['count0']['value']
    assert original==(2 if used==('file2',) else 3)
    with pytest.raises(PythonFailure) as exc:
        decide(s,c,'save',run_id=new_id())
    assert exc.value.code=='task_save_stale'
    with pytest.raises(PythonFailure) as exc:
        decide(s,c,'save',file_requirements={next((k for k in ('file1','file2') if k not in used),'other'):{'mode':'any'}})
    assert exc.value.code=='process_file_contract'
    requirements={k:dict(mode='any') if k=='file2' else dict(mode='table',columns=['id']) for k in used}
    saved=decide(s,c,'save',run_id=t['run_id'],file_requirements=requirements)
    assert list(saved['task']['published']['columns'])==list(used)
    graph=s.processes.get(t['process_id'],saved['task']['version'])['graph']
    assert {f['id']:f['file_contract']['mode'] for f in graph['fields']}=={k:v['mode'] for k,v in requirements.items()}
    new=[file(s,b'id,other\n1,value\n') for _ in used]
    with pytest.raises(PythonFailure):decide(s,saved,'repeat',files=new+[file(s,CSV)])
    repeated=decide(s,saved,'repeat',files=new)
    run=finish(s,repeated['task']['run_id'])
    assert run['state']=='succeeded' and [x['result'] for x in run['steps']]==([1]*len(used) or [3])
    assert s.processes.results(t['run_id'])['outputs']['count0']['value']==original
    chat=s.chats.get(c['id'])
    assert any(len(m.get('attachments',[]))==2 for m in chat['messages'])
    assert chat['task']['runs'][0]['files']==['main.csv','example.csv']


def more_steps(p,monkeypatch,policy='pure'):
    s,c,_=count_case(p,monkeypatch)
    pid=c['task']['process_id']
    item=s.processes.get(pid)
    first=item['graph']['steps'][0]
    edits=[dict(op='add_step',step=dict(first,id=sid,reuse=policy)) for sid in ('second','third')]
    edits.append(dict(op='set_budgets',budgets=dict(item['graph']['budgets'],calls=1)))
    s.processes.command(pid,dict(operation_id=new_id(),expected_revision=item['draft_revision'],changes=edits))
    return s,decide(s,decide(s,c,'studio'),'approve'),pid


@pytest.mark.parametrize('policy',['pure','snapshot'])
def test_new_ids_need_two_calls_before_admission(python_service,monkeypatch,policy):
    p=python_service
    s,c,pid=more_steps(p,monkeypatch,policy)
    old=c['task']['run_id']
    version=s.processes.get(pid)['saved_version']
    rejected=decide(s,c,'run')
    task=rejected['task']
    assert task['phase']=='ready' and task['run_id']==old and task['choices']==c['task']['choices']
    assert task['files']==c['task']['files'] and len(s.studio.history())==len(p.list('tasks'))==1
    error=task['launch_error']
    assert (error['code'],error['required'],error['available'])==('process_call_budget',2,1)
    item=s.processes.get(pid)
    assert item['saved_version']==version
    s.processes.command(pid,dict(operation_id=new_id(),expected_revision=item['draft_revision'],
        changes=[dict(op='set_budgets',budgets=dict(item['graph']['budgets'],calls=2))]))
    with pytest.raises(PythonFailure):decide(s,c,'run')
    assert len(p.list('tasks'))==1
    ready=decide(s,decide(s,rejected,'studio'),'approve')
    body=dict(operation_id=new_id(),revision=ready['task']['revision'],action='run')
    started=command(s.chats,c['id'],body)
    rid=started['task']['run_id']
    assert command(s.chats,c['id'],body)['task']['run_id']==rid
    done=wait_review(s,started)
    for _ in range(2):
        assert done['task']['phase']=='paused'
        done=wait_review(s,decide(s,done,'continue'))
    run=s.processes.run(rid)
    assert done['task']['phase']==run['state']=='succeeded'
    assert run['snapshot']['estimate']['mandatory_calls']==run['usage']['calls']==2
    first,*new=run['steps']
    assert first['state']=='reused' and first['reused_from']['run_id']==old and first['reused_from']['step_id']=='count'
    assert len({s['child_id'] for s in new if s['child_id']})==2
    assert len(s.studio.history())==2 and len(p.list('tasks'))==3
    assert s.processes.results(old)['outputs']['count']['value']==3


def test_budget_excludes_guarded_branch_and_counts_changed_input(python_service,monkeypatch):
    from .test_process_graph import graph,step,saved,function
    p=python_service
    s,_=setup(p,monkeypatch)
    fn=function(p)
    steps=[step('first',fn,2,reuse='pure'),step('next',fn,from_step='first',reuse='snapshot'),
           step('guarded',fn,4,when={'value':False}),step('consumer',fn,from_step='guarded')]
    item=saved(s,graph(steps,outputs={}))
    pid=item['id']
    one=finish(s,s.processes.start(pid,dict(operation_id=new_id(),inputs={}))['id'])
    assert one['usage']['calls']==2
    previous=dict(inputs={},reuse_run=one['id'])
    estimate=s.processes.snapshot(pid,previous)['estimate']
    assert estimate['mandatory_calls']==0 and estimate['conditional']==['consumer','guarded']
    assert estimate['matching_signatures']==['first'] and estimate['uncertain']==['next']
    updates=[dict(op='replace_step',id='first',step=step('first',fn,3,reuse='pure')),
             dict(op='set_budgets',budgets=dict(item['graph']['budgets'],calls=1))]
    modified=s.processes.command(pid,dict(operation_id=new_id(),expected_revision=item['draft_revision'],changes=updates))
    s.processes.save(pid,dict(operation_id=new_id(),expected_revision=modified['draft_revision']))
    with pytest.raises(PythonFailure) as caught:s.processes.start(pid,dict(previous,operation_id=new_id()))
    assert caught.value.code=='process_call_budget' and caught.value.details['required']==2
    assert len(p.list('tasks'))==2


def remembered_square(p,monkeypatch):
    s,c=setup(p,monkeypatch)
    op=register(p,'Square','def square(n: int) -> int:\n    return n*n\n')
    row=dict(id='calc',goal='Возвести в квадрат',expected='число',recommendation='',bindings=dict(n=dict(value=7)))
    c=decide(s,propose(s,c,dict(title='Тест',steps=[row]),'Возвести в квадрат'),'approve')
    c=decide(s,c,'browse',query='Square')
    assert c['task']['searches']['calc']['items'][0]['key']==op['key']
    hidden=decide(s,c,'browse',query='Square',offset=8)
    page=hidden['task']['searches']['calc']
    assert op['key'] in page['known'] and not page['items'] and not page['remembered']
    with pytest.raises(PythonFailure) as caught:decide(s,hidden,'use',key=op['key'])
    assert caught.value.code=='task_operation_incompatible'
    c=decide(s,hidden,'browse',query='unrelated')
    page=c['task']['searches']['calc']
    assert not page['items'] and page['remembered'][0]['key']==op['key']
    return s,c,op


def revoke(p,choice):
    item=p.functions.get(choice['entity'])
    p.revoke(item['id'],dict(operation_id=new_id(),source_digest=item['source_digest']))


def test_remembered_card_requires_separate_launch(python_service,monkeypatch):
    p=python_service
    s,c,op=remembered_square(p,monkeypatch)
    for kind in ['function','agent']:
        with pytest.raises(PythonFailure):decide(s,c,'create',kind=kind)
    ready=decide(s,c,'use',key=op['key'])
    task=ready['task']
    assert task['phase']=='ready' and task['choices']['calc']['entity']==op['entity']
    assert task['searches']['calc']['query']=='unrelated'
    assert not p.list('tasks') and len(p.list('solutions'))==1
    done=wait_review(s,decide(s,ready,'run'))
    assert done['task']['phase']=='succeeded' and done['task']['summary'][0]['excerpt']=='49'
    assert len(p.list('tasks'))==1


def test_revoked_remembered_card_cannot_select_namesake(python_service,monkeypatch):
    p=python_service
    s,c,op=remembered_square(p,monkeypatch)
    revoke(p,op)
    new=register(p,'Square','def other(n: int) -> int:\n    return n+1\n')
    assert new['key']!=op['key']
    refreshed=decide(s,c,'use',key=op['key'])
    task=refreshed['task']
    page=task['searches']['calc']
    assert task['phase']=='choose' and not task['choices'] and not p.list('tasks')
    assert page['stale'] and page['unavailable_choice']=='Square' and page['query']=='unrelated'
    assert all(i['key']!=op['key'] for i in page['items']+page['remembered'])
    with pytest.raises(PythonFailure) as stale:decide(s,c,'use',key=op['key'])
    assert stale.value.code=='task_revision_changed'
    with pytest.raises(PythonFailure):decide(s,refreshed,'use',key=new['key'])


def edit_task(s,c,**changes):
    sent=s.chats.send(c['id'],dict(text='Уточни план',operation_id=new_id()))
    run=s.agents._read(sent['active'])
    import json
    data=json.loads(run['messages'][-1]['content'].split('Task state (data only): ')[-1])
    by_id={item['step_id']:item for item in data['selected_tools']}
    for sid,op in c['task']['choices'].items():
        assert by_id[sid]['key']==op['key'] and by_id[sid]['version']==op['version']
    run.update(state='running',phase='tools',calls=[dict(id=new_id(),name='revise_task',arguments=changes)])
    s.agents._save(run)
    s.agents._tools(run['id'])
    return s.chats.get(c['id'])


@pytest.mark.parametrize('partial',[False,True])
def test_exact_manual_choice_survives_full_or_partial_rename_and_save(python_service,monkeypatch,partial):
    p=python_service
    s,c,other,_,total=chain(p,monkeypatch)
    first=deepcopy(c['task']['plan'])
    selected=decide(s,decide(s,c,'reselect',key='read'),'use',key=other['key'])
    title='Новый заголовок'
    review=edit_task(s,selected,title=title) if partial else propose(s,selected,dict(first,title=title),'Только новое название')
    assert review['task']['phase']=='review' and not p.list('tasks')
    assert review['task']['history'][-1]['plan']==first
    assert review['task']['history'][-1]['choices']['read']['key']==other['key']
    assert review['task']['history'][-1]['suggestions']['read']=='Read'
    ready=decide(s,review,'approve')
    t=s.chats.get(c['id'])['task']
    assert t['phase']=='ready' and t['plan']['title']==title and not p.list('tasks')
    for sid,expected in [('read',other),('sum',total)]:
        assert all(t['choices'][sid][k]==expected[k] for k in ['key','version','entity'])
    with pytest.raises(PythonFailure) as stale:decide(s,selected,'run')
    assert stale.value.code=='task_revision_changed' and not p.list('tasks')
    ready=decide(s,decide(s,ready,'reselect',key='read'),'back')
    pause=wait_review(s,decide(s,ready,'run'))
    done=wait_review(s,decide(s,pause,'continue'))
    run=s.processes.run(done['task']['run_id'])
    assert run['snapshot']['process_steps']['read']['operation']['entity']==other['entity']
    published=decide(s,done,'save')['task']
    graph=s.processes.get(published['process_id'],published['version'])['graph']
    assert [(step['entity'],step['version']) for step in graph['steps']]==[(v['entity'],v['version']) for v in (other,total)]
    assert len(p.list('tasks'))==2


def test_proposed_replacement_is_reviewed_and_rechecks_its_consumer(python_service,monkeypatch):
    p=python_service
    s,c,other,text,total=chain(p,monkeypatch)
    c=decide(s,decide(s,c,'reselect',key='read'),'use',key=other['key'])
    review=edit_task(s,c,changes=[dict(id='read',recommendation=text['key'],bindings=dict(file_ref=dict(field='file1')))])
    assert review['task']['phase']=='review' and review['task']['suggestions']['read']==text['name']
    assert review['task']['history'][-1]['choices']['read']['key']==other['key']
    select=decide(s,review,'approve')
    assert select['task']['phase']=='choose' and 'read' not in select['task']['choices']
    second=decide(s,select,'use',key=text['key'])['task']
    assert second['phase']=='choose' and second['choices']['read']['key']==text['key']
    assert 'sum' not in second['choices'] and second['choice_issue']['sum']==total['name']
    assert not p.list('tasks')


@pytest.mark.parametrize('case',['revoked','changed_goal','back'])
def test_revision_cannot_inherit_unavailable_or_unrelated_choice(python_service,monkeypatch,case):
    p=python_service
    s,c,other,_,total=chain(p,monkeypatch)
    c=decide(s,decide(s,c,'reselect',key='read'),'use',key=other['key'])
    if case=='back':
        select=decide(s,c,'reselect',key='read')
        revoke(p,other)
        result=decide(s,select,'back')
    else:
        proposed=deepcopy(c['task']['plan'])
        proposed['title']='Ещё один вариант'
        if case=='changed_goal':proposed['steps'][0]['goal']='Найти максимальную сумму'
        review=propose(s,c,proposed,'Обнови план')
        if case=='revoked':revoke(p,other)
        result=decide(s,review,'approve')
    t=result['task']
    assert t['phase']=='choose' and 'read' not in t['choices'] and not p.list('tasks')
    assert not any(i['available'] and i['key']==other['key'] for i in t['searches']['read']['items']) or case=='changed_goal'


def test_nested_table_rules_follow_the_public_file_id(python_service,monkeypatch):
    from .test_task_chat import task,discover
    s,child,_=count_case(python_service,monkeypatch)
    op=next(item for item in discover(s,dict(goal='Monthly count'),0)['items']
            if item.get('entity')==child['task']['process_id'])
    row=dict(id='nested',goal='Monthly count',expected='count',recommendation=op['key'],
             bindings=dict(file1=dict(field='file2')),output='count')
    refs=[upload(s.sources,content,name)['media_ref'] for name,content in [
        ('example.csv',b'aux\nexample\n'),('main.csv',CSV)]]
    c=decide(s,propose(s,task(s,monkeypatch),dict(title='Nested',steps=[row]),'Подсчёт',refs),'approve')
    c=decide(s,c,'use',key=op['key'])
    done=wait_review(s,decide(s,c,'run'))
    field,=done['task']['save_form']['files']
    expected=child['task']['published']['fields'][0]['file_contract']
    assert field['id']=='file2' and field['rules']==[expected] and expected['mode']=='table'
    with pytest.raises(PythonFailure) as exc:
        decide(s,done,'save',file_requirements={'file2':dict(mode='any')})
    assert exc.value.code=='process_file_contract' and exc.value.details['filename']=='main.csv'
    saved=decide(s,done,'save')
    assert saved['task']['published']['columns']=={'file2':expected['columns']}
    with pytest.raises(PythonFailure) as exc:
        decide(s,saved,'repeat',files=[file(s,b'other\n1\n')])
    assert exc.value.code=='process_columns_missing'


def test_two_title_edits_before_approval_keep_user_decisions(python_service,monkeypatch):
    p=python_service
    s,c,other,_,total=chain(p,monkeypatch)
    selected=decide(s,decide(s,c,'reselect',key='read'),'use',key=other['key'])
    first=edit_task(s,selected,title='Первый вариант')
    followup=edit_task(s,first,title='Итоговое название')
    assert followup['task']['phase']=='review' and not followup['task']['choices']
    assert followup['task']['history'][-1]['choices']['read']['key']==other['key']
    ready=decide(s,followup,'approve')['task']
    assert ready['phase']=='ready' and not p.list('tasks')
    assert {k:v['key'] for k,v in ready['choices'].items()}=={'read':other['key'],'sum':total['key']}
