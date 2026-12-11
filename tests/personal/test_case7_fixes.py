"""Case7: output framing budgets, cold configuration and honest call trace."""

from types import SimpleNamespace
import json
import pytest
from .test_local_python import python_service as python_service
from .test_agents import approve, publish
from .test_studio_round import node, module
from spl.personal.chat_settings import capture_configuration
from spl.personal.response_budget import ResponseBudget
from spl.personal.local_python.service import PythonFailure
from spl.personal.model_api_http import completed
from spl.personal.model_api import ModelAPIError


def test_sse_metadata_does_not_consume_decoded_response_budget():
    counter = ResponseBudget(65536, "generation-test", 1 << 20)
    event = {
        "id": "native-id",
        "model": "reviewed-model",
        "metadata": "x" * 300,
        "choices": [{"delta": {"content": "ab"}}],
    }
    for _ in range(4096):
        counter.line(b"data: " + json.dumps(event).encode() + b"\n")
        counter.part(event)
    assert counter.wire_bytes > 1 << 20 and counter.payload_bytes == 8192


def test_response_limit_counts_utf8_reasoning_and_tool_fragments():
    c = ResponseBudget(8, "exact-generation", 4096)
    with pytest.raises(PythonFailure) as error:
        c.part(
            {
                "choices": [
                    {
                        "delta": {
                            "content": "я",
                            "reasoning_content": "é",
                            "tool_calls": [{"id": "id", "function": {"name": "f", "arguments": "{}"}}],
                        }
                    }
                ]
            }
        )
    assert c.payload_bytes == 9 and error.value.limit_reason["generation_id"] == "exact-generation"


def test_response_limit_has_a_separate_event_memory_bound():
    c = ResponseBudget(2, "exact-generation", 1000)
    c.line(b"data: " + b" " * 500 + b"\n")
    with pytest.raises(PythonFailure) as error:
        c.part({"choices": [{"delta": {"content": "abc"}}]})
    assert error.value.code == "model_response_budget" and error.value.limit_reason["limit"] == 2
    assert error.value.limit_reason["resource"] == "response_bytes"
    with pytest.raises(PythonFailure) as event:
        c.line(b"x" * 1001)
    assert event.value.limit_reason["resource"] == "response_event_bytes" and event.value.limit_reason["limit"] == 1000


def test_model_api_budget_error_keeps_handle_partial_usage_and_end():
    g = {
        "id": "exact-generation",
        "state": "failed",
        "request_end_confirmed": True,
        "error_code": "model_response_budget",
        "error": "Limit100 reached",
        "limit_reason": {"kind": "response_budget", "limit": 100},
        "text": "saved partial",
        "reasoning": "",
        "input_tokens": 22,
        "output_tokens": 7,
        "usage_confirmed": True,
    }
    with pytest.raises(ModelAPIError) as error:
        completed(g)
    assert error.value.status == 413
    d = error.value.response_details
    assert (
        d["generation_id"] == g["id"]
        and d["partial"]["text"] == "saved partial"
        and d["usage"]["completion_tokens"] == 7
    )
    assert d["limit_reason"]["limit"] == 100 and d["request_end_confirmed"]


def test_cold_warm_and_unloaded_capture_follow_policy_and_real_model_capability():
    runtime = SimpleNamespace(loaded=None, last_runtime={})
    service = SimpleNamespace(
        local_ai=SimpleNamespace(_members=lambda: [runtime]),
        chats=SimpleNamespace(_profile=lambda _: {"context_tokens": 262144}),
        host=SimpleNamespace(
            policy=lambda: {"limits": {"model_context_tokens": 32768, "gpu_use": "auto", "gpu_layers": -1}}
        ),
    )
    for loaded in [None, {"configuration": {"context_tokens": 4096}}, None]:
        runtime.loaded = loaded
        runtime.last_runtime = {"configuration": {"context_tokens": 4096}}
        assert capture_configuration(service, "exact")["context_tokens"] == 32768
    service.chats._profile = lambda _: {"context_tokens": 16384}
    assert capture_configuration(service, "exact")["context_tokens"] == 16384
    service.chats._profile = lambda _: {}
    assert capture_configuration(service, "exact")["context_tokens"] == 32768


def test_agent_chat_acceptance_records_requested_override_without_rewriting_initial(python_service, monkeypatch):
    s = python_service.service
    a = approve(s, publish(s))
    monkeypatch.setattr(s.agents, "_launch", lambda _: None)
    original = s.agents._model_configuration(a["definition"]["model_profile"])
    settings = {"context_tokens": 32768, "run_on": "auto", "gpu_layers": -1, "max_tokens": 4096}
    from uuid import uuid4
    from spl.personal.validation import new_id

    r = s.agents.start(
        {"operation_id": str(uuid4()), "agent_id": a["id"], "prompt": "Keep data."},
        chat_context={
            "backend": "local",
            "conversation_id": new_id(),
            "settings": settings,
            "budgets": a["definition"]["budgets"],
            "history": [],
        },
    )
    assert (
        r["model_configuration"]["context_tokens"] == 32768
        and r["requested_model_configuration"]["context_tokens"] == 32768
    )
    assert r["initial_model_configuration"] == original and r["configuration_status"] == "requested"


