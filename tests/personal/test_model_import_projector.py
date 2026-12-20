"""Explicit optional projector imports bind roles without rewriting old models."""
from copy import deepcopy
import hashlib
from pathlib import Path
from uuid import uuid4

import pytest

from spl.personal.local_python.service import PythonFailure
from spl.personal.model_blobs import ModelBlobs
from spl.personal.model_imports import ModelImports
from .test_local_python import python_service
from .test_stage2_b7_imports import imports, gguf, start


def finish(manager, review):
    job=start(manager,review);manager.thread.join(5)
    assert not manager.thread.is_alive()
    result=manager.get(job['id'])
    assert result['state']=='ready',result.get('error')
    return result


def test_projector_is_a_required_manifest_component_and_installed_role(imports,tmp_path):
    weights=gguf(tmp_path/'weights.gguf');projector=gguf(tmp_path/'mmproj.gguf',arch='clip')
    review=imports.preview({'path':str(weights),'projector_path':str(projector)})
    result=finish(imports,review);p=result['profile'];model=imports.owner.models[p['id']]
    assert [c['role'] for c in p['components']]==['weights','projector']
    assert [f['name'] for f in p['files']]==['weights.gguf','projector.gguf']
    assert p['bytes']==weights.stat().st_size+projector.stat().st_size==review['total_bytes']
    assert all({k:c[k] for k in ('name','bytes','sha256')}=={k:f[k] for k in ('name','bytes','sha256')} for c,f in zip(p['components'],p['files']))
    assert p['tasks']=={'chat':{},'vision.describe':{}}
    assert p['modalities']=={'input':['text','image'],'output':['text']}
    assert 'unmeasured' in p['projector_use'] and 'Recorded only' not in p['projector_use']
    assert p['selected_runtime']['runtime_self_test']=='NOT_RUN'
    assert model['state']=='needs_setup'
    assert model['task_components']=={'weights':str(imports.managed(result['id'])/'weights.gguf'),'projector':str(imports.managed(result['id'])/'projector.gguf')}
    loaded=ModelImports(imports.owner)
    assert loaded.profiles()[0]['components']==p['components']


def test_embedding_rejects_a_projector_before_copy(imports,tmp_path):
    with pytest.raises(PythonFailure) as caught:
        imports.preview({'path':str(gguf(tmp_path/'weights.gguf')),'projector_path':str(gguf(tmp_path/'mmproj.gguf',arch='clip')),'task':'text.embed'})
    assert caught.value.code=='import_projector_task' and not imports.jobs


def test_legacy_record_only_projector_is_not_promoted_on_reload(imports,tmp_path):
    result=finish(imports,imports.preview({'path':str(gguf(tmp_path/'old.gguf'))}))
    old=deepcopy(result);old['profile']['projector']={'path':str(tmp_path/'not-reviewed.gguf'),'sha256':'a'*64}
    old['profile']['projector_sha256']='a'*64
    imports._save(imports.jobs[old['id']],profile=old['profile'])
    restored=ModelImports(imports.owner).profiles()[0]
    assert 'projector' not in {c['role'] for c in restored['components']}
    assert restored['tasks']=={'chat':{}} and 'task_components' not in imports.owner.models[restored['id']]


@pytest.mark.parametrize('remove_original_first',[False,True])
def test_new_vision_variant_reuses_weights_and_survives_original_import_removal(imports,tmp_path,monkeypatch,remove_original_first):
    owner=imports.owner
    original=gguf(tmp_path/'original.gguf');base=finish(imports,imports.preview({'path':str(original)}));bp=base['profile']
    owner.models[bp['id']].update(state='ready',hash_verified=True)
    # The fixture relocates cache after service construction; use the normal
    # blob manager in this isolated cache, without touching the owner's cache.
    owner.service.blobs=ModelBlobs(owner.service)
    projector=gguf(tmp_path/'mmproj.gguf',arch='clip')
    review=imports.preview({'existing_profile_id':bp['id'],'projector_path':str(projector)})
    assert review['total_bytes']==projector.stat().st_size
    assert review['reused_bytes']==original.stat().st_size
    checks=[];real_check=imports.storage_check
    monkeypatch.setattr(imports,'storage_check',lambda n,**kw:(checks.append(n),real_check(n,**kw))[-1])
    new=finish(imports,review);p=new['profile'];weight=p['components'][0]
    assert checks[0]==projector.stat().st_size+owner.snapshot['runtime']['bytes']*4
    assert 'import_id' not in weight and weight['sha256']==bp['files'][0]['sha256']
    shared=owner._artifact(weight)
    assert shared.is_file() and shared==Path(owner.models[p['id']]['task_components']['weights'])
    assert not (imports.managed(new['id'])/'weights.gguf').exists()
    assert hashlib.sha256(shared.read_bytes()).hexdigest()==weight['sha256']
    before=original.read_bytes();old_profile=deepcopy(imports.jobs[base['id']]['profile'])
    order=[base['id'],new['id']] if remove_original_first else [new['id'],base['id']]
    imports.delete(order[0],{'operation_id':str(uuid4()),'delete_managed_files':True,'consent':True})
    assert shared.is_file() and original.read_bytes()==before
    if not remove_original_first:assert owner._artifact(bp['files'][0]).is_file()
    imports.delete(order[1],{'operation_id':str(uuid4()),'delete_managed_files':True,'consent':True})
    assert {k:v for k,v in imports.jobs[base['id']]['profile'].items() if k!='deleted'}==old_profile
    assert shared.is_file() and original.read_bytes()==before


