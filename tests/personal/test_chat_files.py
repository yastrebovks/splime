"""Explicit Chat files reach the selected runtime, with their original bytes."""
import base64
from copy import deepcopy
import hashlib
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
import struct
from threading import Event,Thread
import time
from types import SimpleNamespace
import pytest

from spl.personal.chat_media import materialize,estimated_tokens,FILE_BYTES
from spl.personal.local_python.service import PythonFailure
from spl.personal.media import MediaStore
from spl.personal.validation import new_id
from .test_conversations import conversations as conversations
from .test_local_python import python_service as python_service
from .test_agents import publish,approve


def upload(media,raw,name='chosen.bin',scope=('owner','owner')):
    job=media.start({'operation_id':new_id(),'filename':name,'bytes':len(raw),'purpose':'chat_attachment'},scope)
    if raw:media.chunk(job['id'],raw,0,hashlib.sha256(raw).hexdigest(),scope)
    return media.finish(job['id'],hashlib.sha256(raw).hexdigest(),scope)


def png(padding=0):return b'\x89PNG\r\n\x1a\n'+b'\0'*8+struct.pack('>II',2,3)+b'\0'*padding


@pytest.mark.parametrize('raw,name,part_type',[
    (b'', 'empty.txt','text'),
    ('Полный текст, one,two\n1,2\n'.encode(),'notes.csv','text'),
    (b'<script>throw 1</script>','page.html','text'),
    (b'\0opaque\xffcontainer','weights.custom','file'),
    (b'%PDF-1.7\n%%EOF','notes.pdf','file'),
    (png(),'picture.png','image_url'),
])
def test_chat_upload_retains_arbitrary_bytes_and_native_parts(store,raw,name,part_type):
    media=MediaStore(store);scope=('owner',store.owner_id)
    try:
        saved=upload(media,raw,name,scope)
        row={'role':'user','content':'','attachments':[saved['media_ref']],
             'attachment_metadata':{saved['media_ref']:{'filename':name}}}
        parts=materialize(SimpleNamespace(media=media),[row],scope)[0]['content']
        actual=next(part for part in parts[1:] if part['type']==part_type)
        if part_type=='file':assert actual['file']['filename']==name and base64.b64decode(actual['file']['file_data'].split(',',1)[1])==raw
        elif part_type=='image_url':assert base64.b64decode(actual['image_url']['url'].split(',',1)[1])==raw
        else:assert raw.decode() in actual['text'] and name in actual['text']
        with media.opened(saved['media_ref'],scope) as (stream,_):assert stream.read()==raw
        assert row['content']=='' and 'file_data' not in json.dumps(row)
    finally:media.close()


@pytest.fixture
def media_conversations(conversations):
    x=conversations;x.service.media=MediaStore(x.store)
    original=x.service.local_ai.chat
    def accept(payload,**options):
        callback=options['on_accepted']
        def accepted(record):record['id']=new_id();callback(record)
        return original(payload,**{**options,'on_accepted':accepted})
    x.service.local_ai.chat=accept
    yield x
    x.service.media.close()


def prepared(x,monkeypatch):
    seen=[]
    def count(ai,payload):seen.append(deepcopy(payload['messages']));return 100
    monkeypatch.setattr('spl.personal.local_ai.count_prompt',count)
    value,options=x.service.local_ai.calls[-1]
    ai=SimpleNamespace(loaded={'context_tokens':4096},cancels={},guards={},stopping=Event())
    ai.count_prepared_prompt=lambda entity,payload:count(ai,payload)
    if options.get('prepare_inputs'):options['prepare_inputs'](ai,value)
    return options['prepare_messages'](ai,value),seen


