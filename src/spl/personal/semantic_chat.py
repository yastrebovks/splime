"""Cancellable Chat prelude for model-written memory, outside inference locks.

Only a newly accepted user request starts this work. Reads/reloads never start
models. LocalAI owns every service generation and proves END before the normal
answer is accepted. The transcript contains only the user's visible answer.
"""
from copy import deepcopy
from threading import Event, Thread

from .database import encode
from .local_python.service import PythonFailure
from .validation import new_id


def summary_usage(message):
    rows=(message.get('context_preparation') or {}).get('receipts',[])
    return {'input_tokens':sum(r.get('input_tokens') or 0 for r in rows),
            'output_tokens':sum(r.get('output_tokens') or 0 for r in rows),
            'usage_confirmed':all(r.get('usage_confirmed',False) for r in rows)}


def add_usage(fields,message):
    """Expose service costs without replacing the visible answer's metrics."""
    cost=summary_usage(message)
    if (message.get('context_preparation') or {}).get('native_model_requests'):
        fields['answer_input_tokens']=fields.get('input_tokens',0)
        fields['answer_output_tokens']=fields.get('output_tokens',0)
        fields['input_tokens']=fields.get('input_tokens',0)+cost['input_tokens']
        fields['output_tokens']=fields.get('output_tokens',0)+cost['output_tokens']
        fields['usage_confirmed']=fields.get('usage_confirmed',False) and cost['usage_confirmed']
    return fields


def recover(chats,saved,*,message=None):
    """Observe a prelude left by shutdown; never resume or replay it."""
    message=saved['messages'][-1] if message is None else message
    request=message.get('request_id') or saved.get('active')
    if request in chats.context_jobs:return
    preparation=message.get('context_preparation') or {}
    child=preparation.get('generation_id')
    ended=not child
    if child:
        try:g=chats.service.local_ai.generation(child)
        except PythonFailure as exc:
            if exc.code!='missing_entity':raise
        else:ended=bool(g.get('request_end_confirmed'))
    message.update(state='interrupted' if ended else 'unknown',end_confirmed=ended,
        error=message.get('error') or 'Personal stopped while preparing conversation memory. Your original input and history are saved; no answer was replayed.',
        error_code=message.get('error_code') or 'context_preparation_interrupted',queue_actions=[])
    if ended and saved.get('active')==request:saved['active']=None;saved.pop('active_kind',None)
    chats._save(saved)


def stop(chats,saved):
    request=saved['active'];record=chats.context_jobs.get(request)
    message=saved['messages'][-1]
    if record:record['cancel'].set()
    child=(record or {}).get('generation_id') or (message.get('context_preparation') or {}).get('generation_id')
    if child:chats.service.local_ai.cancel(child)
    message['state']='cancelling';message['queue_reason']='Stopping context preparation; waiting for the model request to end.'
    chats._save(saved)
    if not record:recover(chats,saved)


