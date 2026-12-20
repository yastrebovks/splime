import pytest

from .test_local_control import local, login


@pytest.mark.asyncio
async def test_correlated_stop_and_queue_actions_use_owner_http_contract(local, monkeypatch):
    service, auth, _, app = local
    client, headers = await login(app, auth)
    calls = []

    def stop(entity, value=None):
        calls.append(('stop', entity, value))
        return {'id': entity, 'active': None}

    def queue(entity, value):
        calls.append(('queue', entity, value))
        return {'id': entity, 'active': value['request_id']}

    monkeypatch.setattr(service.chats, 'stop', stop)
    monkeypatch.setattr(service.chats, 'queue_action', queue)
    for action, body in [('stop', {'request_id': 'original-attempt'}),
                         ('stop', {}),
                         ('queue', {'request_id': 'original-attempt', 'operation_id': 'same-operation', 'action': 'extend', 'seconds': 1800})]:
        response = await client.post('/personal/v1/chats/chat-a/' + action, headers=headers, json=body)
        assert response.status_code == 200
        assert calls[-1] == (action, 'chat-a', body)
    without_csrf = {k: v for k, v in headers.items() if k != 'X-CSRF-Token'}
    before = len(calls)
    denied = await client.post('/personal/v1/chats/chat-a/queue', headers=without_csrf, json={})
    assert denied.status_code == 403
    assert len(calls) == before


@pytest.mark.asyncio
async def test_exact_message_details_are_authenticated_read_only(local, monkeypatch):
    service, auth, _, app = local
    calls=[]
    def details(chat, message):
        calls.append((chat,message))
        return {'chat_id':chat,'message_id':message,'diagnostics':{'phase':'admission','actions':['retry']}}
    monkeypatch.setattr(service.chats,'message_details',details)
    anonymous=app.test_client()
    path='/personal/v1/chats/chat-a/messages/response-b/details'
    denied=await anonymous.get(path)
    assert denied.status_code in {401,403} and not calls
    client, headers=await login(app,auth)
    response=await client.get(path,headers=headers)
    assert response.status_code==200 and calls==[('chat-a','response-b')]
    payload=await response.get_json()
    assert payload['data']['diagnostics']['phase']=='admission'
