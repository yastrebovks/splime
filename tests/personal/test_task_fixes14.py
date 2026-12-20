"""Regressions from the two workbooks, subtitles, checklist and meeting trials."""
import io

import pytest

from spl.personal.task_ports import inspect_ports
from spl.personal.task_lineage import allows
from spl.personal.task_shapes import check_values
from spl.personal.task_handoff import inputs
from spl.personal.local_python.service import PythonFailure
from .test_task_corrections import setup,register,python_service,file
from .test_task_chat import decide,propose,wait_review,upload

PREP='''def read(ref: str) -> str:
    """Keep every row."""
    from splime_task import client
    return client.artifacts.table(ref)
'''
COUNT='''def count(ref: str) -> int:
    from splime_task import client
    n = 0
    for row in client.artifacts.rows(ref):
        n += int(row['value'])
    return n
'''
EDGE={'step':{'id':'read','output':'result'}}


def operation(code):
    return dict(kind='function',inputs={'properties':{}},
                port_purposes=inspect_ports({'entrypoint':code.split('(')[0].split()[-1],'source':code}))


def workbook(rows):
    from openpyxl import Workbook
    data=io.BytesIO()
    w=Workbook()
    for row in rows:w.active.append(row)
    w.save(data)
    return data.getvalue()


@pytest.mark.parametrize('excel',[False,True])
def test_stream_through_real_process(python_service,monkeypatch,excel):
    p=python_service
    s,c=setup(p,monkeypatch)
    first=register(p,'Read',PREP)
    second=register(p,'Count',COUNT)
    plan=dict(title='Count',steps=[
        dict(id='read',goal='Read',expected='table',recommendation=first['key'],bindings={'ref':{'field':'file1'}}),
        dict(id='sum',goal='Count',expected='integer',recommendation=second['key'],bindings={'ref':EDGE})])
    attachment=upload(s.sources,workbook([['value','id'],[17,1],[25,2]]),'book.xlsx')['media_ref'] if excel else file(s,b'id,value\n1,25\n2,17\n')
    c=decide(s,propose(s,c,plan,'Count',[attachment]),'approve')
    for op in [first,second]:c=decide(s,c,'use',key=op['key'])
    c=wait_review(s,decide(s,c,'run'))
    assert c['task']['phase']=='paused',c['task'].get('summary')
    c=wait_review(s,decide(s,c,'continue'))
    assert c['task']['phase']=='succeeded',c['task'].get('summary')
    assert s.processes.results(c['task']['run_id'])['outputs']['sum']['value']==42


def test_lossless_reference_and_reader_are_distinct():
    prep=operation(PREP)
    assert prep['port_purposes']['$files']['complete']
    assert allows(operation(COUNT),'ref',EDGE,{'read':prep})
    assert not allows(operation("def echo(ref: str) -> str: return ref"),'ref',EDGE,{'read':prep})
    assert not allows(operation(COUNT),'ref',EDGE,{'read':operation(COUNT)})
    assert not operation(PREP.replace('table(ref)','table(ref, {})'))['port_purposes']['$files']['complete']
    assert operation(PREP.replace('table(ref)','rows(ref)').replace('return client.artifacts.rows(ref)','return list(client.artifacts.rows(ref))'))['port_purposes']['$files']['complete']


@pytest.mark.parametrize('path,ok',[("['srt']",False),("['original']",True),("['records'][0]['start']",True),
                                    ("['records'][0]['time']",False),(".get('optional')",True)])
def test_caption_structure(path,ok):
    first=operation("def parse(x: str) -> dict: return {'original':x, 'records':[{'start':1}]}")
    next_op=operation("def render(data: dict) -> str: return str(data"+path+")")
    assert allows(next_op,'data',EDGE,{'read':first})==ok
    run=dict(snapshot={'graph':{'task_context':{'dialogue':{'response_language':'ru'}}}},
             steps=[dict(id='read',state='succeeded',end_confirmed=True,result={'original':'x','records':[{'start':1}]})])
    step=dict(id='render',bindings={'data':EDGE})
    if ok:check_values(step,next_op,run)
    else:
        with pytest.raises(PythonFailure) as err:check_values(step,next_op,run)
        assert err.value.code=='task_result_shape' and 'Отсутствует поле' in err.value.public_message


