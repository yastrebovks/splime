"""Finite semantic archive requests through the ordinary selected local runtime.

No executor, model fallback, tool permission, download or budget increase lives
here. Callers own the durable checkpoint and accepted-generation lifecycle.
"""
from copy import deepcopy
import json
import time

from . import semantic_memory
from .generation_identity import resolved
from .local_python.service import PythonFailure
from .model_catalog import ModelError
from .validation import digest,new_id


TERMINAL={'succeeded','failed','cancelled','interrupted','unknown'}
MAX_CALLS=3
# Transport/source-policy fixes must not inherit an earlier failed attempt.
REQUEST_POLICY_VERSION=5


def archive_key(memory,model_identity,scope):
    return digest({'request_policy':REQUEST_POLICY_VERSION,'scope':scope,'model':model_identity,'source':memory.get('source_digest'),
                   'ranges':memory.get('ranges'),'covered_end':memory.get('covered_end')})


def estimate(messages):
    """Cold planning only; every dispatched request is counted natively."""
    size=0
    for row in messages:
        value=row.get('content') or ''
        if isinstance(value,str):size+=len(value.encode())
        elif isinstance(value,list):size+=sum(len(part.get('text','').encode()) for part in value if isinstance(part,dict))
    return (size+2)//3+32*len(messages)+64


def _attempt_binding(raw,identity,scope,configuration,output_limit,receipts):
    return {'policy':REQUEST_POLICY_VERSION,'model':digest(identity),'scope':digest(scope),
        'configuration':digest(configuration),'output_limit':output_limit,
        'messages':len(raw),'prefix_digest':digest(raw),'estimated_tokens':estimate(raw),
        'failed_native_requests':sum(row.get('native_dispatch_started') is True for row in receipts),
        'charged_tokens':sum(row['charged_tokens'] for row in receipts)}


def _failed_prefix_unchanged(raw,binding,identity,scope,configuration,output_limit):
    if type(binding) is not dict:return False
    if type(binding.get('failed_native_requests')) is not int or binding['failed_native_requests']<1:return False
    if any(binding.get(key)!=value for key,value in {'policy':REQUEST_POLICY_VERSION,'model':digest(identity),
        'scope':digest(scope),'configuration':digest(configuration),'output_limit':output_limit}.items()):return False
    number=binding.get('messages');size=binding.get('estimated_tokens')
    if type(number) is not int or not 0<number<=len(raw) or type(size) is not int or size<1:return False
    if digest(raw[:number])!=binding.get('prefix_digest'):return False
    # A few short follow-ups cannot turn the same failed model interpretation
    # into new information. Retry after substantial new material, never forever.
    return len(raw)-number<8 and estimate(raw)*2<size*3


def _fallback(fallback,reason,*,status='fallback',memory=None,receipts=(),attempt_key=None):
    spent=sum(row['charged_tokens'] for row in receipts)
    return {**deepcopy(fallback),'memory':memory,'method':'extractive' if status!='cached' else 'semantic',
        'status':status,'reason':reason,'receipts':deepcopy(list(receipts)),'spent_tokens':spent,
        'native_model_requests':len(receipts),'attempt_key':attempt_key}


def _receipt(generation,bound):
    undispatched=generation.get('native_dispatch_started') is False
    known=undispatched or generation.get('usage_confirmed') is True
    actual=0 if undispatched else (generation.get('input_tokens') or 0)+(generation.get('output_tokens') or 0) if known else bound
    if type(actual) is not int or actual<0:raise PythonFailure('semantic_usage_invalid',409,'The context-summary usage could not be reconciled. The main request was not started.')
    return {'generation_id':generation['id'],'state':generation['state'],
        'request_end_confirmed':bool(generation.get('request_end_confirmed')),
        'native_dispatch_started':bool(generation.get('native_dispatch_started')),
        'usage_confirmed':known,'input_tokens':(generation.get('input_tokens') or 0) if known else None,
        'output_tokens':(generation.get('output_tokens') or 0) if known else None,
        'charged_tokens':actual,'reserved_tokens':bound,'error_code':generation.get('error_code')}


