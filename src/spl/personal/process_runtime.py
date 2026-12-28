"""DAG readiness extension for Studio's existing orchestrator.

All execution, admission, grants, token reservation and cancellation remain in
StudioPresets._dispatch/_status and the existing child controllers. A process
holds no worker or memory slot while its child acquires admission.
"""
from copy import deepcopy
import re
import time

from .validation import digest, new_id
from .studio_presets import fail, valid_value
from .local_python.service import PythonFailure, TERMINAL as PYTHON_TERMINAL

SUCCESS = {'succeeded', 'reused'}
SKIPPED = {'skipped_condition', 'skipped_dependency'}


def value_for(binding, run):
    if 'value' in binding: return deepcopy(binding['value'])
    if 'field' in binding: return deepcopy(run['snapshot']['inputs'][binding['field']])
    source = next(s for s in run['steps'] if s['id'] == binding['step']['id'])
    if source['state'] not in SUCCESS or not source.get('end_confirmed'): raise KeyError(source['id'])
    output = binding['step'].get('output','result'); result = source['result']
    if output == 'result': return deepcopy(result)
    if output == 'json_text':
        from .database import encode
        return encode(result)
    if output == 'text':
        from .studio_presets import StudioPresets
        return StudioPresets.result_text(result)
    if output == 'first_image': result = result['images'][0]
    else: result = result[output]
    if output in {'image','audio','mask','first_image'} and isinstance(result,dict): return result.get('media',result)
    if output == 'images' and isinstance(result,list): return [v.get('media',v) if isinstance(v,dict) else v for v in result]
    return deepcopy(result)


def _artifact_identity(value,media,scope):
    """Canonical data identity, with current grants checked before cache use.

    Scope handles are transport capabilities, not content identity. Tag every
    value kind so a literal user JSON object cannot impersonate the normalized
    representation of an artifact. Opening verifies existence/size using the
    existing MediaStore contract; it does not read or hash the file contents.
    """
    if isinstance(value,str):
        if value.startswith('media:'):
            try:
                with media.opened(value,scope) as (_,obj):
                    return ['artifact-v1',obj['sha256'],obj['bytes'],obj['media_type']]
            except OSError:
                fail('A selected artifact is unavailable. Restore the exact source or choose a new revision before reusing results.',code='process_artifact_unavailable',status=409)
        return ['string',value]
    if isinstance(value,dict):return ['object',{key:_artifact_identity(child,media,scope) for key,child in value.items()}]
    if isinstance(value,list):return ['array',[_artifact_identity(child,media,scope) for child in value]]
    return ['value',value]


def _signature_context(snapshot,step):
    """The part of the dispatch signature independent of future results."""
    spec=snapshot['process_steps'][step['id']]
    fields={v['field'] for v in step.get('bindings',{}).values() if 'field' in v}
    if step['kind'] in {'text','agent'}:
        from .studio_presets import VARIABLE
        fields.update(match[1] for text in (step.get('prompt','{{task}}'),step.get('system_prompt',''))
                      for match in VARIABLE.finditer(text) if match[1] in snapshot['inputs'])
    identity={'signature_version':2,'instance':spec['provenance']['instance_scope'],
              'definition_scope':spec['provenance']['definitions'],'operation':step,'definition':spec['identity'],
              'models':{digest(pin):pin for pin in snapshot['models'] if pin['profile']==step.get('profile')},
              'grant_snapshot':{digest(pin):pin for pin in snapshot.get('dependencies',[]) if pin['entity']==step.get('entity')}}
    if step['kind']=='text':
        from .process_prompts import sections
        lang=snapshot.get('dialogue')
        identity['text_instruction']=[snapshot.get('text_instruction_version'),lang,sections(step,lang)]
    public={k:snapshot['inputs'][k] for k in fields}
    sources={k:snapshot.get('source_inputs',{}).get(k) for k in fields}
    if snapshot.get('graph',{}).get('task_context'):
        from .task_conditions import signature
        identity['task_context']=signature(snapshot.get('expanded_graph',snapshot['graph']),step)
    return identity,public,sources


