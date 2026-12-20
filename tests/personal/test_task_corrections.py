"""Owner decisions against the installed Studio and Chat services, with an inert planner."""
from copy import deepcopy
import sys

import pytest

from spl.personal.local_python.service import PythonFailure
from spl.personal.task_chat import command
from spl.personal.validation import new_id
from .test_task_chat import task, python_service, source, discover, upload, propose, decide, wait_review, finish

CSV=b'id,name\n1,apple\n2,pear\n3,plum\n'
COUNT="""def rows(file_ref: str) -> int:
    import csv
    from splime_task import client
    with client.artifacts.open(file_ref, 'r') as stream:
        return sum(1 for row in csv.reader(stream))-1
"""


def setup(p,monkeypatch):
    s=p.service
    c=task(s,monkeypatch)
    p.setup({'operation_id':new_id()})
    monkeypatch.setattr(p.environment,'function',lambda _:(sys.executable,[],None))
    return s,c


def register(p,name,code):
    f=p.save(source(source=code,name=name,side_effects=False))
    p.approve(f['id'],{'operation_id':new_id(),'source_digest':f['source_digest']})
    return next(x for x in discover(p.service,dict(goal=name),0)['items'] if x.get('entity')==f['id'])


def file(s,data):
    return upload(s.sources,data,'данные.csv')['media_ref']


def count_case(p,monkeypatch,**overrides):
    s,c=setup(p,monkeypatch)
    f=register(p,'Rows',COUNT)
    row=dict(id='count',goal='Rows',expected='count',recommendation=f['key'],bindings=dict(file_ref=dict(field='file1')))
    plan=dict(title='Check count',steps=[row])
    c=decide(s,propose(s,c,plan,'Сколько строк?',[file(s,CSV)]),'approve')
    c=decide(s,c,'use',key=f['key'])
    c=wait_review(s,decide(s,c,'run'))
    assert c['task']['phase']=='succeeded' and c['task']['summary'][0]['excerpt']=='3'
    c=decide(s,c,'save',name='Monthly count',**overrides)
    return s,decide(s,c,'pin'),plan


def budget_case(p,m):
    s,c,_=count_case(p,m)
    entity=c['task']['process_id']
    item=s.processes.get(entity)
    first=dict(item['graph']['steps'][0],reuse='never')
    edits=[dict(op='replace_step',id=first['id'],step=first),dict(op='add_step',step=dict(first,id='second')),
           dict(op='set_budgets',budgets=dict(item['graph']['budgets'],calls=1))]
    s.processes.command(entity,dict(operation_id=new_id(),expected_revision=item['draft_revision'],changes=edits))
    return s,decide(s,decide(s,c,'studio'),'approve'),entity


def test_budget_repair_reopens_same_chat_and_runs_once(python_service,monkeypatch):
    p=python_service
    s,c,entity=budget_case(p,monkeypatch)
    prior=c['task']['run_id']
    rejected=decide(s,c,'run')
    t=s.chats.get(c['id'])['task']
    assert t['phase']=='ready' and t['version']==2 and t['files']==c['task']['files']
    assert t['launch_error']['code']=='process_call_budget'
    assert (t['launch_error']['required'],t['launch_error']['available'])==(2,1)
    assert len(p.list('tasks'))==1 and len(s.studio.history())==1
    item=s.processes.get(entity)
    s.processes.command(entity,dict(operation_id=new_id(),expected_revision=item['draft_revision'],
        changes=[dict(op='set_budgets',budgets=dict(item['graph']['budgets'],calls=2))]))
    with pytest.raises(PythonFailure):decide(s,c,'run')
    fixed=decide(s,decide(s,rejected,'studio'),'approve')
    assert not fixed['task'].get('launch_error')
    paused=wait_review(s,decide(s,fixed,'run'))
    assert paused['task']['phase']=='paused' and len(p.list('tasks'))==2
    done=wait_review(s,decide(s,paused,'continue'))
    assert done['task']['phase']=='succeeded' and len(p.list('tasks'))==3
    assert len({step['child_id'] for step in done['task']['summary']})==2
    assert s.processes.results(prior)['outputs']['count']['value']==3


