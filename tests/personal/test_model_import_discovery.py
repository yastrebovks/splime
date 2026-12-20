"""Controlled Hub metadata proves pinning, pagination and complete variants."""
import io
import json
import hashlib
import struct
from types import SimpleNamespace

import pytest

from spl.personal.local_python.service import PythonFailure
from spl.personal.model_import_discovery import ORIGIN, discover_hf, parse_source
from spl.personal.model_import_source import hf_metadata, pinned_hf, inspect_local
from .test_stage2_b7_imports import imports, gguf, start, text
from .test_local_python import python_service

COMMIT = 'a' * 40
OTHER = 'b' * 40
BASE = ORIGIN + '/api/models/owner/model'
TREE = BASE + '/tree/' + COMMIT


def file(name='model-Q4_K_M.gguf', *, size=100, sha='c' * 64):
    return {'type': 'file', 'path': name, 'size': size,
            'lfs': {'size': size, 'oid': sha} if sha else None}


class Hub:
    def __init__(self, info=None, pages=None, responses=None):
        self.info = {'sha': COMMIT} if info is None else info
        self.pages = [[file()]] if pages is None else pages
        self.responses = responses or {}
        self.urls = []
        self.closed = []

    def __call__(self):
        return self

    def open(self, url, offset, validator, debit, *, deadline):
        self.urls.append(url)
        assert offset == 0 and validator is None
        assert '/resolve/' not in url, 'Analysis attempted to fetch weight data'
        status, headers = 200, {'content-type': 'application/json'}
        if url in self.responses:
            status, headers, data = self.responses[url]
        elif '/tree/' in url:
            page = 1 if 'cursor=two' in url else 0
            data = self.pages[page]
            if page + 1 < len(self.pages):
                headers['link'] = '<' + TREE + '?recursive=true&expand=false&limit=1000&cursor=two>; rel="next"'
        else:
            data = self.info
        raw = json.dumps(data).encode()
        headers['content-length'] = str(len(raw))
        return SimpleNamespace(status=status, headers=headers, stream=io.BytesIO(raw),
                               socket=SimpleNamespace(settimeout=lambda value: None),
                               close=lambda: self.closed.append(url))


@pytest.mark.parametrize('source, revision, path, scope', [
    ('owner/model', None, None, 'repository'),
    (ORIGIN + '/owner/model', None, None, 'repository'),
    (ORIGIN + '/owner/model/tree/release-v1', 'release-v1', None, 'directory'),
    (ORIGIN + '/owner/model/tree/dev%2Fmodels/nested', 'dev/models', 'nested', 'directory'),
    (ORIGIN + '/owner/model/blob/' + COMMIT + '/nested/a.gguf', COMMIT, 'nested/a.gguf', 'file'),
    (ORIGIN + '/owner/model/resolve/v1/nested/a.gguf?download=true', 'v1', 'nested/a.gguf', 'file'),
])
def test_parse_repository_tree_file_and_encoded_branch(source, revision, path, scope):
    result = parse_source({'source': source})
    assert result == {'repo': 'owner/model', 'requested_revision': revision, 'path': path, 'scope': scope, 'task': None}


@pytest.mark.parametrize('source', [
    'https://outside.invalid/owner/model', 'http://huggingface.co/owner/model',
    ORIGIN + '@outside.invalid/owner/model', ORIGIN + ':443/owner/model',
    ORIGIN + '/owner/model?token=secret', ORIGIN + '/owner/model/tree/main/../a',
    ORIGIN + '/owner/model/blob/main/%2e%2e/private.gguf', ORIGIN + '/owner/model#secret',
    'owner/model/extra', '../model',
])
def test_invalid_sources_are_rejected_before_transport(source):
    hub = Hub()
    with pytest.raises(PythonFailure):
        discover_hf({'source': source}, transport_factory=hub)
    assert not hub.urls


