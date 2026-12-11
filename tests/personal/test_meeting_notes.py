"""The official recipe chunks hour-long text using the approved context."""

import json
from pathlib import Path
import sys
from types import SimpleNamespace

from spl.personal.recipes.meeting_notes import meeting_notes


def test_hour_text_uses_pinned_approved_profile_and_bounded_compact_prompts(monkeypatch):
    calls = []

    def generate(prompt, *, schema, profile, max_tokens, thinking):
        assert thinking == "off"
        assert profile == "approved-other-model"
        assert len(prompt.encode()) <= 4096 - 1024 - 512
        assert "<transcript>" not in prompt and '"segments"' not in prompt
        calls.append(prompt)
        line = next(line for line in prompt.splitlines() if line.startswith("Source "))
        source_id = int(line.split(" ")[1])
        quote = line.split(": ", 1)[1]
        return {
            "facts": [
                {
                    "kind": "event",
                    "text": "The team reviewed the plan.",
                    "source": source_id,
                    "quote": quote,
                    "owner": "",
                    "owner_quote": "",
                    "deadline": "",
                }
            ]
        }

    models = SimpleNamespace(
        chat_info=lambda: {
            "profile_id": "approved-other-model",
            "configuration": {"context_tokens": 4096},
            "max_prompt_bytes": 8192,
        },
        generate=generate,
    )
    monkeypatch.setitem(sys.modules, "splime_task", SimpleNamespace(client=SimpleNamespace(models=models)))
    fixture = Path(__file__).parents[2] / "qa/golden/fixtures/task-models/meeting-hour.json"
    transcript = json.loads(fixture.read_text())
    result = meeting_notes(transcript=transcript)
    assert result["transcript"] == transcript and set(result["notes"]) == {"summary", "decisions", "actions"}
    assert 2 < len(calls) <= 64 and "[00:00] Alex (S1):" in calls[0]
    assert max(sum(line.startswith("Source ") for line in prompt.splitlines()) for prompt in calls) <= 12
    source_ids = [
        int(line.split(" ")[1]) for prompt in calls for line in prompt.splitlines() if line.startswith("Source ")
    ]
    assert source_ids == list(range(1, 721))  # every fixture sentence reaches exactly one call
    assert result["notes"]["summary"] and result["notes_evidence"]


def test_auto_chat_capability_exposes_only_approved_pinned_metadata():
    from spl.model_client import ModelClient, TaskTransport, ModelGenerationError
    import pytest

    context = {
        "chat_profile": "selected",
        "chat_profiles": {"selected": {"profile_id": "selected", "configuration": {"context_tokens": 8192}}},
    }
    client = ModelClient(transport=TaskTransport(context))
    info = client.chat_info()
    info["configuration"]["context_tokens"] = 1
    assert client.chat_info()["configuration"]["context_tokens"] == 8192
    with pytest.raises(ModelGenerationError):
        client.chat_info("not-approved")


def test_auto_chat_selects_only_ready_profiles_within_function_approval(monkeypatch):
    from spl.personal.model_task_calls import pin_access
    from spl.personal.local_python.service import PythonFailure
    import pytest

    profiles = [
        {
            "id": p,
            "state": "ready",
            "ready_tasks": ["chat"],
            "tasks": {"chat": {}},
            "fit": {"status": "Fits"},
            "recommended_rank": {"16gb": rank},
        }
        for p, rank in [("approved", 2), ("outside", 1)]
    ]
    monkeypatch.setattr("spl.personal.task_catalog.ready_candidates", lambda service: (profiles, 16 << 30))
    service = SimpleNamespace(experience=SimpleNamespace(preferences=lambda: {}))
    assert pin_access(service, {"profiles": ["approved"], "calls": 64, "tokens": 262144})["chat_profile"] == "approved"
    assert pin_access(service, {"profiles": ["auto"], "calls": 64, "tokens": 262144})["profiles"] == ["outside"]
    monkeypatch.setattr("spl.personal.task_catalog.ready_candidates", lambda service: ([], 16 << 30))
    with pytest.raises(PythonFailure):
        pin_access(service, {"profiles": ["auto"], "calls": 64, "tokens": 262144})


def test_approved_auto_is_not_treated_as_a_catalog_profile_in_resource_presets(python_service):
    from .test_local_python import source
    from uuid import uuid4

    p = python_service
    f = p.save(source(model_access={"profiles": ["auto"], "calls": 64, "tokens": 262144}))
    p.approve(f["id"], {"operation_id": str(uuid4()), "source_digest": f["source_digest"]})
    assert isinstance(p.service.local_ai.selected_demands(), list)


from .test_local_python import python_service as python_service


