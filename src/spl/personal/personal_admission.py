"""One calculation over Host commitments and Personal's owned work.

Callers hold local_python.lock through both this check and publishing their
reservation. This is a projection of the existing owner, never a second ledger.
"""
from .local_python.service import PythonFailure

def amounts(demand):
    return {k:demand.get(k,sum(demand.get(n,0) for n in ('resident_bytes','scratch_bytes','loading_bytes','tool_bytes')) if k=='memory_bytes' else 0) for k in ('memory_bytes','cpu_millicores','processes')}

def check(service,demand,*,credit=None,available_memory=True):
    resources=service.host.resources();limits=resources['policy']['limits'];usage=resources['usage']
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
    if totals['memory_bytes']+usage['committed_memory_bytes']>limits['memory_cap_bytes'] or available_memory and wanted['memory_bytes']>0 and (available is None or available<wanted['memory_bytes']):blocked='memory'
    elif totals['cpu_millicores']+usage['cpu_millicores']>limits['cpu_millicores']:blocked='CPU'
    elif totals['processes']+usage['processes']>limits['processes']:blocked='process slots'
    elif demand.get('disk_bytes',0) and (disk is None or disk<limits['disk_reserve_bytes']+demand['disk_bytes']):blocked='disk space above the reserve'
    if blocked:
        models=getattr(service,'local_ai',None)
        exc=PythonFailure('resource_wait',409,models._queue_reason(blocked) if models else 'Waiting for '+blocked+'. Starts automatically.')
        exc.queue_resource=blocked;raise exc
    return {'policy_revision':resources['policy']['revision'],'demand':demand}