def test_default_branch_resolves_server_head_without_assuming_main(tmp_path):
    hub = Hub(info={'sha': COMMIT, 'author': 'owner', 'cardData': {'license': 'apache-2.0'}})
    result = discover_hf({'source': 'owner/model'}, cache=tmp_path, transport_factory=hub)
    assert '/revision/' not in hub.urls[0]
    assert all(COMMIT in url for url in hub.urls[1:])
    variant = result['variants'][0]
    assert result['selected_variant_id'] == variant['id'] and variant['can_preview']
    assert variant['pinned_source'] == {'repo': 'owner/model', 'revision': COMMIT, 'filename': 'model-Q4_K_M.gguf'}
    assert variant['total_bytes'] == variant['new_bytes'] == 100 and variant['reused_bytes'] == 0
    assert result['metadata']['license'] == 'apache-2.0'
    assert variant['quantization'] == 'Q4_K_M' and 'Filename' in variant['quantization_status']
    assert hub.closed == hub.urls


@pytest.mark.parametrize('revision', ['production', 'v1.2', COMMIT, 'dev/models'])
def test_explicit_revision_resolves_once_and_tree_uses_exact_commit(revision):
    hub = Hub()
    result = discover_hf({'source': 'owner/model', 'revision': revision}, transport_factory=hub)
    from urllib.parse import quote
    assert '/revision/' + quote(revision, safe='') + '?' in hub.urls[0]
    assert result['requested_revision'] == revision and result['revision'] == COMMIT
    assert TREE in hub.urls[1]


def test_wrong_commit_or_conflicting_url_is_never_accepted():
    with pytest.raises(PythonFailure) as failure:
        discover_hf({'source': 'owner/model', 'revision': OTHER}, transport_factory=Hub())
    assert failure.value.code == 'import_revision_unproven'
    with pytest.raises(PythonFailure) as failure:
        parse_source({'source': ORIGIN + '/owner/model/tree/v1', 'revision': 'main'})
    assert failure.value.code == 'import_revision_conflict'


def test_paginated_nested_mixed_tree_groups_only_matching_full_variants():
    hub = Hub(pages=[
        [file('nested/model-Q4_K_M-00001-of-00002.gguf'), file('unrelated/model.onnx')],
        [file('nested/model-Q4_K_M-00002-of-00002.gguf'), file('nested/model-Q8_0.gguf'),
         file('nested/README.md'), file('nested/model-F16.safetensors')],
    ])
    result = discover_hf({'source': ORIGIN + '/owner/model/blob/v1/nested/model-Q4_K_M-00002-of-00002.gguf'}, transport_factory=hub)
    assert len(result['variants']) == 4 and len(hub.urls) == 3
    selected = next(v for v in result['variants'] if v['id'] == result['selected_variant_id'])
    assert selected['can_preview'] and len(selected['files']) == 2
    assert selected['pinned_source']['filenames'] == ['nested/model-Q4_K_M-00001-of-00002.gguf', 'nested/model-Q4_K_M-00002-of-00002.gguf']
    assert selected['total_bytes'] == 200
    assert all(f['revision'] == COMMIT and '/resolve/' + COMMIT + '/' in f['source'] for f in selected['files'])
    assert all(not v['can_preview'] for v in result['variants'] if v['format'] != 'gguf')


def test_one_supported_variant_is_default_but_explicit_file_is_never_replaced():
    pages = [[file('a.gguf'), file('b.safetensors')]]
    default = discover_hf({'source': 'owner/model'}, transport_factory=Hub(pages=pages))
    assert default['selected_variant_id'] == next(v['id'] for v in default['variants'] if v['can_preview'])
    explicit = discover_hf({'source': ORIGIN + '/owner/model/blob/main/b.safetensors'}, transport_factory=Hub(pages=pages))
    assert explicit['selected_variant_id'] == next(v['id'] for v in explicit['variants'] if v['format'] == 'safetensors')


