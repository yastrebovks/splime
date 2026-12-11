"""Owner-consented official llama+cudart pairs; no compilation or system writes."""

from copy import deepcopy
import fcntl
import json
import os
import socket
import shutil
import tempfile
import time
import tarfile
from pathlib import Path
from threading import Event, Thread
from spl.hardware import hardware
from .database import safe_directory
from .gpu_runtime import cuda_offer, cuda_spec, runtime_choice
from .native_artifacts import NativeArtifacts, sha256
from .cpu_runtime import extract_cpu_runtime
from .local_python.environment import write_json
from .local_python.service import PythonFailure
from .model_catalog import ModelError


def stamp(path):
    s = Path(path).stat()
    return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns]


def install_pair(runtime, archives, cache, *, cancelled=lambda: False, reserve_bytes=0):
    """Publish only a complete, individually verified pair; never execute here."""
    if len(archives) != 2 or len(runtime["artifacts"]) != 2:
        raise ModelError("cuda_pair_incomplete")
    for file, path in zip(runtime["artifacts"], archives):
        if cancelled():
            raise ModelError("runtime_setup_cancelled")
        if Path(path).stat().st_size != file["bytes"] or sha256(path) != file["sha256"]:
            raise ModelError("download_hash_mismatch")
    cache = Path(cache)
    destination = cache / ("runtime-" + runtime["sha256"])
    major = runtime["cuda_version"].split(".")[0]
    libraries = {"libcudart.so." + major, "libcublas.so." + major, "libcublasLt.so." + major}
    with tempfile.TemporaryDirectory(prefix="cuda-stage-", dir=cache) as temp:
        stage = Path(temp) / "runtime"
        extract_cpu_runtime(
            archives[0],
            stage,
            max_file_bytes=1 << 30,
            max_total_bytes=3 << 30,
            reserve_bytes=reserve_bytes,
            cancelled=cancelled,
        )
        if any((stage / n).exists() for n in libraries):
            raise ModelError("cuda_pair_collision")
        extract_cpu_runtime(
            archives[1],
            stage,
            max_file_bytes=1 << 30,
            max_total_bytes=3 << 30,
            reserve_bytes=reserve_bytes,
            require_server=False,
            allowed_names=libraries,
            cancelled=cancelled,
        )
        if not all((stage / n).is_file() and not (stage / n).is_symlink() for n in libraries):
            raise ModelError("cuda_pair_incomplete")
        if cancelled():
            raise ModelError("runtime_setup_cancelled")
        files = {p.name: stamp(p) for p in stage.iterdir() if p.is_file()}
        receipt = {
            "runtime_sha256": runtime["sha256"],
            "artifacts": runtime["artifacts"],
            "archive_stamps": [stamp(p) for p in archives],
            "binary_sha256": sha256(stage / "llama-server"),
            "binary_stamp": stamp(stage / "llama-server"),
            "files": files,
            "file_hashes": {n: sha256(stage / n) for n in files},
        }
        write_json(stage / "ready.json", receipt)
        if destination.exists():
            prior = destination / "ready.json"
            value = json.loads(prior.read_text()) if prior.is_file() else {}
            if (
                destination.is_symlink()
                or value.get("invalid")
                or value.get("runtime_sha256") != runtime["sha256"]
                or value.get("artifacts") != runtime["artifacts"]
                or value.get("files") != {n: stamp(destination / n) for n in files}
            ):
                raise ModelError("cuda_cache_conflict")
            value["archive_stamps"] = receipt["archive_stamps"]
            write_json(prior, value)
            return destination / "llama-server"
        os.rename(stage, destination)
    return destination / "llama-server"