def start(chats,saved,response,messages,*,configuration,maximum,dispatch,usage,token_limit=None):
    """Start only a pressured local conversation supported by LocalAI.

    A cold plan decides whether useful old history exists. The gateway and
    final Chat preparation use the native tokenizer before any dispatch.
    """
    if not callable(getattr(chats.service.local_ai,'runtime_for',None)):return False
    from .context_memory import plan
    from .chat_media import plain_messages
    from .semantic_context import estimate
    from .chat_settings import maximum_context
    from .context_fit import context_ceiling
    window=context_ceiling(saved['settings'],maximum_context(chats._profile(saved['model'])))
    if not saved['settings'].get('automatic_tokens',True):window=configuration['context_tokens']
    budget=max(1,window-min(maximum,window//3))
    if saved.get('context_semantic_memory'):
        from .semantic_memory import ground,restore
        from .generation_identity import resolved
        identity=resolved(chats._profile(saved['model']))
        # The remote byte ceiling is deliberately pessimistic and would make
        # a valid native memory look full after every short follow-up. Use the
        # same local cold estimate as the gateway; native preparation remains
        # authoritative before the main request is dispatched.
        counter=lambda rows:estimate(plain_messages(rows))
        grounded=ground(messages,saved['context_semantic_memory'],scope='chat:'+saved['id'],model_identity=identity,
            count=counter,input_limit=budget,memory_tokens=min(2048,max(32,budget//4)))
        if grounded.get('valid'):
            cached=restore(messages,grounded,saved['context_semantic_memory'],count=counter,input_limit=budget,model_identity=identity,scope='chat:'+saved['id'])
            # 82% starts the first compaction. A validated existing memory
            # gets the full reserved input allowance before being replaced;
            # applying the start threshold again caused repeated paid calls.
            if cached.get('cache_valid'):return False
    fallback=plan(messages,count=lambda rows:estimate(plain_messages(rows)),input_limit=budget,
        prior=saved.get('context_memory'),scope='chat:'+saved['id'],memory_tokens=min(2048,max(32,budget//4)))
    if not fallback.get('memory'):return False
    # File bytes are never sent to the summarizer. Even their scoped references
    # must be authorized before an old history shortcut can mention them.
    media=getattr(chats.service,'media',None)
    if media:
        for row in messages:
            for ref in row.get('attachments',[]):media.resolve(ref,('chat',saved['id']))
    parent=new_id();entity=saved['id'];record={'cancel':Event(),'generation_id':None}
    response.update(request_id=parent,request_kind='context_memory',state='loading',
        queue_reason='Preparing conversation memory with the selected local model.',
        queue_actions=[],context_preparation={'state':'queued','method':'semantic','native_model_requests':0,'receipts':[],
            'notice':'Preparing a concise memory of earlier conversation. The original history stays saved.'})
    saved.update(active=parent,active_kind='context_memory')
    chats._save(saved)
    chats.context_jobs[parent]=record
    def guard():
        if record['cancel'].is_set() or chats.closing:
            raise PythonFailure('task_cancelled',409,'Context preparation was stopped.')
    def change(state):
        with chats.lock:
            current=chats._read(entity)
            if current.get('active')!=parent:return
            msg=current['messages'][-1]
            msg['context_preparation']={**msg.get('context_preparation',{}),**deepcopy(state)}
            if state.get('notice'):msg['queue_reason']=state['notice']
            chats._save(current)
    def reserve(key,input_tokens,output_tokens):
        with chats.lock:
            current=chats._read(entity)
            if current.get('active')!=parent:guard();raise PythonFailure('request_cancelled',409,'The accepted request changed.')
            msg=current['messages'][-1]
            spent=(msg.get('context_preparation') or {}).get('spent_tokens',0)
            msg['token_reservation']=spent+input_tokens+output_tokens
            chats._save(current)
    def accepted(g,key):
        record['generation_id']=g['id']
        change({'generation_id':g['id'],'state':'summarizing','notice':'Condensing earlier conversation with the selected local model.'})
        if record['cancel'].is_set():chats.service.local_ai.cancel(g['id'])
    def finish_error(exc):
        with chats.lock:
            current=chats._read(entity)
            if current.get('active')!=parent:return
            msg=current['messages'][-1]
            child=record.get('generation_id')
            unknown=bool(child)
            if child:
                try:generation=chats.service.local_ai.generation(child)
                except (PythonFailure,OSError):pass
                else:unknown=not bool(generation.get('request_end_confirmed'))
            cancelled=record['cancel'].is_set() or chats.closing
            msg.update(state='unknown' if unknown else 'cancelled' if cancelled else 'failed',
                end_confirmed=not unknown,error=None if cancelled and not unknown else getattr(exc,'public_message',str(exc)),
                error_code=getattr(exc,'code','context_preparation_failed'),queue_reason=None)
            cost=summary_usage(msg)
            msg.update(input_tokens=cost['input_tokens'],output_tokens=cost['output_tokens'],usage_confirmed=cost['usage_confirmed'] and not unknown)
            if not unknown:current['active']=None;current.pop('active_kind',None)
            chats._save(current)
    def worker():
        try:
            from .semantic_context import summarize
            guard()
            result=summarize(chats.service,saved['model'],messages,fallback,
                configuration={**configuration,'context_tokens':window},input_limit=budget,
                prior=saved.get('context_semantic_memory'),prior_attempt=saved.get('context_semantic_attempt'),
                scope='chat:'+entity,
                cancelled=lambda:record['cancel'].is_set() or chats.closing,
                on_state=change,on_accepted=accepted,reserve=reserve,remaining_tokens=None if token_limit is None else max(0,token_limit-estimate(plain_messages(fallback['messages']))-maximum))
            guard()
            with chats.lock:
                current=chats._read(entity)
                if current.get('active')!=parent:return
                msg=current['messages'][-1]
                receipt={k:deepcopy(result[k]) for k in ('status','reason','receipts','spent_tokens','native_model_requests','attempt_key') if k in result}
                receipt['state']='ready';receipt['method']='semantic' if result.get('memory') else 'extractive'
                msg['context_preparation']={**msg.get('context_preparation',{}),**receipt}
                msg['queue_reason']='Preparing the response.'
                if result.get('memory'):
                    current['context_semantic_memory']=deepcopy(result['memory'])
                    current['context_memory']=deepcopy(fallback['memory'])
                if result.get('attempt_key'):
                    current['context_semantic_attempt']={'key':result['attempt_key'],**receipt,
                        'binding':deepcopy(result.get('attempt_binding'))}
                usage['tokens']=result.get('spent_tokens',0)
                chats._save(current)
            guard()
            dispatch(guard)
        except (PythonFailure,OSError,ValueError,KeyError,TypeError) as exc:
            finish_error(exc)
        finally:
            with chats.lock:chats.context_jobs.pop(parent,None)
    thread=Thread(target=worker,daemon=True,name='personal-context-memory');record['thread']=thread
    try:thread.start()
    except RuntimeError:
        chats.context_jobs.pop(parent,None)
        saved['active']=None;saved.pop('active_kind',None)
        response.update(state='failed',end_confirmed=True,error='Conversation memory could not start. The original input is saved.')
        chats._save(saved)
        raise
    return True
