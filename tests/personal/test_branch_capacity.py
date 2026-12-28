"""The capacity shown to an owner is computed on the same expanded plan as dispatch."""
from itertools import combinations
from spl.personal.process_graph import branch_limit, can_overlap
from .test_process_graph import python_service, saved, graph, step, function

PURE = {'kind':'function','side_effects':False,'available':True}


def test_capacity_against_independent_exhaustive_oracle():
    # Every possible forward-edge pattern on five steps, including edges
    # through a serial middle step. A valid simultaneous set has no path
    # between any pair of its members.
    order=list(range(5))
    edges=list(combinations(order,2))
    for pattern in range(1<<len(edges)):
        deps={node:[] for node in order}
        for bit,(a,b) in enumerate(edges):
            if pattern & (1<<bit):
                deps[b].append(a)
        def reaches(start,end):
            return start in deps[end] or any(reaches(start,v) for v in deps[end])
        reachable={(a,b) for a,b in edges if reaches(a,b)}
        for serial in (None,2):
            ops={node:PURE if node!=serial else {'kind':'agent'} for node in order}
            eligible=[node for node in order if node!=serial]
            expected=max(size for size in range(1,5)
                         if any(reachable.isdisjoint(combinations(batch,2))
                                for batch in combinations(eligible,size)))
            assert branch_limit(dict(order=order,operations=ops,dependencies=deps))==expected


def test_only_compute_without_declared_effects_and_models():
    assert can_overlap(PURE)
    for op in (dict(kind='function'),dict(PURE,available=False),dict(PURE,side_effects=True),
               dict(PURE,model_access={'calls':1}),dict(PURE,kind='mcp'),dict(PURE,kind='text')):
        assert not can_overlap(op)


def test_nested_process_capacity_survives_pinning(python_service):
    s=python_service.service
    f=function(python_service)
    child=saved(s,graph([step('a',f,3),step('b',f,4)]))
    outer=saved(s,graph([dict(id='nested',kind='process',entity=child['id'],version=1,bindings={})],
                  outputs={'score':{'schema':{'type':'integer'},'binding':{'step':{'id':'nested','output':'answer'}}}}))
    assert s.processes.workspace_card(outer['id'],1)['branch_limit']==2
    assert 'branch_limit' not in s.processes.get(outer['id'],1)
