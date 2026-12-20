"""Agent summary accounting, separation, fallback, cancellation and file scope."""
from copy import deepcopy
from threading import RLock
import json
from types import SimpleNamespace
import pytest

from spl.personal.agent_context import compact,semantic,restored
from spl.personal.agents import StopAgent,Agents
from spl.personal.semantic_context import estimate
from spl.personal.token_limits import accounting
from spl.personal.local_python.service import PythonFailure
from .test_local_python import python_service
from .test_agent_context_compaction import prepare,count,cycles,large_input
from .test_semantic_context_service import Native,PROFILE,archive as service_archive
from .test_token_limits import runtime
from .test_agents import publish,approve
from spl.personal.validation import new_id


def model(python_service,monkeypatch,*,chat=False,mode='generic'):
    s,row,settings=prepare(python_service,monkeypatch,chat=chat,size=1800)
    settings['context_tokens']=16384
    row['requested_model_configuration']['context_tokens']=16384
    row['messages']=[*row['messages'][:2],*cycles(number=12,size=4500)]
    s.agents._save(row)
    ai,g,main_calls=runtime(monkeypatch,s,input_tokens=100,context=16384)
    ai.loaded.update(profile_id=row['model_profile'],configuration=deepcopy(row['requested_model_configuration']))
    native=Native(mode=mode,profile=row['model_profile']);native.loaded=ai.loaded
    original=ai.chat;original_generation=ai.generation
    def chat(value,**options):
        if value['session_id'].startswith('summary-'):
            assert not ai.request_lock._is_owned(),'Agent kept its native fence while queuing a summary'
            return native.chat(value,**options)
        return original(value,**options)
    ai.chat=chat;ai.generation=lambda key:native.generation(key) if key in native.generations else original_generation(key)
    ai.cancel=lambda key:native.cancel(key)
    monkeypatch.setattr(s.local_ai,'generation',ai.generation)
    monkeypatch.setattr(s.local_ai,'cancel',ai.cancel)
    def load(value,**options):
        config=deepcopy(value['configuration']);ai.loaded.update(context_tokens=config['context_tokens'],configuration=config)
    ai.load=load
    monkeypatch.setattr('spl.personal.local_ai.count_prompt',lambda ai,value:estimate(value['messages']))
    monkeypatch.setattr('spl.personal.agents.count_prompt',lambda ai,value:estimate(value['messages']))
    return s,row,settings,ai,native,main_calls


@pytest.mark.parametrize('chat',[False,True])
def test_agent_primary_semantic_summary_is_separate_charged_once_and_never_normal_answer(python_service,monkeypatch,chat):
    s,row,settings,ai,native,main=model(python_service,monkeypatch,chat=chat)
    original=deepcopy(row['messages']);approved=deepcopy(row['pinned'])
    s.agents._model(row['id']);saved=s.agents._read(row['id'])
    assert saved['state']=='succeeded' and saved['answer']=='Saved answer.' and len(main)==1
    assert 1<=len(native.calls)<=3 and saved['context_semantic_memory']['method']=='semantic'
    assert saved['messages'][:-1]==original and saved['pinned']==approved
    assert '[SPLIME semantic archive memory;' in main[0]['messages'][1]['content']
    assert main[0]['messages'][0]==original[0] and original[1] in main[0]['messages']
    assert saved['usage']['steps']==len(native.calls)+1 and saved['usage']['tool_calls']==0
    assert saved['usage']['tokens']==sum(hold['confirmed_tokens'] for hold in saved['token_holds'].values())
    assert all(hold['end_confirmed'] and hold['settled'] for hold in saved['token_holds'].values())
    assert len([hold for hold in saved['token_holds'].values() if hold['source']=='context_summary'])==len(native.calls)
    assert {response['generation_id'] for response in saved['model_responses']}=={main[0].get('generation_id',saved['model_responses'][0]['generation_id'])}
    assert not any(response['generation_id'] in native.generations for response in saved['model_responses'])
    assert saved['context_compaction']['method']=='semantic' and saved['context_compaction']['extra_model_requests']==len(native.calls)
    assert saved['context_compaction']['coverage']==saved['context_semantic_memory']['coverage']
    view=s.agents.view(saved)
    assert not {'context_memory','context_semantic_memory','context_semantic_model','context_semantic_attempt'} & set(view)
    assert len(view['context_semantic_receipts'])==len(native.calls)


