"""Home presentation only: ordered Studio references, never execution grants."""
from copy import deepcopy
from uuid import UUID

from .database import decode, encode
from .validation import digest,validate
from .local_python.service import PythonFailure


KEY = 'home'
VERSION = 1
INTERNAL = {
    'chat': ('Start a chat', 'Open a conversation.'),
    'run': ('Run a Function or Agent', 'Choose an existing Function or Agent.'),
}
BUILTINS = (
    ('asr.transcribe', 'Transcribe'),
    ('ocr.document', 'Read text'),
    ('vision.describe', 'Describe image'),
)
KINDS = {'native', 'text', 'function', 'agent', 'workflow'}


def fail(message, *, code='home_invalid', status=422, field=None, revision=None):
    error = PythonFailure(code, status, message)
    if field is not None: error.details = {'field': field}
    if revision is not None: error.current_revision = revision
    raise error


def preset_id(value):
    if not isinstance(value, str): return False
    try:
        parsed = UUID(value)
        return bool(parsed.int and str(parsed) == value)
    except ValueError:
        return False


def refs(value):
    if not isinstance(value, list): fail('Provide an ordered list of Home actions.', field='actions')
    result = []; seen = set()
    for index, item in enumerate(value):
        field = 'actions.' + str(index)
        if (not isinstance(item, dict) or set(item) - {'kind', 'id', 'name','version'}
            or not {'kind', 'id'} <= set(item)
            or not isinstance(item['kind'], str)
            or item['kind'] not in {'internal', 'preset', 'process'}
            or not isinstance(item['id'], str)
            or (item['kind'] == 'internal' and item['id'] not in INTERNAL)
            or (item['kind'] in {'preset','process'} and not preset_id(item['id']))):
            fail('Choose a Studio preset or a supported Home action.', field=field)
        if ('version' in item and item['kind']!='process') or (item['kind']=='process' and (type(item.get('version')) is not int or item['version']<1)):
            fail('Choose an exact saved process version.',field=field+'.version')
        name = item.get('name')
        if name is not None and (not isinstance(name, str) or '\0' in name):
            fail('Enter a shortcut name, or keep its original name.', field=field + '.name')
        name = name.strip() or None if name is not None else None
        identity = item['kind'], item['id']
        if identity in seen: fail('This action is already on Home.', code='home_duplicate', field=field)
        seen.add(identity)
        result.append({'kind': item['kind'], 'id': item['id'], 'name': name,**({'version':item['version']} if item['kind']=='process' else {})})
    return result


def state(connection):
    row = connection.execute('SELECT body FROM experience WHERE id=?', (KEY,)).fetchone()
    if row is None:
        return {'schema_version': VERSION, 'revision': 0, 'actions': None, 'setup_hint_hidden': False}
    saved = decode(row[0])
    if not isinstance(saved, dict) or type(saved.get('schema_version')) is not int or saved['schema_version'] != VERSION:
        fail('This Home layout uses an unsupported version. Open it with the matching splime version; it was not changed.', code='home_layout_unsupported', status=409)
    if (set(saved) != {'schema_version', 'revision', 'actions', 'setup_hint_hidden'}
        or type(saved['revision']) is not int or saved['revision'] < 0
        or type(saved['setup_hint_hidden']) is not bool):
        fail('The saved Home layout could not be read. Its settings were preserved.', code='home_layout_invalid', status=409)
    if saved['actions'] is not None:
        try: checked = refs(saved['actions'])
        except PythonFailure as error:
            raise PythonFailure('home_layout_invalid', 409, 'The saved Home layout could not be read. Its settings were preserved.') from error
        if checked != saved['actions']:
            fail('The saved Home layout could not be read. Its settings were preserved.', code='home_layout_invalid', status=409)
    return saved


def defaults(connection):
    result = [{'kind': 'internal', 'id': key, 'name': None} for key in INTERNAL]
    for task, label in BUILTINS:
        row = connection.execute('SELECT body FROM experience WHERE id=?', ('studio-builtin/' + task,)).fetchone()
        item = decode(row[0]) if row else None
        if not isinstance(item, dict) or not preset_id(item.get('id')):
            fail('The built-in Studio actions are unavailable. Reopen Studio and try again.', code='home_defaults_unavailable', status=409)
        result.append({'kind': 'preset', 'id': item['id'], 'name': label})
    return result


def resolve(connection, ref):
    if ref['kind'] == 'internal':
        title, description = INTERNAL[ref['id']]
        return {**ref, 'title': ref['name'] or title, 'description': description, 'preset_kind': None, 'status': 'ready'}
    if ref['kind']=='process':
        row=connection.execute('SELECT body FROM experience WHERE id=?',('process/revision/'+ref['id']+'/'+str(ref['version']),)).fetchone()
        item=decode(row[0]) if row else None
        version=ref['version'] if isinstance(item,dict) else 0
        return {**ref,'title':ref['name'] or (item or {}).get('name','Unavailable process'),
                'description':'Open this saved process. Starting it is a separate action.',
                'preset_kind':'process','status':'ready' if version else 'missing','version':version or None}
    row = connection.execute('SELECT body FROM experience WHERE id=?', ('studio-preset/' + ref['id'],)).fetchone()
    item = decode(row[0]) if row else None
    kind = None
    if isinstance(item, dict) and type(item.get('config_version')) is int:
        configuration = connection.execute('SELECT json_extract(body,\'$.kind\') FROM experience WHERE id=?', ('studio-version/' + ref['id'] + '/' + str(item['config_version']),)).fetchone()
        kind = configuration[0] if configuration else None
    if not isinstance(item, dict) or kind not in KINDS:
        return {**ref, 'title': ref['name'] or 'Unavailable Studio preset', 'description': 'This preset is unavailable. Remove this shortcut or restore the preset in Studio.', 'preset_kind': None, 'status': 'missing'}
    return {**ref, 'title': ref['name'] or item['name'], 'description': item.get('description', ''),
            'builtin': bool(item.get('builtin') and ref.get('name') == item['name'] == dict(BUILTINS).get(item['builtin'])),
            'preset_kind': kind, 'status': 'archived' if item.get('archived') else 'ready'}


