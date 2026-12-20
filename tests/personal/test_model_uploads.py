"""Binary model upload durability, exact retry and owned-file cleanup."""
import base64
import hashlib
import io
from contextlib import contextmanager
from uuid import uuid4

import pytest

from .test_local_control import local,login
from .test_local_python import python_service
from .test_stage2_b7_imports import imports,gguf,start
from spl.personal.local_python.service import PythonFailure
from spl.personal.model_imports import ModelImports,UPLOAD_CHUNK_BYTES


def begin(imports,path,**changes):
    return imports.upload_start({'operation_id':str(uuid4()),'filename':path.name,'bytes':path.stat().st_size,**changes})


def send(imports,upload,raw,offset=0):
    return imports.upload_binary(upload['id'],raw,offset,hashlib.sha256(raw).hexdigest())


def test_lost_upload_and_finish_responses_survive_reload_and_restart(imports,tmp_path):
    source=gguf(tmp_path/'source.gguf');raw=source.read_bytes();upload=begin(imports,source)
    # A lost start response is looked up by the stable client operation.
    assert imports.upload_list(upload['operation_id'])==[upload]
    assert imports.upload_start({k:upload[k] for k in ('operation_id','filename','bytes')})==upload
    cut=128;first=send(imports,upload,raw[:cut]);assert first['completed_bytes']==cut
    # Re-open the same persisted upload; no transfer starts on a read.
    restored=ModelImports(imports.owner)
    assert restored.upload_status(upload['id'])['completed_bytes']==cut
    assert send(restored,upload,raw[:cut])['completed_bytes']==cut
    send(restored,upload,raw[cut:],cut)
    review=restored.upload_finish(upload['id'])
    assert review['files'][0]['uploaded_filename']=='source.gguf'
    assert restored.upload_finish(upload['id'])==review
    again=ModelImports(imports.owner)
    assert again.upload_status(upload['id'])['review']==review
    assert again.upload_finish(upload['id'])==review
    assert source.read_bytes()==raw


def test_cancel_and_replacement_keep_the_selected_original_and_old_review_separate(imports,tmp_path):
    old=gguf(tmp_path/'old.gguf');new=gguf(tmp_path/'new.gguf')
    upload=begin(imports,old);send(imports,upload,old.read_bytes());review=imports.upload_finish(upload['id'])
    status=imports.upload_cancel(upload['id']);assert status['state']=='cancelled'
    assert old.is_file() and new.is_file()
    with pytest.raises(PythonFailure):imports.upload_finish(upload['id'])
    replacement=begin(imports,new);send(imports,replacement,new.read_bytes())
    current=imports.upload_finish(replacement['id'])
    assert current['upload_id']==replacement['id'] and current['id']!=review['id']
    assert current['files'][0]['uploaded_filename']=='new.gguf'
    with pytest.raises(PythonFailure):start(imports,review)


@pytest.mark.parametrize('replacement',['regular','symlink'])
def test_cancel_never_removes_a_replacement_file(imports,tmp_path,replacement):
    source=gguf(tmp_path/'original.gguf');upload=begin(imports,source)
    owned=imports.upload_root/(upload['id']+'.gguf');owned.unlink()
    if replacement=='symlink':owned.symlink_to(source)
    else:owned.write_bytes(b'foreign replacement retained')
    result=imports.upload_cancel(upload['id'])
    assert result['state']=='cancelled' and result.get('cleanup_warning')
    assert owned.exists() and source.is_file()


def test_missing_or_changed_upload_is_not_reported_as_ready_after_restart(imports,tmp_path):
    source=gguf(tmp_path/'source.gguf');upload=begin(imports,source);send(imports,upload,source.read_bytes())
    imports.upload_finish(upload['id'])
    (imports.upload_root/(upload['id']+'.gguf')).unlink()
    restored=ModelImports(imports.owner);status=restored.upload_status(upload['id'])
    assert status['state']=='failed' and status['error']
    with pytest.raises(PythonFailure):restored.upload_finish(upload['id'])


def test_import_create_retry_reuses_accepted_copy_and_preserves_finished_upload_status(imports,tmp_path):
    source=gguf(tmp_path/'source.gguf');raw=source.read_bytes();upload=begin(imports,source);send(imports,upload,raw)
    review=imports.upload_finish(upload['id'])
    value={'operation_id':str(uuid4()),'preview_id':review['id'],'preview_digest':review['digest'],
           'name':'Synthetic import','lineage':[],'license':'Not provided','consent':True}
    job=imports.create(value);imports.thread.join(5)
    again=imports.create(value)
    assert again['id']==job['id'] and len(imports.list())==1 and again['state']=='ready'
    status=imports.upload_status(upload['id'])
    assert status['state']=='imported' and status['import_id']==job['id']
    assert imports.upload_finish(upload['id'])==review
    assert not (imports.upload_root/(upload['id']+'.gguf')).exists() and source.read_bytes()==raw


