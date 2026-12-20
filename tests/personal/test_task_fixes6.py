"""Cross-domain checks at the Personal planning and execution boundaries."""
from copy import deepcopy

import pytest

from spl.personal import task_conditions,task_ports
from spl.personal.local_python.service import PythonFailure
from .test_task_corrections import setup,register,file,python_service,decide,propose,wait_review

FILTER="""def groups(ref: str, a: int, b: int) -> dict:
    import csv
    from splime_task import client
    with client.artifacts.open(ref,'r') as stream:
        rows=[r for r in csv.DictReader(stream) if int(r['cost'])<=a]
    n=len(rows)
    rate=100*sum(int(r['ok']) for r in rows)/n if n>=b else None
    return dict(n=n,rate=rate,a=a)
"""
FIXED=FILTER.replace(', b: int','').replace('n>=b','n>=20')


def offer(p,m):
    s,c=setup(p,m)
    a=register(p,'Fixed',FIXED)
    b=register(p,'Adjustable',FILTER)
    content=b'cost,ok\n'+b'15,1\n'*4+b'15,0\n'*16+b'40,1\n'*10
    terms=dict(deliverables=['Доля событий'],columns={'file1':['cost','ok']},group_rule='При числе исходов меньше 20 долю не показывать')
    row=dict(id='rate',goal='Посчитать долю',expected='Доля событий',recommendation=a['key'],
             bindings=dict(ref=dict(field='file1'),a=dict(value=20)))
    price=dict(id='cost_limit',scope='rate',label='Максимальная цена',value=20,unit='₽',subject='cost',
               operator='le',effect='include',type='integer',consumers=[dict(step='rate',input='a')])
    c=propose(s,c,dict(title='Цены',steps=[row],parameters=[price],requirements=terms),
              'Цена до 20 рублей включительно. Если исходов меньше 20, скрой долю.',[file(s,content)])
    assert c['task']['phase']=='review'
    assert not c['task']['conditions'][1]['consumers']
    return s,c,a,b


def test_fixed_refusal(python_service,monkeypatch):
    s,c,a,b=offer(python_service,monkeypatch)
    updated=decide(s,c,'parameter',parameter='group_rule',patch={'value':50})
    assert updated['task']['plan']['steps'][0]['bindings']['a']=={'value':20}
    choice=decide(s,decide(s,updated,'approve'),'browse',query='')
    item=next(x for x in choice['task']['searches']['rate']['items'] if x['key']==a['key'])
    assert not item['available'] and item['issues'][0]['kind']=='parameterConflict'
    for action,args in [('use',dict(key=a['key'])),('parameter',dict(parameter='group_rule',patch=dict(consumers=[dict(step='rate',input='a')]))),('run',{})]:
        with pytest.raises(PythonFailure):decide(s,choice,action,**args)
    assert not s.studio.history() and not python_service.list('tasks')
    assert s.chats.get(c['id'])['task']['revision']==choice['task']['revision']


def test_replace_and_independent_limits(python_service,monkeypatch):
    s,c,a,b=offer(python_service,monkeypatch)
    choice=decide(s,decide(s,c,'approve'),'browse',query='')
    ready=decide(s,choice,'use',key=b['key'])
    for price,nmin,size,rate in [(20,20,20,20),(20,50,20,None),(20,20,20,20),(50,20,30,1400/30),(41,20,30,1400/30),(41,32,30,None)]:
        if ready['task']['phase']=='succeeded':
            for key,value in [('cost_limit',price),('group_rule',nmin)]:
                if next(p for p in ready['task']['conditions'] if p['id']==key)['value']!=value:
                    ready=decide(s,ready,'parameter',parameter=key,patch=dict(value=value))
            ready=decide(s,ready,'approve')
        assert ready['task']['phase']=='ready' and not ready['task'].get('validation_error')
        ready=wait_review(s,decide(s,ready,'run'))
        run=s.processes.run(ready['task']['run_id'])
        assert run['state']=='succeeded'
        assert run['snapshot']['effective_parameters']==dict(rate=dict(a=price,b=nmin))
        assert run['steps'][0]['result']==dict(n=size,a=price,rate=rate)
        assert all(p['evidence'][0]['operation']['entity']==b['entity'] for p in run['snapshot']['graph']['task_context']['parameters'])


