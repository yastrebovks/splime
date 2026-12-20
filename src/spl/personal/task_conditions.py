"""Reviewed parameters. The planner never chooses a version or authorizes execution."""
from copy import deepcopy
import math
import re

from jsonschema import Draft202012Validator

from .local_python.service import PythonFailure
from .plan_checks import Issues, SAFE
from .validation import digest

NAME={'type':'string','pattern':'^[a-zA-Z_][a-zA-Z_0-9]{0,63}$'}
TEXT={'type':'string','minLength':1,'maxLength':128}
TYPES={int:'integer',float:'number',str:'string',bool:'boolean'}
LINK={'type':'object','additionalProperties':False,'required':['step','input'],
      'properties':{'step':NAME,'input':NAME,'part':{'enum':['value','operator']}}}
PARAMETERS={'type':'array','maxItems':32,'items':{'type':'object','additionalProperties':False,
    'required':['id','scope','label','type','value','consumers'],
    'properties':{'id':NAME,'scope':NAME,'subject':TEXT,'result':TEXT,'population':TEXT,'selector':{'type':'object','additionalProperties':False,
        'required':['field','operator','value','source'],'properties':{'field':TEXT,'operator':{'enum':['gt','lt','le','ge']},
        'value':{'type':'number'},'source':NAME}},'label':TEXT,'unit':TEXT,'type':{'enum':list(TYPES.values())},
        'value':{'type':['integer','number','boolean','string'],'maxLength':256},
        'operator_input':{'type':'boolean'},'operator':{'enum':['lt','le','gt','ge','eq','ne']},'effect':{'enum':['include','exclude','suppress','reject']},
        'consumers':{'type':'array','items':LINK,'maxItems':32,'uniqueItems':True}}}}
VALID=Draft202012Validator(PARAMETERS)
from .task_numbers import BOUND, TOKEN, parse, size


def conflict(key='',port=''):
    exc=PythonFailure('task_parameter_conflict',409,'Review the condition and its operation input before running.')
    exc.details={'condition':key,'input':port}
    raise exc


def same(a,b):
    return type(a) is type(b) and a==b


def public(record):
    fields=PARAMETERS['items']['properties']
    return {k:deepcopy(v) for k,v in record.items() if k in fields}


def validate(records,rows):
    if not VALID.is_valid(records):conflict()
    ids=set()
    occupied=set()
    for r in records:
        key=r['id']
        if key in ids or r['scope'] not in rows or TYPES.get(type(r['value']))!=r['type']:conflict(key)
        if type(r['value']) is float and not math.isfinite(r['value']):conflict(key)
        if r.get('subject')=='presentation.decimals':
            if (isinstance(rows,dict) and rows[r['scope']].get('role') not in ('report',None) or type(r['value']) is not int
                    or not 0<=r['value']<=15 or r.get('effect') or r.get('operator')):conflict(key)
        ids.add(key)
        for link in r['consumers']:
            pair=link['step'],link['input']
            if pair in occupied or pair[0] not in rows or link.get('part','value') not in r:conflict(key)
            occupied.add(pair)


def legacy(plan,previous,language):
    """Migrate an explicit cardinality rule. Never identify a port by its spelling."""
    rule=plan.get('requirements',{}).get('group_rule','')
    n=size(rule)
    if n is None:
        if rule:conflict('group_rule')
        return []
    if previous:
        return [dict(public(previous),value=n)]
    rows=plan['steps']
    links=[]
    candidates=[s for s in rows if s.get('role')=='compute'] or [s for s in rows if s.get('role')=='compare'] or rows
    if len(candidates)>1:
        refs=[s for s in candidates if 'group_rule' in s.get('condition_refs',[])]
        # A legacy untyped stage can be the sole data consumer alongside
        # explicitly separate training and presentation stages. It still
        # requires a compatible count port before execution.
        untyped=[s for s in candidates if not s.get('role')]
        if (not refs and candidates is rows and len(untyped)==1 and
                all(s.get('role') in (None,'report','chart','train','evaluate') for s in rows) and
                any('field' in b for b in untyped[0]['bindings'].values())):
            refs=untyped
        candidates=refs
    if len(candidates)!=1:conflict('group_rule')
    scope=candidates[0]['id']
    return [dict(id='group_rule',subject='count',label={'ru':'Минимум наблюдений','de':'Mindestanzahl der Beobachtungen'}.get(language,'Minimum observations'),
                 type='integer',value=n,scope=scope,unit='count',operator='lt',effect='suppress',consumers=links)]