def test_auto_chat_uses_personal_cpu_memory_limit_before_ranking_ready_models(python_service, monkeypatch):
    from spl.personal.model_task_calls import pin_access

    service = python_service.service
    owner = service.local_ai
    limits = {**service.host.policy()["limits"], "memory_cap_bytes": 8 << 30, "gpu_use": "off"}
    monkeypatch.setattr(service.host, "policy", lambda: {"limits": limits})
    for profile in ("qwen3.5-4b", "qwen3.6-35b-a3b"):
        owner.models[profile] = {"state": "ready", "hash_verified": True}
    value = pin_access(service, {"profiles": ["auto"], "calls": 64, "tokens": 262144})
    assert value["profiles"] == ["qwen3.5-4b"] and value["chat_profile"] == "qwen3.5-4b"


def test_recipe_omits_inferred_timing_instead_of_presenting_it_as_stated(monkeypatch):
    models = SimpleNamespace(
        chat_info=lambda: {
            "profile_id": "approved",
            "configuration": {"context_tokens": 8192},
            "max_prompt_bytes": 8192,
        },
        generate=lambda *a, **k: {
            "facts": [
                {
                    "kind": "action",
                    "text": "Schedule the follow-up",
                    "source": 1,
                    "quote": "We will meet after review.",
                    "owner": "",
                    "owner_quote": "",
                    "deadline": "Tuesday at 10",
                }
            ]
        },
    )
    monkeypatch.setitem(sys.modules, "splime_task", SimpleNamespace(client=SimpleNamespace(models=models)))
    result = meeting_notes(
        transcript={"language": "en", "segments": [{"start": 0, "end": 2, "text": "We will meet after review."}]},
        notes_language="en",
    )
    assert result["notes"]["actions"] == ["Schedule the follow-up"]
    assert result["notes_warnings"] and "Tuesday" not in str(result["notes"])


def test_deadline_must_belong_to_action_source_sentence_not_adjacent_event(monkeypatch):
    seen = []

    def generate(prompt, **options):
        seen.append((prompt, options))
        return {
            "facts": [
                {
                    "kind": "event",
                    "text": "The team will meet on Friday at 09:30.",
                    "source": 1,
                    "quote": "The team will meet on Friday at 09:30.",
                    "owner": "",
                    "owner_quote": "",
                    "deadline": "",
                },
                {
                    "kind": "action",
                    "text": "Prepare the report.",
                    "source": 2,
                    "quote": "Alice will prepare the report.",
                    "owner": "Alice",
                    "owner_quote": "Alice",
                    "deadline": "Friday at 09:30",
                },
                {
                    "kind": "action",
                    "text": "Check the copy by Monday.",
                    "source": 3,
                    "quote": "Ben will check the copy by Monday.",
                    "owner": "Ben",
                    "owner_quote": "Ben",
                    "deadline": "by Monday",
                },
                {
                    "kind": "decision",
                    "text": "Schedule the next meeting after the check.",
                    "source": 4,
                    "quote": "Schedule the next meeting after the check.",
                    "owner": "",
                    "owner_quote": "",
                    "deadline": "",
                },
            ]
        }

    models = SimpleNamespace(
        chat_info=lambda: {
            "profile_id": "approved",
            "configuration": {"context_tokens": 8192},
            "max_prompt_bytes": 8192,
        },
        generate=generate,
    )
    monkeypatch.setitem(sys.modules, "splime_task", SimpleNamespace(client=SimpleNamespace(models=models)))
    transcript = {
        "language": "en",
        "segments": [
            {
                "start": 0,
                "end": 10,
                "text": "The team will meet on Friday at 09:30. Alice will prepare the report. Ben will check the copy by Monday. Schedule the next meeting after the check.",
            }
        ],
    }
    original = json.loads(json.dumps(transcript))
    result = meeting_notes(transcript=transcript)
    assert len(seen) == 1 and result["transcript"] == original and transcript == original
    assert result["notes"]["summary"] == "The team will meet on Friday at 09:30."
    assert result["notes"]["actions"] == [
        "Alice: Prepare the report.",
        "Ben: Check the copy by Monday. (source timing: «by Monday»)",
    ]
    assert result["notes"]["decisions"] == ["Schedule the next meeting after the check."]
    assert result["notes_evidence"][1]["source_id"] == 2 and result["notes_evidence"][1]["deadline"] == ""
    assert result["notes_warnings"]


def test_untranslated_or_unanchored_claim_is_not_presented_as_fact(monkeypatch):
    models = SimpleNamespace(
        chat_info=lambda: {
            "profile_id": "approved",
            "configuration": {"context_tokens": 8192},
            "max_prompt_bytes": 8192,
        },
        generate=lambda *a, **k: {
            "facts": [
                {
                    "kind": "action",
                    "text": "Проверить копию.",
                    "source": 1,
                    "quote": "Ben will check the copy.",
                    "owner": "Ben",
                    "owner_quote": "Ben",
                    "deadline": "",
                },
                {
                    "kind": "event",
                    "text": "The check is complete.",
                    "source": 1,
                    "quote": "The check is complete.",
                    "owner": "",
                    "owner_quote": "",
                    "deadline": "",
                },
            ]
        },
    )
    monkeypatch.setitem(sys.modules, "splime_task", SimpleNamespace(client=SimpleNamespace(models=models)))
    result = meeting_notes(
        transcript={"language": "en", "segments": [{"start": 0, "end": 2, "text": "Ben will check the copy."}]},
        notes_language="en",
    )
    assert result["notes"] == {"summary": "", "decisions": [], "actions": []}
    assert result["notes_warnings"] and result["notes_evidence"] == []


