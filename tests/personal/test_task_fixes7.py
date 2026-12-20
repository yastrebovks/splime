"""From owner edit to selected version and effective arguments."""
from copy import deepcopy
import pytest

from spl.personal import task_conditions as conditions, task_drafts as drafts, task_intent as intent
from spl.personal.local_python.service import PythonFailure
from spl.personal.validation import new_id
from .test_task_corrections import setup, register, file, python_service, decide, propose, wait_review
from .test_task_fixes6 import offer


def draft():
    plan=dict(title='Сводка',requirements=dict(group_rule='Если наблюдений меньше 20, скрыть долю'),
              steps=[dict(id='calc',role='compute',goal='Расчёт',expected='Доля',bindings={}),
                     dict(id='doc',role='report',goal='Оформить',expected='Отчёт',bindings={},depends=['calc'])])
    params=conditions.prepare(plan,[],1,'ru')
    return dict(edition=1,phase='saved',plan=plan,conditions=params,dialogue=dict(response_language='ru'))


def test_result_address():
    t=draft()
    m=intent.requests(t,'В отчёте три знака, минимум оставь 20, добавь медиану')
    assert m['remainder']=='добавь медиану'
    plan,params=drafts.apply(t,m['edits'])
    assert {p['scope']:p['value'] for p in params}==dict(doc=3,calc=20)
    wrong=deepcopy(plan)
    wrong['parameters'][0]['value']=3
    with pytest.raises(PythonFailure):intent.verify_proposal(dict(parameters=params),wrong)
    m=intent.requests(t,'Поставь 5 знаков после запятой в отчёте.')
    assert m['edits'][0]['target']['stage']=='doc'
    assert intent.requests(t,'Поставь выдержку в 5 секунд')['reason']=='target'
    assert intent.requests(t,'А если 50?')['reason']=='unchanged'
    assert intent.requests(t,'Округли до 4 знаков перед расчётом')['reason']=='operator'
    with pytest.raises(PythonFailure):drafts.apply(dict(t,edition=2),m['edits'])


def test_clarification_and_file(python_service,monkeypatch):
    s,c,_,_=offer(python_service,monkeypatch)
    def send(text,attachments=None):
        return s.chats.send(c['id'],dict(text=text,attachments=attachments or [],operation_id=new_id()))
    ask=send('Измени 20 на 50')
    assert not ask['active'] and len(ask['task']['unresolved']['options'])==2
    withdrawn=decide(s,ask,'withdraw')
    with pytest.raises(PythonFailure):decide(s,ask,'resolve',parameter='group_rule')
    fixed=decide(s,send('Измени 20 на 50'),'resolve',parameter='group_rule')
    assert [p['value'] for p in fixed['task']['conditions']]==[20,50]
    assert fixed['task']['edit_log'][0]['message'] and not s.studio.history()
    result=send('Минимум наблюдений 35',[file(s,b'cost,ok\n12,1\n')])
    ctx=s.agents._read(result['active'])['chat_context']
    assert result['task']['files']!=withdrawn['task']['files']
    assert [p['value'] for p in ctx['parameters']]==[20,35]
    assert ctx['previous_plan']['requirements']['group_rule'].count('35')==1


@pytest.mark.parametrize('phrase,visible',[
    ('Показывай долю в группах с числом наблюдений строго больше 19',lambda n:n>19),
    ('Скрывай при 19 и меньше',lambda n:not n<=19),
    ('Показывай начиная с 19',lambda n:n>=19),
    ('Скрывай, если меньше 20',lambda n:not n<20),
    ('Показывай только при числе наблюдений больше 20',lambda n:n>20),
    ('Показывай только при числе наблюдений больше 37',lambda n:n>37)])
def test_visibility(phrase,visible):
    t=draft()
    plan,records=drafts.apply(t,intent.requests(t,phrase)['edits'])
    p=records[0]
    assert p['predicate']['fragment']==phrase
    for n in (18,19,20,21,36,37,38):assert (n>=p['value'])==visible(n)
    assert p['predicate']['keep_count']
    assert conditions.size(plan['requirements']['group_rule'])==p['value']