def test_old_starting_requires_positive_refusal(python_service,monkeypatch):
    s,c,entity=budget_case(python_service,monkeypatch)
    v=s.processes.save(entity,dict(operation_id=new_id(),expected_revision=c['task']['draft_revision']),exploratory=True)
    saved=s.chats._read(c['id'])
    t=saved['task']
    t.update(phase='starting',version=v['saved_version'],launch=dict(inputs=t['inputs'],version=v['saved_version'],operation_id=new_id()))
    t.pop('launch_protocol',None)
    s.chats._save(saved)
    fixed=s.chats.get(c['id'])
    assert fixed['task']['phase']=='ready' and fixed['task']['launch_error']['required']==2
    assert decide(s,decide(s,fixed,'cancel'),'new')['task']['phase']=='new'
    assert len(python_service.list('tasks'))==1


@pytest.mark.parametrize('accepted',[False,True])
def test_unknown_and_lost_response_never_redispatch(python_service,monkeypatch,accepted):
    s,c,_=count_case(python_service,monkeypatch)
    calls=[]
    start=s.processes.start
    def lost(entity,launch):
        calls.append(launch)
        if accepted:
            original=s.processes._record
            def lose_outer(*args):
                raise TimeoutError
            monkeypatch.setattr(s.processes,'_record',lose_outer)
            try:start(entity,launch)
            finally:monkeypatch.setattr(s.processes,'_record',original)
        raise TimeoutError
    monkeypatch.setattr(s.processes,'start',lost)
    body=dict(action='repeat',revision=c['task']['revision'],operation_id=new_id(),files=[file(s,CSV)])
    first=command(s.chats,c['id'],body)
    second=command(s.chats,c['id'],body)
    if accepted:
        rid=s.studio.read('studio-operation/'+body['operation_id'])['id']
        assert first['task']['run_id']==second['task']['run_id']==rid
        assert finish(s,rid)['state']=='succeeded' and len(python_service.list('tasks'))==2
    else:
        assert decide(s,second,'resume')['task']['phase']=='starting'
        with pytest.raises(PythonFailure):decide(s,s.chats.get(c['id']),'new')
        assert len(s.studio.history())==1 and len(python_service.list('tasks'))==1
    assert len(calls)==1


def test_published_process_survives_trial_and_pin(python_service,monkeypatch):
    from spl.personal.home_actions import home
    s,c,plan=count_case(python_service,monkeypatch)
    process=c['task']['process_id']
    def versions(q=''):
        return [x['version'] for x in s.processes.operation_index(q) if x.get('entity')==process]
    assert versions()==[2]
    c=decide(s,propose(s,c,dict(plan,title='Try a new name'),'Другое название'),'approve')
    c=wait_review(s,decide(s,c,'run'))
    assert c['task']['version']==3 and versions()==versions('Monthly')==[2] and not versions('Try')
    c=decide(s,c,'save',name='Accepted name')
    assert versions()==versions('Accepted name')==[4] and not versions('Monthly')
    assert s.processes.get(process,2)['name']=='Monthly count'
    pin=next(i for i in home(s)['items'] if i['kind']=='process' and i['id']==process)
    assert (pin['version'],pin['title'],pin['status'])==(2,'Monthly count','ready')


def test_incompatible_names_and_types_prevent_use(python_service,monkeypatch):
    p=python_service
    s,c=setup(p,monkeypatch)
    wrong=register(p,'Rows','def rows(n: int) -> int:\n    return n\n')
    typed=register(p,'Rows','def rows(file_ref: int) -> int:\n    return file_ref\n')
    valid=register(p,'Rows',COUNT)
    row=dict(id='size',goal='Rows',expected='Rows',recommendation='',output='result',
             bindings=dict(file_ref=dict(field='file1')))
    c=decide(s,propose(s,c,dict(title='Check',steps=[row]),'Rows',[file(s,CSV)]),'approve')
    choices=c['task']['searches']['size']['items']
    assert choices[0]['key']==valid['key']
    for op,kind in [(wrong,'missing'),(typed,'wrongType')]:
        item=next(i for i in choices if i['key']==op['key'])
        assert item['match']=='incompatible' and not item['available'] and item['issues'][0]['kind']==kind
        with pytest.raises(PythonFailure) as error:decide(s,c,'use',key=op['key'])
        assert error.value.code=='task_operation_incompatible'
    assert decide(s,c,'use',key=valid['key'])['task']['phase']=='ready'


