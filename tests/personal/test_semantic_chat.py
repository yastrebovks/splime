"""Chat service memory is cancellable, durable, charged and never an answer."""
from copy import deepcopy
from threading import Event
import time

import pytest

from spl.personal.local_python.service import PythonFailure
from spl.personal.validation import new_id
from spl.personal.semantic_chat import add_usage,recover
from .test_conversations import conversations


def pressured(x):
    c=x.create({'backend':'local','model':'cached','context_window':4096})
    c['settings']['automatic_tokens']=False;c['settings']['max_tokens']=512
    for i in range(4):
        c['messages'] += [{'id':new_id(),'role':'user','content':f'Project code: LAB-{i}. '+('Background notes. '*800)},
                          {'id':new_id(),'role':'assistant','state':'succeeded','content':'Recorded only; no action completed. '+('Background. '*300)}]
    x._save(c)
    x.service.local_ai.runtime_for=lambda _:x.service.local_ai
    return c


def wait_jobs(x):
    end=time.monotonic()+3
    while x.context_jobs and time.monotonic()<end:time.sleep(.005)
    assert not x.context_jobs


def test_summary_is_saved_separately_then_main_answer_starts(conversations,monkeypatch):
    x=conversations;c=pressured(x);before=deepcopy(c['messages']);seen=[]
    def summarize(service,model,raw,fallback,**kw):
        assert not x.lock._is_owned()  # Never wait for inference with the conversation lock held.
        seen.append(deepcopy(raw));kw['on_state']({'notice':'Condensing source history.'})
        return {'status':'semantic','memory':{'method':'semantic','test':'durable'},'attempt_key':'prefix',
            'receipts':[{'generation_id':new_id(),'input_tokens':120,'output_tokens':40,'usage_confirmed':True}],
            'native_model_requests':1,'spent_tokens':160,'reason':''}
    monkeypatch.setattr('spl.personal.semantic_context.summarize',summarize)
    x.send(c['id'],{'text':'Continue the analysis; do not execute anything.'})
    wait_jobs(x);saved=x.get(c['id'])
    assert x._read(c['id'])['messages'][:-2]==before and len(saved['messages'])==len(before)+2
    assert saved['active']=='generation' and saved['messages'][-1]['content']==''
    assert saved['context_semantic_memory']=={'method':'semantic','test':'durable'}
    assert saved['messages'][-1]['context_preparation']['spent_tokens']==160
    assert len(x.service.local_ai.calls)==1 and len(seen)==1
    assert not any('durable' in m.get('content','') for m in saved['messages'])
    x.service.local_ai.record.update(state='succeeded',text='Visible answer only.',request_end_confirmed=True,input_tokens=200,output_tokens=25,usage_confirmed=True)
    saved=x.get(c['id']);m=saved['messages'][-1]
    assert m['content']=='Visible answer only.' and (m['input_tokens'],m['output_tokens'])==(320,65)
    assert (m['answer_input_tokens'],m['answer_output_tokens'])==(200,25)
    assert x.get(c['id'])['messages'][-1]['input_tokens']==320  # No double charging on repeated reads.


def test_stop_during_summary_never_starts_the_main_answer(conversations,monkeypatch):
    x=conversations;c=pressured(x);started=Event()
    def summarize(service,model,raw,fallback,**kw):
        g={'id':new_id(),'state':'generating','request_end_confirmed':False};service.local_ai.record=g
        kw['on_accepted'](g,'hold');kw['reserve']('hold',120,512);started.set()
        while not kw['cancelled']():time.sleep(.005)
        service.local_ai.record.update(state='cancelled',request_end_confirmed=True)
        receipts=[{'generation_id':g['id'],'input_tokens':120,'output_tokens':30,'usage_confirmed':True,'charged_tokens':150}]
        kw['on_state']({'state':'settled','receipts':receipts,'spent_tokens':150,'native_model_requests':1})
        return {'status':'cancelled','memory':None,'spent_tokens':150,'receipts':receipts,'native_model_requests':1}
    monkeypatch.setattr('spl.personal.semantic_context.summarize',summarize)
    x.send(c['id'],{'text':'Continue.'});assert started.wait(2)
    pending=x.get(c['id']);assert pending['active_kind']=='context_memory' and not pending['messages'][-1]['end_confirmed']
    x.stop(c['id'],{'request_id':pending['active']});wait_jobs(x)
    saved=x.get(c['id']);assert saved['active'] is None
    assert saved['messages'][-1]['state']=='cancelled' and saved['messages'][-1]['end_confirmed']
    assert (saved['messages'][-1]['input_tokens'],saved['messages'][-1]['output_tokens'])==(120,30)
    assert saved['messages'][-1]['usage_confirmed'] and saved['messages'][-1]['context_preparation']['spent_tokens']==150
    assert x.service.local_ai.calls==[]


