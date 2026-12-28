"""Exercise the durable histories on both sides with lost responses."""
from threading import Event, Lock
from types import SimpleNamespace
from uuid import uuid4

import pytest

from .test_local_python import python_service
from spl.fleet import FleetError, fingerprint
from spl.fleet.inference import PROFILE
from spl.personal import fleet_inference
from spl.personal.fleet_chat import FleetChat, local
from spl.personal.local_python.service import PythonFailure


def peer(name):
    return dict(installation_id=name,connection_epoch="1",machine_id="mac-"+name,connection_id="c-"+name)


class Channel:
    authority = "https://example.invalid"
    def __init__(self, s):
        self.service = s
        self.pool = dict(authority=fingerprint(self.authority),pool_id="p",pool_revision=1,
            grant_id=None,grant_revision=0,owner="owner",target=peer("b"),expires_at="2099-01-01T00:00:00Z",
            models=[dict(profile="xyz",revision="v1",runtime="resident",file_digest="a"*64)],
            limits=dict(input_tokens=512,output_tokens=16,active_ms=5000))
        self.key = dict(run_id="run",attempt="attempt")
        self.reply = dict(self.key,parts=0,state="reserved",revision=1,stop=False,terminal=None,acknowledged=False)
        self.verbs = []
        self.wrong = False
        self.offline = False

    def inference(self, token, verb, data):
        assert token=="test"
        self.verbs.append(verb)
        if self.offline:
            raise FleetError("fleet_transport_unknown")
        if verb=="binding":
            return dict(authority=fingerprint(self.authority),peer=peer(self.service.store.installation_id),owner="owner")
        if verb=="catalog":
            return dict(items=[self.pool])
        if verb=="submit":
            raise FleetError("fleet_transport_unknown")
        if verb in ("lookup","status"):
            return self.reply
        if verb=="read":
            return dict(attempt="attempt",seq=2 if self.wrong else 1,text="result")
        if verb=="ack":
            self.reply.update(acknowledged=True,revision=3)
            raise FleetError("fleet_transport_unknown")
        if verb=="accept":
            return dict(self.key,text="request",binding=fingerprint(self.request))
        if verb in ("go","start"):
            return dict(self.key,state="go" if verb=="go" else "running")
        if verb=="fragment":
            self.reply["parts"]=1
            self.offline=True
            raise FleetError("fleet_transport_unknown")
        if verb=="terminal":
            return dict(self.key,terminal=data)
        raise AssertionError(verb)


def draft(s):
    transport = Channel(s)
    chat = FleetChat(s,transport,"test")
    selected, = chat.models()
    values = dict(operation_id=str(uuid4()),selection=selected["selection"],text="request")
    result = chat.prepare(values)
    assert chat.prepare(values)==result
    saved = s.chats.get(result["id"])
    assert saved["model_name"]=="xyz" and saved["fleet"]["state"]=="draft"
    return chat,transport,values,result["id"],dict(confirmation=saved["fleet"]["confirmation"])


def test_user_intent_and_lost_ack(python_service):
    s = python_service.service
    chat,t,values,entity,confirmation = draft(s)
    with pytest.raises(FleetError):
        chat.prepare(dict(values,text="changed"))
    with pytest.raises(PythonFailure):
        chat.command(entity,"submit",dict(confirmation="no"))
    t.pool["pool_revision"]=2
    with pytest.raises(PythonFailure):
        chat.command(entity,"submit",confirmation)
    t.pool["pool_revision"]=1
    assert "submit" not in t.verbs
    with pytest.raises(FleetError):
        chat.command(entity,"submit",confirmation)
    assert s.chats.get(entity)["fleet"]["state"]=="outcome_unknown"
    with pytest.raises(PythonFailure):
        s.chats.delete(entity,dict(confirm=True))
    chat = FleetChat(s,t,"test")
    chat.command(entity,"submit",confirmation)
    assert t.verbs.count("submit")==1
    t.reply.update(parts=1,revision=2,state="ended",terminal=dict(attempt="attempt",outcome="succeeded",
        usage=dict(tokens=8,canonical_ms=1,actions=1,tasks=1),parts=1))
    t.wrong=True
    with pytest.raises(PythonFailure):
        chat.command(entity,"refresh",{})
    assert s.chats.get(entity)["messages"][-1]["content"]==""
    t.wrong=False
    with pytest.raises(FleetError):
        chat.command(entity,"refresh",{})
    assert s.chats.get(entity)["messages"][-1]["content"]=="result"
    chat.command(entity,"refresh",{})
    assert t.verbs.count("ack")==1 and t.verbs.count("submit")==1
    with pytest.raises(PythonFailure):
        local(s,"refresh",{},entity)
    assert s.chats.get(entity)["messages"][-1]["state"]=="succeeded"
    assert not s.local_ai.generations and not s.agents.history()


