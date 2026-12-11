import io
import struct
from datetime import datetime, UTC, timedelta
from unittest.mock import Mock
import pytest
from spl.personal.function_inputs import arguments_for
from spl.personal.local_python.service import PythonFailure
from spl.personal.model_facts import gguf, METADATA_BOUND
from spl.personal.model_catalog import ModelError
from spl.personal.native_schedules import NativeSchedules
from spl.personal.validation import new_id
from .test_local_python import python_service as python_service, source

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"csv": {"type": "string"}, "rate": {"type": "number", "default": 0.1}},
    "required": ["csv"],
}


@pytest.mark.parametrize("bad", [{}, {"csv": "a", "extra": 1}, {"csv": 17}])
def test_signature_is_checked_before_review(bad):
    with pytest.raises(PythonFailure) as error:
        arguments_for(SCHEMA, bad)
    assert error.value.code == "invalid_arguments"


def test_defaults_and_multiline_are_exact():
    text = 'x,y\r\n"a",2\n b,3\r\n'
    assert arguments_for(SCHEMA, {"csv": text}) == {"csv": text, "rate": 0.1}
    assert arguments_for({"type": "object", "properties": {}, "required": [], "additionalProperties": False}, {}) == {}


def string(s):
    b = s.encode()
    return struct.pack("<Q", len(b)) + b


def test_gguf_accepts_byte_bounded_large_tokenizer_array():
    rows = [
        ("general.architecture", 8, string("llama")),
        ("llama.context_length", 4, struct.pack("<I", 4096)),
        ("tokenizer.ggml.tokens", 9, struct.pack("<IQ", 8, 1) + string("a")),
        ("tokenizer.ggml.merges", 9, struct.pack("<IQ", 8, 269443) + string("a b") * 269443),
    ]
    raw = (
        b"GGUF"
        + struct.pack("<IQQ", 3, 1, len(rows))
        + b"".join(string(k) + struct.pack("<I", t) + v for k, t, v in rows)
    )
    facts = gguf(io.BytesIO(raw), imported=True)
    assert facts["metadata"]["tokenizer.ggml.merges"]["array_count"] == 269443
    assert facts["metadata_bytes"] < METADATA_BOUND


def test_gguf_rejects_impossible_array_before_iteration():
    raw = b"GGUF" + struct.pack("<IQQ", 3, 1, 1) + string("tokenizer.ggml.merges") + struct.pack("<IIQ", 9, 8, 2**63)
    with pytest.raises(ModelError) as error:
        gguf(io.BytesIO(raw), imported=True)
    assert error.value.code == "gguf_metadata_limit" and "tokenizer.ggml.merges" in error.value.public_message


def test_native_function_occurrence_is_idempotent_paused_and_revoked(python_service, monkeypatch):
    p = python_service
    s = p.service
    f = p.save(source(source="def report(csv: str) -> str:\n    return csv\n"))
    f = p.approve(f["id"], {"operation_id": new_id(), "source_digest": f["source_digest"]})
    ns = NativeSchedules(s)
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    s.scheduler.clock = lambda: now
    assert s.scheduler.acquire()
    b = {
        "operation_id": new_id(),
        "kind": "function",
        "entity": f["id"],
        "inputs": {"csv": "x,y\n1,2\n"},
        "timeout": 30,
        "calendar": {
            "kind": "daily",
            "start_date": now.date().isoformat(),
            "local_time": (now + timedelta(minutes=1)).strftime("%H:%M"),
            "timezone": "UTC",
            "end": {"kind": "count", "max_occurrences": 3},
        },
        "expires_at": (now + timedelta(days=1)).isoformat(),
        "consent": True,
    }
    schedule = ns.save(b)
    assert ns.save(b)["id"] == schedule["id"]
    calls = []

    def run(value, **kw):
        calls.append(value)
        return {"id": new_id(), "state": "running"}

    monkeypatch.setattr(p, "run", run)
    monkeypatch.setattr(p, "task", lambda _: {"state": "succeeded", "exit_confirmed": True})
    now += timedelta(minutes=1)
    ns.tick()
    ns.tick()
    assert len(calls) == 1 and calls[0]["arguments"]["csv"] == "x,y\n1,2\n"
    listed = ns.list()[0]
    assert listed["occurrences"][0]["end_confirmed"]
    ns.change(schedule["id"], {"revision": 1, "action": "pause"})
    now += timedelta(days=1)
    ns.tick()
    assert len(calls) == 1
    ns.change(schedule["id"], {"revision": 2, "action": "revoke"})
    with pytest.raises(PythonFailure):
        ns.change(schedule["id"], {"revision": 3, "action": "resume"})
    ns.tick()
    idle = Mock(side_effect=AssertionError("Idle history must not be polled"))
    monkeypatch.setattr(ns, "list", idle)
    ns.tick()
    idle.assert_not_called()


