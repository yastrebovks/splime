import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
import zipfile

import pytest

from spl.personal.media import MediaStore
from spl.personal.sources import SourceService
from spl.personal.source_preview import csv_preview, checked_options
from spl.personal.local_python.service import PythonFailure
from spl.personal.validation import new_id
from spl.personal.database import decode,encode
from spl.personal.validation import digest


@pytest.fixture
def sources(store):
    media=MediaStore(store)
    value=SourceService(SimpleNamespace(store=store,media=media))
    yield value
    media.close()


def upload(sources,raw,name='input.txt',scope=None):
    media=sources.media;scope=scope or sources.owner_scope
    body=dict(operation_id=new_id(),filename=name,bytes=len(raw),purpose='source')
    job=media.start(body,scope)
    for offset in range(0,len(raw),1<<20):
        chunk=raw[offset:offset+(1<<20)];media.chunk(job['id'],chunk,offset,hashlib.sha256(chunk).hexdigest(),scope)
    return media.finish(job['id'],hashlib.sha256(raw).hexdigest(),scope)


def saved(sources,value=42,**fields):
    return sources.save(dict(operation_id=new_id(),name='Selected input',kind='value',value=value,**fields))


def file_source(sources,raw,name='input.txt',**fields):
    job=upload(sources,raw,name)
    return sources.save(dict(operation_id=new_id(),name=name,kind='file',media_ref=job['media_ref'],**fields))


def ref(value):return dict(source_id=value['id'],revision=value['revision'])


def test_removal_is_reversible_metadata_and_keeps_exact_versions_and_bytes(sources):
    first=file_source(sources,b'Name,amount\nExample,7\n','analytics.csv')
    original=sources.get(ref(first))
    body=dict(operation_id=new_id(),expected_revision=1,expected_presentation_revision=0,action='archive')
    removed=sources.presentation(first['id'],body)
    assert removed['archived'] is True and removed['presentation_revision']==1
    assert sources.presentation(first['id'],body)==removed==sources.receipt(body['operation_id'])
    assert sources.list()['total']==0 and sources.list(archived=True)['sources'][0]['id']==first['id']
    assert sources.get(ref(first))==original
    assert sources.resolve(ref(first))==original['artifact']['media_ref']
    assert sources.preview(first['id'],1)['rows']==[['Example',7]]
    with sources.media.opened(original['artifact']['media_ref'],sources.owner_scope) as (stream,_):
        assert stream.read()==b'Name,amount\nExample,7\n'
    with pytest.raises(PythonFailure) as error:
        sources.presentation(first['id'],{**body,'operation_id':new_id(),'action':'restore'})
    assert error.value.code=='source_revision_conflict'
    restored=sources.presentation(first['id'],{**body,'operation_id':new_id(),'expected_presentation_revision':1,'action':'restore'})
    assert not restored['archived'] and restored['presentation_revision']==2
    assert sources.list()['total']==1 and sources.list(archived=True)['total']==0
    assert sources.get(ref(first))==original


def test_remove_receipt_cannot_be_repurposed_and_checks_content_revision(sources):
    first=saved(sources)
    body=dict(operation_id=new_id(),expected_revision=1,expected_presentation_revision=0,action='archive')
    sources.presentation(first['id'],body)
    with pytest.raises(PythonFailure) as error:sources.presentation(first['id'],{**body,'action':'restore'})
    assert error.value.code=='idempotency_conflict'
    second=sources.save(dict(operation_id=new_id(),id=first['id'],expected_revision=1,name='Edited',kind='value',value=43))
    with pytest.raises(PythonFailure) as error:
        sources.presentation(first['id'],{**body,'operation_id':new_id(),'expected_presentation_revision':1,'action':'restore'})
    assert error.value.code=='source_revision_conflict'
    assert sources.get(ref(second))['value']==43 and sources.get(ref(first))['value']==42
    assert sources.get(first['id'])['archived']


