"""Owner bundles for existing task adapters; headers are data, never code."""

from copy import deepcopy
from pathlib import Path
import fcntl
import hashlib
import json
import math
import os
import struct
import time
from .database import safe_directory
from .local_python.environment import write_json
from .local_python.service import PythonFailure
from .model_catalog import ModelError
from .model_import_source import local_file, identity, error
from .validation import digest, new_id


FORMATS = {"gguf", "safetensors"}


def geometry(stream, format, size):
    """Finite tensor-name/shape contract; no tensor contents or frameworks."""
    used = 0

    def read(n):
        nonlocal used
        if not 0 <= n <= 16 * 1024 * 1024 - used:
            raise ValueError("header limit")
        raw = stream.read(n)
        used += len(raw)
        if len(raw) != n:
            raise ValueError("truncated header")
        return raw

    def num(kind):
        return struct.unpack("<" + kind, read(struct.calcsize(kind)))[0]

    def string(cap=1048576):
        n = num("Q")
        if n > cap:
            raise ValueError("string limit")
        return read(n).decode("utf-8")

    tensors = []
    if format == "gguf":
        if read(4) != b"GGUF" or num("I") not in {2, 3}:
            raise ValueError("GGUF version")
        count, metadata = num("Q"), num("Q")
        if not 1 <= count <= 16384 or not 0 <= metadata <= 512:
            raise ValueError("tensor count")
        scalars = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "B", 10: "Q", 11: "q", 12: "d"}

        def scalar(kind):
            if kind == 8:
                return string()
            if kind not in scalars:
                raise ValueError("metadata type")
            return num(scalars[kind])

        for _ in range(metadata):
            string(256)
            kind = num("I")
            if kind == 9:
                item = num("I")
                length = num("Q")
                if length > 262144:
                    raise ValueError("metadata array")
                for _ in range(length):
                    scalar(item)
            else:
                scalar(kind)
        for _ in range(count):
            name = string(512)
            dimensions = num("I")
            if not 1 <= dimensions <= 4:
                raise ValueError("tensor rank")
            shape = [num("Q") for _ in range(dimensions)]
            kind = num("I")
            offset = num("Q")
            if (
                not name
                or any(n < 1 or n > 2**30 for n in shape)
                or math.prod(shape) > 2**44
                or kind > 42
                or offset >= size
            ):
                raise ValueError("tensor geometry")
            tensors.append((name, list(reversed(shape))))
    elif format == "safetensors":
        length = num("Q")
        if not 2 <= length <= 16 * 1024 * 1024 - 8 or length + 8 >= size:
            raise ValueError("header length")
        header = json.loads(read(length))
        maximum = size - length - 8
        if not isinstance(header, dict) or not 1 <= len(header) <= 16384:
            raise ValueError("tensor map")
        for name, value in header.items():
            if name == "__metadata__":
                continue
            if (
                not isinstance(name, str)
                or len(name) > 512
                or not isinstance(value, dict)
                or set(value) != {"shape", "dtype", "data_offsets"}
            ):
                raise ValueError("tensor descriptor")
            shape = value["shape"]
            offset = value["data_offsets"]
            if (
                not isinstance(shape, list)
                or not 0 <= len(shape) <= 8
                or any(type(n) is not int or not 1 <= n <= 2**30 for n in shape)
                or not isinstance(offset, list)
                or len(offset) != 2
                or any(type(n) is not int for n in offset)
                or not 0 <= offset[0] < offset[1] <= maximum
            ):
                raise ValueError("tensor geometry")
            tensors.append((name, shape))
    else:
        raise ValueError("unsupported tensor container")
    if len({n for n, _ in tensors}) != len(tensors):
        raise ValueError("duplicate tensors")
    return {
        "format": format,
        "tensor_count": len(tensors),
        "geometry_digest": digest([[name, shape] for name, shape in sorted(tensors)]),
        "tensor_names_sample": [n for n, _ in tensors[:8]],
        "metadata_bytes": used,
    }


