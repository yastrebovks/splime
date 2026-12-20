"""One reviewed baseline, a stack of reversible edits, no execution authority."""
from copy import deepcopy
import re

from . import task_conditions as conditions
from .task_intent import requests, record
from .validation import digest

BASE=('draft_files','turn_answer','edit_notice','edit_log','policy','plan','phase','conditions','edition','accepted','choices','suggestions','changes','summary','save_form',
      'parameter_changes','searches','validation_error','validation_code','title_only','edited_steps','published',
      'pending_choices','replacing','files','files_changed','requests','dialogue','subset_boundary','selection',
      'parameter_conflict','last_change','total_change','answers','recommendations','launch_error','choice_issue')
META=('draft_files','files','turn_answer','edit_notice','edit_log','policy','dialogue','last_change','total_change','parameter_changes','selection','subset_boundary','recommendations',
      'edited_steps','files_changed','validation_error','validation_code','title_only')


def rewind_messages(task,checkpoint):
    """Chats that never asked a question have no answers list, including old versions."""
    for key in ('requests','answers'):
        if key in task:del task[key][checkpoint[key]:]


def begin(task):
    if 'pending_review' not in task:
        task['pending_review']=deepcopy({k:task[k] for k in BASE if k in task})
        task['undo']=[]
    if 'checkpoint' not in task:
        task['checkpoint']=dict(requests=len(task.get('requests',[])),answers=len(task.get('answers',[])),
                               meta=deepcopy({k:task[k] for k in META if k in task}))


def delta(old,plan,records):
    before={r['id']:r for r in old.get('plan',{}).get('steps',[])}
    after={r['id']:r for r in plan['steps']}
    d=conditions.changes(plan,old.get('conditions',[]),records)
    d.update(added=[k for k in after if k not in before],removed=[k for k in before if k not in after],
             edited=[k for k in after if k in before and digest(before[k])!=digest(after[k])])
    affected=set(d['affected']+d['added']+d['edited'])
    for key,row in after.items():
        if affected.intersection(row.get('depends',[])) or any(b.get('step',{}).get('id') in affected for b in row['bindings'].values()):
            affected.add(key)
    d['affected']=[k for k in after if k in affected]
    return d


def stage(task,prior,plan,records):
    checkpoint=task.pop('checkpoint',None)
    if checkpoint:
        task.setdefault('undo',[]).append(checkpoint)
        if prior:
            meta=checkpoint['meta']
            prior['files']=deepcopy(meta.get('draft_files',meta['files']))
            task['history'][-1]['files']=prior['files']
    latest=delta(prior or {},plan,records)
    record(task,latest,prior,plan)
    baseline=task.get('pending_review') or prior or {}
    total=delta(baseline,plan,records)
    if prior and task.get('draft_files'):
        from .task_inputs import difference
        for delta_record,old in ((latest,prior),(total,baseline)):
            delta_record['inputs']=difference(old.get('draft_files',old['files']),task['draft_files'])
            fields={c['field'] for c in delta_record['inputs']}
            affected=set(delta_record['affected'])
            for row in plan['steps']:
                if any(b.get('field') in fields or b.get('step',{}).get('id') in affected for b in row['bindings'].values()) or affected.intersection(row.get('depends',[])):
                    affected.add(row['id'])
            delta_record['affected']=[r['id'] for r in plan['steps'] if r['id'] in affected]
    task.update(last_change=latest,total_change=total,parameter_changes=total if baseline.get('accepted') else latest,
                conditions=records)
    for k in ('unresolved','edit_request','rejected','pending_patch'):task.pop(k,None)