@pytest.mark.parametrize('fault',['typed','read_error'])
def test_unproven_summary_END_blocks_main_and_later_read_only_recovers(conversations,monkeypatch,fault):
    x=conversations;c=pressured(x)
    def summarize(service,model,raw,fallback,**kw):
        g={'id':new_id(),'state':'unknown','request_end_confirmed':False};service.local_ai.record=g
        kw['on_accepted'](g,'hold');kw['reserve']('hold',120,512)
        if fault=='read_error':raise OSError('Temporary summary status read failure.')
        error=PythonFailure('task_end_unknown',409,'Summary END unproven.');error.details={'generation_id':g['id']};raise error
    monkeypatch.setattr('spl.personal.semantic_context.summarize',summarize)
    x.send(c['id'],{'text':'Continue.'});wait_jobs(x)
    saved=x.get(c['id']);assert saved['active'] and saved['messages'][-1]['state']=='unknown'
    assert not saved['messages'][-1]['end_confirmed'] and not x.service.local_ai.calls
    assert saved['messages'][-1]['token_reservation']==632 and not saved['messages'][-1]['usage_confirmed']
    x.service.local_ai.record.update(state='failed',request_end_confirmed=True)
    saved=x.get(c['id']);assert saved['active'] is None and saved['messages'][-1]['state']=='interrupted'
    assert saved['messages'][-1]['end_confirmed'] and not x.service.local_ai.calls


def test_confirmed_summary_failure_uses_fallback_without_hidden_retry(conversations,monkeypatch):
    x=conversations;c=pressured(x)
    binding={'policy':3,'source_digest':'exact unchanged original-prefix proof'}
    def summarize(*args,**kw):return {'status':'fallback','memory':None,'reason':'invalid_summary','receipts':[],'spent_tokens':0,'native_model_requests':0,'attempt_key':'failedprefix','attempt_binding':binding}
    monkeypatch.setattr('spl.personal.semantic_context.summarize',summarize)
    x.send(c['id'],{'text':'Continue.'});wait_jobs(x)
    saved=x.get(c['id']);assert saved['context_semantic_attempt']['key']=='failedprefix'
    assert saved['context_semantic_attempt']['binding']==binding
    assert 'attempt_binding' not in saved['messages'][-1]['context_preparation']
    assert saved['messages'][-1]['context_preparation']['method']=='extractive'
    assert len(x.service.local_ai.calls)==1 and not saved.get('context_semantic_memory')


def test_summary_receipts_with_unknown_usage_do_not_claim_confirmed_cost():
    m={'context_preparation':{'native_model_requests':1,'receipts':[{'input_tokens':None,'output_tokens':None,'usage_confirmed':False}]}}
    fields={'input_tokens':100,'output_tokens':12,'usage_confirmed':True}
    assert add_usage(fields,m)['usage_confirmed'] is False
    assert fields['input_tokens']==100 and fields['output_tokens']==12


def test_restart_before_summary_acceptance_does_not_replay_or_claim_a_live_child(conversations):
    x=conversations;c=pressured(x);parent=new_id()
    c.update(active=parent,active_kind='context_memory');c['messages'].append({'id':new_id(),'role':'assistant','request_id':parent,'content':'','context_preparation':{'state':'queued'}})
    x._save(c);recover(x,c)
    assert c['active'] is None and c['messages'][-1]['state']=='interrupted' and c['messages'][-1]['end_confirmed']
    assert not x.service.local_ai.calls


