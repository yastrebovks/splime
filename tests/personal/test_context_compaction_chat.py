"""Chat compaction preserves canonical history, latest input and native limits."""
from copy import deepcopy
import json
from threading import Event
from types import SimpleNamespace

import pytest

from spl.personal.chat import Conversations
from spl.personal.local_python.service import PythonFailure
from .test_conversations import conversations
from .test_chat_ui2 import js


def tokens(rows):
    return (len(json.dumps(rows,ensure_ascii=False).encode())+3)//4


def history():
    rows=[{'role':'system','content':'Keep original system instructions.'}]
    for n in range(10):
        rows.extend([{'role':'user','content':f'Constraint {n}: preserve project code ORCHID-{n}. '+('Repeated background. '*400)},
                     {'role':'assistant','content':f'Result {n}: measured value {n*17}; not a complete-file calculation. '+('Background explanation. '*400)}])
    rows.append({'role':'user','content':'Use ORCHID-0 and preserve the measured value. Do not run any tools.'})
    return rows


def test_automatic_projection_is_bounded_and_does_not_edit_saved_messages(conversations):
    x=conversations;c=x.create({'backend':'local','model':'cached'})
    raw=history();original=deepcopy(raw)
    saved=x._read(c['id']);saved['messages']=deepcopy(raw);x._save(saved)
    projected=x._trim(c['id'],raw,4096,512,tokens)
    assert tokens(projected)+512<=4096
    assert projected[0]==raw[0] and projected[-1]==raw[-1]
    assert x._read(c['id'])['messages']==original and raw==original
    assert sum('archived conversation evidence' in (row.get('content') or '') for row in projected)==1
    state=x._read(c['id'])
    assert state['context']['compacted_turns']>0 and state['context']['dropped_turns']==0
    assert state['context_memory']['evidence']['kind']=='lossy_extracts'
    assert not x.service.local_ai.calls


def test_restart_reuses_valid_memory_without_replay_or_recursive_summary(conversations):
    x=conversations;c=x.create({'backend':'local','model':'cached'});raw=history()
    first=x._trim(c['id'],raw,4096,512,tokens)
    checkpoint=deepcopy(x._read(c['id'])['context_memory'])
    reloaded=Conversations(x.service)
    again=reloaded._trim(c['id'],raw,4096,512,tokens)
    assert again==first and reloaded._read(c['id'])['context_memory']==checkpoint
    assert not x.service.local_ai.calls


def test_new_question_and_edited_archive_invalidate_exact_checkpoint(conversations):
    x=conversations;c=x.create({'backend':'local','model':'cached'});raw=history()
    x._trim(c['id'],raw,4096,512,tokens);before=x._read(c['id'])['context_memory']
    raw[-1]['content']='What was the result for ORCHID-7?'
    projected=x._trim(c['id'],raw,4096,512,tokens)
    after=x._read(c['id'])['context_memory']
    assert before['query_digest']!=after['query_digest'] and projected[-1]==raw[-1]
    raw[1]['content']='Revised exact decision: project MAPLE-91. '+('More background. '*500)
    x._trim(c['id'],raw,4096,512,tokens)
    assert x._read(c['id'])['context_memory']['source_digest']!=after['source_digest']


def test_latest_user_and_system_are_never_cut_to_make_summary_fit(conversations):
    x=conversations;c=x.create({'backend':'local','model':'cached'});raw=history()
    raw[-1]['content']='Current exact large request. '*3000
    before=deepcopy(raw)
    with pytest.raises(PythonFailure) as error:x._trim(c['id'],raw,4096,512,tokens)
    assert error.value.code=='chat_context_full' and raw==before
    assert error.value.details['native_input_tokens']+512>4096
    assert not x._read(c['id']).get('context_memory')


def test_saved_large_history_has_bounded_initial_transport_and_exact_accepted_input(conversations):
    x=conversations;c=x.create({'backend':'local','model':'cached'})
    raw=history()
    saved=x._read(c['id']);saved['messages']=[{**row,'state':'succeeded'} for row in raw[:-1]]
    from spl.personal.workload_limits import current
    x._save(saved);x.service._workload_limits={**current(x.service),'request_bytes':16384,'conversation_bytes':4<<20}
    sent=x.send(c['id'],{'text':raw[-1]['content']})
    payload,options=x.service.local_ai.calls[-1]
    assert len(json.dumps(payload['messages']).encode())<=16384
    assert payload['messages'][-1]['content']==raw[-1]['content']
    assert len(sent['messages'][-1]['accepted_request']['messages'])==len(raw)
    assert callable(options['prepare_messages'])


