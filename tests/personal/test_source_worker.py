from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace

import pytest

from spl.personal.artifact_client import ArtifactClient
from spl.personal.source_worker import stage,materialize
from spl.personal.local_python.service import PythonFailure
from spl.personal.validation import new_id
from .test_sources import sources,upload,file_source,ref
from .test_local_python import python_service,source


def test_selected_file_worker_facade_and_final_output_scopes(sources,tmp_path):
    selected=file_source(sources,b'neutral text\n','notes.txt');entity=new_id();directory=tmp_path/entity;directory.mkdir()
    value=sources.resolve(ref(selected),scope=('function',entity))
    context=stage(sources.service,entity,directory,{'source':value})
    client=ArtifactClient(context)
    with client.open(value,'r') as stream:assert stream.read()=='neutral text\n'
    with pytest.raises(ValueError):client.open(value,'w')
    with pytest.raises(ValueError):client.open('media:foreign')
    output=client.output('result.json');output.write_text('{"count":2}')
    token=client.publish(output)
    task=dict(id=entity,state='succeeded',exit_confirmed=False,result={'document':token})
    assert materialize(sources.service,deepcopy(task),directory)['result']['document']==token
    task['exit_confirmed']=True
    done=materialize(sources.service,deepcopy(task),directory);result=done['result']['document']
    assert result.startswith('media:') and result!=value
    with sources.media.opened(result,('function',entity)) as (stream,metadata):assert json.load(stream)=={'count':2}
    assert done['artifact_outputs'][0]['filename']=='result.json'
    assert materialize(sources.service,deepcopy(task),directory)['result']==done['result']
    with pytest.raises(PythonFailure):sources.media.resolve(result,('owner',sources.store.owner_id))
    assert sources.media.resolve(value,('function',entity))['sha256']==selected['artifact']['sha256']


def test_no_foreign_output_paths_or_links_and_no_unknown_end_publication(sources,tmp_path):
    entity=new_id();directory=tmp_path/entity;directory.mkdir();client=ArtifactClient(stage(sources.service,entity,directory,{}))
    outside=tmp_path/'outside.txt';outside.write_text('outside')
    with pytest.raises(ValueError):client.publish(outside)
    linked=client.output('link.txt');linked.symlink_to(outside)
    with pytest.raises(ValueError):client.publish(linked)
    with pytest.raises(ValueError):client.output('../outside.txt')
    foreign='artifact-output:'+new_id()
    task=dict(id=entity,state='unknown',exit_confirmed=False,result=foreign)
    assert materialize(sources.service,task,directory)['state']=='unknown'
    task.update(state='succeeded',exit_confirmed=True)
    with pytest.raises(PythonFailure):materialize(sources.service,task,directory)


def test_changed_published_bytes_are_refused(sources,tmp_path):
    entity=new_id();directory=tmp_path/entity;directory.mkdir();context=stage(sources.service,entity,directory,{})
    client=ArtifactClient(context);path=client.output('document.txt');path.write_text('original');token=client.publish(path)
    published=Path(context['directory'])/'outputs'/'.published'/token.split(':')[1]
    published.chmod(0o600);published.write_text('tampered')
    with pytest.raises(PythonFailure) as error:materialize(sources.service,dict(id=entity,state='succeeded',exit_confirmed=True,result=token),directory)
    assert error.value.code=='function_artifact_changed'
    assert sources.media.usage()['objects']==0


def test_selected_input_replacement_cannot_expand_facade_scope(sources,tmp_path):
    selected=file_source(sources,b'allowed','input.txt');entity=new_id();directory=tmp_path/entity;directory.mkdir()
    value=sources.resolve(ref(selected),scope=('function',entity));context=stage(sources.service,entity,directory,{'source':value})
    client=ArtifactClient(context);path=Path(context['inputs'][value]['path'])
    replacement=path.with_name('replacement');replacement.write_bytes(b'foreign');replacement.replace(path)
    with pytest.raises(ValueError):client.open(value)


