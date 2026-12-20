"""Bounded, metadata-only Hugging Face discovery through the pinned HTTPS transport.

Published facts are not runtime qualification. No model code or tensor contents
are downloaded by this module. Every tree page belongs to one resolved commit.
"""
from pathlib import Path, PurePosixPath
import re
import time
from urllib.parse import parse_qsl, quote, unquote, urlsplit

from .errors import PersonalError
from .model_catalog import ModelError
from .model_import_source import error, metadata_body
from .model_transport import HTTPTransport
from .validation import digest, loads

ORIGIN = 'https://huggingface.co'
REPO = r'[A-Za-z0-9_-][A-Za-z0-9_.-]{0,95}/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,95}'
SHA = r'[a-f0-9]{40}'
DIGEST = r'[a-f0-9]{64}'
SHARD = re.compile(r'^(.*)-(\d{5})-of-(\d{5})(\.(?:gguf|safetensors|bin))$', re.I)
MAX_PAGES = 64
MAX_FILES = 20000
TASKS = {'text-generation': 'chat', 'text2text-generation': 'chat',
         'feature-extraction': 'text.embed', 'sentence-similarity': 'text.embed',
         'text-to-image': 'image.generate', 'image-to-image': 'image.edit',
         'automatic-speech-recognition': 'asr.transcribe', 'text-to-speech': 'tts.speak'}


def relative_path(value):
    return (isinstance(value, str) and 0 < len(value) <= 512 and not value.startswith('/')
            and '\\' not in value and not any(p in {'', '.', '..'} for p in value.split('/'))
            and not any(ord(c) < 32 or ord(c) == 127 for c in value))


def parse_source(value):
    if (type(value) is not dict or set(value) - {'source', 'revision', 'task'} or 'source' not in value
            or not isinstance(value['source'], str) or not 1 <= len(value['source']) <= 2048):
        error('invalid_import_source', 'Paste a Hugging Face model URL or owner/repository.')
    source = value['source'].strip()
    revision = None
    path = None
    kind = 'repository'
    if source.startswith('https://'):
        try:
            u = urlsplit(source)
            if (u.scheme != 'https' or u.netloc != 'huggingface.co' or u.fragment or '\\' in source
                    or any(k != 'download' or v not in {'true', '1'} for k, v in parse_qsl(u.query, keep_blank_values=True))):
                raise ValueError
            parts = u.path.strip('/').split('/')
            if len(parts) < 2:
                raise ValueError
            repo = '/'.join(parts[:2])
            if len(parts) > 2:
                if len(parts) < 4 or parts[2] not in {'tree', 'blob', 'resolve'}:
                    raise ValueError
                revision = unquote(parts[3], errors='strict')
                kind = 'directory' if parts[2] == 'tree' else 'file'
                path = unquote('/'.join(parts[4:]), errors='strict') or None
                if kind == 'file' and path is None:
                    raise ValueError
                if path is not None and not relative_path(path):
                    raise ValueError
        except (ValueError, UnicodeError):
            error('invalid_import_source', 'Use a Hugging Face model, tree or file URL without credentials or private query parameters.')
    else:
        repo = source
    if re.fullmatch(REPO, repo) is None:
        error('invalid_import_source', 'Use owner/repository for a Hugging Face model repository.')
    override = value.get('revision')
    if override is not None:
        if not isinstance(override, str) or not override:
            error('invalid_import_revision', 'Enter a branch, tag or commit, or leave revision empty for the default branch.')
        if revision is not None and override != revision:
            error('import_revision_conflict', 'The URL and advanced revision disagree. Use the same revision or change the source URL.')
        revision = override
    if revision is not None and (not relative_path(revision) or len(revision) > 256 or any(c in revision for c in '?#{~^:*[')):
        error('invalid_import_revision', 'Use a branch, tag or exact commit without revision expressions.')
    task = value.get('task')
    if task is not None:
        from .task_contracts import contract
        if not isinstance(task,str):error('invalid_import_task','Choose one supported task.')
        if task not in {'chat', 'text.embed'}:
            contract(task)
    return {'repo': repo, 'requested_revision': revision, 'path': path, 'scope': kind, 'task': task}