def test_office_attachment_becomes_complete_scoped_text_for_native_chat(media_conversations,monkeypatch):
    from .test_chat_documents import package,workbook
    x=media_conversations;raw=package(workbook(date1904=True));name='all sheets.xlsx'
    obj=upload(x.service.media,raw,name,('owner',x.store.owner_id))
    c=x.create({'backend':'local','model':'text-labelled-model'})
    saved=x.send(c['id'],{'text':'','attachments':[obj['media_ref']]})
    wire,_=prepared(x,monkeypatch)
    assert all(p['type']=='text' for p in wire[-1]['content'])
    text=wire[-1]['content'][-1]['text'];assert name in text
    document=json.loads(text.split('<attachment-data>\n',1)[1].rsplit('\n</attachment-data>',1)[0])
    assert document['date_system']=='1904' and len(document['sheets'])==2
    assert document['sheets'][1]['cells'][0]['value']=='Полный текст'
    assert any(cell.get('cached_value')=='3.000000000000001' for cell in document['sheets'][0]['cells'])
    assert 'file_data' not in json.dumps(saved['messages'][-1]['accepted_request'])
    with x.service.media.opened(saved['messages'][0]['attachments'][0],('chat',c['id'])) as (stream,_):assert stream.read()==raw


def test_image_only_without_vision_catalogue_enters_native_queue_and_keeps_refs_only(media_conversations,monkeypatch):
    x=media_conversations;raw=png(2<<20);name='large selected image.png'
    # Native transport follows the actually configured projector, even when
    # an imported model has no catalogue vision task declaration.
    monkeypatch.setattr(x.service.local_ai,'model',lambda _: {'state':'ready','hash_verified':True,'task_components':{'projector':'verified-projector'}})
    obj=upload(x.service.media,raw,name,('owner',x.store.owner_id))
    c=x.create({'backend':'local','model':'text-labelled-model'})
    value={'text':'','attachments':[obj['media_ref']],'operation_id':new_id()}
    result=x.send(c['id'],value)
    assert result['title']==name and result['messages'][0]['content']==''
    assert result['messages'][-1]['request_kind']=='local' and not result.get('active_kind')
    assert x.service.local_ai.calls[0][0]['messages']==[{'role':'user','content':''}]
    wire,seen=prepared(x,monkeypatch)
    assert base64.b64decode(wire[0]['content'][-1]['image_url']['url'].split(',',1)[1])==raw
    assert len(seen)>=1 and len(json.dumps(wire))>x.service._workload_limits['request_bytes']
    snapshot=result['messages'][-1]['accepted_request'];assert 'base64' not in json.dumps(snapshot)
    ref=snapshot['messages'][0]['attachments'][0]
    assert ref!=obj['media_ref'] and snapshot['messages'][0]['attachment_metadata'][ref]['filename']==name
    assert x.service.media.resolve(ref,('chat',c['id']))['sha256']==obj['sha256']
    assert x.send(c['id'],value)['active']==result['active'] and len(x.service.local_ai.calls)==1


def test_file_only_linked_retry_preserves_bytes_name_and_failed_attempt(media_conversations,monkeypatch):
    x=media_conversations;obj=upload(x.service.media,b'\0original\xff','archive.custom',('owner',x.store.owner_id))
    c=x.create({'backend':'local','model':'cached'});first=x.send(c['id'],{'attachments':[obj['media_ref']]})
    original,_=prepared(x,monkeypatch)
    x.service.local_ai.record.update(state='failed',request_end_confirmed=True,error='The runtime refused this file type.',error_code='native_chat_refused')
    current=x.get(c['id']);assert current['messages'][-1]['state']=='failed'
    retry=x.send(c['id'],{'retry':True,'request_id':first['active'],'operation_id':new_id()})
    again,_=prepared(x,monkeypatch)
    assert again==original and retry['messages'][0]['content']==''
    assert len(retry['messages'])==3 and retry['messages'][-2]['error']=='The runtime refused this file type.'
    assert retry['messages'][-1]['retry_of']==first['active']
    x.service.local_ai.record.update(state='succeeded',request_end_confirmed=True,text='Cannot read this container.')
    x.get(c['id'])
    edited=x.send(c['id'],{'text':'','edit_last':True})
    assert edited['messages'][0]['content']=='' and edited['messages'][0]['attachments']==first['messages'][0]['attachments']