def output(connection, saved, default_refs):
    actions = deepcopy(default_refs if saved['actions'] is None else saved['actions'])
    return {**saved, 'customized': saved['actions'] is not None, 'actions': actions,
            'items': [resolve(connection, ref) for ref in actions], 'defaults': deepcopy(default_refs)}


def home(service, value=None):
    # This initializes only existing Studio sample metadata, as opening Studio
    # does. No model, approval, environment or execution is prepared.
    service.studio.ensure_builtins()
    with service.store.transaction() as connection:
        saved = state(connection)
        default_refs = defaults(connection)
        if value is None: return output(connection, saved, default_refs)
        operation=value.get('operation_id') if isinstance(value,dict) else None
        if operation is not None:
            validate('personal_id',operation)
            row=connection.execute('SELECT body FROM experience WHERE id=?',('home-command/'+operation,)).fetchone()
            if row:
                prior=decode(row[0])
                if prior['digest']!=digest(value):fail('This Home change key belongs to another request.',code='idempotency_conflict',status=409)
                return prior['result']
        if not isinstance(value, dict) or type(value.get('expected_revision')) is not int or value['expected_revision'] < 0:
            fail('Provide the Home revision you edited.', field='expected_revision')
        action = value.get('action')
        if not isinstance(action, str): fail('Choose a supported Home change.', field='action')
        required = {'action', 'expected_revision'}
        if operation is not None:required.add('operation_id')
        if action == 'save': required.add('actions')
        elif action in {'pin', 'unpin'}: required.add('preset_id')
        elif action in {'pin_process','unpin_process'}:required|={'process_id','version'}
        elif action not in {'restore_defaults', 'dismiss_setup'}:
            fail('Choose a supported Home change.', field='action')
        if set(value) != required: fail('Provide only the settings for this Home change.')
        if value['expected_revision'] != saved['revision']:
            fail('Home changed in another tab. Your changes are kept; reload the saved layout before applying them.', code='home_revision_conflict', status=409, revision=saved['revision'])
        changed = deepcopy(saved)
        if action == 'save':
            # Missing/archived references may be retained or restored by Undo.
            # Resolution is presentation only and never substitutes a target.
            changed['actions'] = refs(value['actions'])
        elif action == 'restore_defaults': changed['actions'] = None
        elif action == 'dismiss_setup': changed['setup_hint_hidden'] = True
        else:
            process=action in {'pin_process','unpin_process'}
            entity = value['process_id'] if process else value['preset_id']
            if not preset_id(entity): fail('Choose a Studio preset.', field='preset_id')
            if process:
                if type(value['version']) is not int or value['version']<1:fail('Choose an exact saved process version.',field='version')
                row=connection.execute('SELECT body FROM experience WHERE id=?',('process/revision/'+entity+'/'+str(value['version']),)).fetchone()
                if row is None:fail('This saved process version is unavailable.',code='home_process_unavailable',status=409,field='version')
            current = deepcopy(default_refs if saved['actions'] is None else saved['actions'])
            kind='process' if process else 'preset'
            exists = any(ref['kind'] == kind and ref['id'] == entity for ref in current)
            if action in {'pin','pin_process'} and not exists:
                ref = {'kind': kind, 'id': entity, 'name': None,**({'version':value['version']} if process else {})}
                status = resolve(connection, ref)['status']
                if status != 'ready':
                    fail('Restore this preset in Studio before adding it to Home.' if status == 'archived' else 'This Studio preset is unavailable.', code='home_preset_unavailable', status=409, field='preset_id')
                changed['actions'] = current + [ref]
            elif action=='pin_process' and exists:
                changed['actions']=[{**ref,'version':value['version']} if ref['kind']=='process' and ref['id']==entity else ref for ref in current]
            elif action in {'unpin','unpin_process'} and exists:
                if process and any(ref['kind']=='process' and ref['id']==entity and ref['version']!=value['version'] for ref in current):
                    fail('The Home shortcut points to a different process version. Review the current shortcut before removing it.',code='home_process_version_conflict',status=409,field='version')
                changed['actions'] = [ref for ref in current if ref['kind'] != kind or ref['id'] != entity]
        if changed != saved:
            changed['revision'] += 1
            connection.execute('INSERT INTO experience VALUES(?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body', (KEY, encode(changed)))
        result=output(connection, changed, default_refs)
        if operation is not None:connection.execute('INSERT INTO experience VALUES(?,?)',('home-command/'+operation,encode({'digest':digest(value),'result':result})))
        return result
