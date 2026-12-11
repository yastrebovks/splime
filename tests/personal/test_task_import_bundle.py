"""A task extension is not a chat architecture or an implicit runtime grant."""

from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import struct
import pytest
from spl.personal.task_import_bundle import geometry
from spl.personal.task_catalog import compatible_profile
from spl.personal.validation import new_id
from spl.personal.local_python.service import PythonFailure
from .test_stage2_b7_imports import imports as imports
from .test_local_python import python_service as python_service


def tensor_file(name="block.weight", shape=(4, 8)):
    raw = name.encode()
    header = (
        b"GGUF"
        + struct.pack("<IQQ", 3, 1, 0)
        + struct.pack("<Q", len(raw))
        + raw
        + struct.pack("<I", len(shape))
        + b"".join(struct.pack("<Q", n) for n in reversed(shape))
        + struct.pack("<IQ", 0, 0)
    )
    return header + b"\0" * 256


@pytest.fixture
def bundle(imports, tmp_path, monkeypatch):
    owner = imports.owner
    base = deepcopy(owner.profile("flux2-klein-4b-q4"))
    components = []
    for role in ["weights", "encoder", "vae"]:
        raw = tensor_file(role + ".weight")
        sha = hashlib.sha256(raw).hexdigest()
        c = {"role": role, "name": role + ".gguf", "format": "gguf", "bytes": len(raw), "sha256": sha, "sources": []}
        owner._artifact_alias(c).write_bytes(raw)
        components.append(c)
    base.update(
        components=components,
        files=components,
        bytes=sum(c["bytes"] for c in components),
        tasks={"image.generate": base["tasks"]["image.generate"]},
    )
    monkeypatch.setitem(owner.snapshot, "profiles", [base])
    monkeypatch.setattr(
        owner,
        "catalog",
        lambda **kw: {
            "profiles": [{**base, "fit": {"status": "Fits", "capacity": {"status": "Fits on this computer"}}}],
            "digest": owner.digest,
        },
    )
    return imports, base, {c["role"]: {"cached_sha256": c["sha256"]} for c in components}


def test_image_gguf_with_zero_chat_metadata_and_equivalent_safe_tensor_geometry():
    raw = tensor_file()
    result = geometry(io.BytesIO(raw), "gguf", len(raw))
    assert result["tensor_count"] == 1
    header = json.dumps({"block.weight": {"dtype": "F32", "shape": [4, 8], "data_offsets": [0, 128]}}).encode()
    safe = struct.pack("<Q", len(header)) + header + b"\0" * 128
    assert geometry(io.BytesIO(safe), "safetensors", len(safe))["geometry_digest"] == result["geometry_digest"]
    with pytest.raises(ValueError):
        geometry(io.BytesIO(b"GGUF" + b"\0" * 20), "gguf", 24)


def test_bundle_uses_exact_components_distinct_profile_and_needs_runtime_check(bundle, tmp_path):
    manager, base, choices = bundle
    path = tmp_path / "my-flux.gguf"
    path.write_bytes(tensor_file("weights.weight")[:-1] + b"\x01")
    choices["weights"] = {"path": str(path)}
    review = manager.preview(
        {"bundle": {"contract_profile": base["id"], "task": "image.generate", "components": choices}}
    )
    assert review["template"] is None and review["total_bytes"] == path.stat().st_size and review["reused_bytes"] > 0
    job = manager.create(
        {
            "operation_id": new_id(),
            "preview_id": review["id"],
            "preview_digest": review["digest"],
            "name": "My custom Flux",
            "lineage": [],
            "license": "Owner reviewed terms",
            "consent": True,
        }
    )
    manager.thread.join(5)
    job = manager.get(job["id"])
    assert job["state"] == "ready", job.get("error")
    profile = compatible_profile(job["profile"])
    assert profile["id"] != base["id"] and profile["title"] == "My custom Flux"
    assert (
        profile["tasks"] == base["tasks"] and profile["requires_task_qualification"] and profile["origin"] == "imported"
    )
    weights = next(c for c in profile["components"] if c["role"] == "weights")
    assert weights["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert manager.owner._artifact(weights).read_bytes() == path.read_bytes()
    assert manager.owner.model(profile["id"])["state"] == "needs_setup"
    assert not manager.owner.service.placements.resolve(profile)
    assert path.exists() and set(c["role"] for c in profile["components"]) == {"weights", "encoder", "vae"}


def test_bundle_mismatch_missing_components_and_chat_gguf_never_gain_false_ready(bundle, tmp_path):
    manager, base, choices = bundle
    with pytest.raises(PythonFailure) as error:
        manager.preview(
            {
                "bundle": {
                    "contract_profile": base["id"],
                    "task": "image.generate",
                    "components": {"weights": choices["weights"]},
                }
            }
        )
    assert error.value.code == "import_components_missing"
    wrong = tmp_path / "chat.gguf"
    wrong.write_bytes(tensor_file("llama.chat.weight"))
    with pytest.raises(PythonFailure) as error:
        manager.preview(
            {
                "bundle": {
                    "contract_profile": base["id"],
                    "task": "image.generate",
                    "components": {**choices, "weights": {"path": str(wrong)}},
                }
            }
        )
    assert error.value.code == "import_architecture_incompatible" and "chat template" in error.value.public_message
    with pytest.raises(PythonFailure) as error:
        manager.preview({"path": str(wrong), "task": "image.generate"})
    assert error.value.code == "import_bundle_required" and not manager.jobs


def test_exact_imported_profile_cannot_skip_runtime_check_or_fall_back(bundle, monkeypatch):
    manager, base, choices = bundle
    review = manager.preview(
        {"bundle": {"contract_profile": base["id"], "task": "image.generate", "components": choices}}
    )
    job = manager.create(
        {
            "operation_id": new_id(),
            "preview_id": review["id"],
            "preview_digest": review["digest"],
            "name": "Pinned Flux",
            "lineage": [],
            "license": "Owner terms",
            "consent": True,
        }
    )
    manager.thread.join(5)
    profile = compatible_profile(manager.get(job["id"])["profile"])
    service = manager.owner.service
    monkeypatch.setattr(
        manager.owner,
        "catalog",
        lambda **kw: {
            "profiles": [
                {**profile, "state": "ready", "task_qualifications": {}, "ready_tasks": []},
                {**base, "state": "ready", "ready_tasks": ["image.generate"]},
            ],
            "digest": manager.owner.digest,
        },
    )
    monkeypatch.setattr(service.task_models, "_admit", lambda *a: pytest.fail("Unqualified import reached admission"))
    with pytest.raises(PythonFailure) as error:
        service.task_models.run(
            {
                "task": "image.generate",
                "profile": profile["id"],
                "input": {"prompt": "A green cube"},
                "operation_id": new_id(),
            }
        )
    assert error.value.code == "import_runtime_check_required" and not service.task_models.list()
