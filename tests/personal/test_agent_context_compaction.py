"""Automatic Agent memory is a bounded dispatch projection, never effect replay."""
from copy import deepcopy
from types import SimpleNamespace
import json
import pytest

from spl.personal.agent_context import compact,restored,project
from spl.personal.agents import StopAgent,DEFAULTS
from spl.personal.context_fit import fit,AUTOMATIC_CONTEXT_LIMIT
from spl.personal.token_limits import accounting
from .test_local_python import python_service
from .test_token_limits import run,runtime


def count(_ai,payload):
    return (len(json.dumps(payload,ensure_ascii=False).encode())+3)//4


def cycles(number=7,size=5000):
    rows=[]
    for index in range(number):
        call='completed-'+str(index)
        rows.extend([{'role':'assistant','content':'Run the reviewed statistics.',
            'tool_calls':[{'id':call,'type':'function','function':{'name':'statistics','arguments':'{}'}}]},
            {'role':'tool','tool_call_id':call,'content':json.dumps({'result':index,'source_ref':'source-fixed-v1','details':'x'*size})}])
    return rows


def prepare(python_service,monkeypatch,*,chat=False,manual=False,size=5000):
    service,row=run(python_service,max_output_tokens=512,budgets={**DEFAULTS,'tokens':131072})
    row['messages']=[{'role':'system','content':'Use only reviewed Functions. Do not repeat completed effects.'},
        {'role':'user','content':'Analyze the exact saved file. Key application_id; target dpd30.'},*cycles(size=size)]
    settings={'context_tokens':4096,'max_tokens':512,'thinking':'off','automatic_tokens':not manual,'run_on':'cpu','gpu_layers':0}
    row['effective_model_settings']=settings
    row['requested_model_configuration']={'context_tokens':4096,'run_on':'cpu','gpu_layers':0}
    if chat:
        monkeypatch.setattr(service.local_ai,'model',lambda _: {'state':'ready'})
        c=service.chats.create({'backend':'local','model':'qwen3.5-4b'})
        row['chat_context']={'conversation_id':c['id'],'backend':'local','history_lengths':[], 'turn_start':1,'settings':settings}
    service.agents._save(row)
    return service,row,settings


@pytest.mark.parametrize('chat',[False,True])
@pytest.mark.parametrize('manual',[False,True])
def test_closed_old_cycles_compact_with_current_user_and_recent_receipts_exact(python_service,monkeypatch,chat,manual):
    s,row,settings=prepare(python_service,monkeypatch,chat=chat,manual=manual)
    before=deepcopy(row)
    result=compact(s.agents,row,SimpleNamespace(loaded={'context_tokens':4096}),[],settings,counter=count)
    projected=restored(result)
    assert result['messages']==before['messages']==s.agents._read(row['id'])['messages']
    assert projected['messages'][0]==row['messages'][0]
    assert row['messages'][1] in projected['messages']
    assert projected['messages'][-4:]==row['messages'][-4:]
    assert len(json.dumps(projected['messages']))<len(json.dumps(row['messages']))
    assert result['context_compaction']['method']=='extractive'
    assert result['context_compaction']['tools_replayed'] is False
    assert result['context_compaction']['extra_model_requests']==0
    assert result['budgets']==before['budgets'] and result['usage']==before['usage']
    assert accounting(result)==accounting(before)
    assert 'context_memory' not in s.agents.view(result)
    assert s.agents.view(result)['context_compaction']['compressed_groups']>=1


def test_checkpoint_reuses_exact_raw_prefix_across_append_and_rejects_changed_instructions(python_service,monkeypatch):
    s,row,settings=prepare(python_service,monkeypatch)
    result=compact(s.agents,row,SimpleNamespace(loaded={'context_tokens':4096}),[],settings,counter=count)
    events=len(result['trace']);checkpoint=deepcopy(result['context_memory'])
    same=compact(s.agents,result,SimpleNamespace(loaded={'context_tokens':4096}),[],settings,counter=count)
    assert same['context_memory']==checkpoint and len(same['trace'])==events
    s.agents._update(row['id'],messages=[*same['messages'],{'role':'user','content':'Continue using the recorded results.'}])
    appended=s.agents._read(row['id'])
    assert restored(appended)['messages'][-1]==appended['messages'][-1]
    changed=deepcopy(appended);changed['messages'][0]['content']='New authority must remain exact.'
    assert restored(changed)['messages']==changed['messages']
    foreign={**appended,'id':'foreign-context'}
    assert restored(foreign)['messages']==foreign['messages']


