"""Vision suggestions bind exact installed weights and never guess compatibility."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from spl.personal.local_python.service import PythonFailure
from spl.personal.model_blobs import ModelBlobs
from spl.personal.model_vision import source_hint
from .test_local_python import python_service
from .test_model_import_discovery import Hub, COMMIT, file
from .test_model_import_projector import finish
from .test_stage2_b7_imports import imports, gguf, start


def base_and_pair(imports, tmp_path):
    manager = imports
    base = finish(manager, manager.preview({'path': str(gguf(tmp_path / 'base.gguf'))}))
    manager.owner.models[base['profile']['id']].update(state='ready', hash_verified=True)
    manager.owner.service.blobs = ModelBlobs(manager.owner.service)
    pair = finish(manager, manager.preview({'existing_profile_id': base['profile']['id'],
        'projector_path': str(gguf(tmp_path / 'vision.gguf', arch='clip'))}))
    manager.owner.models[pair['profile']['id']].update(state='ready', hash_verified=True)
    return base, pair


def test_cached_sibling_is_discovered_without_network_and_reuses_both_roles(imports, tmp_path, monkeypatch):
    base, pair = base_and_pair(imports, tmp_path)
    def forbidden(*args, **kwargs):
        pytest.fail('Local component discovery reached the network')
    monkeypatch.setattr(imports.owner, 'artifact_transport_factory', forbidden)
    before = deepcopy(imports.jobs[base['id']]['profile'])
    found = imports.discover_vision({'existing_profile_id': base['profile']['id']})
    recommendation, = found['recommendations']
    assert found['selected_recommendation_id'] == recommendation['id']
    assert recommendation['sibling_profile_id'] == pair['profile']['id']
    assert recommendation['available_profile_id'] == pair['profile']['id']
    assert recommendation['compatibility'] == 'runtime_verification_required'
    assert recommendation['provenance_status'] == 'exact_weight_pair'
    assert recommendation['new_bytes'] == 0 and recommendation['reused_bytes'] > 0
    review = imports.preview(recommendation['preview_input'])
    assert review['total_bytes'] == 0
    assert review['reused_bytes'] == sum(c['bytes'] for c in pair['profile']['components'])
    assert review['vision_recommendation']['known_pair'] is True
    created = finish(imports, review)
    assert [c['role'] for c in created['profile']['components']] == ['weights', 'projector']
    assert all('import_id' not in c for c in created['profile']['components'])
    assert imports.jobs[base['id']]['profile'] == before
    assert all(Path(imports.owner._artifact(c)).is_file() for c in created['profile']['components'])


def test_equal_title_and_architecture_without_weight_identity_is_not_a_pair(imports, tmp_path):
    base, pair = base_and_pair(imports, tmp_path)
    unrelated = deepcopy(pair['profile'])
    unrelated['components'][0]['sha256'] = 'f' * 64
    unrelated['files'][0]['sha256'] = 'f' * 64
    imports._save(imports.jobs[pair['id']], profile=unrelated)
    found = imports.discover_vision({'existing_profile_id': base['profile']['id']})
    assert found['recommendations'] == [] and found['selected_recommendation_id'] is None


@pytest.mark.parametrize('change', ['base_revision', 'projector_revision', 'projector_file', 'record', 'invalid_record'])
def test_changed_recommendation_needs_new_review(imports, tmp_path, change):
    base, pair = base_and_pair(imports, tmp_path)
    recommendation = imports.discover_vision({'existing_profile_id': base['profile']['id']})['recommendations'][0]
    if change in {'base_revision', 'projector_revision'}:
        job = base if change == 'base_revision' else pair
        profile = deepcopy(job['profile']); profile['revision'] = 'changed'
        imports._save(imports.jobs[job['id']], profile=profile)
    elif change == 'projector_file':
        component = pair['profile']['components'][1]
        target = imports.owner._artifact(component)
        replacement = gguf(tmp_path / 'replacement.gguf', arch='clip'); replacement.replace(target)
    else:
        path = imports.root / 'vision-recommendations' / (recommendation['id'] + '.json')
        if change == 'invalid_record':
            path.write_text('{invalid saved recommendation data')
        else:
            saved = json.loads(path.read_text()); saved['license'] = 'changed'; path.write_text(json.dumps(saved))
    with pytest.raises(PythonFailure) as caught:
        imports.preview(recommendation['preview_input'])
    assert caught.value.code in {'import_source_changed', 'vision_recommendation_changed'}
    assert len(imports.jobs) == 2


def test_repository_candidates_pin_sha_license_and_keep_runtime_unknown(imports, tmp_path, monkeypatch):
    base = finish(imports, imports.preview({'path': str(gguf(tmp_path / 'base.gguf'))}))
    p = base['profile']; imports.owner.models[p['id']].update(state='ready', hash_verified=True)
    weight = p['files'][0]
    hub = Hub(info={'sha': COMMIT, 'cardData': {'license': 'apache-2.0'}}, pages=[[
        file('model.gguf', size=weight['bytes'], sha=weight['sha256']),
        file('mmproj-a.gguf', size=600, sha='e' * 64), file('mmproj-b.gguf', size=700, sha='f' * 64)]])
    monkeypatch.setattr(imports.owner, 'artifact_transport_factory', hub)
    found = imports.discover_vision({'existing_profile_id': p['id'], 'source': 'owner/model'})
    assert len(found['recommendations']) == 2 and found['selected_recommendation_id'] is None
    assert len(hub.urls) == 2 and all('/resolve/' not in url for url in hub.urls)
    for recommendation in found['recommendations']:
        assert recommendation['license'] == 'apache-2.0'
        assert recommendation['provenance_status'] == 'pinned_repository'
        assert recommendation['compatibility'] == 'runtime_verification_required'
        review = imports.preview(recommendation['preview_input'])
        selected = review['files'][1]
        assert selected['revision'] == COMMIT and selected['role'] == 'projector'
        assert review['metadata']['architecture'] == p['metadata']['architecture']
        assert review['vision_recommendation']['known_pair'] is False
        assert selected['metadata'] is None and review['total_bytes'] == selected['bytes']
        assert review['component_licenses'] == {'weights': 'Not provided', 'projector': 'apache-2.0'}
        assert 'Weights: Not provided' in review['license'] and 'Vision: apache-2.0' in review['license']


def test_wrong_repository_cannot_create_a_suggested_pair(imports, tmp_path, monkeypatch):
    base = finish(imports, imports.preview({'path': str(gguf(tmp_path / 'base.gguf'))}))
    imports.owner.models[base['profile']['id']].update(state='ready', hash_verified=True)
    hub = Hub(pages=[[file('mmproj.gguf')]])
    monkeypatch.setattr(imports.owner, 'artifact_transport_factory', hub)
    with pytest.raises(PythonFailure) as caught:
        imports.discover_vision({'existing_profile_id': base['profile']['id'], 'source': 'owner/model'})
    assert caught.value.code == 'vision_repository_mismatch'
    assert not (imports.root / 'vision-recommendations').exists()


def test_source_hint_uses_pinned_provenance_not_title_or_ancestry():
    assert source_hint({'title': 'owner/model', 'lineage': [{'name': 'owner/model'}]}) is None
    assert source_hint({'source_identity': {'repo': 'owner/model', 'revision': 'main'}}) is None
    expected = {'source': 'owner/model', 'revision': COMMIT}
    assert source_hint({'source_identity': {'repo': 'owner/model', 'revision': COMMIT}}) == expected
    assert source_hint({'files': [{'sources': ['https://huggingface.co/owner/model/resolve/' + COMMIT + '/model.gguf']}]}) == expected


def test_ambiguous_exact_pairs_require_explicit_choice(imports, tmp_path):
    base, pair = base_and_pair(imports, tmp_path)
    another = gguf(tmp_path / 'another.gguf', arch='clip')
    another.write_bytes(another.read_bytes() + b'changed')
    second = finish(imports, imports.preview({'existing_profile_id': base['profile']['id'], 'projector_path': str(another)}))
    imports.owner.models[second['profile']['id']].update(state='ready', hash_verified=True)
    found = imports.discover_vision({'existing_profile_id': base['profile']['id']})
    assert len(found['recommendations']) == 2 and found['selected_recommendation_id'] is None


def test_uninstalled_catalog_exact_pair_recommends_immutable_component_without_network(imports, tmp_path, monkeypatch):
    base, pair = base_and_pair(imports, tmp_path)
    catalog = deepcopy(pair['profile'])
    catalog.update(id='catalog-vision-fixture', origin='catalog', engine={'id': 'llama.cpp'}, title='Catalog image model')
    for component, manifest in zip(catalog['components'], catalog['files']):
        component.pop('import_id', None); manifest.pop('import_id', None)
    url = 'https://huggingface.co/owner/model/resolve/' + COMMIT + '/mmproj.gguf'
    catalog['components'][1]['sources'] = [url]; catalog['files'][1]['sources'] = [url]
    snapshot = deepcopy(imports.owner.snapshot); snapshot['profiles'].append(catalog)
    monkeypatch.setattr(imports.owner, 'snapshot', snapshot)
    cached, = imports.discover_vision({'existing_profile_id': base['profile']['id']})['recommendations']
    assert cached['available_profile_id'] == pair['profile']['id'] and cached['new_bytes'] == 0
    imports._save(imports.jobs[pair['id']], state='deleted', profile={**pair['profile'], 'deleted': True})
    found = imports.discover_vision({'existing_profile_id': base['profile']['id']})
    recommendation, = found['recommendations']
    assert recommendation['sibling_profile_id'] == catalog['id']
    assert recommendation['available_profile_id'] is None
    assert recommendation['new_bytes'] == catalog['components'][1]['bytes']
    review = imports.preview(recommendation['preview_input'])
    assert review['files'][1]['source'] == url and review['files'][1]['revision'] == COMMIT
    assert review['files'][1]['metadata'] is None


def test_discovery_does_not_promote_another_engine_or_optional_uninstalled_component(imports, tmp_path, monkeypatch):
    base, pair = base_and_pair(imports, tmp_path)
    profile = deepcopy(pair['profile']); profile['engine'] = {'id': 'other-engine'}
    imports._save(imports.jobs[pair['id']], profile=profile)
    assert imports.discover_vision({'existing_profile_id': base['profile']['id']})['recommendations'] == []
    profile['engine'] = {'id': 'llama.cpp'}; profile['components'][1]['optional'] = True
    imports._save(imports.jobs[pair['id']], profile=profile)
    imports.owner.models[profile['id']]['task_components'].pop('projector')
    assert imports.discover_vision({'existing_profile_id': base['profile']['id']})['recommendations'] == []


def test_recommendation_accept_rechecks_projector_source_after_preview(imports, tmp_path):
    base, pair = base_and_pair(imports, tmp_path)
    recommendation, = imports.discover_vision({'existing_profile_id': base['profile']['id']})['recommendations']
    review = imports.preview(recommendation['preview_input'])
    profile = deepcopy(pair['profile']); profile['revision'] = 'changed'
    imports._save(imports.jobs[pair['id']], profile=profile)
    with pytest.raises(PythonFailure) as caught:
        start(imports, review)
    assert caught.value.code == 'import_source_changed' and len(imports.jobs) == 2


def cached_runtime(imports, monkeypatch):
    snapshot = deepcopy(imports.owner.snapshot)
    snapshot['runtime'].update(bytes=128, sha256='d' * 64)
    snapshot['runtime'].pop('artifacts', None)
    monkeypatch.setattr(imports.owner, 'snapshot', snapshot)
    path = imports.owner._artifact(snapshot['runtime']); path.write_bytes(b'x' * 128)
    return path


def test_all_cached_recommendation_does_not_charge_existing_runtime_or_expand_quota(imports, tmp_path, monkeypatch):
    base, pair = base_and_pair(imports, tmp_path)
    cached_runtime(imports, monkeypatch)
    recommendation, = imports.discover_vision({'existing_profile_id': base['profile']['id']})['recommendations']
    review = imports.preview(recommendation['preview_input'])
    policy = deepcopy(imports.owner.service.host.policy())
    monkeypatch.setattr(imports.owner, 'storage_bytes', lambda: policy['limits']['model_storage_quota_bytes'] + 1)
    assert imports._runtime_staging_bytes(review) == 0
    created = finish(imports, review)
    assert created['state'] == 'ready'
    assert imports.owner.service.host.policy() == policy


@pytest.mark.parametrize('runtime_state', ['absent', 'incomplete', 'symlink'])
def test_cached_recommendation_reserves_missing_runtime_without_expanding_quota(imports, tmp_path, monkeypatch, runtime_state):
    base, pair = base_and_pair(imports, tmp_path)
    path = cached_runtime(imports, monkeypatch)
    if runtime_state == 'absent':
        path.unlink()
    elif runtime_state == 'incomplete':
        path.write_bytes(b'x')
    else:
        source = tmp_path / 'runtime-source'; source.write_bytes(b'x' * 128)
        path.unlink(); path.symlink_to(source)
    recommendation, = imports.discover_vision({'existing_profile_id': base['profile']['id']})['recommendations']
    review = imports.preview(recommendation['preview_input'])
    policy = deepcopy(imports.owner.service.host.policy())
    monkeypatch.setattr(imports.owner, 'storage_bytes', lambda: policy['limits']['model_storage_quota_bytes'] + 1)
    assert imports._runtime_staging_bytes(review) == 512
    with pytest.raises(PythonFailure) as caught:
        start(imports, review)
    assert caught.value.code == 'model_storage_limit' and imports.owner.service.host.policy() == policy


def test_all_cached_recommendation_still_preserves_actual_disk_reserve(imports, tmp_path, monkeypatch):
    base, pair = base_and_pair(imports, tmp_path)
    cached_runtime(imports, monkeypatch)
    recommendation, = imports.discover_vision({'existing_profile_id': base['profile']['id']})['recommendations']
    review = imports.preview(recommendation['preview_input'])
    reserve = imports.owner.service.host.policy()['limits']['disk_reserve_bytes']
    monkeypatch.setattr('spl.personal.model_imports.shutil.disk_usage', lambda _: SimpleNamespace(free=reserve - 1))
    with pytest.raises(PythonFailure) as caught:
        start(imports, review)
    assert caught.value.code == 'model_storage_limit' and caught.value.details['storage']['disk_exceeded'] is True