def _signature(run,step,media,owner_scope):
    snapshot=run['snapshot']
    spec=snapshot['process_steps'][step['id']]
    bound={k:value_for(v,run) for k,v in step.get('bindings',{}).items()}
    upstream={sid:next(s for s in run['steps'] if s['id']==sid).get('reuse_signature') for sid in spec['dependencies']}
    identity,public,sources=_signature_context(snapshot,step)
    # Before acceptance inputs still have owner grants. Retry and dispatch
    # use the accepted preset grants. File identity checks only open/stat.
    scope=('preset',run['id']) if run.get('id') else owner_scope
    return digest({**identity,'inputs':_artifact_identity(bound,media,scope),
                   'public_inputs':_artifact_identity(public,media,scope),'upstream':upstream,
                   'source_inputs':_artifact_identity(sources,media,owner_scope)})


def _candidate(snapshot,sid,prior):
    if (not prior or prior['id']!=snapshot.get('reuse_run')
            or prior['snapshot'].get('process_id')!=snapshot['process_id']
            or snapshot['process_steps'][sid]['reuse'] not in {'pure','snapshot'}):
        return None
    graph=snapshot.get('expanded_graph',snapshot.get('graph',{}))
    scope=graph.get('task_context',{}).get('policy',{}).get('outputs',{}).get(sid,{}).get('selection')
    return next((s for s in prior['steps'] if s['id']==sid and (not scope or
                 s.get('selection_proof',{}).get('selection')==digest(scope) and s.get('verified_output')) and s['state'] in SUCCESS
                 and s.get('end_confirmed') and 'result' in s and s.get('reuse_signature_version')==2
                 and isinstance(s.get('reuse_signature'),str) and re.fullmatch('[0-9a-f]{64}',s['reuse_signature'])),None)


def _comparable(value):
    # A difference can rule out reuse even when a producer hasn't finished.
    # Equivalent handles never authorize reuse. Dispatch checks actual grants.
    if isinstance(value,str) and value.startswith('media:'):return value.split('.',1)[0]
    if isinstance(value,dict):return {k:_comparable(v) for k,v in value.items()}
    if isinstance(value,(list,tuple)):return [_comparable(v) for v in value]
    return value


def _static_signature(snapshot,step):
    identity,public,sources=_signature_context(snapshot,step)
    return digest([identity,_comparable(public),_comparable(sources),
                   sorted(snapshot['process_steps'][step['id']]['dependencies'])])


def _observe(studio, run, step, saved):
    child = studio._status(step['kind'],saved,step)
    ended=bool(child.get('end_confirmed'))
    if step['kind']=='function':ended=ended and child['state'] in PYTHON_TERMINAL-{'unknown'}
    saved.update(state=child['state'],end_confirmed=ended,queue_reason=child.get('queue_reason'),
                 error=child.get('error'),result=child.get('result',child.get('answer')),owner_results=child.get('owner_results',[]),
                 provenance={k:deepcopy(child[k]) for k in ('profile_id','profile_title','profile_revision','placement','accelerator','model_license','model_profile','model_revision','usage','action_outcome','options','timings','completed_units','total_units','queue_position') if k in child})
    run['active_token_reserve'] = 0 if saved['end_confirmed'] else child.get('usage',{}).get('tokens',0)
    if not saved['end_confirmed']: return
    declared = run['snapshot']['process_steps'][step['id']].get('output_schema')
    if saved['state'] == 'succeeded' and declared and not valid_value(declared,saved['result']):
        saved.update(state='failed',error='The output did not match its declared process schema. The child output remains in its history.')
    if saved.get('settled'): return
    from .task_ports import measure_result
    measure_result(run,step,saved)
    from .task_handoff import check_report
    if step['kind']=='text' and run['snapshot'].get('graph',{}).get('task_context'):
        from .task_extract import finish as render_evidence
        render_evidence(run,step,saved)
    check_report(run,step,saved)
    if step['kind'] in {'native','function'} and saved['result'] is not None:
        source_scope = ('task' if step['kind']=='native' else 'function',saved['child_id'])
        saved['result'] = studio.service.media.bind(saved['result'],source_scope,('preset',run['id']),preserve_filename=True)
        from .task_models import TaskModels
        saved['media'] = [studio.service.media.metadata(ref,('preset',run['id'])) for ref in dict.fromkeys(TaskModels._refs(saved['result']))]
    run['usage']['tokens'] += child.get('usage',{}).get('tokens',0)
    run['usage']['estimated_tokens'] = run['usage'].get('estimated_tokens',0)+child.get('usage',{}).get('estimated_tokens',0)
    if step['kind']=='agent':
        run['usage']['calls'] += max(0,child.get('usage',{}).get('steps',1)-1)+child.get('usage',{}).get('tool_calls',0)
    elif step['kind']=='function':
        run['usage']['calls'] += child.get('model_usage',{}).get('calls',0)
    saved['settled'] = True; saved['finished_at'] = time.time()