def test_repeated_cold_native_projection_keeps_semantic_prefix_and_does_not_resummarize(python_service,monkeypatch):
    s,row,settings,ai,native,main=model(python_service,monkeypatch)
    run=compact(s.agents,row,ai,[],settings,counter=lambda ai,p:estimate(p['messages']))
    first=semantic(s.agents,row['id'],settings,row['requested_model_configuration'],[])
    assert first['context_semantic_memory'];calls=len(native.calls);usage=deepcopy(first['usage'])
    second=compact(s.agents,first,ai,[],settings,counter=lambda ai,p:estimate(p['messages']))
    third=semantic(s.agents,row['id'],settings,row['requested_model_configuration'],[])
    assert third['context_semantic_memory']==first['context_semantic_memory'] and len(native.calls)==calls
    assert third['usage']==usage and not main
    assert '[SPLIME semantic archive memory;' in restored(third)['messages'][1]['content']


@pytest.mark.parametrize('chat',[False,True])
def test_proven_semantic_cache_keeps_full_reserved_input_room_and_reports_native_projection_count(python_service,monkeypatch,chat):
    s,row,settings,ai,native,main=model(python_service,monkeypatch,chat=chat)
    compact(s.agents,row,ai,[],settings,counter=lambda ai,p:estimate(p['messages']))
    first=semantic(s.agents,row['id'],settings,row['requested_model_configuration'],[])
    calls=len(native.calls);usage=deepcopy(first['usage']);limit=settings['context_tokens']-settings['max_tokens']
    measured=limit-64;assert int(limit*.82)<measured<=limit
    tools=[{'type':'function','function':{'name':'approved','parameters':{'type':'object','properties':{}}}}]
    def count_native(_ai,payload):
        assert payload['tools']==tools
        if any('[SPLIME semantic archive memory;' in (item.get('content') or '') for item in payload['messages']):return measured
        return estimate(payload['messages'])
    reused=compact(s.agents,first,ai,tools,settings,counter=count_native)
    assert reused['context_compaction']['method']=='semantic' and reused['context_compaction']['input_tokens']==measured
    assert reused['context_memory']['ranges']==first['context_memory']['ranges']
    assert reused['context_semantic_memory']==first['context_semantic_memory'] and reused['messages']==row['messages']
    assert '[SPLIME semantic archive memory;' in restored(reused)['messages'][1]['content']
    cached=semantic(s.agents,row['id'],settings,row['requested_model_configuration'],tools)
    assert len(native.calls)==calls and cached['usage']==usage and not main


@pytest.mark.parametrize('chat',[False,True])
def test_native_overbudget_semantic_cache_uses_fitting_extracts_and_can_reuse_proof_later(python_service,monkeypatch,chat):
    s,row,settings,ai,native,main=model(python_service,monkeypatch,chat=chat)
    compact(s.agents,row,ai,[],settings,counter=lambda ai,p:estimate(p['messages']))
    first=semantic(s.agents,row['id'],settings,row['requested_model_configuration'],[])
    calls=len(native.calls);usage=deepcopy(first['usage']);limit=settings['context_tokens']-settings['max_tokens']
    tools=[{'type':'function','function':{'name':'approved','parameters':{'type':'object','properties':{}}}}]
    def count_native(excess):
        def count(_ai,payload):
            assert payload['tools']==tools
            if any('[SPLIME semantic archive memory;' in (item.get('content') or '') for item in payload['messages']):return limit+excess
            return estimate(payload['messages'])
        return count
    fallback=compact(s.agents,first,ai,tools,settings,counter=count_native(1))
    assert fallback['context_compaction']['method']=='extractive' and fallback['context_compaction']['input_tokens']<=limit
    assert fallback['context_semantic_memory']==first['context_semantic_memory']
    assert not any('[SPLIME semantic archive memory;' in (item.get('content') or '') for item in restored(fallback)['messages'])
    assert any('[SPLIME archived conversation evidence;' in (item.get('content') or '') for item in restored(fallback)['messages'])
    reused=compact(s.agents,fallback,ai,tools,settings,counter=count_native(-64))
    assert reused['context_compaction']['method']=='semantic' and reused['context_compaction']['input_tokens']==limit-64
    assert '[SPLIME semantic archive memory;' in restored(reused)['messages'][1]['content']
    assert reused['usage']==usage and len(native.calls)==calls and reused['messages']==row['messages'] and not main


