"""Chat ↔ Studio revisions, real operation profiles and isolated proposals."""
from copy import deepcopy
import pytest

from spl.personal import task_projection as projection, task_recovery, task_protocol, task_patch
from spl.personal.task_flow_rules import verify_flow, revisions
from spl.personal.local_python.service import PythonFailure

def stage(key,goal,*parents,expected='Список записей'):
    return dict(id=key,goal=goal,expected=expected,role='compute',
                depends=list(parents),recommendation='key',
                bindings={p:dict(step=dict(id=p,output='text')) for p in parents})

@pytest.mark.parametrize('changed', ['none','version','profile','type','port','choice'])
def test_history_is_description_only(changed):
    op=dict(kind='text',profile='small',version=2,name='Model',outputs={'text':'string','json_text':'string'})
    row=stage('join','Сравнить ведомости','left','right')
    row['bindings']['other']=dict(step=dict(id='left',output='a'))
    row['bindings']['limit']=dict(value=1)
    prior=dict(plan={'steps':[row]},choices={'join':op})
    current=deepcopy(row)
    current.update(goal='Model',expected='text, json_text')
    current.pop('depends')
    choice=deepcopy(op)
    if changed=='version':choice['version']=3
    if changed=='profile':choice['profile']='large'
    if changed=='type':current['bindings']['limit']={'value':True}
    if changed=='port':current['bindings']['other']['step']['output']='b'
    if changed=='choice':prior['choices'].clear()
    task=dict(studio_revision=2,history=[prior],edition=3,plan={'steps':[current]},
              dialogue={'response_language':'ru'},choices={'join':choice})
    task['pending_review']=dict(edition=3,plan=deepcopy(task['plan']))
    before=deepcopy(task)
    projection.recover(task)
    assert current['goal']==(row['goal'] if changed=='none' else 'Model')
    assert current['expected']==(row['expected'] if changed=='none' else 'Текстовая строка')
    assert current['depends']==['left','right']
    assert task['pending_review']['plan']==task['plan']
    assert current['bindings']==before['plan']['steps'][0]['bindings']
    assert prior==before['history'][0] and task['choices']==before['choices']
    done=deepcopy(task)
    projection.recover(task)
    assert task==done

@pytest.mark.parametrize('language,value,expected',[
    ('ru','text','Текст'),('ru','text, json_text','Текст, Текст в формате JSON'),
    ('ru','string','string'),('ru','text output','text output'),
    ('en','integer','Integer'),('de','boolean','Wahrheitswert'),('xx','text','text'),('fr','text','Texte')])
def test_only_result_types(language,value,expected):
    doc=dict(stages=[dict(goal=value,expected=value)],bindings=dict(task=dict(value=value)))
    run=dict(dialogue=dict(response_language=language),chat_context=dict(outline=dict(inputs=[dict(column_names=['string'])])))
    task_protocol.normalize_results(run,doc)
    assert doc['stages']==[dict(goal=value,expected=expected)] and doc['bindings']['task']['value']==value

def test_helper_sync_uses_exact_provenance():
    row=stage('summary','Отобрать события','events')
    op=dict(kind='text',profile='small',version=1)
    t=dict(choices=dict(summary=op),plan=dict(steps=[row]))
    row['bindings']['task']=dict(value=projection.helper_instruction(row,t['plan']))
    original=deepcopy(t)
    t['history']=[original]
    row['goal']='Разделить события по дням'
    new=deepcopy(t['plan'])
    new['steps'][0]['goal']='Разделить события по неделям'
    ctx=dict(previous_plan=t['plan'],outline=dict(goal='change'),helper_sources=projection.helper_sources(t))
    assert ctx['helper_sources']==dict(summary='generated')
    projection.update_helpers(ctx,new)
    assert new['steps'][0]['bindings']['task']['value']=='Разделить события по неделям\nСписок записей'
    row['bindings']['task']['value']='Инструкция редактора'
    ctx['helper_sources']=projection.helper_sources(t)
    assert ctx['helper_sources']==dict(summary='custom')
    with pytest.raises(PythonFailure) as err:projection.update_helpers(ctx,new)
    assert err.value.details['issues'][0]['code']=='semantic_custom_instruction'
    assert row['bindings']['task']['value']=='Инструкция редактора'