def test_semantic_and_fallback_ui_are_service_notices_with_safe_costs():
    from .test_chat_ui2 import js
    js(r'''const {contextNotice,contextPreparation}=await import(ROOT_URI+'/context-memory-ui.js');
const memory={notice:'Summary <untrusted>',compaction:{method:'semantic',compressed_groups:3,extra_model_requests:1}},before=JSON.stringify(memory),html=contextNotice(memory);
if(!html.includes('model-written memory')||!html.includes('1 local service request')||html.includes('No extra model request')||!html.includes('&lt;untrusted&gt;')||!html.includes('chat-extras')||JSON.stringify(memory)!==before)throw Error('Semantic memory falsely presented as pure extracts, free or unsafe');
const waiting=contextPreparation({state:'generating',text:'Secret model output must not appear'});
if(!waiting.includes('Preparing conversation memory')||!waiting.includes('chat-service-info')||!waiting.includes('Stop cancels')||waiting.includes('Secret model output'))throw Error('Summary became an ordinary answer');
const fallback=contextPreparation({state:'ready',method:'extractive',native_model_requests:1});
if(!fallback.includes('Exact excerpts were used')||!fallback.includes('full history'))throw Error('Fallback is hidden');
if(contextPreparation({state:'ready',method:'semantic',native_model_requests:0})!=='')throw Error('Cached memory clutters every answer');''')


def test_native_trim_reuses_semantic_memory_and_refreshes_exact_grounding(conversations):
    import json
    from spl.personal import context_memory,semantic_memory
    from spl.personal.generation_identity import resolved
    x=conversations;c=pressured(x);scope='chat:'+c['id'];identity=resolved(x._profile('cached'))
    raw=x._messages(c)+[{'role':'user','content':'What was the current project code?'}]
    count=lambda rows:(len(json.dumps(rows,ensure_ascii=False).encode())+3)//4
    fallback=context_memory.plan(raw,count=count,input_limit=3500,scope=scope,memory_tokens=256)
    prepared=semantic_memory.prepare(raw,fallback,count=count,input_limit=3500,model_identity=identity,scope=scope,output_limit=256,summary_input_limit=3000)
    while prepared['status']=='request':
        ids=prepared['request']['source_message_ids']
        response={'goal':'Continue the project analysis.','decisions':['No action completed.'], 'progress':[], 'open_items':['Analysis remains unfinished.'],'corrections':[],'source_messages':ids,'complete':True}
        prepared=semantic_memory.accept(raw,fallback,prepared['state'],response,count=count,input_limit=3500,model_identity=identity,scope=scope)
    assert prepared['cache_valid']
    saved=x._read(c['id']);saved['context_semantic_memory']=deepcopy(prepared['memory']);saved['context_memory']=deepcopy(fallback['memory']);x._save(saved)
    original=x._read(c['id'])['messages']
    first=x._trim(c['id'],raw,4096,512,count)
    assert any('semantic archive memory' in m.get('content','') for m in first)
    assert x._read(c['id'])['context']['compaction']['method']=='semantic'
    new=raw+[{'role':'assistant','content':'The analysis is still pending.'},{'role':'user','content':'Which action is unfinished?'}]
    again=x._trim(c['id'],new,4096,512,count)
    assert any('semantic archive memory' in m.get('content','') for m in again)
    assert again[-1]==new[-1] and x._read(c['id'])['context_semantic_memory']==prepared['memory']
    assert x._read(c['id'])['messages']==original and not x.service.local_ai.calls