def test_real_input_messages_keeps_native_fitting_semantic_projection_when_cold_estimate_is_larger(monkeypatch):
    from spl.personal.context_memory import plan
    from spl.personal.semantic_context import summarize
    from spl.personal.generation_identity import resolved
    scope='chat-agent:example-chat:example-version:chosen';raw,_=service_archive()
    fallback=plan(raw,count=estimate,input_limit=3584,scope=scope,memory_tokens=716)
    native=Native();service=SimpleNamespace(local_ai=SimpleNamespace(profile=lambda _:deepcopy(PROFILE),runtime_for=lambda _:native))
    monkeypatch.setattr('spl.personal.local_ai.count_prompt',lambda ai,payload:estimate(payload['messages']))
    first=summarize(service,'chosen',raw,fallback,configuration={'context_tokens':4096,'run_on':'cpu','gpu_layers':0},
        scope=scope,input_limit=3584,output_limit=512,remaining_tokens=100000)
    assert first['status']=='semantic';calls=len(native.calls)
    later=[*raw,{'role':'assistant','content':'Retained analysis. '+('x'*8000)},
           {'role':'user','content':'Which application_id and Source version did I choose?'}]
    settings={'context_tokens':4096,'max_tokens':512,'automatic_tokens':False}
    run={'id':'example-run','agent_version_id':'example-version','model_profile':'chosen','messages':later,
        'pinned':{'definition':{'max_output_tokens':512}},'budgets':{'tokens':131072},'usage':{'tokens':0},
        'chat_context':{'conversation_id':'example-chat','history_lengths':[2]*6,'turn_start':13,'settings':settings},
        'requested_model_configuration':{'context_tokens':4096},'context_memory':fallback['memory'],
        'context_semantic_memory':first['memory'],'context_semantic_model':resolved(PROFILE),'context_compaction':{'method':'semantic'}}
    class Owner:
        def __init__(self):self.service=service
        def _input_messages(self,row,*args):return Agents._input_messages(None,row,[])
        def _update(self,entity,**changes):run.update(changes);return run
        def _event(self,*args,**changes):pass
    def count_native(ai,payload):
        return 3000 if any('[SPLIME semantic archive memory;' in (row.get('content') or '') for row in payload['messages']) else 2500
    original=deepcopy(run['messages'])
    saved=compact(Owner(),run,SimpleNamespace(loaded={'context_tokens':4096}),[],settings,counter=count_native)
    assert saved['context_compaction']['method']=='semantic' and saved['context_compaction']['input_tokens']==3000
    payload=Agents._input_messages(None,saved,[])
    assert any('[SPLIME semantic archive memory;' in (row.get('content') or '') for row in payload)
    assert estimate(payload)>3584 and count_native(None,{'messages':payload})==3000
    assert payload[-1]==later[-1] and saved['messages']==original and len(native.calls)==calls


def test_later_chat_agent_run_reuses_proven_summary_without_old_root_media_grants(python_service,monkeypatch):
    s,row,settings,ai,native,main=model(python_service,monkeypatch,chat=True)
    compact(s.agents,row,ai,[],settings,counter=lambda ai,p:estimate(p['messages']))
    first=semantic(s.agents,row['id'],settings,row['requested_model_configuration'],[])
    calls=len(native.calls);later=deepcopy(row);later['id']=new_id();later['root_run_id']=later['id']
    later['messages']=[*deepcopy(row['messages']),{'role':'assistant','content':'Recorded work is retained.'},
                       {'role':'user','content':'Continue using the same recorded source and constraints.'}]
    later['chat_context'].update(turn_start=len(later['messages'])-1,history_lengths=[len(later['messages'])-2])
    later['context_semantic_memory']=deepcopy(first['context_semantic_memory'])
    later['context_semantic_model']=deepcopy(first['context_semantic_model'])
    s.agents._save(later)
    grounded=compact(s.agents,later,ai,[],settings,counter=lambda ai,p:estimate(p['messages']))
    reused=semantic(s.agents,later['id'],settings,later['requested_model_configuration'],[])
    assert grounded['context_compaction']['method']=='semantic'
    assert grounded['context_compaction']['coverage']==first['context_semantic_memory']['coverage']
    assert reused['context_semantic_state']['state']=='cached' and len(native.calls)==calls
    assert reused['usage']==later['usage'] and not main
    assert restored(reused)['messages'][-1]==later['messages'][-1] and reused['messages']==later['messages']
    changed=deepcopy(later);changed['id']=new_id();changed['agent_version_id']=new_id();s.agents._save(changed)
    revised=compact(s.agents,changed,ai,[],settings,counter=lambda ai,p:estimate(p['messages']))
    assert revised['context_compaction']['method']=='extractive'


