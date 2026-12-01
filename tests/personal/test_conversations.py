from types import SimpleNamespace
from copy import deepcopy
import pytest
from spl.personal.chat import Conversations, endpoint
from spl.personal.local_python.service import PythonFailure

class Local:
    def __init__(self):self.record={};self.calls=[]
    def profile(self,id):return {'kind':'chat'}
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

def test_context_omits_oldest_whole_turn_preserves_saved_history(conversations):
    x=conversations;c=x.create({'backend':'local','model':'cached'})
    messages=[{'role':'system','content':'rules'},{'role':'user','content':'old'*60},{'role':'assistant','content':'old'*20},{'role':'user','content':'new'}]
    result=x._trim(c['id'],messages,150,30,lambda rows:sum(len(m['content']) for m in rows))
    assert [r['content'] for r in result]==['rules','new']
    assert x.get(c['id'])['context']['dropped_turns']==1
    assert 'no summary' in x.get(c['id'])['context']['notice']
    assert len(messages)==4
    with pytest.raises(PythonFailure,match='chat_context_full'):
        x._trim(c['id'],[{'role':'user','content':'a'*200}],150,30,lambda rows:sum(len(m['content']) for m in rows))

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
