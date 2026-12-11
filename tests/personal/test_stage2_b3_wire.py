"""Draft RED contract: native wire and strict parsing, not model qualification."""

import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace
import pytest
from .test_local_python import python_service as python_service

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["color"],
    "properties": {"color": {"type": "string", "enum": ["violet-canary-739"]}},
}


@pytest.fixture
def native_wire(python_service):
    s = python_service.service
    ai = s.local_ai.runtime_for("qwen3.5-4b")
    wire = {"requests": [], "text": '{"color":"violet-canary-739"}', "reasoning": "", "finish": "stop"}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.reply([{"id": 0, "is_processing": False}])

        def reply(self, value):
            raw = json.dumps(value).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):
            value = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path.startswith("/slots/"):
                self.reply({"id_slot": 0, "n_erased": 1})
                return
            if self.path == "/apply-template":
                self.reply({"prompt": "bounded prompt"})
                return
            if self.path == "/tokenize":
                self.reply({"tokens": [1, 2, 3]})
                return
            assert self.path == "/v1/chat/completions"
            wire["requests"].append(value)
            delta = {"content": wire["text"], "reasoning_content": wire["reasoning"]}
            if "calls" in wire:
                delta["tool_calls"] = wire["calls"]
            chunks = [
                {"choices": [{"delta": delta, "finish_reason": wire["finish"]}]},
                {
                    "choices": [],
                    "usage": wire.get("usage", {"prompt_tokens": 3, "completion_tokens": 7}),
                    "timings": {"predicted_per_second": 15},
                },
            ]
            raw = ("".join("data: " + json.dumps(c) + "\n\n" for c in chunks) + "data: [DONE]\n\n").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=http.serve_forever, daemon=True)
    thread.start()
    ai.port = http.server_port
    ai.headers = {"Content-Type": "application/json"}
    ai.loaded = {
        "state": "loaded",
        "profile_id": "qwen3.5-4b",
        "memory_bytes": 1 << 20,
        "threads": 1,
        "process_identity": {"pid": 1, "started_at": 0},
        "exit_confirmed": False,
        "metal": False,
        "offloaded_layers": 0,
        "load_seconds": 0,
        "last_used": time.monotonic(),
        "idle_seconds": 3600,
    }
    # Mirror the configuration and frozen identity of a successfully loaded
    # runtime; no real weights are used by this loopback protocol fixture.
    from spl.personal.generation_identity import loaded

    ai.loaded.update(
        context_tokens=4096,
        configuration={"context_tokens": 4096, "run_on": "cpu", "gpu_layers": 0},
        model_identity=loaded(
            ai.profile("qwen3.5-4b"), {"release": "wire-fixture", "sha256": "b" * 64}, backend="CPU", placement="host"
        ),
    )
    ai.slots = [{"busy": False, "namespace": None}]
    ai.server = SimpleNamespace(
        directory=ai.root / "fake-native-process",
        status=lambda: {"memory_bytes": 1 << 20},
        close=lambda **kw: False,
        ended=lambda: False,
    )
    try:
        yield ai, wire
    finally:
        for t in list(ai.threads.values()):
            t.join(5)
            assert not t.is_alive()
        ai.loaded = None
        ai.server = None
        ai.slots = []
        http.shutdown()
        http.server_close()
        thread.join(2)
        assert not thread.is_alive()


def generate(ai, **changes):
    g = ai.chat(
        {
            "profile_id": "qwen3.5-4b",
            "session_id": "wire-owner",
            "messages": [{"role": "user", "content": "Return the constrained object."}],
            "tools": [],
            "max_tokens": 64,
            "cache": False,
            "schema": SCHEMA,
            "thinking": "off",
            **changes,
        }
    )
    deadline = time.monotonic() + 5
    while g["state"] not in {"succeeded", "failed", "cancelled", "unknown"}:
        assert time.monotonic() < deadline, g
        time.sleep(0.01)
        g = ai.generation(g["id"])
    return g


@pytest.mark.parametrize("thinking", ["on", "off"])
def test_native_schema_uses_nested_wire_wrapper_and_explicit_thinking(native_wire, thinking):
    ai, wire = native_wire
    g = generate(ai, thinking=thinking)
    assert g["state"] == "succeeded" and g["result"] == {"color": "violet-canary-739"} and g["request_end_confirmed"]
    assert len(wire["requests"]) == 1
    payload = wire["requests"][0]
    assert payload["response_format"]["type"] == "json_schema"
    assert payload["response_format"]["json_schema"]["schema"] == SCHEMA
    assert "schema" not in payload["response_format"]
    assert payload["chat_template_kwargs"]["enable_thinking"] is (thinking == "on")
    assert payload["reasoning_effort"] == ("medium" if thinking == "on" else "none")
    assert payload["reasoning_budget_tokens"] == (32 if thinking == "on" else 0)
    assert g["reasoning_budget_tokens"] == payload["reasoning_budget_tokens"]
    assert "violet-canary-739" not in json.dumps(payload["messages"])


