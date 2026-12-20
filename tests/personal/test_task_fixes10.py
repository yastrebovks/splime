"""Behavioral boundaries for file lineage, complete owner turns and historical facts."""
from copy import deepcopy
from types import SimpleNamespace
import pytest
from spl.personal import (task_inputs,task_drafts,task_changes,task_dialogue,task_selection,
                          task_discovery,task_ports,task_turn,task_observations,task_lineage)
from spl.personal.local_python.service import PythonFailure
from spl.personal.task_chat import checked_plan
from spl.personal.validation import digest
from .test_task_fixes7 import draft
from .test_task_fixes8 import part,context
from .test_task_corrections import setup,register,python_service,file


def intent(text,action='set',target='group_rule',operand='25',**extra):
    return dict(part(action,target,operand),citation=text,filters=[],**extra)


def resolve(text,items,answers=(),domain='book'):
    ctx=context(domain,text)
    ctx['interpret'].update(original=text,decisions=[dict(text=s,key='target') for s in answers])
    run=dict(chat_context=ctx,dialogue=dict(response_language='ru'))
    parts=task_dialogue.resolve(None,run,dict(intents=items,question=''))
    task_turn.check(ctx['interpret'],parts)
    return task_changes.compile_turn(ctx,parts,run['dialogue'])


@pytest.mark.parametrize('reverse,answer',[(False,False),(True,False),(False,True)])
def test_f1_input_and_delta(monkeypatch,reverse,answer):
    old=dict(field='source',name='Список.xlsx',ref='original')
    t=dict(draft(),id='task',files=[old],history=[],requests=[],answers=[],choices={},suggestions={},accepted=1,revision=1)
    if answer:t['files'].append(dict(old,field='other',name='Остатки.xlsx'))
    s=SimpleNamespace(media=SimpleNamespace(metadata=lambda ref,scope:dict(filename='Заказы.xlsx',bytes=10)))
    words=['Замени рабочую книгу на приложенную','установи минимум наблюдений 25']
    msg=dict(id='m',attachments=['other'],attachment_metadata=dict(other=dict(filename='Заказы.xlsx')))
    saved=dict(task=t,id='chat',messages=[msg])
    from spl.personal import task_chat
    def finish(service,saved,r):
        prior=deepcopy(t)
        t['history'].append(dict(edition=1))
        t['edition']+=1
        task_drafts.stage(t,prior,r['task_plan'],r['task_conditions'])
    monkeypatch.setattr(task_chat,'finish_turn',finish)
    assert task_inputs.route(s,saved,words[0] if answer else ' и '.join(words[::-1] if reverse else words))
    if answer:
        saved=deepcopy(saved)
        t=saved['task']
        assert t['unresolved']['reason']=='input_slot'
        saved['messages'].append(dict(id='answer'))
        assert task_inputs.route(s,saved,'Список.xlsx. Минимум 25')
    assert t['files'][0]==old and t['draft_files'][0]['ref']=='other' and len(t['undo'])==1
    assert t['conditions'][0]['value']==25 and t['pending_review']['conditions'][0]['value']==20
    assert t['total_change']['inputs'][0]['after']=='Заказы.xlsx'
    task_drafts.undo(t,False)
    assert t['files'][0]==old and t['conditions'][0]['value']==20 and 'draft_files' not in t


def test_f1_reference_and_answer_coverage():
    saved=dict(task=draft(),messages=[dict(id='m',attachments=['r'],attachment_metadata=dict(r=dict(filename='note.txt')))])
    assert not task_inputs.route(None,saved,'Замени заголовок отчёта. Файл прикреплён как пример.')
    original='Установи 25 для нужного параметра.'
    assert resolve(original,[intent(original)],['Минимум наблюдений.'])['task_conditions'][0]['value']==25
    with pytest.raises(PythonFailure):resolve(original,[intent(original)],['Минимум наблюдений. Добавь медиану model2 только для группы A.'])


@pytest.mark.parametrize('phrase,op,expected',[
 ('Сделай минимум на 5 больше.','add',25),('Сделай минимум на 5 меньше.','subtract',15),
 ('Make the minimum 5 higher.','add',25),('Make the minimum 5 lower.','subtract',15),
 ('Lower the minimum by 5.','subtract',15),('Снизь минимум до 5.','set',5),
 ('Bitte erhöhe das Minimum um 5.','add',25),('Veuillez augmenter le minimum de 5.','add',25),
 ('Por favor, aumenta el mínimo en 5.','add',25)])
