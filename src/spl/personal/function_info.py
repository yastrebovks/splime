"""Owner-only, revisioned documentation for an exact local Function version."""
import ast
import json
import os
import re
import unicodedata

from spl.fleet.inference import has_content
from .errors import PersonalError
from .local_python.service import PythonFailure
from .validation import canonical, utc_now

FORMAT = 'personal.function-info/1'
FIELDS = {'summary', 'inputs', 'outputs', 'examples'}


def enabled():
    return os.environ.get('SPL_FUNCTION_INFO') == '1'


def invalid():
    raise PythonFailure('function_info_invalid', 422, 'Check the description, port names and length limits.')


def clean(value, size, *, required=True):
    if type(value) is not str:
        invalid()
    value = ' '.join(value.split())
    if (required and not value) or len(value) > size or any(unicodedata.category(c) in ('Cc','Cf','Cs') for c in value):
        invalid()
    return value


def outputs(f):
    schema = f.get('output_schema') or {}
    return {'result': schema, 'json_text': {'type':'string'},
            **{'result.'+key: spec for key,spec in schema.get('properties',{}).items()}}


def checked(f, body, approved, *, historical=False):
    if type(body) is not dict or set(body) != FIELDS:
        invalid()
    result = dict(summary=clean(body['summary'],600,required=approved), examples=[])
    for side, allowed in [('inputs', f['input_schema']['properties']), ('outputs', outputs(f))]:
        if type(body[side]) is not dict or not body[side].keys() <= allowed.keys():
            invalid()
        result[side] = {k:clean(v,240) for k,v in body[side].items()}
    if type(body['examples']) is not list or len(body['examples']) > 3:
        invalid()
    for example in body['examples']:
        if type(example) is not dict or set(example) != {'label','expected'}:
            invalid()
        result['examples'].append({key:clean(value,160) for key,value in example.items()})
    # Never re-interpret a historical receipt using a new publication rule.
    if approved and not historical:
        supplied=[result['summary'],*result['inputs'].values(),*result['outputs'].values()]
        supplied.extend(v for example in result['examples'] for v in example.values())
        if not all(map(has_content,supplied)):
            invalid()
    return result


def hints(node, inputs, output):
    """Only metadata already validated by source_signature and literal docstrings."""
    from .source_signature import annotation
    lines = (ast.get_docstring(node) or '').strip().splitlines()
    summary, warnings = [], []
    result = dict(inputs={},outputs={},examples=[])
    for line in lines:
        if not line.strip() or line.lstrip().startswith(':'):
            break
        summary.append(line.strip())
    def offer(field, value, limit):
        value = ' '.join(value.split())
        if not value:
            warnings.append(field + ':empty')
            return
        if len(value) > limit:
            warnings.append(field + ':truncated')
        try:
            return clean(value[:limit], limit)
        except PythonFailure:
            warnings.append(field + ':unsupported')

    result['summary'] = offer('summary', ' '.join(summary), 600) or '' if summary else ''
    def port(side, name, value):
        key = side + '.' + name
        if name in result[side]:
            warnings.append(key + ':duplicate')
            return
        text = offer(key, value, 240)
        if text:
            result[side][name] = text

    for line in lines:
        match = re.fullmatch(r':param\s+(\w+):\s*(.*)',line.strip())
        if match:
            name, value = match.groups()
            if name in inputs:
                port('inputs', name, value)
            else:
                warnings.append(name[:80])
        if line.strip().startswith(':return:'):
            port('outputs','result',line.strip()[8:])
    for side, specs in [('inputs',inputs), ('outputs',{'result':output or {}})]:
        for name, spec in specs.items():
            for part in spec.get('allOf',[]):
                if isinstance(part.get('description'),str):
                    port(side, name, part['description'])
    origin = 'unknown'
    if output:
        origin = 'inferred'
        if node.returns is not None:
            try:
                if annotation(node.returns)==output:
                    origin = 'declared'
            except (ValueError,TypeError,SyntaxError,RecursionError,OverflowError):
                pass  # unsupported return annotation, inferred dictionary only
    return dict(body=result,warnings=warnings,origin=origin)


def suggestion(f):
    nodes=[n for n in ast.parse(f['source']).body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))
           and n.name==f['entrypoint']]
    if len(nodes)!=1:
        return dict(body=None,warnings=['ambiguous_entrypoint'],origin='unknown')
    return hints(nodes[0],f['input_schema']['properties'],f.get('output_schema'))


