"""Code proposals are one-shot rights, not approval or export of model source."""
from copy import deepcopy
from uuid import uuid4
import pytest
from .test_local_python import python_service,source
from .test_agents import publish,approve
from spl.personal.local_python.service import PythonFailure
from spl.personal.local_ai import validate_call
from spl.personal.registry_mcp_service import NativeBackend

def config(p,**changes):return {'approval':'ask','profile':p.sandbox.settings()['profile'],'auto_confirmed':False,'confirmations':[],**changes}
def seed(p,monkeypatch,*,dependencies=None,automatic=False):
    s=p.service;a=approve(s,publish(s,propose_function=config(p,approval='auto' if automatic else 'ask',auto_confirmed=automatic)))
    r=s.agents._new_run(s.agents._pin(a),'Calculate.',caller={'kind':'owner'})
    call={'id':'code-one','name':'propose_function','arguments':{'source':'def public() -> int:\n    return 37\n','dependencies':dependencies or []}}
    r.update(state='running',phase='tools',calls=[call],tool_index=0);s.agents._save(r)
    monkeypatch.setattr(s.agents,'_launch',lambda _:None)
    return a,r,call

def test_code_proposals_are_opt_in_and_model_cannot_supply_profile(python_service):
    p=python_service;s=p.service
    a=approve(s,publish(s));assert not any(t['function']['name']=='propose_function' for t in s.agents._pin(a)['schemas'])
    a=approve(s,publish(s,propose_function=config(p)));schemas=s.agents._pin(a)['schemas']
    for field in ['sandbox_profile','network','image','root','confirmations']:
        with pytest.raises(PythonFailure):validate_call(schemas,{'name':'propose_function','arguments':{'source':'def public():\n return 1','dependencies':[],field:True}})


def test_automatic_code_execution_needs_a_separate_explicit_confirmation(python_service):
    p=python_service
    with pytest.raises(PythonFailure) as error:publish(p.service,propose_function=config(p,approval='auto'))
    assert error.value.code=='sandbox_auto_confirmation_required'
    profile=p.sandbox.settings()['profile'];profile['network']['mode']='full'
    with pytest.raises(PythonFailure):publish(p.service,propose_function=config(p,profile=profile))


def test_ask_persists_complete_source_profile_and_one_tool_charge_without_global_approval(python_service,monkeypatch):
    p=python_service;_,r,call=seed(p,monkeypatch);s=p.service;s.agents._tools(r['id']);saved=s.agents.status(r['id']);proposal=saved['pending']
    assert saved['state']=='waiting_for_answer' and proposal['kind']=='sandbox_code'
    assert proposal['source']==call['arguments']['source'] and proposal['sandbox_profile']['network']['mode']=='none'
    assert proposal['call_index']==0 and proposal['caller']=={'kind':'owner'} and proposal['digest']
    assert saved['usage']['tool_calls']==1 and saved['active'] is None and not p.list('tasks')
    f=p.functions.get(proposal['solution_id']);assert f['state']=='draft'
    assert not any(t['name']=='public' for t in NativeBackend(s).call('catalog',{})['tools'])


def test_deny_returns_data_and_never_runs_or_approves_the_draft(python_service,monkeypatch):
    p=python_service;_,r,_=seed(p,monkeypatch);s=p.service;s.agents._tools(r['id']);before=s.agents.status(r['id']);proposal=before['pending']
    after=s.agents.decision(r['id'],{'operation_id':str(uuid4()),'expected_revision':before['revision'],'pending_id':proposal['id'],'pending_digest':proposal['digest'],'decision':'deny'})
    stored=s.agents._read(r['id'])
    assert after['state']=='queued' and stored['tool_index']==1 and after['usage']==before['usage']
    assert 'owner_denied' in stored['messages'][-1]['content'] and not p.list('tasks')
    assert p.functions.get(proposal['solution_id'])['state']=='draft'


def test_new_dependency_names_still_wait_before_any_metadata_in_automatic_mode(python_service,monkeypatch):
    p=python_service;_,r,_=seed(p,monkeypatch,dependencies=['colorama==0.4.6'],automatic=True)
    monkeypatch.setattr(p.sandbox,'review_dependencies',lambda *a,**k:pytest.fail('Package names leaked before the owner decision'))
    p.service.agents._tools(r['id']);saved=p.service.agents.status(r['id'])
    assert saved['state']=='waiting_for_answer' and saved['pending']['kind']=='sandbox_code' and saved['usage']['tool_calls']==1
    assert not p.list('tasks')


def test_source_approval_grant_cannot_be_reused_after_a_different_pending_proposal(python_service,monkeypatch):
    p=python_service;_,r,_=seed(p,monkeypatch);s=p.service;s.agents._tools(r['id']);before=s.agents.status(r['id']);pending=before['pending']
    s.agents.decision(r['id'],{'operation_id':str(uuid4()),'expected_revision':before['revision'],'pending_id':pending['id'],'pending_digest':pending['digest'],'decision':'approve'})
    captured=[]
    def dispatch(entity,tool,call,*,proposal_grant,already_charged):
        f=p.functions.get(tool['solution_id']);proposal_grant.verify(f);assert already_charged
        captured.append((proposal_grant,f));return {'is_error':False,'content':'37'}
    monkeypatch.setattr(s.agents,'_execute',dispatch);s.agents._tools(r['id'])
    assert len(captured)==1 and s.agents.status(r['id'])['usage']['tool_calls']==1
    grant,f=captured[0]
    with pytest.raises(PythonFailure):grant.verify(f)
    assert f['state']=='draft' and not p.list('tasks')


