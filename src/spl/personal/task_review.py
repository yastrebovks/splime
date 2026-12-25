"""An advisory, budgeted review. No tool, mutation, execution or override capability."""
from copy import deepcopy
import re

from .database import encode
from .dialogue import rule,accepts
from .plan_checks import Issues
from .task_outline import obj,array,string

CHECK="""Audit the proposed stages against the full owner decisions. Return consistent and an empty array when there is no specific contradiction or missing deliverable. The requirements are binding across stages even where not repeated. Judge the effect of combining them with the stage description. Do not ask how the code will work. Describe an actual omission or contradiction, never a speculative implementation problem.
Trace each request to its downstream consumers, including the final presentation. An operation must happen exactly once unless explicitly repeated. Check that a removed marker, exclusion or obsolete choice is not restored by another stage. Check each stage for internal conflicts, truncated phrases, guesses about source formats and contradictory split policies.
In an evidence-based record, assigning assumed owners, deadlines or other missing facts is a contradiction. Defaults for layout do not authorize new facts. Keep explicitly requested proposals separate.
Compare each requested change with its affected output, source, operation and downstream references. Check for missing results, substitutions and unrelated edits. Shared roles do not imply shared formulas. Only apply a requirement to the outputs in its scope. Do not require any stage to restate shared conditions.
Compare outcomes, direction of comparisons, aggregate order, units, boundary behaviour, time horizons and evaluation partitions when relevant.
An explicit contradiction or a missing requested deliverable needs correction. Use missing_evidence only when an owner decision is essential and genuinely absent. In that case detail must be a short question about that missing fact.
Treat latest as authoritative where it changes an earlier decision. A revision can reverse an earlier filter. Audit whether every requested class of items can reach its final consumer through at least one real dependency path. A discarded class cannot be recreated from a filtered input. Removing just a marker does not discard an item. Check inclusion, ordering and exact output marks against latest. Flag competing old and new instructions even if they appear in different stages.
Respect removals and the latest edits. Do not invent additional requirements, change the plan, call tools or authorize execution.
Check every numbered owner decision, each named method, conditional delivery, denominators, observation windows and required inputs. Do not infer a short window from a longer one. Treat missing outcomes as unknown. Keep implementation gaps separate from business decisions.
Trace edits all the way to the final output. Check that a transformation (for example shifting times) is not applied twice and that the last stage does not restore a removed item. A discrepancy requires a specific conflicting statement in a stage or a missing outcome in the plan as a whole. Judge the complete plan with shared constraints, not each stage in isolation. Excluded columns must be absent. A separate evaluation on a holdout set is not training on it.
Do not turn resolved owner decisions into new questions. Distinguish incomplete implementation details from discrepancies. Never ask for specific option values when the owner asked to explore alternatives. Start with your verdict. When consistent, discrepancies MUST be [].
Do not demand a single choice for alternatives. Return an empty discrepancies array if the combined plan and requirements meet the request."""
FIX="""The latest explicit edit replaces older instructions on the same property. Keep all required records reachable. Change both a stale filter and the affected presentation when they conflict.
Repair only the indicated stage descriptions to resolve the reported discrepancies.
Use short, complete sentences only. Do not change facts, numbers, identifiers, stage roles or logical sources. Do not add conditions.
Return the corrected goal and expected result for each affected stage in the dialogue language."""


def begin(agents,run,plan,records,suggestions):
    if not run.get('chat_context',{}).get('outline'):return False
    previous=run['chat_context'].get('previous_plan')
    from .task_semantics import wording
    conflicts=wording(plan,run.get('task_policy',{}))
    if not conflicts and len(plan['steps'])<3 and not (previous and (records or run['chat_context']['outline'].get('corrections'))):
        from .task_semantics import verify
        verify(plan,run.get('task_policy',{}))
        return False
    candidate=dict(plan=plan,records=records,suggestions=suggestions,edition=run['chat_context']['edition'])
    # A per-row ratio or a new exclusion cannot override a confirmed aggregate.
    from .task_facts import reduce
    facts=reduce(run['chat_context']['requirement_sources']['owner'])
    if run['chat_context'].get('selected_outcomes'):
        facts.model=any(r.get('role')=='train' for r in plan['steps'])
    if plan['steps']:
        from .task_protocol import remember
        problems=[]
        issues=Issues(plan)
        for row in plan['steps']:
            defect=('deliverables',conflicts[row['id']]) if row['id'] in conflicts else mismatch(row,plan['requirements'],facts)
            if defect:
                name,detail=defect
                issues.add('semantic_'+name,'$.steps.'+row['id'],detail)
                problems.append(dict(stage=row['id'],requirement=name,kind='contradiction',detail=detail))
        if problems:
            remember(agents,run,issues.report())
            candidate['problems']=problems
    agents._update(run['id'],review_candidate=candidate,phase='model',calls=[],tool_index=0,plan_diagnostic=None)
    return True