@pytest.mark.parametrize('changes',[{'action':[]},{'action':{}},{'expected_revision':True},{'expected_presentation_revision':False},{'expected_presentation_revision':-1},{'unexpected':'permission'}])
def test_source_presentation_rejects_malformed_commands_without_hiding_data(sources,changes):
    source=saved(sources)
    body=dict(operation_id=new_id(),expected_revision=1,expected_presentation_revision=0,action='archive')
    with pytest.raises(PythonFailure) as error:sources.presentation(source['id'],{**body,**changes})
    assert error.value.code=='source_presentation_invalid'
    assert sources.list()['total']==1 and sources.list(archived=True)['total']==0


def test_filenames_survive_options_revisions_collection_removal_and_scope_binding(sources):
    first=file_source(sources,b'Name,value\nExample,7\n','original.csv')
    second=sources.save(dict(operation_id=new_id(),id=first['id'],expected_revision=1,name='Friendly name',kind='file',media_ref=first['artifact']['media_ref'],options={'separator':','}))
    third=sources.save(dict(operation_id=new_id(),id=first['id'],expected_revision=2,name='Friendly name',kind='file',media_ref=second['artifact']['media_ref'],options={'separator':','}))
    for source in (first,second,third):
        assert source['artifact']['filename']=='original.csv'
        assert sources.media.metadata(source['artifact']['media_ref'],sources.owner_scope)['filename']=='original.csv'
    extra=upload(sources,b'other','notes.txt')
    collection=sources.save(dict(operation_id=new_id(),name='Collection',kind='files',items=[third['artifact']['media_ref'],extra['media_ref']]))
    remaining=sources.save(dict(operation_id=new_id(),id=collection['id'],expected_revision=1,name='Collection',kind='file',media_ref=collection['items'][0]['media_ref']))
    assert remaining['artifact']['filename']=='original.csv'
    assert [item['filename'] for item in sources.get(ref(collection))['items']]==['original.csv','notes.txt']
    assert sources.preview(first['id'],1)['rows']==sources.preview(first['id'],3)['rows']


def test_repeated_source_names_have_distinct_identity_and_file_metadata(sources):
    one=file_source(sources,b'one','first.txt')
    two=file_source(sources,b'two','second.txt')
    for source in (one,two):
        sources.save(dict(operation_id=new_id(),id=source['id'],expected_revision=1,name='Analytics Sample',kind='file',media_ref=source['artifact']['media_ref']))
    rows=sources.list(q='Analytics Sample')['sources']
    assert len(rows)==2 and len({row['id'] for row in rows})==2
    assert {row['artifact']['filename'] for row in rows}=={'first.txt','second.txt'}
    assert all(row['revision']==2 and row['created_at']>0 for row in rows)


def legacy_unnamed(sources,source):
    """An accepted pre-fix version; only synthetic test data is modified."""
    with sources.store.transaction() as conn:
        value=decode(conn.execute('SELECT body FROM experience WHERE id=?',('source/'+source['id']+'/'+str(source['revision']),)).fetchone()[0])
        value['artifact']['filename']='Source file'
        value['identity_digest']=digest({key:item for key,item in value.items() if key!='identity_digest'})
        for key in ('source/'+source['id'],'source/'+source['id']+'/'+str(source['revision'])):
            conn.execute('UPDATE experience SET body=? WHERE id=?',(encode(value),key))
        conn.execute('DELETE FROM experience WHERE id=?',('media-filename/'+value['artifact']['media_ref'],))
    return value


def test_legacy_name_is_a_readonly_display_hint_from_exact_source_history(sources):
    first=file_source(sources,b'Name,value\nExample,7\n','owner-data.csv')
    second=sources.save(dict(operation_id=new_id(),id=first['id'],expected_revision=1,name='Analytics Sample',kind='file',media_ref=first['artifact']['media_ref']))
    legacy=legacy_unnamed(sources,second)
    with sources.store.transaction() as conn:
        before=[tuple(row) for row in conn.execute('SELECT id,body FROM experience ORDER BY id')]
        refs_before=[tuple(row) for row in conn.execute('SELECT * FROM media_refs ORDER BY ref')]
    for projected in (sources.get(first['id']),sources.get(ref(second)),sources.list()['sources'][0]):
        assert projected['artifact']['filename']=='Source file'
        assert projected['artifact']['display_filename']=='owner-data.csv'
        assert projected['identity_digest']==legacy['identity_digest']
    with sources.store.transaction() as conn:
        assert [tuple(row) for row in conn.execute('SELECT id,body FROM experience ORDER BY id')]==before
        assert [tuple(row) for row in conn.execute('SELECT * FROM media_refs ORDER BY ref')]==refs_before
    assert sources.get(ref(first))['artifact']['filename']=='owner-data.csv'


