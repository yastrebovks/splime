from copy import deepcopy
import pytest

from spl.personal.proposal_source import prepare
from .test_local_python import python_service
from .test_stage2_b8_agents import seed


CODE='def public(n: int) -> int:\n    return n + 1\n'


@pytest.mark.parametrize('source,removed',[
    ('```python\n'+CODE+'```',['markdown_code_fence']),
    ('"""\n'+CODE+'"""',['outer_python_string']),
    ('"""\n'+CODE+'"""\n<parameter=dependencies>\n[]',['duplicate_tool_parameter_tail','outer_python_string']),
])
def test_extracts_only_complete_presentation_wrappers(source,removed):
    arguments={'source':source,'dependencies':[],'mode':'draft'};before=deepcopy(arguments)
    code,receipt=prepare(source,arguments,16384)
    assert code.strip()==CODE.strip() and receipt['removed']==removed
    assert receipt['original_bytes']==len(source.encode()) and receipt['prepared_bytes']==len(code.encode())
    assert arguments==before


@pytest.mark.parametrize('source',[
    'Description\n```python\n'+CODE+'```',
    '"""\n'+CODE+'"""\n<parameter=dependencies>\n["new-package"]',
    '"""\n'+CODE+'"""\n<parameter=mode>\n"run"',
    '"""\n'+CODE+'"""\n<parameter=permissions>\n"all"',
    CODE+'\n<parameter=dependencies>\n[]',
])
def test_never_discards_unmatched_text_or_changes_parameter_values(source):
    assert prepare(source,{'dependencies':[],'mode':'draft'},16384)==(source,None)


def test_literal_extraction_never_executes_expressions_and_respects_source_budget(tmp_path):
    target=tmp_path/'not-created'
    source='__import__("pathlib").Path('+repr(str(target))+').write_text("executed")'
    assert prepare(source,{},16384)==(source,None) and not target.exists()
    wrapped='"""'+CODE+'"""'
    assert prepare(wrapped,{},8)==(wrapped,None)
    assert prepare(CODE,{},16384)==(CODE,None)


def test_actual_model_wrapper_saves_reviewable_draft_without_execution(python_service,monkeypatch):
    p=python_service;_,run,call=seed(p,monkeypatch)
    raw='"""\n'+CODE+'"""\n<parameter=dependencies>\n[]'
    call['arguments'].update(source=raw,mode='draft')
    saved=p.service.agents._read(run['id']);saved['calls']=[call];p.service.agents._save(saved)
    p.service.agents._tools(run['id']);saved=p.service.agents._read(run['id'])
    prepared=next(row for row in saved['trace'] if row['type']=='function_source_prepared')
    function=p.functions.get(prepared['solution_id'])
    assert function['source'].strip()==CODE.strip() and function['state']=='draft'
    assert function['provenance']=='generated' and not p.list('tasks')
    assert call['arguments']['source']==raw and saved['calls'][0]['arguments']['source']==raw
    assert next(row for row in saved['trace'] if row['type']=='function_draft')['solution_id']==function['id']
