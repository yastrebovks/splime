from uuid import uuid4
import pytest
from .test_local_python import python_service as python_service
from .test_agents import publish,approve
from spl.personal.local_python.service import PythonFailure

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

def test_history_trim_never_separates_a_tool_call_from_its_result(python_service,monkeypatch):
    from spl.personal import local_ai
    from copy import deepcopy
    s=python_service.service;a=approve(s,publish(s))
    monkeypatch.setattr(s.local_ai,'model',lambda _: {'state':'ready'})
    c=s.chats.create({'backend':'local','model':'qwen3.5-4b','agent_id':a['id']})
    run=s.agents._new_run(s.agents._pin(a),'new',caller={'kind':'owner'})
    run['messages']=[{'role':'system','content':'rules'},{'role':'user','content':'old'},
        {'role':'assistant','content':'','tool_calls':[{'id':'one','type':'function','function':{'name':'add','arguments':'{}'}}]},
        {'role':'tool','tool_call_id':'one','content':'x'*500},{'role':'user','content':'new'}]
    run['chat_context']={'conversation_id':c['id'],'backend':'local','history_lengths':[3],'turn_start':4,'settings':{'context_tokens':512,'max_tokens':32}}
    s.agents._save(run)
    monkeypatch.setattr(local_ai,'count_prompt',lambda ai,v:len(__import__('json').dumps(v['messages'])))
    trimmed=s.chats.trim_agent(run,type('AI',(),{'loaded':{'context_tokens':512}})(),[])
    assert [m['role'] for m in trimmed['messages']]==['system','user']
    assert trimmed['chat_context']['turn_start']==1 and s.chats.get(c['id'])['context']['dropped_turns']==1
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