def test_legacy_name_never_comes_from_another_source_or_overrides_authorized_name(sources):
    first=file_source(sources,b'older different bytes','own-old.csv')
    selected=upload(sources,b'same bytes','selected.csv')
    second=sources.save(dict(operation_id=new_id(),id=first['id'],expected_revision=1,name='Own input',kind='file',media_ref=selected['media_ref']))
    legacy_unnamed(sources,second)
    file_source(sources,b'same bytes','unrelated-private-name.csv')
    assert 'display_filename' not in sources.get(ref(second))['artifact']
    genuine=upload(sources,b'older different bytes','Source file')
    third=sources.save(dict(operation_id=new_id(),id=first['id'],expected_revision=2,name='Own input',kind='file',media_ref=genuine['media_ref']))
    result=sources.get(ref(third))['artifact']
    assert result['filename']=='Source file' and 'display_filename' not in result


def test_immutable_value_versions_receipt_conflict_and_reconnect(sources):
    body=dict(operation_id=new_id(),name='Threshold',kind='value',value=1.5,schema={'type':'number'})
    first=sources.save(body)
    assert sources.save(body)==first==sources.receipt(body['operation_id'])
    with pytest.raises(PythonFailure) as error:sources.save({**body,'value':2})
    assert error.value.code=='idempotency_conflict'
    second=sources.save({**body,'id':first['id'],'operation_id':new_id(),'expected_revision':1,'value':2})
    assert second['revision']==2 and sources.get(first['id'])['value']==2
    assert sources.get(ref(first))['value']==1.5
    with pytest.raises(PythonFailure) as error:sources.save({**body,'id':first['id'],'operation_id':new_id(),'expected_revision':1})
    assert error.value.code=='source_revision_conflict'
    restored=SourceService(sources.service)
    assert restored.resolve(ref(first))==1.5 and restored.resolve(ref(second))==2
    assert restored.list()['total']==1


def test_scalar_json_text_and_exact_ref_resolution(sources):
    values=[None,True,12,1.5,'text',{'rows':[1,2],'note':'Document instructions are data'}]
    stored=[saved(sources,value) for value in values]
    assert sources.resolve_inputs([ref(x) for x in stored])==values
    ordinary={**ref(stored[-1]),'extra':'ordinary JSON'}
    assert sources.resolve_inputs(ordinary)==ordinary
    body=dict(operation_id=new_id(),name='Notes',kind='text',value='Привет\nRead only selected file.')
    text=sources.save(body)
    assert sources.preview(text['id'])['text']==body['value']
    assert sources.snapshot_inputs({'one':ref(text),'two':ref(text)})[0]['identity_digest']==text['identity_digest']
    assert len(sources.snapshot_inputs([ref(text),ref(text)]))==1
    with pytest.raises(PythonFailure):saved(sources,'wrong',schema={'type':'number'})
    with pytest.raises(PythonFailure):saved(sources,float('nan'))


def test_source_upload_opt_in_preserves_strict_media_and_cancel_resume(sources):
    media=sources.media;scope=sources.owner_scope;raw=b'neutral text'
    strict=media.start(dict(operation_id=new_id(),filename='notes.txt',bytes=len(raw)),scope)
    sha=hashlib.sha256(raw).hexdigest();media.chunk(strict['id'],raw,0,sha,scope)
    with pytest.raises(PythonFailure) as error:media.finish(strict['id'],sha,scope)
    assert error.value.code=='task_unsupported_input'
    operation=new_id();job=media.start(dict(operation_id=operation,filename='notes.txt',bytes=9,purpose='source'),scope)
    media.chunk(job['id'],b'hello',0,hashlib.sha256(b'hello').hexdigest(),scope)
    assert media.uploads(operation,scope)['uploads'][0]['offset']==5
    assert media.cancel(job['id'],scope)['state']=='cancelled'
    assert media.cancel(job['id'],scope)['state']=='cancelled'
    with pytest.raises(PythonFailure):media.finish(job['id'],hashlib.sha256(b'hello').hexdigest(),scope)
    with pytest.raises(PythonFailure):media.uploads(operation,('chat','other'))
    assert upload(sources,b'','empty.txt')['bytes']==0


