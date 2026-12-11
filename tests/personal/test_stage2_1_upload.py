import base64
import hashlib
from pathlib import Path
from uuid import uuid4
import pytest
from .test_stage2_b7_imports import imports as imports, python_service as python_service, gguf
from spl.personal.local_python.service import PythonFailure


def test_picker_upload_is_bounded_and_becomes_a_normal_review(imports, tmp_path):
    raw = gguf(tmp_path / "test.gguf").read_bytes()
    job = imports.upload_start({"operation_id": str(uuid4()), "filename": "test.gguf", "bytes": len(raw)})
    part = {"offset": 0, "content_base64": base64.b64encode(raw).decode(), "sha256": hashlib.sha256(raw).hexdigest()}
    assert imports.upload_chunk(job["id"], part)["completed_bytes"] == len(raw)
    assert imports.upload_chunk(job["id"], part)["completed_bytes"] == len(raw)
    review = imports.upload_finish(job["id"])
    assert review["metadata"]["architecture"] == "qwen2" and review["total_bytes"] == len(raw)
    assert not imports.list(), "Upload must not execute or approve a model"


def test_verified_browser_copy_is_cleaned_before_ready_without_implicit_placement(imports, tmp_path):
    from .test_stage2_b7_imports import start

    original = gguf(tmp_path / "owner.gguf")
    raw = original.read_bytes()
    upload = imports.upload_start({"operation_id": str(uuid4()), "filename": "owner.gguf", "bytes": len(raw)})
    imports.upload_chunk(
        upload["id"],
        {"offset": 0, "content_base64": base64.b64encode(raw).decode(), "sha256": hashlib.sha256(raw).hexdigest()},
    )
    review = imports.upload_finish(upload["id"])
    stage = Path(review["files"][0]["path"])
    job = start(imports, review)
    imports.thread.join(5)
    job = imports.get(job["id"])
    assert job["state"] == "ready" and not stage.exists()
    assert Path(job["managed_path"]).read_bytes() == raw and original.read_bytes() == raw
    assert imports.owner.models[job["profile"]["id"]]["state"] == "needs_setup"
    assert (
        imports.owner.service.placements.resolve(
            {"id": job["profile"]["id"], "engine": {"id": "llama.cpp"}, "risk": {"engine_tier": "A"}}
        )
        is None
    )


def test_upload_refuses_wrong_extension_or_out_of_order_data(imports):
    with pytest.raises(PythonFailure):
        imports.upload_start({"operation_id": str(uuid4()), "filename": "secrets.txt", "bytes": 64})
    job = imports.upload_start({"operation_id": str(uuid4()), "filename": "test.gguf", "bytes": 64})
    with pytest.raises(PythonFailure):
        imports.upload_chunk(
            job["id"], {"offset": 1, "content_base64": "eA==", "sha256": hashlib.sha256(b"x").hexdigest()}
        )
    with pytest.raises(PythonFailure):
        imports.upload_chunk(
            job["id"],
            {
                "offset": 0,
                "content_base64": base64.b64encode(b"x" * 64).decode(),
                "sha256": hashlib.sha256(b"x" * 64).hexdigest(),
            },
        )


def test_browser_upload_and_model_transfers_use_the_same_owner(imports, monkeypatch):
    owner = imports.owner
    job = imports.upload_start({"operation_id": str(uuid4()), "filename": "test.gguf", "bytes": 64})
    monkeypatch.setattr(owner, "select", lambda *a: pytest.fail("A competing model transfer reached selection"))
    with pytest.raises(PythonFailure) as error:
        owner.download({"profile_id": "qwen3.5-4b", "catalog_digest": owner.digest, "consent": True})
    assert error.value.code == "model_busy"
    imports.upload_cancel(job["id"])
