"""Fixes9. Inputs and expectations live outside the installed package."""
from copy import deepcopy
import json
from pathlib import Path
import pytest

from spl.personal import task_turn,task_changes,task_drafts,task_dialogue,task_protocol
from spl.personal.local_python.service import PythonFailure
from .test_task_fixes8 import context,check,part
from .test_task_fixes7 import draft

DATA=json.loads((Path(__file__).resolve().parent/'fixtures'/'task_fixes9.json').read_text())
CASES={case['id']:case for case in DATA['cases']}


@pytest.mark.parametrize('variant,operation,n',[
    (0,'divide','2'),(1,'divide','2'),(2,'divide','2'),(3,'subtract','2'),(4,'set','2'),
    (5,'multiply','2'),(6,'decrease_percent','10'),(7,'divide','2'),(8,'divide','2')])
def test_arithmetic(variant,operation,n):
    msg,expected=CASES['arithmetic']['variants'][variant]
    ctx=context('book',msg)
    if operation!='set':assert task_turn.needs_interpretation(draft(),msg)
    if operation=='divide':
        for wrong in ('set','multiply'):
            with pytest.raises(PythonFailure):check(ctx,part(wrong,'group_rule',n))
    assert check(ctx,part(operation,'group_rule',n))['task_conditions'][0]['value']==expected


def test_points_and_integer():
    p=dict(value=20,type='integer',unit='%')
    for text,op,v in [('Снизь на 10 %.','decrease_percent',18),('Уменьши на 10 п.п.','points',10)]:
        assert task_changes.amount('p1',text,part(op,'price','10'),p)==v
    ctx=context('book','Уменьши минимум вдвое.')
    ctx['parameters'][0]['value']=21
    c=part('divide','group_rule','2')
    result=check(ctx,c)
    assert result['clarify'] and result['rounding']==['10','11']
    with pytest.raises(PythonFailure):task_changes.amount('p1','Раздели на 0',dict(c,operand='0'),p)
    with pytest.raises(PythonFailure):task_changes.amount('p1','Измени с 15 на 2',dict(c,action='set'),p)
    assert task_changes.amount('p1','Умножь на 0',dict(c,action='multiply',operand='0'),p)==0


def test_reference_and_undo():
    from spl.personal.task_inputs import working,difference
    files=[dict(field=key,name='данные.xlsx',ref=str(i)) for i,key in enumerate(('orders','prices'))]
    task=dict(draft(),files=files,history=[],requests=[],answers=[],accepted=1)
    task_drafts.begin(task)
    task['draft_files']=deepcopy(files)
    task['draft_files'][1].update(ref='changed')
    assert [d['field'] for d in difference(files,working(task))]==['prices']
    task_drafts.undo(task,True)
    assert task['files']==files and working(task)==files


from .test_task_corrections import setup,register,python_service,decide,propose,wait_review
from .test_task_fixes4 import capture
from spl.personal.validation import new_id


def test_wrong_subset():
    from spl.personal import task_selection as selection
    rows=[dict(code=code,team=team,value=v) for code,team,v in CASES['wrong_subset']['rows']]
    scope=selection.selection('p1','team = B',['team'],[],[dict(field='team',operator='eq',value='B')])
    actual=selection.rows_for(rows,{},scope)
    assert [r['code'] for r in actual]==CASES['wrong_subset']['expect']['ids']
    step=dict(id='x')
    run=dict(snapshot=dict(graph=dict(task_context=dict(policy=dict(outputs=dict(x=dict(selection=scope)))))))
    spec=dict(argument='source')
    for wrong in (rows[:2],[rows[2],rows[2]],actual[::-1],rows):
        with pytest.raises(ValueError):selection.prove(run,step,dict(state='succeeded',actual_input={'source':wrong},function_arguments={'source':wrong}),actual,spec)
        with pytest.raises(ValueError):selection.prove(run,step,dict(state='reused',selection_proof=selection.evidence(wrong,scope)),actual,spec)
    proof=selection.prove(run,step,dict(state='succeeded',actual_input={'source':actual},function_arguments={'source':actual}),actual,spec)
    assert proof['count']==2
    filters=[dict(field='value',operator='ge',value='4'),dict(field='team',operator='ne',value='A')]
    scope=selection.selection('p1','value >= 4 except team A',['team','value'],[],filters)
    assert selection.rows_for(rows+[dict(value=None,team='B')],{},scope)==actual