def verified(f, raw, revision):
    try:
        card=json.loads(raw)
        if (type(card) is not dict or set(card)!=FIELDS | {'format','local_version_id','function_ref',
                'revision','state','visibility','provenance','created_at'} or card['format']!=FORMAT
                or card['local_version_id']!=f['id'] or card['function_ref']!=f['function_ref']
                or type(card['revision']) is not int or card['revision']!=revision
                or card['visibility']!='local' or card['provenance']!='owner_reviewed'
                or card['state'] not in ('approved','draft','withdrawn') or len(raw.encode())>16384):
            return None
        body={k:card[k] for k in FIELDS}
        if body==checked(f,body,card['state']=='approved',historical=True):
            return card
    except (ValueError,TypeError,RecursionError,PythonFailure,PersonalError):
        return None


def head(conn,f):
    row=conn.execute("""SELECT h.edit,h.active,v.body FROM function_info_heads h
          JOIN function_info_versions v ON v.entity=h.entity AND v.revision=h.edit WHERE h.entity=?""",
          (f['id'],)).fetchone()
    return (row[0],row[1],verified(f,row[2],row[0])) if row else (0,None,None)


def read(p, entity):
    if not enabled():
        return {'enabled':False}
    with p.store.transaction() as conn:
        f=p.functions.get(entity,conn)
        if 'function_ref' not in f or f['state']=='deleted':
            invalid()
        revision,active,card=head(conn,f)
        current=card
        if active and active!=revision:
            raw=conn.execute('SELECT body FROM function_info_versions WHERE entity=? AND revision=?',(entity,active)).fetchone()
            current=verified(f,raw[0],active) if raw else None
        doc,excluded=projection(f,current,'lexical',active=active)
        head_id=conn.execute("""SELECT id FROM function_versions WHERE function_id=?
                    AND json_extract(body,'$.state')='approved' ORDER BY rowid DESC LIMIT 1""",(f['function_id'],)).fetchone()
        visibility=dict(palette=bool(doc and head_id and head_id[0]==entity),
                        task=bool(doc and os.environ.get('SPL_TASK_ENRICHMENT')=='1'),excluded=excluded)
        recovery=None
        edit_state=card['state'] if card else None
        if card and edit_state=='withdrawn' and not any(card[k] for k in FIELDS):
            # Only the direct predecessor can back this withdrawal. A blank
            # draft, a missing row or a damaged pin is a hard history boundary.
            row=conn.execute("SELECT body FROM function_info_versions WHERE entity=? AND revision=?",
                             (entity,revision-1)).fetchone()
            prior=verified(f,row[0],revision-1) if row else None
            if prior and any(prior[k] for k in FIELDS):
                # Keep the field-only recovery API for merging a local buffer.
                recovery={k:prior[k] for k in FIELDS}
                if len(canonical({**card,**recovery}))>16384:
                    # Editable content is an actual validated historical revision.
                    # Availability and optimistic locking always use the head.
                    card=prior
    proposal=suggestion(f)
    return dict(enabled=True, format=FORMAT, local_version_id=entity, function_ref=f['function_ref'],
                revision=revision, active=active, edit_state=edit_state, card=card, recovery=recovery, damaged=bool(revision and not card),
                inputs=f['input_schema'], input_order=f['input_order'], outputs=outputs(f),
                suggestion=proposal, code_state=f['state'], visibility=visibility)


