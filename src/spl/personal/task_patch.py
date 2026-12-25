"""Revision-bound semantic edits. A proposal cannot write executable bindings."""
from copy import deepcopy
import re
from .plan_checks import Issues
from .task_outline import obj,array,string
from .task_requirements import ROLE
from .validation import new_id

INSTRUCTIONS="""Revise the latest draft using only the current request. Return the smallest set of edits.
The newest explicit correction supersedes older instructions for the same property, even when phrased as an addition. Keep all unrelated decisions. Replace incompatible wording in both the goal and expected output, including earlier filters. Trace required items through each input to the final consumer. If an item must appear later, retain it on a real input path. Distinguish removing a label from discarding the item. Never repeat the earlier rule alongside its replacement.
Cover each independent clause. Respect negation. Identify the result, property and scope before interpreting numbers. Distinguish presentation, selection, computation and visibility. If no target fits, propose a new property separately or ask one focused question. Never substitute a nearby parameter. The current draft overrides historical requests.
Use supplied IDs. Keep unaffected stages, confirmed parameters and outputs. Add requires a new stage and an insertion point. In a later edit use @added as a source for the most recently inserted stage.
An update changes only nonempty fields. Use [] for unchanged sources. Never grant authority. Supply a concrete changed outcome. Reconcile the complete dependency chain and final presentation with each correction. Do not append competing requirements. Never add a second copy of a transformation. Use concise complete phrases well under the length limits.
If the report needs evidence, ensure its producing stage retains it and the report depends on that stage.
Separate optional suggestions with their rationale. A suggestion cannot modify the plan.
Ask one question only when a decision is missing. Otherwise use an empty question and usually no suggestions."""


def output_extension(rows,text):
    """Only a single, identified report with an additive request has a closed edit target."""
    reports=[r['id'] for r in rows if r.get('role')=='report']
    if addition(text):return
    # A change of selection or ordering can require edits upstream of the report.
    from .task_flow_rules import selection_targets
    if selection_targets([text]):return
    if len(reports)!=1 or not re.search(r'отч[её]т|report',text,re.I):return
    if re.search(r'\?|удал|замен|убер|отмен|вместо|удали|remove|replace|instead|drop',text,re.I):return
    if re.search(r'добав|покажи|отрази|включи|show|include|append|add ',text,re.I):return reports[0]


def schema(rows):
    names=[s['id'] for s in rows]
    ref=dict(type='string',enum=['',*names])
    return obj(question=string(240),edits=array(obj(action=dict(type='string',enum=['update','add','remove','move']),
                stage=ref,after=ref,role=ROLE,goal=string(180),expected=string(300),
                sources=array(dict(type='string',enum=[*names,'@added']),8)),10),
                suggestions=array(obj(stage=dict(type='string',enum=names),reason=string(180),proposal=string(180)),3))