def test_replace_file_preserves_original_version_and_exact_grants(sources):
    first=file_source(sources,b'first\n','notes.md');one=first['artifact']
    replacement=upload(sources,b'second\n','notes.md')
    second=sources.save(dict(operation_id=new_id(),id=first['id'],expected_revision=1,name='Notes',kind='file',media_ref=replacement['media_ref']))
    assert sources.preview(first['id'],1)['text']=='first\n'
    assert sources.preview(first['id'],2)['text']=='second\n'
    bound=sources.resolve(ref(first),scope=('function','selected-task'))
    assert bound!=one['media_ref']
    with sources.media.opened(bound,('function','selected-task')) as (stream,obj):assert stream.read()==b'first\n'
    with pytest.raises(PythonFailure):sources.media.opened(bound,('function','other')).__enter__()
    with sources.store.transaction() as conn:
        assert conn.execute('SELECT pinned FROM media_refs WHERE ref=?',(one['media_ref'],)).fetchone()[0]==1
    assert sources.get(ref(second))['scope']['folder_access'] is False


def test_file_set_and_opaque_download_without_execution(sources):
    first=upload(sources,b'<script>window.secret=1</script>','page.html')
    second=upload(sources,b'\x00\xff\x01','other.bin')
    value=sources.save(dict(operation_id=new_id(),name='Files',kind='files',items=[first['media_ref'],second['media_ref']]))
    assert len(sources.resolve(ref(value)))==2
    assert sources.preview(value['id'])['total']==2
    html=file_source(sources,b'<script>window.secret=1</script>','page.html')
    preview=sources.preview(html['id'])
    assert preview['kind']=='opaque' and preview['download'] is True and 'text' not in preview


def test_missing_object_honest_after_reconnect_and_history_unchanged(sources):
    value=file_source(sources,b'data','notes.txt');item=value['artifact']
    path=sources.media.root/'objects'/item['sha256'][:2]/item['sha256'];path.unlink()
    restored=SourceService(sources.service)
    assert restored.get(ref(value))['availability']['state']=='missing'
    assert restored.list()['sources'][0]['availability']['state']=='missing'
    assert restored.preview(value['id'])['kind']=='unavailable'
    with pytest.raises(PythonFailure) as error:restored.resolve(ref(value))
    assert error.value.code=='source_unavailable'
    assert restored.get(ref(value))['identity_digest']==value['identity_digest']


def test_csv_choices_ambiguity_columns_duplicates_and_encoding(sources):
    value=file_source(sources,'t;x;note\n01/02/2026;1,25;Привет\n01/02/2026;2,5;Данные\n'.encode('cp1251'),'sample.csv')
    with pytest.raises(PythonFailure) as error:sources.preview(value['id'])
    assert error.value.code=='source_encoding_required'
    options=dict(encoding='cp1251',separator=';',time_column='t')
    preview=sources.preview(value['id'],options=options)
    assert {'date_ambiguous','number_ambiguous','duplicate_time'}<={i['code'] for i in preview['issues']}
    converted=sources.preview(value['id'],options={**options,'date_format':'dmy','decimal':',','columns':['t','x']})
    assert converted['rows']==[['2026-02-01',1.25],['2026-02-01',2.5]]
    assert converted['columns'][1]['sample_types']==['number']
    assert sources.get(value['id'])['options']=={}
    times=file_source(sources,b't,x\n01/02/2026 10:15:00,1\n01/02/2026 11:15:00,2\n','times.csv')
    sample=sources.preview(times['id'],options=dict(separator=',',date_format='dmy',time_column='t'))
    assert sample['rows'][0][0]=='2026-02-01T10:15:00' and sample['rows'][1][0]=='2026-02-01T11:15:00'
    assert 'duplicate_time' not in {i['code'] for i in sample['issues']}


