import pytest
from .test_local_python import python_service,source
from .test_function_info import pair,request
from .test_task_chat import task,propose,decide
from spl.personal.function_info import change
from spl.personal.task_discovery import discover,offered
from spl.personal.local_python.service import PythonFailure
from spl.personal.validation import new_id


GOAL='Просроченные поставки'


def test_proof_and_capabilities(pair,monkeypatch):
    p,a,b=pair
    s=p.service
    stage=(dict(id='one',bindings={'days':{'value':5}},output='result',expected='flag'),{},[])
    def find(**options):
        return discover(s,{'goal':GOAL},1,stage=stage,**options)
    old=find()
    change(p,a['id'],request(p,a))
    assert find()==old
    monkeypatch.setenv('SPL_TASK_ENRICHMENT','1')
    assert find(policy=1)==old
    first=find()
    assert first['usable_count']==1 and first['policy']==2
    item=first['items'][0]
    assert item['entity']==a['id'] and item['match']=='partial' and item['match_reason']=='summary'
    assert 'summary' not in item and GOAL not in str(item)
    assert find(exact=item['key'])['items'][0]['key']==item['key']
    assert not find(exact=GOAL)['items']
    assert not discover(s,dict(goal='не '+GOAL),0)['items']
    filtered=find(query='обслуживание',known=first['known'],prior_snapshot=first['info_snapshot'])
    assert not filtered['items'] and offered(filtered,item['key'])
    assert find(offset=8)['proof']!=first['proof'] and not offered(find(offset=8),item['key'])
    assert find()['proof']==first['proof']
    change(p,a['id'],request(p,a))
    assert find()['proof']!=first['proof']
    change(p,a['id'],request(p,a,'withdraw'))
    assert not find(known=first['known'],prior_snapshot=first['info_snapshot'])['usable_count']
    monkeypatch.delenv('SPL_TASK_ENRICHMENT')
    assert find(policy=2)['proof'] is None


def test_incompatible_and_incomplete(pair,monkeypatch):
    p,a,b=pair
    monkeypatch.setenv('SPL_TASK_ENRICHMENT','1')
    for f in a,b:change(p,f['id'],request(p,f))
    def find():return discover(p.service,dict(goal=GOAL),1,stage=(dict(id='x',bindings={},output='result',expected='flag'),{},[]))
    page=find()
    assert page['count']==2 and page['usable_count']==0
    assert all(i['match']=='incompatible' and not i['available'] and i['issues'][0]['port']=='days' for i in page['items'])
    def fail(key):raise PythonFailure('bad',409,'unavailable')
    monkeypatch.setattr(p.service.processes,'_describe',fail)
    assert find()['proof'] is None and find()['status']=='incomplete'


def test_stale_card_between_search_use_and_draft(pair,monkeypatch):
    p,a,b=pair
    monkeypatch.setenv('SPL_TASK_ENRICHMENT','1')
    s=p.service
    c=task(s,monkeypatch)
    change(p,a['id'],request(p,a))
    plan={'title':'Delivery','steps':[{'id':'check','goal':GOAL,'expected':'flag',
          'output':'result','recommendation':'','bindings':{'days':{'value':4}}}]}
    c=decide(s,propose(s,c,plan,GOAL),'approve')
    page=c['task']['searches']['check']
    key=page['items'][0]['key']
    with pytest.raises(PythonFailure) as exc:decide(s,c,'create')
    assert exc.value.code=='task_decline_required'
    change(p,a['id'],request(p,a))
    with pytest.raises(PythonFailure) as exc:decide(s,c,'create',decline_reuse=True)
    assert exc.value.code=='task_search_stale'
    updated=decide(s,c,'use',key=key)
    assert updated['task']['searches']['check']['description_changed']
    assert not updated['task']['choices'] and updated['task']['plan']==c['task']['plan']
    fresh=decide(s,updated,'refresh')
    ready=decide(s,fresh,'use',key=key)
    assert ready['task']['phase']=='ready'
    p.revoke(a['id'],dict(operation_id=new_id(),source_digest=a['source_digest']))
    from spl.personal.task_chat import valid_choice
    assert not valid_choice(s,ready['task'],plan['steps'][0],ready['task']['choices']['check'])


