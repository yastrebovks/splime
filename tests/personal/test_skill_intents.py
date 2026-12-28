"""Owner-only Skill receipts survive the lifetime of the page and dispatcher."""
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from copy import copy

import pytest
from spl.personal import PersonalError, PersonalStore, skills
from spl.personal.local_python.service import PythonFailure
from spl.personal.validation import new_id
from .test_skills import bind, cmd, manual, python_service


@pytest.mark.parametrize("point", ["intent_before_statement","intent_after_statement","intent_after_version"])
def test_upgrade34(tmp_path, ids, point):
    home = tmp_path / "state"
    with PersonalStore(home, *ids, reserve_bytes=0) as store:
        path = store.db_path
    with sqlite3.connect(path) as db:
        db.executescript("DROP TRIGGER IF EXISTS reserve_skill_key; DROP TABLE IF EXISTS skill_intents; PRAGMA user_version=34;")
    db.close()
    def interrupt(stage):
        if stage == point:
            raise RuntimeError("loss")
    with pytest.raises(RuntimeError, match="loss"):
        PersonalStore(home, *ids, reserve_bytes=0, fault=interrupt)
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (34,)
        assert not db.execute("SELECT name FROM sqlite_master WHERE name IN ('reserve_skill_key','skill_intents')").fetchall()
    db.close()
    for _ in range(2):
        with PersonalStore(home, *ids, reserve_bytes=0) as store, store.transaction() as db:
            assert db.execute("PRAGMA user_version").fetchone()[0] == 35
            assert not db.execute("SELECT * FROM skill_intents").fetchall()
    with sqlite3.connect(path) as db:
        db.execute("ALTER TABLE skill_intents ADD COLUMN unexpected TEXT")
    db.close()
    with pytest.raises(PersonalError, match="invalid_schema"):
        PersonalStore(home, *ids, reserve_bytes=0)


def prepare(a, data, ref, expected=0):
    from spl.personal.skill_intents import update
    return update(a, dict(data, action="prepare", selection=ref, version=1, expected=expected))


def change(a, data, action, generation=1):
    from spl.personal.skill_intents import update
    return update(a, dict(operation_id=data["operation_id"], version=1, action=action, generation=generation))


def send(a, data, ref, generation=1, **kwargs):
    return a.start(data, manual_skill=ref, skill_intent=dict(version=1, generation=generation), **kwargs)


def test_durable(manual, monkeypatch):
    a, agent, _ = manual
    row, ref = bind(*manual)
    data = dict(agent_id=agent["id"], operation_id=new_id(), prompt="private text")
    calls = []
    monkeypatch.setattr(a, "_launch", calls.append)
    first = prepare(a, data, ref)
    assert first == prepare(a, data, ref) and first["state"] == "prepared"
    with a.transaction() as db:
        assert data["prompt"] not in str(tuple(db.execute("SELECT * FROM skill_intents").fetchone()))
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO agent_operations VALUES(?,?,?)", (data["operation_id"], "old", "bypass"))
    for attempt in [lambda: prepare(a, dict(data, prompt="changed"), ref),
                    lambda: prepare(a, dict(data, operation_id=new_id()), ref),
                    lambda: a.start(data, manual_skill=ref), lambda: send(a, data, ref, 2),
                    lambda: send(a, dict(data, prompt="other"), ref)]:
        with pytest.raises(PythonFailure):
            attempt()
    def interrupt(*args):
        raise RuntimeError("precommit")
    with pytest.raises(RuntimeError, match="precommit"):
        send(a, data, ref, on_accepted=interrupt)
    assert not calls and skills.catalog(a)["intents"] == [first]
    with a.transaction() as db:
        assert not db.execute("SELECT * FROM agent_runs").fetchall()
    run = send(a, data, ref)
    assert calls == [run["id"]]
    with pytest.raises(PythonFailure):
        change(a, data, "close")
    with pytest.raises(PythonFailure):
        prepare(a, dict(data, operation_id=new_id()), ref, 1)
    assert change(a, data, "seen")["run_id"] == run["id"]
    new = dict(data, operation_id=new_id())
    assert prepare(a, new, ref, 1)["generation"] == 2
    with pytest.raises(PythonFailure):
        change(a, new, "close", 1)
    other = send(a, new, ref, 2)
    assert other["id"] != run["id"]
    paused = cmd(a, "pause", agent=agent["id"], **row)
    def forbidden(*args):
        pytest.fail("pinned during read")
    monkeypatch.setattr(a, "_pin", forbidden)
    assert send(a, data, ref)["id"] == run["id"]
    cmd(a, "revoke", **paused)
    monkeypatch.delenv("SPL_MANUAL_SKILLS")
    assert send(a, new, ref, 2)["id"] == other["id"]
    assert calls == [run["id"], other["id"]]
    with monkeypatch.context() as m:
        m.setattr(a.store, "owner_id", new_id())
        with pytest.raises((PythonFailure, PersonalError)):
            send(a, data, ref)