def test_saved_profile_increases_review_resources_without_changing_approved_authority(python_service):
    from spl.personal.workload_limits import profiles, current
    from .test_agents import approve, publish

    p = python_service
    s = p.service
    a = approve(s, publish(s))
    old = a["definition"]["budgets"].copy()
    v = current(s)
    v.update(source_bytes=65536, instructions_bytes=32768, tokens=1000000, steps=128)
    profiles(s, {"name": "Larger source review", "limits": v})
    assert current(s)["source_bytes"] == 65536 and s.agents.get(a["id"])["definition"]["budgets"] == old
    saved = p.save(source(source="def large(text: str) -> str:\n    # " + ("x" * 20000) + "\n    return text\n"))
    assert saved["state"] == "draft"


def test_continue_retains_completed_call_and_usage_and_requires_compatible_approval(python_service, monkeypatch):
    from .test_agents import approve, publish

    s = python_service.service
    a = approve(s, publish(s))
    r = s.agents._new_run(s.agents._pin(a), "work", caller={"kind": "owner"})
    r.update(state="budget_steps", end_confirmed=True, phase="model")
    r["usage"].update(steps=8, tool_calls=1, tokens=1000)
    r["messages"].extend(
        [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": "done", "type": "function", "function": {"name": "report", "arguments": "{}"}}],
            },
            {"role": "tool", "tool_call_id": "done", "content": '{"net":352}'},
        ]
    )
    r["trace"].append({"seq": 1, "type": "tool_result", "task_id": "completed-function", "at": s.agents.now()})
    s.agents._save(r)
    b = approve(
        s,
        s.agents.publish(
            {
                "operation_id": new_id(),
                "agent_id": a["id"],
                "definition": {**a["definition"], "budgets": {**a["definition"]["budgets"], "steps": 16}},
            }
        ),
    )
    assert [v["id"] for v in s.agents.continuation_choices(r)] == [b["id"]]
    monkeypatch.setattr(s.agents, "_launch", lambda _: None)
    resumed = s.agents.continue_run(
        r["id"], {"operation_id": new_id(), "expected_revision": r["revision"], "agent_version_id": b["id"]}
    )
    wire = s.agents._read(r["id"])
    assert (
        resumed["state"] == "queued"
        and wire["usage"]["steps"] == 8
        and wire["usage"]["tokens"] == 1000
        and wire["usage"]["tool_calls"] == 1
    )
    assert wire["messages"][-1]["tool_call_id"] == "done" and wire["trace"][0]["task_id"] == "completed-function"
    assert not s.local_python.list("tasks") and wire["budgets"]["steps"] == 16


def test_unconfirmed_end_has_no_continuation(python_service):
    from .test_agents import approve, publish

    s = python_service.service
    a = approve(s, publish(s))
    r = s.agents._new_run(s.agents._pin(a), "test", caller={"kind": "owner"})
    r.update(state="budget_tokens", end_confirmed=False, active={"kind": "native", "id": "uncertain"})
    assert not s.agents.continuation_ready(r)


