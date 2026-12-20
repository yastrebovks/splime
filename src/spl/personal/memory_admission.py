"""Memory evidence over the existing owner: estimates are not physical minima."""
import math
import time

from .local_python.service import PythonFailure
from .validation import digest

MEMORY_TERMS = ('weights_bytes', 'kv_bytes', 'workspace_bytes', 'recurrent_bytes',
                'uncertainty_bytes', 'loading_bytes')
MEMORY_LABELS = {'weights_bytes':'model weights','kv_bytes':'attention cache',
    'workspace_bytes':'temporary workspace','recurrent_bytes':'recurrent state',
    'uncertainty_bytes':'uncertainty reserve','loading_bytes':'load-time workspace'}


def gb(value):
    return f'{value/1_000_000_000:.1f} GB'


def configuration_identity(demand):
    return {k:demand.get(k) for k in ('profile_id', 'profile_revision',
        'runtime_sha256', 'backend', 'placement', 'configuration', 'unified_memory')}


def demand_identity(profile, runtime_sha256, backend, placement, configuration, slots, unified_memory, *, context=None):
    """Canonical exact consent/observation scope for preview and actual load."""
    configuration=configuration or {}
    return {'profile_id':profile['id'],'profile_revision':profile.get('revision'),
        'runtime_sha256':runtime_sha256,'backend':backend,'placement':placement,
        'configuration':{'context_tokens':context if context is not None else configuration.get('context_tokens'),
            'run_on':configuration.get('run_on','auto'),'gpu_layers':configuration.get('gpu_layers',-1),'slots':slots},
        'unified_memory':bool(unified_memory)}


def risk_key(demand):
    # Changing availability, timestamps or observations does not change consent.
    return 'memory-risk:'+digest({'schema':2, **configuration_identity(demand),
        **{k:demand.get(k) for k in ('memory_bytes', 'docker_memory_bytes', 'vram_bytes')},
        'memory_terms':{k:demand.get('memory_terms',{}).get(k) for k in MEMORY_TERMS},
        'unknown_memory_terms':demand.get('memory_terms',{}).get('unknown_memory_terms',[])})


def _bytes(value):
    return value if type(value) is int and value >= 0 else None


def _observations(demand):
    """Preserve applicable evidence; sampled RSS never replaces a reservation."""
    identity=digest(configuration_identity(demand));result=[]
    rows=demand.get('memory_observations',[])
    for row in rows[:64] if isinstance(rows,list) else []:
        if (isinstance(row,dict) and row.get('configuration_digest')==identity
                and row.get('end_confirmed') is True and _bytes(row.get('memory_bytes'))):
            result.append({k:row.get(k) for k in ('memory_bytes','sampled_at','source','scope','configuration_digest')})
    return result


def calibrate(demand):
    """Raise a planning budget from applicable peaks; never shrink to RSS.

    Observations are lower evidence of a previous run, not a guaranteed peak.
    Retain the existing qualification allowance above the largest observation.
    """
    observations=_observations(demand)
    if not observations:return demand
    peak=max(row['memory_bytes'] for row in observations)
    allowance=_bytes(demand.get('memory_terms',{}).get('uncertainty_bytes')) or 0
    original=demand.get('memory_bytes',0);calibrated=max(original,peak+allowance)
    delta=calibrated-original
    return {**demand,'memory_bytes':calibrated,
        **({'docker_memory_bytes':demand['docker_memory_bytes']+delta} if demand.get('docker_memory_bytes') else {}),
        'memory_terms':{**demand.get('memory_terms',{}),'observation_adjustment_bytes':delta},
        'memory_calibration':{'original_estimate_bytes':original,'observed_peak_bytes':peak,
            'calibrated_estimate_bytes':calibrated,'observations':observations,
            'method':'Largest applicable sampled process usage plus the existing qualification allowance; never a reduction or a physical proof'}}