def request_json(url, *, transport_factory, deadline, missing='repository'):
    response = None
    try:
        response = transport_factory().open(url, 0, None, lambda count: None, deadline=deadline)
        code = response.headers.get('x-error-code', '').casefold()
        if response.status in {401, 403} or code == 'gatedrepo':
            error('import_access_required', 'Hugging Face requires repository access. Open the repository to request access or download an authorized local file. Personal public-link import does not send account tokens.', 403)
        if response.status == 404:
            if code == 'revisionnotfound' or missing == 'revision' and code != 'reponotfound':
                error('import_revision_missing', 'This Hugging Face branch, tag or commit is unavailable. Check the revision or analyze the default branch.', 404)
            if code == 'entrynotfound' or missing == 'directory':
                error('import_file_missing', 'This path is absent from the pinned Hugging Face snapshot.', 404)
            error('import_repository_unavailable', 'This repository does not exist or is private. Check its URL and access, or choose an authorized local file.', 404)
        if response.status == 429:
            error('import_metadata_rate_limited', 'Hugging Face limited metadata requests. Wait before analyzing this source again.', 429)
        if response.status != 200:
            error('import_metadata_unavailable', 'Hugging Face metadata is temporarily unavailable. Keep this source and try again.', 502)
        if not response.headers.get('content-type', '').lower().startswith('application/json'):
            error('import_metadata_invalid', 'Hugging Face did not return JSON repository metadata.')
        data = loads(metadata_body(response, deadline=deadline), max_bytes=1 << 20)
        return data, response.headers
    except (OSError, ModelError):
        error('import_metadata_unavailable', 'The Hugging Face metadata connection failed. Check the network and try this source again.', 502)
    except PersonalError:
        error('import_metadata_invalid', 'Hugging Face returned invalid or unbounded JSON repository metadata.')
    finally:
        if response is not None:
            response.close()


def next_page(link, base):
    if not link:
        return None
    # Follow only the same immutable tree endpoint. A Link header is untrusted
    # metadata, never permission to visit another host, revision or resource.
    pages = []
    for item in link.split(','):
        match = re.fullmatch(r'\s*<([^<>]+)>\s*;\s*rel="([a-z ]+)"\s*', item)
        if match is None:
            error('import_metadata_pagination', 'Hugging Face returned unsupported pagination metadata.')
        if 'next' in match[2].split():
            pages.append(match[1])
    if len(pages) > 1:
        error('import_metadata_pagination', 'Hugging Face returned ambiguous pagination metadata.')
    if not pages:
        return None
    url = pages[0]
    u, expected = urlsplit(url), urlsplit(base)
    try:
        query = parse_qsl(u.query, keep_blank_values=True, max_num_fields=8)
        if (u.scheme != 'https' or u.netloc != 'huggingface.co' or u.path != expected.path or u.fragment
                or len({k for k, _ in query}) != len(query) or set(k for k, _ in query) - {'recursive', 'expand', 'limit', 'cursor'}
                or dict(query).get('recursive') != 'true' or dict(query).get('expand') != 'false'
                or not dict(query).get('cursor') or len(url) > 4096):
            raise ValueError
    except ValueError:
        error('import_metadata_pagination', 'Hugging Face pagination left the pinned repository tree.')
    return url


def snapshot(parsed, *, transport_factory=HTTPTransport):
    deadline = time.monotonic() + 45
    repo, requested = parsed['repo'], parsed['requested_revision']
    url = ORIGIN + '/api/models/' + repo
    if requested is not None:
        url += '/revision/' + quote(requested, safe='')
    # Explicit expansion avoids a potentially huge unpaginated siblings list.
    fields = ('sha', 'author', 'cardData', 'config', 'pipeline_tag', 'library_name', 'gated', 'gguf')
    url += '?' + '&'.join('expand=' + field for field in fields)
    info, _ = request_json(url, transport_factory=transport_factory, deadline=deadline,
                           missing='revision' if requested else 'repository')
    if not isinstance(info, dict) or not isinstance(info.get('sha'), str) or re.fullmatch(SHA, info['sha']) is None:
        error('import_revision_unproven', 'Hugging Face did not confirm an exact commit for this source.')
    revision = info['sha']
    if requested is not None and re.fullmatch(SHA, requested) and revision != requested:
        error('import_revision_unproven', 'Hugging Face did not confirm the requested exact commit.')
    base = ORIGIN + '/api/models/' + repo + '/tree/' + revision
    url = base + '?recursive=true&expand=false&limit=1000'
    files, seen = {}, set()
    for _ in range(MAX_PAGES):
        if url in seen:
            error('import_metadata_pagination', 'Hugging Face repeated a metadata page; no incomplete file list was accepted.')
        seen.add(url)
        rows, headers = request_json(url, transport_factory=transport_factory, deadline=deadline)
        if not isinstance(rows, list) or len(rows) > 1000:
            error('import_metadata_invalid', 'Hugging Face returned an invalid repository tree page.')
        for row in rows:
            if not isinstance(row, dict) or row.get('type') not in {'file', 'directory'} or not relative_path(row.get('path')):
                error('import_metadata_invalid', 'Hugging Face returned an invalid repository path.')
            if row['type'] == 'directory':
                continue
            name = row['path']
            if name in files:
                error('import_metadata_pagination', 'Hugging Face repeated a repository file; no ambiguous list was accepted.')
            lfs = row.get('lfs')
            lfs = lfs if isinstance(lfs, dict) else {}
            sha = lfs.get('oid', lfs.get('sha256'))
            sha = sha if isinstance(sha, str) and re.fullmatch(DIGEST, sha) else None
            size = lfs.get('size', row.get('size'))
            size = size if type(size) is int and 0 <= size <= 9007199254740991 else None
            files[name] = {'kind': 'huggingface', 'repo': repo, 'revision': revision, 'filename': name,
                           'bytes': size, 'sha256': sha, 'role': 'weights', 'metadata': None,
                           'source': ORIGIN + '/' + repo + '/resolve/' + revision + '/' + quote(name, safe='/')}
            if len(files) > MAX_FILES:
                error('import_metadata_limit', 'This repository exceeds the metadata file limit. Use a smaller repository or a verified local file.')
        url = next_page(headers.get('link'), base)
        if url is None:
            return info, files
    error('import_metadata_limit', 'This repository exceeds the metadata page limit. No partial variant list was accepted.')