@pytest.mark.parametrize('kind',['function','agent'])
def test_manual_match_and_refusal_proof(python_service,monkeypatch,kind):
    from spl.personal.task_creation import guard
    from spl.personal.agents import StopAgent
    p=python_service
    s,c=setup(p,monkeypatch)
    op=register(p,'Square','def square(n: int) -> int:\n    return n*n\n')
    row=dict(id='calc',goal='Возвести в квадрат',expected='число',recommendation='',bindings=dict(n=dict(value=7)))
    c=decide(s,propose(s,c,dict(title='Тест',steps=[row]),'Возвести в квадрат'),'approve')
    c=decide(s,c,'browse',query='Square')
    page=c['task']['searches']['calc']
    assert page['count']==page['usable_count']==1 and page['status']!='absent'
    assert page['items'][0]['key']==op['key']
    for q,offset in [('Square',8),('missing',0),('',0)]:
        c=decide(s,c,'browse',query=q,offset=offset)
        assert c['task']['searches']['calc']['usable_count']>=1
        with pytest.raises(PythonFailure):decide(s,c,'create',kind=kind)
    assert len(s.agents.history())==1
    selected=decide(s,c,'create',kind=kind,decline_reuse=True,proof=c['task']['searches']['calc']['proof'])
    active=s.agents._read(selected['active'])
    grant=active['chat_context']['authoring']
    assert grant['declined'] and grant['kind']==kind
    assert [x['function']['name'] for x in active['pinned']['schemas']]==[{'agent':'spl_propose_agent','function':'propose_function'}[kind]]
    guard(s,grant)
    register(p,'Change','def change(n: int) -> int:\n    return n+1\n')
    with pytest.raises(StopAgent):guard(s,grant)
    assert not p.list('tasks') and not s.agents.list()


def chain(p,monkeypatch):
    s,c=setup(p,monkeypatch)
    original=register(p,'Read',COUNT)
    similar=register(p,'Read new',COUNT.replace('def rows','def count'))
    text=register(p,'Read text','def read(file_ref: str) -> str:\n    return "one"\n')
    total=register(p,'Total','def total(n: int) -> int:\n    return n + 1\n')
    rows=[dict(id='read',goal='Read',expected='number',recommendation=original['key'],bindings=dict(file_ref=dict(field='file1'))),
          dict(id='sum',goal='Total',expected='result',recommendation=total['key'],bindings=dict(n=dict(step=dict(id='read',output='result'))))]
    c=decide(s,propose(s,c,dict(title='Data',steps=rows),'Count',[file(s,CSV)]),'approve')
    for op in [original,total]:c=decide(s,c,'use',key=op['key'])
    return s,c,similar,text,total


def test_change_first_step_preserves_only_compatible_choices(python_service,monkeypatch):
    s,c,similar,text,total=chain(python_service,monkeypatch)
    before=c['task']
    c=decide(s,c,'reselect',key='read')
    assert c['task']['replacing']['affected']==['sum']
    c=decide(s,c,'use',key=similar['key'])
    assert c['task']['phase']=='ready' and c['task']['choices']['sum']['key']==total['key']
    c=decide(s,decide(s,c,'reselect',key='read'),'use',key=text['key'])
    t=c['task']
    assert t['files']==before['files'] and t['goal']==before['goal']
    assert t['phase']=='choose' and list(t['choices'])==['read']
    assert not next(i for i in t['searches']['sum']['items'] if i['key']==total['key'])['available']


