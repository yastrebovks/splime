"""Local library membership precedes search pagination and never means Ready."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import json
import pytest

from spl.personal.model_inventory import project, display_name
from spl.personal.task_catalog import compatible_profile
from spl.personal.local_python.service import PythonFailure
from spl.personal.validation import new_id
from .test_local_python import python_service
from .test_local_control import local, login


def profile(entity, components=None, **changes):
    components = components if components is not None else [{'role': 'weights', 'name': 'weights.gguf',
        'format': 'gguf', 'bytes': 16, 'sha256': entity.zfill(64), 'sources': []}]
    return compatible_profile({'id': entity, 'title': entity, 'tasks': {'chat': {}},
        'revision': 'revision-' + entity, 'components': components, 'state': 'not_downloaded',
        'ready_tasks': [], 'license': 'MIT', 'languages': [], 'quantization': 'Unknown', **changes})


def snapshot(service, monkeypatch, tmp_path, profiles):
    root = service.local_ai
    monkeypatch.setattr(root, '_artifact', lambda c: tmp_path / ('import-' + c['import_id'] + '-' + c['name'] if c.get('import_id') else c['sha256']))
    monkeypatch.setattr(root, 'catalog', lambda **kwargs: {'digest': root.digest, 'profiles': deepcopy(profiles)})
    monkeypatch.setattr(root, 'all_profiles', lambda **kwargs: deepcopy(profiles))
    return root


def save(root, component, count=None):
    root._artifact(component).write_bytes(b'x' * (component['bytes'] if count is None else count))


def test_my_membership_precedes_limit_and_all_pages_have_exact_counts(python_service, monkeypatch, tmp_path):
    service = python_service.service
    profiles = [profile('model-%03d' % n) for n in range(215)]
    profiles[-1]['title'] = 'Zirconium model-214'
    root = snapshot(service, monkeypatch, tmp_path, profiles)
    for p in profiles[105:]:
        save(root, p['components'][0])
    legacy = service.search.catalog({})
    assert legacy['scope'] == 'all' and len(legacy['profiles']) == 100 and legacy['total'] == 215
    first = service.search.catalog({'scope': 'my', 'limit': '100'})
    second = service.search.catalog({'scope': 'my', 'limit': '100', 'offset': '100'})
    assert first['total'] == first['local_total'] == first['unfiltered_total'] == 110
    assert first['has_more'] and not second['has_more'] and len(second['profiles']) == 10
    ids = [p['id'] for p in first['profiles'] + second['profiles']]
    assert ids == [p['id'] for p in profiles[105:]] and len(set(ids)) == 110
    exact = service.search.catalog({'scope': 'my', 'q': 'zirconium'})
    assert exact['total'] == 1 and exact['profiles'][0]['id'] == 'model-214'
    assert exact['local_total'] == 110 and exact['unfiltered_total'] == 110
    assert exact['facet_counts']['task']=={'chat':1}
    selected=service.search.catalog({'scope':'my','limit':'24','q':'zirconium','model':'model-210'})
    assert [p['id'] for p in selected['profiles']]==['model-214']
    assert selected['selected_profile']['id']=='model-210' and selected['selected_profile']['revision']=='revision-model-210'


def test_one_shared_encoder_does_not_install_catalog_and_disk_bytes_are_unique(python_service, monkeypatch, tmp_path):
    service = python_service.service
    shared = {'role': 'encoder', 'name': 'encoder.gguf', 'format': 'gguf', 'bytes': 8, 'sha256': 'e' * 64}
    profiles = [profile('model-' + str(n)) for n in range(4)]
    for p in profiles:
        p['components'].append(deepcopy(shared))
    root = snapshot(service, monkeypatch, tmp_path, profiles)
    save(root, shared)
    assert service.search.catalog({'scope': 'my'})['total'] == 0
    for p in profiles[:2]: save(root, p['components'][0])
    result = service.search.catalog({'scope': 'my'})
    assert result['total'] == 2 and result['local_saved_bytes'] == 40
    assert [p['library']['saved_bytes'] for p in result['profiles']] == [24, 24]
    assert all(p['library']['files_status'] == 'complete' and p['readiness']['state'] == 'setup_needed' for p in result['profiles'])
    # Losing one profile's private weights cannot affect the shared encoder.
    root._artifact(profiles[0]['components'][0]).unlink()
    assert service.search.catalog({'scope': 'my'})['total'] == 1
    assert root._artifact(shared).is_file()


def test_import_origin_is_member_but_missing_runtime_projector_and_checks_are_separate(python_service, monkeypatch, tmp_path):
    service = python_service.service
    weights = {'role': 'weights', 'name': 'weights.gguf', 'format': 'gguf', 'bytes': 16, 'sha256': 'a' * 64}
    projector = {'role': 'projector', 'name': 'projector.gguf', 'format': 'gguf', 'bytes': 8, 'sha256': 'b' * 64}
    p = profile('imported', [weights, projector], origin='imported', tasks={'vision.describe': {}}, state='needs_setup')
    root = snapshot(service, monkeypatch, tmp_path, [p])
    root.models[p['id']] = {'profile_id': p['id'], 'state': 'needs_setup', 'hash_verified': True}
    save(root, weights)
    row = service.search.catalog({'scope': 'my'})['profiles'][0]
    assert row['library']['member'] and row['library']['files_status'] == 'partial'
    assert row['library']['missing_bytes'] == 8
    assert row['library']['missing_components'][0]['role'] == 'projector'
    assert row['ready_tasks'] == [] and not row['readiness']['runtime_present']
    save(root, projector)
    row = service.search.catalog({'scope': 'my'})['profiles'][0]
    assert row['library']['files_status'] == 'complete' and row['readiness']['state'] == 'setup_needed'
    assert row['state'] == 'needs_setup' and row['ready_tasks'] == []


@pytest.mark.parametrize('state', ['copying', 'downloading', 'failed', 'cancelled'])
def test_saved_import_before_profile_is_not_lost_or_executable(python_service, monkeypatch, tmp_path, state):
    service = python_service.service
    root = snapshot(service, monkeypatch, tmp_path, [])
    entity = new_id()
    root.imports.jobs[entity] = {'id': entity, 'name': 'Reviewed local model', 'state': state,
        'profile': None, 'total_bytes': 16, 'completed_bytes': 4, 'error': 'Interrupted' if state == 'failed' else None,
        'review': {'task': 'chat', 'files': [{'kind': 'local_file', 'role': 'weights', 'filename': 'source.gguf', 'path': '/private/source.gguf', 'bytes': 16}]}}
    path = root._artifact({'import_id': entity, 'name': 'weights.gguf'})
    path.write_bytes(b'part')
    row = service.search.catalog({'scope': 'my'})['profiles'][0]
    assert row['id'] == 'import-' + entity and row['display_name'] == 'Reviewed local model'
    assert row['pending_import'] and row['revision'] is None and row['ready_tasks'] == []
    assert row['import_id'] == entity and row['import_job']['completed_bytes'] == 4
    assert row['library']['files_status'] == 'partial' and row['library']['saved_bytes'] == 4
    assert '/private/source.gguf' not in json.dumps(row['import_job'])
    assert row['readiness']['state'] == ('importing' if state in {'copying', 'downloading'} else 'failed' if state == 'failed' else 'file_missing')


def test_my_does_not_inherit_discover_restrictions_and_filters_are_explicit(python_service, monkeypatch, tmp_path):
    service = python_service.service
    p = profile('local-restricted', license={'name': 'Restricted', 'commercial': 'prohibited'}, fit={'status': "Won't fit"})
    root = snapshot(service, monkeypatch, tmp_path, [p])
    save(root, p['components'][0])
    service.experience.preferences({'commercial_only': True, 'hide_unfit': True})
    assert service.search.catalog({'scope': 'my'})['total'] == 1
    filtered = service.search.catalog({'scope': 'my', 'license': 'commercial'})
    assert filtered['total'] == 0 and filtered['unfiltered_total'] == filtered['local_total'] == 1
    assert service.search.catalog({'scope': 'my', 'task': 'asr.transcribe'})['total'] == 0


def test_downloaded_filter_uses_complete_required_files_before_paging_and_keeps_readiness_separate(python_service, monkeypatch, tmp_path):
    service = python_service.service
    cached = [profile('cached-%02d' % n, state='in_cache') for n in range(27)]
    cached[-1]['title'] = 'Zirconium cached model'
    ready = profile('ready-complete', state='ready', ready_tasks=['chat'])
    runtime_missing = profile('runtime-missing', state='ready', ready_tasks=['chat'])
    projector = {'role': 'projector', 'name': 'projector.gguf', 'format': 'gguf', 'bytes': 8, 'sha256': 'b' * 64}
    partial = profile('partial', state='in_cache')
    partial['components'].append(projector)
    changed = profile('changed', state='in_cache')
    missing = profile('missing', origin='imported', state='ready', ready_tasks=['chat'])
    unknown = profile('unknown', [{'role': 'weights', 'name': 'opaque.gguf', 'bytes': 16}], origin='imported')
    catalog_only = profile('catalog-only')
    profiles = [*cached, ready, runtime_missing, partial, changed, missing, unknown, catalog_only]
    root = snapshot(service, monkeypatch, tmp_path, profiles)
    for p in [*cached, ready, runtime_missing, partial]:
        save(root, p['components'][0])
    save(root, changed['components'][0], count=3)
    for p in [partial, changed]:
        root.models[p['id']] = {'state': 'in_cache'}
    root.models[runtime_missing['id']] = {'state': 'ready', 'runtime_path': str(tmp_path / 'absent-runtime')}
    monkeypatch.setattr(root, 'load', lambda *a, **k: pytest.fail('Availability filter loaded a runtime'))
    monkeypatch.setattr(root, 'artifact_transport_factory', lambda: pytest.fail('Availability filter used the network'))

    first = service.search.catalog({'scope': 'my', 'status': 'downloaded', 'limit': '24'})
    second = service.search.catalog({'scope': 'my', 'status': 'downloaded', 'limit': '24', 'offset': '24'})
    expected = {p['id'] for p in [*cached, ready, runtime_missing]}
    rows = first['profiles'] + second['profiles']
    assert {p['id'] for p in rows} == expected and len(rows) == 29
    assert first['total'] == second['total'] == 29 and first['has_more'] and not second['has_more']
    assert first['local_total'] == first['unfiltered_total'] == 33
    assert all(p['library']['files_status'] == 'complete' for p in rows)
    assert all(not p['ready_tasks'] and p['readiness']['state'] == 'setup_needed' for p in rows if p['id'] != ready['id'])
    ready_only = service.search.catalog({'scope': 'my', 'status': 'ready'})
    assert [p['id'] for p in ready_only['profiles']] == [ready['id']]
    searched = service.search.catalog({'scope': 'my', 'status': 'downloaded', 'q': 'zirconium'})
    assert [p['id'] for p in searched['profiles']] == ['cached-26']
    selected = service.search.catalog({'scope': 'my', 'status': 'downloaded', 'model': missing['id']})
    assert selected['selected_profile']['id'] == missing['id']
    assert selected['selected_profile']['library']['files_status'] == 'missing'
    assert missing['id'] not in {p['id'] for p in selected['profiles']}
    opaque = service.search.catalog({'scope': 'my', 'model': unknown['id']})['selected_profile']
    assert opaque['library']['files_status'] == 'unknown'
    assert opaque['components'][0]['shared_with'] == []


def test_file_relocation_never_claims_ready_and_unload_keeps_membership(python_service, monkeypatch, tmp_path):
    service = python_service.service
    p = profile('linked-model', state='ready', ready_tasks=['chat'])
    root = snapshot(service, monkeypatch, tmp_path, [p])
    runtime = tmp_path / 'runtime'; runtime.write_bytes(b'bin')
    root.models[p['id']] = {'profile_id': p['id'], 'state': 'ready', 'runtime_path': str(runtime)}
    save(root, p['components'][0])
    resident = SimpleNamespace(loaded={'profile_id': p['id'], 'placement': 'host'}, generations={}, close=lambda: None)
    monkeypatch.setattr(root, '_members', lambda: [resident])
    first = service.search.catalog({'scope': 'my'})['profiles'][0]
    assert first['residency']['loaded'] and first['readiness']['state'] == 'ready'
    resident.loaded = None
    unloaded = service.search.catalog({'scope': 'my'})['profiles'][0]
    assert not unloaded['residency']['loaded'] and unloaded['readiness']['state'] == 'ready'
    root._artifact(p['components'][0]).rename(tmp_path / 'moved-user-file')
    missing = service.search.catalog({'scope': 'my'})['profiles'][0]
    assert missing['library']['member'] and missing['readiness']['state'] == 'file_missing'
    assert missing['ready_tasks'] == [] and missing['readiness']['ready_tasks'] == []
    assert (tmp_path / 'moved-user-file').is_file()


@pytest.mark.parametrize('placement',['host','docker'])
def test_missing_host_runtime_is_setup_needed_without_rejecting_container_path(python_service,monkeypatch,tmp_path,placement):
    service=python_service.service;p=profile('runtime-model',state='ready',ready_tasks=['chat'])
    root=snapshot(service,monkeypatch,tmp_path,[p]);save(root,p['components'][0])
    root.models[p['id']]={'state':'ready','placement':placement,'runtime_path':str(tmp_path/'missing-runtime')}
    row=service.search.catalog({'scope':'my'})['profiles'][0]
    assert not row['readiness']['runtime_present'] and row['library']['files_status']=='complete'
    assert row['ready_tasks']==(['chat'] if placement=='docker' else [])
    assert row['readiness']['state']==('ready' if placement=='docker' else 'setup_needed')


def test_inventory_reads_only_known_metadata_and_files_not_weights_or_network(python_service, monkeypatch, tmp_path):
    service = python_service.service
    p = profile('offline-cached')
    root = snapshot(service, monkeypatch, tmp_path, [p])
    save(root, p['components'][0])
    weight = root._artifact(p['components'][0]); original = Path.open
    def guarded_open(path, *args, **kwargs):
        if path == weight: pytest.fail('Library opened weights')
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'open', guarded_open)
    monkeypatch.setattr(root, 'load', lambda *a, **k: pytest.fail('Library loaded a runtime'))
    monkeypatch.setattr(root, 'artifact_transport_factory', lambda: pytest.fail('Library used network'))
    for _ in range(2):
        result = service.search.catalog({'scope': 'my'})
        assert result['profiles'][0]['library']['files_status'] == 'complete'


def test_display_name_survives_restart_without_changing_identity_or_approvals(python_service, monkeypatch, tmp_path):
    service = python_service.service
    p = profile('named-model', state='ready', ready_tasks=['chat'])
    root = snapshot(service, monkeypatch, tmp_path, [p])
    save(root, p['components'][0]); before = deepcopy(p)
    display_name(service, p['id'], {'display_name': 'My local model'})
    # A new search/experience owner reads the same persistent presentation data.
    from spl.personal.experience import Experience
    from spl.personal.task_catalog import PersonalSearch
    service.experience = Experience(service)
    old = service.search; service.search = PersonalSearch(service); old.close()
    result = service.search.catalog({'scope': 'my', 'q': 'My local model'})
    row = result['profiles'][0]
    assert row['display_name'] == 'My local model' and row['title'] == before['title']
    assert row['id'] == before['id'] and row['revision'] == before['revision']
    assert row['components'] == before['components'] and root.all_profiles() == [before]
    assert service.search.catalog({'scope': 'my', 'q': 'named-model'})['total'] == 1
    with pytest.raises(PythonFailure): display_name(service, p['id'], {'display_name': ' '})
    with pytest.raises(PythonFailure): display_name(service, 'missing', {'display_name': 'Name'})


@pytest.mark.parametrize('query', [{'scope': 'other'}, {'limit': '101'}, {'offset': '-1'}, {'limit': 'bad'}])
def test_invalid_library_page_is_rejected_before_reading_models(python_service, monkeypatch, query):
    service = python_service.service
    monkeypatch.setattr(service.local_ai, 'catalog', lambda **kwargs: pytest.fail('Invalid pagination read models'))
    with pytest.raises(ValueError): service.search.catalog(query)


def repair_import(service, tmp_path):
    import hashlib
    root=service.local_ai;root.cache=tmp_path/'cache';root.cache.mkdir()
    entity=new_id();raw=b'GGUF'+b'original pinned model data'*2
    source=tmp_path/'relocated.gguf';source.write_bytes(raw)
    component={'role':'weights','name':'weights.gguf','format':'gguf','bytes':len(raw),
               'sha256':hashlib.sha256(raw).hexdigest(),'import_id':entity,'sources':[]}
    p=profile('import-'+entity,[component],origin='imported')
    manager=root.imports
    manager.jobs[entity]={'id':entity,'operation_id':new_id(),'state':'ready','name':'Imported model',
        'profile':p,'review':{'files':[{'kind':'local_file','filename':'original.gguf','path':'/old/original.gguf','bytes':len(raw),'role':'weights'}]},
        'total_bytes':len(raw),'completed_bytes':len(raw),'created_at':1}
    manager.profile_snapshot={p['id']:p}
    return root,manager,entity,p,source,raw


def test_repair_missing_import_exact_bytes_preserves_profile_and_source(python_service,tmp_path):
    root,manager,entity,p,source,raw=repair_import(python_service.service,tmp_path)
    before=deepcopy(p);command={'operation_id':new_id(),'component_name':'weights.gguf','path':str(source)}
    accepted=manager.repair(entity,command)
    assert accepted['id']==entity and accepted['repair']['operation_id']==command['operation_id']
    manager.thread.join(3);assert not manager.thread.is_alive()
    result=manager.get(entity);target=root._artifact(p['components'][0])
    assert result['state']=='ready' and result['repair']['state']=='succeeded'
    assert target.read_bytes()==raw and source.read_bytes()==raw
    result['profile'].pop('fit')
    assert result['profile']==before and root.models[p['id']]['state']=='needs_setup'
    assert not root.models[p['id']]['hash_verified']
    assert manager.repair(entity,command)['repair']['state']=='succeeded'
    with pytest.raises(PythonFailure) as conflict:
        manager.repair(entity,{**command,'path':str(tmp_path/'different.gguf')})
    assert conflict.value.code=='idempotency_conflict'


def test_repair_rejects_wrong_same_size_file_without_publishing_or_removing_source(python_service,tmp_path):
    root,manager,entity,p,source,raw=repair_import(python_service.service,tmp_path)
    source.write_bytes(b'Z'*len(raw));before=deepcopy(p)
    manager.repair(entity,{'operation_id':new_id(),'component_name':'weights.gguf','path':str(source)})
    manager.thread.join(3);assert not manager.thread.is_alive()
    result=manager.get(entity)
    assert result['state']=='failed' and result['error_code']=='import_repair_mismatch'
    assert not root._artifact(p['components'][0]).exists() and source.read_bytes()==b'Z'*len(raw)
    result['profile'].pop('fit')
    assert result['profile']==before
    source.write_bytes(raw)
    manager.retry(entity);manager.thread.join(3)
    assert manager.get(entity)['repair']['state']=='succeeded'
    assert manager.get(entity)['profile']['revision']==before['revision']


def test_repair_never_overwrites_existing_target_or_shared_component(python_service,tmp_path):
    root,manager,entity,p,source,raw=repair_import(python_service.service,tmp_path)
    directory=manager.managed(entity);directory.mkdir(parents=True)
    target=root._artifact(p['components'][0]);target.write_bytes(b'existing copy')
    command={'operation_id':new_id(),'component_name':'weights.gguf','path':str(source)}
    with pytest.raises(PythonFailure) as existing:manager.repair(entity,command)
    assert existing.value.code=='import_repair_target_exists' and target.read_bytes()==b'existing copy'
    p['components'][0].pop('import_id')
    with pytest.raises(PythonFailure) as shared:manager.repair(entity,command)
    assert shared.value.code=='import_repair_unavailable' and source.read_bytes()==raw


def test_persistent_import_profiles_are_visible_after_manager_restart_offline(python_service,monkeypatch,tmp_path):
    service=python_service.service
    root,manager,entity,p,source,raw=repair_import(service,tmp_path)
    directory=manager.managed(entity);directory.mkdir(parents=True)
    root._artifact(p['components'][0]).write_bytes(raw)
    manager._save(manager.jobs[entity]);manager.close()
    from spl.personal.model_imports import ModelImports
    root.imports=ModelImports(root)
    # Keep the bundled catalog out of this narrow test; the saved import comes
    # from the authoritative on-disk ModelImports snapshot after reconstruction.
    monkeypatch.setattr(root,'catalog',lambda **kwargs:{'digest':root.digest,'profiles':[]})
    monkeypatch.setattr(root,'artifact_transport_factory',lambda:pytest.fail('Restart used network'))
    row=service.search.catalog({'scope':'my'})['profiles'][0]
    assert row['id']==p['id'] and row['revision']==p['revision'] and not row.get('pending_import')
    assert row['library']['files_status']=='complete' and row['readiness']['state']=='setup_needed'


def test_setup_reuses_exact_valid_consents_without_reissuing_or_replaying(python_service,monkeypatch):
    service=python_service.service;setup=service.task_setup;root=service.local_ai
    p=deepcopy(root.profile('qwen3.5-4b'));p['license_details']['commercial']='conditional'
    import spl.personal.task_setup as setup_module
    starts=[]
    class Worker:
        def __init__(self,**kwargs):self.kwargs=kwargs
        def start(self):starts.append(self.kwargs)
        def is_alive(self):return False
        def join(self,*args):pass
    monkeypatch.setattr(setup_module,'Thread',Worker)
    value={'operation_id':new_id(),'placement':'host','accelerator':'cpu','scope':'profile:'+p['id'],
           'catalog_digest':root.digest,'confirmations':['host_not_isolated','license_restricted']}
    accepted=setup.start(p,value);decision=accepted['placement_id']
    setup._state(state='ready',end_confirmed=True,hold={})
    count=len(service.placements.list())
    plan=setup.plan(p)
    assert plan['reusable_consent']['id']==decision
    assert set(plan['reusable_confirmations'])=={'host_not_isolated','license_restricted'}
    second={**value,'operation_id':new_id(),'confirmations':[]}
    repeated=setup.start(p,second)
    assert repeated['placement_id']==decision and len(service.placements.list())==count and len(starts)==2
    assert setup.start(p,second)['placement_id']==decision and len(starts)==2
    setup._state(state='ready',end_confirmed=True,hold={})
    changed=deepcopy(p);changed['revision']='new-weights-revision'
    assert setup.plan(changed)['reusable_confirmations']==['host_not_isolated']
    with pytest.raises(PythonFailure) as license_changed:
        setup.start(changed,{**second,'operation_id':new_id()})
    assert license_changed.value.code=='license_ack_required'
    changed_engine=deepcopy(p);changed_engine['engine']['min_release']='next-runtime'
    assert setup.plan(changed_engine)['reusable_consent'] is None
    assert setup.plan(changed_engine)['placement_requires_review']


def test_setup_does_not_carry_consents_to_changed_scope_or_placement(python_service,monkeypatch):
    service=python_service.service;setup=service.task_setup;root=service.local_ai
    p=root.profile('qwen3.5-4b')
    decision=service.placements.choose(p['engine']['id'],{'placement':'host','risk_tier':p['risk']['engine_tier'],
        'confirmations':['host_not_isolated'],'engine_version':p['engine']['min_release'],'scope':'profile:'+p['id'],'accelerator':'cpu'})
    assert setup.plan(p)['reusable_confirmations']==['host_not_isolated']
    with pytest.raises(PythonFailure) as new_scope:
        setup.start(p,{'operation_id':new_id(),'placement':'host','accelerator':'cpu','scope':'engine','confirmations':[],'catalog_digest':root.digest})
    assert new_scope.value.code=='placement_consent_required'
    service.placements.revoke(decision['id'])
    assert setup.plan(p)['reusable_consent'] is None


@pytest.mark.asyncio
async def test_inventory_name_and_repair_http_use_existing_authenticated_boundary(local,monkeypatch,tmp_path):
    import asyncio
    service,auth,_,app=local;root,manager,entity,p,source,raw=repair_import(service,tmp_path)
    monkeypatch.setattr(root,'catalog',lambda **kwargs:{'digest':root.digest,'profiles':[{**p,'state':root.models.get(p['id'],{}).get('state','needs_setup')}]})
    client,headers=await login(app,auth)
    url='/personal/v1/local-ai/models/'+p['id']+'/display-name'
    denied=await app.test_client().post(url,headers={'Host':headers['Host'],'Origin':headers['Origin']},json={'display_name':'Private label'})
    assert denied.status_code in {401,403}
    renamed=await client.post(url,headers=headers,json={'display_name':'My precise variant'})
    assert renamed.status_code==200 and (await renamed.get_json())['data']['profile_id']==p['id']
    response=await client.get('/personal/v1/local-ai/catalog?scope=my&limit=24&offset=0',headers=headers)
    result=(await response.get_json())['data']
    assert response.status_code==200 and result['total']==1 and result['profiles'][0]['display_name']=='My precise variant'
    command={'operation_id':new_id(),'component_name':'weights.gguf','path':str(source)}
    repaired=await client.post('/personal/v1/local-ai/imports/'+entity+'/repair',headers=headers,json=command)
    assert repaired.status_code==200 and (await repaired.get_json())['data']['repair']['operation_id']==command['operation_id']
    await asyncio.to_thread(manager.thread.join,3)
    assert manager.get(entity)['repair']['state']=='succeeded' and source.read_bytes()==raw
