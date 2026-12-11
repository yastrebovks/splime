"""B6 native option fidelity and strict tool-output parsing, actual loopback wire."""

import time
import pytest
from .test_local_python import python_service as python_service
from .test_stage2_b3_wire import native_wire as native_wire
from spl.personal.local_python.service import PythonFailure

SCHEMA = {"type": "object", "additionalProperties": False, "required": ["x"], "properties": {"x": {"type": "integer"}}}
TOOL = {"type": "function", "function": {"name": "record", "description": "Record x", "parameters": SCHEMA}}


def finish(ai, **kw):
    options = kw.pop("options", {})
    g = ai.chat(
        {
            "profile_id": "qwen3.5-4b",
            "session_id": "api-options",
            "messages": [{"role": "user", "content": "Return a note."}],
            "tools": [],
            "max_tokens": 64,
            "cache": False,
            **kw,
        },
        options=options,
    )
    deadline = time.monotonic() + 5
    while g["state"] not in {"succeeded", "failed", "unknown", "cancelled"}:
        assert time.monotonic() < deadline, g
        time.sleep(0.01)
        g = ai.generation(g["id"])
    return g


def test_chat_preserves_sampling_and_tool_selection_at_native_wire(native_wire):
    ai, wire = native_wire
    g = finish(
        ai,
        tools=[TOOL],
        options={
            "temperature": 0.2,
            "top_p": 0.8,
            "stop": ["halt"],
            "tool_choice": "none",
            "parallel_tool_calls": False,
        },
    )
    assert g["state"] == "succeeded" and g["request_end_confirmed"] and len(wire["requests"]) == 1
    request = wire["requests"][0]
    for k, v in {
        "temperature": 0.2,
        "top_p": 0.8,
        "stop": ["halt"],
        "tool_choice": "none",
        "parallel_tool_calls": False,
    }.items():
        assert request[k] == v


@pytest.mark.parametrize(
    "options",
    [
        {"temperature": True},
        {"temperature": float("nan")},
        {"top_p": 0},
        {"stop": [""]},
        {"parallel_tool_calls": 1},
        {"allow_length": "yes"},
        {"model_path": "/private/no"},
    ],
)
def test_invalid_native_options_have_no_accepted_generation(native_wire, options):
    ai, wire = native_wire
    with pytest.raises(PythonFailure):
        finish(ai, options=options)
    assert not wire["requests"] and not ai.generations


def test_plain_length_is_an_explicit_api_finish_but_structured_length_still_fails(native_wire):
    ai, wire = native_wire
    wire["finish"] = "length"
    plain = finish(ai, options={"allow_length": True})
    assert plain["state"] == "succeeded" and plain["finish_reason"] == "length" and plain["request_end_confirmed"]
    structured = finish(
        ai,
        options={"allow_length": True},
        schema={
            "type": "object",
            "additionalProperties": False,
            "required": ["color"],
            "properties": {"color": {"type": "string"}},
        },
    )
    assert structured["state"] == "failed" and structured["request_end_confirmed"]
    assert len(wire["requests"]) == 2


def test_required_tool_missing_is_a_known_failure_without_retry(native_wire):
    ai, wire = native_wire
    g = finish(ai, tools=[TOOL], options={"tool_choice": "required"})
    assert g["state"] == "failed" and g["request_end_confirmed"] and len(wire["requests"]) == 1
    assert g["error_code"] == "tool_choice_not_honored"


def test_duplicate_json_tool_arguments_are_refused_without_retry(native_wire):
    ai, wire = native_wire
    wire.update(
        finish="tool_calls",
        calls=[{"index": 0, "id": "call-one", "function": {"name": "record", "arguments": '{"x":1,"x":2}'}}],
    )
    g = finish(ai, tools=[TOOL])
    assert g["state"] == "failed" and g["request_end_confirmed"] and len(wire["requests"]) == 1
    assert g["error_code"] == "tool_arguments_invalid"


def test_a_required_exact_tool_cannot_be_replaced_by_prose(native_wire):
    from spl.personal.model_api_http import chat_value

    value, stream, include_usage = chat_value(
        {
            "model": "qwen3.5-4b",
            "messages": [{"role": "user", "content": "A note"}],
            "tools": [TOOL, {"type": "function", "function": {**TOOL["function"], "name": "other"}}],
            "tool_choice": {"type": "function", "function": {"name": "record"}},
        },
        "connection",
    )
    assert [t["function"]["name"] for t in value["tools"]] == ["record"]
    assert value["generation_options"]["tool_choice"] == "required" and not stream and not include_usage


