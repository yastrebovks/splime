"""Real semantic plans over a controlled ordinary LocalAI transport, no downloads."""
from copy import deepcopy
from threading import Lock
from types import SimpleNamespace
import json,time
import pytest

from spl.personal.context_memory import plan
from spl.personal.semantic_context import summarize,estimate,archive_key,REQUEST_POLICY_VERSION
from spl.personal.local_python.service import PythonFailure


SCOPE='test-semantic-service'
PROFILE={'id':'chosen','revision':'one','engine':{'id':'llama.cpp'},'files':[]}
CONFIG={'context_tokens':16384,'run_on':'cpu','gpu_layers':0}


def archive(turns=5,size=1800):
    messages=[{'role':'system','content':'Current authority remains exact.'}]
    for index in range(turns):
        messages += [{'role':'user','content':f'User constraint {index}: keep key application_id and original Source version. '+('old data '*size)},
                     {'role':'assistant','content':f'Assistant claim {index}; no full-file statistics were computed.'}]
    messages += [{'role':'user','content':'Continue the current exact task.'}]
    fallback=plan(messages,count=estimate,input_limit=5000,scope=SCOPE,memory_tokens=384)
    assert fallback['memory']
    return messages,fallback


class Native:
    def __init__(self,*,mode='good',profile='chosen'):
        self.mode=mode;self.profile_id=profile;self.calls=[];self.generations={};self.request_lock=Lock()
        self.loaded={'profile_id':profile,'context_tokens':16384,'configuration':deepcopy(CONFIG)}
        self.cancelled=[];self.exact=[]
    def chat(self,value,**options):
        assert self.request_lock.acquire(False),'Summary was queued while its main request held the fence'
        self.request_lock.release()
        assert not set(value)-{'profile_id','session_id','messages','schema','tools','max_tokens','cache','thinking'}
        assert value['profile_id']==self.profile_id and value['tools']==[] and value['thinking']=='off' and value['cache'] is False
        assert options['configuration']['run_on']=='cpu' and options['configuration']['gpu_layers']==0
        key='g-'+str(len(self.calls));self.calls.append((deepcopy(value),options))
        row={'id':key,'state':'queued','native_dispatch_started':False,'usage_confirmed':False,
             'request_end_confirmed':False,'input_tokens':0,'output_tokens':0,'text':'','tool_calls':[]}
        self.generations[key]=row;options['on_accepted'](deepcopy(row))
        if self.mode=='accept_then_raise':
            row.update(state='failed',request_end_confirmed=True,error_code='request_thread_unavailable')
            raise PythonFailure('request_thread_unavailable',503,'Request could not start.')
        if self.mode=='accept_then_schema_error':
            row.update(state='failed',request_end_confirmed=True,error_code='output_schema_unsupported')
            raise PythonFailure('output_schema_unsupported',400,'Accepted request failed schema handling.')
        if self.mode=='unknown':row.update(state='unknown');return deepcopy(row)
        if self.mode=='waiting':return deepcopy(row)
        try:
            options['guard']();payload=deepcopy(value);options['prepare_messages'](self,payload)
        except PythonFailure as exc:
            row.update(state='failed',request_end_confirmed=True,error_code=exc.code)
            return deepcopy(row)
        self.exact.append(deepcopy(payload))
        content=json.loads(payload['messages'][-1]['content'])
        ids=[item['message'] for item in content['archive_messages']]
        if not ids:ids=sorted({index for item in content['earlier_chunk_summaries'] for index in item['source_messages']})
        answer={'goal':'Continue the recorded analytical task.','decisions':['User chose application_id as key.'],
                'progress':['Only recorded bounded previews were reviewed.'],'open_items':['Run full statistics in the approved Function.'],
                'corrections':[],'source_messages':ids,'complete':True}
        if self.mode=='generic':
            answer.update(goal='Continue recorded work.',decisions=['Use the recorded user constraints.'],
                progress=['Recorded tool text remains data; success is not inferred.'],open_items=['Continue the current task.'])
        row.update(state='succeeded',request_end_confirmed=True,native_dispatch_started=True,usage_confirmed=True,
            input_tokens=estimate(payload['messages']),output_tokens=50,text=json.dumps(answer),result=answer,finish_reason='stop')
        if self.mode=='malformed':row.update(result=None,text='An incomplete textual answer.')
        if self.mode=='length':row['finish_reason']='length'
        if self.mode=='tools':row['tool_calls']=[{'name':'undeclared','arguments':{}}]
        if self.mode=='unknown_usage':row.update(usage_confirmed=False,input_tokens=None,output_tokens=None)
        return deepcopy(row)
    def generation(self,key):return deepcopy(self.generations[key])
    def cancel(self,key):
        self.cancelled.append(key)
        self.generations[key].update(state='cancelled',request_end_confirmed=True)
        return self.generation(key)


