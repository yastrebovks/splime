"""Explicit, pinned vision-component discovery; no background network or tensor load.

A matching weight manifest is evidence for a configured pair, not proof that a
runtime can execute it. Repository neighbours remain unqualified candidates.
"""
from copy import deepcopy
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit

from .database import safe_directory
from .local_python.environment import write_json
from .local_python.service import PythonFailure
from .model_import_source import error, identity, local_file
from .model_import_profile import metadata_summary
from .errors import PersonalError
from .validation import digest, loads
from .workload_limits import current as workload_limits

NOTICE = 'A vision component is loaded only when its model runs. File identity and source are reviewed here; image support remains unverified until a real runtime check.'
MAX_CANDIDATES = 32


def license_label(value):
    """Catalog provenance is structured; import review accepts a readable label."""
    if isinstance(value, dict):
        value = value.get('name') or value.get('summary') or value.get('id')
    return value if isinstance(value, str) and value.strip() else 'Not provided'


def weight_identity(manager, profile):
    components = manager._weight_components(profile)
    if any(not isinstance(c.get('sha256'), str) or re.fullmatch('[a-f0-9]{64}', c['sha256']) is None
           or type(c.get('bytes')) is not int or c['bytes'] < 24 for c in components):
        return []
    return sorted([c['sha256'], c['bytes']] for c in components)


def source_hint(profile):
    """Use immutable recorded provenance, never a title or owner ancestry label."""
    source = profile.get('source_identity') or {}
    if (isinstance(source.get('repo'), str) and re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]{0,95}/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,95}', source['repo'])
            and isinstance(source.get('revision'), str) and re.fullmatch('[a-f0-9]{40}', source['revision'])):
        return {'source': source['repo'], 'revision': source['revision']}
    for file in profile.get('files', []):
        for url in file.get('sources', []):
            result = hf_file(url)
            if result:
                return {'source': result['repo'], 'revision': result['revision']}
    return None


def hf_file(url):
    if not isinstance(url, str):
        return None
    parts = urlsplit(url)
    match = re.fullmatch(r'/([^/]+/[^/]+)/resolve/([a-f0-9]{40})/(.+)', parts.path)
    if parts.scheme != 'https' or parts.netloc != 'huggingface.co' or parts.query or parts.fragment or not match:
        return None
    from .model_import_discovery import parse_source
    try:
        parsed = parse_source({'source': url})
    except PythonFailure:
        return None
    return {'repo': parsed['repo'], 'revision': match[2], 'filename': unquote(match[3]), 'source': url}


def _bundled_optional(manager, profile, component):
    """Only the immutable bundled contract may omit an optional role from files."""
    bundled = next((p for p in manager.owner.snapshot['profiles']
                    if p['id'] == profile['id'] and p['revision'] == profile['revision']), None)
    if (profile.get('origin') == 'imported' or bundled != profile or component not in profile.get('components', [])
            or component.get('optional') is not True or component.get('role') != 'projector'
            or component.get('format') != 'gguf' or type(component.get('bytes')) is not int or component['bytes'] < 24
            or not isinstance(component.get('sha256'), str) or not re.fullmatch('[a-f0-9]{64}', component['sha256'])):
        return None
    sources = [hf_file(url) for url in component.get('sources', [])]
    if not any(s and (not component.get('revision') or s['revision'] == component['revision']) for s in sources):
        return None
    return {'profile_id': profile['id'], 'profile_revision': profile['revision'],
            'component': deepcopy(component), 'weights': weight_identity(manager, profile), 'license': deepcopy(profile.get('license'))}


def _catalog_pair(manager, base, reference):
    profile = next((p for p in manager.owner.snapshot['profiles'] if p['id'] == reference.get('profile_id')), None)
    component = reference.get('component', {})
    if (profile is None or _bundled_optional(manager, profile, component) != reference
            or not reference['weights'] or weight_identity(manager, base) != reference['weights']):
        error('import_source_changed', 'The bundled vision component contract changed. Find components again.', 409)
    return component