def test_audio_units_and_consumers():
    params=[dict(id=k,label=k,type='integer',unit=unit,scope='audio',value=27,consumers=[dict(step='audio',input=k)])
            for k,unit in [('duration','s'),('amount','count')]]
    plan=dict(steps=[dict(id='audio',bindings={})],parameters=params)
    state=task_conditions.prepare(plan,[],1,'ru')
    task=dict(conditions=state,edition=1,plan=plan,dialogue=dict(response_language='ru'))
    result,_=task_conditions.edit(task,dict(parameter='duration',patch=dict(value=60)))
    assert result['steps'][0]['bindings']==dict(amount=dict(value=27),duration=dict(value=60))
    with pytest.raises(PythonFailure):
        task_conditions.edit(task,dict(parameter='duration',patch=dict(consumers=params[1]['consumers'])))


@pytest.mark.parametrize('space',[' ','\xa0','\u202f'])
def test_quantities(space):
    from spl.personal.task_numbers import parse,size
    assert parse('1'+space+'000')==1000
    assert parse('1'+space+'234,50')==1234.5
    assert size('меньше 1'+space+'000')==1000
    assert task_conditions.comparisons(['не дороже 1'+space+'000 рублей'])[0]['operator']=='le'
    assert task_conditions.comparisons(['дешевле 1'+space+'000 рублей'])[0]['value']==1000
    for raw in ('1 00','1,000','1 2','2.355','-inf','9007199254740992','0,1234567890123456789'):
        with pytest.raises(ValueError):parse(raw)
    assert parse('1,000',decimal='.')==1000


def test_draft_roundtrip(python_service,monkeypatch):
    from spl.personal.validation import new_id
    s,c,a,b=offer(python_service,monkeypatch)
    choice=decide(s,decide(s,c,'approve'),'browse',query='')
    ready=decide(s,choice,'use',key=b['key'])
    def local(text):
        c=s.chats.send(ready['id'],dict(operation_id=new_id(),text=text))
        assert not c['active']
        return c
    ambiguous=local('Измени 20 на 50')
    assert len(ambiguous['task']['unresolved']['options'])==2
    with pytest.raises(PythonFailure):decide(s,ambiguous,'run')
    decide(s,ambiguous,'withdraw')
    assert local('Что будет, если поставить 50?')['task']['phase']=='ready'
    assert local('Не меняй минимум')['task']['phase']=='ready'
    bad=local('Поставь минимум 45 секунд.')
    assert bad['task']['unresolved']['reason']=='unit'
    decide(s,bad,'withdraw')
    wrong=local('Измени минимум с 12 на 50')
    assert wrong['task']['unresolved']['reason']=='previous'
    decide(s,wrong,'withdraw')
    changed=local('Измени минимум наблюдений с 20 на 50. Больше ничего не меняй.')
    assert changed['task']['plan']['steps'][0]['bindings']['b']=={'value':50}
    next_draft=decide(s,changed,'parameter',parameter='group_rule',patch={'value':'35'})
    assert next_draft['task']['last_change']['items'][0]['before']['value']==50
    assert next_draft['task']['parameter_changes']['items'][0]['before']['value']==20
    with pytest.raises(PythonFailure):decide(s,changed,'approve')
    previous=decide(s,next_draft,'undo')
    assert previous['task']['plan']==changed['task']['plan']
    returned=local('Лучше 20.')
    assert returned['task']['parameter_changes']['affected']==[]
    original=decide(s,returned,'discard')
    assert original['task']['choices']==ready['task']['choices'] and not s.studio.history()
    assert original['task']['requests']==ready['task']['requests']


def test_evidence_before_review():
    from spl.personal import task_semantics as semantics,task_outline
    info=dict(goal='Сравни доли по отделу.',answers=[dict(id='decision',question='Как считать?',
              text='Считай сумму done делённую на сумму total. При нулевой сумме заказов показатель не определён.')],
              corrections=[],inputs=[dict(field='f',column_names=['done','total','отделу'])],stages=[])
    row=dict(id='r',role='compute',depends=[],goal='Посчитать долю',expected='Сумма total / сумма done',bindings={})
    plan=dict(steps=[row],requirements=task_outline.conditions(info,[row]))
    policy=semantics.evidence(info,plan['requirements'])
    assert policy['ratio']['numerator']=='done' and policy['ratio']['denominator']=='total'
    with pytest.raises(PythonFailure):semantics.verify(plan,policy)
    semantics.project(plan,info,'ru')
    assert 'done / сумма total' in row['expected']
    row.update(role='train',depends=[])
    with pytest.raises(PythonFailure):semantics.verify(plan,policy)
    row.update(role='compare',expected='Пороги 0…1 с шагом 0,05')
    policy.update(features=['chance'],thresholds=dict(interval=None))
    assert ('r','unsupported_scale') in semantics.inspect(plan,policy)
    policy.update(ranges={'chance':[0.1,0.95]},range_source='sample')
    assert ('r','unverified_scale') in semantics.inspect(plan,policy)
    policy.update(range_source='complete')
    semantics.verify(plan,policy)
    assert task_outline.data(dict(goal='Выбрать',answers=[dict(id='answer',question='Первый или второй?',text='Второй')]),[])['answers'][0]['question']=='Первый или второй?'


