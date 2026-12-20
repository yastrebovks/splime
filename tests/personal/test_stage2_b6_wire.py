"""B6 native option fidelity and strict tool-output parsing, actual loopback wire."""
import time
import pytest
from .test_local_python import python_service
from .test_stage2_b3_wire import native_wire
from spl.personal.local_python.service import PythonFailure
SCHEMA={'type':'object','additionalProperties':False,'required':['x'],'properties':{'x':{'type':'integer'}}}
TOOL={'type':'function','function':{'name':'record','description':'Record x','parameters':SCHEMA}}
def finish(ai,**kw):
    options=kw.pop('options',{})
    g=ai.chat({'profile_id':'qwen3.5-4b','session_id':'api-options','messages':[{'role':'user','content':'Return a note.'}],
        'tools':[],'max_tokens':64,'cache':False,**kw},options=options)
    deadline=time.monotonic()+5
    while g['state'] not in {'succeeded','failed','unknown','cancelled'}:
        assert time.monotonic()<deadline,g
        time.sleep(.01);g=ai.generation(g['id'])
    return g

def test_chat_preserves_sampling_and_tool_selection_at_native_wire(native_wire):
    ai,wire=native_wire;g=finish(ai,tools=[TOOL],options={'temperature':.2,'top_p':.8,'stop':['halt'],'tool_choice':'none','parallel_tool_calls':False})
    assert g['state']=='succeeded' and g['request_end_confirmed'] and len(wire['requests'])==1
    request=wire['requests'][0]
    for k,v in {'temperature':.2,'top_p':.8,'stop':['halt'],'tool_choice':'none','parallel_tool_calls':False}.items():assert request[k]==v

@pytest.mark.parametrize('options',[{'temperature':True},{'temperature':float('nan')},{'top_p':0},{'stop':['']},{'parallel_tool_calls':1},{'allow_length':'yes'},{'model_path':'/private/no'}])
def test_invalid_native_options_have_no_accepted_generation(native_wire,options):
    ai,wire=native_wire
    with pytest.raises(PythonFailure):finish(ai,options=options)
    assert not wire['requests'] and not ai.generations

def test_plain_length_is_an_explicit_api_finish_but_structured_length_still_fails(native_wire):
    ai,wire=native_wire;wire['finish']='length'
    plain=finish(ai,options={'allow_length':True})
    assert plain['state']=='succeeded' and plain['finish_reason']=='length' and plain['request_end_confirmed']
    structured=finish(ai,options={'allow_length':True},schema={'type':'object','additionalProperties':False,'required':['color'],'properties':{'color':{'type':'string'}}})
    assert structured['state']=='failed' and structured['request_end_confirmed']
    assert len(wire['requests'])==2

def test_required_tool_missing_is_a_known_failure_without_retry(native_wire):
    ai,wire=native_wire;g=finish(ai,tools=[TOOL],options={'tool_choice':'required'})
    assert g['state']=='failed' and g['request_end_confirmed'] and len(wire['requests'])==1
    assert g['error_code']=='tool_choice_not_honored'

def test_duplicate_json_tool_arguments_are_refused_without_retry(native_wire):
    ai,wire=native_wire;wire.update(finish='tool_calls',calls=[{'index':0,'id':'call-one','function':{'name':'record','arguments':'{"x":1,"x":2}'}}])
    g=finish(ai,tools=[TOOL])
    assert g['state']=='failed' and g['request_end_confirmed'] and len(wire['requests'])==1
    assert g['error_code']=='tool_arguments_invalid'

def test_a_required_exact_tool_cannot_be_replaced_by_prose(native_wire):
    from spl.personal.model_api_http import chat_value
    value,stream,include_usage=chat_value({'model':'qwen3.5-4b','messages':[{'role':'user','content':'A note'}],
        'tools':[TOOL,{'type':'function','function':{**TOOL['function'],'name':'other'}}],
        'tool_choice':{'type':'function','function':{'name':'record'}}},'connection')
    assert [t['function']['name'] for t in value['tools']]==['record']
    assert value['generation_options']['tool_choice']=='required' and not stream and not include_usage


