"""Owner review of one accepted TaskModels wait; execution stays with its owner."""
from copy import deepcopy
import time

from .generation_identity import resolved
from .local_python.service import PythonFailure
from .model_catalog import ModelError
from .memory_admission import assessment, accept_risk, preflight, risk_key
from .validation import digest, validate


def review_digest(row,demand,memory):
    return digest({'task_id':row['id'],'model_identity':row.get('accepted_model_identity'),
        'configuration':row.get('accepted_configuration'),'generation_id':row.get('generation_id'),'placement_id':row.get('placement_id'),
        'memory_risk_key':risk_key(demand),'physical_memory_bytes':memory.get('physical_memory_bytes')})


def status(tasks,row):
    row['queue_actions']=[]
    if (row.get('engine')=='llama.cpp' and row.get('state')=='waiting_resources'
            and row.get('queue_deadline_at') and not row.get('generation_id') and not row.get('end_confirmed')):
        # Historical _vision wrote this deadline only after its parser END,
        # before native acceptance. It did not freeze a review configuration.
        row.update(queue_stage='model_admission',native_dispatch_started=False,media_preparation_end_confirmed=True)
        if not row.get('accepted_configuration') or not row.get('accepted_model_identity'):
            notice='This saved task did not record its exact model configuration for memory review. Stop this task and reuse its saved input to review a new attempt. Your input is kept.'
            row.update(queue_review_unavailable_reason=notice,queue_reason=notice,starts_automatically=False)
    cancel=tasks.cancels.get(row['id'])
    if cancel and cancel.is_set():return row
    if (not row.get('accepted_configuration') or not row.get('accepted_model_identity')
            or row.get('end_confirmed') or row.get('state')!='waiting_resources'
            or not row.get('queue_deadline_at') or row['queue_deadline_at']<=time.time()):return row
    demand=row.get('memory_demand')
    generation=None;plan=None
    if row.get('generation_id'):
        generation=tasks.owner.generation(row['generation_id'])
        row['native_dispatch_started']=generation.get('native_dispatch_started',False)
        if generation.get('request_end_confirmed') or generation.get('state') not in {'queued','loading'}:return row
        demand=generation.get('memory_demand') or demand
        row['queue_deadline_at']=generation.get('queue_deadline_at',row['queue_deadline_at'])
    elif row.get('queue_stage')=='model_admission':
        row['native_dispatch_started']=False
        from .chat_settings import runtime_plan
        try:plan=runtime_plan(tasks.service,row['profile_id'],row['accepted_configuration'])
        except (PythonFailure,ModelError) as error:
            row['queue_review_unavailable_reason']=getattr(error,'public_message','The accepted runtime is unavailable. Stop and review it before a new attempt.')
            return row
        demand=plan['memory_demand']
    else:return row
    if not demand:return row
    memory=assessment(tasks.service,demand)
    if plan and plan.get('memory_assessment',{}).get('runtime_reused'):
        memory=plan['memory_assessment']
    previous_memory=row.get('memory_assessment') or {}
    row.update(memory_assessment=memory,queue_review_digest=review_digest(row,demand,memory))
    row['queue_actions']=['extend']+(['wait'] if memory['waitable'] else [])+(['try'] if memory['can_try'] and memory['risk_required'] else [])
    if memory['blocked'] or memory.get('risk_accepted') and previous_memory.get('blocked'):
        # This task's parser hold is real, but it is not a different model
        # occupying memory. An incomplete estimate needs review, not END.
        row['queue_reason']=memory['message']
    row['starts_automatically']=not memory['risk_required'] and not memory['hard_exceeded']
    return row


