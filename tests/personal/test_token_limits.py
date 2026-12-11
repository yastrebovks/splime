"""Limit routing, native counts and durable holds, independent of model quality."""

from copy import deepcopy
from types import SimpleNamespace
from threading import RLock
import pytest
from .test_local_python import python_service as python_service
from .test_agents import publish, approve
from .test_stage2_b3_broker import model_task as model_task, registered, fake_native
from .test_chat_ui2 import js
from spl.personal.agents import DEFAULTS, StopAgent
from spl.personal.validation import new_id
from spl.personal.token_limits import accounting, capacity
from spl.personal.local_ai import count_prompt
from spl.personal.local_python.service import PythonFailure


def run(p, **changes):
    s = p.service
    a = approve(s, publish(s, **changes))
    r = s.agents._new_run(s.agents._pin(a), "Perform this bounded request.", caller={"kind": "owner"})
    r["state"] = "running"
    s.agents._save(r)
    return s, r


def runtime(monkeypatch, s, *, input_tokens=100, context=4096, answer=None):
    calls = []
    generation = {
        "id": new_id(),
        "state": "succeeded",
        "request_end_confirmed": True,
        "native_dispatch_started": True,
        "usage_confirmed": True,
        "input_tokens": input_tokens,
        "output_tokens": 20,
        "tool_calls": [],
        "text": "Saved answer.",
        "error": None,
        **(answer or {}),
    }

    def chat(value, **kw):
        calls.append(deepcopy(value))
        kw["on_accepted"](generation)
        return deepcopy(generation)

    ai = SimpleNamespace(
        request_lock=RLock(),
        loaded={"context_tokens": context},
        load=lambda *a, **k: None,
        _queue_reason=lambda _: "Waiting",
        chat=chat,
        generation=lambda _: deepcopy(generation),
        cancel=lambda _: None,
    )
    monkeypatch.setattr(s.local_ai, "runtime_for", lambda _: ai)
    monkeypatch.setattr("spl.personal.agents.count_prompt", lambda *a: input_tokens + 4)
    return ai, generation, calls


@pytest.mark.parametrize(
    "remaining,context,next_input,kind", [(50, 4096, 100, "agent_budget"), (30000, 512, 600, "context_limit")]
)
def test_agent_reports_binding_limit_without_dispatch(
    python_service, monkeypatch, remaining, context, next_input, kind
):
    s, r = run(python_service)
    r["usage"]["tokens"] = r["budgets"]["tokens"] - remaining
    s.agents._save(r)
    ai, g, calls = runtime(monkeypatch, s, input_tokens=next_input, context=context)
    s.agents._loop(r["id"])
    saved = s.agents.status(r["id"])
    assert saved["limit_reason"]["kind"] == kind and not calls
    assert saved["state"] == ("budget_tokens" if kind == "agent_budget" else "failed")
    assert saved["trace"][-1]["limit_reason"] == saved["limit_reason"]
    assert s.agents._read(r["id"])["messages"] == r["messages"] and saved["end_confirmed"]


def test_length_limit_never_executes_an_incomplete_tool_proposal(python_service, monkeypatch):
    s, r = run(python_service, max_output_tokens=48)
    ai, g, calls = runtime(
        monkeypatch, s, answer={"finish_reason": "length", "tool_calls": [{"name": "not_executed", "arguments": {}}]}
    )
    monkeypatch.setattr(s.agents, "_tools", lambda _: pytest.fail("Truncated proposal reached tools"))
    s.agents._loop(r["id"])
    saved = s.agents.status(r["id"])
    assert saved["state"] == "failed" and saved["limit_reason"]["kind"] == "response_limit"
    assert len(calls) == 1 and calls[0]["max_tokens"] == 48 and saved["usage"]["tool_calls"] == 0
    assert saved["token_accounting"]["input_tokens"] == 100 and saved["token_accounting"]["output_tokens"] == 20


def test_budget_clipped_output_explains_budget_instead_of_response_setting(python_service, monkeypatch):
    s, r = run(python_service, budgets={**DEFAULTS, "tokens": 150}, max_output_tokens=1024)
    runtime(monkeypatch, s, answer={"finish_reason": "length", "output_tokens": 46})
    s.agents._loop(r["id"])
    saved = s.agents.status(r["id"])
    assert saved["limit_reason"]["kind"] == "agent_budget"
    assert saved["token_accounting"]["committed_tokens"] == 146


