"""Exact transport inputs and provenance for arbitrary explicit Chat files."""
import base64
from copy import deepcopy
import hashlib
import json
import struct
from types import SimpleNamespace

import pytest

from spl.personal.chat_attachments import target_for_profile,target_for_remote
from spl.personal.chat_media import materialize
from spl.personal.local_python.service import PythonFailure
from spl.personal.media import MediaStore
from spl.personal.validation import new_id


def upload(media,raw,name,scope):
    job=media.start({'operation_id':new_id(),'filename':name,'bytes':len(raw),'purpose':'chat_attachment'},scope)
    if raw:media.chunk(job['id'],raw,0,hashlib.sha256(raw).hexdigest(),scope)
    return media.finish(job['id'],hashlib.sha256(raw).hexdigest(),scope)


@pytest.fixture
def selected(store):
    media=MediaStore(store);scope=('owner',store.owner_id)
    def make(raw,name):
        obj=upload(media,raw,name,scope);ref=obj['media_ref']
        row={'role':'user','content':'','attachments':[ref],'attachment_metadata':{ref:{'filename':name}}}
        return row,obj
    yield SimpleNamespace(service=SimpleNamespace(media=media),media=media,scope=scope,make=make)
    media.close()


def png():return b'\x89PNG\r\n\x1a\n'+b'\0'*8+struct.pack('>II',2,3)


def local(projector=False):
    profile={'id':'exact-model','engine':{'id':'llama.cpp'},'tasks':{'chat':{},'vision.describe':{}},'modalities':{'input':['text','image']}}
    installed={'state':'ready','hash_verified':True,'task_components':{'projector':'verified-path'} if projector else {}}
    return target_for_profile(profile,installed)


def test_local_capability_uses_verified_actual_roles_not_catalogue_or_legacy_projector():
    profile={'id':'m','engine':{'id':'llama.cpp'},'projector':{'sha256':'legacy'},'components':[{'role':'projector'}],
             'tasks':{'vision.describe':{}},'modalities':{'input':['text','image']}}
    assert target_for_profile(profile)['native_images'] is False
    installed={'state':'ready','hash_verified':True,'task_components':{'projector':'exact-path'}}
    assert target_for_profile(profile,installed)['native_images'] is True
    assert target_for_profile(profile,{**installed,'hash_verified':False})['native_images'] is False
    assert target_for_profile(profile,{**installed,'state':'needs_setup'})['native_images'] is False
    assert target_for_profile({**profile,'engine':{'id':'new-runtime'}},installed)['native_images'] is None
    assert target_for_remote()['native_images'] is None


def test_native_vision_delivers_exact_image_and_does_not_ocr(selected):
    x=selected;raw=png();row,obj=x.make(raw,'original.png');receipts=[]
    wire=materialize(x.service,[row],x.scope,target=local(True),receipts=receipts,
                     prepare_document=lambda *a,**k:pytest.fail('A native image must not be replaced by OCR'))
    part=wire[0]['content'][-1]
    assert part['type']=='image_url' and base64.b64decode(part['image_url']['url'].split(',',1)[1])==raw
    assert receipts[0]['delivery']=='original_image' and receipts[0]['original_included'] is True
    assert receipts[0]['status']=='unverified' and receipts[0]['media_ref']==obj['media_ref']
    assert 'base64' not in json.dumps(receipts) and row['content']==''


@pytest.mark.parametrize('target',[local(True),target_for_remote()])
def test_two_native_images_keep_distinct_bytes_order_and_labels_even_with_same_filename(selected,target):
    x=selected;raws=[png()+b'first original',png()+b'second original']
    rows=[x.make(raw,'same.png')[0] for raw in raws]
    refs=[row['attachments'][0] for row in rows]
    row={'role':'user','content':'Compare both images.','attachments':refs,
         'attachment_metadata':{ref:{'filename':'same.png'} for ref in refs}}
    receipts=[]
    wire=materialize(x.service,[row],x.scope,target=target,receipts=receipts,
                     prepare_document=lambda *a,**k:pytest.fail('Native images must not become OCR'))
    parts=wire[0]['content']
    images=[p for p in parts if p['type']=='image_url']
    assert [base64.b64decode(p['image_url']['url'].split(',',1)[1]) for p in images]==raws
    labels=[p['text'] for p in parts if p['type']=='text'][1:]
    assert labels==['User image attachment 1 of 2: same.png','User image attachment 2 of 2: same.png']
    assert [r['media_ref'] for r in receipts]==refs
    assert all(r['delivery']=='original_image' and r['original_included'] is True for r in receipts)


