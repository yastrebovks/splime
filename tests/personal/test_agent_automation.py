"""Finite automation stays in the existing owners and requires exact review."""
from copy import deepcopy
from datetime import datetime, UTC, timedelta
import json

import pytest

from spl.personal.agent_automation import AgentAutomation
from spl.personal.agent_process import AgentProcesses
from spl.personal.home_actions import home
from spl.personal.local_python.service import PythonFailure
from spl.personal.validation import new_id
from .test_local_python import python_service
from .test_process_graph import function, graph, step, saved, finish
from .test_agents import publish, approve, definition
from .test_sources import file_source,ref


def calendar(now,minutes=1):
    future=now+timedelta(minutes=minutes)
    return {'kind':'daily','start_date':future.date().isoformat(),'local_time':future.strftime('%H:%M'),'timezone':'UTC','end':{'kind':'count','max_occurrences':3}}


def setup_schedule(p):
    s=p.service;f=function(p);item=saved(s,graph([step('square',f,3)]),'Scheduled calculation')
    now=[datetime.now(UTC).replace(hour=10,minute=0,second=0,microsecond=0)]
    s.scheduler.clock=lambda:now[0]
    assert s.scheduler.acquire()
    body={'operation_id':new_id(),'kind':'process','entity':item['id'],'process_version':1,'inputs':{},'timeout':30,'calendar':calendar(now[0]),'expires_at':(now[0]+timedelta(days=3)).isoformat(),'consent':True}
    return s,f,item,now,body


def grant(s,*,item=None,f=None,**changes):
    return {'version':1,'approval':'auto','auto_confirmed':True,'allow_create':True,'allow_run':True,
            'allow_automation':True,'allow_agent_drafts':True,'functions':[f['id']] if f else [],'agents':[],
            'processes':[{'id':item['id'],'version':1}] if item else [],'sources':[],'models':[],**changes}


def seed(s,monkeypatch,config,call):
    a=approve(s,publish(s,manage_splime=config));r=s.agents._new_run(s.agents._pin(a),'Neutral explicit proposal test.',caller={'kind':'owner'})
    r.update(state='running',phase='tools',calls=[call],tool_index=0);s.agents._save(r)
    monkeypatch.setattr(s.agents,'_launch',lambda _:None)
    return a,r,AgentAutomation(AgentProcesses(s.agents))


def accept(s,run):
    before=s.agents.status(run['id']);pending=before['pending']
    return s.agents.decision(run['id'],{'operation_id':new_id(),'expected_revision':before['revision'],'pending_id':pending['id'],'pending_digest':pending['digest'],'decision':'approve'})


def test_snapshot_home_and_schedule_save_edit_disable_never_execute(python_service):
    s,f,item,now,body=setup_schedule(python_service)
    context={'agent_run_id':new_id(),'root_run_id':new_id(),'budgets':{'seconds':12,'tokens':500,'calls':2},'depth_remaining':1,'fanout_remaining':1}
    snap=s.processes.snapshot(item['id'],{'version':1,'inputs':{}},agent_context=context)
    assert snap['agent_context']==context and snap['config']['budgets']==context['budgets']
    h=home(s);command={'operation_id':new_id(),'action':'pin_process','expected_revision':h['revision'],'process_id':item['id'],'version':1}
    pinned=home(s,command);assert home(s,command)==pinned
    assert pinned['items'][-1]['version']==1 and pinned['items'][-1]['preset_kind']=='process'
    schedule=s.native_schedules.save(body);assert s.native_schedules.save(body)==schedule
    edit={'operation_id':new_id(),'revision':1,'action':'edit','calendar':calendar(now[0],2),'consent':True}
    edited=s.native_schedules.change(schedule['id'],edit);assert s.native_schedules.change(schedule['id'],edit)==edited
    assert edited['snapshot']==schedule['snapshot'] and edited['expires_at']==schedule['expires_at']
    s.native_schedules.change(schedule['id'],{'revision':2,'action':'pause'})
    now[0]+=timedelta(minutes=3);s.native_schedules.tick()
    assert not python_service.list('tasks') and not s.studio.history()
    s.native_schedules.change(schedule['id'],{'revision':3,'action':'revoke'})
    with pytest.raises(PythonFailure) as error:s.native_schedules.change(schedule['id'],{'revision':4,'action':'resume'})
    assert error.value.code=='revoked'