def test_disconnected_at_delivery_keeps_measured_usage(python_service,monkeypatch):
    s=python_service.service
    t=Channel(s)
    receiver=fleet_inference.Receiver(s,t,"test")
    receiver.pool=t.pool
    model=t.pool["models"][0]
    req={k:v for k,v in t.pool.items() if k not in ("owner","models","expires_at")}
    t.request=dict(req,profile=PROFILE,model=model,operation_id="step",consent="single_user_message")
    offer=dict(t.key,request=t.request)
    physical=[]
    def chat(data, **kwargs):
        assert not data["cache"] and not data["tools"]
        kwargs["guard"]()
        result=dict(id="local",request_end_confirmed=True,state="succeeded",usage_confirmed=True,
                    input_tokens=6,output_tokens=2)
        kwargs["on_accepted"](result)
        physical.append(1)
        kwargs["_fleet_output"]("answer")
        return result
    runtime=SimpleNamespace(chat=chat,stopping=Event(),generations={},slots=[],request_lock=Lock(),
                            loaded=dict(context_tokens=4096))
    monkeypatch.setattr(s.local_ai,"runtime_for",lambda p:runtime)
    monkeypatch.setattr(fleet_inference,"pin",lambda r,p:model)
    monkeypatch.setattr("spl.personal.local_ai.count_prompt",lambda r,t:6)
    with pytest.raises(FleetError):
        receiver.once(offer)
    t.offline=False
    recovered=fleet_inference.Receiver(s,t,"test")
    receipt=recovered.reconcile(t.key)["terminal"]
    assert receipt["usage"]["tokens"]==8 and receipt["parts"]==1 and receipt["outcome"]=="failed"
    assert recovered.reconcile(t.key)["terminal"]==receipt
    assert receiver.once(offer)["terminal"]==receipt
    assert physical==[1] and t.verbs.count("go")==t.verbs.count("fragment")==1


def test_no_implicit_disclosure_or_execution(python_service):
    s=python_service.service
    chat,t,values,entity,confirmation=draft(s)
    s.fleet_chat=chat
    t.verbs.clear()
    for name,value in (("history",[{"role":"user","content":"private"}]),("attachment","id"),
                       ("instructions","rules"),("skill","id"),("schema",{}),("tools",[]),
                       ("tool_call",{"id":"one"}),("alias","name"),("proof","private"),
                       ("result","data"),("delegates",[]),("agent_id","id"),("studio_step",True),
                       ("task_mode",True),("recipient","wrong"),("provider_id","wrong")):
        with pytest.raises(PythonFailure):
            local(s,"prepare",dict(values,**{name:value}))
    assert t.verbs==[]
    for value in (dict(text="next"),dict(attachments=["file"]),dict(regenerate=True),dict(retry=True)):
        with pytest.raises(PythonFailure):
            s.chats.send(entity,value)
    for patch in (dict(agent_id="wrong"),dict(allow_remote_tools=True,confirm_remote_tools=True)):
        with pytest.raises(PythonFailure):
            s.chats.update(entity,patch)
    with pytest.raises(PythonFailure):
        s.chats.attachment_task(entity,dict(task="asr.transcribe",media_ref="a",operation_id="op"))
    for studio,task in ((True,False),(False,True),(False,False)):
        with pytest.raises(PythonFailure):
            s.chats.create(dict(backend="fleet",model="xyz",task_mode=task),studio_step=studio)
    for verb in ("cancel","refresh"):
        with pytest.raises(PythonFailure):
            chat.command(entity,verb,{})
    assert not s.local_ai.generations and not s.agents.history()
    assert set(t.verbs) <= {"binding"}
    s.chats.delete(entity,dict(confirm=True))
    with pytest.raises(PythonFailure):
        chat.command(entity,"submit",confirmation)
    assert "submit" not in t.verbs


