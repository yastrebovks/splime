"""B boundaries: fit terms, schema refusal and cache placement; no fake quality."""
from pathlib import Path
import pytest
from spl.hardware import cache_directory, hardware
from spl.personal.local_ai import estimate, checked_tools, validate_call
from spl.personal.local_python.service import PythonFailure


def test_portable_cache_and_absolute_override(monkeypatch, tmp_path):
    monkeypatch.setenv('SPL_MODEL_CACHE', str(tmp_path / 'models'))
    assert cache_directory() == tmp_path / 'models'
    monkeypatch.setenv('SPL_MODEL_CACHE', 'relative')
    with pytest.raises(ValueError, match='absolute'):
        cache_directory()
    monkeypatch.delenv('SPL_MODEL_CACHE')
    monkeypatch.setattr('spl.hardware.platform.system', lambda: 'Linux')
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path))
    assert cache_directory() == tmp_path / 'splime/native-models'
    assert Path(cache_directory()).is_absolute()


def test_fit_terms_change_with_context_and_slots_and_never_active_parameters():
    h = hardware()
    p = dict(bytes=22_134_528_992, kv_bytes_per_token=65536, recurrent_bytes=1234,
             kv_method='test conservative bound', quantization='Q4_K_M')
    a = estimate(p, h, 4096, 1)['terms']
    b = estimate(p, h, 8192, 2)['terms']
    assert a['weights_bytes'] == b['weights_bytes'] == p['bytes']
    assert b['kv_bytes'] == a['kv_bytes'] * 4
    assert b['recurrent_bytes'] == a['recurrent_bytes'] * 2
    assert a['resident_bytes'] == sum(a[k] for k in ['weights_bytes', 'kv_bytes', 'recurrent_bytes', 'workspace_bytes', 'uncertainty_bytes'])
    assert a['os_reserve_bytes'] >= 2 << 30


TOOL = dict(type='function', function=dict(name='add', parameters=dict(type='object', properties={'a': {'type': 'integer'}}, required=['a'], additionalProperties=False)))


def test_native_call_validates_complete_arguments_and_known_tool_only():
    assert validate_call([TOOL], dict(name='add', arguments={'a': 4}))['arguments'] == {'a': 4}
    for call, code in [(dict(name='shell', arguments={}), 'tool_unknown'),
                       (dict(name='add', arguments={'a': '4'}), 'tool_arguments_invalid'),
                       (dict(name='add', arguments={'a': 4, 'caller': 'owner'}), 'tool_arguments_invalid')]:
        with pytest.raises(PythonFailure) as exc:
            validate_call([TOOL], call)
        assert exc.value.code == code


def test_tool_schema_cannot_fetch_urls_or_duplicate_names():
    with pytest.raises(PythonFailure):
        checked_tools([TOOL, TOOL])
    remote = dict(type='function', function=dict(name='add', parameters={'$ref': 'https://example.test/schema'}))
    with pytest.raises(PythonFailure) as exc:
        checked_tools([remote])
    assert exc.value.code == 'tools_invalid'
    assert 'External' in exc.value.public_message


def test_macos_available_memory_counts_inactive_pages_like_psutil(monkeypatch, tmp_path):
    from spl.daemon import host_telemetry
    monkeypatch.setattr(host_telemetry.platform, 'system', lambda: 'Darwin')
    def command(args):
        if args[-1] == 'hw.memsize':
            return str(4 << 30)
        if args == ['/usr/bin/vm_stat']:
            return 'Mach Virtual Memory Statistics: (page size of 16384 bytes)\nPages free: 500.\nPages inactive: 50000.\nPages speculative: 50.\n'
        return None
    monkeypatch.setattr(host_telemetry, 'command', command)
    reading = host_telemetry.inventory(tmp_path)['readings']['available_memory']
    assert reading['value'] == (500 + 50 + 50000) * 16384
    assert reading['source'] == 'vm_stat.free+speculative+inactive' and reading['kind'] == 'estimated'


def test_native_tool_arguments_reject_nonfinite_json_numbers():
    tool = dict(type='function', function=dict(name='scale', parameters=dict(type='object', properties={'x': {'type': 'number'}}, required=['x'], additionalProperties=False)))
    for value in [float('nan'), float('inf'), -float('inf')]:
        with pytest.raises(PythonFailure) as exc:
            validate_call([tool], dict(name='scale', arguments={'x': value}))
        assert exc.value.code == 'tool_arguments_invalid'