def test_segments_function(python_service,monkeypatch):
    s,c=setup(python_service,monkeypatch)
    data=DATA['contexts']['text']['input']
    op=register(python_service,'Excerpts','''def excerpts(source: dict, speaker: str, first: str, last: str, a: int, b: int) -> dict:
    selected=[row for row in source["items"] if row["speaker"]==speaker]
    return dict(segments=[row["id"] for row in selected],title=first[:a],caption=last[:b])
''')
    values={'source':{'items':data},'speaker':'B','first':'Длинный заголовок для публикации','last':'Изначальная подпись к публикации'}
    params=[dict(id=k,subject='length',label=label,result=k,scope='part',type='integer',value=20,consumers=[])
            for k,label in [('caption','Лимит подписи'),('title','Лимит заголовка')]]
    row=dict(id='part',goal='Собрать реплики B',expected='Реплики B в исходном порядке с заголовком и подписью',
             bindings={k:dict(value=v) for k,v in values.items()},recommendation=op['key'])
    c=propose(s,c,dict(title='Подборка',steps=[row],parameters=params),'Собери реплики B в исходном порядке, заголовок и подпись до 20 символов.')
    ready=decide(s,decide(s,c,'approve'),'use',key=op['key'])
    assert ready['task']['phase']=='ready'
    profile=s.local_ai.profile
    monkeypatch.setattr(s.local_ai,'profile',lambda *a,**kw:dict(profile(*a,**kw),structured_output=True))
    phrase=CASES['segments']['turns'][2]['text']
    def edit():
        intents=[dict(v,citation=t,filters=[]) for v,t in zip([part('subtract','title','8'),part('keep')],phrase.split('. ') )]
        wire=capture(s,monkeypatch,[dict(result=dict(intents=intents,question='',decision=''))])
        c=s.chats.send(ready['id'],dict(text=phrase,operation_id=new_id()))
        s.agents._loop(c['active'])
        assert len(wire)==1 and 'intents' in wire[0]['schema']['properties']
        return s.chats.get(c['id'])
    back=decide(s,edit(),'undo')
    assert [p['value'] for p in back['task']['conditions']]==[20,20]
    result=wait_review(s,decide(s,decide(s,edit(),'approve'),'run'))
    run=s.processes.run(result['task']['run_id'])
    assert run['snapshot']['effective_parameters']==dict(part=dict(a=12,b=20))
    assert run['steps'][0]['result']==dict(segments=[1,3],title=values['first'][:12],caption=values['last'][:20])


def test_ledger_function(python_service,monkeypatch):
    s,c=setup(python_service,monkeypatch)
    op=register(python_service,'Group ratio','''def ratio(source: dict, days: int) -> dict:
    rows=[r for r in source["items"] if r["issued"] and r["day"+str(days)]]
    base=sum(r["amount"] for r in rows)
    return dict(rate=sum(r["paid"] for r in rows)/base if base else None)
''')
    param=dict(id='window',scope='rate',label='Горизонт',type='integer',value=30,consumers=[dict(step='rate',input='days')])
    row=dict(id='rate',goal='Сопоставить величины',expected='Показатель для выбранных записей',recommendation=op['key'],
             bindings=dict(source=dict(value=dict(items=DATA['contexts']['ledger']['rows'])),days=dict(value=30)))
    c=propose(s,c,dict(title='Показатель',steps=[row],parameters=[param]),'Вычисли показатель по выбранным записям.')
    ready=decide(s,decide(s,c,'approve'),'use',key=op['key'])
    for days,expected in [(30,0.3125),(5,0.4)]:
        if days==5:ready=decide(s,decide(s,done,'parameter',parameter='window',patch={'value':5}),'approve')
        done=wait_review(s,decide(s,ready,'run'))
        run=s.processes.run(done['task']['run_id'])
        assert run['steps'][0]['result']['rate']==expected
        assert run['snapshot']['effective_parameters']['rate']['days']==days

@pytest.mark.parametrize('text,action,expected',[
    ('Сократи длительность в 4 раза','divide',5),
    ('Сделай длительность в 4 раза меньше','divide',5),
    ('Сократи длительность на 4','subtract',16),
    ('Сократи длительность до 4','set',4)])
def test_fresh_language(text,action,expected):
    ctx=context('media',text)
    result=check(ctx,part(action,'clip','4'))
    assert [p['value'] for p in result['task_conditions']]==[expected,8,20]


