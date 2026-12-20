from copy import deepcopy
from uuid import uuid4
from .test_local_python import python_service,source
from .test_agents import publish,approve
from spl.personal.model_details import details


def test_detail_lists_real_approved_versions_agents_chats_and_shared_files(python_service,monkeypatch):
    p=python_service;s=p.service;profile=s.local_ai.profile('qwen3.5-4b')
    fn=p.save(source(model_access={'profiles':['qwen3.5-4b'],'calls':1,'tokens':512}));fn=p.approve(fn['id'],{'operation_id':str(uuid4()),'source_digest':fn['source_digest']})
    draft=p.save(source(name='Unapproved draft',model_access={'profiles':['qwen3.5-4b'],'calls':1,'tokens':512}))
    agent=approve(s,publish(s))
    monkeypatch.setattr(s.local_ai,'model',lambda id:{'state':'ready','hash_verified':True})
    chat=s.chats.create({'backend':'local','model':'qwen3.5-4b'})
    view=details(s,profile);links={r['url'] for r in view['used_by']}
    assert {'#function/'+fn['id'],'#agent/'+agent['id'],'#chat/'+chat['id']}<=links
    assert '#function/'+draft['id'] not in links
    p.revoke(fn['id'],{'operation_id':str(uuid4()),'source_digest':fn['source_digest']})
    assert '#function/'+fn['id'] not in {r['url'] for r in details(s,profile)['used_by']}
    shared=deepcopy(profile);shared['id']='shared-profile'
    monkeypatch.setattr(s.local_ai,'all_profiles',lambda:[profile,shared])
    assert details(s,profile)['components'][0]['shared_with']==[{'id':'shared-profile','title':profile['title']}]


def test_details_ignore_unknown_component_identities_without_inventing_shared_files(python_service,monkeypatch):
    s=python_service.service;known=s.local_ai.profile('qwen3.5-4b')
    shared={**deepcopy(known),'id':'same-known-file'}
    unknowns=[{'id':'unknown-'+str(i),'title':'Uninspected model','components':[{'name':'weights.gguf',**identity}]} for i,identity in enumerate([{}, {'sha256':None}, {'sha256':''}])]
    monkeypatch.setattr(s.local_ai,'all_profiles',lambda:[known,shared,*unknowns])
    known_view=details(s,known)
    assert all(c['shared_with']==[{'id':shared['id'],'title':shared['title']}] for c in known_view['components'])
    for profile in unknowns:
        assert details(s,profile)['components'][0]['shared_with']==[]
    assert all('shared_with' not in p['components'][0] for p in [known,shared,*unknowns])


def test_catalog_uses_one_snapshot_for_ready_cards_and_search_model_options(python_service,monkeypatch):
    s=python_service.service;profile={**s.local_ai.profile('qwen3-embedding-0.6b'),'state':'ready'};reads=[]
    def catalog(**kwargs):reads.append(True);return {'digest':'fresh','profiles':[profile]}
    monkeypatch.setattr(s.local_ai,'catalog',catalog)
    monkeypatch.setattr(s.search,'_index',lambda: (_ for _ in ()).throw(AssertionError('Catalog mixed a stale palette readiness snapshot')))
    result=s.search.catalog({'task':'text.embed'})
    assert len(reads)==1 and result['profiles'][0]['state']=='ready'
    assert result['semantic_profiles']==[{'id':profile['id'],'title':profile['title']}]


def test_catalog_projects_saved_legacy_setup_failure_without_private_paths(python_service,monkeypatch):
    service=python_service.service;profile=service.local_ai.profile('qwen3.5-4b')
    monkeypatch.setattr(service.local_ai,'all_profiles',lambda:[profile])
    failed={'id':'legacy-job','profile_id':profile['id'],'placement_id':'consent','state':'failed','end_confirmed':True,'error_code':'source_address_denied','error':'The model source resolved to an address that is not allowed.','phase':'Setup failed','process_directory':'/private/owned/process'}
    monkeypatch.setattr(service.local_ai,'model',lambda entity:failed)
    catalog=service.local_ai.catalog();setup=catalog['profiles'][0]['setup']
    assert setup['error']==failed['error'] and setup['error_code']=='source_address_denied' and setup['end_confirmed']
    assert 'process_directory' not in setup and 'placement_id' not in setup
