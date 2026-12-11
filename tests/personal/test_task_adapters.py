import pytest
from spl.personal.task_adapters import WhisperAdapter, SherpaDiarizationAdapter, align_speakers
from spl.personal.runtime_placements import host_environment
from .test_local_python import python_service as python_service


def test_pinned_cli_and_results_do_not_allow_target_selection(monkeypatch):
    monkeypatch.setenv("HF_TOKEN", "private")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "private")
    env = host_environment()
    assert "HF_TOKEN" not in env and "AWS_SECRET_ACCESS_KEY" not in env
    adapter = WhisperAdapter()
    command = adapter.command(
        "/engine/whisper-cli",
        {"weights": "/models/weights", "vad": "/models/vad"},
        "/inputs/audio.wav",
        "/outputs/result",
        {"glossary": ["a; $(x)"], "timestamps": "word"},
        "cpu",
    )
    assert "--no-gpu" in command and "--vad-model" in command and "a; $(x)" in command
    transcript = adapter.result(
        {"result": {"language": "ru"}, "transcription": [{"offsets": {"from": 0, "to": 2000}, "text": "test"}]}, 2
    )
    diarization = SherpaDiarizationAdapter().result("0.000 -- 1.500 speaker_00\n1.500 -- 2.000 speaker_01", 2)
    assert align_speakers(transcript, diarization)["segments"][0]["speaker"] == "S1"
    assert diarization["speakers"] == [{"id": "S1", "label": "Speaker 1"}, {"id": "S2", "label": "Speaker 2"}]


def test_discrete_vram_and_exclusive_gpu_share_admission():
    import pytest
    from types import SimpleNamespace
    from spl.personal.personal_admission import check
    from spl.personal.local_python.service import PythonFailure

    MiB = 1 << 20
    zero = lambda: {"memory_bytes": 0, "cpu_millicores": 0, "processes": 0}
    limits = {"memory_cap_bytes": 1024 * MiB, "cpu_millicores": 4000, "processes": 16, "disk_reserve_bytes": 0}
    resources = {
        "policy": {"limits": limits, "revision": 1},
        "usage": {"committed_memory_bytes": 0, "cpu_millicores": 0, "processes": 0},
        "inventory": {"readings": {"available_memory": {"value": 1024 * MiB}, "disk_free": {"value": 1024 * MiB}}},
    }
    gpu = {"id": "one", "memory_bytes": 100 * MiB, "available_memory_bytes": 80 * MiB, "discrete": True}
    ai = SimpleNamespace(
        reservation=zero,
        _members=lambda: [],
        hardware_view=lambda: {"gpus": [gpu]},
        _queue_reason=lambda resource: resource,
    )
    service = SimpleNamespace(
        local_python=SimpleNamespace(usage=zero),
        host=SimpleNamespace(resources=lambda: resources),
        local_ai=ai,
        task_models=SimpleNamespace(holds={"one": {"vram_bytes": 30 * MiB}}),
    )
    check(service, {"vram_bytes": 60 * MiB})
    with pytest.raises(PythonFailure) as error:
        check(service, {"vram_bytes": 80 * MiB})
    assert error.value.code == "resource_wait" and error.value.queue_resource == "GPU memory"
    with pytest.raises(PythonFailure) as error:
        check(service, {"gpu_exclusive": True})
    assert error.value.queue_resource == "the exclusive GPU runtime"


def test_vision_waits_for_request_end_after_a_terminal_state():
    import pytest
    from types import SimpleNamespace
    from threading import Event, RLock
    from spl.personal.task_models import TaskModels
    from spl.personal.local_python.service import PythonFailure

    state = {"usage": {}}
    generation = {"id": "one", "state": "cancelled", "request_end_confirmed": False, "native_dispatch_started": False}
    preflight = []

    def load(*args, **kwargs):
        preflight.append("load")

    def native_json(method, path, payload):
        assert method == "POST"
        preflight.append(path)
        if path == "/apply-template":
            assert payload["messages"][0]["content"] == [{"type": "text", "text": "Test"}]
            return {"prompt": "Test"}
        assert path == "/tokenize" and payload["content"] == "Test"
        return {"tokens": [1]}

    runtime = SimpleNamespace(
        loaded={"context_tokens": 8192, "configuration": {"context_tokens": 8192, "run_on": "auto", "gpu_layers": -1}},
        threads={},
        request_lock=RLock(),
        load=load,
        _json=native_json,
    )
    observed = []

    def chat(value, **kwargs):
        kwargs["on_accepted"](generation)
        return generation.copy()

    def status(entity):
        observed.append(entity)
        return {**generation, "request_end_confirmed": True}

    owner = SimpleNamespace(runtime_for=lambda profile: runtime, chat=chat, generation=status)
    model = object.__new__(TaskModels)
    model.owner = owner
    model.service = SimpleNamespace(local_python=SimpleNamespace(lock=RLock()))
    model.cancels = {"task": Event()}
    model.generations = {}
    model._read = lambda entity: state.copy()
    model._update = lambda entity, **changes: state.update(changes)
    model._guard = lambda entity: None
    with pytest.raises(PythonFailure) as error:
        model._vision(
            "task",
            {"profile_id": "fixture", "name": "Describe image", "options": {}, "task": "vision.describe"},
            [],
            "Test",
        )
    assert observed == ["one"] and error.value.code == "runtime_unavailable" and state["usage"]["tokens"] == 0
    assert preflight == ["load", "/apply-template", "/tokenize"]


