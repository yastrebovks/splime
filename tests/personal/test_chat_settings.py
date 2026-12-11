"""Iteration 2: closed sampling options and safe per-conversation runtime changes."""

from types import SimpleNamespace
from copy import deepcopy
import pytest
from .test_local_python import python_service as python_service
from spl.personal.chat_settings import checked_settings, defaults, runtime_plan
from spl.personal.local_ai import completion_options
from spl.personal.generation_identity import resolved
from spl.personal.local_python.service import PythonFailure


def test_sampling_reaches_the_native_options_without_silent_loss():
    value = {
        "temperature": 0.2,
        "top_p": 0.9,
        "top_k": 30,
        "min_p": 0.05,
        "repeat_penalty": 1.1,
        "presence_penalty": 0.3,
        "frequency_penalty": 0.4,
        "seed": 42,
        "stop": ["END"],
    }
    assert all(completion_options(value, [])[k] == v for k, v in value.items())


@pytest.mark.parametrize(
    "bad",
    [
        {"temperature": float("nan")},
        {"top_k": 1.2},
        {"min_p": 2},
        {"seed": True},
        {"stop": [""]},
        {"run_on": "surprise"},
        {"context_tokens": 99999999},
    ],
)
def test_settings_refuse_unsupported_or_unbounded_values(bad):
    with pytest.raises(PythonFailure):
        checked_settings(bad, {"context_tokens": 32768}, "local")


def test_defaults_are_bounded_and_publisher_recommendations_win():
    p = {"context_tokens": 32768, "recommended_sampling": {"temperature": 0.6, "top_p": 0.95}}
    s = defaults(p, "local")
    assert s["temperature"] == 0.6 and s["max_tokens"] > 1024 and s["max_tokens"] < s["context_tokens"]
    assert s["run_on"] == "auto"


def test_remote_subset_never_promises_llama_specific_controls():
    s = defaults({}, "remote")
    assert not {"top_k", "min_p", "repeat_penalty", "run_on", "gpu_layers", "thinking"} & s.keys()
    with pytest.raises(PythonFailure):
        checked_settings({"gpu_layers": 2}, {}, "remote")


def test_runtime_plan_reuses_fit_and_warns_before_reloading_a_held_model():
    profile = {
        "id": "fixture",
        "bytes": 2 << 30,
        "kv_bytes_per_token": 1024,
        "quantization": "Q4_K_M",
        "layers": 32,
        "context_tokens": 32768,
    }
    host = {"memory": {"total_bytes": 16 << 30, "available_bytes": 8 << 30}, "gpus": []}
    ai = SimpleNamespace(
        profile=lambda _: profile,
        hardware_view=lambda: host,
        loaded={"profile_id": "fixture", "context_tokens": 4096, "backend": "CPU", "load_seconds": 2},
        slots=[{"busy": False}],
    )
    ai.owner = SimpleNamespace(pinned=lambda _: True)
    limits = {"model_slots": 1, "gpu_device": -1, "memory_cap_bytes": 8 << 30, "os_reserve_bytes": 2 << 30}
    resources = {
        "policy": {"limits": limits},
        "inventory": {
            "hardware": {"physical_memory_bytes": 16 << 30},
            "readings": {"available_memory": {"value": 8 << 30}},
        },
    }
    zero = lambda: {"memory_bytes": 0, "cpu_millicores": 0, "processes": 0}
    service = SimpleNamespace(
        local_ai=SimpleNamespace(runtime_for=lambda _: ai, reservation=zero),
        local_python=SimpleNamespace(usage=zero),
        host=SimpleNamespace(policy=lambda: {"limits": limits}, resources=lambda: resources),
    )
    plan = runtime_plan(service, "fixture", {**defaults(profile, "local"), "context_tokens": 8192})
    assert plan["requires_reload"] and plan["blocked"] and plan["memory_bytes"] > profile["bytes"]
    assert "reloading" in plan["notice"] and "Agent" in plan["reason"]
    assert plan["memory_assessment"]["limits"]["Personal memory limit"] == 8 << 30