def test_unknown_import_trial_retains_unknown_geometry_and_finite_memory(python_service):
    from spl.personal.local_ai import estimate, runtime_profile
    from spl.hardware import hardware

    p = {
        "id": "import-sample",
        "origin": "imported",
        "bytes": 1000,
        "kv_bytes_per_token": None,
        "quantization": "unknown",
        "compatibility_unknown": True,
    }
    f = estimate(runtime_profile(p, {"trial_memory_bytes": 2**30}), hardware())
    assert f["terms"]["kv_bytes"] is None and f["terms"]["resident_bytes"] == 2**30
    assert f["terms"]["resident_lower_bound_bytes"] == 2**30 and f["trial_reservation_bytes"] == 2**30
    assert "Trial" in f["capacity"]["status"]


def test_streamed_metadata_scalar_over_one_mib_is_not_a_file_or_tokenizer_limit():
    text = "x" * (1100000)
    rows = [
        ("general.architecture", 8, string("llama")),
        ("llama.context_length", 4, struct.pack("<I", 4096)),
        ("tokenizer.ggml.tokens", 9, struct.pack("<IQ", 8, 1) + string("a")),
        ("publisher.long_description", 8, string(text)),
    ]
    raw = (
        b"GGUF"
        + struct.pack("<IQQ", 3, 1, len(rows))
        + b"".join(string(k) + struct.pack("<I", t) + v for k, t, v in rows)
    )
    facts = gguf(io.BytesIO(raw), imported=True)
    assert facts["metadata"]["publisher.long_description"]["bytes"] == len(text) + 8
    assert facts["metadata"]["publisher.long_description"]["value"] is None


def test_closed_trial_diagnostic_does_not_expose_native_argv_or_credentials(tmp_path):
    from spl.personal.import_trials import load_failure

    (tmp_path / "stderr.log").write_text("argv --api-key do-not-disclose\nerror: unknown model architecture: example\n")
    server = Mock(directory=tmp_path)
    error = load_failure(server, {"metadata": {"architecture": "example"}}, {"release": "b12722"})
    assert (
        error.code == "model_architecture_unsupported"
        and "example" in error.public_message
        and "do-not-disclose" not in error.public_message
    )


def test_string_editor_keeps_mixed_line_endings_and_paste_exactly():
    import os
    import subprocess
    import json
    from pathlib import Path

    node = os.environ["SPL_NODE"]
    module = (Path(__file__).parents[2] / "src/spl/personal/console/local/string-editor.js").resolve().as_uri()
    js = (
        "import {editedText,pastedText} from "
        + json.dumps(module)
        + ";let x='head\\r\\n a,1\\n b,2\\r\\n';if(editedText(x,'head\\n a,7\\n b,2\\n')!=='head\\r\\n a,7\\n b,2\\r\\n')throw Error('mixed line endings changed');if(pastedText('',0,0,'a,b\\r\\n1,2\\r\\n')!=='a,b\\r\\n1,2\\r\\n')throw Error('paste changed');"
    )
    subprocess.run([node, "--input-type=module", "-e", js], check=True, capture_output=True, text=True)


def test_missing_generated_arguments_returns_bounded_repair_before_approval(python_service, monkeypatch):
    from .test_stage2_b8_agents import seed

    p = python_service
    _, r, call = seed(p, monkeypatch)
    s = p.service
    call["arguments"]["source"] = "def report(csv_text: str, definition: str) -> str:\n    return csv_text\n"
    call["arguments"]["arguments"] = {}
    r["calls"] = [call]
    s.agents._save(r)
    s.agents._tools(r["id"])
    wire = s.agents._read(r["id"])
    assert wire["pending"] is None and wire["state"] == "running" and wire["repairs"] == 1
    assert not any(t["type"] == "approval_requested" for t in wire["trace"]) and not p.list("tasks")
    assert "required property" in wire["messages"][-1]["content"]
    call["arguments"]["arguments"] = {"csv_text": "x,y\n1,2\n", "definition": "orders"}
    wire.update(calls=[call], tool_index=0, phase="tools")
    s.agents._save(wire)
    s.agents._tools(r["id"])
    pending = s.agents.status(r["id"])["pending"]
    assert pending["arguments"]["csv_text"] == "x,y\n1,2\n" and pending["source_digest"] and not p.list("tasks")


