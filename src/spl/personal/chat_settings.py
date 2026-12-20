"""Bounded per-conversation settings; native load planning reuses product estimates."""
from copy import deepcopy
import math
from .local_python.service import PythonFailure

SAMPLING={'temperature','top_p','top_k','min_p','repeat_penalty','presence_penalty','frequency_penalty','seed','stop'}
REMOTE={'temperature','top_p','presence_penalty','frequency_penalty','seed','stop','context_tokens','max_tokens'}
LOCAL=REMOTE|{'top_k','min_p','repeat_penalty','run_on','gpu_layers','thinking','automatic_tokens'}

def invalid(message):raise PythonFailure('invalid_chat_settings',422,message)

def maximum_context(profile):return profile.get('context_tokens') or 4096

def defaults(profile,backend):
    context=min(8192,maximum_context(profile)) if backend=='local' else 8192
    result=dict(context_tokens=context,max_tokens=min(2048,context//3),temperature=.7,top_p=.95,presence_penalty=0.,frequency_penalty=0.,seed=-1,stop=[])
    if backend=='local':
        result.update(top_k=40,min_p=.05,repeat_penalty=1.,run_on='auto',gpu_layers=-1,automatic_tokens=True)
        name=profile.get('id','')
        # Publisher non-thinking general-task guidance. Source links are in the report.
        if name.startswith('qwen3.5-'):result.update(temperature=.7,top_p=.8,top_k=20,min_p=0.,presence_penalty=1.5)
        if name.startswith('qwen3.6-'):result.update(temperature=.6,top_p=.95,top_k=20,min_p=0.)
        if profile.get('thinking_supported'):result['thinking']='off'
    result.update({k:v for k,v in profile.get('recommended_sampling',{}).items() if k in result})
    return result

def checked_settings(value,profile,backend,base=None):
    if not isinstance(value,dict) or set(value)-(LOCAL if backend=='local' else REMOTE):invalid('This backend does not support one of these settings.')
    result={**(base or defaults(profile,backend)),**deepcopy(value)}
    if 'automatic_tokens' in result and type(result['automatic_tokens']) is not bool:invalid('Automatic context and response sizing must be on or off.')
    if 'thinking' in value and not profile.get('thinking_supported'):invalid('This model template does not expose a thinking switch.')
    for key,lo,hi in [('temperature',0,2),('top_p',.000001,1),('min_p',0,1),('repeat_penalty',0,2),('presence_penalty',-2,2),('frequency_penalty',-2,2)]:
        if key in result and (type(result[key]) not in (int,float) or not math.isfinite(result[key]) or not lo<=result[key]<=hi):invalid(key+' is outside the supported range.')
    for key,lo,hi in [('top_k',0,1000),('seed',-1,2147483647),('context_tokens',512,maximum_context(profile) if backend=='local' else 9007199254740991),('max_tokens',1,maximum_context(profile)-1 if backend=='local' else result['context_tokens']-1),('gpu_layers',-1,65536)]:
        if key in result and (type(result[key]) is not int or not lo<=result[key]<=hi):invalid(key+' is outside the supported range.')
    if result['max_tokens']>=result['context_tokens']:invalid('Output tokens must be fewer than context tokens.')
    if 'run_on' in result and result['run_on'] not in {'auto','cpu','gpu'}:invalid('Choose Auto, GPU or CPU.')
    if 'thinking' in result and result['thinking'] not in {'off','on'}:invalid('Choose thinking on or off.')
    if not isinstance(result['stop'],list) or len(result['stop'])>4 or any(not isinstance(s,str) or not 1<=len(s.encode())<=128 for s in result['stop']):invalid('Use up to four stop sequences, one per line.')
    return result

def configuration(settings):return {k:settings[k] for k in ('context_tokens','run_on','gpu_layers')}

def checked_configuration(value,profile):
    if not isinstance(value,dict) or set(value)-{'context_tokens','run_on','gpu_layers'}:invalid('Choose a bounded context, Auto/GPU/CPU and GPU layer count.')
    return configuration(checked_settings({**value,'max_tokens':1},{**profile,'context_tokens':profile.get('context_tokens') or 262144},'local'))

def sampling(settings,*,remote=False):return {k:v for k,v in settings.items() if k in SAMPLING and not (k=='stop' and not v) and not (remote and k=='seed' and v==-1)}

def capture_configuration(service,profile):
    # Another Chat's resident configuration is not this caller's saved policy.
    # Read pinned GGUF facts even while unloaded; unknown is not a 4096 maximum.
    limits=service.host.policy()['limits'];p=service.chats._profile(profile)
    context=limits.get('model_context_tokens',4096)
    if p.get('context_tokens'):context=min(context,p['context_tokens'])
    return {'context_tokens':context,
            'run_on':{'off':'cpu','on':'gpu'}.get(limits.get('gpu_use'),'auto'),'gpu_layers':limits.get('gpu_layers',-1)}

def _resident_memory(ai,profile,demand,settings,installed):
    """Read-only proof of existing host memory; never credit a future unload."""
    from .generation_identity import matches,resolved
    from .runtime_recovery import process_state,read_record,matches_worker
    from contextlib import nullcontext
    with ai.lock if hasattr(ai,'lock') else nullcontext():
        loaded=ai.loaded;server=getattr(ai,'server',None)
        identity=(loaded or {}).get('model_identity') or {}
        if (installed.get('state')!='ready' or installed.get('hash_verified') is not True
                or installed.get('placement')!='host'
                or not loaded or loaded.get('state')!='loaded' or loaded.get('exit_confirmed') is not False
                or loaded.get('profile_id')!=profile['id'] or loaded.get('placement')!='host'
                or identity.get('status')!='recorded' or identity.get('source')!='native load snapshot'
                or not matches(identity,resolved(profile)) or loaded.get('configuration')!=configuration(settings)
                or loaded.get('runtime_sha256')!=demand.get('runtime_sha256') or not demand.get('runtime_sha256')
                or loaded.get('backend')!=demand.get('backend') or len(ai.slots)!=demand['configuration']['slots']
                or any(identity.get('engine',{}).get(key)!=loaded.get(key) for key in ('runtime_sha256','backend','placement'))
                or not server or loaded.get('process_identity')!=getattr(server,'identity',None)
                or not loaded.get('process_identity') or str(server.directory)!=loaded.get('process_directory')):
            return None
        reservation=ai._own_reservation()
        if type(reservation.get('memory_bytes')) is not int or reservation['memory_bytes']<=0:return None
        status=read_record(server.directory/'status.json')
        worker=read_record(server.directory/'worker-identity.json')
        if (not status or status.get('state')!='running' or status.get('exit_confirmed') is not False
                or process_state(server.identity)!='alive' or not worker or not matches_worker(worker)):
            return None
        return reservation['memory_bytes']

def runtime_plan(service,model,settings):
    from .local_ai import estimate,runtime_profile
    from .gpu import selected_gpu,offload_plan
    ai=service.local_ai.runtime_for(model);profile=ai.profile(model);host=ai.hardware_view();limits=service.host.policy()['limits']
    gpu=selected_gpu(host,limits.get('gpu_device',-1));ready=bool(gpu and gpu.get('available'))
    use={'cpu':'off','gpu':'on','auto':limits.get('gpu_use','auto')}[settings['run_on']]
    installed=getattr(ai.owner,'models',{}).get(model,{})
    selected_runtime=ai.request_runtime(host,limits={**limits,'gpu_use':use},preference='auto' if settings['run_on']=='gpu' else None)[0] if hasattr(ai,'request_runtime') else {}
    docker=installed.get('placement')=='docker'
    if docker:
        facts=service.placements.docker()
        import platform
        if not (installed.get('runtime_backend')=='CUDA' and facts.get('nvidia_runtime') and platform.system()=='Linux'):use='off'
    if gpu and (selected_runtime.get('backend')=='CUDA' or docker and installed.get('runtime_backend')=='CUDA'):
        gpu={**gpu,'backend':'CUDA','available':bool(gpu.get('driver',{}).get('loaded') and gpu.get('cuda',{}).get('driver_max_version'))}
    cuda=getattr(ai.owner,'official_cuda',None)
    force_cpu=use=='off' or settings['run_on']=='auto' and cuda and cuda.selection['backend']=='CPU'
    slots=1 if profile.get('kind')=='embedding' or 'text.rerank' in profile.get('tasks',{}) else limits.get('model_slots',1)
    profile=runtime_profile(profile,installed)
    fit=estimate(profile,host,settings['context_tokens'],slots,'off' if force_cpu else use,limits.get('gpu_device',-1))
    held_vram=sum(r.loaded.get('vram_bytes',0) for r in ai.owner._members() if r.loaded and r.loaded.get('gpu_device_id')==(gpu or {}).get('id')) if hasattr(ai.owner,'_members') else 0
    plan=offload_plan(profile,fit,gpu,use,settings['gpu_layers'],held_vram)
    if force_cpu or selected_runtime.get('backend')=='CPU' and not (docker and installed.get('runtime_backend')=='CUDA'):plan=offload_plan(profile,fit,None,'off',0,0)
    runtime_sha=installed.get('runtime_sha256') if docker else selected_runtime.get('sha256',installed.get('runtime_sha256'))
    from .memory_admission import assessment,demand_identity,calibrate
    demand={**demand_identity(profile,runtime_sha,plan['backend'],'docker' if docker else 'host',configuration(settings),slots,(gpu or {}).get('unified_memory')),
            'memory_bytes':plan['ram_bytes']+(128<<20 if docker else 0),'vram_bytes':plan['vram_bytes'],
            'memory_terms':fit['terms'],**({'docker_memory_bytes':plan['ram_bytes']} if docker else {})}
    demand=calibrate({**demand,'memory_observations':deepcopy(getattr(ai,'memory_observations',[]))})
    memory=assessment(service,demand)
    resident=_resident_memory(ai,profile,demand,settings,installed)
    if resident is not None and not memory['hard_exceeded']:
        summary='This exact model and configuration are already loaded. No additional model memory is needed for reuse. CPU, request slots, current pressure and Resources limits are checked separately before work starts.'
        memory={**memory,'classification':'resident_reuse','reason_code':'resident_model_reused',
            'blocked':False,'waitable':False,'recoverable':False,'risk_required':False,'can_try':False,
            'actions':[],'title':'Model memory is already reserved','summary':summary,'message':summary,
            'runtime_reused':True,'required_additional_bytes':0,'existing_reservation_bytes':resident}
    loaded=ai.loaded;wanted=configuration(settings)
    current=loaded.get('configuration',{'context_tokens':loaded['context_tokens'],'run_on':'cpu' if loaded.get('backend')=='CPU' else 'auto','gpu_layers':-1}) if loaded else None
    reload=bool(loaded and current!=wanted)
    held=bool(loaded and (getattr(ai.owner,'hard_pinned',ai.owner.pinned)(model) or any(s['busy'] for s in ai.slots)))
    holders=ai.owner.holders(model) if hasattr(ai.owner,'holders') else []
    seconds=round(loaded.get('load_seconds',0),1) if loaded else None
    return {'fit':fit,'memory_bytes':demand['memory_bytes'],'memory_assessment':memory,'memory_demand':demand,'requires_reload':reload,'reload_seconds':seconds,
            'notice':f'Requires reloading the model (≈{seconds} s).' if reload and seconds else 'Requires reloading the model; load time has not been measured.' if reload else 'Applies from the next message; cannot change mid-generation.',
            'blocked':reload and held,'holders':holders,'reason':('; '.join(h['message']+' · Open · '+h['actions'][-1] for h in holders) or 'An Agent or conversation is generating. Open its run and Stop before changing context or backend.') if reload and held else '',
            'gpu_ready':ready,'gpu_reason':(gpu or {}).get('reason') or 'No ready GPU. Open Setup → Graphics.',
            'stopping':bool(loaded and loaded.get('state') in {'unknown','stopping'}),
            'backend':(loaded or {}).get('backend'),'offloaded_layers':(loaded or {}).get('offloaded_layers')}
