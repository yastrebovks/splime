"""Verify the owner's intent across a lost acceptance and subsequent recovery."""
import pytest

from .test_task_corrections import (
    CSV, PythonFailure, count_case, decide, file, new_id, propose, python_service,
    register, setup, wait_review,
)


def ready(p, monkeypatch):
    service, chat = setup(p, monkeypatch)
    op = register(p, 'Tickets', 'def tickets() -> int:\n    return 42\n')
    step = dict(id='tickets', goal='Count tickets', expected='integer',
                recommendation=op['key'], bindings={})
    chat = propose(service, chat, dict(title='Tickets', steps=[step]), 'Count tickets')
    chat = decide(service, chat, 'approve')
    return service, decide(service, chat, 'use', key=op['key'])


def lose(service, chat, action, monkeypatch, **args):
    attempts = []

    def timeout(entity, launch):
        attempts.append((entity, launch))
        raise TimeoutError('No acceptance observed')

    with monkeypatch.context() as scope:
        scope.setattr(service.processes, 'start', timeout)
        pending = decide(service, chat, action, **args)
    assert len(attempts) == 1 and pending['task']['phase'] == 'starting'
    return pending, attempts[0]


@pytest.mark.parametrize('accepted_late', [True, False])
def test_reviewed_status_never_redispatches(python_service, monkeypatch, accepted_late):
    s, c = ready(python_service, monkeypatch)
    pending, original = lose(s, c, 'run', monkeypatch)
    if accepted_late:
        run = s.processes.start(*original)
    result = decide(s, pending, 'resume')
    if accepted_late:
        assert result['task']['run_id'] == run['id']
        assert s.processes.start(*original)['id'] == run['id']
    else:
        assert result['task']['phase'] == 'ready'
        result = decide(s, result, 'resume')
        with pytest.raises(PythonFailure) as error:
            s.processes.start(*original)
        assert error.value.code == 'process_launch_closed'
        assert not s.studio.history() and not python_service.list('tasks')
        result = decide(s, result, 'run')
    assert wait_review(s, result)['task']['phase'] == 'succeeded'
    assert len(s.studio.history()) == len(python_service.list('tasks')) == 1


def test_repeat_requires_explicit_closure(python_service, monkeypatch):
    s, c, _ = count_case(python_service, monkeypatch)
    pending, original = lose(s, c, 'repeat', monkeypatch, files=[file(s, CSV)])
    checked = decide(s, pending, 'resume')
    assert checked['task']['phase'] == 'starting'
    closed = decide(s, checked, 'close_launch')
    assert closed['task']['phase'] == c['task']['phase']
    with pytest.raises(PythonFailure) as error:
        s.processes.start(*original)
    assert error.value.code == 'process_launch_closed'
    assert len(s.studio.history()) == len(python_service.list('tasks')) == 1


@pytest.mark.parametrize('suffix', ['на missing.csv', 'только при согласовании', ', если строк больше пяти'])
def test_file_constraint_is_blocking(python_service, monkeypatch, suffix):
    s, c, _ = count_case(python_service, monkeypatch)
    original = c['task']['files']
    changed = s.chats.send(c['id'], dict(text='Замени файл '+suffix,
                           attachments=[file(s, CSV)], operation_id=new_id()))
    assert changed['task']['unresolved']['reason'] == 'input_constraint'
    for action in ('approve', 'run', 'repeat'):
        with pytest.raises(PythonFailure) as error:
            decide(s, changed, action)
        assert error.value.code == 'task_edit_unresolved'
    restored = decide(s, changed, 'withdraw')
    assert restored['task']['files'] == original and not restored['task'].get('unresolved')
    assert len(s.studio.history()) == 1