def test_incomplete_source_abstention_omits_even_a_quoted_invented_predicate(monkeypatch):
    calls = []

    def generate(prompt, **options):
        from spl.personal.inference_adapter import output_schema

        output_schema(options["schema"])
        assert options["thinking"] == "on" and options["max_tokens"] == 2048
        calls.append(prompt)
        return {
            "unclear_sources": [1],
            "facts": [
                {
                    "kind": "event",
                    "text": "Команда представила отчет вчера.",
                    "source": 1,
                    "quote": "Yesterday the team the report.",
                    "owner": "",
                    "owner_quote": "",
                    "deadline": "",
                },
                {
                    "kind": "action",
                    "text": "Анна подготовит отчет.",
                    "source": 2,
                    "quote": "Anna will prepare the report.",
                    "owner": "Анна",
                    "owner_quote": "Anna",
                    "deadline": "",
                },
            ],
        }

    models = SimpleNamespace(
        chat_info=lambda: {
            "profile_id": "approved",
            "configuration": {"context_tokens": 8192},
            "max_prompt_bytes": 8192,
        },
        generate=generate,
    )
    monkeypatch.setitem(sys.modules, "splime_task", SimpleNamespace(client=SimpleNamespace(models=models)))
    transcript = {
        "language": "en",
        "segments": [
            {"start": 0, "end": 2, "text": "Yesterday the team the report."},
            {"start": 2, "end": 4, "text": "Anna will prepare the report."},
        ],
    }
    result = meeting_notes(transcript=transcript, notes_language="ru")
    assert len(calls) == 1 and result["transcript"] == transcript and result["notes"]["summary"] == ""
    assert result["notes"]["actions"] == ["Анна: Анна подготовит отчет."]
    assert [fact["source_id"] for fact in result["notes_evidence"]] == [2]
    assert any("Source 1 is incomplete" in warning for warning in result["notes_warnings"])


def test_short_notes_share_unused_context_with_complete_answer_and_reasoning(monkeypatch):
    calls = []

    def generate(prompt, **options):
        calls.append((prompt, options))
        return {"unclear_sources": [1], "facts": []}

    models = SimpleNamespace(
        chat_info=lambda: {
            "profile_id": "approved",
            "configuration": {"context_tokens": 4096},
            "max_prompt_bytes": 8192,
        },
        generate=generate,
    )
    monkeypatch.setitem(sys.modules, "splime_task", SimpleNamespace(client=SimpleNamespace(models=models)))
    result = meeting_notes(
        transcript={"language": "en", "segments": [{"start": 0, "end": 1, "text": "Yesterday the team the report."}]}
    )
    assert len(calls) == 1 and calls[0][1]["max_tokens"] == 2048 and calls[0][1]["thinking"] == "on"
    assert len(calls[0][0].encode()) <= 4096 - 512
    assert result["notes"]["summary"] == "" and result["notes_warnings"]


def test_compact_facts_omit_empty_fields_but_never_omit_owner_grounding(monkeypatch):
    def generate(prompt, **options):
        from jsonschema import Draft202012Validator

        result = {
            "unclear_sources": [],
            "facts": [
                {
                    "kind": "event",
                    "text": "The team will meet Friday.",
                    "source": 1,
                    "quote": "The team will meet Friday.",
                },
                {"kind": "action", "text": "Check the copy.", "source": 2, "quote": "We will check the copy."},
                {
                    "kind": "action",
                    "text": "Prepare the report.",
                    "source": 3,
                    "quote": "Anna will prepare the report.",
                    "owner": "Anna",
                },
            ],
        }
        Draft202012Validator(options["schema"]).validate(result)
        return result

    models = SimpleNamespace(
        chat_info=lambda: {
            "profile_id": "approved",
            "configuration": {"context_tokens": 4096},
            "max_prompt_bytes": 8192,
        },
        generate=generate,
    )
    monkeypatch.setitem(sys.modules, "splime_task", SimpleNamespace(client=SimpleNamespace(models=models)))
    transcript = {
        "language": "en",
        "segments": [
            {
                "start": 0,
                "end": 6,
                "text": "The team will meet Friday. We will check the copy. Anna will prepare the report.",
            },
            *({"start": i + 6, "end": i + 7, "text": "The review is complete."} for i in range(6)),
        ],
    }
    result = meeting_notes(transcript=transcript)
    assert result["notes"]["summary"] == "The team will meet Friday."
    assert result["notes"]["actions"] == ["Check the copy."]
    assert result["notes_evidence"][1]["owner"] == result["notes_evidence"][1]["deadline"] == ""
    assert any("unsupported assignment" in warning for warning in result["notes_warnings"])