def contracts(manager):
    result = []
    for p in manager.owner.snapshot["profiles"]:
        if p.get("kind") != "task" or p["engine"]["id"] not in {
            "stable-diffusion.cpp",
            "onnxruntime",
            "sherpa-onnx",
            "whisper.cpp",
            "tesseract",
            "llama.cpp",
        }:
            continue
        components = []
        for c in p["components"]:
            path = manager.owner._artifact(c)
            components.append(
                {
                    "role": c["role"],
                    "name": c["name"],
                    "format": c["format"],
                    "bytes": c["bytes"],
                    "sha256": c["sha256"],
                    "cached": path.is_file() and path.stat().st_size == c["bytes"],
                    "optional": bool(c.get("optional")),
                }
            )
        result.append(
            {
                "id": p["id"],
                "title": p["title"],
                "tasks": list(p["tasks"]),
                "engine": p["engine"],
                "risk": p["risk"],
                "components": components,
                "license": p.get("license_details"),
            }
        )
    return result


def preview(manager, value):
    if (
        set(value) != {"bundle"}
        or not isinstance(value["bundle"], dict)
        or set(value["bundle"]) != {"contract_profile", "task", "components"}
    ):
        error("invalid_import_bundle", "Choose one supported adapter contract, task and its required components.")
    bundle = value["bundle"]
    base = next((p for p in manager.owner.snapshot["profiles"] if p["id"] == bundle["contract_profile"]), None)
    if not base or base.get("kind") != "task" or bundle["task"] not in base["tasks"]:
        error(
            "import_adapter_unsupported",
            "This task is not supported by the selected adapter contract. Choose a listed task profile.",
        )
    choices = bundle["components"]
    expected = {c["role"]: c for c in base["components"]}
    if (
        not isinstance(choices, dict)
        or set(choices) - set(expected)
        or not {k for k, c in expected.items() if not c.get("optional")} <= set(choices)
    ):
        error(
            "import_components_missing",
            "Supply every required component shown by this adapter: "
            + ", ".join(k for k, c in expected.items() if not c.get("optional"))
            + ".",
        )
    files = []
    for role, choice in choices.items():
        c = expected[role]
        if not isinstance(choice, dict) or len(choice) != 1 or not set(choice) <= {"path", "cached_sha256"}:
            error("invalid_import_bundle", "Choose a local file or the listed cached component for each role.")
        if "cached_sha256" in choice:
            if choice["cached_sha256"] != c["sha256"]:
                error(
                    "import_component_incompatible",
                    "The cached "
                    + role
                    + " does not match the selected adapter contract. Choose its listed compatible component.",
                )
            path = manager.owner._artifact(c)
            if not path.is_file() or path.is_symlink() or path.stat().st_size != c["bytes"]:
                error(
                    "import_component_missing",
                    "The selected cached " + role + " is unavailable. Set up that component or choose its local file.",
                )
            # Cached identity is reverified by ordinary setup before execution.
            files.append(
                {
                    "kind": "cached_component",
                    "role": role,
                    "filename": c["name"],
                    "path": str(path),
                    "bytes": c["bytes"],
                    "sha256": c["sha256"],
                    "component": deepcopy(c),
                    "metadata": None,
                }
            )
            continue
        if not isinstance(choice["path"], str):
            error("invalid_import_path", "Choose an absolute path for " + role + ".")
        suffix = Path(choice["path"]).suffix.lower().removeprefix(".")
        if (
            suffix != c["format"]
            and suffix != Path(c["name"]).suffix.lower().removeprefix(".")
            and not (c["format"] == "ggml" and suffix == "bin")
            and not (suffix in FORMATS and c["format"] in FORMATS and base["engine"]["id"] == "stable-diffusion.cpp")
            and not (c["format"] == "data" and suffix in {"json", "data"})
            and not (c["format"] == "txt" and suffix in {"txt", "dict", "vocab"})
        ):
            error(
                "import_component_incompatible",
                role
                + " needs "
                + c["format"]
                + " data for this adapter; a filename extension alone does not establish compatibility.",
            )
        with local_file(choice["path"], allowed_suffixes={"." + suffix}) as (stream, stamp):
            if suffix in FORMATS:
                try:
                    actual = geometry(stream, suffix, int(stamp["bytes"]))
                except (ValueError, UnicodeError, struct.error):
                    error(
                        "import_architecture_unsupported",
                        "The " + role + " file has invalid or unsupported tensor headers. No runtime was loaded.",
                    )
                reference = manager.owner._artifact(c)
                if reference.is_symlink() or not reference.is_file():
                    error(
                        "import_contract_reference_missing",
                        "Cache the supported reference component "
                        + c["name"]
                        + " first. Personal compares tensor names and shapes without loading either model.",
                    )
                with reference.open("rb") as known:
                    try:
                        contract = geometry(known, c["format"], c["bytes"])
                    except (ValueError, UnicodeError, struct.error):
                        error(
                            "import_architecture_unsupported",
                            "The cached reference has no supported tensor contract. Select a different adapter.",
                        )
                if actual["geometry_digest"] != contract["geometry_digest"]:
                    error(
                        "import_architecture_incompatible",
                        "The "
                        + role
                        + " tensor names or shapes differ from "
                        + base["title"]
                        + ". Choose its compatible architecture and all required encoder/VAE components. This image/task import does not use a chat template.",
                    )
            else:
                # Opaque ONNX/ggml/config contracts cannot be inferred from a raw
                # extension. Accept the exact supported component; no fake Ready.
                sha = hashlib.file_digest(stream, "sha256").hexdigest()
                if sha != c["sha256"]:
                    error(
                        "import_architecture_unverified",
                        "This "
                        + role
                        + " file differs from the supported "
                        + c["format"]
                        + " contract. Standalone architecture inference for this format is unavailable; choose its compatible cached component. Nothing was executed.",
                    )
                actual = {"format": suffix, "contract": "Exact supported component identity"}
        files.append(
            {
                "kind": "local_file",
                "role": role,
                "filename": Path(choice["path"]).name,
                "path": choice["path"],
                "stat_identity": stamp,
                "bytes": int(stamp["bytes"]),
                "metadata": actual,
                "format": suffix,
            }
        )
    copied = sum(f["bytes"] for f in files if f["kind"] == "local_file")
    manager.storage_check(copied)
    saved = {
        "id": new_id(),
        "bundle": True,
        "contract_profile": base["id"],
        "contract_revision": base["revision"],
        "task": bundle["task"],
        "risk_tier": "C"
        if any((f.get("format") or f.get("component", {}).get("format")) in {"pt", "ckpt", "pth"} for f in files)
        else base["risk"]["engine_tier"],
        "files": files,
        "metadata": None,
        "template": None,
        "license": "Owner supplied; review the model and each component license",
        "total_bytes": copied,
        "reused_bytes": sum(f["bytes"] for f in files if f["kind"] == "cached_component"),
        "created_at": time.time(),
        "fit": next(p["fit"] for p in manager.owner.catalog()["profiles"] if p["id"] == base["id"]),
        "notice": "Imported — not catalog-signed. Matching tensor geometry is a candidate contract, not proof of quality. Set up the exact engine and pass its real task check before Studio or Agent execution.",
    }
    saved["digest"] = digest(saved)
    write_json(manager.previews / (saved["id"] + ".json"), saved)
    return deepcopy(saved)