def test_queued_cancellation_does_not_query_the_human_queue_description(native_wire,monkeypatch):
    ai,wire=native_wire;original=ai._queue_reason
    with ai.request_lock:
        g=ai.chat({'profile_id':'qwen3.5-4b','session_id':'cancel-no-description','messages':[{'role':'user','content':'A note'}],
            'tools':[],'max_tokens':32,'cache':False})
        def unavailable(*args):pytest.fail('Cancellation must set its event without reading the queue-description DB')
        monkeypatch.setattr(ai,'_queue_reason',unavailable)
        try:
            stopped=ai.cancel(g['id']);assert stopped['state']=='cancelling'
        finally:monkeypatch.setattr(ai,'_queue_reason',original)
    deadline=time.monotonic()+3
    while stopped['state']!='cancelled':
        assert time.monotonic()<deadline,stopped
        time.sleep(.01);stopped=ai.generation(g['id'])
    assert stopped['request_end_confirmed'] and not wire['requests']


@pytest.mark.parametrize('end_confirmed',[True,False])
def test_cancellation_after_last_chunk_requires_end(native_wire,monkeypatch,end_confirmed):
    from threading import Event
    from spl.personal.model_catalog import ModelError
    ai,wire=native_wire
    waiting,end_allowed=Event(),Event()
    original=ai._json
    def native(method,path,*args,**kwargs):
        if method=='GET' and path=='/slots':
            waiting.set()
            assert end_allowed.wait(3),'Test did not release native END'
            if not end_confirmed:raise ModelError('native_end_unproven')
        return original(method,path,*args,**kwargs)
    monkeypatch.setattr(ai,'_json',native)
    g=ai.chat({'profile_id':'qwen3.5-4b','session_id':'cancel-before-end','messages':[{'role':'user','content':'A note'}],
        'tools':[],'max_tokens':64,'cache':False})
    try:
        assert waiting.wait(3),'Generation did not reach native END verification'
        stopped=ai.cancel(g['id'])
        assert stopped['state']=='cancelling' and not stopped['request_end_confirmed']
    finally:end_allowed.set()
    ai.threads[g['id']].join(3)
    assert not ai.threads[g['id']].is_alive()
    stopped=ai.generation(g['id'])
    assert stopped['state']==('cancelled' if end_confirmed else 'unknown'),stopped
    assert stopped['request_end_confirmed'] is end_confirmed
    assert len(wire['requests'])==1 and ai.slots[0]['busy'] is not end_confirmed


def test_api_context_overflow_is_a_known_predispatch_failure(native_wire):
    ai,wire=native_wire;ai.loaded['context_tokens']=4096
    g=finish(ai,max_tokens=4096,options={'check_context':True})
    assert g['state']=='failed' and g['request_end_confirmed'] and not g['native_dispatch_started']
    assert g['error_code']=='context_length_exceeded' and not wire['requests']


def test_known_predispatch_failure_keeps_its_reason_code(native_wire,monkeypatch):
    ai,wire=native_wire;ai.loaded=None
    def refuse(*args,**kwargs):raise PythonFailure('model_capacity',409,'This model will not fit this computer.')
    monkeypatch.setattr(ai,'load',refuse)
    g=ai.chat({'profile_id':'qwen3.5-4b','session_id':'capacity-code','messages':[{'role':'user','content':'A note'}],
        'tools':[],'max_tokens':32,'cache':False})
    deadline=time.monotonic()+3
    while g['state'] not in {'failed','unknown'}:
        assert time.monotonic()<deadline,g
        time.sleep(.01);g=ai.generation(g['id'])
    assert g['state']=='failed' and g['request_end_confirmed'] and not g['native_dispatch_started']
    assert g['error_code']=='model_capacity' and not wire['requests']


