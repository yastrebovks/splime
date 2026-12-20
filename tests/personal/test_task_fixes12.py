"""Targeted regressions for display text, repair identity and prerequisite questions."""
from copy import deepcopy

import pytest
from spl.personal import task_outline as outline, task_protocol as protocol
from spl.personal.agents import StopAgent
from spl.personal.local_python.service import PythonFailure
from .test_task_corrections import setup, python_service
from .test_task_fixes4 import send, capture
from .test_task_fixes5 import enable


def run_data(goal='Сравни два набора записей',lang='ru'):
    info=dict(goal=goal,inputs=[dict(field='input',column_names=['zone','model1','TrafficType','status'])],
              answers=[],corrections=[],stages=[])
    return dict(dialogue=dict(response_language=lang),chat_context=dict(outline=info,edition=1))


@pytest.mark.parametrize('label',[
    'Получить ROC-AUC, Gini и матрицы ошибок для model1',
    'Сравнительные метрики: AUC, Gini, точность порогов для DPD5',
    'Данные с индикатором train/test',
    'Проверить разметку UTF-8, OpenXML и Markdown',
    'Рассчитать по zone и TrafficType, сохранить status',
    'График с метками `group label` и SKU_A',
])
def test_neutral_terms_in_russian(label):
    assert not protocol.translations(run_data(),dict(stages=[dict(expected=label)]))


@pytest.mark.parametrize('label',[
    'Please select the sample.', 'Построить график. Please choose the format.',
    'Показать missing values для model1', 'Уточните порог (threshold)',
    'Все готово. Verify the result.', 'Уточнить выборку (answers)',
    'Расчёт стаtистики', 'Confirm', 'Какой нужен report?',
])
def test_foreign_prose_and_protocol_keys_still_need_repair(label):
    assert protocol.translations(run_data(),dict(question=label))==[[['question'],label]]


def test_options_and_title_override_are_scoped():
    r=run_data()
    r['dialogue'].update(output_scope='title',output_language='en')
    raw=dict(title='Compare the results',question='Какой формат?',options=['JSON','Please select the format','Текст'])
    assert protocol.translations(r,raw)==[[['options',1],raw['options'][1]]]
    assert protocol.translations(r,dict(title='Сравните результаты',goal='Compare the results'))==[
        [['title'],'Сравните результаты'],[['goal'],'Compare the results']]
    assert not protocol.translations(run_data(lang='en'),dict(title='Compare results',goal='Check the file'))


def test_repairs_preserve_exact_columns_numbers_and_names():
    r=run_data()
    raw=dict(question='Please verify status, AUC, Gini and 17 rows.')
    r['translation']=dict(raw=deepcopy(raw),fields=protocol.translations(r,raw),edition=1)
    _,wire,_=protocol.translate_request(r)
    assert 'TrafficType' not in wire[0]['content']
    for invalid in ('Проверьте zone, AUC, Gini и 17 строк.', 'Проверьте status, AUC, Фини и 17 строк.',
                    'Проверьте status, AUC, Gini и 71 строку.'):
        with pytest.raises(PythonFailure):
            protocol.translated(r,{'t0':invalid})
    fixed='Проверьте status, AUC, Gini и 17 строк.'
    assert protocol.translated(r,{'t0':fixed})=={'question':fixed}
    assert r['translation']['raw']==raw


class Recorder:
    def __init__(self,run):self.run=run
    def _update(self,key,**changes):self.run.update(changes)
    def _event(self,*args,**kwargs):pass


def test_repeated_identical_error_stops_but_distinct_fields_can_be_fixed():
    r=dict(run_data(),id='run')
    agents=Recorder(r)
    report=protocol.failure('language','$.display')
    def fail(path,text):
        r['translation']=dict(fields=[[path,text]],edition=1)
        protocol.remember(agents,r,report)
    fail(['stages',0,'goal'],'Please verify')
    with pytest.raises(StopAgent):fail(['stages',0,'goal'],'Please verify')
    fail(['stages',0,'goal'],'Please choose')
    assert r['repair_counts']==dict(language=2)
    with pytest.raises(StopAgent):fail(['title'],'Please compute')
    assert 'Please' not in str(r['plan_diagnostic'])


