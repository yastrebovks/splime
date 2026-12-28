"""Accepted Chat attempts remain correlated with their one resource owner."""
from copy import deepcopy
from types import SimpleNamespace
from threading import Event,RLock
import json

import pytest

from spl.personal.chat import Conversations
from spl.personal.local_python.service import PythonFailure
from spl.personal.validation import new_id
from .test_local_python import python_service as python_service


@pytest.fixture
def accepted_chat(python_service,monkeypatch):
    service=python_service.service;records={};calls=[];cancels=[];actions=[]
    monkeypatch.setattr(service.local_ai,'model',lambda _: {'state':'ready'})
    def accept(payload,**options):
        entity=new_id()
        record={'id':entity,'profile_id':payload['profile_id'],'state':'queued','text':'','request_end_confirmed':False,
                'native_dispatch_started':False,'wait_started_at':100,'queue_deadline_at':1900,'queue_timeout_seconds':1800}
        records[entity]=record;calls.append((deepcopy(payload),options));options['on_accepted'](deepcopy(record))
        return deepcopy(record)
    def cancel(entity):
        cancels.append(entity);records[entity]['state']='cancelling';return deepcopy(records[entity])
    def action(entity,value):actions.append((entity,deepcopy(value)))
    monkeypatch.setattr(service.local_ai,'chat',accept)
    monkeypatch.setattr(service.local_ai,'generation',lambda entity:deepcopy(records[entity]))
    monkeypatch.setattr(service.local_ai,'cancel',cancel)
    monkeypatch.setattr(service.local_ai,'queue_action',action)
    chat=service.chats.create({'backend':'local','model':'qwen3.5-4b','system_prompt':'Keep the exact input.'})
    yield SimpleNamespace(s=service,chat=chat,records=records,calls=calls,cancels=cancels,actions=actions)
    for record in records.values():record.update(state='cancelled',request_end_confirmed=True)
    service.chats.get(chat['id'])


def test_send_receipt_reconciles_lost_response_and_rejects_changed_input(accepted_chat):
    x=accepted_chat;value={'text':'PELICAN-42','operation_id':new_id()}
    first=x.s.chats.send(x.chat['id'],value);request=first['active']
    assert first['messages'][-1]['request_id']==request
    assert x.s.chats.send(x.chat['id'],value)['active']==request and len(x.calls)==1
    with pytest.raises(PythonFailure) as error:x.s.chats.send(x.chat['id'],{**value,'text':'changed'})
    assert error.value.code=='operation_conflict'
    x.records[request].update(state='failed',request_end_confirmed=True,error_code='model_queue_timeout')
    assert x.s.chats.send(x.chat['id'],value)['active'] is None and len(x.calls)==1
    assert [m['role'] for m in x.s.chats.get(x.chat['id'])['messages']]==['user','assistant']


def test_linked_timeout_retry_preserves_input_configuration_and_failed_record(accepted_chat):
    x=accepted_chat;first=x.s.chats.send(x.chat['id'],{'text':'α,1\r\nβ,2'});old=first['active']
    original=deepcopy(first['messages'][-1]['accepted_request']);configuration=deepcopy(x.calls[-1][1]['configuration'])
    x.records[old].update(state='failed',request_end_confirmed=True,error_code='model_queue_timeout',error='Queue timed out.')
    x.s.chats.get(x.chat['id'])
    saved=x.s.chats._read(x.chat['id']);saved['settings']['temperature']=.1;saved['settings']['context_tokens']=512;saved['context_window']=512;saved['system_prompt']='New settings for future messages.';x.s.chats._save(saved)
    action={'request_id':old,'action':'wait','operation_id':new_id()}
    second=x.s.chats.queue_action(x.chat['id'],action);new=second['active']
    assert new!=old and len(x.calls)==2
    assert x.calls[-1][0]==x.calls[0][0] and x.calls[-1][1]['configuration']==configuration
    assert x.calls[-1][1]['options']==x.calls[0][1]['options']
    assert second['messages'][-2]['state']=='failed' and second['messages'][-2]['request_id']==old
    assert second['messages'][-1]['retry_of']==old and second['messages'][-1]['accepted_request']==original
    assert [m['role'] for m in second['messages']]==['user','assistant','assistant']
    assert x.s.chats.queue_action(x.chat['id'],action)['active']==new and len(x.calls)==2