def test_text_helper_uses_dependencies_only():
    task=dict(plan=dict(steps=[dict(id='a'),dict(id='b')]),choices={
        'a':dict(outputs={'result':'object','json_text':'string'}),'b':dict(outputs={'text':'string'})})
    row=dict(bindings={'prior':dict(step=dict(id='b',output='text'))},depends=['a','b'])
    assert inputs(task,row,text=True)==dict(**row['bindings'],result_a=dict(step=dict(id='a',output='json_text')))
    assert len(row['bindings'])==1
    task['choices']['a']['table_output']=True
    with pytest.raises(PythonFailure):inputs(task,row,text=True)


@pytest.mark.parametrize('q',['id','Final question, id','Завершающий вопрос, id','Что-то','?','1. Какой срок?\n2. Какой формат?'])
def test_avoid_placeholders_and_grouped_duplicates(q):
    from spl.personal.plan_checks import Issues
    from spl.personal.task_clarifications import validate_question
    issues=Issues({})
    validate_question({'answers':[{'question':'Какой формат?'}]},q,'topic',issues)
    assert issues.count==1


@pytest.mark.parametrize('text',['Говорю, все это не важно. Идем дальше','Забей, давай дальше.','Okay, move on.'])
def test_casual_continue_never_counts_as_confirmation(text):
    from .test_task_fixes13 import plan,reply
    from spl.personal.task_clarifications import choices,direct_answers
    info=reply(plan(),text)
    assert choices(info)=={'missing':'deferred','split':'deferred'}
    assert not direct_answers(info)


def test_negative_missing_value_is_not_a_user_refusal():
    from .test_task_fixes13 import plan,reply
    from spl.personal.task_clarifications import choices,direct_answers
    info=reply(plan(),'DPD5 нет - значит не дозрел заем до этой даты. Остальное реши сам.')
    assert direct_answers(info)['missing'].startswith('DPD5 нет')
    assert choices(info)['split']=='delegated'
    assert not choices(reply(plan(),'Не продолжай. Давай дальше.'))


@pytest.mark.parametrize('first,second,conflict',[
    ('Список без “!”','С отдельным маркером “! ”',True),
    ('Remove marker "?"','Add marker "?"',True),
    ('Список без «!»','С отдельным маркером «+»',False),
    ('Оформить каждую‑','Список',True),
    ('Использовать sample','Случайное деление 70/30',True),
    ('Использовать sample','Не делить случайным образом',False)])
def test_review_with_otherwise_valid_topology(first,second,conflict):
    from spl.personal.task_semantics import wording
    plan=dict(steps=[dict(id='last',goal=first,expected=second)],requirements={'split':'sample'})
    assert bool(wording(plan,{}))==conflict


def test_bare_sheet_stream_and_no_silent_multisheet():
    from spl.personal.artifact_tables import records,workbook_values,ArtifactTableError
    from openpyxl import Workbook
    import datetime
    raw=workbook([['Имя','Срок','Сумма'],['А',None,2],['Б',datetime.date(2025,2,1),None]])
    result=list(records(workbook_values(io.BytesIO(raw),{}),{}))
    assert result[0]=={'Имя':'А','Срок':None,'Сумма':2}
    assert str(result[1]['Срок']).startswith('2025-02-01')
    book=Workbook()
    book.create_sheet('two').append(['header'])
    data=io.BytesIO()
    book.save(data)
    with pytest.raises(ArtifactTableError):list(workbook_values(data,{}))
    assert list(workbook_values(data,{'sheet':'two'}))==[['header']]


