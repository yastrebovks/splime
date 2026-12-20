from uuid import uuid4
import pytest
from .test_local_python import python_service
from .test_task_media import uploaded
from spl.personal.chat_speech import preferences,start,deliver,defaults
from spl.personal.local_python.service import PythonFailure


def chat(service,monkeypatch):
    monkeypatch.setattr(service.local_ai,'model',lambda _: {'state':'ready'})
    return service.chats.create({'backend':'local','model':'qwen3.5-4b'})


def test_speech_defaults_off_and_listing_never_polls_hidden_speech_tasks(python_service,monkeypatch):
    s=python_service.service;c=chat(s,monkeypatch)
    assert s.chats.get(c['id'])['speech_settings']['auto_send'] is False
    c.update(dictation_tasks=['hidden'],read_aloud_tasks=[{'task_id':'hidden-tts','message_id':'reply'}]);s.chats._save(c)
    monkeypatch.setattr(s.task_models,'status',lambda _:pytest.fail('Chat listing polled a speech runtime'))
    assert s.chats.list()[0]['id']==c['id']


@pytest.mark.parametrize('unknown',[False,True])
def test_auto_send_claim_is_durable_and_never_replayed(python_service,monkeypatch,unknown):
    s=python_service.service;c=chat(s,monkeypatch);preferences(s.chats,c['id'],{'auto_send':True})
    c=s.chats._read(c['id']);c['dictation_tasks']=['dictation'];s.chats._save(c)
    task={'id':'dictation','state':'succeeded','end_confirmed':True,'result':{'text':'Synthetic dictated text.'}}
    monkeypatch.setattr(s.task_models,'status',lambda _:task);sent=[]
    def send(entity,value):
        sent.append(value)
        if unknown:raise PythonFailure('task_end_unknown',409,'The request is unconfirmed.')
    monkeypatch.setattr(s.chats,'send',send)
    one=deliver(s.chats,c['id'],{'task_id':'dictation','send':True});two=deliver(s.chats,c['id'],{'task_id':'dictation','send':True})
    assert sent==[{'text':'Synthetic dictated text.'}] and one['delivery']==two['delivery']
    assert one['delivery']['status']==('send_unconfirmed' if unknown else 'sent')
    assert one['delivery']['sent'] is not unknown
    assert s.chats._read(c['id'])['dictation_deliveries']['dictation']==one['delivery']
    assert 'dictation_cards' not in s.chats._read(c['id'])


def test_default_and_partial_dictation_stay_editable_and_scoped(python_service,monkeypatch):
    s=python_service.service;c=chat(s,monkeypatch);c['dictation_tasks']=['own'];s.chats._save(c)
    task={'id':'own','state':'partial','end_confirmed':True,'result':{'text':'Completed excerpt.'}}
    monkeypatch.setattr(s.task_models,'status',lambda _:task)
    monkeypatch.setattr(s.chats,'send',lambda *a:pytest.fail('Unapproved automatic send'))
    assert deliver(s.chats,c['id'],{'task_id':'own','send':True})['delivery']['status']=='editable'
    with pytest.raises(PythonFailure) as error:deliver(s.chats,c['id'],{'task_id':'another-chat','send':True})
    assert error.value.code=='media_scope_denied'


def test_dictation_grants_only_this_chat_and_passes_through_common_task_limits(python_service,monkeypatch):
    s=python_service.service;c=chat(s,monkeypatch);obj=uploaded(s.media,scope=('owner',s.store.owner_id));rows={};calls=[]
    def run(value,**kwargs):
        calls.append((value,kwargs));s.media.resolve(value['input']['audio'],('chat',c['id']))
        with pytest.raises(PythonFailure):s.media.resolve(value['input']['audio'],('chat','another-chat'))
        rows['dictation']={'id':'dictation','operation_id':value['operation_id'],'end_confirmed':False};return rows['dictation']
    monkeypatch.setattr(s.task_models,'run',run);monkeypatch.setattr(s.task_models,'status',lambda id:rows[id])
    value={'operation_id':str(uuid4()),'media_ref':obj['media_ref']}
    start(s.chats,c['id'],value,dictation=True);start(s.chats,c['id'],value,dictation=True)
    assert len(calls)==1 and calls[0][1]['limits']=={'max_audio_seconds':180}
    assert calls[0][1]['scope']==('chat',c['id'])


def test_read_aloud_accepts_only_completed_assistant_text(python_service,monkeypatch):
    s=python_service.service;c=chat(s,monkeypatch);c['messages']=[{'id':'user','role':'user','content':'private input','end_confirmed':True},{'id':'reply','role':'assistant','content':'A synthetic local answer.','end_confirmed':True}];s.chats._save(c);calls=[];rows={}
    def run(value,**kwargs):
        calls.append((value,kwargs));rows['tts']={'id':'tts','operation_id':value['operation_id'],'end_confirmed':False};return rows['tts']
    monkeypatch.setattr(s.task_models,'run',run);monkeypatch.setattr(s.task_models,'status',lambda id:rows[id])
    with pytest.raises(PythonFailure):start(s.chats,c['id'],{'message_id':'user','operation_id':str(uuid4())})
    start(s.chats,c['id'],{'message_id':'reply','operation_id':str(uuid4())})
    assert calls[0][0]['input']=={'text':'A synthetic local answer.'} and calls[0][1]['scope']==('chat',c['id'])


def test_global_defaults_are_snapshotted_and_old_chats_reset_only_explicitly(python_service,monkeypatch):
    s=python_service.service;old=chat(s,monkeypatch)
    # A legacy record without speech_settings must retain the old off defaults.
    old.pop('speech_settings',None);s.chats._save(old)
    defaults(s,{'auto_send':True,'speed':1.25})
    new=chat(s,monkeypatch)
    assert new['speech_settings']['auto_send'] is True and new['speech_settings']['speed']==1.25
    assert s.chats.get(old['id'])['speech_settings']['auto_send'] is False
    defaults(s,{'auto_send':False,'speed':1.5})
    assert s.chats.get(new['id'])['speech_settings']['auto_send'] is True
    assert preferences(s.chats,old['id'],{'speed':.75})['auto_send'] is False
    reset=preferences(s.chats,new['id'],{'reset':True})
    assert reset['auto_send'] is False and reset['speed']==1.5
    defaults(s,{'speed':1.75})
    assert s.chats.get(new['id'])['speech_settings']['speed']==1.5


@pytest.mark.parametrize('value',[{'speed':float('nan')},{'speed':float('inf')},{'speed':True},{'auto_send':1},{'dictation_profile':''},{'reset':1},{'unexpected':True}])
def test_invalid_speech_preferences_cannot_change_saved_settings(python_service,monkeypatch,value):
    s=python_service.service;c=chat(s,monkeypatch);before=s.chats._read(c['id'])
    with pytest.raises(PythonFailure):preferences(s.chats,c['id'],value)
    assert s.chats._read(c['id'])==before


def test_speech_profiles_cannot_be_replaced_by_chat_models(python_service,monkeypatch):
    s=python_service.service;c=chat(s,monkeypatch)
    monkeypatch.setattr(s.local_ai,'profile',lambda _: {'tasks':{'chat':{}}})
    for key in ['dictation_profile','tts_profile']:
        with pytest.raises(PythonFailure) as error:preferences(s.chats,c['id'],{key:'chat-model'})
        assert error.value.code=='task_scope_denied'
        with pytest.raises(PythonFailure):defaults(s,{key:'chat-model'})
    assert defaults(s)['auto_send'] is False