def prepare(plan,previous,edition,language,*,source='proposal'):
    rows={r['id']:r for r in plan['steps']}
    prior={p['id']:p for p in previous}
    parameters=deepcopy(plan.get('parameters',[]))
    if not VALID.is_valid(parameters):conflict()
    ids={p['id'] for p in parameters}
    for key,r in prior.items():
        if key not in ids and key!='group_rule' and r['scope'] in rows:
            parameters.append(public(r))
    if not any(p['id']=='group_rule' for p in parameters):
        parameters.extend(legacy(plan,prior.get('group_rule'),language))
    validate(parameters,rows)
    result=[]
    for p in parameters:
        old=prior.get(p['id'])
        if old and any(old.get(k)!=p.get(k) for k in ('type','scope','unit','effect','operator_input','subject','result','population','selector')):conflict(p['id'])
        if (old and old.get('operator')!=p.get('operator') and old.get('consumers')
                and not any(x.get('part')=='operator' for x in old['consumers'])):conflict(p['id'])
        if old and not p['consumers']:p['consumers']=deepcopy(old['consumers'])
        if old and any(link not in p['consumers'] for link in old['consumers']):conflict(p['id'])
        changed=not old or public(old)!=p
        record=dict(p,revision=edition if changed else old['revision'],status='proposed',
                    source=source if changed else old['source'])
        if old:
            for key in ('origin','lexeme','evidence','predicate'):
                if key in old:record[key]=deepcopy(old[key])
        if p['id']=='group_rule':
            record['subject']='count'
            if p['value']!=size(plan.get('requirements',{}).get('group_rule','')) or p.get('operator')!='lt' or p.get('effect')!='suppress':conflict(p['id'])
        if 'operator' in p:record['inclusive']=p['operator'] in ('le','ge','eq')
        for link in p['consumers']:
            part=link.get('part','value')
            sid,name=link['step'],link['input']
            if sid not in rows:conflict(p['id'],name)
            bindings=rows[sid]['bindings']
            current=bindings.get(name)
            if current and (set(current)!={'value'} or not (same(current['value'],p[part]) or
                    old and link in old['consumers'] and same(current['value'],old.get(part)))):
                conflict(p['id'],name)
            bindings[name]={'value':p[part]}
        result.append(record)
    if 'parameters' in plan:plan['parameters']=[public(r) for r in result]
    return result


def propose(plan,context,language):
    try:
        from .task_numbers import visibility
        from .task_intent import FORMAT,REPORT,formatting
        from .task_numbers import AMOUNT
        prior=context.get('parameters',[])
        lang=(language or {}).get('response_language')
        owner=context.get('requirement_sources',{}).get('owner',[])
        if not context.get('previous_plan'):
            for clause in (part for msg in owner for part in re.split(r'(?<=[.!?;])\s+|\n',msg)):
                if FORMAT.search(clause) and REPORT.search(clause) and AMOUNT.search(clause):
                    try:fmt=formatting(dict(plan=plan,dialogue=language,conditions=plan.get('parameters',[])),clause,AMOUNT.findall(clause))
                    except ValueError:conflict()
                    if 'create' in fmt:plan.setdefault('parameters',[]).append(fmt['create'])
                    elif fmt.get('reason'):conflict()
        result=prepare(plan,prior,context.get('edition',0)+1,lang)
        for p in result:
            if p['id']!='group_rule':continue
            for msg in reversed(owner):
                try:rule=visibility(msg)
                except ValueError:continue
                if rule:
                    if rule['minimum']==p['value']:
                        p['predicate']=dict(rule,stage=p['scope'],result=p.get('result',p['scope']))
                    break
        return result
    except PythonFailure as exc:
        if exc.code!='task_parameter_conflict':raise
        issues=Issues(plan)
        issues.add('parameter_conflict','$.parameters','Use a single compatible source for each input of the current stage.')
        issues.check()