def test_move_requires_new_consent(python_service,monkeypatch,tmp_path):
    from .test_skills import bind, RAW
    from .test_agents import approve,publish
    from .test_function_info import request
    from .test_local_python import source
    from spl.personal import skills, function_info
    from spl.personal.deployment15 import archive_offline_restore
    monkeypatch.setenv("SPL_MANUAL_SKILLS","1")
    monkeypatch.setenv("SPL_FUNCTION_INFO","1")
    p=python_service
    s=p.service
    agent=approve(s,publish(s))
    folder=tmp_path.resolve()/"sample"
    folder.mkdir()
    (folder/"SKILL.md").write_bytes(RAW)
    row,ref=bind(s.agents,agent,folder)
    from spl.personal.validation import new_id
    f=p.save(source())
    f=p.approve(f["id"],dict(operation_id=new_id(),source_digest=f["source_digest"]))
    values=request(p,f)
    values["body"]["summary"]="Local card"
    function_info.change(p,f["id"],values)
    assert function_info.active_cards(s)
    chat,t,_,entity,confirmation=draft(s)
    with s.store.transaction() as db:
        archive_offline_restore(db,{})
        archive_offline_restore(db,{})
    assert not function_info.active_cards(s)
    assert function_info.read(p,f["id"])["card"]["summary"]=="Local card"
    assert not skills.candidates(s.agents,agent["id"])
    assert skills.inspect(s.agents,row["id"])["state"]=="proposed"
    with pytest.raises(PythonFailure):
        chat.command(entity,"submit",confirmation)
    assert "submit" not in t.verbs and s.chats.get(entity)["messages"][0]["content"]=="request"


def test_removed_intent_and_preflight(python_service):
    s = python_service.service
    chat, t, values, entity, confirmation = draft(s)
    t.pool["pool_revision"] += 1
    with pytest.raises(PythonFailure):
        chat.command(entity, "submit", confirmation)
    row = s.chats.get(entity)
    assert row["fleet"]["blocked"] == "pool_changed"
    assert row["messages"][0]["content"] == "request" and "submit" not in t.verbs
    t.pool["pool_revision"] -= 1
    s.chats.delete(entity, dict(confirm=True))
    with pytest.raises(PythonFailure):
        chat.prepare(values)


def test_no_refusal_inferred_from_lookup(python_service, monkeypatch):
    s = python_service.service
    chat, t, values, entity, confirmation = draft(s)
    original = t.inference

    def send(token, verb, data):
        if verb == "lookup":
            raise FleetError("not_found", 404)
        return original(token, verb, data)

    monkeypatch.setattr(t, "inference", send)
    for _ in range(2):
        with pytest.raises(FleetError):
            chat.command(entity, "submit", confirmation)
    assert s.chats.get(entity)["fleet"]["state"] == "outcome_unknown"
    assert t.verbs.count("submit") == 1
    with pytest.raises(PythonFailure):
        s.chats.delete(entity, dict(confirm=True))


