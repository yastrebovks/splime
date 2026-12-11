import pytest
from spl.personal.task_contracts import contracts, validate_request, validate_output
from spl.personal.local_python.service import PythonFailure

MEDIA = "media:" + "a" * 64


def test_contracts_cover_published_taxonomy_and_do_not_accept_placement_from_input():
    assert set(contracts()) == {
        "chat",
        "text.embed",
        "vision.describe",
        "ocr.document",
        "asr.transcribe",
        "audio.diarize",
        "image.generate",
        "image.edit",
        "image.upscale",
        "image.remove_background",
        "tts.speak",
        "text.rerank",
    }
    value = {
        "task": "asr.transcribe",
        "input": {"audio": MEDIA},
        "options": {"timestamps": "word", "glossary": ["splime"], "speakers": 2},
    }
    assert validate_request(value) == value
    for change in (
        {"placement": "host"},
        {"options": {"host": True}},
        {"input": {"audio": "/private/file.wav"}},
        {"options": {"speakers": True}},
        {"options": {"speakers": 21}},
        {"options": {"glossary": ["x"] * 65}},
    ):
        with pytest.raises(PythonFailure) as error:
            validate_request({**value, **change})
        assert error.value.code == "task_unsupported_input"


def test_unknown_nonfinite_and_bad_output_are_private_errors():
    for value in (
        {"task": "unknown", "input": {}},
        {"task": "tts.speak", "input": {"text": "secret"}, "options": {"speed": float("nan")}},
        {"task": "audio.diarize", "input": {"audio": MEDIA}, "options": {"min_speakers": 4, "max_speakers": 2}},
    ):
        with pytest.raises(PythonFailure) as error:
            validate_request(value)
        assert "secret" not in error.value.public_message
    with pytest.raises(PythonFailure):
        validate_output("asr.transcribe", {"text": "secret"})
    assert validate_output("vision.describe", {"text": "a cat"}) == {"text": "a cat"}


def test_whisper_language_lists_match_pinned_model_vocabularies():
    from spl.personal.task_catalog import load_catalog

    profiles = {p["id"]: p for p in load_catalog()["profiles"]}
    base = profiles["whisper-base"]["languages"]
    turbo = profiles["whisper-large-v3-turbo"]["languages"]
    assert len(base) == 99 and len(turbo) == 100 and set(base) <= set(turbo)
    assert "ru" in base and "ja" in base and "yue" not in base and "yue" in turbo
