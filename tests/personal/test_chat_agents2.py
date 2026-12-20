from uuid import uuid4
import pytest
from .test_local_python import python_service as python_service
from .test_agents import publish,approve
from spl.personal.local_python.service import PythonFailure
from .test_task_media import uploaded,wav


@pytest.mark.parametrize('raw',[None,b'%PDF-1.7\n1 0 obj << /Type /Pages /Count 3 >> endobj\n'])
def test_agent_chat_receives_audio_or_pdf_before_first_inference(python_service,monkeypatch,raw):
    s=python_service.service;a=approve(s,publish(s))
    monkeypatch.setattr(s.local_ai,'model',lambda _: {'state':'ready'})
    c=s.chats.create({'backend':'local','model':'qwen3.5-4b','agent_id':a['id']})
    obj=uploaded(s.media,wav() if raw is None else raw,scope=('owner',s.store.owner_id));observed=[]
    def launch(entity):
        run=s.agents._read(entity);ref=run['media'][0]
        assert ref in run['messages'][-1]['content']
        assert run['media_metadata'][0]['media_type']==obj['media_type']
        assert run['media_metadata'][0]['bytes']==obj['bytes']
        assert set(run['media_metadata'][0])=={'media_ref','media_type','bytes','duration_s','pages','width','height'}
        with s.agents.transaction() as conn:assert s.media._resolve(conn,ref,('agent',entity))['sha256']==obj['sha256']
        assert run['pinned']['id']==a['id'] and run['pinned']['definition']['tools']==[]
        observed.append(entity)
    monkeypatch.setattr(s.agents,'_launch',launch)
    c=s.chats.send(c['id'],{'text':'Use an approved tool for this file.','attachments':[obj['media_ref']]})
    assert observed==[c['active']]
    s.agents._update(c['active'],state='cancelled',end_confirmed=True)


def test_agent_attachment_from_another_scope_never_creates_a_turn(python_service,monkeypatch):
    s=python_service.service;a=approve(s,publish(s));monkeypatch.setattr(s.local_ai,'model',lambda _: {'state':'ready'})
    c=s.chats.create({'backend':'local','model':'qwen3.5-4b','agent_id':a['id']})
    obj=uploaded(s.media,scope=('mcp','another-connection'))
    monkeypatch.setattr(s.agents,'_launch',lambda _:pytest.fail('Unapproved media reached inference'))
    with pytest.raises(PythonFailure) as caught:s.chats.send(c['id'],{'text':'Process this file','attachments':[obj['media_ref']]})
    assert caught.value.code=='media_scope_denied' and s.chats.get(c['id'])['messages']==[]


def test_remote_agent_attachments_require_permission_before_any_grant(python_service,monkeypatch):
    s=python_service.service;a=approve(s,publish(s));monkeypatch.setattr(s.local_ai,'model',lambda _: {'state':'ready'})
    c=s.chats.create({'backend':'local','model':'qwen3.5-4b','agent_id':a['id']})
    c.update(backend='remote',allow_remote_tools=False)
    monkeypatch.setattr(s.chats,'get',lambda _:c)
    monkeypatch.setattr(s.media,'bind',lambda *a,**kw:pytest.fail('Bound media before remote permission'))
    with pytest.raises(PythonFailure) as caught:s.chats.send(c['id'],{'text':'Process file','attachments':['media:'+'a'*64]})
    assert caught.value.code=='remote_tools_not_allowed' and c['messages']==[]

def test_chat_pins_an_approved_agent_and_reserves_one_turn(python_service,monkeypatch):
    s=python_service.service;a=approve(s,publish(s))
    monkeypatch.setattr(s.agents,'_launch',lambda _:None)
    monkeypatch.setattr(s.local_ai,'model',lambda _: {'state':'ready'})
    c=s.chats.create({'backend':'local','model':'qwen3.5-4b','agent_id':a['id']})
    assert c['agent_id']==a['id'] and c['agent_version']==a['version']
    c=s.chats.send(c['id'],{'text':'Remember PELICAN-42'})
    run=s.agents._read(c['active'])
    assert run['pinned']['id']==a['id'] and run['chat_context']['conversation_id']==c['id']
    assert run['messages'][-1]['content']=='Remember PELICAN-42'
    assert run['budgets']==a['definition']['budgets']
    s.agents.cancel(run['id']);s.agents._loop(run['id'])