def test_retry_refuses_changed_model_revision_and_unproven_end(accepted_chat,monkeypatch):
    x=accepted_chat;first=x.s.chats.send(x.chat['id'],{'text':'one'});old=first['active']
    x.records[old].update(state='interrupted',request_end_confirmed=False)
    with pytest.raises(PythonFailure) as error:x.s.chats.send(x.chat['id'],{'retry':True,'request_id':old,'operation_id':new_id()})
    assert error.value.code=='retry_unavailable' and len(x.calls)==1
    x.records[old].update(request_end_confirmed=True)
    saved=x.s.chats._read(x.chat['id']);saved['messages'][-1]['end_confirmed']=True;x.s.chats._save(saved)
    profile=x.s.chats._profile(x.chat['model']);monkeypatch.setattr(x.s.chats,'_profile',lambda _: {**profile,'revision':'new-revision'})
    with pytest.raises(PythonFailure) as error:x.s.chats.send(x.chat['id'],{'retry':True,'request_id':old,'operation_id':new_id()})
    assert error.value.code=='retry_configuration_changed' and len(x.calls)==1


def test_stop_is_attempt_specific_and_old_double_click_cannot_stop_new_work(accepted_chat):
    x=accepted_chat;old=x.s.chats.send(x.chat['id'],{'text':'old'})['active']
    assert x.s.chats.stop(x.chat['id'],{'request_id':old})['messages'][-1]['state']=='cancelling'
    assert x.s.chats.stop(x.chat['id'],{'request_id':old})['messages'][-1]['state']=='cancelling'
    x.records[old].update(state='cancelled',request_end_confirmed=True)
    new=x.s.chats.send(x.chat['id'],{'text':'new'})['active']
    assert x.s.chats.stop(x.chat['id'],{'request_id':old})['active']==new
    assert new not in x.cancels
    with pytest.raises(PythonFailure) as error:x.s.chats.stop(x.chat['id'],{'request_id':new_id()})
    assert error.value.code=='request_changed' and new not in x.cancels
    assert x.s.chats.stop(x.chat['id'])['messages'][-1]['state']=='cancelling'


def test_queue_projection_and_actions_keep_same_accepted_attempt(accepted_chat):
    x=accepted_chat;request=x.s.chats.send(x.chat['id'],{'text':'wait'})['active']
    memory={'classification':'soft_estimate','waitable':True,'risk_required':True,'actions':['Wait for resources','Try with warning']}
    x.records[request]['memory_assessment']=memory
    card=x.s.chats.get(x.chat['id'])['messages'][-1]
    assert card['queue_actions']==['extend','wait','try'] and card['queue_deadline_at']==1900 and card['wait_started_at']==100
    for action in ('extend','wait','try'):
        value={'request_id':request,'operation_id':new_id(),'action':action,**({'seconds':600} if action=='extend' else {})}
        assert x.s.chats.queue_action(x.chat['id'],value)['active']==request
        assert x.actions[-1]==(request,{k:v for k,v in value.items() if k!='request_id'})
    assert len(x.calls)==1
    x.records[request].update(state='generating',native_dispatch_started=True)
    assert x.s.chats.get(x.chat['id'])['messages'][-1]['queue_actions']==[]


def test_restart_reads_same_attempt_without_automatic_resend(accepted_chat):
    x=accepted_chat;request=x.s.chats.send(x.chat['id'],{'text':'wait','operation_id':new_id()})['active']
    x.s.chats=Conversations(x.s)
    restored=x.s.chats.get(x.chat['id'])
    assert restored['active']==request and restored['messages'][-1]['request_id']==request and len(x.calls)==1