def test_reused_profile_review_pins_version_and_available_weight_file(imports,tmp_path):
    base=finish(imports,imports.preview({'path':str(gguf(tmp_path/'original.gguf'))}));bp=base['profile']
    imports.owner.models[bp['id']].update(state='ready',hash_verified=True)
    projector=gguf(tmp_path/'mmproj.gguf',arch='clip')
    review=imports.preview({'existing_profile_id':bp['id'],'projector_path':str(projector)})
    changed=deepcopy(bp);changed['revision']='changed';imports._save(imports.jobs[base['id']],profile=changed)
    with pytest.raises(PythonFailure) as caught:start(imports,review)
    assert caught.value.code=='import_source_changed'
    assert len(imports.jobs)==1


@pytest.mark.parametrize('change',['projector','weights'])
def test_source_replacement_requires_a_new_projector_variant_review(imports,tmp_path,change):
    base=finish(imports,imports.preview({'path':str(gguf(tmp_path/'original.gguf'))}));bp=base['profile']
    imports.owner.models[bp['id']].update(state='ready',hash_verified=True)
    projector=gguf(tmp_path/'mmproj.gguf',arch='clip')
    review=imports.preview({'existing_profile_id':bp['id'],'projector_path':str(projector)})
    target=projector if change=='projector' else imports.owner._artifact(bp['files'][0])
    replacement=gguf(tmp_path/'replacement.gguf');replacement.replace(target)
    with pytest.raises(PythonFailure) as caught:start(imports,review)
    assert caught.value.code=='import_source_changed' and len(imports.jobs)==1


def test_existing_profile_needs_verified_ready_weights_before_review(imports,tmp_path):
    base=finish(imports,imports.preview({'path':str(gguf(tmp_path/'original.gguf'))}))
    with pytest.raises(PythonFailure) as caught:
        imports.preview({'existing_profile_id':base['profile']['id'],'projector_path':str(gguf(tmp_path/'mmproj.gguf',arch='clip'))})
    assert caught.value.code=='import_component_missing' and len(imports.jobs)==1


def test_browser_projector_upload_is_explicit_data_then_reused_weight_review(imports,tmp_path):
    base=finish(imports,imports.preview({'path':str(gguf(tmp_path/'original.gguf'))}))
    imports.owner.models[base['profile']['id']].update(state='ready',hash_verified=True)
    imports.owner.service.blobs=ModelBlobs(imports.owner.service)
    raw=gguf(tmp_path/'mmproj.gguf',arch='clip').read_bytes()
    upload=imports.upload_start({'operation_id':str(uuid4()),'filename':'mmproj.gguf','bytes':len(raw),'purpose':'projector'})
    imports.upload_binary(upload['id'],raw,0,hashlib.sha256(raw).hexdigest())
    uploaded=imports.upload_finish(upload['id'])
    assert uploaded['state']=='uploaded' and uploaded['purpose']=='projector'
    assert uploaded['metadata']['architecture']=='clip' and 'review' not in uploaded
    assert imports.upload_finish(upload['id'])==uploaded and not imports.jobs.get(upload['id'])
    review=imports.preview({'existing_profile_id':base['profile']['id'],'projector_upload_id':upload['id']})
    assert review['files'][-1]['uploaded_filename']=='mmproj.gguf'
    result=finish(imports,review)
    assert result['profile']['components'][-1]['role']=='projector'
    assert imports.upload_status(upload['id'])['state']=='imported'
    assert not (imports.upload_root/(upload['id']+'.gguf')).exists()


def test_projector_handle_does_not_accept_a_weights_upload(imports,tmp_path):
    raw=gguf(tmp_path/'weights.gguf').read_bytes()
    upload=imports.upload_start({'operation_id':str(uuid4()),'filename':'weights.gguf','bytes':len(raw)})
    imports.upload_binary(upload['id'],raw,0,hashlib.sha256(raw).hexdigest());imports.upload_finish(upload['id'])
    with pytest.raises(PythonFailure) as caught:
        imports.preview({'path':str(gguf(tmp_path/'another.gguf')),'projector_upload_id':upload['id']})
    assert caught.value.code=='import_projector_upload' and not imports.jobs