@pytest.mark.parametrize("action", ["close", "accept", "prepare", "double"])
def test_two_connections(manual, monkeypatch, action):
    a, agent, _ = manual
    row, ref = bind(*manual)
    data = dict(agent_id=agent["id"], operation_id=new_id(), prompt="private text")
    calls = []
    if action != "prepare":
        prepare(a, data, ref)
    barrier = threading.Barrier(2, timeout=8)
    first = threading.Event()
    def race(owner, late):
        barrier.wait()
        if late and action in ("close","accept"):
            assert first.wait(8)
        try:
            if action == "prepare":
                return prepare(owner, dict(data, operation_id=new_id()), ref)["operation_id"]
            if (action == "close" and not late) or (action == "accept" and late):
                return change(owner, data, "close")["state"]
            return send(owner, data, ref)["id"]
        except PythonFailure as failure:
            assert failure.code in {"skill_changed","idempotency_conflict"}
            return None
        finally:
            first.set()
    with PersonalStore(a.store.home, *skills.identity(a), reserve_bytes=0) as store:
        b = copy(a)
        b.store, b.lock, b._transactions = store, threading.RLock(), threading.local()
        for owner in (a,b):
            monkeypatch.setattr(owner, "_launch", calls.append)
        with ThreadPoolExecutor(2) as pool:
            pending = [pool.submit(race, obj, late) for obj, late in [(a,False),(b,True)]]
            results = [p.result(12) for p in pending]
    assert len(skills.catalog(a)["intents"]) == 1
    if action == "double":
        assert results == calls * 2 and len(calls) == 1
    else:
        assert results.count(None) == 1 and len(calls) == int(action=="accept")
    if action == "close":
        with pytest.raises(PythonFailure):
            send(a,data,ref)


def test_pending_cannot_follow_binding(manual, monkeypatch):
    a, agent, _ = manual
    row, ref = bind(*manual)
    data = dict(agent_id=agent["id"],operation_id=new_id(),prompt="example")
    prepare(a,data,ref)
    paused = cmd(a,"pause",agent=agent["id"],**row)
    with pytest.raises(PythonFailure):
        send(a,data,ref)
    cmd(a,"bind",agent=agent["id"],**paused)
    with pytest.raises(PythonFailure):
        send(a,data,ref)
    monkeypatch.delenv("SPL_MANUAL_SKILLS")
    assert change(a,data,"close")["state"] == "closed"
    assert prepare(a,data,ref)["state"] == "closed"
    assert not a.running


def test_move_preserves_history_but_closes_unaccepted(manual, monkeypatch):
    from spl.personal.deployment15 import archive_offline_restore
    a, agent, _ = manual
    row, ref = bind(*manual)
    calls = []
    monkeypatch.setattr(a,"_launch",calls.append)
    first = dict(agent_id=agent["id"],operation_id=new_id(),prompt="one")
    prepare(a,first,ref)
    run = send(a,first,ref)
    change(a,first,"seen")
    second = dict(first,operation_id=new_id())
    prepare(a,second,ref,1)
    with a.transaction() as db:
        for _ in range(2):
            archive_offline_restore(db,{})
        assert [tuple(v) for v in db.execute("SELECT state,run FROM skill_intents ORDER BY generation")] == [
            ("seen",run["id"]),("closed",None)]
    assert not skills.candidates(a,agent["id"])
    assert send(a,first,ref)["id"] == run["id"]
    with pytest.raises(PythonFailure):
        send(a,second,ref,2)
    assert calls == [run["id"]]


