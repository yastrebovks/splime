import json
import time
import pytest
from .test_stage2_b7_imports import imports as imports
from .test_local_python import python_service as python_service
from spl.personal.validation import new_id
from spl.personal.local_python.service import PythonFailure


@pytest.mark.parametrize(
    "suffix,task", [(".onnx", "audio.diarize"), (".safetensors", "image.generate"), (".pt", "image.generate")]
)
def test_task_formats_are_copied_as_opaque_data_and_never_load_python(imports, tmp_path, suffix, task):
    if suffix == ".onnx":
        raw = b"\x08\x0a" + b"\0" * 30
    elif suffix == ".safetensors":
        header = json.dumps({"weight": {"dtype": "F32", "shape": [1], "data_offsets": [0, 4]}}).encode()
        raw = len(header).to_bytes(8, "little") + header + b"\0" * 4
    else:
        raw = b"\x80\x04" + b"Never deserialize this model" * 2
    path = tmp_path / ("model" + suffix)
    path.write_bytes(raw)
    review = imports.preview({"path": str(path), "task": task})
    value = {
        "operation_id": new_id(),
        "preview_id": review["id"],
        "preview_digest": review["digest"],
        "name": "Imported task",
        "lineage": [],
        "license": "Owner reviewed",
        "consent": True,
    }
    if suffix == ".pt":
        with pytest.raises(PythonFailure) as error:
            imports.create({**value, "placement": "host"})
        assert error.value.code == "placement_consent_required"
    job = imports.create(value)
    imports.thread.join(5)
    job = imports.get(job["id"])
    assert job["state"] == "ready" and job["profile"]["risk"]["engine_tier"] == ("C" if suffix == ".pt" else "B")
    assert job["profile"]["task_runtime_available"] is False
    assert (imports.managed(job["id"]) / ("weights" + suffix)).read_bytes() == raw
    assert job["profile"]["selected_runtime"]["runtime_self_test"] == "NOT_RUN"


def test_safe_tensor_offsets_and_executable_import_confirmation_are_checked(imports, tmp_path):
    header = json.dumps({"x": {"dtype": "F32", "shape": [1], "data_offsets": [0, 9999]}}).encode()
    path = tmp_path / "bad.safetensors"
    path.write_bytes(len(header).to_bytes(8, "little") + header)
    with pytest.raises(PythonFailure):
        imports.preview({"path": str(path), "task": "image.generate"})


def test_gguf_embedding_task_is_not_reclassified_as_chat_or_forced_to_supply_a_template(imports, tmp_path):
    import struct
    from .test_stage2_b7_imports import text, start

    rows = [("general.architecture", "qwen2"), ("qwen2.context_length", 4096)]
    raw = b"GGUF" + struct.pack("<IQQ", 3, 1, 3)
    for key, value in rows:
        raw += (
            text(key)
            + struct.pack("<I", 8 if isinstance(value, str) else 4)
            + (text(value) if isinstance(value, str) else struct.pack("<I", value))
        )
    raw += text("tokenizer.ggml.tokens") + struct.pack("<IIQ", 9, 8, 1) + text("token")
    path = tmp_path / "embedding.gguf"
    path.write_bytes(raw + b"\0" * 256)
    review = imports.preview({"path": str(path), "task": "text.embed"})
    assert review["metadata"]["template_digest"] is None
    job = start(imports, review)
    imports.thread.join(5)
    job = imports.get(job["id"])
    assert job["state"] == "ready" and job["profile"]["kind"] == "embedding"
    assert job["profile"]["tasks"] == {"text.embed": {}} and job["profile"]["template_sha256"] is None
    assert imports.owner.model(job["profile"]["id"])["state"] == "needs_setup"
