"""Bundled optional projector discovery preserves exact contracts and cache proof."""
from copy import deepcopy
import hashlib
from pathlib import Path

import pytest

from spl.personal.local_python.service import PythonFailure
from spl.personal.model_blobs import ModelBlobs
from .test_local_python import python_service
from .test_model_import_discovery import COMMIT
from .test_model_import_projector import finish
from .test_model_vision_discovery import cached_runtime
from .test_stage2_b7_imports import imports, gguf, start


def optional_catalog(imports, tmp_path, monkeypatch, *, verified=True, bound=False):
    owner = imports.owner
    weights = gguf(tmp_path / 'catalog-weights.gguf').read_bytes()
    projector = gguf(tmp_path / 'catalog-projector.gguf', arch='clip').read_bytes()
    component = {'name': 'catalog-weights.gguf', 'format': 'gguf', 'role': 'weights',
                 'bytes': len(weights), 'sha256': hashlib.sha256(weights).hexdigest(), 'sources': []}
    optional = {'name': 'mmproj-F16.gguf', 'format': 'gguf', 'role': 'projector', 'optional': True,
                'bytes': len(projector), 'sha256': hashlib.sha256(projector).hexdigest(), 'revision': COMMIT,
                'sources': ['https://huggingface.co/owner/model/resolve/' + COMMIT + '/mmproj-F16.gguf']}
    profile = deepcopy(owner.snapshot['profiles'][0])
    profile.update(id='catalog-optional-vision', title='Bundled image model', revision=COMMIT,
                   components=[component, optional], files=[{k: v for k, v in component.items() if k != 'role'}],
                   bytes=len(weights), kind='chat', engine={'id': 'llama.cpp', 'min_release': 'b12722'},
                   tasks={'chat': {}, 'vision.describe': {}}, modalities={'input': ['text', 'image'], 'output': ['text']})
    profile['license'] = {'name': 'Apache-2.0', 'url': 'https://www.apache.org/licenses/LICENSE-2.0', 'commercial': 'allowed'}
    snapshot = deepcopy(owner.snapshot); snapshot['profiles'].append(profile)
    monkeypatch.setattr(owner, 'snapshot', snapshot)
    alias = owner._artifact_alias(component); alias.write_bytes(weights)
    owner.models[profile['id']] = {'profile_id': profile['id'], 'state': 'ready', 'hash_verified': True,
                                  'model_path': str(alias), 'model_paths': [str(alias)], 'task_components': {'weights': str(alias)}}
    owner.service.blobs = ModelBlobs(owner.service)
    blob = owner.cache / 'models' / 'blobs' / optional['sha256']; blob.write_bytes(projector)
    if verified:
        stamp = blob.stat()
        owner._verified_artifacts = {str(blob): (stamp.st_dev, stamp.st_ino, stamp.st_size, stamp.st_mtime_ns)}
    if bound:
        owner.models[profile['id']]['task_components']['projector'] = str(blob)
    def forbidden(*args, **kwargs):
        pytest.fail('Local recommendation performed a network request or whole-file worker verification')
    monkeypatch.setattr(owner, 'artifact_transport_factory', forbidden)
    monkeypatch.setattr(owner, '_verify', forbidden)
    monkeypatch.setattr(owner.service.task_setup, '_verify', forbidden)
    return profile, optional, blob


def recommendation(imports, profile):
    result = imports.discover_vision({'existing_profile_id': profile['id']})
    candidate, = result['recommendations']
    assert result['selected_recommendation_id'] == candidate['id']
    assert candidate['provenance_status'] == 'exact_weight_pair'
    assert candidate['compatibility'] == 'runtime_verification_required'
    return candidate


def test_self_optional_is_reviewed_from_verified_cache_without_binding_old_base(imports, tmp_path, monkeypatch):
    profile, component, blob = optional_catalog(imports, tmp_path, monkeypatch)
    cached_runtime(imports, monkeypatch)
    before_profile = deepcopy(profile); before_models = deepcopy(imports.owner.models[profile['id']])
    policy = deepcopy(imports.owner.service.host.policy())
    monkeypatch.setattr(imports.owner, 'storage_bytes', lambda: policy['limits']['model_storage_quota_bytes'] + 1)
    candidate = recommendation(imports, profile)
    assert candidate['available_profile_id'] is None and candidate['sibling_profile_id'] == profile['id']
    assert candidate['license'] == 'Apache-2.0' and candidate['license_details'] == profile['license']
    # Automatic discovery reads metadata only; explicit review can reuse a
    # prior normal setup proof without rereading the complete model file.
    review = imports.preview(candidate['preview_input'])
    assert review['total_bytes'] == 0
    assert review['reused_bytes'] == sum(c['bytes'] for c in profile['components'])
    assert review['files'][1]['path'] == str(blob)
    assert review['files'][1]['cache_verification']['basis'] == 'setup_signature'
    assert review['license'] == 'Apache-2.0'
    assert review['component_licenses'] == {'weights': 'Apache-2.0', 'projector': 'Apache-2.0'}
    assert review['vision_recommendation']['license_details'] == profile['license']
    assert imports._runtime_staging_bytes(review) == 0
    created = finish(imports, review)
    assert created['profile']['id'] != profile['id']
    assert [c['role'] for c in created['profile']['components']] == ['weights', 'projector']
    assert created['profile']['components'][1]['sha256'] == component['sha256']
    assert not (imports.managed(created['id']) / 'mmproj-F16.gguf').exists()
    assert imports.owner.snapshot['profiles'][-1] == before_profile
    assert imports.owner.models[profile['id']] == before_models
    assert imports.owner.service.host.policy() == policy


