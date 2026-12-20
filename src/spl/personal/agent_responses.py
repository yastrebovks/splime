"""Owner transcript snapshots; never model input, dispatch rights or accounting."""
from copy import deepcopy

from .local_python.service import PythonFailure

FIELDS=('state','text','reasoning','tool_calls','finish_reason','error','error_code',
        'result','backend','requested_configuration','effective_configuration',
        'input_tokens','output_tokens','usage_confirmed','native_dispatch_started')


def _snapshot(generation, previous=None, *, step=None, seq=None, structured=False):
    value=deepcopy(previous or {})
    value.update({k:deepcopy(generation[k]) for k in FIELDS if k in generation})
    for key in ('text','reasoning'):
        if not value.get(key) and (previous or {}).get(key):
            value[key]=previous[key]
            value['partial_text_preserved']=True
        value.setdefault(key,'')
    value.update(id=generation['id'],generation_id=generation['id'],
                 request_end_confirmed=bool(generation.get('request_end_confirmed',False)),
                 active=not bool(generation.get('request_end_confirmed',False)))
    if step is not None:value['model_step']=step
    if seq is not None:value['seq']=seq
    value['structured']=structured or bool(value.get('structured'))
    value['capture_version']=1
    return value


def remember(controller, entity, generation, *, structured=False):
    """Persist an accepted response before any trace-budget or tool validation stop.

    The runtime's response budget still bounds each body. The ordinary trace
    budget is unchanged: if the full trace cannot fit, no next effect runs, but
    the already returned response remains in this same durable Agent run.
    """
    with controller.lock:
        run=controller._read(entity)
        rows=run.setdefault('model_responses',[])
        previous=next((row for row in rows if row['generation_id']==generation['id']),None)
        current=_snapshot(generation,previous,step=run['usage']['steps'],
                          seq=(previous or {}).get('seq',len(run['trace'])+1),structured=structured)
        if previous==current:return current
        if previous is None:rows.append(current)
        else:rows[rows.index(previous)]=current
        run['revision']+=1
        controller._save(run)
        return current


def _generation(controller,run,identity):
    if (run.get('chat_context') or {}).get('backend')=='remote':
        runtime=getattr(controller.service.chats,'agent_models',{}).get(run['id'])
        if runtime is None:return None
        if identity not in runtime.generations:return None
        generation=runtime.generation(identity)
        return generation if generation.get('id')==identity else None
    try:generation=controller.service.local_ai.generation(identity)
    except PythonFailure as exc:
        if exc.code!='missing_entity':raise
        return None
    if generation.get('id')!=identity:return None
    if generation.get('profile_id') and generation['profile_id']!=run.get('model_profile'):return None
    return generation


def project(controller, run, *, current=None, hydrate=True):
    """Read exact owned references only, with no retries, writes or new polling."""
    rows={row['generation_id']:deepcopy(row) for row in run.get('model_responses',[])}
    for index,event in enumerate(run.get('trace',[])):
        identity=event.get('generation_id')
        if event.get('type')!='model' or not identity:continue
        existing=rows.get(identity)
        if existing and existing.get('capture_version')==1 and existing.get('request_end_confirmed'):
            existing['seq']=event.get('seq',index+1)
            continue
        generation=None
        if hydrate and (existing is not None or 'request_end_confirmed' not in event or len(event.get('text',''))>=8192 or len(event.get('reasoning',''))>=8192):
            generation=_generation(controller,run,identity)
        source=generation or {'id':identity,**{k:deepcopy(event[k]) for k in FIELDS if k in event},
                              'request_end_confirmed':event.get('request_end_confirmed',False)}
        row=_snapshot(source,existing,step=event.get('model_step'),seq=event.get('seq',index+1),structured=event.get('structured',False))
        row['source']='legacy_generation' if generation else 'trace'
        if generation is None and (len(event.get('text',''))==8192 or len(event.get('reasoning',''))==8192):
            row['legacy_output_may_be_truncated']=True
        rows[identity]=row
    # Accepted-but-not-yet-recorded requests survive cancellation/trace overflow.
    for identity,row in tuple(rows.items()):
        if not hydrate or row.get('request_end_confirmed') or current and current['id']==identity:continue
        generation=_generation(controller,run,identity)
        if generation:rows[identity]=_snapshot(generation,row,step=row.get('model_step'),seq=row.get('seq'),structured=row.get('structured',False))
    if current:
        identity=current['id'];old=rows.get(identity)
        rows[identity]=_snapshot(current,old,step=(old or {}).get('model_step',run['usage']['steps']),
                                 seq=(old or {}).get('seq',len(run.get('trace',[]))+1),
                                 structured=bool((run.get('pinned',{}).get('definition') or {}).get('output_schema')))
        rows[identity]['source']='active'
    active=run.get('active') or {}
    for row in rows.values():
        row['active']=active.get('kind') in {'model','remote_model'} and active.get('id')==row['generation_id'] and not row.get('request_end_confirmed')
    return sorted(rows.values(),key=lambda row:(row.get('seq',0),row.get('model_step',0),row['generation_id']))


def closed_wire(messages, reason, *, end_confirmed=False):
    """Close missing protocol receipts as data, never invent an execution result."""
    from .agents import tool_message
    out=[];index=0
    while index<len(messages):
        message=deepcopy(messages[index]);out.append(message);index+=1
        if message.get('role')!='assistant' or not message.get('tool_calls'):continue
        following=[]
        while index<len(messages) and messages[index].get('role')=='tool':
            following.append(deepcopy(messages[index]));index+=1
        out.extend(following)
        completed={row.get('tool_call_id') for row in following}
        for call in message['tool_calls']:
            if not call.get('id') or call['id'] in completed:continue
            out.append(tool_message({'id':call['id']},{'is_error':True,
                'code':'agent_stopped_without_tool_receipt','content':reason,
                'execution_outcome':'not_recorded' if end_confirmed else 'unconfirmed',
                'result_available':False,'automatic_replay':False}))
    return out


def close_stopped_wire(controller,entity,reason,*,end_confirmed=False):
    with controller.lock:
        run=controller._read(entity)
        messages=closed_wire(run['messages'],reason,end_confirmed=end_confirmed)
        if messages!=run['messages']:
            run['messages']=messages;run['revision']+=1;controller._save(run)