def test_official_saved_transcript_requires_only_chat_ready(python_service):
    s = python_service.service
    f = s.recipes.add("meeting-notes", {"operation_id": new_id()})
    f = s.local_python.approve(f["id"], {"operation_id": new_id(), "source_digest": f["source_digest"]})
    s.local_ai.models["qwen3.5-4b"] = {"state": "ready", "hash_verified": True, "placement": "host"}
    s.placements.choose(
        "llama.cpp",
        {"placement": "host", "risk_tier": "A", "confirmations": ["host_not_isolated"], "engine_version": "b12722"},
    )
    original = f["model_access"].copy()
    args = {"transcript": {"segments": [{"start": 0, "end": 1, "text": "Mira will send the draft by Friday."}]}}
    plan = s.local_python.model_calls.plan(f, args)
    assert [p["task"] for p in plan["profiles"]] == ["chat"] and plan["access"].get("tasks") == {}
    assert f["model_access"] == original and not s.task_models.list()
    with pytest.raises(PythonFailure):
        s.local_python.model_calls.plan(f, {"audio": "media:unprepared"})


def test_local_metadata_preview_does_not_impose_a_two_tib_file_ceiling(tmp_path, monkeypatch):
    import os
    from types import SimpleNamespace
    from spl.personal.model_import_source import inspect_local

    p = tmp_path / "large.gguf"
    rows = [
        ("general.architecture", 8, string("llama")),
        ("llama.context_length", 4, struct.pack("<I", 4096)),
        ("tokenizer.ggml.tokens", 9, struct.pack("<IQ", 8, 1) + string("a")),
    ]
    p.write_bytes(
        b"GGUF"
        + struct.pack("<IQQ", 3, 1, len(rows))
        + b"".join(string(k) + struct.pack("<I", t) + v for k, t, v in rows)
    )
    inode = p.stat().st_ino
    original = os.fstat

    def stat(fd):
        info = original(fd)
        if info.st_ino != inode:
            return info
        return SimpleNamespace(
            **{key: (3 << 40 if key == "st_size" else getattr(info, key)) for key in dir(info) if key.startswith("st_")}
        )

    monkeypatch.setattr(os, "fstat", stat)
    preview = inspect_local(str(p))
    assert preview["bytes"] == 3 << 40 and preview["metadata"]["metadata_bytes"] < 1000


@pytest.mark.parametrize("bad", [None, "not-a-date", "2026-12-07T10:00:00"])
def test_native_schedule_expiry_errors_are_actionable(python_service, bad):
    s = python_service.service
    ns = NativeSchedules(s)
    now = datetime.now(UTC)
    s.scheduler.clock = lambda: now
    b = {
        "operation_id": new_id(),
        "kind": "function",
        "entity": new_id(),
        "inputs": {},
        "timeout": 30,
        "calendar": {
            "kind": "once",
            "local_date": (now + timedelta(days=1)).date().isoformat(),
            "local_time": "12:00",
            "timezone": "UTC",
        },
        "expires_at": bad,
        "consent": True,
    }
    with pytest.raises(PythonFailure) as error:
        ns.save(b)
    assert error.value.code == "schedule_expiry" and error.value.status == 422