def comparable(record):
    # The original count suppression contract predates explicit subject metadata.
    # Normalize only for comparisons, never rewrite a signed historical snapshot.
    result=public(record)
    if (result.get('id')=='group_rule' and result.get('unit')=='count'
            and result.get('effect')=='suppress' and result.get('operator')=='lt'):
        result.setdefault('subject','count')
    return result


def changes(plan,old,new):
    before={r['id']:r for r in old}
    delta=[]
    affected=set()
    for r in new:
        prev=before.get(r['id'])
        if prev and comparable(prev)==comparable(r):continue
        delta.append(dict(id=r['id'],before=prev and public(prev),after=public(r)))
        affected.update(x['step'] for x in r['consumers'])
        affected.add(r['scope'])
    for key in before.keys()-{r['id'] for r in new}:
        prev=before[key]
        delta.append(dict(id=key,before=public(prev),after=None))
        affected.add(prev['scope'])
        affected.update(x['step'] for x in prev['consumers'])
    modified={p['id'] for p in delta}
    for row in plan['steps']:
        if modified.intersection(row.get('condition_refs',[])):affected.add(row['id'])
        if affected.intersection(row.get('depends',[])) or any(
                b.get('step',{}).get('id') in affected for b in row['bindings'].values()):
            affected.add(row['id'])
    return dict(items=delta,affected=sorted(affected))


def stage(task,plan,records):
    task['parameter_changes']=changes(plan,task.get('conditions',[]),records)
    task['conditions']=records


def remove_literal_limits(plan,records):
    """Keep a mutable maximum in one place, including on first edit of older plans."""
    for record in records:
        if not record.get('unit') or not re.fullmatch(r'limit\d+',record['id']):continue
        literal=re.escape(str(record['value']))+r'\s+'+re.escape(record['unit'])
        pattern=re.compile(r'\s+(?:(?:длиной\s+)?(?:до|не более)|up to|of at most)\s+'+literal+r'(?!\w)',re.I)
        changes={}
        for row in plan['steps']:
            for k in ('goal','expected'):
                before=row[k]
                after=pattern.sub('',before)
                if after and before!=after:
                    changes[before]=after
                    row[k]=after
        terms=plan.get('requirements',{})
        if changes and 'deliverables' in terms:
            terms['deliverables']=[changes.get(t,t) for t in terms['deliverables']]


def edit(task,body,*,internal=False):
    from .task_intent import address, DECIMALS
    records=[public(p) for p in task.get('conditions',[])]
    patch=body.get('patch')
    if not isinstance(patch,dict) or not patch or set(patch)-{'value','operator','consumers'}:conflict()
    record=next((r for r in records if r['id']==body.get('parameter')),None)
    if internal and 'create' in body:
        if record:conflict(body['parameter'])
        record=deepcopy(body['create'])
        if record.get('subject')!=DECIMALS:conflict()
        records.append(record)
    if not record:conflict()
    if internal and (body['edition']!=task['edition'] or body['target']!=address(record)):conflict(record['id'])
    patch=deepcopy(patch)
    if 'expected' in body and not same(body['expected'],record['value']):conflict(record['id'])
    if 'unit' in body and body['unit']!=record.get('unit'):conflict(record['id'])
    if 'value' in patch and record['type'] in ('integer','number'):
        try:patch['value']=parse(patch['value'],integer=record['type']=='integer')
        except ValueError:conflict(record['id'])
        if record['type']=='number':patch['value']=float(patch['value'])
    plan=deepcopy(task['plan'])
    remove_literal_limits(plan,[record])
    if 'operator' in patch and not (record.get('operator_input') and not record['consumers'] or
            any(x.get('part')=='operator' for x in record['consumers'])):conflict(record['id'])
    if record['id']=='group_rule' and 'value' in patch:
        if type(patch['value']) is not int or patch['value']<0:conflict(record['id'])
        terms=plan['requirements']
        terms['group_rule']=BOUND.sub(lambda m:m[0][:m.start(1)-m.start()]+str(patch['value']),terms['group_rule'])
    previous=task.get('conditions',[])
    if internal and 'qualifier' in body and body['qualifier']!=record.get('selector'):
        if record['id']!='group_rule':conflict()
        for link in record['consumers']:
            target=next(r for r in plan['steps'] if r['id']==link['step'])
            if target['bindings'].pop(link['input'],None)!={'value':record[link.get('part','value')]}:conflict()
        previous=[r for r in previous if r['id']!=record['id']]
        record['consumers']=[]
        record['label']=body['label']
        record.update(population='filtered',selector=body['qualifier'])
        plan['requirements']['group_rule']=body['rule_text']
    record.update(deepcopy(patch))
    plan['parameters']=records
    revision=task['edition']+1
    result=prepare(plan,previous,revision,task['dialogue']['response_language'],source='owner')
    if 'value' in patch:
        current=next(p for p in result if p['id']==record['id'])
        if current['id']=='group_rule':
            from .task_numbers import visibility
            rule=body.get('predicate') if internal else None
            if rule and visibility(rule['fragment'],known=True)!=rule:conflict(record['id'])
            if not rule:rule=dict(action='show',operator='ge',threshold=patch['value'],minimum=patch['value'],
                domain='integer',unit='count',inclusive=True,keep_count=True,missing='preserve',visible='ge')
            if rule['minimum']!=patch['value']:conflict(record['id'])
            current['predicate']=dict(rule,stage=current['scope'],result=current.get('result',current['scope']))
        current.update(lexeme=str(body['patch']['value']),origin=body.get('origin','form'))
    return plan,result