def test_missing_shard_stays_blocked_while_optional_projectors_do_not_block_text():
    result = discover_hf({'source': 'owner/model'}, transport_factory=Hub(pages=[[
        file('a-Q4-00001-of-00002.gguf'), file('b-Q8.gguf'), file('mmproj-a.gguf'), file('mmproj-b.gguf')]]))
    assert len(result['variants']) == 2
    incomplete, complete = result['variants']
    assert not incomplete['can_preview'] and incomplete['pinned_source'] is None
    assert [i['code'] for i in incomplete['issues']] == ['import_shards_missing']
    assert complete['can_preview'] and not complete['issues']
    assert result['selected_variant_id'] == complete['id']
    assert complete['pinned_source'] == {'repo': 'owner/model', 'revision': COMMIT, 'filename': 'b-Q8.gguf'}
    assert all([w['code'] for w in v['warnings']] == ['import_projector_not_selected'] for v in result['variants'])
    assert all([f['filename'] for f in v['components']] == ['mmproj-a.gguf', 'mmproj-b.gguf'] for v in result['variants'])
    assert all(f['role'] == 'weights' for v in result['variants'] for f in v['files'])


@pytest.mark.parametrize('task', [None, 'chat', 'text.embed'])
def test_each_text_variant_can_be_chosen_without_guessing_a_projector(task):
    source = {'source': 'owner/model', **({'task': task} if task else {})}
    result = discover_hf(source, transport_factory=Hub(pages=[[
        file('model-BF16.gguf'), file('model-Q8_0.gguf'), file('mmproj-BF16.gguf'), file('mmproj-Q8_0.gguf')]]))
    assert result['selected_variant_id'] is None
    assert len({v['id'] for v in result['variants']}) == 2
    for variant in result['variants']:
        assert variant['can_preview'] and not variant['issues']
        assert len(variant['files']) == 1 and variant['files'][0]['role'] == 'weights'
        assert variant['pinned_source'] == {'repo': 'owner/model', 'revision': COMMIT,
                                            'filename': variant['files'][0]['filename'],
                                            **({'task': task} if task else {})}
        assert [w['code'] for w in variant['warnings']] == ['import_projector_not_selected']
        assert 'text inputs only' in variant['warnings'][0]['message']
        assert 'unverified' in variant['warnings'][0]['message']


def test_projector_warning_does_not_bypass_weight_identity_checks():
    result = discover_hf({'source': 'owner/model'}, transport_factory=Hub(pages=[[
        file('model.gguf', sha=None), file('mmproj.gguf')]]))
    variant = result['variants'][0]
    assert not variant['can_preview'] and variant['pinned_source'] is None
    assert [i['code'] for i in variant['issues']] == ['import_digest_unavailable']
    assert [w['code'] for w in variant['warnings']] == ['import_projector_not_selected']


def test_complete_chat_shards_can_be_selected_without_a_projector():
    names = ['model-Q8_0-00001-of-00002.gguf', 'model-Q8_0-00002-of-00002.gguf']
    result = discover_hf({'source': 'owner/model'}, transport_factory=Hub(pages=[[
        file(names[0]), file(names[1]), file('mmproj.gguf')]]))
    variant = result['variants'][0]
    assert result['selected_variant_id'] == variant['id'] and variant['can_preview']
    assert variant['pinned_source'] == {'repo': 'owner/model', 'revision': COMMIT, 'filenames': names}
    assert [f['filename'] for f in variant['files']] == names
    assert variant['total_bytes'] == 200 and not variant['issues']
    assert [w['code'] for w in variant['warnings']] == ['import_projector_not_selected']


def test_image_gguf_requires_adapter_and_no_arbitrary_encoder_or_vae():
    result = discover_hf({'source': 'owner/model'}, transport_factory=Hub(
        info={'sha': COMMIT, 'pipeline_tag': 'text-to-image'},
        pages=[[file('diffusion.gguf'), file('vae.safetensors'), file('encoder.safetensors'), file('mmproj.gguf')]]))
    assert all(not v['can_preview'] for v in result['variants'])
    assert result['metadata']['task'] == 'image.generate'
    assert any(i['code'] == 'import_bundle_required' for v in result['variants'] for i in v['issues'])
    assert all(any(i['code'] == 'import_components_ambiguous' for i in v['issues']) and not v['warnings'] for v in result['variants'])


