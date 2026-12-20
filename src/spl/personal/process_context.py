"""Explicit owner selection connecting an existing conversation to a process.

Selection is presentation context, never execution or a management grant. Existing
conversation rows and experience receipts provide persistence and atomic CAS.
"""
from copy import deepcopy

from .database import decode, encode
from .validation import validate, digest
from .local_python.service import PythonFailure


def failure(code, message, status=422):
    raise PythonFailure(code, status, message)


def empty():
    return {'schema_version': 1, 'revision': 0, 'process_id': None,
            'version': None, 'run_id': None, 'output': None}


def selection(chats, entity, body=None):
    if body is None:
        with chats.lock:
            return deepcopy(chats._read(entity).get('workspace', empty()))
    chats.service.local_python._mutation()
    fields = {'operation_id', 'expected_revision', 'process_id', 'version', 'run_id', 'output'}
    if not isinstance(body, dict) or set(body) != fields:
        failure('invalid_schema', 'Choose a process, saved version and optional run result.')
    validate('personal_id', body['operation_id'])
    if type(body['expected_revision']) is not int or body['expected_revision'] < 0:
        failure('invalid_schema', 'Use the current workspace selection revision.')
    for field in ('process_id', 'run_id'):
        if body[field] is not None:
            validate('personal_id', body[field])
    version = body['version']
    if version is not None and (type(version) is not int or version < 1):
        failure('invalid_schema', 'Choose a positive saved version.')
    output = body['output']
    if output is not None and (not isinstance(output, str) or not output or len(output) > 200):
        failure('invalid_schema', 'Choose an existing public result.')
    if body['process_id'] is None and any(body[k] is not None for k in ('version', 'run_id', 'output')):
        failure('invalid_schema', 'A result must identify its process.')
    if output is not None and body['run_id'] is None:
        failure('invalid_schema', 'A result must identify its accepted run.')
    request = {'chat_id': entity, **body}
    key = 'process-workspace/operation/' + body['operation_id']
    with chats.lock:
        # Read a receipt before re-validating mutable availability; an accepted
        # selection is still identifiable when its source later becomes missing.
        with chats.store.transaction() as c:
            row = c.execute('SELECT body FROM experience WHERE id=?', (key,)).fetchone()
            if row:
                prior = decode(row[0])
                if prior['digest'] != digest(request):
                    failure('idempotency_conflict', 'This key belongs to another selection.', 409)
                return deepcopy(prior['result'])
        saved = chats._read(entity)
        current = saved.get('workspace', empty())
        if current['revision'] != body['expected_revision']:
            failure('revision_conflict', 'The selected process changed in another tab. Both drafts are kept.', 409)
        value = {k: deepcopy(body[k]) for k in ('process_id', 'version', 'run_id', 'output')}
        if value['process_id'] is not None:
            item = chats.service.processes.get(value['process_id'], version)
            value['process_name'] = item['name']
            if value['run_id'] is not None:
                run = chats.service.processes.run(value['run_id'])
                snap = run['snapshot']
                if snap['process_id'] != value['process_id'] or version is not None and snap['process_version'] != version:
                    failure('process_context_mismatch', 'This run belongs to another process or saved version.', 409)
                value['version'] = snap['process_version']
                if output is not None and output not in snap['public_outputs']:
                    failure('process_output_missing', 'This public result is absent from the selected run.', 404)
        result = {'schema_version': 1, 'revision': current['revision'] + 1, **value}
        saved['workspace'] = result
        with chats.store.transaction() as c:
            # A single transaction accepts the selection and its stable receipt.
            chats._save(saved, c)
            c.execute('INSERT INTO experience VALUES(?,?)',
                      (key, encode({'digest': digest(request), 'result': result})))
        return deepcopy(result)
