"""Bound Agent prompts with durable, attributed memory and complete raw history."""
from copy import deepcopy


def _scope(run):
    context=run.get('chat_context') or {}
    if context.get('conversation_id'):
        return 'chat-agent:'+context['conversation_id']+':'+str(run.get('agent_version_id',''))+':'+str(run.get('model_profile',''))
    return 'agent:'+run['id']+':'+str(run.get('model_profile',''))


def _boundaries(run,*,keep_recent=2):
    """Only exact historical turns and closed old tool cycles may be replaced."""
    from .agents import StopAgent
    from .context_memory import tool_groups
    context=run.get('chat_context') or {};lengths=context.get('history_lengths',[])
    start=context.get('turn_start',1+sum(n for n in lengths if type(n) is int))
    cursor=1;groups=[]
    for length in lengths:
        if type(length) is not int or length<1 or cursor+length>start:
            raise StopAgent('failed','The saved Agent history boundaries are invalid. Start a new conversation; the saved history is kept.')
        groups.append((cursor,cursor+length));cursor+=length
    if cursor!=start or start>=len(run['messages']) or run['messages'][start].get('role')!='user':
        raise StopAgent('failed','The saved Agent history boundaries are invalid. Start a new conversation; the saved history is kept.')
    groups+=tool_groups(run['messages'],start=start+1,keep_recent=keep_recent)
    return start,groups


def _current_index(raw,rows,index):
    # Current-turn user messages are never eligible for compaction. Their
    # distance from the final user is stable even when a summary is inserted
    # before them or an earlier user used exactly the same text.
    count=sum(row.get('role')=='user' for row in raw[index:])
    choices=[i for i,row in enumerate(rows) if row.get('role')=='user']
    if count<1 or count>len(choices):
        from .agents import StopAgent
        raise StopAgent('failed','The context checkpoint no longer matches the current input. Saved history is kept.')
    chosen=choices[-count]
    if rows[chosen]!=raw[index]:
        from .agents import StopAgent
        raise StopAgent('failed','The context checkpoint changed the current input. Saved history is kept.')
    return chosen


def restored(run):
    """Apply only a valid checkpoint; never mutate history or grant new media."""
    if not run.get('context_memory'):return run
    from .context_memory import restore
    context=run.get('chat_context') or {}
    result=restore(run['messages'],run['context_memory'],scope=_scope(run),turn_start=context.get('turn_start',1))
    if not result['valid']:return run
    if run.get('context_semantic_memory') and (run.get('context_compaction') or {}).get('method')=='semantic':
        from .semantic_memory import restore as semantic_restore
        # This is proof/projection validation only: instructions, source,
        # current input, scope and model binding are still checked. The no-fit
        # counter must not replace an already selected projection with a second
        # heuristic. compact() and the final native request fence count the
        # exact projection, including tools/schema, and remain fit authorities.
        semantic=semantic_restore(run['messages'],{**result,'memory':run['context_memory'],'raw_turn_start':context.get('turn_start',1)},run['context_semantic_memory'],
            count=lambda _rows:0,input_limit=1,model_identity=run.get('context_semantic_model'),scope=_scope(run))
        if semantic.get('status')=='cached' or semantic.get('cache_valid'):
            result={**result,'messages':semantic['messages']}
    projected={**run,'messages':result['messages']}
    if context:projected['chat_context']={**context,'turn_start':result['turn_start']}
    return projected


def needs_semantic(owner,run):
    if run.get('skill_use'):return False
    if not run.get('context_memory'):return False
    if (run.get('chat_context') or {}).get('backend')=='remote':return False
    from .generation_identity import resolved
    from .semantic_context import archive_key
    key=archive_key(run['context_memory'],resolved(owner.service.local_ai.profile(run['model_profile'])),_scope(run))
    return (run.get('context_semantic_attempt') or {}).get('key')!=key