def test_mutation_inside_describe_cannot_produce_proof(pair,monkeypatch):
    p,a,b=pair
    monkeypatch.setenv('SPL_TASK_ENRICHMENT','1')
    change(p,a['id'],request(p,a))
    original=p.service.processes._describe
    def edit(key):
        if key.get('entity')==a['id']:
            change(p,a['id'],request(p,a,'withdraw'))
        return original(key)
    monkeypatch.setattr(p.service.processes,'_describe',edit)
    page=discover(p.service,dict(goal=GOAL),0)
    assert page['status']=='incomplete' and page['proof'] is None


def test_comparison_is_opt_in_and_snapshot_bound(pair,monkeypatch):
    from spl.personal.task_semantic import Trial, Comparison
    p,a,b=pair
    monkeypatch.setenv('SPL_TASK_ENRICHMENT','1')
    s=p.service
    change(p,a['id'],request(p,a))
    absent=Trial(s,[a['id']],[],'proof')
    assert absent.index is None and absent.compare('q') is None
    absent.close()
    monkeypatch.setenv('SPL_TASK_SEMANTIC','compare')
    prefs={'semantic_search':True,'semantic_profile':'embed'}
    monkeypatch.setattr(s.experience,'preferences',lambda:prefs)
    trial=Trial(s,[a['id']],[],'proof')
    assert set(trial.index.documents)=={'function:'+a['id']}
    assert trial.compare('') is None and trial.engine.thread is None
    change(p,a['id'],request(p,a,'withdraw'))
    assert trial.compare('late') is None and trial.engine.thread is None
    trial.close()
    for scores in [(),(('bad',-.01),),(('a',.9),('b',.89))]:
        assert not Comparison('proof','profile',False,scores).hint(.8,.02)


def test_own_evidence_survives_other_changes_only(pair,monkeypatch):
    p,a,b=pair
    monkeypatch.setenv('SPL_TASK_ENRICHMENT','1')
    s=p.service
    stage=(dict(id='x',bindings={'days':{'value':5}},output='result',expected='flag'),{},[])
    def find(q=None,prior=None):
        old=prior or {}
        return discover(s,dict(goal='Проверить тираж'),41,stage=stage,query=q,
                        prior_snapshot=old.get('info_snapshot'),known=old.get('known',()),
                        prior_evidence=old.get('evidence'))
    change(p,a['id'],request(p,a))
    initial=find()
    assert not find('',initial)['usable_count']
    found=find(GOAL,initial)
    hidden=find('Бумага',found)
    assert hidden['usable_count']==1
    q=request(p,b)
    q['body']['summary']='План отгрузки'
    change(p,b['id'],q)
    updated=find('Бумага',hidden)
    assert updated['proof']==hidden['proof'] and updated['remembered']==hidden['remembered']
    change(p,a['id'],request(p,a,'withdraw'))
    assert find('Бумага',updated)['usable_count']==0


def test_independent_polarity_and_identifiers():
    from spl.personal.search import SearchIndex
    from spl.personal.search.normalize import _LAYOUT
    from spl.personal.task_enrichment import matches
    def index(text):
        return SearchIndex([dict(id='function:x',kind='function',title='invoice',description=text,
                                 aliases='line_items line items',facets={})])
    for title,opposite in [('Сумма покупок без скидок','Сумма покупок со скидками'),
                           ('Invoice report without tax','Invoice report with tax')]:
        ix=index(title)
        assert matches(ix,title) and not matches(ix,opposite)
    assert not matches(index('Сверка ведомостей для CPU'),'Сверка ведомостей -CPU')
    ix=index('Расчёт премии')
    for word in ('без ', 'кроме ', 'исключая ', 'не-', '-'):
        q=word+'расчёт премии'
        assert not matches(ix,q) and not matches(ix,q.translate(_LAYOUT))
    for q in ('line_items','line-items','line items'):
        assert matches(ix,q)['x'][1]=='ports'


