"""Saved task continuation, final counters, timing and proven failure facts."""

import time
from threading import Event
import pytest
from spl.personal.database import encode
from spl.personal.local_python.service import PythonFailure
from .test_local_python import python_service as python_service
from .test_task_media import uploaded


def saved(service, **changes):
    owner = ("owner", service.store.owner_id)
    obj = uploaded(service.media, scope=owner)
    entity = "saved-task"
    ref = service.media.grant(obj["media_ref"], owner, ("task", entity))["media_ref"]
    row = {
        "id": entity,
        "kind": "studio",
        "source": "Studio",
        "name": "Transcribe",
        "task": "asr.transcribe",
        "profile_id": "whisper-base",
        "engine": "whisper.cpp",
        "placement": "host",
        "options": {},
        "input": {"audio": ref},
        "input_scope": list(owner),
        "input_media": [{**obj, "media_ref": ref}],
        "state": "succeeded",
        "result": {"text": "Fixture"},
        "end_confirmed": True,
        "exit_confirmed": True,
        "created_at": time.time(),
        "timings": {},
        "usage": {},
        "dispatched": False,
        **changes,
    }
    with service.store.transaction() as conn:
        conn.execute("INSERT INTO task_model_runs VALUES(?,?,?)", (entity, entity, encode(row)))
    return row


def test_continue_saved_audio_rebinds_exact_input_without_a_file_object(python_service):
    service = python_service.service
    row = saved(service)
    tasks = service.task_models
    draft = tasks.continue_input(row["id"], "audio.diarize")
    meta = draft["media"][0]
    assert meta["filename"] == "audio.wav" and meta["duration_s"] == 1 and meta["media_type"] == "audio/wav"
    assert meta["media_ref"] != row["input"]["audio"]
    obj = service.media.resolve(meta["media_ref"], ("owner", service.store.owner_id))
    assert obj["sha256"] == row["input_media"][0]["sha256"]
    assert tasks.status(row["id"])["result"] == row["result"] and len(tasks.list()) == 1
    with pytest.raises(PythonFailure) as caught:
        service.media.resolve(row["input"]["audio"], ("owner", service.store.owner_id))
    assert caught.value.code == "media_scope_denied"


@pytest.mark.parametrize(
    "changes,code",
    [
        ({"input_scope": ["function", "one"]}, "media_scope_denied"),
        ({"end_confirmed": False, "state": "unknown"}, "task_busy"),
    ],
)
def test_continue_never_crosses_connection_or_unconfirmed_end(python_service, monkeypatch, changes, code):
    service = python_service.service
    row = saved(service, **changes)
    monkeypatch.setattr(service.media, "grant", lambda *a, **kw: pytest.fail("Unapproved continuation granted media"))
    with pytest.raises(PythonFailure) as caught:
        service.task_models.continue_input(row["id"], "audio.diarize")
    assert caught.value.code == code


def test_filename_metadata_does_not_follow_deduplicated_bytes_across_scopes(python_service):
    service = python_service.service
    one = uploaded(service.media, scope=("chat", "one"))
    ref = service.media.grant(one["media_ref"], ("chat", "one"), ("chat", "two"))["media_ref"]
    assert service.media.metadata(ref, ("chat", "two"))["filename"] == "Source media"


@pytest.mark.parametrize("failed", [False, True])
def test_final_task_has_consistent_count_time_and_phase(python_service, monkeypatch, failed):
    service = python_service.service
    tasks = service.task_models
    row = saved(service, state="queued", result=None, end_confirmed=False)
    entity = row["id"]
    tasks.cancels[entity] = Event()
    monkeypatch.setattr(service.local_ai, "model", lambda _: {})
    monkeypatch.setattr(tasks, "_admit", lambda *a: None)
    monkeypatch.setattr(tasks, "_prepare", lambda *a: {"duration_s": 1, "path": "unused"})

    def native(*args):
        time.sleep(0.005)
        if failed:
            raise PythonFailure("task_cancelled", 409, "The task was stopped.")
        return {"text": "Fixture", "language": "en", "segments": [], "duration_s": 1}

    monkeypatch.setattr(tasks, "_native", native)
    tasks._run(entity, None)
    result = tasks.status(entity)
    assert result["end_confirmed"] and result["phase"] == ("Cancelled" if failed else "Completed")
    assert result["timings"]["total_ms"] >= 5 and result["timings"]["run_ms"] >= 5
    assert result["duration_seconds"] > 0
    if not failed:
        assert result["completed_units"] == result["total_units"] == 1


def test_unknown_end_reconciliation_preserves_proven_oom_and_partial_pages(python_service, monkeypatch):
    service = python_service.service
    tasks = service.task_models
    row = saved(
        service,
        task="ocr.document",
        state="unknown",
        end_confirmed=False,
        generation_id="generation",
        dispatched=True,
        error_code="task_end_unknown",
        error="END unknown",
        phase="Stopping",
        result={"pages": [{"index": 1, "text": "Fixture"}]},
    )
    monkeypatch.setattr(service.local_ai, "cancel", lambda _: None)
    monkeypatch.setattr(
        service.local_ai,
        "generation",
        lambda _: {"request_end_confirmed": True, "error_code": "system_out_of_memory", "error": "Confirmed OOM"},
    )
    result = tasks.cancel(row["id"])
    assert result["end_confirmed"] and result["state"] == "partial" and result["phase"] == "Partial result"
    assert result["error_code"] == "system_out_of_memory" and result["error"] == "Confirmed OOM"


