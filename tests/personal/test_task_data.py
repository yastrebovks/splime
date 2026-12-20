"""Generated media stays bounded, task-scoped, and fenced until proven END."""
import json
from threading import Event
from types import SimpleNamespace
import wave
import pytest
from spl.personal.task_data import checkpoint,output_path,function_result,job
from spl.personal.task_media_worker import join_wavs
from spl.personal.local_python.service import PythonFailure
from .test_local_python import python_service
from .test_task_saved_results import saved


def progress(service):
    row=saved(service,task='tts.speak',profile_id='kokoro-en-v1-int8',engine='sherpa-onnx',state='queued',end_confirmed=False,result=None,
              input={'text':'Hello. Next sentence.'},input_media=[],usage={})
    out=service.task_models.root/row['id']/'outputs';out.mkdir(parents=True)
    path=out/'speech-0.wav'
    with wave.open(str(path),'wb') as stream:stream.setparams((1,2,16000,0,'NONE','not compressed'));stream.writeframes(b'\x01\x00'*16000)
    combined=join_wavs([path],out/'speech.wav')
    (out/'progress.json').write_text(json.dumps({'completed_units':1,'total_units':2,'audio':[{'path':str(path),'duration_s':1}],'combined':combined}))
    return row


def test_progress_audio_is_immutable_and_combined_partial_stays_task_scoped(python_service):
    service=python_service.service;row=progress(service);entity=row['id'];scope=('task',entity)
    assert checkpoint(service.task_models,entity) is None
    current=service.task_models.status(entity);assert current['result'] is None and current['completed_units']==1
    ref=current['output_fragments'][0]['audio'];assert service.media.resolve(ref,scope)['duration_s']==1
    assert checkpoint(service.task_models,entity) is None
    assert service.task_models.status(entity)['output_fragments']==current['output_fragments']
    # A stop can interrupt publication of the next combined file. Only the
    # immutable completed clip ledger is authoritative after END.
    (service.task_models.root/entity/'outputs/speech.wav').write_bytes(b'interrupted next output')
    result=checkpoint(service.task_models,entity,final=True);assert result['duration_s']==1
    for foreign in [('owner',service.store.owner_id),('function','other')]:
        with pytest.raises(PythonFailure) as caught:service.media.resolve(result['audio'],foreign)
        assert caught.value.code=='media_scope_denied'
    row=service.task_models._update(entity,input_scope=['function','parent'],end_confirmed=True)
    value=function_result(service,row,'parent');assert value['result']['audio']!=result['audio']
    assert service.media.resolve(value['result']['audio'],('function','parent'))['duration_s']==1
    assert service.media.metadata(value['result']['audio'],('function','parent'))['filename']=='speech.wav'
    assert function_result(service,row,'other')==row


def test_unknown_end_holds_partial_then_exact_end_promotes_without_replay(python_service,monkeypatch):
    service=python_service.service;row=progress(service);tasks=service.task_models;entity=row['id'];tasks.cancels[entity]=Event()
    monkeypatch.setattr(tasks,'_admit',lambda *a:tasks.holds.update({entity:{'memory_bytes':4096}}))
    monkeypatch.setattr(service.local_ai,'model',lambda _: {})
    def interrupted(*args):raise PythonFailure('task_end_unknown',409,'END unconfirmed')
    monkeypatch.setattr(tasks,'_data_native',interrupted)
    tasks._run(entity,None);current=tasks.status(entity)
    assert current['state']=='unknown' and current['result'] is None and entity in tasks.holds
    current=tasks.cancel(entity)
    assert current['end_confirmed'] and current['state']=='partial' and current['result']['duration_s']==1
    assert entity not in tasks.holds


@pytest.mark.parametrize('with_partial',[False,True])
@pytest.mark.parametrize('ended',[False,True])
def test_revoke_during_final_process_close_never_publishes_cancelling_with_end(python_service,monkeypatch,with_partial,ended):
    service=python_service.service;tasks=service.task_models
    row=progress(service) if with_partial else saved(service,task='tts.speak',profile_id='kokoro-en-v1-int8',
        engine='sherpa-onnx',state='queued',end_confirmed=False,result=None,input={'text':'Hello'},input_media=[],usage={})
    entity=row['id'];tasks.cancels[entity]=Event()
    monkeypatch.setattr(tasks,'_admit',lambda *a:tasks.holds.update({entity:{'memory_bytes':4096}}))
    monkeypatch.setattr(service.local_ai,'model',lambda _: {})
    def revoked(*args):raise PythonFailure('request_cancelled',409,'The Model API request was cancelled.')
    monkeypatch.setattr(tasks,'_data_native',revoked)
    # Precisely the observed race: failure is saved, then cancellation arrives
    # while the accepted worker is still draining, before positive END commit.
    class Closing:
        def close(self,force=False):
            tasks.cancel(entity)
            assert tasks._read(entity)['state']=='cancelling'
            return ended
    tasks.processes[entity]=Closing();tasks.threads[entity]=SimpleNamespace(is_alive=lambda:True)
    try:
        tasks._run(entity,None);current=tasks.status(entity)
        assert current['end_confirmed'] is ended and current['exit_confirmed'] is ended
        expected=('partial' if with_partial else 'cancelled') if ended else 'unknown'
        assert current['state']==expected
        assert (entity not in tasks.holds) is ended
        if with_partial and ended:assert current['result']['duration_s']==1
    finally:
        tasks.threads.pop(entity,None)
        # The controlled worker has now ended. Supply that positive fact only
        # after checking that unknown END retained its reservation above.
        tasks.processes[entity]=SimpleNamespace(close=lambda force=False:True)
        tasks.cancel(entity)