def test_due_occurrence_uses_exact_saved_process_and_real_existing_tasks(python_service):
    s,f,item,now,body=setup_schedule(python_service);schedule=s.native_schedules.save(body)
    changed=deepcopy(item['graph']['steps'][0]);changed['bindings']['n']={'value':9}
    draft=s.processes.command(item['id'],{'operation_id':new_id(),'expected_revision':1,'changes':[{'op':'replace_step','id':'square','step':changed}]})
    s.processes.save(item['id'],{'operation_id':new_id(),'expected_revision':draft['draft_revision']})
    assert home(s,{'action':'pin_process','expected_revision':home(s)['revision'],'process_id':item['id'],'version':1})['items'][-1]['version']==1
    now[0]+=timedelta(minutes=1);s.native_schedules.tick();s.native_schedules.tick()
    occurrence=s.native_schedules.list()[0]['occurrences'][0];run=finish(s,occurrence['run_id']);s.native_schedules.tick()
    assert run['state']=='succeeded' and run['snapshot']['process_version']==1
    assert s.processes.results(run['id'])['outputs']['answer']['value']==9
    assert len(python_service.list('tasks'))==1 and len(s.studio.history())==1
    assert s.native_schedules.list()[0]['occurrences'][0]['end_confirmed']


def test_revoked_function_refuses_future_occurrence_before_dispatch(python_service):
    s,f,item,now,body=setup_schedule(python_service);s.native_schedules.save(body)
    python_service.revoke(f['id'],{'operation_id':new_id(),'source_digest':f['source_digest']})
    now[0]+=timedelta(minutes=1);s.native_schedules.tick();occ=s.native_schedules.list()[0]['occurrences'][0]
    assert occ['state']=='refused' and occ['end_confirmed'] and occ['run_id'] is None
    assert not python_service.list('tasks') and not s.studio.history()


def test_cancel_exact_occurrence_is_durable_and_never_infers_end(python_service,monkeypatch):
    s,f,item,now,body=setup_schedule(python_service);schedule=s.native_schedules.save(body)
    runid=new_id();foreign=new_id();calls=[]
    monkeypatch.setattr(s.studio,'start',lambda *args,**kw:{'id':runid,'state':'running'})
    monkeypatch.setattr(s.studio,'run',lambda rid:{'id':rid,'state':'cancelling','end_confirmed':False})
    monkeypatch.setattr(s.studio,'cancel',lambda rid:calls.append(rid) or {'id':rid,'state':'cancelling','end_confirmed':False})
    now[0]+=timedelta(minutes=1);s.native_schedules.tick()
    command={'operation_id':new_id(),'revision':1,'action':'cancel'}
    cancelled=s.native_schedules.change(schedule['id'],command)
    assert s.native_schedules.change(schedule['id'],command)==cancelled
    assert cancelled['occurrences'][0]['cancel_requested'] and not cancelled['occurrences'][0]['end_confirmed']
    s.native_schedules.tick();assert calls==[runid] and foreign not in calls
    assert not s.native_schedules.list()[0]['occurrences'][0]['end_confirmed']
    # Simulate a restart after the cancellation intent commit but before its
    # controller receipt. Only that unfinished exact cancellation is replayed.
    with s.store.transaction() as c:
        pending=s.native_schedules._read(c,'native-schedule/'+schedule['id']);pending['occurrences'][0].pop('cancel_sent')
        s.native_schedules._write(c,'native-schedule/'+schedule['id'],pending)
    s.native_schedules.next_check=0.;s.native_schedules.tick();s.native_schedules.tick()
    assert calls==[runid,runid] and not s.native_schedules.list()[0]['occurrences'][0]['end_confirmed']


def test_automation_auto_still_waits_for_owner_pin_intent_and_lost_ack_is_one_change(python_service,monkeypatch):
    s,f,item,now,body=setup_schedule(python_service);h=home(s)
    call={'id':'pin-one','name':'spl_pin_home','arguments':{'process_id':item['id'],'version':1,'expected_revision':h['revision'],'action':'pin'}}
    _,r,helper=seed(s,monkeypatch,grant(s,item=item,f=f),call)
    assert helper.execute(r['id'],call) is None and home(s)['revision']==h['revision']
    waiting=s.agents.status(r['id']);assert waiting['state']=='waiting_for_answer' and waiting['pending']['review']['summary']
    accept(s,r);result=helper.execute(r['id'],call);pinned=home(s)
    assert not result['is_error'] and pinned['revision']==h['revision']+1
    replay=helper.execute(r['id'],call)
    assert json.loads(replay['content'])==json.loads(result['content']) and home(s)==pinned
    assert not python_service.list('tasks') and not s.studio.history()