def identity(step):
    return {k:step[k] for k in ('entity','kind','version','profile','task') if k in step}


def complete(record):
    parts={c.get('part','value') for c in record['consumers']}
    needs_operator=record.get('operator_input')
    return 'value' in parts and (not needs_operator or 'operator' in parts)


def attach(task,graph):
    records=task.get('conditions') or []
    outputs=graph.get('task_context',{}).get('policy',{}).get('outputs',{})
    if not records and not outputs:return
    context=graph.setdefault('task_context',{'dialogue':task.get('dialogue') or {'response_language':'en'}})
    rows={s['id']:s for s in graph['steps']}
    pins={}
    if outputs:
        if task.get('accepted')!=task['edition']:conflict()
        for sid,guard in outputs.items():
            if sid not in rows:conflict(sid)
            pins[sid]=identity(rows[sid])
        context['policy']['output_contract']=digest(outputs)
    for r in records:
        if not complete(r) or r['status']!='accepted' or task.get('accepted')!=task['edition']:
            conflict(r['id'])
        for link in r['consumers']:
            sid=link['step']
            if sid not in rows:conflict(r['id'],link['input'])
            pins[sid]=identity(rows[sid])
    context.update(parameters=deepcopy(records),edition=task['edition'],pins=pins)
    context['contract']=digest({k:context[k] for k in ('parameters','edition','pins')})
    check(graph)


def check(graph,inputs=None):
    ctx=graph.get('task_context',{})
    policy=ctx.get('policy',{})
    outputs=policy.get('outputs',{})
    if 'output_contract' in policy:
        if digest(outputs)!=policy['output_contract']:conflict()
        choices={r['id']:identity(r) for r in graph['steps']}
        if any(choices.get(sid)!=ctx.get('pins',{}).get(sid) for sid in outputs):conflict()
    elif any(g.get('selection') for g in outputs.values()):conflict()
    if 'parameters' not in ctx:return {}
    rows={s['id']:s for s in graph['steps']}
    fields={f['id']:f.get('default') for f in graph['fields']}
    if inputs is not None:fields.update(inputs)
    items=ctx['parameters']
    if (not isinstance(items,list) or not all(isinstance(p,dict) for p in items)
            or not isinstance(ctx.get('pins'),dict) or type(ctx.get('edition')) is not int
            or ctx.get('contract')!=digest({k:ctx[k] for k in ('parameters','edition','pins')})):conflict()
    validate([public(p) for p in items],rows)
    effective={}
    for p in items:
        if (p.get('status')!='accepted' or not complete(p) or type(p.get('revision')) is not int
                or p['revision']>ctx['edition']):conflict(p['id'])
        if p['id']=='group_rule':
            if p.get('predicate') and p['predicate']['minimum']!=p['value']:conflict(p['id'])
            if size(ctx.get('requirements',{}).get('group_rule',''))!=p['value']:conflict(p['id'])
        for link in p['consumers']:
            sid,name=link['step'],link['input']
            step=rows[sid]
            b=step['bindings'].get(name,{})
            expected=p[link.get('part','value')]
            actual=fields.get(b['field']) if 'field' in b else b.get('value')
            if not same(actual,expected) or identity(step)!=ctx['pins'].get(sid):
                conflict(p['id'],sid+'.'+name)
            effective.setdefault(sid,{})[name]=actual
    return effective


