"""One bounded stdlib preview engine for Sources and approved Function inputs."""
import io
import json
from pathlib import Path
import runpy
import subprocess
import sys
from types import SimpleNamespace
import zipfile

import pytest

from spl.personal import artifact_preview
from spl.personal.artifact_client import ArtifactClient
from spl.personal.source_worker import stage
from spl.personal.validation import new_id
from spl.personal.local_python.service import PythonFailure
from .test_sources import sources,file_source,ref,legacy_unnamed


def workbook(*,padding=0,macros=False,formulas=False):
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,'w',zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('xl/workbook.xml','<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="data" sheetId="1" r:id="one"/></sheets></workbook>')
        archive.writestr('xl/_rels/workbook.xml.rels','<Relationships><Relationship Id="one" Target="worksheets/sheet1.xml"/></Relationships>')
        strings='<sst><si><t>Example</t></si>'+''.join('<si><t>'+('x'*112)+'</t></si>' for _ in range(padding))+'<si><t>Name</t></si><si><t>Score</t></si></sst>'
        archive.writestr('xl/sharedStrings.xml',strings)
        row2='<c r="B2" t="e"><f>1/0</f><v>#DIV/0!</v></c>' if formulas else '<c r="B2"><v>7</v></c>'
        row3='<row r="3"><c r="A3" t="s"><v>0</v></c><c r="B3"><f>1+2</f></c></row>' if formulas else ''
        archive.writestr('xl/worksheets/sheet1.xml',f'<worksheet><dimension ref="A1:B1000000"/><sheetData><row r="1"><c r="A1" t="s"><v>{padding+1}</v></c><c r="B1" t="s"><v>{padding+2}</v></c></row><row r="2"><c r="A2" t="s"><v>0</v></c>{row2}</row>{row3}</sheetData></worksheet>')
        if macros:archive.writestr('xl/vbaProject.bin',b'This opaque macro payload must never be opened or executed')
    return stream.getvalue()


def test_large_shared_string_table_keeps_late_header_names_and_declares_sample_scope(sources):
    # Headers can be stored last after hundreds of thousands of data strings.
    raw=workbook(padding=18000)
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:assert archive.getinfo('xl/sharedStrings.xml').file_size>2<<20
    source=file_source(sources,raw,'large.xlsx')
    value=sources.preview(source['id'])
    assert [column['name'] for column in value['columns']]==['Name','Score']
    assert value['rows']==[['Example',7]]
    assert value['declared_dimension']=='A1:B1000000' and value['dimension_is_record_count'] is False
    assert value['total_rows'] is None and value['read_scope']=='bounded_sample'
    assert value['limits']['shared_strings_xml_bytes']==16<<20 and value['limits']['rows']==50


def test_xlsm_is_data_with_safe_manifest_and_formula_cache_warnings(sources,monkeypatch):
    raw=workbook(macros=True,formulas=True);opened=[];original=zipfile.ZipFile.open
    def opening(self,name,*args,**kwargs):
        opened.append(name.filename if isinstance(name,zipfile.ZipInfo) else name)
        return original(self,name,*args,**kwargs)
    source=file_source(sources,raw,'calculator.xlsm')
    assert source['media_type']=='application/vnd.ms-excel.sheet.macroEnabled.12'
    monkeypatch.setattr(zipfile.ZipFile,'open',opening)
    value=sources.preview(source['id'])
    assert value['workbook']['macros_present'] and not value['workbook']['macros_executed'] and not value['workbook']['formulas_evaluated']
    assert value['formula_sample']=={'cells':2,'missing_cached_values':1,'cached_errors':1}
    assert {'formula_cache_missing','formula_cache_error'}<={issue['code'] for issue in value['issues']}
    assert 'xl/vbaProject.bin' not in opened


