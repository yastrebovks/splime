"""One calculation over Host commitments and Personal's owned work.

Callers hold local_python.lock through both this check and publishing their
reservation. This is a projection of the existing owner, never a second ledger.
"""
from .local_python.service import PythonFailure

def amounts(demand):
    return {k:demand.get(k,sum(demand.get(n,0) for n in ('resident_bytes','scratch_bytes','loading_bytes','tool_bytes')) if k=='memory_bytes' else 0) for k in ('memory_bytes','cpu_millicores','processes')}

def check(service,demand,*,credit=None,available_memory=True,scope=None):
    if scope:scope.guard(amounts(demand))
    resources=service.host.resources();limits=resources['policy']['limits'];usage=resources['usage']
    from .memory_admission import preflight
    # A structured memory refusal already distinguishes pressure, missing
    # readings and an estimate requiring review. Wrapping it as an occupied
    # resource would falsely promise an automatic start and suggest closing
    # unrelated applications even when there is ample available memory.
    try:memory_assessment=preflight(service,{**demand,**amounts(demand)},resources=resources)
    except PythonFailure as exc:
        models=getattr(service,'local_ai',None)
        if exc.code=='resource_wait' and getattr(exc,'details',{}).get('reason_code')=='transient_memory_pressure' and models:
            exc.public_message+=' '+models._queue_reason('memory to be released')
        raise
    current=service.local_python.usage()
    for owner in (getattr(service,'native_models',None),getattr(service,'local_ai',None)):
        if owner:
            held=owner.reservation()
            current={k:current[k]+held[k] for k in current}
    credit=credit or {}
    wanted=amounts(demand)
    totals={k:current[k]+wanted[k]-credit.get(k,0) for k in current}
    available=resources['inventory']['readings']['available_memory']['value']
    disk=resources['inventory']['readings']['disk_free']['value']
    blocked=None
    tasks=getattr(service,'task_models',None)
    holds=list(tasks.holds.values()) if tasks else []
    if demand.get('docker_memory_bytes'):
        vm=service.placements.docker().get('memory_bytes')
        resident_vm=sum(r.loaded.get('docker_memory_bytes',0) for r in service.local_ai._members() if r.loaded)
        if not vm or resident_vm+sum(h.get('docker_memory_bytes',0) for h in holds)+demand['docker_memory_bytes']>max(0,vm-max(256<<20,vm//10)):
            blocked='Docker VM memory. Increase Docker Desktop memory or wait for another task to finish'
    residents=[r.loaded for r in service.local_ai._members() if r.loaded] if getattr(service,'local_ai',None) else []
    gpu_work=bool(demand.get('gpu_use') or demand.get('vram_bytes') or demand.get('unified_bytes'))
    existing_gpu=any(h.get('vram_bytes') or h.get('unified_bytes') or h.get('gpu_use') for h in holds) or any(r.loaded and r.loaded.get('gpu_plan',{}).get('layers') and any(slot['busy'] for slot in r.slots) for r in service.local_ai._members())
    if gpu_work and any(h.get('gpu_exclusive') for h in holds) or demand.get('gpu_exclusive') and existing_gpu:blocked='the exclusive GPU runtime'
    if demand.get('vram_bytes'):
        from .gpu import selected_gpu
        gpu=selected_gpu(service.local_ai.hardware_view(),limits.get('gpu_device',-1)) or {}
        held_vram=sum(h.get('vram_bytes',0) for h in holds)+sum(r.get('vram_bytes',0) for r in residents)
        capacity=min(max(0,(gpu.get('memory_bytes') or 0)-held_vram),gpu.get('available_memory_bytes',gpu.get('memory_bytes') or 0))
        if demand['vram_bytes']>capacity:blocked='GPU memory'
    required_available=(memory_assessment or {}).get('admission_available_bytes',wanted['memory_bytes'])
    if not blocked and (totals['memory_bytes']+usage['committed_memory_bytes']>limits['memory_cap_bytes'] or available_memory and wanted['memory_bytes']>0 and (available is None or available<required_available)):
        from .memory_admission import gb
        shortfall=max(required_available-(available or 0),totals['memory_bytes']+usage['committed_memory_bytes']-limits['memory_cap_bytes'])
        blocked=gb(max(0,shortfall))+' RAM to be freed. Unload an idle model or wait for current work'
    elif totals['cpu_millicores']+usage['cpu_millicores']>limits['cpu_millicores']:blocked='CPU'
    elif totals['processes']+usage['processes']>limits['processes']:blocked='process slots'
    elif demand.get('disk_bytes',0) and (disk is None or disk<limits['disk_reserve_bytes']+demand['disk_bytes']):blocked='disk space above the reserve'
    if blocked:
        models=getattr(service,'local_ai',None)
        exc=PythonFailure('resource_wait',409,models._queue_reason(blocked) if models else 'Waiting for '+blocked+'. Starts automatically.')
        exc.queue_resource=blocked;exc.details={'reason_code':'owned_resources_busy','resource':blocked,'memory_assessment':memory_assessment};raise exc
    return {'policy_revision':resources['policy']['revision'],'demand':demand,'memory_assessment':memory_assessment}