@pytest.mark.parametrize("accepted", [True, False])
def test_rejection_proof_never_inferred_from_a_crash(python_service, monkeypatch, accepted):
    from concurrent.futures import ThreadPoolExecutor
    s = python_service.service
    t = Channel(s)
    receiver = fleet_inference.Receiver(s, t, "test")
    receiver.pool = t.pool
    model = t.pool["models"][0]
    req = {k:v for k,v in t.pool.items() if k not in ("owner","models","expires_at")}
    t.request = dict(req, profile=PROFILE, model=model, operation_id="step", consent="single_user_message")
    offer = dict(t.key, request=t.request)
    calls = []
    sent = []
    original = t.inference

    def send(token, verb, data):
        if verb == "start":
            t.reply["state"] = "running"
            return dict(original(token, verb, data), admission_ticket="ticket")
        if verb == "queue_refused":
            sent.append(data)
            if len(sent) == 1:
                raise FleetError("fleet_transport_unknown", 503)
            return dict(t.key, state="ended")
        return original(token, verb, data)

    def chat(data, **kwargs):
        calls.append(data["session_id"])
        if accepted:
            kwargs["on_accepted"](dict(id="local"))
        raise PythonFailure("queue_full", 429, "full")

    before = receiver._save
    def save(key, phase, *args, **kwargs):
        if phase == "running":
            raise PythonFailure("queue_full", 429, "failed during callback")
        before(key, phase, *args, **kwargs)

    runtime = SimpleNamespace(chat=chat, stopping=Event(), generations={}, slots=[],
                              request_lock=Lock(), loaded=dict(context_tokens=4096))
    monkeypatch.setattr(s.local_ai, "runtime_for", lambda p:runtime)
    monkeypatch.setattr(fleet_inference, "pin", lambda r,p:model)
    monkeypatch.setattr("spl.personal.local_ai.count_prompt", lambda r,t:6)
    monkeypatch.setattr(t, "inference", send)
    monkeypatch.setattr(receiver, "_save", save)
    with pytest.raises(PythonFailure if accepted else FleetError):
        receiver.once(offer)
    with ThreadPoolExecutor(2) as pool:
        states = list(pool.map(lambda _:fleet_inference.Receiver(s, t, "test").reconcile(t.key)["state"], range(2)))
    assert states == (["running"] if accepted else ["ended"])*2
    assert sent == ([] if accepted else [dict(t.key, ticket="ticket", reason="queue_full")]*3)
    receiver.once(offer)
    assert len(calls) == t.verbs.count("start") == 1


def test_binding_loss_and_mismatched_refusal(python_service, monkeypatch):
    s = python_service.service
    chat, t, _, entity, confirmation = draft(s)
    t.offline = True
    with pytest.raises(FleetError):
        chat.command(entity, "submit", confirmation)
    assert s.chats.get(entity)["fleet"]["blocked"] == "unverified"
    assert "submit" not in t.verbs
    t.offline = False
    real = t.inference
    def response(token, verb, data):
        if verb == "submit":
            return dict(refused="busy", refusal_for="unrelated")
        result = real(token, verb, data)
        if verb == "catalog":
            result["confirm_refusal"] = True
        return result
    monkeypatch.setattr(t, "inference", response)
    with pytest.raises(PythonFailure):
        chat.command(entity, "submit", confirmation)
    assert s.chats.get(entity)["fleet"]["state"] == "outcome_unknown"
    with pytest.raises(PythonFailure):
        s.chats.delete(entity, dict(confirm=True))


def test_model_refresh_preserves_only_exact_recipient():
    from .test_chat_ui2 import js
    js("""
    import assert from 'node:assert/strict';
    const {input,action}=await import(ROOT_URI+'/fleet-chat.js');
    let focused='';
    globalThis.document={getElementById:id=>({focus(){focused=id;}})};
    const {chatPlacement}=await import(ROOT_URI+'/ui-copy.js');
    const h={owner:()=>1,owns:()=>true,render(){}};
    const a={selection:'a'},b={selection:'b'};
    let items=[a,b];
    const screen={h,client:{call:async()=>items}};
    await action(screen,'models');
    input(screen,{id:'fleet-model',value:'b'});
    input(screen,{id:'fleet-text',value:'  hello  '});
    const key=screen.fleetDraft.operation_id;
    items=[b,a];await action(screen,'models');
    assert.equal(screen.fleetDraft.selection,'b');assert.equal(screen.fleetDraft.operation_id,key);
    items=[a];await action(screen,'models');
    assert.equal(screen.fleetDraft.selection,'');assert.equal(screen.fleetDraft.text,'  hello  ');
    assert.notEqual(screen.fleetDraft.operation_id,key);
    assert.equal(focused,'fleet-model');
    assert.equal(chatPlacement('fleet'),'Fleet');
    assert.notEqual(chatPlacement('future'),chatPlacement('local'));
    """)