def verify_snapshot(snapshot):
    graph=snapshot.get('graph',{})
    flat=snapshot.get('expanded_graph',graph)
    outputs=flat.get('task_context',{}).get('policy',{}).get('outputs',{})
    if flat.get('task_context') and any(f['type']=='file' for f in flat.get('fields',[])):
        from .task_lineage import check_graph
        config={s['id']:s for s in snapshot['config']['steps']}
        for row in flat['steps']:
            sid=row['id']
            if sid not in config or row['bindings']!=config[sid]['bindings']:conflict(sid)
        check_graph(flat,{k:v['operation'] for k,v in snapshot['process_steps'].items()})
    if not outputs and 'effective_parameters' not in snapshot and not any(g.get('task_context',{}).get('parameters') for g in (graph,flat)):return
    check(graph,snapshot['inputs'])
    checked=check(flat,snapshot['inputs'])
    if digest(checked)!=digest(snapshot.get('effective_parameters',{})):conflict()
    if outputs or any(p.get('evidence') for p in flat.get('task_context',{}).get('parameters',[])):
        from .task_ports import check_operations
        check_operations(flat,{k:v['operation'] for k,v in snapshot['process_steps'].items()})
    config={s['id']:s for s in snapshot['config']['steps']}
    for sid,guard in graph.get('task_context',{}).get('policy',{}).get('outputs',{}).items():
        if outputs.get(sid)!=guard:conflict(sid)
    for row in flat.get('steps',[]):
        sid=row['id']
        if not outputs.get(sid,{}).get('method'):continue
        op=snapshot['process_steps'][sid]['operation']
        if (sid not in config or config[sid]['bindings']!=row['bindings'] or
                any(config[sid].get(k)!=v for k,v in identity(row).items() if k!='version') or
                op.get('version')!=row.get('version')):conflict(sid)
    for sid,ports in checked.items():
        if sid not in config:conflict(sid)
        pin=flat['task_context']['pins'][sid]
        if any(config[sid].get(k)!=v for k,v in pin.items() if k!='version'):conflict(sid)
        if snapshot.get('process_steps') and snapshot['process_steps'][sid]['operation'].get('version')!=pin.get('version'):conflict(sid)
        for k,v in ports.items():
            b=config[sid]['bindings'].get(k,{})
            value=snapshot['inputs'].get(b['field']) if 'field' in b else b.get('value')
            if not same(v,value):conflict(sid,k)


def signature(graph,step):
    ctx=graph.get('task_context',{})
    sid=step['id']
    params=[comparable(r) for r in ctx.get('parameters',[]) if any(c['step']==sid for c in r['consumers'])]
    req=dict(ctx.get('requirements',{}))
    for r in ctx.get('parameters',[]):req.pop(r['id'],None)
    # Unknown unscoped changes invalidate conservatively. Titles and edition IDs never do.
    guard=ctx.get('policy',{}).get('outputs',{}).get(sid,{})
    return dict(parameters=params,requirements=req,**({'output':guard} if guard.get('method') else {}),role=ctx.get('stages',{}).get(sid),
                language=ctx.get('dialogue') if step['kind'] in ('text','agent') else None)