def test_queued_cancellation_does_not_query_the_human_queue_description(native_wire, monkeypatch):
    ai, wire = native_wire
    original = ai._queue_reason
    with ai.request_lock:
        g = ai.chat(
            {
                "profile_id": "qwen3.5-4b",
                "session_id": "cancel-no-description",
                "messages": [{"role": "user", "content": "A note"}],
                "tools": [],
                "max_tokens": 32,
                "cache": False,
            }
        )

        def unavailable(*args):
            pytest.fail("Cancellation must set its event without reading the queue-description DB")

        monkeypatch.setattr(ai, "_queue_reason", unavailable)
        try:
            stopped = ai.cancel(g["id"])
            assert stopped["state"] == "cancelling"
        finally:
            monkeypatch.setattr(ai, "_queue_reason", original)
    deadline = time.monotonic() + 3
    while stopped["state"] != "cancelled":
        assert time.monotonic() < deadline, stopped
        time.sleep(0.01)
        stopped = ai.generation(g["id"])
    assert stopped["request_end_confirmed"] and not wire["requests"]


@pytest.mark.parametrize("end_confirmed", [True, False])
def test_cancellation_after_last_chunk_requires_end(native_wire, monkeypatch, end_confirmed):
    from threading import Event
    from spl.personal.model_catalog import ModelError

    ai, wire = native_wire
    waiting, end_allowed = Event(), Event()
    original = ai._json

    def native(method, path, *args, **kwargs):
        if method == "GET" and path == "/slots":
            waiting.set()
            assert end_allowed.wait(3), "Test did not release native END"
            if not end_confirmed:
                raise ModelError("native_end_unproven")
        return original(method, path, *args, **kwargs)

    monkeypatch.setattr(ai, "_json", native)
    g = ai.chat(
        {
            "profile_id": "qwen3.5-4b",
            "session_id": "cancel-before-end",
            "messages": [{"role": "user", "content": "A note"}],
            "tools": [],
            "max_tokens": 64,
            "cache": False,
        }
    )
    try:
        assert waiting.wait(3), "Generation did not reach native END verification"
        stopped = ai.cancel(g["id"])
        assert stopped["state"] == "cancelling" and not stopped["request_end_confirmed"]
    finally:
        end_allowed.set()
    ai.threads[g["id"]].join(3)
    assert not ai.threads[g["id"]].is_alive()
    stopped = ai.generation(g["id"])
    assert stopped["state"] == ("cancelled" if end_confirmed else "unknown"), stopped
    assert stopped["request_end_confirmed"] is end_confirmed
    assert len(wire["requests"]) == 1 and ai.slots[0]["busy"] is not end_confirmed


def test_api_context_overflow_is_a_known_predispatch_failure(native_wire):
    ai, wire = native_wire
    ai.loaded["context_tokens"] = 4096
    g = finish(ai, max_tokens=4096, options={"check_context": True})
    assert g["state"] == "failed" and g["request_end_confirmed"] and not g["native_dispatch_started"]
    assert g["error_code"] == "context_length_exceeded" and not wire["requests"]


def test_known_predispatch_failure_keeps_its_reason_code(native_wire, monkeypatch):
    ai, wire = native_wire
    ai.loaded = None

    def refuse(*args, **kwargs):
        raise PythonFailure("model_capacity", 409, "This model will not fit this computer.")

    monkeypatch.setattr(ai, "load", refuse)
    g = ai.chat(
        {
            "profile_id": "qwen3.5-4b",
            "session_id": "capacity-code",
            "messages": [{"role": "user", "content": "A note"}],
            "tools": [],
            "max_tokens": 32,
            "cache": False,
        }
    )
    deadline = time.monotonic() + 3
    while g["state"] not in {"failed", "unknown"}:
        assert time.monotonic() < deadline, g
        time.sleep(0.01)
        g = ai.generation(g["id"])
    assert g["state"] == "failed" and g["request_end_confirmed"] and not g["native_dispatch_started"]
    assert g["error_code"] == "model_capacity" and not wire["requests"]