def test_open_parallel_calls_and_latest_two_complete_cycles_are_never_summarized(python_service,monkeypatch):
    s,row,settings=prepare(python_service,monkeypatch)
    open_rows=[{'role':'assistant','content':'pending','tool_calls':[
        {'id':'parallel-a','function':{'name':'safe','arguments':'{}'}},
        {'id':'parallel-b','function':{'name':'safe','arguments':'{}'}}]},
        {'role':'tool','tool_call_id':'parallel-a','content':'one receipt only'}]
    row['messages']+=open_rows;s.agents._save(row)
    result=compact(s.agents,row,SimpleNamespace(loaded={'context_tokens':4096}),[],settings,counter=count)
    assert restored(result)['messages'][-6:]==row['messages'][-6:]
    assert restored(result)['messages'][-2:]==open_rows
    assert result['messages']==row['messages']


def test_manual_large_window_stays_exact_while_automatic_window_has_finite_ceiling():
    large={'context_tokens':131072,'max_tokens':8192,'automatic_tokens':True}
    bounded=fit(large,262144,120000)
    assert bounded['context_tokens']==AUTOMATIC_CONTEXT_LIMIT==32768
    assert bounded['max_tokens']<32768
    manual={**large,'automatic_tokens':False}
    assert fit(manual,262144,120000)==manual


def test_uncompressible_current_request_is_not_truncated_or_saved_as_fake_memory(python_service,monkeypatch):
    s,row,settings=prepare(python_service,monkeypatch)
    row['messages']=row['messages'][:2];row['messages'][1]['content']='Current exact requirement '*6000
    s.agents._save(row)
    result=compact(s.agents,row,SimpleNamespace(loaded={'context_tokens':4096}),[],settings,counter=count)
    assert result['messages']==row['messages'] and not result.get('context_memory')
    assert s.agents._read(row['id'])['messages']==row['messages']


def test_standalone_dispatch_uses_fallback_once_when_its_last_model_step_is_reserved_for_main(python_service,monkeypatch):
    s,row,settings=prepare(python_service,monkeypatch)
    row['budgets']['steps']=1;s.agents._save(row)
    original=deepcopy(row['messages'])
    ai,g,calls=runtime(monkeypatch,s,input_tokens=100,context=4096)
    monkeypatch.setattr('spl.personal.agents.count_prompt',count)
    monkeypatch.setattr('spl.personal.local_ai.count_prompt',count)
    monkeypatch.setattr(s.chats,'_profile',lambda _: {'context_tokens':262144})
    prepared=[]
    original_chat=ai.chat
    def chat(value,**kwargs):
        prepared.append(kwargs['prepare_messages'](ai,value))
        return original_chat(value,**kwargs)
    ai.chat=chat
    s.agents._model(row['id'])
    saved=s.agents._read(row['id'])
    assert len(calls)==1 and saved['state']=='succeeded'
    assert prepared==[calls[0]['messages']]
    assert saved['messages'][:-1]==original and saved['messages'][-1]['content']=='Saved answer.'
    assert calls[0]['messages'][-4:]==original[-4:]
    assert calls[0]['messages']!=original and saved['context_memory']
    assert saved['usage']['steps']==1 and saved['usage']['tool_calls']==0
    assert saved['token_holds'] and all(hold['end_confirmed'] for hold in saved['token_holds'].values())
    assert saved['budgets']['tokens']==131072
    assert saved['context_semantic_state']['state']=='fallback'
    assert saved['context_semantic_state']['reason']=='summary_budget_reserved_for_main_request'


def test_compaction_does_not_refill_an_exhausted_total_budget(python_service,monkeypatch):
    s,row,settings=prepare(python_service,monkeypatch)
    row['usage']['tokens']=row['budgets']['tokens']-1;s.agents._save(row)
    ai,g,calls=runtime(monkeypatch,s,input_tokens=100,context=4096)
    s.agents._loop(row['id'])
    saved=s.agents._read(row['id'])
    assert saved['state']=='budget_tokens' and not calls
    assert saved['usage']==row['usage'] and saved['budgets']==row['budgets']
    assert saved['messages']==row['messages'] and saved['end_confirmed']