def test_f2_directions(phrase,op,expected):
    record=dict(value=20,type='integer',unit='count')
    assert task_changes.amount('p1',phrase,part(op,'n','5'),record)==expected
    with pytest.raises(PythonFailure):task_changes.amount('p1',phrase,part('set' if op!='set' else 'add','n','5'),record)


@pytest.mark.parametrize('phrase,quote',[
 ('Не устанавливай минимум наблюдений 25.','устанавливай минимум наблюдений 25.'),
 ('Не устанавливай минимум наблюдений 25.',''),
 ('Что будет, если поставить минимум наблюдений 25?',''),
 ('Минимум наблюдений примерно на 25.',''),
 ('Установи минимум наблюдений 25. В отчёте поставь 4 знака.','')])
def test_f2_bad_edits(phrase,quote):
    with pytest.raises(PythonFailure):resolve(phrase,[intent(quote or phrase)])


def test_f2_document_politeness():
    a,b='increase the title limit by 5','leave the caption unchanged.'
    r=resolve('Please '+a+' and '+b,[intent(a,'add','title','5'),intent(b,'keep','caption','')],domain='editorial')
    assert [p['value'] for p in r['task_conditions']]==[25,20]


@pytest.mark.parametrize('tail,action,n,broad',[
 ('Затем прибавь к минимуму ещё 5.','add','5',False),
 ('Нет, лучше 35.','set','35',False),
 ('Затем прибавь к минимуму ещё 5.','add','5',True)])
def test_f3_fold(tail,action,n,broad):
    first='Установи минимум наблюдений 30.'
    msg=first+' '+tail
    result=resolve(msg,[intent(msg if broad else first,operand='30'),intent(msg if broad else tail,action,operand=n)])
    assert result['task_conditions'][0]['value']==35 and len(result['edits'])==1
    assert [c['expected'] for c in result['edits'][0]['sequence']]==[20,30]


def test_f3_conflict_and_limit():
    a,b='Оставь минимум наблюдений как есть.','Установи минимум наблюдений 25.'
    result=resolve(a+' '+b,[intent(a,'keep',operand=''),intent(b)])
    assert result['clarify'] and '25' in result['question'] and '20' in result['question']
    add='Прибавь к минимуму 1.'
    actions=[intent(add,'add',operand='1')]*16
    assert resolve(' '.join([add]*16),actions)['task_conditions'][0]['value']==36
    with pytest.raises(PythonFailure):resolve(' '.join([add]*17),actions+actions[:1])


def test_f4_union():
    conditions=[dict(field='team',operator='eq',value=k) for k in 'AB']
    def scope(text):return task_selection.selection('p1',text,['team'],['team'],conditions)
    selected=scope('для групп A или B')
    assert task_selection.valid(selected) and '∈' in task_selection.label(selected)
    rows=[dict(team=k) for k in 'BACB']
    assert task_selection.rows_for(rows,{},selected)==[rows[i] for i in [0,1,3]]
    with pytest.raises(PythonFailure):scope('отдельно для групп A и B')
    with pytest.raises(PythonFailure):scope('кроме A или B')
    assert not task_selection.valid(dict(selected,all=[dict(c,type='text') for c in conditions]))


@pytest.mark.parametrize('lang,word',[('ru','Запуск'),('en','Run'),('fr','Exécution'),('de','Durchlauf'),('es','Ejecución')])
def test_f5_f6_facts(lang,word):
    scope=task_selection.selection('p','team = B',['team'],[],[dict(field='team',operator='eq',value='B')])
    ctx=dict(interpret=dict(run_refs=[dict(number=i,id=str(i),process_id='proc',version=i+1) for i in range(1,4)]))
    def run(key):
        n=10 if key=='2' else 20
        param=dict(id='cut',scope='a',label='Минимум наблюдений',value=n,consumers=[dict(step='a',input='limit')])
        out=dict(method='median',fields=['latency'],selection=scope,goal='Медиана')
        graph=dict(task_context=dict(parameters=[param],policy=dict(fields=['latency'],outputs={} if key=='2' else dict(b=out))))
        step=dict(id='b',state='succeeded',end_confirmed=True,result=56.5,selection_proof=dict(count=20,selection=digest(scope)),
                  verified_output=dict(method='median',field='latency',count=20))
        return dict(id=key,snapshot=dict(graph=graph,process_id='proc',effective_parameters=dict(a=dict(limit=n))),
                    steps=[step,dict(id='a',state='succeeded',end_confirmed=True,actual_input=dict(limit=n))],
                    state='succeeded',end_confirmed=True)
    def get(text,k='b'):
        return task_observations.read(SimpleNamespace(processes=SimpleNamespace(run=run)),ctx,dict(target=k),text,lang)
    assert get('Медиана latency в группе A?')[1]==[]
    assert get('Медиана latency в группе B в первом запуске версии 4?')[1]==[]
    assert get('Медиана latency в группе B в третьем запуске версии 4?')[1][0]['run']=='3'
    assert get('Медиана latency в группе B во втором запуске?')[1]==[]
    assert get('Медиана latency в группе B в версии 3?')[1]==[]
    assert get('Сколько наблюдений вошло в расчёт медианы latency в группе B?')[1][0]['value']==20
    assert get('Какой минимум использовался в предпоследнем запуске?','cut')[1][0]['value']==10
    message,facts=get('Медиана latency в группе B?')
    assert word in message and facts[0]['value']==56.5 and (lang=='ru' or 'Медиана' not in message)