def test_native_schedule_unconfirmed_end_blocks_overlap_and_cancel_keeps_history(python_service, monkeypatch):
    p = python_service
    s = p.service
    f = p.save(source(source='def report() -> str:\n    return "ok"\n'))
    f = p.approve(f["id"], {"operation_id": new_id(), "source_digest": f["source_digest"]})
    ns = NativeSchedules(s)
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    s.scheduler.clock = lambda: now
    assert s.scheduler.acquire()
    b = {
        "operation_id": new_id(),
        "kind": "function",
        "entity": f["id"],
        "inputs": {},
        "timeout": 30,
        "calendar": {
            "kind": "daily",
            "start_date": now.date().isoformat(),
            "local_time": (now + timedelta(minutes=1)).strftime("%H:%M"),
            "timezone": "UTC",
            "end": {"kind": "count", "max_occurrences": 3},
        },
        "expires_at": (now + timedelta(days=3)).isoformat(),
        "consent": True,
    }
    saved = ns.save(b)
    calls = []
    runid = new_id()
    monkeypatch.setattr(p, "run", lambda value, **kw: calls.append(value) or {"id": runid, "state": "running"})
    monkeypatch.setattr(p, "task", lambda _: {"state": "outcome_unknown", "exit_confirmed": False})
    now += timedelta(minutes=1)
    ns.tick()
    now += timedelta(days=1)
    ns.tick()
    ns.tick()
    row = ns.list()[0]
    assert (
        len(calls) == 1
        and row["occurrences"][1]["state"] == "skipped_overlap"
        and not row["occurrences"][0]["end_confirmed"]
    )
    cancelled = []
    monkeypatch.setattr(p, "cancel", lambda entity: cancelled.append(entity))
    ns.change(saved["id"], {"revision": 1, "action": "cancel"})
    ns.tick()
    row = ns.list()[0]
    assert (
        cancelled == [runid]
        and row["paused"]
        and row["occurrences"][0]["run_id"] == runid
        and not row["occurrences"][0]["end_confirmed"]
    )
    ns.change(saved["id"], {"revision": 2, "action": "revoke"})
    now += timedelta(days=1)
    ns.tick()
    assert len(calls) == 1


def test_tool_and_output_schema_counts_follow_byte_budgets():
    from spl.personal.local_ai import checked_tools
    from spl.personal.inference_adapter import output_schema

    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {f"x{i}": {"type": "integer"} for i in range(65)},
        "required": [f"x{i}" for i in range(65)],
    }
    output_schema(schema, max_bytes=65536, max_depth=8)
    tools = [
        {
            "type": "function",
            "function": {
                "name": f"t{i}",
                "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
            },
        }
        for i in range(33)
    ]
    assert len(checked_tools(tools)) == 33


def test_saved_large_history_survives_profile_reduction_and_blocks_only_new_work(python_service, monkeypatch):
    from spl.personal.workload_limits import profiles, current

    s = python_service.service
    monkeypatch.setattr(s.local_ai, "model", lambda _: {"state": "ready"})
    chat = s.chats.create({"backend": "local", "model": "qwen3.5-4b"})
    text = "retained result " * 85000
    chat["messages"] = [
        {"id": new_id(), "role": "assistant", "state": "succeeded", "content": text, "end_confirmed": True}
    ]
    s.chats._save(chat)
    limits = current(s)
    limits["conversation_bytes"] = 1024
    profiles(s, {"name": "Small future turns", "limits": limits})
    assert s.chats.get(chat["id"])["messages"][0]["content"] == text
    with pytest.raises(PythonFailure) as error:
        s.chats.send(chat["id"], {"text": "next input"})
    assert (
        error.value.code == "chat_full"
        and s.chats.get(chat["id"])["messages"][0]["content"] == text
        and not s.chats.get(chat["id"])["active"]
    )
    from .test_agents import approve, publish

    a = approve(s, publish(s))
    run = s.agents._new_run(s.agents._pin(a), "saved work", caller={"kind": "owner"})
    run["messages"].append({"role": "tool", "content": "r" * 5300000})
    s.agents._save(run)
    assert len(s.agents._read(run["id"])["messages"][-1]["content"]) == 5300000


