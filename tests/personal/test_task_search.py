import time
from copy import deepcopy
import pytest
from spl.personal.search import SearchIndex
from spl.personal.search.normalize import normalize, variants, distance
from spl.personal.task_catalog import action_documents, load_catalog, model_document

def index():return SearchIndex(action_documents()+[model_document(p) for p in load_catalog()['profiles']])

@pytest.mark.parametrize('query,expected',[('расшифровать созвон','asr.transcribe'),('transcribe meeting','asr.transcribe'),('распознать текст','ocr.document'),('raspoznat tekst','ocr.document'),('hfcgjpyfnm','ocr.document'),('remove background','image.remove_background'),('описать картинку','vision.describe'),('find speakers','audio.diarize'),('read aloud','tts.speak'),('создать изображение','image.generate'),('апскейл','image.upscale'),('transcripton','asr.transcribe')])
def test_task_search_language_layout_transliteration_and_typo(query,expected):
    found=index().search(query,scope='actions')['results']
    assert 'task:'+expected in [d['id'] for d in found[:3]]

def test_parse_facets_and_and_or_semantics():
    idx=index();parsed=idx.parse('ocr russian commercial < 8 gb -cuda')
    assert parsed['task']==['ocr.document'] and parsed['language']==['ru'] and parsed['license']==['commercial'] and parsed['max_bytes']==8_000_000_000 and parsed['exclude_accelerator']==['cuda']
    docs=[{'id':str(i),'kind':'model_profile','title':'Example','bytes':i,'facets':{'language':[lang],'task':[task]}} for i,(lang,task) in enumerate([('ru','ocr.document'),('en','ocr.document'),('ru','asr.transcribe')])]
    got=SearchIndex(docs).search('',scope='models',facets={'language':['ru','en'],'task':['ocr.document']})
    assert {d['id'] for d in got['results']}=={'0','1'}
    assert got['facet_counts']['language']=={'en':1,'ru':1}

def test_normalization_distance_and_deterministic_ties():
    assert normalize('ＦＯＯ Ёж café')=='foo еж cafe'
    assert 'распознать' in variants('hfcgjpyfnm')
    assert distance('whipse r','whisper',2)>0
    assert distance('whispre','whisper',1)==1
    docs=[{'id':str(i),'kind':'model_profile','title':'test','facets':{}} for i in reversed(range(200))]
    idx=SearchIndex(docs)
    assert [r['id'] for r in idx.search('test')['results']][:3]==['0','1','10']
    samples=[]
    for i in range(30):
        start=time.perf_counter();idx.search('test');samples.append((time.perf_counter()-start)*1000)
    assert sorted(samples)[28]<30


def test_task_phrases_respect_word_order_and_more_specific_intent():
    idx=index()
    assert idx.parse('a speech to text model')['task']==['asr.transcribe']
    assert idx.parse('text to speech')['task']==['tts.speak']
    assert idx.parse('распознать речь')['task']==['asr.transcribe']
    assert set(idx.parse('ocr and speech to text')['task'])=={'ocr.document','asr.transcribe'}


def test_every_catalog_description_is_distinct_bounded_and_coding_is_discoverable():
    from spl.personal.task_catalog import recommendations,profile_v2
    profiles=load_catalog()['profiles']
    assert len({p['description_short'] for p in profiles})==len(profiles)==45
    assert {'parakeet-tdt-0.6b-v3-int8','gigaam-v3-e2e-int8'} <= {p['id'] for p in profiles}
    for profile in profiles:
        assert 1<=len(profile['description_short'])<=120 and 1<=len(profile['description'])<=600
        assert 2<=len(profile['good_for'])<=4 and 1<=len(profile['limitations'])<=3
        assert set(profile['recommended_rank'])=={'8gb','16gb','32gb','64gb+'}
    idx=index()
    for query in ('модель для кода','coding model'):
        assert {'qwen3-coder-next','devstral-small-2-24b'}&{r['id'] for r in idx.search(query,scope='models')['results'][:3]}
    candidates=[{**p,'fit':{'status':'Fits'}} for p in profiles]
    assert recommendations(candidates,16<<30)['chat']!=recommendations(candidates,64<<30)['chat']
    imported=profile_v2({'id':'import-fixture','origin':'imported','kind':'chat'})
    assert imported['description_short']=='Imported model · description not provided by the catalog'


