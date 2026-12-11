"""Reject incompatible inputs and page selections before scopes or workers exist."""

import pytest

from spl.personal.local_python.service import PythonFailure
from spl.personal.validation import new_id
from .test_local_python import python_service as python_service
from .test_task_media import uploaded, wav

PDF = b"%PDF-1.7\n1 0 obj << /Type /Pages /Count 3 >> endobj\n"


@pytest.mark.parametrize("pages", ["3-1", "1-1001", "100001"])
def test_invalid_page_selection_refuses_before_model_lookup(python_service, monkeypatch, pages):
    service = python_service.service
    monkeypatch.setattr(
        service.local_ai, "catalog", lambda: pytest.fail("Looked up models for an invalid page selection")
    )
    with pytest.raises(PythonFailure) as caught:
        service.task_models.run(
            {"task": "ocr.document", "input": {"document": "media:" + "a" * 64}, "options": {"pages": pages}}
        )
    assert caught.value.code == "task_pages_exceeded" and "Pages" in caught.value.public_message


@pytest.mark.parametrize(
    "task,profile,field,raw",
    [
        ("asr.transcribe", "whisper-base", "audio", PDF),
        ("audio.diarize", "pyannote-3.0-campplus", "audio", PDF),
        ("ocr.document", "glm-ocr", "document", None),
        ("vision.describe", "qwen3.5-4b", "images", None),
    ],
)
def test_wrong_media_type_cannot_grant_refs_or_dispatch(python_service, monkeypatch, task, profile, field, raw):
    service = python_service.service
    scope = ("owner", service.store.owner_id)
    obj = uploaded(service.media, wav() if raw is None else raw, scope=scope)
    monkeypatch.setattr(
        service.local_ai, "model", lambda _: {"state": "ready", "hash_verified": True, "placement": "host"}
    )
    monkeypatch.setattr(
        service.placements, "resolve", lambda _: {"id": new_id(), "placement": "host", "accelerator": "cpu"}
    )
    monkeypatch.setattr(
        service.media, "grant", lambda *args, **kwargs: pytest.fail("Granted an incompatible input before refusing it")
    )
    before = len(service.task_models.list())
    value = {
        "task": task,
        "profile": profile,
        "input": {field: [obj["media_ref"]] if field == "images" else obj["media_ref"]},
    }
    if task == "vision.describe":
        value["input"]["prompt"] = "Describe the image."
    with pytest.raises(PythonFailure) as caught:
        service.task_models.run(value)
    assert caught.value.code == "task_unsupported_input"
    assert "Choose" in caught.value.public_message
    assert len(service.task_models.list()) == before


def test_page_outside_known_document_refuses_before_worker(python_service, monkeypatch):
    service = python_service.service
    scope = ("owner", service.store.owner_id)
    obj = uploaded(service.media, PDF, scope=scope)
    monkeypatch.setattr(
        service.local_ai, "model", lambda _: {"state": "ready", "hash_verified": True, "placement": "host"}
    )
    monkeypatch.setattr(
        service.placements, "resolve", lambda _: {"id": new_id(), "placement": "host", "accelerator": "cpu"}
    )
    monkeypatch.setattr(service.media, "grant", lambda *args, **kwargs: pytest.fail("Granted an out-of-range document"))
    with pytest.raises(PythonFailure) as caught:
        service.task_models.run(
            {
                "task": "ocr.document",
                "profile": "glm-ocr",
                "input": {"document": obj["media_ref"]},
                "options": {"pages": "4"},
            }
        )
    assert caught.value.code == "task_pages_exceeded" and "Pages" in caught.value.public_message


def test_accepted_task_retains_input_name_and_exact_scoped_metadata(python_service, monkeypatch):
    service = python_service.service
    scope = ("owner", service.store.owner_id)
    obj = uploaded(service.media, wav(), scope=scope)
    monkeypatch.setattr(
        service.local_ai, "model", lambda _: {"state": "ready", "hash_verified": True, "placement": "host"}
    )
    monkeypatch.setattr(
        service.placements, "resolve", lambda _: {"id": new_id(), "placement": "host", "accelerator": "cpu"}
    )
    monkeypatch.setattr(service.task_models, "_run", lambda *a: None)
    row = service.task_models.run(
        {"task": "asr.transcribe", "profile": "whisper-base", "input": {"audio": obj["media_ref"]}}
    )
    service.task_models.threads[row["id"]].join(2)
    assert row["name"] == "Transcribe · audio.wav" and row["input_scope"] == list(scope)
    assert row["input_media"][0]["filename"] == "audio.wav" and row["input_media"][0]["duration_s"] == 1
    assert row["input_media"][0]["media_ref"] == row["input"]["audio"] != obj["media_ref"]
    service.task_models._update(row["id"], state="cancelled", end_confirmed=True)


@pytest.mark.parametrize("options", [{"language": "en"}, {"glossary": ["Term"]}, {"vad": False}])
def test_direct_auto_filters_speech_requirements_before_pinning(python_service, monkeypatch, options):
    from spl.personal.task_catalog import load_catalog

    service = python_service.service
    profiles = [
        {**p, "state": "ready", "ready_tasks": ["asr.transcribe"], "fit": {"status": "Fits"}}
        for p in load_catalog()["profiles"]
        if p["id"] in {"gigaam-v3-e2e-int8", "whisper-base"}
    ]
    # Make the incompatible speech profile the strongest recommendation.
    for profile in profiles:
        if profile["id"] == "gigaam-v3-e2e-int8":
            profile["recommended_rank"] = {tier: 1 for tier in profile["recommended_rank"]}
    monkeypatch.setattr(service.local_ai, "catalog", lambda: {"profiles": profiles})
    monkeypatch.setattr(
        service.local_ai, "model", lambda _: {"state": "ready", "hash_verified": True, "placement": "host"}
    )
    monkeypatch.setattr(
        service.placements, "resolve", lambda _: {"id": new_id(), "placement": "host", "accelerator": "cpu"}
    )
    monkeypatch.setattr(service.task_models, "_run", lambda *a: None)
    obj = uploaded(service.media, wav(), scope=("owner", service.store.owner_id))
    task = service.task_models.run({"task": "asr.transcribe", "input": {"audio": obj["media_ref"]}, "options": options})
    service.task_models.threads[task["id"]].join(2)
    assert task["profile_id"] == "whisper-base" and task["options"] == options
    service.task_models._update(task["id"], end_confirmed=True, state="cancelled")