def _shared(component):
    return {k: deepcopy(v) for k, v in component.items() if k not in ('import_id', 'optional')}


def _cache_proof(manager, path, component):
    """Read existing worker verification evidence; never hash model bytes in HTTP."""
    try:
        stamp = path.stat()
    except FileNotFoundError:
        return None
    signature = (stamp.st_dev, stamp.st_ino, stamp.st_size, stamp.st_mtime_ns)
    for name, owner in (('local_ai', manager.owner), ('task_setup', getattr(manager.owner.service, 'task_setup', None))):
        if getattr(owner, '_verified_artifacts', {}).get(str(path)) == signature:
            return {'basis': 'setup_signature', 'owner': name, 'signature': [str(value) for value in signature]}
    # A verified, installed role can prove a shared blob without a second hash.
    for profile in list(manager.owner.snapshot['profiles']) + manager.profiles():
        installed = manager.owner.models.get(profile['id'], {})
        if profile.get('deleted') or installed.get('state') != 'ready' or installed.get('hash_verified') is not True:
            continue
        for candidate in profile.get('components') or []:
            if any(candidate.get(k) != component.get(k) for k in ('role', 'format', 'sha256', 'bytes')):
                continue
            if candidate.get('optional'):
                bound = installed.get('task_components', {}).get('projector')
                if not bound or _bundled_optional(manager, profile, candidate) is None:
                    continue
                basis = 'installed_role'
            else:
                if not any(all(f.get(k) == candidate.get(k) for k in ('name', 'sha256', 'bytes')) for f in profile.get('files', [])):
                    continue
                bound = installed.get('task_components', {}).get('projector')
                basis = 'installed_role' if bound else 'required_manifest'
                bound = bound or manager.owner._artifact(candidate)
            if Path(bound) == path:
                return {'basis': basis, 'profile_id': profile['id'], 'profile_revision': profile['revision'],
                        'component_name': candidate['name']}
    return None


def check_catalog_component(manager, file):
    """Narrow alternative to required-file membership for a bundled optional pair."""
    base = manager._existing_profile(file['existing_profile_id'])
    installed = manager.owner.models.get(base['id'], {})
    component = _catalog_pair(manager, base, file['catalog_component'])
    path = Path(file['path'])
    if (base.get('deleted') or base['revision'] != file['existing_profile_revision'] or installed.get('state') != 'ready'
            or installed.get('hash_verified') is not True or file['component'] != _shared(component)
            or file['role'] != 'projector' or any(file.get(k) != component.get(k) for k in ('sha256', 'bytes'))
            or path not in {manager.owner.cache / 'models' / 'blobs' / component['sha256'], manager.owner._artifact_alias(component)}):
        error('import_source_changed', 'The reviewed cached vision component changed. Review it again.', 409)
    with local_file(str(path), file['stat_identity'], allowed_suffixes={path.suffix}):
        # An operation may outlive a transient setup cache or a restart. The
        # immutable source and exact file stat still apply; only its worker may
        # restore missing verification proof by reading the full component.
        return _cache_proof(manager, path, component)


def verify_catalog_component(manager, job, file):
    """The existing import worker verifies an unqualified cache before adoption."""
    if check_catalog_component(manager, file) is not None:
        return True
    from .native_artifacts import NativeArtifacts
    class Transfer(NativeArtifacts):
        cancel_download = manager.stop
        def _state(self, **changes):
            changes.pop('state', None)
            manager._save(job, transfer_state='verifying_cache', **changes)
    transfer = Transfer()
    actual = transfer._verify(file['component'], Path(file['path']))
    if actual is None:
        return False
    if actual != file['sha256']:
        error('vision_component_verification_failed', 'The cached vision component failed its source identity check. No download or model setup was started. Review its source again.', 409)
    check_catalog_component(manager, file)
    # Share the normal ephemeral NativeArtifacts proof with subsequent retries
    # in this service. A restart simply verifies again in the same worker.
    manager.owner._verified_artifacts = {**getattr(manager.owner, '_verified_artifacts', {}),
                                         **transfer._verified_artifacts}
    manager._save(job, transfer_state='cached_component_verified', verified_bytes=file['bytes'], verification_total_bytes=file['bytes'])
    return True