def change(p, entity, command):
    p._mutation()
    if not enabled():
        raise PythonFailure('function_info_disabled',409,'Local Function descriptions are disabled.')
    fields={'operation_id','format','function_ref','expected_revision','action'}
    if type(command) is not dict or command.get('action') not in ('approve','save','withdraw'):
        invalid()
    action=command['action']
    if (set(command)!=fields | (set() if action=='withdraw' else {'body'})
            or command['format']!=FORMAT or type(command['expected_revision']) is not int):
        invalid()
    request=dict(command,kind='function_info',entity=entity)
    with p.lock, p.store.transaction() as conn:
        f=p.functions.get(entity,conn)
        if 'function_ref' not in f or f['function_ref']!=command['function_ref'] or f['state']=='deleted':
            invalid()
        if p._prior(conn,request):
            stored=conn.execute('SELECT revision,body FROM function_info_versions WHERE entity=? AND operation_id=?',
                                (entity,command['operation_id'])).fetchone()
            if not stored or not (prior:=verified(f,stored[1],stored[0])):
                invalid()
            return prior
        revision,active,previous=head(conn,f)
        if command['expected_revision']!=revision:
            raise PythonFailure('function_info_changed',409,'Another editor saved a revision. Compare it before saving again.')
        if action=='approve' and f['state']!='approved':
            raise PythonFailure('function_info_unapproved',409,'Approve the code separately before indexing its description.')
        state={'save':'draft','approve':'approved','withdraw':'withdrawn'}[action]
        body=(({k:previous[k] for k in FIELDS} if previous else dict(summary='',inputs={},outputs={},examples=[])) if action=='withdraw'
              else checked(f,command['body'],action=='approve'))
        revision+=1
        card=dict(body,format=FORMAT,local_version_id=entity,function_ref=f['function_ref'],revision=revision,
                  state=state,provenance='owner_reviewed',visibility='local',created_at=utc_now())
        if action=='approve':
            doc,omitted=projection(f,card,'lexical',active=revision)
            if not doc or omitted:
                error = PythonFailure('function_info_private',422,'Remove private fields before approval or keep a draft.')
                if omitted:
                    error.details = {'field': omitted[0]}
                raise error
        raw=canonical(card)
        if len(raw)>16384:
            if action!='withdraw':
                raise PythonFailure('function_info_size',422,'Description including metadata exceeds 16 KiB.')
            card.update(summary='',inputs={},outputs={},examples=[])
            raw=canonical(card)
        p._record(conn,request,entity)
        conn.execute('INSERT INTO function_info_versions(entity,revision,operation_id,body) VALUES(?,?,?,?)',
                     (entity,revision,command['operation_id'],raw.decode()))
        active={'save':active,'approve':revision,'withdraw':None}[action]
        conn.execute("""INSERT INTO function_info_heads VALUES(?,?,?) ON CONFLICT(entity)
                        DO UPDATE SET edit=excluded.edit,active=excluded.active""",(entity,revision,active))
    p.service.search.invalidate()
    return card


def active_cards(service, functions=None, *, connection=None):
    """Resolve only exact active revisions in the same Personal snapshot."""
    if not enabled():
        return {}
    if connection is None:
        with service.store.transaction() as c:
            return active_cards(service, functions, connection=c)
    rows={r[0]:r[1:] for r in connection.execute("""
        SELECT v.entity,v.revision,v.body,v.generation FROM function_info_heads h
        JOIN function_info_versions v ON v.entity=h.entity AND v.revision=h.active""")}
    if not rows:
        return {}
    allowed=(functions.values() if functions is not None
             else service.local_python.functions.search_versions(connection,heads=False))
    result={}
    for f in allowed:
        if f['id'] not in rows or f['state']!='approved':
            continue
        rev,raw,generation=rows[f['id']]
        card=verified(f,raw,rev)
        if card and card['state']=='approved':
            result[f['id']]=(f,card,generation)
    return result


# A conservative exclusion filter on top of a closed projection. It cannot prove
# that arbitrary owner text is public. These documents never leave Personal.
_PRIVATE=re.compile(r'[/\\@<>{}=]|\b(?:secret|password|authorization|bearer|token|api[_ -]?key|sk-\w+|пароль|токен)\b',re.I)


_LOCAL_NOTATION=re.compile(r"(?<![\w./])(?:xlsx/csv|csv/xlsx|руб/кг|n\s*(?:>=|<=)\s*\d+)(?![\w./])",re.I)


def projection(f,card,audience,*,active):
    """Return the public projection and only field codes for omissions."""
    if (not card or card['function_ref']!=f['function_ref'] or card['local_version_id']!=f['id']
            or f['state']!='approved' or card['state']!='approved'
            or active!=card['revision'] or audience not in ('lexical','embedding')):
        return None,['inactive']
    def sensitive(text):
        checked=_LOCAL_NOTATION.sub(' ', text) if audience=='lexical' else text
        return bool(_PRIVATE.search(checked))
    if sensitive(card['summary']) or _PRIVATE.search(f['name']):
        return None,['summary']
    doc=dict(id='function:'+f['id'],kind='function',title=f['name'],description=card['summary'],facets={})
    excluded=[]
    if audience=='lexical':
        fields=[*f['input_order'],*outputs(f)]
        for side in ('inputs','outputs'):
            for key,value in card[side].items():
                if sensitive(value):
                    excluded.append(side+':'+key)
                else:
                    fields.append(value)
        aliases=[]
        for value in fields:
            if not sensitive(value):
                aliases.extend([value,value.replace('_',' ')])
        doc['aliases']=' '.join(dict.fromkeys(' '.join(aliases).split()))
        if '_' in doc['description']:
            doc['description']=' '.join(dict.fromkeys((doc['description']+' '+doc['description'].replace('_',' ')).split()))
    return doc,excluded


def project_function_info(f,card,audience):
    return projection(f,card,audience,active=card['revision'])[0]