def test_failed_summary_backoff_survives_a_new_chat_agent_turn_without_grants(python_service,monkeypatch):
    from copy import deepcopy
    s=python_service.service;a=approve(s,publish(s))
    monkeypatch.setattr(s.agents,'_launch',lambda _:None)
    monkeypatch.setattr(s.local_ai,'model',lambda _: {'state':'ready'})
    c=s.chats.create({'backend':'local','model':'qwen3.5-4b','agent_id':a['id']})
    c=s.chats.send(c['id'],{'text':'Start the analysis.'})
    attempt={'key':'failed-prefix','status':'fallback','binding':{'policy':3,'prefix_digest':'original-proof'}}
    s.agents._update(c['active'],state='succeeded',end_confirmed=True,context_semantic_attempt=deepcopy(attempt))
    ended=s.chats.get(c['id'])
    assert not ended['active'] and ended['agent_context_semantic_attempt']==attempt
    assert not ended.get('agent_context_semantic_memory')
    assert 'agent_context_semantic_attempt' not in next(row for row in s.chats.list() if row['id']==c['id'])
    next_turn=s.chats.send(c['id'],{'text':'Continue without inventing completed actions.'})
    run=s.agents._read(next_turn['active'])
    assert run['context_semantic_attempt']==attempt
    assert 'context_semantic_attempt' not in run['chat_context']
    assert 'context_semantic_attempt' not in s.agents.view(run)
    assert not run.get('media') and run['pinned']['definition']['tools']==[]
    s.agents._update(run['id'],state='cancelled',end_confirmed=True)

def test_history_trim_never_separates_a_tool_call_from_its_result(python_service,monkeypatch):
    from spl.personal import local_ai
    from copy import deepcopy
    s=python_service.service;a=approve(s,publish(s))
    monkeypatch.setattr(s.local_ai,'model',lambda _: {'state':'ready'})
    c=s.chats.create({'backend':'local','model':'qwen3.5-4b','agent_id':a['id']})
    run=s.agents._new_run(s.agents._pin(a),'new',caller={'kind':'owner'})
    run['messages']=[{'role':'system','content':'rules'},{'role':'user','content':'old'},
        {'role':'assistant','content':'','tool_calls':[{'id':'one','type':'function','function':{'name':'add','arguments':'{}'}}]},
        {'role':'tool','tool_call_id':'one','content':'x'*5000},{'role':'user','content':'new'}]
    run['chat_context']={'conversation_id':c['id'],'backend':'local','history_lengths':[3],'turn_start':4,'settings':{'context_tokens':2048,'max_tokens':32}}
    s.agents._save(run)
    monkeypatch.setattr(local_ai,'count_prompt',lambda ai,v:len(__import__('json').dumps(v['messages'])))
    trimmed=s.chats.trim_agent(run,type('AI',(),{'loaded':{'context_tokens':2048}})(),[])
    assert [m['role'] for m in trimmed['messages']]==['system','user','user']
    assert trimmed['messages'][0]==run['messages'][0] and trimmed['messages'][-1]==run['messages'][-1]
    assert trimmed['chat_context']['turn_start']==2
    assert not any(m.get('tool_calls') or m.get('role')=='tool' for m in trimmed['messages'])
    assert s.agents._read(run['id'])['messages']==run['messages']
    assert s.agents._read(run['id'])['chat_context']['turn_start']==4
    assert s.chats.get(c['id'])['context']['dropped_turns']==0
    assert s.chats.get(c['id'])['context']['compacted_groups']==1
    assert trimmed['context_memory']['evidence']['compressed_messages']==3
    s.agents._update(run['id'],state='cancelled',end_confirmed=True)

def test_new_agent_version_requires_explicit_switch_and_resets_approved_budget(python_service,monkeypatch):
    s=python_service.service;a=approve(s,publish(s))
    monkeypatch.setattr(s.local_ai,'model',lambda _: {'state':'ready'})
    c=s.chats.create({'backend':'local','model':'qwen3.5-4b','agent_id':a['id']})
    definition={**a['definition'],'instructions':'Use the new approved instructions.'}
    newer=s.agents.publish({'operation_id':str(uuid4()),'agent_id':a['id'],'definition':definition})
    newer=approve(s,newer)
    unchanged=s.chats.get(c['id'])
    assert unchanged['agent_id']==a['id'] and unchanged['agent_version']==a['version']
    assert unchanged['available_agent_version']=={'id':newer['id'],'version':newer['version']}
    smaller={**c['turn_budget'],'steps':1,'tool_calls':0}
    assert s.chats.update(c['id'],{'turn_budget':smaller})['turn_budget']==smaller
    with pytest.raises(PythonFailure) as exc:
        s.chats.update(c['id'],{'turn_budget':{**smaller,'tokens':a['definition']['budgets']['tokens']+1}})
    assert exc.value.code=='invalid_budget'
    switched=s.chats.update(c['id'],{'agent_id':newer['id']})
    assert switched['agent_id']==newer['id'] and switched['turn_budget']==newer['definition']['budgets']
