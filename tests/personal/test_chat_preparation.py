"""Supervised attachment decoding: real tiny workers, no downloads/models."""
from copy import deepcopy
import json
from pathlib import Path
import sys
from threading import Event,Thread
import time
from types import SimpleNamespace

import pytest

from spl.personal.chat_preparation import prepare
from spl.personal.database import decode
from spl.personal.local_python.service import PythonFailure
from .test_local_python import python_service


def rows(service):
    with service.store.transaction() as conn:
        return [decode(r[0]) for r in conn.execute("SELECT body FROM task_model_runs WHERE json_extract(body,'$.preparation_kind')='chat_document'")]


@pytest.fixture
def preparation(python_service,tmp_path,monkeypatch):
    service=python_service.service;tasks=service.task_models
    monkeypatch.setattr(tasks.owner,'cache',tmp_path/'reader-cache')
    receipt=tasks.owner.cache/'task-media/ready.json';receipt.parent.mkdir(parents=True)
    receipt.write_text(json.dumps({'python':sys.executable}))
    resources=deepcopy(service.host.resources())
    resources['policy']['limits'].update(memory_cap_bytes=4<<30,cpu_millicores=8000,processes=32,disk_reserve_bytes=0)
    resources['inventory']['readings']['available_memory']['value']=8<<30
    resources['inventory']['readings']['disk_free']['value']=8<<30
    def current():
        value=deepcopy(resources);value['inventory']['sampled_at']=time.time();return value
    monkeypatch.setattr(service.host,'resources',current)
    monkeypatch.setattr(service.host,'policy',lambda:deepcopy(resources['policy']))
    monkeypatch.setattr(tasks.pressure,'check',lambda:None)
    process=tasks._process;commands=[]
    def worker(body):
        script='import json,sys,time\nfrom pathlib import Path\njob=json.loads(Path(sys.argv[1]).read_text())\n'+body
        def launch(entity,command,**kwargs):
            commands.append((entity,command))
            return process(entity,[sys.executable,'-I','-c',script,command[-1]],**kwargs)
        monkeypatch.setattr(tasks,'_process',launch)
    yield SimpleNamespace(service=service,tasks=tasks,receipt=receipt,resources=resources,worker=worker,commands=commands)


def test_reader_uses_real_owned_process_admission_and_end_then_removes_duplicate_input(preparation):
    x=preparation;observed=[]
    x.worker("Path(job['result_path']).write_text(json.dumps({'ok':True,'result':{'text':'invoice 74213','receipt':{'pages':1,'text_pages':[1],'ocr_pages':[]}}}))")
    def guard():
        held=list(x.tasks.holds.values())
        if held:observed.append(held[0].copy())
    result=prepare(x.service,b'%PDF-fixture','invoice.pdf','application/pdf',max_bytes=2048,guard=guard,parent_request_id='parent-request')
    assert result['text']=='invoice 74213' and result['receipt']['pages']==1
    row=rows(x.service)[0];folder=x.tasks.root/row['id']
    assert row['state']=='succeeded' and row['end_confirmed'] and row['dispatched']
    assert row['parent_request_id']=='parent-request' and row['process_identity']['pid']>0
    assert row['input_preparation'] and x.tasks.list()==[]
    assert observed and observed[0]['memory_bytes']==512<<20 and observed[0]['processes']==3
    assert not (folder/'input').exists() and not (folder/'prepared').exists()
    status=json.loads((Path(row['process_directory'])/'status.json').read_text())
    assert status['exit_confirmed'] is True
    for mapping in (x.tasks.holds,x.tasks.cancels,x.tasks.guards,x.tasks.threads,x.tasks.processes,x.tasks.sampled):assert row['id'] not in mapping


def test_resource_rejection_precedes_input_copy_and_worker_dispatch(preparation):
    x=preparation;x.resources['policy']['limits']['memory_cap_bytes']=1<<20
    x.worker("raise AssertionError('worker must not start')")
    with pytest.raises(PythonFailure) as caught:
        prepare(x.service,b'private bytes','not-copied.pdf','application/pdf',max_bytes=2048)
    assert caught.value.code=='model_exceeds_memory_limit' and x.commands==[]
    row=rows(x.service)[0];assert row['end_confirmed'] and not row['dispatched'] and row['state']=='failed'
    assert not (x.tasks.root/row['id']/'input').exists() and row['id'] not in x.tasks.holds


@pytest.mark.parametrize('receipt',['absent','malformed','oversized','nonobject','missing-python'])
def test_missing_reader_is_explicit_without_task_or_process(preparation,receipt):
    x=preparation
    if receipt=='absent':x.receipt.unlink()
    elif receipt=='malformed':x.receipt.write_text('{not JSON')
    elif receipt=='oversized':x.receipt.write_text(' '*65537)
    elif receipt=='nonobject':x.receipt.write_text('[]')
    else:x.receipt.write_text(json.dumps({'python':'/missing/reader-python'}))
    with pytest.raises(PythonFailure) as caught:
        prepare(x.service,b'input','scan.png','image/png',max_bytes=2048)
    assert caught.value.code=='chat_document_preparation_unavailable'
    assert rows(x.service)==[] and x.commands==[]


