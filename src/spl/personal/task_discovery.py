"""Read-only suggestions for a task. A match is never an execution grant."""
import re
from copy import deepcopy

from .errors import PersonalError
from .local_python.service import PythonFailure
from .model_catalog import ModelError
from .search.normalize import tokens
from .task_terms import label_match
from .validation import digest
from .process_graph import checked_assignment


PROOF_VERSION=11
# Keep the v11 wire shape. A prior interpretation of the same words must
# never re-authorize a hidden choice after the grammar has changed.
_READING_REVISION=3


def safe_label(value):
    # No schema defaults, examples, arbitrary descriptions or file paths.
    text = str(value)
    if re.search(r'[/\\]|(?i:secret|password|bearer |token=|sk-\w{12})', text):
        return 'Private operation'
    return ' '.join(text.split())[:120]


def ports(schema):
    return {safe_label(k): v.get('type', 'unknown') for k,v in schema.items() if isinstance(v,dict)}


def project(service, operation):
    op = operation
    from .remote_profiles import external
    kind = op['kind']
    props = op['inputs'].get('properties', {})
    result = {k:op[k] for k in ('kind','entity','version','profile','task','available','state') if k in op}
    result.update(name=safe_label(op['name']), inputs=ports(props), required=list(map(safe_label,op['inputs'].get('required',[]))),
                  outputs=ports(op['outputs']), rights={'mcp':'manual Studio only','function':'approved code','agent':'approved tools',
                  'process':'all saved steps','text':'local inference','native':'local inference'}[kind],
                  effects=op.get('side_effects',kind in ('agent','process')), measured_seconds=None,
                  memory_bytes=None, creation_cost='generation, owner review and verification required')
    if kind=='mcp':
        result.update(available=False,loads_models=False)
    if kind == 'function':
        result['dependencies'] = len(op['requirements'][0].get('dependencies',[]))
        result['model_access'] = bool(op.get('model_access'))
        result['loads_models']=result['model_access']
        if op.get('model_access'):
            result['allowance']={k:op['model_access'][k] for k in ('calls','tokens') if k in op['model_access']}
    if kind == 'process':
        item = service.processes.get(op['entity'],op['version'])
        plan = service.processes._plan(item['graph'],op['entity'])
        children = list(plan['operations'].values())
        def ready(child):
            if child['kind']=='mcp' or not child['available'] or external(child.get('profile')):return False
            if child['kind'] in ('native','text'):
                return service.local_ai.model(child['profile'])['state']=='ready'
            if child['kind']=='agent':
                from .task_creation import check_delegate
                try:check_delegate(child['definition_identity'])
                except PythonFailure:return False
            return True
        result['operations']=[safe_label(v['name']) for v in children]
        result['allowance']=dict(item['graph']['budgets'])
        result.update(steps=len(children),effects=any(v.get('side_effects',v['kind']=='agent') for v in children),
                      available=all(ready(v) for v in children),
                      loads_models=any(v.get('profile') or v.get('model_access') or v['kind']=='agent' for v in children))
    if kind=='text' and external(op['profile']):
        result.update(available=False,rights='manual Studio only',effects=True,loads_models=False)
    elif kind in ('text','native'):
        profile = service.local_ai.profile(op['profile'])
        state = service.local_ai.model(op['profile'])
        result.update(available=state['state']=='ready', state=state['state'], loads_models=True,
                      quantization=safe_label(profile.get('quantization','')), weight_bytes=profile.get('bytes'))
    if kind=='agent':result['loads_models']=True
    for name in ('purpose','period','units'):
        if op.get(name):result[name]=safe_label(op[name])
    result['key'] = digest(result)[:20]
    from .task_lineage import file_ports
    result['file_ports']=list(file_ports(op))
    from .task_lineage import table_output
    from .task_shapes import shape
    if table_output(op):result['table_output']=True
    if shape(op):result['contract']=deepcopy(shape(op))
    return result