def test_native_tool_finish_without_tool_data_is_a_known_failure(native_wire):
    ai,wire=native_wire;wire['finish']='tool_calls'
    g=ai.chat({'profile_id':'qwen3.5-4b','session_id':'missing-tool-data','messages':[{'role':'user','content':'A note'}],
        'tools':[TOOL],'max_tokens':64,'cache':False})
    deadline=time.monotonic()+3
    while g['state'] not in {'failed','succeeded','unknown'}:
        assert time.monotonic()<deadline,g
        time.sleep(.01);g=ai.generation(g['id'])
    assert g['state']=='failed' and g['request_end_confirmed'] and len(wire['requests'])==1
    assert g['error_code']=='native_tool_calls_missing'


def test_failed_native_thread_start_records_known_end_before_dispatch(native_wire,monkeypatch):
    from threading import Thread
    from spl.personal import local_ai
    ai,wire=native_wire
    class Unavailable(Thread):
        def start(self):raise RuntimeError('controlled thread creation failure')
    monkeypatch.setattr(local_ai,'Thread',Unavailable)
    try:
        with pytest.raises(RuntimeError,match='controlled thread creation failure') as error:
            ai.chat({'profile_id':'qwen3.5-4b','session_id':'thread-unavailable','messages':[{'role':'user','content':'A note'}],
                'tools':[],'max_tokens':32,'cache':False})
        assert isinstance(error.value,PythonFailure) and error.value.code=='request_thread_unavailable'
        assert error.value.public_message=='The model request could not start.'
        assert len(ai.generations)==1 and not wire['requests']
        g=ai.generation(next(iter(ai.generations)))
        assert g['state']=='failed' and g['request_end_confirmed'] and not g['native_dispatch_started']
        assert not ai.threads and g['input_tokens']==g['output_tokens']==0
        assert g['id'] not in ai.cancels
    finally:ai.threads.clear()  # Baseline RED has an unstarted thread; no native effect exists.


@pytest.mark.parametrize('text,finish,reasoning', [('', 'stop', ''), ('', 'length', 'Thinking without a final answer'), ('bad JSON', 'stop', '')])
def test_invalid_final_has_permanent_raw_prompt_and_slot_diagnostic(native_wire,text,finish,reasoning):
    ai,wire=native_wire;wire.update(text=text,finish=finish,reasoning=reasoning)
    kw={'schema':{'type':'object','additionalProperties':False,'required':['value'],'properties':{'value':{'type':'string'}}}} if text=='bad JSON' else {}
    g=globals()['finish'](ai,**kw)
    assert g['state']=='failed' and g['request_end_confirmed']
    d=g['diagnostic'];raw=d['raw_response']
    assert raw['text']==text and raw['finish_reason']==finish and raw['reasoning']==reasoning
    assert raw['usage']=={'prompt_tokens':3,'completion_tokens':7} and raw['tool_calls']==[]
    assert d['rendered_prompt']=='bounded prompt' and d['slot_id']==0
    assert d['slot_state']==[{'id':0,'is_processing':False}]


def test_invalid_native_tool_keeps_original_arguments_string(native_wire):
    ai,wire=native_wire;wire.update(text='',finish='tool_calls',calls=[{'index':0,'id':'one','function':{'name':'record','arguments':'{"x":"wrong"}'}}])
    g=finish(ai,tools=[TOOL]);assert g['state']=='failed'
    assert g['diagnostic']['raw_response']['tool_calls'][0]['arguments']=='{"x":"wrong"}'


def test_malformed_usage_is_failed_with_raw_data_instead_of_stranding_the_slot(native_wire):
    ai,wire=native_wire;wire['usage']=['invalid usage shape']
    g=finish(ai)
    assert g['state']=='failed' and g['request_end_confirmed'] and g['error_code']=='runtime_protocol_error'
    assert g['diagnostic']['raw_response']['usage']==wire['usage']
    assert g['diagnostic']['rendered_prompt']=='bounded prompt'
    assert g['diagnostic']['slot_before']['id']==0


