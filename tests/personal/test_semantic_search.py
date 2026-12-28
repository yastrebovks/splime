"""Optional search never blocks lexical results or silently loads a model."""
from types import SimpleNamespace
from threading import Event
import time
import pytest
from spl.personal.search import SearchIndex
from spl.personal.search.semantic import SemanticSearch
from .test_local_python import python_service


def documents():return [{'id':'a','kind':'model_profile','title':'speech recognition','description':'Turns speech into words','facets':{'language':['en']}},{'id':'b','kind':'model_profile','title':'image editor','description':'Change a photograph','facets':{'language':['ru']}}]


def fake():
    prefs={'semantic_search':True,'semantic_profile':'embed','semantic_allow_load':False}
    unit=[1.0]+[0.0]*1023
    class AI:
        digest='catalog-1';models={'embed':{'state':'ready','hash_verified':True}}
        calls=[]
        def profile(self,id):return {'kind':'embedding','revision':'revision-1','files':[]}
        def model(self,id):return self.models[id]
        def embed_async(self,value,**options):
            self.calls.append((value,options));options['guard']();options['on_accepted']({'id':'generation'})
            return {'id':'generation','request_end_confirmed':True,'state':'succeeded','vectors':[unit for _ in value['texts']]}
        def cancel(self,id):pass
    service=SimpleNamespace(local_ai=AI(),experience=SimpleNamespace(preferences=lambda:prefs))
    return SemanticSearch(service),prefs


def test_off_does_not_create_thread_and_on_uses_explicit_resident_fence():
    search,prefs=fake();index=SearchIndex(documents())
    assert search.scores(index,'recording',{}) is None and search.thread is None and search.service.local_ai.calls==[]
    assert search.scores(index,'recording',prefs) is None
    assert set(search.scores(index,'recording',prefs))=={'a','b'}
    assert search.service.local_ai.calls[0][1]['resident_only'] is True
    count=len(search.service.local_ai.calls);search.scores(index,'recording',prefs)
    assert len(search.service.local_ai.calls)==count
    search.close()


def test_description_change_catalog_and_profile_revision_invalidate_vectors():
    search,prefs=fake();index=SearchIndex(documents());search.scores(index,'recording',prefs);search.scores(index,'recording',prefs)
    changed=documents();changed[0]['description']='Updated recording capability';index.rebuild(changed)
    search.scores(index,'recording',prefs)
    assert search.service.local_ai.calls[-1][0]['texts']==['speech recognition\nUpdated recording capability\n']
    search.service.local_ai.digest='catalog-2';search.scores(index,'recording',prefs)
    assert len(search.service.local_ai.calls[-1][0]['texts'])==2
    search.service.local_ai.profile=lambda id:{'kind':'embedding','revision':'revision-2','files':[]}
    search.scores(index,'recording',prefs);assert len(search.service.local_ai.calls[-1][0]['texts'])==2
    search.close()


def test_deadline_returns_complete_lexical_response_and_does_not_queue_more_work():
    search,prefs=fake();release=Event();entered=Event();original=search.service.local_ai.embed_async
    def slow(*args,**kwargs):entered.set();release.wait(2);return original(*args,**kwargs)
    search.service.local_ai.embed_async=slow;index=SearchIndex(documents())
    start=time.monotonic();scores=search.scores(index,'speech',prefs);elapsed=time.monotonic()-start
    assert entered.is_set() and scores is None and .14<=elapsed<.3
    assert index.search('speech',semantic_scores=scores)==index.search('speech')
    assert search.scores(index,'speech',prefs) is None
    release.set();search.thread.join(1);assert not search.thread.is_alive() and not search.cache
    search.close()


def test_rrf_keeps_scope_facets_and_exact_original_results():
    index=SearchIndex(documents());lexical=index.search('speech');hybrid=index.search('speech',semantic_scores={'b':.9,'a':.1})
    assert hybrid['results'][0]['id']=='a'
    assert hybrid['results'][0]['score']==pytest.approx(1/61+1/62)
    assert hybrid['total']==2 and hybrid['groups'][0]['total']==2
    filtered=index.search('speech',facets={'language':['en']},semantic_scores={'b':.9,'a':.1})
    assert [r['id'] for r in filtered['results']]==['a'] and filtered['facet_counts']==lexical['facet_counts']


def test_resident_only_request_cannot_load_after_unload(python_service,monkeypatch):
    root=python_service.service.local_ai;runtime=root.runtime_for('qwen3-embedding-0.6b')
    monkeypatch.setattr(runtime,'load',lambda *a,**kw:pytest.fail('Search silently loaded a nonresident model'))
    row=root.embed_async({'profile_id':'qwen3-embedding-0.6b','texts':['search text']},resident_only=True)
    runtime.threads[row['id']].join(2);row=root.generation(row['id'])
    assert row['state']=='failed' and row['request_end_confirmed'] and row['native_dispatch_started'] is False
    assert runtime.loaded is None


def test_setting_uses_ready_projection_and_cannot_select_chat_or_unprepared_model(python_service,monkeypatch):
    from spl.personal.local_python.service import PythonFailure
    service=python_service.service;x=service.experience
    monkeypatch.setattr(service.local_ai,'model',lambda id:{'profile_id':id,'state':'ready','hash_verified':True})
    assert x.preferences({'semantic_profile':'qwen3-embedding-0.6b','semantic_search':True})['semantic_search']
    with pytest.raises(PythonFailure) as error:x.preferences({'semantic_profile':'qwen3.5-4b'})
    assert error.value.code=='model_not_ready'
    monkeypatch.setattr(service.local_ai,'model',lambda id:{'profile_id':id,'state':'needs_setup'})
    with pytest.raises(PythonFailure):x.preferences({'semantic_profile':'qwen3-embedding-0.6b'})


def test_model_only_search_does_not_evict_global_palette_description_cache():
    search,prefs=fake();full=SearchIndex(documents())
    search.scores(full,'recording',prefs);search.scores(full,'recording',prefs)
    narrower=SearchIndex(documents()[:1]);assert set(search.scores(narrower,'recording',prefs))=={'a'}
    count=len(search.service.local_ai.calls)
    assert set(search.scores(full,'recording',prefs))=={'a','b'} and len(search.service.local_ai.calls)==count
    search.close()


def test_semantic_progress_is_scoped_before_inference_and_reuses_the_shared_cache():
    from spl.personal.task_catalog import PersonalSearch
    search,prefs=fake()
    palette=PersonalSearch(search.service)
    calls=search.service.local_ai.calls
    other=[{'id':str(i),'kind':'function','title':f'Other {i}'} for i in range(130)]
    recent={'id':'private','kind':'recent_task','title':'Private run'}
    index=SearchIndex([recent,*other,*documents()])
    palette._snapshot=lambda:(index,None)
    try:
        assert palette.search('recording',scope='tasks')==index.search('recording',scope='tasks')
        assert not calls
        assert palette.search('recording',scope='models')==index.search('recording',scope='models')
        hybrid=palette.search('recording',scope='models')
        assert {r['id'] for r in hybrid['results'] if 'semantic description' in r['matched']}=={'a','b'}
        assert len(calls)==2
        assert all('Other' not in text and 'Private' not in text for row,_ in calls for text in row['texts'])
        palette.search('recording')
        assert calls[-1][0]['texts']==['Other 0\n\n']
        assert palette.search('recording',scope='models')==hybrid
        assert len(calls)==3
        palette.search('recording',scope='functions')
        assert calls[-1][0]['texts']==['Other 1\n\n']
    finally:
        palette.close()