def test_two_ocr_images_keep_empty_photo_and_table_distinct_with_honest_model_input(selected,tmp_path):
    from io import BytesIO
    from PIL import Image
    from spl.personal.chat_pdf import prepare_document
    x=selected;raws=[]
    for color in ('blue','white'):
        stream=BytesIO();Image.new('RGB',(20,20),color).save(stream,'PNG');raws.append(stream.getvalue())
    refs=[x.make(raw,'same.png')[0]['attachments'][0] for raw in raws]
    row={'role':'user','content':'Compare both images.','attachments':refs,
         'attachment_metadata':{ref:{'filename':'same.png'} for ref in refs}}
    calls=[];cache={};receipts=[]
    def recognize(raw,name,kind,*,max_bytes):
        index=len(calls);calls.append(raw)
        source=tmp_path/('source-'+str(index)+'.png');source.write_bytes(raw)
        return prepare_document(source,tmp_path/('out-'+str(index)),kind,max_bytes=max_bytes,
            ocr=lambda *a,**k:{'text':'' if raw==raws[0] else 'TABLE_SECOND_IMAGE 74213','engine':'controlled OCR'})
    wire=materialize(x.service,[row],x.scope,target=local(),receipts=receipts,prepared=cache,prepare_document=recognize)
    parts=wire[0]['content'];assert all(p['type']=='text' for p in parts)
    photo,table=parts[1:]
    assert 'attachment 1 of 2' in photo['text'] and 'attachment 2 of 2' in table['text']
    assert 'Original image pixels are not included' in photo['text']
    assert 'No readable text was recognized' in photo['text']
    assert 'does not mean the image is blank' in photo['text']
    assert 'TABLE_SECOND_IMAGE' not in photo['text'] and 'TABLE_SECOND_IMAGE 74213' in table['text']
    assert 'Original image pixels are not included' in table['text']
    assert [r['media_ref'] for r in receipts]==refs
    assert [r['preparation']['recognized_text_characters'] for r in receipts]==[0,len('TABLE_SECOND_IMAGE 74213')]
    assert [r['preparation']['empty_ocr_pages'] for r in receipts]==[[1],[]]
    assert all(r['original_included'] is False and r['delivery']=='extracted_text' for r in receipts)
    assert any('No readable text was recognized' in w for w in receipts[0]['warnings'])
    assert materialize(x.service,[row],x.scope,target=local(),prepared=cache,prepare_document=recognize)==wire
    assert calls==raws  # Measurement/retry preparation never overwrites one image with the other.


def test_text_model_uses_ocr_with_visible_original_not_sent_provenance(selected):
    x=selected;row,_=x.make(png(),'invoice.png');receipts=[];calls=[]
    def recognize(raw,name,kind,*,max_bytes):
        calls.append((raw,name,kind,max_bytes))
        return {'text':json.dumps({'pages':[{'page':1,'method':'ocr','text':'Invoice 74213'}]}),
                'receipt':{'format':'image','pages':1,'ocr_pages':[1],'text_pages':[],
                           'warnings':['OCR contains recognized text, not a visual description.']}}
    wire=materialize(x.service,[row],x.scope,target=local(),receipts=receipts,prepare_document=recognize)
    assert len(calls)==1 and calls[0][:3]==(png(),'invoice.png','image/png')
    assert all(p['type']=='text' for p in wire[0]['content'])
    assert 'Invoice 74213' in wire[0]['content'][-1]['text']
    assert receipts[0]['delivery']=='extracted_text' and receipts[0]['original_included'] is False
    assert receipts[0]['preparation']['ocr_pages']==[1] and receipts[0]['warnings']


def test_pdf_preparation_keeps_every_page_and_ocr_provenance(selected):
    x=selected;raw=b'%PDF-1.7\nsynthetic worker input';row,_=x.make(raw,'mixed.pdf');receipts=[]
    data={'format':'pdf','pages':[{'page':1,'method':'text','text':'native first'},
                                 {'page':2,'method':'ocr','text':'scanned second'}]}
    def prepare(content,name,kind,*,max_bytes):
        assert (content,name,kind)==(raw,'mixed.pdf','application/pdf')
        return {'text':json.dumps(data),'receipt':{'format':'pdf','pages':2,'text_pages':[1],'ocr_pages':[2],'warnings':[]}}
    for target in (local(),local(True),target_for_remote()):
        wire=materialize(x.service,[row],x.scope,target=target,receipts=receipts,prepare_document=prepare)
        part=wire[0]['content'][-1]['text'];actual=json.loads(part.split('<attachment-data>\n')[1].split('\n</attachment-data>')[0])
        assert actual==data and receipts[0]['preparation']['pages']==2
        assert receipts[0]['delivery']=='extracted_text' and receipts[0]['original_included'] is False


def test_known_unsupported_binary_sends_only_honest_metadata_and_keeps_original(selected):
    x=selected;raw=b'\0opaque\xffcontainer';row,obj=x.make(raw,'unknown.custom');receipts=[]
    wire=materialize(x.service,[row],x.scope,target=local(),receipts=receipts)
    text=wire[0]['content'][-1]['text']
    assert 'unknown.custom' in text and 'could not be read' in text and 'do not claim' in text
    assert all(p['type']=='text' for p in wire[0]['content'])
    assert receipts[0]['delivery']=='metadata_only' and receipts[0]['status']=='unavailable'
    assert receipts[0]['original_included'] is False and receipts[0]['warnings']
    with x.media.opened(obj['media_ref'],x.scope) as (stream,_):assert stream.read()==raw