class OfficialCuda(NativeArtifacts):
    def __init__(self, owner):
        self.owner = owner
        self.root = owner.root / "official-cuda"
        os.close(safe_directory(self.root))
        self.cache = owner.cache
        self.thread = None
        self.cancel_download = Event()
        self.response = None
        self.closing = False
        path = self.root / "state.json"
        self.state = (
            json.loads(path.read_text()) if path.is_file() else {"state": "not_installed", "end_confirmed": True}
        )
        if not self.state.get("end_confirmed"):
            self._state(
                state="interrupted",
                end_confirmed=True,
                error="Installation interrupted. Review the current pair and explicitly try again.",
            )
        p = self.root / "backend.json"
        self.selection = json.loads(p.read_text()) if p.is_file() else {"backend": "auto", "failures": []}

    def _state(self, **changes):
        with self.owner.lock:
            self.state.update(changes)
            write_json(self.root / "state.json", self.state)

    def _host(self):
        return hardware()

    def transfer_progress(self, count, total):
        self._state(downloaded_bytes=count, artifact_bytes=total)

    def _device(self):
        return self.owner.service.host.policy()["limits"].get("gpu_device", -1)

    def rejected(self, host):
        from .gpu import selected_gpu

        g = selected_gpu(host, self._device()) or {}
        return [
            f["runtime_sha256"]
            for f in self.selection["failures"]
            if f["driver"] == g.get("driver") and f["gpu_id"] == g.get("id")
        ]

    def installed(self, host, *, verify=False):
        offer = cuda_offer(host, self._device())
        arch = {"arm64": "aarch64"}.get(host.get("arch"), host.get("arch"))
        for variant in offer["variants"]:
            if not variant["eligible"]:
                continue
            runtime = cuda_spec(variant["cuda_version"], arch)
            installed = self._installed_pair(runtime, verify=verify)
            if installed:
                return installed
        return None

    def _installed_pair(self, runtime, *, verify=False):
        folder = self.cache / ("runtime-" + runtime["sha256"])
        receipt = folder / "ready.json"
        try:
            value = json.loads(receipt.read_text())
            archives = [self._artifact(f) for f in runtime["artifacts"]]
            if (
                folder.is_symlink()
                or value.get("invalid")
                or value["runtime_sha256"] != runtime["sha256"]
                or value["artifacts"] != runtime["artifacts"]
            ):
                return None
            if value["archive_stamps"] != [stamp(p) for p in archives] or value["binary_stamp"] != stamp(
                folder / "llama-server"
            ):
                return None
            if value["files"] != {n: stamp(folder / n) for n in value["files"]} or not all(
                not (folder / n).is_symlink()
                for n in value["files"]
                if n
                in {
                    "llama-server",
                    "libcudart.so." + runtime["cuda_version"].split(".")[0],
                    "libcublas.so." + runtime["cuda_version"].split(".")[0],
                    "libcublasLt.so." + runtime["cuda_version"].split(".")[0],
                }
            ):
                return None
            if verify and value["file_hashes"] != {n: sha256(folder / n) for n in value["files"]}:
                value["invalid"] = "Installed runtime content changed; it must not execute."
                write_json(receipt, value)
                return None
        except (OSError, ValueError, KeyError):
            return None
        return {**runtime, "binary": str(folder / "llama-server")}

    def view(self, host=None):
        host = host or self._host()
        offer = cuda_offer(host, self._device())
        installed = self.installed(host)
        return {
            **deepcopy(self.state),
            "offer": offer,
            "installed": installed is not None,
            "installed_version": installed.get("cuda_version") if installed else None,
            "offer_installed": bool(
                installed and offer["runtime"] and installed["sha256"] == offer["runtime"]["sha256"]
            ),
            "preference": self.selection["backend"],
            "fallbacks": deepcopy(self.selection["failures"]),
        }

    def reservation(self):
        return (
            {"memory_bytes": 128 << 20, "cpu_millicores": 1000, "processes": 0}
            if not self.state.get("end_confirmed")
            else {"memory_bytes": 0, "cpu_millicores": 0, "processes": 0}
        )

    def start(self, value):
        if self.closing:
            raise PythonFailure("cuda_install_closing", 409, "CUDA installation is closing.")
        self.owner.service.local_python._mutation()
        if type(value) is not dict or set(value) != {"consent", "runtime_digest"} or value["consent"] is not True:
            raise PythonFailure(
                "consent_required",
                403,
                "Review the two archives and exact total bytes, then explicitly consent to Download CUDA runtime.",
            )
        runtime = cuda_offer(self._host(), self._device())["runtime"]
        if not runtime:
            raise PythonFailure("cuda_runtime_unavailable", 422, cuda_offer(self._host(), self._device())["reason"])
        if value["runtime_digest"] != runtime["sha256"]:
            raise PythonFailure(
                "cuda_runtime_changed",
                409,
                "Hardware or CUDA variant changed. Review both archives again before consenting.",
            )
        with self.owner.service.local_python.lock, self.owner.lock:
            if self.thread and self.thread.is_alive() or not self.state.get("end_confirmed"):
                raise PythonFailure("download_busy", 409, "Finish or cancel the CUDA runtime installation first.")
            if (
                self.owner.download_thread
                and self.owner.download_thread.is_alive()
                or not self.owner.cuda_build.state.get("end_confirmed")
            ):
                raise PythonFailure("download_busy", 409, "Finish or cancel model setup or CUDA compilation first.")
            limits = self.owner.service.host.policy()["limits"]
            required = runtime["bytes"] * 4
            if (
                self.owner.storage_bytes() + required > limits["model_storage_quota_bytes"]
                or shutil.disk_usage(self.cache).free < required + limits["disk_reserve_bytes"]
            ):
                raise PythonFailure(
                    "model_storage_limit",
                    409,
                    "The CUDA pair and unpacked libraries exceed the model storage quota or disk reserve. Review Resources.",
                )
            from .personal_admission import check

            check(self.owner.service, {"memory_bytes": 128 << 20, "cpu_millicores": 1000, "processes": 0})
            self.cancel_download.clear()
            self._verified_artifacts = {}
            self._state(
                state="downloading",
                end_confirmed=False,
                error=None,
                runtime=runtime,
                consent={"runtime_digest": runtime["sha256"], "bytes": runtime["bytes"], "at": time.time()},
            )
            self.thread = Thread(
                target=self._run,
                args=(runtime, limits["disk_reserve_bytes"]),
                daemon=True,
                name="official-cuda-install",
            )
            self.thread.start()
            return self.view()

    def _run(self, runtime, reserve):
        try:
            with (self.cache / "download.lock").open("a") as lease:
                while True:
                    try:
                        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if self.cancel_download.wait(0.1):
                            raise ModelError("runtime_setup_cancelled")
                archives = []
                completed = 0
                for file in runtime["artifacts"]:
                    self._state(
                        artifact=file["name"],
                        artifact_bytes=file["bytes"],
                        downloaded_bytes=0,
                        completed_bytes=completed,
                    )
                    path = self._fetch(file)
                    if path is None:
                        raise ModelError("runtime_setup_cancelled")
                    archives.append(path)
                    completed += file["bytes"]
                self._state(state="setting_up")
                binary = install_pair(
                    runtime, archives, self.cache, cancelled=self.cancel_download.is_set, reserve_bytes=reserve
                )
                self._state(state="ready", end_confirmed=True, binary=str(binary))
        except (OSError, ValueError, KeyError, ModelError, tarfile.TarError) as exc:
            self._state(
                state="cancelled" if self.cancel_download.is_set() else "failed", end_confirmed=True, error=str(exc)
            )
        finally:
            if not self.closing:
                self.owner.refresh_backend()

    def _cancel_transfer(self):
        self.cancel_download.set()
        response = self.response
        if response:
            try:
                response.socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def cancel(self):
        self._cancel_transfer()
        return self.view()

    def select(self, value):
        self.owner.service.local_python._mutation()
        if (
            type(value) is not dict
            or set(value) != {"backend"}
            or value["backend"] not in {"auto", "CUDA", "Vulkan", "user-CUDA", "CPU"}
        ):
            raise PythonFailure("invalid_schema", 422, "Choose auto, CUDA, Vulkan, user-CUDA or CPU.")
        host = self._host()
        built = self.owner.cuda_build.runtime(host)
        candidate, reason = runtime_choice(
            host,
            self._device(),
            installed_cuda=self.installed(host, verify=True) if value["backend"] != "CPU" else None,
            built_cuda=built,
            preference=value["backend"],
        )
        if candidate is None:
            raise PythonFailure(
                "gpu_backend_unavailable",
                409,
                reason + " This backend is not installed or its software is unavailable.",
            )
        with self.owner.lock:
            self.selection = {"backend": value["backend"], "failures": []}
            write_json(self.root / "backend.json", self.selection)
            self.owner.refresh_backend()
        return self.owner.hardware_view()

    def failed(self, runtime, reason, host):
        from .gpu import selected_gpu

        g = selected_gpu(host, self._device()) or {}
        with self.owner.lock:
            self.selection["backend"] = "auto"
            self.selection["failures"].append(
                {
                    "runtime_sha256": runtime["sha256"],
                    "backend": runtime["backend"],
                    "reason": reason,
                    "driver": g.get("driver"),
                    "gpu_id": g.get("id"),
                    "at": time.time(),
                }
            )
            self.selection["failures"] = self.selection["failures"][-16:]
            write_json(self.root / "backend.json", self.selection)

    def close(self):
        self.closing = True
        self._cancel_transfer()
        if self.thread:
            self.thread.join(15)
        if self.thread and self.thread.is_alive():
            raise PythonFailure(
                "cuda_install_end_unproven",
                409,
                "CUDA transfer has not confirmed END; controls and reservations are retained.",
            )