def test_saved_configuration_conflict_is_accepted_for_pool_waiting(accepted_chat,monkeypatch):
    x=accepted_chat
    monkeypatch.setattr(x.s.chats,'settings',lambda _: {'plan':{'blocked':True,'reason':'Another chat holds the old context.'}})
    current=x.s.chats.send(x.chat['id'],{'text':'Keep my context while waiting.'})
    assert current['active'] and current['messages'][-1]['state']=='queued' and len(x.calls)==1


def test_native_image_route_pins_attachments_retries_and_correlates_stop(accepted_chat,monkeypatch):
    from .test_chat_files import upload,png
    x=accepted_chat
    obj=upload(x.s.media,png(),'cube.png',('owner',x.s.store.owner_id))
    monkeypatch.setattr(x.s.task_models,'run',lambda *a,**kw:pytest.fail('Chat invoked a vision task capability gate'))
    first=x.s.chats.send(x.chat['id'],{'text':'Describe a synthetic cube.','attachments':[obj['media_ref']],'operation_id':new_id()});old=first['active']
    assert first['messages'][-1]['request_kind']=='local' and first['messages'][-1]['queue_actions']==['extend']
    snapshot=deepcopy(first['messages'][-1]['accepted_request'])
    selected=snapshot['messages'][-1]['attachments'][0]
    assert selected!=obj['media_ref'] and x.s.media.resolve(selected,('chat',x.chat['id']))['sha256']==obj['sha256']
    x.records[old].update(state='failed',request_end_confirmed=True,error_code='model_queue_timeout')
    retry=x.s.chats.queue_action(x.chat['id'],{'request_id':old,'action':'wait','operation_id':new_id()});new=retry['active']
    assert x.calls[0][0]==x.calls[1][0] and retry['messages'][-1]['accepted_request']==snapshot
    assert retry['messages'][-1]['retry_of']==old and retry['messages'][-2]['state']=='failed'
    assert x.s.chats.stop(x.chat['id'],{'request_id':old})['active']==new and not x.cancels
    assert x.s.chats.stop(x.chat['id'],{'request_id':new})['messages'][-1]['state']=='cancelling' and x.cancels==[new]
    x.records[new].update(state='cancelled',request_end_confirmed=True)
    assert x.s.chats.get(x.chat['id'])['active'] is None


@pytest.mark.parametrize('trial',[False,True])
def test_task_vision_trial_forwarded_to_exact_preload_and_native_attempt(monkeypatch,trial):
    from spl.personal.task_models import TaskModels
    import spl.personal.local_ai as local_ai
    state={'usage':{}};observed=[]
    configuration={'context_tokens':8192,'run_on':'cpu','gpu_layers':0}
    def load(value,**kwargs):
        observed.append(('load',deepcopy(value),kwargs['memory_trial']))
        kwargs['on_resource_wait']('Waiting for memory.')
        assert state['state']=='waiting_resources' and state['queue_reason']=='Waiting for memory.'
    runtime=SimpleNamespace(loaded={'context_tokens':8192,'configuration':configuration},request_lock=RLock(),load=load)
    generation={'id':new_id(),'state':'succeeded','text':'Synthetic cube.','request_end_confirmed':True}
    def chat(value,**kwargs):
        observed.append(('chat',deepcopy(kwargs['configuration']),kwargs['memory_trial']));kwargs['on_accepted'](generation);return deepcopy(generation)
    model=object.__new__(TaskModels);model.owner=SimpleNamespace(runtime_for=lambda _:runtime,chat=chat)
    model.service=SimpleNamespace(local_python=SimpleNamespace(lock=RLock()));model.cancels={'task':Event()};model.generations={}
    model._read=lambda _:deepcopy(state);model._update=lambda _,**changes:state.update(changes);model._guard=lambda _:None
    model._wait_generation=lambda *a:deepcopy(generation)
    monkeypatch.setattr(local_ai,'count_prompt',lambda *a:1)
    row={'profile_id':'fixture','name':'Describe image','task':'vision.describe','options':{'max_tokens':100},'chat_context':{'configuration':configuration,'messages':[{'role':'user','content':'cube'}],**({'memory_trial':True} if trial else {})}}
    assert model._vision('task',row,[],'cube')=={'text':'Synthetic cube.'}
    assert observed==[('load',{'profile_id':'fixture','configuration':configuration},trial),('chat',configuration,trial)]