def test_multimodal_counter_uses_native_full_template_and_rejects_missing_count():
    seen = []

    class AI:
        def _json(self, method, path, value):
            seen.append((path, value))
            return {"input_tokens": 385}

    payload = {
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Describe"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
                ],
            }
        ],
        "tools": [{"type": "function", "function": {"name": "safe"}}],
        "thinking": "on",
        "schema": {"type": "object"},
    }
    assert count_prompt(AI(), payload) == 389
    path, body = seen[0]
    assert path == "/v1/chat/completions/input_tokens"
    assert body["messages"] == payload["messages"] and body["tools"] == payload["tools"]
    assert body["chat_template_kwargs"]["enable_thinking"] and body["response_format"]["type"] == "json_schema"

    class Missing:
        def _json(self, *a):
            return {"input_tokens": True}

    with pytest.raises(PythonFailure):
        count_prompt(Missing(), payload)


def test_vision_agent_reserves_counted_input_not_whole_context(python_service, monkeypatch):
    s, r = run(python_service, budgets={**DEFAULTS, "tokens": 2048})
    ai, g, calls = runtime(monkeypatch, s, input_tokens=385, context=8192)
    monkeypatch.setattr(s.agents, "_vision_inputs", lambda _: [("scoped-ref", "image/png")])
    monkeypatch.setattr(s.agents, "_prepare_vision_inputs", lambda _, selected: selected)
    monkeypatch.setattr(
        s.agents,
        "_vision_messages",
        lambda *a: [{"role": "user", "content": [{"type": "text", "text": "Scoped picture"}]}],
    )
    s.agents._model(r["id"])
    saved = s.agents.status(r["id"])
    assert len(calls) == 1 and saved["state"] == "succeeded" and saved["usage"]["tokens"] == 405
    assert saved["trace"][0]["token_reservation"] == 389 + 1024
    assert saved["token_accounting"]["active_reserved_tokens"] == 0


@pytest.mark.parametrize("end,known,expected", [(False, True, 1000), (True, False, 1000), (True, True, 120)])
def test_reservation_settles_once_only_after_end(python_service, end, known, expected):
    s, r = run(python_service)
    key = "request"
    s.agents._reserve_model(r["id"], key, 1000, input_bound=100, output_limit=900)
    g = {"request_end_confirmed": end, "usage_confirmed": known, "input_tokens": 100, "output_tokens": 20}
    s.agents._settle_model(r["id"], key, g)
    s.agents._settle_model(r["id"], key, g)
    saved = s.agents.status(r["id"])
    assert saved["usage"]["tokens"] == expected
    a = saved["token_accounting"]
    assert a["active_reserved_tokens"] == (0 if end else 1000)
    assert a["unconfirmed_tokens"] == (1000 if end and not known else 0)
    if end and known:
        assert (a["input_tokens"], a["output_tokens"]) == (100, 20)
    if not end:
        s.agents._settle_model(r["id"], key, {**g, "request_end_confirmed": True})
        assert s.agents.status(r["id"])["usage"]["tokens"] == 120


def test_cancelled_generation_reconciles_exact_end_and_keeps_usage(python_service, monkeypatch):
    s, r = run(python_service)
    s.agents._reserve_model(r["id"], "one", 1000)
    ai, g, calls = runtime(monkeypatch, s, answer={"state": "cancelled", "input_tokens": 100, "output_tokens": 15})
    monkeypatch.setattr(s.local_ai, "generation", lambda _: deepcopy(g))
    monkeypatch.setattr(s.local_ai, "cancel", lambda _: None)
    s.agents._update(r["id"], active={"kind": "model", "id": g["id"], "token_hold": "one"})
    assert s.agents._end_active(r["id"]) and s.agents._end_active(r["id"])
    assert s.agents.status(r["id"])["usage"]["tokens"] == 115