def test_continuation_reuses_repeated_completed_function_with_normalized_defaults(python_service, monkeypatch):
    from .test_agents import approve, publish
    from spl.personal.agents import tool_message

    p = python_service
    s = p.service
    f = p.save(source(source="def report(csv: str, rate: float = 0.1) -> str:\n    return csv\n"))
    f = p.approve(f["id"], {"operation_id": new_id(), "source_digest": f["source_digest"]})
    a = approve(
        s,
        publish(
            s, tools=[{"name": "report", "engine": "native", "function_ref": f["function_ref"], "approval": "ask"}]
        ),
    )
    r = s.agents._new_run(s.agents._pin(a), "report", caller={"kind": "owner"})
    r.update(state="budget_steps", phase="model", end_confirmed=True)
    r["usage"].update(steps=8, tool_calls=1, tokens=500)
    r["messages"].extend(
        [
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "done",
                        "type": "function",
                        "function": {"name": "report", "arguments": '{"csv":"a,b\\n1,2\\n"}'},
                    }
                ],
                "content": "",
            },
            tool_message(
                {"id": "done"},
                {"content": "saved result", "full_result_ref": {"kind": "FunctionTask", "id": "original-task"}},
            ),
        ]
    )
    s.agents._save(r)
    b = approve(
        s,
        s.agents.publish(
            {
                "operation_id": new_id(),
                "agent_id": a["id"],
                "definition": {**a["definition"], "budgets": {**a["definition"]["budgets"], "steps": 16}},
            }
        ),
    )
    monkeypatch.setattr(s.agents, "_launch", lambda _: None)
    s.agents.continue_run(
        r["id"], {"operation_id": new_id(), "expected_revision": r["revision"], "agent_version_id": b["id"]}
    )
    wire = s.agents._read(r["id"])
    wire.update(
        state="running",
        phase="tools",
        calls=[{"id": "new-call", "name": "report", "arguments": {"csv": "a,b\n1,2\n", "rate": 0.1}}],
        tool_index=0,
    )
    s.agents._save(wire)
    execute = Mock(side_effect=AssertionError("Completed effect replayed"))
    monkeypatch.setattr(s.agents, "_execute", execute)
    s.agents._tools(r["id"])
    wire = s.agents._read(r["id"])
    execute.assert_not_called()
    assert (
        wire["usage"]["tool_calls"] == 1
        and wire["pending"] is None
        and wire["messages"][-1]["tool_call_id"] == "new-call"
        and "saved result" in wire["messages"][-1]["content"]
    )
    assert wire["trace"][-1]["type"] == "tool_result_reused" and not p.list("tasks")


@pytest.mark.parametrize("kind", ["context_limit", "response_limit"])
def test_chat_continuation_uses_owner_saved_context_and_response_settings(python_service, monkeypatch, kind):
    from .test_agents import approve, publish

    s = python_service.service
    a = approve(s, publish(s))
    monkeypatch.setattr(s.local_ai, "model", lambda _: {"state": "ready"})
    chat = s.chats.create({"backend": "local", "model": "qwen3.5-4b", "agent_id": a["id"]})
    old = {**chat["settings"], "context_tokens": 512, "max_tokens": 32}
    r = s.agents._new_run(s.agents._pin(a), "test", caller={"kind": "owner"})
    r.update(
        state="failed",
        phase="model",
        end_confirmed=True,
        limit_reason={"kind": kind},
        chat_context={
            "conversation_id": chat["id"],
            "backend": "local",
            "settings": old,
            "system_prompt": "",
            "turn_start": 1,
            "budgets": r["budgets"],
        },
    )
    r["model_configuration"] = {k: old[k] for k in ("context_tokens", "run_on", "gpu_layers")}
    s.agents._save(r)
    chat["messages"] = [
        {
            "id": new_id(),
            "role": "assistant",
            "agent_run_id": r["id"],
            "content": "partial",
            "state": "failed",
            "end_confirmed": True,
        }
    ]
    chat["active"] = r["id"]
    chat["settings"] = {**old, "context_tokens": 8192, "max_tokens": 1024}
    s.chats._save(chat)
    assert any(v["id"] == a["id"] for v in s.agents.continuation_choices(r))
    monkeypatch.setattr(s.agents, "_launch", lambda _: None)
    s.agents.continue_run(
        r["id"], {"operation_id": new_id(), "expected_revision": r["revision"], "agent_version_id": a["id"]}
    )
    wire = s.agents._read(r["id"])
    assert (
        wire["chat_context"]["settings"]["context_tokens"] == 8192
        and wire["chat_context"]["settings"]["max_tokens"] == 1024
        and wire["model_configuration"]["context_tokens"] == 8192
    )
    assert s.chats._read(chat["id"])["active"] == r["id"]
    wire.update(state="succeeded", end_confirmed=True, answer="saved answer")
    s.agents._save(wire)
    projected = s.chats.get(chat["id"])["messages"][-1]
    assert projected["agent_version"] == a["version"] and projected["agent_version_id"] == a["id"]


