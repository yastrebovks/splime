"""Results, counts and pages must use the same text evidence."""
import pytest
from spl.personal.search import SearchIndex


def inventory():
    return SearchIndex([dict(id=str(i),kind='model_profile',title=title,
                        facets={'status':[status],'language':['en']})
        for i,(title,status) in enumerate([('Alpha','downloaded'),('Beta','downloaded'),
            ('Gamma','available'),('Beta extra','downloaded')])])


@pytest.mark.parametrize('sort',['name','best_match','smallest','recommended'])
def test_text_narrows_manual_filter_before_counts_and_pagination(sort):
    idx=inventory()
    opts=dict(scope='models',facets={'status':['downloaded']},sort=sort,query_counts=True,limit=1)
    a=idx.search('Beta',**opts)
    b=idx.search('Beta',offset=1,**opts)
    assert a['total']==b['total']==2
    assert {r['id'] for r in a['results']+b['results']}=={'1','3'}
    assert a['facet_counts']['status']=={'downloaded':2}
    assert idx.search('zzzzzzzzzz',**opts)['total']==0
    assert idx.search('Gamma',**opts)['total']==0
    assert idx.search('',**opts)['total']==3
    assert idx.search('   ',**opts)['total']==3


def test_recognized_request_and_semantic_score_still_qualify():
    idx=inventory()
    opts=dict(scope='models',facets={'status':['downloaded']},query_counts=True)
    assert idx.search('english',**opts)['total']==3
    assert idx.search('english',ignore_parsed=['language'],**opts)['total']==0
    semantic=idx.search('zzzzzzzzzz',semantic_scores={'1':.8,'2':.7},**opts)
    assert [r['id'] for r in semantic['results']]==['1']
    assert semantic['facet_counts']['language']=={'en':1}