def test_refresh_rewinds_only_after_page_shrinks(pair,monkeypatch):
    p,a,b=pair
    monkeypatch.setenv('SPL_TASK_ENRICHMENT','1')
    functions=[a,b]
    for i in range(7):
        f=p.save(source(name='op'+str(i),source='def x(days:int) -> bool:\n    return days>0'))
        functions.append(p.approve(f['id'],dict(operation_id=new_id(),source_digest=f['source_digest'])))
    for f in functions:
        q=request(p,f);q['body']['summary']=GOAL
        change(p,f['id'],q)
    def page(previous):
        return discover(p.service,dict(goal=GOAL),1,stage=(dict(id='op',bindings={'days':{'value':5}},output='result',expected='flag'),{},[]),
                        offset=previous.get('offset',8),prior_count=previous.get('count'))
    nine=page({})
    assert nine['count']==9 and len(nine['items'])==1
    change(p,a['id'],request(p,a,'withdraw'))
    eight=page(nine)
    assert eight['offset']==0 and len(eight['items'])==8 and not eight['has_more']
    for f in functions[1:]:change(p,f['id'],request(p,f,'withdraw'))
    zero=page(eight)
    assert zero['count']==zero['offset']==zero['usable_count']==0 and not zero['items']
    assert len({row['proof'] for row in (nine,eight,zero)})==3


def test_filtered_alternative_tracks_projection(pair,monkeypatch):
    p,a,_=pair
    monkeypatch.setenv('SPL_TASK_ENRICHMENT','1')
    stage=(dict(id='x',bindings={'days':{'value':5}},output='result',expected='flag'),{},[])
    def check(q,old):
        return discover(p.service,dict(goal='Тираж'),41,stage=stage,query=q,
                        prior_snapshot=old.get('info_snapshot'),known=old.get('known',()),
                        prior_evidence=old.get('evidence'))
    change(p,a['id'],request(p,a))
    hidden=check('Бумага',check(GOAL,{}))
    req=request(p,a)
    req['body']['examples']=[dict(label='Проверка',expected='Контроль')]
    change(p,a['id'],req)
    current=check('Бумага',hidden)
    assert current['proof'] and current['proof']!=hidden['proof']
    assert current['known']==hidden['known'] and current['usable_count']==1
    assert 'Контроль' not in str(current)
    req=request(p,a)
    req['body']['summary']='Рыболовство'
    change(p,a['id'],req)
    assert not check('Бумага',current)['usable_count']


def test_name_evidence_polarity():
    from spl.personal.task_terms import label_match
    for prefix in ('без ','кроме ','исключая ','не ','without ','exclude ','except ','–','- ','-'):
        assert not label_match('report '+prefix+'expenses','expenses')[0]
    for text in ('value-mean','v1.2','A - B','-42','tax_report'):
        assert label_match(text,text)[1]
    assert label_match('income without duty','income without duty')[1]
    assert not label_match('Расчёт без налогов','налоги')[0]


def test_clause_boundaries_in_both_readings():
    from spl.personal.task_terms import clauses,label_match
    for prefix,term in (("Баланс","платежи"),("Accounts","payments")):
        for suffix in ("", " 2040", " v7.1", " (all)", " 3.14"):
            for sign in ("-", "–", "- "):
                assert not label_match(prefix+suffix+" "+sign+term,term)[0]
                assert label_match(prefix+suffix+" "+term,term)[0]
    for phrase in ("Без пошлин. Подсчитай платежи","Без пошлин, покажи платежи",
                   "Бюджет (без пошлин) платежи","Без пошлин\nплатежи"):
        assert label_match(phrase,"платежи")[0]
    for phrase in ("Без пошлин, взносов и платежей","Без пошлин v4.9 и платежей"):
        assert not label_match(phrase,"платежи")[0]
    assert clauses("x - 2 and A - B",True)[1]==frozenset()
    assert label_match("no_duplicates","no_duplicates")[1]


