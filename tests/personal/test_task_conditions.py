"""Public choices, live decisions and sealed evidence share the same conditions."""
import json
import pytest

from spl.personal.task_enrichment import evaluate, reasons
from spl.personal.task_terms import parse
from spl.personal.task_discovery import discover
from spl.personal.function_info import change
from .test_function_info import pair, request
from .test_local_python import python_service


@pytest.mark.parametrize("goal,same,different", [
    ("Distance 18 furlongs", "Distance 18 Furlongs", "Distance 18 chains"),
    ("Throughput 12 kg per 2 hours", "Throughput 12 kg/2 h", "Throughput 12 kg/hour"),
    ("Flow 1 250,50 ml per minute", "Flow 1250.5 ml/min", "Flow 1250.5 ml"),
    ("Плата 7 евро в неделю, доля 8%", "Доля 8%, плата 7 EUR/неделю",
     "Доля 8%, плата 7 EUR/месяц"),
    ("Points ≥ 1173", "Points ≥ 1 173", "Points ≥ 1173 and < 1173"),
    ("Length 7 yards", "Length 7 yards", "Length 7"),
    ("Cycle 15 seconds", "Cycle 15 s", "Cycle 15 minutes"),
    ("Series 1547", "Series 1547", "Series version 1547"),
])
def test_live_and_opaque(goal,same,different):
    good=dict(description=same,aliases="")
    bad=dict(description=different,aliases="")
    for name in ("Overview",goal):
        live=evaluate(goal,name,good)
        assert live.reason=="summary"
        assert evaluate(goal,name,bad).uncertain
        saved=reasons("revision",{},[("summary",live.criteria)],good,"before")
        assert saved and goal.split()[0].lower() not in json.dumps(saved)
        prior=dict(projection="before",reasons=saved)
        assert reasons("revision",prior,[],good,"after")==saved
        assert not reasons("revision",prior,[],bad,"after")


def test_calendar_versus_quantity():
    assert parse("Batch identifier 1789").attributes[0].role=="identifier"
    assert parse("Observation in 1789").attributes[0].role=="year"
    assert parse("Threshold ≥ 1789").attributes[0].role=="quantity"


@pytest.mark.parametrize("goal,topic,obj",[
    ("Shipments. Levies must not be included under any circumstances","Shipments","levies"),
    ("Shipments. Leave levies out","Shipments","levies"),
    ("Shipments. Levies must not\nbe included","Shipments","levies"),
    ("Доставка за\nисключением сборов","Доставка","сборов"),
    ("Shipments. Skip levies","Shipments","levies"),
    ("Доставка за исключением сборов","Доставка","сборов"),
    ("Доставка. Сборы не учитывать даже в итоге","Доставка","сборов"),
    ("Доставка. Сборы (все) учитывать нельзя","Доставка","сборов"),
    ("Доставка. Сборы учитывать не нужно","Доставка","сборов"),
])
def test_scope_and_polarity(goal,topic,obj):
    for label in ("Overview",topic):
        excluded=topic+" without "+obj
        included=topic+" with "+obj
        assert evaluate(goal,label,dict(description=excluded,aliases="")).reason=="summary"
        assert evaluate(goal,label,dict(description=included,aliases="")).conflict
        assert evaluate(included,label,dict(description=goal,aliases="")).conflict
        inverse=topic+". Do not exclude "+obj
        assert not evaluate(inverse,label,dict(description=included,aliases="")).conflict


@pytest.mark.parametrize("reverse",[True,False])
def test_choice_before_slice(pair,monkeypatch,reverse):
    monkeypatch.setenv("SPL_TASK_ENRICHMENT","1")
    p,left,right=pair
    good,bad=(right,left) if reverse else (left,right)
    for f in (left,right):
        edit=request(p,f)
        edit["body"]["summary"]="Delivery "+("without" if f is good else "with")+" levies"
        change(p,f["id"],edit)
    stage=(dict(id="one",bindings={"days":{"value":5}},output="result",expected="flag"),{},[])
    result=discover(p.service,dict(goal="Delivery. Levies must not be included"),1,stage=stage,limit=1)
    assert result["proof"] and result["usable_count"]==1
    assert result["items"][0]["entity"]==good["id"]


@pytest.mark.parametrize("change", [
    "82 vouchers per active terminal per 4 hours",
    "83 coupons per active terminal per 4 hours",
    "83 vouchers per passive terminal per 4 hours",
    "83 vouchers per active station per 4 hours",
    "83 vouchers per active terminal per 2 hours",
    "83 vouchers per active terminal per 4 minutes",
    "83 vouchers per active terminal",
    "83 vouchers per active terminal per 4 hours per 4 hours",
])
def test_complete_rate(change):
    goal="Rent 83 vouchers per active terminal per 4 hours"
    test_live_and_opaque(goal,"Rent 83.0 Vouchers/active terminal/4 h","Rent "+change)


@pytest.mark.parametrize("tail", ["per", "per 0 days", "per -2 days", "per each", "per / day",
                                  "per 2", "per day per", "per day"*17])