def action(tasks,entity,value):
    tasks.service.local_python._mutation()
    if (not isinstance(value,dict) or set(value)-{'action','operation_id','review_digest','seconds','confirmations'}
            or not {'action','operation_id','review_digest'}<=set(value) or value['action'] not in {'try','wait','extend'}):
        raise PythonFailure('invalid_queue_action',422,'Choose a reviewed action for this task wait.')
    validate('personal_id',value['operation_id'])
    if not isinstance(value['review_digest'],str) or len(value['review_digest'])!=64:
        raise PythonFailure('invalid_queue_action',422,'Review this exact task configuration before continuing.')
    if 'seconds' in value and (value['action']!='extend' or type(value['seconds']) is not int or not 60<=value['seconds']<=86400):
        raise PythonFailure('invalid_queue_action',422,'Extend waiting by 60–86400 seconds.')
    if ('confirmations' in value and value['action']!='try') or value['action']=='try' and value.get('confirmations')!=['memory_pressure_risk']:
        raise PythonFailure('consent_required',403,'Confirm the memory pressure risk for this exact task configuration.')
    operation=value['operation_id'];request_digest=digest(value)
    # Guard callbacks may acquire the originating Agent/Function locks.
    row=tasks._read(entity);receipt=row.get('queue_review_operations',{}).get(operation)
    if receipt:
        if receipt['request_digest']!=request_digest:raise PythonFailure('operation_conflict',409,'This queue operation was accepted with different input.')
        return tasks.status(entity)
    if row.get('end_confirmed') or row.get('state')!='waiting_resources' or entity not in tasks.cancels:
        raise PythonFailure('queue_action_unavailable',409,'This task no longer has an active resource wait. Its saved input is kept; start a new attempt explicitly.')
    tasks._guard(entity)
    runtime=tasks.owner.runtime_for(row['profile_id'])
    with tasks.service.local_python.lock,runtime.lock,tasks.lock:
        row=tasks._read(entity);receipts=deepcopy(row.get('queue_review_operations',{}))
        if operation in receipts:
            if receipts[operation]['request_digest']!=request_digest:raise PythonFailure('operation_conflict',409,'This queue operation was accepted with different input.')
            return tasks.status(entity)
        current=status(tasks,deepcopy(row))
        cancel=tasks.cancels.get(entity)
        if value['action'] not in current['queue_actions'] or cancel is None or cancel.is_set():
            raise PythonFailure('queue_action_unavailable',409,'This task no longer offers that resource action. Read its current status; Stop remains available.')
        if len(receipts)>=64:raise PythonFailure('queue_action_limit',409,'This task has reached its wait adjustment limit. Stop remains available.')
        decision=next((d for d in tasks.service.placements.list() if d['id']==row['placement_id']),None)
        if not decision or decision.get('revoked_at') is not None or decision.get('placement')!=row.get('placement'):
            raise PythonFailure('placement_consent_required',403,'The runtime placement decision changed. Review it before continuing.')
        if resolved(tasks.owner.profile(row['profile_id']))!=row['accepted_model_identity']:
            raise PythonFailure('task_configuration_changed',409,'The accepted model or revision changed. Stop and review it before a new attempt.')
        for ref in tasks._refs(row.get('input',{})):tasks.service.media.resolve(ref,('task',entity))
        from .chat_settings import runtime_plan
        plan=runtime_plan(tasks.service,row['profile_id'],row['accepted_configuration'])
        demand=plan['memory_demand'];memory=assessment(tasks.service,demand)
        if value['review_digest']!=review_digest(row,demand,memory):
            raise PythonFailure('task_review_changed',409,'The model runtime, configuration or memory estimate changed. Review it again before continuing.')
        preflight(tasks.service,demand,capacity_only=True)
        if value['action']=='try' and not (memory['can_try'] and memory['risk_required']):
            raise PythonFailure('queue_action_unavailable',409,'A warned trial cannot bypass current memory availability, an unavailable reading or a hard limit.')
        generation=row.get('generation_id')
        changes={}
        if generation:
            # The same generation owns its wait; do not create another one.
            native=tasks.owner.generation(generation)
            if native.get('memory_demand') and risk_key(native['memory_demand'])!=risk_key(demand):
                raise PythonFailure('task_review_changed',409,'The native memory demand changed. Review this attempt again.')
            if value['action']=='try':accept_risk(tasks.service,demand,value['confirmations'])
            native_value={k:v for k,v in value.items() if k in {'action','operation_id','seconds'}}
            # Consent is already exact and durable. A broad trial flag could
            # silently consent to a changed estimate during a later reload.
            if value['action']=='try':native_value['action']='wait'
            tasks.owner.queue_action(generation,native_value)
        else:
            if value['action']=='try':accept_risk(tasks.service,demand,value['confirmations'])
            seconds=value.get('seconds',1800)
            deadline=row['queue_deadline_at']+seconds if value['action']=='extend' else max(row['queue_deadline_at'],time.time()+seconds)
            changes['queue_deadline_at']=deadline
        receipts[operation]={'request_digest':request_digest,'accepted_at':time.time()}
        tasks._update(entity,queue_review_operations=receipts,**changes)
    tasks.owner._wake_resources()
    return tasks.status(entity)