def test_explicit_alternatives_checked_and_optional_fallback_allowed():
    producer=operation("def captions(text:str)->dict: return {'original':text,'records':[]}")
    consumer="""def clean(data:dict)->str:
    if 'srt' in data: return data['srt']
    elif 'content' in data: return data['content']
    elif 'text' in data: return data['text']
    else: raise ValueError('missing input')
"""
    assert not allows(operation(consumer),'data',EDGE,{'read':producer})
    assert allows(operation(consumer.replace("'content'","'original'")),'data',EDGE,{'read':producer})
    assert allows(operation(consumer.replace("raise ValueError('missing input')","return ''")),'data',EDGE,{'read':producer})


def test_text_not_workbook_and_module_import():
    from spl.personal.task_lineage import accepts_format
    read=dict(port_purposes=inspect_ports(dict(entrypoint='read',source="""from splime_task import client
def read(ref:str)->str:
    with client.artifacts.open(ref,'r') as f:
        return f.read()
""")))
    assert read['port_purposes']['$files']['formats']=={'ref':'text'}
    assert not accepts_format(read,'ref',{'task_format':'workbook'})
    assert accepts_format(read,'ref',{'task_format':'document'})
    assert not accepts_format(operation(PREP),'ref',{'task_format':'document'})
    assert not allows(read,'ref',EDGE,{'read':operation(PREP)})


def test_zipfile_helper_reads_the_archive_but_unused_helper_does_not_count():
    code="""def read(ref:str)->str:
    from zipfile import ZipFile
    from splime_task import client
    with client.artifacts.open(ref,'rb') as stream, ZipFile(stream) as book:
        def part(name):
            return book.read(name)
        return part('xl/workbook.xml').decode()
"""
    assert operation(code)['port_purposes']['$files']['names']==['ref']
    assert '$files' not in operation(code.replace("return part('xl/workbook.xml').decode()","return 'no'"))['port_purposes']


@pytest.mark.parametrize('feedback,suffix',[('Запиши как есть в файл srt','srt'),('Save unchanged to .md','md'),
                                            ('Save to HTML and change the layout',None),('save unchanged .txt or .csv',None)])
def test_export_requires_verbatim_owner_request(feedback,suffix):
    from spl.personal.task_handoff import export_adapter
    task=dict(plan=dict(steps=[{'id':'raw','role':'prepare'},{'id':'edit','role':'compute'}]))
    ports={k:{'step':{'id':k}} for k in ('raw','edit')}
    code=export_adapter(task,{'role':'report'},ports,{k:{'type':'string'} for k in ports},feedback)
    if suffix:
        assert 'result.'+suffix in code and 'path.write_bytes(edit.encode' in code
        assert 'artifacts.open' not in code
    else:assert code is None


def test_superseded_rule_is_explicit_and_revisable():
    from spl.personal.task_handoff import exclude_superseded,check_report
    assert exclude_superseded(['Без повторов и отменённого.'])
    assert not exclude_superseded(['Без повторов и отменённого.','Верни отменённые события.'])
    assert exclude_superseded(['Omit cancelled events'])
    run={'snapshot':{'graph':{'task_context':{'policy':{'exclude_superseded':True},'stages':{'end':'report'}}}}}
    bad={'state':'succeeded','result':'The other event was cancelled.'}
    check_report(run,{'id':'end','kind':'text'},bad)
    assert bad['state']=='failed' and bad['error_code']=='task_output_mismatch'
    good={'state':'succeeded','result':'Session starts at 13:30.'}
    check_report(run,{'id':'end','kind':'text'},good)
    assert good['state']=='succeeded'


def test_ordinary_document_is_not_a_population():
    from spl.personal.task_semantics import evidence
    assert 'preserve_population' not in evidence(dict(goal='Каждый раз будем сохранять список',answers=[],corrections=[],inputs=[]),{})


