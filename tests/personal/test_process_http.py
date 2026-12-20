"""Actual owner HTTP boundaries, CAS and durable command/source receipts."""
from copy import deepcopy
import hashlib

import pytest

from spl.personal.validation import new_id
from .test_local_control import local, login


async def data(response, status=200):
    value = await response.get_json()
    assert response.status_code == status, value
    return value['data'] if status == 200 else value['error']


@pytest.mark.asyncio
async def test_process_http_atomic_commands_receipt_conflict_and_history(local):
    service, auth, _, app = local
    client, headers = await login(app, auth)
    create = {'operation_id':new_id(), 'name':'Neutral process'}
    original = await data(await client.post('/personal/v1/processes', headers=headers, json=create))
    assert await data(await client.post('/personal/v1/processes', headers=headers, json=create)) == original
    path = '/personal/v1/processes/' + original['id']
    command = {'operation_id':new_id(), 'expected_revision':1,
               'changes':[{'op':'rename', 'name':'Current process'}]}
    current = await data(await client.post(path + '/commands', headers=headers, json=command))
    assert current['draft_revision'] == 2 and current['name'] == 'Current process'
    assert await data(await client.post(path + '/commands', headers=headers, json=command)) == current
    receipt = await data(await client.get('/personal/v1/processes/receipts/' + command['operation_id'], headers=headers))
    assert receipt['result'] == current
    stale = {**command, 'operation_id':new_id()}
    error = await data(await client.post(path + '/commands', headers=headers, json=stale), 409)
    assert error['code'] == 'process_conflict'
    atomic = {'operation_id':new_id(), 'expected_revision':2,
              'changes':[{'op':'rename', 'name':'Must roll back'}, {'op':'unknown_change'}]}
    assert (await data(await client.post(path + '/commands', headers=headers, json=atomic), 422))['code'] == 'process_invalid'
    assert await data(await client.get(path, headers=headers)) == current
    assert (await data(await client.get('/personal/v1/processes/receipts/' + atomic['operation_id'], headers=headers), 404))['code'] == 'process_receipt_missing'
    assert service.studio.history() == []
    listed = await data(await client.get('/personal/v1/processes?q=Current&limit=1', headers=headers))
    assert listed['items'] == [{k:v for k,v in current.items() if k != 'graph'}]
    assert 'graph' not in listed['items'][0] and listed['format'] == 'spl.personal.process.v1'


@pytest.mark.asyncio
async def test_new_process_routes_keep_owner_csrf_and_bounded_metadata_only(local, monkeypatch):
    service, auth, _, app = local
    client, headers = await login(app, auth)
    before = service.processes.list()
    denied = await app.test_client().post('/personal/v1/processes',
        headers={'Host':headers['Host'], 'Origin':headers['Origin']},
        json={'operation_id':new_id(), 'name':'Denied'})
    assert denied.status_code in {401, 403} and service.processes.list() == before
    denied = await client.post('/personal/v1/processes', headers={k:v for k,v in headers.items() if k != 'X-CSRF-Token'},
        json={'operation_id':new_id(), 'name':'Denied'})
    assert denied.status_code == 403 and service.processes.list() == before
    for path in ('/processes?limit=101', '/processes/operations?offset=-1', '/sources?limit=0'):
        assert (await data(await client.get('/personal/v1' + path, headers=headers), 422))['code'] == 'invalid_schema'
    for path in ('/processes/operations', '/processes', '/sources'):
        assert (await app.test_client().get('/personal/v1' + path, headers={'Host':headers['Host']})).status_code in {401, 403}
    def no_execution(*args, **kwargs):
        raise AssertionError('Metadata reads must not execute or prepare work')
    monkeypatch.setattr(service.local_python, 'run', no_execution)
    monkeypatch.setattr(service.task_models, 'run', no_execution)
    monkeypatch.setattr(service.local_ai, 'load', no_execution)
    monkeypatch.setattr(service.agents, 'start', no_execution)
    operations = await data(await client.get('/personal/v1/processes/operations?limit=1', headers=headers))
    assert len(operations['items']) <= 1 and operations['execution_mode'] == 'sequential dependency order'
    invalid = await data(await client.post('/personal/v1/processes/describe', headers=headers, json={'kind':'function', 'unexpected':True}), 422)
    assert invalid['code'] == 'invalid_schema' and service.studio.history() == []
    assert (await data(await client.post('/personal/v1/processes/describe', headers=headers, json={'kind':[]}), 422))['code'] == 'invalid_schema'
    caps = (await data(await client.get('/personal/v1/capabilities', headers=headers)))['capabilities']
    assert caps['processes']['format'] == 'spl.personal.process.v1' and caps['sources']['version'] == 1
    assert caps['processes']['qualified'] is False
    assert caps['agents']['management'] == {
        'version':1, 'default_enabled':False, 'mcp_exposed':False,
        'process_format':'spl.personal.process.v1', 'scope':'exact_saved_version_grant',
        'schedule_targets':['function','agent','preset','process']}
    monkeypatch.setattr(service, 'restore_pending15', True)
    restored_caps = (await data(await client.get('/personal/v1/capabilities', headers=headers)))['capabilities']
    assert restored_caps['processes']['available'] is False and restored_caps['sources']['available'] is False


