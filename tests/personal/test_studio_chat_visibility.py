"""Studio still owns its transcripts, including the ones written by older builds."""
import time

import pytest

from spl.personal.chat import Conversations
from spl.personal.local_python.service import PythonFailure
from spl.personal.model_details import details
from spl.personal.validation import new_id
from .test_chat_queue_lifecycle import accepted_chat, python_service
from .test_process_graph import graph, saved
from .test_task_fixes11 import provider


def visible(chats):
    return [row['id'] for row in chats.list()]


def test_text_process_does_not_publish_steps_even_during_creation(accepted_chat, monkeypatch):
    x = accepted_chat
    service = x.s
    model = x.chat['model']
    profile = service.local_ai.profile(model)
    service.placements.choose(profile['engine']['id'], dict(
        placement='host', scope='profile:'+model, engine_version=profile['engine']['min_release'],
        risk_tier=profile['risk']['engine_tier'], confirmations=['host_not_isolated']))
    task = service.chats.create(dict(backend='local', model=model, task_mode=True))
    expected = [task['id'], x.chat['id']]
    assert visible(service.chats) == expected
    steps = [dict(id=name, kind='text', profile=model, bindings={'task':binding}, reuse='never')
             for name, binding in [('first', {'value':'List items'}),
                                   ('second', {'step':{'id':'first','output':'text'}})]]
    output = dict(answer=dict(schema=dict(type='string'), binding=dict(step=dict(id='second',output='text'))))
    card = saved(service, graph(steps, outputs=output))
    create = service.chats.create
    children = []
    def observe(*args, **kwargs):
        child = create(*args, **kwargs)
        children.append(child['id'])
        # The step reference has not yet been written to the run.
        assert visible(service.chats) == expected
        return child
    monkeypatch.setattr(service.chats, 'create', observe)
    body = dict(operation_id=new_id(), inputs={})
    with service.studio.lock:
        run = service.processes.start(card['id'], body)
        for _ in range(50):
            service.studio.tick()
            current = service.processes.run(run['id'])
            assert visible(service.chats) == expected
            if current['end_confirmed']:
                break
            for i, record in enumerate(x.records.values()):
                record.update(state='succeeded', request_end_confirmed=True, text=f'Result {i+1}',
                              native_dispatch_started=True, input_tokens=10, output_tokens=4)
            time.sleep(.01)
    assert current['state'] == 'succeeded', current.get('error')
    assert len(children) == 2 and children == [s['chat_id'] for s in current['steps']]
    assert current['steps'][1]['result'] == 'Result 2'
    assert 'Result 1' in current['steps'][1]['actual_input']['prompt']
    assert service.processes.start(card['id'], body)['id'] == run['id']
    assert len(x.records) == 2
    for chats in (service.chats, Conversations(service)):
        assert visible(chats) == expected
        assert chats.get(children[-1])['messages'][-1]['content'] == 'Result 2'
    assert {r['url'] for r in details(service,profile)['used_by'] if r['kind']=='Chat'} == {'#chat/'+k for k in expected}


def test_old_step_and_attempt_links_without_rewriting_chats(accepted_chat, monkeypatch):
    service = accepted_chat.s
    chats = service.chats
    model = accepted_chat.chat['model']
    owner = accepted_chat.chat['id']
    def new():
        return chats.create(dict(model=model, backend='local'))['id']
    current, earlier, oldest, other = new(), new(), new(), new()
    # Only execution-owned chat_id fields count. Arbitrary inputs, outputs, and
    # the enclosing task's own chat must remain ordinary user conversations.
    run = dict(id=new_id(), snapshot={'inputs':{'chat_id':owner}, 'chat_id':other},
               steps=[dict(chat_id=current, child_id=current, attempts=[dict(chat_id=earlier)],
                           previous_attempts=[dict(chat_id=oldest)], result={'chat_id':owner}),
                      dict(child_id=other, actual_input={'chat_id':owner})], end_confirmed=True)
    service.studio.write('studio-run/'+run['id'],run)
    for _ in range(101):
        key = new_id()
        service.studio.write('studio-run/'+key, dict(id=key,steps=[],end_confirmed=True))
    def records():
        with service.store.transaction() as db:
            return dict(db.execute('SELECT id,body FROM chats'))
    before = records()
    restarted = Conversations(service)
    assert visible(restarted) == [other,owner]
    assert all(restarted.get(k)['id'] == k for k in (current,earlier,oldest))
    assert before == records()
    monkeypatch.setattr(service, 'chats', restarted)
    uses = details(service,service.local_ai.profile(model))['used_by']
    assert {r['url'] for r in uses if r['kind']=='Chat'} == {'#chat/'+k for k in (owner,other)}