def test_function_request_and_parent_share_one_charge_with_separate_visibility(model_task, monkeypatch):
    p, entity, op, folder = registered(model_task, monkeypatch)
    s, r = run(p)
    task = p._get("tasks", entity)
    task["agent_run_id"] = r["id"]
    p._put("tasks", task)
    ai, g, requests = fake_native(monkeypatch, p, end=True)
    p.model_calls._run(
        entity, op, {"profile_id": "qwen3.5-4b", "prompt": "Return a note.", "max_tokens": 64, "thinking": "off"}
    )
    a = s.agents.status(r["id"])["token_accounting"]
    task = p.task(entity)
    assert a["confirmed_tokens"] == 10 and a["input_tokens"] == 3 and a["output_tokens"] == 7
    assert task["token_accounting"]["confirmed_tokens"] == 10 and len(requests) == 1
    assert s.agents.status(r["id"])["usage"]["tokens"] == task["model_usage"]["tokens"] == 10


@pytest.mark.parametrize("context,function_remaining,kind", [(4096, 2, "function_budget"), (10, 2048, "context_limit")])
def test_function_pre_dispatch_refusal_does_not_subtract_unreserved_tokens(
    model_task, monkeypatch, context, function_remaining, kind
):
    p, entity, op, folder = registered(model_task, monkeypatch)
    ai, g, requests = fake_native(monkeypatch, p, end=True)
    ai.loaded["context_tokens"] = context
    task = p._get("tasks", entity)
    before = 2048 - function_remaining
    task["model_usage"]["tokens"] = before
    p._put("tasks", task)
    p.model_calls._run(
        entity, op, {"profile_id": "qwen3.5-4b", "prompt": "Return a note.", "max_tokens": 64, "thinking": "off"}
    )
    saved = p.task(entity)
    assert not requests and saved["model_usage"]["tokens"] == before
    assert saved["limit_reason"]["kind"] == kind and saved["model_calls"][0]["limit_reason"]["kind"] == kind


def test_capacity_default_supports_several_tool_steps_without_increasing_context():
    remaining = DEFAULTS["tokens"]
    for next_input in (600, 1200, 1800, 2400, 3000, 3600, 4200, 4800):
        maximum, limit = capacity(next_input, 8192, 2048, remaining)
        assert maximum == 2048
        remaining -= next_input + 256
    assert DEFAULTS["tokens"] == 32768 and remaining > 0
    assert DEFAULTS["steps"] == 8 and DEFAULTS["seconds"] == 120 and DEFAULTS["tool_calls"] == 6


def test_limit_presenters_are_shared_escape_text_and_do_not_offer_agent_replay():
    js(r"""const {tokenLimit,tokenUsage,tokenLabel}=await import(ROOT_URI+'/token-limits.js');
const {conversation}=await import(ROOT_URI+'/chat-layout.js'); const {agentLabel}=await import(ROOT_URI+'/agents.js'); const {shortStatus}=await import(ROOT_URI+'/density.js');
for(const kind of ['agent_budget','function_budget','context_limit','response_limit']){
const row={state:'budget_tokens',limit_reason:{kind,message:'kept <script>',context_tokens:8192,next_input_tokens:120,response_tokens:512,requested_output_tokens:512,input_estimated:true}};
if(agentLabel(row.state,row)!==tokenLabel(row)||shortStatus(row.state,agentLabel,row)!==tokenLabel(row))throw Error('Different reason across task views');
const html=tokenLimit(row,{agentId:'saved-version',chat:true});if(html.includes('<script>')||!html.includes('estimated')||html.includes('data-chat="continue"'))throw Error('Unsafe or ambiguous limit panel');
}
const c={id:'chat',agent_id:'agent',agent_name:'Agent',backend:'local',model:'model',context:{},messages:[{id:'m',role:'assistant',content:'kept',state:'length_limit',end_confirmed:true,agent_run_id:'run',trace:[],budgets:{},usage:{}}]};
const screen={providers:[],markdown:x=>x,attachmentCards:()=>'',attachmentPanel:()=>'',attachments:[],message:''};
const html=conversation(c,screen);if(/data-chat="(?:continue|regenerate|edit)"/.test(html))throw Error('Agent continuation could replay effects');
if(!tokenUsage({input_tokens:10,output_tokens:5,confirmed_tokens:15,total_limit:32768,active_reserved_tokens:200,delegate_reserved_tokens:1000,remaining_tokens:31553}).includes('active calls reserved: 200'))throw Error('Holds hidden');""")