@pytest.mark.parametrize('near_limit',[False,True])
def test_short_followup_does_not_recompress_a_fitting_local_memory(conversations,near_limit):
    import json
    from spl.personal import context_memory,semantic_memory,semantic_chat
    from spl.personal.semantic_context import estimate
    from spl.personal.chat_media import estimated_tokens
    from spl.personal.generation_identity import resolved
    x=conversations;c=pressured(x);scope='chat:'+c['id'];identity=resolved(x._profile('cached'))
    raw=x._messages(c)+[{'role':'user','content':'Which project is still unfinished?'}]
    count=lambda rows:(len(json.dumps(rows,ensure_ascii=False).encode())+3)//4
    fallback=context_memory.plan(raw,count=count,input_limit=3500,scope=scope,memory_tokens=256)
    prepared=semantic_memory.prepare(raw,fallback,count=count,input_limit=3500,model_identity=identity,scope=scope,output_limit=256,summary_input_limit=3000)
    while prepared['status']=='request':
        response={'goal':'Continue the project analysis.','decisions':['No action completed.'],
            'progress':[],'open_items':['Analysis remains unfinished.'],'corrections':[],
            'source_messages':prepared['request']['source_message_ids'],'complete':True}
        prepared=semantic_memory.accept(raw,fallback,prepared['state'],response,count=count,input_limit=3500,model_identity=identity,scope=scope)
    assert prepared['cache_valid']
    c['context_semantic_memory']=deepcopy(prepared['memory']);c['context_memory']=deepcopy(fallback['memory']);x._save(c)
    new=raw+[{'role':'assistant','content':'The analysis remains unfinished.'},{'role':'user','content':'What is still pending?'}]
    grounded=semantic_memory.ground(new,prepared['memory'],scope=scope,model_identity=identity,count=estimate,input_limit=3584,memory_tokens=896)
    cached=semantic_memory.restore(new,grounded,prepared['memory'],count=estimate,input_limit=3584,model_identity=identity,scope=scope)
    assert cached['cache_valid'] and cached['input_tokens']<3584*.82
    if near_limit:
        # Match the real defect's pressure band using retained original text,
        # rather than substituting a fake token counter or cached result.
        phrase=' Additional retained detail.'
        extra=max(1,int((3584*.9-cached['input_tokens'])*3/len(phrase))+1)
        new[-2]['content']+=phrase*extra
        grounded=semantic_memory.ground(new,prepared['memory'],scope=scope,model_identity=identity,count=estimate,input_limit=3584,memory_tokens=896)
        cached=semantic_memory.restore(new,grounded,prepared['memory'],count=estimate,input_limit=3584,model_identity=identity,scope=scope)
        assert cached['cache_valid'] and 3584*.82<cached['input_tokens']<=3584
    assert estimated_tokens(cached['messages'])>3584*.82  # The remote byte bound caused the real redundant request.
    response={'id':new_id(),'role':'assistant','content':''};before=deepcopy(x._read(c['id']))
    assert semantic_chat.start(x,c,response,new,configuration={'context_tokens':4096},maximum=512,
        dispatch=lambda guard:pytest.fail('A cached short follow-up must not start a summary worker.'),usage={}) is False
    assert x._read(c['id'])==before and not x.context_jobs and not x.service.local_ai.calls
    if near_limit:
        projected=x._trim(c['id'],new,4096,512,estimate)
        assert any('semantic archive memory' in row.get('content','') for row in projected)
        assert x._read(c['id'])['context']['compaction']['method']=='semantic'
        assert x._read(c['id'])['context']['used']==cached['input_tokens']


@pytest.mark.parametrize('known,ended,expected',[(False,False,700),(False,True,700),(True,True,160)])
def test_preset_charges_summary_even_when_the_main_answer_never_dispatches(known,ended,expected):
    from types import SimpleNamespace
    from spl.personal.studio_presets import StudioPresets
    last={'id':new_id(),'role':'assistant','content':'','state':'cancelled' if ended else 'unknown',
          'end_confirmed':ended,'native_dispatch_started':False,'usage_confirmed':known,
          'input_tokens':120,'output_tokens':40,'token_reservation':700,
          'context_preparation':{'generation_id':new_id(),'native_model_requests':1,'spent_tokens':160}}
    chat={'id':new_id(),'model':'cached','messages':[last]}
    service=SimpleNamespace(chats=SimpleNamespace(get=lambda _:deepcopy(chat)))
    studio=StudioPresets.__new__(StudioPresets);studio.service=service
    result=studio._status('text',{'child_id':chat['id']})
    assert result['usage']['tokens']==expected
    assert result['end_confirmed']==ended and result['native_dispatch_started'] is False


@pytest.mark.parametrize('active',[False,True])
def test_historical_summary_details_never_overwrite_the_latest_reply(conversations,active):
    x=conversations;c=x.create({'backend':'local','model':'cached'});old_request=new_id();latest_request=new_id()
    old={'id':new_id(),'role':'assistant','request_id':old_request,'request_kind':'context_memory','content':'','state':'unknown','end_confirmed':False,'context_preparation':{'generation_id':new_id()},'error':'Original END cause.'}
    latest={'id':new_id(),'role':'assistant','request_id':latest_request,'request_kind':'local','content':'Keep this latest answer exact.','state':'generating' if active else 'succeeded','end_confirmed':not active}
    c['messages']=[old,latest];c['active']=latest_request if active else None;x._save(c)
    # The historical summary child is observed as ended. No inference is started.
    x.service.local_ai.record={'request_end_confirmed':True}
    if active:x._check_saved_attempt(c,old)
    else:x.message_details(c['id'],old['id'])
    after=x._read(c['id'])
    assert after['messages'][-1]==latest and after['active']==(latest_request if active else None)
    assert after['messages'][0]['end_confirmed'] and after['messages'][0]['error']=='Original END cause.'
    assert not x.service.local_ai.calls