def test_binary_blocks_are_larger_than_legacy_but_integrity_and_offsets_still_apply(imports,tmp_path):
    source=gguf(tmp_path/'source.gguf');raw=source.read_bytes()+b'\0'*(2<<20);source.write_bytes(raw)
    upload=begin(imports,source);assert upload['max_chunk_bytes']==UPLOAD_CHUNK_BYTES
    with pytest.raises(PythonFailure):imports.upload_binary(upload['id'],raw,0,'0'*64)
    assert imports.upload_status(upload['id'])['completed_bytes']==0
    accepted=send(imports,upload,raw)
    assert accepted['completed_bytes']==len(raw)
    assert send(imports,upload,raw)==accepted
    changed=raw[:-1]+b'x'
    with pytest.raises(PythonFailure):send(imports,upload,changed)
    assert imports.upload_status(upload['id'])['completed_bytes']==len(raw)


def test_upload_spool_reads_remain_bounded_and_failed_hash_commits_no_bytes(imports,tmp_path):
    source=gguf(tmp_path/'source.gguf');raw=source.read_bytes()+b'\0'*(2<<20);source.write_bytes(raw);upload=begin(imports,source)
    class Bounded(io.BytesIO):
        def read(self,count=-1):
            assert 0<count<=1<<20,'The upload worker attempted to buffer a complete network block'
            return super().read(count)
    with pytest.raises(PythonFailure):imports.upload_stream(upload['id'],Bounded(raw),0,'0'*64,len(raw))
    assert imports.upload_status(upload['id'])['completed_bytes']==0
    result=imports.upload_stream(upload['id'],Bounded(raw),0,hashlib.sha256(raw).hexdigest(),len(raw))
    assert result['completed_bytes']==len(raw)


def test_legacy_base64_api_is_still_supported(imports,tmp_path):
    source=gguf(tmp_path/'source.gguf');raw=source.read_bytes();upload=begin(imports,source)
    result=imports.upload_chunk(upload['id'],{'offset':0,'content_base64':base64.b64encode(raw).decode(),'sha256':hashlib.sha256(raw).hexdigest()})
    assert result['completed_bytes']==len(raw) and imports.upload_finish(upload['id'])['upload_id']==upload['id']


def test_upload_handle_applies_template_without_exposing_or_requiring_an_original_path(imports,tmp_path):
    source=gguf(tmp_path/'source.gguf');upload=begin(imports,source);send(imports,upload,source.read_bytes())
    imports.upload_finish(upload['id']);template='{{ messages[-1].content }}'
    review=imports.preview({'upload_id':upload['id'],'template':template})
    assert review['template']==template and review['upload_id']==upload['id']
    assert review['files'][0]['uploaded_filename']==source.name
    assert imports.upload_status(upload['id'])['review']==review
    assert imports.upload_finish(upload['id'])==review
    assert ModelImports(imports.owner).upload_status(upload['id'])['review']==review


def test_retry_uses_the_same_verified_managed_copy_after_browser_input_cleanup(imports,tmp_path,monkeypatch):
    source=gguf(tmp_path/'source.gguf');upload=begin(imports,source);send(imports,upload,source.read_bytes())
    review=imports.upload_finish(upload['id']);cleanup=imports._cleanup_copied_uploads
    def fail_after_copy(job):
        cleanup(job)
        raise PythonFailure('controlled_setup_failure',409,'Controlled failure after the managed copy.')
    monkeypatch.setattr(imports,'_cleanup_copied_uploads',fail_after_copy)
    job=start(imports,review);imports.thread.join(5);failed=imports.get(job['id'])
    assert failed['state']=='failed' and failed['completed_files'][0]['sha256']
    assert imports.upload_status(upload['id'])['state']=='imported'
    monkeypatch.setattr(imports,'_cleanup_copied_uploads',cleanup)
    accepted=imports.retry(job['id']);assert accepted['id']==job['id']
    imports.thread.join(5);ready=imports.get(job['id'])
    assert ready['state']=='ready' and ready['profile']['id']=='import-'+job['id'] and len(imports.list())==1
    assert not ready.get('cleanup_warning') and imports.retry(job['id'])['retry_count']==1


def test_retry_requires_unchanged_source_when_no_managed_completion_exists(imports,tmp_path,monkeypatch):
    source=gguf(tmp_path/'source.gguf');copy=imports._copy
    monkeypatch.setattr(imports,'_copy',lambda job:imports._save(job,state='failed',error='Controlled interruption before copying.'))
    job=start(imports,imports.preview({'path':str(source)}));imports.thread.join(5)
    monkeypatch.setattr(imports,'_copy',copy)
    source.write_bytes(source.read_bytes()+b'x')
    with pytest.raises(PythonFailure) as error:imports.retry(job['id'])
    assert error.value.code=='import_source_changed' and len(imports.list())==1
    assert imports.get(job['id'])['state']=='failed'