def _finalize(run):
    if not all(s.get('end_confirmed') for s in run['steps']): return False
    if run['cancel_requested']: state = 'cancelled'
    elif any(s['state'] not in SUCCESS|SKIPPED for s in run['steps']): state = 'failed'
    elif any(s['state'] == 'skipped_dependency' for s in run['steps']): state = 'failed'
    else: state = 'succeeded'
    run.update(state=state,end_confirmed=True,finished_at=time.time(),duration_seconds=time.time()-run['created_at'])
    return True


def preflight(snapshot, *, prior=None, media=None, owner_scope=None, attempt=None):
    """Lower bound for this attempt. Never count a contingent dispatch as mandatory."""
    from .task_conditions import verify_snapshot
    verify_snapshot(snapshot)
    current=attempt or {'snapshot':snapshot,'steps':[]}
    limits=current.get('effective_budgets',snapshot['config']['budgets'])
    spent=current.get('usage',{})
    completed={s['id']:s for s in current['steps'] if s.get('end_confirmed') and s['state'] in SUCCESS}
    conditional={s['id'] for s in current['steps'] if s['state']=='skipped_condition'}
    old_steps={s['id']:s for s in prior['snapshot']['config']['steps']} if prior else {}
    changed=set()
    mandatory = calls = tokens = 0
    uncertain = []
    matching = []
    for step in snapshot['config']['steps']:
        sid = step['id']
        if sid in completed or sid in conditional:
            continue
        spec = snapshot['process_steps'][sid]
        guard = spec.get('when')
        deps=set(spec['dependencies'])
        if (conditional.intersection(deps) or guard is not None and
                (('step' in guard and guard['step']['id'] not in completed) or value_for(guard,current) is not True)):
            conditional.add(sid)
            continue
        if prior:
            old=old_steps.get(sid)
            if (not old or changed.intersection(deps) or
                    _static_signature(snapshot,step)!=_static_signature(prior['snapshot'],old)):
                changed.add(sid)
            candidate=_candidate(snapshot,sid,prior)
            if candidate and sid not in changed:
                if deps.difference(completed):
                    uncertain.append(sid)
                    continue
                if _signature(current,step,media,owner_scope)==candidate['reuse_signature']:
                    matching.append(sid)
                    continue
                changed.add(sid)
        access = spec['operation'].get('model_access') or {}
        mandatory += 1
        # A Function must be able to reserve its entire allowance at dispatch.
        # Its actual model use may be zero, so do not sum those reservations.
        calls = max(calls, mandatory + access.get('calls', 0))
        tokens = max(tokens, access.get('tokens', 0))
        if access or step['kind'] in ('text','agent','native'):
            uncertain.append(sid)
    for key, need in (('calls', calls), ('tokens', tokens)):
        left = limits[key] - spent.get(key, 0)
        if need > left:
            denied = PythonFailure('process_call_budget' if key=='calls' else 'process_token_budget',429,
                f'This plan needs at least {need} {key}. Only {left} remain. Review the stages, '
                'reduce the plan or explicitly increase the limit before starting.')
            denied.details = dict(resource=key, required=need, available=left, steps=mandatory)
            raise denied
    return {'mandatory_calls':mandatory, 'minimum_capacity':calls, 'conditional':sorted(conditional),
            'uncertain':uncertain, 'matching_signatures':matching, 'duration_known':False, 'minimum_token_reserve':tokens}