def test_new_agent_is_only_an_unapproved_ordinary_draft_and_self_edit_refused(python_service,monkeypatch):
    s=python_service.service;call={'id':'new-agent','name':'spl_propose_agent','arguments':{'agent_id':None,'expected_definition_digest':None,'definition':definition(name='Neutral draft')}}
    a,r,helper=seed(s,monkeypatch,grant(s),call)
    assert helper.execute(r['id'],call) is None
    assert len(s.agents.list())==1
    accept(s,r);view=helper.execute(r['id'],call);draft=json.loads(view['content']);saved_agent=s.agents.get(draft['id'])
    assert saved_agent['state']=='draft' and draft['approval_required'] and not draft['executed']
    assert s.agents.get(a['id'])['state']=='approved' and not s.agents._read(r['id'])['active']
    # The runtime's selected grant cannot legitimately include its future self;
    # a controlled config view exercises the deeper family fence as well.
    monkeypatch.setattr(helper.manager,'right',lambda run:{**grant(s),'agents':[a['id']]})
    self_call={'id':'self-edit','name':'spl_propose_agent','arguments':{'agent_id':a['id'],'expected_definition_digest':a['definition_digest'],'definition':definition(name='Would change active Agent')}}
    with pytest.raises(PythonFailure) as error:helper.execute(r['id'],self_call)
    assert error.value.code=='agent_self_edit_denied' and s.agents.get(a['id'])['definition']['name']==a['name']


def test_schedule_tool_review_binds_future_calendar_sources_and_no_immediate_run(python_service,monkeypatch):
    s,f,item,now,body=setup_schedule(python_service)
    call={'id':'schedule-one','name':'spl_schedule_create','arguments':{'process_id':item['id'],'version':1,'inputs':{},'timeout':30,'calendar':body['calendar'],'expires_at':body['expires_at']}}
    _,r,helper=seed(s,monkeypatch,grant(s,item=item,f=f),call)
    assert helper.execute(r['id'],call) is None and not s.native_schedules.list()
    review=s.agents.status(r['id'])['pending']['review'];assert review['preview'][0]['timezone']=='UTC' and review['target']['version']==1
    accept(s,r);view=helper.execute(r['id'],call);assert not view['is_error'] and len(s.native_schedules.list())==1
    helper.execute(r['id'],call);assert len(s.native_schedules.list())==1
    assert not python_service.list('tasks') and not s.studio.history()


def test_schedule_tool_rejects_temporary_media_and_missing_execution_right(python_service,monkeypatch):
    s,f,item,now,body=setup_schedule(python_service)
    call={'id':'schedule-denied','name':'spl_schedule_create','arguments':{'process_id':item['id'],'version':1,'inputs':{},'timeout':30,'calendar':body['calendar'],'expires_at':body['expires_at']}}
    _,r,helper=seed(s,monkeypatch,grant(s,item=item,f=f,allow_run=False),call)
    with pytest.raises(PythonFailure) as error:helper.execute(r['id'],call)
    assert error.value.code=='management_scope_denied'
    with pytest.raises(PythonFailure) as error:helper._source_inputs(r,grant(s),{'document':'media:'+('a'*64)+'.'+new_id()})
    assert error.value.code=='schedule_durable_source_required'
    assert not s.native_schedules.list() and not python_service.list('tasks')


def test_stale_agent_proposal_preserves_other_draft(python_service,monkeypatch):
    s=python_service.service;target=approve(s,publish(s,name='Other saved Agent'))
    call={'id':'change-agent','name':'spl_propose_agent','arguments':{'agent_id':target['id'],'expected_definition_digest':target['definition_digest'],'definition':definition(name='Proposed update')}}
    _,r,helper=seed(s,monkeypatch,grant(s,agents=[target['id']]),call)
    assert helper.execute(r['id'],call) is None
    manual=s.agents.publish({'operation_id':new_id(),'agent_id':target['id'],'definition':definition(name='Manual update')})
    accept(s,r)
    with pytest.raises(PythonFailure) as error:helper.execute(r['id'],call)
    assert error.value.code=='agent_draft_conflict' and s.agents.get(manual['id'])['name']=='Manual update'
    assert len(s.agents.versions(target['id']))==2