def subset(task,body):
    """An owner can isolate a reviewed subset. Never accept new operations or output text."""
    original=task['plan']
    selected=body.get('steps')
    if not isinstance(selected,dict) or not selected or not set(selected)<{r['id'] for r in original['steps']}:conflict()
    rows=[]
    prior=set()
    for step in original['steps']:
        if step['id'] not in selected:continue
        deps=selected[step['id']]
        if (not isinstance(deps,list) or not all(isinstance(s,str) and s in prior for s in deps)
                or len(deps)!=len(set(deps)) or 'depends' not in step or step['bindings']):conflict()
        expected=[k for k in step['depends'] if k in selected]
        if task.get('policy') and (deps!=expected or (step['depends'] and not deps)
                                   or (step.get('role')!='report' and deps!=step['depends'])):conflict()
        row=dict(deepcopy(step),depends=deps)
        if step.get('role')=='report' and deps!=step['depends'] and task.get('policy'):
            # A summary of a subset must not promise deferred outputs.
            lang=task['dialogue']['response_language']
            subset={'ru':('Подготовить отчёт по выбранным этапам','Сводка по выбранным результатам.',' Число исключённых строк и причины.'),
                    'en':('Report the selected stages','Summary of selected results.',' Counts and reasons for excluded records.'),
                    'de':('Ausgewählte Schritte zusammenfassen','Zusammenfassung der ausgewählten Ergebnisse.',' Anzahl und Gründe ausgeschlossener Zeilen.')}
            if lang in subset:
                row['goal'],row['expected'],details=subset[lang]
                if re.search(r'причин|reasons?|Gründe',step.get('expected',''),re.I):
                    evidence=[r['id'] for r in original['steps'] if r.get('role') in ('prepare','compute') and
                              re.search(r'причин|reason|Gründe',r.get('expected',''),re.I)]
                    if not set(evidence).intersection(deps):conflict()
                    row['expected']+=details
        rows.append(row)
        prior.add(step['id'])
    plan=dict(deepcopy(original),steps=rows)
    plan.setdefault('requirements',{})['deliverables']=list(dict.fromkeys(r['expected'] for r in rows))
    records=deepcopy(task.get('conditions',[]))
    scopes=body.get('scopes',{})
    if not isinstance(scopes,dict) or set(scopes)-{r['id'] for r in records}:conflict()
    for p in records:
        scope=scopes.get(p['id'],p['scope'])
        if not isinstance(scope,str) or scope not in prior or p['consumers']:conflict(p['id'])
        p.update(scope=scope,revision=task['edition']+1,source='owner',status='proposed')
    return plan,records

# Normalize unambiguous comparisons from the owner's words, independently of
# stage prose. A model can supply the target and label but never the operand.
_COMPARISONS={
    'le':r'<=|≤|не (?:больше|более|выше|дороже|позже)|at most|no (?:more|later) than|up to',
    'ge':r'>=|≥|не (?:меньше|менее|ниже|дешевле|раньше)|at least|no less than',
    'lt':r'<|меньше|менее|ниже|дешевле|раньше|under|below|less than|fewer than|cheaper than',
    'gt':r'>|больше|более|выше|дороже|позже|over|above|more than|greater than',
    'ne':r'!=|≠|не равн[оаы]?|not equal to',
    'eq':r'==|равн[оаы]?|ровно|exactly|equal to'}
_COMPARISON=re.compile('(?:'+'|'.join('(?P<'+name+'>'+pattern+')' for name,pattern in _COMPARISONS.items())+
                       r')\s*(?P<amount>'+TOKEN+r')(?![\w]|[.,]\d)',re.I)


def comparisons(statements):
    found=[]
    for text in statements:
        for clause in re.split(r'(?<=[.!?;])\s+|\n',text):
            if not clause:continue
            from .task_numbers import visibility
            if visibility(clause):continue
            for match in _COMPARISON.finditer(clause):
                if match[0][0].isalpha() and match.start() and clause[match.start()-1].isalnum():continue
                if re.match(r'\s*(?:дн\w*|час\w*|минут\w*|days?|hours?|minutes?)\b',clause[match.end():],re.I):continue
                from .task_numbers import GROUP,unit
                local=re.split(r'[,;]|\s+(?:и|and)\s+',clause[:match.start()],flags=re.I)[-1]
                if re.search(GROUP,local,re.I):continue
                value=parse(match['amount'])
                op=next(k for k in _COMPARISONS if match[k])
                found.append(dict(operator=op,value=value,type=TYPES[type(value)],phrase=match[0],
                                  unit=unit(re.split(r'[,;]|\s+(?:и|and)\s+',clause[match.end():],flags=re.I)[0])))
    return found


def decisions(info,previous):
    """Stable slots and finite choices prevent a patch from dropping other decisions."""
    if previous:
        texts=info['corrections'][-1:]
    else:
        texts=[info['goal'],*[a['text'] for a in info['answers']],*info['corrections']]
    return comparisons(texts)