def test_cancel_during_real_worker_wait_confirms_end_and_preserves_parent_error(preparation):
    x=preparation;cancel=Event();outcome=[]
    ready=x.tasks.root/'worker-ready'
    x.worker('Path('+repr(str(ready))+').touch()\ntime.sleep(60)')
    def guard():
        if cancel.is_set():raise PythonFailure('task_cancelled',409,'Stopped file reading.')
    def run():
        try:prepare(x.service,b'original','scan.png','image/png',max_bytes=2048,guard=guard)
        except PythonFailure as error:outcome.append(error)
    thread=Thread(target=run);thread.start();deadline=time.monotonic()+15
    while not ready.exists() and thread.is_alive() and time.monotonic()<deadline:time.sleep(.02)
    assert ready.exists();cancel.set();thread.join(20)
    assert not thread.is_alive() and outcome[0].code=='task_cancelled'
    row=rows(x.service)[0];assert row['state']=='cancelled' and row['end_confirmed']
    assert row['id'] not in x.tasks.holds and row['id'] not in x.tasks.processes
    assert not (x.tasks.root/row['id']/'input').exists()


@pytest.mark.parametrize('failure',['invalid-shape','invalid-json','oversized-text','worker-error'])
def test_worker_failures_are_structured_complete_and_release_only_proven_work(preparation,failure):
    x=preparation
    bodies={
        'invalid-shape':"Path(job['result_path']).write_text(json.dumps({'ok':True,'result':{'text':42}}))",
        'invalid-json':"Path(job['result_path']).write_text('{not JSON')",
        'oversized-text':"Path(job['result_path']).write_text(json.dumps({'ok':True,'result':{'text':'Ω'*2049,'receipt':{}}},ensure_ascii=False))",
        'worker-error':"Path(job['result_path']).write_text(json.dumps({'ok':False,'error_code':'chat_document_invalid'}));raise SystemExit(1)",
    }
    x.worker(bodies[failure])
    with pytest.raises(PythonFailure) as caught:
        prepare(x.service,b'input','document.pdf','application/pdf',max_bytes=2048)
    assert caught.value.code==('chat_attachment_too_large' if failure=='oversized-text' else 'chat_document_invalid')
    row=rows(x.service)[0];assert row['state']=='failed' and row['end_confirmed']
    assert row['id'] not in x.tasks.holds and not (x.tasks.root/row['id']/'input').exists()


def test_json_wrapper_escaping_does_not_reject_in_budget_complete_text(preparation):
    x=preparation
    x.worker("Path(job['result_path']).write_text(json.dumps({'ok':True,'result':{'text':'\\\\'*65536,'receipt':{}}}))")
    result=prepare(x.service,b'input','document.pdf','application/pdf',max_bytes=65536)
    assert result['text']=='\\'*65536


def test_unproven_end_keeps_hold_input_and_bound_recovery_then_cleans_on_exact_end(preparation,monkeypatch):
    x=preparation;ended=[False]
    fake=SimpleNamespace(close=lambda **kw:ended[0])
    def unknown(entity,command):
        x.tasks.processes[entity]=fake
        x.tasks._update(entity,dispatched=True)
        raise PythonFailure('task_end_unknown',409,'END is unproven.')
    monkeypatch.setattr(x.tasks,'_process',unknown)
    with pytest.raises(PythonFailure) as caught:
        prepare(x.service,b'kept until END','document.pdf','application/pdf',max_bytes=2048,parent_request_id='parent')
    assert caught.value.code=='task_end_unknown'
    row=rows(x.service)[0];entity=row['id']
    assert caught.value.details['preparation_task_id']==entity and row['parent_request_id']=='parent'
    assert row['state']=='unknown' and not row['end_confirmed'] and entity in x.tasks.holds
    assert (x.tasks.root/entity/'input').read_bytes()==b'kept until END'
    ended[0]=True
    final=x.tasks.cancel(entity)
    assert final['end_confirmed'] and entity not in x.tasks.holds
    assert not (x.tasks.root/entity/'input').exists() and not (x.tasks.root/entity/'prepared').exists()


def test_restart_confirms_original_process_end_without_replay_and_cleans_private_copy(preparation):
    from spl.personal.task_models import TaskModels
    x=preparation
    x.worker("Path(job['result_path']).write_text(json.dumps({'ok':True,'result':{'text':'original result','receipt':{}}}))")
    prepare(x.service,b'original','document.pdf','application/pdf',max_bytes=2048)
    row=rows(x.service)[0];directory=x.tasks.root/row['id']
    # Reconstruct the crash window after native END and before parent cleanup.
    (directory/'input').write_bytes(b'private duplicate after crash')
    (directory/'prepared').mkdir()
    x.tasks._update(row['id'],state='unknown',end_confirmed=False)
    recovered=TaskModels(x.service)
    try:
        current=recovered.status(row['id'])
        assert current['end_confirmed'] and current['state']=='interrupted'
        assert len(x.commands)==1 and recovered.holds=={}
        assert not (directory/'input').exists() and not (directory/'prepared').exists()
    finally:recovered.close()