def test_durable_source_revocation_refuses_start_despite_schedule_grant(python_service):
    s,f,item,now,body=setup_schedule(python_service)
    selected=file_source(s.sources,b'neutral source','selected.txt')
    from .test_local_python import source
    reader=python_service.save(source(source='def public(document: str) -> int:\n    return len(document)\n',side_effects=False))
    reader=python_service.approve(reader['id'],{'operation_id':new_id(),'source_digest':reader['source_digest']})
    process=saved(s,graph([{'id':'document','kind':'function','entity':reader['id'],'bindings':{'document':{'field':'document'}}}],fields=[{'id':'document','label':'Document','type':'file','required':True}]))
    body.update(entity=process['id'],inputs={'document':ref(selected)})
    schedule=s.native_schedules.save(body)
    assert schedule['snapshot']['source_inputs']['document']==ref(selected)
    assert schedule['media_snapshot']['inputs']['document']!=selected['artifact']['media_ref']
    # Revoke the exact source-owner grant in this isolated fixture. The
    # schedule's retained transport grant cannot revive that source authority.
    with s.store.transaction() as c:c.execute('UPDATE media_refs SET scope_id=? WHERE ref=?',(new_id(),selected['artifact']['media_ref']))
    now[0]+=timedelta(minutes=1);s.native_schedules.tick()
    occurrence=s.native_schedules.list()[0]['occurrences'][0]
    assert occurrence['state']=='refused' and occurrence['run_id'] is None and occurrence['end_confirmed']
    assert not python_service.list('tasks') and not s.studio.history()


def test_one_call_approval_cannot_become_recurring_process_authority(python_service,monkeypatch):
    s,f,item,now,body=setup_schedule(python_service);original=python_service.functions.get
    def one_call(entity,*args,**kwargs):
        value=original(entity,*args,**kwargs)
        if entity==f['id']:value={**value,'code_placement':{'one_call':new_id()}}
        return value
    monkeypatch.setattr(python_service.functions,'get',one_call)
    with pytest.raises(PythonFailure) as error:s.native_schedules.save(body)
    assert error.value.code=='approval_required' and not s.native_schedules.list()
    assert not python_service.list('tasks')


def test_actual_agent_tools_deny_keeps_draft_and_does_not_bypass_on_repeat(python_service,monkeypatch):
    s,f,item,now,body=setup_schedule(python_service);h=home(s)
    call={'id':'pin-denied','name':'spl_pin_home','arguments':{'process_id':item['id'],'version':1,'expected_revision':h['revision'],'action':'pin'}}
    _,r,helper=seed(s,monkeypatch,grant(s,item=item,f=f),call)
    s.agents._tools(r['id']);before=s.agents.status(r['id']);pending=before['pending']
    assert before['state']=='waiting_for_answer' and before['usage']['tool_calls']==1
    s.agents.decision(r['id'],{'operation_id':new_id(),'expected_revision':before['revision'],'pending_id':pending['id'],'pending_digest':pending['digest'],'decision':'deny'})
    assert home(s)==h and 'owner_denied' in s.agents._read(r['id'])['messages'][-1]['content']
    current=s.agents._read(r['id']);current.update(state='running',calls=[{**call,'id':'pin-again'}],tool_index=0);s.agents._save(current)
    s.agents._tools(r['id']);after=s.agents._read(r['id'])
    assert 'owner_already_denied' in after['messages'][-1]['content'] and home(s)==h
    assert not s.studio.history() and not python_service.list('tasks')


def test_home_explicit_version_change_and_remove_conflict_never_run(python_service):
    s,f,item,now,body=setup_schedule(python_service)
    pinned=home(s,{'action':'pin_process','expected_revision':home(s)['revision'],'process_id':item['id'],'version':1})
    newer=s.processes.save(item['id'],{'operation_id':new_id(),'expected_revision':1})
    assert home(s)['items'][-1]['version']==1
    with pytest.raises(PythonFailure) as error:home(s,{'action':'unpin_process','expected_revision':pinned['revision'],'process_id':item['id'],'version':2})
    assert error.value.code=='home_process_version_conflict'
    updated=home(s,{'action':'pin_process','expected_revision':pinned['revision'],'process_id':item['id'],'version':2})
    assert updated['revision']==pinned['revision']+1 and updated['items'][-1]['version']==2
    assert not s.studio.history() and not python_service.list('tasks')


def test_schedule_rejects_temporary_media_inside_saved_graph(python_service):
    s,f,item,now,body=setup_schedule(python_service)
    from .test_local_python import source
    selected=file_source(s.sources,b'neutral data','document.txt')
    reader=python_service.save(source(source='def public(document: str) -> int:\n    return len(document)\n',side_effects=False))
    reader=python_service.approve(reader['id'],{'operation_id':new_id(),'source_digest':reader['source_digest']})
    temporary=saved(s,graph([{'id':'document','kind':'function','entity':reader['id'],'bindings':{'document':{'value':selected['artifact']['media_ref']}}}]))
    body['entity']=temporary['id']
    with pytest.raises(PythonFailure) as error:s.native_schedules.save(body)
    assert error.value.code=='schedule_durable_source_required' and not s.native_schedules.list()
