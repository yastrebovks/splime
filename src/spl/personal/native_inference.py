"""Pinned native model preparation and inference with admission and monitoring.

The bundled CatalogProvider and HTTPS transport remain authoritative. This path
does not produce, consume, or pretend to have VM qualification receipts.
"""

from copy import deepcopy
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import re
import secrets
import socket
import tarfile
from threading import Event, RLock, Thread
import time


from .database import safe_directory
from .local_python.environment import write_json
from .local_python.service import PythonFailure, RESOURCE_NOTICE
from .local_python.supervisor import OwnedProcess
from .model_catalog import ModelError
from .metal_probe import metal_available, metal_status
from .native_artifacts import NativeArtifacts
from .cpu_runtime import official_cpu_runtime, extract_cpu_runtime
from .resource_defaults import performance_cores
from .validation import new_id


def sha256(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class NativeInference(NativeArtifacts):
    def __init__(self, service):
        self.service = service
        self.root = service.store.home / "python" / "models"
        self.root.mkdir(mode=0o700, exist_ok=True)
        from spl.hardware import cache_directory

        self.cache = cache_directory()
        os.close(safe_directory(self.cache))
        self.lock = RLock()
        self.cancel_download = Event()
        self.download_thread = None
        self.response = None
        self.server = None
        self.generations = {}
        self.generation_thread = None
        self.cancel_generation = Event()
        self.closing = False
        self.data = {
            "state": "not_downloaded",
            "profile_id": None,
            "downloaded_bytes": 0,
            "total_bytes": 0,
            "hash_verified": False,
            "resumed_from_bytes": 0,
            "trust_mode": "trusted_local",
            "notice": RESOURCE_NOTICE,
            "metal_available": metal_available(),
        }
        path = self.root / "model.json"
        if path.is_file():
            self.data.update(json.loads(path.read_text()))
            if self.data["state"] in {"downloading", "needs_setup"}:
                self.data["state"] = "paused"
        for path in self.root.glob("generation-*.json"):
            generation = json.loads(path.read_text())
            if generation["state"] not in {"succeeded", "failed", "cancelled", "unknown", "interrupted"}:
                directory = self.root / generation["id"]
                status = directory / "status.json"
                deadline = time.monotonic() + 4
                saved = {}
                while time.monotonic() < deadline:
                    saved = json.loads(status.read_text()) if status.is_file() else {}
                    if saved.get("exit_confirmed"):
                        break
                    time.sleep(0.05)
                generation.update(
                    state="interrupted" if saved.get("exit_confirmed") else "unknown",
                    exit_confirmed=bool(saved.get("exit_confirmed")),
                    error="Personal ended during generation.",
                )
                write_json(path, generation)
            self.generations[generation["id"]] = generation

    def catalog(self):
        result = []
        catalog = self.service.models.catalog.current()
        cpu = official_cpu_runtime()
        for entry in catalog["entries"]:
            package = entry["technical"] or entry.get("candidate") or {}
            weights = [f for f in package.get("files", []) if "weights" in f["roles"]]
            if not weights:
                continue
            file = weights[0]
            result.append(
                {
                    "id": entry["id"],
                    "catalog_digest": self._consent_digest(),
                    "title": entry["name"],
                    "bytes": file["bytes"],
                    "sha256": file["sha256"],
                    "source": file["sources"][0],
                    "license": entry["provenance"]["license_name"],
                    "license_url": entry["provenance"]["license_url"],
                    "languages": entry["languages"],
                    "runtime_source": cpu["sources"][0]
                    if cpu
                    else next(
                        (
                            f["archive_member"]["archive"]["sources"][0]
                            for f in package.get("files", [])
                            if "archive_member" in f
                        ),
                        None,
                    ),
                    "runtime_license": "MIT",
                    "runtime_platform": cpu["platform"]
                    if cpu
                    else {
                        k: v for k, v in package.get("runtime", {}).get("platform", {}).items() if k in {"os", "arch"}
                    },
                    "downloadable": entry["technical"] is not None
                    and entry["technical"]["resource_estimate"] is not None
                    and (
                        cpu is not None
                        or entry["technical"]["runtime"]["platform"]["os"] == platform.system()
                        and entry["technical"]["runtime"]["platform"]["arch"] == platform.machine()
                    ),
                    "runtime_download_bytes": cpu["bytes"]
                    if cpu
                    else max(
                        (
                            f.get("archive_member", {}).get("archive", {}).get("bytes", 0)
                            for f in package.get("files", [])
                        ),
                        default=0,
                    ),
                }
            )
        return result

    def _consent_digest(self):
        catalog = self.service.models.catalog.current()["digest"]
        cpu = official_cpu_runtime()
        if cpu is None:
            return catalog
        from .validation import digest

        return digest({"catalog_digest": catalog, "native_cpu_runtime": cpu})

    def _entry(self, profile):
        entry = next((e for e in self.service.models.catalog.current()["entries"] if e["id"] == profile), None)
        if entry is None or entry["technical"] is None or entry["technical"]["resource_estimate"] is None:
            raise PythonFailure(
                "model_unavailable", 422, "This model is not ready for native setup in the bundled catalog."
            )
        runtime = entry["technical"]["runtime"]["platform"]
        if official_cpu_runtime() is None and (
            runtime["os"] != platform.system() or runtime["arch"] != platform.machine()
        ):
            raise PythonFailure("runtime_unavailable", 422, "The catalog runtime does not support this computer.")
        return entry

    def _state(self, **changes):
        with self.lock:
            self.data.update(changes)
            from .telemetry_generation import preparation_marker, reconcile

            telemetry = getattr(self.service, "telemetry", None)
            dirty = (
                preparation_marker(self.data, "download")
                if telemetry and self.data.get("telemetry_operation_id")
                else False
            )
            write_json(self.root / "model.json", self.data)
            saved = deepcopy(self.data) if dirty else None
        if saved is not None:
            reconcile(saved, telemetry)

    def view(self):
        with self.lock:
            return deepcopy(self.data)

    def download(self, value):
        self.service.local_python._mutation()
        if set(value) != {"profile_id", "catalog_digest", "consent"} or value["consent"] is not True:
            raise PythonFailure(
                "consent_required", 403, "Review the model size, license, and sources before downloading."
            )
        if value["catalog_digest"] != self._consent_digest():
            raise PythonFailure(
                "catalog_changed", 409, "The catalog changed. Review the model size, license, and sources again."
            )
        entry = self._entry(value["profile_id"])
        with self.lock:
            if self.download_thread and self.download_thread.is_alive():
                if self.data["profile_id"] != entry["id"]:
                    raise PythonFailure("model_busy", 409, "Finish or pause the current download first.")
                return self.view()
            if self.generation_thread and self.generation_thread.is_alive() or self.reservation()["processes"]:
                raise PythonFailure("model_busy", 409, "Cancel the active generation before changing models.")
            file = next(f for f in entry["technical"]["files"] if "weights" in f["roles"])
            self.cancel_download.clear()
            self._state(
                state="downloading",
                telemetry_operation_id=new_id(),
                telemetry_markers_v1=[],
                profile_id=entry["id"],
                total_bytes=file["bytes"],
                hash_verified=False,
                error=None,
                consent={
                    "source": file["sources"][0],
                    "license": entry["provenance"]["license_name"],
                    "bytes": file["bytes"],
                    "at": time.time(),
                    "runtime": official_cpu_runtime(),
                },
            )
            self.download_thread = Thread(target=self._download, args=(entry,), daemon=True)
            self.download_thread.start()
            return self.view()

    def _download(self, entry):
        try:
            lock_path = self.cache / "download.lock"
            with lock_path.open("a") as lease:
                while True:
                    try:
                        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if self.cancel_download.wait(0.1):
                            self._state(state="paused")
                            return
                files = entry["technical"]["files"]
                weight = next(f for f in files if "weights" in f["roles"])
                limits = self.service.host.policy()["limits"]
                free = self.service.host.resources()["inventory"]["readings"]["disk_free"]["value"]
                required = weight["bytes"] + sum(f["bytes"] for f in files)
                if (
                    free is None
                    or free < required + limits["disk_reserve_bytes"]
                    or required > limits["model_storage_quota_bytes"]
                ):
                    raise ModelError("model_storage_limit")
                path = self._fetch(weight, weights=True)
                if path is None:
                    self._state(state="paused")
                    return
                self._state(state="needs_setup", model_path=str(path))
                cpu = official_cpu_runtime()
                if cpu:
                    packed = self._fetch(cpu)
                    if packed is None:
                        self._state(state="paused")
                        return
                    binary = extract_cpu_runtime(packed, self.cache / ("runtime-" + cpu["sha256"]))
                    self._state(
                        state="ready",
                        hash_verified=True,
                        runtime_path=str(binary),
                        runtime_archive_sha256=cpu["sha256"],
                        error=None,
                    )
                    return
                runtime_files = [f for f in files if "archive_member" in f]
                archives = {
                    f["archive_member"]["archive"]["sha256"]: f["archive_member"]["archive"] for f in runtime_files
                }
                runtime = self.cache / ("runtime-" + entry["technical"]["runtime"]["binary_sha256"])
                runtime.mkdir(mode=0o700, exist_ok=True)
                for archive in archives.values():
                    packed = self._fetch(archive)
                    if packed is None:
                        self._state(state="paused")
                        return
                    with tarfile.open(packed, "r:gz") as tar:
                        for file in runtime_files:
                            if file["archive_member"]["archive"]["sha256"] != archive["sha256"]:
                                continue
                            member = tar.getmember(file["archive_member"]["path"])
                            if not member.isfile() or member.size != file["bytes"]:
                                raise ModelError("runtime_archive_invalid")
                            data = tar.extractfile(member).read(file["bytes"] + 1)
                            if len(data) != file["bytes"] or hashlib.sha256(data).hexdigest() != file["sha256"]:
                                raise ModelError("runtime_hash_mismatch")
                            target = runtime / file["name"]
                            if (
                                target.is_file()
                                and target.stat().st_size == file["bytes"]
                                and sha256(target) == file["sha256"]
                            ):
                                continue
                            temporary = runtime / (file["name"] + "." + secrets.token_hex(8) + ".tmp")
                            temporary.write_bytes(data)
                            temporary.chmod(0o700 if "runtime_binary" in file["roles"] else 0o600)
                            temporary.replace(target)
                if self.cancel_download.is_set():
                    self._state(state="paused")
                    return
                self._state(state="ready", hash_verified=True, runtime_path=str(runtime / "llama-server"), error=None)
        except (OSError, ValueError, KeyError, tarfile.TarError, ModelError) as exc:
            self._state(
                state="paused" if self.cancel_download.is_set() else "failed",
                error=None
                if self.cancel_download.is_set()
                else "Model setup failed: "
                + getattr(exc, "code", "network_or_file_error")
                + ". Check your connection and choose Resume download.",
            )

    def pause(self):
        self.cancel_download.set()
        response = self.response
        if response is not None:
            try:
                response.socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        return self.view()

    def reservation(self):
        active = [
            g for g in self.generations.values() if g["state"] in {"loading", "generating", "cancelling", "unknown"}
        ]
        if not active:
            return {"memory_bytes": 0, "cpu_millicores": 0, "processes": 0}
        entry = self._entry(self.data["profile_id"])
        estimate = entry["technical"]["resource_estimate"]
        required = (
            sum(estimate[k] for k in ["resident_bytes", "loading_bytes", "scratch_bytes"])
            + estimate["kv_bytes_per_context_token"] * 1024
        )
        return {"memory_bytes": required, "cpu_millicores": max(g["threads"] for g in active) * 1000, "processes": 2}

    def generation(self, entity):
        with self.lock:
            if entity not in self.generations:
                raise PythonFailure("missing_entity", 404, "Generation not found.")
            return deepcopy(self.generations[entity])

    def _generation(self, entity, **changes):
        with self.lock:
            self.generations[entity].update(changes)
            from .telemetry_generation import marker, reconcile

            telemetry = getattr(self.service, "telemetry", None)
            marker_dirty = marker(self.generations[entity], telemetry)
            write_json(self.root / ("generation-" + entity + ".json"), self.generations[entity])
            saved = deepcopy(self.generations[entity]) if marker_dirty else None
        if saved is not None:
            reconcile(saved, telemetry)

    def generate(self, value):
        self.service.local_python._mutation()
        if (
            set(value) != {"prompt", "max_tokens"}
            or not isinstance(value["prompt"], str)
            or not 0 < len(value["prompt"].encode()) <= 8192
            or type(value["max_tokens"]) is not int
            or not 1 <= value["max_tokens"] <= 1024
        ):
            raise PythonFailure(
                "invalid_prompt", 422, "Enter a prompt up to 8 KB and a token limit between 1 and 1024."
            )
        with self.service.local_python.lock, self.lock:
            if self.data["state"] != "ready" or not self.data["hash_verified"]:
                raise PythonFailure("model_not_ready", 409, "Download and prepare the selected model first.")
            if self.generation_thread and self.generation_thread.is_alive() or self.reservation()["processes"]:
                raise PythonFailure("model_busy", 409, "Wait for confirmed completion of the current generation.")
            entity = new_id()
            limits = self.service.host.policy()["limits"]
            gpu = limits["gpu_use"] != "off" and metal_available()
            if limits["gpu_use"] == "on" and not gpu:
                detected = metal_status()
                reason = detected["reason"] if detected["state"] == "Unknown" else "Metal is unavailable."
                raise PythonFailure(
                    "gpu_unavailable", 422, "GPU use is On, but " + reason + " Choose Auto or Off in Resources."
                )
            generation = {
                "id": entity,
                "profile_id": self.data["profile_id"],
                "state": "loading",
                "text": "",
                "chunks": [],
                "error": None,
                "tokens_per_second": 0,
                "memory_bytes": 0,
                "exit_confirmed": False,
                "threads": limits["model_cpu_threads"] or performance_cores(),
                "metal": False,
                "metal_requested": gpu,
                "metal_available": self.data["metal_available"],
                "gpu_layers": limits["gpu_layers"] if gpu else 0,
                "created_at": time.time(),
                "trust_mode": "trusted_local",
                "notice": RESOURCE_NOTICE,
            }
            self.generations[entity] = generation
            from .personal_admission import check

            demand = self.reservation()
            try:
                check(self.service, demand, credit=demand)
            except PythonFailure:
                self.generations.pop(entity)
                raise
            self.cancel_generation.clear()
            self._state(latest_generation=entity)
            self._generation(entity)
            self.generation_thread = Thread(target=self._generate, args=(entity, value), daemon=True)
            self.generation_thread.start()
            return deepcopy(generation)

    def _generate(self, entity, value):
        connection = None
        server = None
        model_lease = None
        desired = "failed"
        final_seen = False
        try:
            model_lease = (self.cache / (Path(self.data["model_path"]).stem + ".lease")).open("a")
            fcntl.flock(model_lease, fcntl.LOCK_SH)
            self.model_lease = model_lease
            with socket.socket() as port_socket:
                port_socket.bind(("127.0.0.1", 0))
                port = port_socket.getsockname()[1]
            key = secrets.token_urlsafe(32)
            generation = self.generation(entity)
            layers = generation["gpu_layers"]
            command = [
                self.data["runtime_path"],
                "--model",
                self.data["model_path"],
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--threads",
                str(generation["threads"]),
                "--threads-batch",
                str(generation["threads"]),
                "--ctx-size",
                "1024",
                "--batch-size",
                "32",
                "--parallel",
                "1",
                "--n-gpu-layers",
                "all" if layers < 0 else str(layers),
                "--verbosity",
                "4",
                "--log-colors",
                "off",
                "--api-key",
                key,
            ]
            server = OwnedProcess(self.root / entity, command, timeout=120)
            self.server = server
            headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json", "Connection": "close"}
            deadline = time.monotonic() + 45
            while True:
                if self.cancel_generation.is_set():
                    desired = "cancelled"
                    return
                if server.process.poll() is not None:
                    raise ModelError("model_process_exited")
                if time.monotonic() >= deadline:
                    raise ModelError("model_start_timeout")
                probe = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
                try:
                    probe.request("GET", "/health", headers=headers)
                    response = probe.getresponse()
                    healthy = response.status == 200
                    response.read(4096)
                except (OSError, http.client.HTTPException):
                    healthy = False
                finally:
                    probe.close()
                if healthy:
                    break
                self.cancel_generation.wait(0.05)
            self._generation(entity, state="generating")
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
            self.connection = connection
            prompt = (
                "<|im_start|>system\nYou are a helpful assistant.<|im_end|>\n<|im_start|>user\n"
                + value["prompt"]
                + "<|im_end|>\n<|im_start|>assistant\n"
            )
            connection.request(
                "POST",
                "/completion",
                body=json.dumps({"prompt": prompt, "n_predict": value["max_tokens"], "temperature": 0, "stream": True}),
                headers=headers,
            )
            response = connection.getresponse()
            if response.status != 200 or not response.getheader("Content-Type", "").startswith("text/event-stream"):
                raise ModelError("inference_protocol_error")
            chunks = []
            timings = {}
            while True:
                if self.cancel_generation.is_set():
                    desired = "cancelled"
                    break
                line = response.readline(16385)
                if not line or len(line) > 16384:
                    raise ModelError("inference_end_unproven")
                if line in {b"\n", b"\r\n"} or line.startswith(b":"):
                    continue
                if not line.startswith(b"data: "):
                    raise ModelError("inference_protocol_error")
                part = json.loads(line[6:])
                if not isinstance(part.get("content"), str) or type(part.get("stop")) is not bool:
                    raise ModelError("inference_protocol_error")
                if part["content"]:
                    chunks.append(part["content"])
                text = "".join(chunks)
                if len(text.encode()) > 65536:
                    raise ModelError("inference_output_limit")
                status = server.status()
                self._generation(entity, text=text, chunks=chunks, memory_bytes=status.get("memory_bytes", 0))
                if part["stop"]:
                    final_seen = True
                    timings = part.get("timings", {})
                    desired = "succeeded"
                    break
            rate = timings.get("predicted_per_second", 0)
            self._generation(entity, tokens_per_second=rate)
        except (OSError, ValueError, KeyError, http.client.HTTPException, ModelError) as exc:
            desired = "cancelled" if self.cancel_generation.is_set() else "failed"
            self._generation(
                entity,
                error=None
                if desired == "cancelled"
                else "Generation failed: "
                + getattr(exc, "code", "transport_error")
                + ". No successful completion was confirmed.",
            )
        finally:
            if connection:
                connection.close()
            ended = server.close() if server else True
            peak = server.status().get("memory_bytes", 0) if server else 0
            if not ended or desired == "succeeded" and not final_seen:
                desired = "unknown"
            from .local_ai import observed_gpu
            from .gpu import confirmed_observation, validate_gpu_offload

            requested = self.generation(entity).get("gpu_layers", 0)
            gpu = {"backend": "Metal"} if platform.system() == "Darwin" and requested else None
            observation = (
                confirmed_observation(observed_gpu(server.directory, requested), gpu, server, requested)
                if server
                else {"metal": False, "offloaded_layers": 0, "backend": "CPU", "gpu_verified": False}
            )
            try:
                validate_gpu_offload(observation, requested)
            except ModelError:
                if desired == "succeeded":
                    desired = "failed"
                    self._generation(
                        entity, error="GPU offload was refused. Select GPU Off to explicitly retry on CPU."
                    )
            self._generation(
                entity,
                state=desired,
                exit_confirmed=ended,
                memory_bytes=max(self.generation(entity)["memory_bytes"], peak),
                **observation,
            )
            if ended and model_lease:
                model_lease.close()
                self.model_lease = None
            self.server = None

    def cancel(self, entity):
        current = self.generation(entity)
        if current["state"] in {"loading", "generating", "cancelling"}:
            self.cancel_generation.set()
            self._generation(entity, state="cancelling")
            server = self.server
            if server:
                (server.directory / "cancel").touch()
        return self.generation(entity)

    def close(self):
        self.closing = True
        self.pause()
        self.cancel_generation.set()
        if self.server:
            (self.server.directory / "cancel").touch()
        for thread in [self.download_thread, self.generation_thread]:
            if thread:
                thread.join(timeout=5)
                if thread.is_alive():
                    raise RuntimeError("Native model shutdown is not confirmed")