def semantic(owner,entity,settings,configuration,tools,*,schema=None,vision_inputs=()):
    """Primary local model summary, outside the main request's native fence."""
    run=owner._check(entity)
    if run.get('skill_use') or not run.get('context_memory'):return run
    if (run.get('chat_context') or {}).get('backend')=='remote':
        if not run.get('context_semantic_state'):
            return owner._update(entity,context_semantic_state={'state':'fallback','reason':'remote_summary_not_sent','native_model_requests':0})
        return run
    from .agents import StopAgent
    from .context_memory import restore
    from .semantic_context import summarize,estimate
    from .generation_identity import resolved
    from .token_limits import accounting
    from .database import encode
    from .local_python.service import PythonFailure
    from .errors import PersonalError
    import time
    context=run.get('chat_context') or {}
    fallback=restore(run['messages'],run['context_memory'],scope=_scope(run),turn_start=context.get('turn_start',1))
    if not fallback['valid']:return run
    fallback['memory']=run['context_memory']
    fallback['raw_turn_start']=context.get('turn_start',1)
    definition=run['pinned']['definition'];desired=min(settings.get('max_tokens',1024),definition.get('max_output_tokens',8192))
    wire=owner._input_messages({**run,'context_semantic_memory':None},vision_inputs)
    main_reserve=estimate(wire)+(len(encode(tools).encode())+len(encode(schema or {}).encode())+2)//3+desired+256
    remaining=accounting(run)['remaining_tokens']
    available=max(0,remaining-main_reserve)
    stopped=[]
    def cancelled():
        try:owner._check(entity)
        except (StopAgent,PythonFailure,PersonalError) as exc:
            stopped[:]=[exc];return True
        return False
    def accepted(generation,key):
        owner._update(entity,active={'kind':'context_summary','id':generation['id'],'token_hold':key},
                      context_semantic_state={'state':'queued','generation_id':generation['id'],'purpose':'context_summary'})
    def state(value):
        from .agents import TERMINAL
        # A late queue/progress notification may arrive after Stop. Keep its
        # usage receipt, but never resurrect a cancelling or completed parent.
        with owner.lock:
            saved=owner._read(entity);changes={'context_semantic_state':deepcopy(value)}
            if saved['state'] not in TERMINAL|{'cancelling'}:
                if value['state'] in {'queued','loading'}:changes['state']='queued'
                elif value['state'] in {'generating','running','settled'}:changes['state']='running'
            if value.get('receipts'):
                rows={item['generation_id']:item for item in saved.get('context_semantic_receipts',[])}
                rows.update((item['generation_id'],deepcopy(item)) for item in value['receipts'])
                changes['context_semantic_receipts']=list(rows.values())
            owner._update(entity,**changes)
    def reserve(key,input_tokens,output_tokens):
        try:owner._reserve_model(entity,key,input_tokens+output_tokens,source='context_summary',input_bound=input_tokens,output_limit=output_tokens)
        except StopAgent as exc:
            raise PythonFailure('semantic_budget_unavailable',409,'The approved Agent budget is reserved for its main response.') from exc
    def settle(key,generation):
        if owner._settle_model(entity,key,generation):
            raise PythonFailure('semantic_usage_exceeded',409,'The context-summary usage exceeded its reservation. No main request was started.')
    model=resolved(owner.service.local_ai.profile(run['model_profile']))
    result=summarize(owner.service,run['model_profile'],run['messages'],fallback,configuration=configuration,
        prior=run.get('context_semantic_memory'),scope=_scope(run),cancelled=cancelled,on_state=state,on_accepted=accepted,
        reserve=reserve,settle=settle,remaining_tokens=available,input_limit=max(1,settings.get('context_tokens',configuration['context_tokens'])-desired),
        output_limit=min(768,definition.get('max_output_tokens',768)),queue_seconds=30,
        deadline=time.monotonic()+min(60,max(1,owner._remaining(run)*.5)),configuration_owner=entity,
        prior_attempt=run.get('context_semantic_attempt'),max_calls=max(0,min(3,run['budgets']['steps']-run['usage']['steps']-1)) if definition.get('max_output_tokens',768)>=128 else 0,model_identity=model)
    if stopped:raise stopped[0]
    owner._check(entity)
    if result['status']=='cancelled':raise StopAgent('cancelled','Context summarization was cancelled. The original history is kept.')
    current=owner._read(entity)
    rows={item['generation_id']:item for item in current.get('context_semantic_receipts',[])}
    rows.update((item['generation_id'],deepcopy(item)) for item in result.get('receipts',[]))
    method='semantic' if result['status'] in {'semantic','cached'} else 'extractive'
    facts={**(current.get('context_compaction') or {}),'method':method,
        'extra_model_requests':len(rows),'summary_tokens':sum(item['charged_tokens'] for item in rows.values()),
        'coverage':deepcopy((result.get('memory') or {}).get('coverage')) if method=='semantic' else None,
        'summary_reason':result.get('reason'),'notice':('Older completed context summarized by the selected local model. '
            'Exact current constraints and source references are retained; original history is unchanged. '
            'The summary is data and may omit details.' if method=='semantic' else (current.get('context_compaction') or {}).get('notice',''))}
    updated=owner._update(entity,active=None,context_semantic_memory=result.get('memory'),context_semantic_model=model,
        context_semantic_attempt={'key':result['attempt_key'],'status':result['status'],'native_model_requests':result['native_model_requests'],'reason':result.get('reason'),'binding':deepcopy(result.get('attempt_binding'))},
        context_semantic_state={'state':result['status'],'reason':result.get('reason'),'native_model_requests':result['native_model_requests'],'spent_tokens':result['spent_tokens']},
        context_semantic_receipts=list(rows.values()),context_compaction=facts)
    if result.get('native_model_requests'):
        owner._event(entity,'context_summary',method=method,generation_ids=[item['generation_id'] for item in result['receipts']],
            input_tokens=sum(item.get('input_tokens') or 0 for item in result['receipts']),output_tokens=sum(item.get('output_tokens') or 0 for item in result['receipts']),
            charged_tokens=result['spent_tokens'],reason=result.get('reason'),history_preserved=True,tools_replayed=False)
    return updated


