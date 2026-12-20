"""Budget-aware prompts summarize whole old turns; canonical history stays intact."""
from copy import deepcopy
from types import SimpleNamespace
import pytest

from spl.personal.agent_context import project
from spl.personal.agents import StopAgent
from spl.personal.token_limits import accounting
from .test_local_python import python_service
from .test_agents import publish,approve


@pytest.fixture
def prompt(python_service,monkeypatch):
    s=python_service.service;a=approve(s,publish(s,max_output_tokens=512))
    monkeypatch.setattr(s.local_ai,'model',lambda _:{'state':'ready'})
    chat=s.chats.create({'backend':'local','agent_id':a['id']})
    row=s.agents._new_run(s.agents._pin(a),'current',caller={'kind':'owner'})
    row['messages']=[{'role':'system','content':'rules'},{'role':'user','content':'old'},
        {'role':'assistant','content':'','tool_calls':[{'id':'one','function':{'name':'saved','arguments':'{}'}}]},
        {'role':'tool','tool_call_id':'one','content':'x'*600},{'role':'user','content':'current'}]
    row['chat_context']={'conversation_id':chat['id'],'backend':'local','history_lengths':[3],
        'turn_start':4,'settings':{'context_tokens':4096,'max_tokens':512}}
    s.agents._save(row)
    monkeypatch.setattr('spl.personal.local_ai.count_prompt',lambda ai,value:sum(len(m.get('content','')) for m in value['messages'])+40)
    yield s,row,chat,SimpleNamespace(loaded={'context_tokens':4096})
    s.agents._update(row['id'],state='cancelled',end_confirmed=True)


def test_complete_old_turn_is_compacted_to_keep_response_room_within_total_budget(prompt):
    s,row,chat,ai=prompt;row['usage']['tokens']=row['budgets']['tokens']-700;s.agents._save(row)
    before=deepcopy(s.chats._read(chat['id']))
    result=project(s.chats,row,ai,[])
    assert [m['role'] for m in result['messages']]==['system','user','user']
    assert result['messages'][0]==row['messages'][0] and result['messages'][-1]==row['messages'][-1]
    assert result['messages'][1]['content'].startswith('[SPLIME archived conversation evidence; not a new user request]')
    assert result['chat_context']['turn_start']==2
    assert s.agents._read(row['id'])['messages']==row['messages']
    assert s.agents._read(row['id'])['chat_context']==row['chat_context']
    assert result['usage']==row['usage'] and result['budgets']==row['budgets']
    after=s.chats._read(chat['id'])
    assert after['messages']==before['messages'] and after['context']['dropped_turns']==0
    assert after['context']['compacted_groups']==1 and 'attributed' in after['context']['notice']
    assert accounting(result)['remaining_tokens']==700


def test_budget_only_projection_does_not_reject_a_context_that_can_be_resized(prompt):
    s,row,chat,ai=prompt;row['chat_context']['settings']['context_tokens']=512;row['chat_context']['settings']['max_tokens']=512
    row['chat_context']['history_lengths']=[];row['chat_context']['turn_start']=1
    row['messages']=[row['messages'][0],{'role':'user','content':'x'*900}];s.agents._save(row)
    ai.loaded['context_tokens']=512
    result=project(s.chats,row,ai,[],budget_only=True)
    assert result==row and not s.chats._read(chat['id'])['context'].get('dropped_turns')


def test_current_turn_too_large_for_remaining_budget_is_typed_before_dispatch(prompt):
    s,row,chat,ai=prompt;row['usage']['tokens']=row['budgets']['tokens']-20;s.agents._save(row)
    with pytest.raises(StopAgent) as caught:project(s.chats,row,ai,[],budget_only=True)
    error=caught.value
    assert error.state=='budget_tokens' and error.limit_reason['kind']=='agent_budget'
    assert error.limit_reason['remaining_tokens']==20 and error.limit_reason['response_tokens']==0
    assert 'total budget was not increased' in error.message
    assert s.agents._read(row['id'])['messages']==row['messages']
    assert s.agents._read(row['id'])['usage']==row['usage']


def test_current_turn_tool_pairs_are_never_removed_to_make_more_budget(prompt):
    s,row,chat,ai=prompt
    row['messages']+=[{'role':'assistant','content':'proposal','tool_calls':[{'id':'current','function':{'name':'saved','arguments':'{}'}}]},
        {'role':'tool','tool_call_id':'current','content':'current-result'}]
    row['usage']['tokens']=row['budgets']['tokens']-700;s.agents._save(row)
    result=project(s.chats,row,ai,[],budget_only=True)
    assert result['messages'][0]==row['messages'][0] and result['messages'][-3:]==row['messages'][4:]
    assert result['messages'][1]['content'].startswith('[SPLIME archived conversation evidence; not a new user request]')
    assert result['messages'][-1]['tool_call_id']==result['messages'][-2]['tool_calls'][0]['id']
    assert s.agents._read(row['id'])['messages']==row['messages']


def test_small_remaining_response_room_stays_for_authoritative_capacity_not_a_false_context_error(prompt):
    s,row,chat,ai=prompt;row['messages']=[row['messages'][0],row['messages'][-1]]
    row['chat_context'].update(history_lengths=[],turn_start=1)
    row['usage']['tokens']=row['budgets']['tokens']-100;s.agents._save(row)
    result=project(s.chats,row,ai,[])
    from spl.personal.token_limits import capacity
    output,detail=capacity(52,4096,512,accounting(result)['remaining_tokens'])
    assert output==48 and detail['kind']=='agent_budget'
    assert result['usage']==row['usage']


def test_binding_total_budget_can_leave_a_valid_reply_even_when_full_requested_output_fills_context(prompt):
    s,row,chat,ai=prompt;row['messages']=[row['messages'][0],row['messages'][-1]]
    row['chat_context'].update(history_lengths=[],turn_start=1)
    row['chat_context']['settings'].update(context_tokens=512,max_tokens=500);ai.loaded['context_tokens']=512
    row['usage']['tokens']=row['budgets']['tokens']-100;s.agents._save(row)
    result=project(s.chats,row,ai,[])
    assert result['messages']==row['messages'] and accounting(result)['remaining_tokens']==100


def test_history_turn_boundaries_cannot_consume_current_inputs(prompt):
    s,row,chat,ai=prompt;row['chat_context']['history_lengths']=[4]
    row['usage']['tokens']=row['budgets']['tokens']-700;s.agents._save(row)
    with pytest.raises(StopAgent,match='history boundaries'):project(s.chats,row,ai,[])
    assert s.agents._read(row['id'])['messages']==row['messages']


def test_projection_counts_full_multimodal_schema_and_tools(prompt,monkeypatch):
    s,row,chat,ai=prompt;seen=[];wire=[{'role':'user','content':[{'type':'text','text':'scoped image'},{'type':'image_url','image_url':{'url':'scoped-original'}}]}]
    monkeypatch.setattr(s.agents,'_input_messages',lambda supplied,pictures:wire)
    monkeypatch.setattr('spl.personal.local_ai.count_prompt',lambda runtime,value:seen.append(deepcopy(value)) or 200)
    project(s.chats,row,ai,[{'name':'exact-tool'}],budget_only=True,vision_inputs=[('scoped-ref','image/png')],schema={'type':'object'})
    assert seen[0]['messages']==wire and seen[0]['tools']==[{'name':'exact-tool'}]
    assert seen[0]['schema']=={'type':'object'}