def apply(context,value):
    plan=deepcopy(context['previous_plan'])
    rows=plan['steps']
    issues=Issues(plan)
    latest=context['outline']['corrections'][-1]
    before={s['id']:deepcopy(s) for s in rows}
    focus=output_extension(rows,latest)
    added=None
    for patch in value['edits']:
        sources=[added if key=='@added' else key for key in patch['sources']]
        if None in sources:
            issues.add('step_order','$.edits.sources','Reference a prior insertion only.')
            continue
        action=patch['action']
        item=next((r for r in rows if r['id']==patch['stage']),None)
        if focus and (action!='update' or patch['stage']!=focus):
            issues.add('semantic_scope','$.edits','Update only the requested report. The controller retains its evidence sources.')
            continue
        if action=='add':
            item=dict(id='s'+new_id().replace('-',''),role=patch['role'],bindings={},recommendation='',depends=[])
            added=item['id']
        elif item is None:
            issues.add('step_id','$.edits','Use an existing stage ID.')
            continue
        if action in ('remove','move'):rows.remove(item)
        if action=='remove':
            if not re.search(r'убер|исключ|отмен|удал|без |\bне\s+нуж|remove|cancel|delete|drop|omit',latest,re.I):
                issues.add('missing_stage','$.edits','Removal needs an explicit request.')
            continue
        if action in ('add','move'):
            dest=next((i+1 for i,r in enumerate(rows) if r['id']==patch['after']),0)
            if not dest and patch['after']:issues.add('step_id','$.edits.after','Use a valid insertion point.')
            rows.insert(dest,item)
        for k in ('goal','expected'):
            if patch[k] and (not focus or k=='expected'):
                if focus and item[k] and item[k] not in patch[k]:
                    item[k]=item[k].strip()+' '+patch[k].strip()
                else:item[k]=patch[k]
            if not item.get(k):issues.add('schema_required','$.edits.'+k,'Supply a complete stage.')
        if not focus and sources and item.get('depends')!=sources:
            item['depends']=list(dict.fromkeys(sources))
            item['bindings']={k:b for k,b in item['bindings'].items() if 'step' not in b}
    if not rows:issues.add('missing_stage','$.edits','Retain at least one result.')
    known=set()
    if context.get('input_edit') and not value['edits']:return plan
    if not value['edits'] or rows==context['previous_plan']['steps']:
        issues.add('semantic_unchanged','$.edits','Apply the requested change to the actual affected stage result.')
    if focus:
        target=next(r for r in rows if r['id']==focus)
        from .task_requirements import stated
        requested=[sid for sid,output in context.get('prior_policy',{}).get('outputs',{}).items()
                   if output.get('fields') and all(stated(latest,k) for k in output['fields'])]
        if not requested:
            from .task_intent import terms
            candidates=context.get('prior_policy',{}).get('outputs',{})
            useful=terms(latest)-{'добавь','покажи','отчет','отчете','отчета','включи','report','add','include','show'}
            requested=[k for k,v in candidates.items() if useful & terms(v['goal']+' '+v['expected'])]
        if len(requested)>1:issues.add('semantic_source','$.edits','Ask which result must be linked to the report.')
        if len(requested)==1:
            target['depends']=list(dict.fromkeys([*target.get('depends',[]),*requested]))
    if re.search(r'отч[её]т|report',latest,re.I) and re.search(r'причин|почему|reason|why',latest,re.I) and re.search(r'исключ|отсе|отбра|exclu|discard|reject',latest,re.I):
        source=next((s for s in rows if s.get('role')=='prepare'),None) or next((s for s in rows if s.get('role')=='compute'),None)
        report=next((s for s in rows if s.get('role')=='report' and s!=before.get(s['id'])),None)
        if not source or not report or source is report:
            issues.add('semantic_output','$.edits','Update the report and identify the source of exclusion evidence.')
        else:
            ru=context['dialogue']['response_language']=='ru'
            if not re.search('причин|почему|reason|why',report['expected'],re.I):
                issues.add('semantic_output','$.edits','Name the requested reasons in the report result.')
            if not re.search('количеств|число|сколько|count|number',report['expected'],re.I):
                report['expected']+=(' Число исключённых строк.' if ru else ' Number of excluded records.')
            if not re.search('причин|почему|reason|why',source['expected'],re.I):
                source['expected']+=(' Количество исключений по каждой причине.' if ru else ' Exclusion counts by reason.')
            retained=before.get(report['id'],{}).get('depends',[])
            report['depends']=list(dict.fromkeys([*retained,*report.get('depends',[]),source['id']]))
            if rows.index(source)>=rows.index(report):issues.add('step_order','$.edits','Place the evidence before the report.')
    for row in rows:
        if set(row.get('depends',[]))-known:issues.add('step_order','$.edits.sources','Keep the required inputs reachable.')
        known.add(row['id'])
    issues.check()
    verify_delta(context['previous_plan'],plan,context['outline'])
    plan.setdefault('requirements',{})['deliverables']=list(dict.fromkeys(r['expected'] for r in rows))
    return plan


