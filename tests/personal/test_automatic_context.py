"""Automatic sizing preserves approval ceilings and re-enters normal admission."""
from copy import deepcopy
from types import SimpleNamespace
import pytest
from spl.personal.context_fit import fit,agent_request,preflight,local_settings
from spl.personal.chat_settings import checked_settings,defaults
from spl.personal.local_python.service import PythonFailure
from .test_local_python import python_service
from .test_token_limits import run,runtime


def settings(**changes):
    return {**defaults({'context_tokens':65536},'local'),'context_tokens':4096,'max_tokens':1365,**changes}


def test_full_instructions_tools_and_response_get_room_without_guessing_file_size():
    before=settings();after=fit(before,65536,4889,output_ceiling=8192)
    assert after['context_tokens']==16384 and after['max_tokens']==8192
    assert before['context_tokens']==4096 and before['max_tokens']==1365


@pytest.mark.parametrize('limit',[512,4096,8192,32768])
def test_never_exceeds_model_or_approved_output_limit(limit):
    result=fit(settings(),limit,50000,output_ceiling=2048)
    assert result['context_tokens']==limit and result['max_tokens']<=min(2048,limit-1)


def test_manual_mode_is_exact_and_automatic_policy_is_not_a_sampling_parameter():
    before=settings(automatic_tokens=False)
    assert fit(before,65536,50000)==before
    from spl.personal.chat_settings import sampling,configuration
    assert 'automatic_tokens' not in sampling(before) and 'automatic_tokens' not in configuration(before)
    with pytest.raises(PythonFailure):checked_settings({'automatic_tokens':'yes'},{'context_tokens':65536},'local')
    assert defaults({'context_tokens':65536},'local')['automatic_tokens'] is True
    assert 'automatic_tokens' not in defaults({},'remote')


def test_agent_keeps_approved_response_ceiling_and_records_effective_request(monkeypatch):
    before=settings();saved={'model_profile':'p','pinned':{'definition':{'max_output_tokens':2048}},'messages':[{'role':'user','content':'keep'}],'chat_context':{'settings':before,'history_lengths':[1]},'budgets':{'tokens':32768}}
    events=[]
    def update(entity,**values):saved.update(deepcopy(values));return deepcopy(saved)
    owner=SimpleNamespace(_check=lambda _:deepcopy(saved),_input_messages=lambda run,images:run['messages'],_update=update,
        _event=lambda *a,**kw:events.append(kw),service=SimpleNamespace(chats=SimpleNamespace(_profile=lambda _:{'context_tokens':65536})))
    monkeypatch.setattr('spl.personal.local_ai.count_prompt',lambda ai,payload:4889)
    config,chosen=agent_request(owner,'run',object(),[{'name':'tool'}],None,[],{'context_tokens':4096,'run_on':'auto','gpu_layers':-1},before)
    assert config['context_tokens']==8192 and chosen['max_tokens']==2048
    assert saved['chat_context']['history_lengths']==[1] and saved['budgets']['tokens']==32768
    assert saved['messages']==[{'role':'user','content':'keep'}] and events[0]['input_tokens']==4889
    assert before['max_tokens']==1365


def test_standalone_agent_keeps_its_grown_context_across_steps_without_editing_approval(monkeypatch):
    saved={'model_profile':'p','pinned':{'definition':{'max_output_tokens':2048}},
        'requested_model_configuration':{'context_tokens':4096,'run_on':'cpu','gpu_layers':0},
        'messages':[{'role':'user','content':'Inspect the selected file.'}], 'budgets':{'tokens':32768}}
    original=deepcopy(saved['pinned'])
    def update(entity,**values):saved.update(deepcopy(values));return deepcopy(saved)
    owner=SimpleNamespace(_check=lambda _:deepcopy(saved),_input_messages=lambda r,images:r['messages'],_update=update,
        _event=lambda *a,**kw:None,service=SimpleNamespace(chats=SimpleNamespace(_profile=lambda _:{'context_tokens':65536})))
    before=local_settings(owner,saved)
    monkeypatch.setattr('spl.personal.local_ai.count_prompt',lambda ai,payload:12000)
    config,chosen=agent_request(owner,'run',object(),[],None,[],saved['requested_model_configuration'],before)
    assert chosen['context_tokens']==16384 and chosen['max_tokens']==2048
    assert local_settings(owner,saved)==chosen and saved['pinned']==original
    assert config['run_on']=='cpu' and config['gpu_layers']==0 and saved['budgets']['tokens']==32768
    selected=local_settings(owner,{**saved,'effective_model_settings':None,
        'pinned':{'definition':{**original['definition'],'model_settings':settings(automatic_tokens=False)}}})
    assert not selected['automatic_tokens'] and fit(selected,65536,50000)==selected


