"""Explicit remote text capabilities. Catalog operations never contact the network."""
from .local_python.service import PythonFailure
from .validation import digest


def options(value):
    protocol=value.get('protocol','compatible')
    planning=value.get('planning','tools')
    model=value.get('studio_model','')
    if (protocol not in ('compatible','openai','minimal') or planning not in ('json','tools')
            or not isinstance(model,str) or len(model)>256 or (model and not model.strip())
            or any(ord(c)<32 for c in model)):
        raise PythonFailure('invalid_provider',422,'Check the protocol, planning mode and model ID.')
    if model and value.get('confirm_studio') is not True:
        raise PythonFailure('remote_studio_consent',403,'Confirm sending the bound text of manual Studio runs to this model.')
    return dict(protocol=protocol,planning=planning,studio_model=model.strip())


def external(profile):
    return isinstance(profile,str) and profile.startswith('remote_') and len(profile)==39


def catalog(service):
    chats=getattr(service,'chats',None)
    if not hasattr(chats,'providers'):return
    for p in chats.providers():
        if not p.get('studio_model'):continue
        key='remote_'+p['id'].replace('-','')
        yield dict(id=key,provider_id=p['id'],model=p['studio_model'],placement='remote',
                   title='↗ '+p['name']+' · '+p['studio_model'],kind='chat',tasks={'chat':{}},
                   revision=digest([p['id'],p['base_url'],p['protocol'],p['studio_model']]))


def resolve(service,profile):
    for row in catalog(service):
        if row['id']==profile:return row
    raise PythonFailure('remote_profile_unavailable',409,'This Studio connection was removed. Explicitly select a new model.')


def payload(provider,model,messages,maximum,sampling,*,agent=False):
    protocol=provider.get('protocol','compatible')
    body=dict(model=model,messages=messages,stream=True)
    if protocol=='openai':
        body['max_completion_tokens']=maximum
    else:
        body['max_tokens']=maximum
        if protocol=='compatible':body.update(sampling)
    if agent and protocol!='minimal':body['stream_options']={'include_usage':True}
    return body


def check_response(response):
    status=response.status
    if status==200 and response.getheader('Content-Type','').lower().startswith('text/event-stream'):return
    # Never surface a raw provider error, an endpoint URL or request headers.
    code,message={
        401:('remote_auth','Check the API key for this provider.'),
        403:('remote_denied','Check access to the selected model.'),
        404:('remote_endpoint','Check the API base path and model ID.'),
        429:('remote_limit','Check the provider quota or rate limit before retrying.'),
        400:('remote_protocol','Check support for the selected protocol, context window and requested features.'),
    }.get(status,('remote_chat_refused','The provider did not accept the streaming request.'))
    raise PythonFailure(code,409,message)


ADAPTER_VERSION=1


def probe(chats,provider,model,feature):
    """One bounded synthetic call. No chat, library, files, history or execution rights."""
    from threading import Event
    from .chat_remote import RemoteAgentModel
    from .chat_settings import defaults
    from .validation import new_id
    import time
    settings=defaults({},'remote')
    context=dict(provider_id=provider['id'],model=model,settings=settings,budgets={'seconds':20},
                 planning_mode='required',outline={'synthetic':True})
    adapter=RemoteAgentModel(chats,context)
    key=new_id()
    value=dict(max_tokens=256,tools=[])
    contract=dict(type='object',properties={'answer':dict(type='string',enum=['OK'])},
                  additionalProperties=False,required=['answer'])
    if feature=='json':
        prompt='Return exactly this JSON object without any commentary: {"answer":"OK"}'
        value['schema']=contract
    elif feature=='tools':
        prompt='Call the verify_format tool exactly once with answer equal to OK.'
        value['tools']=[dict(type='function',function=dict(name='verify_format',
                        description='Validate a synthetic response. No action is performed.',parameters=contract))]
    else:
        prompt='Return only the word OK.'
    value['messages']=[dict(role='user',content=prompt)]
    adapter.generations[key]={}
    adapter._run(key,value,{'cancel':Event(),'connection':None})
    result=adapter.generation(key)
    passed=result['state']=='succeeded' and result.get('finish_reason')!='length'
    if feature=='json':passed=passed and result.get('result')=={'answer':'OK'}
    elif feature=='tools':passed=passed and len(result.get('tool_calls',[]))==1
    else:passed=passed and result.get('text','').strip()=='OK'
    return dict(model=model,feature=feature,passed=passed,adapter=ADAPTER_VERSION,checked_at=int(time.time()),
                code='' if passed else result.get('error_code') or 'unexpected_output')