def test_finite_file_views_preserve_prior_turn_latest_file_and_scope_errors(media_conversations,monkeypatch):
    x=media_conversations;raw=b'o'*5000
    obj=upload(x.service.media,raw,'earlier.txt',('owner',x.store.owner_id))
    c=x.create({'backend':'local','model':'cached'});x.send(c['id'],{'text':'','attachments':[obj['media_ref']]})
    prepared(x,monkeypatch)
    x.service.local_ai.record.update(state='succeeded',request_end_confirmed=True,text='Saved earlier answer.')
    x.get(c['id']);x.service._workload_limits['request_bytes']=8192
    x.send(c['id'],{'text':'Only the latest request.'})
    wire,_=prepared(x,monkeypatch)
    assert wire[-1]=={'role':'user','content':'Only the latest request.'}
    first=wire[0]['content'][-1]['text'];view=json.loads(first.split('<attachment-data>\n',1)[1].rsplit('\n</attachment-data>',1)[0])
    assert view['complete'] is False and view['omitted_bytes']>0 and 'earlier.txt' in first
    assert any(m['role']=='assistant' and m['content']=='Saved earlier answer.' for m in wire)
    saved=x.get(c['id']);assert saved['context']['dropped_turns']==0
    assert saved['messages'][0]['attachments'] and saved['messages'][1]['content']=='Saved earlier answer.'
    x.service.local_ai.record.update(state='succeeded',request_end_confirmed=True,text='Latest answer.')
    x.get(c['id']);x.send(c['id'],{'text':'','attachments':[obj['media_ref']]})
    wire,_=prepared(x,monkeypatch)
    latest=wire[-1]['content'][-1]['text'];view=json.loads(latest.split('<attachment-data>\n',1)[1].rsplit('\n</attachment-data>',1)[0])
    assert view['complete'] is False and view['omitted_bytes']>0
    latest_saved=x.get(c['id'])
    assert latest_saved['messages'][-1]['attachment_delivery'][-1]['delivery']=='bounded_preview'
    latest_ref=latest_saved['messages'][-2]['attachments'][0]
    assert latest_ref in latest and x.service.media.resolve(latest_ref,('chat',c['id']))['sha256']==obj['sha256']
    # Authorization errors never become a reason to omit an old saved turn.
    foreign=upload(x.service.media,b'foreign','foreign.txt',('chat',new_id()))
    rows=[{'role':'user','content':'old','attachments':[foreign['media_ref']]},{'role':'assistant','content':'old answer'},{'role':'user','content':'new'}]
    with pytest.raises(PythonFailure) as error:x._trim(c['id'],rows,4096,32,lambda value:estimated_tokens(materialize(x.service,value,('chat',c['id']))))
    assert error.value.code=='media_scope_denied'


def test_empty_message_without_files_is_rejected_and_foreign_file_has_no_partial_grants(media_conversations,monkeypatch):
    x=media_conversations;c=x.create({'backend':'local','model':'cached'})
    with pytest.raises(PythonFailure) as error:x.send(c['id'],{'text':'  '})
    assert error.value.code=='invalid_chat' and x.get(c['id'])['messages']==[]
    own=upload(x.service.media,b'own','own.txt',('owner',x.store.owner_id));foreign=upload(x.service.media,b'foreign','other.txt',('chat',new_id()))
    monkeypatch.setattr(x.service.media,'bind',lambda *a,**kw:pytest.fail('A partial grant was created'))
    with pytest.raises(PythonFailure) as error:x.send(c['id'],{'text':'','attachments':[own['media_ref'],foreign['media_ref']]})
    assert error.value.code=='media_scope_denied' and not x.service.local_ai.calls and x.get(c['id'])['messages']==[]


def test_native_parent_end_does_not_release_chat_until_attachment_worker_end(media_conversations):
    x=media_conversations;c=x.create({'backend':'local','model':'cached'})
    sent=x.send(c['id'],{'text':'A neutral request.'});request=sent['active'];preparation=new_id();ended=[False]
    x.service.task_models=SimpleNamespace(status=lambda entity: {'id':entity,'end_confirmed':ended[0]})
    x.service.local_ai.record.update(state='failed',request_end_confirmed=True,
        error='File-reading runtime END is unproven.',error_code='task_end_unknown',
        error_details={'preparation_task_id':preparation},native_dispatch_started=False)
    pending=x.get(c['id']);message=pending['messages'][-1]
    assert pending['active']==request and message['state']=='unknown' and not message['end_confirmed']
    assert message['preparation_task_id']==preparation and message['queue_actions']==[]
    with pytest.raises(PythonFailure) as caught:x.send(c['id'],{'text':'Do not overlap the still-owned worker.'})
    assert caught.value.code=='chat_busy'
    ended[0]=True
    final=x.get(c['id'])
    assert final['active'] is None and final['messages'][-1]['end_confirmed']
    assert final['messages'][-1]['state']=='failed' and final['messages'][-1]['error_code']=='task_end_unknown'