def test_large_current_input_can_shorten_reply_before_refusing_finite_window(conversations,monkeypatch):
    x=conversations;c=x.create({'backend':'local','model':'cached'})
    original_settings=deepcopy(c['settings'])
    monkeypatch.setattr('spl.personal.local_ai.count_prompt',lambda *_:3000)
    x.send(c['id'],{'text':'Preserve this current input exactly.'})
    payload,options=x.service.local_ai.calls[-1]
    ai=SimpleNamespace(loaded={'context_tokens':4096},cancels={},guards={},stopping=Event(),
        count_prepared_prompt=lambda *_:3000)
    options['prepare_inputs'](ai,payload)
    projected=options['prepare_messages'](ai,payload)
    assert projected==[{'role':'user','content':'Preserve this current input exactly.'}]
    assert 0<payload['max_tokens']<original_settings['max_tokens']
    assert payload['max_tokens']+3000<=4096
    assert x._read(c['id'])['settings']==original_settings


def test_context_notice_and_partial_file_view_are_distinct_safe_service_messages():
    js(r'''const {contextNotice}=await import(ROOT_URI+'/context-memory-ui.js');
const c={notice:'Exact excerpts <script>bad()</script>',compaction:{compressed_groups:4}},before=JSON.stringify(c),h=contextNotice(c,{key:'chat:c:context'});
if(!h.includes('Context kept compact')||!h.includes('chat-service-info')||!h.includes('class="chat-extras context-memory-details"')||!h.includes('No extra model request')||h.includes('<script>')||!h.includes('&lt;script&gt;')||JSON.stringify(c)!==before)throw Error('Context notice lost attribution, styled native disclosure or escaping');
if(contextNotice({notice:''})!=='')throw Error('Empty context produced clutter');
const {fileDelivery}=await import(ROOT_URI+'/chat-file-status.js');
const m={native_dispatch_started:true,attachment_delivery:[{filename:'large <dataset>.xlsx',media_type:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',delivery:'bounded_preview',warnings:['50 sampled rows; full file retained.']}]};
const f=fileDelivery(m,{id:'c',backend:'local',model:'m'});
if(!f.includes('File context is limited')||!f.includes('not a complete-file analysis')||!f.includes('Bounded file overview included')||!f.includes('chat-service-warning')||f.includes('<dataset>'))throw Error('Partial file view presented as complete or unsafe');''')


def test_settings_explain_finite_auto_limit_and_manual_window_without_new_permissions():
    js(r'''const {settingsPanel}=await import(ROOT_URI+'/chat-settings.js');const s={context_tokens:8192,max_tokens:2048,automatic_tokens:true,temperature:.7,top_p:.9,stop:[]};
const h=settingsPanel({id:'c',backend:'local',model:'m',system_prompt:''},{settings:s,defaults:s,maximum_context:262144,plan:{}},s);
if(!h.includes('32,768 tokens')||!h.includes('Earlier history is condensed')||!h.includes('Exact history and original files stay saved')||!h.includes('data-chat-setting="automatic_tokens"'))throw Error('Automatic cap or original file/history behavior unclear');''')


def test_standalone_agent_compaction_is_visible_without_fabricating_model_text():
    js(r'''const {agentResponseProgress}=await import(ROOT_URI+'/agent-responses-ui.js');
const row={id:'run',state:'running',trace:[{seq:4,type:'context_compacted',notice:'Exact excerpts <old data> kept; no execution repeated.'}],model_responses:[]},before=JSON.stringify(row);
const result=agentResponseProgress(row,{runId:'run'});
if(!result.html.includes('Context kept compact')||!result.html.includes('chat-service-info')||!result.html.includes('&lt;old data&gt;')||result.html.includes('<old data>')||result.responseCount!==0||result.hasText||JSON.stringify(row)!==before)throw Error('Compaction service event absent or shown as a model reply');''')
