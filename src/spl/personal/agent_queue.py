"""Review an Agent's existing model wait; the Agent remains execution owner."""
from copy import deepcopy

from .generation_identity import resolved
from .local_python.service import PythonFailure
from .memory_admission import assessment, accept_risk, preflight, risk_key
from .model_catalog import ModelError
from .validation import digest, validate


def review_digest(row, demand, memory):
    return digest({'agent_run_id':row['id'],'agent_version_id':row['agent_version_id'],
        'model_identity':row.get('queue_model_identity'),'configuration':row.get('queue_configuration'),
        'active':row.get('active'),'placement_id':row.get('queue_placement_id'),'memory_risk_key':risk_key(demand),
        'physical_memory_bytes':memory.get('physical_memory_bytes')})


def _plan(agents, row):
    active=row.get('active') or {}
    if (row.get('state')!='queued' or row.get('end_confirmed') or not row.get('queue_configuration')
            or not row.get('queue_model_identity') or active.get('kind') not in {'model_load','model'}):return None
    if row.get('queue_deadline_at') is not None and row['queue_deadline_at']<=agents.now():return None
    if row.get('chat_context',{}).get('backend')=='remote':return None
    from .chat_settings import runtime_plan
    plan=runtime_plan(agents.service,row['model_profile'],row['queue_configuration'])
    if active['kind']=='model':
        generation=agents.service.local_ai.generation(active['id'])
        if (generation.get('request_end_confirmed') or generation.get('state') not in {'queued','loading'}
                or generation.get('native_dispatch_started')):return None
        if generation.get('memory_demand'):
            plan={'memory_demand':generation['memory_demand'],
                'memory_assessment':assessment(agents.service,generation['memory_demand'])}
    return plan


def status(agents, row):
    row['queue_actions']=[]
    try:plan=_plan(agents,row)
    except (PythonFailure,ModelError) as error:
        row.update(queue_review_unavailable_reason=getattr(error,'public_message','The selected runtime is unavailable. Stop and review it before a new attempt.'),starts_automatically=False)
        return row
    if not plan:return row
    memory=plan['memory_assessment'];demand=plan['memory_demand']
    row.update(memory_assessment=memory,queue_review_digest=review_digest(row,demand,memory))
    row['queue_actions']=['extend']+(['wait'] if memory['waitable'] and not memory['risk_required'] else [])+(['try'] if memory['can_try'] and memory['risk_required'] else [])
    row['starts_automatically']=not memory['risk_required'] and not memory['hard_exceeded']
    if memory['blocked']:row['queue_reason']=memory['message']
    return row


def action(agents, entity, value):
    agents.service.local_python._mutation()
    if (not isinstance(value,dict) or set(value)-{'action','operation_id','review_digest','seconds','confirmations'}
            or not {'action','operation_id','review_digest'}<=set(value) or value['action'] not in {'try','wait','extend'}):
        raise PythonFailure('invalid_queue_action',422,'Choose a reviewed action for this Agent wait.')
    validate('personal_id',value['operation_id'])
    if not isinstance(value['review_digest'],str) or len(value['review_digest'])!=64:
        raise PythonFailure('invalid_queue_action',422,'Review this exact Agent configuration before continuing.')
    if 'seconds' in value and (value['action']!='extend' or type(value['seconds']) is not int or not 60<=value['seconds']<=86400):
        raise PythonFailure('invalid_queue_action',422,'Extend waiting by 60–86400 seconds.')
    if ('confirmations' in value and value['action']!='try') or value['action']=='try' and value.get('confirmations')!=['memory_pressure_risk']:
        raise PythonFailure('consent_required',403,'Confirm the memory pressure risk for this exact Agent configuration.')
    operation=value['operation_id'];request_digest=digest(value)
    row=agents._read(entity);receipt=row.get('queue_review_operations',{}).get(operation)
    if receipt:
        if receipt['request_digest']!=request_digest:raise PythonFailure('operation_conflict',409,'This queue operation was accepted with different input.')
        return agents.status(entity)
    runtime=agents.service.local_ai.runtime_for(row['model_profile'])
    with agents.service.local_python.lock,runtime.lock,agents.lock:
        from .agents import StopAgent
        try:row=agents._check(entity)
        except StopAgent as error:
            raise PythonFailure('queue_action_unavailable',409,'This Agent is no longer allowed to continue this resource wait. Read its current status; no work was restarted.') from error
        receipts=deepcopy(row.get('queue_review_operations',{}))
        if operation in receipts:
            if receipts[operation]['request_digest']!=request_digest:raise PythonFailure('operation_conflict',409,'This queue operation was accepted with different input.')
            return agents.status(entity)
        current=status(agents,deepcopy(row))
        if value['action'] not in current['queue_actions']:
            raise PythonFailure('queue_action_unavailable',409,'This Agent no longer offers that resource action. Read its current status; Stop remains available.')
        if len(receipts)>=64:raise PythonFailure('queue_action_limit',409,'This Agent has reached its wait adjustment limit. Stop remains available.')
        if resolved(agents.service.local_ai.profile(row['model_profile']))!=row['queue_model_identity']:
            raise PythonFailure('agent_configuration_changed',409,'The accepted model changed. Stop and review it before a new attempt.')
        # Resolve consent again under the runtime owner locks: revoked placement
        # permission, changed engine and changed context invalidate the review.
        decision=agents.service.placements.resolve(agents.service.local_ai.profile(row['model_profile']))
        if not decision or decision['id']!=row.get('queue_placement_id'):
            raise PythonFailure('placement_consent_required',403,'The runtime placement decision changed. Stop and review it before a new attempt.')
        plan=_plan(agents,row)
        if not plan:raise PythonFailure('queue_action_unavailable',409,'This Agent no longer has an undispatched model wait.')
        demand=plan['memory_demand'];memory=plan['memory_assessment']
        if value['review_digest']!=review_digest(row,demand,memory):
            raise PythonFailure('agent_review_changed',409,'The model runtime, configuration or memory estimate changed. Review it again before continuing.')
        preflight(agents.service,demand,capacity_only=True)
        if value['action']=='try' and not (memory['can_try'] and memory['risk_required']):
            raise PythonFailure('queue_action_unavailable',409,'A warned trial cannot bypass current availability, an unavailable reading or a hard limit.')
        if value['action']=='try':accept_risk(agents.service,demand,value['confirmations'])
        changes={'queue_reason':'Your memory review was accepted. Checking resources for the same request.'} if value['action']=='try' else {}
        if value['action']=='extend':
            wait=deepcopy(row.get('wait_timeouts',{}));seconds=value.get('seconds',1800)
            wait['queue_seconds']=wait.get('queue_seconds',1800)+seconds
            if wait['queue_seconds']>86400:raise PythonFailure('queue_action_limit',409,'The Agent queue wait cannot exceed 24 hours. Stop remains available.')
            changes.update(wait_timeouts=wait,queue_deadline_at=row['timing']['period_started_at']+wait['queue_seconds'])
        active=row['active']
        if active['kind']=='model':
            # The same native request keeps its ownership and END. Exact
            # durable consent avoids an unrestricted trial flag on reload.
            agents.service.local_ai.queue_action(active['id'],{'action':'wait' if value['action']=='try' else value['action'],
                'operation_id':operation,**({'seconds':value.get('seconds',1800)} if value['action']=='extend' else {})})
        receipts[operation]={'request_digest':request_digest,'accepted_at':agents.now()}
        agents._update(entity,queue_review_operations=receipts,**changes)
    agents.service.local_ai._wake_resources()
    return agents.status(entity)