def test_chat_request_projection_keeps_history_boundaries_in_canonical_run(python_service,monkeypatch):
    s,row,settings=prepare(python_service,monkeypatch,chat=True)
    old=[{'role':'user','content':'Original file constraints. '+('old '*5000)},
        {'role':'assistant','content':'Recorded earlier result, not a new request.'}]
    row['messages']=row['messages'][:1]+old+row['messages'][1:]
    row['chat_context'].update(history_lengths=[2],turn_start=3);s.agents._save(row)
    monkeypatch.setattr('spl.personal.local_ai.count_prompt',count)
    projected=project(s.chats,row,SimpleNamespace(loaded={'context_tokens':4096}),[])
    saved=s.agents._read(row['id'])
    assert saved['messages']==row['messages'] and saved['chat_context']['turn_start']==3
    assert projected['messages'][projected['chat_context']['turn_start']]==row['messages'][3]
    assert projected['messages'][-4:]==row['messages'][-4:]
    context=s.chats._read(row['chat_context']['conversation_id'])['context']
    assert context['dropped_turns']==0 and context['compacted_groups']>0 and context['compaction']['history_preserved']


def test_one_oversized_closed_tool_result_can_be_summarized_to_make_progress(python_service,monkeypatch):
    s,row,settings=prepare(python_service,monkeypatch)
    row['messages']=row['messages'][:2]+cycles(number=1,size=50000);s.agents._save(row)
    result=compact(s.agents,row,SimpleNamespace(loaded={'context_tokens':4096}),[],settings,counter=count)
    projected=restored(result)
    assert count(None,{'messages':projected['messages'],'tools':[]})<4096-512
    assert projected['messages'][-1]==row['messages'][1]
    assert not any(message.get('tool_calls') or message.get('role')=='tool' for message in projected['messages'])
    assert result['context_memory']['evidence']['compressed_messages']==2
    assert result['messages']==row['messages'] and result['usage']==row['usage']


def test_attachment_remains_on_exact_current_user_after_history_and_cycles_compaction(python_service,monkeypatch):
    s,row,settings=prepare(python_service,monkeypatch,chat=True)
    original_current=deepcopy(row['messages'][1])
    history=[deepcopy(original_current),{'role':'assistant','content':'An old different turn. '+('archive '*4000)}]
    row['messages']=row['messages'][:1]+history+row['messages'][1:]+[
        {'role':'user','content':'Repair only the last tool schema.'}]
    row['chat_context'].update(history_lengths=[2],turn_start=3)
    row['chat_input_media']=['authorized-current-file'];row['chat_input_metadata']={'authorized-current-file':{'filename':'full.csv'}}
    s.agents._save(row)
    monkeypatch.setattr('spl.personal.chat_attachments.target_for_profile',lambda *args:object())
    seen=[]
    def materialize(service,messages,scope,**kwargs):
        attached=[i for i,item in enumerate(messages) if item.get('attachments')]
        assert len(attached)==1
        anchor=attached[0]
        assert messages[anchor]['content']==original_current['content']
        assert messages[anchor+1:] and messages[-1]['content']=='Repair only the last tool schema.'
        assert scope==('agent',row['root_run_id'])
        assert messages[anchor]['attachments']==row['chat_input_media']
        seen.append(anchor)
        return messages
    monkeypatch.setattr('spl.personal.chat_media.materialize',materialize)
    result=compact(s.agents,row,SimpleNamespace(loaded={'context_tokens':4096}),[],settings,counter=count)
    projected=s.agents._input_messages(result,[])
    assert seen and projected[-1]['content']=='Repair only the last tool schema.'
    assert result['messages']==row['messages'] and result['chat_context']['turn_start']==3
    assert sum(bool(item.get('attachments')) for item in projected)==1


def large_input(service,row,raw,name):
    import hashlib
    from spl.personal.media import CHUNK_BYTES
    from spl.personal.validation import new_id
    owner=('owner',service.store.owner_id)
    upload=service.media.start({'operation_id':new_id(),'filename':name,'bytes':len(raw),'purpose':'chat_attachment'},owner)
    for offset in range(0,len(raw),CHUNK_BYTES):
        block=raw[offset:offset+CHUNK_BYTES]
        service.media.chunk(upload['id'],block,offset,hashlib.sha256(block).hexdigest(),owner)
    original=service.media.finish(upload['id'],hashlib.sha256(raw).hexdigest(),owner)
    ref=service.media.grant(original['media_ref'],owner,('agent',row['root_run_id']))['media_ref']
    row['chat_input_media']=[ref];row['chat_input_metadata']={ref:{'filename':name}}
    service.agents._save(row)
    return ref,original