@pytest.mark.parametrize('existing_local_file', [False, True])
def test_new_repository_variant_preserves_the_existing_import(imports, tmp_path, monkeypatch, existing_local_file):
    original = gguf(tmp_path / 'model-Q4_K_M.gguf')
    replacement = gguf(tmp_path / 'model-Q8_0.gguf')
    marker = text('general.file_type') + struct.pack('<II', 4, 15)
    replacement.write_bytes(replacement.read_bytes().replace(marker, text('general.file_type') + struct.pack('<II', 4, 7), 1) + b'\0' * 128)
    contents = {p.name: p.read_bytes() for p in (original, replacement)}
    rows = [file(name, size=len(raw), sha=hashlib.sha256(raw).hexdigest()) for name, raw in contents.items()]
    hub = Hub(pages=[[*rows, file('mmproj.gguf')]])
    discovery = discover_hf({'source': 'owner/model'}, transport_factory=hub)
    variants = {v['files'][0]['filename']: v for v in discovery['variants']}
    assert all(v['can_preview'] and v['warnings'] for v in variants.values())
    monkeypatch.setattr(imports, '_hf_metadata', lambda value: hf_metadata(value, transport_factory=hub))
    downloaded = []
    allowed_urls = {v['files'][0]['source'] for v in variants.values()}

    class WeightTransport:
        def open(self, url, offset, validator, debit, *, deadline):
            assert offset == 0 and validator is None
            assert url in allowed_urls
            name = url.rsplit('/', 1)[-1]
            downloaded.append(name)
            stream = io.BytesIO(contents[name])
            return SimpleNamespace(status=200, headers={'etag': 'controlled-' + name}, read=stream.read, close=stream.close)

    monkeypatch.setattr(imports.owner, 'artifact_transport_factory', WeightTransport)
    old_review = (imports.preview({'path': str(original)}) if existing_local_file
                  else imports.preview(variants[original.name]['pinned_source']))
    old_job = start(imports, old_review, name='Existing Q4')
    imports.thread.join(5)
    old_job = imports.get(old_job['id'])
    assert old_job['state'] == 'ready', old_job.get('error')
    old_record = (imports.root / (old_job['id'] + '.json')).read_bytes()
    old_profile = imports.owner.profile(old_job['profile']['id'])
    old_status = json.loads(json.dumps(imports.owner.models[old_profile['id']]))
    old_path = imports.owner._artifact(old_profile['files'][0])
    selected = list(imports.owner.selected)

    review = imports.preview(variants[replacement.name]['pinned_source'])
    assert [f['filename'] for f in review['files']] == [replacement.name]
    new_job = start(imports, review, name='New Q8')
    imports.thread.join(5)
    new_job = imports.get(new_job['id'])
    assert new_job['state'] == 'ready', new_job.get('error')
    new_profile = imports.owner.profile(new_job['profile']['id'])
    new_path = imports.owner._artifact(new_profile['files'][0])

    assert new_profile['id'] != old_profile['id'] and new_profile['revision'] != old_profile['revision']
    assert new_path != old_path and new_path.parent != old_path.parent
    assert old_path.read_bytes() == original.read_bytes() == contents[original.name]
    assert new_path.read_bytes() == replacement.read_bytes() == contents[replacement.name]
    assert (imports.root / (old_job['id'] + '.json')).read_bytes() == old_record
    assert imports.owner.profile(old_profile['id']) == old_profile
    assert imports.owner.models[old_profile['id']] == old_status and imports.owner.selected == selected
    assert old_profile['quantization'] == 'Q4_K_M' and new_profile['quantization'] == 'Q8_0'
    assert new_profile['source_identity']['repo'] == 'owner/model' and new_profile['source_identity']['revision'] == COMMIT
    assert new_profile['source_identity']['filename'] == replacement.name
    if not existing_local_file:
        assert old_profile['source_identity']['repo'] == 'owner/model' and old_profile['source_identity']['revision'] == COMMIT
    assert downloaded == ([replacement.name] if existing_local_file else [original.name, replacement.name])
    assert all(p['projector'] is None and p['signature_status'] == 'Imported — not catalog-signed' for p in (old_profile, new_profile))
    restored = type(imports)(imports.owner)
    assert restored.get(old_job['id'])['profile']['source_identity'] == old_profile['source_identity']
    assert restored.get(new_job['id'])['profile']['source_identity'] == new_profile['source_identity']
    assert {p['id'] for p in restored.profiles()} == {old_profile['id'], new_profile['id']}