@pytest.mark.parametrize(
    "allowance,context,expected", [(1024, 8192, None), (200, 8192, "function_budget"), (30000, 256, "context_limit")]
)
def test_vision_task_counts_images_before_reserving_and_reports_exact_scope(tmp_path, allowance, context, expected):
    from threading import Event
    from spl.personal.task_models import TaskModels

    calls = []
    counts = []
    state = {"usage": {"images": 1}}
    generation = {
        "id": new_id(),
        "state": "succeeded",
        "request_end_confirmed": True,
        "native_dispatch_started": True,
        "usage_confirmed": True,
        "input_tokens": 385,
        "output_tokens": 20,
        "text": "Description",
        "result": None,
    }
    ai = SimpleNamespace(
        request_lock=RLock(),
        loaded={"context_tokens": context},
        load=lambda *a, **k: None,
        _json=lambda method, path, value: counts.append((path, value)) or {"input_tokens": 385},
    )

    def chat(value, **kw):
        calls.append(value)
        kw["on_accepted"](generation)
        return generation

    owner = SimpleNamespace(runtime_for=lambda _: ai, chat=chat, generation=lambda _: generation)
    t = SimpleNamespace(
        owner=owner,
        service=SimpleNamespace(local_python=SimpleNamespace(lock=RLock())),
        generations={},
        cancels={"task": Event()},
        _configuration=lambda _: dict(context_tokens=context, run_on="host", gpu_layers=-1),
        _guard=lambda _: None,
        _read=lambda _: deepcopy(state),
        _update=lambda entity, **changes: state.update(changes),
    )
    t._wait_generation = lambda *args: TaskModels._wait_generation(t, *args)
    path = tmp_path / "image.png"
    path.write_bytes(b"checked-media-placeholder")
    row = {
        "task": "vision.describe",
        "profile_id": "qwen3.5-4b",
        "name": "Vision",
        "placement": "host",
        "options": {"max_tokens": 128},
        "limits": {"max_total_tokens": allowance},
    }
    if expected:
        with pytest.raises(PythonFailure) as error:
            TaskModels._vision(t, "task", row, [{"path": str(path)}], "Describe")
        assert error.value.limit_reason["kind"] == expected and not calls and state["usage"] == {"images": 1}
    else:
        assert TaskModels._vision(t, "task", row, [{"path": str(path)}], "Describe") == {"text": "Description"}
        assert len(calls) == 1 and calls[0]["max_tokens"] == 128
        assert state["usage"] == {
            "images": 1,
            "tokens": 405,
            "input_tokens": 385,
            "output_tokens": 20,
            "usage_confirmed": True,
        }
    assert counts[0][0] == "/v1/chat/completions/input_tokens"
    assert counts[0][1]["messages"][0]["content"][1]["type"] == "image_url"


@pytest.mark.parametrize("end,actual,expected", [(False, 15, 1000), (True, 15, 15), (True, 1200, 1200)])
def test_function_task_shares_one_locked_parent_hold(model_task, monkeypatch, end, actual, expected):
    from spl.personal.model_task_calls import run as task_run

    p, entity, op, folder = registered(model_task, monkeypatch)
    s, r = run(p)
    parent = p._get("tasks", entity)
    parent.update(
        agent_run_id=r["id"],
        task_model_usage={"vision.describe": {"tokens": 1000, "calls": 1}},
        model_usage={"calls": 1, "tokens": 1000},
    )
    p._put("tasks", parent)
    current = {
        "id": new_id(),
        "state": "succeeded" if end else "unknown",
        "end_confirmed": end,
        "result": {"text": "kept"},
        "usage": {"tokens": actual, "input_tokens": actual - 5, "output_tokens": 5, "usage_confirmed": True},
    }
    monkeypatch.setattr(s.task_models, "run", lambda *a, **kw: deepcopy(current))
    monkeypatch.setattr(s.task_models, "status", lambda _: deepcopy(current))
    monkeypatch.setattr("spl.personal.task_data.function_result", lambda service, result, entity: result)
    task_run(
        p.model_calls,
        entity,
        op,
        {"task": "vision.describe", "profile": "qwen3.5-4b"},
        {"max_total_tokens": 1000},
        {"vision.describe": {"tokens": 1000}},
    )
    agent = s.agents.status(r["id"])
    task = p.task(entity)
    assert agent["usage"]["tokens"] == task["model_usage"]["tokens"] == expected
    assert agent["token_accounting"]["active_reserved_tokens"] == (0 if end else 1000)
    assert task["model_calls"][0]["request_end_confirmed"] is end
    assert task["model_calls"][0]["state"] == ("failed" if actual > 1000 else "succeeded" if end else "unknown")