@pytest.mark.asyncio
async def test_source_http_exact_history_cas_receipt_and_readonly_preview(local, monkeypatch):
    service, auth, _, app = local
    client, headers = await login(app, auth)
    first = {'operation_id':new_id(), 'name':'Selected input', 'kind':'json', 'value':{'number':7, 'note':'{{literal}}'}}
    saved = await data(await client.post('/personal/v1/sources', headers=headers, json=first))
    path = '/personal/v1/sources/' + saved['id']
    assert saved['revision'] == 1 and saved['scope']['folder_access'] is False
    assert await data(await client.get('/personal/v1/sources/receipts/' + first['operation_id'], headers=headers)) == saved
    assert await data(await client.post('/personal/v1/sources', headers=headers, json=first)) == saved
    replacement = {**first, 'operation_id':new_id(), 'id':saved['id'], 'expected_revision':1, 'value':{'number':11}}
    current = await data(await client.post('/personal/v1/sources', headers=headers, json=replacement))
    assert current['revision'] == 2 and current['identity_digest'] != saved['identity_digest']
    stale = {**replacement, 'operation_id':new_id(), 'value':{'number':99}}
    assert (await data(await client.post('/personal/v1/sources', headers=headers, json=stale), 409))['code'] == 'source_revision_conflict'
    assert await data(await client.get(path + '?revision=1', headers=headers)) == saved
    assert await data(await client.get(path, headers=headers)) == current
    before = deepcopy(service.sources.get(saved['id']))
    def no_mutation():
        raise AssertionError('Preview and discovery must remain read-only')
    monkeypatch.setattr(service.local_python, '_mutation', no_mutation)
    preview = await data(await client.post(path + '/preview', headers=headers, json={'revision':1}))
    assert preview['value'] == first['value'] and preview['revision'] == 1 and preview['is_preview'] is True
    listed = await data(await client.get('/personal/v1/sources?q=Selected&limit=1', headers=headers))
    assert len(listed['sources']) == 1 and 'value' not in listed['sources'][0]
    assert service.sources.get(saved['id']) == before and service.studio.history() == []
    for bad in ('0', 'abc', '1.5'):
        assert (await client.get(path + '?revision=' + bad, headers=headers)).status_code == 422


@pytest.mark.asyncio
async def test_source_remove_owner_csrf_receipt_and_historical_read(local):
    service,auth,_,app=local
    client,headers=await login(app,auth)
    source=await data(await client.post('/personal/v1/sources',headers=headers,json={'operation_id':new_id(),'name':'Kept input','kind':'text','value':'unchanged'}))
    path='/personal/v1/sources/'+source['id']
    body={'operation_id':new_id(),'expected_revision':1,'expected_presentation_revision':0,'action':'archive'}
    denied=await client.post(path+'/presentation',headers={k:v for k,v in headers.items() if k!='X-CSRF-Token'},json=body)
    assert denied.status_code==403 and service.sources.list()['total']==1
    denied=await app.test_client().post(path+'/presentation',headers={'Host':headers['Host'],'Origin':headers['Origin']},json=body)
    assert denied.status_code in {401,403}
    removed=await data(await client.post(path+'/presentation',headers=headers,json=body))
    assert removed['archived'] and removed['presentation_revision']==1
    assert await data(await client.get('/personal/v1/sources/receipts/'+body['operation_id'],headers=headers))==removed
    assert (await data(await client.get('/personal/v1/sources',headers=headers)))['total']==0
    assert (await data(await client.get('/personal/v1/sources?archived=1',headers=headers)))['sources'][0]['id']==source['id']
    assert await data(await client.get(path+'?revision=1',headers=headers))==source
    assert (await data(await client.post(path+'/preview',headers=headers,json={'revision':1})))['text']=='unchanged'
    assert (await client.get('/personal/v1/sources?archived=all',headers=headers)).status_code==422
    restored=await data(await client.post(path+'/presentation',headers=headers,json={**body,'operation_id':new_id(),'expected_presentation_revision':1,'action':'restore'}))
    assert not restored['archived'] and service.sources.list()['total']==1


