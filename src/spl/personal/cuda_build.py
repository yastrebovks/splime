"""Explicit CUDA source build, subordinate to Personal's existing model owner."""

from copy import deepcopy
import hashlib
import json
import os
import http.client
from pathlib import Path
from threading import Event, Thread
import time
import sys
from spl.hardware import hardware
from .gpu import selected_gpu
from .gpu_runtime import check_cuda_build, SOURCE_COMMIT, SOURCE_TREE, SOURCE_URL
from .local_python.environment import write_json
from .local_python.supervisor import OwnedProcess
from .model_pool import RecoveredProcess
from .local_python.service import PythonFailure
from .validation import new_id, digest
from .model_catalog import ModelError


class CudaBuild:
    def __init__(self, owner):
        self.owner = owner
        self.root = owner.root / "cuda-builds"
        self.root.mkdir(exist_ok=True, mode=0o700)
        self.thread = None
        self.process = None
        self.stop = Event()
        self.state = {"state": "not_built", "end_confirmed": True}
        self.demand = {}
        path = self.root / "job.json"
        if path.is_file():
            self.state = json.loads(path.read_text())
            if not self.state.get("end_confirmed"):
                self.state.update(state="interrupted", error="Build interrupted. No build or load is replayed.")
                self.process = (
                    RecoveredProcess(self.state["process_directory"], self.state["process_identity"])
                    if self.state.get("process_identity")
                    else None
                )
                if self.process and self.process.ended():
                    self.state["end_confirmed"] = True
                self.demand = self.state.get("demand", {}) if not self.state["end_confirmed"] else {}

    def save(self, **kw):
        with self.owner.lock:
            self.state.update(kw)
            write_json(self.root / "job.json", self.state)
            return self.view()

    def view(self):
        value = deepcopy(self.state)
        if value.get("directory") and value.get("state") not in {"checking", "ready"}:
            path = Path(value["directory"]) / "progress.json"
            if path.is_file():
                value["progress"] = json.loads(path.read_text())
        return value

    def reservation(self):
        return {
            **{"memory_bytes": 0, "cpu_millicores": 0, "processes": 0},
            **(self.demand if not self.state.get("end_confirmed") else {}),
        }

    def runtime(self, host):
        path = self.root / "ready.json"
        if not path.is_file():
            return None
        saved = json.loads(path.read_text())
        proof = saved.get("proof", {})
        if not proof.get("gpu_verified") or proof.get("backend") != "CUDA" or not proof.get("offloaded_layers"):
            return None
        gpu = selected_gpu(host, self.owner.service.host.policy()["limits"].get("gpu_device", -1))
        if (
            not gpu
            or gpu["vendor"] != "NVIDIA"
            or not gpu.get("driver", {}).get("loaded")
            or not gpu.get("cuda", {}).get("driver_max_version")
            or saved["driver"] != gpu.get("driver")
            or saved["gpu_id"] != gpu["id"]
        ):
            return None
        if not Path(saved["binary"]).is_file():
            return None
        return saved["runtime"]

    def start(self, value):
        if type(value) is not dict or set(value) != {"consent", "profile_id"} or value["consent"] is not True:
            raise PythonFailure(
                "consent_required",
                403,
                "Review the pinned source and build requirements, then explicitly confirm Build CUDA runtime.",
            )
        root = self.owner
        host = hardware()
        try:
            identity = check_cuda_build(host, self.root)
        except ModelError as error:
            raise PythonFailure("cuda_build_prerequisites", 422, str(error)) from error
        profile = root.profile(value["profile_id"])
        chosen = selected_gpu(host, root.service.host.policy()["limits"].get("gpu_device", -1))
        if not chosen or chosen["vendor"] != "NVIDIA":
            raise PythonFailure("cuda_device_required", 422, "Select the NVIDIA GPU in Resources before building CUDA.")
        if profile["kind"] != "chat":
            raise PythonFailure("cuda_probe_model", 422, "Choose a cached chat model for the CUDA load check.")
        if root.model(profile["id"])["state"] != "ready":
            raise PythonFailure(
                "model_not_ready",
                409,
                "Verify a small cached chat model before building; the build never downloads a model.",
            )
        with root.service.local_python.lock, root.lock:
            if getattr(root, "official_cuda", None) and not root.official_cuda.state.get("end_confirmed"):
                raise PythonFailure(
                    "download_busy", 409, "Finish or cancel the official CUDA runtime installation first."
                )
            if self.thread and self.thread.is_alive() or not self.state.get("end_confirmed"):
                raise PythonFailure("build_busy", 409, "Cancel or finish the existing CUDA build first.")
            if root.reservation()["processes"] or root.pins:
                raise PythonFailure("model_busy", 409, "Unload models and finish Agents before building CUDA.")
            limits = root.service.host.policy()["limits"]
            threads = max(1, min(4, limits["cpu_millicores"] // 1000 - 1))
            demand = {
                "memory_bytes": 4 << 30,
                "cpu_millicores": threads * 1000,
                "processes": 6 + 4 * threads,
                "disk_bytes": 8 << 30,
            }
            if root.storage_bytes() + (8 << 30) > limits["model_storage_quota_bytes"]:
                raise PythonFailure(
                    "model_storage_limit",
                    409,
                    "CUDA build staging requires up to 8 GiB above current model storage. Review the quota and disk reserve in Resources.",
                )
            from .personal_admission import check

            try:
                check(root.service, demand)
            except PythonFailure as error:
                if error.code != "resource_wait":
                    raise
                raise PythonFailure(
                    "cuda_build_resources",
                    409,
                    "Not enough resources to start the CUDA build. Review Resources and disk space, then explicitly try again; no build was queued.",
                ) from error
            directory = self.root / new_id()
            directory.mkdir(mode=0o700)
            write_json(
                directory / "build.json",
                {
                    "directory": str(directory),
                    "threads": threads,
                    "cache": str(root.cache),
                    "hardware": {
                        "arch": host["arch"],
                        "gpu": {
                            k: chosen.get(k) for k in ("vendor", "device_id", "compute_capability", "pci_bus", "driver")
                        },
                    },
                },
            )
            self.stop.clear()
            self.demand = demand
            self.save(
                state="building",
                end_confirmed=False,
                directory=str(directory),
                profile_id=profile["id"],
                error=None,
                demand=demand,
                source=identity,
                process_identity=None,
            )
            self.thread = Thread(
                target=self._run, args=(directory, profile["id"], host), daemon=True, name="cuda-build"
            )
            self.thread.start()
            return self.view()

    def _run(self, directory, profile, host):
        root = self.owner
        ended = True
        ai = None
        prior = None
        try:
            with root.lock:
                if self.stop.is_set():
                    self.save(state="cancelled")
                    return
                self.process = OwnedProcess(
                    directory / "process",
                    [sys.executable, "-I", "-m", "spl.personal.cuda_build_worker", str(directory / "build.json")],
                    timeout=1800,
                )
                self.save(process_directory=str(self.process.directory), process_identity=self.process.identity)
            while self.process.process.poll() is None and not self.stop.wait(0.1):
                pass
            ended = self.process.close()
            if not ended:
                raise PythonFailure(
                    "build_end_unproven", 409, "CUDA build process END is unproven; its reservation is retained."
                )
            if self.stop.is_set():
                self.save(state="cancelled")
                return
            if not (directory / "result.json").is_file():
                phase = self.view().get("progress", {}).get("phase", "source build")
                raise PythonFailure(
                    "cuda_build_failed",
                    422,
                    "CUDA build failed during "
                    + phase
                    + ". Review the bounded build logs in "
                    + str(self.process.directory)
                    + ". No runtime was installed.",
                )
            result = json.loads((directory / "result.json").read_text())
            gpu = selected_gpu(host, root.service.host.policy()["limits"].get("gpu_device", -1))
            runtime = {
                "os": "Linux",
                "arch": host["arch"],
                "release": "b12722",
                "license": "MIT",
                "backend": "CUDA",
                "bytes": 0,
                "sha256": result["runtime_fingerprint"],
                "sources": [SOURCE_URL],
                "built": True,
                "binary": result["binary"],
                "source_commit": SOURCE_COMMIT,
                "source_tree_sha1": SOURCE_TREE,
            }
            self.save(state="checking", progress={"phase": "Loading probe model on CUDA"})
            # Release build demand only after its owned tree has confirmed END;
            # the normal model owner acquires the probe reservation next.
            self.demand = {}
            ai = root.runtime_for(profile)
            prior = deepcopy(root.models[profile])
            old = deepcopy(ai.snapshot["runtime"])
            old_root = deepcopy(root.snapshot["runtime"])
            with root.service.local_python.lock, root.lock:
                root.models[profile].update(runtime_path=result["binary"], runtime_sha256=runtime["sha256"])
                ai.snapshot["runtime"] = runtime
                root.snapshot["runtime"] = runtime
            try:
                ai.load({"profile_id": profile}, aborted=self.stop.is_set, queue_seconds=60)
                proof = deepcopy(ai.loaded)
                if not proof.get("gpu_verified") or proof.get("backend") != "CUDA":
                    raise PythonFailure(
                        "cuda_probe_unverified", 422, "CUDA runtime did not positively prove GPU layers and VRAM usage."
                    )
            finally:
                with root.service.local_python.lock, root.lock:
                    ended = ai._unload()["exit_confirmed"]
                    ai.snapshot["runtime"] = old
                    root.snapshot["runtime"] = old_root
                    root.models[profile] = prior
            if not ended:
                raise PythonFailure(
                    "build_end_unproven", 409, "CUDA probe END is unproven; its model reservation is retained."
                )
            write_json(
                self.root / "ready.json",
                {
                    "gpu_id": gpu["id"],
                    "driver": gpu["driver"],
                    "binary": result["binary"],
                    "runtime": runtime,
                    "proof": proof,
                    "build": result,
                },
            )
            self.save(
                state="ready",
                runtime=runtime,
                progress={"phase": "GPU load verified"},
                proof={k: proof.get(k) for k in ("backend", "offloaded_layers", "gpu_memory", "gpu_verified")},
            )
            root.rescan_hardware()
        except (OSError, ValueError, KeyError, PythonFailure, ModelError, http.client.HTTPException) as exc:
            self.save(state="failed", error=getattr(exc, "public_message", str(exc)))
        finally:
            if self.stop.is_set() and ended:
                self.save(state="cancelled", error=None)
            if not ended:
                self.save(state="unknown", error="Owned build or probe END is unproven; resources remain reserved.")
            self.save(end_confirmed=ended)
            if ended:
                self.demand = {}
            if ended and self.state["state"] == "ready" and getattr(root, "official_cuda", None):
                root.official_cuda.select({"backend": "user-CUDA"})

    def cancel(self):
        self.stop.set()
        return self.save(state="cancelling" if not self.state.get("end_confirmed") else self.state["state"])

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join(8)
        if self.thread and self.thread.is_alive():
            raise RuntimeError("CUDA build cleanup did not finish")
        if self.process and not self.state.get("end_confirmed"):
            ended = self.process.close()
            self.save(end_confirmed=ended, state="cancelled" if ended else "unknown")
            if not ended:
                raise RuntimeError("CUDA build END is unproven")