def test_delegate_confirmed_usage_merges_once_and_unknown_carve_is_separate(python_service):
    s, parent = run(python_service)
    pin = parent["pinned"]
    child = s.agents._new_run(pin, "child", caller=parent["caller"], parent=parent)
    child.update(state="running")
    s.agents._save(child)
    s.agents._reserve_model(child["id"], "child-call", 1000)
    s.agents._settle_model(
        child["id"],
        "child-call",
        {"request_end_confirmed": True, "usage_confirmed": True, "input_tokens": 80, "output_tokens": 20},
    )
    s.agents._update(child["id"], state="succeeded", end_confirmed=True, answer="Done")
    parent.update(
        active={"kind": "agent", "id": child["id"], "carved": {"tokens": 1000, "steps": 2, "tool_calls": 1}},
        children=[child["id"]],
        allocation={"tokens": 1000, "steps": 2, "tool_calls": 1},
    )
    s.agents._save(parent)
    assert s.agents.status(parent["id"])["token_accounting"]["delegate_reserved_tokens"] == 1000
    s.agents._delegate_result(parent["id"])
    a = s.agents.status(parent["id"])["token_accounting"]
    assert a["confirmed_tokens"] == 100 and a["input_tokens"] == 80 and a["output_tokens"] == 20
    assert a["delegate_reserved_tokens"] == 0 and a["committed_tokens"] == 100
    assert s.agents._end_active(parent["id"]) and s.agents.status(parent["id"])["usage"]["tokens"] == 100


def test_agent_replay_refusal_preserves_saved_messages_and_outputs(python_service, monkeypatch):
    s, r = run(python_service)
    a = r["pinned"]
    monkeypatch.setattr(s.local_ai, "model", lambda _: {"state": "ready"})
    c = s.chats.create({"backend": "local", "model": "qwen3.5-4b", "agent_id": a["id"]})
    c["messages"] = [
        {"role": "user", "id": "u", "content": "Do effect"},
        {
            "role": "assistant",
            "id": "a",
            "content": "Saved result",
            "state": "length_limit",
            "end_confirmed": True,
            "trace": [{"type": "tool_result"}],
        },
    ]
    s.chats._save(c)
    monkeypatch.setattr(s.agents, "start", lambda *a, **k: pytest.fail("Replayed Agent"))
    for flag in ("continue", "regenerate", "edit_last"):
        with pytest.raises(PythonFailure) as error:
            s.chats.send(c["id"], {flag: True, "text": "Replacement"})
        assert error.value.code == "agent_resume_unavailable"
        assert s.chats.get(c["id"])["messages"] == c["messages"]


def test_truncated_invalid_tool_arguments_do_not_trigger_auto_repair(python_service, monkeypatch):
    s, r = run(python_service, max_output_tokens=48, repair_attempts=3)
    ai, g, calls = runtime(
        monkeypatch,
        s,
        answer={
            "state": "failed",
            "error_code": "tool_arguments_invalid",
            "finish_reason": "length",
            "text": "partial",
        },
    )
    s.agents._loop(r["id"])
    saved = s.agents.status(r["id"])
    assert len(calls) == 1 and saved["state"] == "failed" and saved["limit_reason"]["kind"] == "response_limit"
    assert s.agents._read(r["id"])["repairs"] == 0 and saved["usage"]["tool_calls"] == 0