def _review_cached_optional(manager, base, file):
    """Review existing cache data without promising that raw data is verified."""
    component = _catalog_pair(manager, base, file['catalog_component'])
    path = manager.owner._artifact(_shared(component))
    if not path.is_file() or path.is_symlink():
        return file
    proof = _cache_proof(manager, path, component)
    cached = _cached_component(manager, base, component, verified_path=path)
    if cached is None:
        return file
    cached = {**file, **cached, 'catalog_component': deepcopy(file['catalog_component']), 'requires_verification': proof is None}
    if proof is not None:
        cached['cache_verification'] = proof
    check_catalog_component(manager, cached)
    return cached


def _record(manager, base, file, *, title, license, evidence, known_pair, sibling=None, available=None):
    identity = {'schema_version': 1, 'base_id': base['id'], 'base_revision': base['revision'],
                'weights': weight_identity(manager, base), 'file': file, 'known_pair': known_pair,
                'license': license_label(license), 'license_details': deepcopy(license) if isinstance(license, dict) else None,
                'evidence': evidence, 'sibling_profile_id': sibling}
    entity = digest(identity)
    root = manager.root / 'vision-recommendations'
    import os
    os.close(safe_directory(root))
    write_json(root / (entity + '.json'), {'id': entity, **identity})
    candidate = file['bytes'] if file['kind'] == 'cached_component' and file.get('requires_verification') else 0
    reused = file['bytes'] if file['kind'] == 'cached_component' and not candidate else 0
    return {'id': entity, 'title': title, 'bytes': file['bytes'], 'new_bytes': file['bytes'] - reused - candidate,
            'reused_bytes': reused, 'cached_candidate_bytes': candidate, 'requires_verification': bool(candidate),
            'license': license_label(license), 'license_details': deepcopy(license) if isinstance(license, dict) else None,
            'source_url': file.get('source'),
            'evidence': evidence, 'provenance_status': 'exact_weight_pair' if known_pair else 'pinned_repository',
            'compatibility': 'runtime_verification_required', 'sibling_profile_id': sibling,
            'available_profile_id': available,
            'preview_input': {'existing_profile_id': base['id'], 'vision_recommendation_id': entity}}


def _cached_component(manager, profile, component, *, verified_path=None):
    """Reuse a verified installed role through the ordinary content-addressed store."""
    installed = manager.owner.models.get(profile['id'], {})
    if installed.get('state') != 'ready' or installed.get('hash_verified') is not True:
        return None
    if verified_path is None and component.get('optional') and 'projector' not in installed.get('task_components', {}):
        return None
    shared = _shared(component)
    path = Path(verified_path or manager.owner._artifact(shared))
    if not path.is_file() or path.is_symlink():
        path = manager.owner._artifact(component)
    if not path.is_file() or path.is_symlink():
        return None
    from .model_facts import gguf
    with local_file(str(path), allowed_suffixes={path.suffix}) as (stream, stamp):
        if int(stamp['bytes']) != component['bytes']:
            return None
        from .model_catalog import ModelError
        try:
            metadata = gguf(stream, imported=True, projector=True, limits=workload_limits(manager.owner.service))
        except ModelError:
            error('vision_component_invalid', 'The cached vision component has invalid metadata. Review its setup before reusing it.', 409)
        import os
        if identity(os.fstat(stream.fileno())) != stamp:
            error('import_source_changed', 'The cached vision component changed during review.', 409)
    actual = {'path': str(path), 'bytes': component['bytes'], 'stat_identity': stamp}
    result = {**actual, 'kind': 'cached_component', 'role': 'projector', 'managed_name': component['name'],
            'filename': component['name'], 'sha256': component['sha256'], 'component': shared,
            'existing_profile_id': profile['id'], 'existing_profile_revision': profile['revision'],
            'metadata': metadata_summary(metadata)}
    contract = _bundled_optional(manager, profile, component)
    if contract is not None:
        proof = _cache_proof(manager, path, component)
        if proof is None and verified_path is None:
            return None
        result['catalog_component'] = contract
        if proof is not None:
            result['cache_verification'] = proof
    return result


