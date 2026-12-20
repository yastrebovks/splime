"""Auxiliary input work precedes native inference CPU/slot admission."""
from copy import deepcopy
from threading import Event,Thread
import time

import pytest

from spl.personal.local_python.service import PythonFailure
from spl.personal.personal_admission import check
from .test_local_python import python_service
from .test_resource_queue_p2 import request,settled
from .test_stage2_b3_wire import native_wire


def test_18_thread_model_can_prepare_files_under_18_point_1_cpu_cap(native_wire,monkeypatch):
    ai,wire=native_wire;service=ai.service;ai.loaded['threads']=18
    resources=deepcopy(service.host.resources());resources['policy']['limits']['cpu_millicores']=18100
    def current():
        value=deepcopy(resources);value['inventory']['sampled_at']=time.time();return value
    monkeypatch.setattr(service.host,'resources',current)
    monkeypatch.setattr(service.host,'policy',lambda:resources['policy'])
    observed=[]
    def inputs(runtime,value):
        assert runtime is ai and not ai.slots[0]['busy']
        observed.append(ai.reservation()['cpu_millicores'])
        # This is the actual shared admission check. Running it after the
        # model slot is busy would demand 19000 and fail this owner's cap.
        check(service,{'memory_bytes':512<<20,'cpu_millicores':1000,'processes':3})
    def messages(runtime,value):
        assert ai.slots[0]['busy'] and observed==[0]
        assert ai.reservation()['cpu_millicores']==18000
        return value['messages']
    row=request(ai,prepare_inputs=inputs,prepare_messages=messages)
    final=settled(ai,row['id'])
    assert final['state']=='succeeded' and final['request_end_confirmed']
    assert observed==[0] and len(wire['requests'])==1 and not ai.slots[0]['busy']


def test_input_preparation_resource_wait_retries_but_success_is_not_repeated_after_admission_wait(native_wire,monkeypatch):
    ai,wire=native_wire;allow=Event();waiting=Event();calls=[];success=[];admissions=[]
    admit=ai._admit_request
    def inputs(runtime,value):
        calls.append(time.monotonic());waiting.set()
        if not allow.is_set():raise PythonFailure('resource_wait',409,'Waiting for the file reader CPU.')
        success.append(1)
    def once_wait():
        admissions.append(1)
        if len(admissions)==1:raise PythonFailure('resource_wait',409,'Waiting for native inference CPU.')
        return admit()
    monkeypatch.setattr(ai,'_admit_request',once_wait)
    row=request(ai,prepare_inputs=inputs)
    assert waiting.wait(2)
    time.sleep(.12)
    assert not ai.slots[0]['busy'] and not wire['requests']
    # No busy loop: unsuccessful work returns to the existing resource wait.
    assert len(calls)<8
    allow.set();ai._wake_resources()
    final=settled(ai,row['id'])
    assert final['state']=='succeeded' and final['request_end_confirmed']
    assert len(calls)>=2 and success==[1] and len(admissions)==2 and len(wire['requests'])==1


def test_cancel_during_input_preparation_is_responsive_and_waits_for_callback_end(native_wire):
    ai,wire=native_wire;entered=Event();release=Event();resource_lock=[]
    def inputs(runtime,value):
        entered.set();assert release.wait(3)
    row=request(ai,prepare_inputs=inputs)
    try:
        assert entered.wait(2)
        active=ai.generation(row['id'])
        assert active['input_preparation_active'] and active['prepare_started']
        assert not active['preparation_end_confirmed'] and not active['native_dispatch_started'] and not ai.slots[0]['busy']
        def acquire():
            acquired=ai.service.local_python.lock.acquire(timeout=.2);resource_lock.append(acquired)
            if acquired:ai.service.local_python.lock.release()
        probe=Thread(target=acquire);probe.start();probe.join(1)
        assert resource_lock==[True]
        started=time.monotonic();cancelled=ai.cancel(row['id'])
        assert time.monotonic()-started<.5 and cancelled['state']=='cancelling' and not cancelled['request_end_confirmed']
    finally:release.set()
    final=settled(ai,row['id'])
    assert final['state']=='cancelled' and final['request_end_confirmed'] and final['preparation_end_confirmed']
    assert not final['input_preparation_active'] and not wire['requests'] and not ai.slots[0]['busy']