def test_metadata_retention_memory_is_an_adjustable_resource_budget():
    from spl.personal.workload_limits import current

    rows = [
        ("general.architecture", 8, string("llama")),
        ("llama.context_length", 4, struct.pack("<I", 4096)),
        ("tokenizer.ggml.tokens", 9, struct.pack("<IQ", 8, 1) + string("a")),
    ]
    raw = (
        b"GGUF"
        + struct.pack("<IQQ", 3, 1, len(rows))
        + b"".join(string(k) + struct.pack("<I", t) + v for k, t, v in rows)
    )
    limits = current()
    limits["inspection_memory_bytes"] = 128
    with pytest.raises(ModelError) as error:
        gguf(io.BytesIO(raw), imported=True, limits=limits)
    assert "estimated retained metadata memory bytes" in error.value.public_message
    limits["inspection_memory_bytes"] = 1 << 20
    assert gguf(io.BytesIO(raw), imported=True, limits=limits)["context_tokens"] == 4096


def test_numeric_metadata_fields_observe_the_inspection_deadline(monkeypatch):
    import spl.personal.model_facts as facts

    rows = [("general.architecture", 8, string("llama"))] + [(f"x{i}", 4, struct.pack("<I", 1)) for i in range(1100)]
    raw = (
        b"GGUF"
        + struct.pack("<IQQ", 3, 1, len(rows))
        + b"".join(string(k) + struct.pack("<I", t) + v for k, t, v in rows)
    )
    clock = iter([0.0, 0.0, 0.0, 6.0])
    monkeypatch.setattr(facts.time, "monotonic", lambda: next(clock, 6.0))
    with pytest.raises(ModelError) as error:
        gguf(io.BytesIO(raw), imported=True)
    assert "inspection seconds" in error.value.public_message


def test_pinning_uses_catalog_identity_without_hardware_or_fit_scan(python_service, monkeypatch):
    from .test_agents import approve, publish

    s = python_service.service
    a = approve(s, publish(s))
    scan = Mock(side_effect=AssertionError("Pinning must not scan hardware and every model fit"))
    monkeypatch.setattr(s.local_ai, "catalog", scan)
    pinned = s.agents._pin(a)
    assert pinned["catalog_digest"] == s.local_ai.digest
    scan.assert_not_called()


def test_chat_draft_above_old_frontend_limit_is_saved(python_service):
    s = python_service.service
    text = "line\r\n" * 7000
    saved = s.scheduler.input("chat-large-text", {"expected_revision": 0, "text": text})
    assert saved["text"] == text and s.scheduler.input("chat-large-text")["text"] == text


def test_large_chat_draft_reaches_revisioned_store(tmp_path):
    import os
    import subprocess
    from pathlib import Path

    module = (Path(__file__).parents[2] / "src/spl/personal/console/local/chat-drafts.js").resolve().as_uri()
    js = """import assert from 'node:assert/strict';import {ChatDrafts} from %s;
 const text='line\\r\\n'.repeat(7000),calls=[];
 const screen={current:{id:'qa'},client:{session:{installation_id:'qa'},call:async(path,options)=>{calls.push(options);return options?{revision:1}:{text:'',revision:0};}},h:{route:()=>''}};
 const drafts=new ChatDrafts(screen),row=drafts.record('chat-qa-text');row.text=text;row.dirty=true;
 await drafts.save(row);assert.equal(calls.length,2);assert.equal(calls[1].body.text,text);assert.equal(row.revision,1);assert.equal(row.error,'');assert.equal(row.dirty,false);drafts.dispose();
 """ % __import__("json").dumps(module)
    subprocess.run(
        [os.environ["SPL_NODE"], "--input-type=module", "-e", js], check=True, capture_output=True, text=True
    )