def test_chat_agent_start_seeds_private_checkpoint_as_data_without_copying_old_media(python_service,monkeypatch):
    s,row,settings=prepare(python_service,monkeypatch,chat=True)
    monkeypatch.setattr(s.agents,'_launch',lambda _:None)
    memory={'method':'semantic','invalid_proof':'must be revalidated'};identity={'profile':'previous'}
    attempt={'key':'previous-failed-prefix','binding':{'policy':3,'messages':8}}
    context={**row['chat_context'],'history':[], 'budgets':deepcopy(row['budgets']),
        'context_semantic_memory':memory,'context_semantic_model':identity,'context_semantic_attempt':attempt}
    visible=s.agents.start({'operation_id':new_id(),'agent_id':row['agent_version_id'],'prompt':'Continue.'},chat_context=context)
    saved=s.agents._read(visible['id'])
    assert saved['context_semantic_memory']==memory and saved['context_semantic_model']==identity
    assert saved['context_semantic_attempt']==attempt
    assert not {'context_semantic_memory','context_semantic_model','context_semantic_attempt'} & set(saved['chat_context'])
    assert not {'context_semantic_memory','context_semantic_model','context_semantic_attempt'} & set(visible)
    assert not saved.get('media') and restored(saved)['messages']==saved['messages']


def test_later_chat_agent_run_keeps_failed_summary_backoff_without_spending_again(python_service,monkeypatch):
    s,row,settings,ai,native,main=model(python_service,monkeypatch,chat=True,mode='malformed')
    compact(s.agents,row,ai,[],settings,counter=lambda ai,p:estimate(p['messages']))
    failed=semantic(s.agents,row['id'],settings,row['requested_model_configuration'],[])
    assert len(native.calls)==1 and failed['context_semantic_attempt']['binding']['failed_native_requests']==1
    later=deepcopy(row);later['id']=new_id();later['root_run_id']=later['id']
    later['messages']=[*deepcopy(row['messages']),{'role':'assistant','content':'Recorded.'},
                       {'role':'user','content':'Continue from the saved result.'}]
    later['chat_context'].update(turn_start=len(later['messages'])-1,history_lengths=[len(later['messages'])-2])
    later['context_semantic_attempt']=deepcopy(failed['context_semantic_attempt']);s.agents._save(later)
    compacted=compact(s.agents,later,ai,[],settings,counter=lambda ai,p:estimate(p['messages']))
    assert compacted['context_memory']['ranges']!=failed['context_memory']['ranges']
    fallback=semantic(s.agents,later['id'],settings,later['requested_model_configuration'],[])
    assert fallback['context_semantic_state']['reason']=='archive_summary_backoff' and len(native.calls)==1
    assert fallback['context_semantic_attempt']['binding']==failed['context_semantic_attempt']['binding']
    assert fallback['usage']==later['usage'] and not main


def test_malformed_summary_falls_back_once_keeps_budget_and_still_sends_main(python_service,monkeypatch):
    s,row,settings,ai,native,main=model(python_service,monkeypatch,mode='malformed')
    s.agents._model(row['id']);saved=s.agents._read(row['id'])
    assert saved['state']=='succeeded' and len(main)==1 and len(native.calls)==1
    assert saved['context_compaction']['method']=='extractive' and not saved.get('context_semantic_memory')
    assert saved['usage']['steps']==2 and saved['context_semantic_receipts'][0]['charged_tokens']>0
    assert '[SPLIME archived conversation evidence;' in main[0]['messages'][1]['content']
    assert len(saved['model_responses'])==1 and saved['messages'][:-1]==row['messages']


def test_unknown_summary_end_prevents_main_and_keeps_exact_owned_generation(python_service,monkeypatch):
    s,row,settings,ai,native,main=model(python_service,monkeypatch,mode='unknown')
    with pytest.raises(PythonFailure) as failure:s.agents._model(row['id'])
    saved=s.agents._read(row['id'])
    assert failure.value.code=='task_end_unknown' and not main
    assert saved['active']['kind']=='context_summary' and saved['active']['id']==failure.value.details['generation_id']
    assert not saved.get('model_responses') and saved['messages']==row['messages']


def test_cancelled_parent_summary_is_not_replaced_by_main_or_normal_response(python_service,monkeypatch):
    s,row,settings,ai,native,main=model(python_service,monkeypatch)
    original_chat=ai.chat
    def chat(value,**options):
        if value['session_id'].startswith('summary-'):
            accepted=options['on_accepted']
            def cancel(generation,key=None):
                accepted(generation);s.agents._update(row['id'],state='cancelling',stop_reason='cancelled')
            options={**options,'on_accepted':cancel}
        return original_chat(value,**options)
    ai.chat=chat
    with pytest.raises(StopAgent) as stopped:s.agents._model(row['id'])
    saved=s.agents._read(row['id'])
    assert stopped.value.state=='cancelled' and not main and not saved.get('model_responses')
    assert saved['state']=='cancelling'
    assert all(generation['request_end_confirmed'] for generation in native.generations.values())