@pytest.mark.parametrize('goal,lang',[
    ('Сравни два прогноза. Если достаточно данных, построй новую модель и оцени её качество. Предложи план и задай вопросы.', 'ru'),
    ('Compare predictions, train a separate model and evaluate its quality.', 'en'),
])
def test_required_decisions_before_plan(goal,lang):
    r=run_data(goal,lang)
    ctx=r['chat_context']
    mode,wire,schema=outline.request(r)
    assert mode=='question' and 'stages' not in schema['properties']
    assert all(key in wire[0]['content'] for key in ('population','missing','split'))
    assert ('in Russian.' if lang=='ru' else 'in English.') in wire[0]['content']
    ctx['outline']['answers']=[dict(text='Все записи, пропуски исключить. Обучение на train, проверка на test.')]
    assert outline.request(r)[0]=='coverage'
    ctx['outline']['answers']=[dict(text='Все записи, пропуски исключить.')]
    mode,wire,_=outline.request(r)
    assert mode=='question' and 'split' in wire[0]['content']
    ctx['outline']['answers']=[dict(text='Без обучения.')]
    assert outline.request(r)[0]!='question'


def test_new_question_stays_localized_and_uses_original_contract(python_service,monkeypatch):
    s,c=setup(python_service,monkeypatch)
    key=send(s,c,'Сравни результаты моделей.')
    enable(s,key)
    question='Какое поле использовать для AUC, Gini и DPD5?'
    wire=capture(s,monkeypatch,[dict(result=dict(question=question,title='',stages=[],options=['model1','model2']))])
    s.agents._loop(key)
    r=s.agents._read(key)
    assert r['state']=='waiting_for_answer' and r['pending']['question']==question
    assert not r.get('repair_counts') and len(wire)==1
    assert not s.studio.history()


@pytest.mark.parametrize('label',[
    'Проверить индекс Gini на отложенной выборке',
    'Подтвердите доли 70 % train / 30 % test, стратификацию по dpd5',
    'Сравнение AUC, KS, Gini, доли dpd5 и др. для каждой модели',
])
def test_display_strings_with_distinct_partition_names(label):
    assert protocol.translations(run_data(),dict(expected=label))==[]


def test_translation_repair_uses_progress_not_one_shared_location(python_service,monkeypatch):
    s,c=setup(python_service,monkeypatch)
    key=send(s,c,'Проверь 37 строк.')
    enable(s,key)
    question='Какие 37 строк выбрать?'
    wire=capture(s,monkeypatch,[
        dict(result=dict(question='Which 37 rows should I use?',title='',stages=[])),
        dict(result={'t0':'Which 37 rows to select?'}),
        dict(result={'t0':question})])
    s.agents._loop(key)
    r=s.agents._read(key)
    assert r['state']=='waiting_for_answer' and r['pending']['question']==question
    assert r['repair_counts']=={'language':2} and len(wire)==3
    assert not s.studio.history()


def test_training_prose_is_not_an_owner_decision():
    from spl.personal.task_requirements import split_decision
    assert not split_decision('Please train a model and evaluate it.')
    assert not split_decision('Проверить 20 % пропусков.')
    assert split_decision('На обучение 80 %, на проверку 20 %.')
    assert split_decision('Используй train для обучения и test для оценки.')