@pytest.mark.parametrize("phase", ["prepared","accepted","closed","seen"])
@pytest.mark.parametrize("point", ["before_commit","after_commit"])
def test_storage_loss(manual, monkeypatch, phase, point):
    a, agent, _ = manual
    _, ref = bind(*manual)
    data = dict(agent_id=agent["id"],operation_id=new_id(),prompt="stable input")
    calls = []
    monkeypatch.setattr(a,"_launch",calls.append)
    if phase!="prepared":
        prepare(a,data,ref)
    if phase=="seen":
        send(a,data,ref)
    def attempt():
        if phase=="prepared":
            return prepare(a,data,ref)
        if phase=="accepted":
            return send(a,data,ref)
        return change(a,data,"close" if phase=="closed" else "seen")
    def fault(name):
        if name==point:
            row=a.store._conn.execute("SELECT state FROM skill_intents WHERE id=?", (data["operation_id"],)).fetchone()
            if row and row[0]==phase:
                raise OSError("device unavailable")
    with monkeypatch.context() as m:
        m.setattr(a.store,"fault",fault)
        with pytest.raises(PersonalError):
            attempt()
    assert len(calls)==int(phase=="seen")
    rows = skills.catalog(a)["intents"]
    assert (rows[0]["state"] if rows else None)==(phase if point=="after_commit" else {
        "prepared":None,"accepted":"prepared","seen":"accepted","closed":"prepared"}[phase])
    attempt()
    attempt()
    assert skills.catalog(a)["intents"][0]["state"]==phase
    with a.transaction() as db:
        assert db.execute("SELECT count(*) FROM agent_runs").fetchone()[0]==int(phase in ("seen","accepted"))
    assert len(calls)==int(phase=="seen" or phase=="accepted" and point=="before_commit")


def test_specific_receipt_and_detached_run(manual, monkeypatch):
    from spl.personal import skill_intents
    a, agent, _ = manual
    row, ref = bind(*manual)
    data = dict(agent_id=agent["id"], operation_id=new_id(), prompt="local request")
    calls = []
    monkeypatch.setattr(a, "_launch", calls.append)
    prepare(a, data, ref)
    closed = change(a, data, "close")
    second = dict(data, operation_id=new_id())
    prepare(a, second, ref, 1)
    run = send(a, second, ref, 2)
    assert skills.catalog(a)["intents"][0]["generation"] == 2
    assert skill_intents.status(a, data["operation_id"]) == closed
    assert skill_intents.status(a, second["operation_id"])["run_id"] == run["id"]
    with monkeypatch.context() as m:
        m.setattr(a.store, "owner_id", new_id())
        with pytest.raises((PythonFailure, PersonalError)):
            skill_intents.status(a, data["operation_id"])
    def no_access(entity):
        raise PythonFailure("missing_entity", 404, "unavailable")
    monkeypatch.setattr(a, "_read", no_access)
    fact = skills.catalog(a)["intents"][0]
    assert fact["run_unavailable"] and "run_id" not in fact
    assert "local request" not in str(fact)
    with pytest.raises(PythonFailure):
        send(a, second, ref, 2)
    assert calls == [run["id"]]


def test_read_generation_is_scoped_and_read_only(manual,monkeypatch):
    from spl.personal import skill_intents
    a,agent,_=manual
    row,ref=bind(*manual)
    key=new_id()
    data=dict(agent_id=agent['id'],operation_id=new_id(),prompt='other')
    first=prepare(a,data,ref)
    def check(op=key,selection=ref,generation=1):
        return skill_intents.slot(a,op,agent['id'],selection,generation)
    assert check(data['operation_id'])==first
    assert check()==dict(operation_id=key,generation=1,state='occupied',selection=ref,agent_id=agent['id'])
    assert skills.catalog(a)['intents']==[first]
    change(a,data,'close')
    second=prepare(a,dict(data,operation_id=new_id()),ref,1)
    assert check()['state']=='occupied'
    for bad in (dict(op=data['operation_id'],generation=2),dict(selection=dict(ref,revision=ref['revision']+1)),
                dict(generation=0),dict(generation=True),dict(generation=4)):
        with pytest.raises(PythonFailure):check(**bad)
    with monkeypatch.context() as m:
        m.setattr(a.store,'owner_id',new_id())
        with pytest.raises((PythonFailure,PersonalError)):check()
    assert skills.catalog(a)['intents']==[second]