@pytest.mark.parametrize('strict',[False,True])
def test_chat_and_saved_process_share_one_contract(python_service,monkeypatch,strict):
    p=python_service
    choice={'mode':'table','columns':['name']} if strict else {'mode':'any'}
    s,c,_=count_case(p,monkeypatch,file_requirements={'file1':choice})
    t=c['task']
    entity=t['process_id']
    item=s.processes.get(entity,t['version'])
    fields=item['graph']['fields']
    contract=fields[0]['file_contract']
    assert contract['mode']==choice['mode'] and 'media:' not in str(item['graph'])
    assert s.processes.results(t['run_id'])['outputs']['count']['value']==3
    def direct(ref):
        return s.processes.start(entity,dict(operation_id=new_id(),version=t['version'],inputs={'file1':ref}))
    ref=file(s,b'id,title\n1,item\n')
    if strict:
        assert contract['columns']==['name'] and contract['options']['header_row']==0
        for send in [lambda:decide(s,c,'repeat',files=[ref]),lambda:direct(ref)]:
            with pytest.raises(PythonFailure) as exc:send()
            assert exc.value.code=='process_columns_missing'
            assert 'данные.csv' in exc.value.public_message and 'missing columns: name' in exc.value.public_message
            assert len(p.list('tasks'))==1 and len(s.studio.history())==1
            assert s.chats.get(c['id'])['task']['run_id']==t['run_id']
        with pytest.raises(PythonFailure) as exc:
            s.processes.command(entity,dict(operation_id=new_id(),expected_revision=item['draft_revision'],
                changes=[dict(op='set_fields',fields=[dict(fields[0],file_contract={'mode':'any'})])]))
        assert exc.value.code=='process_file_contract'
        ref=file(s,b'extra,name,id\n2,item,1\n')
    chat=decide(s,c,'repeat',files=[ref])
    saved=s.sources.save(dict(operation_id=new_id(),name='Replacement',kind='file',media_ref=ref,options={}))
    for rid in (chat['task']['run_id'],direct(dict(source_id=saved['id'],revision=saved['revision']))['id']):
        assert finish(s,rid)['state']=='succeeded'
        assert s.processes.results(rid)['outputs']['count']['value']==1
    assert s.processes.results(t['run_id'])['outputs']['count']['value']==3


def test_full_header_settings_and_unverified_data(python_service):
    from .test_sources import workbook
    from spl.personal.process_inputs import file_choice,validate_files
    s=python_service.service
    ref=upload(s.sources,workbook(),'two.xlsx')['media_ref']
    choice=file_choice(s,ref,{'source':{'options':{'sheet':'Second','header_row':0}}},None,None)
    assert choice['columns']==['Only header'] and choice['options']=={'sheet':'Second','header_row':0}
    raw='intro\n'+';'.join('c'+str(i) for i in range(130))+'\n'
    ref=file(s,raw.encode())
    opts=dict(separator=';',header_row=1)
    choice=file_choice(s,ref,{'source':{'options':opts}},dict(mode='table',columns=['c129']),None)
    assert choice['options']=={**opts,'encoding':'utf-8-sig'}
    fields=[dict(id='f',label='File',file_contract=choice)]
    validate_files(s,fields,{'f':ref})
    with pytest.raises(PythonFailure) as exc:
        validate_files(s,fields,{'f':file(s,b'intro\n"unterminated\n')})
    assert exc.value.code=='process_header_unverified' and 'missing columns' not in exc.value.public_message


def test_invalid_rows_skip_dependents_but_allow_independent_work(python_service,monkeypatch):
    from .test_process_graph import function,step,graph,saved
    p=python_service
    s,_=setup(p,monkeypatch)
    validate=register(p,'Check keys',"""def check(file_ref: str) -> int:
    import csv
    from splime_task import client
    with client.artifacts.open(file_ref,'r') as stream:
        ids=[r['id'] for r in csv.DictReader(stream)]
    if len(set(ids))!=len(ids):
        raise ValueError('Duplicate row identifier')
    return len(ids)
""")
    square=function(p)
    field=dict(id='file',label='Data',type='file',required=True,value_schema={'type':'string'},
               file_contract=dict(mode='table',format='delimited',columns=['id'],options=dict(header_row=0,separator=',',encoding='utf-8-sig')))
    rows=[dict(id='check',entity=validate['entity'],kind='function',bindings={'file_ref':{'field':'file'}}),
          step('first',square,from_step='check'),step('report',square,from_step='first'),step('independent',square,3)]
    item=saved(s,graph(rows,fields=[field]))
    started=s.processes.start(item['id'],dict(operation_id=new_id(),inputs={'file':file(s,b'id,name\n1,first\n1,duplicate\n')}))
    run=finish(s,started['id'])
    steps={r['id']:r for r in run['steps']}
    assert run['state']=='failed' and steps['check']['state']=='failed'
    assert steps['independent']['result']==9
    for sid in ['first','report']:
        assert steps[sid]['state']=='skipped_dependency' and steps[sid]['child_id'] is None
    assert len(p.list('tasks'))==2