def assessment(service,demand,*,resources=None):
    resources=resources if resources is not None else service.host.resources()
    limits=resources['policy']['limits'];inventory=resources['inventory']
    hardware=inventory.get('hardware',{});wanted=_bytes(demand.get('memory_bytes')) or 0
    total=_bytes(hardware.get('physical_memory_bytes'));reserve=limits.get('os_reserve_bytes',0)
    physical=max(0,total-reserve) if total is not None else None
    reading=inventory.get('readings',{}).get('available_memory',{})
    available=_bytes(reading.get('value'));sampled=inventory.get('sampled_at')
    timestamp=sampled if type(sampled) in (int,float) and math.isfinite(sampled) else None
    age=max(0,time.time()-timestamp) if timestamp is not None else None
    max_age=inventory.get('max_age_seconds',5)
    max_age=max_age if type(max_age) in (int,float) and 0<max_age<=300 else 5
    stale=timestamp is not None and (time.time()-timestamp<0 or age>max_age)
    measurement={'sampled_at':sampled,'age_seconds':age,'max_age_seconds':max_age,
        'source':reading.get('source'),'kind':reading.get('kind'),
        'status':'unavailable' if available is None else 'stale' if stale else 'current'}
    terms={k:demand.get('memory_terms',{}).get(k) for k in MEMORY_TERMS if k in demand.get('memory_terms',{})}
    unknown=list(dict.fromkeys([k for k,v in terms.items() if v is None]
        +list(demand.get('memory_terms',{}).get('unknown_memory_terms',[]))))
    uncertainty=_bytes(terms.get('uncertainty_bytes')) or 0
    core=max(0,wanted-min(wanted,uncertainty))
    minimum=_bytes(demand.get('physical_minimum_bytes')) if demand.get('physical_minimum_verified') is True else None
    capacities={'Personal memory limit':limits['memory_cap_bytes'],
        'physical memory after the OS reserve':physical,
        # Compatibility label: no percentage cushion or anticipated release.
        'sustainably available memory':available}
    hard=[];classification='admitted';reason='memory_admitted'
    if wanted>limits['memory_cap_bytes']:
        hard.append('Personal memory limit');classification='hard_user_limit';reason='personal_memory_limit'
    if minimum is not None and physical is not None and minimum>physical:
        hard.append('physical memory after the OS reserve')
        if classification=='admitted':classification='physical_minimum';reason='physical_memory_minimum'
    if demand.get('docker_memory_bytes'):
        vm=_bytes(service.placements.docker().get('memory_bytes'))
        capacities['Docker VM memory']=vm
        if vm is not None and demand['docker_memory_bytes']>vm:
            hard.append('Docker VM memory')
            if classification=='admitted':classification='hard_environment_limit';reason='docker_memory_limit'
    experience=getattr(service,'experience',None)
    decision=experience.read(risk_key(demand),{}) if experience and demand.get('profile_id') else {}
    accepted=bool(decision.get('accepted') and decision.get('physical_memory_bytes')==total)
    soft=False
    if not hard:
        if available is None:
            classification='measurement_unavailable';reason='memory_measurement_unavailable'
        elif stale:
            classification='measurement_stale';reason='memory_measurement_stale'
        elif core>available:
            classification='transient';reason='transient_memory_pressure'
        elif unknown:
            classification='soft_estimate';reason='memory_estimate_unknown';soft=True
        elif wanted>available or physical is not None and wanted>physical:
            soft=True
            if not accepted:classification='soft_estimate';reason='soft_memory_estimate'
    # Explicit trial budgets bound unknown expenses. Consent alone cannot.
    unknown_trial=bool(demand.get('memory_terms',{}).get('trial_reservation_bytes') or
        _bytes(demand.get('memory_terms',{}).get('resident_bytes')))
    if classification=='soft_estimate' and accepted and (not unknown or unknown_trial) and available is not None and not stale and core<=available:
        classification='admitted';reason='memory_risk_accepted'
    blocked=classification!='admitted';waitable=blocked and not hard
    actions=[]
    if 'Personal memory limit' in hard:actions.append('Review Personal limit')
    if 'Docker VM memory' in hard:actions.append('Review Docker memory')
    if classification in {'measurement_unavailable','measurement_stale'}:actions.append('Check resources again')
    elif waitable:actions.append('Wait for resources')
    if waitable and soft and (not unknown or unknown_trial):actions.append('Try with warning')
    if core and _bytes(terms.get('kv_bytes')):actions.append('Reduce context')
    if hard or waitable:actions.append('Choose a smaller model')
    unified=bool(demand.get('unified_memory',hardware.get('unified_memory')))
    if demand.get('can_offload_reduce_ram') is True and not unified:actions.append('Use GPU')
    breakdown='; '.join(k.replace('_bytes','').replace('_',' ')+': '+(gb(v) if _bytes(v) is not None else 'unknown') for k,v in terms.items())
    if hard:
        title='Memory limit reached'
        summary=f'The planned reservation is {gb(wanted)}. '+ '; '.join(name+': '+gb(capacities[name]) for name in hard)+'. A warned trial cannot override this limit. Review this limit or the selected configuration. Open Resources or choose a smaller configuration.'
    elif classification=='measurement_unavailable':
        title='Memory reading unavailable'
        summary='Waiting for a current memory reading. Available memory is unknown; it is not recorded as zero. Check Resources again before starting.'
    elif classification=='measurement_stale':
        title='Waiting for a fresh memory reading'
        summary='The previous memory reading is too old for admission. Resources are checked again before starting; a warned trial cannot replace a current reading.'
    elif classification=='transient':
        title='Waiting for memory'
        summary=f'This configuration needs an estimated {gb(core)} before its uncertainty reserve; {gb(available)} is available now. Wait for memory to be released, unload an idle model in Resources, or choose a smaller configuration. A warned trial cannot bypass this shortage.'
    elif classification=='soft_estimate' and unknown:
        title='Part of this model’s memory use is unknown'
        names=', '.join(MEMORY_LABELS.get(name,'runtime memory') for name in unknown)
        summary=f'The estimate is incomplete: {names} is unknown. The planned reservation is {gb(wanted)}; {gb(available)} is available now. More free memory alone will not complete this estimate. Review this exact configuration before trying; actual allocation may exceed the estimate.'
    elif classification=='soft_estimate':
        title='Review the memory reserve'
        summary=f'The planned reservation is {gb(wanted)}, including {gb(uncertainty)} for uncertainty; {gb(available)} is available now. The estimate before this reserve is {gb(core)}. Wait for more memory or review a warned trial for this exact configuration. This estimate does not prove physical impossibility.'
    elif accepted and soft:
        title='Memory warning accepted for this configuration'
        summary=f'The estimated reservation of {gb(wanted)} is within the Personal memory limit ({gb(limits["memory_cap_bytes"])}). Your decision applies to this exact model, runtime and configuration. Current availability, hard limits and runtime monitoring still apply.'
    else:
        title='Memory estimate is within the limits'
        summary=f'The estimated reservation of {gb(wanted)} is within the Personal memory limit ({gb(limits["memory_cap_bytes"])}). Resources are checked again before starting.'
    message=summary
    if breakdown:message+=' '+breakdown+'.'
    return {'memory_bytes':wanted,'estimated_bytes':wanted,'reserved_bytes':wanted,
        'planned_reservation_bytes':wanted,'reservation_confirmed':False,
        'limits':capacities,'available_bytes':available,'pressure_cushion_bytes':0,
        'memory_terms':terms,'unknown_memory_terms':unknown,'blocked':blocked,
        'hard_exceeded':hard,'classification':classification,'reason_code':reason,
        'recoverable':waitable,'waitable':waitable,'soft':soft,
        'can_try':bool(waitable and soft and (not unknown or unknown_trial)),
        'wait_reason':message if waitable else None,'risk_required':soft and not accepted and not hard,
        'risk_accepted':accepted,'actions':actions,'message':message,'title':title,'summary':summary,
        'physical_memory_bytes':total,'physical_minimum_bytes':minimum,
        'known_lower_bound_bytes':minimum,'unified_memory':unified,'measurement':measurement,
        'sampled_at':sampled,'observed':_observations(demand),'calibration':demand.get('memory_calibration'),
        'admission_available_bytes':core if accepted and soft and (not unknown or unknown_trial) else wanted}


def preflight(service,demand,*,resources=None,capacity_only=False):
    if demand.get('memory_bytes',0)<=0:return None
    result=assessment(service,demand,resources=resources)
    if result['blocked'] and (not capacity_only or result['hard_exceeded']):
        error=PythonFailure('model_exceeds_memory_limit' if result['hard_exceeded'] else 'resource_wait',409,result['message'])
        error.details=result;error.queue_resource=result['reason_code']
        raise error
    return result


def accept_risk(service,demand,confirmations):
    if confirmations!=['memory_pressure_risk'] or not demand.get('profile_id'):
        raise PythonFailure('consent_required',403,'Confirm the memory pressure risk for this exact model configuration.')
    value=assessment(service,demand)
    if value['hard_exceeded']:preflight(service,demand,capacity_only=True)
    service.experience.write(risk_key(demand),{'accepted':True,'decided_at':time.time(),
        'physical_memory_bytes':value['physical_memory_bytes'],'demand':demand,
        'confirmations':confirmations,'source':'owner_memory_warning'})
    return assessment(service,demand)