def test_unavailable_success_is_not_acknowledged(python_service):
    s = python_service.service
    chat, t, _, entity, confirmation = draft(s)
    with pytest.raises(FleetError):
        chat.command(entity, "submit", confirmation)
    t.reply.update(parts=1, revision=2, state="ended", delivery="unavailable",
                   terminal=dict(attempt="attempt", outcome="succeeded", parts=1,
                                 usage=dict(tokens=8, canonical_ms=1, actions=1, tasks=1)))
    saved = chat.command(entity, "refresh", {})
    assert saved["fleet"]["terminal"]["outcome"] == "succeeded"
    assert saved["fleet"]["delivery"] == "unavailable"
    assert "read" not in t.verbs and "ack" not in t.verbs
    assert not saved["messages"][-1]["content"]
    assert chat.command(entity, "refresh", {})["updated_at"] == saved["updated_at"]


@pytest.mark.parametrize("reason",["busy","pool_changed","quota_exceeded"])
def test_lookup_after_lost_refusal(python_service,reason):
    s=python_service.service
    chat,t,_,entity,confirmation=draft(s)
    real=t.inference
    pending=[]
    def wire(token,verb,data):
        if verb=="catalog":
            return dict(real(token,verb,data),confirm_refusal=True,decisions=2)
        if verb=="submit":
            pending.append(data)
            raise FleetError("fleet_transport_unknown",503)
        if verb=="lookup":
            assert data["refusal_for"]==pending[0]["refusal_for"]
            return dict(refusal_for=data["refusal_for"],refused=reason)
        return real(token,verb,data)
    t.inference=wire
    with pytest.raises(FleetError):chat.command(entity,"submit",confirmation)
    fresh=FleetChat(s,t,"test")
    assert fresh.command(entity,"refresh",{})["fleet"]["state"]=="refused"
    assert len(pending)==1
    assert s.chats.delete(entity,dict(confirm=True))["deleted"]


def test_exact_wire_text_and_limits():
    from spl.fleet import inference as dto, wire
    for text in ["X"*size+tail for size in (8191,8192,8193,16384) for tail in
                 ("\r\n", "    ", "\t", "👩‍💻", "Ж", "\x01"*8100, '"\\')]+[
                 " "*8192+"X", "X"+"\n"*16384+"Y", "\x01"*dto.MAX_TOTAL]:
        pieces=list(fleet_inference.parts(text))
        assert 0<len(pieces)<=dto.MAX_PARTS
        for seq,part in enumerate(pieces,1):
            value=dto.fragment(dict(attempt="B"*128,seq=seq,text=part))
            assert len(wire(dict(value,run_id="A"*128)))<=32768
        assert "".join(pieces).encode()==text.encode()
    for bad in ("", "\0", "\ud800", None, "X"*8193):
        with pytest.raises(FleetError):dto.fragment(dict(attempt="B",seq=1,text=bad))
    for bad in ("", "\n ", "\0", "\ud800", "X"*(dto.MAX_TOTAL+1)):
        with pytest.raises(FleetError):list(fleet_inference.parts(bad))


@pytest.mark.parametrize("lost",["read","ack"])
def test_delete_waits_for_delivery(python_service,lost):
    s=python_service.service
    chat,t,_,entity,confirmation=draft(s)
    with pytest.raises(FleetError):chat.command(entity,"submit",confirmation)
    t.reply.update(parts=1,revision=2,state="ended",terminal=dict(attempt="attempt",outcome="succeeded",
        usage=dict(tokens=8,canonical_ms=1,actions=1,tasks=1),parts=1))
    real=t.inference
    def wire(token,verb,body):
        if verb==lost:raise FleetError("fleet_transport_unknown",503)
        return real(token,verb,body)
    t.inference=wire
    with pytest.raises(FleetError):chat.command(entity,"refresh",{})
    opts=s.chats.get(entity)["fleet_actions"]
    assert not opts["delete"] and opts["discard"]==(lost=="read")
    with pytest.raises(PythonFailure):s.chats.delete(entity,dict(confirm=True))
    t.inference=real
    with pytest.raises(FleetError):chat.command(entity,"refresh",{})
    assert not s.chats.get(entity)["fleet_actions"]["delete"]
    FleetChat(s,t,"test").command(entity,"refresh",{})
    assert t.verbs.count("read")==1 and t.verbs.count("ack")==1
    assert s.chats.get(entity)["fleet_actions"]["delete"]
    assert s.chats.delete(entity,dict(confirm=True))["deleted"]


