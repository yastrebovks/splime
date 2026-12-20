"""Bounded file context is honest, exact-reference and independent of file size."""
from copy import deepcopy
from io import BytesIO
import json
import zipfile

import pytest

from spl.personal.chat_file_context import project_extracted, stream_view
from spl.personal.chat_media import FILE_BYTES, materialize
from spl.personal.local_python.service import PythonFailure
from .test_chat_attachment_adapters import selected, local, png
from .test_artifact_inspection import workbook


def body(message):
    text=message['content'][-1]['text']
    return json.loads(text.split('<attachment-data>\n',1)[1].rsplit('\n</attachment-data>',1)[0])


def test_large_csv_is_a_schema_and_sample_not_a_fake_complete_dataset(selected):
    x=selected;raw=b'Name,value\n'+b'Example,7\n'*20000;row,obj=x.make(raw,'data.csv');before=deepcopy(row);receipts=[]
    wire=materialize(x.service,[row],x.scope,target=local(),receipts=receipts,file_context_bytes=8192)
    value=body(wire[0]);receipt=receipts[0]
    assert value['columns'][0]['name']=='Name' and value['rows'][0]==['Example',7]
    assert value['total_rows'] is None and value['read_scope']=='bounded_sample'
    assert value['projection']['complete_dataset'] is False
    assert receipt['delivery']=='bounded_preview' and receipt['preparation']['context_projection']['complete'] is False
    assert obj['media_ref'] in wire[0]['content'][-1]['text'] and 'Schema and bounded row sample' in wire[0]['content'][-1]['text']
    assert 'Example' not in json.dumps(receipts) and 'rows' not in receipt['preparation']['context_projection']
    assert row==before and len(json.dumps(wire).encode())<8192
    with x.media.opened(obj['media_ref'],x.scope) as (stream,_):assert stream.read()==raw


def test_large_file_preview_does_not_read_the_complete_original():
    class HugeCSV(BytesIO):
        def read(self,size=-1):
            assert 0<=size<=131073,'Large file was read without a finite preview budget'
            return super().read(size)
    # File size metadata can exceed the native binary request limit. The
    # bounded inspector only consumes an initial sample, no base64 payload.
    value=stream_view(HugeCSV(b'Name,value\nExample,7\n'),{'media_type':'text/csv','bytes':FILE_BYTES*4},'large.csv',4096)
    assert value['rows']==[['Example',7]] and value['total_rows'] is None and value['truncated']


@pytest.mark.parametrize('text',['Ж'*20000,'A\n"\\\t'*10000,'🙂'*10000,'\ufeff'+('Ж'*20000)],ids=['cyrillic','escaped','emoji','bom'])
def test_utf8_excerpts_have_exact_offsets_and_explicit_middle_omission(text):
    raw=text.encode();value=stream_view(BytesIO(raw),{'media_type':'text/plain','bytes':len(raw)},'large.txt',2048)
    assert value['complete'] is False and value['omitted_bytes']>0
    assert len(json.dumps(value,ensure_ascii=False,separators=(',',':')).encode())<=2048
    for excerpt in value['excerpts']:
        start=excerpt['start_byte'];end=excerpt.get('end_byte',len(raw))
        actual=raw[start:end].decode('utf-8-sig' if start==0 else 'utf-8')
        assert actual==excerpt['text']
    assert 'Do not infer full-file facts' in value['notice']


@pytest.mark.parametrize('raw',[b'',b'  \n\t',b'Exact small file\n', 'Небольшой файл'.encode()])
def test_small_text_is_complete_without_fake_omissions(raw):
    view=stream_view(BytesIO(raw),{'media_type':'text/plain','bytes':len(raw)},'small.txt',2048)
    assert view['complete'] is True and view['text']==raw.decode() and view['omitted_bytes']==0


@pytest.mark.parametrize('raw',[b'\xffinvalid',b'\x00binary',b'\xc0\xaf'])
def test_invalid_or_binary_text_stays_metadata_only(raw):
    view=stream_view(BytesIO(raw),{'media_type':'text/plain','bytes':len(raw)},'input.txt',2048)
    assert view['content_available'] is False and view['kind']=='metadata_only' and 'text' not in view