@pytest.mark.parametrize('backend',['CPU','Metal','CUDA'])
def test_chat_settings_and_actual_load_share_exact_consent_demand(python_service,monkeypatch,backend):
    from spl.personal.chat_settings import defaults,configuration,runtime_plan
    from spl.personal.memory_admission import risk_key,configuration_identity
    from spl.personal.validation import digest
    import spl.personal.local_ai as local_ai
    import spl.personal.memory_admission as memory_admission
    service=python_service.service
    service.placements.choose('llama.cpp',{'placement':'host','risk_tier':'A','engine_version':'b12722','confirmations':['host_not_isolated'],'scope':'engine'})
    ai=service.local_ai.runtime_for('qwen3.5-4b');profile={**ai.profile('qwen3.5-4b'),'layers':36}
    monkeypatch.setattr(ai,'profile',lambda _:deepcopy(profile))
    host={'memory':{'total_bytes':128<<30,'available_bytes':100<<30},'gpus':[]}
    if backend!='CPU':host['gpus']=[{'id':'controlled-gpu','backend':backend,'available':True,'unified_memory':backend=='Metal','discrete':backend=='CUDA',
        'memory_bytes':24<<30,'available_memory_bytes':24<<30,'vendor':'NVIDIA' if backend=='CUDA' else 'Apple','driver':{'loaded':True},'cuda':{'driver_max_version':'13.0'}}]
    runtime={'backend':backend,'sha256':'a'*64,'release':'b12722'}
    data={'state':'ready','hash_verified':True,'placement':'host','runtime_sha256':runtime['sha256']}
    ai.owner.models[profile['id']]=data
    monkeypatch.setattr(ai,'hardware_view',lambda:deepcopy(host));monkeypatch.setattr(local_ai,'hardware',lambda:deepcopy(host))
    monkeypatch.setattr(ai,'request_runtime',lambda *a,**kw:(deepcopy(runtime),'Controlled CPU runtime.'))
    monkeypatch.setattr(ai,'request_model',lambda _:deepcopy(data))
    monkeypatch.setattr(ai,'_artifact',lambda file:SimpleNamespace(is_file=lambda:True,stat=lambda:SimpleNamespace(st_size=file['bytes'])))
    settings={**defaults(profile,'local'),'context_tokens':4096,'run_on':'cpu' if backend=='CPU' else 'gpu','gpu_layers':0 if backend=='CPU' else -1}
    preview=runtime_plan(service,profile['id'],settings)['memory_demand'];original=preview['memory_bytes'];captured=[]
    ai.memory_observations=[{'configuration_digest':digest(configuration_identity(preview)),'memory_bytes':original+(2<<30),'sampled_at':100,
        'end_confirmed':True,'source':'controlled observed process peak','scope':'owned process tree'}]
    preview=runtime_plan(service,profile['id'],settings)['memory_demand']
    assert preview['memory_bytes']>original and preview['memory_calibration']['observed_peak_bytes']==original+(2<<30)
    def stop_before_load(service,demand,**kwargs):
        captured.append(deepcopy(demand));raise PythonFailure('controlled_preflight_complete',409,'Stopped before creating any runtime.')
    monkeypatch.setattr(memory_admission,'preflight',stop_before_load)
    with pytest.raises(PythonFailure) as error:ai._load({'profile_id':profile['id'],'configuration':configuration(settings)})
    assert error.value.code=='controlled_preflight_complete' and ai.loaded is None
    assert risk_key(preview)==risk_key(captured[0])


