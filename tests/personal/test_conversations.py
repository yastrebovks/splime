from types import SimpleNamespace
from copy import deepcopy
import pytest
from spl.personal.chat import Conversations, endpoint
from spl.personal.experience import Experience
from spl.personal.local_python.service import PythonFailure

class Local:
    def __init__(self):self.record={};self.calls=[]
    def profile(self,id):return {'id':id,'revision':'fixture-r1','kind':'chat','engine':{'id':'llama.cpp'}}
    def model(self,id):return {'state':'ready'}
    def chat(self,payload,**kw):
        self.calls.append((deepcopy(payload),kw))
        self.record={'id':'generation','profile_id':payload['profile_id'],'state':'queued','text':'','request_end_confirmed':False}
        kw['on_accepted'](self.record)
        return self.record
    def generation(self,id):return deepcopy(self.record)
    def cancel(self,id):self.record['state']='cancelling';return self.record

@pytest.fixture
def conversations(store):
    local=Local()
    service=SimpleNamespace(store=store,local_ai=local,local_python=SimpleNamespace(_mutation=lambda:None),host=SimpleNamespace(policy=lambda:{'limits':{'model_context_tokens':4096}}))
    service.experience=Experience(service)
    return Conversations(service)

def test_local_messages_persist_and_stop_does_not_claim_end(conversations):
    x=conversations;c=x.create({'backend':'local','model':'cached','system_prompt':'Be brief'})
    c=x.send(c['id'],{'text':'Remember Juniper'})
    assert c['active']=='generation'
    assert x.service.local_ai.calls[0][0]['tools']==[]
    assert x.stop(c['id'])['messages'][-1]['state']=='cancelling'
    assert not x.get(c['id'])['messages'][-1]['end_confirmed']
    x.service.local_ai.record.update(state='cancelled',request_end_confirmed=True)
    c=x.get(c['id']);assert not c['active'] and c['messages'][-1]['end_confirmed']
    c=x.send(c['id'],{'text':'New text','edit_last':True})
    assert c['messages'][0]['content']=='New text' and len(c['messages'])==2
    assert x._read(c['id'])['messages'][0]['content']=='New text'

def test_unknown_generation_is_not_false_cancelled(conversations):
    x=conversations;c=x.create({'backend':'local','model':'cached'})
    x.send(c['id'],{'text':'Hello'})
    x.service.local_ai.record.update(state='unknown',request_end_confirmed=False)
    assert x.get(c['id'])['messages'][-1]['state']=='unknown'
    assert not x.get(c['id'])['messages'][-1]['end_confirmed']

def test_context_compacts_oldest_whole_turn_preserves_saved_history(conversations):
    x=conversations;c=x.create({'backend':'local','model':'cached'})
    messages=[{'role':'system','content':'rules'},{'role':'user','content':'old'*6000},{'role':'assistant','content':'old'*2000},{'role':'user','content':'new'}]
    result=x._trim(c['id'],messages,4096,512,lambda rows:sum(len(m['content']) for m in rows))
    assert result[0]==messages[0] and result[-1]==messages[-1]
    assert len(result)==3 and 'archived conversation evidence' in result[1]['content']
    assert x.get(c['id'])['context']['compacted_turns']==1
    assert x.get(c['id'])['context']['dropped_turns']==0
    assert 'extracts' in x.get(c['id'])['context']['notice']
    assert len(messages)==4
    with pytest.raises(PythonFailure,match='chat_context_full'):
        x._trim(c['id'],[{'role':'user','content':'a'*200}],150,30,lambda rows:sum(len(m['content']) for m in rows))


@pytest.mark.parametrize('estimated',[False,True])
def test_minimum_input_context_failure_explains_files_and_records_the_actual_count(conversations,estimated):
    x=conversations;c=x.create({'backend':'local','model':'cached'})
    messages=[{'role':'system','content':'Keep these instructions.'},
              {'role':'user','content':'Summarize this file.','attachments':['scoped-file-ref']}]
    original=deepcopy(messages);counts=[]
    def count(rows):counts.append(deepcopy(rows));return 3264
    with pytest.raises(PythonFailure) as caught:x._trim(c['id'],messages,4096,1365,count,estimated=estimated)
    error=caught.value
    assert error.code=='chat_context_full'
    assert 'attachments' in error.public_message and 'reserved for the reply' in error.public_message
    assert 'Increase the chat context' in error.public_message and 'retry with saved settings' in error.public_message
    assert 'start a new chat' not in error.public_message
    assert error.details=={'context_tokens':4096,'reserved_output_tokens':1365,'input_budget_tokens':2731,
                           'native_input_tokens':None if estimated else 3264,
                           'estimated_input_tokens':3264 if estimated else None,
                           'attachments_included':True,'limit':'context_tokens'}
    assert counts==[original] and messages==original and x._read(c['id'])['messages']==[]