def test_raw_cas_is_an_explicit_candidate_verified_by_import_worker_without_copy(imports, tmp_path, monkeypatch):
    profile, component, blob = optional_catalog(imports, tmp_path, monkeypatch, verified=False)
    cached_runtime(imports, monkeypatch)
    before = deepcopy(imports.owner.models[profile['id']])
    policy = deepcopy(imports.owner.service.host.policy())
    monkeypatch.setattr(imports.owner, 'storage_bytes', lambda: policy['limits']['model_storage_quota_bytes'] + 1)
    candidate = recommendation(imports, profile)
    assert candidate['available_profile_id'] is None
    assert candidate['new_bytes'] == candidate['reused_bytes'] == 0
    assert candidate['cached_candidate_bytes'] == component['bytes'] and candidate['requires_verification'] is True
    review = imports.preview(candidate['preview_input'])
    assert review['total_bytes'] == 0 and review['cached_candidate_bytes'] == component['bytes']
    assert review['reused_bytes'] == profile['files'][0]['bytes']
    assert review['files'][1]['kind'] == 'cached_component' and review['files'][1]['requires_verification'] is True
    assert 'cache_verification' not in review['files'][1]
    observations = []
    from spl.personal.native_artifacts import NativeArtifacts
    normal_verify = NativeArtifacts._verify
    def verify(worker, file, path):
        observations.append((str(path), file['sha256']))
        return normal_verify(worker, file, path)
    monkeypatch.setattr(NativeArtifacts, '_verify', verify)
    created = finish(imports, review)
    assert observations == [(str(blob), component['sha256'])]
    assert not (imports.managed(created['id']) / 'mmproj-F16.gguf').exists()
    assert imports.owner.models[profile['id']] == before
    assert imports.owner.service.host.policy() == policy


def test_changed_prior_setup_signature_does_not_claim_verified_cache(imports, tmp_path, monkeypatch):
    profile, component, blob = optional_catalog(imports, tmp_path, monkeypatch)
    blob.write_bytes(blob.read_bytes()[:-1] + b'X')
    review = imports.preview(recommendation(imports, profile)['preview_input'])
    assert review['total_bytes'] == 0 and review['cached_candidate_bytes'] == component['bytes']
    assert review['files'][1]['requires_verification'] is True


def test_raw_candidate_digest_mismatch_fails_closed_without_download_or_base_mutation(imports, tmp_path, monkeypatch):
    profile, _, blob = optional_catalog(imports, tmp_path, monkeypatch, verified=False)
    blob.write_bytes(blob.read_bytes()[:-1] + b'X')
    before = deepcopy(imports.owner.models[profile['id']])
    ledger = imports.owner.service.blobs.manifest.read_bytes()
    review = imports.preview(recommendation(imports, profile)['preview_input'])
    job = start(imports, review); imports.thread.join(5)
    assert not imports.thread.is_alive()
    result = imports.get(job['id'])
    assert result['state'] == 'failed' and result['error_code'] == 'vision_component_verification_failed'
    assert result.get('profile') is None and imports.owner.models[profile['id']] == before
    assert imports.owner.service.blobs.manifest.read_bytes() == ledger
    assert blob.is_file() and not (imports.managed(job['id']) / 'mmproj-F16.gguf').exists()


def test_raw_candidate_verification_honors_ordinary_import_cancellation(imports, tmp_path, monkeypatch):
    profile, _, _ = optional_catalog(imports, tmp_path, monkeypatch, verified=False)
    review = imports.preview(recommendation(imports, profile)['preview_input'])
    normal_save = imports._save
    def save(job, **changes):
        result = normal_save(job, **changes)
        if changes.get('transfer_state') == 'verifying_cache':
            imports.stop.set()
        return result
    monkeypatch.setattr(imports, '_save', save)
    job = start(imports, review); imports.thread.join(5)
    assert not imports.thread.is_alive()
    result = imports.get(job['id'])
    assert result['state'] == 'cancelled' and result.get('profile') is None


