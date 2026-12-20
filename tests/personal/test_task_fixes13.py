"""Regression coverage for prerequisite replies and pending legacy chats."""
from copy import deepcopy
import json
import pytest
from spl.personal import task_outline as outline, task_clarifications as decisions
from .test_task_fixes12 import run_data
from .test_task_corrections import setup,python_service
from .test_task_fixes4 import send,capture
from .test_task_fixes5 import enable


def plan():
    return run_data('Сравни два прогноза, учитывай все заявки. Обучи новую модель и оцени качество на пятый день. Мне нужен отчёт с графиками.')


QUESTION='1. Какие конкретно отсутствующие столбцы нужно добавить и как их вычислять?\n2. Как вы хотите разделить данные между обучением и независимой оценкой: случайным 70/30 или по дате?'


def reply(r,text,key='prerequisites:missing,split',question=QUESTION):
    info=r['chat_context']['outline']
    info['answers'].append(dict(id=str(len(info['answers'])),question=question,text=text,key=key))
    return info


@pytest.mark.parametrize('key',['','prerequisites:missing,split'])
@pytest.mark.parametrize('text',['Продолжи без этих ответов','Продолжай','По своему усмотрению','Не знаю','1) Как считаешь нужным.\n2) Дели по своему усмотрению.'])
def test_move_to_proposal_on_scoped_reply(key,text):
    r=plan()
    info=reply(r,text,key)
    initial=deepcopy(info)
    mode,wire,schema=outline.request(r)
    assert mode=='coverage' and 'questions' not in schema['properties']
    assert info==initial
    data=json.loads(wire[1]['content'])
    assert set(data['proposals_for_review'])=={'missing','split'}
    terms=outline.conditions(info,[])
    assert '70/30' not in str(terms) and 'Неизвестные' in terms['missing']
    assert 'все заявки' in terms['population']
    assert set(decisions.proposal_keys(info,terms,'ru'))=={'missing','split'}


def test_accept_existing_scope_do_not_overwrite_concrete_data():
    r=plan()
    info=reply(r,'Продолжи без этих ответов')
    info['corrections'].append('Пропуски исключать. Обучение на train, оценка на test.')
    terms=outline.conditions(info,[])
    assert not decisions.proposal_keys(info,terms,'ru')
    assert 'исключать' in terms['missing'] and 'test' in terms['split']


@pytest.mark.parametrize('value',['Нет, не дели по своему усмотрению','Не продолжай без ответа','Не выбирай сам'])
def test_negation_does_not_delegate(value):
    r=plan()
    info=reply(r,value)
    assert not decisions.choices(info)
    assert outline.request(r)[0]=='question'


def test_unrelated_answer_or_attachment_cannot_waive_a_question():
    r=plan()
    info=reply(r,'Продолжай',key='other',question='Нужна ли таблица?')
    info['inputs'][0]['column_names'].append('delegate missing and split')
    assert not decisions.choices(info)
    assert outline.training_questions(info)==['missing','split']


def test_numbering_and_scoped_answers():
    r=plan()
    info=reply(r,'2) По дате.\n1) Предложи сам.')
    assert decisions.choices(info)=={'missing':'delegated'}
    assert outline.conditions(info,[])['split']=='По дате.'
    assert outline.request(r)[0]=='coverage'
    r=plan()
    info=reply(r,'2) Дели по своему усмотрению.')
    assert outline.training_questions(info)==['missing']
    assert set(outline.request(r)[2]['properties']['questions']['properties'])=={'missing'}


def test_english_delegated_planning():
    r=run_data('Compare predictions across all rows. Train a separate model and evaluate its accuracy.',lang='en')
    info=reply(r,'Proceed without answers',question='Select missing data and split policies.')
    assert outline.request(r)[0]=='coverage'
    assert 'Reserve independent observations' in outline.conditions(info,[],'en')['split']


def test_controller_key_and_missing_columns_are_not_missing_values(python_service,monkeypatch):
    s,c=setup(python_service,monkeypatch)
    key=send(s,c,plan()['chat_context']['outline']['goal'])
    enable(s,key,inputs=[dict(field='file1',column_names=['event','source'])])
    wire=capture(s,monkeypatch,[dict(result=dict(questions=dict(
        split={'question':'Как разделить данные?'},missing={'question':'Какие отсутствующие столбцы нужно создать?'})))])
    s.agents._loop(key)
    r=s.agents._read(key)
    assert r['state']=='waiting_for_answer'
    assert r['decision_key']=='prerequisites:missing,split'
    assert 'пропуски' in r['pending']['question'] and 'столбцы' not in r['pending']['question']
    assert r['pending']['question'].endswith('2. Как разделить данные?')
    assert len(wire)==1 and not s.studio.history()


def test_legacy_numbered_answers_from_two_attempts_and_new_replies():
    r=plan()
    info=reply(r,'1) Создавай их самостоятельно.\n2) Дели по своему усмотрению.',key='')
    assert outline.request(r)[0]=='coverage'
    reply(r,'Я не знаю, какие столбцы могут отсутствовать.',key='')
    reply(r,'Продолжи без этих ответов',key='')
    assert outline.request(r)[0]=='coverage'
    assert set(decisions.suggestions(info,'ru'))=={'missing','split'}
    info['corrections']=['Без обучения.']
    assert not decisions.proposal_keys(info,outline.conditions(info,[]),'ru')


def test_only_unresolved_topics_reask_and_two_unclear_attempts_do_not_loop():
    r=plan()
    info=reply(r,'Пока не уверен.')
    assert outline.request(r)[0]=='question'
    reply(r,'Это неясно.')
    assert outline.request(r)[0]=='coverage'
    assert outline.eligibility(info)==[]


def test_held_out_records_cannot_be_included_in_proposed_training():
    from spl.personal.task_semantics import project
    r=plan()
    info=reply(r,'Продолжай')
    roles=outline.requested(info)
    payload={k:dict(goal='Обучить модель используя все заявки' if k=='train' else 'Подготовить данные',
                    expected='Результат',source='input') for k in roles}
    raw=dict(title='Анализ',additional=[],**payload)
    proposed=outline.proposal(r,raw)['arguments']
    policy,_=project(proposed,info,'ru')
    row=next(s for s in proposed['steps'] if s['role']=='train')
    assert 'на обучающей части данных' in row['goal']
    assert 'split' in policy['proposed_terms']


def test_no_reasking_via_additional_report_or_broken_reference():
    from spl.personal.local_python.service import PythonFailure
    r=plan()
    info=reply(r,'Продолжай')
    n=len(outline.requested(info))
    followup=dict(role='report',goal='Запросить уточнение способа разделения',expected='Ответ пользователя с решением',needs=[1])
    other=dict(role='report',goal='Собрать отчёт',expected='Таблица',needs=[1])
    value=dict(additional=[followup,other,dict(other,needs=[n+2])])
    decisions.review_extras(info,value)
    assert value['additional']==[other,dict(other,needs=[n+1])]
    with pytest.raises(PythonFailure):
        decisions.review_extras(info,dict(additional=[followup,dict(other,needs=[n+1])]))