def addition(text):
    from .task_measurements import named_method
    if named_method(text) and not re.search(r'отч[её]т|report',text,re.I):return True
    return bool(re.search(r'\b(?:добав\w*|встав\w*|add|insert)\b',text,re.I)
                and re.search(r'отдельн|дополнительн|ещ[её] один|новый шаг|another|separate|additional',text,re.I))


def source_ids(rows,text):
    if re.search(r'подготовлен\w*|после подготовки|prepared|cleaned',text,re.I):
        return [r['id'] for r in rows if r.get('role')=='prepare']
    return []


def constrain(schema,info,text):
    """Constrain the action, never populate the proposed result."""
    if not addition(text):return ''
    edits=schema['properties']['edits']
    props=edits['items']['properties']
    props['action']={'type':'string','enum':['add']}
    props['stage']={'type':'string','enum':['']}
    if re.search(r'расч[её]т|вычисл|comput|calculat',text,re.I):
        props['role']={'type':'string','enum':['compute']}
    ids=source_ids(info['stages'],text)
    if ids:
        props['sources']=array(dict(type='string',enum=ids),1,1)
        ids_after=[s['id'] for s in info['stages']]
        props['after']=dict(type='string',enum=ids_after[min(ids_after.index(k) for k in ids):])
    return (' Add a distinct reachable result. Leave all existing outputs and their sources intact. '
            'Use the specified input records directly. Name the requested operation and original fields explicitly.')


def verify_delta(previous,plan,info):
    """Recheck the realized edit even after a later stage rewrite or review."""
    if not previous or not info.get('corrections'):return {}
    from .task_flow_rules import verify_flow
    verify_flow(plan,info)
    text=info['corrections'][-1]
    old={s['id']:s for s in previous['steps']}
    now={s['id']:s for s in plan['steps']}
    issues=Issues(plan)
    added=[s for k,s in now.items() if k not in old]
    guards={}
    if addition(text):
        if not added:issues.add('missing_stage','$.steps','Add the new requested output separately.')
        for sid,row in old.items():
            if row!=now.get(sid):
                issues.add('semantic_scope','$.steps.'+sid,'Keep this existing result and its dependencies unchanged.')
        columns={k for item in info.get('inputs',[]) for k in item.get('column_names',[])}
        from .task_requirements import stated
        named=sorted(k for k in columns if stated(text,k))
        sources=source_ids(previous['steps'],text)
        # Full identifiers and the inflected noun of an explicit calculation
        # are evidence for the requested outcome, independent of the stage role.
        match=re.search(r'\b(?:расч[её]та|вычисления|calculate|compute)\s+(?:the\s+)?([^\W\d_]{4,})\b',text,re.I)
        for row in added:
            path='$.steps.'+row['id']
            outcome=row['goal']+' '+row['expected']
            if not row.get('expected') or any(row['expected']==s['expected'] for s in old.values()):
                issues.add('semantic_output',path,'Supply a distinct result, not an existing output.')
            from .task_measurements import named_method
            method=named_method(text)
            if method and method!=named_method(row['expected']):
                issues.add('semantic_output',path,'Preserve the requested operation in the expected result.')
            if any(not stated(row['expected'],k) for k in named):
                issues.add('semantic_output',path,'Keep the requested source identifiers in this result.')
            if match:
                word=match[1].casefold()
                forms={word}
                if re.fullmatch('[а-яё]+[ыияау]',word):
                    forms.update(word[:-1]+end for end in ('а','у','ы','и','я','ю','ь',''))
                if not forms.intersection(re.findall(r'\w+',outcome.casefold())):
                    issues.add('semantic_output',path,'Preserve the requested calculation in the new result.')
            if sources and (len(row.get('depends',[]))!=1 or row['depends'][0] not in sources):
                issues.add('semantic_source',path,'Read the requested prepared records, not an aggregate or chart.')
            guards[row['id']]=dict(inputs=row.get('depends',[]),fields=named,goal=row['goal'],expected=row['expected'])
    issues.check()
    return guards