def test_agent_growth_passes_new_configuration_to_admission_before_any_inference(python_service,monkeypatch):
    s,r=run(python_service,max_output_tokens=8192)
    r['chat_context']={'settings':settings(),'backend':'local','conversation_id':'unchanged'}
    s.agents._save(r)
    ai,g,calls=runtime(monkeypatch,s,input_tokens=4889,context=4096)
    ai.loaded['configuration']={'context_tokens':4096,'run_on':'auto','gpu_layers':-1}
    seen=[]
    def load(value,**kw):
        assert not calls
        seen.append(deepcopy(value['configuration']))
        ai.loaded.update(configuration=deepcopy(value['configuration']),context_tokens=value['configuration']['context_tokens'])
    ai.load=load
    monkeypatch.setattr('spl.personal.local_ai.count_prompt',lambda *args:4889)
    monkeypatch.setattr(s.chats,'_profile',lambda _:{'context_tokens':65536})
    monkeypatch.setattr(s.chats,'trim_agent',lambda r,ai,tools:r)
    s.agents._model(r['id'])
    assert [v['context_tokens'] for v in seen]==[16384]
    assert len(calls)==1 and calls[0]['max_tokens']==8192
    assert s.agents._read(r['id'])['budgets']['tokens']==32768
    assert s.agents.status(r['id'])['state']=='succeeded'


def test_small_context_model_keeps_space_for_input_instead_of_reserving_every_token_for_output():
    chosen=fit(settings(),4096,100)
    assert chosen['max_tokens']+100<4096
    assert chosen['max_tokens']>1000 and chosen['context_tokens']==4096


def test_cold_json_and_unicode_planning_does_not_treat_every_byte_as_one_token():
    before=settings(context_tokens=16384,max_tokens=8192)
    saved={'model_profile':'p','pinned':{'definition':{'max_output_tokens':8192}},
        'messages':[{'role':'system','content':'rules'},{'role':'user','content':'Исследуй данные. '*100}],
        'chat_context':{'settings':before,'history_lengths':[]}}
    events=[]
    def update(entity,**values):saved.update(deepcopy(values));return deepcopy(saved)
    owner=SimpleNamespace(_check=lambda _:deepcopy(saved),_input_messages=lambda r,images:r['messages'],_update=update,
        _event=lambda *a,**kw:events.append(kw),service=SimpleNamespace(chats=SimpleNamespace(_profile=lambda _:{'context_tokens':262144})))
    tools=[{'name':'generic_operation','description':'A reusable schema description. '*500}]
    config,chosen=preflight(owner,'run',tools,[],{'context_tokens':16384,'run_on':'auto','gpu_layers':-1},before)
    assert config['context_tokens']==16384 and chosen['max_tokens']==8192
    assert saved['messages'][1]['content']=='Исследуй данные. '*100


def test_exact_native_count_can_grow_the_cold_estimate_before_dispatch(python_service,monkeypatch):
    from spl.personal.agents import DEFAULTS
    s,r=run(python_service,max_output_tokens=8192,budgets={**DEFAULTS,'tokens':131072})
    r['chat_context']={'settings':settings(),'backend':'local','conversation_id':'unchanged'};s.agents._save(r)
    ai,g,calls=runtime(monkeypatch,s,input_tokens=20000,context=4096);loads=[]
    def load(value,**kwargs):
        assert not calls
        loads.append(deepcopy(value['configuration']))
        ai.loaded.update(configuration=deepcopy(value['configuration']),context_tokens=value['configuration']['context_tokens'])
    ai.load=load
    monkeypatch.setattr('spl.personal.local_ai.count_prompt',lambda *args:20000)
    monkeypatch.setattr(s.chats,'_profile',lambda _:{'context_tokens':65536})
    monkeypatch.setattr(s.chats,'trim_agent',lambda row,ai,tools:row)
    s.agents._model(r['id'])
    assert [row['context_tokens'] for row in loads]==[16384,32768]
    assert len(calls)==1 and calls[0]['max_tokens']==8192
    assert s.agents._read(r['id'])['budgets']['tokens']==131072


from .test_stage2_b3_wire import native_wire
from .test_resource_queue_p2 import request,settled


def test_plain_chat_resize_reenters_load_before_any_inference_slot(native_wire,monkeypatch):
    ai,wire=native_wire
    initial={'context_tokens':ai.loaded['context_tokens'],'run_on':'auto','gpu_layers':-1}
    ai.loaded['configuration']=deepcopy(initial)
    prepared=[];loads=[]
    def load(value,**kwargs):
        assert not wire['requests'] and not ai.slots[0]['busy']
        loads.append(deepcopy(value['configuration']))
        ai.loaded.update(configuration=deepcopy(value['configuration']),context_tokens=value['configuration']['context_tokens'])
        return deepcopy(ai.loaded)
    monkeypatch.setattr(ai,'load',load)
    def prepare(runtime,value):
        prepared.append(runtime.loaded['context_tokens'])
        if len(prepared)==1:value['_configuration']={**initial,'context_tokens':initial['context_tokens']*2}
    row=request(ai,configuration=initial,prepare_inputs=prepare)
    final=settled(ai,row['id'])
    assert final['state']=='succeeded' and final['request_end_confirmed'],__import__('json').dumps(final)
    assert prepared==[initial['context_tokens'],initial['context_tokens']*2]
    assert loads==[{**initial,'context_tokens':initial['context_tokens']*2}]
    assert len(wire['requests'])==1 and not ai.slots[0]['busy']