def test_reusing_a_model_releases_the_pin_lock_before_reading_runtime(python_service, monkeypatch):
    python_service.service.placements.choose(
        "llama.cpp",
        {
            "placement": "host",
            "risk_tier": "A",
            "engine_version": "b12722",
            "confirmations": ["host_not_isolated"],
            "scope": "engine",
        },
    )
    ai = python_service.service.local_ai.runtime_for("qwen3.5-4b")
    config = {"context_tokens": 4096, "run_on": "auto", "gpu_layers": -1}
    ai.loaded = {
        "profile_id": "qwen3.5-4b",
        "state": "loaded",
        "context_tokens": 4096,
        "configuration": config,
        "model_identity": resolved(ai.profile("qwen3.5-4b")),
    }

    def runtime():
        assert not ai.owner.pin_lock._is_owned(), (
            "Runtime reads Store; holding pin_lock here inverts Agent maintenance lock order."
        )
        return {"reused": True}

    monkeypatch.setattr(ai, "runtime", runtime)
    try:
        assert ai._load({"profile_id": "qwen3.5-4b", "configuration": config}) == {"reused": True}
    finally:
        ai.loaded = None


@pytest.mark.parametrize("allowance", [122, 123])
def test_preset_budget_reserves_tokenized_instructions_and_input_before_dispatch(
    python_service, monkeypatch, allowance
):
    import spl.personal.local_ai as local_ai
    from spl.personal.validation import new_id

    s = python_service.service
    monkeypatch.setattr(s.local_ai, "model", lambda _: {"state": "ready"})
    chat = s.chats.create({"backend": "local", "model": "qwen3.5-4b", "system_prompt": "Preserve all CSV rows."})
    hooks = {}
    generation = {
        "id": new_id(),
        "profile_id": chat["model"],
        "state": "queued",
        "text": "",
        "request_end_confirmed": False,
    }

    def accept(payload, **kwargs):
        hooks.update(kwargs)
        kwargs["on_accepted"](generation)
        return generation

    monkeypatch.setattr(s.local_ai, "chat", accept)
    monkeypatch.setattr(s.local_ai, "generation", lambda _: deepcopy(generation))
    monkeypatch.setattr(s.chats, "settings", lambda _: {"plan": {}})
    observed = []

    def count(ai, payload):
        observed.append(payload["messages"])
        return 123

    monkeypatch.setattr(local_ai, "count_prompt", count)
    maximum = chat["settings"]["max_tokens"]
    s.chats.send(chat["id"], {"text": "α,1\r\nβ,2"}, token_limit=maximum + allowance)
    payload = {"messages": s.chats._messages(s.chats._read(chat["id"])), "tools": []}
    if allowance == 122:
        with pytest.raises(PythonFailure) as error:
            hooks["prepare_messages"](SimpleNamespace(loaded={"context_tokens": 4096}), payload)
        assert error.value.code == "preset_token_budget" and str(maximum + 123) in error.value.public_message
    else:
        hooks["prepare_messages"](SimpleNamespace(loaded={"context_tokens": 4096}), payload)
        assert s.chats._read(chat["id"])["messages"][-1]["token_reservation"] == maximum + 123
    assert observed[-1][0]["content"] == "Preserve all CSV rows." and observed[-1][-1]["content"] == "α,1\r\nβ,2"
    generation.update(state="cancelled", request_end_confirmed=True)
    assert s.chats.get(chat["id"])["active"] is None


def test_configuration_conflict_waits_for_existing_work_under_the_original_finite_queue_budget(
    python_service, monkeypatch
):
    s = python_service.service
    ai = s.local_ai.runtime_for("qwen3.5-4b")
    attempts = []
    reasons = []

    def load(value, **kwargs):
        attempts.append(value)
        if len(attempts) < 3:
            raise PythonFailure(
                "model_configuration_busy", 409, "Another chat is generating; its accepted context stays in force."
            )
        return {"reused": False, "context_tokens": 8192}

    monkeypatch.setattr(ai, "_load", load)
    assert (
        ai.load({"profile_id": "qwen3.5-4b"}, queue_seconds=1, on_resource_wait=reasons.append)["context_tokens"]
        == 8192
    )
    assert len(attempts) == 3 and len(reasons) == 1
    attempts.clear()

    def blocked(value, **kwargs):
        raise PythonFailure("model_configuration_busy", 409, "Another chat is generating.")

    monkeypatch.setattr(ai, "_load", blocked)
    with pytest.raises(PythonFailure) as error:
        ai.load({"profile_id": "qwen3.5-4b"}, queue_seconds=0.1)
    assert error.value.code == "model_queue_timeout"