def test_independent_error_and_fresh_selection():
    from spl.personal import task_selection as sel
    from types import SimpleNamespace
    msg='Добавь медиану latency только для группы K'
    ctx=context('book',msg,'latency')
    ctx['outline']['inputs'][0]['column_names'].append('zone')
    ctx['prior_policy']=dict(groups=['zone'])
    ctx['interpret'].update(original=msg,decisions=[])
    wrong=dict(part('create',field='latency',method='median',source='prepared'),citation=msg,
               filters=[dict(field='zone',operator='eq',value='L')])
    run=dict(id='r',chat_context=ctx,independent={'p1':wrong})
    result=task_dialogue.resolve(SimpleNamespace(_update=lambda *a,**kw:None),run,dict(question='',intents=[wrong]))
    with pytest.raises(PythonFailure):task_changes.compile_turn(ctx,result,dict(response_language='ru'))
    rows=[dict(zone=z,latency=n) for z,n in zip('LKKLLK',[4,2,19,22,17,9])]
    good=sel.selection('p1',msg,['latency','zone'],['zone'],[dict(field='zone',operator='eq',value='K')])
    assert [row['latency'] for row in sel.rows_for(rows,{},good)]==[2,19,9]


def test_history_and_language():
    from types import SimpleNamespace
    from spl.personal import task_observations as obs,dialogue
    ctx=context('book',CASES['history']['turns'][0]['text'])
    ctx['parameters'][0]['value']=35
    ctx['interpret']['run_refs']=[dict(number=i,id=str(i),process_id='proc') for i in range(1,4)]
    guard=dict(method='median',fields=['model1'],goal='Медиана model1')
    policy=dict(outputs=dict(metric=guard),fields=['model1','model2'])
    def run(key):
        step=dict(id='metric',state='succeeded',end_confirmed=True,result={'1':62,'2':69,'3':0}[key],
                  verified_output=dict(method='median',field='model1',count=42))
        return dict(id=key,snapshot=dict(process_id='proc',graph=dict(task_context=dict(policy=policy))),
                    state='cancelled' if key=='3' else 'succeeded',end_confirmed=True,steps=[step])
    service=SimpleNamespace(processes=SimpleNamespace(run=run))
    before=deepcopy(ctx)
    text=CASES['history']['turns'][0]['text']
    a,b=text.split('. ')
    x,facts=obs.read(service,ctx,dict(target='metric'),a,'ru')
    y,none=obs.read(service,ctx,dict(target=''),b,'ru')
    assert [f['value'] for f in facts]==[62,69] and 'остановлен' in y and not none and ctx==before
    assert obs.read(service,ctx,dict(target='metric'),a.replace('model1','model2'),'ru')[1]==[]
    def revoked(key):raise PythonFailure('permission',403,'Denied')
    service.processes.run=revoked
    assert obs.read(service,ctx,dict(target='metric'),a,'ru')[1]==[]
    texts=[v['text'] for v in CASES['languages']['turns']]
    current=dialogue.resolve(None,texts[0])
    for message in texts[1:]:
        current=dialogue.resolve(current,message)
        assert current['response_language']=='ru' and current['output_language']=='en' and current['output_scope']=='summary'
    ctx=context('media',texts[0])
    ctx['interpret'].update(passages=dict(p1=texts[0].split(',')[0],p2='сохрани их количество',p3=texts[0].split('. ')[1]),
                             run_refs=[dict(id='1',number=1,process_id='proc')])
    service.processes.run=lambda key:dict(run(key),steps=[dict(id='clip',state='succeeded',result=151,end_confirmed=True)])
    response,facts=obs.read(service,ctx,dict(target='clip'),texts[2],'ru')
    assert '151' in response and facts[0]['value']==151
    ctx['interpret']['answers']={'p3':response}
    result=check(ctx,part('divide','clip','2'),part('keep'),part('question','clip'))
    assert [p['value'] for p in result['task_conditions']]==[10,8,20] and '151' in result['explanation']