def test_nonfinite_native_json_is_failed_and_preserved_as_raw_text(native_wire):
    ai,wire=native_wire;wire['usage']={'prompt_tokens':3,'completion_tokens':float('nan')}
    g=finish(ai)
    assert g['state']=='failed' and g['request_end_confirmed'] and g['error_code']=='runtime_protocol_error'
    assert 'NaN' in g['diagnostic']['raw_line']
    assert g['diagnostic']['rendered_prompt']=='bounded prompt'


@pytest.mark.parametrize('path,status,message,code,category',[
    ('/apply-template',500,'image input is not supported - hint: if this is unexpected, you may need to provide the mmproj','model_image_input_unavailable','image_input_unavailable'),
    ('/v1/chat/completions/input_tokens',400,'unsupported content[].type','model_input_type_unsupported','input_type_unsupported'),
    ('/v1/chat/completions',400,'unsupported content[].type','model_input_type_unsupported','input_type_unsupported'),
])
def test_real_native_http_refusal_preserves_closed_reason_and_confirmed_end(native_wire,path,status,message,code,category):
    import json
    ai,wire=native_wire
    wire['errors']={path:(status,{'message':message,'type':'invalid_request_error' if status==400 else 'server_error'})}
    parts=[{'type':'text','text':'Inspect this file.'},{'type':'image_url','image_url':{'url':'data:image/png;base64,cHJpdmF0ZS1maWxlLWJ5dGVz'}}]
    g=finish(ai,messages=[{'role':'user','content':parts}],options={'check_context':True})
    assert g['state']=='failed' and g['request_end_confirmed'] and g['error_code']==code
    assert g['error_details']['http_status']==status and g['error_details']['endpoint']==path
    assert g['error_details']['category']==category and g['diagnostic']['native_protocol']==g['error_details']
    assert g['error_details']['native_message']==message
    assert g['native_dispatch_started'] is (path=='/v1/chat/completions')
    assert ('projector' in g['error']) if category=='image_input_unavailable' else ('content type' in g['error'])
    assert 'cHJpdmF0ZS1maWxlLWJ5dGVz' not in json.dumps(g['error_details'])
    assert not wire['requests'] and not ai.slots[0]['busy']


@pytest.mark.parametrize('native_message',[
    'image input is not supported - hint: if this is unexpected, you may need to provide the mmproj\nrequest=data:image/png;base64,PRIVATE_BODY Bearer PRIVATE_KEY /Users/private/file',
    'Request body contains data:image/png;base64,PRIVATE_BODY Authorization: Bearer PRIVATE_KEY /Users/private/file',
])
def test_native_error_messages_never_echo_request_credentials_or_paths(native_wire,native_message):
    import json
    from spl.personal.model_catalog import ModelError
    ai,wire=native_wire
    wire['errors']={'/apply-template':(500,{'message':native_message,'type':'server_error','request_body':'PRIVATE_BODY','api_key':'PRIVATE_KEY'})}
    with pytest.raises(ModelError) as error:ai._json('POST','/apply-template',{'messages':[{'role':'user','content':'PRIVATE_BODY'}]})
    projected=json.dumps({'public_message':error.value.public_message,'details':error.value.details})
    assert 'HTTP' in projected or 'projector' in projected
    assert all(secret not in projected for secret in ('PRIVATE_BODY','PRIVATE_KEY','/Users/private','data:image/','Authorization:'))
    assert len(projected)<2048


