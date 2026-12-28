import os
import sqlite3
import pytest
from .test_agents import publish, approve
from .test_local_python import python_service
from spl.personal import PersonalStore
from spl.personal.local_python.service import PythonFailure
from spl.personal.validation import new_id
from spl.personal import skills
from spl.personal.skill_import import snapshot

RAW = b"---\nname: sample\ndescription: Example\n---\nEXACT_REFERENCE"


def cmd(a, action, **args):
    return skills.command(a, dict(operation_id=new_id(), action=action, **args))


@pytest.fixture
def manual(python_service, monkeypatch, tmp_path):
    monkeypatch.setenv("SPL_MANUAL_SKILLS", "1")
    s = python_service.service
    agent = approve(s, publish(s))
    folder = tmp_path.resolve()/"sample"
    folder.mkdir()
    (folder/"SKILL.md").write_bytes(RAW)
    return s.agents, agent, folder


def bind(a, agent, folder):
    row = cmd(a, "import", folder=str(folder))
    row = cmd(a, "approve", **row)
    row = cmd(a, "bind", agent=agent["id"], **row)
    return row, skills.candidates(a, agent["id"])[0]


def test_versions(manual, monkeypatch):
    a, agent, folder = manual
    row, ref = bind(*manual)
    assert cmd(a, "import", folder=str(folder)) == row
    with a.transaction() as db:
        assert skills.active(a, db, ref, agent["id"])["body"] == "EXACT_REFERENCE"
        with pytest.raises(PythonFailure):
            skills.active(a, db, ref, new_id())
    (folder/"SKILL.md").write_bytes(RAW+b" v2")
    new = cmd(a, "import", folder=str(folder))
    doc = skills.inspect(a, new["id"])
    assert doc["version"] == 2 and " v2" in doc["changes"] and doc["state"] == "proposed"
    assert skills.candidates(a, agent["id"]) == [ref]
    second = folder/"other"/"sample"
    second.mkdir(parents=True)
    (second/"SKILL.md").write_bytes(RAW)
    assert cmd(a, "import", folder=str(second))["id"] != row["id"]
    paused = cmd(a, "pause", agent=agent["id"], **row)
    with pytest.raises(PythonFailure):
        cmd(a, "bind", agent=agent["id"], **row)
    row = cmd(a, "bind", agent=agent["id"], **paused)
    with a.transaction() as db, pytest.raises(PythonFailure):
        skills.active(a, db, ref, agent["id"])
    monkeypatch.delenv("SPL_MANUAL_SKILLS")
    assert not skills.candidates(a, agent["id"])
    revoked = cmd(a, "revoke", **row)
    monkeypatch.setenv("SPL_MANUAL_SKILLS", "1")
    with pytest.raises(PythonFailure):
        cmd(a, "bind", agent=agent["id"], **revoked)
    cmd(a, "delete", **revoked)
    with pytest.raises(PythonFailure):
        skills.inspect(a, row["id"])


def test_safe_file(manual, tmp_path):
    a, agent, folder = manual
    path = folder/"SKILL.md"
    def rejected(f):
        with pytest.raises(PythonFailure):
            snapshot(str(f))
    for delta in (b"name: again", b"license: true", b"metadata: {x: y}", b"license: !!str value",
                  b"license: &a xx", b"license: *a", b"license: [a]", b"license: \n  x: value",
                  b"license: "+b"x"*4100, b"license: \xff", b"license: a\0"):
        path.write_bytes(RAW.replace(b"description", delta+b"\ndescription"))
        rejected(folder)
    path.write_bytes(RAW+b"x"*65536)
    rejected(folder)
    path.write_bytes(RAW.replace(b"description", b"allowed-tools: Bash\ndescription"))
    row = cmd(a, "import", folder=str(folder))
    with pytest.raises(PythonFailure):
        cmd(a, "approve", **row)
    original = folder/"old"
    path.rename(original)
    path.symlink_to(original)
    rejected(folder)
    path.unlink()
    os.mkfifo(path)
    rejected(folder)
    path.unlink()
    path.hardlink_to(original)
    rejected(folder)
    path.unlink()
    original.rename(path)
    other = folder.parent/"elsewhere"
    other.symlink_to(folder.parent)
    rejected(other/"sample")
    rejected(folder/".."/"sample")