def label(value, limit=256):
    return value if isinstance(value, str) and 0 < len(value) <= limit and not any(ord(c) < 32 for c in value) else None


def published_metadata(info, repo):
    card = info.get('cardData')
    card = card if isinstance(card, dict) else {}
    config = info.get('config')
    config = config if isinstance(config, dict) else {}
    license = card.get('license')
    if isinstance(license, list) and len(license) <= 16 and all(label(v) for v in license):
        license = ' / '.join(license)
    architectures = config.get('architectures')
    architecture = label(config.get('model_type'))
    if architecture is None and isinstance(architectures, list) and len(architectures) == 1:
        architecture = label(architectures[0])
    pipeline=label(info.get('pipeline_tag'))
    return {'title': label(card.get('model_name')) or repo.split('/')[1],
            'publisher': label(info.get('author')) or repo.split('/')[0],
            'pipeline_tag': pipeline, 'task': TASKS.get(pipeline),
            'architecture': architecture, 'library': label(info.get('library_name')),
            'license': label(license), 'license_status': 'Declared by repository; not verified by the catalog' if label(license) else 'Unknown; review the repository license before importing',
            'gated': info.get('gated') if isinstance(info.get('gated'), (bool, str)) else None,
            'fit': None, 'runtime_self_test': 'NOT_RUN'}


def cache_status(file, cache):
    if cache is None or file['sha256'] is None or file['bytes'] is None:
        return 'unknown'
    # Presence is deliberately not hash verification and does not promise reuse.
    paths = (Path(cache) / 'models' / 'blobs' / file['sha256'],
             Path(cache) / (file['sha256'] + PurePosixPath(file['filename']).suffix.lower()))
    for path in paths:
        try:
            if not path.is_symlink() and path.is_file() and path.stat().st_size == file['bytes']:
                return 'present_unverified'
        except OSError:
            return 'unknown'
    return 'not_present'


