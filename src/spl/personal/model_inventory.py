"""Read-only library projection of the existing profiles, imports and cache.

Membership is not readiness. Only known component paths are stat'ed; opening the
library neither reads weights nor discovers files, loads a runtime or uses a
network source. Presentation labels live in the existing experience store.
"""
from copy import deepcopy
from pathlib import Path
import stat

from .local_python.service import PythonFailure


ACTIVE = {'copying', 'downloading', 'verifying', 'setting_up', 'preparing', 'cancelling'}
JOB_FIELDS = ('id', 'operation_id', 'state', 'phase', 'completed_bytes', 'total_bytes',
              'downloaded_bytes', 'download_total_bytes', 'verified_bytes',
              'verification_total_bytes', 'error', 'error_code', 'error_phase',
              'transfer_state', 'end_confirmed', 'created_at')


def _imports(root):
    manager = getattr(root, 'imports', None)
    return deepcopy(list(manager.jobs.values())) if manager else []


def _pending_profile(job):
    """A saved failed/active import remains visible before it has a profile."""
    from .task_catalog import compatible_profile
    review = job.get('review', {})
    task = review.get('task') or 'chat'
    components = []
    for file in review.get('files', []):
        if file.get('kind') == 'cached_component':
            components.append(deepcopy(file['component']))
            continue
        suffix = Path(file.get('filename', '')).suffix.lower().lstrip('.')
        name = file.get('managed_name') or (file.get('role', 'weights') + '.' + suffix if review.get('bundle') or file.get('role') == 'weights' else 'projector.gguf')
        components.append({'role': file.get('role', 'weights'), 'name': name,
                           'format': suffix, 'bytes': file.get('bytes'),
                           'sha256': file.get('sha256'), 'import_id': job['id'],
                           'sources': [file['source']] if file.get('source') else []})
    return compatible_profile({'id': 'import-' + job['id'],
        'title': job.get('name') or next((f.get('filename') for f in review.get('files', []) if f.get('filename')), 'Model import'),
        'kind': 'embedding' if task == 'text.embed' else 'chat' if task == 'chat' else 'task',
        'tasks': {task: {}}, 'origin': 'imported', 'pending_import': True,
        'revision': None, 'license': job.get('license', 'Not provided'), 'languages': [],
        'components': components, 'files': deepcopy(components),
        'bytes': job.get('total_bytes', review.get('total_bytes', 0)),
        'state': job['state'], 'ready_tasks': [], 'qualification': None,
        'engine': review.get('engine') or {'id': 'llama.cpp' if task in {'chat', 'text.embed'} else 'unverified', 'mode': 'resident'},
        'quantization': 'Not inspected', 'compatibility_unknown': True})


def _file(root, component):
    expected = component.get('bytes')
    row = {'role': component.get('role', 'weights'), 'name': component.get('name', ''),
           'bytes': expected, 'optional': bool(component.get('optional')),
           'sha256': component.get('sha256'), 'status': 'unknown', 'saved_bytes': 0,
           'storage_key': ('import:' + component['import_id'] + '/' + component.get('name', '')
                           if component.get('import_id') else component.get('sha256'))}
    if not (component.get('sha256') or component.get('import_id')) or not hasattr(root, '_artifact'):
        return row
    path = root._artifact(component)
    try:
        info = path.stat()
        regular = stat.S_ISREG(info.st_mode)
        row['saved_bytes'] = info.st_size if regular else 0
        row['status'] = ('present' if regular and (expected is None or info.st_size == expected)
                         else 'changed')
    except FileNotFoundError:
        row['status'] = 'missing'
    except OSError:
        row['status'] = 'unavailable'
    return row


def _runtime_present(installed):
    if not installed.get('runtime_path'):
        return False
    try:
        return Path(installed['runtime_path']).is_file()
    except OSError:
        return False


