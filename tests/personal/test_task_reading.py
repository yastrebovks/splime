import pytest
from spl.personal.task_terms import clauses,label_match

@pytest.mark.parametrize('separator',[' ','\n','\r','\r\n','\u00a0'])
@pytest.mark.parametrize('before,target,after',[
    ('Exclude','penalties','Calculate'),('Без комиссий,','платежи','Покажи'),
    ('Without duties or','levies','Count'),('Исключить:','возмещения','Добавь')])
def test_continuing_list_and_new_command(before,target,after,separator):
    assert not label_match(before+separator+target,target)[0]
    assert label_match(before+' fees.'+separator+after+' '+target,target)[0]

@pytest.mark.parametrize('phrase', ['-fees revenue','−"fees" revenue','-(fees and taxes) revenue',
    'Without fees, then add revenue','Revenue, fees excluded','Revenue excluding fees',
    'Without fees, plus revenue','Revenue with neither fees nor taxes'])
def test_bounded_exclusion(phrase):
    assert not label_match(phrase,'fees')[0] and label_match(phrase,'revenue')[0]

def test_negative_verb_and_group_exit():
    assert not label_match('Не используй отчёт с пошлинами','пошлины')[0]
    assert label_match('Включи не только пошлины, но и сборы','пошлины')[0]
    assert not label_match('Счёт, пошлины не включать','пошлины')[0]
    assert label_match('Объём (без сборов) и пошлины','пошлины')[0]
    assert not clauses('x - y, 3 - 2 и 2022-2026',True)[1]


@pytest.mark.parametrize('left,right',[
    ('Estimate with AI','Estimate without AI'),('Длина в м, не в см','Длина в см'),
    ('Energy in MB, not Mb','Energy in Mb'),('Sales report v7, not v6','Sales report v6'),
    ('Обзор, взносы не включать','Обзор со взносами'),
    ('Report, fees excluded','Report with fees')])
def test_scope_both_directions(left,right):
    from spl.personal.task_enrichment import contradicts
    for a,b in ((left,right),(right,left)):
        assert contradicts(dict(description=a),b)
        assert not contradicts(dict(description=a),a)

def test_ambiguity_is_not_a_hidden_arithmetic_exclusion():
    from spl.personal.task_enrichment import evaluate
    d=evaluate('Сумма минус аванс','аванс',None)
    assert d.uncertain and not d.conflict
    assert not evaluate('Use no_tax','no_tax',dict(description='No tax',aliases='')).conflict


@pytest.mark.parametrize('text,label',[
    ("Manager's inventory without deposits",'deposits'),
    ("Don’t include deposits",'deposits'),
    ("Do not include deposits",'deposits'),
    ('Исключи:\n  1) выдачи\n  2) залоги','залоги'),
    ('Without returns\n or adjustments','adjustments'),
    ('Платежи. «Уступки», сборы и премии не\nучитывайте','уступки'),
    ('Reports. "Rebates" not included','rebates'),
    ('Reports. Credits, levies and subsidies excluded','levies'),
])
def test_negative_object_reflow(text,label):
    assert not label_match(text,label)[0]
    assert not label_match(text.replace('\n',' '),label)[0]


@pytest.mark.parametrize('text,label',[
    ('Without penalties,\nincluding deposits','deposits'),
    ('Не\nтолько поступления, но и списания','поступления'),
    ('Inventory, do not exclude receipts','receipts'),
    ('Не исключай поступления','поступления'),
    ('Не добавлять доплаты, включить премии','премии'),
    ('Show “without charges” and fees','fees'),
])
def test_positive_object_reflow(text,label):
    assert label_match(text,label)[0] and label_match(text.replace('\n',' '),label)[0]


def test_plan_rejects_cr_before_choice():
    from spl.personal.task_chat import checked_plan
    from spl.personal.local_python.service import PythonFailure
    row=dict(id='check',goal='Exclude:\t\n credits',expected='total',output='result',
             recommendation='',bindings={'n':{'value':4}})
    plan=dict(title='Report',steps=[row])
    checked_plan(plan,[])
    row['goal']='Exclude:\t\r\n credits'
    with pytest.raises(PythonFailure,match='^task_changed$') as failure:
        checked_plan(plan,[])
    assert 'control characters' in failure.value.public_message


@pytest.mark.parametrize('boundary',['. ','\n','\n\n',': ',' '])
@pytest.mark.parametrize('topic,predicate,obj',[
    ('Платежи','не включать','комиссии'),('Shipments','do not include','duties')])
def test_local_predicate_keeps_topic(boundary,topic,predicate,obj):
    from spl.personal.task_enrichment import evaluate
    words=topic+boundary+predicate+' '+obj
    assert label_match(words,topic)[0] and not label_match(words,obj)[0]
    assert evaluate(words,topic,dict(description=topic+' '+obj,aliases='')).conflict
    assert label_match(topic+'. '+obj+'\n'+('не включать' if topic=='Платежи' else 'not included'),obj)[0]==0