def test_unproven_input_worker_end_keeps_parent_unknown_without_native_dispatch(native_wire):
    ai,wire=native_wire
    def inputs(runtime,value):
        error=PythonFailure('task_end_unknown',409,'The file-reader END is unproven.')
        error.details={'preparation_task_id':'exact-child'}
        raise error
    row=request(ai,prepare_inputs=inputs)
    final=settled(ai,row['id'])
    try:
        assert final['state']=='unknown' and not final['request_end_confirmed'] and not final['preparation_end_confirmed']
        assert final['error_details']['preparation_task_id']=='exact-child'
        assert not final['input_preparation_active'] and not ai.slots[0]['busy'] and not wire['requests']
    finally:ai._generation(row['id'],state='failed',request_end_confirmed=True,preparation_end_confirmed=True)


def test_exact_late_child_end_settles_parent_without_replaying_inputs_or_generation(native_wire,monkeypatch):
    ai,wire=native_wire;calls=[];done=[False];parent=[];binding=['another-request'];original=ai.service.task_models.status
    def status(child):
        if child!='exact-child':return original(child)
        return {'id':child,'parent_request_id':binding[0],'end_confirmed':done[0]}
    monkeypatch.setattr(ai.service.task_models,'status',status)
    def inputs(runtime,value):
        calls.append(1)
        error=PythonFailure('task_end_unknown',409,'The child END remains unproven.')
        error.details={'preparation_task_id':'exact-child'};raise error
    row=request(ai,prepare_inputs=inputs,on_accepted=lambda record:parent.append(record['id']))
    thread=ai.threads[row['id']];thread.join(3);assert not thread.is_alive()
    pending=ai.generation(row['id'])
    assert pending['state']=='unknown' and not pending['request_end_confirmed'] and calls==[1]
    done[0]=True
    assert not ai.generation(row['id'])['request_end_confirmed']
    binding[0]=None
    assert not ai.generation(row['id'])['request_end_confirmed']
    binding[0]=parent[0]
    final=ai.generation(row['id'])
    assert final['state']=='failed' and final['request_end_confirmed'] and final['preparation_end_confirmed']
    assert calls==[1] and not wire['requests'] and not ai.slots[0]['busy']
    assert row['id'] not in ai.threads and row['id'] not in ai.cancels


def test_root_runtime_forwarding_keeps_preparation_callback(native_wire):
    from spl.personal.generation_identity import loaded
    ai,wire=native_wire;calls=[];root=ai.owner
    other=root.runtime_for('qwen3.5-0.8b');assert other is not root
    other.loaded={**deepcopy(ai.loaded),'profile_id':other.bound_profile,
                  'model_identity':loaded(other.profile(other.bound_profile),{'release':'wire-fixture','sha256':'b'*64},backend='CPU',placement='host')}
    other.slots=[{'busy':False,'namespace':None}];other.port=ai.port;other.headers=ai.headers;other.server=ai.server
    try:
        row=root.chat({'profile_id':other.bound_profile,'session_id':'forwarded-input-work',
                       'messages':[{'role':'user','content':'Return a short neutral note.'}],
                       'tools':[],'max_tokens':32,'cache':False},prepare_inputs=lambda runtime,value:calls.append(runtime.bound_profile))
        final=settled(other,row['id'])
        assert final['state']=='succeeded' and calls==[other.bound_profile] and len(wire['requests'])==1
    finally:
        for thread in tuple(other.threads.values()):thread.join(3)
        other.loaded=other.server=None;other.slots=[]


def test_invalid_preparation_callback_is_refused_before_request_acceptance(native_wire):
    ai,wire=native_wire
    with pytest.raises(PythonFailure) as caught:request(ai,prepare_inputs='uploaded code is not a callback')
    assert caught.value.code=='invalid_schema' and not ai.generations and not wire['requests']
