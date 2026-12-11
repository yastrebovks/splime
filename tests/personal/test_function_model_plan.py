import pytest
from spl.personal.validation import new_id
from spl.personal.local_python.service import PythonFailure
from .test_local_python import python_service as python_service, source


def test_function_plan_is_read_only_exact_and_stale_plan_refuses_before_environment(python_service, monkeypatch):
    p = python_service
    s = p.service
    model = "whisper-base"
    access = {
        "tasks": {"asr.transcribe": {"profiles": ["auto"], "max_calls": 1, "max_audio_seconds": 120}},
        "max_calls": 1,
        "max_tokens": 4096,
    }
    saved = p.save({**source(source="def transcribe(audio: str) -> str:\n    return audio\n"), "model_access": access})
    saved = p.approve(saved["id"], {"operation_id": new_id(), "source_digest": saved["source_digest"]})
    s.local_ai.models[model] = {"state": "ready", "hash_verified": True, "placement": "host"}
    choice = {"placement": "host", "risk_tier": "A", "confirmations": ["host_not_isolated"], "engine_version": "v1.9.6"}
    s.placements.choose("whisper.cpp", choice)
    plan = p.model_calls.plan(saved)
    assert len(plan["profiles"]) == 1 and plan["profiles"][0]["id"] == model
    assert plan["profiles"][0]["task"] == "asr.transcribe" and plan["profiles"][0]["placement"] == "host"
    assert (
        plan["access"]["tasks"]["asr.transcribe"]["profiles"] == [model]
        and not p.model_calls.scopes
        and not s.task_models.list()
    )
    s.placements.choose("whisper.cpp", choice)
    assert p.model_calls.plan(saved)["digest"] != plan["digest"]
    monkeypatch.setattr(
        p.environment, "function", lambda _: pytest.fail("Changed plan reached environment preparation")
    )
    with pytest.raises(PythonFailure) as error:
        p.run(
            {
                "operation_id": new_id(),
                "solution_id": saved["id"],
                "arguments": {"audio": "unchanged input"},
                "timeout_seconds": 30,
                "model_plan_digest": plan["digest"],
            }
        )
    assert error.value.code == "function_model_plan_changed" and not p.list("tasks")