@pytest.mark.parametrize("accepted,end", [(False, True), (True, True), (True, False)])
def test_accept_then_error_retains_exact_generation_and_waits_for_end(python_service, monkeypatch, accepted, end):
    s, r = run(python_service)
    ai, g, calls = runtime(monkeypatch, s)
    g.update(state="cancelled" if end else "unknown", request_end_confirmed=end, input_tokens=100, output_tokens=15)

    def interrupted(value, **kw):
        calls.append(value)
        if accepted:
            kw["on_accepted"](g)
        raise OSError("controlled acceptance boundary")

    ai.chat = interrupted
    monkeypatch.setattr(s.local_ai, "generation", lambda _: deepcopy(g))
    monkeypatch.setattr(s.local_ai, "cancel", lambda _: None)
    s.agents._loop(r["id"])
    saved = s.agents.status(r["id"])
    assert len(calls) == 1 and saved["end_confirmed"] is end
    assert saved["usage"]["tokens"] == (0 if not accepted else 115 if end else 1128)
    assert saved["token_accounting"]["active_reserved_tokens"] == (1128 if accepted and not end else 0)
    assert saved["state"] == ("failed" if end else "unknown")


@pytest.mark.parametrize("bad", [0, 8193, True, None, 1.5])
def test_response_limit_is_finite_and_part_of_the_approved_definition(python_service, bad):
    with pytest.raises(PythonFailure) as error:
        publish(python_service.service, max_output_tokens=bad)
    assert error.value.code == "invalid_budget"


def test_new_defaults_never_change_existing_approved_limits(python_service, monkeypatch):
    from uuid import uuid4

    s = python_service.service
    a = approve(s, publish(s, budgets={**DEFAULTS, "tokens": 8192}, max_output_tokens=1024))
    monkeypatch.setattr(s.agents, "_launch", lambda _: None)
    started = s.agents.start({"operation_id": str(uuid4()), "agent_id": a["id"], "prompt": "Keep the approved limits."})
    assert started["budgets"]["tokens"] == 8192
    changed = deepcopy(a["definition"])
    changed["budgets"]["tokens"] = 32768
    changed["max_output_tokens"] = 2048
    newer = s.agents.publish({"operation_id": str(uuid4()), "agent_id": a["id"], "definition": changed})
    assert newer["state"] == "draft" and newer["definition_digest"] != a["definition_digest"]
    with pytest.raises(PythonFailure):
        s.agents.start({"operation_id": str(uuid4()), "agent_id": newer["id"], "prompt": "Must require review."})
    assert s.agents.get(a["id"])["definition"]["budgets"]["tokens"] == 8192
    s.agents._update(started["id"], state="cancelled", end_confirmed=True)


def test_truncated_text_does_not_start_a_structured_repair_step(python_service, monkeypatch):
    from .test_stage2_b3_agent_wire import SCHEMA, prepared

    s, r = prepared(python_service, output_schema=SCHEMA)
    ai, g, calls = runtime(monkeypatch, s, answer={"finish_reason": "length", "text": "Incomplete final explanation"})
    s.agents._loop(r["id"])
    saved = s.agents.status(r["id"])
    assert len(calls) == 1 and saved["state"] == "failed" and saved["limit_reason"]["kind"] == "response_limit"
    assert saved["answer"] == "Incomplete final explanation" and not any(
        t["type"] == "structured_final" for t in saved["trace"]
    )


def test_history_trim_uses_effective_agent_response_cap(python_service, monkeypatch):
    s, r = run(python_service, max_output_tokens=48)
    monkeypatch.setattr(s.local_ai, "model", lambda _: {"state": "ready"})
    c = s.chats.create({"backend": "local", "model": "qwen3.5-4b", "agent_id": r["pinned"]["id"]})
    r["chat_context"] = {
        "conversation_id": c["id"],
        "backend": "local",
        "history_lengths": [],
        "turn_start": 1,
        "settings": {"context_tokens": 512, "max_tokens": 5000},
    }
    s.agents._save(r)
    monkeypatch.setattr("spl.personal.local_ai.count_prompt", lambda *a: 300)
    result = s.chats.trim_agent(r, SimpleNamespace(loaded={"context_tokens": 512}), [])
    assert result["messages"] == r["messages"] and result["chat_context"]["history_lengths"] == []
    assert s.chats.settings(c["id"])["agent_limits"]["max_output_tokens"] == 48


