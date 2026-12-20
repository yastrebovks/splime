"""Per-request automatic sizing, bounded by model and approved response limits."""
from copy import deepcopy


AUTOMATIC_CONTEXT_LIMIT = 32768


def context_ceiling(settings, maximum_context):
    """Automatic planning is finite; an explicit manual window stays exact."""
    return min(maximum_context, AUTOMATIC_CONTEXT_LIMIT) if automatic(settings) else maximum_context


def automatic(settings):
    return settings.get('automatic_tokens', True) is True


def local_settings(owner,run):
    """One run's effective policy, without changing its approved definition.

    A standalone Agent has no Chat settings container. Preserve its selected
    placement and response ceiling while allowing the same context planning.
    Explicit manual settings remain exact.
    """
    context=run.get('chat_context') or {}
    selected=context.get('settings') or run.get('effective_model_settings') or run['pinned']['definition'].get('model_settings')
    if selected:return deepcopy(selected)
    definition=run['pinned']['definition']
    configuration=run.get('requested_model_configuration') or run.get('model_configuration') or owner._model_configuration(run['model_profile'])
    return {**deepcopy(configuration),'max_tokens':min(definition.get('max_output_tokens',1024),configuration['context_tokens']-1),
            'thinking':definition.get('thinking','off'),'automatic_tokens':True}


def fit(settings, maximum_context, input_tokens, *, output_ceiling=None):
    result=deepcopy(settings)
    if not automatic(settings):return result
    maximum_context=context_ceiling(settings,maximum_context)
    ceiling=output_ceiling if output_ceiling is not None else 8192
    output=min(max(settings['max_tokens'],8192),ceiling,maximum_context-1)
    needed=input_tokens+output+max(256,input_tokens//20)
    context=min(maximum_context,max(settings['context_tokens'],512))
    while context<needed and context<maximum_context:context=min(maximum_context,context*2)
    if needed>maximum_context:
        room=maximum_context-input_tokens-min(256,maximum_context//16)
        output=min(output,room if room>0 else max(1,maximum_context//3))
    result.update(context_tokens=context,max_tokens=min(output,context-1))
    return result


def adjustment(before,after,input_tokens):
    return {'automatic':True,'input_tokens':input_tokens,
            'requested_context_tokens':before['context_tokens'],'context_tokens':after['context_tokens'],
            'requested_max_tokens':before['max_tokens'],'max_tokens':after['max_tokens']}


def agent_request(owner,entity,ai,tools,schema,vision_inputs,configuration,settings,*,counter=None):
    """Count before trimming; a resize returns through the ordinary admission."""
    if not settings or not automatic(settings):return configuration,settings
    from .local_ai import count_prompt
    from .chat_settings import maximum_context
    run=owner._check(entity)
    from .agent_context import compact
    run=compact(owner,run,ai,tools,settings,vision_inputs=vision_inputs,schema=schema,counter=counter)
    bound=(counter or count_prompt)(ai,{'messages':owner._input_messages(run,vision_inputs),'tools':tools,
                          'thinking':settings.get('thinking','off'),**({'schema':schema} if schema else {})})
    selected=fit(settings,maximum_context(owner.service.chats._profile(run['model_profile'])),bound,
                 output_ceiling=run['pinned']['definition'].get('max_output_tokens',1024))
    desired={**configuration,'context_tokens':selected['context_tokens']}
    if selected!=settings:
        changes={'automatic_sizing':adjustment(settings,selected,bound),'requested_model_configuration':desired}
        if run.get('chat_context'):
            context=deepcopy(run['chat_context']);context['settings']=selected;changes['chat_context']=context
        else:changes['effective_model_settings']=selected
        owner._update(entity,**changes)
        owner._event(entity,'automatic_sizing',**changes['automatic_sizing'])
    return desired,selected


def preflight(owner,entity,tools,vision_inputs,configuration,settings):
    """Plan text before loading; native tokenization is authoritative.

    UTF-8 bytes are not tokens. The cold estimate avoids reserving an enormous
    context for JSON schemas or non-ASCII text; it never authorizes inference,
    accounting or admission. The exact count can require another ordinary
    reviewed resize. Binary/image payloads are never counted as prose.
    """
    if not settings or not automatic(settings):return configuration,settings
    from .database import encode
    from .chat_settings import maximum_context
    run=owner._check(entity)
    from .agent_context import compact
    def estimate(_ai,payload):
        text=[]
        for message in payload['messages']:
            value=message.get('content') or ''
            text.append(value if isinstance(value,str) else ''.join(p.get('text','') for p in value if isinstance(p,dict)))
        size=sum(len(value.encode()) for value in text)+len(encode(payload.get('tools',[])).encode())
        return (size*2+6)//7+max(256,16*len(payload['messages']))
    run=compact(owner,run,None,tools,settings,vision_inputs=vision_inputs,counter=estimate,estimated=True)
    messages=owner._input_messages(run,vision_inputs)
    text=[]
    for message in messages:
        value=message.get('content') or ''
        text.append(value if isinstance(value,str) else ''.join(p.get('text','') for p in value if isinstance(p,dict)))
    payload_bytes=sum(len(value.encode()) for value in text)+len(encode(tools).encode())
    bound=(payload_bytes*2+6)//7+max(256,16*len(messages))
    selected=fit(settings,maximum_context(owner.service.chats._profile(run['model_profile'])),bound,
                 output_ceiling=run['pinned']['definition'].get('max_output_tokens',1024))
    desired={**configuration,'context_tokens':selected['context_tokens']}
    if selected!=settings:
        facts={**adjustment(settings,selected,bound),'input_estimated':True,
               'estimate_method':'Cold UTF-8 planning approximation; native tokenizer checks before inference'}
        changes={'automatic_sizing':facts,'requested_model_configuration':desired}
        if run.get('chat_context'):
            context=deepcopy(run['chat_context']);context['settings']=selected;changes['chat_context']=context
        else:changes['effective_model_settings']=selected
        owner._update(entity,**changes)
        owner._event(entity,'automatic_sizing',**facts)
    return desired,selected