def test_minimum_input_byte_guard_never_invents_a_native_token_count(conversations):
    x=conversations;c=x.create({'backend':'local','model':'cached'})
    x.service._workload_limits={'request_bytes':1024}
    messages=[{'role':'system','content':'Original rules.'},{'role':'user','content':'x'*1024}]
    original=deepcopy(messages)
    with pytest.raises(PythonFailure) as caught:
        x._trim(c['id'],messages,4096,1365,lambda rows:pytest.fail('Byte guard must run before native counting.'))
    error=caught.value
    assert error.code=='chat_context_full' and 'request size limit' in error.public_message
    assert 'parsing and transport budgets in Resources' in error.public_message and 'start a new chat' not in error.public_message
    assert error.details=={'context_tokens':4096,'reserved_output_tokens':1365,'input_budget_tokens':2731,
                           'native_input_tokens':None,'estimated_input_tokens':None,
                           'attachments_included':False,'limit':'request_bytes'}
    assert messages==original and x._read(c['id'])['messages']==[]


def test_remote_context_refusal_keeps_budget_details_without_provider_dispatch(conversations,monkeypatch):
    from threading import Event
    x=conversations;c=x.create({'backend':'local','model':'cached'})
    sent=x.send(c['id'],{'text':'Short input.'});request=sent['active']
    details={'context_tokens':4096,'reserved_output_tokens':1365,'input_budget_tokens':2731,
             'native_input_tokens':None,'estimated_input_tokens':4000,'attachments_included':True,'limit':'context_tokens'}
    def prepare():
        error=PythonFailure('chat_context_full',422,'The attachments exceed the available input budget.')
        error.details=deepcopy(details);raise error
    monkeypatch.setattr(x,'_connection',lambda *a,**kw:pytest.fail('Context refusal must not contact a provider.'))
    record={'cancel':Event(),'connection':None,'prepare_messages':prepare}
    x.remote[request]=record
    x._remote(c['id'],request,{},[],1365,record)
    saved=x._read(c['id']);message=saved['messages'][-1]
    assert saved['active'] is None and message['state']=='failed' and message['end_confirmed']
    assert message['error_code']=='chat_context_full' and message['error_details']==details
    assert request not in x.remote and record['connection'] is None

def test_provider_url_never_embeds_a_key_or_follows_plain_http_remote():
    for url in ['https://key@example.org','https://example.org/?api_key=secret','http://example.org/v1','file:///tmp/key','https://example.org/#key']:
        with pytest.raises(PythonFailure):endpoint(url)
    assert endpoint('http://127.0.0.1:8999/v1')[1]=='/v1'
    assert endpoint('https://example.org')[1]=='/v1'

def test_remote_https_reuses_the_sdk_verified_ca_context(monkeypatch):
    import ssl
    from spl.personal import chat
    from spl._http import verified_https_context
    captured={}
    def connection(*args,**kwargs):
        captured.update(kwargs);return object()
    monkeypatch.setattr(chat.http.client,'HTTPSConnection',connection)
    Conversations.__new__(Conversations)._connection({'base_url':'https://example.org/v1'})
    context=captured['context']
    assert context is verified_https_context()
    assert context.check_hostname and context.verify_mode==ssl.CERT_REQUIRED

