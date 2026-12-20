import pytest

from .test_local_control import local, login
from .test_process_http import data
from spl.personal.validation import new_id


@pytest.mark.asyncio
async def test_workspace_owner_csrf_correlated_cas_and_no_work(local, monkeypatch):
    service, auth, _, app = local
    monkeypatch.setattr(service.local_ai, 'model', lambda _: {'state': 'ready'})
    chat = service.chats.create({'backend': 'local', 'model': 'qwen3.5-4b'})
    item = service.processes.create({'operation_id': new_id(), 'name': 'Selected process'})
    client, headers = await login(app, auth)
    path = '/personal/v1/chats/' + chat['id'] + '/workspace'
    assert (await data(await client.get(path, headers=headers)))['revision'] == 0
    body = {'operation_id': new_id(), 'expected_revision': 0, 'process_id': item['id'],
            'version': None, 'run_id': None, 'output': None}
    assert (await app.test_client().get(path, headers={'Host': headers['Host']})).status_code in {401, 403}
    denied = await client.post(path, json=body, headers={k: v for k, v in headers.items() if k != 'X-CSRF-Token'})
    assert denied.status_code == 403
    selected = await data(await client.post(path, headers=headers, json=body))
    assert selected['process_id'] == item['id'] and selected['revision'] == 1
    assert await data(await client.post(path, headers=headers, json=body)) == selected
    assert (await data(await client.post(path, headers=headers, json={**body, 'operation_id': new_id()}), 409))['code'] == 'revision_conflict'
    assert await data(await client.get(path, headers=headers)) == selected
    assert service.studio.history() == [] and service.chats._read(chat['id'])['messages'] == []


@pytest.mark.asyncio
async def test_native_schedule_receipt_is_owner_readonly_and_unknown_is_not_acceptance(local):
    service, auth, _, app = local
    client, headers = await login(app, auth)
    operation = new_id();value = {'digest': 'exact', 'result': {'id': new_id(), 'revision': 1}}
    service.studio.write('native-schedule-command/' + operation, value)
    path = '/personal/v1/native-schedules/receipts/' + operation
    assert (await app.test_client().get(path, headers={'Host': headers['Host']})).status_code in {401, 403}
    assert await data(await client.get(path, headers=headers)) == value
    missing = await data(await client.get('/personal/v1/native-schedules/receipts/' + new_id(), headers=headers), 404)
    assert missing['code'] == 'schedule_receipt_missing'
    assert service.native_schedules.list() == [] and service.studio.history() == []