@pytest.mark.parametrize(
    "text,reasoning,finish",
    [
        ('"violet-canary-739"', "", "stop"),
        ("[]", "", "stop"),
        ("null", "", "stop"),
        ('{"color":"violet-canary-739","extra":true}', "", "stop"),
        ('{"color":"violet-canary-739"', "", "stop"),
        ('Here: {"color":"violet-canary-739"}', "", "stop"),
        ('{"color":"wrong","color":"violet-canary-739"}', "", "stop"),
        ('{"color":"violet-canary-739"} trailing', "", "stop"),
        ("", '{"color":"violet-canary-739"}', "stop"),
        ('{"color":"violet-canary-739"}', "", "length"),
    ],
)
def test_invalid_or_truncated_structured_result_never_falls_back(native_wire, text, reasoning, finish):
    ai, wire = native_wire
    wire.update(text=text, reasoning=reasoning, finish=finish)
    g = generate(ai)
    assert g["state"] == "failed" and g["request_end_confirmed"]
    assert len(wire["requests"]) == 1 and not g.get("result")
    assert g["input_tokens"] == 3 and g["output_tokens"] == 7
    assert not ai.slots[0]["busy"]


def test_reasoning_json_does_not_replace_the_separate_validated_content(native_wire):
    ai, wire = native_wire
    wire["reasoning"] = '{"color":"forged-from-reasoning"}'
    g = generate(ai, thinking="on")
    assert g["state"] == "succeeded" and g["result"] == {"color": "violet-canary-739"}
    assert g["reasoning"] == wire["reasoning"] and len(wire["requests"]) == 1


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "object", "additionalProperties": True},
        {"type": "array", "items": {"type": "string"}, "maxItems": 2},
        {
            "type": "object",
            "additionalProperties": False,
            "properties": {"value": {"$ref": "https://example.invalid/schema"}},
        },
    ],
)
def test_unsupported_schema_is_refused_before_dispatch(native_wire, schema):
    from spl.personal.local_python.service import PythonFailure

    ai, wire = native_wire
    with pytest.raises(PythonFailure):
        generate(ai, schema=schema)
    assert not wire["requests"]


def test_failed_task_acceptance_cannot_leave_a_queued_native_request(native_wire):
    ai, wire = native_wire

    def unavailable(record):
        raise OSError("controlled acceptance storage failure")

    with pytest.raises(OSError, match="controlled acceptance storage failure"):
        ai.chat(
            {
                "profile_id": "qwen3.5-4b",
                "session_id": "failed-task",
                "messages": [{"role": "user", "content": "Return a note."}],
                "tools": [],
                "max_tokens": 64,
                "cache": False,
            },
            on_accepted=unavailable,
        )
    assert not wire["requests"] and not ai.threads and not ai.slots[0]["busy"]
    assert len(ai.generations) == 1
    entity = next(iter(ai.generations))
    record = ai.generation(entity)
    assert record["state"] == "failed" and record["request_end_confirmed"] and not record["native_dispatch_started"]
    assert record["id"] not in ai.guards
    assert record["id"] not in ai.cancels


def test_scoped_guard_is_checked_before_native_admission(native_wire):
    from spl.personal.local_python.service import PythonFailure

    ai, wire = native_wire

    def revoked():
        raise PythonFailure("task_model_revoked", 403, "The Function model scope was revoked.")

    g = ai.chat(
        {
            "profile_id": "qwen3.5-4b",
            "session_id": "revoked-task",
            "messages": [{"role": "user", "content": "Return a note."}],
            "tools": [],
            "max_tokens": 64,
            "cache": False,
        },
        guard=revoked,
    )
    deadline = time.monotonic() + 3
    while g["state"] not in {"succeeded", "failed", "cancelled", "unknown"}:
        assert time.monotonic() < deadline, g
        time.sleep(0.01)
        g = ai.generation(g["id"])
    assert g["state"] == "failed" and g["request_end_confirmed"] and not g["native_dispatch_started"]
    assert not wire["requests"] and not ai.slots[0]["busy"]