def test_provider_removal_deletes_secret_and_keeps_old_messages_readable(store):
    from types import SimpleNamespace
    class Secrets:
        def __init__(self):self.values={}
        def put(self,label,value):self.values['ref']=value;return 'ref'
        def delete(self,ref):self.values.pop(ref)
    secrets=Secrets();service=SimpleNamespace(store=store,mcp=SimpleNamespace(secrets=secrets),local_python=SimpleNamespace(_mutation=lambda:None),host=SimpleNamespace(policy=lambda:{'limits':{}}))
    service.experience=Experience(service)
    chats=Conversations(service)
    p=chats.add_provider({'name':'Fixture','base_url':'https://example.org','api_key':'test-key'})
    c=chats.create({'backend':'remote','provider_id':p['id'],'model':'fixture'})
    c['messages']=[{'id':__import__('uuid').uuid4().hex,'role':'user','content':'Keep this message'}];chats._save(c)
    assert chats.delete_provider(p['id'])['deleted'] and not secrets.values
    assert chats.get(c['id'])['provider_removed'] and chats.get(c['id'])['messages'][0]['content']=='Keep this message'
    with pytest.raises(PythonFailure) as exc:chats.send(c['id'],{'text':'No provider'})
    assert exc.value.code=='provider_required'

def test_continue_is_a_system_action_in_saved_history_and_export(conversations):
    x=conversations;c=x.create({'backend':'local','model':'tiny'})
    x.send(c['id'],{'text':'Explain this'})
    x.service.local_ai.record.update(state='succeeded',text='A partial answer',finish_reason='length',request_end_confirmed=True)
    assert x.get(c['id'])['messages'][-1]['state']=='length_limit'
    continued=x.send(c['id'],{'continue':True})
    assert continued['messages'][-2]['action']=='continue'
    assert x.service.local_ai.calls[-1][0]['messages'][-1]['role']=='user'
    assert 'Do not repeat its last sentence' in x.service.local_ai.calls[-1][0]['messages'][-1]['content']
    exported=x.export(c['id'])['content']
    assert '## Action\n\nContinued response' in exported
    assert '## User\n\nContinue immediately' not in exported


@pytest.mark.parametrize('saved_defaults,explicit_context,expected_context',[
    (None,None,32768),
    ({'temperature':.23},None,32768),
    ({'context_tokens':8192,'temperature':.23},None,8192),
    (None,8192,8192),
    ({'context_tokens':16384,'temperature':.23},8192,8192),
])
def test_new_local_chat_inherits_resource_context_without_overwriting_owner_choices(
        conversations,monkeypatch,saved_defaults,explicit_context,expected_context):
    from spl.personal.experience import Experience
    x=conversations
    monkeypatch.setattr(x.service.host,'policy',lambda:{'limits':{'model_context_tokens':32768}})
    monkeypatch.setattr(x.service.local_ai,'profile',lambda _: {'id':'cached','kind':'chat','context_tokens':65536})
    x.service.experience=Experience(x.service)
    if saved_defaults is not None:
        x.service.experience.write('chat-default:local::cached',saved_defaults)
    request={'backend':'local','model':'cached'}
    if explicit_context is not None:request['context_window']=explicit_context
    chat=x.create(request)
    assert chat['settings']['context_tokens']==chat['context_window']==chat['context']['window']==expected_context
    assert x._read(chat['id'])['settings']['context_tokens']==expected_context
    assert chat['settings']['temperature']==(.23 if saved_defaults is not None else .7)
    assert x.service.local_ai.calls==[]
    assert x.service.experience.read('chat-default:local::cached',None)==saved_defaults


def test_new_agent_chat_inherits_resource_context_without_changing_approved_authority(conversations,monkeypatch):
    from spl.personal.experience import Experience
    x=conversations
    monkeypatch.setattr(x.service.host,'policy',lambda:{'limits':{'model_context_tokens':32768}})
    monkeypatch.setattr(x.service.local_ai,'profile',lambda _: {'id':'cached','kind':'chat','context_tokens':65536})
    x.service.experience=Experience(x.service)
    approved={'id':'approved-version','agent_id':'approved-family','state':'approved','version':3,'name':'Analyst',
              'definition':{'model_profile':'cached','max_output_tokens':8192,'budgets':{'tokens':262144,'steps':20,'tool_calls':16}}}
    original=deepcopy(approved)
    x.service.agents=SimpleNamespace(get=lambda _:deepcopy(approved))
    chat=x.create({'backend':'local','model':'ignored-by-pinned-agent','agent_id':approved['id']})
    assert chat['model']=='cached' and chat['agent_id']==approved['id'] and chat['agent_version']==3
    assert chat['settings']['context_tokens']==32768
    assert chat['turn_budget']==approved['definition']['budgets']
    assert approved==original and x.service.local_ai.calls==[]