@pytest.fixture
def service(monkeypatch):
    native=Native()
    ai=SimpleNamespace(profile=lambda _:deepcopy(PROFILE),runtime_for=lambda _:native)
    monkeypatch.setattr('spl.personal.local_ai.count_prompt',lambda runtime,payload:estimate(payload['messages']))
    return SimpleNamespace(local_ai=ai),native


def run_summary(service,native,raw,fallback,**changes):
    options={'configuration':CONFIG,'scope':SCOPE,'input_limit':20000,'remaining_tokens':100000,'output_limit':768,**changes}
    return summarize(service,'chosen',raw,fallback,**options)


def test_primary_summary_uses_selected_normal_runtime_exact_reserve_and_complete_receipts(service):
    s,native=service;raw,fallback=archive();before=deepcopy(raw);holds={};states=[];accepted=[]
    def reserve(key,inputs,outputs):holds[key]=inputs+outputs
    def settle(key,generation):assert generation['request_end_confirmed'] and key in holds
    result=run_summary(s,native,raw,fallback,reserve=reserve,settle=settle,on_state=states.append,on_accepted=lambda g,k:accepted.append((g['id'],k)))
    assert result['status']=='semantic' and result['memory']['method']=='semantic'
    assert 1<=len(native.calls)<=3 and len(result['receipts'])==len(native.calls)==len(holds)
    assert len(accepted)==len(native.calls)
    assert all(receipt['request_end_confirmed'] and receipt['native_dispatch_started'] for receipt in result['receipts'])
    assert result['spent_tokens']==sum(receipt['input_tokens']+receipt['output_tokens'] for receipt in result['receipts'])
    assert any(state.get('receipts') and state['spent_tokens'] for state in states)
    assert result['messages'][0]==raw[0] and result['messages'][-1]==raw[-1] and raw==before
    assert '[SPLIME semantic archive memory;' in result['messages'][1]['content']
    assert all(call[0]['max_tokens']<=768 for call in native.calls)
    assert fallback['memory']['method']=='extractive'


def test_successful_same_archive_cache_does_not_call_model_again(service):
    s,native=service;raw,fallback=archive()
    first=run_summary(s,native,raw,fallback);number=len(native.calls)
    second=run_summary(s,native,raw,fallback,prior=first['memory'],prior_attempt={'key':first['attempt_key']})
    assert second['status']=='cached' and second['native_model_requests']==0 and second['spent_tokens']==0
    assert second['memory']==first['memory'] and len(native.calls)==number


def test_new_question_reuses_grounded_prefix_before_comparing_changed_cold_plan_ranges(service):
    s,native=service;raw,fallback=archive()
    first=run_summary(s,native,raw,fallback);calls=len(native.calls)
    later=[*raw,{'role':'assistant','content':'Recorded work is retained.'},
           {'role':'user','content':'Which exact field and Source version did I choose earlier?'}]
    replanned=plan(later,count=estimate,input_limit=20000,scope=SCOPE,memory_tokens=384)
    assert replanned['memory'] and replanned['memory']['ranges']!=fallback['memory']['ranges']
    cached=run_summary(s,native,later,replanned,prior=first['memory'])
    assert cached['status']=='cached' and cached['native_model_requests']==0 and len(native.calls)==calls
    assert cached['memory']==first['memory'] and cached['messages'][-1]==later[-1]
    assert 'application_id' in json.dumps(cached['messages'])


