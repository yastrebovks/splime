"""Durable owner transcript, independently of output quality or actual inference."""
from copy import deepcopy

import pytest

from .test_local_python import python_service
from .test_token_limits import run, runtime
from spl.personal.local_python.service import PythonFailure
from spl.personal.validation import new_id


def test_full_model_text_reasoning_and_answer_events_are_saved(python_service,monkeypatch):
    s,r=run(python_service)
    text='## Full response\n'+('word '*4000)+'LAST MODEL BYTE'
    reasoning='reason '*2000+'LAST REASONING BYTE'
    runtime(monkeypatch,s,answer={'text':text,'reasoning':reasoning})
    s.agents._loop(r['id'])
    saved=s.agents._read(r['id'])
    model=next(event for event in saved['trace'] if event['type']=='model')
    assert model['text']==text and model['reasoning']==reasoning
    assert next(event for event in saved['trace'] if event['type']=='answer')['text']==text
    assert saved['model_responses'][0]['text']==text
    assert saved['model_responses'][0]['request_end_confirmed'] is True
    assert s.agents.status(r['id'])['model_responses'][0]['reasoning']==reasoning


def test_trace_budget_stop_retains_the_already_returned_full_response(python_service,monkeypatch):
    s,r=run(python_service)
    text='Complete accepted body '+('word '*3000)+'LAST SAVED BYTE'
    runtime(monkeypatch,s,answer={'text':text})
    original=__import__('spl.personal.agents',fromlist=['workload_limits']).workload_limits
    monkeypatch.setattr('spl.personal.agents.workload_limits',lambda service:{**original(service),'trace_bytes':512})
    s.agents._loop(r['id'])
    saved=s.agents._read(r['id'])
    assert saved['state']=='failed' and saved['end_confirmed']
    assert saved['model_responses'][0]['text']==text
    assert saved['usage']['tool_calls']==0 and saved['trace'][-1]['type']=='stop'
    assert 'Trace limit' in saved['error']


def test_legacy_exact_generation_hydration_is_full_read_only_and_outside_agent_lock(python_service,monkeypatch):
    s,r=run(python_service);identity=new_id();text='legacy '*2000+'LAST HISTORIC BYTE'
    r.update(state='failed',end_confirmed=True,answer='Service error',error='Service error',trace=[{'seq':1,'type':'model','model_step':1,'generation_id':identity,'state':'failed','text':text[:8192]}])
    s.agents._save(r);before=s.agents._read(r['id']);calls=[]
    def generation(key):
        assert not s.agents.lock._is_owned()
        calls.append(key)
        return {'id':identity,'state':'failed','text':text,'reasoning':'complete reasoning','request_end_confirmed':True}
    monkeypatch.setattr(s.local_ai,'generation',generation)
    monkeypatch.setattr(s.agents,'_save',lambda *a,**kw:pytest.fail('Owner history hydration must not write.'))
    value=s.agents.status(r['id'])
    assert value['model_responses'][0]['text']==text
    assert value['model_responses'][0]['request_end_confirmed'] is True
    assert calls==[identity]
    assert s.agents._read(r['id'])==before


def test_missing_historic_generation_is_reported_without_guessing_or_replay(python_service,monkeypatch):
    s,r=run(python_service);identity=new_id()
    r.update(state='failed',end_confirmed=True,trace=[{'seq':1,'type':'model','generation_id':identity,'state':'failed','text':'x'*8192}])
    s.agents._save(r)
    def absent(key):raise PythonFailure('missing_entity',404,'Generation not found.')
    monkeypatch.setattr(s.local_ai,'generation',absent)
    monkeypatch.setattr(s.agents,'_launch',lambda *a:pytest.fail('Reading output cannot replay work.'))
    value=s.agents.status(r['id'])['model_responses'][0]
    assert value['text']=='x'*8192 and value['legacy_output_may_be_truncated']
    assert value['request_end_confirmed'] is False


@pytest.mark.parametrize('mismatch',['id','profile_id'])
def test_legacy_hydration_never_adopts_another_generation_or_profile(python_service,monkeypatch,mismatch):
    s,r=run(python_service);identity=new_id()
    r.update(state='failed',end_confirmed=True,trace=[{'seq':1,'type':'model','generation_id':identity,'state':'failed','text':'OWNER PREVIEW'}])
    s.agents._save(r)
    other={'id':identity,'profile_id':r['model_profile'],'text':'OTHER PRIVATE OUTPUT','state':'succeeded','request_end_confirmed':True}
    other[mismatch]=new_id()
    monkeypatch.setattr(s.local_ai,'generation',lambda key:other)
    value=s.agents.status(r['id'])['model_responses'][0]
    assert value['text']=='OWNER PREVIEW' and value['source']=='trace'


@pytest.mark.parametrize('confirmed',[False,True])
def test_cancel_and_unknown_end_keep_the_latest_partial_generation(python_service,monkeypatch,confirmed):
    s,r=run(python_service);identity=new_id();text='partial '*2000+'LAST PARTIAL BYTE'
    r.update(state='cancelling',active={'kind':'model','id':identity});s.agents._save(r)
    monkeypatch.setattr(s.local_ai,'cancel',lambda key:None)
    monkeypatch.setattr(s.local_ai,'generation',lambda key:{'id':identity,'state':'cancelled' if confirmed else 'unknown','text':text,'reasoning':'saved thought','request_end_confirmed':confirmed})
    assert s.agents._end_active(r['id']) is confirmed
    saved=s.agents._read(r['id'])['model_responses'][0]
    assert saved['text']==text and saved['reasoning']=='saved thought'
    assert saved['request_end_confirmed'] is confirmed