def test_remote_pre_dispatch_cancel_and_pinned_payload_are_correlated(python_service,monkeypatch):
    import spl.personal.chat as chat_module
    from spl.personal.database import encode
    service=python_service.service;starts=[];sent=[]
    provider={'id':new_id(),'name':'Controlled provider','base_url':'http://127.0.0.1:1/v1','secret_ref':'controlled'}
    with service.store.transaction() as conn:conn.execute('INSERT INTO chat_providers VALUES(?,?)',(provider['id'],encode(provider)))
    monkeypatch.setattr(service.mcp.secrets,'get',lambda _: 'fixture-token')
    class DeferredThread:
        def __init__(self,target,args,**kwargs):self.target=target;self.args=args
        def start(self):starts.append(self)
        def is_alive(self):return False
        def join(self,*args):pass
        def run(self):self.target(*self.args)
    class Response:
        status=200
        def __init__(self):self.lines=iter([b'data: {"choices":[{"delta":{"content":"PONG"},"finish_reason":"stop"}]}\n',b'data: [DONE]\n'])
        def getheader(self,*args):return 'text/event-stream'
        def readline(self,*args):return next(self.lines)
        def close(self):pass
    class Connection:
        sock=None
        def request(self,method,path,body,headers):sent.append(json.loads(body))
        def getresponse(self):return Response()
        def close(self):pass
    monkeypatch.setattr(chat_module,'Thread',DeferredThread);monkeypatch.setattr(service.chats,'_connection',lambda *a,**kw:(Connection(),'/v1'))
    chat=service.chats.create({'backend':'remote','provider_id':provider['id'],'model':'exact-remote-version'})
    first=service.chats.send(chat['id'],{'text':'PING','operation_id':new_id()});old=first['active']
    assert first['messages'][-1]['queue_actions']==[]
    assert service.chats.stop(chat['id'],{'request_id':old})['messages'][-1]['state']=='cancelling'
    starts[0].run()
    assert not sent and service.chats.get(chat['id'])['messages'][-1]['state']=='cancelled'
    second=service.chats.send(chat['id'],{'text':'PING again'});request=second['active'];settings=deepcopy(second['settings'])
    changed=service.chats._read(chat['id']);changed['settings']['temperature']=.01;changed['model']='different';service.chats._save(changed)
    assert service.chats.stop(chat['id'],{'request_id':old})['active']==request
    starts[1].run();final=service.chats.get(chat['id'])
    assert len(sent)==1 and sent[0]['model']=='exact-remote-version' and sent[0]['temperature']==settings['temperature']
    assert final['active'] is None and final['messages'][-1]['state']=='succeeded' and final['messages'][-1]['content']=='PONG'


def test_agent_queue_actions_name_controller_and_delegate_only_its_native_request(accepted_chat,monkeypatch):
    from .test_agents import publish,approve
    x=accepted_chat;agent=approve(x.s,publish(x.s));monkeypatch.setattr(x.s.agents,'_launch',lambda _:None)
    chat=x.s.chats.create({'backend':'local','model':x.chat['model'],'agent_id':agent['id']})
    sent=x.s.chats.send(chat['id'],{'text':'A neutral resource check.','operation_id':new_id()});run_id=sent['active'];generation_id=new_id()
    x.records[generation_id]={'id':generation_id,'profile_id':chat['model'],'state':'queued','text':'','request_end_confirmed':False,'queue_deadline_at':1900,
        'wait_started_at':100,'memory_assessment':{'waitable':True,'risk_required':False,'actions':['Wait for resources']}}
    x.s.agents._update(run_id,state='queued',active={'kind':'model','id':generation_id},queue_reason='Waiting for memory.')
    current=x.s.chats.get(chat['id']);card=current['messages'][-1]
    assert current['active']==run_id and card['request_id']==run_id and card['queue_actions']==['extend','wait']
    value={'request_id':run_id,'operation_id':new_id(),'action':'extend','seconds':600}
    assert x.s.chats.queue_action(chat['id'],value)['active']==run_id and x.actions[-1][0]==generation_id
    stopped=[]
    def cancel(entity):stopped.append(entity);x.s.agents._update(entity,state='cancelled',active=None,end_confirmed=True)
    monkeypatch.setattr(x.s.agents,'cancel',cancel)
    assert x.s.chats.stop(chat['id'],{'request_id':run_id})['active'] is None and stopped==[run_id]
    assert not x.cancels