@pytest.mark.parametrize('goal,expected', [('f1 with duties',0),('f1 without duties',2)])
def test_explicit_scope_and_manual_use(pair,monkeypatch,goal,expected):
    p,a,b=pair
    monkeypatch.setenv('SPL_TASK_ENRICHMENT','1')
    for fn in (a,b):
        q=request(p,fn)
        q['body']['summary']='Delivery without duties'
        change(p,fn['id'],q)
    s=p.service
    plan=dict(title='Delivery',steps=[dict(id='check',goal=goal,expected='flag',
          output='result',recommendation='',bindings={'days':{'value':4}})])
    c=decide(s,propose(s,task(s,monkeypatch),plan,goal),'approve')
    c=decide(s,c,'browse',query='f1')
    page=c['task']['searches']['check']
    assert page['usable_count']==expected
    item=page['items'][0]
    assert item['available'] and bool(item.get('scope_conflict'))==(expected==0)
    assert decide(s,c,'use',key=item['key'])['task']['phase']=='ready'


def test_filter_revalidated_on_changed_projection(pair,monkeypatch):
    p,a,_=pair
    monkeypatch.setenv('SPL_TASK_ENRICHMENT','1')
    def update(text):
        q=request(p,a)
        q['body']['summary']=text
        change(p,a['id'],q)
    def page(query,prior):
        return discover(p.service,dict(goal='Maintenance'),1,query=query,known=prior.get('known',()),
          prior_evidence=prior.get('evidence'),stage=(dict(id='one',bindings={'days':{'value':5}},
          output='result',expected='flag'),{},[]))
    update('Shipping report')
    old=page('other',page('Shipping report',{}))
    assert old['usable_count']==1 and 'Shipping' not in str(old['evidence'])
    update('Shipping report.')
    assert page('other',old)['usable_count']==1
    update('Report without shipping')
    assert page('other',old)['usable_count']==0


def test_changed_purpose_rechecked_against_original_goal(pair,monkeypatch):
    p,a,_=pair
    monkeypatch.setenv('SPL_TASK_ENRICHMENT','1')
    stage=(dict(id='x',bindings={'days':{'value':5}},output='result',expected='flag'),{},[])
    def publish(summary):
        q=request(p,a)
        q['body']['summary']=summary
        change(p,a['id'],q)
    def find(old):
        return discover(p.service,dict(goal='Invoice totals'),41,stage=stage,
                        prior_evidence=old.get('evidence'),known=old.get('known',()),
                        prior_snapshot=old.get('info_snapshot'))
    publish('Invoice totals')
    old=find({})
    assert old['usable_count']==1 and old['proof']
    publish('Invoice totals by month')
    same=find(old)
    assert same['usable_count']==1 and same['proof'] and same['proof']!=old['proof']
    publish('Document archive')
    changed=find(same)
    assert changed['proof'] and changed['proof']!=same['proof']
    assert not changed['usable_count'] and not changed['evidence']


def test_multiple_reasons_survive_in_any_order(pair,monkeypatch):
    from itertools import permutations
    from spl.personal import task_enrichment as enrichment
    p,a,_=pair
    monkeypatch.setenv('SPL_TASK_ENRICHMENT','1')
    stage=(dict(id='x',bindings={'days':{'value':5}},output='result',expected='flag'),{},[])
    def publish(summary):
        q=request(p,a)
        q['body']['summary']=summary
        change(p,a['id'],q)
    def search(old,query):
        return discover(p.service,dict(goal='Road traffic'),7,stage=stage,query=query,
                        prior_evidence=old.get('evidence'),known=old.get('known',()),
                        prior_snapshot=old.get('info_snapshot'))
    reasons=('River levels','Mountain heights','Wind direction')
    publish(' and '.join(reasons))
    histories=[]
    for order in permutations(reasons):
        current={}
        for term in (*order,order[0],'hidden'):
            current=search(current,term)
            assert current['usable_count']==1
        histories.append(current)
    assert all(page['proof']==current['proof'] for page in histories)
    assert not any(term in str(current['evidence']) for term in reasons)
    publish(reasons[0])
    for page in histories:
        assert search(page,'hidden')['usable_count']==1
    publish('Building design')
    assert not search(current,'hidden')['usable_count']
    publish(' and '.join(reasons))
    monkeypatch.setattr(enrichment,'MAX_REASONS',2)
    current={}
    for term in reasons:current=search(current,term)
    assert current['review_required'] and not current['proof']
    assert search({},reasons[2])['proof']