def test_visibility_first_and_price():
    from spl.personal.task_outline import conditions as outline
    from spl.personal.task_facts import reduce
    text='Показывай долю в группах с числом наблюдений строго больше 19.'
    info=dict(goal=text,answers=[],corrections=[],inputs=[])
    assert reduce([text]).group==conditions.size(outline(info,[])['group_rule'])==20
    assert not conditions.comparisons([text])
    assert conditions.comparisons(['Цена строго больше 19 рублей'])[0]['operator']=='gt'
    assert conditions.comparisons(['Цена строго больше 19 рублей'])[0]['value']<19.01
    for v in ['9007199254740991','19,04','1 00','-1']:
        assert intent.requests(draft(),'Показывай долю при числе наблюдений больше '+v).get('reason')


def test_visibility_run(python_service,monkeypatch):
    s,c,_,op=offer(python_service,monkeypatch)
    choice=decide(s,decide(s,c,'approve'),'browse',query='')
    ready=decide(s,choice,'use',key=op['key'])
    done=wait_review(s,decide(s,ready,'run'))
    def edit(text):return s.chats.send(c['id'],dict(operation_id=new_id(),text=text))
    eq=edit('Показывай долю в группах с числом наблюдений строго больше 19.')
    assert eq['task']['edition']==done['task']['edition'] and eq['task']['run_id']==done['task']['run_id']
    assert eq['task']['edit_notice']=='equivalent'
    assert s.processes.run(done['task']['run_id'])['steps'][0]['result']['rate']==20
    change=edit('Показывай только при числе наблюдений больше 20')
    result=wait_review(s,decide(s,decide(s,change,'approve'),'run'))
    run=s.processes.run(result['task']['run_id'])
    assert run['snapshot']['effective_parameters']['rate']['b']==21
    assert run['steps'][0]['result']==dict(n=20,rate=None,a=20)


@pytest.mark.parametrize('phrase,op,bound,expected',[
 ('дешевле 1 000','lt',1000,['19','19.01','999']),
 ('не дороже 1 000','le',1000,['19','19.01','999','1000']),
 ('строго больше 19','gt',19,['19.01','999','1000','1001'])])
def test_prices(python_service,monkeypatch,phrase,op,bound,expected):
    from .test_task_fixes5 import PRICES
    s,c=setup(python_service,monkeypatch)
    f=register(python_service,'Compare',PRICES.replace('int(r[','float(r[').replace("'lt':operator.lt","'gt':operator.gt,'lt':operator.lt"))
    raw=b'product,price\na,19\nb,19.01\nc,999\nd,1000\ne,1001\n'
    p=dict(id='cap',scope='filter',label='Цена',type='integer',value=10,operator='lt',operator_input=True,
           unit='₽',effect='include',consumers=[dict(step='filter',input='bound'),dict(step='filter',input='relation',part='operator')])
    row=dict(id='filter',goal='Отобрать товары',expected='Товары',recommendation=f['key'],bindings=dict(file_ref=dict(field='file1')))
    c=propose(s,c,dict(title='Цены',steps=[row],parameters=[p]),'Дешевле 10 рублей',[file(s,raw)])
    change=s.chats.send(c['id'],dict(operation_id=new_id(),text='Цена '+phrase+' рублей'))
    ready=decide(s,decide(s,change,'approve'),'use',key=f['key'])
    done=wait_review(s,decide(s,ready,'run'))
    run=s.processes.run(done['task']['run_id'])
    assert run['snapshot']['effective_parameters']=={'filter':dict(bound=bound,relation=op)}
    assert [r['price'] for r in run['steps'][0]['result']]==expected

TWO="""def measures(ref: str, min_payments: int) -> dict:
    import csv
    from splime_task import client
    with client.artifacts.open(ref,'r') as stream:
        rows=list(csv.DictReader(stream))
    paid=[float(r['amount']) for r in rows if float(r['amount'])>0]
    n=len(rows)
    k=len(paid)
    fraction=100*sum(int(r['event']) for r in rows)/n if n>=20 else None
    average=sum(paid)/k if k>=min_payments else None
    return dict(count=n,events_pct=fraction,avg_paid=average)
"""