def request(run):
    c=run['review_candidate']
    plan=c['plan']
    info=run['chat_context']['outline']
    terms=plan['requirements']
    rows={r['id']:{k:r[k] for k in ('role','goal','expected','depends') if k in r} for r in plan['steps']}
    evidence=dict(goal=info['goal'],decisions=[a['text'] for a in info.get('answers',[])],earlier_changes=info['corrections'][:-1][-8:],latest=info['corrections'][-1:],
                  requirements={k:v for k,v in terms.items() if k!='deliverables'},stages=rows,revision=c['edition'])
    previous=run['chat_context'].get('previous_plan')
    if previous:
        before={r['id']:r for r in previous['steps']}
        evidence['change']=dict(added=[k for k in rows if k not in before],removed=[k for k in before if k not in rows],
           previous={k:{f:before[k].get(f) for f in row} for k,row in rows.items()
                     if k in before and any(before[k].get(f)!=row[f] for f in row)})
    if run['chat_context'].get('selected_outcomes'):
        evidence['goal']=plan['title']
        evidence['selected_outcomes']=run['chat_context']['selected_outcomes']
    if any(p['id']!='group_rule' for p in c.get('records',[])):
        evidence['parameters']=[{k:v for k,v in p.items() if k in ('scope','label','operator','value','unit','effect')} for p in c['records'] if p['id']!='group_rule']
    if c.get('problems'):
        mode='repair_stages'
        evidence['discrepancies']=c['problems']
        evidence['affected_before']={p['stage']:rows[p['stage']] for p in c['problems']}
        for p in c['problems']:
            k=p['stage']
            rows[k]={'role':rows[k]['role']} if 'role' in rows[k] else {}
        evidence['edit_roles']={p['stage']:rows[p['stage']].get('role','other') for p in c['problems']}
        schema=obj(**{k:obj(goal=string(320),expected=string(384)) for k in rows if any(
            v['stage']==k for v in c['problems'])})
    else:
        mode='review'
        schema=obj(verdict=dict(type='string',enum=['consistent','conflict','missing']),discrepancies=array(obj(stage=dict(type='string',enum=list(rows)),
                requirement=dict(type='string',enum=list(terms)),
                kind=dict(type='string',enum=['contradiction','missing_evidence']),detail=string(200)),4))
    instructions=CHECK if mode=='review' else FIX+'\nEach stage ID maps to its required capability. Never copy a misleading prior label. Correct exactly these stages: '+encode(evidence['edit_roles'])
    if proposed:=run.get('task_policy',{}).get('proposed_terms'):
        evidence['proposed_terms']=proposed
        instructions+='\nThe terms named in proposed_terms are draft recommendations requested or deferred by the owner. Review their consistency. Their pending approval is not missing evidence. Do not ask those questions again.'
    return mode,[dict(role='system',content=instructions+'\n'+rule(run['dialogue'])),
                 dict(role='user',content=encode(evidence))],schema


