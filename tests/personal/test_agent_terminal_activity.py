"""A proved stop releases only the active marker, never unknown effects/budgets."""
from copy import deepcopy
from threading import RLock
from types import SimpleNamespace

import pytest

from .test_local_python import python_service
from .test_token_limits import run
from spl.personal.agents import StopAgent
from spl.personal.local_python.service import PythonFailure
from spl.personal.validation import new_id


@pytest.mark.parametrize('failure', ['budget_tokens', 'budget_time', 'failed', 'cancelled', 'runtime_error'])
@pytest.mark.parametrize('end', [False, True])
def test_stopped_load_activity_is_cleared_only_after_positive_end(python_service, monkeypatch, failure, end):
    service, saved = run(python_service)
    activity = {'kind': 'model_load', 'id': saved['model_profile']}
    saved['active'] = activity
    service.agents._save(saved)
    runtime = SimpleNamespace(lock=RLock(), loaded={'state': 'loaded'} if end else None,
                              last_runtime={'exit_confirmed': False})
    monkeypatch.setattr(service.local_ai, 'runtime_for', lambda _: runtime)
    before = deepcopy(saved['messages'])
    calls = []

    def stop(entity):
        calls.append(entity)
        if failure == 'runtime_error':
            raise PythonFailure('invalid_arguments', 422, 'The exact request was refused.')
        raise StopAgent(failure, 'The exact request stopped.',
                        {'kind': 'context_limit'} if failure == 'failed' else None)

    monkeypatch.setattr(service.agents, '_model', stop)
    service.agents._loop(saved['id'])
    current = service.agents._read(saved['id'])
    view = service.agents.status(saved['id'])
    assert calls == [saved['id']]
    assert current['end_confirmed'] is end
    assert current['active'] == (None if end else activity)
    assert current['state'] == (('failed' if failure == 'runtime_error' else failure) if end else 'unknown')
    assert current['messages'] == before and current['usage'] == saved['usage']
    assert current['budgets'] == saved['budgets']
    assert view['continuation_available'] is (end and failure in {'budget_tokens', 'budget_time', 'failed'})
    assert current['trace'][-1]['end_confirmed'] is end


@pytest.mark.parametrize('end', [False, True])
def test_terminal_model_marker_and_owned_hold_follow_the_same_end_receipt(python_service, monkeypatch, end):
    service, saved = run(python_service)
    identity = new_id()
    service.agents._reserve_model(saved['id'], 'owned', 1000, input_bound=100, output_limit=900)
    activity = {'kind': 'model', 'id': identity, 'token_hold': 'owned'}
    service.agents._update(saved['id'], active=activity)
    generation = {'id': identity, 'state': 'cancelled' if end else 'unknown',
                  'text': 'The accepted partial response remains saved.', 'reasoning': '',
                  'request_end_confirmed': end, 'usage_confirmed': True,
                  'input_tokens': 100, 'output_tokens': 15}
    cancelled = []
    monkeypatch.setattr(service.local_ai, 'cancel', cancelled.append)
    monkeypatch.setattr(service.local_ai, 'generation', lambda _: deepcopy(generation))

    def stop(_):
        raise StopAgent('budget_tokens', 'The approved total budget stopped this run.')

    monkeypatch.setattr(service.agents, '_model', stop)
    service.agents._loop(saved['id'])
    current = service.agents.status(saved['id'])
    assert cancelled == [identity]
    assert current['active'] == (None if end else activity)
    assert current['end_confirmed'] is end
    assert current['state'] == ('budget_tokens' if end else 'unknown')
    assert current['token_accounting']['active_reserved_tokens'] == (0 if end else 1000)
    assert current['usage']['tokens'] == (115 if end else 1000)
    assert current['model_responses'][0]['text'] == generation['text']
    assert current['budgets'] == saved['budgets']
    assert current['continuation_available'] is end


@pytest.mark.parametrize('kind', ['model_load', 'model'])
@pytest.mark.parametrize('end', [False, True])
def test_historical_terminal_marker_projects_saved_end_without_rewriting_record(python_service, monkeypatch, kind, end):
    service, saved = run(python_service)
    saved.update(state='budget_tokens', end_confirmed=end,
                 active={'kind': kind, 'id': saved['model_profile'] if kind == 'model_load' else new_id()},
                 answer='Saved budget stop', error='Saved budget stop')
    service.agents._save(saved)
    before = deepcopy(service.agents._read(saved['id']))
    monkeypatch.setattr(service.agents, '_save', lambda *a, **k: pytest.fail('Reading historical END must not rewrite the run.'))
    monkeypatch.setattr(service.agents, '_launch', lambda *a: pytest.fail('Reading historical END must not continue work.'))
    current = service.agents.status(saved['id'])
    assert current['active'] == (None if end else saved['active'])
    assert current['continuation_available'] is end
    assert service.agents._read(saved['id']) == before


def test_read_only_end_projection_keeps_running_activity_and_unsettled_holds(python_service):
    service, saved = run(python_service)
    saved.update(end_confirmed=True, active={'kind': 'model_load', 'id': saved['model_profile']})
    assert service.agents.view(saved)['active'] == saved['active']
    saved.update(state='budget_tokens')
    saved['token_holds'] = {'pending': {'reserved_tokens': 1000, 'end_confirmed': False}}
    assert service.agents.view(saved)['token_accounting']['active_reserved_tokens'] == 1000
    assert service.agents.view(saved)['continuation_available'] is False
    saved['end_confirmed'] = 1
    assert service.agents.view(saved)['active'] == saved['active']


def test_explicit_legacy_continuation_clears_proven_old_marker_before_new_dispatch(python_service, monkeypatch):
    service, saved = run(python_service)
    saved.update(state='budget_tokens', end_confirmed=True,
                 active={'kind': 'model_load', 'id': saved['model_profile']},
                 answer='Saved budget stop', error='Saved budget stop')
    service.agents._save(saved)
    launched = []
    monkeypatch.setattr(service.agents, '_launch', launched.append)
    current = service.agents.continue_run(saved['id'], {'operation_id': new_id(),
        'expected_revision': saved['revision'], 'agent_version_id': saved['agent_version_id']})
    assert current['active'] is None and current['end_confirmed'] is False and current['state'] == 'queued'
    assert current['usage'] == saved['usage'] and current['budgets'] == saved['budgets']
    assert service.agents._read(saved['id'])['messages'] == saved['messages']
    assert launched == [saved['id']]