@pytest.mark.parametrize('source',[dict(field='column'),dict(field='file1'),dict(value='column'),dict(value='file1'),None])
def test_f7_source_is_not_a_string(source):
    op=dict(kind='function',entity='builtin',available=True,name='Measure',requirements=[{}],version=1,
            inputs=dict(properties=dict(dataset=dict(type='string',default='demo')),required=[]),outputs=dict(result=dict(type='integer')))
    svc=SimpleNamespace(processes=SimpleNamespace(_describe=lambda _:op))
    card=task_discovery.project(svc,op)
    row=dict(id='read',goal='Прочитать',expected='Результат',recommendation=card['key'],bindings=dict(dataset=source) if source else {})
    plan=dict(title='Анализ',steps=[row])
    with pytest.raises(PythonFailure) as failure:checked_plan(plan,['file1'],{card['key']:card},service=svc)
    codes=[v['code'] for v in failure.value.details['issues']]
    assert 'unverified_source' in codes and (source!={'field':'column'} or 'unknown_file' in codes)
    row.update(recommendation='',bindings={})
    checked_plan(plan,['file1'],{card['key']:card},service=svc)


def test_f7_real_library(python_service,monkeypatch):
    s,c=setup(python_service,monkeypatch)
    fixed=register(python_service,'Demo',"""def select(dataset: str = 'trial') -> int:
    return {'trial': 2, 'other': 3}[dataset]
""")
    op=s.processes._describe(fixed)
    assert not task_lineage.file_ports(op)
    row=dict(id='reader',role='prepare',depends=[],bindings={})
    assert list(task_lineage.issues(op,row,{'document':{}}))
    assert not python_service.list('tasks')
    for body in ('return 1 if True else list(client.artifacts.rows(book))',
                 'return 1\n    data=list(client.artifacts.rows(book))',
                 'with client.artifacts.open(book) as f:\n        pass\n    return 1'):
        src='def adapter(book: str) -> int:\n    from splime_task import client\n    '+body
        assert '$files' not in task_ports.inspect_ports(dict(entrypoint='adapter',source=src))



def test_f7_full_population_and_branches():
    from spl.personal import task_outline,task_semantics
    info=dict(goal='Сравни исходы, сохрани все строки. Рассчитай долю.',inputs=[dict(field='file1',column_names=['a','b'])],
              answers=[dict(id='q',text='Все записи оставь в анализе.')],corrections=[])
    assert len(task_outline.eligibility(info))==2
    info['answers'].append(dict(id='r',text='Неизвестные исходы не обнулять. Знаменатель — все записи. Разница сумм a и b.'))
    assert not task_outline.eligibility(info)
    rows=[dict(id='r',goal='Взять известные',expected='Строки',role='prepare',depends=[],bindings={}),
          dict(id='n',goal='Расчёт',expected='Сумма',role='compute',depends=[],bindings={})]
    plan=dict(title='Расчёт',steps=rows,requirements=task_outline.conditions(info,rows))
    policy,_=task_semantics.project(plan,info,'ru')
    assert policy['preserve_population'] and rows[1]['depends']==['r']
    assert 'все записи' in rows[0]['goal'] and 'Разница сумм' in rows[1]['expected']
    assert 'Знаменатель' in plan['requirements']['population']
    source='def adapter(book: str) -> list:\n    from splime_task import client\n    return list(client.artifacts.rows(book))'
    proof=task_ports.inspect_ports(dict(entrypoint='adapter',source=source))
    assert proof['$files']['complete'] and proof['$files']['names']==['book']
