"""Bounded format inspection; no model framework or executable deserializer."""

import hashlib
import json
from .local_python.service import PythonFailure

SUFFIXES = {".gguf", ".onnx", ".safetensors", ".pt", ".bin", ".ckpt"}


def inspect(stream, suffix, size):
    prefix = stream.read(min(size, 1 << 20))
    facts = {}
    tier = "B"
    if suffix == ".safetensors":
        length = int.from_bytes(prefix[:8], "little")
        if not 2 <= length <= ((1 << 20) - 8) or 8 + length > size:
            raise ValueError("invalid safe tensor header")
        header = json.loads(prefix[8 : 8 + length])
        end = size - 8 - length
        if not isinstance(header, dict) or len(header) > 100000:
            raise ValueError("invalid tensor map")
        for name, value in header.items():
            if name == "__metadata__":
                if not isinstance(value, dict) or any(
                    not isinstance(k, str) or not isinstance(v, str) for k, v in value.items()
                ):
                    raise ValueError("invalid tensor metadata")
                continue
            if (
                not isinstance(value, dict)
                or set(value) != {"dtype", "shape", "data_offsets"}
                or not isinstance(value["dtype"], str)
                or not isinstance(value["shape"], list)
                or len(value["shape"]) > 32
                or any(type(n) is not int or n < 0 or n > 2**40 for n in value["shape"])
            ):
                raise ValueError("invalid tensor geometry")
            offsets = value["data_offsets"]
            if (
                not isinstance(offsets, list)
                or len(offsets) != 2
                or any(type(n) is not int for n in offsets)
                or not 0 <= offsets[0] <= offsets[1] <= end
            ):
                raise ValueError("invalid tensor offsets")
        facts = {"tensor_count": len(header) - int("__metadata__" in header)}
    elif suffix == ".onnx":
        # ModelProto begins with protobuf ir_version (field 1, varint). The
        # graph remains opaque data; external tensor paths are never followed.
        if len(prefix) < 2 or prefix[0] != 8:
            raise ValueError("missing ONNX IR version")
        version = 0
        shift = 0
        for byte in prefix[1:11]:
            version |= (byte & 127) << shift
            shift += 7
            if byte < 128:
                break
        else:
            raise ValueError("invalid ONNX version")
        if not 1 <= version <= 100:
            raise ValueError("unsupported ONNX IR")
        facts = {"ir_version": version, "external_data": "Not opened; standalone file only"}
    else:
        if not (prefix.startswith(b"PK\x03\x04") or len(prefix) > 1 and prefix[0] == 128 and prefix[1] in range(2, 6)):
            raise ValueError("unsupported pickle container")
        tier = "C"
        facts = {"executable_model_code": True, "inspection": "Opaque file; never unpickled by Personal"}
    return {
        "format": suffix[1:],
        "architecture": None,
        "context_tokens": None,
        "tensor_count": facts.get("tensor_count"),
        "metadata_bytes": len(prefix),
        "metadata_digest": hashlib.sha256(prefix).hexdigest(),
        "tokenizer_digest": None,
        "template_digest": None,
        "template_source": None,
        "tensor_integrity": "Covered by managed whole-file SHA-256",
        "runtime_self_test": "NOT_RUN",
        "facts": facts,
        "risk_tier": tier,
    }


def signature(prefix, suffix):
    if suffix == ".gguf":
        return len(prefix) >= 8 and prefix[:4] == b"GGUF" and int.from_bytes(prefix[4:8], "little") in {2, 3}
    if suffix == ".onnx":
        return len(prefix) > 1 and prefix[0] == 8
    if suffix == ".safetensors":
        return len(prefix) > 8 and 2 <= int.from_bytes(prefix[:8], "little") <= ((1 << 20) - 8) and prefix[8:9] == b"{"
    return prefix.startswith(b"PK\x03\x04") or len(prefix) > 1 and prefix[0] == 128 and prefix[1] in range(2, 6)


def profile(job, weights):
    from .validation import digest

    suffix = weights["filename"].rsplit(".", 1)[-1].lower()
    task = job["review"]["task"]
    tier = "C" if suffix in {"pt", "bin", "ckpt"} else "B"
    engine = "sherpa-onnx" if task == "audio.diarize" else "onnxruntime" if suffix == "onnx" else "stable-diffusion.cpp"
    file = {
        "name": "weights." + suffix,
        "format": suffix,
        "bytes": weights["bytes"],
        "sha256": weights["sha256"],
        "import_id": job["id"],
        "sources": [],
    }
    return {
        "id": "import-" + job["id"],
        "title": job["name"],
        "kind": "task",
        "bytes": weights["bytes"],
        "files": [file],
        "components": [{"role": "weights", **file}],
        "tasks": {task: {}},
        "good_for": ["Managed import for " + task],
        "limitations": ["A compatible standalone adapter is not included in this build."],
        "description_short": "Owner-imported task data; runtime compatibility not established.",
        "engine": {"id": engine, "min_release": "not_available", "mode": "one_shot"},
        "risk": {"weights": "executable" if tier == "C" else "data", "engine_tier": tier},
        "revision": digest(
            {"sha256": weights["sha256"], "task": task, "license": job["license"], "lineage": job["lineage"]}
        ),
        "origin": "imported",
        "signature_status": "Imported — not catalog-signed",
        "source_identity": {k: weights[k] for k in ("kind", "filename", "sha256")},
        "source": None,
        "metadata": weights["metadata"],
        "lineage": job["lineage"],
        "lineage_status": "Owner-supplied ancestry; file identity does not prove ancestry.",
        "license": {
            "name": job["license"],
            "commercial": "conditional",
            "url": None,
            "summary": "Owner supplied; commercial conditions have not been verified.",
            "gated": False,
            "attribution_required": False,
        },
        "languages": ["Not provided"],
        "quantization": "Not assessed",
        "kv_bytes_per_token": None,
        "compatibility_unknown": True,
        "recurrent_bytes": 0,
        "layers": None,
        "estimate_margin_bytes": max(1 << 30, weights["bytes"] // 2),
        "estimate_method": "Standalone task format. Runtime compatibility is not established.",
        "approval_notice": "Managed data import only. This build has no compatible standalone task adapter; no code was executed.",
        "task_runtime_available": False,
        "template_source": None,
        "template_sha256": None,
        "projector_sha256": None,
        "projector": None,
        "projector_use": None,
        "selected_runtime": {"runtime_self_test": "NOT_RUN"},
    }
