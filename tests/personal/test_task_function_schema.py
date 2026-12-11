"""Literal task schemas narrow approved Function inputs without executing code."""

import json
from pathlib import Path
import pytest
from jsonschema import Draft202012Validator
from spl.personal.source_signature import inspect_source
from spl.personal.recipes import manifest, CATALOG
from spl.personal.validation import new_id
from spl.personal.local_python.service import PythonFailure
from .test_local_python import python_service as python_service, source


def signature(text):
    return inspect_source({"text": text, "entrypoint": None})["functions"][0]


def test_annotated_schema_is_literal_local_and_intersects_the_python_type(tmp_path):
    marker = tmp_path / "must-not-execute"
    source = f'from typing import Annotated\nopen({str(marker)!r}, "w").write("unsafe")\ndef task(value: Annotated[str, {{"json_schema":{{"maxLength":8,"format":"media-ref"}}}}]):\n return value\n'
    inspected = signature(source)
    schema = inspected["input_schema"]
    assert inspected["supported"] and not marker.exists()
    check = Draft202012Validator(schema)
    assert check.is_valid({"value": "media:x"}) and not check.is_valid({"value": "x" * 9})
    assert not check.is_valid({"value": 42}) and schema["properties"]["value"]["format"] == "media-ref"


@pytest.mark.parametrize(
    "metadata",
    [
        '{"json_schema":{"$ref":"https://example.test/schema"}}',
        '{"json_schema":{"properties":{"x":{"$dynamicRef":"file:///private/schema"}}}}',
        '{"json_schema":{"type":"invented"}}',
        '__import__("os").environ',
    ],
)
def test_invalid_or_executable_schema_annotation_is_unsupported(metadata):
    result = signature("def task(value: Annotated[dict, " + metadata + "]):\n return value\n")
    assert not result["supported"] and result["diagnostic"]


def test_meeting_notes_declares_segments_and_bounds_before_any_dispatch():
    entry = next(e for e in CATALOG if e["id"] == "meeting-notes")
    recipe = manifest(entry)
    inspected = signature(recipe["source"])
    assert inspected["supported"]
    schema = inspected["input_schema"]["properties"]["transcript"]
    check = Draft202012Validator(schema)
    assert check.is_valid(None) and check.is_valid({"segments": [{"start": 0, "end": 1, "text": "Fixture"}]})
    assert not check.is_valid({"speakers": ["Anna", "Bob"]})
    assert not check.is_valid({"segments": [{"speaker": "Anna", "text": "Missing timestamps"}]})
    assert not check.is_valid({"segments": [{"start": 0, "end": 1, "text": "x" * 32769}]})
    assert schema["x-advanced"] is True


def test_new_recipe_schema_requires_new_approval_and_refuses_bad_transcript_before_environment(
    python_service, monkeypatch
):
    service = python_service.service
    previous = python_service.save(
        source(source="def meeting_notes(transcript: dict | None = None):\n return transcript\n"),
        _generated_by={"name": "splime-official", "recipe_id": "meeting-notes", "source_sha256": "old"},
    )
    previous = python_service.approve(
        previous["id"], {"operation_id": new_id(), "source_digest": previous["source_digest"]}
    )
    updated = service.recipes.add("meeting-notes", {"operation_id": new_id()})
    assert updated["state"] == "draft" and updated["version"] > previous["version"]
    assert python_service.functions.get(previous["id"])["state"] == "approved"
    assert updated["source_digest"] != previous["source_digest"]
    approved = python_service.approve(
        updated["id"], {"operation_id": new_id(), "source_digest": updated["source_digest"]}
    )
    monkeypatch.setattr(
        python_service.environment,
        "function",
        lambda _: pytest.fail("Invalid transcript reached environment preparation"),
    )
    with pytest.raises(PythonFailure) as caught:
        python_service.run(
            {
                "operation_id": new_id(),
                "solution_id": approved["id"],
                "arguments": {"transcript": {"speakers": ["Anna", "Bob"]}},
                "timeout_seconds": 30,
            }
        )
    assert caught.value.code == "invalid_arguments" and python_service.list("tasks") == []


def test_meeting_notes_language_follows_transcript_or_explicit_owner_choice(monkeypatch):
    import sys
    import types
    from copy import deepcopy

    seen = []

    class Models:
        def chat_info(self):
            return {"profile_id": "pinned-chat", "configuration": {"context_tokens": 4096}, "max_prompt_bytes": 8192}

        def generate(self, prompt, **options):
            seen.append((prompt, options))
            return {"facts": []}

    monkeypatch.setitem(
        sys.modules, "splime_task", types.SimpleNamespace(client=types.SimpleNamespace(models=Models()))
    )
    namespace = {}
    recipe = manifest(next(e for e in CATALOG if e["id"] == "meeting-notes"))
    exec(recipe["source"], namespace)
    transcript = {
        "language": "ru",
        "segments": [{"start": 0, "end": 1, "text": "Обсуждаем проект. Решения пока не приняты.", "speaker": "S1"}],
    }
    original = deepcopy(transcript)
    result = namespace["meeting_notes"](transcript=transcript)
    assert result["notes_language"] == "ru" and "Write all meeting notes in Russian." in seen[-1][0]
    result = namespace["meeting_notes"](transcript=transcript, notes_language="en")
    assert result["notes_language"] == "en" and "Write all meeting notes in English." in seen[-1][0]
    assert "Do not invent owners" in seen[-1][0] and seen[-1][1]["profile"] == "pinned-chat" and transcript == original
    schema = signature(recipe["source"])["input_schema"]["properties"]["notes_language"]
    assert schema["enum"] == ["auto", "ru", "en"] and schema["default"] == "auto"


def test_explicit_native_input_reuse_rebinds_selected_media_and_preserves_scope(python_service, monkeypatch):
    from .test_task_media import uploaded
    from spl.personal.local_python.service import PythonFailure

    s = python_service.service
    entity = new_id()
    solution = new_id()
    media = uploaded(s.media, scope=("function", entity))
    foreign = uploaded(s.media, scope=("function", new_id()))
    task = {
        "id": entity,
        "solution_id": solution,
        "state": "succeeded",
        "arguments": {"audio": media["media_ref"], "notes_language": "en", "speakers": 2},
    }
    python_service._put("tasks", task)
    monkeypatch.setattr(python_service.model_calls, "end_confirmed", lambda _: True)
    reused = python_service.reuse_inputs(entity)
    assert reused["solution_id"] == solution and reused["arguments"]["audio"] != media["media_ref"]
    assert s.media.resolve(reused["arguments"]["audio"], ("owner", s.store.owner_id))["sha256"] == media["sha256"]
    assert reused["arguments"]["notes_language"] == "en" and reused["arguments"]["speakers"] == 2
    assert python_service.task(entity)["arguments"] == task["arguments"]
    task["state"] = "running"
    python_service._put("tasks", task)
    with pytest.raises(PythonFailure) as error:
        python_service.reuse_inputs(entity)
    assert error.value.code == "task_still_running"
    task["state"] = "succeeded"
    task["arguments"]["audio"] = foreign["media_ref"]
    python_service._put("tasks", task)
    with pytest.raises(PythonFailure) as error:
        python_service.reuse_inputs(entity)
    assert error.value.code == "media_scope_denied"