def test_stopping_chunked_speech_keeps_the_completed_transcript(python_service, monkeypatch):
    service = python_service.service
    tasks = service.task_models
    row = saved(service, state="queued", result=None, end_confirmed=False)
    entity = row["id"]
    tasks.cancels[entity] = Event()
    monkeypatch.setattr(service.local_ai, "model", lambda _: {})
    monkeypatch.setattr(tasks, "_admit", lambda *a: None)
    monkeypatch.setattr(tasks, "_prepare", lambda *a: {"duration_s": 30, "path": "unused"})
    partial = {
        "language": "en",
        "duration_s": 30,
        "text": "Completed first clip.",
        "segments": [{"start": 0, "end": 10, "text": "Completed first clip."}],
    }

    def native(*args):
        tasks._update(entity, result=partial, completed_units=1, total_units=3)
        raise PythonFailure("task_cancelled", 409, "The task was stopped.")

    monkeypatch.setattr(tasks, "_native", native)
    tasks._run(entity, None)
    result = tasks.status(entity)
    assert result["state"] == "partial" and result["phase"] == "Partial result" and result["end_confirmed"]
    assert result["result"] == partial and result["completed_units"] == 1 and result["total_units"] == 3


def test_image_continuation_grants_only_selected_generated_output(python_service):
    from importlib.resources import files

    service = python_service.service
    row = saved(
        service,
        task="image.generate",
        input={"prompt": "A shape"},
        options={"seed": 42, "width": 256, "height": 256},
        result={},
    )
    ref = service.media.ingest_output(
        files("spl.personal").joinpath("task_fixtures/foreground.png"), ("task", row["id"])
    )
    image = {"media": ref, "width": 256, "height": 256, "seed": 42}
    service.task_models._update(row["id"], result={"images": [image]}, output_media=[ref])
    draft = service.task_models.continue_input(row["id"], "image.upscale", 0)
    assert draft["media"][0]["width"] == 256 and draft["input"]["image"] != ref
    assert service.media.resolve(draft["input"]["image"], ("owner", service.store.owner_id))["width"] == 256
    assert len(service.task_models.list()) == 1
    with pytest.raises(PythonFailure) as error:
        service.task_models.continue_input(row["id"], "image.upscale", 1)
    assert error.value.code == "task_unsupported_input"
    service.task_models._update(row["id"], input_scope=["function", "private"])
    with pytest.raises(PythonFailure) as error:
        service.task_models.continue_input(row["id"], "image.upscale")
    assert error.value.code == "media_scope_denied"


def test_saved_vision_can_stage_source_images_into_chat_without_promoting_foreign_scope(python_service):
    from spl.personal.task_qualification import fixture_bytes

    service = python_service.service
    row = saved(service, task="vision.describe", profile_id="qwen3.5-4b", result={"text": "A synthetic test image."})
    media = uploaded(service.media, raw=fixture_bytes("foreground.png"), scope=("task", row["id"]))
    service.task_models._update(
        row["id"], input={"images": [media["media_ref"]], "prompt": "Describe"}, input_media=[media]
    )
    draft = service.task_models.continue_input(row["id"], "chat")
    assert row["id"] in draft["text"] and draft["text"].endswith("A synthetic test image.")
    assert draft["media"][0]["media_ref"] != media["media_ref"]
    obj = service.media.resolve(draft["media"][0]["media_ref"], ("owner", service.store.owner_id))
    assert obj["media_type"] == "image/png" and obj["sha256"] == media["sha256"]
    service.task_models._update(row["id"], input_scope=["function", "other"])
    with pytest.raises(PythonFailure) as caught:
        service.task_models.continue_input(row["id"], "chat")
    assert caught.value.code == "media_scope_denied"


def test_docker_chunk_checkpoint_preserves_original_offsets_without_asserting_end(python_service):
    import json

    service = python_service.service
    tasks = service.task_models
    row = saved(
        service,
        profile_id="gigaam-v3-e2e-int8",
        engine="sherpa-onnx",
        placement="docker",
        state="running",
        result=None,
        end_confirmed=False,
        completed_units=0,
    )
    out = tasks.root / row["id"] / "outputs"
    out.mkdir(parents=True)
    native = json.dumps(
        {"text": "A complete phrase.", "tokens": [" A", " complete", " phrase."], "timestamps": [0, 0.2, 0.4]}
    )
    (out / "speech-partial.json").write_text(
        json.dumps(
            {"native_chunks": [{"native": native, "offset_s": 3, "duration_s": 1}], "duration_s": 10, "total_units": 2}
        )
    )
    tasks._checkpoint_pages(row["id"])
    current = tasks.status(row["id"])
    assert (
        current["completed_units"] == 1
        and current["total_units"] == 2
        and current["result"]["segments"][0]["start"] == 3
    )
    assert current["result"]["language"] == "ru" and current["end_confirmed"] is False
    tasks._update(row["id"], end_confirmed=True)


def test_failed_task_reuses_scoped_input_after_end_without_replaying(python_service):
    service = python_service.service
    row = saved(
        service, state="waiting_docker", result=None, options={"timestamps": "word", "vad": False, "glossary": ["Term"]}
    )
    draft = service.task_models.continue_input(row["id"], "asr.transcribe")
    assert (
        draft["options"] == {"timestamps": "word", "vad": False, "glossary": "Term"}
        and draft["profile"] == "whisper-base"
    )
    assert draft["input"]["audio"] != row["input"]["audio"] and len(service.task_models.list()) == 1
    assert draft["media"][0]["filename"] == "audio.wav"