def bind_decisions(plan,context,patch):
    previous=context.get('parameters',[])
    records={p['id']:public(p) for p in previous if p['id']!='group_rule'}
    pending=decisions(context['outline'],context.get('previous_plan'))
    if not pending:return
    issues=Issues(plan)
    used=set()
    for i,condition in enumerate(pending):
        answer=patch.get('bound'+str(i+1),{})
        target=answer.get('target')
        stage=answer.get('stage',0)
        if not (1<=stage<=len(plan['steps'])):
            issues.add('parameter_scope','$.bounds','Identify the actual stage using the condition.')
            continue
        sid=plan['steps'][stage-1]['id']
        if target=='new':
            n=len(records)+1
            while 'limit'+str(n) in records:n+=1
            target='limit'+str(n)
            records[target]=dict(id=target,scope=sid,label=answer['label'],consumers=[],effect=answer['effect'],operator_input=True)
        item=records.get(target)
        if not item or item['scope']!=sid or target in used or item.get('effect')!=answer['effect']:
            issues.add('parameter_scope','$.bounds','Retain the selected stage, effect and existing decision ID.')
            continue
        if condition.get('unit'):
            if item.get('unit') and item['unit']!=condition['unit']:
                issues.add('parameter_scope','$.bounds','Use the existing measurement unit.')
                continue
            item['unit']=condition['unit']
        used.add(target)
        item.update({k:condition[k] for k in ('value','operator','type')})
    issues.check()
    plan['parameters']=list(records.values())


def expanded_contract(root,flat,children):
    """Project immutable public inputs onto every leaf of each included version."""
    if not children:return
    rows={s['id']:s for s in flat['steps']}
    contexts=[('',root),*children.items()]
    records=[]
    occupied={}
    def leaves(prefix,sid,name):
        key=prefix+sid
        if key in rows:
            yield key,name
            return
        child=children[key+'__']
        for s in child['steps']:
            for k,b in s['bindings'].items():
                if b=={'field':name}:yield from leaves(key+'__',s['id'],k)
    ctx=flat.get('task_context',{})
    if ctx.get('stages'):
        ctx['stages']={k:v for sid,v in ctx['stages'].items() for k in rows
                       if k==sid or k.startswith(sid+'__')}
    for prefix,graph in contexts:
        local=graph.get('task_context',{})
        if prefix:
            for sid,guard in local.get('policy',{}).get('outputs',{}).items():
                projected=deepcopy(guard)
                projected['inputs']=[prefix+k for k in guard['inputs']]
                if guard.get('destination'):projected['destination']=prefix+guard['destination']
                ctx.setdefault('policy',{}).setdefault('outputs',{})[prefix+sid]=projected
                ctx.setdefault('dialogue',deepcopy(local['dialogue']))
                flat['task_context']=ctx
        for param in local.get('parameters',[]):
            ports=[]
            for link in param['consumers']:
                targets=list(leaves(prefix,link['step'],link['input']))
                if not targets:conflict(param['id'],link['input'])
                for sid,name in targets:
                    value=param[link.get('part','value')]
                    key=sid,name
                    if key in occupied:
                        if not same(occupied[key],value):conflict(param['id'],sid+'.'+name)
                        continue
                    occupied[key]=value
                    ports.append({**link,'step':sid,'input':name})
            if not ports:continue
            item=deepcopy(param)
            if prefix:item['id']='included_'+digest([prefix,item['id']])[:32]
            if prefix or item['scope'] not in rows:
                item['scope']=prefix+param['scope'] if prefix+param['scope'] in rows else ports[0]['step']
                if item.get('predicate'):item['predicate']['stage']=item['scope']
            if item.get('evidence'):
                for link in item['evidence']:link['step']=prefix+link['step']
            item.update(consumers=ports)
            records.append(item)
            ctx.setdefault('dialogue',deepcopy(local['dialogue']))
    if not records and not ctx.get('policy',{}).get('outputs'):return
    flat['task_context']=ctx
    edition=max([ctx.get('edition',0),*(p['revision'] for p in records)])
    attach(dict(conditions=records,edition=edition,accepted=edition),flat)