def test_mime_dispatch_and_legacy_display_name_survive_explicit_execution_grants(sources,tmp_path):
    first=file_source(sources,workbook(),'original.xlsx')
    second=sources.save({'operation_id':new_id(),'id':first['id'],'expected_revision':1,'name':'Workbook','kind':'file','media_ref':first['artifact']['media_ref']})
    stored=legacy_unnamed(sources,second)
    assert sources.preview(second['id'])['rows']==[['Example',7]]
    entity=new_id();directory=tmp_path/entity;directory.mkdir()
    selected=sources.resolve(ref(second),scope=('function',entity))
    client=ArtifactClient(stage(sources.service,entity,directory,{'source':selected}))
    assert client.metadata(selected)['filename']=='original.xlsx'
    result=client.inspect(selected)
    assert result['filename']=='original.xlsx' and result['artifact_ref']==selected
    assert result['columns'][0]['name']=='Name' and result['rows']==[['Example',7]]
    assert 'path' not in result and result['projection']['complete_dataset'] is False
    assert sources.get(ref(second))['identity_digest']==stored['identity_digest']


def test_compact_projection_stays_structured_and_reports_omissions():
    original={'kind':'table','is_preview':True,'read_scope':'bounded_sample','full_data_available':True,'truncated':True,'sampled_rows':50,'columns':[{'name':'column_'+str(i),'index':i} for i in range(100)],'rows':[['Ж'*2048 for _ in range(100)] for _ in range(50)],'issues':[]}
    value=artifact_preview.compact_preview(original)
    assert len(json.dumps(value,ensure_ascii=False,separators=(',',':')).encode())<=8192
    assert value['projection']['complete_dataset'] is False
    assert value['projection']['sample_rows_omitted']==50-len(value['rows'])
    assert value['projection']['columns_omitted']==100-len(value['columns'])
    assert value['columns'][0]['name']=='column_0' and original['rows'][0][0]=='Ж'*2048


def test_artifact_inspection_is_standalone_without_personal_imports(tmp_path):
    data=tmp_path/'data.csv';data.write_text('Name,value\nExample,7\n')
    info=data.stat();facade=Path(artifact_preview.__file__).with_name('artifact_client.py')
    context={'directory':str(tmp_path),'max_file_bytes':1<<20,'inputs':{'media:chosen':{'path':str(data),'bytes':info.st_size,'identity':[info.st_dev,info.st_ino,info.st_mtime_ns],'filename':'data.csv','media_type':'text/csv'}}}
    code='''import json,runpy,sys
facade=runpy.run_path(sys.argv[1]);client=facade['ArtifactClient'](json.loads(sys.argv[2]));value=client.inspect('media:chosen')
assert value['columns'][0]['name']=='Name' and value['rows']==[['Example',7]]
assert not any(name=='spl' or name.startswith('spl.') for name in sys.modules)
print('standalone PASS')
'''
    value=subprocess.run([sys.executable,'-I','-c',code,str(facade),json.dumps(context)],capture_output=True,text=True,check=True,timeout=10)
    assert value.stdout.strip()=='standalone PASS'


def test_preview_error_type_stays_compatible_at_owner_api_boundary(sources):
    source=file_source(sources,b'PK\x03\x04broken','broken.xlsx')
    with pytest.raises(PythonFailure) as error:sources.preview(source['id'])
    assert error.value.code=='source_xlsx_invalid'
    with pytest.raises(artifact_preview.ArtifactPreviewError) as standalone:
        artifact_preview.file_preview(io.BytesIO(b'bad'),{'filename':'broken.xlsx','media_type':'application/octet-stream','bytes':3},{})
    assert standalone.value.code=='source_xlsx_invalid'


def test_xlsm_rows_reader_is_lazy_and_does_not_keep_vba_or_external_links(sources,tmp_path,monkeypatch):
    selected=file_source(sources,workbook(macros=True),'input.xlsm');entity=new_id();directory=tmp_path/entity;directory.mkdir()
    scoped=sources.resolve(ref(selected),scope=('function',entity));client=ArtifactClient(stage(sources.service,entity,directory,{'source':scoped}));calls=[]
    class Workbook:
        sheetnames=['data']
        def __getitem__(self,name):
            assert name=='data'
            return SimpleNamespace(iter_rows=lambda **kwargs:iter([('Name','value'),('Example',7)]))
        def close(self):calls.append('close')
    def load(stream,**kwargs):calls.append(kwargs);assert stream.read(4)==b'PK\x03\x04';return Workbook()
    monkeypatch.setitem(sys.modules,'openpyxl',SimpleNamespace(load_workbook=load))
    assert list(client.rows(scoped))==[{'Name':'Example','value':7}]
    assert calls==[{'read_only':True,'data_only':True,'keep_links':False,'keep_vba':False},'close']