def test_unknown_published_metadata_and_cache_presence_are_truthful(tmp_path):
    candidate = tmp_path / 'models' / 'blobs' / ('c' * 64)
    candidate.parent.mkdir(parents=True)
    candidate.write_bytes(b'x' * 100)
    result = discover_hf({'source': 'owner/model'}, cache=tmp_path, transport_factory=Hub())
    assert result['metadata']['license'] is None and result['metadata']['architecture'] is None
    assert result['metadata']['fit'] is None and result['metadata']['runtime_self_test'] == 'NOT_RUN'
    variant = result['variants'][0]
    assert variant['files'][0]['cache_status'] == 'present_unverified'
    assert variant['new_bytes'] is None and variant['reused_bytes'] is None and variant['cache_candidate_bytes'] == 100


@pytest.mark.parametrize('status, headers, expected', [
    (401, {}, 'import_access_required'), (403, {'x-error-code': 'GatedRepo'}, 'import_access_required'),
    (404, {'x-error-code': 'RepoNotFound'}, 'import_repository_unavailable'),
    (404, {'x-error-code': 'RevisionNotFound'}, 'import_revision_missing'),
    (429, {}, 'import_metadata_rate_limited'), (503, {}, 'import_metadata_unavailable'),
])
def test_access_revision_and_remote_failure_have_distinct_public_errors(status, headers, expected):
    url = BASE + '/revision/v1?' + '&'.join('expand=' + k for k in ('sha', 'author', 'cardData', 'config', 'pipeline_tag', 'library_name', 'gated', 'gguf'))
    hub = Hub(responses={url: (status, headers, {})})
    with pytest.raises(PythonFailure) as failure:
        discover_hf({'source': 'owner/model', 'revision': 'v1'}, transport_factory=hub)
    assert failure.value.code == expected and hub.closed == hub.urls


def test_network_failure_preserves_public_reason_without_leaking_exception():
    class Offline:
        def __call__(self): return self
        def open(self, *args, **kwargs): raise OSError('secret transport internals')
    with pytest.raises(PythonFailure) as failure:
        discover_hf({'source': 'owner/model'}, transport_factory=Offline())
    assert failure.value.code == 'import_metadata_unavailable'
    assert 'secret' not in failure.value.public_message


@pytest.mark.parametrize('link', [
    '<https://outside.invalid/api>; rel="next"',
    '<' + BASE + '/tree/' + OTHER + '?recursive=true&expand=false&cursor=two>; rel="next"',
    '<' + TREE + '?recursive=true&expand=false&cursor=two&token=secret>; rel="next"',
])
def test_pagination_cannot_leave_pinned_tree(link):
    first = TREE + '?recursive=true&expand=false&limit=1000'
    hub = Hub(responses={first: (200, {'content-type': 'application/json', 'link': link}, [file()])})
    with pytest.raises(PythonFailure) as failure:
        discover_hf({'source': 'owner/model'}, transport_factory=hub)
    assert failure.value.code == 'import_metadata_pagination'
    assert len(hub.urls) == 2


