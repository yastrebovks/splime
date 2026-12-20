"""Saved attempt details remain exact while labels and later settings change."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest

from spl.personal.chat import Conversations
from spl.personal.local_python.service import PythonFailure
from spl.personal.validation import new_id
from .test_chat_queue_lifecycle import accepted_chat
from .test_local_python import python_service


def ended(x, request, **changes):
    x.records[request].update(state='failed', request_end_confirmed=True, error='No resources.',
                              error_code='model_memory_limit', **changes)
    return x.s.chats.get(x.chat['id'])


def test_current_label_changes_without_rewriting_attempt_provenance(accepted_chat):
    x=accepted_chat
    x.s.experience.write('model-labels', {x.chat['model']: 'Original model label'})
    first=x.s.chats.send(x.chat['id'], {'text':'Keep this exact request.'})
    request=first['active'];message=first['messages'][-1]
    before=deepcopy(message['accepted_request']);ended(x,request)
    x.s.experience.write('model-labels', {x.chat['model']: 'New model label'})
    saved=x.s.chats._read(x.chat['id']);saved['settings']['temperature']=.1;saved['system_prompt']='Later instructions.';x.s.chats._save(saved)
    current=x.s.chats.get(x.chat['id'])
    assert current['model_name']=='New model label'
    assert current['messages'][-1]['model_name']=='Original model label'
    details=x.s.chats.message_details(x.chat['id'],message['id'])
    assert details['model']['name']=='Original model label'
    assert details['configuration']==before['conversation']['settings']
    assert details['provenance']['system_prompt']==before['conversation']['system_prompt']
    assert details['provenance']['model_identity']==before['model_identity']
    assert x.s.chats._read(x.chat['id'])['messages'][-1]['accepted_request']==before
    x.s.chats=Conversations(x.s)
    assert x.s.chats.message_details(x.chat['id'],message['id'])==details


def test_missing_profile_keeps_saved_name_and_legacy_details_are_honestly_unknown(accepted_chat,monkeypatch):
    x=accepted_chat;first=x.s.chats.send(x.chat['id'],{'text':'One request.'});ended(x,first['active'])
    saved=x.s.chats._read(x.chat['id']);known=saved['model_metadata']['name']
    legacy={'id':new_id(),'role':'assistant','model':saved['model'],'content':'Old answer','state':'failed','end_confirmed':True}
    saved['messages'].append(legacy);x.s.chats._save(saved)
    def missing(_):raise PythonFailure('missing_entity',404,'Model removed.')
    monkeypatch.setattr(x.s.local_ai,'profile',missing)
    current=x.s.chats.get(x.chat['id'])
    assert current['model_name']==known and current['model_available'] is False
    details=x.s.chats.message_details(x.chat['id'],legacy['id'])
    assert details['model']['name']=='Model name not recorded'
    assert not details['model']['name_recorded']
    assert details['configuration'] is None and details['provenance']['model_identity'] is None
    diagnostic=details['diagnostics']
    assert diagnostic['record_available'] is False and diagnostic['trace_available'] is False
    assert diagnostic['native_dispatch_started'] is None and diagnostic['phase']=='unknown'
    assert diagnostic['occurred_at'] is None and diagnostic['current_memory'] is None
    assert x.s.chats._read(x.chat['id'])['messages'][-1]==legacy

    # Older homes can have native provenance but no conversation label seed.
    saved=x.s.chats._read(x.chat['id']);saved.pop('model_metadata',None)
    saved['messages']=[{**legacy,'model_identity':{'profile_id':saved['model'],'profile_title':'Recorded publisher title'}}]
    x.s.chats._save(saved)
    assert x.s.chats.get(saved['id'])['model_name']=='Recorded publisher title'


def test_memory_diagnostic_is_saved_attempt_snapshot_not_current_measurement(accepted_chat,monkeypatch):
    x=accepted_chat;first=x.s.chats.send(x.chat['id'],{'text':'A small request.'});request=first['active'];message=first['messages'][-1]
    memory={'classification':'hard_limit','waitable':False,'required_bytes':1234,
            'limits':{'Personal memory limit':1024},'hardware_snapshot':{'sampled_at':100,'available_bytes':512}}
    ended(x,request,memory_assessment=deepcopy(memory),created_at=100,ended_at=110,
          requested_configuration={'context_tokens':8192},effective_configuration=None)
    monkeypatch.setattr(x.s.host,'resources',lambda:pytest.fail('Historical details must not sample current resources.'))
    before=x.s.chats.message_details(x.chat['id'],message['id'])
    d=before['diagnostics']
    assert d['phase']=='admission' and d['native_dispatch_started'] is False
    assert d['memory_snapshot']==memory and d['memory_snapshot_source']=='saved attempt'
    assert d['occurred_at']==110 and d['ended_at']==110 and d['actions']==['retry']
    assert d['error_code']=='model_memory_limit' and d['cause']=='No resources.'
    d['memory_snapshot']['required_bytes']=9999
    assert x.s.chats.message_details(x.chat['id'],message['id'])['diagnostics']['memory_snapshot']==memory
    new=x.s.chats.send(x.chat['id'],{'retry':True,'request_id':request,'operation_id':new_id()})
    assert new['messages'][-1]['retry_of']==request
    after=x.s.chats.message_details(x.chat['id'],message['id'])['diagnostics']
    assert after['memory_snapshot']==memory and after['actions']==[]


def test_partial_runtime_failure_and_unconfirmed_result_expose_distinct_actions(accepted_chat):
    x=accepted_chat;first=x.s.chats.send(x.chat['id'],{'text':'Neutral input.'});request=first['active'];message=first['messages'][-1]
    x.records[request].update(state='interrupted',request_end_confirmed=False,native_dispatch_started=True,
                              text='Partial answer.',error='Connection lost.',error_code='native_end_unproven',
                              diagnostic={'slot_error':'ConnectionError'},ended_at=150)
    d=x.s.chats.message_details(x.chat['id'],message['id'])['diagnostics']
    assert d['phase']=='outcome_unknown' and d['native_dispatch_started'] is True
    assert d['actions']==['check_status'] and d['trace_available'] is True
    assert d['native_diagnostic']=={'slot_error':'ConnectionError'}
    with pytest.raises(PythonFailure) as error:x.s.chats.send(x.chat['id'],{'retry':True,'request_id':request,'operation_id':new_id()})
    assert error.value.code=='retry_unavailable'
    saved=x.s.chats._read(x.chat['id']);saved['messages'][-1].update(state='failed',end_confirmed=True);x.s.chats._save(saved)
    d=x.s.chats.message_details(x.chat['id'],message['id'])['diagnostics']
    assert d['phase']=='generation' and d['actions']==['retry']
    assert x.s.chats._read(x.chat['id'])['messages'][-1]['content']=='Partial answer.'


def test_two_tabs_and_lost_retry_ack_create_one_linked_attempt_without_user_duplicate(accepted_chat):
    x=accepted_chat;first=x.s.chats.send(x.chat['id'],{'text':'One user turn.'});request=first['active'];ended(x,request)
    original=deepcopy(x.s.chats._read(x.chat['id'])['messages'][-1])
    bodies=[{'retry':True,'request_id':request,'operation_id':new_id()} for _ in range(2)]
    def retry(body):
        try:return x.s.chats.send(x.chat['id'],body)
        except PythonFailure as error:return error
    with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(retry,bodies))
    accepted=next(r for r in results if isinstance(r,dict));rejected=next(r for r in results if isinstance(r,PythonFailure))
    assert rejected.code=='chat_busy' and len(x.calls)==2
    chosen=next(b for b in bodies if b['operation_id']==accepted['messages'][-1]['operation_id'])
    assert x.s.chats.send(x.chat['id'],chosen)['active']==accepted['active'] and len(x.calls)==2
    assert len([m for m in accepted['messages'] if m['role']=='user'])==1
    assert accepted['messages'][-1]['retry_of']==request and accepted['messages'][-2]==original


def test_explicit_unknown_status_check_observes_later_end_without_replaying(accepted_chat):
    x=accepted_chat;first=x.s.chats.send(x.chat['id'],{'text':'Observe this attempt.'});request=first['active'];message=first['messages'][-1]
    x.records[request].update(state='unknown',request_end_confirmed=False,error='Original transport failure.',error_code='native_end_unproven')
    unknown=x.s.chats.get(x.chat['id'])
    assert unknown['active'] is None and not unknown['messages'][-1]['end_confirmed']
    before=deepcopy(unknown['messages'][-1]['accepted_request'])
    assert x.s.chats.message_details(x.chat['id'],message['id'])['diagnostics']['actions']==['check_status']
    x.records[request].update(state='interrupted',request_end_confirmed=True,error=None,error_code=None)
    checked=x.s.chats.message_details(x.chat['id'],message['id'])
    assert checked['diagnostics']['end_confirmed'] and checked['diagnostics']['actions']==['retry']
    assert checked['diagnostics']['cause']=='Original transport failure.'
    assert checked['diagnostics']['error_code']=='native_end_unproven'
    current=x.s.chats.get(x.chat['id'])
    assert current['messages'][-1]['accepted_request']==before and len(x.calls)==1
    assert current['messages'][-1]['end_confirmed'] and current['active'] is None


def test_regenerate_cannot_erase_failed_diagnostic_history_and_foreign_message_is_denied(accepted_chat):
    x=accepted_chat;first=x.s.chats.send(x.chat['id'],{'text':'One user turn.'});ended(x,first['active'])
    original=deepcopy(x.s.chats._read(x.chat['id'])['messages'])
    with pytest.raises(PythonFailure) as error:x.s.chats.send(x.chat['id'],{'regenerate':True})
    assert error.value.code=='retry_required' and len(x.calls)==1
    assert x.s.chats._read(x.chat['id'])['messages']==original
    for message_id in (new_id(),original[0]['id']):
        with pytest.raises(PythonFailure) as error:x.s.chats.message_details(x.chat['id'],message_id)
        assert error.value.code=='missing_entity' and error.value.status==404


def test_old_waitable_failure_never_offers_controls_for_a_newer_attempt():
    from spl.personal.chat_details import attempt_details
    old={'id':'old','role':'assistant','request_id':'old-request','state':'failed','end_confirmed':True,'queue_actions':['wait','try']}
    new={'id':'new','role':'assistant','request_id':'new-request','state':'queued','end_confirmed':False,'queue_actions':['extend','wait']}
    saved={'id':'chat','messages':[old,new],'active':'new-request'}
    assert attempt_details(saved,old)['diagnostics']['actions']==[]
    assert attempt_details(saved,new)['diagnostics']['actions']==['check_status','stop','extend','wait']


def test_agent_native_failure_details_keep_controller_identity_and_forbid_replay(accepted_chat,monkeypatch):
    from .test_agents import publish,approve
    x=accepted_chat;agent=approve(x.s,publish(x.s));monkeypatch.setattr(x.s.agents,'_launch',lambda _:None)
    chat=x.s.chats.create({'backend':'local','model':x.chat['model'],'agent_id':agent['id']})
    sent=x.s.chats.send(chat['id'],{'text':'One neutral Agent request.'});run_id=sent['active'];message_id=sent['messages'][-1]['id'];generation_id=new_id()
    x.records[generation_id]={'id':generation_id,'profile_id':chat['model'],'state':'failed','text':'','request_end_confirmed':True,
                              'native_dispatch_started':False,'error':'Controlled memory refusal.','error_code':'model_exceeds_memory_limit',
                              'error_recorded_at':123,'memory_assessment':{'classification':'hard_user_limit','waitable':False}}
    x.s.agents._update(run_id,state='failed',active=None,end_confirmed=True,error='Controlled memory refusal.',
                       trace=[{'type':'model','at':123,'generation_id':generation_id,'state':'failed'}])
    details=x.s.chats.message_details(chat['id'],message_id)
    assert details['model']['agent_name']==agent['name'] and details['model']['agent_version']==agent['version']
    diagnostic=details['diagnostics']
    assert diagnostic['phase']=='admission' and diagnostic['error_code']=='model_exceeds_memory_limit'
    assert diagnostic['occurred_at']==123 and diagnostic['trace_available'] and diagnostic['actions']==[]
    with pytest.raises(PythonFailure) as error:x.s.chats.send(chat['id'],{'retry':True,'request_id':run_id,'operation_id':new_id()})
    assert error.value.code=='agent_resume_unavailable' and not x.calls