@pytest.mark.parametrize('reverse',[False,True])
def test_distinct_populations(python_service,monkeypatch,reverse):
    from spl.personal import task_ports
    s,c=setup(python_service,monkeypatch)
    bad=register(python_service,'Metrics',TWO)
    raw=b'event,amount\n'+b'1,100\n'*4+b'0,100\n'*16+b'0,0\n'*10
    terms=dict(deliverables=['Доля событий','Средняя оплата'],columns={'file1':['event','amount']},
               group_rule='При числе исходов меньше 20 долю событий не показывать')
    row=dict(id='metrics',goal='Посчитать долю событий и среднюю оплату',expected='Доля событий и средняя оплата',
             recommendation=bad['key'],bindings=dict(ref=dict(field='file1'),min_payments=dict(value=20)))
    text='Посчитай долю событий и среднюю оплату. Если исходов меньше 20, скрой долю событий. Среднюю оплату показывай от 20 платежей.'
    c=propose(s,c,dict(title='События',steps=[row],requirements=terms),text,[file(s,raw)])
    choice=decide(s,decide(s,c,'approve'),'browse',query='')
    def item(c,op):
        return next(v for v in c['task']['searches']['metrics']['items'] if v['key']==op['key'])
    card=item(choice,bad)
    assert not card['available'] and any(i['kind']=='parameterConflict' for i in card['issues'])
    with pytest.raises(PythonFailure):decide(s,choice,'use',key=bad['key'],sources=dict(min_payments=dict(parameter='group_rule')))
    record=choice['task']['conditions'][0]
    wrong=dict(record,consumers=[dict(step='metrics',input='min_payments')])
    with pytest.raises(PythonFailure):task_ports.verify([wrong],dict(id='metrics'),s.processes._describe(bad),selected=['min_payments'])
    assert not s.studio.history() and not python_service.list('tasks')
    first,second=('z','x') if reverse else ('a','b')
    source=TWO.replace('min_payments: int',second+': int, '+first+': int').replace('n>=20','n>='+first).replace('k>=min_payments','k>='+second)
    if reverse:source=source.replace('events_pct=fraction,avg_paid=average','avg_paid=average,events_pct=fraction')
    good=register(python_service,'Options' if reverse else 'Replacement',source)
    updated=dict(row,bindings=dict(ref=dict(field='file1')),recommendation=good['key'])
    pay=dict(id='filtered',scope='metrics',type='integer',effect='suppress',operator='lt',unit='count',
             value=20,label='Минимум платежей',subject='count',population='filtered',result='avg_paid',consumers=[])
    patch=propose(s,choice,dict(title='События',steps=[updated],parameters=[pay],requirements=terms),
                  'Для средней оплаты нужен отдельный порог только по положительным платежам.')
    choose=decide(s,decide(s,patch,'approve'),'browse',query='')
    assert item(choose,good)['available'] and not item(choose,bad)['available']
    ready=decide(s,choose,'use',key=good['key'])
    for a,b in ([(30,20)] if reverse else [(20,20),(50,20),(20,21),(30,20)]):
        for key,val in [('group_rule',a),('filtered',b)]:
            if next(p for p in ready['task']['conditions'] if p['id']==key)['value']!=val:
                ready=decide(s,ready,'parameter',parameter=key,patch=dict(value=val))
        if ready['task']['phase']=='review':ready=decide(s,ready,'approve')
        done=wait_review(s,decide(s,ready,'run'))
        run=s.processes.run(done['task']['run_id'])
        snap=run['snapshot']
        assert snap['effective_parameters']=={'metrics':{first:a,second:b}}
        result=run['steps'][0]['result']
        assert result==dict(count=30,events_pct=pytest.approx(400/30) if a<=30 else None,avg_paid=100 if b<=20 else None)
        evidence={p['id']:p['evidence'][0] for p in snap['graph']['task_context']['parameters']}
        assert evidence['group_rule']['result']=='events_pct' and evidence['filtered']['population']=='filtered'
        broken=deepcopy(snap)
        broken['process_steps']['metrics']['operation']['port_purposes'][first]['collection']='changed'
        with pytest.raises(PythonFailure):conditions.verify_snapshot(broken)
        ready=done
    cancelled=decide(s,decide(s,done,'parameter',parameter='filtered',patch=dict(value=31)),'undo')
    assert cancelled['task']['choices']['metrics']['key']==good['key']