@pytest.mark.parametrize('left,right',[
    ('Stock in kg, waste in g','Stock in g, waste in kg'),
    ('Batch in Mb, load in GB','Batch in MB, load in GB'),
    ('Остатки в г, отходы в кг','Отходы в г, остатки в кг'),
    ('Stock 2024, waste 2025','Waste 2024, stock 2025'),
    ('Stock v2, waste v3','Waste v2, stock v3'),
    ('Stock over 40 EUR','Stock below 40 EUR'),
    ('Stock above 40 EUR','Stock above 60 EUR'),
    ('Stock above 40 EUR','Stock above 40 USD'),
    ('Temperature in °C','Temperature in °F'),
    ('Storage 2020–2023','Storage 2022–2024'),
    ('Load in s','Load in ms'),('Stock version 4','Stock version 5'),
    ('Данные со сделками','Данные без сделок')
])
def test_attribute_ownership(left,right):
    from spl.personal.task_enrichment import evaluate
    for target,other in [(left,right),(right,left)]:
        def check(summary):
            d=evaluate(target,target,dict(aliases='',description=summary))
            return not (d.conflict or d.uncertain)
        assert check(target)
        assert not check(other)


@pytest.mark.parametrize('target,summary',[
    ('Stock in kg, waste in g','Waste in g, stock in kg'),
    ('Stock v2','Stock version 2 and v3'),
    ('Stock v2, waste v3','Waste v3, stock v2'),
    ('Время в мс, скорость в км','Скорость в км, время в мс')
])
def test_order_is_not_ownership(target,summary):
    from spl.personal.task_enrichment import evaluate
    d=evaluate(target,'',dict(aliases='',description=summary))
    assert not d.uncertain and not d.conflict


@pytest.mark.parametrize('source',['name','summary'])
@pytest.mark.parametrize('target,update',[
    ('Revenue 2025','Revenue 2024'),('Weight in g','Weight in kg'),
    ('Volume v2','Volume v3'),('Cost above 10 EUR','Cost below 10 EUR')])
def test_reopen_typed_reason(source,target,update):
    import json
    from spl.personal.task_enrichment import evaluate,reasons
    doc=dict(aliases='',description=target)
    criteria=evaluate(target,'',doc).criteria
    saved=reasons('step',{},[(source,criteria)],doc,'one')
    encoded=json.dumps(saved)
    assert target.split()[0].lower() not in encoded and saved
    prior=dict(projection='one',reasons=json.loads(encoded))
    assert reasons('step',prior,[],doc,'two')==saved
    assert not reasons('step',prior,[],dict(doc,description=update),'two')


@pytest.mark.parametrize('version',[None,3,4,5,6,7,8,9,10,99])
def test_review_unknown_or_obsolete_proof(pair,monkeypatch,version):
    from spl.personal.task_chat import current_page
    p,a,b=pair
    s=p.service
    monkeypatch.setenv('SPL_TASK_ENRICHMENT','1')
    change(p,a['id'],request(p,a))
    c=task(s,monkeypatch)
    row=dict(id='check',goal=GOAL,expected='flag',output='result',recommendation='',bindings={'days':{'value':4}})
    c=decide(s,propose(s,c,dict(title='Delivery',steps=[row]),GOAL),'approve')
    active=c['task']['searches']['check']
    assert active['proof_version']==11 and active['usable_count']==1
    if version is None:active.pop('proof_version')
    else:active['proof_version']=version
    with s.store.transaction() as db:
        s.chats._save(c,db)
    restored=s.chats.get(c['id'])
    blocked=current_page(s,restored['task'],restored['task']['plan']['steps'][0])
    assert not blocked['proof'] and blocked['review_required']
    with pytest.raises(PythonFailure,match='task_search_stale'):
        decide(s,restored,'create',decline_reuse=True)
    checked=decide(s,restored,'refresh')
    fresh=checked['task']['searches']['check']
    assert fresh['proof_version']==11 and fresh['proof'] and fresh['usable_count']==1
    reopened=s.chats.get(c['id'])['task']
    assert reopened['searches']['check']['proof']==fresh['proof']
    assert current_page(s,reopened,reopened['plan']['steps'][0])['proof']==fresh['proof']
    s.scheduler.input('autosave',dict(expected_revision=0,text='independent'))
    assert current_page(s,checked['task'],checked['task']['plan']['steps'][0])['proof']==fresh['proof']
    assert not s.chats.get(c['id'])['task']['choices']


