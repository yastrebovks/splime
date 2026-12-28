"""Navigation changes a saved view, never the selected operation or its authority."""
import pytest
from spl.personal.validation import new_id
from .test_task_corrections import python_service, setup, source, propose, decide, PythonFailure


def add(p,n):
    f=p.save(source(name=f'Ledger {n}',source='def total(n: int) -> int:\n    return n\n'))
    p.approve(f['id'],dict(operation_id=new_id(),source_digest=f['source_digest']))
    return f['id']


def library(p,mp,n):
    s,c=setup(p,mp)
    ids={add(p,i) for i in range(n)}
    step=dict(id='sum',goal='Ledger',expected='number',output='result',recommendation='',bindings={'n':{'value':7}})
    task=propose(s,c,dict(title='Accounts',steps=[step]),'Ledger')
    return s,decide(s,task,'approve'),ids


def page(c):
    assert not c['active'] and not c['task']['choices']
    return c['task']['searches']['sum']


def move(s,c,direction):
    return decide(s,c,'browse',navigation=direction,proof=page(c)['proof'])


@pytest.mark.parametrize('size',[0,1,8,9,17])
def test_page_boundaries(python_service,monkeypatch,size):
    s,c,ids=library(python_service,monkeypatch,size)
    first=page(c)
    assert first['count']==size and first['offset']==0 and first['usable_count']==size
    seen=[]
    while True:
        view=page(c)
        assert view['proof'] and view['count']==size and 'query' not in view
        assert view['offset']==len(seen)
        seen.extend(x['entity'] for x in view['items'])
        if not view['has_more']:break
        old=c
        c=move(s,c,'next')
        with pytest.raises(PythonFailure,match='task_revision_changed'):move(s,old,'next')
        with pytest.raises(PythonFailure,match='task_operation_incompatible'):
            decide(s,c,'use',key=view['items'][0]['key'])
    assert set(seen)==ids and len(seen)==size
    while page(c)['offset']:c=move(s,c,'previous')
    assert page(c)['items']==first['items'] and page(c)['proof']==first['proof']
    for offset in (-1,'8',True):
        with pytest.raises(PythonFailure):decide(s,c,'browse',query='new',offset=offset)
    c=decide(s,c,'browse',query='',offset=8)
    assert page(c)['query']=='' and not page(c)['offset']
    if size>8:
        c=move(s,c,'next')
        assert page(c)['query']=='' and page(c)['offset']==8
    c=decide(s,c,'browse',query='missing',offset=8)
    assert page(c)['offset']==page(c)['count']==0 and page(c)['usable_count']==size
    c=move(s,c,'auto')
    assert page(c)['items']==first['items'] and 'query' not in page(c)


def test_navigation_revalidates(python_service,monkeypatch):
    s,c,ids=library(python_service,monkeypatch,9)
    with pytest.raises(PythonFailure):decide(s,c,'browse',navigation='next',proof='invalid')
    with pytest.raises(PythonFailure):decide(s,c,'browse',navigation='next',query='',proof=page(c)['proof'])
    add(python_service,10)
    changed=move(s,c,'next')
    assert page(changed)['stale'] and not page(changed)['offset']
    fresh=decide(s,changed,'refresh')
    assert page(fresh)['count']==10
    assert len(page(move(s,fresh,'next'))['items'])==2


def test_shrink_after_revocation(python_service,monkeypatch):
    s,c,ids=library(python_service,monkeypatch,9)
    last=move(s,c,'next')
    item=python_service.functions.get(page(last)['items'][0]['entity'])
    python_service.revoke(item['id'],dict(operation_id=new_id(),source_digest=item['source_digest']))
    changed=page(move(s,last,'previous'))
    assert changed['page_changed'] and changed['stale'] and changed['offset']==0
    assert changed['count']==8 and {x['entity'] for x in changed['items']}==ids-{item['id']}