def test_user_cannot_choose_internal_origin(accepted_chat):
    x = accepted_chat
    with pytest.raises(PythonFailure) as err:
        x.s.chats.create(dict(backend='local',model=x.chat['model'],studio_step=True))
    assert err.value.code == 'invalid_chat'
    with pytest.raises(PythonFailure) as err:
        x.s.chats.update(x.chat['id'], {'studio_step':True})
    assert err.value.code == 'invalid_chat'
    assert visible(x.s.chats) == [x.chat['id']]


@pytest.mark.parametrize('status', [400, 401, 403, 404, 429])
def test_remote_step_failure_retry_and_reopen_keep_only_owner_chat(provider, status):
    from spl.personal import remote_profiles
    from .test_process_graph import finish

    service, connect, requests, replies = provider
    config = connect(studio_model='writer',confirm_studio=True,protocol='minimal')
    key = next(remote_profiles.catalog(service))['id']
    owner = service.chats.create(dict(backend='remote',provider_id=config['id'],model='writer'))
    service.chats.update(owner['id'], {'title':'A shared prompt'})
    step = dict(id='draft', kind='text', profile=key, bindings={'task':{'value':'A shared prompt'}}, reuse='never')
    output = dict(answer=dict(schema=dict(type='string'), binding=dict(step=dict(id='draft',output='text'))))
    card = saved(service,graph([step],outputs=output))
    replies.append(status)
    run = service.processes.start(card['id'],dict(operation_id=new_id(),inputs={},remote_profiles=[key]))
    failure = finish(service,run['id'])
    assert failure['state'] == 'failed'
    first = failure['steps'][0]['chat_id']
    assert visible(service.chats) == [owner['id']]
    replies.append('Recovered')
    service.processes.retry(run['id'],dict(operation_id=new_id(),confirm_effect_retry=True))
    success = finish(service,run['id'])
    assert success['state'] == 'succeeded' and len(requests) == 2
    child = success['steps'][0]
    assert child['attempts'][0]['chat_id'] == first != child['chat_id']
    assert child['result'] == 'Recovered'
    for chats in (service.chats, Conversations(service)):
        assert visible(chats) == [owner['id']]
        assert chats.get(first)['messages'][-1]['state'] == 'failed'
        assert chats.get(child['chat_id'])['messages'][-1]['content'] == 'Recovered'


@pytest.mark.parametrize('status', [503, 200])
def test_uncertain_remote_response_not_retried_or_published(provider,status):
    from spl.personal import remote_profiles
    from .test_task_fixes11 import wait

    service, connect, requests, replies = provider
    connect(studio_model='writer',confirm_studio=True,protocol='minimal')
    key = next(remote_profiles.catalog(service))['id']
    step = dict(id='draft', kind='text', profile=key, bindings={'task':{'value':'Only once'}}, reuse='never')
    output = dict(answer=dict(schema=dict(type='string'), binding=dict(step=dict(id='draft',output='text'))))
    card = saved(service,graph([step],outputs=output))
    # Stub sends a non-streaming HTTP error page, including for a malformed 200.
    replies.append(status)
    run = service.processes.start(card['id'],dict(operation_id=new_id(),inputs={},remote_profiles=[key]))
    service.studio.tick()
    child = service.processes.run(run['id'])['steps'][0]['chat_id']
    message = wait(service,{'id':child})['messages'][-1]
    assert message['state']=='failed' and not message['end_confirmed']
    service.studio.tick()
    assert not service.processes.run(run['id'])['end_confirmed']
    with pytest.raises(PythonFailure) as err:
        service.processes.retry(run['id'],dict(operation_id=new_id(),confirm_effect_retry=True))
    assert err.value.code == 'process_retry_unavailable'
    assert not visible(service.chats)
    assert len(requests) == 1