def test_function_facade_returns_the_binding_budget_reason_on_length_stop(model_task, monkeypatch):
    import json

    p, entity, op, folder = registered(model_task, monkeypatch)
    p.model_calls.scopes[entity]["access"]["tokens"] = 30
    ai, g, requests = fake_native(monkeypatch, p, end=True)
    g.update(
        state="failed",
        finish_reason="length",
        error_code="model_output_limit",
        output_tokens=16,
        error="Generic output limit",
    )
    p.model_calls._run(
        entity, op, {"profile_id": "qwen3.5-4b", "prompt": "Return a note.", "max_tokens": 64, "thinking": "off"}
    )
    response = json.loads((folder / "response.json").read_text())
    task = p.task(entity)
    assert response["state"] == "failed" and response["limit_reason"]["kind"] == "function_budget"
    assert response["error"] == response["limit_reason"]["message"]
    assert task["model_calls"][0]["limit_reason"] == response["limit_reason"] == task["limit_reason"]
    assert len(requests) == 1 and task["model_usage"]["tokens"] == 19


def test_chat_limit_explanation_deduplicates_saved_stop_text_without_losing_partial_output():
    js(r"""const {conversation}=await import(ROOT_URI+'/chat-layout.js');
const text='Budget cannot cover the next response.';
const m={id:'a',role:'assistant',content:text,error:text,state:'budget_tokens',end_confirmed:true,limit_reason:{kind:'agent_budget',message:text}};
const c={id:'c',agent_id:'agent',agent_name:'Agent',backend:'local',model:'model',context:{},messages:[m]};
const screen={providers:[],markdown:x=>x,attachmentCards:()=>'',attachmentPanel:()=>'',attachments:[],message:''};
let html=conversation(c,screen);if(html.split(text).length!==2)throw Error('Same stop explanation is repeated');
m.content='Saved partial answer';html=conversation(c,screen);if(!html.includes('Saved partial answer')||html.split(text).length!==2)throw Error('Deduplication lost partial output or explanation');""")


def test_recovery_action_focuses_the_reached_setting_without_changing_or_sending():
    js(r"""const {ChatScreen}=await import(ROOT_URI+'/chat.js');const {budgetPanel}=await import(ROOT_URI+'/chat-agent.js');
let focused=[],sent=0;globalThis.document={querySelector:s=>({focus:()=>focused.push(s),scrollIntoView:()=>{}})};
const s=new ChatScreen({call:()=>{sent++;throw Error('Recovery must not send');}},{owner:()=>1,owns:()=>true,route:()=> 'chat/c',render:()=>{}});s.current={id:'c'};s.schedulePreview=()=>{};s.speech.action=async()=>false;
for(const [kind,selector] of [['budget','[data-chat-budget="tokens"]'],['context','[data-chat-setting="context_tokens"]'],['output','[data-chat-setting="max_tokens"]']]){
await s.action('settings-open','',{dataset:{chatLimitFocus:kind}});if(s.settingsFocus!==kind||focused.at(-1)!==selector)throw Error('Wrong reached-limit focus');}
if(sent||!budgetPanel({turn_budget:{tokens:1}},null,true).includes('id="chat-turn-budget" open'))throw Error('Budget hidden or request replayed');s.retire();""")


def test_agent_detail_and_trace_link_chat_owned_limits_back_to_that_chat():
    js(r"""const {tokenLimit}=await import(ROOT_URI+'/token-limits.js');const {traceStep}=await import(ROOT_URI+'/agent-trace.js');
for(const kind of ['context_limit','response_limit']){
const detail={kind,message:'saved reason',output_limit_owner:'chat'};
const row={state:'failed',limit_reason:detail,chat_context:{conversation_id:'source-chat'}};
const html=tokenLimit(row,{agentId:'approved-version'});if(!html.includes('href="#chat/source-chat"')||html.includes('href="#agent/approved-version"')||html.includes('href="#settings/resources"'))throw Error('Chat-owned limit points at another scope');
const trace=traceStep({type:'stop',seq:1,at:1,state:'failed',message:'saved reason',limit_reason:detail},'run',{agentId:'approved-version',chatId:'source-chat'});if(!trace.includes('href="#chat/source-chat"'))throw Error('Trace lost source Chat');
}
const approved=tokenLimit({limit_reason:{kind:'response_limit',message:'saved',output_limit_owner:'agent',conversation_id:'source-chat'}},{agentId:'approved-version'});if(!approved.includes('href="#agent/approved-version"'))throw Error('Approved Agent response ceiling lost version review');""")
