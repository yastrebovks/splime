"""Read-only presentation of one saved Chat attempt.

Historical details never consult the current model catalog or memory readings.
Missing fields are unknown, rather than inferred from the current conversation.
"""
from copy import deepcopy


def historical_model(message):
    snapshot = message.get('accepted_request') or {}
    metadata = snapshot.get('model_metadata')
    if isinstance(metadata, dict):
        return deepcopy(metadata)
    identity = message.get('model_identity') or snapshot.get('model_identity') or {}
    artifacts = identity.get('artifacts') or []
    name = (message.get('model_name') or identity.get('profile_title') or
            next((a.get('name') for a in artifacts if a.get('name')), None))
    return {'name': name or 'Model name not recorded',
            'name_recorded': bool(name), 'profile_id': message.get('model') or identity.get('profile_id'),
            'profile_revision': message.get('model_revision') or identity.get('profile_revision'),
            'source_identity': deepcopy(identity.get('source_identity')),
            'backend': message.get('backend'), 'historical': True}


def attempt_details(saved, message):
    snapshot = message.get('accepted_request') or {}
    accepted = snapshot.get('conversation') or {}
    request = message.get('request_id') or message['id']
    state = message.get('state')
    dispatched = message.get('native_dispatch_started')
    if type(dispatched) is not bool:
        dispatched = None
    memory = message.get('memory_assessment')
    error_details = message.get('error_details')
    if memory is None and isinstance(error_details, dict) and 'classification' in error_details:
        memory = error_details
    if state in {'unknown', 'interrupted'} and not message.get('end_confirmed'):
        phase = 'outcome_unknown'
    elif message.get('request_kind')=='context_memory':
        phase = 'context_preparation'
    elif message.get('diagnostic_phase'):
        phase = message['diagnostic_phase']
    elif dispatched is True:
        phase = 'generation'
    elif dispatched is False and message.get('prepare_started'):
        phase = 'preparation'
    elif dispatched is False and memory:
        phase = 'admission'
    elif dispatched is False:
        phase = 'queue'
    else:
        phase = 'unknown'
    latest = next((m for m in reversed(saved['messages']) if m.get('role') == 'assistant'), None)
    is_latest = latest is not None and latest['id'] == message['id']
    active = saved.get('active') == request
    actions = []
    if active or not message.get('end_confirmed'):
        actions.append('check_status')
        if active:
            actions.append('stop')
    elif is_latest and not saved.get('active') and not saved.get('agent_id'):
        if state in {'failed', 'interrupted', 'cancelled'}:
            actions.append('retry')
        elif state == 'succeeded':
            actions.append('regenerate')
        elif state == 'length_limit':
            actions.append('continue')
    if active or is_latest and not saved.get('active') and message.get('end_confirmed'):
        actions += [a for a in message.get('queue_actions', []) if a not in actions]
    diagnostic = deepcopy(message.get('diagnostic'))
    trace = deepcopy(message.get('trace'))
    trace_available = bool(trace) or bool(diagnostic)
    record_available = bool(snapshot or diagnostic or trace or memory or message.get('error_code') or error_details)
    from .process_prompts import accepted as instruction_receipt
    return {'schema_version': 1, 'chat_id': saved['id'], 'message_id': message['id'],
            'request_id': request, 'retry_of': message.get('retry_of'), 'state': state,
            'model': historical_model(message),
            'configuration': deepcopy(accepted.get('settings') or message.get('requested_model_configuration')),
            'provenance': {
                'source': snapshot.get('source') or 'Historical request configuration was not recorded.',
                'model_identity': deepcopy(message.get('model_identity') or snapshot.get('model_identity')),
                'accepted_model_identity': deepcopy(snapshot.get('model_identity')),
                'resolved_model_identity': deepcopy(message.get('resolved_model_identity')),
                'runtime_identity': deepcopy(snapshot.get('runtime_identity') or message.get('accepted_runtime_identity')),
                'agent_version_id': message.get('agent_version_id'), 'agent_version': message.get('agent_version'),
                **({'instruction_receipt':instruction_receipt(saved,message)} if saved.get('studio_step') else {}),
                'system_prompt': None if saved.get('studio_instruction',{}).get('bindings') else accepted.get('system_prompt')},
            'diagnostics': {
                'record_available': record_available, 'phase': phase,
                'accepted_at': message.get('accepted_at') or message.get('created_at'),
                'ended_at': message.get('ended_at'),
                'occurred_at': message.get('error_recorded_at') or message.get('ended_at'),
                'native_dispatch_started': dispatched, 'end_confirmed': message.get('end_confirmed'),
                'cause': message.get('error') or message.get('queue_reason') or (message.get('limit_reason') or {}).get('message'),
                'error_code': message.get('error_code'), 'error_details': deepcopy(error_details),
                'memory_snapshot': deepcopy(memory), 'memory_snapshot_source': 'saved attempt' if memory is not None else None,
                'current_memory': None,
                'requested_configuration': deepcopy(message.get('requested_configuration') or message.get('requested_model_configuration')),
                'effective_configuration': deepcopy(message.get('effective_configuration') or message.get('model_configuration')),
                'context_preparation': deepcopy(message.get('context_preparation')),
                'trace_available': trace_available, 'trace': trace, 'native_diagnostic': diagnostic,
                'actions': actions,
                'metrics': {k: deepcopy(message.get(k)) for k in ('tokens_per_second', 'offloaded_layers', 'input_tokens', 'output_tokens', 'answer_input_tokens', 'answer_output_tokens', 'usage_confirmed', 'duration_seconds', 'elapsed_seconds', 'waiting_seconds', 'finish_reason')}}}