def test_warned_retry_keeps_runtime_scope_and_rejects_later_backend_change(accepted_chat,monkeypatch):
    import spl.personal.chat_settings as chat_settings
    x=accepted_chat;old=x.s.chats.send(x.chat['id'],{'text':'A neutral trial.'})['active']
    identity={'runtime_sha256':'a'*64,'backend':'Metal','placement':'host','slots':1}
    saved=x.s.chats._read(x.chat['id']);saved['messages'][-1]['accepted_request']['runtime_identity']=deepcopy(identity);x.s.chats._save(saved)
    x.records[old].update(state='failed',request_end_confirmed=True,error_code='model_queue_timeout')
    planned={k:v for k,v in identity.items() if k!='slots'};planned['configuration']={'slots':1}
    monkeypatch.setattr(chat_settings,'runtime_plan',lambda *a: {'memory_demand':deepcopy(planned)})
    current=x.s.chats.send(x.chat['id'],{'retry':True,'request_id':old,'operation_id':new_id(),'retry_mode':'try'})
    assert current['active']!=old and x.calls[-1][1]['memory_trial'] is True
    assert current['messages'][-1]['accepted_request']['runtime_identity']==identity
    latest=current['active'];x.records[latest].update(state='failed',request_end_confirmed=True)
    planned['backend']='CPU'
    with pytest.raises(PythonFailure) as error:x.s.chats.send(x.chat['id'],{'retry':True,'request_id':latest,'operation_id':new_id(),'retry_mode':'try'})
    assert error.value.code=='retry_configuration_changed' and len(x.calls)==2