def test_unavailable_ocr_does_not_block_file_only_send_but_invalid_document_is_explicit(selected):
    x=selected;row,_=x.make(png(),'scan.png');receipts=[]
    def unavailable(*a,**k):raise PythonFailure('chat_ocr_unavailable',409,'Text recognition is not installed.')
    wire=materialize(x.service,[row],x.scope,target=local(),receipts=receipts,prepare_document=unavailable)
    assert wire[0]['content'][0]['text']=='' and receipts[0]['delivery']=='metadata_only'
    assert receipts[0]['preparation']['unavailable_code']=='chat_ocr_unavailable'
    def invalid(*a,**k):raise PythonFailure('chat_document_invalid',422,'The document is invalid. The file is kept.')
    with pytest.raises(PythonFailure) as caught:
        materialize(x.service,[row],x.scope,target=local(),prepare_document=invalid)
    assert caught.value.code=='chat_document_invalid'


def test_unknown_remote_tries_native_protocol_without_claiming_provider_acceptance(selected):
    x=selected;raw=b'\0original\xff';row,_=x.make(raw,'raw.custom');receipts=[]
    wire=materialize(x.service,[row],x.scope,target=target_for_remote(),receipts=receipts)
    part=wire[0]['content'][-1];assert part['type']=='file'
    assert base64.b64decode(part['file']['file_data'].split(',',1)[1])==raw
    assert receipts[0]['delivery']=='original_file' and receipts[0]['status']=='unverified'


def test_openai_audio_adapter_uses_exact_bytes_and_declared_format(selected):
    x=selected;raw=b'RIFF'+struct.pack('<I',28)+b'WAVE'+b'\0'*24
    row,_=x.make(raw,'sound.wav');receipts=[]
    wire=materialize(x.service,[row],x.scope,target=target_for_remote(),receipts=receipts)
    part=wire[0]['content'][-1];assert part['type']=='input_audio'
    assert part['input_audio']['format']=='wav' and base64.b64decode(part['input_audio']['data'])==raw
    assert receipts[0]['delivery']=='original_audio'
    profile={'engine':'llama.cpp','modalities':{'input':['text','image']}}
    installed={'state':'ready','hash_verified':True,'task_components':{'projector':'image-only'}}
    assert target_for_profile(profile,installed)['native_audio'] is False


def test_attempt_cache_reuses_preparation_but_rechecks_scope_and_has_isolated_receipts(selected):
    x=selected;row,_=x.make(png(),'cached.png');cache={};calls=[];receipts=[]
    def recognize(*a,**k):calls.append(1);return {'text':'complete OCR','receipt':{'format':'image','ocr_pages':[1],'warnings':[]}}
    first=materialize(x.service,[row],x.scope,target=local(),prepared=cache,receipts=receipts,prepare_document=recognize)
    receipts[0]['preparation']['ocr_pages'].append(999)
    again=materialize(x.service,[row],x.scope,target=local(),prepared=cache,receipts=receipts,prepare_document=recognize)
    assert again==first and calls==[1] and receipts[0]['preparation']['ocr_pages']==[1]
    with pytest.raises(PythonFailure) as caught:
        materialize(x.service,[row],('chat',new_id()),target=local(),prepared=cache,prepare_document=recognize)
    assert caught.value.code=='media_scope_denied' and calls==[1]


def test_preparation_cancellation_and_protocol_errors_never_materialize_files(selected):
    x=selected;row,_=x.make(png(),'kept.png')
    with pytest.raises(PythonFailure) as caught:
        materialize(x.service,[row],x.scope,target=local(),aborted=lambda:True)
    assert caught.value.code=='request_cancelled'
    for target in ({'protocol':'unimplemented-provider'},{**local(),'native_images':'guess'}):
        with pytest.raises(PythonFailure) as caught:materialize(x.service,[row],x.scope,target=target)
        assert caught.value.code=='chat_attachment_protocol_unavailable'


def test_complete_prepared_text_budget_failure_never_publishes_partial_receipt(selected):
    x=selected;row,_=x.make(png(),'large.png');x.service._workload_limits={'request_bytes':2048};receipts=[{'previous':'kept'}]
    # Pass a store to make current() use this explicit fixture workload limit.
    x.service.store=SimpleNamespace()
    def recognize(*a,**k):return {'text':'λ'*1025,'receipt':{'format':'image'}}
    with pytest.raises(PythonFailure) as caught:
        materialize(x.service,[row],x.scope,target=local(),receipts=receipts,prepare_document=recognize)
    assert caught.value.code=='chat_attachment_too_large' and receipts==[{'previous':'kept'}]
