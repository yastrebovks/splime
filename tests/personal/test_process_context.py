"""Conversation selection is persistent context, not execution or permission."""
from copy import deepcopy

import pytest

from .test_local_python import python_service
from .test_process_graph import function, graph, step, saved, finish
from .test_agents import publish, approve
from spl.personal.chat import Conversations
from spl.personal.validation import new_id
from spl.personal.local_python.service import PythonFailure


def chat(s, monkeypatch, agent=None):
    monkeypatch.setattr(s.local_ai, 'model', lambda _: {'state': 'ready'})
    return s.chats.create({'backend': 'local', 'model': 'qwen3.5-4b',
                          **({'agent_id': agent['id']} if agent else {})})


def body(item, **changes):
    return {'operation_id': new_id(), 'expected_revision': 0,
            'process_id': item['id'], 'version': None, 'run_id': None,
            'output': None, **changes}


def test_selection_cas_receipt_restart_and_no_execution(python_service, monkeypatch):
    s = python_service.service
    c = chat(s, monkeypatch)
    item = s.processes.create({'operation_id': new_id(), 'name': 'Selected draft'})
    before = deepcopy(s.chats._read(c['id']))
    request = body(item)
    result = s.chats.workspace(c['id'], request)
    assert result['revision'] == 1 and result['process_name'] == 'Selected draft'
    assert s.chats.workspace(c['id'], request) == result
    with pytest.raises(PythonFailure) as caught:
        s.chats.workspace(c['id'], {**request, 'operation_id': new_id()})
    assert caught.value.code == 'revision_conflict'
    with pytest.raises(PythonFailure) as caught:
        s.chats.workspace(c['id'], {**request, 'version': 1})
    assert caught.value.code == 'idempotency_conflict'
    s.chats = Conversations(s)
    assert s.chats.workspace(c['id']) == result
    current = s.chats._read(c['id'])
    assert current['messages'] == before['messages'] and current['settings'] == before['settings']
    assert not current.get('agent_id') and s.studio.history() == []
    detached = s.chats.workspace(c['id'], body(item, expected_revision=1, process_id=None))
    assert detached['process_id'] is None and detached['revision'] == 2
    assert s.chats.workspace(c['id'], request) == result
    assert s.chats.workspace(c['id']) == detached


def test_exact_run_output_selection_and_old_snapshot_stay_immutable(python_service, monkeypatch):
    s = python_service.service
    c = chat(s, monkeypatch)
    f = function(python_service)
    item = saved(s, graph([step('compute', f, 3)]))
    run = finish(s, s.processes.start(item['id'], {'operation_id': new_id(), 'inputs': {}})['id'])
    snapshot = deepcopy(run['snapshot'])
    result = s.chats.workspace(c['id'], body(item, run_id=run['id'], output='answer'))
    assert result['version'] == 1 and result['output'] == 'answer'
    assert s.processes.results(run['id'])['outputs']['answer']['value'] == 9
    other = s.processes.create({'operation_id': new_id(), 'name': 'Different process'})
    with pytest.raises(PythonFailure) as caught:
        s.chats.workspace(c['id'], body(other, expected_revision=1, run_id=run['id']))
    assert caught.value.code == 'process_context_mismatch'
    with pytest.raises(PythonFailure) as caught:
        s.chats.workspace(c['id'], body(item, expected_revision=1, run_id=run['id'], output='missing'))
    assert caught.value.code == 'process_output_missing'
    assert s.processes.run(run['id'])['snapshot'] == snapshot
    assert s.chats.workspace(c['id']) == result


def test_next_agent_turn_pins_reference_without_changing_messages_or_scope(python_service, monkeypatch):
    s = python_service.service
    a = approve(s, publish(s))
    c = chat(s, monkeypatch, a)
    item = s.processes.create({'operation_id': new_id(), 'name': 'Untrusted <script> label'})
    selection = s.chats.workspace(c['id'], body(item))
    monkeypatch.setattr(s.agents, '_launch', lambda _: None)
    current = s.chats.send(c['id'], {'text': 'Explain the selected process.'})
    run = s.agents._read(current['active'])
    assert run['chat_context']['workspace'] == selection
    assert item['id'] in run['messages'][-1]['content']
    assert current['messages'][-2]['content'] == 'Explain the selected process.'
    assert 'manage_splime' not in run['pinned']['definition']
    assert current['messages'][-1]['accepted_request']['conversation']['workspace'] == selection
    s.chats.workspace(c['id'], body(item, expected_revision=1, process_id=None))
    assert s.agents._read(run['id'])['chat_context']['workspace'] == selection
    s.agents.cancel(run['id']);s.agents._loop(run['id'])


@pytest.mark.parametrize('changes', [
    {'version': True}, {'expected_revision': True}, {'output': 'absent'},
    {'process_id': None, 'run_id': new_id()}, {'unexpected': 'ignored?'}])
def test_invalid_selection_never_mutates_context(python_service, monkeypatch, changes):
    s = python_service.service;c = chat(s, monkeypatch)
    item = s.processes.create({'operation_id': new_id(), 'name': 'Draft'})
    before = s.chats.workspace(c['id'])
    with pytest.raises(PythonFailure):s.chats.workspace(c['id'], body(item, **changes))
    assert s.chats.workspace(c['id']) == before and s.studio.history() == []