def test_trace_labels_events_separately_and_shows_effective_context():
    node(
        "import assert from 'node:assert/strict';import {traceStep} from "
        + module("agent-trace.js")
        + ";const html=traceStep({seq:23,type:'model',at:1,model_step:9,effective_configuration:{context_tokens:32768},requested_configuration:{context_tokens:32768}},'saved-run');assert.ok(html.includes('Event 23'));assert.ok(html.includes('Model step 9'));assert.ok(!html.includes('Step 23'));assert.ok(html.includes('32768 tokens'));assert.ok(html.includes('Event details'));"
    )


def test_response_profiles_accept_old_clients_without_resetting_new_limits(python_service):
    from spl.personal.workload_limits import profiles, DEFAULTS, current

    service = python_service.service
    limits = {**DEFAULTS, "response_bytes": 12345, "response_event_bytes": 4096}
    profiles(service, {"name": "Saved", "limits": limits})
    old = {k: v for k, v in limits.items() if k not in {"response_bytes", "response_event_bytes"}}
    old["tokens"] = 300000
    saved = profiles(service, {"name": "Saved", "limits": old})
    assert saved["profiles"]["Saved"]["response_bytes"] == 12345
    assert current(service)["response_event_bytes"] == 4096 and current(service)["tokens"] == 300000
    with pytest.raises(PythonFailure):
        profiles(service, {"name": "bad", "limits": {**limits, "response_bytes": 0}})


def test_response_byte_limit_is_visible_and_points_to_its_saved_profile():
    node(
        "import assert from 'node:assert/strict';import {tokenLabel,tokenLimit} from "
        + module("token-limits.js")
        + ";const row={state:'failed',limit_reason:{kind:'response_budget',limit:128,message:'134 decoded output bytes exceeds 128 bytes; generation exact-id'}};const html=tokenLimit(row,{chat:true});assert.equal(tokenLabel(row),'Model response byte budget reached');assert.ok(html.includes('128 bytes'));assert.ok(html.includes('generation exact-id'));assert.ok(html.includes('Review response bytes in workload profiles'));assert.ok(html.includes('#settings/resources'));assert.ok(!html.includes('Continue'));"
    )


def test_native_chat_keeps_response_byte_reason_and_partial_after_end(python_service, monkeypatch):
    from copy import deepcopy
    from spl.personal.validation import new_id

    service = python_service.service
    monkeypatch.setattr(service.local_ai, "model", lambda _: {"state": "ready"})
    chat = service.chats.create({"backend": "local", "model": "qwen3.5-4b"})
    g = {
        "id": new_id(),
        "profile_id": chat["model"],
        "state": "failed",
        "text": "saved partial",
        "request_end_confirmed": True,
        "finish_reason": "length",
        "limit_reason": {
            "kind": "response_budget",
            "limit": 128,
            "message": "Actual byte budget stopped this generation",
        },
        "response_accounting": {"payload_bytes": 134},
    }

    def accept(payload, **kw):
        kw["on_accepted"](g)
        return deepcopy(g)

    monkeypatch.setattr(service.local_ai, "chat", accept)
    monkeypatch.setattr(service.local_ai, "generation", lambda _: deepcopy(g))
    monkeypatch.setattr(service.chats, "settings", lambda _: {"plan": {}})
    result = service.chats.send(chat["id"], {"text": "Explain a context window."})
    for result in (result, service.chats.get(chat["id"])):
        assert result["active"] is None
        assert result["messages"][-1]["content"] == "saved partial"
        assert result["messages"][-1]["limit_reason"] == g["limit_reason"]
        assert result["messages"][-1]["response_accounting"]["payload_bytes"] == 134


def test_agent_byte_budget_does_not_become_a_token_length_limit(python_service, monkeypatch):
    from .test_token_limits import run, runtime

    service, r = run(python_service)
    detail = {"kind": "response_budget", "limit": 128, "message": "Byte budget reached; generation exact-id"}
    runtime(
        monkeypatch,
        service,
        answer={
            "state": "failed",
            "finish_reason": "length",
            "error_code": "model_response_budget",
            "limit_reason": detail,
            "text": "saved partial",
            "tool_calls": [{"name": "must_not_execute", "arguments": {}}],
        },
    )
    monkeypatch.setattr(service.agents, "_tools", lambda _: pytest.fail("Byte-limited proposal reached tools"))
    service.agents._loop(r["id"])
    saved = service.agents.status(r["id"])
    assert saved["state"] == "failed" and saved["end_confirmed"]
    assert saved["limit_reason"] == detail and saved["partial_answer"] == "saved partial"
    assert next(t for t in saved["trace"] if t["type"] == "model")["limit_reason"] == detail
    assert saved["usage"]["tool_calls"] == 0