def tick_run(studio, run, *, observe_only=False):
    """Observe every accepted child and issue at most one new intent per scheduler turn."""
    snapshot = run['snapshot']; config = snapshot['config']; by_id = {s['id']:s for s in config['steps']}
    metadata = snapshot['process_steps']; budgets = run.get('effective_budgets',config['budgets'])
    if run.get('end_confirmed'): return
    if run['state']=='paused' and not run['cancel_requested']:
        studio.active.discard(run['id'])
        return
    if time.time()-run.get('attempt_started_at',run['created_at']) > budgets['seconds'] and not run['cancel_requested']:
        studio.cancel(run['id']); run = studio.read('studio-run/'+run['id']); run['error'] = 'Process wall time budget reached. Completed results are kept.'
    def concurrent(saved):
        # Only independent approved compute without effects or nested model
        # budgets may overlap. All other operations form exclusive barriers.
        from .process_graph import can_overlap
        return can_overlap(metadata[saved['id']]['operation'])

    live = []
    for active in run['steps']:
        if not active.get('child_id') or active.get('end_confirmed'):
            continue
        try:
            _observe(studio,run,by_id[active['id']],active)
        except PythonFailure as error:
            active['error'] = error.public_message
            run['error'] = error.public_message
        if not active.get('end_confirmed'):
            live.append(active)
    if any(s['state']=='unknown' and by_id[s['id']]['kind']=='mcp' for s in live):
        # Lost remote receipts cannot be inferred from a disconnect. Leave
        # effects unresolved, stop polling and never restart or permit retry.
        run.update(state='outcome_unknown',end_confirmed=False,error='No confirmed MCP result. The request was not replayed.')
        studio.write('studio-run/'+run['id'],run)
        studio.active.discard(run['id'])
        return
    if live and (run['cancel_requested'] or observe_only or run.get('recovery_required')
                 or len(live) >= snapshot.get('parallelism',1) or not all(map(concurrent,live))):
        run['state'] = 'cancelling' if run['cancel_requested'] else live[0]['state'] if len(live)==1 else 'running'
        studio.write('studio-run/'+run['id'],run)
        return
    if run['cancel_requested']:
        for saved in run['steps']:
            if not saved.get('child_id') and not saved.get('end_confirmed'):
                saved.update(state='cancelled',end_confirmed=True,error=None)
        _finalize(run)
    elif observe_only or run.get('recovery_required'):
        # Recover exact child facts, then stop. Pending work is not replayed
        # because a browser reconnects or the owner restarts.
        if not _finalize(run):
            if all(s.get('end_confirmed') or not s.get('child_id') for s in run['steps']):
                if any(s.get('dispatch_intent') and not s.get('child_id') for s in run['steps']):
                    run.update(state='outcome_unknown',end_confirmed=False,error='A dispatch was interrupted before its acceptance receipt was saved. Reconcile the original child operation; no work was replayed.')
                else: run.update(state='recovery_required',end_confirmed=True,error='Restart recovered completed facts. Explicitly continue the remaining steps; no work was replayed.')
    else:
        by_saved = {s['id']:s for s in run['steps']}
        # Mark only consumers of failed/skipped dependencies, preserving other
        # ready branches so one branch's failure never destroys their success.
        for saved in run['steps']:
            if saved['state'] != 'pending': continue
            deps = [by_saved[k] for k in metadata[saved['id']]['dependencies']]
            if deps and all(d.get('end_confirmed') for d in deps) and any(d['state'] not in SUCCESS for d in deps):
                saved.update(state='skipped_dependency',end_confirmed=True,error='A required producer did not produce a successful confirmed result.')
        ready = next((s for s in run['steps'] if s['state'] == 'pending' and all(by_saved[k].get('end_confirmed') and by_saved[k]['state'] in SUCCESS for k in metadata[s['id']]['dependencies'])),None)
        if live and ready and not concurrent(ready):
            ready = None
        if ready and snapshot.get('step_review'):
            completed = sum(bool(s.get('end_confirmed')) for s in run['steps'])
            if completed > run.get('review_count',0):
                run.update(state='paused',paused_at=time.time(),review_count=completed)
                studio.write('studio-run/'+run['id'],run)
                studio.active.discard(run['id'])
                return
        if ready:
            step = by_id[ready['id']]; spec = metadata[ready['id']]
            try:
                if spec.get('when') is not None and value_for(spec['when'],run) is False:
                    ready.update(state='skipped_condition',end_confirmed=True,finished_at=time.time(),error=None)
                else:
                    if snapshot.get('agent_context'):
                        from .agent_process import guard_process_dispatch
                        guard_process_dispatch(studio.service,run)
                    studio.verify_snapshot({**snapshot,
                        'models':[pin for pin in snapshot['models'] if pin['profile']==step.get('profile')],
                        'dependencies':[pin for pin in snapshot['dependencies'] if pin['entity']==step.get('entity')]})
                    from .task_conditions import verify_snapshot
                    verify_snapshot(snapshot)
                    if snapshot.get('graph',{}).get('task_context'):
                        from .task_shapes import check_values
                        check_values(step,spec['operation'],run)
                    signature = _signature(run,step,studio.service.media,('owner',studio.store.owner_id)); ready['reuse_signature'] = signature;ready['reuse_signature_version']=2
                    prior = studio.read('studio-run/'+snapshot['reuse_run']) if snapshot.get('reuse_run') else None
                    reusable=_candidate(snapshot,ready['id'],prior)
                    if reusable and reusable['reuse_signature']==signature:
                        _artifact_identity(reusable['result'],studio.service.media,('preset',prior['id']))
                        ready.update(state='reused',end_confirmed=True,result=deepcopy(reusable['result']),provenance=deepcopy(reusable.get('provenance',{})),
                                     reused_from={'run_id':prior['id'],'step_id':reusable['id'],'child_id':reusable.get('child_id'),'policy':spec['reuse']},finished_at=time.time(),settled=True)
                        from .task_ports import measure_result
                        if reusable.get('selection_proof'):ready['selection_proof']=deepcopy(reusable['selection_proof'])
                        measure_result(run,step,ready)
                        if ready['result'] is not None:
                            ready['result'] = studio.service.media.bind(ready['result'],('preset',prior['id']),('preset',run['id']),preserve_filename=True)
                    else:
                        if run['usage']['calls'] >= budgets['calls']: fail('Process call budget reached. Completed results are kept.',code='process_call_budget',status=429)
                        # Saving intent before dispatch makes an acceptance gap
                        # visible after restart; never infer no effect from it.
                        ready['dispatch_intent'] = True; ready['started_at'] = time.time()
                        run['usage']['calls'] += 1; ready['dispatch_counted'] = True
                        studio.write('studio-run/'+run['id'],run)
                        studio._dispatch(run,step,ready)
                        if ready.get('child_id'): _observe(studio,run,step,ready)
            except PythonFailure as error:
                ready['error'] = error.public_message; ready['error_code'] = error.code; run['error'] = error.public_message
                if not ready.get('child_id'): ready.update(state='failed',end_confirmed=True,dispatch_intent=False)
        if not _finalize(run): run['state'] = 'running'
    studio.write('studio-run/'+run['id'],run)
    if run.get('end_confirmed') or run.get('recovery_required'): studio.active.discard(run['id'])