@pytest.mark.parametrize('latest,remove,add',[
    ('Оставь записи со статусом Архив','Удалить все строки со статусом Архив','Показать записи со статусом Архив'),
    ('Keep records with status Deferred','Discard items with status Deferred','Append records with status Deferred'),
    ('Zeilen mit Status Spät behalten','Zeilen mit Status Spät entfernen','Zeilen mit Status Spät behalten'),
    ('Не удаляй записи «Ожидание»','Исключить записи «Ожидание»','Добавить записи «Ожидание»'),
    ('Retain orders labeled "On hold"','Remove orders labeled "On hold"','Keep orders labeled "On hold"')])
def test_consumers_cannot_recover_removed_records(latest,remove,add):
    rows=[stage('original','Read'),stage('subset',remove,'original'),stage('group','Group','subset'),stage('end',add,'group')]
    info=dict(stages=rows,corrections=['old',latest])
    before=deepcopy(rows)
    assert revisions(info)[0]['stage']=='subset' and before==rows
    plan=dict(steps=rows)
    with pytest.raises(PythonFailure) as err:task_patch.verify_delta(dict(steps=before),plan,info)
    detail=err.value.details
    assert task_recovery.issue_location(detail['issues'][0],{},detail['draft'])==dict(
        code='semantic_discard',path='$.steps.end',source_number=2,step_number=4)
    rows[-1]=stage('end',add,'group','original')
    verify_flow(plan,info)
    rows[-1]=stage('end',add,'group')
    rows[1]=stage('subset',latest,'original')
    verify_flow(plan,info)

@pytest.mark.parametrize('remove', ['Удалить маркер «Архив»','Не удалять строки со статусом Архив','Удалить записи «Архивная»','Удалить дубли'])
def test_labels_are_not_records(remove):
    verify_flow(dict(steps=[stage('a',remove),stage('b','Добавить записи «Архив»','a')]),
                dict(corrections=['Включить записи «Архив»']))

@pytest.mark.parametrize('request_text,goal',[
    ('Оставить события со статусом Архив', 'Удалить события со статусом Архив'),
    ('Удалить события со статусом Архив', 'Оставить события со статусом Архив'),
    ('Включи задачи со статусом Новое, пометь [Y]','Добавить задачи со статусом Новое'),
    ('Keep tasks with status Closed','Remove tasks with status Closed and append tasks with status Closed')])
def test_same_stage_conflicts(request_text,goal):
    with pytest.raises(PythonFailure) as exc:
        verify_flow(dict(steps=[stage('a',goal)]),dict(corrections=[request_text]))
    assert exc.value.details['issues'][0]['code'] in ('semantic_discard','semantic_selection_conflict')

def test_catalog_covers_dialogue_languages():
    from spl.personal.dialogue import LANGUAGES
    for lang in LANGUAGES:
        assert all(projection.display_result(value,lang)!=value for value in projection._TYPES)


def test_terminal_filter_is_not_hidden_by_earlier_inclusion():
    goal='Keep items with status Deferred'
    with pytest.raises(PythonFailure):
        verify_flow(dict(steps=[stage('a',goal),stage('b','Drop records with status Deferred','a')]),
                    dict(corrections=[goal]))
    verify_flow(dict(steps=[stage('a','Remove duplicate records with status Deferred')]),dict(corrections=[goal]))


def test_multiword_status_and_independent_choice():
    from spl.personal.task_flow_rules import selection_targets
    assert selection_targets(['Keep orders with status “In review”'])=={'in review':'keep'}
    assert selection_targets(['Remove orders with status Delta','Keep orders with status Gamma'])=={'gamma':'keep'}
    assert selection_targets(['Keep orders labeled "In transit"'])=={'in transit':'keep'}
    assert task_patch.output_extension([dict(id='s',role='report')],'Добавь в отчёт число записей')=='s'