@pytest.mark.asyncio
async def test_source_upload_receipt_cancel_and_native_filter_remain_distinct(local):
    service, auth, _, app = local
    client, headers = await login(app, auth)
    raw = b'amount;date\n1,50;01/02/2026\n'
    body = {'operation_id':new_id(), 'filename':'neutral.csv', 'bytes':len(raw), 'purpose':'source'}
    upload = await data(await client.post('/personal/v1/media/uploads', headers=headers, json=body))
    path = '/personal/v1/media/uploads/' + upload['id']
    found = await data(await client.get('/personal/v1/media/uploads?operation_id=' + body['operation_id'], headers=headers))
    assert found['uploads'] == [upload]
    denied = await app.test_client().post(path + '/cancel', headers={'Host':headers['Host'], 'Origin':headers['Origin']}, json={})
    assert denied.status_code in {401, 403} and service.media.status(upload['id'], ('owner', service.store.owner_id))['state'] == 'uploading'
    digest = hashlib.sha256(raw).hexdigest()
    await data(await client.put(path + '/chunks?offset=0', headers={**headers,'Content-Type':'application/octet-stream','X-Content-SHA256':digest}, data=raw))
    ready = await data(await client.post(path + '/finish', headers=headers, json={'sha256':digest}))
    assert ready['state'] == 'ready'
    saved = await data(await client.post('/personal/v1/sources', headers=headers,
        json={'operation_id':new_id(), 'name':'Selected CSV', 'kind':'file', 'media_ref':ready['media_ref']}))
    preview = await data(await client.post('/personal/v1/sources/' + saved['id'] + '/preview', headers=headers,
        json={'options':{'separator':';'}}))
    assert preview['kind'] == 'table' and preview['source_unchanged'] is True
    assert (await data(await client.post(path + '/cancel', headers=headers, json={})))['state'] == 'ready'
    pending = await data(await client.post('/personal/v1/media/uploads', headers=headers,
        json={**body, 'operation_id':new_id()}))
    cancelled = await data(await client.post('/personal/v1/media/uploads/' + pending['id'] + '/cancel', headers=headers, json={}))
    assert cancelled['state'] == 'cancelled' and cancelled['offset'] == 0
    legacy = await data(await client.post('/personal/v1/media/uploads', headers=headers,
        json={k:v for k,v in {**body, 'operation_id':new_id()}.items() if k != 'purpose'}))
    legacy_path = '/personal/v1/media/uploads/' + legacy['id']
    await data(await client.put(legacy_path + '/chunks?offset=0', headers={**headers,'Content-Type':'application/octet-stream','X-Content-SHA256':digest}, data=raw))
    assert (await client.post(legacy_path + '/finish', headers=headers, json={'sha256':digest})).status_code == 422


@pytest.mark.asyncio
async def test_process_cancel_requires_empty_body_and_retains_exact_owner_end_state(local, monkeypatch):
    service, auth, _, app = local
    client, headers = await login(app, auth)
    target, other = new_id(), new_id()
    runs = {target:{'id':target,'state':'running','end_confirmed':False},
            other:{'id':other,'state':'queued','end_confirmed':False}}
    cancelled = []
    observed = []
    def cancel(entity):
        cancelled.append(entity)
        runs[entity] = {**runs[entity],'state':'cancelling'}
        return deepcopy(runs[entity])
    def status(entity):
        observed.append(entity)
        return deepcopy(runs[entity])
    monkeypatch.setattr(service.processes, 'cancel', cancel)
    monkeypatch.setattr(service.processes, 'run', status)
    path = '/personal/v1/process-runs/' + target
    invalid = await data(await client.post(path + '/cancel', headers=headers,
        json={'operation_id':new_id()}), 400)
    assert invalid['code'] == 'invalid_schema' and cancelled == []
    assert runs[target]['state'] == 'running' and runs[other]['state'] == 'queued'
    result = await data(await client.post(path + '/cancel', headers=headers, json={}))
    assert result == {'id':target,'state':'cancelling','end_confirmed':False}
    assert cancelled == [target] and runs[other]['state'] == 'queued'
    checked = await data(await client.get(path, headers=headers))
    assert checked == result and observed == [target] and cancelled == [target]
    denied = await app.test_client().post(path + '/cancel',
        headers={'Host':headers['Host'],'Origin':headers['Origin']}, json={})
    assert denied.status_code in {401,403} and cancelled == [target]