def test_small_vm_fit_does_not_advertise_every_chat_model_as_coding_specialist():
    profiles=load_catalog()['profiles'];docs=[]
    for profile in profiles:
        profile={**profile,'state':'in_cache','recommended':profile['id']=='qwen3.5-2b','fit':{'capacity':{'status':'Fits in this Docker VM' if profile['bytes']<7<<30 else "Won't fit in this Docker VM"}}}
        docs.append(model_document(profile))
    idx=SearchIndex(docs)
    for query in ('coding model','модель для кода'):
        assert {'qwen3-coder-next','devstral-small-2-24b'}&{r['id'] for r in idx.search(query,scope='models')['results'][:3]}
    generic=next(d for d in docs if d['id']=='qwen3.5-2b')
    assert 'coding' not in generic['task_names'] and idx.parse('coding model')['task']==['chat']


def test_auto_voice_and_language_requirements_filter_before_a_profile_is_pinned():
    from spl.personal.task_catalog import accepts_options
    profiles=load_catalog()['profiles']
    assert [p['id'] for p in profiles if accepts_options(p,'tts.speak',{'voice':'female_0','language':'ru'})]==['vosk-tts-ru-0.9-multi']
    assert not any(accepts_options(p,'tts.speak',{'voice':'female_0','language':'en'}) for p in profiles)


def response_documents():
    def model(entity,title,size,language,task,state,fit,used,recommended):
        return {'id':entity,'kind':'model_profile','title':title,'bytes':size,'last_used':used,'recommended':recommended,
            'profile':{'components':[{'path':'weights.bin','parts':['accepted']}],
                'fit':{'terms':{'resident_bytes':size}},'metadata':{'tags':['accepted']}},
            'facets':{'language':[language],'task':[task],'status':[state],'fit':[fit],
                'placement':['host'],'license':['commercial'],'size':['under_1gb'],'verified':['qualified']}}
    return [model('m-a','Alpha',20,'en','chat','ready','fits',10,True),
        model('m-b','Charlie',10,'ru','asr.transcribe','in_cache','wont_fit',20,False),
        {'id':'a','kind':'studio_action','title':'Bravo','url':'#studio/preset/controlled','facets':{'task':['asr.transcribe']}},
        {'id':'f','kind':'function','title':'Delta','url':'#function/controlled','facets':{}}]


def response_row(doc,*,score=0,matched=()):
    return {**deepcopy(doc),'score':score,'matched':list(matched)}


def response_counts(*,english_only=False,russian_only=False):
    return {'task':{'chat':1} if english_only else {'asr.transcribe':1} if russian_only else {'asr.transcribe':1,'chat':1},
        'fit':{'fits':1} if english_only else {'wont_fit':1} if russian_only else {'fits':1,'wont_fit':1},
        'placement':{'host':1 if english_only or russian_only else 2},
        'license':{'commercial':1 if english_only or russian_only else 2},
        'language':{'ru':1} if russian_only else {'en':1,'ru':1},
        'size':{'under_1gb':1 if english_only or russian_only else 2},
        'status':{'ready':1} if english_only else {'in_cache':1} if russian_only else {'in_cache':1,'ready':1},
        'verified':{'qualified':1 if english_only or russian_only else 2}}


def test_constructor_and_rebuild_keep_nested_source_snapshots_isolated():
    source=response_documents();accepted=deepcopy(source);idx=SearchIndex(source);baseline=idx.search('',sort='name')
    source[0]['title']='Caller edit';source[0]['profile']['components'][0]['parts'].append('caller')
    source[0]['profile']['fit']['terms']['resident_bytes']=999;source[0]['facets']['language'].append('changed')
    assert idx.documents=={d['id']:d for d in accepted} and idx.search('',sort='name')==baseline
    replacement=deepcopy(accepted);replacement[0]['title']='Accepted update';replacement[0]['profile']['metadata']['tags'].append('new version')
    saved=deepcopy(replacement);idx.rebuild(replacement)
    replacement[0]['profile']['metadata']['tags'].append('later caller mutation');replacement[0]['facets']['language'].clear()
    assert idx.documents=={d['id']:d for d in saved}
    row=next(r for r in idx.search('',sort='name')['results'] if r['id']=='m-a')
    assert row==response_row(saved[0])