def test_actual_approved_function_source_output_next_function(python_service,monkeypatch):
    p=python_service;s=p.service
    # Reuse the existing tested interpreter; no package/env preparation/download.
    monkeypatch.setattr(p.environment,'function',lambda _: (sys.executable,[],None))
    from spl.personal.sources import SourceService
    s.sources=SourceService(s)
    selected=file_source(s.sources,b'alpha\nbeta\n','notes.txt')
    code='''def normalize(document: str) -> str:
    from splime_task import client
    with client.artifacts.open(document, 'r') as incoming:
        text = incoming.read()
    output = client.artifacts.output('normalized.txt')
    output.write_text(text.upper(), encoding='utf-8')
    return client.artifacts.publish(output)
'''
    first=p.save(source(source=code,filename='normalize.py'))
    first=p.approve(first['id'],dict(operation_id=new_id(),source_digest=first['source_digest']))
    code2='''def summarize(document: str) -> dict:
    from splime_task import client
    with client.artifacts.open(document, 'r') as incoming:
        lines = incoming.read().splitlines()
    return {'lines': lines, 'count': len(lines)}
'''
    second=p.save(source(source=code2,filename='summarize.py'))
    second=p.approve(second['id'],dict(operation_id=new_id(),source_digest=second['source_digest']))
    def run(solution,argument):
        task=p.run(dict(operation_id=new_id(),solution_id=solution['id'],arguments={'document':argument},timeout_seconds=15))
        deadline=time.monotonic()+20
        while task['state'] not in {'succeeded','failed','cancelled','interrupted','unknown','timed_out'} and time.monotonic()<deadline:
            time.sleep(.02);task=p.task(task['id'])
        assert task['state']=='succeeded',task
        assert task['exit_confirmed'] is True
        return task
    one=run(first,s.sources.resolve(ref(selected)))
    assert one['result'].startswith('media:')
    bound=s.media.grant(one['result'],('function',one['id']),s.sources.owner_scope)['media_ref']
    two=run(second,bound)
    assert two['result']=={'lines':['ALPHA','BETA'],'count':2}
    assert s.sources.preview(selected['id'])['text']=='alpha\nbeta\n'
    with pytest.raises(PythonFailure) as error:
        p.run(dict(operation_id=new_id(),solution_id=second['id'],arguments={'document':one['result']},timeout_seconds=15))
    assert error.value.code=='media_scope_denied'


def test_full_csv_rows_options_ambiguity_and_actual_function(python_service,monkeypatch):
    p=python_service;s=p.service;monkeypatch.setattr(p.environment,'function',lambda _: (sys.executable,[],None))
    from spl.personal.sources import SourceService
    s.sources=SourceService(s)
    content='Ignored preface\nt;x;note\n'+''.join(f'01/02/2026;{index},25;row\n' for index in range(240))
    selected=file_source(s.sources,content.encode(),'series.csv')
    options=dict(header_row=1,separator=';',date_format='dmy',decimal=',',columns=['t','x'],time_column='t')
    entity=new_id();directory=p.root/entity;directory.mkdir()
    scoped=s.sources.resolve(ref(selected),scope=('function',entity))
    client=ArtifactClient(stage(s,entity,directory,{'table':scoped}))
    rows=list(client.rows(scoped,options))
    assert len(rows)==240 and rows[0]=={'t':'2026-02-01','x':0.25} and rows[-1]['x']==239.25
    with pytest.raises(ValueError) as error:list(client.rows(scoped,{**options,'date_format':'iso'}))
    assert error.value.code=='artifact_table_date_ambiguous' and error.value.row_number==3
    with pytest.raises(ValueError) as error:list(client.rows(scoped,{**options,'decimal':'.'}))
    assert error.value.code=='artifact_table_number_ambiguous'
    code='''def summarize(table: str, options: dict) -> dict:
    from splime_task import client
    count = 0
    total = 0
    dates = set()
    for row in client.artifacts.rows(table, options):
        count += 1
        total += row['x']
        dates.add(row['t'])
    return {'count': count, 'sum': total, 'dates': sorted(dates)}
'''
    saved=p.save(source(source=code,filename='summarize.py'));saved=p.approve(saved['id'],dict(operation_id=new_id(),source_digest=saved['source_digest']))
    task=p.run(dict(operation_id=new_id(),solution_id=saved['id'],arguments={'table':s.sources.resolve(ref(selected)),'options':options},timeout_seconds=15))
    deadline=time.monotonic()+20
    while task['state'] not in {'succeeded','failed','unknown','interrupted','cancelled','timed_out'} and time.monotonic()<deadline:
        time.sleep(.02);task=p.task(task['id'])
    assert task['state']=='succeeded' and task['exit_confirmed'],task
    assert task['result']=={'count':240,'sum':sum(i+0.25 for i in range(240)),'dates':['2026-02-01']}