def test_xlsm_view_never_executes_macros_or_formulas_and_distinguishes_saved_errors(selected,monkeypatch):
    x=selected;raw=workbook(macros=True,formulas=True);row,_=x.make(raw,'calculator.xlsm');opened=[];original=zipfile.ZipFile.open
    def open_part(self,name,*args,**kwargs):
        opened.append(name.filename if isinstance(name,zipfile.ZipInfo) else name)
        return original(self,name,*args,**kwargs)
    monkeypatch.setattr(zipfile.ZipFile,'open',open_part)
    value=body(materialize(x.service,[row],x.scope,target=local(),file_context_bytes=8192)[0])
    assert value['workbook']['macros_present'] and not value['workbook']['macros_executed'] and not value['workbook']['formulas_evaluated']
    assert value['formula_sample']=={'cells':2,'missing_cached_values':1,'cached_errors':1}
    assert 'xl/vbaProject.bin' not in opened and value['dimension_is_record_count'] is False


def test_multiple_worksheets_name_the_selected_view_and_unread_sheets():
    stream=BytesIO()
    with zipfile.ZipFile(stream,'w') as z:
        z.writestr('xl/workbook.xml','<workbook xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="hidden" state="hidden" r:id="h"/><sheet name="data" r:id="d"/></sheets></workbook>')
        z.writestr('xl/_rels/workbook.xml.rels','<Relationships><Relationship Id="h" Target="worksheets/h.xml"/><Relationship Id="d" Target="worksheets/d.xml"/></Relationships>')
        z.writestr('xl/worksheets/d.xml','<worksheet><sheetData><row><c t="inlineStr"><is><t>Name</t></is></c></row><row><c t="inlineStr"><is><t>visible sample</t></is></c></row></sheetData></worksheet>')
    raw=stream.getvalue();view=stream_view(BytesIO(raw),{'media_type':'application/octet-stream','bytes':len(raw)},'input.xlsx',4096)
    assert view['selected_sheet']=='data' and view['workbook']['sheet_count']==2
    assert [s['name'] for s in view['workbook']['sheets']]==['hidden','data']
    assert view['rows']==[['visible sample']] and 'named worksheet only' in view['file_context_scope']


def test_small_native_remote_binary_is_preserved_and_local_unsupported_is_metadata(selected):
    from spl.personal.chat_attachments import target_for_remote
    import base64
    x=selected;row,obj=x.make(b'\x00opaque\xff','file.custom');receipts=[]
    wire=materialize(x.service,[row],x.scope,target=target_for_remote(),receipts=receipts,file_context_bytes=4096)
    assert base64.b64decode(wire[0]['content'][-1]['file']['file_data'].split(',',1)[1])==b'\x00opaque\xff'
    assert receipts[0]['delivery']=='original_file' and receipts[0]['original_included']
    wire=materialize(x.service,[row],x.scope,target=local(),receipts=receipts,file_context_bytes=4096)
    assert all(part['type']=='text' for part in wire[0]['content'])
    assert body(wire[0])['content_available'] is False and obj['media_ref'] in wire[0]['content'][-1]['text']
    assert receipts[0]['delivery']=='metadata_only' and receipts[0]['status']=='unavailable'


def test_native_images_keep_exact_pixels_and_order_with_bounded_file_budget(selected):
    from spl.personal.chat_attachments import target_for_remote
    import base64
    x=selected;raws=[png()+b'first',png()+b'second'];rows=[x.make(raw,'same.png')[0] for raw in raws]
    refs=[r['attachments'][0] for r in rows];message={'role':'user','content':'Compare both','attachments':refs,'attachment_metadata':{r:{'filename':'same.png'} for r in refs}}
    receipts=[];wire=materialize(x.service,[message],x.scope,target=target_for_remote(),receipts=receipts,file_context_bytes=8192)
    actual=[base64.b64decode(p['image_url']['url'].split(',',1)[1]) for p in wire[0]['content'] if p['type']=='image_url']
    assert actual==raws and [r['media_ref'] for r in receipts]==refs
    assert all(r['delivery']=='original_image' and r['original_included'] for r in receipts)


def test_sixteen_native_images_do_not_consume_minimum_text_file_view_slots(selected):
    x=selected;row,obj=x.make(png(),'image.png');row['attachments']*=16;receipts=[]
    wire=materialize(x.service,[row],x.scope,target=local(True),receipts=receipts,file_context_bytes=1024)
    assert len([p for p in wire[0]['content'] if p['type']=='image_url'])==16
    assert len(receipts)==16 and all(r['media_ref']==obj['media_ref'] for r in receipts)


