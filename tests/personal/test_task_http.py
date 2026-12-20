import hashlib
import pytest
from .test_local_control import local,login
from .test_task_media import wav
from spl.personal.validation import new_id

@pytest.mark.asyncio
@pytest.mark.parametrize('filename',['audio.wav','отчёт "проверка".bin'],ids=['ascii','unicode-quoted'])
async def test_media_http_range_and_search_auth_scope(local,filename):
    service,auth,_,app=local
    client,h=await login(app,auth)
    response=await client.get('/personal/v1/search?q=hfcgjpyfnm',headers=h)
    assert response.status_code==200
    result=(await response.get_json())['data']
    builtin=service.studio.read('studio-builtin/ocr.document')
    expected='preset:'+builtin['id']
    assert expected in [d['id'] for d in result['results'][:3]]
    action=next(d for d in result['results'] if d['id']==expected)
    assert action['kind']=='studio_action' and action['url']=='#studio/preset/'+builtin['id']
    assert action['facets']['task']==['ocr.document']
    raw=wav()
    r=await client.post('/personal/v1/media/uploads',headers=h,json={'operation_id':new_id(),'filename':filename,'bytes':len(raw)})
    assert r.status_code==200
    entity=(await r.get_json())['data']['id']
    r=await client.put('/personal/v1/media/uploads/'+entity+'/chunks?offset=0',headers={**h,'Content-Type':'application/octet-stream','X-Content-SHA256':hashlib.sha256(raw).hexdigest()},data=raw)
    assert r.status_code==200
    r=await client.post('/personal/v1/media/uploads/'+entity+'/finish',headers=h,json={'sha256':hashlib.sha256(raw).hexdigest()})
    assert r.status_code==200
    ref=(await r.get_json())['data']['media_ref']
    r=await client.get('/personal/v1/media/'+ref,headers={**h,'Range':'bytes=1-7'})
    assert r.status_code==206 and await r.get_data()==raw[1:8]
    assert r.headers['X-Content-Type-Options']=='nosniff' and r.headers['Content-Range']==f'bytes 1-7/{len(raw)}'
    from urllib.parse import unquote
    disposition=r.headers['Content-Disposition']
    assert 'filename="media.wav"' in disposition and '\r' not in disposition and '\n' not in disposition
    assert unquote(disposition.split("filename*=UTF-8''",1)[1])==('audio.wav' if filename=='audio.wav' else 'отчёт "проверка".wav')
    r=await client.get('/personal/v1/media/'+ref,headers={**h,'Range':'bytes=1000000-'})
    assert r.status_code==416
    r=await client.put('/personal/v1/media/uploads/'+entity+'/chunks?offset=0',headers={'Host':h['Host'],'Origin':h['Origin']},data=raw)
    assert r.status_code in {401,403}


@pytest.mark.asyncio
async def test_media_body_bound_is_selected_before_quart_buffers_the_stream(local):
    service,auth,_,app=local
    client,h=await login(app,auth);raw=wav()+b'\0'*(2<<20)
    r=await client.post('/personal/v1/media/uploads',headers=h,json={'operation_id':new_id(),'filename':'audio.wav','bytes':len(raw)})
    entity=(await r.get_json())['data']['id']
    headers={**h,'Content-Type':'application/octet-stream','X-Content-SHA256':hashlib.sha256(raw).hexdigest()}
    r=await client.put('/personal/v1/media/uploads/'+entity+'/chunks?offset=0',headers=headers,data=raw)
    assert r.status_code==200 and (await r.get_json())['data']['offset']==len(raw)
    # The larger transport allowance is exclusive to media chunks.
    r=await client.post('/personal/v1/media/uploads',headers=h,json={'operation_id':new_id(),'filename':'x'*(2<<20),'bytes':1})
    assert r.status_code==413
    r=await client.put('/personal/v1/media/uploads/'+entity+'/chunks?offset=0',headers=headers,data=b'0'*((8<<20)+1))
    assert r.status_code==413


@pytest.mark.asyncio
async def test_native_capabilities_are_separate_from_advanced_vm_schedule_prerequisites(local,monkeypatch):
    service,auth,_,app=local
    assert service.engine is None
    service.local_ai.models['qwen3.5-4b']={}
    monkeypatch.setattr(service.local_ai,'model',lambda entity:{'state':'ready' if entity=='qwen3.5-4b' else 'not_downloaded'})
    client,headers=await login(app,auth)
    response=await client.get('/personal/v1/capabilities',headers=headers)
    caps=(await response.get_json())['data']['capabilities']
    assert caps['agents']['available'] and caps['registry_functions']['available'] and caps['admission11']['available']
    assert not caps['scheduler']['available'] and caps['scheduler']['reason']=='advanced_vm_schedule_setup_required'
    assert caps['execution_profile09']['available'] is False
    service.local_ai.models.pop('qwen3.5-4b')


@pytest.mark.asyncio
async def test_setup_operation_status_is_authenticated_read_only_and_keeps_failure(local,monkeypatch):
    service,auth,_,app=local;client,headers=await login(app,auth);operation=new_id()
    saved={'id':new_id(),'operation_id':operation,'profile_id':'qwen3.5-4b','state':'failed','phase':'Setup failed','end_confirmed':True,'dispatched':False,'error_code':'source_dns_failed','error':'The model source could not be found by DNS.'}
    monkeypatch.setattr(service.task_setup,'current',saved)
    response=await client.get('/personal/v1/local-ai/setup-operations/'+operation,headers=headers)
    assert response.status_code==200 and (await response.get_json())['data']==saved
    assert service.task_setup.current is saved and service.task_setup.thread is None
    missing=await client.get('/personal/v1/local-ai/setup-operations/'+new_id(),headers=headers)
    assert missing.status_code==404 and service.task_setup.current is saved
    denied=await app.test_client().get('/personal/v1/local-ai/setup-operations/'+operation,headers={'Host':headers['Host']})
    assert denied.status_code in {401,403}


@pytest.mark.asyncio
async def test_speech_defaults_use_existing_session_origin_boundary(local):
    service,auth,_,app=local;client,headers=await login(app,auth)
    response=await client.get('/personal/v1/speech/defaults',headers=headers)
    assert response.status_code==200 and (await response.get_json())['data']['auto_send'] is False
    response=await client.post('/personal/v1/speech/defaults',headers=headers,json={'speed':1.25,'auto_send':True})
    assert response.status_code==200 and (await response.get_json())['data']['auto_send'] is True
    before=service.experience.read('chat-speech-defaults',{})
    denied=await app.test_client().post('/personal/v1/speech/defaults',headers={'Host':headers['Host'],'Origin':headers['Origin']},json={'auto_send':False})
    assert denied.status_code in {401,403} and service.experience.read('chat-speech-defaults',{})==before