def test_task_preload_try_and_extension_keep_original_attempt_and_cancel_guard(accepted_chat,monkeypatch):
    import time
    import spl.personal.chat_settings as chat_settings
    import spl.personal.memory_admission as memory_admission
    x=accepted_chat;ref='media:'+'a'*64;tasks={};native=[];trials=[]
    monkeypatch.setattr(x.s.media,'resolve',lambda *a: {'media_type':'image/png'});monkeypatch.setattr(x.s.media,'bind',lambda refs,*a:refs)
    memory={'waitable':True,'risk_required':True,'classification':'soft_estimate','actions':['Wait for resources','Try with warning']}
    demand={'profile_id':x.chat['model'],'configuration':deepcopy(x.chat['settings'])}
    monkeypatch.setattr(chat_settings,'runtime_plan',lambda *a: {'memory_assessment':deepcopy(memory),'memory_demand':deepcopy(demand)})
    monkeypatch.setattr(memory_admission,'accept_risk',lambda service,value,confirmations:trials.append((deepcopy(value),confirmations)))
    # Restore the persisted shape of a pre-upgrade Chat vision task. New Chat
    # attachments use the ordinary native queue, but these accepted tasks must
    # retain their original preparation owner, consent and cancellation guards.
    sent=x.s.chats.send(x.chat['id'],{'text':'Describe the cube.'});request=sent['active']
    saved=x.s.chats._read(x.chat['id']);saved['active_kind']='task_model';saved['messages'][-1]['request_kind']='task_model'
    saved['messages'][0]['attachments']=[ref]
    x.s.chats._save(saved)
    tasks[request]={'id':request,'state':'waiting_resources','end_confirmed':False,'profile_id':x.chat['model'],'placement':'host','queue_deadline_at':time.time()+100,'wait_started_at':time.time()}
    native.append({'input':{'images':[ref]}})
    monkeypatch.setattr(x.s.task_models,'status',lambda entity:deepcopy(tasks[entity]));monkeypatch.setattr(x.s.task_models,'_update',lambda entity,**changes:tasks[entity].update(changes))
    sent=x.s.chats.get(x.chat['id'])
    assert sent['messages'][-1]['queue_actions']==['extend','wait','try']
    trial={'request_id':request,'operation_id':new_id(),'action':'try'}
    deadline=tasks[request].pop('queue_deadline_at')
    assert x.s.chats.get(x.chat['id'])['messages'][-1]['queue_actions']==[]
    with pytest.raises(PythonFailure) as error:x.s.chats.queue_action(x.chat['id'],trial)
    assert error.value.code=='queue_action_unavailable' and not trials
    tasks[request]['queue_deadline_at']=deadline
    assert x.s.chats.queue_action(x.chat['id'],trial)['active']==request
    assert x.s.chats.queue_action(x.chat['id'],trial)['active']==request and len(trials)==1 and len(native)==1
    assert trials==[(demand,['memory_pressure_risk'])]
    before=tasks[request]['queue_deadline_at'];extension={'request_id':request,'operation_id':new_id(),'action':'extend','seconds':600}
    x.s.chats.queue_action(x.chat['id'],extension);x.s.chats.queue_action(x.chat['id'],extension)
    assert tasks[request]['queue_deadline_at']==before+600 and len(native)==1
    tasks[request].update(state='cancelling')
    with pytest.raises(PythonFailure) as error:x.s.chats.queue_action(x.chat['id'],{**trial,'operation_id':new_id()})
    assert error.value.code=='queue_action_unavailable' and len(trials)==1
    tasks[request].update(state='cancelled',end_confirmed=True)


def test_explicit_cancelled_retry_appends_one_attempt_and_keeps_cancelled_record(accepted_chat):
    x=accepted_chat;old=x.s.chats.send(x.chat['id'],{'text':'Keep this exact input.'})['active']
    x.s.chats.stop(x.chat['id'],{'request_id':old})
    with pytest.raises(PythonFailure) as error:x.s.chats.send(x.chat['id'],{'retry':True,'request_id':old,'operation_id':new_id()})
    assert error.value.code in {'chat_busy','retry_unavailable'} and len(x.calls)==1
    x.records[old].update(state='cancelled',text='A partial answer.',request_end_confirmed=True)
    value={'retry':True,'request_id':old,'operation_id':new_id()}
    current=x.s.chats.send(x.chat['id'],value);new=current['active']
    assert new!=old and len(x.calls)==2 and x.calls[0][0]==x.calls[1][0]
    assert current['messages'][-2]['state']=='cancelled' and current['messages'][-2]['content']=='A partial answer.'
    assert current['messages'][-1]['retry_of']==old and len(current['messages'])==3
    assert x.s.chats.send(x.chat['id'],value)['active']==new and len(x.calls)==2


