"""Run the repaired connection in a clean home, with only model inference simulated."""
import time
from copy import deepcopy
from spl.personal.task_chat import command
from spl.personal.validation import new_id
from .test_chat_queue_lifecycle import accepted_chat,python_service
from .test_plan_controls import studio_task,decide
from .test_task_chat import wait_review


def test_repair_requires_launch_and_receives_previous_output(python_service,accepted_chat,monkeypatch):
    x=accepted_chat
    s,c,view,proc,steps=studio_task(python_service,monkeypatch)
    chat=s.chats._read(c['id'])
    t=chat['task']
    t.update(phase='ready',accepted=t['edition'],validation_code='task_studio_edit',validation_error='Review')
    t['choices']['summary']=deepcopy(t['choices']['read'])
    t['studio_overrides']=['summary']
    s.chats._save(chat)
    status=s.chats.send(c['id'],dict(operation_id=new_id(),text='Все верно, приступай.'))
    ready=decide(s,status,'restore_helpers',proof=status['task_guidance']['proof'])
    assert not s.studio.history() and not python_service.list('tasks') and not x.calls
    refusal=decide(s,ready,'run')
    assert refusal['task']['launch_error']['code']=='placement_consent_required'
    assert not s.studio.history() and not x.calls
    profile=s.local_ai.profile(c['model'])
    s.placements.choose(profile['engine']['id'],dict(placement='host',scope='profile:'+c['model'],
        engine_version=profile['engine']['min_release'],risk_tier=profile['risk']['engine_tier'],
        confirmations=['host_not_isolated']))
    t=refusal['task']
    body=dict(operation_id=new_id(),action='run',revision=t['revision'],task_id=t['id'],edition=t['edition'],base=t['accepted'])
    started=command(s.chats,c['id'],body)
    assert started['task']['phase']=='running',started['task'].get('launch_error')
    assert command(s.chats,c['id'],body)['task']['run_id']==started['task']['run_id']
    pause=wait_review(s,started)
    assert pause['task']['phase']=='paused' and not x.calls
    decide(s,pause,'continue')
    end=time.monotonic()+15
    while time.monotonic()<end:
        s.studio.tick()
        for generation in list(x.records.values()):
            generation.update(state='succeeded',request_end_confirmed=True,text='Записи проверены',native_dispatch_started=True,input_tokens=40,output_tokens=6)
        last=s.chats.get(c['id'])['task']
        if last['phase']!='running':break
        time.sleep(.03)
    run=s.processes.run(started['task']['run_id'])
    assert last['phase']=='succeeded',(last['phase'],run.get('error'),[v.get('error') for v in run['steps']])
    assert len(python_service.list('tasks'))==1 and len(x.calls)==1
    assert 'hold' in run['steps'][1]['actual_input']['prompt']
    assert 'Удалить записи' in run['steps'][1]['actual_input']['prompt']
    assert run['steps'][1]['result']=='Записи проверены'