def test_explicit_omission_only_filters_independent_prose_in_model_context():
    from spl.personal.task_handoff import current_material
    raw='Выступление отменили. Показ не отменили. Печать афиш передумали. Цена в евро?\nПечать отменили, а макет готов. Новая дата 6 июня.'
    ctx={'policy':{'exclude_superseded':True},'stages':{'first':'prepare','last':'report'}}
    snapshot={'graph':{'task_context':ctx}}
    step={'id':'last','bindings':{'data':{'step':{'id':'first'}}}}
    data={'data':raw,'instruction':'Без отменённых пунктов'}
    filtered=current_material(snapshot,step,data)
    assert filtered['data'].strip()=='Показ не отменили. Цена в евро?\nПечать отменили, а макет готов. Новая дата 6 июня.'
    assert data['data']==raw and data['instruction']==filtered['instruction']
    ctx['policy'].clear()
    assert current_material(snapshot,step,data)==data


@pytest.mark.parametrize('bad',['[]','["decision","action","context","review"]','[1,2,3]','["decision","action","new fact"]','{"1":"decision"}'])
def test_extraction_cannot_invent_drop_or_duplicate_records(bad):
    from spl.personal.task_extract import render,statements
    source='Ничего не покупаем. Маша сделает отчёт. Маша сделает отчёт. Срок пока не решили.'
    parts=statements(source)
    assert len(parts)==3 and render(parts,bad,'ru') is None
    text=render(parts,'["decision","action","open"]','ru')
    assert text.count('Маша')==1 and 'Ничего не покупаем.' in text and 'Срок пока не решили.' in text


def test_text_evidence_is_opt_in_and_pinned():
    from spl.personal.task_extract import requested,INSTRUCTION,prepare
    task={'plan':{'steps':[]},'files':[{}],'dialogue':{'response_language':'en'},'goal':'Meeting minutes: decisions, actions and open questions'}
    row={'role':'report','goal':'Summarize','expected':'Text'}
    assert requested(task,row)
    task['dialogue']['output_language']='ru'
    assert not requested(task,row)
    task['dialogue'].pop('output_language')
    task['goal']='Write an English play in three acts'
    assert not requested(task,row)
    snapshot={'graph':{'task_context':{'stages':{'raw':'prepare'}}}}
    step={'bindings':{'input':{'step':{'id':'raw'}}}}
    data={'input':'Hello. Goodbye.'}
    assert prepare(snapshot,step,data)==data
    step['system_prompt']=INSTRUCTION
    assert prepare(snapshot,step,data)['input']=='{"1": "Hello.", "2": "Goodbye."}'
    with pytest.raises(PythonFailure):prepare(snapshot,step,{'input':'x'*24001})


def test_text_report_has_original_source_and_bounded_dependencies():
    from spl.personal.task_handoff import helper_template
    from spl.personal.task_extract import INSTRUCTION
    row={'id':'last','role':'report','goal':'Протокол','expected':'Решения, задачи и открытые вопросы'}
    task={'goal':'Запиши протокол встречи','files':[{}],'dialogue':{'response_language':'ru'},
          'plan':{'steps':[dict(id='first',role='prepare'),dict(id='other',role='other'),row]}}
    step={'bindings':{'task':{'value':'Протокол'},'raw':{'step':{'id':'first'}}}}
    helper_template(task,row,step)
    assert step['system_prompt']==INSTRUCTION
    assert 'SOURCE (raw)' in step['prompt'] and 'other' not in step['prompt']


def test_plain_locale_changes_no_prompt(python_service,monkeypatch):
    s,c=setup(python_service,monkeypatch)
    plain=s.chats.create(dict(backend='local',model=c['model'],locale='ru-RU'))
    assert plain['ui_locale']=='ru' and not plain['system_prompt'] and not plain.get('task')