def match(need, item, name_match=None):
    terms = set(tokens(need['goal']))
    if not terms and need['goal'].strip() and not need.get('recommendation'):return None
    label = ' '.join([item['name'],item.get('task',''),item.get('purpose','')])
    overlap,same = name_match or label_match(need['goal'],label.strip())
    wanted = set(need.get('outputs',[]))
    outputs = set(item['outputs']) - {'json_text'}
    unknown = [k for k in ('period','units','purpose') if need.get(k) and item.get(k) != need[k]]
    if terms and not overlap and not (wanted.intersection(outputs)-{'result','text'}) and item['key'] != need.get('recommendation'):
        return None
    exact = same and bool(terms) and not unknown and wanted and wanted <= outputs
    return {**item, 'match':('broader' if outputs - wanted else 'exact') if exact else 'partial',
            'verify':unknown or ([] if exact else ['purpose and input mapping']),
            'extra_outputs':sorted(outputs-wanted) if wanted else [],
            'score':overlap + 10*int(bool(exact)) + 20*int(item['key']==need.get('recommendation'))}


def binding_issues(operation, row, fields, previous, *, proposing=False):
    """The same schema checks as the graph editor, without exposing values."""
    schema=operation['inputs']
    props=schema.get('properties',{})
    args=row['bindings']
    issues=[dict(kind='missing',port=k) for k in sorted(set(schema.get('required',[]))-set(args))]
    for name,value in args.items():
        if name not in props:
            issues.append(dict(kind='unexpected',port=name))
            continue
        if 'field' in value and operation['kind'] in ('agent','text') and name=='task':
            issues.append(dict(kind='filePrompt',port=name))
            continue
        try:
            checked_assignment(value,props[name],fields,previous,name)
        except PythonFailure:
            issues.append(dict(kind='wrongType',port=name,expected=props[name].get('type','unknown')))
    output=row.get('output') or next(iter(operation['outputs']),None)
    if not output or not operation['outputs'].get(output):
        issues.append(dict(kind='outputMissing',port=output or 'result'))
    from .task_lineage import issues as lineage
    if not proposing:
        issues.extend(lineage(operation,row,fields,previous=previous))
    return issues


def offered(page,key):
    """Only cards displayed by this page can be chosen, never the search cache."""
    return next((item for group in ('items','remembered') for item in page.get(group,())
                 if item['key']==key and item['available']),None)