def test_short_followup_in_4096_window_reuses_cache_with_same_finite_evidence_allowance(service):
    from spl.personal.semantic_memory import ground,restore
    from spl.personal.generation_identity import resolved
    s,native=service;raw,_=archive();configuration={**CONFIG,'context_tokens':4096}
    fallback=plan(raw,count=estimate,input_limit=3584,scope=SCOPE,memory_tokens=896)
    first=run_summary(s,native,raw,fallback,configuration=configuration,input_limit=3584,output_limit=512)
    assert first['status']=='semantic';calls=len(native.calls);original=deepcopy(raw)
    # A retained analytical answer may be long even though the next question
    # is short. Enlarging exact evidence during reuse would spend the window
    # unnecessarily and regenerate an already valid semantic interpretation.
    later=[*raw,{'role':'assistant','content':'Saved analytical results. '+('x'*4500)},
           {'role':'user','content':'Which exact application_id and Source version did I choose?'}]
    replanned=plan(later,count=estimate,input_limit=3584,scope=SCOPE,memory_tokens=896)
    assert replanned['memory']['ranges']!=fallback['memory']['ranges']
    oversized=ground(later,first['memory'],scope=SCOPE,model_identity=resolved(PROFILE),
        count=estimate,input_limit=3584,memory_tokens=2048)
    invalid=restore(later,oversized,first['memory'],scope=SCOPE,model_identity=resolved(PROFILE),count=estimate,input_limit=3584)
    assert not invalid.get('cache_valid')
    cached=run_summary(s,native,later,replanned,configuration=configuration,input_limit=3584,output_limit=512,prior=first['memory'])
    assert cached['status']=='cached' and cached['memory']==first['memory']
    assert cached['native_model_requests']==cached['spent_tokens']==0 and len(native.calls)==calls
    assert cached['input_tokens']<=3584 and cached['messages'][-1]==later[-1] and raw==original


def test_primary_summary_uses_locally_valid_bounded_native_grammar_when_supported(service):
    from spl.personal.inference_adapter import output_schema
    s,native=service;raw,fallback=archive()
    result=run_summary(s,native,raw,fallback)
    assert result['status']=='semantic' and 1<=len(native.calls)<=3
    assert all(output_schema(call[0]['schema'])==call[0]['schema'] for call in native.calls)
    assert all(row['structured_output'] is True for row in result['receipts'])


@pytest.mark.parametrize('code',['output_schema_unsupported','invalid_schema'])
def test_primary_summary_negotiates_once_before_acceptance_when_native_schema_is_unsupported(service,code):
    s,native=service;raw,fallback=archive();ordinary=native.chat;attempts=[];reserved=[];accepted=[]
    def without_schema(value,**options):
        attempts.append(deepcopy(value))
        if 'schema' in value:
            assert not native.calls and not reserved and not accepted
            raise PythonFailure(code,400,'This runtime does not support this output schema.')
        return ordinary(value,**options)
    native.chat=without_schema
    result=run_summary(s,native,raw,fallback,reserve=lambda *args:reserved.append(args),on_accepted=lambda g,k:accepted.append(g['id']))
    assert result['status']=='semantic' and result['memory']['method']=='semantic'
    assert 1<=len(native.calls)<=3 and all('schema' not in call[0] for call in native.calls)
    assert all(call[0]['tools']==[] for call in native.calls)
    assert len(attempts)==len(native.calls)+1 and 'schema' in attempts[0]
    assert attempts[0]['session_id']==attempts[1]['session_id']
    assert {key:value for key,value in attempts[0].items() if key!='schema'}==attempts[1]
    assert len(reserved)==len(accepted)==len(result['receipts'])==len(native.calls)
    assert all(row['structured_output'] is False for row in result['receipts'])


def test_schema_failure_after_acceptance_never_replays_an_owned_generation(service):
    s,native=service;native.mode='accept_then_schema_error';raw,fallback=archive();accepted=[]
    result=run_summary(s,native,raw,fallback,on_accepted=lambda g,k:accepted.append(g['id']))
    assert result['status']=='fallback' and result['reason']=='output_schema_unsupported'
    assert len(native.calls)==len(accepted)==result['native_model_requests']==1
    assert 'schema' in native.calls[0][0] and result['receipts'][0]['request_end_confirmed']
    assert result['spent_tokens']==0