@pytest.mark.parametrize('replace_partial',[False,True])
def test_retry_replaces_only_its_own_interrupted_local_copy(imports,tmp_path,monkeypatch,replace_partial):
    import spl.personal.model_imports as module
    source=gguf(tmp_path/'source.gguf');raw=source.read_bytes();actual=module.local_file
    @contextmanager
    def interrupted(path,expected=None,**kwargs):
        with actual(path,expected,**kwargs) as (stream,stamp):
            if str(path)!=str(source):yield stream,stamp;return
            class Reader:
                reads=0
                def fileno(self):return stream.fileno()
                def read(self,count):
                    self.reads+=1
                    if self.reads>1:raise OSError('Controlled interrupted source read')
                    return stream.read(count)
            yield Reader(),stamp
    monkeypatch.setattr(module,'local_file',interrupted)
    job=start(imports,imports.preview({'path':str(source)}));imports.thread.join(5)
    assert imports.get(job['id'])['state']=='failed'
    target=imports.managed(job['id'])/'weights.gguf'
    assert target.is_file()
    monkeypatch.setattr(module,'local_file',actual)
    if replace_partial:
        other=tmp_path/'foreign.gguf';other.write_bytes(b'Unrecognized managed-file replacement');other.replace(target)
    imports.retry(job['id']);imports.thread.join(5);result=imports.get(job['id'])
    if replace_partial:
        assert result['state']=='failed' and result['error_code']=='import_managed_changed'
        assert target.read_bytes()==b'Unrecognized managed-file replacement'
    else:assert result['state']=='ready' and target.read_bytes()==raw
    assert source.read_bytes()==raw and len(imports.list())==1


def test_remote_import_reuses_a_verified_existing_cache_file_without_network(imports,tmp_path,monkeypatch):
    source=gguf(tmp_path/'weights.gguf');raw=source.read_bytes();sha=hashlib.sha256(raw).hexdigest()
    file={'kind':'huggingface','repo':'owner/model','revision':'a'*40,'filename':'weights.gguf','role':'weights',
          'source':{'url':'https://huggingface.co/owner/model/resolve/'+'a'*40+'/weights.gguf'},'sha256':sha,'bytes':len(raw),'metadata':None}
    candidate=imports.owner._artifact({'name':'weights.gguf','format':'gguf','bytes':len(raw),'sha256':sha});candidate.write_bytes(raw)
    monkeypatch.setattr(imports,'_hf_metadata',lambda value:{'files':[file],'license':None})
    def forbidden():pytest.fail('A verified cache hit started a weight download')
    monkeypatch.setattr(imports.owner,'artifact_transport_factory',forbidden)
    review=imports.preview({'repo':'owner/model','revision':'a'*40,'filename':'weights.gguf'})
    job=start(imports,review);imports.thread.join(5);ready=imports.get(job['id'])
    assert ready['state']=='ready' and ready['reused_bytes']==len(raw)
    assert (imports.managed(job['id'])/'weights.gguf').read_bytes()==raw and candidate.read_bytes()==raw


@pytest.mark.asyncio
async def test_binary_http_auth_body_limit_and_recovery(local,tmp_path,monkeypatch):
    service,auth,_,app=local;client,h=await login(app,auth)
    cache=tmp_path/'synthetic-cache';cache.mkdir();monkeypatch.setattr(service.local_ai,'cache',cache)
    source=gguf(tmp_path/'http.gguf');raw=source.read_bytes()+b'\0'*(2<<20)
    value={'operation_id':str(uuid4()),'filename':'http.gguf','bytes':len(raw)}
    result=await client.post('/personal/v1/local-ai/imports/uploads',headers=h,json=value)
    assert result.status_code==200,await result.get_json()
    upload=(await result.get_json())['data'];url='/personal/v1/local-ai/imports/uploads/'+upload['id']
    result=await client.put(url+'/chunks?offset=0',headers={'Host':h['Host'],'Origin':h['Origin']},data=raw)
    assert result.status_code in {401,403}
    headers={**h,'Content-Type':'application/octet-stream','X-Content-SHA256':hashlib.sha256(raw).hexdigest()}
    async def forbid_buffered_body(*args,**kwargs):pytest.fail('The binary upload cached the full request body')
    with monkeypatch.context() as patch:
        patch.setattr(app.request_class,'get_data',forbid_buffered_body)
        result=await client.put(url+'/chunks?offset=0',headers=headers,data=raw)
    assert result.status_code==200 and (await result.get_json())['data']['completed_bytes']==len(raw)
    result=await client.post(url+'/finish',headers=h,json={});assert result.status_code==200
    review=(await result.get_json())['data']
    result=await client.get(url,headers=h)
    assert result.status_code==200 and (await result.get_json())['data']['review']==review
    result=await client.get('/personal/v1/local-ai/imports/uploads?operation_id='+value['operation_id'],headers=h)
    assert (await result.get_json())['data'][0]['id']==upload['id']
    result=await client.put(url+'/chunks?offset=0',headers=headers,data=b'0'*(UPLOAD_CHUNK_BYTES+1))
    assert result.status_code==413
    result=await client.post('/personal/v1/local-ai/imports/uploads',headers=h,json={**value,'filename':'x'*(2<<20)})
    assert result.status_code==413