def copy(manager, job):
    owner = manager.owner
    base = owner.profile(job["review"]["contract_profile"])
    directory = manager.managed(job["id"])
    os.close(safe_directory(directory))
    components = []
    total = 0
    if base["revision"] != job["review"]["contract_revision"]:
        error("import_contract_changed", "The adapter contract changed. Review the bundle again.")
    with (owner.cache / "download.lock").open("a") as lease:
        fcntl.flock(lease, fcntl.LOCK_EX)
        for f in job["review"]["files"]:
            if manager.stop.is_set():
                manager._save(job, state="cancelled", error="Bundle import stopped. Source files are kept.")
                return
            if f["kind"] == "cached_component":
                components.append(deepcopy(f["component"]))
                continue
            name = f["role"] + Path(f["filename"]).suffix.lower()
            target = directory / name
            h = hashlib.sha256()
            count = 0
            last = 0
            with (
                local_file(f["path"], f["stat_identity"], allowed_suffixes={target.suffix}) as (source, stamp),
                target.open("xb") as out,
            ):
                while chunk := source.read(1 << 20):
                    if manager.stop.is_set():
                        manager._save(
                            job,
                            state="cancelled",
                            error="Bundle import stopped. Partial managed files and source are kept.",
                        )
                        return
                    out.write(chunk)
                    h.update(chunk)
                    count += len(chunk)
                    if time.monotonic() - last > 0.2:
                        manager._save(job, completed_bytes=total + count)
                        last = time.monotonic()
                out.flush()
                os.fsync(out.fileno())
                if identity(os.fstat(source.fileno())) != stamp or count != f["bytes"]:
                    error("import_source_changed", "A component changed during import. Review the original again.")
            c = next(c for c in base["components"] if c["role"] == f["role"])
            components.append(
                {
                    "role": f["role"],
                    "name": name,
                    "format": f["format"],
                    "bytes": count,
                    "sha256": h.hexdigest(),
                    "import_id": job["id"],
                    "sources": [],
                }
            )
            total += count
        profile = deepcopy(base)
        task = job["review"]["task"]
        identical = all(
            any(c["role"] == original["role"] and c["sha256"] == original["sha256"] for original in base["components"])
            for c in components
        )
        license = (
            deepcopy(base["license_details"])
            if identical
            else {
                "name": job["license"],
                "commercial": "conditional",
                "url": None,
                "summary": "Owner supplied. Check all weight/component terms; no output rights are asserted.",
                "attribution_required": False,
                "gated": False,
            }
        )
        for key in (
            "catalog_digest",
            "qualification",
            "task_qualifications",
            "fit",
            "recommended",
            "recommended_for_tasks",
            "ready_tasks",
            "selected_execution",
            "source",
            "language_details",
            "license_details",
        ):
            profile.pop(key, None)
        profile["risk"] = {
            **profile["risk"],
            "engine_tier": job["review"]["risk_tier"],
            "weights": "executable" if job["review"]["risk_tier"] == "C" else "data",
        }
        profile.update(
            id="import-" + job["id"],
            title=job["name"],
            origin="imported",
            kind="task",
            tasks={task: deepcopy(base["tasks"][task])},
            components=components,
            files=[{k: v for k, v in c.items() if k not in {"role", "optional"}} for c in components],
            bytes=sum(c["bytes"] for c in components),
            revision=digest(
                {
                    "components": [[c["role"], c["sha256"]] for c in components],
                    "contract": base["revision"],
                    "task": task,
                    "license": job["license"],
                    "lineage": job["lineage"],
                }
            ),
            signature_status="Imported — not catalog-signed",
            task_runtime_available=True,
            requires_task_qualification=True,
            description_short="Owner bundle for " + task + "; exact adapter contract and components.",
            description="Owner-imported compatible bundle. Runtime functionality requires a real task check on the chosen placement.",
            lineage=deepcopy(job["lineage"]),
            lineage_status="Owner supplied; file identity does not prove ancestry.",
            source_identity={
                "contract_profile": base["id"],
                "contract_revision": base["revision"],
                "components": [{k: c[k] for k in ("role", "sha256", "bytes")} for c in components],
            },
            license=license,
            owner_license_label=job["license"],
            license_status="Inherited pinned publisher terms for identical components"
            if identical
            else "Owner supplied; conditions not catalog verified",
            approval_notice="Files verified; set up this exact runtime and pass its task check before running Studio or Agent tools.",
            selected_runtime={"runtime_self_test": "NOT_RUN"},
            limitations=[
                "Only the reviewed adapter architecture and components are supported.",
                "A functionality check is required; it is not a quality benchmark.",
            ],
        )
        manager._save(job, profile=profile, state="ready", completed_bytes=total, managed_path=str(directory))
        model = {
            "profile_id": profile["id"],
            "state": "needs_setup",
            "hash_verified": True,
            "model_path": next((str(owner._artifact(c)) for c in components if c["role"] == "weights"), None),
            "error": profile["approval_notice"],
        }
        owner.models[profile["id"]] = model
        write_json(owner.root / ("model-" + profile["id"] + ".json"), model)