def test_schema_failure_after_budget_reservation_never_negotiates_or_releases_unconfirmed_hold(service):
    s,native=service;raw,fallback=archive();attempts=[];reserved=[];settled=[]
    def reject_after_prepare(value,**options):
        attempts.append(deepcopy(value));options['prepare_messages'](native,deepcopy(value))
        raise PythonFailure('output_schema_unsupported',400,'Adapter failed after taking a hold.')
    native.chat=reject_after_prepare
    result=run_summary(s,native,raw,fallback,reserve=lambda *args:reserved.append(args),settle=lambda *args:settled.append(args))
    assert result['status']=='fallback' and len(attempts)==len(reserved)==1
    assert not settled and not native.generations and result['native_model_requests']==0


def test_plain_negotiation_failure_is_not_retried_again(service):
    s,native=service;raw,fallback=archive();attempts=[]
    def reject(value,**options):
        attempts.append(deepcopy(value));raise PythonFailure('invalid_schema',400,'Rejected before acceptance.')
    native.chat=reject
    result=run_summary(s,native,raw,fallback)
    assert result['status']=='fallback' and result['reason']=='invalid_schema'
    assert len(attempts)==2 and 'schema' in attempts[0] and 'schema' not in attempts[1]
    assert result['native_model_requests']==0 and result['spent_tokens']==0 and not native.generations


def test_parent_cancel_between_schema_rejection_and_plain_negotiation_starts_no_generation(service):
    s,native=service;raw,fallback=archive();attempts=[];cancelled=[False]
    def reject(value,**options):
        attempts.append(deepcopy(value));cancelled[0]=True
        raise PythonFailure('output_schema_unsupported',400,'Unsupported grammar.')
    native.chat=reject
    result=run_summary(s,native,raw,fallback,cancelled=lambda:cancelled[0])
    assert result['status']=='cancelled' and result['native_model_requests']==0
    assert len(attempts)==1 and not native.generations and result['spent_tokens']==0


def test_locally_unsupported_schema_is_skipped_without_transport_negotiation(service,monkeypatch):
    from spl.personal import semantic_memory
    s,native=service;raw,fallback=archive();prepare=semantic_memory.prepare
    def unsupported(*args,**options):
        result=prepare(*args,**options)
        if result.get('status')=='request':result['request']['schema']={'type':'object','const':{},'additionalProperties':False}
        return result
    monkeypatch.setattr(semantic_memory,'prepare',unsupported)
    result=run_summary(s,native,raw,fallback)
    assert result['status']=='semantic' and all('schema' not in call[0] for call in native.calls)
    assert result['native_model_requests']==len(native.calls)<=3


def test_old_transport_policy_failure_cannot_block_new_attempt_and_new_policy_still_dedupes(service):
    from spl.personal.generation_identity import resolved
    from spl.personal.validation import digest
    s,native=service;raw,fallback=archive();memory=fallback['memory'];identity=resolved(PROFILE)
    old_key=digest({'request_policy':4,'scope':SCOPE,'model':identity,'source':memory.get('source_digest'),
                    'ranges':memory.get('ranges'),'covered_end':memory.get('covered_end')})
    assert REQUEST_POLICY_VERSION==5 and archive_key(memory,identity,SCOPE)!=old_key
    first=run_summary(s,native,raw,fallback,prior_attempt={'key':old_key,'reason':'summary_invalid_or_incomplete'})
    assert first['status']=='semantic' and first['native_model_requests']>0
    calls=len(native.calls)
    # Even without a retained valid semantic checkpoint, the new policy records
    # its own attempt and cannot repeatedly spend on the same archive.
    second=run_summary(s,native,raw,fallback,prior_attempt={'key':first['attempt_key']})
    assert second['status']=='fallback' and second['reason']=='archive_summary_already_attempted'
    assert second['native_model_requests']==0 and len(native.calls)==calls