def test_existing_shared_cache_counts_against_a_new_download_quota(tmp_path):
    from threading import Event, RLock
    from types import SimpleNamespace
    from spl.personal.local_ai import LocalAI
    cache = tmp_path / 'cache'
    cache.mkdir()
    (cache / ('a' * 64 + '.gguf')).write_bytes(b'x' * 200)
    ai = object.__new__(LocalAI)
    ai.cache, ai.lock, ai.cancel_download = cache, RLock(), Event()
    ai.snapshot = {'runtime': {'bytes': 0, 'sha256': 'b' * 64}}
    ai.service = SimpleNamespace(host=SimpleNamespace(policy=lambda: {'limits': {'model_storage_quota_bytes': 250, 'disk_reserve_bytes': 0}}))
    state = {}
    ai._state = lambda **changes: state.update(changes)
    def forbidden_fetch(*args, **kwargs):
        raise AssertionError('Transfer started although aggregate cache quota was exceeded')
    ai._fetch = forbidden_fetch
    ai._download({'id': 'test', 'bytes': 100, 'files': [{'bytes': 100, 'sha256': 'c' * 64, 'format': 'gguf'}]})
    assert state['state'] == 'failed' and state['error'] == 'model_storage_limit'


def test_balanced_machine_budget_is_not_a_fraction_of_remaining_free_memory_twice():
    from spl.personal.resource_defaults import presets, GIB
    sample = {'hardware': {'physical_memory_bytes': 128 * GIB, 'logical_cpus': 18},
              'readings': {'available_memory': {'value': 64 * GIB}}}
    balanced = presets(sample, cores=18)['balanced']
    assert balanced['memory_cap_bytes'] >= 32 * GIB
    assert balanced['memory_cap_bytes'] <= 64 * GIB
    assert balanced['memory_cap_bytes'] + balanced['os_reserve_bytes'] <= 128 * GIB


def test_shared_cache_deletion_cannot_leave_another_home_showing_ready(tmp_path):
    from threading import RLock
    from spl.personal.local_ai import LocalAI
    ai = object.__new__(LocalAI)
    ai.cache, ai.lock, ai.model_owner = tmp_path, RLock(), None
    ai.snapshot = {'profiles': [{'id': 'test', 'files': [{'sha256': 'c' * 64, 'bytes': 100, 'format': 'gguf'}]}]}
    ai.models = {'test': {'profile_id': 'test', 'state': 'ready', 'hash_verified': True, 'runtime_path': str(tmp_path / 'llama-server')}}
    view = ai.model('test')
    assert view['state'] == 'not_downloaded' and view['hash_verified'] is False


def test_capacity_and_free_memory_are_independent_without_double_reserve():
    p=dict(bytes=4<<30,kv_bytes_per_token=0,quantization='Q4')
    h={'memory':{'total_bytes':32<<30,'available_bytes':6<<30},'disk':{'free_bytes':100<<30}}
    fit=estimate(p,h)
    assert fit['capacity']['status']=='Fits on this computer'
    assert fit['availability']['status']=='Enough free memory now'
    assert fit['terms']['available_bytes']==6<<30
    h['memory']['available_bytes']=1<<30
    fit=estimate(p,h)
    assert fit['capacity']['status']=='Fits on this computer'
    assert fit['availability']['status']=='Not enough free memory now'
    h['memory']['total_bytes']=6<<30
    constrained=estimate(p,h)
    assert constrained['capacity']['status']=='Estimate exceeds memory capacity; review or try with warning'
    assert constrained['status']=='Tight' and constrained['terms']['physical_minimum_bytes'] is None


def test_macos_reclaimable_estimate_never_adds_overlapping_page_counts():
    from spl.hardware import available_memory
    from types import SimpleNamespace
    memory=SimpleNamespace(total=1000000,available=300000)
    text='Mach Virtual Memory Statistics: (page size of 1000 bytes)\nPages free: 100.\nPages inactive: 200.\nPages purgeable: 400.\n'
    view=available_memory(memory,'Darwin',text)
    assert view['available_bytes']==500000
    assert view['purgeable_bytes']==400000
    assert 'max' in view['availability_method']


def test_model_switch_waits_for_busy_then_unloads_idle_without_effect_retry(tmp_path):
    import time
    from threading import Event,RLock,Thread
    from spl.personal.local_ai import LocalAI
    ai=object.__new__(LocalAI);ai.request_lock=RLock();ai.stopping=Event()
    calls=[];release=Event()
    def load(value,**kw):
        calls.append(value['profile_id'])
        if not release.is_set():raise PythonFailure('model_busy',409,'Waiting')
        return {'profile_id':value['profile_id']}
    ai._load=load;out=[];waiting=Event()
    thread=Thread(target=lambda:out.append(ai.load({'profile_id':'new'},on_wait=waiting.set)))
    thread.start();assert waiting.wait(2);assert not out
    release.set();thread.join(2)
    assert not thread.is_alive() and out==[{'profile_id':'new'}]