def test_native_tool_finish_without_tool_data_is_a_known_failure(native_wire):
    ai, wire = native_wire
    wire["finish"] = "tool_calls"
    g = ai.chat(
        {
            "profile_id": "qwen3.5-4b",
            "session_id": "missing-tool-data",
            "messages": [{"role": "user", "content": "A note"}],
            "tools": [TOOL],
            "max_tokens": 64,
            "cache": False,
        }
    )
    deadline = time.monotonic() + 3
    while g["state"] not in {"failed", "succeeded", "unknown"}:
        assert time.monotonic() < deadline, g
        time.sleep(0.01)
        g = ai.generation(g["id"])
    assert g["state"] == "failed" and g["request_end_confirmed"] and len(wire["requests"]) == 1
    assert g["error_code"] == "native_tool_calls_missing"


def test_failed_native_thread_start_records_known_end_before_dispatch(native_wire, monkeypatch):
    from threading import Thread
    from spl.personal import local_ai

    ai, wire = native_wire

    class Unavailable(Thread):
        def start(self):
            raise RuntimeError("controlled thread creation failure")

    monkeypatch.setattr(local_ai, "Thread", Unavailable)
    try:
        with pytest.raises(RuntimeError, match="controlled thread creation failure") as error:
            ai.chat(
                {
                    "profile_id": "qwen3.5-4b",
                    "session_id": "thread-unavailable",
                    "messages": [{"role": "user", "content": "A note"}],
                    "tools": [],
                    "max_tokens": 32,
                    "cache": False,
                }
            )
        assert isinstance(error.value, PythonFailure) and error.value.code == "request_thread_unavailable"
        assert error.value.public_message == "The model request could not start."
        assert len(ai.generations) == 1 and not wire["requests"]
        g = ai.generation(next(iter(ai.generations)))
        assert g["state"] == "failed" and g["request_end_confirmed"] and not g["native_dispatch_started"]
        assert not ai.threads and g["input_tokens"] == g["output_tokens"] == 0
        assert g["id"] not in ai.cancels
    finally:
        ai.threads.clear()  # Baseline RED has an unstarted thread; no native effect exists.


@pytest.mark.parametrize(
    "text,finish,reasoning",
    [("", "stop", ""), ("", "length", "Thinking without a final answer"), ("bad JSON", "stop", "")],
)
def test_invalid_final_has_permanent_raw_prompt_and_slot_diagnostic(native_wire, text, finish, reasoning):
    ai, wire = native_wire
    wire.update(text=text, finish=finish, reasoning=reasoning)
    kw = (
        {
            "schema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["value"],
                "properties": {"value": {"type": "string"}},
            }
        }
        if text == "bad JSON"
        else {}
    )
    g = globals()["finish"](ai, **kw)
    assert g["state"] == "failed" and g["request_end_confirmed"]
    d = g["diagnostic"]
    raw = d["raw_response"]
    assert raw["text"] == text and raw["finish_reason"] == finish and raw["reasoning"] == reasoning
    assert raw["usage"] == {"prompt_tokens": 3, "completion_tokens": 7} and raw["tool_calls"] == []
    assert d["rendered_prompt"] == "bounded prompt" and d["slot_id"] == 0
    assert d["slot_state"] == [{"id": 0, "is_processing": False}]


def test_invalid_native_tool_keeps_original_arguments_string(native_wire):
    ai, wire = native_wire
    wire.update(
        text="",
        finish="tool_calls",
        calls=[{"index": 0, "id": "one", "function": {"name": "record", "arguments": '{"x":"wrong"}'}}],
    )
    g = finish(ai, tools=[TOOL])
    assert g["state"] == "failed"
    assert g["diagnostic"]["raw_response"]["tool_calls"][0]["arguments"] == '{"x":"wrong"}'


def test_malformed_usage_is_failed_with_raw_data_instead_of_stranding_the_slot(native_wire):
    ai, wire = native_wire
    wire["usage"] = ["invalid usage shape"]
    g = finish(ai)
    assert g["state"] == "failed" and g["request_end_confirmed"] and g["error_code"] == "runtime_protocol_error"
    assert g["diagnostic"]["raw_response"]["usage"] == wire["usage"]
    assert g["diagnostic"]["rendered_prompt"] == "bounded prompt"
    assert g["diagnostic"]["slot_before"]["id"] == 0


def test_nonfinite_native_json_is_failed_and_preserved_as_raw_text(native_wire):
    ai, wire = native_wire
    wire["usage"] = {"prompt_tokens": 3, "completion_tokens": float("nan")}
    g = finish(ai)
    assert g["state"] == "failed" and g["request_end_confirmed"] and g["error_code"] == "runtime_protocol_error"
    assert "NaN" in g["diagnostic"]["raw_line"]
    assert g["diagnostic"]["rendered_prompt"] == "bounded prompt"