@pytest.mark.parametrize('text,excluded',[
    ('Accounts. Duties, levies excluded',('duties','levies')),
    ('Accounts. Levies, duties excluded',('duties','levies')),
    ('Accounts. Levies (and duties) excluded',('duties','levies')),
    ('Accounts. “Levies, duties” excluded',('duties','levies')),
    ('Смета. Кредиты, займы не\nвключать',('займы','кредиты')),
    ('Смета. Займы и кредиты не включать',('займы','кредиты')),
    ('Смета. Исключить:\n1) кредиты\n2) займы\n3) Включить комиссии',('займы','кредиты')),
])
def test_one_predicate_for_local_list(text,excluded):
    assert label_match(text,text.split('.')[0])[0]
    for label in excluded:
        assert not label_match(text,label)[0]
    if 'комиссии' in text:assert label_match(text,'комиссии')[0]


@pytest.mark.parametrize('text,label',[
    ('Оплата. Не исключать пошлины','пошлины'),("Orders. Don’t exclude duties",'duties'),
    ('Orders. Include not only duties','duties'),('Сумма, расходы не учитывать','Сумма'),
    ('Budget, taxes excluded','budget'),('Смета (без процентов) и взносы','взносы')])
def test_subject_and_positive_object(text,label):
    assert label_match(text,label)[0]


@pytest.mark.parametrize('symbol,words,op,picks',[
    ('<','under','lt',(99,)),('<=','at most','le',(99,100)),
    ('≤','не более','le',(99,100)),('=','equal to','eq',(100,)),
    ('!=','not equal to','ne',(99,101)),('≥','не менее','ge',(100,101)),
    ('>=','at least','ge',(100,101)),('>','over','gt',(101,))])
def test_thresholds(symbol,words,op,picks):
    from spl.personal.task_terms import parse
    from spl.personal.task_enrichment import evaluate
    import operator
    def rule(sign):
        return 'Distance '+sign+' 100 km'
    fact=next(a for a in parse(rule(symbol)).attributes if a.role=='quantity')
    assert fact.operator==op and fact.value=='100' and fact.unit=='km'
    assert tuple(n for n in [99,100,101] if getattr(operator,op)(n,int(fact.value)))==picks
    doc=dict(aliases='',description=rule(words))
    assert evaluate(rule(symbol),'Distance',doc).reason
    for other in ['lt','le','eq','ne','ge','gt']:
        if other!=op:
            alt=rule(dict(lt='<',le='≤',eq='=',ne='≠',ge='≥',gt='>')[other])
            d=evaluate(alt,'Distance',doc)
            assert d.uncertain or d.conflict


@pytest.mark.parametrize('same,other',[
    ('Profit -2,50 EUR','Profit 2.50 EUR'),('Отметка ≥ −15 м','Отметка > -15 м'),
    ('Orders 2019 – 2020','Orders 2020-2019'),('Distance 8 km','Distance 8 m'),
    ('Load 20 kg, parcels 40 kg','Load 40 kg, parcels 20 kg'),
    ('Flow above 20 ml, loss under 5 ml','Flow over 20 ml'),
    ('Stock 70 kg, parts 12 kg, waste 5 g','Stock 70 kg, parts 12 kg')])
def test_numeric_recheck(same,other):
    from spl.personal.task_enrichment import evaluate,reasons
    good=dict(aliases='',description=same)
    wrong=dict(aliases='',description=other)
    live=evaluate(same,'',good)
    assert live.reason=='summary' and not live.uncertain
    assert evaluate(same,'',wrong).uncertain
    for source in ('name','summary'):
        saved=reasons('scope',{},[(source,live.criteria)],good,'original')
        prior=dict(projection='original',reasons=saved)
        assert reasons('scope',prior,[],good,'another')==saved
        assert not reasons('scope',prior,[],wrong,'another')


def test_numeric_literals_and_ambiguous_precision():
    from spl.personal.task_terms import parse
    from spl.personal.task_enrichment import evaluate
    assert parse('Profit −2,50 EUR').attributes==parse('Profit -2.5 EUR').attributes
    assert parse('Profit +2.50 EUR').attributes==parse('Profit 2,5 EUR').attributes
    assert parse('2023 — 2025').attributes==parse('2023-2025').attributes
    assert not parse('Balance -25 USD').names[1]
    assert parse('Weight -1 kg').attributes!=parse('Weight 1 kg').attributes
    for q in ('Total 1,000 USD','Total '+'3'*80+' USD','Total 5 - 3 USD'):
        assert evaluate(q,'Total',dict(aliases='',description=q)).uncertain