def retry(studio, run, body, *, commit=True):
    if not run.get('end_confirmed') or run['state'] == 'succeeded':
        fail('Wait for confirmed END and reconcile unknown effects before retrying.',code='process_retry_unavailable',status=409)
    studio.verify_snapshot(run['snapshot'])
    if body.get('budgets'):
        candidate = deepcopy(run['snapshot']['config']); candidate['budgets'] = body['budgets']; studio.checked(candidate)
        if candidate['budgets']['tokens'] <= run['usage']['tokens'] or candidate['budgets']['calls'] <= run['usage']['calls']:
            fail('Keep completed usage charged and allow room for the next steps.',code='process_budget')
        run['effective_budgets'] = deepcopy(candidate['budgets'])
    snapshot=run['snapshot']
    prior=studio.read('studio-run/'+snapshot['reuse_run']) if snapshot.get('reuse_run') else None
    preflight(snapshot,prior=prior,media=studio.service.media,owner_scope=('owner',studio.store.owner_id),attempt=run)
    steps = run['snapshot']['config']['steps']; by_id = {s['id']:s for s in steps}
    for saved in run['steps']:
        if saved['state'] in SUCCESS or saved['state'] == 'skipped_condition': continue
        if saved.get('child_id') and not saved.get('end_confirmed'): fail('The child outcome is unknown.',code='process_retry_unavailable',status=409)
        spec = run['snapshot']['process_steps'][saved['id']]
        if saved.get('child_id') and (by_id[saved['id']]['kind']=='agent' or spec['operation'].get('side_effects',True)) and not body.get('confirm_effect_retry'):
            fail('This completed attempt may have external effects. Explicitly review and confirm the effect retry.',code='process_effect_retry_review',status=409)
    for saved in run['steps']:
        if saved['state'] in SUCCESS or saved['state'] == 'skipped_condition': continue
        history = saved.setdefault('attempts',[]); history.append({k:deepcopy(v) for k,v in saved.items() if k!='attempts'})
        for key in ('mcp_review','selection_proof','verified_output','chat_id','instruction_receipt','media','provenance','actual_input','error','error_code','queue_reason','model_plan','function_arguments','dispatch_intent','settled','dispatch_counted','started_at','finished_at','reuse_signature'): saved.pop(key,None)
        saved.update(operation_id=new_id(),state='pending',child_id=None,end_confirmed=False,result=None)
    run.update(state='queued',end_confirmed=False,cancel_requested=False,error=None,recovery_required=False,attempt_started_at=time.time())
    if commit:
        studio.write('studio-run/'+run['id'],run); studio.active.add(run['id']); studio.service.scheduler.wake()
    return run