def _whole_completed_prefix(raw,scope=SCOPE):
    return plan(raw,count=estimate,input_limit=5000,scope=scope,memory_tokens=384,
        turn_start=len(raw)-1,eligible_groups=[(1,len(raw)-1)])


def test_failed_summary_backoff_preserves_anchor_across_short_followups_then_retries_after_growth(service):
    s,native=service;native.mode='malformed';raw,fallback=archive()
    first=run_summary(s,native,raw,fallback)
    anchor=deepcopy(first['attempt_binding']);prior={'key':first['attempt_key'],'binding':anchor}
    assert anchor['failed_native_requests']==1 and anchor['charged_tokens']==first['spent_tokens']>0
    for _ in range(3):
        raw=[*raw,{'role':'assistant','content':'Saved the result.'},{'role':'user','content':'Continue.'}]
        next_fallback=_whole_completed_prefix(raw)
        suppressed=run_summary(s,native,raw,next_fallback,prior_attempt=prior)
        assert suppressed['status']=='fallback' and suppressed['reason']=='archive_summary_backoff'
        assert suppressed['attempt_binding']==anchor and suppressed['native_model_requests']==0
        assert len(native.calls)==1
        prior={'key':suppressed['attempt_key'],'binding':suppressed['attempt_binding']}
    raw=[*raw,{'role':'assistant','content':'Saved the result.'},{'role':'user','content':'Continue.'}]
    retry=run_summary(s,native,raw,_whole_completed_prefix(raw),prior_attempt=prior)
    assert retry['native_model_requests']==1 and len(native.calls)==2
    assert retry['attempt_binding']['messages']==anchor['messages']+8


@pytest.mark.parametrize('change',['prefix_edit','scope','model','policy','allowance','substantial_text_growth'])
def test_failed_summary_backoff_allows_meaningful_source_or_configuration_changes(service,change):
    s,native=service;native.mode='malformed';raw,fallback=archive()
    first=run_summary(s,native,raw,fallback);binding=deepcopy(first['attempt_binding']);scope=SCOPE;options={}
    if change=='prefix_edit':raw[1]['content']+=' The owner corrected the earlier constraint.'
    elif change=='scope':scope='different-conversation'
    elif change=='model':s.local_ai.profile=lambda _:deepcopy({**PROFILE,'revision':'different'})
    elif change=='policy':binding['policy']=4
    elif change=='allowance':options['configuration']={**CONFIG,'context_tokens':8192}
    else:raw=[*raw,{'role':'assistant','content':'Additional recorded evidence. '+('x'*50000)},
              {'role':'user','content':'Analyze the additional evidence.'}]
    raw=[*raw,{'role':'assistant','content':'Recorded.'},{'role':'user','content':'Continue with the correction.'}]
    retry=run_summary(s,native,raw,_whole_completed_prefix(raw,scope),scope=scope,
        prior_attempt={'key':first['attempt_key'],'binding':binding},**options)
    assert retry['native_model_requests']==1 and len(native.calls)==2 and retry['reason']!='archive_summary_backoff'


@pytest.mark.parametrize('mode',['malformed','length','tools'])
def test_bad_or_truncated_summary_has_explicit_confirmed_fallback_without_repair(service,mode):
    s,native=service;native.mode=mode;raw,fallback=archive()
    result=run_summary(s,native,raw,fallback)
    assert result['status']=='fallback' and result['memory'] is None
    assert result['messages']==fallback['messages'] and len(native.calls)==1
    assert result['native_model_requests']==1 and result['spent_tokens']>0
    second=run_summary(s,native,raw,fallback,prior_attempt={'key':result['attempt_key']})
    assert second['status']=='fallback' and second['native_model_requests']==0 and len(native.calls)==1


def test_native_count_refuses_oversize_before_dispatch_or_budget_charge(service,monkeypatch):
    s,native=service;raw,fallback=archive();reserved=[]
    monkeypatch.setattr('spl.personal.local_ai.count_prompt',lambda *args:1000000)
    result=run_summary(s,native,raw,fallback,reserve=lambda *args:reserved.append(args))
    assert result['status']=='fallback' and not reserved and not native.exact
    assert result['spent_tokens']==0 and result['receipts'][0]['request_end_confirmed']
    assert not result['receipts'][0]['native_dispatch_started']