@pytest.mark.parametrize('change', ['cache', 'catalog_revision', 'catalog_component', 'catalog_license'])
def test_cached_accept_rejects_changed_file_proof_or_catalog_contract(imports, tmp_path, monkeypatch, change):
    profile, _, blob = optional_catalog(imports, tmp_path, monkeypatch)
    review = imports.preview(recommendation(imports, profile)['preview_input'])
    if change == 'cache':
        replacement = gguf(tmp_path / 'replacement.gguf', arch='clip'); replacement.replace(blob)
    elif change == 'catalog_revision':
        imports.owner.snapshot['profiles'][-1]['revision'] = 'c' * 40
    elif change == 'catalog_component':
        imports.owner.snapshot['profiles'][-1]['components'][1]['sources'][0] = 'https://huggingface.co/owner/model/resolve/' + 'c' * 40 + '/mmproj-F16.gguf'
    else:
        imports.owner.snapshot['profiles'][-1]['license']['name'] = 'Changed source terms'
    with pytest.raises(PythonFailure) as caught:
        start(imports, review)
    assert caught.value.code == 'import_source_changed' and not imports.jobs


@pytest.mark.parametrize('when', ['before_preview', 'after_preview'])
def test_missing_transient_verification_is_restored_only_in_import_worker(imports, tmp_path, monkeypatch, when):
    profile, component, blob = optional_catalog(imports, tmp_path, monkeypatch)
    candidate = recommendation(imports, profile)
    if when == 'before_preview':
        imports.owner._verified_artifacts.clear()
    review = imports.preview(candidate['preview_input'])
    if when == 'before_preview':
        assert review['files'][1]['requires_verification'] is True
        assert review['cached_candidate_bytes'] == component['bytes']
    else:
        imports.owner._verified_artifacts.clear()
    observations = []
    from spl.personal.native_artifacts import NativeArtifacts
    normal_verify = NativeArtifacts._verify
    def verify(worker, file, path):
        observations.append(str(path)); return normal_verify(worker, file, path)
    monkeypatch.setattr(NativeArtifacts, '_verify', verify)
    created = finish(imports, review)
    assert observations == [str(blob)] and created['state'] == 'ready'


def test_retry_reuses_normal_unchanged_worker_proof_without_a_second_checksum(imports, tmp_path, monkeypatch):
    profile, _, blob = optional_catalog(imports, tmp_path, monkeypatch, verified=False)
    review = imports.preview(recommendation(imports, profile)['preview_input'])
    observations = []
    from spl.personal.native_artifacts import NativeArtifacts
    normal_verify = NativeArtifacts._verify
    def verify(worker, file, path):
        observations.append(str(path)); return normal_verify(worker, file, path)
    monkeypatch.setattr(NativeArtifacts, '_verify', verify)
    normal_adopt = imports.owner.service.blobs.adopt
    failed = False
    def adopt(profile_id, component, path):
        nonlocal failed
        if component['role'] == 'projector' and not failed:
            failed = True; raise OSError('Synthetic interruption after verification')
        return normal_adopt(profile_id, component, path)
    monkeypatch.setattr(imports.owner.service.blobs, 'adopt', adopt)
    job = start(imports, review); imports.thread.join(5)
    assert imports.get(job['id'])['state'] == 'failed'
    imports.retry(job['id']); imports.thread.join(5)
    assert not imports.thread.is_alive() and imports.get(job['id'])['state'] == 'ready'
    assert observations == [str(blob)]


def test_source_contract_change_between_discovery_and_preview_requires_new_review(imports, tmp_path, monkeypatch):
    profile, _, _ = optional_catalog(imports, tmp_path, monkeypatch)
    candidate = recommendation(imports, profile)
    profile['components'][1]['bytes'] += 1
    with pytest.raises(PythonFailure) as caught:
        imports.preview(candidate['preview_input'])
    assert caught.value.code == 'import_source_changed' and not imports.jobs


def test_only_actually_bound_self_can_offer_open_existing_profile(imports, tmp_path, monkeypatch):
    profile, _, _ = optional_catalog(imports, tmp_path, monkeypatch, verified=False, bound=True)
    candidate = recommendation(imports, profile)
    assert candidate['available_profile_id'] == profile['id'] and candidate['new_bytes'] == 0
    review = imports.preview(candidate['preview_input'])
    assert review['total_bytes'] == 0
    assert review['files'][1]['cache_verification']['basis'] == 'installed_role'
    imports.owner.models[profile['id']]['task_components'].pop('projector')
    assert recommendation(imports, profile)['available_profile_id'] is None
    created = finish(imports, review)
    assert created['profile']['id'] != profile['id']
    assert 'projector' not in imports.owner.models[profile['id']]['task_components']