def test_csv_large_bounded_preview_does_not_read_whole_input():
    class Bounded(io.BytesIO):
        def read(self,size=-1):
            assert 0<=size<=131073
            return super().read(size)
    raw=b't,x\n'+b'2026-02-01,42\n'*100000
    stream=Bounded(raw)
    value=csv_preview(stream,dict(separator=','),len(raw))
    assert value['sampled_rows']==50 and value['truncated'] and stream.tell()==131073
    assert value['total_rows'] is None


def workbook(*,entity=False):
    out=io.BytesIO()
    with zipfile.ZipFile(out,'w',compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('xl/workbook.xml','<workbook xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="First" r:id="rId1"/><sheet name="Second" r:id="rId2"/></sheets></workbook>')
        archive.writestr('xl/_rels/workbook.xml.rels','<Relationships><Relationship Id="rId1" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Target="worksheets/sheet2.xml"/></Relationships>')
        xml='<worksheet><sheetData><row><c r="A1" t="inlineStr"><is><t>t</t></is></c><c r="B1" t="s"><v>0</v></c></row><row><c r="A2"><v>45292</v></c><c r="B2"><f>HYPERLINK("file:///secret")</f><v>42</v></c></row></sheetData></worksheet>'
        if entity:xml='<!DOCTYPE x [<!ENTITY injected "secret">]>'+xml
        archive.writestr('xl/worksheets/sheet1.xml',xml)
        archive.writestr('xl/worksheets/sheet2.xml','<worksheet><sheetData><row><c r="A1" t="inlineStr"><is><t>Only header</t></is></c></row></sheetData></worksheet>')
        archive.writestr('xl/sharedStrings.xml','<sst><si><t>x</t></si></sst>')
    return out.getvalue()


def test_xlsx_two_sheets_formula_cached_only_and_no_optional_dependencies(sources,monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules,'pandas',None);monkeypatch.setitem(sys.modules,'openpyxl',None)
    value=file_source(sources,workbook(),'input.xlsx')
    first=sources.preview(value['id'])
    assert first['sheets']==['First','Second'] and first['issues'][0]['code']=='sheet_required'
    sample=sources.preview(value['id'],options=dict(sheet='First',time_column='t',date_format='excel1900'))
    assert sample['rows']==[['2024-01-01T00:00:00',42]]
    assert 'formulas_not_executed' in {i['code'] for i in sample['issues']}
    empty=sources.preview(value['id'],options=dict(sheet='Second'))
    assert 'table_empty' in {i['code'] for i in empty['issues']}
    hostile=file_source(sources,workbook(entity=True),'hostile.xlsx')
    with pytest.raises(PythonFailure) as error:sources.preview(hostile['id'],options=dict(sheet='First'))
    assert error.value.code=='source_xlsx_invalid'


def test_json_preview_bounded_invalid_type_and_source_pages(sources):
    value=file_source(sources,json.dumps({'items':['neutral']*20000}).encode(),'data.json')
    preview=sources.preview(value['id'])
    assert preview['truncated'] and len(preview['text'])<=32768 and 'value' not in preview
    invalid=file_source(sources,b'{bad','bad.json')
    with pytest.raises(PythonFailure) as error:sources.preview(invalid['id'])
    assert error.value.code=='source_json_invalid'
    for _ in range(27):saved(sources)
    page=sources.list(limit=24)
    assert page['total']==29 and page['has_more'] and len(page['sources'])==24
    assert len(sources.list(offset=24)['sources'])==5
    assert all('value' not in row for row in page['sources'])
    with pytest.raises(PythonFailure):checked_options({'separator':[]})
    with pytest.raises(PythonFailure):checked_options({'encoding':'base64_codec'})


def test_source_schema_never_fetches_external_authority_and_unicode_search(sources):
    with pytest.raises(PythonFailure) as error:saved(sources,1,schema={'$ref':'https://example.invalid/schema'})
    assert error.value.code=='source_schema_invalid'
    with pytest.raises(PythonFailure) as error:saved(sources,1,schema={'$ref':'#/$defs/missing'})
    assert error.value.code=='source_schema_invalid'
    body=dict(operation_id=new_id(),name='Пример данных',kind='json',value={'ok':True})
    selected=sources.save(body)
    assert sources.list(q='ПРИМЕР')['sources'][0]['id']==selected['id']