@pytest.mark.parametrize('unknown_end',[False,True])
def test_remote_pdf_preparation_failure_has_no_http_dispatch_and_waits_for_exact_child_end(python_service,monkeypatch,unknown_end):
    s=python_service.service;child=new_id();ended=[not unknown_end]
    original_status=s.task_models.status
    monkeypatch.setattr(s.task_models,'status',lambda entity: {'id':child,'end_confirmed':ended[0]} if entity==child else original_status(entity))
    def invalid(*args,**kwargs):
        error=PythonFailure('task_end_unknown' if unknown_end else 'chat_document_invalid',422,'The chosen PDF could not be read completely. The file is kept.')
        if unknown_end:error.details={'preparation_task_id':child}
        raise error
    monkeypatch.setattr('spl.personal.chat_preparation.prepare',invalid)
    monkeypatch.setattr(s.chats,'_connection',lambda *args,**kwargs:pytest.fail('A failed preparation must not contact the provider'))
    provider=s.chats.add_provider({'name':'Never contacted fixture','base_url':'http://127.0.0.1:8999','api_key':'fixture-only'})
    c=s.chats.create({'backend':'remote','provider_id':provider['id'],'model':'exact-remote-model'})
    obj=upload(s.media,b'%PDF-1.7\nsynthetic undecodable PDF','chosen.pdf',('owner',s.store.owner_id))
    sent=s.chats.send(c['id'],{'text':'','attachments':[obj['media_ref']]});deadline=time.monotonic()+5
    while time.monotonic()<deadline:
        current=s.chats.get(c['id'])
        if current['messages'][-1]['state'] in {'failed','unknown'}:break
        time.sleep(.01)
    message=current['messages'][-1]
    assert not message['native_dispatch_started'] and message['content']==''
    assert message['error_code']==('task_end_unknown' if unknown_end else 'chat_document_invalid')
    assert message['end_confirmed'] is (not unknown_end)
    if unknown_end:
        assert current['active']==sent['active'] and message['state']=='unknown' and message['preparation_task_id']==child
        with pytest.raises(PythonFailure) as caught:s.chats.send(c['id'],{'text':'No overlapping retry.'})
        assert caught.value.code=='chat_busy'
        ended[0]=True;current=s.chats.get(c['id'])
    assert current['active'] is None and current['messages'][-1]['state']=='failed' and current['messages'][-1]['end_confirmed']
    ref=current['messages'][0]['attachments'][0]
    with s.media.opened(ref,('chat',c['id'])) as (stream,_):assert stream.read()==b'%PDF-1.7\nsynthetic undecodable PDF'


def test_unknown_files_are_data_never_executed_and_text_is_not_truncated(store,tmp_path):
    media=MediaStore(store);scope=('owner',store.owner_id);marker=tmp_path/'must-not-exist'
    try:
        raw=('from pathlib import Path\nPath('+repr(str(marker))+').touch()\n').encode()
        obj=upload(media,raw,'script.py',scope)
        wire=materialize(SimpleNamespace(media=media),[{'role':'user','content':'','attachments':[obj['media_ref']]}],scope)
        assert raw.decode() in wire[0]['content'][1]['text'] and not marker.exists()
        large=upload(media,b'x'*1025,'large.txt',scope);service=SimpleNamespace(media=media,store=store,_workload_limits={'request_bytes':2048})
        with pytest.raises(PythonFailure) as error:materialize(service,[{'role':'user','content':'','attachments':[large['media_ref']]}],scope)
        assert error.value.code=='chat_attachment_too_large' and media.resolve(large['media_ref'],scope)['bytes']==1025
        small=upload(media,b'a'*600,'first.txt',scope);other=upload(media,b'b'*600,'second.txt',scope)
        with pytest.raises(PythonFailure) as error:materialize(service,[{'role':'system','content':'Rules'},{'role':'user','content':'Message','attachments':[small['media_ref'],other['media_ref']]}],scope)
        assert error.value.code=='chat_attachment_too_large'
    finally:media.close()