def test_insert_rewire():
    from spl.personal.task_patch import apply
    document=dict(steps=[dict(id='start',role='prepare',depends=[],goal='Read',expected='Text',bindings={}),
                         dict(id='end',role='report',depends=['start'],goal='Write',expected='Notes',bindings={})])
    ctx=dict(previous_plan=document,outline=dict(corrections=['Add a translation step.']))
    change=dict(action='add',stage='',role='other',after='start',goal='Translate',expected='Translation',sources=['start'])
    updated=apply(ctx,dict(edits=[change]))
    assert len(updated['steps'])==3 and len(document['steps'])==2
    assert updated['steps'][1]['id'] not in ('','start','end')
    rewire=dict(change,action='update',stage='end',sources=['@added'],goal='',expected='')
    result=apply(ctx,dict(edits=[change,rewire]))
    assert result['steps'][-1]['depends']==[result['steps'][1]['id']]
    with pytest.raises(PythonFailure):apply(ctx,dict(edits=[rewire,change]))
    with pytest.raises(PythonFailure):apply(ctx,dict(edits=[dict(change,sources=['end'])]))


def test_legacy_group_subject_has_no_effect():
    old=dict(id='group_rule',unit='count',operator='lt',effect='suppress',value=20,
             scope='n',consumers=[dict(step='n',input='a')])
    modern=dict(old,subject='count')
    plan=dict(steps=[dict(id='n',bindings={})])
    assert not task_conditions.changes(plan,[old],[modern])['affected']
    assert task_conditions.changes(plan,[old],[dict(modern,value=50)])['affected']==['n']
    def signature(record):
        return task_conditions.signature(dict(task_context=dict(parameters=[record])),dict(id='n',kind='function'))
    assert signature(old)==signature(modern)
    assert signature(old)!=signature(dict(modern,operator='le'))
    assert 'subject' not in old


def test_parallel_updates_and_unchanged_operator():
    from spl.personal.task_drafts import requests
    price=dict(id='x',type='integer',label='Максимальная цена',value=20,operator_input=True,
               effect='include',operator='le',unit='₽')
    count=dict(id='y',type='integer',label='Минимум наблюдений',value=20,unit='count')
    task=dict(conditions=[price,count],phase='ready')
    parts=requests(task,'Измени максимум цены до 1 000 рублей и минимум наблюдений до 50')
    assert [(p['parameter'],p['patch']['value']) for p in parts['edits']]==[('x','1 000'),('y','50')]
    assert not parts['remainder']
    assert requests(task,'Цена дешевле 1 000 рублей')['edits'][0]['patch']['operator']=='lt'
    assert requests(task,'Минимум 1  000')['reason']=='number'
    with pytest.raises(ValueError):task_conditions.comparisons(['Дешевле 1  000 рублей'])


def test_target_label_is_not_a_filter():
    from spl.personal import task_outline,task_semantics
    info=dict(goal='Сравни два прогноза по каналам.',stages=[],corrections=[],
              answers=[dict(id='x',text='Бери active = 1. renewed — бинарный исход, 1 означает продление. Сравни forecast и estimate. Оставь известные исходы.')],
              inputs=[dict(field='f',column_names=['active','renewed','forecast','estimate'])])
    row=dict(role='prepare',goal='Подготовить',expected='active = 1, renewed=1',bindings={},depends=[],id='source')
    terms=task_outline.conditions(info,[row])
    plan=dict(steps=[row],requirements=terms)
    policy=task_semantics.evidence(info,terms)
    assert ('source','unrequested_class_filter') in task_semantics.inspect(plan,policy)
    task_semantics.project(plan,info,'ru')
    assert 'оба класса renewed' in row['expected'] and 'active = 1' in row['expected']
    info['corrections'].append('Бери только renewed=1.')
    explicit=task_semantics.evidence(info,terms)
    assert explicit['filters']['renewed']==1