def test_identical_scalar_stops_dependency():
    from types import SimpleNamespace
    from spl.personal import task_ports,process_runtime,task_selection
    import time
    scope=task_selection.selection('p1','team = B',['team'],[],[dict(field='team',operator='eq',value='B')])
    rows=[dict(code=k,team=g,latency=n) for k,g,n in CASES['wrong_subset']['rows']]
    guard=dict(fields=['latency'],method='median',selection=scope,inputs=['prepare'])
    producer=dict(id='stat',kind='function',bindings=dict(source=dict(step=dict(id='prepare',output='result'))))
    operation=dict(kind='function',port_purposes={'$measure':dict(field='latency',argument='source',collection='records')})
    graph=dict(steps=[producer],task_context=dict(policy=dict(outputs=dict(stat=guard))))
    process_steps=dict(stat=dict(operation=operation,dependencies=['prepare']),consumer=dict(dependencies=['stat']))
    snap=dict(config=dict(steps=[producer],budgets=dict(seconds=60)),graph=graph,process_steps=process_steps,dialogue=dict(response_language='ru'))
    steps=[dict(id='prepare',state='succeeded',end_confirmed=True,result=dict(records=rows)),
           dict(id='stat',state='running',child_id='child'),dict(id='consumer',state='pending')]
    run=dict(id='job',snapshot=snap,steps=steps,usage=dict(tokens=0,calls=1),created_at=time.time(),cancel_requested=False,state='running')
    from statistics import median
    def result(chosen):
        value=median(r['latency'] for r in chosen)
        inputs=dict(source=dict(records=chosen))
        return dict(state='succeeded',result=value,actual_input=inputs,function_arguments=inputs,end_confirmed=True)
    good=result(task_selection.rows_for(rows,{},scope))
    wrong=result(rows[:2])
    assert good['result']==wrong['result']
    task_ports.measure_result(run,producer,good)
    assert good['verified_output']['count']==2
    steps[1].update(actual_input=wrong['actual_input'],function_arguments=wrong['function_arguments'])
    studio=SimpleNamespace(active={'job'},write=lambda *a:None,_status=lambda *a:wrong,
             service=SimpleNamespace(media=SimpleNamespace(bind=lambda output,*a,**kw:output)))
    process_runtime.tick_run(studio,run)
    process_runtime.tick_run(studio,run)
    assert steps[1]['error_code']=='task_output_unverified' and steps[2]['state']=='skipped_dependency'
    assert run['usage']['calls']==1 and run['state']=='failed'


def test_compound_property_requires_matching_owner_and_citation():
    msg='Уменьши длину заголовка на 3 символа.'
    ctx=context('editorial',msg)
    ctx['interpret'].update(original=msg,decisions=[])
    run=dict(chat_context=ctx)
    command=dict(part('subtract','calc','3',component='title',source='calc'),filters=[],citation=msg)
    for wrong in [dict(command,component='caption'),dict(command,source='doc'),dict(command,target='doc')]:
        with pytest.raises(PythonFailure):
            values=task_dialogue.resolve(None,run,dict(intents=[wrong],question=''))
            check(ctx,*values.values())
    values=task_dialogue.resolve(None,run,dict(intents=[command],question=''))
    assert [p['value'] for p in check(ctx,*values.values())['task_conditions']]==[17,20]


def test_question_labels_resolve_only_local_references():
    from .test_chat_ui2 import js
    js(r"""const {questionCard,readableQuestion}=await import(ROOT_URI+'/chat-question.js');
const task={plan:{steps:[{id:'stage2',goal:'Изменить формат'}]},conditions:[{id:'limit1',label:'Длина строки'}],files:[{header:{columns:['limit2']}}]};
const q={id:'x',kind:'question',question:'Сократить limit1 для этапа stage2?'};
const current={task,dialogue:{response_language:'ru'}};
const html=questionCard({approval_run:{pending:q}},{current});
if(!html.includes('Длина строки')||!html.includes('Изменить формат')||html.includes('stage2'))throw Error('Unresolved reference');
if(!q.question.includes('stage2')||readableQuestion(current,'«stage2» limit2')!=='«stage2» limit2')throw Error('Changed owner data');
""")


def test_restore_deferred_steps_retains_new_output():
    msg=CASES['scoped_measure']['turns'][0]['text']
    ctx=context('book',msg)
    ctx['outline']['inputs'][0]['column_names'].append('TrafficType')
    ctx['prior_policy']=dict(groups=['TrafficType'])
    ctx['interpret']['passages']={'p1':msg}
    proposed=check(ctx,part('create',source='prepared',method='median',field='model2',
                             filters=[dict(field='TrafficType',operator='eq',value='B')]))
    old=deepcopy(ctx['previous_plan'])
    old['steps'].append(dict(id='deferred',role='other',goal='Проверка',expected='Проверено',bindings={},depends=[]))
    task=dict(plan=proposed['task_plan'],conditions=proposed['task_conditions'],policy=proposed['task_policy'],
              edition=3,history=[dict(edition=1,plan=old,conditions=ctx['parameters'])],
              selection=dict(original=1,stages={}),dialogue=dict(response_language='ru'))
    plan,params=task_drafts.restore(task)
    assert {s['id'] for s in plan['steps']}=={s['id'] for s in task['plan']['steps']}|{'deferred'}
    assert 'TrafficType' in plan['requirements']['columns']['book']