@pytest.mark.parametrize('text,conflict',[
    ('Assign sensible default owners and due dates where missing',True),
    ('Подставить недостающие сроки по умолчанию',True),
    ('Не назначать исполнителей по умолчанию',False),
    ('Do not assign default owners to missing tasks',False),
    ('Set missing owners to unassigned',False),
    ('Mark missing due dates as unknown',False),
    ('Сроки не указаны, показать пропуски',False),
    ('Set default page margins',False),
])
def test_default_format_never_imputes_source_facts(text,conflict):
    from spl.personal.task_semantics import source_only,wording
    assert source_only(['Stick to the original words. Pick sensible defaults.'])
    assert source_only(['Ничего не придумывай. Как лучше, реши сам.'])
    assert not source_only(['Дословно', 'Предложи сроки отдельно'])
    plan={'steps':[{'id':'x','goal':text,'expected':'A faithful record'}]}
    assert ('x' in wording(plan,{'source_only':True})) is conflict
    assert not wording(plan,{})


def test_literal_protocol_leaves_requested_suggestions_to_freeform_helpers():
    from spl.personal.task_extract import requested
    task={'plan':{'steps':[]},'files':[{}],'dialogue':{'response_language':'en'},
          'goal':'Meeting notes with decisions, actions and open questions. Suggest deadlines separately.'}
    assert not requested(task,{'role':'report','goal':'Summarize','expected':'Text'})


def test_explicit_persistence_cannot_be_approved_as_a_text_capability():
    from spl.personal.task_handoff import needs_storage,check_report
    from spl.personal.task_semantics import wording
    row=dict(id='a',goal='Save the generated minutes for reuse in the next meeting',
             expected='Minutes stored in a persistent location',bindings={})
    task={'plan':{'steps':[row]},'dialogue':{'response_language':'ru'}}
    with pytest.raises(PythonFailure) as exc:inputs(task,row,text=True)
    assert exc.value.code=='task_text_storage'
    assert needs_storage('Сохранить результат в файл')
    assert not needs_storage('Не сохранять в файл')
    assert not needs_storage('Write a paragraph about the meeting')
    assert not needs_storage('Сохранить формулировки источника')
    assert inputs(task,row)=={}
    run={'snapshot':{'graph':{'task_context':{'stages':{'a':'other'}}}}}
    saved={'state':'succeeded','result':'The minutes were saved.'}
    check_report(run,dict(id='a',kind='text',bindings={'task':{'value':row['goal']}}),saved)
    assert saved['state']=='failed' and saved['error_code']=='task_text_storage'
    row.update(goal='Extract action items',expected='List of owners and due dates (use sensible defaults if missing)')
    assert 'a' in wording(task['plan'],{'source_only':True})


def test_text_about_a_file_is_not_an_export():
    from spl.personal.task_handoff import needs_storage
    assert not needs_storage('Write a summary of the supplied file')
    assert needs_storage('Write the output to a file')


@pytest.mark.parametrize('variant',['plain','edited','parallel','export','chosen','different'])
def test_terminal_extraction_is_decided_by_the_requested_deliverable(variant):
    from spl.personal.task_extract import ground_terminal
    info={'inputs':[{'field':'file1'}],'goal':'Meeting minutes with decisions, action items and open questions'}
    row=dict(id='c',role='other',goal='Apply layout for minutes',expected='Formatted minutes',depends=['b'])
    plan={'steps':[dict(id='a',role='prepare'),dict(id='b',role='compute',depends=['a']),row]}
    if variant=='parallel':plan['steps'].insert(1,dict(id='d',role='compute',depends=['a']))
    if variant=='edited':info['stages']=['b']
    if variant=='chosen':row['recommendation']='chosen'
    if variant=='different':info['goal']='Create a story in ten minutes'
    if variant=='export':row['goal']='Save the minutes to a file'
    ground_terminal(plan,info,{},'en')
    assert (row['role']=='report') is (variant=='plain')