def test_image_worker_rejects_excessive_pixels_before_decoding(tmp_path, monkeypatch):
    import pytest
    import sys
    from types import SimpleNamespace
    from spl.personal.task_media_worker import images

    class Header:
        width = 10000
        height = 10000

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    pillow = SimpleNamespace(
        Image=SimpleNamespace(open=lambda path: Header()),
        ImageOps=SimpleNamespace(
            exif_transpose=lambda image: pytest.fail("Oversized image decoded before its pixel bound")
        ),
    )
    monkeypatch.setitem(sys.modules, "PIL", pillow)
    with pytest.raises(ValueError, match="task_input_too_large"):
        images(tmp_path / "input.png", tmp_path, "image/png", {}, 4194304)


def test_native_memory_breakdown_equals_the_admitted_demand():
    from spl.personal.task_adapters import ADAPTERS

    for engine in ("whisper.cpp", "sherpa-onnx"):
        for accelerator in ("cpu", "metal", "cuda"):
            demand = ADAPTERS[engine].estimate({"bytes": 500 << 20}, {}, "host", accelerator).admission()
            assert demand["memory_bytes"] == sum(demand["memory_terms"].values())
            assert demand["memory_terms"]["weights_bytes"] == 500 << 20


def test_oversized_vision_refuses_before_decoding_or_process_dispatch(python_service, monkeypatch):
    from copy import deepcopy

    service = python_service.service
    tasks = service.task_models
    resources = deepcopy(service.host.resources())
    resources["policy"]["limits"].update(memory_cap_bytes=1 << 20, gpu_use="off")
    monkeypatch.setattr(service.host, "resources", lambda: resources)
    monkeypatch.setattr(service.host, "policy", lambda: resources["policy"])
    row = {
        "id": "oversized",
        "name": "Read text",
        "profile_id": "glm-ocr",
        "engine": "llama.cpp",
        "placement": "host",
        "accelerator_preference": "cpu",
        "options": {},
        "task": "ocr.document",
        "state": "queued",
        "usage": {},
        "timings": {},
        "dispatched": False,
    }
    monkeypatch.setattr(tasks, "_read", lambda entity: deepcopy(row))
    monkeypatch.setattr(tasks, "_update", lambda entity, **changes: row.update(changes))
    monkeypatch.setattr(tasks, "_prepare", lambda *a, **kw: pytest.fail("Decoded media before model memory preflight"))
    monkeypatch.setattr(
        tasks, "_admit", lambda *a, **kw: pytest.fail("Dispatched preprocessing before model memory preflight")
    )
    tasks._run("oversized", None)
    assert row["error_code"] == "model_exceeds_memory_limit" and row["end_confirmed"] and not row["dispatched"]
    assert "weights:" in row["error"] and "Use GPU" in row["error"]


def test_ocr_blocks_are_ordered_text_without_fictional_layout_coordinates():
    from spl.personal.task_adapters import ocr_page
    from spl.personal.task_contracts import validate_output

    page = ocr_page(2, "# Heading\n\nA **bold** [link](https://example.test).", "blocks")
    validate_output("ocr.document", {"pages": [page], "text": page["text"]})
    assert page["text"] == "Heading\n\nA bold link."
    assert page["blocks"] == [
        {"type": "paragraph", "order": 1, "text": "Heading"},
        {"type": "paragraph", "order": 2, "text": "A bold link."},
    ]


@pytest.mark.parametrize(
    "pdf_code,expected", [(4, "task_pdf_encrypted"), (3, "task_pdf_corrupt"), (6, "task_pdf_corrupt")]
)
def test_pdf_worker_uses_pdfium_codes_without_exposing_document(tmp_path, monkeypatch, pdf_code, expected):
    import sys
    from types import SimpleNamespace
    from spl.personal.task_media_worker import images

    class PdfError(RuntimeError):
        def __init__(self):
            self.err_code = pdf_code
            super().__init__("private document text /owner/path")

    def load(path):
        raise PdfError()

    monkeypatch.setitem(
        sys.modules,
        "pypdfium2",
        SimpleNamespace(
            PdfDocument=load,
            PdfiumError=PdfError,
            raw=SimpleNamespace(FPDF_ERR_PASSWORD=4, FPDF_ERR_FORMAT=3, FPDF_ERR_PAGE=6),
        ),
    )
    with pytest.raises(ValueError, match="^" + expected + "$"):
        images(tmp_path / "input.pdf", tmp_path, "application/pdf", {}, 4194304)


def test_whisper_word_mode_keeps_whole_russian_words_punctuation_and_time_bounds():
    adapter = WhisperAdapter()
    command = adapter.command(
        "/whisper", {"weights": "weights", "vad": "vad"}, "audio", "output", {"timestamps": "word"}, "cpu"
    )
    assert "--split-on-word" in command

    def token(text, start, end):
        return {"text": text, "offsets": {"from": start, "to": end}}

    result = adapter.result(
        {
            "result": {"language": "ru"},
            "transcription": [
                {"offsets": {"from": 0, "to": 100}, "text": "", "tokens": []},
                {
                    "offsets": {"from": 0, "to": 280},
                    "text": " Добрый",
                    "tokens": [token(" Д", 0, 40), token("обр", 40, 180), token("ый", 180, 270)],
                },
                {
                    "offsets": {"from": 270, "to": 620},
                    "text": " день.",
                    "tokens": [token(" день", 270, 460), token(".", 460, 620)],
                },
            ],
        },
        1,
    )
    assert result["text"] == "Добрый день." and len(result["segments"]) == 2
    assert result["segments"][0]["words"] == [{"start": 0, "end": 0.27, "text": "Добрый"}]
    assert result["segments"][1]["words"] == [{"start": 0.27, "end": 0.62, "text": "день."}]