def test_saved_scoring_graph_gates_training_and_renders_missing_rates(python_service,monkeypatch):
    import inspect
    from pathlib import Path
    from .test_process_graph import saved
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]/'qa/experiments/task074'))
    import check
    from synthetic import sample, as_csv
    p=python_service
    s,_=setup(p,monkeypatch)
    ids={}
    for label,fn in check.TOOLS:
        item=p.save(source(source=inspect.getsource(fn),name=label,side_effects=False))
        p.approve(item['id'],dict(operation_id=new_id(),source_digest=item['source_digest']))
        ids[fn.__name__]=item['id']
    item=saved(s,check.scoring_graph(ids))
    def start(raw,**values):
        request=dict(operation_id=new_id(),version=item['saved_version'],inputs=dict(file=file(s,raw),**values))
        return s.processes.start(item['id'],request)['id']
    raw,rows=sample(2)
    for minimum in [0,-1,1.5]:
        with pytest.raises(PythonFailure) as exc:
            start(raw,minimum=minimum)
        assert exc.value.code=='preset_invalid' and 'Минимум наблюдений' in exc.value.public_message
    with pytest.raises(PythonFailure) as exc:start(sample(2,omit='is_matured30')[0])
    assert exc.value.code=='process_columns_missing' and 'is_matured30' in exc.value.public_message
    assert not p.list('tasks') and not s.studio.history()
    invalid=[dict(a) for a in rows]
    invalid[1]['application_id']=invalid[0]['application_id']
    failed=finish(s,start(as_csv(invalid,2)))
    assert failed['state']=='failed' and len(p.list('tasks'))==1
    assert failed['steps'][0]['id']=='audit' and failed['steps'][0]['state']=='failed'
    assert all(r['state']=='skipped_dependency' and not r['child_id'] for r in failed['steps'][1:])
    def read(path):
        return s.processes.presentation(path.split('/')[2]) if path.endswith('/presentation') else s.processes.run(path.split('/')[2])
    for channel,minimum in [('app',20),('mobile',20),('all',500),('app',2000)]:
        current=[dict(a,channel=channel if a['channel']=='app' else a['channel']) for a in rows]
        rid=start(as_csv(current,2),**({} if minimum==20 else {'minimum':minimum}))
        run=finish(s,rid)
        assert run['state']=='succeeded',[(r['id'],r.get('error')) for r in run['steps']]
        result=check.check_result(read,rid,2,5,rows=current,minimum=minimum)
        assert len({step['child_id'] for step in result['jobs']})==5


def test_named_parameter_survives_save_and_repeat(python_service,monkeypatch):
    p=python_service
    s,c=setup(p,monkeypatch)
    f=register(p,'Double','def double(count: int) -> int:\n    return count*2\n')
    step=dict(id='first',goal='Double',expected='number',recommendation=f['key'],bindings=dict(count=dict(value=20)))
    c=decide(s,propose(s,c,dict(title='Double',steps=[step]),'Double twenty'),'approve')
    ready=decide(s,c,'use',key=f['key'])
    done=wait_review(s,decide(s,ready,'run'))
    assert done['task']['phase']=='succeeded'
    for labels in [{'wrong.count':'Пример'},{'first.count':'  '}]:
        with pytest.raises(PythonFailure):decide(s,done,'save',parameters=['first.count'],parameter_labels=labels)
    saved=decide(s,done,'save',parameters=['first.count'],parameter_labels={'first.count':'Количество строк'})
    t=saved['task']
    graph=s.processes.get(t['process_id'],t['version'])['graph']
    field=graph['fields'][0]
    assert field['label']=='Количество строк' and field['default']==20 and field['value_schema']['type']=='integer'
    assert graph['steps'][0]['bindings']['count']==dict(field=field['id'])
    repeated=decide(s,saved,'repeat',files=[],parameters={field['id']:12})
    assert finish(s,repeated['task']['run_id'])['steps'][0]['result']==24
