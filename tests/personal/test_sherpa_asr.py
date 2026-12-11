import json
import math
import wave
from array import array
import pytest
from spl.personal.task_adapters import SherpaASRAdapter, task_adapter, task_binary
from spl.personal.task_catalog import load_catalog
from spl.personal.task_media_worker import audio_chunks
from spl.personal.local_python.service import PythonFailure
from spl.personal.task_contracts import validate_output


def result():
    return json.dumps(
        {
            "text": "Hello world.",
            "tokens": [" Hel", "lo", " world", "."],
            "timestamps": [0.1, 0.2, 0.4, 0.7],
            "durations": [],
        }
    )


def test_sherpa_token_words_and_original_times_survive_chunking():
    a = SherpaASRAdapter()
    v = a.chunked_result(
        [{"native": result(), "duration_s": 1, "offset_s": 0}, {"native": result(), "duration_s": 1, "offset_s": 2}],
        3,
        "en",
    )
    validate_output("asr.transcribe", v)
    assert v["segments"][1]["words"] == [
        {"text": "Hello", "start": 2.1, "end": 2.4},
        {"text": "world.", "start": 2.4, "end": 3},
    ]
    assert v["duration_s"] == 3 and v["language"] == "en"


@pytest.mark.parametrize(
    "bad",
    [
        [],
        {"text": "secret", "tokens": ["one"], "timestamps": ["bad"]},
        {"text": "secret", "tokens": ["one"], "timestamps": [float("nan")]},
        {"text": "secret", "tokens": ["one"], "timestamps": [2]},
        {"text": "secret", "tokens": ["one", "two"], "timestamps": [0.8, 0.2]},
    ],
)
def test_invalid_runtime_data_has_no_transcript_in_error(bad):
    with pytest.raises(PythonFailure) as error:
        SherpaASRAdapter().result(json.dumps(bad), 1)
    assert error.value.code == "runtime_invalid_output" and "secret" not in error.value.public_message


def pcm(path, seconds, pause=False):
    samples = array(
        "h",
        (
            0 if pause and 14 <= i / 16000 <= 14.5 else int(6000 * math.sin(2 * math.pi * 220 * i / 16000))
            for i in range(seconds * 16000)
        ),
    )
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        out.writeframes(samples.tobytes())


def test_long_audio_splits_at_pause_without_losing_samples(tmp_path):
    source = tmp_path / "source.wav"
    pcm(source, 25, True)
    chunks = audio_chunks(source, tmp_path)
    assert len(chunks) == 2 and 14 <= chunks[1]["offset_s"] <= 14.5
    raw = []
    for c in chunks:
        assert c["duration_s"] <= 20
        with wave.open(c["path"], "rb") as wav:
            raw.append(wav.readframes(wav.getnframes()))
    with wave.open(str(source), "rb") as wav:
        assert b"".join(raw) == wav.readframes(wav.getnframes())


def test_unbroken_utterance_is_refused_instead_of_cutting_words(tmp_path):
    source = tmp_path / "source.wav"
    pcm(source, 25)
    with pytest.raises(ValueError, match="task_audio_needs_pauses"):
        audio_chunks(source, tmp_path)
    assert not list(tmp_path.glob("chunk-*.wav"))


def test_both_v3_profiles_select_asr_binary_and_keep_diarization_separate():
    profiles = {p["id"]: p for p in load_catalog()["profiles"]}
    for pid in ("parakeet-tdt-0.6b-v3-int8", "gigaam-v3-e2e-int8"):
        p = profiles[pid]
        assert isinstance(task_adapter(p, "asr.transcribe"), SherpaASRAdapter)
        assert task_binary(p) == "sherpa-onnx-offline" and p["placement"] == {
            "host": {"cpu": True},
            "docker": {"cpu": True},
        }
        assert {c["role"] for c in p["components"]} == {"encoder", "decoder", "joiner", "tokens"}
    assert profiles["gigaam-v3-e2e-int8"]["license"] == "MIT"
    assert profiles["parakeet-tdt-0.6b-v3-int8"]["license"] == "CC-BY-4.0"
    assert task_binary(profiles["pyannote-3.0-campplus"]) == "sherpa-onnx-offline-speaker-diarization"
