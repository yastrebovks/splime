"""Owner-reviewed model imports, managed copies and immutable provenance facts."""

from .workload_limits import current as workload_limits
from copy import deepcopy
from pathlib import Path
from threading import Event, Thread
import base64
import binascii
import fcntl
import hashlib
import json
import os
import re
import shutil
import socket
import stat
import time
from .local_python.environment import write_json
from .local_python.service import PythonFailure, operation_id
from .model_catalog import ModelError
from .validation import digest, new_id, validate
from .database import safe_directory
from .model_import_source import inspect_local, local_file, identity, pinned_hf, hf_metadata, error
from .task_import_facts import SUFFIXES, signature
from .model_import_profile import make_profile, metadata_summary, geometry

TERMINAL = {"ready", "failed", "cancelled", "deleted"}


class ModelImports:
    def __init__(self, owner):
        self.owner = owner
        self.root = owner.root / "imports"
        self.previews = owner.root / "import-previews"
        os.close(safe_directory(self.root))
        os.close(safe_directory(self.previews))
        self.uploads = {}
        self.upload_root = self.root / "uploads"
        os.close(safe_directory(self.upload_root))
        self.jobs = {}
        self.thread = None
        self.current = None
        self.stop = Event()
        self.transfer = None
        for path in self.root.glob("*.json"):
            saved = json.loads(path.read_text())
            validate("personal_id", saved["id"])
            if path.name != saved["id"] + ".json":
                error("import_record_invalid", "An import record has an invalid identity.")
            if saved["state"] not in TERMINAL:
                saved.update(
                    state="failed",
                    error="Import interrupted. Preview the source again; no download or copy is replayed.",
                )
                write_json(path, saved)
            self.jobs[saved["id"]] = saved
        self.profile_snapshot = {
            j["profile"]["id"]: deepcopy(j["profile"]) for j in self.jobs.values() if j.get("profile")
        }

    def profiles(self, *, history=False):
        # Immutable copy-on-write publication avoids DB→model-owner lock inversion.
        snapshot = self.profile_snapshot
        return [deepcopy(p) for p in snapshot.values() if history or not p.get("deleted")]

    def view(self, job):
        saved = deepcopy(job)
        if saved.get("profile"):
            from spl.hardware import hardware
            from .local_ai import estimate

            limits = self.owner.service.host.policy()["limits"]
            p = saved["profile"]
            p["fit"] = estimate(p, hardware(), limits.get("model_context_tokens", 4096), limits.get("model_slots", 1))
        return saved

    def list(self):
        with self.owner.lock:
            return [self.view(j) for j in self.jobs.values()]

    def get(self, entity):
        validate("personal_id", entity)
        with self.owner.lock:
            if entity not in self.jobs:
                error("missing_entity", "Model import not found.", 404)
            return self.view(self.jobs[entity])

    def _save(self, job, **changes):
        with self.owner.lock:
            job.update(changes)
            from .telemetry_generation import preparation_marker, reconcile

            telemetry = getattr(self.owner.service, "telemetry", None)
            changed = preparation_marker(job, "import") if telemetry else False
            write_json(self.root / (job["id"] + ".json"), job)
            if job.get("profile"):
                self.profile_snapshot = {**self.profile_snapshot, job["profile"]["id"]: deepcopy(job["profile"])}
                search = getattr(self.owner.service, "search", None)
                if search:
                    search.invalidate()
            saved = deepcopy(job) if changed else None
        if saved is not None:
            reconcile(saved, telemetry)

    def _cleanup_copied_uploads(self, job):
        # A verified managed copy no longer needs its temporary browser input,
        # even when runtime placement still needs the owner's decision.
        for file in job["review"]["files"]:
            if file.get("uploaded_filename") and Path(file["path"]).parent == self.upload_root:
                try:
                    with local_file(file["path"], file["stat_identity"]):
                        pass
                    Path(file["path"]).unlink()
                except (OSError, PythonFailure):
                    self._save(
                        job,
                        cleanup_warning="The temporary browser upload copy was retained because its identity or storage changed. The verified managed copy is preserved.",
                    )

    def storage_check(self, managed, *, staging=0, existing_staging=0):
        limits = self.owner.service.host.policy()["limits"]
        used = self.owner.storage_bytes()
        free = shutil.disk_usage(self.owner.cache).free
        quota = limits["model_storage_quota_bytes"]
        reserve = limits["disk_reserve_bytes"]
        required = managed + staging
        if required == 0 and existing_staging == 0:
            return
        quota_exceeded = used + existing_staging + required > quota
        disk_exceeded = free < required + reserve
        if not quota_exceeded and not disk_exceeded:
            return
        gib = lambda n: (
            str(n) + " B"
            if n < 1024
            else format(n / 1024, ".1f") + " KiB"
            if n < (1 << 20)
            else format(n / (1 << 20), ".1f") + " MiB"
            if n < (1 << 30)
            else format(n / (1 << 30), ".2f") + " GiB"
        )
        message = (
            ("Model storage quota exceeded" if quota_exceeded else "Insufficient free disk after the reserve")
            + ". Used "
            + gib(used)
            + " / limit "
            + gib(quota)
            + ". Existing staging "
            + gib(existing_staging)
            + "; new staging "
            + gib(staging)
            + " + managed copy "
            + gib(managed)
            + ". Free disk "
            + gib(free)
            + "; reserve "
            + gib(reserve)
            + ". Open Storage to review the limit, or choose compatible cached components. Source files are kept."
        )
        failure = PythonFailure("model_storage_limit", 409, message)
        failure.details = {
            "storage": {
                "used_bytes": used,
                "quota_bytes": quota,
                "existing_staging_bytes": existing_staging,
                "staging_bytes": staging,
                "managed_copy_bytes": managed,
                "free_disk_bytes": free,
                "reserve_bytes": reserve,
                "quota_exceeded": quota_exceeded,
                "disk_exceeded": disk_exceeded,
                "deduplicated_bytes": 0,
            }
        }
        raise failure

    def upload_start(self, value):
        self.owner.service.local_python._mutation()
        if (
            type(value) is not dict
            or not {"operation_id", "filename", "bytes"} <= set(value)
            or set(value) - {"operation_id", "filename", "bytes", "task"}
            or not isinstance(value["filename"], str)
            or Path(value["filename"]).name != value["filename"]
            or Path(value["filename"]).suffix.lower() not in SUFFIXES
            or len(value["filename"]) > 255
            or type(value["bytes"]) is not int
            or not 24 <= value["bytes"]
        ):
            error("invalid_import_file", "Choose one GGUF file. Only its managed copy is uploaded to this computer.")
        operation_id(value["operation_id"])
        if "task" in value and not isinstance(value["task"], str):
            error("invalid_import_task", "Choose one supported task.")
        if value.get("task") or Path(value["filename"]).suffix.lower() != ".gguf":
            from .task_contracts import contract

            contract(value.get("task"))
        with self.owner.lock:
            prior = next((u for u in self.uploads.values() if u["operation_id"] == value["operation_id"]), None)
            if prior:
                if prior["command_digest"] != digest(value):
                    error("idempotency_conflict", "This upload operation has different file details.", 409)
                return deepcopy(prior)
            if (
                any(u["state"] == "uploading" for u in self.uploads.values())
                or self.current
                and self.jobs[self.current]["state"] not in TERMINAL
                or self.owner.download_thread
                and self.owner.download_thread.is_alive()
            ):
                error("model_busy", "Finish or cancel the current model transfer before uploading another file.", 409)
            limits = self.owner.service.host.policy()["limits"]
            staging = sum(p.stat().st_size for p in self.upload_root.iterdir() if not p.is_symlink())
            self.storage_check(value["bytes"], staging=value["bytes"], existing_staging=staging)
            entity = new_id()
            extension = Path(value["filename"]).suffix.lower()
            path = self.upload_root / (entity + extension)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            os.close(fd)
            job = {
                **value,
                "id": entity,
                "extension": extension,
                "command_digest": digest(value),
                "completed_bytes": 0,
                "state": "uploading",
            }
            self.uploads[entity] = job
            return deepcopy(job)

    def _upload(self, entity):
        validate("personal_id", entity)
        if entity not in self.uploads:
            error("upload_missing", "This upload is unavailable. Choose the file again.", 404)
        return self.uploads[entity], self.upload_root / (entity + self.uploads[entity].get("extension", ".gguf"))

    def upload_chunk(self, entity, value):
        self.owner.service.local_python._mutation()
        if (
            type(value) is not dict
            or set(value) != {"offset", "content_base64", "sha256"}
            or type(value["offset"]) is not int
            or value["offset"] < 0
            or not isinstance(value["content_base64"], str)
            or len(value["content_base64"]) > 700000
            or not isinstance(value["sha256"], str)
        ):
            error("invalid_upload_chunk", "Provide one bounded file chunk and its exact offset and SHA256.")
        try:
            raw = base64.b64decode(value["content_base64"], validate=True)
        except (ValueError, binascii.Error):
            error("invalid_upload_chunk", "Invalid file chunk encoding.")
        if not raw or len(raw) > 524288 or hashlib.sha256(raw).hexdigest() != value["sha256"]:
            error("invalid_upload_chunk", "File chunk identity or size is invalid.")
        with self.owner.lock:
            job, path = self._upload(entity)
            offset = value["offset"]
            end = offset + len(raw)
            if job["state"] != "uploading" or offset > job["completed_bytes"] or end > job["bytes"]:
                error("upload_changed", "The file chunk does not match the current upload offset or size.", 409)
            if offset == 0 and not signature(raw, job.get("extension", ".gguf")):
                error(
                    "invalid_import_file", "This file is not a supported GGUF model. No model was copied or approved."
                )
            if offset < job["completed_bytes"]:
                with path.open("rb") as stream:
                    stream.seek(offset)
                    if end > job["completed_bytes"] or stream.read(len(raw)) != raw:
                        error("upload_changed", "A repeated file chunk changed.", 409)
            else:
                with path.open("r+b") as stream:
                    stream.seek(offset)
                    stream.write(raw)
                job["completed_bytes"] = end
            return deepcopy(job)

    def upload_finish(self, entity):
        self.owner.service.local_python._mutation()
        with self.owner.lock:
            job, path = self._upload(entity)
            if job["completed_bytes"] != job["bytes"]:
                error("upload_incomplete", "Wait for the complete file before reviewing it.", 409)
            review = self.preview({"path": str(path), **({"task": job["task"]} if job.get("task") else {})})
            job["state"] = "uploaded"
            review["files"][0]["uploaded_filename"] = job["filename"]
            review.pop("digest")
            review["digest"] = digest(review)
            write_json(self.previews / (review["id"] + ".json"), review)
            return review

    def upload_cancel(self, entity):
        self.owner.service.local_python._mutation()
        with self.owner.lock:
            job, path = self._upload(entity)
            if any(
                j["state"] not in TERMINAL and any(f.get("path") == str(path) for f in j["review"]["files"])
                for j in self.jobs.values()
            ):
                error(
                    "model_busy",
                    "This upload is being copied into its approved managed import. Wait for that import to finish.",
                    409,
                )
            if job["state"] in {"uploading", "uploaded"}:
                path.unlink(missing_ok=True)
                job["state"] = "cancelled"
            return deepcopy(job)

    def _hf_metadata(self, value):
        return hf_metadata(value)

    def _preview_fit(self, files, metadata):
        from spl.hardware import hardware
        from .local_ai import estimate

        limits = self.owner.service.host.policy()["limits"]
        weights = files[0]["bytes"]
        kv = geometry(metadata) if metadata else None
        profile = {
            "bytes": weights,
            "kv_bytes_per_token": kv,
            "compatibility_unknown": kv is None,
            "quantization": "Not assessed",
            "estimate_margin_bytes": max(1 << 30, weights // 2),
        }
        return estimate(profile, hardware(), limits.get("model_context_tokens", 4096), limits.get("model_slots", 1))

    def preview(self, value):
        self.owner.service.local_python._mutation()
        if type(value) is not dict:
            error("invalid_import_source", "Choose a local file or a pinned public repository.")
        if value.get("task") is not None:
            if not isinstance(value["task"], str):
                error("invalid_import_task", "Choose one supported task.")
            from .task_contracts import contract

            contract(value["task"])
        if "bundle" in value:
            from .task_import_bundle import preview

            return preview(self, value)
        if value.get("task") in {
            "image.generate",
            "image.edit",
            "image.upscale",
            "tts.speak",
            "audio.diarize",
            "asr.transcribe",
            "ocr.document",
            "image.remove_background",
            "text.rerank",
            "vision.describe",
        } and str(value.get("path", value.get("filename", ""))).lower().endswith(".gguf"):
            error(
                "import_bundle_required",
                "This task GGUF needs a supported adapter bundle and its required components, such as encoder and VAE. Choose Task adapter bundle. The extension does not establish an architecture; no chat template is required for an image task.",
            )
        template = value.get("template")
        if template is not None and (
            not isinstance(template, str)
            or not 1 <= len(template.encode()) <= workload_limits(self.owner.service)["template_bytes"]
            or "\0" in template
        ):
            error(
                "invalid_import_template",
                "The explicit Jinja template exceeds the selected workload profile template byte budget, or contains NUL. Review the budget in Resources. It is data for llama.cpp, not Python.",
            )
        if "path" in value:
            if set(value) - {"path", "projector_path", "template", "task"}:
                error("invalid_import_source", "Choose a file, optional projector file and optional Jinja text.")
            weights = inspect_local(value["path"], limits=workload_limits(self.owner.service))
            files = [{**weights, "role": "weights"}]
            if value.get("projector_path"):
                files.append(
                    {
                        **inspect_local(
                            value["projector_path"], projector=True, limits=workload_limits(self.owner.service)
                        ),
                        "role": "projector",
                    }
                )
            metadata = metadata_summary(weights["metadata"])
            files = [{**f, "metadata": metadata_summary(f["metadata"])} for f in files]
            license = metadata["facts"].get("general.license")
        else:
            pinned_hf(value)
            remote = self._hf_metadata(value)
            files = remote["files"]
            metadata = None
            license = remote["license"]
        task = value.get("task")
        suffix = Path(files[0]["filename"]).suffix.lower()
        if suffix != ".gguf":
            from .task_contracts import contract

            if task in {"chat", "text.embed"}:
                error("invalid_import_task", "Select the task implemented by these data files.")
            contract(task)
        saved = {
            "id": new_id(),
            "task": task,
            "risk_tier": "C" if suffix in {".pt", ".bin", ".ckpt"} else "A" if suffix == ".gguf" else "B",
            "files": files,
            "metadata": metadata,
            "total_bytes": sum(f["bytes"] for f in files),
            "inspection_limits": workload_limits(self.owner.service),
            "template": template,
            "license": license or "Not provided",
            "created_at": time.time(),
            "fit": self._preview_fit(files, metadata),
            "notice": "Imported — not catalog-signed. Review source, license and ancestry. Runtime support is unmeasured until qualification.",
        }
        saved["digest"] = digest(saved)
        write_json(self.previews / (saved["id"] + ".json"), saved)
        return deepcopy(saved)

    def _review(self, value):
        validate("personal_id", value["preview_id"])
        path = self.previews / (value["preview_id"] + ".json")
        if not path.is_file():
            error("import_preview_missing", "Preview this source before importing.", 409)
        saved = json.loads(path.read_text())
        proof = {k: v for k, v in saved.items() if k != "digest"}
        if saved["digest"] != value["preview_digest"] or digest(proof) != saved["digest"]:
            error("import_preview_changed", "The source review changed. Preview and review it again.", 409)
        return saved

    def create(self, value):
        self.owner.service.local_python._mutation()
        if (
            type(value) is not dict
            or not {"operation_id", "preview_id", "preview_digest", "name", "lineage", "license", "consent"}
            <= set(value)
            or set(value)
            - {
                "operation_id",
                "preview_id",
                "preview_digest",
                "name",
                "lineage",
                "license",
                "consent",
                "capacity_warning_ack",
                "placement",
                "confirmations",
            }
            or value.get("consent") is not True
        ):
            error("consent_required", "Review the exact files, size, license and lineage before importing.", 403)
        operation_id(value["operation_id"])
        if "capacity_warning_ack" in value and type(value["capacity_warning_ack"]) is not bool:
            error("import_definition_invalid", "The capacity warning acknowledgement must be a boolean.")
        if (
            not isinstance(value["name"], str)
            or not 1 <= len(value["name"]) <= 100
            or not isinstance(value["license"], str)
            or not 1 <= len(value["license"]) <= 256
            or type(value["lineage"]) is not list
            or len(value["lineage"]) > 16
        ):
            error("import_definition_invalid", "Use a name, license label and at most16 ancestry records.")
        for item in value["lineage"]:
            if (
                type(item) is not dict
                or set(item) != {"kind", "name", "revision", "evidence_url"}
                or item["kind"] not in {"original", "modification", "quantization"}
                or not isinstance(item["name"], str)
                or not 1 <= len(item["name"]) <= 256
                or item["revision"] is not None
                and (not isinstance(item["revision"], str) or not 1 <= len(item["revision"]) <= 256)
                or item["evidence_url"] is not None
                and (
                    not isinstance(item["evidence_url"], str)
                    or not item["evidence_url"].startswith("https://")
                    or len(item["evidence_url"]) > 2048
                )
            ):
                error(
                    "import_lineage_invalid",
                    "Each ancestry item needs a kind, name, optional revision and HTTPS evidence URL. No URL is opened.",
                )
        with self.owner.service.local_python.lock, self.owner.lock:
            prior = next((j for j in self.jobs.values() if j["operation_id"] == value["operation_id"]), None)
            if prior:
                if prior["command_digest"] != digest(value):
                    error("idempotency_conflict", "This operation ID has different import inputs.", 409)
                return self.view(prior)
            review = self._review(value)
            if (
                value.get("placement", "docker") not in {"docker", "host"}
                or type(value.get("confirmations", [])) is not list
                or any(not isinstance(c, str) for c in value.get("confirmations", []))
            ):
                error("invalid_schema", "Review a placement and its exact confirmations.")
            if (
                review["risk_tier"] == "C"
                and value.get("placement", "docker") == "host"
                and "host_executable_model_code" not in value.get("confirmations", [])
            ):
                error(
                    "placement_consent_required",
                    "Executable model formats require an explicit level C host confirmation.",
                    403,
                )
            if value.get("placement") == "host" and "host_not_isolated" not in value.get("confirmations", []):
                error(
                    "placement_consent_required",
                    "Confirm that this runtime runs outside Docker with your user permissions.",
                    403,
                )
            if (
                review.get("task") != "text.embed"
                and review["files"][0]["filename"].lower().endswith(".gguf")
                and review["metadata"]
                and not review["metadata"]["template_digest"]
                and not review["template"]
            ):
                error(
                    "import_template_required",
                    "This GGUF has no embedded chat template. Preview it with explicit Jinja text before importing.",
                )
            for file in review["files"]:
                if file["kind"] == "local_file":
                    with local_file(file["path"], file["stat_identity"]):
                        pass
            if (
                any(u["state"] == "uploading" for u in self.uploads.values())
                or self.thread
                and self.thread.is_alive()
                or self.owner.download_thread
                and self.owner.download_thread.is_alive()
            ):
                error("model_busy", "Finish or cancel the current model transfer first.", 409)
            limits = self.owner.service.host.policy()["limits"]
            required = review["total_bytes"] + (
                0 if review.get("bundle") else self.owner.snapshot["runtime"]["bytes"] * 4
            )
            self.storage_check(required)
            fit = self._preview_fit(review["files"], review["metadata"])
            if (
                fit["capacity"]["status"] == "Won't fit on this computer"
                and value.get("capacity_warning_ack") is not True
            ):
                error(
                    "capacity_warning_required",
                    "Won't fit on this computer. Confirm explicitly to copy or download these files; the model cannot run within this machine's memory estimate.",
                    409,
                )
            entity = new_id()
            job = {
                "id": entity,
                "operation_id": value["operation_id"],
                "command_digest": digest(value),
                "review": review,
                "name": value["name"],
                "lineage": deepcopy(value["lineage"]),
                "license": value["license"],
                "capacity_warning_ack": value.get("capacity_warning_ack", False),
                "state": "copying" if review["files"][0]["kind"] == "local_file" else "downloading",
                "completed_bytes": 0,
                "total_bytes": review["total_bytes"],
                "created_at": time.time(),
                "error": None,
                "profile": None,
            }
            job.update(placement=value.get("placement"), confirmations=deepcopy(value.get("confirmations", [])))
            self.jobs[entity] = job
            self.current = entity
            self.stop.clear()
            self._save(job)
            self.thread = Thread(target=self._copy, args=(job,), name="model-import", daemon=True)
            try:
                self.thread.start()
            except RuntimeError:
                self._save(job, state="failed", error="The import worker could not start. No source was copied.")
                raise
            return self.view(job)

    def managed(self, entity):
        validate("personal_id", entity)
        root = self.owner.cache / "imports"
        if root.is_symlink():
            error("import_cache_invalid", "The managed import directory must not be a symbolic link.")
        path = root / entity
        if path.is_symlink():
            error("import_cache_invalid", "The managed import directory must not be a symbolic link.")
        return path

    def template_path(self, profile):
        entity = profile["id"].removeprefix("import-")
        path = self.managed(entity) / "chat.jinja"
        # Explicit templates are bounded data passed only to native Jinja.
        fd = None
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            info = os.fstat(fd)
            maximum = profile.get("template_bytes") or 65536
            if not stat.S_ISREG(info.st_mode) or not 1 <= info.st_size <= maximum:
                error("import_template_changed", "The imported template is unavailable or changed.", 409)
            with os.fdopen(fd, "rb") as stream:
                fd = None
                raw = stream.read(maximum + 1)
            if hashlib.sha256(raw).hexdigest() != profile["template_sha256"]:
                error("import_template_changed", "The imported template changed. Preview a new import.", 409)
        except OSError:
            error("import_template_changed", "The imported template is unavailable. Preview a new import.", 409)
        finally:
            if fd is not None:
                os.close(fd)
        return path

    def runtime_observed(self, profile, props):
        entity = profile.removeprefix("import-")
        with self.owner.lock:
            job = self.jobs[entity]
            model = job["profile"]
            build = props.get("build_info")
            if len(json.dumps(build)) > 4096:
                build = "Native build details exceeded the recording limit"
            model["selected_runtime"] = {
                **model["selected_runtime"],
                "runtime_self_test": "Native load and template observed; qualification required",
                "build_info": build,
                "observed_template_sha256": hashlib.sha256(str(props.get("chat_template")).encode()).hexdigest(),
                "observed_at": time.time(),
            }
            self._save(job)

    def _copy(self, job):
        try:
            if job["review"].get("bundle"):
                from .task_import_bundle import copy

                copy(self, job)
                return
            os.close(safe_directory(self.owner.cache / "imports"))
            directory = self.managed(job["id"])
            os.close(safe_directory(directory))
            with (self.owner.cache / "download.lock").open("a") as transfer:
                fcntl.flock(transfer, fcntl.LOCK_EX)
                completed = []
                total = 0
                for file in job["review"]["files"]:
                    if self.stop.is_set():
                        break
                    name = (
                        "weights" + Path(file["filename"]).suffix.lower()
                        if file["role"] == "weights"
                        else "projector.gguf"
                    )
                    target = directory / name
                    if file["kind"] == "local_file":
                        h = hashlib.sha256()
                        last = 0
                        with (
                            local_file(file["path"], file["stat_identity"]) as (source, stamp),
                            target.open("xb") as out,
                        ):
                            count = 0
                            while chunk := source.read(1 << 20):
                                if self.stop.is_set():
                                    break
                                h.update(chunk)
                                out.write(chunk)
                                count += len(chunk)
                                if time.monotonic() - last > 0.2:
                                    self._save(job, completed_bytes=total + count)
                                    last = time.monotonic()
                            out.flush()
                            os.fsync(out.fileno())
                            if identity(os.fstat(source.fileno())) != stamp:
                                error(
                                    "import_source_changed", "Source changed while copying. No model was approved.", 409
                                )
                        if self.stop.is_set():
                            break
                        if count != file["bytes"]:
                            error("import_source_changed", "Source size changed while copying.", 409)
                        saved = {**file, "sha256": h.hexdigest()}
                    else:
                        from .native_artifacts import NativeArtifacts

                        owner = self.owner
                        # Reuse the existing bounded HTTPS/range/hash implementation;
                        # this transfer adapter changes only the owned destination/state.
                        manager = self

                        class Transfer(NativeArtifacts):
                            artifact_transport_factory = owner.artifact_transport_factory
                            cache = owner.cache
                            cancel_download = manager.stop
                            response = None

                            def _artifact(self, f):
                                return target

                            def _state(self, **changes):
                                manager._save(
                                    job,
                                    completed_bytes=total + changes.get("downloaded_bytes", 0),
                                    transfer_state=changes.get("state", "downloading"),
                                )

                        channel = Transfer()
                        self.transfer = channel
                        result = channel._fetch(
                            {
                                "name": name,
                                "format": "gguf",
                                "bytes": file["bytes"],
                                "sha256": file["sha256"],
                                "sources": [file["source"]],
                            },
                            weights=True,
                        )
                        self.transfer = None
                        if result is None:
                            break
                        saved = deepcopy(file)
                    actual = inspect_local(
                        str(target),
                        projector=file["role"] == "projector",
                        limits=job["review"].get("inspection_limits") or workload_limits(self.owner.service),
                    )
                    metadata = metadata_summary(actual["metadata"])
                    if file.get("metadata") and metadata["metadata_digest"] != file["metadata"]["metadata_digest"]:
                        error("import_source_changed", "Copied GGUF metadata does not match the reviewed source.", 409)
                    if file.get("uploaded_filename"):
                        saved = {**saved, "kind": "browser_upload", "filename": file["uploaded_filename"]}
                    completed.append({**saved, "metadata": metadata})
                    total += file["bytes"]
                    self._save(job, completed_bytes=total)
                if self.stop.is_set():
                    self._save(
                        job,
                        state="cancelled",
                        error="Import cancelled. Partial managed files remain until you remove this import.",
                    )
                    return
                if len(completed) != len(job["review"]["files"]):
                    error("import_incomplete", "The managed import is incomplete.")
                template = None
                if job["review"]["template"]:
                    raw = job["review"]["template"].encode()
                    (directory / "chat.jinja").write_bytes(raw)
                    template = {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}
                weights = completed[0]
                if weights["metadata"]["format"] != "GGUF" and not weights["filename"].lower().endswith(".gguf"):
                    from .task_import_facts import profile as task_profile

                    profile = task_profile(job, weights)
                    self._cleanup_copied_uploads(job)
                    self._save(
                        job, profile=profile, state="ready", managed_path=str(directory / profile["files"][0]["name"])
                    )
                    data = {
                        "profile_id": profile["id"],
                        "state": "needs_setup",
                        "hash_verified": True,
                        "model_path": job["managed_path"],
                        "error": profile["approval_notice"],
                    }
                    self.owner.models[profile["id"]] = data
                    write_json(self.owner.root / ("model-" + profile["id"] + ".json"), data)
                    return
                if (
                    job["review"].get("task") != "text.embed"
                    and not weights["metadata"]["template_digest"]
                    and not template
                ):
                    error(
                        "import_template_required",
                        "This GGUF has no chat template. Preview it with explicit Jinja text.",
                    )
                projector = next((f for f in completed if f["role"] == "projector"), None)
                profile = make_profile(
                    job["id"],
                    job["name"],
                    weights,
                    weights["metadata"],
                    job["lineage"],
                    job["license"],
                    template=template,
                    projector=projector,
                    runtime=self.owner.snapshot["runtime"],
                    task=job["review"].get("task") or "chat",
                )
                self._save(job, profile=profile, state="setting_up", managed_path=str(directory / "weights.gguf"))
                self._cleanup_copied_uploads(job)
            if self.stop.is_set():
                self._save(job, state="cancelled")
                return
            if job.get("placement") is None:
                # Older clients may copy data, but cannot implicitly approve a
                # host runtime. Its next step is the same placement wizard.
                data = {
                    "profile_id": profile["id"],
                    "state": "needs_setup",
                    "hash_verified": True,
                    "model_path": job["managed_path"],
                    "error": "Choose and confirm where this model should run in Models → Set up.",
                }
                self.owner.models[profile["id"]] = data
                write_json(self.owner.root / ("model-" + profile["id"] + ".json"), data)
                self._save(job, state="ready")
                return
            self.owner.service.placements.choose(
                "llama.cpp",
                {
                    "placement": job["placement"],
                    "risk_tier": "A",
                    "confirmations": job["confirmations"],
                    "engine_version": "b12722",
                    "scope": "profile:" + profile["id"],
                },
            )
            self.owner.download(
                {
                    "profile_id": profile["id"],
                    "catalog_digest": self.owner.digest,
                    "consent": True,
                    "capacity_warning_ack": job["capacity_warning_ack"],
                }
            )
            while True:
                status = self.owner.model(profile["id"])
                if self.stop.is_set():
                    if self.owner.download_id == profile["id"]:
                        self.owner.pause()
                    self._save(job, state="cancelled", error="Import cancelled. Remove managed files explicitly.")
                    return
                if status["state"] == "ready":
                    self._save(job, state="ready")
                    return
                if status["state"] in {"failed", "paused"}:
                    error(
                        "import_setup_failed",
                        "The files were copied, but runtime setup did not finish: "
                        + str(status.get("error") or status["state"]),
                    )
                self.stop.wait(0.05)
        except (OSError, ValueError, KeyError, ModelError, PythonFailure) as exc:
            self._save(
                job,
                state="cancelled" if self.stop.is_set() else "failed",
                error=getattr(exc, "public_message", "The model import did not complete. Preview the source again."),
            )

    def cancel(self, entity):
        self.owner.service.local_python._mutation()
        job = self.get(entity)
        if job["state"] not in TERMINAL and entity == self.current:
            self._interrupt()
        return self.get(entity)

    def delete(self, entity, value):
        self.owner.service.local_python._mutation()
        if (
            type(value) is not dict
            or set(value) != {"operation_id", "delete_managed_files", "consent"}
            or value["delete_managed_files"] is not True
            or value["consent"] is not True
        ):
            error("consent_required", "Confirm removal of only this import’s managed files.", 403)
        operation_id(value["operation_id"])
        with self.owner.service.local_python.lock, self.owner.lock:
            saved = self.jobs.get(entity)
            if saved is None:
                error("missing_entity", "Model import not found.", 404)
            if saved["state"] == "deleted":
                return deepcopy(saved)
            if saved["state"] not in TERMINAL:
                error("model_busy", "Cancel or finish this import before removing it.", 409)
            profile_id = "import-" + entity
            service = self.owner.service
            if (
                any(r.loaded and r.loaded["profile_id"] == profile_id for r in self.owner._members())
                or any(
                    g["profile_id"] == profile_id and not g.get("request_end_confirmed")
                    for r in self.owner._members()
                    for g in r.generations.values()
                )
                or profile_id in self.owner.agent_models.values()
                or any(
                    profile_id in f.get("model_access", {}).get("profiles", [])
                    for f in service.local_python.list("solutions")
                    if f["state"] == "approved"
                )
                or any(
                    r["profile"] == profile_id
                    for r in list(getattr(getattr(service, "model_api", None), "requests", {}).values())
                )
            ):
                error(
                    "model_busy",
                    "Unload this model and finish/revoke its active or approved Function/Agent references first.",
                    409,
                )
            directory = self.managed(entity)
            lease = self.owner.cache / ("import-" + entity + ".lease")
            with lease.open("a") as handle, (self.owner.cache / "download.lock").open("a") as transfer:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(transfer, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    error("model_busy", "Another local service or transfer is using this import.", 409)
                deleted = 0
                if directory.exists():
                    known = {
                        "weights.onnx",
                        "weights.safetensors",
                        "weights.pt",
                        "weights.bin",
                        "weights.ckpt",
                        "weights.gguf",
                        "projector.gguf",
                        "chat.jinja",
                        "weights.gguf.part",
                        "weights.gguf.part.json",
                        "projector.gguf.part",
                        "projector.gguf.part.json",
                    }
                    known |= {
                        c["name"]
                        for c in saved.get("profile", {}).get("components", [])
                        if c.get("import_id") == entity
                    }
                    if any(p.name not in known or not stat.S_ISREG(p.lstat().st_mode) for p in directory.iterdir()):
                        error(
                            "import_cache_invalid", "Unexpected files in this import directory; no files were removed."
                        )
                    for path in directory.iterdir():
                        deleted += path.stat().st_size
                        path.unlink()
                    directory.rmdir()
                if saved.get("profile"):
                    saved["profile"]["deleted"] = True
                self.owner.selected = [p for p in self.owner.selected if p != profile_id]
                write_json(self.owner.root / "selection.json", self.owner.selected)
                self.owner.models[profile_id] = {"profile_id": profile_id, "state": "deleted", "hash_verified": False}
                write_json(self.owner.root / ("model-" + profile_id + ".json"), self.owner.models[profile_id])
                self._save(saved, state="deleted", deleted_bytes=deleted)
                return deepcopy(saved)

    def _interrupt(self):
        self.stop.set()
        channel = self.transfer
        response = channel.response if channel else None
        if response:
            try:
                response.socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def close(self):
        self._interrupt()
        if self.thread:
            self.thread.join(8)
        if self.thread and self.thread.is_alive():
            raise RuntimeError("Model import cleanup did not finish")