@pytest.mark.parametrize('format',['csv','xlsx'])
def test_chat_agent_large_file_uses_bounded_named_view_and_keeps_complete_authorized_original(python_service,monkeypatch,format):
    from io import BytesIO
    import zipfile
    from .test_chat_documents import workbook
    s,row,settings=prepare(python_service,monkeypatch,chat=True)
    row['messages']=row['messages'][:2]
    if format=='csv':
        raw=b'application_id,dpd30\n'+b'1234567890,1\n'*1_400_000
    else:
        stream=BytesIO()
        with zipfile.ZipFile(stream,'w',compression=zipfile.ZIP_STORED) as archive:
            for key,value in workbook().items():archive.writestr(key,value)
            archive.writestr('retained-original.bin',b'p'*(17<<20))
        raw=stream.getvalue()
    name='full-source.'+format
    ref,original=large_input(s,row,raw,name)
    assert len(raw)>16<<20
    wire=s.agents._input_messages(s.agents._read(row['id']),[])
    text=wire[-1]['content'][-1]['text']
    assert ref in text and name in text
    assert len(text.encode())<=32768 and 'base64' not in text
    view=json.loads(text.split('<attachment-data>\n',1)[1].rsplit('\n</attachment-data>',1)[0])
    assert view['projection']['complete_dataset'] is False
    assert 'sample' in view['file_context_scope'] and view['columns']
    if format=='csv':assert [column['name'] for column in view['columns']][:2]==['application_id','dpd30']
    else:assert view['selected_sheet']=='Sales' and view['workbook']['sheets']
    assert s.agents._read(row['id'])['messages']==row['messages']
    receipt=s.agents._read(row['id'])['chat_attachment_delivery'][0]
    assert receipt['delivery']=='bounded_preview' and receipt['preparation']['format']=='file_view'
    assert receipt['bytes']==len(raw) and receipt['media_ref']==ref
    info=s.media.resolve(ref,('agent',row['root_run_id']))
    assert info['bytes']==len(raw) and info['sha256']==original['sha256']
    with s.media.opened(ref,('agent',row['root_run_id'])) as (stream,_):
        assert stream.read(16)==raw[:16]
        stream.seek(-16,2);assert stream.read()==raw[-16:]


def test_file_view_cancel_and_foreign_scope_fail_before_reading_original(python_service,monkeypatch):
    s,row,settings=prepare(python_service,monkeypatch,chat=True)
    row['messages']=row['messages'][:2]
    ref,original=large_input(s,row,b'application_id,dpd30\n1,0\n','authorized.csv')
    s.agents._input_messages(row,[])
    s.agents._update(row['id'],state='cancelling',stop_reason='cancelled')
    with pytest.raises(StopAgent) as stopped:s.agents._input_messages(s.agents._read(row['id']),[])
    assert stopped.value.state=='cancelled'
    second=deepcopy(row)
    from spl.personal.validation import new_id
    second['id']=new_id();second['root_run_id']=second['id'];second['state']='running';s.agents._save(second)
    from spl.personal.local_python.service import PythonFailure
    with pytest.raises(PythonFailure) as denied:s.agents._input_messages(second,[])
    assert denied.value.code=='media_scope_denied'
    assert s.media.resolve(ref,('agent',row['root_run_id']))['bytes']==original['bytes']


def test_remote_agent_projection_uses_same_memory_without_local_tokenizer_or_provider_call(python_service,monkeypatch):
    s,row,settings=prepare(python_service,monkeypatch,chat=True)
    # Remote admission deliberately counts text bytes conservatively. Leave
    # real room for the exact two 5 KiB receipts under that labelled estimate.
    row['chat_context']['settings']['context_tokens']=16384
    row['chat_context']['backend']='remote';s.agents._save(row)
    monkeypatch.setattr('spl.personal.local_ai.count_prompt',lambda *args:pytest.fail('Remote compaction called local tokenizer'))
    monkeypatch.setattr(s.chats,'remote_agent_runtime',lambda *args:pytest.fail('Projection sent data to provider'))
    result=project(s.chats,row,SimpleNamespace(loaded={'context_tokens':16384}),[])
    assert result['context_compaction']['input_estimated'] is True
    assert result['messages'][-4:]==row['messages'][-4:]
    assert result['messages'][result['chat_context']['turn_start']]==row['messages'][1]
    assert s.agents._read(row['id'])['messages']==row['messages']
    assert result['budgets']==row['budgets'] and result['usage']==row['usage']
    assert s.chats._read(row['chat_context']['conversation_id'])['context']['used']<16384-512