@pytest.mark.parametrize('stage',['queued','loading','generating','running','settled'])
def test_late_summary_progress_preserves_stop_and_still_saves_cost_receipts(python_service,monkeypatch,stage):
    s,row,settings,ai,native,main=model(python_service,monkeypatch)
    compact(s.agents,row,ai,[],settings,counter=lambda ai,p:estimate(p['messages']))
    def summary(*args,**options):
        options['on_accepted']({'id':'late-summary'},'owned-hold')
        s.agents._update(row['id'],state='cancelling',stop_reason='cancelled')
        options['on_state']({'state':stage,'receipts':[{'generation_id':'late-summary','charged_tokens':17}]})
        assert s.agents._read(row['id'])['state']=='cancelling' and options['cancelled']()
        return {'status':'cancelled'}
    monkeypatch.setattr('spl.personal.semantic_context.summarize',summary)
    with pytest.raises(StopAgent) as stopped:semantic(s.agents,row['id'],settings,row['requested_model_configuration'],[])
    saved=s.agents._read(row['id'])
    assert stopped.value.state=='cancelled' and not main and not native.calls
    assert saved['state']=='cancelling' and saved['active']['id']=='late-summary'
    assert saved['context_semantic_receipts']==[{'generation_id':'late-summary','charged_tokens':17}]
    s.agents._update(row['id'],state='running')
    assert s.agents._read(row['id'])['state']=='cancelling'


def test_remote_agent_keeps_extracts_without_dispatching_local_or_remote_summary(python_service,monkeypatch):
    s,row,settings=prepare(python_service,monkeypatch,chat=True)
    row['chat_context']['backend']='remote';s.agents._save(row)
    compacted=compact(s.agents,row,SimpleNamespace(loaded={'context_tokens':4096}),[],settings,counter=count)
    assert compacted['context_memory']
    monkeypatch.setattr('spl.personal.semantic_context.summarize',lambda *a,**kw:pytest.fail('Unexpected summary transport'))
    result=semantic(s.agents,row['id'],settings,row['requested_model_configuration'],[])
    assert result['context_semantic_state']['reason']=='remote_summary_not_sent'
    assert result['usage']==row['usage']


def test_context_summary_end_cleanup_settles_without_publishing_model_answer(python_service,monkeypatch):
    s,row,settings,ai,native,main=model(python_service,monkeypatch)
    s.agents._reserve_model(row['id'],'summary-hold',500,source='context_summary',input_bound=400,output_limit=100)
    native.generations['owned-summary']={'id':'owned-summary','state':'generating','request_end_confirmed':False,
        'native_dispatch_started':True,'usage_confirmed':True,'input_tokens':200,'output_tokens':20,'text':'Private semantic JSON'}
    s.agents._update(row['id'],active={'kind':'context_summary','id':'owned-summary','token_hold':'summary-hold'})
    assert s.agents._end_active(row['id'])
    saved=s.agents._read(row['id'])
    assert saved['usage']['tokens']==220 and not saved.get('model_responses')
    assert saved['token_holds']['summary-hold']['end_confirmed']


def test_current_file_manifest_survives_agent_wire_without_granting_future_root_access(python_service,monkeypatch):
    s=python_service.service;a=approve(s,publish(s,see_result_images=False))
    monkeypatch.setattr(s.local_ai,'model',lambda _: {'state':'ready'});monkeypatch.setattr(s.agents,'_launch',lambda _:None)
    from .test_chat_files import upload
    original=upload(s.media,b'Name,value\nA,1\n','chosen.csv',('owner',s.store.owner_id))
    chat=s.chats.create({'backend':'local','model':'qwen3.5-4b','agent_id':a['id']})
    sent=s.chats.send(chat['id'],{'text':'Analyze the selected original.','attachments':[original['media_ref']]})
    run=s.agents._read(sent['active']);ref=run['chat_input_media'][0]
    assert ref in run['messages'][-1]['content'] and 'chosen.csv' in run['messages'][-1]['content']
    assert 'do not grant later runs access' in run['messages'][-1]['content']
    assert s.media.resolve(ref,('agent',run['root_run_id']))['sha256']==original['sha256']
    with pytest.raises(PythonFailure) as denied:s.media.resolve(ref,('agent',new_id()))
    assert denied.value.code=='media_scope_denied'
    s.agents._update(run['id'],state='cancelled',end_confirmed=True)