def test_incomplete_rate(tail):
    goal="Rent 61 credits "+tail
    assert evaluate(goal,goal,dict(description=goal,aliases="")).uncertain


@pytest.mark.parametrize("goal,topic,obj",[
    ("Маршрут. Остановки учитывать строго запрещено","Маршрут","остановки"),
    ("Маршрут. Учитывать остановки нельзя","Маршрут","остановки"),
    ("Маршрут. Остановки не должны учитываться","Маршрут","остановки"),
    ("Маршрут. Остановки в итог не брать","Маршрут","остановки"),
    ("Journey. Stops cannot be included","Journey","stops"),
    ("Journey. Stops must never be included","Journey","stops"),
    ("Journey. Stops are not to be included","Journey","stops"),
])
def test_bound_predicate(goal,topic,obj):
    test_scope_and_polarity(goal,topic,obj)


def test_distinct_predicates():
    from spl.personal.task_terms import label_match
    for goal in ("Exclude deposits but include penalties", "Deposits cannot be included. Penalties must not be excluded"):
        assert label_match(goal,"penalties")[0] and not label_match(goal,"deposits")[0]
    goal="Маршрут. Остановки не исключать"
    assert label_match(goal,"остановки")[0]
    assert not label_match(goal.replace("не исключать","исключить"),"остановки")[0]


def test_name_alone_cannot_supply_a_withdrawn_rate():
    text="Parking 92 coupons per spot per day"
    doc=dict(aliases="",description=text)
    proof=reasons("one",{},[("name",evaluate(text,"Parking",doc).criteria)],doc,"before")
    assert proof and not reasons("one",dict(projection="before",reasons=proof),[],None,None)


def test_modal_and_boundary_uncertainty():
    for goal,offer in (("Journey. Stops are not required to be included","Journey with stops"),
                       ("Счета до 27 евро исключительно","Счета до 27 евро включительно"),
                       ("Счета до 27 евро не включительно","Счета до 27 евро включительно")):
        assert evaluate(goal,goal.split()[0],dict(aliases="",description=offer)).uncertain


@pytest.mark.parametrize("goal,equivalent,other",[
    ("Цена 870 руб. на участника в год", "Цена 870 рублей на участника в год", "Цена 870 руб. на участника в месяц"),
    ("Rent 18 USD/apt./week", "Rent 18 USD per apt per week", "Rent 18 USD/apt./month"),
    ("Distance 20 км. за час", "Distance 20 km/h", "Distance 20 км. за минуту"),
    ("Count 53 pts. per player per set", "Count 53 pts per player per set", "Count 53 pts. per player per round"),
    ("Плата 96 рублей/чел./день", "Плата 96 рублей/чел/день", "Плата 96 рублей/чел./час"),
])
def test_rate_continuation(goal,equivalent,other):
    test_live_and_opaque(goal,equivalent,other)


@pytest.mark.parametrize("pattern,joiner",[
    ("Учитывать {} нельзя"," и "),("Включать {} запрещено"," или "),
    ("{} учитывать нельзя"," и "),("Добавлять {} нельзя",", "),
])
def test_shared_predicate(pattern,joiner):
    items=("пошлины","скидки","накладные")
    request="Заказы. "+pattern.format(joiner.join(items))
    for word in items:
        assert evaluate(request,"Заказы",dict(description="Заказы с "+word,aliases="")).conflict
    expected="Заказы без "+joiner.join(items)
    assert evaluate(request,"Заказы",dict(description=expected,aliases="")).reason=="summary"


@pytest.mark.parametrize("verb",["omitted","excluded","discarded","skipped"])
def test_passive_predicate(verb):
    test_scope_and_polarity("Receipts. Surcharges must be "+verb,"Receipts","surcharges")
    assert evaluate("Receipts. Surcharges must not be "+verb,"Receipts",
                    dict(description="Receipts with surcharges",aliases="")).reason=="summary"


@pytest.mark.parametrize("text",["Учитывать скидки необязательно","Скидки учитывать необязательно",
                                 "Скидки учитывать не обязательно"])
def test_discretion_is_not_inclusion(text):
    assert evaluate("Цена. "+text,"Цена",dict(description="Цена со скидками",aliases="")).uncertain


def test_adjacent_clauses_and_shared_uncertainty():
    from spl.personal.task_terms import label_match
    for conjunction in ("а","но"):
        q=f"Покупки. Учитывать скидки, {conjunction} пошлины не учитывать"
        assert label_match(q,"скидки")[0] and not label_match(q,"пошлины")[0]
    for q in ("Учитывать скидки и пошлины необязательно","Не обязательно учитывать скидки и пошлины"):
        for word in ("скидки","пошлины"):
            assert evaluate("Покупки. "+q,"Покупки",dict(description="Покупки с "+word,aliases="")).uncertain


def test_rate_does_not_cross_full_stop():
    current=parse("Rent 38 USD. Calculate revenue per hour")
    assert [a.unit for a in current.attributes if a.role=="quantity"]==["USD"]