def test_explicit_reconfigure_uses_reviewed_settings_with_original_input(accepted_chat):
    x=accepted_chat;first=x.s.chats.send(x.chat['id'],{'text':'Original input, with α and line\n2.'});old=first['active'];snapshot=deepcopy(first['messages'][-1]['accepted_request'])
    x.records[old].update(state='failed',request_end_confirmed=True,error_code='model_queue_timeout')
    x.s.chats.update(x.chat['id'],{'settings':{'context_tokens':512,'max_tokens':64,'temperature':.2},'system_prompt':'Future messages use this instruction.'})
    assert len(x.calls)==1
    reviewed=deepcopy(x.s.chats.get(x.chat['id'])['settings'])
    with pytest.raises(PythonFailure) as error:x.s.chats.queue_action(x.chat['id'],{'request_id':old,'action':'reconfigure','operation_id':new_id(),'settings':{**reviewed,'temperature':.9}})
    assert error.value.code=='request_configuration_changed' and len(x.calls)==1
    value={'request_id':old,'action':'reconfigure','operation_id':new_id(),'settings':reviewed}
    current=x.s.chats.queue_action(x.chat['id'],value)
    assert current['active']!=old and len(x.calls)==2
    assert x.calls[-1][0]['messages']==x.calls[0][0]['messages']
    assert x.calls[-1][0]['max_tokens']==64 and x.calls[-1][1]['configuration']['context_tokens']==512
    assert x.calls[-1][1]['options']['temperature']==.2
    assert current['messages'][-2]['state']=='failed' and current['messages'][-2]['accepted_request']==snapshot
    assert current['messages'][-1]['accepted_request']['conversation']['system_prompt']==snapshot['conversation']['system_prompt']
    assert current['messages'][-1]['accepted_request']['source']=='reviewed saved settings with original accepted input'
    assert x.s.chats.queue_action(x.chat['id'],value)['active']==current['active'] and len(x.calls)==2


def test_context_full_file_retry_keeps_frozen_retry_distinct_from_reviewed_larger_context(accepted_chat):
    from .test_chat_files import upload
    x=accepted_chat
    # This synthetic backend has no weights. Pin its capability explicitly,
    # independent of the initial, smaller conversation configuration.
    model=x.chat['model']
    x.s.chats.facts[model]={'context_tokens':8192}
    x.s.chats.update(x.chat['id'],{'settings':{'context_tokens':4096,'max_tokens':1365}})
    file=upload(x.s.media,b'Complete original document.','review.txt',('owner',x.s.store.owner_id))
    first=x.s.chats.send(x.chat['id'],{'text':'Analyze this file.','attachments':[file['media_ref']]})
    old=first['active'];snapshot=deepcopy(first['messages'][-1]['accepted_request'])
    original_configuration=deepcopy(x.calls[0][1]['configuration'])
    assert original_configuration['context_tokens']==4096
    x.records[old].update(state='failed',request_end_confirmed=True,error_code='chat_context_full')
    x.s.chats.update(x.chat['id'],{'settings':{'context_tokens':8192,'max_tokens':1365}})
    frozen=x.s.chats.send(x.chat['id'],{'retry':True,'request_id':old,'operation_id':new_id()})
    assert x.calls[-1][1]['configuration']==original_configuration
    assert frozen['messages'][-1]['accepted_request']==snapshot
    failed=frozen['active'];x.records[failed].update(state='failed',request_end_confirmed=True,error_code='chat_context_full')
    reviewed=deepcopy(x.s.chats.get(x.chat['id'])['settings'])
    current=x.s.chats.queue_action(x.chat['id'],{'request_id':failed,'action':'reconfigure','operation_id':new_id(),'settings':reviewed})
    accepted=current['messages'][-1]['accepted_request']
    assert x.calls[-1][1]['configuration']['context_tokens']==8192
    assert accepted['messages']==snapshot['messages'] and accepted['conversation']['settings']==reviewed
    assert current['messages'][1]['accepted_request']==snapshot and current['messages'][2]['accepted_request']==snapshot
    assert [m['role'] for m in current['messages']]==['user','assistant','assistant','assistant']
    ref=accepted['messages'][-1]['attachments'][0]
    with x.s.media.opened(ref,('chat',x.chat['id'])) as (stream,_):assert stream.read()==b'Complete original document.'


def test_unverified_context_cannot_be_enlarged(accepted_chat):
    x=accepted_chat
    x.s.chats.facts[x.chat['model']]={'context_tokens':None}
    with pytest.raises(PythonFailure,match='invalid_chat_settings'):
        x.s.chats.update(x.chat['id'],{'settings':{'context_tokens':8192,'max_tokens':1365}})
    assert not x.calls
    assert x.s.chats.get(x.chat['id'])['settings']['context_tokens']<=4096