def project(service, profiles):
    """One compatible inventory snapshot, before search/facet/page selection."""
    root = service.local_ai
    owner = getattr(root, 'owner', root)
    with owner.lock:
        installed = deepcopy(getattr(owner, 'models', {}))
        jobs = _imports(owner)
        # Inspect existing owners only; runtime_for() would create a runtime.
        members = owner._members() if hasattr(owner, '_members') else []
        residents = [deepcopy(r.loaded) for r in members if getattr(r, 'loaded', None)]
        loading = {g.get('profile_id') for r in members for g in tuple(getattr(r, 'generations', {}).values())
                   if g.get('state') == 'loading' and not g.get('request_end_confirmed')}
    jobs_by_profile = {(j.get('profile') or {}).get('id') or 'import-' + j['id']: j
                       for j in jobs if j.get('state') != 'deleted'}
    rows = [deepcopy(p) for p in profiles]
    known = {p['id'] for p in rows}
    from .task_catalog import compatible_profile
    for entity, job in jobs_by_profile.items():
        if entity in known: continue
        if job.get('profile'):
            profile=compatible_profile(job['profile'])
            profile.setdefault('state', installed.get(entity, {}).get('state', 'needs_setup'))
            profile.setdefault('ready_tasks', [])
            rows.append(profile)
        else:rows.append(_pending_profile(job))
    experience = getattr(service, 'experience', None)
    labels = experience.read('model-labels', {}) if experience and hasattr(experience, 'read') else {}
    for profile in rows:
        entity = profile['id']; saved = installed.get(entity, {})
        job = jobs_by_profile.get(entity)
        components = [_file(owner, c) for c in profile.get('components', profile.get('files', []))]
        required = [c for c in components if not c['optional']]
        present = [c for c in required if c['status'] == 'present']
        absent = [c for c in required if c['status'] != 'present']
        complete = bool(required) and not absent
        files_status = ('complete' if complete else 'partial' if present or any(c['saved_bytes'] for c in absent) else
                        'unknown' if not required or any(c['status'] in {'unknown', 'unavailable'} for c in absent) else 'missing')
        reasons = []
        if job or profile.get('origin') == 'imported': reasons.append('import')
        if saved and saved.get('state') != 'deleted': reasons.append('saved_record')
        if complete: reasons.append('complete_cache')
        matching = [r for r in residents if r.get('profile_id') == entity]
        if matching: reasons.append('resident')
        profile['display_name'] = labels.get(entity, profile['title'])
        profile['library'] = {'member': bool(reasons), 'reasons': reasons,
            'files_status': files_status, 'components': components,
            'total_bytes': sum(c['bytes'] for c in required) if all(type(c['bytes']) is int for c in required) else None,
            'saved_bytes': sum(c['saved_bytes'] for c in required),
            'missing_bytes': sum(c['bytes'] for c in absent) if all(type(c['bytes']) is int for c in absent) else None,
            'missing_components': absent}
        # Never promote size-only cache evidence to hash verification/readiness.
        tasks = list(profile.get('ready_tasks', [])) if profile.get('state') == 'ready' else []
        if absent: tasks = []
        runtime = _runtime_present(saved)
        if saved.get('runtime_path') and saved.get('placement', 'host') == 'host' and not runtime:tasks=[]
        profile['ready_tasks'] = tasks
        state = ('ready' if tasks else 'importing' if job and job['state'] in ACTIVE or saved.get('state') in ACTIVE or profile.get('state') in ACTIVE else
                 'failed' if job and job['state'] == 'failed' or profile.get('state') == 'failed' else
                 'review_needed' if files_status == 'unknown' else
                 'file_missing' if reasons and absent else 'setup_needed' if complete else
                 'not_added' if not reasons else 'review_needed')
        reason = saved.get('error') or (job or {}).get('error')
        if not reason:
            reason = ('Some required model files are missing or changed.' if state == 'file_missing' else
                      'Availability of some model files could not be checked. Review the file details and permissions.' if state == 'review_needed' else
                      'The files are saved. Set up the runtime and complete the required checks.' if state == 'setup_needed' else
                      'This import has not produced a runnable profile yet.' if profile.get('pending_import') else None)
        profile['readiness'] = {'state': state, 'ready_tasks': tasks,
                                'runtime_present': runtime, 'reason': reason}
        profile['residency'] = {'loaded': bool(matching), 'loading': entity in loading,
            'placements': list(dict.fromkeys(r.get('placement', 'host') for r in matching))}
        formats = list(dict.fromkeys(c.get('format') for c in profile.get('components', []) if c.get('format')))
        profile['variant'] = {'formats': formats, 'quantization': profile.get('quantization'),
                              'parameter_count': profile.get('metadata', {}).get('facts', {}).get('general.parameter_count')}
        if job:
            profile['import_id'] = job['id']
            profile['import_job'] = {k: deepcopy(job[k]) for k in JOB_FIELDS if k in job}
            if job.get('repair'):
                profile['import_job']['repair'] = {k:deepcopy(job['repair'][k]) for k in ('operation_id','component_name','state') if k in job['repair']}
    return rows


def display_name(service, entity, value):
    """Rename only presentation; profiles, pins, approvals and paths stay exact."""
    service.local_python._mutation()
    if (type(value) is not dict or set(value) != {'display_name'} or
            not isinstance(value['display_name'], str) or not 1 <= len(value['display_name'].strip()) <= 100):
        raise PythonFailure('invalid_model_name', 422, 'Use a display name of 1 to 100 characters.')
    root = service.local_ai
    known = {p['id'] for p in root.all_profiles()}
    known.update('import-' + j['id'] for j in _imports(root) if j.get('state') != 'deleted')
    if entity not in known:
        raise PythonFailure('missing_entity', 404, 'Model not found.')
    name = value['display_name'].strip()
    # Existing experience transaction serializes simultaneous presentation edits.
    from .database import decode, encode
    with service.store.transaction() as conn:
        row = conn.execute("SELECT body FROM experience WHERE id='model-labels'").fetchone()
        labels = decode(row[0]) if row else {}
        labels[entity] = name
        conn.execute("INSERT INTO experience VALUES('model-labels',?) ON CONFLICT(id) DO UPDATE SET body=excluded.body", (encode(labels),))
    service.search.invalidate()
    return {'profile_id': entity, 'display_name': name}