def discover(service,need,revision,*,offset=0,limit=8,stage=None,query=None,known=(),exact=None,policy=None,prior_snapshot=None,prior_evidence=None,prior_count=None):
    """Count the current filter separately from all known usable alternatives."""
    candidates=[];identities=[];usable=set();complete=True;remembered=[]
    from .task_enrichment import available, generation, snapshot, evaluate
    enriched=exact is None and policy in (None,2) and available()
    extra={};narrow={};ranks={};stamp=None
    index=None; pins={};evidence={};old_evidence=prior_evidence or {}
    scope=digest([PROOF_VERSION,_READING_REVISION,revision,need,service.store.installation_id,service.store.project_id,
                  service.store.owner_id,2 if enriched else 1])
    review_required=False
    excluded=False
    known=set(known)
    if policy not in (None,1,2) or policy==2 and not enriched:
        complete=False
    try:
        from .remote_profiles import external
        if enriched:
            version=generation(service)
            stamp,extra,narrow,pins,index=snapshot(service,need['goal'],query,version)
            if not old_evidence and stamp!=prior_snapshot:known.clear()
        for key in service.processes.operation_index():
            if external(key.get('profile')):continue
            if key.get('profile') and service.local_ai.model(key['profile'])['state']!='ready':
                continue
            if key['kind']=='agent':
                agent=service.agents.get(key['entity'])
                if agent['state']!='approved':continue
                op=service.processes._describe(key)
            else:
                op=service.processes._describe(key)
            if op['state'] in ('draft','deleted','revoked'):continue
            try:
                item=project(service,op)
            except PythonFailure as exc:
                if op['kind']!='process' or exc.code not in ('mcp_revoked','remote_profile_unavailable','task_parameter_conflict',
                        'process_schema_mismatch','process_operation_version','process_port_missing'):raise
                # This exact process cannot be selected. Still pin its absence
                # in the search proof so unrelated local work stays available.
                identities.append([digest(key),exc.code])
                continue
            identities.append([item['key'],digest(op.get('definition_identity',{}))])
            if exact is not None and exact not in (item['key'],item['name']):continue
            entity=item.get('entity') if item['kind']=='function' else None
            doc=index.documents.get('function:'+entity) if index and entity else None
            label=' '.join([item['name'],item.get('task',''),item.get('purpose','')])
            goal=evaluate(need['goal'],label,doc)
            view=evaluate(query,label,doc) if query is not None else goal
            original=match(need,item,goal.name)
            if exact is not None and not original:original=match({'goal':''},item)
            filtered=match({'goal':query},item,view.name) if query is not None else original
            conflict=goal.conflict or goal.uncertain
            filter_conflict=query and (view.conflict or view.uncertain)
            purpose_hit=extra.get(entity) if not original and goal.reason else None
            additional=(narrow.get(entity) if query is not None else purpose_hit) if not filtered and view.reason else None
            if not (filtered or original or purpose_hit or additional or item['key'] in known):
                # Explain exclusions without returning those operations as selectable.
                if query is None and goal.conflict and item['available']:
                    excluded=True
                continue
            candidate=original or {**item,'match':'partial','score':0,'verify':['purpose and input mapping'],
                                   'extra_outputs':sorted(set(item['outputs'])-set(need.get('outputs',[]))-{'json_text'})}
            if additional or purpose_hit:
                candidate['match_reason']=(additional or purpose_hit)[1]
                if additional:
                    ranks[item['key']]=additional[0]
            if conflict or filter_conflict:
                if (goal if conflict else view).uncertain:
                    candidate['scope_uncertain']=True
                    issue=(goal if conflict else view).issue
                    if issue:candidate['condition_issue']=issue
                else:
                    candidate['scope_conflict']='goal' if conflict else 'filter'
                if candidate['available']:candidate['match']='partial'
            if stage:
                row,fields,previous=stage
                if op['kind']=='text':op=service.processes._describe({**key,'bindings':row['bindings']})
                issues=binding_issues(op,row,fields,previous,proposing=True)
                from .task_ports import supports_output
                if not supports_output(op,row.get('requested_output')):
                    issues.append(dict(kind='outputMissing',port=row['expected']))
                if 'depends' not in row and row.get('parameters'):
                    from .task_ports import purpose
                    explicit={}
                    for p in row['parameters']:
                        if p['scope']!=row['id'] or p['consumers']:continue
                        candidates_by_port={name:purpose(p,op,name) for name,spec in op['inputs']['properties'].items()
                                            if spec.get('type')==p['type']}
                        matches=[n for n,b in candidates_by_port.items() if b=='contract']
                        if len(matches)==1:
                            issues=[v for v in issues if v['kind']!='missing' or v['port']!=matches[0]]
                        else:
                            for name,b in candidates_by_port.items():
                                if b!='conflict':explicit.setdefault(name,[]).append(dict(parameter=p['id']))
                            if not any(b!='conflict' for b in candidates_by_port.values()):
                                issues.append(dict(kind='parameterConflict',port=p['label']))
                    if explicit:
                        candidate['sources']=explicit
                        issues=[v for v in issues if v['kind']!='missing' or not explicit.get(v['port'])]
                if 'depends' in row:
                    from .task_outline import candidates as compatible_sources
                    sources=compatible_sources(op,row,fields,previous,row.get('parameters',[]))
                    candidate['sources']=sources
                    issues=[v for v in issues if v['kind']!='missing' or not sources.get(v['port'])]
                    for p in row.get('parameters',[]):
                        if p['scope']!=row['id'] or p['consumers']:continue
                        parts={s.get('part','value') for choices in sources.values() for s in choices
                               if s.get('parameter')==p['id']}
                        if 'value' not in parts or p.get('operator_input') and 'operator' not in parts:
                            issues.append(dict(kind='parameterConflict',port=p['label']))
                    if any(len(v)>1 for v in sources.values()):candidate['match']='partial'
                from .task_lineage import issues as lineage,independent
                if fields and row.get('_sole') and independent(op,row):
                    candidate.update(file_free=True,match='partial')
                issues.extend(lineage(op,row,fields,candidate.get('sources'),previous))
                if op['kind']=='agent':
                    from .task_creation import check_delegate
                    try:check_delegate(op['definition_identity'])
                    except PythonFailure:issues.append(dict(kind='rights',port=''))
                if issues:
                    candidate.update(match='incompatible',available=False,issues=issues)
                candidate['selected_output']=row.get('output') or next(iter(item['outputs']),None)
            key_id=item['key']
            # Browsing and compatible types permit inspection. They do not
            # establish purpose, and cannot grant a capability to create.
            fresh=[]
            if original and original['score']>0:
                fresh.append(('name',goal.criteria))
            elif purpose_hit:
                fresh.append((goal.reason,goal.criteria))
            if query and query.strip() and not filter_conflict and not conflict:
                if filtered and filtered['score']>0:
                    fresh.append(('name',view.criteria))
                elif additional:
                    fresh.append((view.reason,view.criteria))
            if enriched:
                from .task_enrichment import reasons
                identity=identities[-1][1]
                card,projection=pins.get(entity,(None,None))
                prior=old_evidence.get(key_id,{})
                if prior.get('identity')!=identity:
                    prior={}
                if prior.get('scope')!=scope:
                    # Pre-v11 filter features belong to another grammar. They
                    # cannot authorize actions, even with an identical card.
                    prior={'review':True} if prior and 'reasons' not in prior else {}
                if candidate['available'] and not conflict:
                    causes=reasons(scope,prior,fresh,doc,projection)
                    if causes is None or prior.get('review'):
                        complete=False
                        review_required=True
                        evidence[key_id]=dict(scope=scope,identity=identity,review=True)
                    elif causes:
                        evidence[key_id]=dict(scope=scope,identity=identity,card=card,
                                              projection=projection,reasons=causes)
                        usable.add(key_id)
                        if not fresh and not any(r[0]=='name' for r in causes):
                            candidate['match_reason']=causes[0][0]
            elif candidate['available'] and (fresh or key_id in known) and not conflict:
                usable.add(key_id)
            if filtered or additional:candidates.append(candidate)
            elif key_id in usable and len(remembered)<limit:remembered.append(candidate)
        if enriched and (not available() or version!=generation(service)):
            complete=False
    except (PythonFailure, PersonalError, ModelError, OSError):
        complete=False
    def order(v):
        # Keep a reliable reason from another filter without letting it
        # override a conflict in this view. Sort the entire set before slicing.
        if not v['available']:tier=3
        elif v.get('scope_conflict'):tier=2
        elif v.get('scope_uncertain') or stage and v['key'] not in usable:tier=1
        else:tier=0
        return tier,ranks.get(v['key'],-1),-v['score'],v['kind'] in ('text','native'),v['key']
    candidates.sort(key=order)
    if not complete:
        usable.update(known)
        evidence={**old_evidence,**evidence}
    adjusted = complete and prior_count is not None and prior_count>len(candidates) and offset>=len(candidates)
    if adjusted:
        offset=max(0,(len(candidates)-1)//limit*limit)
    proof=digest([revision,need,query,offset,sorted(identities),sorted(usable)]) if complete else None
    if proof and stage and excluded and not candidates:
        proof=digest([proof,'conflict'])
    result={'status':('incomplete' if not complete else candidates[0]['match'] if candidates else 'absent'),
            'proof':proof,'items':candidates[offset:offset+limit],'count':len(candidates),'has_more':offset+limit<len(candidates)}
    if stage:
        if excluded and not candidates and complete:result['suppressed']='conflict'
        if adjusted:
            result['page_changed'] = True
        result.update(known=sorted(usable),usable_count=len(usable),offset=offset)
        if query is not None:result.update(query=query,remembered=remembered)
    if enriched:
        result.update(policy=2,info_snapshot=stamp,evidence=evidence,proof_version=PROOF_VERSION)
        if review_required:result['review_required']=True
        if proof:
            ordered=[[v['key'],v.get('match_reason'),v['match'],v['available']] for v in candidates]
            result['proof']=digest([f'task-discovery/{PROOF_VERSION}',scope,proof,evidence,limit,ordered,
                                    result['items'],result.get('remembered',[])])
    elif stage:
        result['proof_version']=PROOF_VERSION
        if proof:
            result['proof']=digest([f'task-discovery/{PROOF_VERSION}',scope,proof,limit,
                                    result['items'],result.get('remembered',[])])
    return result