def discover(manager, value):
    if (type(value) is not dict or set(value) - {'existing_profile_id', 'source', 'revision'}
            or 'existing_profile_id' not in value or 'revision' in value and 'source' not in value):
        error('invalid_vision_source', 'Choose an installed model and, optionally, its Hugging Face repository.')
    _, base = manager._existing_weights(value['existing_profile_id'])
    recommendations = []
    seen = set()
    profiles = list(manager.owner.snapshot['profiles']) + manager.profiles()
    def installed_projector(profile):
        installed = manager.owner.models.get(profile['id'], {})
        bound = installed.get('task_components', {}).get('projector')
        if installed.get('state') != 'ready' or installed.get('hash_verified') is not True or not isinstance(bound, str):
            return False
        path = Path(bound)
        return (path.is_file() and not path.is_symlink()
                and any(c.get('role') == 'projector' and c.get('bytes') == path.stat().st_size
                        for c in profile.get('components') or []))
    profiles.sort(key=lambda p: not installed_projector(p))
    for profile in profiles:
        if (profile.get('deleted') or not weight_identity(manager, base)
                or weight_identity(manager, profile) != weight_identity(manager, base)):
            continue
        engine = profile.get('engine') or ({'id': 'llama.cpp'} if profile.get('origin') == 'imported' and profile.get('kind') == 'chat' else {})
        if engine.get('id') != 'llama.cpp':
            continue
        components = profile.get('components') or []
        projectors = [c for c in components if isinstance(c, dict) and c.get('role') == 'projector']
        if len(projectors) != 1:
            continue
        component = projectors[0]
        if component.get('format') != 'gguf':
            continue
        optional = _bundled_optional(manager, profile, component)
        if profile['id'] == base['id'] and optional is None:
            continue
        if optional is None and not any(all(f.get(k) == component.get(k) for k in ('name', 'sha256', 'bytes')) for f in profile.get('files', [])):
            continue
        if component.get('sha256') in seen:
            continue
        file = _cached_component(manager, profile, component)
        if file is None:
            # A catalog's complete exact pair may point to an immutable public
            # source even before installation. No model bytes are fetched here.
            sources = [hf_file(url) for url in component.get('sources', [])]
            source = next((s for s in sources if s and (not component.get('revision') or s['revision'] == component['revision'])), None)
            if source is None:
                continue
            file = {**source, 'kind': 'huggingface', 'role': 'projector', 'bytes': component['bytes'],
                    'sha256': component['sha256'], 'metadata': None}
            if optional is not None:
                file['catalog_component'] = optional
                # Bounded metadata/stat inspection can truthfully identify a
                # cache candidate on GET; complete verification belongs to the
                # accepted import worker, never this request.
                file = _review_cached_optional(manager, base, file)
        seen.add(component['sha256'])
        recommendations.append(_record(manager, base, file, title=profile.get('title', component['name']),
            license=profile.get('license'), evidence=['The complete weight SHA256 and byte manifest matches this configured vision profile.'],
            known_pair=True, sibling=profile['id'],
            available=profile['id'] if file['kind'] == 'cached_component' and installed_projector(profile)
                and file['path'] == manager.owner.models[profile['id']]['task_components']['projector'] else None))
        if len(recommendations) >= MAX_CANDIDATES:
            break
    if 'source' in value:
        from .model_import_discovery import parse_source, snapshot, published_metadata
        parsed = parse_source({k: v for k, v in value.items() if k != 'existing_profile_id'})
        info, files = snapshot(parsed, transport_factory=manager.owner.artifact_transport_factory)
        remote_weights = {(f['sha256'], f['bytes']) for f in files.values() if f['sha256']}
        if not {tuple(row) for row in weight_identity(manager, base)} <= remote_weights:
            error('vision_repository_mismatch', 'This pinned repository does not contain the exact installed weights. Choose their original repository; no component was selected.', 409)
        license = published_metadata(info, parsed['repo'])['license']
        for file in files.values():
            # The name finds candidates only. It is never compatibility proof.
            if (Path(file['filename']).suffix.lower() != '.gguf' or not re.search(r'mmproj|projector', Path(file['filename']).name, re.I)
                    or not file['sha256'] or type(file['bytes']) is not int or file['bytes'] < 24 or file['sha256'] in seen):
                continue
            if len(recommendations) >= MAX_CANDIDATES:
                break
            seen.add(file['sha256'])
            recommendations.append(_record(manager, base, {**file, 'role': 'projector'}, title=Path(file['filename']).stem,
                license=license, evidence=['The exact installed weight SHA256 and byte identity is present in this immutable repository snapshot.',
                    'The repository component is a candidate. Its architecture and pair support will be inspected during setup.'], known_pair=False))
    known = [r for r in recommendations if r['provenance_status'] == 'exact_weight_pair']
    return {'schema_version': 1, 'existing_profile_id': base['id'], 'existing_profile_revision': base['revision'],
            'recommendations': recommendations, 'selected_recommendation_id': known[0]['id'] if len(known) == 1 else None,
            'source_hint': source_hint(base), 'state': 'available' if recommendations else 'not_found',
            'notice': NOTICE}