def test_reversible_amount_revision(pair,monkeypatch):
    p,a,_=pair
    s=p.service
    monkeypatch.setenv('SPL_TASK_ENRICHMENT','1')
    goal='Balance 500 USD'
    def edit(amount):
        cmd=request(p,a)
        cmd['body']['summary']=f'Balance {amount} USD'
        change(p,a['id'],cmd)
    edit('500')
    c=task(s,monkeypatch)
    row=dict(id='check',goal=goal,expected='flag',output='result',recommendation='',bindings={'days':{'value':4}})
    c=decide(s,propose(s,c,dict(title='Delivery',steps=[row]),goal),'approve')
    page=c['task']['searches']['check']
    assert page['usable_count']==1
    edit('1 500')
    c=decide(s,c,'use',key=page['items'][0]['key'])
    assert not c['task']['choices'] and c['task']['searches']['check']['stale']
    c=decide(s,c,'refresh')
    assert not c['task']['searches']['check']['usable_count']
    edit('500')
    with pytest.raises(PythonFailure,match='task_search_stale'):
        decide(s,c,'create')
    assert not s.chats.get(c['id'])['task']['choices']
    c=decide(s,c,'refresh')
    fresh=c['task']['searches']['check']
    assert fresh['proof']!=page['proof'] and fresh['usable_count']==1


def test_hidden_rate_evidence(pair,monkeypatch):
    import json
    p,f,_=pair
    monkeypatch.setenv("SPL_TASK_ENRICHMENT","1")
    stage=(dict(id="x",bindings={"days":{"value":3}},output="result",expected="flag"),{},[])
    rate="Rental 7837 vouchers per station per month"
    def publish(text,example=False):
        edit=request(p,f)
        edit["body"]["summary"]=text+". Rail services"
        if example:edit["body"]["examples"]=[dict(label="Rail",expected="Local")]
        change(p,f["id"],edit)
    def search(prior,query="Weather"):
        view=discover(p.service,dict(goal="Weather"),7,stage=stage,query=query,
                      known=prior.get("known",()),prior_evidence=prior.get("evidence"))
        assert view["proof"]
        assert all(raw not in json.dumps(view["evidence"]) for raw in ("7837","vouchers","station","month"))
        return view
    publish(rate)
    one=search(search({},rate))
    assert one["usable_count"]==1 and not one["items"]
    publish(rate,True)
    same=search(one)
    assert same["known"]==one["known"] and same["proof"]!=one["proof"]
    two=search(search(same,"Rail services"))
    assert len(two["evidence"][one["known"][0]]["reasons"])==2
    publish(rate.replace("month","week"))
    assert not search(same)["usable_count"]
    kept=search(two)
    assert kept["usable_count"]==1 and len(kept["evidence"][one["known"][0]]["reasons"])==1
    change(p,f["id"],request(p,f,"withdraw"))
    assert not search(kept)["usable_count"]


def test_hidden_filter_cannot_reuse_an_old_reading(pair,monkeypatch):
    from spl.personal import task_discovery
    p,f,_=pair
    monkeypatch.setenv("SPL_TASK_ENRICHMENT","1")
    stage=(dict(id="x",bindings={"days":{"value":3}},output="result",expected="flag"),{},[])
    rate="Garage 27 EUR per place per month"
    edit=request(p,f)
    edit["body"]["summary"]=rate
    change(p,f["id"],edit)
    def view(query,prior):
        return discover(p.service,dict(goal="Weather"),7,stage=stage,query=query,
                        known=prior.get("known",()),prior_evidence=prior.get("evidence"))
    first=view(rate,{})
    old=view("Weather",first)
    assert old["usable_count"]==1 and not old["items"]
    monkeypatch.setattr(task_discovery,"_READING_REVISION",task_discovery._READING_REVISION+1)
    new=view("Weather",old)
    assert new["proof"]!=old["proof"] and not new["usable_count"]
    assert view(rate,new)["usable_count"]==1