@pytest.mark.parametrize('saved_defaults,explicit_context,expected_context',[
    (None,None,8192),
    ({'context_tokens':16384,'temperature':.23},None,16384),
    ({'context_tokens':16384,'temperature':.23},65536,65536),
])
def test_new_remote_chat_context_remains_independent_of_local_resource_policy(
        conversations,monkeypatch,saved_defaults,explicit_context,expected_context):
    from spl.personal.experience import Experience
    x=conversations
    monkeypatch.setattr(x.service.host,'policy',lambda:{'limits':{'model_context_tokens':32768}})
    monkeypatch.setattr(x,'_provider',lambda _: {'id':'provider'})
    x.service.experience=Experience(x.service)
    if saved_defaults is not None:x.service.experience.write('chat-default:remote:provider:remote-model',saved_defaults)
    request={'backend':'remote','model':'remote-model','provider_id':'provider'}
    if explicit_context is not None:request['context_window']=explicit_context
    chat=x.create(request)
    assert chat['settings']['context_tokens']==chat['context_window']==expected_context
    assert not {'run_on','gpu_layers','thinking','min_p','top_k','repeat_penalty'}&chat['settings'].keys()
    assert x.service.local_ai.calls==[]


def test_existing_chat_keeps_its_saved_context_when_resource_defaults_change(conversations,monkeypatch):
    x=conversations
    monkeypatch.setattr(x.service.local_ai,'profile',lambda _: {'id':'cached','kind':'chat','context_tokens':65536})
    before=x.create({'backend':'local','model':'cached','context_window':8192})
    monkeypatch.setattr(x.service.host,'policy',lambda:{'limits':{'model_context_tokens':32768}})
    assert x.get(before['id'])['settings']['context_tokens']==8192
    assert x.create({'backend':'local','model':'cached'})['settings']['context_tokens']==32768
    assert x.get(before['id'])['context_window']==8192


def test_inherited_chat_context_keeps_profile_checks_and_a_bounded_response(conversations,monkeypatch):
    x=conversations
    monkeypatch.setattr(x.service.local_ai,'profile',lambda _: {'id':'cached','kind':'chat','context_tokens':65536})
    monkeypatch.setattr(x.service.host,'policy',lambda:{'limits':{'model_context_tokens':1024}})
    chat=x.create({'backend':'local','model':'cached'})
    assert chat['settings']['context_tokens']==1024
    assert 0<chat['settings']['max_tokens']<1024
    with pytest.raises(PythonFailure) as caught:
        x.create({'backend':'local','model':'cached','context_window':65537})
    assert caught.value.code=='invalid_chat'
    monkeypatch.setattr(x.service.host,'policy',lambda:{'limits':{'model_context_tokens':65537}})
    with pytest.raises(PythonFailure) as caught:x.create({'backend':'local','model':'cached'})
    assert caught.value.code=='invalid_chat'
    assert x.service.local_ai.calls==[]


def test_new_request_leaves_stopped_work_in_history_only(conversations):
    x=conversations
    entity=x.create({'backend':'local','model':'cached'})['id']
    x.send(entity,{'text':'An abandoned request'})
    x.stop(entity)
    x.service.local_ai.record.update(state='cancelled',text='Partial reply',request_end_confirmed=True)
    assert not x.get(entity)['active']
    x.send(entity,{'text':'Another question'})
    rows=x._read(entity)['messages']
    assert rows[0]['content']=='An abandoned request' and rows[1]['state']=='cancelled'
    accepted=rows[-1]['accepted_request']
    assert accepted['dropped_turns']==1
    assert accepted['messages']==accepted['image_turns']==[{'role':'user','content':'Another question'}]


def test_continued_and_retried_turns_keep_their_prompt():
    from spl.personal.chat import conversation_turns
    stopped=[{'role':'user','content':'Write a story'},
             {'role':'assistant','state':'cancelled','end_confirmed':True,'content':'Once'}]
    for following in [[{'role':'user','action':'continue'}],
                      [{'role':'assistant','state':'succeeded'},{'role':'user','content':'Next'}]]:
        assert conversation_turns(stopped+following)==(stopped+following,0)