@pytest.mark.parametrize('name',['Text','Labels'])
def test_text_outputs(python_service,monkeypatch,name):
    s,c=setup(python_service,monkeypatch)
    text='Длинная строка для проверки двух независимых ограничений'
    op=register(python_service,name,"def strings(text: str, a: int, b: int) -> dict:\n    return dict(caption=text[:b],title=text[:a])\n")
    row=dict(id='parts',goal='Подготовить тексты',expected='Заголовок и подпись',recommendation=op['key'],bindings=dict(text=dict(value=text)))
    params=[dict(id=k,subject='length',label=label,result=k,scope='parts',type='integer',value=20,consumers=[])
            for k,label in [('caption','Длина подписи'),('title','Длина заголовка')]]
    plan=dict(title='Подписи',steps=[row],parameters=params)
    first=propose(s,c,plan,'Ограничь заголовок и подпись двадцатью символами.')
    ready=decide(s,decide(s,first,'approve'),'use',key=op['key'])
    done=wait_review(s,decide(s,ready,'run'))
    assert s.processes.run(done['task']['run_id'])['steps'][0]['result']==dict(title=text[:20],caption=text[:20])
    reply=s.chats.send(c['id'],dict(text='Уменьши длину заголовка до 12 символов',operation_id=new_id()))
    done=wait_review(s,decide(s,decide(s,reply,'approve'),'run'))
    r=s.processes.run(done['task']['run_id'])
    assert r['snapshot']['effective_parameters']==dict(parts=dict(a=12,b=20))
    assert r['steps'][0]['result']==dict(title=text[:12],caption=text[:20])


def test_addition_scope_and_false_review():
    from spl.personal import task_patch,task_review,task_semantics
    plan=dict(title='Сводка',requirements=dict(columns=dict(f=['duration'])),steps=[
        dict(id=k,role=role,depends=deps,goal=k,expected=k,bindings={})
        for k,role,deps in [('input','prepare',[]),('stats','compute',['input']),('plot','chart',['stats']),
                            ('a','report',['stats']),('b','report',['plot'])]])
    info=dict(goal='Анализ',corrections=['Добавь отдельный шаг расчёта дисперсии duration по подготовленным строкам.'],
              stages=deepcopy(plan['steps']),answers=[],inputs=[dict(column_names=['duration'])])
    ctx=dict(previous_plan=plan,outline=info,edition=2)
    edit=dict(action='add',stage='',role='compute',goal='Рассчитать дисперсию duration',expected='Дисперсия duration',after='stats',sources=['input'])
    for wrong in [dict(edit,sources=['stats']),dict(edit,goal='Подменить',expected='Сумма duration')]:
        with pytest.raises(PythonFailure):task_patch.apply(ctx,dict(edits=[wrong]))
    final=task_patch.apply(ctx,dict(edits=[edit]))
    frozen=deepcopy(final)
    for _ in range(2):
        policy,_=task_semantics.project(final,info,'ru')
        assert frozen==final
    policy['outputs']=task_patch.verify_delta(plan,final,info)
    assert len(policy['outputs'])==1
    for i in [2,3,4]:
        bad=deepcopy(final)
        bad['steps'][i]['depends']=['stats' if i==2 else 'input']
        run=dict(id='review',chat_context=ctx,review_candidate=dict(plan=bad,edition=2),task_policy=policy)
        with pytest.raises(PythonFailure):task_review.result(None,run,dict(verdict='consistent',discrepancies=[]))


def test_unknown_objects_and_input_only_edit():
    from spl.personal import task_patch
    t=draft()
    for phrase in ('Показывай стоимость больше 40','Минимум файлов поставь 5',
                   'Скрой среднее при числе наблюдений меньше 50'):
        assert intent.requests(t,phrase)['reason']=='target'
    mixed=intent.requests(t,'Поставь 4 знака в отчёте. Показывай долю в группах с числом наблюдений больше 19.')
    plan,records=drafts.apply(t,mixed['edits'])
    assert [p['value'] for p in records]==[20,4]
    ctx=dict(previous_plan=plan,outline=dict(corrections=['']),input_edit=True)
    assert task_patch.apply(ctx,dict(edits=[]))==plan
    with pytest.raises(PythonFailure):task_patch.apply(dict(ctx,input_edit=False),dict(edits=[]))