@pytest.mark.parametrize("at", range(1, 8))
def test_skill_upgrade(tmp_path, ids, at):
    home = tmp_path/"p"
    with PersonalStore(home, *ids, reserve_bytes=0):
        pass
    path = home/"personal.sqlite3"
    with sqlite3.connect(path) as db:
        db.executescript("DROP TRIGGER reserve_skill_key; DROP TABLE skill_intents; DROP TRIGGER protect_fleet_delivery; DROP TABLE skill_bindings; DROP TABLE skill_versions; DROP TABLE skill_commands; PRAGMA user_version=32;")
    db.close()
    hits = []
    def fail(name):
        if name.startswith("skill_"):
            hits.append(name)
            if len(hits) == at:
                raise RuntimeError("stopped")
    with pytest.raises(RuntimeError, match="stopped"):
        PersonalStore(home, *ids, reserve_bytes=0, fault=fail)
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (32,)
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name LIKE 'skill_%'").fetchall()
    db.close()
    with PersonalStore(home, *ids, reserve_bytes=0) as store, store.transaction() as db:
        assert not db.execute("SELECT * FROM skill_bindings").fetchall()
        assert not db.execute("SELECT * FROM skill_intents").fetchall()
        assert db.execute("PRAGMA user_version").fetchone()[0] == 35


def test_manual_fence(manual, monkeypatch):
    from spl.personal.agents import StopAgent
    a, agent, folder = manual
    row, selection = bind(*manual)
    monkeypatch.setattr(a, "_launch", lambda _: None)
    value = dict(operation_id=new_id(), agent_id=agent["id"], prompt="Actual request")
    for extra in (dict(caller={"kind":"sdk"}), dict(scope="other"), dict(chat_context={"backend":"remote"})):
        with pytest.raises(PythonFailure):
            a.start(value, manual_skill=selection, **extra)
    result = a.start(value, manual_skill=selection)
    assert a.start(value, manual_skill=selection)["id"] == result["id"]
    with pytest.raises(PythonFailure):
        a.start(value)
    run = a._read(result["id"])
    assert "EXACT_REFERENCE" not in str(run)
    messages = a._input_messages(run, [])
    assert messages[0] == run["messages"][0] and messages[2:] == run["messages"][1:]
    assert len(messages) == 3 and "EXACT_REFERENCE" in messages[1]["content"]
    ordinary = a._read(a.start(dict(value, operation_id=new_id()))["id"])
    assert a._input_messages(ordinary, []) == run["messages"]
    cmd(a, "revoke", **row)
    with pytest.raises(StopAgent):
        a._check(run["id"])
    with pytest.raises(PythonFailure):
        a._input_messages(run, [])


def test_one_tenth_of_context():
    from types import SimpleNamespace
    ai = SimpleNamespace(loaded={"context_tokens":1000})
    payload = dict(messages=[{}, {}, {}])
    def counter(ai, value):
        assert len(value["messages"]) == 2
        return 50
    assert skills.measure(None,None,ai,payload,150,counter,200,350) == 100
    for total, remaining in ((151, 500), (150, 349)):
        with pytest.raises(PythonFailure):
            skills.measure(None,None,ai,payload,total,counter,200,remaining)