def test_xlsx_rows_missing_dependency_and_controlled_optional_path(sources,tmp_path,monkeypatch):
    from .test_sources import workbook
    selected=file_source(sources,workbook(),'input.xlsx');entity=new_id();directory=tmp_path/entity;directory.mkdir()
    scoped=sources.resolve(ref(selected),scope=('function',entity));client=ArtifactClient(stage(sources.service,entity,directory,{'table':scoped}))
    monkeypatch.setitem(sys.modules,'openpyxl',None)
    with pytest.raises(ValueError) as error:list(client.rows(scoped,dict(sheet='First',decimal='.')))
    assert error.value.code=='artifact_table_dependency_needed' and 'declared environment' in str(error.value)
    # Mechanical lazy-adapter coverage only. The production report separately
    # states whether an actual declared openpyxl Function environment exists.
    calls=[]
    class Workbook:
        sheetnames=['First','Second']
        def __getitem__(self,name):
            assert name=='Second'
            return SimpleNamespace(iter_rows=lambda **kwargs:iter([('t','x'),('01/02/2026','1,25'),('02/02/2026','2,5')]))
        def close(self):calls.append('close')
    def load(stream,**kwargs):calls.append(kwargs);assert stream.read(4)==b'PK\x03\x04';return Workbook()
    monkeypatch.setitem(sys.modules,'openpyxl',SimpleNamespace(load_workbook=load))
    rows=list(client.rows(scoped,dict(sheet='Second',date_format='dmy',decimal=',')))
    assert rows==[{'t':'2026-02-01','x':1.25},{'t':'2026-02-02','x':2.5}]
    assert calls==[dict(read_only=True,data_only=True,keep_links=False),'close']


def test_actual_approved_function_inspects_named_legacy_source_without_inline_file_bytes(python_service,monkeypatch):
    from spl.personal.sources import SourceService
    from .test_sources import legacy_unnamed
    p=python_service;s=p.service;s.sources=SourceService(s)
    monkeypatch.setattr(p.environment,'function',lambda _: (sys.executable,[],None))
    first=file_source(s.sources,b'Name,value\nExample,7\n','dataset.csv')
    second=s.sources.save(dict(operation_id=new_id(),id=first['id'],expected_revision=1,name='Dataset',kind='file',media_ref=first['artifact']['media_ref']))
    stored=legacy_unnamed(s.sources,second)
    code='''def overview(document: str) -> dict:
    from splime_task import client
    value = client.artifacts.inspect(document)
    return {'filename': value['filename'], 'columns': [column['name'] for column in value['columns']],
            'sample': value['rows'], 'complete_dataset': value['projection']['complete_dataset']}
'''
    function=p.save(source(source=code,filename='overview.py'))
    function=p.approve(function['id'],dict(operation_id=new_id(),source_digest=function['source_digest']))
    selected=s.sources.resolve(ref(second))
    task=p.run(dict(operation_id=new_id(),solution_id=function['id'],arguments={'document':selected},timeout_seconds=15))
    deadline=time.monotonic()+20
    while not task.get('exit_confirmed') and time.monotonic()<deadline:
        time.sleep(.02);task=p.task(task['id'])
    assert task['state']=='succeeded' and task['exit_confirmed'] is True,task
    assert task['result']=={'filename':'dataset.csv','columns':['Name','value'],'sample':[['Example',7]],'complete_dataset':False}
    assert s.sources.get(ref(second))['identity_digest']==stored['identity_digest']


@pytest.mark.parametrize("link,expected", [
    ('', 'artifact_table_dependency_needed'),
    (' TargetMode="External"', 'artifact_table_workbook'),
    (' Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/chartsheet"', 'artifact_table_workbook'),
    (' Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet"', None),
])
def test_bare_xlsx_reader_requires_unambiguous_internal_worksheet(link,expected):
    import io
    import zipfile
    from spl.personal.artifact_tables import ArtifactTableError,workbook_values
    from .test_sources import workbook
    stream=io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(workbook())) as original,zipfile.ZipFile(stream,'w') as output:
        for name in original.namelist():
            data=original.read(name)
            if name=='xl/_rels/workbook.xml.rels':
                data=data.replace(b'Id="rId2"',b'Id="rId2"'+link.encode())
            output.writestr(name,data)
    rows=workbook_values(stream,{'sheet':'Second'})
    if expected:
        with pytest.raises(ArtifactTableError) as exc:
            list(rows)
        assert exc.value.code==expected
    else:
        assert list(rows)==[['Only header']]