@pytest.mark.parametrize('agent_chat',[False,True])
def test_remote_attachment_only_forwards_exact_native_payload_and_confirms_end(python_service,agent_chat):
    s=python_service.service;captured=[]
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            captured.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
            raw=b'data: {"choices":[{"delta":{"content":"Received the selected files."},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
            self.send_response(200);self.send_header('Content-Type','text/event-stream');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
        def log_message(self,*args):pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler);thread=Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        provider=s.chats.add_provider({'name':'Local payload fixture','base_url':'http://127.0.0.1:'+str(server.server_port),'api_key':'fixture-only'})
        agent=approve(s,publish(s,see_result_images=False)) if agent_chat else None
        c=s.chats.create({'backend':'remote','provider_id':provider['id'],'model':'manual-model',**({'agent_id':agent['id']} if agent else {})})
        if agent:c=s.chats.update(c['id'],{'allow_remote_tools':True,'confirm_remote_tools':True})
        inputs=[(png(1<<20),'image.png'),(b'\0binary\xff','opaque.bin'),('Unicode Ω file'.encode(),'notes.txt')]
        refs=[upload(s.media,raw,name,('owner',s.store.owner_id))['media_ref'] for raw,name in inputs]
        sent=s.chats.send(c['id'],{'text':'','attachments':refs,'operation_id':new_id()})
        deadline=time.monotonic()+5
        while sent['active'] and time.monotonic()<deadline:time.sleep(.01);sent=s.chats.get(c['id'])
        assert not sent['active'] and sent['messages'][-1]['state']=='succeeded' and sent['messages'][-1]['end_confirmed']
        assert len(captured)==1 and captured[0]['model']=='manual-model'
        parts=next(m for m in captured[0]['messages'] if m['role']=='user')['content'];image=next(p for p in parts if p['type']=='image_url');binary=next(p for p in parts if p['type']=='file')
        assert base64.b64decode(image['image_url']['url'].split(',',1)[1])==inputs[0][0]
        assert binary['file']['filename']=='opaque.bin' and base64.b64decode(binary['file']['file_data'].split(',',1)[1])==inputs[1][0]
        assert any('Unicode Ω file' in p.get('text','') for p in parts)
        assert sent['context']['estimated'] and estimated_tokens(captured[0]['messages'])<10000
    finally:server.shutdown();server.server_close();thread.join(2)


def test_chat_agent_attachment_only_bypasses_catalogue_gate_but_preserves_scopes_and_result_opt_out(python_service,monkeypatch):
    s=python_service.service;a=approve(s,publish(s,see_result_images=False));monkeypatch.setattr(s.local_ai,'model',lambda _: {'state':'ready','hash_verified':True,'task_components':{'projector':'verified-projector'}})
    monkeypatch.setattr(s.agents,'_launch',lambda _:None)
    c=s.chats.create({'backend':'local','model':'qwen3.5-4b','agent_id':a['id']})
    obj=upload(s.media,png(),'chosen.png',('owner',s.store.owner_id))
    sent=s.chats.send(c['id'],{'text':'','attachments':[obj['media_ref']]});run=s.agents._read(sent['active'])
    assert s.agents._vision_inputs(run)==[] and run['pinned']['definition']['see_result_images'] is False
    ref=run['chat_input_media'][0];assert ref!=obj['media_ref'] and s.media.resolve(ref,('agent',run['id']))['sha256']==obj['sha256']
    messages=s.agents._input_messages(run,[]);assert messages[-1]['content'][-1]['type']=='image_url'
    assert 'chosen.png' in json.dumps(messages) and 'base64' not in json.dumps(s.agents._read(run['id']))
    with pytest.raises(PythonFailure):s.agents.start({'operation_id':new_id(),'agent_id':a['id'],'prompt':'','media':[obj['media_ref']]})
    s.agents._update(run['id'],state='cancelled',end_confirmed=True)