def discover_hf(value, *, cache=None, transport_factory=HTTPTransport):
    parsed = parse_source(value)
    info, all_files = snapshot(parsed, transport_factory=transport_factory)
    repo, revision = parsed['repo'], info['sha']
    metadata = published_metadata(info, repo)
    files = all_files
    if parsed['scope'] == 'directory' and parsed['path']:
        files = {k: v for k, v in files.items() if k.startswith(parsed['path'] + '/')}
        if not files:
            error('import_file_missing', 'This folder is absent or empty in the pinned repository snapshot.', 404)
    if parsed['scope'] == 'file' and parsed['path'] not in files:
        error('import_file_missing', 'This file is absent from the pinned repository snapshot.', 404)
    groups = {}
    components = []
    for name, file in sorted(files.items()):
        suffix = PurePosixPath(name).suffix.lower()
        if suffix not in {'.gguf', '.safetensors', '.onnx', '.pt', '.bin', '.ckpt'}:
            continue
        base = PurePosixPath(name).name.lower()
        if any(token in base for token in ('mmproj', 'projector')):
            components.append({**file, 'role': 'projector'})
            continue
        match = SHARD.fullmatch(name)
        key = match[1] + match[4].lower() if match else name
        groups.setdefault(key, []).append(file)
    variants = []
    for key, weights in sorted(groups.items()):
        issues = []
        warnings = []
        def issue(code, message):
            issues.append({'code': code, 'message': message})
        format = PurePosixPath(key).suffix.lower()[1:]
        names = [f['filename'] for f in weights]
        split = [SHARD.fullmatch(n) for n in names]
        if any(split):
            expected = int(split[0][3])
            if (not 1 < expected <= 99999 or len(weights) != expected
                    or [int(m[2]) for m in split] != list(range(1, expected + 1))
                    or any(int(m[3]) != expected for m in split)):
                issue('import_shards_missing', 'This variant is missing shards or has inconsistent shard numbering. The complete matching set is required.')
            if format != 'gguf':issue('import_shards_unsupported', 'This sharded format needs a supported task adapter contract; no individual shard can be installed as a model.')
        if any(f['bytes'] is None or f['bytes'] < 24 or f['sha256'] is None for f in weights):
            issue('import_digest_unavailable', 'The repository must advertise a SHA256 and byte size for every weight file. Choose a verified local file instead.')
        task = parsed['task'] or metadata['task']
        if format != 'gguf':
            issue('import_adapter_required', 'This format needs a supported task adapter and its exact required components. Choose Task adapter bundle; a weight filename does not establish runtime compatibility.')
        elif task not in {None, 'chat', 'text.embed'}:
            issue('import_bundle_required', 'This task needs a supported adapter contract and required encoder/VAE components. Choose Task adapter bundle.')
        # A repository architecture claim cannot prove a GGUF architecture.
        # Missing tensor facts remain unknown until bounded post-transfer inspection.
        projectors = [c for c in components if PurePosixPath(c['filename']).parent == PurePosixPath(key).parent]
        if projectors:
            if format == 'gguf' and task in {None, 'chat', 'text.embed'}:
                # Projectors are optional for text inputs. Their presence must
                # neither block a separate text model nor select vision weights
                # by proximity; only the chosen complete GGUF set is imported.
                warnings.append({'code': 'import_projector_not_selected',
                                 'message': 'This download includes the selected weights for text inputs only. Projector files are not selected or downloaded. Vision support and matching projector weights remain unverified.'})
            else:
                issue('import_components_ambiguous', 'This folder contains projector components. Their matching weights and required runtime are unverified. Choose a supported adapter contract; no projector was selected automatically.')
        selected_files = [{**f, 'cache_status': cache_status(f, cache)} for f in weights]
        total = sum(f['bytes'] for f in weights) if all(f['bytes'] is not None for f in weights) else None
        cache_known = all(f['cache_status'] == 'not_present' for f in selected_files)
        quant = re.search(r'(?:^|[-_.])((?:I?Q|TQ|MXFP|NVFP)[0-9][A-Za-z0-9_]*|BF16|F16|F32)(?=[.-]|$)', PurePosixPath(key).name, re.I)
        can_preview = not issues
        pinned = {'repo': repo, 'revision': revision, **({'filenames':names} if len(names)>1 else {'filename':names[0]})}
        if parsed['task']:
            pinned['task'] = parsed['task']
        variants.append({'id': digest({'repo': repo, 'revision': revision, 'files': names}),
                         'title': str(PurePosixPath(key).with_suffix('')), 'format': format,
                         'quantization': quant[1].upper() if quant else None, 'quantization_status': 'Filename label; not verified from tensors' if quant else 'Unknown',
                         'files': selected_files, 'components': projectors, 'total_bytes': total,
                         'new_bytes': total if cache_known else None, 'reused_bytes': 0 if cache_known else None,
                         'cache_candidate_bytes': sum(f['bytes'] for f in selected_files if f['cache_status'] == 'present_unverified'),
                         'fit': None, 'recommendation': None, 'can_preview': can_preview, 'issues': issues, 'warnings': warnings,
                         'pinned_source': pinned if can_preview else None, 'runtime_self_test': 'NOT_RUN'})
    selected = None
    if parsed['scope'] == 'file':
        selected = next((v['id'] for v in variants if parsed['path'] in [f['filename'] for f in v['files']]), None)
    else:
        supported = [v for v in variants if v['can_preview']]
        if len(supported) == 1:
            selected = supported[0]['id']
    top_issues=[]
    if not variants:top_issues.append({'code':'import_format_unsupported','message':'No supported model weight variants were found in this source. Choose a supported file or Task adapter bundle.'})
    elif parsed['scope']=='file' and selected is None:top_issues.append({'code':'import_format_unsupported','message':'The selected file is not a supported model weight variant. Choose a model variant or a supported adapter bundle.'})
    return {'schema_version': 1, **parsed, 'revision': revision,
            'source_url': ORIGIN + '/' + repo + '/tree/' + revision + ('/' + quote(parsed['path'], safe='/') if parsed['scope'] == 'directory' and parsed['path'] else ''),
            'metadata': metadata, 'variants': variants, 'selected_variant_id': selected,
            'file_count': len(all_files), 'analysis_state': 'complete',
            'notice': 'Metadata only. This review is pinned to one commit. Architecture, memory fit and runtime readiness remain unverified until file inspection and qualification.',
            'issues':top_issues}