def test_explicit_guest_closure_never_posts_text(python_service):
    from spl.fleet.inference import RECOVERY_PROFILE
    s=python_service.service
    t=Channel(s)
    t.pool.update(grant_id="grant",grant_revision=2)
    original=t.inference
    def route(token,verb,data):
        if verb=="catalog":
            return dict(original(token,verb,data),decisions=2,confirm_refusal=True)
        if verb=="lookup":
            raise FleetError("not_found",404)
        if verb=="capabilities":
            return dict(profile=RECOVERY_PROFILE,close_missing=True)
        if verb=="close_missing":
            assert "text" not in data and data["forbid"] is True
            return dict(refused="pool_changed",refusal_for=data["refusal_for"])
        return original(token,verb,data)
    t.inference=route
    chat=FleetChat(s,t,"test")
    item,=chat.models()
    entity=chat.prepare(dict(operation_id=str(uuid4()),selection=item["selection"],text="private"))["id"]
    confirmation=dict(confirmation=s.chats.get(entity)["fleet"]["confirmation"])
    with pytest.raises(FleetError):chat.command(entity,"submit",confirmation)
    chat.command(entity,"refresh",{})
    assert not s.chats.get(entity)["fleet_actions"]["delete"]
    with pytest.raises(PythonFailure):chat.command(entity,"close_missing",dict(confirmation,forbid=False))
    chat.command(entity,"close_missing",dict(confirmation,forbid=True))
    assert s.chats.get(entity)["fleet_actions"]["delete"] and t.verbs.count("submit")==1


@pytest.mark.parametrize("deny",[True,False])
def test_dispatch_decision_is_exclusive_across_receivers(python_service,deny):
    from concurrent.futures import ThreadPoolExecutor
    s=python_service.service
    t=Channel(s)
    one,two=(fleet_inference.Receiver(s,t,"test") for _ in range(2))
    with s.store.transaction() as db:
        db.execute("""INSERT INTO inference_steps(authority,side,step,binding,attempt,phase)
                    VALUES(?,'target','run','proof','attempt','committed')""",(one.authority,))
    refusal=dict(t.key,reason="guard_closed",revision=4,nonce="1"*64,ticket="2"*64)
    assert two.reconcile(t.key)==t.reply
    one._dispatch_decision(t.key,"proof",refusal if deny else None)
    with pytest.raises(FleetError):
        two._dispatch_decision(t.key,"proof",None if deny else refusal)
    original=t.inference
    sent=[]
    def wire(token,verb,data):
        if verb=="guard_refused":
            sent.append(data)
            if len(sent)==1:raise FleetError("fleet_transport_unknown")
            return dict(t.key,state="ended")
        return original(token,verb,data)
    t.inference=wire
    if deny:
        with pytest.raises(FleetError):one.reconcile(t.key)
    with ThreadPoolExecutor(2) as pool:
        replies=list(pool.map(lambda r:r.reconcile(t.key),(one,two)))
    assert replies[0]==replies[1]
    assert sent==([refusal]*3 if deny else [])
    assert "start" not in t.verbs