def test_cancel_after_output_publication_cannot_be_overwritten_by_success(python_service,monkeypatch):
    service=python_service.service;tasks=service.task_models;row=progress(service);entity=row['id']
    tasks.cancels[entity]=Event();tasks.threads[entity]=SimpleNamespace(is_alive=lambda:True)
    monkeypatch.setattr(tasks,'_admit',lambda *a:tasks.holds.update({entity:{'memory_bytes':4096}}))
    monkeypatch.setattr(service.local_ai,'model',lambda _: {})
    def publish_then_cancel(*args):
        result=checkpoint(tasks,entity,final=True)
        tasks.cancel(entity)
        return result
    monkeypatch.setattr(tasks,'_data_native',publish_then_cancel)
    try:
        tasks._run(entity,None);current=tasks.status(entity)
        assert current['state']=='partial' and current['end_confirmed'] and current['result']['duration_s']==1
        assert current['error_code']=='task_cancelled' and entity not in tasks.holds
    finally:tasks.threads.pop(entity,None)


def test_completed_task_is_immutable_when_cancel_arrives_after_positive_end(python_service):
    service=python_service.service;tasks=service.task_models;row=saved(service)
    tasks.cancels[row['id']]=Event()
    assert tasks.cancel(row['id'])==row
    assert not tasks.cancels[row['id']].is_set()
    assert tasks.status(row['id'])['state']=='succeeded' and tasks.status(row['id'])['result']==row['result']


def test_generated_paths_refuse_external_files_parent_traversal_and_aliases(tmp_path):
    out=tmp_path/'out';out.mkdir();inside=out/'data';inside.write_bytes(b'png');outside=tmp_path/'outside';outside.write_bytes(b'private')
    alias=out/'alias';alias.symlink_to(outside)
    for value in (outside,out/'../outside',alias):
        with pytest.raises(PythonFailure) as caught:output_path(value,out)
        assert caught.value.code=='runtime_invalid_output'
    assert output_path(inside,out)==inside


def test_unfit_docker_setup_is_refused_before_consent_download_or_dispatch(python_service,monkeypatch):
    service=python_service.service;profile=service.local_ai.profile('birefnet-lite-onnx')
    monkeypatch.setattr(service.placements,'docker',lambda:{'available':True,'memory_bytes':int(7.7*(1<<30))})
    monkeypatch.setattr(service.placements,'choose',lambda *a,**kw:pytest.fail('Unfit setup recorded a consent'))
    with pytest.raises(PythonFailure) as caught:service.task_setup.start(profile,{'catalog_digest':service.local_ai.digest,'placement':'docker','confirmations':[]})
    assert caught.value.code=='model_exceeds_docker_memory_limit' and 'On this computer' in caught.value.public_message
    assert service.task_setup.current is None


def test_voice_selection_never_supplies_runtime_flags_or_unreviewed_components():
    profile={'engine':{'id':'sherpa-onnx'},'tasks':{'tts.speak':{'default_voice':'alloy','voices':[{'id':'alloy','speaker_id':0,'locale':'en-US'}]}}}
    row={'task':'tts.speak','engine':'sherpa-onnx','input':{'text':'--provider=cuda; hello'},'options':{'speed':1.25}}
    components={k:'/fixed/'+k for k in ('weights','voices','tokens','lexicon_us')}
    value=job(row,profile,components,[],'/fixed/engine','/outputs')
    assert value['commands'][0][-1]=='--provider=cuda; hello'
    assert value['commands'][0][-2]=='--'
    assert '--provider=cpu' in value['commands'][0] and '--sid=0' in value['commands'][0]
    assert '--speed=1.25' in value['commands'][0]


def test_generated_disk_forecast_covers_bounded_pcm_and_unknown_image_headers():
    from spl.personal.task_data import disk_reservation
    speech={'task':'tts.speak','input':{'text':'Sentence. '*100}}
    assert disk_reservation(speech,{})>=7200*48000*2*4
    images={'task':'image.remove_background','input_media':[{'width':None,'height':None}]*16}
    assert disk_reservation(images,{'tasks':{'image.remove_background':{'max_pixels':16777216}}})>=16*16777216*10