def undo(task,all_changes):
    from .task_chat import error
    if not task.get('pending_review'):error('No pending changes.')
    if all_changes or len(task.get('undo',[]))<=1:
        previous=task.pop('pending_review')
        for k in BASE:task.pop(k,None)
        task.update(previous)
        task.pop('undo',None)
        while task['history'] and task['history'][-1]['edition']>=task['edition']:task['history'].pop()
    else:
        previous=task['history'].pop()
        checkpoint=task['undo'].pop()
        for k in META:task.pop(k,None)
        rewind_messages(task,checkpoint)
        task.update({k:previous[k] for k in ('plan','edition','conditions','choices','suggestions')})
        task.update(checkpoint['meta'])
        task['phase']='review'
    for k in ('checkpoint','edit_source','pending_patch','unresolved','edit_request','rejected'):task.pop(k,None)


def scope(task,full,plan):
    rows=plan['steps']
    task['subset_boundary']=len(task.get('requests',[]))
    task['selection']=dict(original=full['edition'],outputs=deepcopy(full.get('policy',{}).get('outputs',{})),stages={s['id']:s.get('depends',[]) for s in rows},
                           conditions=[p['id'] for p in task.get('conditions',[])],boundary=task['subset_boundary'])


def recover(service,task):
    """A past subset command, the actual saved wiring and the approved IDs must agree."""
    if task.get('selection') or not task.get('plan') or task.get('pending_review'):return
    chosen=next((d['edition'] for d in reversed(task.get('decisions',[])) if d.get('action')=='subset'),None)
    if not chosen or chosen!=task.get('accepted') or task['edition']!=chosen:return
    full=next((h for h in reversed(task['history']) if h['edition']==chosen-1),None)
    if not full:return
    ids={r['id'] for r in task['plan']['steps']}
    if not ids<{r['id'] for r in full['plan']['steps']}:return
    if task.get('version'):
        graph=service.processes.get(task['process_id'],task['version'])['graph']
        rows={r['id']:r for r in task['plan']['steps']}
        if ids!={r['id'] for r in graph['steps']}:return
        for step in graph['steps']:
            sid=step['id']
            op=task['choices'].get(sid,{})
            if conditions.identity(step)!=conditions.identity(op) or step['bindings']!=rows[sid]['bindings']:return
        from .task_ports import check_operations
        check_operations(graph,{s['id']:service.processes._describe(s) for s in graph['steps']})
    scope(task,full,task['plan'])


def restore(task):
    link=task['selection']
    old=next(h for h in task['history'] if h['edition']==link['original'])
    plan=deepcopy(old['plan'])
    # Restoring deferred stages must not roll back work done inside the subset.
    rows=plan['steps']
    current_rows=task['plan']['steps']
    original={row['id'] for row in rows}
    outputs=task.get('policy',{}).get('outputs',{})
    for i,row in enumerate(current_rows):
        sid=row['id']
        if sid not in original:
            following={s['id'] for s in current_rows[i+1:] if s['id'] in original}
            index=next((n for n,s in enumerate(rows) if s['id'] in following),len(rows))
            rows.insert(index,deepcopy(row))
        elif sid in outputs:
            restored=next(r for r in rows if r['id']==sid)
            restored.update({k:deepcopy(row[k]) for k in ('goal','expected','depends') if k in row})
    if len(rows)>16:conditions.conflict()
    for field,names in task['plan'].get('requirements',{}).get('columns',{}).items():
        columns=plan.setdefault('requirements',{}).setdefault('columns',{}).setdefault(field,[])
        columns.extend(name for name in names if name not in columns)
    for sid,spec in outputs.items():
        if spec.get('destination'):
            target=next((r for r in rows if r['id']==spec['destination']),None)
            if target is None:conditions.conflict()
            links=target.setdefault('depends',[])
            if sid not in links:links.append(sid)
    deferred={k:v for k,v in link.get('outputs',{}).items() if k not in link['stages']}
    if deferred:task.setdefault('policy',{}).setdefault('outputs',{}).update(deepcopy(deferred))
    records=[conditions.public(p) for p in old['conditions']]
    records.extend(conditions.public(p) for p in task.get('conditions',[]) if p['scope'] in {s['id'] for s in plan['steps']}
                   and not any(p['id']==r['id'] for r in records))
    for p in records:
        current=next((r for r in task.get('conditions',[]) if r['id']==p['id']),None)
        if current:
            p['value']=current['value']
            if 'operator' in current:p['operator']=current['operator']
    plan['parameters']=records
    if 'group_rule' in plan.get('requirements',{}):
        plan['requirements']['group_rule']=task['plan']['requirements']['group_rule']
    for item in plan['steps']:
        latest=next((s for s in task['plan']['steps'] if s['id']==item['id']),None)
        if latest and item.get('role')=='report' and re.search(r'причин|reason|Gründe',latest['expected'],re.I) and not re.search(r'причин|reason|Gründe',item['expected'],re.I):
            item['expected']+=' '+latest['expected']
            item['depends']=list(dict.fromkeys([*item.get('depends',[]),*latest.get('depends',[])]))
    plan.setdefault('requirements',{})['deliverables']=list(dict.fromkeys(s['expected'] for s in plan['steps']))
    if task.get('policy',{}).get('outputs'):
        from .task_semantics import verify
        verify(plan,task['policy'])
    result=conditions.prepare(plan,[],task['edition']+1,task['dialogue']['response_language'],source='owner')
    task.pop('selection',None)
    task.pop('subset_boundary',None)
    return plan,result


