"""Future trusted operator helper, explicit function only; never run on import.
Uses existing canonical Draft/intent/CommitA/grant/budget, no SQL mutations.
Not authorization and not an alternate allocator. No task/external effects now.
"""
from spl.personal.validation import new_id,digest

def create_owned_preparation_task(service,plan):
    if service.engine is not None:raise ValueError('owned preparation controller requires task_executor=False and no selected executor')
    if plan['owner_id']!=service.store.owner_id or plan['installation_id']!=service.store.installation_id or plan['authority_id']!=service.host.authority_id:
        raise ValueError('canonical preparation identity mismatch')
    pd=digest(plan);core=service.registry.plans()[0]['id'];did=new_id()
    payload=dict(kind='freeform',text='Trusted environment preparation73:'+pd,input_refs=[])
    context=dict(revision=1,route='deterministic_core',object_version_ids=[core],solution_ref=None,model_pin=None,tool_digests=[],validator_digests=[])
    snapshot=dict(draft_id=did,draft_revision=1,payload=payload,context=context,budget_limits=dict(max_actions=plan['max_actions'],max_tokens=1,max_active_ms=plan['max_actions']*plan['command_cap_ms'],wall_seconds=3600),scope=dict(input_refs=[],tool_digests=[],effects='read_selected_write_task',output_policy='new_task_owned'),authorization_template_ref=None)
    snapshot['summary_digest']=digest(snapshot)
    draft=dict(id=did,installation_id=service.store.installation_id,project_id=service.store.project_id,owner_id=service.store.owner_id,revision=1,payload=payload,lineage=None,launch_summary_digest=snapshot['summary_digest'])
    service.store.save_draft(draft,expected_revision=0)
    key=new_id();hashed=digest(snapshot)
    service.store.record_intent(service.store.owner_id,'admit',key,hashed,draft_id=did,draft_revision=1)
    service.store.register_operation(service.store.owner_id,'admit',key,snapshot)
    out=service.admit(key,hashed)
    if out.get('task') is None:raise ValueError('canonical preparation admission refused; preserve operation key '+key)
    tid=out['task']['id']
    with service.store.transaction() as c:gid=c.execute('SELECT id FROM grants WHERE task_id=?',(tid,)).fetchone()[0]
    return dict(task_id=tid,grant_id=gid,plan_digest=pd,operation_key=key,request_digest=hashed)