def test_continuation_keeps_selected_version_across_busy_render():
    import os
    import subprocess
    import json
    from pathlib import Path

    module = (Path(__file__).parents[2] / "src/spl/personal/console/local/agents.js").resolve().as_uri()
    js = """import assert from 'node:assert/strict';import {AgentScreen} from %s;
 let selected='reviewed-version',posted;globalThis.document={getElementById:()=>({value:selected})};
 const screen=new AgentScreen({call:async(path,options)=>{posted=options.body;},isSessionLoss:()=>false},{owner:()=>1,owns:()=>true,render:()=>{selected='default-version';},route:()=> 'agent-run/qa'});
 screen.run={revision:7};screen.enter=async()=>{};await screen.action('continue','qa');assert.equal(posted.agent_version_id,'reviewed-version');assert.equal(posted.expected_revision,7);assert.equal(screen.error,'');
 """ % json.dumps(module)
    subprocess.run(
        [os.environ["SPL_NODE"], "--input-type=module", "-e", js], check=True, capture_output=True, text=True
    )


def test_reuse_inputs_saves_before_leaving_task():
    import os
    import subprocess
    import json
    from pathlib import Path

    module = (Path(__file__).parents[2] / "src/spl/personal/console/local/python.js").resolve().as_uri()
    js = """import assert from 'node:assert/strict';import {PythonScreen} from %s;
 let stored=false,navigated=false;const values={csv:'a,b\\r\\n1,2\\n'},b={};
 const screen=Object.create(PythonScreen.prototype);Object.assign(screen,{client:{call:async()=>({solution_id:'csv',arguments:values}),isSessionLoss:()=>false},h:{owner:()=>1,owns:()=>true,render:()=>{},open:route=>{assert.equal(stored,true);assert.equal(route,'home');navigated=true;}},tasks:[{id:'run',solution_id:'csv'}],solutions:[{id:'csv'}],buffer:()=>b,select:()=>{},saveRunDraft:async()=>{await Promise.resolve();assert.deepEqual(b.values,values);stored=true;}});
 await screen.action('edit','run');assert.equal(navigated,true);assert.equal(screen.error,'');
 """ % json.dumps(module)
    subprocess.run(
        [os.environ["SPL_NODE"], "--input-type=module", "-e", js], check=True, capture_output=True, text=True
    )


@pytest.mark.asyncio
async def test_native_version_picker_can_read_older_approved_versions(python_service):
    from .test_agents import approve, publish
    from .test_local_control import login
    from spl.personal.local_auth import LocalAuth
    from spl.personal.control import create_local_app

    s = python_service.service
    a = approve(s, publish(s))
    b = approve(
        s,
        s.agents.publish(
            {
                "operation_id": new_id(),
                "agent_id": a["id"],
                "definition": {**a["definition"], "budgets": {**a["definition"]["budgets"], "steps": 16}},
            }
        ),
    )
    f = python_service.save(source())
    f = python_service.approve(f["id"], {"operation_id": new_id(), "source_digest": f["source_digest"]})
    g = python_service.save(source(source="def result() -> int:\n    return 17\n"), function_id=f["function_id"])
    g = python_service.approve(g["id"], {"operation_id": new_id(), "source_digest": g["source_digest"]})
    auth = LocalAuth(s.store.installation_id, new_id(), "http://127.0.0.1:18903")
    app = create_local_app(s, auth)
    client, headers = await login(app, auth)
    heads = (await (await client.get("/personal/v1/agents", headers=headers)).get_json())["data"]
    all_versions = (await (await client.get("/personal/v1/agents?versions=all", headers=headers)).get_json())["data"]
    assert [v["id"] for v in heads] == [b["id"]] and {v["id"] for v in all_versions} == {a["id"], b["id"]}
    functions = (await (await client.get("/personal/v1/functions?versions=all", headers=headers)).get_json())["data"]
    assert {v["id"] for v in functions} == {f["id"], g["id"]}
    heads = (await (await client.get("/personal/v1/functions", headers=headers)).get_json())["data"]
    assert [v["id"] for v in heads] == [g["id"]]