def test_manual_turn_and_pair_revision(manual, python_service, monkeypatch):
    a, agent, folder = manual
    other = approve(python_service.service, publish(python_service.service, name="second"))
    row, ref = bind(*manual)
    calls = []
    monkeypatch.setattr(a, "_launch", calls.append)

    def start(text):
        a.start(dict(operation_id=new_id(), agent_id=agent["id"], prompt=text), manual_skill=ref)

    for blank in ("  ", "\n\t", "\u00a0"):
        with pytest.raises(PythonFailure) as err:
            start(blank)
        assert err.value.code == "invalid_schema"
    assert calls == []
    text = "    check(x)  \n"
    start(text)
    assert len(calls) == 1 and a._read(calls[0])["messages"][-1]["content"] == text
    cmd(a, "bind", agent=other["id"], **row)
    paused = cmd(a, "pause", agent=agent["id"], **row)
    assert not skills.candidates(a, agent["id"]) and skills.candidates(a, other["id"])
    fresh = cmd(a, "bind", agent=agent["id"], **paused)
    with pytest.raises(PythonFailure):
        cmd(a, "pause", agent=agent["id"], **row)
    assert skills.candidates(a, agent["id"])[0] != ref
    cmd(a, "revoke", **fresh)
    assert not skills.candidates(a, other["id"])
    same = cmd(a, "import", folder=str(folder))
    assert skills.inspect(a, same["id"])["state"] == "revoked"


def test_display_and_byte_changes(manual):
    a, _, folder = manual
    bind(*manual)
    for body in (RAW.replace(b"\n", b"\r\n"), RAW+b"\n"):
        (folder/"SKILL.md").write_bytes(body)
        row = cmd(a, "import", folder=str(folder))
        assert skills.inspect(a, row["id"])["changes"] == "format_only"
    for target in (b"#heading", b"word"):
        (folder/"SKILL.md").write_bytes(RAW+b" [x]("+target+b")")
        row = cmd(a, "import", folder=str(folder))
        assert skills.inspect(a, row["id"])["requirements"] == ["unsupported link notation"]
        with pytest.raises(PythonFailure):
            cmd(a, "approve", **row)


def test_skill_input_survives_render_and_late_run():
    from .test_chat_ui2 import js
    js("""
    import assert from 'node:assert/strict';
    const {input,action,library}=await import(ROOT_URI+'/skills.js');
    const a={id:'a',state:'approved',definition:{tools:[]}};
    const row={id:'one',family:'test',state:'reviewed',version:1,fields:{name:'one',description:'text'},
      bindings:[{agent:'a',mode:'manual',revision:2}]};
    const btn={},field={id:'skill-prompt-one',value:'  ',closest:()=>({querySelector:()=>btn})};
    let done;
    globalThis.document={getElementById:id=>id===field.id?field:null};
    const screen={current:a,skills:{enabled:true,items:[row,{...row,id:'two'}]},skillDrafts:new Map(),
     client:{session:{installation_id:'here'},call:async()=>new Promise(r=>done=r)},
     h:{owner:()=>1,owns:()=>true,open(){}},command:async fn=>fn()};
    input(screen,field);assert(btn.disabled);
    field.value='unique-a';input(screen,field);assert(!btn.disabled);
    assert.equal(library(screen,a).split('unique-a').length,2);
    const request=action(screen,'run','one');
    field.value='newer';input(screen,field);
    done({id:'run'});await request;
    assert(library(screen,a).includes('newer'));
    screen.client.session.installation_id='other';
    assert(!library(screen,a).includes('newer'));
    """)


def test_manual_request_bytes_and_replay(manual, monkeypatch):
    import json
    from pathlib import Path
    a, agent, _ = manual
    _, ref = bind(*manual)
    calls = []
    monkeypatch.setattr(a, "_launch", calls.append)
    for text, allowed in json.loads(Path(__file__).with_name("skill_text.json").read_text()) + [["\ud800", False]]:
        request = dict(operation_id=new_id(), agent_id=agent["id"], prompt=text)
        count = len(calls)
        if not allowed:
            with pytest.raises(PythonFailure):
                a.start(request, manual_skill=ref)
            assert len(calls) == count
            continue
        first = a.start(request, manual_skill=ref)
        assert a._read(first["id"])["messages"][-1]["content"] == text
        assert a.start(request, manual_skill=ref)["id"] == first["id"]
        with pytest.raises(PythonFailure):
            a.start(dict(request, prompt=text+"!"), manual_skill=ref)
        assert len(calls) == count+1