def test_chat_details_exposes_actual_projector_failure_from_native_http(native_wire,monkeypatch):
    from .test_chat_files import upload,png
    ai,wire=native_wire;s=ai.service
    monkeypatch.setattr(s.local_ai,'model',lambda _: {'state':'ready','hash_verified':True,
        'task_components':{'projector':str(ai.root/'wire-fixture-mmproj.gguf')}})
    wire['errors']={'/v1/chat/completions/input_tokens':(500,{'message':'image input is not supported - hint: if this is unexpected, you may need to provide the mmproj','type':'server_error'})}
    c=s.chats.create({'backend':'local','model':'qwen3.5-4b'})
    # Match the fixture's already admitted CPU runtime, rather than requesting
    # a different owner placement while testing a native preparation refusal.
    c['settings'].update(ai.loaded['configuration']);c['settings']['max_tokens']=64
    c['context_window']=ai.loaded['context_tokens'];s.chats._save(c)
    obj=upload(s.media,png(),'neutral-image.png',('owner',s.store.owner_id))
    c=s.chats.send(c['id'],{'text':'','attachments':[obj['media_ref']]})
    deadline=time.monotonic()+5
    while c['active']:
        assert time.monotonic()<deadline,c
        time.sleep(.01);c=s.chats.get(c['id'])
    message=c['messages'][-1]
    details=s.chats.message_details(c['id'],message['id'])['diagnostics']
    assert message['state']=='failed' and message['end_confirmed'] and message['content']==''
    assert details['error_code']=='model_image_input_unavailable' and 'matching vision projector' in details['cause']
    assert details['error_details']['http_status']==500 and details['error_details']['category']=='image_input_unavailable'
    assert details['native_diagnostic']['native_protocol']==details['error_details']
    assert details['native_dispatch_started'] is False and details['phase']=='preparation' and not wire['requests']


@pytest.mark.parametrize('installed',[
    {'state':'ready'},
    {'state':'ready','hash_verified':True},
    {'state':'ready','hash_verified':False,'task_components':{'projector':'unverified-mmproj.gguf'}},
])
def test_chat_catalogue_vision_without_verified_projector_prepares_text(native_wire,monkeypatch,installed):
    import base64,json
    from .test_chat_files import upload,png
    ai,wire=native_wire;s=ai.service
    monkeypatch.setattr(s.local_ai,'model',lambda _: installed)
    wire['errors']={'/v1/chat/completions/input_tokens':(500,{'message':'image input is not supported','type':'server_error'})}
    prepared=[];raw=png()
    def document(service,content,name,kind,**kw):
        assert service is s and content==raw and name=='neutral-image.png' and kind=='image/png'
        prepared.append(name)
        return {'text':'Recognized attachment text.','receipt':{'format':'image','pages':1,'ocr_pages':[1],'warnings':[]}}
    monkeypatch.setattr('spl.personal.chat_preparation.prepare',document)
    c=s.chats.create({'backend':'local','model':'qwen3.5-4b'})
    c['settings'].update(ai.loaded['configuration']);c['settings']['max_tokens']=64
    c['context_window']=ai.loaded['context_tokens'];s.chats._save(c)
    scope=('owner',s.store.owner_id)
    obj=upload(s.media,raw,'neutral-image.png',scope)
    c=s.chats.send(c['id'],{'text':'','attachments':[obj['media_ref']]})
    deadline=time.monotonic()+5
    while c['active']:
        assert time.monotonic()<deadline,c
        time.sleep(.01);c=s.chats.get(c['id'])
    message=c['messages'][-1]
    assert message['state']=='succeeded' and message['end_confirmed'] and message['native_dispatch_started']
    assert prepared==['neutral-image.png'] and len(wire['requests'])==1 and not ai.slots[0]['busy']
    parts=[part for row in wire['requests'][0]['messages'] if isinstance(row.get('content'),list) for part in row['content']]
    assert parts and all(part['type']=='text' for part in parts)
    assert any('Recognized attachment text.' in part['text'] for part in parts)
    assert base64.b64encode(raw).decode() not in json.dumps(wire['requests'])
    receipt,=message['attachment_delivery']
    assert receipt['delivery']=='extracted_text' and receipt['original_included'] is False
    with s.media.opened(obj['media_ref'],scope) as (stream,_):assert stream.read()==raw


def test_native_error_metadata_type_is_not_trusted(native_wire):
    from spl.personal.model_catalog import ModelError
    ai,wire=native_wire
    wire['errors']={'/apply-template':(400,{'message':'unsupported content[].type','type':{'untrusted':'PRIVATE_KEY'}})}
    with pytest.raises(ModelError) as error:ai._json('POST','/apply-template',{'messages':[]})
    assert error.value.code=='model_input_type_unsupported' and error.value.details['native_error_type'] is None
    assert 'PRIVATE_KEY' not in str(error.value.details)