def test_late_exact_container_end_releases_only_the_pin_without_replaying_unknown_run(python_service,monkeypatch):
    from spl.personal.validation import new_id
    p=python_service;s=p.service;a=approve(s,publish(s));r=s.agents._new_run(s.agents._pin(a),'test',caller={'kind':'owner'});entity=new_id()
    p._put('tasks',{'id':entity,'state':'unknown','engine':'docker_sandbox','exit_confirmed':False})
    r.update(state='unknown',active={'kind':'native','id':entity},end_confirmed=False);s.agents._save(r)
    monkeypatch.setattr(s.agents,'_launch',lambda _:pytest.fail('Late END replayed an unknown run'))
    s.agents._reconcile_sandbox_end();assert not s.agents.status(r['id'])['end_confirmed'] and r['id'] in s.local_ai.pins
    p._put('tasks',{'id':entity,'state':'failed','engine':'docker_sandbox','exit_confirmed':True})
    s.agents._reconcile_sandbox_end();after=s.agents.status(r['id'])
    assert after['state']=='unknown' and after['end_confirmed'] and after['usage']==r['usage'] and r['id'] not in s.local_ai.pins

def test_revoking_the_proposed_function_invalidates_the_one_shot_owner_decision(python_service,monkeypatch):
    p=python_service;_,r,_=seed(p,monkeypatch);s=p.service;s.agents._tools(r['id']);before=s.agents.status(r['id']);proposal=before['pending']
    s.agents.decision(r['id'],{'operation_id':str(uuid4()),'expected_revision':before['revision'],'pending_id':proposal['id'],'pending_digest':proposal['digest'],'decision':'approve'})
    p.revoke(proposal['solution_id'],{'operation_id':str(uuid4()),'source_digest':proposal['source_digest']});effects=[]
    monkeypatch.setattr(s.agents,'_execute',lambda *a,**k:effects.append(True) or {'is_error':False,'content':'37'})
    with pytest.raises(PythonFailure):s.agents._tools(r['id'])
    assert not effects and not p.list('tasks')

def test_revoked_prepared_function_cannot_use_an_existing_proposal_grant(python_service):
    from spl.personal.sandbox import ProposalGrant
    p=python_service;f=p.save(source(provenance='generated'))
    grant=ProposalGrant(f['id'],lambda:None);p.revoke(f['id'],{'operation_id':str(uuid4()),'source_digest':f['source_digest']})
    with pytest.raises(PythonFailure):grant.verify(p.functions.get(f['id']))


def test_reusable_draft_needs_no_execution_arguments_or_approval(python_service,monkeypatch):
    p=python_service;_,r,call=seed(p,monkeypatch,dependencies=['openpyxl'],automatic=True)
    call['arguments'].update(mode='draft',source='def inspect_file(file_ref: dict, options: dict) -> dict:\n    return options\n')
    current=p.service.agents._read(r['id']);current['calls']=[call];p.service.agents._save(current)
    monkeypatch.setattr(p.sandbox,'review_dependencies',lambda *a,**k:pytest.fail('A reusable draft fetched dependencies'))
    p.service.agents._tools(r['id']);saved=p.service.agents._read(r['id'])
    drafts=[t for t in saved['trace'] if t['type']=='function_draft']
    assert len(drafts)==1 and drafts[0]['input_schema']['required']==['file_ref','options']
    f=p.functions.get(drafts[0]['solution_id'])
    assert f['state']=='draft' and f['provenance']=='generated'
    assert saved['pending'] is None and saved['usage']['tool_calls']==1 and saved['repairs']==0
    import json
    view=json.loads(saved['messages'][-1]['content'].split('<tool-output-data>\n',1)[1].rsplit('\n</tool-output-data>',1)[0])
    assert not p.list('tasks') and json.loads(view['content'])['executed'] is False
    assert '#function/'+f['id'] in saved['messages'][-1]['content']


def test_run_still_requires_exact_arguments_and_draft_cannot_change_placement(python_service,monkeypatch):
    from spl.personal.agent_sandbox import PROPOSE_TOOL
    p=python_service;_,r,call=seed(p,monkeypatch)
    call['arguments'].update(mode='run',source='def inspect_file(file_ref: dict) -> dict:\n    return file_ref\n')
    current=p.service.agents._read(r['id']);current['calls']=[call];p.service.agents._save(current)
    p.service.agents._tools(r['id']);saved=p.service.agents._read(r['id'])
    assert saved['repairs']==1 and saved['pending'] is None and not p.list('tasks')
    assert 'file_ref' in saved['messages'][-1]['content']
    for mode in ['approve','host',True]:
        with pytest.raises(PythonFailure):validate_call([PROPOSE_TOOL],{'name':'propose_function','arguments':{**call['arguments'],'mode':mode}})


def test_lost_draft_result_reuses_normal_function_save_receipt(python_service,monkeypatch):
    from spl.personal.agent_sandbox import proposal
    import json
    p=python_service;_,r,call=seed(p,monkeypatch)
    call['arguments']['mode']='draft'
    first=proposal(p.service.agents,r['id'],call)
    again=proposal(p.service.agents,r['id'],call)
    one,two=json.loads(first['content']),json.loads(again['content'])
    assert one['solution_id']==two['solution_id'] and one['executed'] is two['executed'] is False
    assert len(p.functions.list())==1 and not p.list('tasks')