def apply(task,edits):
    trial=dict(task)
    for edit in edits:
        plan,records=conditions.edit(trial,edit,internal=True)
        trial.update(plan=plan,conditions=records)
    return plan,records


def local_turn(service,saved,text):
    from .task_chat import finish_turn
    from .local_python.service import PythonFailure
    task=saved['task']
    message=saved['messages'][-1]
    from .task_turn import needs_interpretation,passages
    if task.get('plan') and len(parts:=passages(text))>16:
        task.update(unresolved=dict(reason='split',text=text,message=message.get('id'),edition=task['edition'],
                                    remainder=' '.join(list(parts.values())[16:])),revision=task['revision']+1)
        return True
    if needs_interpretation(task,text):return False
    if task.get('unresolved') and task['unresolved'].get('options'):
        pending=task['unresolved']
        from .task_intent import terms
        matches=[p for p in task.get('conditions',[]) if p['id'] in pending['options'] and
                 terms(text) and terms(text)<=terms(p['label']+' '+p['id'])]
        if len(matches)==1:
            from .task_intent import command
            result=dict(edits=[command(task,matches[0],pending['text'],pending['value'],basis='clarification')],remainder='')
        else:result=requests(task,text) or dict(reason='target')
    else:result=requests(task,text)
    if not result:return False
    if result.get('reason')=='unchanged':
        task['edit_notice']='unchanged'
        task['revision']+=1
        return True
    if not result.get('reason'):
        try:plan,records=apply(task,result['edits'])
        except PythonFailure as exc:
            if exc.code!='task_parameter_conflict':raise
            result=dict(reason='number')
    if result.get('reason'):
        task.update(unresolved=dict(result,text=text,message=message.get('id'),edition=task['edition']),revision=task['revision']+1)
        return True
    result['message']=message.get('id')
    task['edit_source']=result
    if result['remainder'] or message.get('attachments'):
        task['pending_patch']=result
        return False
    if not conditions.changes(plan,task.get('conditions',[]),records)['items']:
        rule=next((e['predicate'] for e in result['edits'] if 'predicate' in e),None)
        task.update(edit_notice='equivalent' if rule else 'unchanged',notice_rule=rule,revision=task['revision']+1)
        task.pop('edit_source',None)
        return True
    begin(task)
    task.setdefault('requests',[]).append(dict(text=text,message=message.get('id'),edition=task['edition'],step=None))
    finish_turn(service,saved,dict(state='succeeded',task_plan=plan,task_conditions=records,
                                  task_suggestions=task.get('suggestions',{})))
    return True