def result(agents,run,value):
    from .task_protocol import remember,safe_text
    from .agents import StopAgent
    from .validation import new_id
    c=deepcopy(run['review_candidate'])
    if c['edition']!=run['chat_context']['edition']:raise StopAgent('failed','The task changed.')
    plan=c['plan']
    if c.get('problems'):
        for row in plan['steps']:
            if row['id'] in value:row.update(value[row['id']])
        plan['requirements']['deliverables']=list(dict.fromkeys(r['expected'] for r in plan['steps']))
        agents._update(run['id'],review_candidate=None)
        return dict(id=new_id(),name='plan_task',arguments=plan)
    problems=value['discrepancies']
    proposed=run.get('task_policy',{}).get('proposed_terms',[])
    if not problems and value['verdict']!='consistent':
        exc=Issues(plan)
        exc.add('schema_verdict','$.discrepancies','A conflict needs an explicit stage and condition.')
        exc.check()
    if not problems:
        from .task_semantics import verify
        verify(plan,run.get('task_policy',{}))
        from .task_semantics import verify_wording
        verify_wording(plan,run.get('task_policy',{}))
        from .task_patch import verify_delta
        ctx=run['chat_context']
        verify_delta(ctx.get('previous_plan'),plan,ctx.get('outline',{}))
        agents._event(run['id'],'plan_review',status='accepted',count=0)
        agents._update(run['id'],task_plan=plan,task_conditions=c['records'],task_suggestions=c['suggestions'],
                       review_candidate=None,phase='answer',state='succeeded',end_confirmed=True,answer=plan['title'])
        return
    agents._event(run['id'],'plan_review',status='changes',count=len(problems))
    errors=Issues(plan)
    for p in problems:
        errors.add('semantic_'+p['kind'],'$.steps.'+p['stage'],'Respect the confirmed condition.',
                   stage=p['stage'],requirement=p['requirement'])
    remember(agents,run,errors.report())
    missing=next((p for p in problems if p['kind']=='missing_evidence'),None)
    if (missing and value['verdict']=='missing' and len(problems)==1 and missing['detail'].strip().endswith('?')
            and missing['requirement'] not in ('exclusions','columns') and missing['requirement'] not in proposed
            and safe_text(missing['detail']) and accepts(missing['detail'],run['dialogue'])):
        from .task_clarifications import PREFIX,TOPICS
        key=PREFIX+missing['requirement'] if missing['requirement'] in TOPICS else ''
        from .task_clarifications import validate_question
        validate_question(run['chat_context']['outline'],missing['detail'],key,errors:=Issues(plan))
        errors.check()
        agents._update(run['id'],review_candidate=None,decision_key=key)
        return dict(id=new_id(),name='ask_user',arguments={'question':missing['detail']})
    c['problems']=[{**p,'detail':p['detail'] if safe_text(p['detail']) else ''} for p in problems]
    agents._update(run['id'],review_candidate=c)


def mismatch(row,req,facts):
    """Role labels alone cannot establish the presence of the requested operation."""
    text=row['goal']+' '+row['expected']
    key=row.get('role')
    if facts.model and key in ('train','evaluate'):
        patterns={'train':r'обуч|тренир|постро\w* (?:нов\w* |отдельн\w* )?модел|\bfit\b|\btrain(?:ing|ed)?\b',
                  'evaluate':r'проверк|проверить|оцен|валид|метрик|evaluat|validat|testing|performance'}
        if not re.search(patterns[key],row['goal'],re.I) and (not re.search(patterns[key],text,re.I)
                or re.search(r'график|отч[её]т|диаграмм|report|chart',row['goal'],re.I)):
            return 'split',('Train the requested distinct new model on the approved training partition.' if key=='train'
                            else 'Evaluate the new model on the test partition. Keep the holdout separate.')
    if key=='compute' and facts.model and re.search(r'^(?:обучить|тренировать|train|fit)\b',row['goal'],re.I):
        return 'aggregation','This is a computation stage. Use the confirmed aggregate definition. No training.'
    if facts.formula:
        formula=req.get('aggregation','')
        operands=[k for k in re.findall(r'\b[A-Za-z][A-Za-z_0-9]+\b',formula) if '_' in k]
        direct=any(re.search(r'\b'+re.escape(k)+r'\s*/\s*\w+',text,re.I) for k in operands)
        if re.search(r'(?:сумма|sum of)\s+\w+\s*/\s*(?:сумма|sum of)',text,re.I):direct=False
        if direct or facts.undefined and re.search(r'не нулев|ненулев|non.?zero|исключ\w*[^.]{0,45}нулев',text,re.I):
            return 'aggregation','Keep all eligible records, even when an aggregate is undefined. Use a ratio of two sums. Do not write a row division or filter zero amounts.'
    if facts.options and re.search(r'\b\d+[.,]\d+[\s\-‑–—]+\d+[.,]\d+\b',text) and not re.search(r'\b\d+[.,]\d+',facts.formula):
        return 'deliverables','Compare options. Describe how to select candidate values from data without inventing a numeric range.'
    return None