def test_question_schema_binds_each_blocker_and_rejects_unrelated_options():
    import json
    r=run_data('Построй новую модель и оцени результат на пятый день.')
    mode,wire,schema=outline.request(r)
    assert mode=='question' and 'population:' not in wire[0]['content']
    obj={'questions':{'missing':{'question':'Что делать с пропусками?'},
                      'split':{'question':'Как разделить данные?'},
                      'population':{'question':'Какие записи нужно включить?'}}}
    assert protocol.strict(json.dumps(obj),schema)==obj
    text=outline.proposal(r,obj)['arguments']['question']
    assert text=='1. Какие записи нужно включить?\n2. Что делать с пропусками?\n3. Как разделить данные?'
    with pytest.raises(PythonFailure):
        protocol.strict(json.dumps(dict(obj,options=['Необоснованное предположение'])),schema)
    del obj['questions']['missing']
    with pytest.raises(PythonFailure):
        protocol.strict(json.dumps(obj),schema)


def test_requested_report_is_not_cancellation():
    info=run_data('Сравни разные пороги. Мне нужен понятный отчёт с графиками.')['chat_context']['outline']
    assert set(outline.requested(info))>={'compare','options','chart','report'}
    info['corrections']=['Отчёт не нужен.']
    assert 'report' not in outline.requested(info)
    assert 'chart' in outline.requested(info)


@pytest.mark.parametrize('noisy',[
    'Какой пул записей qualifies для сравнения?',
    'population: какие записи включать?',
    'Which records are eligible?',
])
def test_typed_question_recovers_only_one_bad_field(python_service,monkeypatch,noisy):
    s,c=setup(python_service,monkeypatch)
    key=send(s,c,'Построй модель и оцени её качество.')
    enable(s,key,inputs=[dict(field='file1',column_names=['source','event'])])
    good=['Что делать с пропусками в event?','Как разделить данные для обучения и проверки?']
    value={'questions':{'population':{'question':noisy},'missing':{'question':good[0]},'split':{'question':good[1]}}}
    wire=capture(s,monkeypatch,[dict(result=value)])
    s.agents._loop(key)
    r=s.agents._read(key)
    assert r['state']=='waiting_for_answer' and len(wire)==1
    question=r['pending']['question']
    assert 'Какие записи включать' in question and noisy not in question and all(q in question for q in good)
    assert not r['pending']['options'] and not r.get('task_plan') and not s.studio.history()
    assert set(wire[0]['schema']['properties'])=={'questions'}


def test_compound_label_repair_keeps_source_identifiers_and_offsets():
    import json
    r=run_data()
    r['chat_context']['outline']['answers']=[dict(text='Обучение на train, проверка на test по полю sample.')]
    raw=dict(train=dict(goal="Обучить на train‑subset (sample='train') с model1"),
             evaluate=dict(goal="Оценить на test‑subset (sample='test') по AUC и Gini"),
             report=dict(expected='Отчёт за 30 дней'))
    bad=protocol.translations(r,raw)
    r['translation']=protocol.translation_source(r,raw,bad)
    mode,wire,schema=protocol.translate_request(r)
    assert mode=='translate' and json.loads(wire[1]['content'])=={'w0':'subset'}
    assert schema['required']==['w0']
    fixed=protocol.translated(r,dict(w0='подвыборка'))
    assert not protocol.translations(r,fixed)
    assert fixed['train']['goal']==raw['train']['goal'].replace('subset','подвыборка')
    assert fixed['evaluate']['goal']==raw['evaluate']['goal'].replace('subset','подвыборка')
    assert fixed['report']==raw['report']
    with pytest.raises(PythonFailure):
        protocol.translated(r,dict(w0='change 37'))


def test_hyphenated_foreign_expression_repaired_as_a_unit():
    r=run_data()
    raw=dict(expected='Оценить на hold‑out‑set и сохранить показатель для model1.')
    bad=protocol.translations(r,raw)
    r['translation']=protocol.translation_source(r,raw,bad)
    assert r['translation']['words']==['hold‑out‑set']
    fixed=protocol.translated(r,dict(w0='отложенной выборке'))
    assert fixed==dict(expected='Оценить на отложенной выборке и сохранить показатель для model1.')