def test_agent_uses_complete_office_data_in_its_current_turn_scope(python_service,monkeypatch):
    from .test_chat_documents import package,workbook
    s=python_service.service;a=approve(s,publish(s,see_result_images=False))
    monkeypatch.setattr(s.local_ai,'model',lambda _: {'state':'ready'})
    monkeypatch.setattr(s.agents,'_launch',lambda _:None)
    c=s.chats.create({'backend':'local','model':'qwen3.5-4b','agent_id':a['id']})
    raw=package(workbook());obj=upload(s.media,raw,'all sheets.xlsx',('owner',s.store.owner_id))
    sent=s.chats.send(c['id'],{'text':'','attachments':[obj['media_ref']]})
    run=s.agents._read(sent['active']);messages=s.agents._input_messages(run,[])
    parts=next(m['content'] for m in messages if m['role']=='user' and isinstance(m['content'],list))
    assert all(p['type']=='text' for p in parts)
    text=next(p['text'] for p in parts if '<attachment-data>' in p['text'])
    data=json.loads(text.split('<attachment-data>\n',1)[1].rsplit('\n</attachment-data>',1)[0])
    assert data['sheets'][1]['cells'][0]['value']=='Полный текст'
    assert any(cell['cell']=='XFD500' for cell in data['sheets'][0]['cells'])
    assert s.media.resolve(run['chat_input_media'][0],('agent',run['id']))['sha256']==obj['sha256']
    assert 'file_data' not in json.dumps(s.agents._read(run['id']))
    assert s.agents._vision_inputs(run)==[]
    s.agents._update(run['id'],state='cancelled',end_confirmed=True)


def test_agent_tool_only_null_content_keeps_current_file_and_tool_reply_through_next_iteration(python_service,monkeypatch):
    from .test_stage2_b5 import response
    from .test_token_limits import runtime
    s=python_service.service;a=approve(s,publish(s,ask_user=True,see_result_images=False))
    monkeypatch.setattr(s.local_ai,'model',lambda _: {'state':'ready'});monkeypatch.setattr(s.agents,'_launch',lambda _:None)
    c=s.chats.create({'backend':'local','model':'qwen3.5-4b','agent_id':a['id']})
    raw=b'\0chosen binary\xff';obj=upload(s.media,raw,'current.data',('owner',s.store.owner_id))
    sent=s.chats.send(c['id'],{'text':'','attachments':[obj['media_ref']]});r=s.agents._read(sent['active'])
    call={'id':'file-question','name':'ask_user','arguments':{'question':'Which section should I inspect?'}}
    proposal={'role':'assistant','content':None,'tool_calls':[{'id':call['id'],'type':'function','function':{'name':'ask_user','arguments':json.dumps(call['arguments'])}}]}
    r['messages'].append(deepcopy(proposal));r.update(state='running',phase='tools',calls=[call],tool_index=0);s.agents._save(r)
    s.agents._tools(r['id']);waiting=s.agents.status(r['id']);assert waiting['state']=='waiting_for_answer'
    s.chats.answer(c['id'],{'run_id':r['id'],**response(waiting,'The first section.')})
    s.agents._tools(r['id']);resumed=s.agents._read(r['id']);assert resumed['phase']=='model'
    wire=s.agents._input_messages(resumed,[])
    assert next(m for m in wire if m.get('tool_calls'))==proposal
    tool=next(m for m in wire if m['role']=='tool');assert tool['tool_call_id']==call['id'] and 'The first section.' in tool['content']
    parts=[p for m in wire if m['role']=='user' and isinstance(m['content'],list) for p in m['content']]
    assert all(p['type']=='text' for p in parts)
    assert any('current.data' in p['text'] and 'could not be read' in p['text'] for p in parts)
    # This exact local protocol cannot decode opaque binaries. Keep the full
    # authorized original and disclose metadata-only delivery through tools.
    delivery=s.agents._read(r['id'])['chat_attachment_delivery'][0]
    assert delivery['delivery']=='metadata_only' and delivery['original_included'] is False
    ref=resumed['chat_input_media'][0]
    assert s.media.resolve(ref,('agent',r['id']))['sha256']==obj['sha256']
    with s.media.opened(ref,('agent',r['id'])) as (stream,_):assert stream.read()==raw
    assert estimated_tokens(wire)>0
    runtime(monkeypatch,s,input_tokens=100)
    monkeypatch.setattr('spl.personal.local_ai.count_prompt',lambda ai,value:estimated_tokens(value['messages']))
    s.agents._model(r['id']);done=s.agents.status(r['id'])
    assert done['state']=='succeeded' and done['end_confirmed'] and done['usage']['tool_calls']==1
    assert next(m for m in s.agents._read(r['id'])['messages'] if m.get('tool_calls'))==proposal