def test_pinned_legacy_preview_and_full_shards_use_the_same_tree():
    names = ['nested/a-00001-of-00002.gguf', 'nested/a-00002-of-00002.gguf']
    hub = Hub(pages=[[file(names[0]), file(names[1])]])
    result = hf_metadata({'repo': 'owner/model', 'revision': COMMIT, 'filenames': names}, transport_factory=hub)
    assert [f['managed_name'] for f in result['files']] == ['weights-00001-of-00002.gguf', 'weights-00002-of-00002.gguf']
    assert result['files'][1]['split'] == {'index': 1, 'count': 2}
    assert all(f['revision'] == COMMIT for f in result['files'])
    legacy = hf_metadata({'repo': 'owner/model', 'revision': COMMIT, 'filename': 'model-Q4_K_M.gguf'}, transport_factory=Hub())
    assert len(legacy['files']) == 1
    with pytest.raises(PythonFailure) as failure:
        pinned_hf({'repo': 'owner/model', 'revision': COMMIT, 'filenames': [names[0]]})
    assert failure.value.code == 'import_shards_missing'


def test_task_gguf_shards_cannot_bypass_required_adapter_contract(imports,monkeypatch):
    monkeypatch.setattr(imports,'_hf_metadata',lambda value:pytest.fail('An unsupported task GGUF reached the network'))
    with pytest.raises(PythonFailure) as failure:
        imports.preview({'repo':'owner/model','revision':COMMIT,
                         'filenames':['a-00001-of-00002.gguf','a-00002-of-00002.gguf'],'task':'image.generate'})
    assert failure.value.code=='import_bundle_required'
    with pytest.raises(PythonFailure) as failure:
        imports.preview({'repo':'owner/model','revision':COMMIT,'filenames':123})
    assert failure.value.code=='invalid_import_source'


def split_gguf(path, index, count=2, total=2):
    if index == 0:
        gguf(path, split=count)
        raw = path.read_bytes()
        marker = text('split.count') + struct.pack('<II', 4, count)
        replacement = (marker + text('split.no') + struct.pack('<II', 4, index)
                       + text('split.tensors.count') + struct.pack('<II', 4, total))
        raw = raw[:16] + struct.pack('<Q', int.from_bytes(raw[16:24], 'little') + 2) + raw[24:]
        path.write_bytes(raw.replace(marker, replacement))
    else:
        raw = b'GGUF' + struct.pack('<IQQ', 3, 1, 3)
        for name, value in [('split.count', count), ('split.no', index), ('split.tensors.count', total)]:
            raw += text(name) + struct.pack('<II', 4, value)
        path.write_bytes(raw + b'\0' * 256)
    return path


def test_split_inspection_requires_exact_set_context_and_identity(tmp_path):
    first, second = split_gguf(tmp_path / 'a.gguf', 0), split_gguf(tmp_path / 'b.gguf', 1)
    with pytest.raises(PythonFailure) as failure:
        inspect_local(str(first))
    assert failure.value.code == 'gguf_split_unsupported'
    assert inspect_local(str(first), split={'index': 0, 'count': 2})['metadata']['architecture'] == 'qwen2'
    facts = inspect_local(str(second), split={'index': 1, 'count': 2})['metadata']
    assert facts['architecture'] is None and facts['split'] == {'index': 1, 'count': 2, 'total_tensors': 2}
    with pytest.raises(PythonFailure) as failure:
        inspect_local(str(second), split={'index': 0, 'count': 2})
    assert failure.value.code == 'gguf_split_invalid'


