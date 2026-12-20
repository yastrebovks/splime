"""Native input counting has CPU admission after auxiliary file reading ends."""
from copy import deepcopy
from threading import Event
import time

import pytest

from spl.personal.personal_admission import check
from .test_local_python import python_service
from .test_resource_queue_p2 import request, settled
from .test_stage2_b3_wire import native_wire


def image_payload(value):
    return {**value, 'messages': [{'role': 'user', 'content': [
        {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,c3ludGhldGljLXRpc3N1ZQ=='}}]}]}


def test_blocked_native_count_waits_after_file_reader_releases_cpu_without_replay(native_wire, monkeypatch):
    ai, wire = native_wire; service = ai.service; ai.loaded['threads'] = 18
    resources = deepcopy(service.host.resources()); resources['policy']['limits']['cpu_millicores'] = 18100
    occupied = [False]; warmed = []; count_requests = []; parent = {}; attempted = Event()
    def inventory():
        value = deepcopy(resources)
        value['inventory']['sampled_at'] = time.time()
        value['usage']['cpu_millicores'] = 1000 if occupied[0] else 0
        return value
    monkeypatch.setattr(service.host, 'resources', inventory)
    monkeypatch.setattr(service.host, 'policy', lambda: resources['policy'])
    normal_json = ai._json
    def native(method, path, *args, **kwargs):
        if path == '/v1/chat/completions/input_tokens':
            count_requests.append(path)
            assert ai.input_counting_active and ai.reservation()['cpu_millicores'] == 18000
            assert not ai.slots[0]['busy']
        return normal_json(method, path, *args, **kwargs)
    monkeypatch.setattr(ai, '_json', native)
    def prepare(runtime, value):
        if not warmed:
            assert ai.reservation()['cpu_millicores'] == 0 and not ai.slots[0]['busy']
            check(service, {'memory_bytes': 512 << 20, 'cpu_millicores': 1000, 'processes': 3})
            warmed.append('completed auxiliary reader')
            occupied[0] = True
        attempted.set()
        assert runtime.count_prepared_prompt(parent['id'], image_payload(value)) == 7
    row = request(ai, prepare_inputs=prepare, on_accepted=lambda g: parent.update(id=g['id']))
    try:
        assert attempted.wait(2)
        deadline = time.monotonic() + 2
        while ai.generation(row['id']).get('queue_resource') != 'CPU':
            assert time.monotonic() < deadline
            time.sleep(.01)
        assert not count_requests and not wire['requests']
        assert not getattr(ai, 'input_counting_active', False) and ai.reservation()['cpu_millicores'] == 0
    finally:
        occupied[0] = False; ai._wake_resources()
    final = settled(ai, row['id'])
    assert final['state'] == 'succeeded' and final['request_end_confirmed']
    assert warmed == ['completed auxiliary reader'] and len(count_requests) == 1
    assert not ai.slots[0]['busy'] and ai.reservation()['cpu_millicores'] == 0


@pytest.mark.parametrize('outcome', ['success', 'failure', 'cancel'])
def test_native_http_count_owns_cpu_without_holding_resource_locks_and_always_releases(native_wire, monkeypatch, outcome):
    ai, wire = native_wire; entered = Event(); release = Event(); parent = {}; observed = []
    ai.loaded['threads'] = 2
    if outcome == 'failure':
        wire['errors'] = {'/v1/chat/completions/input_tokens': (400, {'message': 'image input is not supported'})}
    normal_json = ai._json
    def native(method, path, *args, **kwargs):
        if path == '/v1/chat/completions/input_tokens':
            observed.append(ai.reservation()['cpu_millicores'])
            assert ai.input_counting_active and not ai.slots[0]['busy']
            entered.set(); assert release.wait(3)
        return normal_json(method, path, *args, **kwargs)
    monkeypatch.setattr(ai, '_json', native)
    def prepare(runtime, value):
        runtime.count_prepared_prompt(parent['id'], image_payload(value))
    row = request(ai, prepare_inputs=prepare, on_accepted=lambda g: parent.update(id=g['id']))
    try:
        assert entered.wait(2)
        assert ai.input_counting_active and ai.reservation()['cpu_millicores'] == 2000
        # Native HTTP work must not keep either resource fence while blocked.
        acquired = ai.service.local_python.lock.acquire(timeout=.2)
        assert acquired
        if acquired: ai.service.local_python.lock.release()
        if outcome == 'cancel':
            before = time.monotonic(); cancelled = ai.cancel(row['id'])
            assert time.monotonic() - before < .5
            assert cancelled['state'] == 'cancelling' and not cancelled['request_end_confirmed']
            assert ai.reservation()['cpu_millicores'] == 2000
    finally:
        release.set()
    final = settled(ai, row['id'])
    assert final['state'] == {'success': 'succeeded', 'failure': 'failed', 'cancel': 'cancelled'}[outcome]
    assert final['request_end_confirmed'] and final['preparation_end_confirmed']
    assert observed == [2000] and not ai.input_counting_active and ai.reservation()['cpu_millicores'] == 0
    assert len(wire['requests']) == (1 if outcome == 'success' else 0)


def test_profile_pin_change_before_count_never_starts_native_http_or_cpu_lease(native_wire, monkeypatch):
    ai, wire = native_wire; parent = {}; count_requests = []
    normal_json = ai._json
    def native(method, path, *args, **kwargs):
        if path == '/v1/chat/completions/input_tokens': count_requests.append(path)
        return normal_json(method, path, *args, **kwargs)
    monkeypatch.setattr(ai, '_json', native)
    def prepare(runtime, value):
        ai.loaded['model_identity'] = {**ai.loaded['model_identity'], 'profile_revision': 'changed'}
        runtime.count_prepared_prompt(parent['id'], image_payload(value))
    row = request(ai, prepare_inputs=prepare, on_accepted=lambda g: parent.update(id=g['id']))
    final = settled(ai, row['id'])
    assert final['state'] == 'failed' and final['request_end_confirmed']
    assert final['error_code'] == 'model_profile_changed'
    assert not count_requests and not wire['requests'] and not getattr(ai, 'input_counting_active', False)


def test_already_admitted_count_reuses_slot_cpu_without_publishing_temporary_lease(native_wire, monkeypatch):
    ai, wire = native_wire; parent = {}; observed = []
    normal_json = ai._json
    def native(method, path, *args, **kwargs):
        if path == '/v1/chat/completions/input_tokens':
            observed.append(ai.reservation()['cpu_millicores'])
            assert ai.slots[0]['busy'] and not getattr(ai, 'input_counting_active', False)
        return normal_json(method, path, *args, **kwargs)
    monkeypatch.setattr(ai, '_json', native)
    def prepare(runtime, value):
        assert runtime.count_prepared_prompt(parent['id'], image_payload(value)) == 7
        return value['messages']
    row = request(ai, prepare_messages=prepare, on_accepted=lambda g: parent.update(id=g['id']))
    final = settled(ai, row['id'])
    assert final['state'] == 'succeeded' and final['request_end_confirmed']
    assert observed == [1000] and not ai.slots[0]['busy'] and ai.reservation()['cpu_millicores'] == 0