def test_terminal_stop_closes_unmatched_tool_receipts_without_fabricating_an_execution(python_service):
    from spl.personal.agent_responses import close_stopped_wire
    s,r=run(python_service)
    r['messages']+=[{'role':'assistant','content':'Saved plan','tool_calls':[{'id':'already','type':'function','function':{'name':'one','arguments':'{}'}},{'id':'missing','type':'function','function':{'name':'two','arguments':'{}'}}]},
                    {'role':'tool','tool_call_id':'already','content':'EXACT ACCEPTED RESULT'}]
    s.agents._save(r);before=deepcopy(r['messages'])
    close_stopped_wire(s.agents,r['id'],'Stopped without a returned receipt.',end_confirmed=False)
    wire=s.agents._read(r['id'])['messages']
    assert wire[:len(before)]==before
    assert wire[-1]['role']=='tool' and wire[-1]['tool_call_id']=='missing'
    assert 'unconfirmed' in wire[-1]['content'] and 'automatic_replay' in wire[-1]['content']
    assert 'EXACT ACCEPTED RESULT'==wire[-2]['content']
    close_stopped_wire(s.agents,r['id'],'Other stop text',end_confirmed=True)
    assert s.agents._read(r['id'])['messages']==wire


def test_wire_closure_keeps_repeated_call_ids_in_separate_turns_and_owner_data_unchanged():
    from spl.personal.agent_responses import closed_wire
    call=lambda:{'role':'assistant','content':'Plan','tool_calls':[{'id':'call_0','type':'function','function':{'name':'tool','arguments':'{}'}}]}
    wire=[call(),{'role':'tool','tool_call_id':'call_0','content':'FIRST EXACT RESULT'},{'role':'user','content':'New owner request'},call()]
    before=deepcopy(wire);out=closed_wire(wire,'Previous request stopped.',end_confirmed=True)
    assert wire==before and out[:4]==wire and len(out)==5
    assert out[-1]['tool_call_id']=='call_0' and 'not_recorded' in out[-1]['content']
    assert 'FIRST EXACT RESULT'==out[1]['content']


def test_chat_projection_keeps_all_steps_without_replacing_final_content(python_service,monkeypatch):
    from spl.personal.agent_responses import remember
    from .test_agents import publish,approve
    s=python_service.service;a=approve(s,publish(s));monkeypatch.setattr(s.local_ai,'model',lambda _: {'state':'ready'})
    monkeypatch.setattr(s.agents,'_launch',lambda _:None)
    chat=s.chats.create({'backend':'local','model':'qwen3.5-4b','agent_id':a['id']})
    chat=s.chats.send(chat['id'],{'text':'Perform a bounded operation.'});identity=chat['active'];first,second=new_id(),new_id()
    g1={'id':first,'state':'succeeded','text':'**First plan**','tool_calls':[{'id':'call','name':'tool','arguments':{}}],'request_end_confirmed':True}
    remember(s.agents,identity,g1);s.agents._event(identity,'model',generation_id=first,text=g1['text'],state='succeeded',request_end_confirmed=True)
    g2={'id':second,'state':'generating','text':'**Second partial**','reasoning':'Second thought','request_end_confirmed':False}
    remember(s.agents,identity,g2);s.agents._update(identity,state='running',active={'kind':'model','id':second})
    monkeypatch.setattr(s.local_ai,'generation',lambda key:deepcopy(g2))
    current=s.chats.get(chat['id'])['messages'][-1]
    assert current['content']=='' and [row['text'] for row in current['model_responses']]==[g1['text'],g2['text']]
    assert current['model_response_current_id']==second
    g2.update(state='failed',request_end_confirmed=True,error='Model request failed')
    remember(s.agents,identity,g2);s.agents._update(identity,state='failed',active=None,answer='Service stop',error='Service stop',end_confirmed=True)
    current=s.chats.get(chat['id'])['messages'][-1]
    assert current['content']=='' and current['error']=='Service stop'
    assert [row['text'] for row in current['model_responses']]==[g1['text'],g2['text']]
    assert current['model_response_current_id'] is None
    exported=s.chats.export(chat['id'])['content']
    assert g1['text'] in exported and g2['text'] in exported


def test_agent_details_show_every_model_response_before_optional_raw_trace():
    from .test_chat_ui2 import js
    js(r'''import assert from 'node:assert/strict';const {AgentScreen}=await import(ROOT_URI+'/agents.js');const {traceStep}=await import(ROOT_URI+'/agent-trace.js');
const s=new AgentScreen({},{});s.run={id:'r',name:'Saved Agent',state:'failed',end_confirmed:true,error:'Service stopped',answer:'Service stopped',usage:{},budgets:{},children:[],trace:[{type:'model',seq:1,generation_id:'one',text:'**First model response**'},{type:'stop',seq:3,message:'Service stopped'}],model_responses:[{generation_id:'one',seq:1,model_step:1,state:'succeeded',request_end_confirmed:true,text:'**First model response**',tool_calls:[{name:'calculate'}]},{generation_id:'two',seq:2,model_step:2,state:'failed',request_end_confirmed:true,text:'**Second partial response**'}]};
const html=s.runDetail(),visible=html.slice(0,html.indexOf('<details><summary>Trace and execution details'));
assert.match(visible,/<strong>First model response<\/strong>/);assert.match(visible,/<strong>Second partial response<\/strong>/);assert.match(visible,/chat-service-error/);assert.match(visible,/Service stopped/);assert.doesNotMatch(visible,/<h3>Answer<\/h3>/);
const bad=traceStep({type:'function_draft',seq:1,solution_id:'javascript:bad()',at:0},'r');assert.match(bad,/Function draft created · not executed/);assert.doesNotMatch(bad,/href="#function/);''')