def test_balanced_preserves_available_memory_after_one_os_reserve():
    from spl.personal.resource_defaults import presets,GIB
    sample={'hardware':{'physical_memory_bytes':32*GIB,'logical_cpus':8},'readings':{'available_memory':{'value':6*GIB}}}
    limits=presets(sample,cores=8,selected=[5*GIB])['balanced']
    assert 5*GIB<=limits['memory_cap_bytes']<=6*GIB
    assert limits['memory_cap_bytes']+limits['os_reserve_bytes']<=32*GIB


def test_macos_host_inventory_includes_purgeable_without_double_count(monkeypatch,tmp_path):
    from spl.daemon import host_telemetry
    monkeypatch.setattr(host_telemetry.platform,'system',lambda:'Darwin')
    def command(args):
        if args[-1]=='hw.memsize':return str(4<<30)
        if args==['/usr/bin/vm_stat']:return 'Mach Virtual Memory Statistics: (page size of 16384 bytes)\nPages free: 500.\nPages inactive: 10000.\nPages purgeable: 20000.\n'
        return None
    monkeypatch.setattr(host_telemetry,'command',command)
    reading=host_telemetry.inventory(tmp_path)['readings']['available_memory']
    assert reading['value']==20500*16384
    assert reading['source']=='vm_stat.free+max(inactive,purgeable)'


@pytest.mark.parametrize('purgeable,expected',[(100,350000),(400,550000)])
def test_macos_available_memory_restores_speculative_once_in_both_readers(monkeypatch,tmp_path,purgeable,expected):
    from spl.daemon import host_telemetry
    from spl.hardware import available_memory
    from types import SimpleNamespace
    raw=f'Mach Virtual Memory Statistics: (page size of 1000 bytes)\nPages free: 100.\nPages inactive: 200.\nPages speculative: 50.\nPages purgeable: {purgeable}.\n'
    monkeypatch.setattr(host_telemetry.platform,'system',lambda:'Darwin')
    monkeypatch.setattr(host_telemetry,'command',lambda args:'1000000' if args[-1]=='hw.memsize' else raw if args==['/usr/bin/vm_stat'] else None)
    reading=host_telemetry.inventory(tmp_path)['readings']['available_memory']
    assert reading['value']==expected and reading['source']=='vm_stat.free+speculative+max(inactive,purgeable)'
    memory=SimpleNamespace(total=1000000,available=350000)
    assert available_memory(memory,'Darwin',raw)['available_bytes']==expected


@pytest.mark.parametrize('explicit',[True,False])
def test_verified_import_setup_hydrates_only_explicit_projector_manifest(tmp_path,explicit):
    import hashlib
    from threading import Event,RLock
    from types import SimpleNamespace
    from spl.personal.local_ai import LocalAI
    def artifact(name,raw):
        path=tmp_path/name;path.write_bytes(raw)
        return {'name':name,'sha256':hashlib.sha256(raw).hexdigest(),'bytes':len(raw),'format':'gguf'},path
    weights,weight_path=artifact('weights.gguf',b'verified weights')
    projector,projector_path=artifact('projector.gguf',b'verified projector')
    runtime,runtime_path=artifact('runtime.bin',b'verified runtime')
    ai=object.__new__(LocalAI);ai.cache=tmp_path;ai.lock=RLock();ai.cancel_download=Event();ai.model_owner=None
    ai.snapshot={'runtime':{**runtime,'built':True,'binary':str(runtime_path)}}
    ai.service=SimpleNamespace(host=SimpleNamespace(policy=lambda:{'limits':{'model_storage_quota_bytes':100000,'disk_reserve_bytes':0}}))
    paths={str(weight_path.name):weight_path,str(projector_path.name):projector_path,str(runtime_path.name):runtime_path}
    ai._artifact=lambda file:paths[file['name']];ai.storage_bytes=lambda:0
    state={};ai._state=lambda **changes:state.update(changes)
    profile={'id':'new-import','origin':'imported','files':[projector,weights] if explicit else [weights],
             'components':[dict(weights,role='weights'),dict(projector,role='projector')] if explicit else [dict(weights,role='weights')],
             'projector':dict(projector,path=str(projector_path)),'projector_sha256':projector['sha256']}
    ai._download(profile)
    assert state['state']=='ready' and state['hash_verified'] and state['model_path']==str(weight_path)
    if explicit:assert state['task_components']=={'weights':str(weight_path),'projector':str(projector_path)}
    else:assert 'task_components' not in state
    # Repeating ordinary setup retains the explicit role binding; a restart
    # can consume the same persisted manifest without inferring legacy records.
    ai._download(profile)
    assert state['model_path']==str(weight_path)
    assert state.get('task_components',{}).get('projector')==(str(projector_path) if explicit else None)