def test_shard_import_preserves_complete_managed_profile_and_first_runtime_path(imports, tmp_path, monkeypatch):
    paths = [split_gguf(tmp_path / ('source' + str(n) + '.gguf'), n) for n in range(2)]
    files = []
    for index, path in enumerate(paths):
        actual = inspect_local(str(path), split={'index': index, 'count': 2})
        files.append({**actual, 'role': 'weights', 'split': {'index': index, 'count': 2},
                      'managed_name': f'weights-{index+1:05d}-of-00002.gguf'})
    # Controlled source metadata, real bounded copying/inspection/profile path.
    monkeypatch.setattr(imports, '_hf_metadata', lambda value: {'files': files, 'license': None})
    review = imports.preview({'repo': 'owner/model', 'revision': COMMIT, 'filenames': ['a-00001-of-00002.gguf', 'a-00002-of-00002.gguf']})
    job = start(imports, review)
    imports.thread.join(5)
    saved = imports.get(job['id'])
    assert saved['state'] == 'ready', saved.get('error')
    profile = saved['profile']
    assert len(profile['files']) == 2 and profile['bytes'] == sum(p.stat().st_size for p in paths)
    assert saved['managed_path'].endswith('weights-00001-of-00002.gguf')
    assert all(imports.owner._artifact(f).is_file() for f in profile['files'])
    assert len(saved['completed_files']) == 2
    assert all(f['filename'] == str(paths[n].name) for n, f in enumerate(saved['completed_files']))
    assert imports.owner.model(profile['id'])['state'] == 'needs_setup'


def test_runtime_setup_keeps_shard_siblings_after_registering_shared_blobs(tmp_path):
    from threading import Event
    from spl.personal.local_ai import LocalAI
    ai = object.__new__(LocalAI)
    ai.cache = tmp_path
    ai.cancel_download = Event()
    ai.snapshot = {'runtime': {'bytes': 0, 'sha256': 'b' * 64, 'artifacts': [], 'built': True, 'binary': 'controlled-unused-runtime'}}
    files = []
    for index in range(2):
        path = tmp_path / f'weights-{index+1:05d}-of-00002.gguf'
        path.write_bytes(bytes([index]) * 100)
        files.append({'name': path.name, 'format': 'gguf', 'bytes': 100, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'import_id': 'controlled'})
    adopted = []
    def adopt(profile, component, path):
        adopted.append(path)
        return tmp_path / component['sha256']
    ai.service = SimpleNamespace(host=SimpleNamespace(policy=lambda: {'limits': {'model_storage_quota_bytes': 100000, 'disk_reserve_bytes': 0}}),
                                 blobs=SimpleNamespace(adopt=adopt))
    state = {}
    ai._state = lambda **changes: state.update(changes)
    ai._artifact = lambda f: tmp_path / f['name']
    ai._verify = lambda f, path: hashlib.sha256(path.read_bytes()).hexdigest()
    ai._fetch = lambda f, **kw: tmp_path / f['name']
    ai.last_fetch_cache_hit = True
    ai._download({'id': 'controlled', 'files': files, 'components': [{'role': 'weights', **f} for f in files]})
    assert state['state'] == 'ready' and state['hash_verified']
    assert state['model_path'] == str(tmp_path / files[0]['name'])
    assert state['model_paths'] == [str(tmp_path / f['name']) for f in files]
    assert len(adopted) == 2


def test_container_mapping_preserves_full_shard_names_without_starting_docker(tmp_path):
    from spl.personal.docker_llama import model_components
    from spl.personal.task_docker import container_config
    paths = [str(tmp_path / f'weights-{index+1:05d}-of-00002.gguf') for index in range(2)]
    components = model_components({'model_path': paths[0], 'model_paths': paths})
    assert list(components.values()) == paths
    config = container_config(engine_root=tmp_path, inputs=tmp_path, outputs=tmp_path,
                              components=components, worker_root=tmp_path, job_path=tmp_path / 'job.json',
                              media_volume='controlled-volume', memory_bytes=1024, cpu_millicores=1000)
    mounts = [m for m in config['HostConfig']['Mounts'] if m['Target'].startswith('/models/')]
    assert [m['Target'] for m in mounts] == ['/models/weights-00001-of-00002.gguf', '/models/weights-00002-of-00002.gguf']
    assert all(m['ReadOnly'] for m in mounts)