def test_extracted_pdf_is_projected_honestly_without_duplicating_document_text_in_receipt(selected):
    x=selected;row,_=x.make(b'%PDF-1.7\nsynthetic','large.pdf');receipts=[]
    decoded=json.dumps({'format':'pdf','pages':[{'page':1,'text':'PRIVATE_EXAMPLE '*5000}]})
    def reader(*args,**kwargs):return {'text':decoded,'receipt':{'format':'pdf','pages':1,'text_pages':[1],'warnings':[]}}
    wire=materialize(x.service,[row],x.scope,target=local(),prepare_document=reader,receipts=receipts,file_context_bytes=4096)
    view=body(wire[0]);assert view['complete'] is False and 'not a complete parsed document' in view['representation']
    assert receipts[0]['delivery']=='bounded_preview' and 'PRIVATE_EXAMPLE' not in json.dumps(receipts)
    assert receipts[0]['preparation']['pages']==1 and view['omitted_bytes']>0


def test_pdf_over_decoder_limit_is_explicit_metadata_instead_of_error_or_fake_summary(selected):
    x=selected;row,obj=x.make(b'%PDF-1.7\nsynthetic','large.pdf');receipts=[]
    def reader(*args,**kwargs):raise PythonFailure('chat_attachment_too_large',413,'Complete document too large')
    value=body(materialize(x.service,[row],x.scope,target=local(),prepare_document=reader,receipts=receipts,file_context_bytes=4096)[0])
    assert value['content_available'] is False and value['reason_code']=='chat_attachment_too_large'
    assert receipts[0]['delivery']=='metadata_only' and obj['media_ref']==receipts[0]['media_ref']


def test_cache_is_budget_specific_and_authority_is_rechecked(selected):
    x=selected;row,obj=x.make(b'large middle '*10000,'input.txt');cache={}
    first=materialize(x.service,[row],x.scope,target=local(),file_context_bytes=8192,prepared=cache)
    small=materialize(x.service,[row],x.scope,target=local(),file_context_bytes=2048,prepared=cache)
    assert len(json.dumps(small))<len(json.dumps(first)) and len(cache)==2
    with pytest.raises(PythonFailure) as caught:
        materialize(x.service,[row],('chat','other-chat'),target=local(),file_context_bytes=2048,prepared=cache)
    assert caught.value.code=='media_scope_denied'


@pytest.mark.parametrize('budget',[True,0,-1,1.5,'4096',512])
def test_invalid_file_context_budget_cannot_mutate_receipts(selected,budget):
    x=selected;row,_=x.make(b'kept','file.txt');receipts=[{'previous':'kept'}]
    with pytest.raises(PythonFailure) as caught:materialize(x.service,[row],x.scope,target=local(),file_context_bytes=budget,receipts=receipts)
    assert caught.value.code=='chat_file_context_budget' and receipts==[{'previous':'kept'}]


def test_many_attachments_never_silently_drop_a_file_when_metadata_cannot_fit(selected):
    x=selected;row,obj=x.make(b'original','same.txt');row['attachments']*=3;receipts=[]
    with pytest.raises(PythonFailure) as caught:materialize(x.service,[row],x.scope,target=local(),file_context_bytes=2048,receipts=receipts)
    assert caught.value.code=='chat_file_context_budget' and receipts==[]


def test_many_text_files_share_one_actual_encoded_view_budget_and_keep_every_ref(selected):
    x=selected;inputs=[x.make(('file '+str(i)+' '+('λ'*10000)).encode(),'file-'+str(i)+'.txt') for i in range(8)]
    refs=[obj['media_ref'] for _,obj in inputs]
    row={'role':'user','content':'Compare all files','attachments':refs,'attachment_metadata':{ref:{'filename':'file-'+str(i)+'.txt'} for i,ref in enumerate(refs)}}
    receipts=[];wire=materialize(x.service,[row],x.scope,target=local(),receipts=receipts,file_context_bytes=8192)
    pieces=wire[0]['content'][1:]
    assert len(pieces)==8 and sum(len(p['text'].encode()) for p in pieces)<=8192
    assert [r['media_ref'] for r in receipts]==refs
    assert all(ref in piece['text'] for ref,piece in zip(refs,pieces))
    assert all(r['preparation']['context_projection']['complete'] is False for r in receipts)


def test_json_excerpt_is_valid_outer_json_but_never_claims_complete_parsed_value():
    raw=json.dumps({'long':['value']*10000}).encode()
    view=stream_view(BytesIO(raw),{'media_type':'application/json','bytes':len(raw)},'input.json',2048)
    assert view['complete'] is False and 'excerpts' in view and 'value' not in view
    assert view['source_bytes']==len(raw) and view['omitted_bytes']>0


def test_extracted_text_projection_preserves_unicode_and_finite_output():
    text='Начало\n'+('🙂 and \\ quotes " '*10000)+'\nКонец'
    projected,view=project_extracted(text,2048)
    assert len(projected.encode())<=2048 and json.loads(projected)==view
    assert view['omitted_bytes']>0 and 'Начало' in projected and 'Конец' in projected