def test_pending_skill_is_a_snapshot():
    from .test_chat_ui2 import js
    js(r"""
    import assert from 'node:assert/strict';
    const {action,input,library}=await import(ROOT_URI+'/skills.js');
    const field={id:'skill-prompt-one',value:'\n\n  X',closest:()=>null};
    globalThis.document={getElementById:id=>id===field.id?field:null,querySelector:()=>null};
    const row={id:'one',state:'reviewed',family:'test',version:1,fingerprint:'f',fields:{name:'one',description:'text'},
     bindings:['A','B'].map(agent=>({agent,revision:1,mode:'manual'}))};
    const agent=id=>({id,state:'approved',definition:{tools:[]}});
    let finish;
    const sent=[];
    const screen={current:agent('A'),skills:{enabled:true,items:[row]},skillDrafts:new Map(),
      h:{owner:()=>1,owns:()=>true,open(){}},command:fn=>fn(),client:{isSessionLoss:()=>false,
       call:(path,{body})=>{sent.push(body);return new Promise((ok,fail)=>finish={ok,fail});}}};
    const send=()=>action(screen,'run','one');
    const first=send();
    await send();assert.equal(sent.length,1);
    field.value='other';input(screen,field);
    field.value='\n\n  X';input(screen,field);
    finish.fail(new Error('lost'));await first;
    const retry=send();assert.equal(sent[0],sent[1]);assert(Object.isFrozen(sent[1].selection));
    field.value='keep this';input(screen,field);
    finish.ok({id:'one'});await retry;
    assert(library(screen,screen.current).includes('keep this'));
    assert(!library(screen,agent('B')).includes('keep this'));
    const last=send();assert.notEqual(sent[2].operation_id,sent[1].operation_id);
    finish.fail(new Error('lost'));await last;
    row.bindings[0].revision++;await send();assert.equal(sent.length,3);
    """)


def test_agent_library_language_and_labels():
    from .test_chat_ui2 import js
    js("""
    import assert from 'node:assert/strict';
    const {AgentScreen}=await import(ROOT_URI+'/agents.js');
    const {t}=await import(ROOT_URI+'/studio-messages.js');
    const screen={items:[{name:'Name',state:'approved',definition:{model_profile:'Model'}}],modelInfo:()=>null};
    for(const lang of ['ru','en']){
        globalThis.document={documentElement:{lang}};
        const html=AgentScreen.prototype.table.call(screen);
        assert(html.includes(lang==='ru'?'Одобрено':'Approved'));
        assert(html.includes(lang==='ru'?'Статус':'Status'));
        assert(html.includes('>Name</a>')&&html.includes('>Model</td>'));
        assert.equal(t('studio.publishHub'),lang==='ru'?'Опубликовать в Hub':'Publish to Hub');
        assert.equal(t('studio.createScenario'),lang==='ru'?'Создать сценарий Studio':'Create Studio scenario');
    }
    """)


def test_receipt_cannot_move_backwards_or_erase_newer_text():
    from .test_chat_ui2 import js
    js(r"""
    import assert from 'node:assert/strict';
    const {applyCatalog}=await import(ROOT_URI+'/skills.js');
    const body={operation_id:'one',agent_id:'A',selection:{id:'card',fingerprint:'v1',revision:2}};
    const pending={body,expected:6};
    const draft={text:'  second revision\n',pending};
    const screen={skillDrafts:new Map([['key',draft]]),client:{session:{generation:'one'}}};
    const read=(state,fields={})=>applyCatalog(screen,{enabled:true,items:[],intents:state?[{...body,generation:7,state,...fields}]:[]});
    read(null);
    assert.equal(draft.pending,pending);
    read('seen',{agent_id:'B'});
    assert.equal(draft.pending,pending);
    read('accepted');
    read('seen');
    assert.equal(draft.pending,null);
    assert.equal(draft.text,'  second revision\n');
    read('prepared');
    assert.equal(screen.skills.intents[0].state,'seen');
    read('prepared',{operation_id:'two',generation:8});
    read('seen');
    assert.equal(screen.skills.intents[0].operation_id,'two');
    """)