@pytest.mark.parametrize('legacy_components',['missing',None])
def test_explicit_new_review_reuses_legacy_weights_without_rebinding_old_projector(imports,tmp_path,legacy_components):
    base=finish(imports,imports.preview({'path':str(gguf(tmp_path/'original.gguf'))}))
    old=deepcopy(base['profile'])
    if legacy_components=='missing':old.pop('components')
    else:old['components']=None
    old.update(projector={'path':'/old/unreviewed/projector.gguf','sha256':'a'*64},projector_sha256='a'*64)
    imports._save(imports.jobs[base['id']],profile=old)
    imports.owner.models[old['id']].update(state='ready',hash_verified=True)
    # Existing ready caches have already been content-addressed by ordinary
    # setup. Copy no weights and do not reread their content for migration.
    component={**old['files'][0],'role':'weights'}
    blob=imports.owner.cache/'models'/'blobs'/component['sha256'];blob.parent.mkdir(parents=True,exist_ok=True)
    blob.hardlink_to(imports.owner._artifact(component))
    from spl.personal.local_python.environment import write_json
    write_json(imports.owner.root/('model-'+old['id']+'.json'),imports.owner.models[old['id']])
    review=imports.preview({'existing_profile_id':old['id'],'projector_path':str(gguf(tmp_path/'mmproj.gguf',arch='clip'))})
    assert review['files'][0]['path']==str(blob) and review['reused_bytes']==component['bytes']
    # The existing blob can be referenced through the normal manager; this
    # avoids migration of the deliberately old profile fixture itself.
    manager=ModelBlobs.__new__(ModelBlobs);manager.service=imports.owner.service
    manager.root=blob.parent;manager.namespace=imports.owner.service.store.owner_id;manager.manifest=blob.parent.parent/'references.json'
    imports.owner.service.blobs=manager
    new=finish(imports,review)
    assert new['profile']['files'][0]['sha256']==component['sha256']
    assert imports.jobs[base['id']]['profile']==old
    assert new['profile']['components'][1]['sha256']!='a'*64


def test_catalog_gguf_reuse_makes_a_separate_import_and_keeps_shared_weights(imports,tmp_path,monkeypatch):
    owner=imports.owner;raw=gguf(tmp_path/'catalog-source.gguf').read_bytes()
    component={'name':'catalog-weights.gguf','format':'gguf','role':'weights','bytes':len(raw),'sha256':hashlib.sha256(raw).hexdigest(),'sources':[]}
    catalog=deepcopy(owner.snapshot['profiles'][0]);catalog.update(id='catalog-gguf-fixture',title='Catalog GGUF fixture',
        files=[{k:v for k,v in component.items() if k!='role'}],components=[component],bytes=len(raw),tasks={'chat':{}},kind='chat')
    assert catalog.get('origin')!='imported'
    snapshot=deepcopy(owner.snapshot);snapshot['profiles'].append(catalog);monkeypatch.setattr(owner,'snapshot',snapshot)
    alias=owner._artifact_alias(component);alias.write_bytes(raw)
    owner.models[catalog['id']]={'profile_id':catalog['id'],'state':'ready','hash_verified':True,'model_path':str(alias),'model_paths':[str(alias)]}
    owner.service.blobs=ModelBlobs(owner.service)
    unchanged=deepcopy(owner.snapshot)
    review=imports.preview({'existing_profile_id':catalog['id'],'projector_path':str(gguf(tmp_path/'mmproj.gguf',arch='clip'))})
    result=finish(imports,review);p=result['profile'];shared=owner._artifact(p['files'][0])
    assert p['origin']=='imported' and p['id']!=catalog['id'] and owner.snapshot==unchanged
    assert review['reused_bytes']==len(raw) and p['components'][0]['sha256']==component['sha256']
    removed=owner.delete(catalog['id'],{'delete_cached_weights':True,'consent':True})
    assert owner.models[catalog['id']]['state']=='not_downloaded'
    assert removed['state']=='in_cache' and shared.is_file()
    assert owner.snapshot==unchanged and shared.read_bytes()==raw


def test_reuse_refuses_a_non_llama_chat_engine_even_with_gguf_weights(imports,tmp_path):
    base=finish(imports,imports.preview({'path':str(gguf(tmp_path/'original.gguf'))}))
    profile=deepcopy(base['profile']);profile['engine']={'id':'unsupported-engine'}
    imports._save(imports.jobs[base['id']],profile=profile);imports.owner.models[profile['id']].update(state='ready',hash_verified=True)
    with pytest.raises(PythonFailure) as caught:
        imports.preview({'existing_profile_id':profile['id'],'projector_path':str(gguf(tmp_path/'mmproj.gguf',arch='clip'))})
    assert caught.value.code=='import_component_incompatible' and len(imports.jobs)==1