@pytest.mark.parametrize('text,topic,excluded',[
    ('Платежи\r\nНе\nвключать:\n - сборы\n - налоги','Платежи',('сборы','налоги')),
    ('Обороты.\nНе учитывать\n\n  удержания','Обороты',('удержания',)),
    ('Orders\nDo not include:\n- commissions\n- levies','Orders',('commissions','levies')),
    ('Budget. Taxes and duties not included in total','Budget',('duties','taxes')),
    ('Бюджет. «Акцизы», взносы не учитывать при расчёте','Бюджет',('акцизы','взносы')),
    ('Бюджет. Взносы, акцизы не учитывать (важно)','Бюджет',('акцизы','взносы')),
    ('Бюджет. Исключить сборы, учитывать акцизы','Бюджет',('сборы',)),
])
def test_predicate_attachments(text,topic,excluded):
    from spl.personal.task_enrichment import evaluate
    assert label_match(text,topic)[0]
    for word in excluded:
        assert not label_match(text,word)[0]
        assert evaluate(text,topic,dict(aliases='',description=topic+' '+word)).conflict
    if 'учитывать акцизы' in text:assert label_match(text,'акцизы')[0]


@pytest.mark.parametrize('goal',[
    'Budget. Fees not included in the report','Budget. Do not include fees in the report',
    'Budget.\nDo not include\nfees','Budget. Fees not included (important)'])
def test_qualifier_is_not_another_object(goal):
    from spl.personal.task_enrichment import evaluate
    good=evaluate(goal,'Overview',dict(aliases='',description='Budget without fees'))
    assert good.reason=='summary' and not good.uncertain
    assert evaluate(goal,'Budget',dict(aliases='',description='Budget with fees')).conflict

def test_next_object_has_its_own_command():
    goal='Сводка. Акцизы не учитывать\nУдержания учитывать'
    assert not label_match(goal,'акцизы')[0]
    assert label_match(goal,'удержания')[0]


@pytest.mark.parametrize('a,b',[
    ('Баланс ≥\n−1 250,50 рублей','Баланс не ниже -1250.5 RUB'),
    ('Weight 7.00kg','Weight 7 kilograms'),('Объём 1\u202f234\u00a0567 г','Объём 1234567 г'),
    ('Cost 50 euros','Cost 50 EUR'),('Температура\n-18°C','Температура −18 °C'),
    ('Score ≥ 25 and ≤ 25','Score 25'),('Score ≥ 20 and ≠ 20 and ≥ 10','Score >20'),
    ('Score ≤ 24 and ≥ 5 and ≠ 99','Score ≥ 5 and ≤ 24')])
def test_normalized_requirements(a,b):
    from spl.personal.task_enrichment import evaluate,reasons
    for x,y in ((a,b),(b,a)):
        doc=dict(aliases='',description=y)
        result=evaluate(x,'Overview',doc)
        assert result.reason=='summary'
        proof=reasons('slot',{},[('summary',result.criteria)],doc,'one')
        assert reasons('slot',dict(reasons=proof,projection='one'),[],doc,'two')==proof


@pytest.mark.parametrize('requested,offered',[
    ('Balance 500 USD','Balance 11 500 USD'),('Margin 10%','Margin 10'),
    ('Mass 2kg','Mass 2 g'),('Pay 15 USD','Pay 15 $'),('Pay 15 USD','Pay 15 XYZ'),
    ('Score ≥ 25','Score ≥ 25 and <25'),('Score 25','Score ≥ 25 and ≤25 and ≠25'),
    ('Score ≥25','Score ≥25 and ≤80'),('Score 22','Score 22 or 24'),
    ('Fee 1 USD, tax 1 EUR','Tax 1 USD, fee 1 EUR'),
    ('Fee 1 USD, tax 1 EUR','Fee 1 USD, tax 1 EUR, cost 3 GBP')])
def test_changed_requirements(requested,offered):
    from spl.personal.task_enrichment import evaluate,reasons
    doc=dict(aliases='',description=offered)
    assert evaluate(requested,'',doc).uncertain
    assert evaluate(offered,'',dict(aliases='',description=requested)).uncertain
    ok=evaluate(requested,'',dict(aliases='',description=requested))
    assert ok.reason=='summary'
    saved=reasons('slot',{},[('name',ok.criteria)],None,'one')
    assert not reasons('slot',dict(reasons=saved,projection='one'),[],doc,'two')


@pytest.mark.parametrize('text',['Score ≥25 and ≤20','Score >25 and ≤25','Score ≥25 or ≤20',
                                 'Score ≥','Total 30 50 USD','Total 9zz','Total 9 XYZ','Cost 3.5 CHFZ'])
def test_unsupported_or_impossible_requirement(text):
    from spl.personal.task_enrichment import evaluate
    assert evaluate(text,'Score',dict(aliases='',description=text)).uncertain


@pytest.mark.parametrize('goal,words',[
    ('Договор. Не включать (сборы и налоги)',('сборы','налоги')),
    ('Budget. Do not include (levies, fees)',('levies','fees')),
    ('Budget. Do not include\n(levies, fees)',('levies','fees'))])
def test_parentheses_supply_a_missing_operand(goal,words):
    from spl.personal.task_enrichment import evaluate
    for word in words:
        assert evaluate(goal,word,None).conflict