def test_optional_source_selection_uses_the_component_pinned_revision(imports, tmp_path, monkeypatch):
    profile, component, blob = optional_catalog(imports, tmp_path, monkeypatch, verified=False)
    blob.unlink()
    wrong = 'https://huggingface.co/owner/model/resolve/' + 'c' * 40 + '/mmproj-F16.gguf'
    component['sources'].insert(0, wrong)
    candidate = recommendation(imports, profile)
    review = imports.preview(candidate['preview_input'])
    assert review['files'][1]['kind'] == 'huggingface'
    assert review['files'][1]['revision'] == COMMIT and review['files'][1]['source'] == component['sources'][1]


@pytest.mark.parametrize('source', [
    'https://huggingface.co/owner/model/resolve/main/mmproj-F16.gguf',
    'https://example.invalid/owner/model/resolve/' + COMMIT + '/mmproj-F16.gguf',
    'https://huggingface.co/owner/model/resolve/' + 'c' * 40 + '/mmproj-F16.gguf',
])
def test_optional_self_requires_a_matching_immutable_bundled_source(imports, tmp_path, monkeypatch, source):
    profile, _, _ = optional_catalog(imports, tmp_path, monkeypatch)
    profile['components'][1]['sources'] = [source]
    result = imports.discover_vision({'existing_profile_id': profile['id']})
    assert result['recommendations'] == [] and result['selected_recommendation_id'] is None


def test_imported_optional_missing_required_manifest_remains_excluded(imports, tmp_path, monkeypatch):
    profile, _, _ = optional_catalog(imports, tmp_path, monkeypatch)
    untrusted = deepcopy(profile)
    untrusted.update(id='import-01a20000-0000-7000-8000-000000000001', origin='imported')
    imports._save({'id': untrusted['id'].removeprefix('import-'), 'state': 'ready', 'profile': untrusted})
    imports.owner.snapshot['profiles'].remove(profile)
    imports.owner.models[untrusted['id']] = deepcopy(imports.owner.models[profile['id']])
    result = imports.discover_vision({'existing_profile_id': untrusted['id']})
    assert result['recommendations'] == []


def test_installed_vision_sibling_is_preferred_over_unbound_optional_self(imports, tmp_path, monkeypatch):
    profile, _, _ = optional_catalog(imports, tmp_path, monkeypatch)
    review = imports.preview(recommendation(imports, profile)['preview_input'])
    created = finish(imports, review)
    imports.owner.models[created['profile']['id']].update(state='ready', hash_verified=True)
    candidate = recommendation(imports, profile)
    assert candidate['available_profile_id'] == created['profile']['id']


@pytest.mark.parametrize('binding', [None, '/missing/legacy-projector.gguf'])
def test_required_projector_cache_reuse_does_not_claim_missing_runtime_role_is_ready(imports, tmp_path, monkeypatch, binding):
    profile, _, _ = optional_catalog(imports, tmp_path, monkeypatch)
    created = finish(imports, imports.preview(recommendation(imports, profile)['preview_input']))
    installed = imports.owner.models[created['profile']['id']]
    installed.update(state='ready', hash_verified=True)
    if binding is None:
        installed['task_components'].pop('projector')
    else:
        installed['task_components']['projector'] = binding
    imports.owner.snapshot['profiles'].remove(profile)
    # Select a weights-only imported base that shares this exact manifest.
    base = finish(imports, imports.preview({'path': str(gguf(tmp_path / 'weights-only-base.gguf'))}))
    imports.owner.models[base['profile']['id']].update(state='ready', hash_verified=True)
    result = imports.discover_vision({'existing_profile_id': base['profile']['id']})
    candidate, = result['recommendations']
    assert candidate['available_profile_id'] is None
    assert candidate['new_bytes'] == 0 and candidate['reused_bytes'] == created['profile']['components'][1]['bytes']


def test_two_exact_optional_pairs_do_not_auto_select(imports, tmp_path, monkeypatch):
    profile, _, _ = optional_catalog(imports, tmp_path, monkeypatch)
    second = deepcopy(profile); second.update(id='another-bundled-vision')
    second['components'][1]['sha256'] = 'f' * 64
    imports.owner.snapshot['profiles'].append(second)
    result = imports.discover_vision({'existing_profile_id': profile['id']})
    assert len(result['recommendations']) == 2 and result['selected_recommendation_id'] is None