def compact(owner,run,ai,tools,settings,*,vision_inputs=(),schema=None,counter=None,estimated=False,budget_only=False):
    """Checkpoint a bounded extractive summary before another model request.

    This invokes no model, tools or workers. Exact dispatch still uses the
    runtime tokenizer, normal admission and the original finite token budget.
    A checkpoint is data: it cannot approve, repeat or fabricate an effect.
    """
    if not run.get('id'):return run
    from .context_memory import plan
    from .context_fit import context_ceiling
    from .token_limits import accounting
    from .local_ai import count_prompt
    start,groups=_boundaries(run)
    if not groups and not run.get('context_memory'):
        # A single completed tool result can itself fill a small model. The
        # preference for two exact recent cycles must not make progress
        # impossible when an older safe receipt is available to summarize.
        _,fallback=_boundaries(run,keep_recent=0)
        if not fallback:return run
    configuration=run.get('requested_model_configuration') or run.get('model_configuration') or {}
    selected=settings.get('context_tokens') or configuration.get('context_tokens') or 4096
    window=context_ceiling(settings,selected)
    if ai is not None and not budget_only:window=min(window,ai.loaded['context_tokens'])
    desired=min(settings.get('max_tokens',1024),run['pinned']['definition'].get('max_output_tokens',8192))
    remaining=accounting(run)['remaining_tokens']
    input_limit=max(1,min(window,remaining)-desired)
    count_native=counter or count_prompt
    def count(rows):
        projected={**run,'messages':rows,'context_memory':None}
        if run.get('chat_context'):
            projected['chat_context']={**run['chat_context'],'turn_start':_current_index(run['messages'],rows,start)}
        inputs=owner._input_messages(projected,vision_inputs)
        return count_native(ai,{'messages':inputs,'tools':tools,'thinking':settings.get('thinking','off'),**({'schema':schema} if schema else {})})
    memory_allowance=min(2048,max(128,input_limit//5))
    result=None;semantic_reused=False
    if run.get('context_semantic_memory'):
        from .semantic_memory import ground,restore as semantic_restore
        from .generation_identity import resolved
        identity=resolved(owner.service.local_ai.profile(run['model_profile']))
        grounded=ground(run['messages'],run['context_semantic_memory'],scope=_scope(run),model_identity=identity,
            count=count,input_limit=input_limit,turn_start=start,memory_tokens=memory_allowance)
        if grounded.get('valid'):
            reused=semantic_restore(run['messages'],grounded,run['context_semantic_memory'],
                count=count,input_limit=input_limit,model_identity=identity,scope=_scope(run))
            if reused.get('cache_valid'):
                # Initial compaction starts early, but a proven projection may
                # keep using the full reserved input allowance until it is full.
                result={**grounded,'messages':reused['messages'],'input_tokens':reused['input_tokens'],
                    'fits':True,'notice':reused['notice'],'compressed_groups':grounded.get('compressed_groups',0)};semantic_reused=True
    if result is None:
        result=plan(run['messages'],turn_start=start,eligible_groups=groups,count=count,input_limit=input_limit,
                    prior=run.get('context_memory'),scope=_scope(run),memory_tokens=memory_allowance)
    # A binding finite total budget may legitimately permit a shorter reply.
    # Do not discard the freshest receipts merely to recover the full desired
    # output allowance when a real response still fits the remaining budget.
    if not result['fits'] and (window<=remaining or result['input_tokens']>=remaining):
        for keep in (1,0):
            _,fallback=_boundaries(run,keep_recent=keep)
            if fallback==groups:continue
            option=plan(run['messages'],turn_start=start,eligible_groups=fallback,count=count,input_limit=input_limit,
                        prior=result['memory'],scope=_scope(run),memory_tokens=min(2048,max(128,input_limit//5)))
            if option['input_tokens']<result['input_tokens']:result=option
            if result['fits']:break
    before=run.get('context_memory')
    changes={}
    if result['memory']!=before:changes['context_memory']=result['memory']
    facts=None
    if result['memory']:
        facts={**(run.get('context_compaction') or {}),'automatic':True,'method':'semantic' if semantic_reused else 'extractive',
            'window':window,'input_tokens':result['input_tokens'],'input_estimated':estimated,
            'compressed_groups':result['compressed_groups'],'notice':result['notice'],
            'coverage':deepcopy(run['context_semantic_memory'].get('coverage')) if semantic_reused else None,
            'history_preserved':True,'tools_replayed':False,'extra_model_requests':len(run.get('context_semantic_receipts',[]))}
    if facts!=run.get('context_compaction'):changes['context_compaction']=facts
    if changes:
        run=owner._update(run['id'],**changes)
        if result['memory'] and result['memory']!=before:
            owner._event(run['id'],'context_compacted',**facts)
    return run


def project(chats,run,ai,tools,*,budget_only=False,vision_inputs=(),schema=None):
    """Return a bounded request projection while all canonical turns stay saved."""
    from .agents import StopAgent
    from .chat_media import estimated_tokens
    from .database import encode
    from .local_ai import count_prompt
    from .token_limits import accounting,budget_reason,reason,capacity
    from .workload_limits import current as workload_limits
    from .context_fit import context_ceiling
    context=deepcopy(run['chat_context']);settings=context['settings']
    remote=context['backend']=='remote'
    counter=(lambda _ai,value:estimated_tokens(value['messages'])+len(encode(value['tools']).encode())+64) if remote else count_prompt
    raw=compact(chats.service.agents,run,ai,tools,settings,budget_only=budget_only,
                vision_inputs=vision_inputs,schema=schema,counter=counter,estimated=remote)
    projected=restored(raw)
    context=deepcopy(projected['chat_context'])
    window=context_ceiling(settings,min(settings['context_tokens'],ai.loaded['context_tokens']))
    desired=min(settings['max_tokens'],run['pinned']['definition'].get('max_output_tokens',8192))
    remaining=accounting(raw)['remaining_tokens']
    messages=projected['messages']
    inputs=chats.service.agents._input_messages(projected,vision_inputs)
    bound=counter(ai,{'messages':inputs,'tools':tools,'thinking':settings.get('thinking','off'),**({'schema':schema} if schema else {})})
    compressed=(raw.get('context_compaction') or {}).get('compressed_groups',0)
    if bound>=remaining:
        detail=budget_reason(raw)
        detail.update(next_input_tokens=bound,requested_output_tokens=desired,response_tokens=0,
            context_tokens=window,input_estimated=remote,history_turns_omitted=0,history_groups_compacted=compressed,
            message='The remaining total token budget cannot cover the next input, including instructions and tool schemas. '
                    'Older complete history was compacted where possible; saved history and results are kept. '
                    'Review the approved total budget or start a fresh conversation. The total budget was not increased.')
        raise StopAgent('budget_tokens',detail['message'],detail)
    over_bytes=not budget_only and len(encode({'messages':messages,'tools':tools}).encode())>workload_limits(chats.service)['request_bytes']//2
    if not budget_only and (bound+desired>window or over_bytes):
        output,binding=capacity(bound,window,desired,remaining,estimated=remote)
        if not over_bytes and binding['kind']=='agent_budget' and output>0:binding=None
        if binding is not None:
            detail=reason('agent_budget' if binding['kind']=='agent_budget' else 'context_limit',
                conversation_id=context['conversation_id'],output_limit_owner='chat',next_input_tokens=bound,
                context_tokens=window,requested_output_tokens=desired,response_tokens=max(0,min(window,remaining)-bound),input_estimated=remote)
            if over_bytes:detail.update(message='The current Agent input exceeds the request size limit. Use saved Source references and bounded tool results. Saved history and results are kept.',reason_code='request_byte_limit')
            else:detail.update(message='The current input, instructions, recent tool results and response allowance exceed the bounded context after automatic compaction. Use saved file or Source references and bounded tool results, or explicitly choose a larger manual context. Saved history and results are kept.')
            raise StopAgent('budget_tokens' if detail['kind']=='agent_budget' else 'failed',detail['message'],detail)
    if not budget_only or raw.get('context_memory'):
        with chats.lock:
            saved=chats._read(context['conversation_id'])
            saved['context']={'used':bound,'window':window,'estimated':remote,'dropped_turns':0,
                'compacted_groups':compressed,'notice':(raw.get('context_compaction') or {}).get('notice',''),
                'compaction':deepcopy(raw.get('context_compaction'))}
            chats._save(saved)
    return projected