@pytest.mark.parametrize("empty",[True,False])
def test_complete_message_survives_server_stop_without_false_ack(python_service,empty):
    s=python_service.service
    chat,t,_,entity,confirmation=draft(s)
    with pytest.raises(FleetError):chat.command(entity,"submit",confirmation)
    text="\n\t" if empty else "\n\n  Before revoke\r\n"
    t.reply.update(parts=1,revision=2,state="ended",terminal=dict(attempt="attempt",outcome="succeeded",
        usage=dict(tokens=8,canonical_ms=1,actions=1,tasks=1),parts=1))
    real=t.inference
    sends=[]
    def wire(token,verb,body):
        sends.append(verb)
        if verb=="read":return dict(attempt="attempt",seq=1,text=text)
        if verb=="discard":
            t.reply.update(stop=True,revision=3,delivery="unavailable")
            raise FleetError("fleet_transport_unknown")
        if verb=="ack" and not t.reply.get("stop"):
            raise FleetError("fleet_transport_unknown")
        return real(token,verb,body)
    t.inference=wire
    if empty:
        call=chat.command(entity,"refresh",{})["fleet"]
        assert call["delivery"]=="invalid" and s.chats.get(entity)["fleet_actions"]["discard"]
        with pytest.raises(PythonFailure):
            chat.command(entity,"discard",dict(confirmation,seq=0,attempt="attempt"))
        with pytest.raises(FleetError):
            chat.command(entity,"discard",dict(confirmation,seq=1,attempt="attempt"))
    else:
        with pytest.raises(FleetError):chat.command(entity,"refresh",{})
        t.reply.update(stop=True,delivery="unavailable")
        with pytest.raises(FleetError):chat.command(entity,"refresh",{})
    saved=FleetChat(s,t,"test").command(entity,"refresh",{})
    assert saved["messages"][-1]["state"]==("incomplete" if empty else "succeeded")
    assert saved["messages"][-1]["content"]==text
    assert sends.count("read")==1 and t.reply["acknowledged"]== (not empty)
    assert sends.count("ack")== (0 if empty else 2)
    assert s.chats.get(entity)["fleet_actions"]["delete"]
    assert saved["fleet"]["terminal"]["usage"]["tokens"]==8


def test_confirmed_guest_refusal_shows_reselection_without_another_request():
    from .test_chat_ui2 import js
    js("""
    import assert from 'node:assert/strict';
    const {turn}=await import(ROOT_URI+'/fleet-chat.js');
    const recipient={owner:'owner',target:{machine_id:'b',installation_id:'bbbb'},
        server:'local',model:{profile:'demo',revision:'1'},limits:{input_tokens:1,output_tokens:1},
        expires_at:'2026-01-01T00:00:00Z'};
    const view=turn({fleet:{state:'refused',refusal:'pool_changed',recipient},
      messages:[{content:'<test>'},{content:''}],fleet_actions:{choose:true,delete:true}});
    assert(view.includes('fleet-choose') && view.includes('data-chat="delete"'));
    assert(!view.includes('fleet-submit') && !view.includes('fleet-cancel'));
    assert(view.includes('&lt;test&gt;') && view.match(/<pre /g).length===1);
    """)


@pytest.mark.parametrize("discarded", [False, True])
def test_previously_invalid_delivery(python_service,discarded):
    service=python_service.service
    chat,t,_,entity,confirmation=draft(service)
    with pytest.raises(FleetError):
        chat.command(entity,"submit",confirmation)
    t.reply.update(parts=1,revision=2,state="ended",terminal=dict(attempt="attempt",outcome="succeeded",
        usage=dict(tokens=8,canonical_ms=1,actions=1,tasks=1),parts=1))
    real=t.inference
    sends=[]
    def wire(token,verb,body):
        sends.append(verb)
        if verb=="read":return dict(attempt="attempt",seq=1,text="\n")
        if verb=="discard":
            t.reply.update(stop=True,revision=3,delivery="unavailable")
            return t.reply
        return real(token,verb,body)
    t.inference=wire
    saved=chat.command(entity,"refresh",{})
    if discarded:
        saved=chat.command(entity,"discard",dict(confirmation,seq=1,attempt="attempt"))
    # Emulate a v1 receiver with all parts and an old significance decision.
    saved["messages"][1]["content"]=" ^\n"
    assert saved["fleet"]["delivery"]=="invalid"
    chat._update(saved)
    assert not service.chats.get(entity)["fleet_actions"]["discard"]
    if not discarded:
        # This transport commits ACK then drops its response.
        with pytest.raises(FleetError,match="fleet_transport_unknown"):
            chat.command(entity,"refresh",{})
        assert t.reply["acknowledged"] and not service.chats.get(entity)["fleet_actions"]["delete"]
    for _ in range(2):
        current=FleetChat(service,t,"test").command(entity,"refresh",{})
        assert current["messages"][1]["content"]==" ^\n"
        assert current["fleet"]["delivery"]==("invalid" if discarded else "received")
    assert sends.count("ack")==int(not discarded)
    assert sends.count("read")==1 and service.chats.get(entity)["fleet_actions"]["delete"]
