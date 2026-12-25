"""Read-only task status and explicit, revision-bound planning attempts."""
import time
from copy import deepcopy

from .database import encode
from .dialogue import resolve
from .local_python.service import PythonFailure
from .model_catalog import ModelError
from .validation import new_id
from .workload_limits import current


def language(saved):
    task=saved['task']
    if saved.get('dialogue'):return saved['dialogue']
    result=resolve(text=task.get('goal',''))
    for message in task.get('answers',[])+task.get('requests',[])[1:]:
        result=resolve(result,message['text'])
    return result


def missing(chats,saved):
    unavailable=[]
    for entry in saved['task']['files']:
        try:
            with chats.service.media.opened(entry['ref'],('chat',saved['id'])):pass
        except (PythonFailure,OSError):
            unavailable.append(entry['field'])
    return unavailable


def reason(message,run):
    from .agents import TERMINAL
    state=run.get('state',message.get('state',''))
    if state=='waiting_for_answer' and run.get('pending'):return 'question'
    if state not in TERMINAL:return 'working'
    if not run.get('end_confirmed') or not message.get('end_confirmed') or run.get('active'):return 'unknown'
    if state=='succeeded':return 'complete'
    if state=='cancelled':return 'cancelled'
    if state.endswith('_timeout') or state=='budget_time':return 'timeout'
    if state.startswith('budget_') or run.get('limit_reason'):return 'limit'
    if state in ('revoked','denied') or run.get('chat_context',{}).get('planning_mode')=='unsupported':return 'unavailable'
    if run.get('plan_diagnostic'):return 'invalid'
    code=run.get('failure_code') or next((e.get('error_code') for e in reversed(run.get('trace',[])) if e['type']=='model'),None)
    if code in ('model_not_ready','missing_entity','model_unavailable','tools_unsupported','model_load_failed'):return 'unavailable'
    if code in ('tool_arguments_invalid','tool_unknown'):return 'invalid'
    return 'failed'


def issue_location(issue,task,draft):
    import re
    result={k:issue[k] for k in ('code','path','reference','sources') if k in issue}
    steps=(task.get('plan') or {}).get('steps',[])
    ids=[row.get('id') for row in draft or steps]
    match=re.match(r'^\.steps\.([a-zA-Z_][a-zA-Z_0-9]*)',issue.get('path','')[1:])
    for name,key in [('stage','step_number'),('source','source_number')]:
        sid=issue.get(name)
        if not sid and name=='stage' and match:sid=match[1]
        if sid and sid in ids:result[key]=ids.index(sid)+1
    return result


def project(chats,saved):
    task=saved['task']
    if task['phase'] not in ('planning','clarify'):return None
    message=next((m for m in reversed(saved['messages']) if m.get('agent_run_id')),None)
    if not message:return None
    key=message['agent_run_id']
    if (saved.get('active') or task.get('attempt') or key)!=key:return None
    run=chats.service.agents._read(key)
    if run.get('caller',{}).get('chat_id')!=saved['id'] or run.get('chat_context',{}).get('authoring'):return None
    state=reason(message,run)
    if state=='complete':return None
    if saved.get('active') and state!='question':state='working' if not run['state']=='unknown' else 'unknown'
    retry=state not in ('unknown','question','working') and task['phase']=='clarify' and not saved.get('active')
    absent=missing(chats,saved) if retry else []
    diagnostic=run.get('plan_diagnostic') or {}
    return dict(reason=state,attempt=key,revision=task['revision'],missing=absent,
                actions=(['replace_input'] if absent else ['replan','edit','new']) if retry else ['answer'] if state=='question' else ['check'],
                files=len(task['files']),answers=len(task.get('answers',[])),
                corrections=max(0,len(task.get('requests',[]))-1),runs=len(task.get('runs',[])),
                issues=[issue_location(i,task,diagnostic.get('draft')) for i in diagnostic.get('issues',[])],
                draft=diagnostic.get('draft',[]),remaining=diagnostic.get('remaining',0))


def select(chats,saved,body):
    from .task_chat import error
    from .chat_settings import defaults
    model=body.get('model')
    if saved['backend']=='remote':
        if model!=saved['model'] or not saved.get('allow_remote_tools') or body.get('confirm_remote') is not True:
            error('Confirm this remote transmission first.','remote_tools_confirmation_required')
        chats._provider(saved['provider_id'])
        return
    if not isinstance(model,str):error('Choose an available model.','model_not_ready')
    try:
        profile=chats._profile(model)
        ready=(profile['kind']=='chat' and chats.service.local_ai.model(model)['state']=='ready'
               and profile['revision']==body.get('model_revision') and profile.get('tools_supported') is not False)
    except ModelError:
        ready=False
    if not ready:error('Choose a ready chat model with tool support.','model_not_ready')
    if model==saved['model']:return
    settings=defaults(profile,'local')
    saved.update(model=model,settings=settings,context_window=settings['context_tokens'])
    saved['model_metadata']=chats._model_metadata(saved)
    saved['context']['window']=settings['context_tokens']


def replan(chats,saved,body):
    from .task_chat import error
    status=project(chats,saved)
    if (chats.closing or not status or 'replan' not in status['actions']
            or body.get('attempt')!=status['attempt']):
        error('Check this attempt and its inputs.','task_revision_changed')
    if set(body)-{'action','revision','operation_id','model','model_revision','attempt','correction','confirm_remote'}:
        error('Choose one planning action.')
    correction=body.get('correction','')
    if not isinstance(correction,str) or len(correction.encode())>8192:
        error('Provide a short correction.','invalid_chat')
    select(chats,saved,body)
    return attempt(chats,saved,body)


def attempt(chats,saved,body,authoring=None):
    from .task_chat import error
    original=deepcopy(saved)
    saved['dialogue']=language(saved)
    saved['messages'].append(dict(id=new_id(),role='assistant',action=body['action'],content='',reasoning='',
                                   state='queued',end_confirmed=False,native_dispatch_started=False,
                                   model=saved['model'],request_kind='agent',backend=saved['backend'],accepted_at=time.time()))
    if len(encode(saved).encode())>current(chats.service)['conversation_bytes']:
        error('The conversation limit has been reached.','chat_full')
    return chats._send_agent(saved,original,authoring=authoring,decision=body)


def replace_input(chats,saved,body):
    from .task_chat import error
    status=project(chats,saved)
    if not status or body.get('field') not in status['missing'] or not isinstance(body.get('ref'),str):
        error('Select the missing input.','task_revision_changed')
    service=chats.service
    entry=next(v for v in saved['task']['files'] if v['field']==body['field'])
    owner=('owner',service.store.owner_id)
    info=service.media.metadata(body['ref'],owner)
    ref=service.media.bind(body['ref'],owner,('chat',saved['id']),preserve_filename=True)
    if saved['task'].get('plan') and ref!=entry['ref']:
        from .task_inputs import propose
        return propose(service,saved,entry['field'],dict(ref=ref,name=info['filename']))
    entry.pop('source',None)
    entry.update(ref=ref,name=info['filename'])
    saved['task']['files_changed']=True