def summarize(service,profile_id,raw_messages,fallback_result,*,configuration,prior=None,scope='',
              cancelled=None,on_state=None,on_accepted=None,reserve=None,settle=None,
              remaining_tokens=None,input_limit=None,count=None,output_limit=768,
              queue_seconds=30,deadline=None,configuration_owner=None,prior_attempt=None,max_calls=MAX_CALLS,
              model_identity=None):
    """Return a semantic checkpoint or an explicit confirmed-END fallback.

    ``remaining_tokens`` is the allowance for these auxiliary requests AFTER
    retaining useful main-input/reply capacity. ``reserve(key,input,output)``
    runs inside trusted native preparation, before inference; ``settle(key,g)``
    receives only the exact positively ended generation. The accepted hook is
    ``on_accepted(g,key)`` and never exposes a summary as the normal answer.
    """
    from .local_ai import count_prompt
    from .inference_adapter import output_schema
    window=configuration['context_tokens']
    limit=input_limit if input_limit is not None else max(1,window-output_limit)
    ceiling=min(max(1,output_limit),768,max(1,window//4))
    receipts=[]
    identity=resolved(service.local_ai.profile(profile_id))
    if model_identity is not None and identity!=model_identity:raise ValueError('The summary model identity changed.')
    archived=fallback_result.get('memory') or {}
    attempt_key=archive_key(archived,identity,scope)
    prior_binding=(prior_attempt or {}).get('binding')
    def fallback(reason,**options):
        result=_fallback(fallback_result,reason,attempt_key=attempt_key,**options)
        if result['status']=='fallback' and any(row.get('native_dispatch_started') for row in result['receipts']):
            result['attempt_binding']=_attempt_binding(raw_messages,identity,scope,configuration,ceiling,result['receipts'])
        elif prior_binding is not None:result['attempt_binding']=deepcopy(prior_binding)
        return result
    def notify(state,**facts):
        if on_state:on_state({'state':state,'purpose':'context_summary',**facts})
    def aborted():return bool(cancelled and cancelled())
    def guard():
        if aborted():raise PythonFailure('request_cancelled',409,'Context summarization was stopped. The original history is kept.')
    if aborted():return fallback('parent_cancelled',status='cancelled')
    final_count=count or estimate
    if prior:
        # A new question can change cold-plan ranges without changing the
        # archived source. Validate and re-ground that stable proven prefix
        # before comparing it with a newly selected fallback projection.
        grounded=semantic_memory.ground(raw_messages,prior,scope=scope,model_identity=identity,
            count=final_count,input_limit=limit,turn_start=fallback_result.get('raw_turn_start'),
            memory_tokens=min(2048,max(32,limit//4)))
        if grounded.get('valid'):
            cached=semantic_memory.restore(raw_messages,grounded,prior,count=final_count,input_limit=limit,model_identity=identity,scope=scope)
            if cached.get('status')=='cached' or cached.get('cache_valid'):
                return {**cached,'status':'cached','receipts':[],'spent_tokens':0,'native_model_requests':0,
                    'attempt_key':archive_key(grounded['memory'],identity,scope)}
    if not archived:return fallback('no_archive')
    cached=semantic_memory.restore(raw_messages,fallback_result,prior,count=final_count,input_limit=limit,model_identity=identity,scope=scope)
    if cached.get('status')=='cached' or cached.get('cache_valid'):
        return {**cached,'status':'cached','receipts':[],'spent_tokens':0,'native_model_requests':0,'attempt_key':attempt_key}
    if _failed_prefix_unchanged(raw_messages,prior_binding,identity,scope,configuration,ceiling):
        return fallback('archive_summary_backoff')
    if (prior_attempt or {}).get('key')==attempt_key:
        return fallback('archive_summary_already_attempted')
    allowed=min(MAX_CALLS,max_calls)
    if allowed<1 or remaining_tokens is not None and remaining_tokens<256:
        return fallback('summary_budget_reserved_for_main_request')
    if not 0<queue_seconds<=60:raise ValueError('Context summary queue must be between zero and 60 seconds.')
    end_by=min(time.monotonic()+60,deadline) if deadline is not None else time.monotonic()+60
    runtime=service.local_ai.runtime_for(profile_id)
    structured_output=True
    prepared=semantic_memory.prepare(raw_messages,fallback_result,count=estimate,input_limit=limit,
        model_identity=identity,prior=prior,scope=scope,max_calls=allowed,output_limit=ceiling,
        summary_input_limit=max(1,min(6144,window-ceiling-128)))
    while prepared.get('status')=='request' and len(receipts)<allowed:
        if aborted():return fallback('parent_cancelled',status='cancelled',receipts=receipts)
        left=None if remaining_tokens is None else remaining_tokens-sum(row['charged_tokens'] for row in receipts)
        request={name:deepcopy(prepared['request'][name]) for name in ('messages','max_tokens') if name in prepared['request']}
        if structured_output and prepared['request'].get('schema') is not None:
            try:request['schema']=deepcopy(output_schema(prepared['request']['schema']))
            except ModelError:structured_output=False
        if left is not None and estimate(request['messages'])+min(128,ceiling)>=left:
            return fallback('summary_budget_reserved_for_main_request',receipts=receipts)
        if time.monotonic()>=end_by:
            return fallback('summary_deadline',receipts=receipts)
        key=new_id();accepted=None;bound=0;reserved=False;timed_out=False
        summary_configuration=deepcopy(configuration)
        wanted=max(512,estimate(request['messages'])+ceiling+256)
        chosen=512
        while chosen<wanted and chosen<min(window,8192):chosen=min(window,8192,chosen*2)
        summary_configuration['context_tokens']=min(window,max(512,chosen))
        loaded=runtime.loaded or {}
        actual=loaded.get('configuration') or {}
        if loaded.get('profile_id')==profile_id and actual and all(actual.get(key)==configuration.get(key) for key in ('run_on','gpu_layers')) and summary_configuration['context_tokens']<=loaded.get('context_tokens',0)<=window:
            summary_configuration=deepcopy(actual)
        def accepted_hook(generation):
            nonlocal accepted
            accepted=deepcopy(generation)
            if on_accepted:on_accepted(generation,key)
        def prepare(native,payload):
            nonlocal bound,reserved
            guard()
            input_tokens=count_prompt(native,payload)
            maximum=min(payload['max_tokens'],native.loaded['context_tokens']-input_tokens)
            if left is not None:maximum=min(maximum,left-input_tokens)
            if maximum<min(128,ceiling):
                raise PythonFailure('semantic_context_budget',409,'This archive does not leave enough room for a reliable context summary. The bounded original excerpts are kept.')
            payload['max_tokens']=maximum
            if not reserved:
                if reserve:reserve(key,input_tokens,maximum)
                bound=input_tokens+maximum;reserved=True
            return payload['messages']
        notify('queued',call=len(receipts)+1)
        request.update(profile_id=profile_id,session_id='summary-'+key,tools=[],cache=False,thinking='off')
        for negotiation in range(2):
            # The state callback may itself spend the remaining deadline.
            if aborted():return fallback('parent_cancelled',status='cancelled',receipts=receipts)
            if time.monotonic()>=end_by:return fallback('summary_deadline',receipts=receipts)
            try:
                runtime.chat(request,request_label='Summarizing earlier context',configuration=summary_configuration,
                    configuration_owner=configuration_owner,queue_seconds=min(queue_seconds,max(.1,end_by-time.monotonic())),
                    on_accepted=accepted_hook,guard=guard,prepare_messages=prepare,
                    options={'temperature':0,'allow_length':True,'check_context':True})
            except (PythonFailure,ModelError,OSError) as exc:
                if accepted is None:
                    # Only local preacceptance schema negotiation may retry.
                    # Once a generation exists, its exact END is authoritative.
                    if negotiation==0 and not reserved and 'schema' in request and getattr(exc,'code',None) in {'output_schema_unsupported','invalid_schema'}:
                        request.pop('schema');structured_output=False
                        if aborted():return fallback('parent_cancelled',status='cancelled',receipts=receipts)
                        if time.monotonic()>=end_by:return fallback('summary_deadline',receipts=receipts)
                        continue
                    return fallback(getattr(exc,'code','summary_unavailable'),receipts=receipts)
            break
        if accepted is None:raise PythonFailure('semantic_request_missing',409,'The context-summary request was not durably accepted.')
        generation=runtime.generation(accepted['id'])
        last_state=None
        while generation['state'] not in TERMINAL:
            if generation['state']!=last_state:
                last_state=generation['state'];notify(generation['state'],generation_id=generation['id'],queue_reason=generation.get('queue_reason'))
            if aborted() or time.monotonic()>=end_by:
                timed_out=not aborted()
                runtime.cancel(generation['id'])
                stop_by=time.monotonic()+7
                while time.monotonic()<stop_by:
                    generation=runtime.generation(generation['id'])
                    if generation['state'] in TERMINAL:break
                    time.sleep(.04)
                break
            time.sleep(max(0,min(.03,end_by-time.monotonic())))
            generation=runtime.generation(generation['id'])
        if not generation.get('request_end_confirmed'):
            exc=PythonFailure('task_end_unknown',409,'The context-summary request has not confirmed END. The main request was not started; its reservation remains held.')
            exc.details={'generation_id':generation['id'],'purpose':'context_summary','profile_id':profile_id,'token_hold':key}
            raise exc
        if settle:settle(key,generation)
        receipt={**_receipt(generation,bound),'structured_output':'schema' in request};receipts.append(receipt)
        notify('settled',receipts=deepcopy(receipts),spent_tokens=sum(row['charged_tokens'] for row in receipts),native_model_requests=len(receipts))
        if receipt['charged_tokens']>bound and reserved:
            return fallback('summary_usage_exceeded_reservation',receipts=receipts)
        if aborted():return fallback('parent_cancelled',status='cancelled',receipts=receipts)
        if timed_out:return fallback('summary_deadline',receipts=receipts)
        if generation['state']!='succeeded':
            return fallback(generation.get('error_code') or 'summary_model_failed',receipts=receipts)
        prepared=semantic_memory.accept(raw_messages,fallback_result,prepared['state'],generation.get('result') or generation.get('text',''),
            count=final_count,input_limit=limit,model_identity=identity,scope=scope,
            finish_reason=generation.get('finish_reason','stop'),tool_calls=generation.get('tool_calls'),refusal=bool(generation.get('refusal')))
    if prepared.get('status') in {'semantic','cached','accepted'} or prepared.get('method')=='semantic':
        notify('succeeded',native_model_requests=len(receipts))
        return {**prepared,'status':'semantic','receipts':receipts,'spent_tokens':sum(row['charged_tokens'] for row in receipts),
            'native_model_requests':len(receipts),'attempt_key':attempt_key}
    return fallback(prepared.get('reason') or 'summary_invalid_or_incomplete',receipts=receipts)