def test_search_response_nested_mutation_is_isolated_and_row_group_alias_is_preserved():
    source=response_documents();accepted=deepcopy(source);idx=SearchIndex(source);facets={'language':['en','ru']}
    first=idx.search('',sort='name',facets=facets);second=idx.search('',sort='name',facets=facets);baseline=deepcopy(second)
    row=next(r for r in first['results'] if r['id']=='m-a')
    group=next(g for g in first['groups'] if g['scope']=='models');group_row=next(r for r in group['results'] if r['id']=='m-a')
    assert row is group_row
    row['profile']['components'][0]['parts'].append('response edit');row['profile']['fit']['terms']['resident_bytes']=999
    row['facets']['language'].clear();row['matched'].append('response only')
    first['parsed_facets']['task']=['changed'];first['facet_counts']['language']['en']=999
    assert group_row['profile']['components'][0]['parts']==['accepted','response edit']
    assert second==baseline and idx.search('',sort='name',facets=facets)==baseline
    assert idx.documents=={d['id']:d for d in accepted} and source==accepted and facets=={'language':['en','ru']}


def test_search_pages_keep_exact_full_metadata_groups_counts_and_explanations():
    docs=response_documents();idx=SearchIndex(docs)
    assert idx.search('',sort='name',offset=1,limit=1)=={'query':'','parsed_facets':{},'total':4,
        'results':[response_row(docs[2])],'groups':[{'scope':'actions','total':1,'results':[]},
            {'scope':'models','total':2,'results':[response_row(docs[1])]},
            {'scope':'functions','total':1,'results':[]}],'facet_counts':response_counts()}
    filtered=response_row(docs[0],matched=['language:en'])
    assert idx.search('',scope='models',sort='name',facets={'language':['en']},limit=1)=={
        'query':'','parsed_facets':{},'total':1,'results':[filtered],
        'groups':[{'scope':'models','total':1,'results':[filtered]}],'facet_counts':response_counts(english_only=True)}


@pytest.mark.parametrize('sort,expected',[('best_match',['m-a','m-b']),('smallest',['m-b','m-a']),
    ('largest',['m-a','m-b']),('name',['m-a','m-b']),('recommended',['m-a','m-b']),('recent',['m-b','m-a'])])
def test_search_sort_keeps_complete_rows_after_page_selection(sort,expected):
    docs=response_documents();by_id={d['id']:d for d in docs};result=SearchIndex(docs).search('',scope='models',sort=sort)
    assert result['results']==[response_row(by_id[entity]) for entity in expected]
    assert result['groups']==[{'scope':'models','total':2,'results':result['results']}]
    assert result['facet_counts']==response_counts() and result['total']==2


def test_semantic_only_query_counts_keep_exact_metadata_score_and_isolation():
    docs=response_documents();idx=SearchIndex(docs);scores={'m-b':.9};query='zzzzzzzzzzzzzzzzz'
    row=response_row(docs[1],score=1/61,matched=['semantic description'])
    expected={'query':query,'parsed_facets':{},'total':1,'results':[row],
        'groups':[{'scope':'models','total':1,'results':[row]}],'facet_counts':response_counts(russian_only=True)}
    result=idx.search(query,scope='models',semantic_scores=scores,query_counts=True)
    assert result==expected
    result['results'][0]['profile']['components'][0]['parts'].append('response edit')
    assert idx.search(query,scope='models',semantic_scores=scores,query_counts=True)==expected
    assert scores=={'m-b':.9} and idx.documents=={d['id']:d for d in docs}


def test_function_scope_does_not_inherit_model_constraints():
    ix=SearchIndex([dict(kind='function',id=n,title=n) for n in ('salary','weather')])
    for q in ('CPU','MIT','English','ready','-cpu'):
        for scope in ('functions','all'):
            rows=ix.search('salary '+q,scope=scope)['results']
            assert [(r['title'],r['matched']) for r in rows]==[('salary',['title'])]
    for key in ('-cpu','-nc','-metal'):
        assert ix.parse(key)==ix.parse(key.upper())
    assert ix.parse('-CPU')=={'exclude_accelerator':['cpu']}
    assert ix.parse('non-commercial')['license']==['non-commercial']
    assert ix.parse('-NC')['license']==['commercial']