def selected(manager, entity, base_id):
    if not isinstance(entity, str) or re.fullmatch('[a-f0-9]{64}', entity) is None:
        error('invalid_vision_recommendation', 'Choose a reviewed vision component.')
    path = manager.root / 'vision-recommendations' / (entity + '.json')
    if path.is_symlink() or not path.is_file():
        error('vision_recommendation_missing', 'Find vision components again before reviewing this choice.', 409)
    with local_file(str(path), allowed_suffixes={'.json'}) as (stream, _):
        raw = stream.read(1 << 20)
        if stream.read(1):
            error('invalid_vision_recommendation', 'The saved vision recommendation exceeds its limit.')
        try:
            record = loads(raw, max_bytes=1 << 20)
        except PersonalError:
            error('vision_recommendation_changed', 'The saved vision recommendation is invalid. Find components again.', 409)
    if type(record) is not dict:
        error('vision_recommendation_changed', 'The saved vision recommendation is invalid. Find components again.', 409)
    if record.get('id') != entity or digest({k: v for k, v in record.items() if k != 'id'}) != entity or record.get('base_id') != base_id:
        error('vision_recommendation_changed', 'The vision recommendation changed. Find components again.', 409)
    base = manager._existing_profile(base_id)
    if base['revision'] != record['base_revision'] or weight_identity(manager, base) != record['weights']:
        error('import_source_changed', 'The existing model changed. Find vision components again.', 409)
    file = deepcopy(record['file'])
    if file.get('catalog_component'):
        _catalog_pair(manager, base, file['catalog_component'])
        if file['kind'] == 'huggingface':
            file = _review_cached_optional(manager, base, file)
        else:
            proof = check_catalog_component(manager, file)
            file['requires_verification'] = proof is None
            if proof is None:
                file.pop('cache_verification', None)
            else:
                file['cache_verification'] = proof
    if file['kind'] == 'cached_component':
        manager._check_existing(file)
    return file, {'id': entity, 'evidence': record['evidence'], 'known_pair': record['known_pair'],
                  'compatibility': 'runtime_verification_required', 'license': record['license'],
                  'license_details': record.get('license_details')}