def test_parent_cancellation_never_returns_success_or_retries(service):
    s,native=service;raw,fallback=archive();cancel=[False]
    def accepted(g,key):cancel[0]=True
    result=run_summary(s,native,raw,fallback,cancelled=lambda:cancel[0],on_accepted=accepted)
    assert result['status']=='cancelled' and len(native.calls)==1
    assert result['receipts'][0]['request_end_confirmed'] and result['spent_tokens']==0


def test_unknown_end_keeps_hold_and_exposes_owned_generation_without_fallback(service):
    s,native=service;native.mode='unknown';raw,fallback=archive();settled=[]
    with pytest.raises(PythonFailure) as failure:
        run_summary(s,native,raw,fallback,settle=lambda *args:settled.append(args))
    assert failure.value.code=='task_end_unknown'
    assert failure.value.details['generation_id']=='g-0' and failure.value.details['purpose']=='context_summary'
    assert not settled and len(native.calls)==1


def test_short_deadline_cancels_same_queued_generation_and_waits_for_end(service):
    s,native=service;native.mode='waiting';raw,fallback=archive()
    result=run_summary(s,native,raw,fallback,deadline=time.monotonic()+.02)
    assert result['status']=='fallback' and result['reason']=='summary_deadline'
    assert native.cancelled==['g-0'] and result['receipts'][0]['request_end_confirmed']
    assert result['spent_tokens']==0


def test_accepted_request_thread_failure_is_reconciled_without_summary_replay(service):
    s,native=service;native.mode='accept_then_raise';raw,fallback=archive()
    result=run_summary(s,native,raw,fallback)
    assert result['status']=='fallback' and result['spent_tokens']==0 and len(native.calls)==1
    assert result['receipts'][0]['request_end_confirmed'] and result['reason']=='request_thread_unavailable'


def test_unconfirmed_usage_charges_reserved_capacity_instead_of_zero(service):
    s,native=service;native.mode='unknown_usage';raw,fallback=archive()
    result=run_summary(s,native,raw,fallback)
    assert result['status']=='semantic'
    assert result['spent_tokens']==sum(row['reserved_tokens'] for row in result['receipts'])>0
    assert all(not row['usage_confirmed'] for row in result['receipts'])


@pytest.mark.parametrize('options',[{'remaining_tokens':0},{'max_calls':0}])
def test_preserving_main_budget_does_not_queue_an_auxiliary_request(service,options):
    s,native=service;raw,fallback=archive()
    result=run_summary(s,native,raw,fallback,**options)
    assert result['status']=='fallback' and result['native_model_requests']==0 and not native.calls


def test_deadline_elapsed_during_notification_does_not_enqueue(service,monkeypatch):
    s,native=service
    raw,fallback=archive()
    clock=[100.]
    monkeypatch.setattr('spl.personal.semantic_context.time',SimpleNamespace(monotonic=lambda:clock[0]))
    def notify(state):
        if state['state']=='queued':clock[0]+=1
    result=run_summary(s,native,raw,fallback,deadline=100.5,on_state=notify)
    assert result['reason']=='summary_deadline' and result['status']=='fallback'
    assert not native.calls and not native.cancelled and not result['receipts'] and not result['spent_tokens']


@pytest.mark.parametrize('text,lang',[
    ('data please. por favor','es'),('Please calculate. montrez les resultats','fr'),
    ('die les datos','de'),('selecting datasets',None),('data',None),
    ('data data','en'),('data2 4 DATA_ID',None),('Please use this. Bitte antworten','de'),
    ('What do you want? Привет, мир','ru')])
def test_archive_language_priority_and_boundaries(text,lang):
    from spl.personal.dialogue import signal,from_history
    assert signal(text)==lang
    history=[{'role':'user','content':text},{'role':'assistant','content':'Ответь на русском.'}]
    assert from_history(history)['response_language']==(lang or 'en')
