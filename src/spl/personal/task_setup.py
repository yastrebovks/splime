"""Explicit, cancellable task-engine setup under the existing model owner."""

from copy import deepcopy
from importlib.resources import files
from pathlib import Path
from threading import Event, Thread, RLock, Timer
import fcntl
import hashlib
import io
import json
import os
import platform
import shutil
import sys
import tarfile
import zipfile
import stat
import time
from .native_artifacts import NativeArtifacts
from .local_python.environment import write_json
from .local_python.supervisor import OwnedProcess
from .local_python.service import PythonFailure
from .model_catalog import ModelError
from .validation import new_id
from .database import safe_directory
from .runtime_placements import host_environment
from .model_transport import HTTPTransport, PRODUCTION_HOSTS


class TaskArtifactTransport(HTTPTransport):
    # Additional publishers of the bundled, SHA-pinned task lock. All inherited
    # HTTPS, public-address, redirect, response and transfer bounds still apply.
    allowed_hosts = PRODUCTION_HOSTS | {
        "files.pythonhosted.org",
        "alphacephei.com",
        "deb.debian.org",
        "codeload.github.com",
    }


def unpack(packed, target):
    """Only regular files and bounded internal aliases from a verified archive."""
    if zipfile.is_zipfile(packed):
        return unpack_zip(packed, target)
    target = Path(target)
    os.close(safe_directory(target))
    total = 0
    aliases = []
    with tarfile.open(packed, "r:*") as archive:
        members = archive.getmembers()
        if len(members) > 10000:
            raise ModelError("runtime_archive_invalid")
        for member in members:
            parts = Path(member.name).parts[1:]
            if not parts or member.isdir():
                continue
            if member.name.startswith("/") or any(p in {".", "..", ".git"} for p in parts):
                raise ModelError("runtime_archive_invalid")
            if member.issym():
                aliases.append((parts, member.linkname))
                continue
            if not member.isfile() or member.size > 200 << 20:
                raise ModelError("runtime_archive_invalid")
            total += member.size
            if total > 512 << 20:
                raise ModelError("runtime_archive_invalid")
            dest = target / Path(*parts)
            os.close(safe_directory(dest.parent))
            if dest.is_symlink():
                raise ModelError("runtime_archive_invalid")
            with archive.extractfile(member) as source, dest.open("wb") as out:
                shutil.copyfileobj(source, out, 1 << 20)
            dest.chmod(0o700 if member.mode & 0o111 else 0o600)
        for _ in range(len(aliases) + 1):
            remaining = []
            for parts, name in aliases:
                dest = target / Path(*parts)
                source = (dest.parent / name).resolve()
                if not source.is_relative_to(target.resolve()):
                    raise ModelError("runtime_archive_invalid")
                if not source.is_file():
                    remaining.append((parts, name))
                    continue
                if not dest.exists():
                    shutil.copyfile(source, dest)
            if not remaining:
                break
            if remaining == aliases:
                raise ModelError("runtime_archive_invalid")
            aliases = remaining
    return target


def unpack_zip(packed, target):
    """The official image runtime is a flat ZIP, with no executable aliases."""
    target = Path(target)
    os.close(safe_directory(target))
    total = 0
    seen = set()
    with zipfile.ZipFile(packed) as archive:
        entries = archive.infolist()
        if len(entries) > 1000:
            raise ModelError("runtime_archive_invalid")
        for entry in entries:
            name = entry.filename
            parts = Path(name).parts
            mode = entry.external_attr >> 16
            if (
                not parts
                or name.startswith("/")
                or "\\" in name
                or ":" in name
                or any(p in {".", "..", ".git"} for p in parts)
                or name in seen
            ):
                raise ModelError("runtime_archive_invalid")
            seen.add(name)
            if entry.is_dir():
                continue
            if stat.S_IFMT(mode) not in {0, stat.S_IFREG} or entry.flag_bits & 1 or entry.file_size > 200 << 20:
                raise ModelError("runtime_archive_invalid")
            total += entry.file_size
            if total > 512 << 20:
                raise ModelError("runtime_archive_invalid")
            dest = target / Path(*parts)
            os.close(safe_directory(dest.parent))
            if dest.is_symlink():
                raise ModelError("runtime_archive_invalid")
            with archive.open(entry) as src, dest.open("wb") as out:
                shutil.copyfileobj(src, out, 1 << 20)
            dest.chmod(0o700 if mode & 0o111 or dest.name == "sd-cli" else 0o600)
    return target


def unpack_libgomp(packed, target):
    """The signed, SHA-pinned Debian package is a data source, never installed."""
    raw = Path(packed).read_bytes()
    if not raw.startswith(b"!<arch>\n") or len(raw) > 1 << 20:
        raise ModelError("runtime_archive_invalid")
    offset = 8
    payload = None
    while offset + 60 <= len(raw):
        header = raw[offset : offset + 60]
        name = header[:16].decode("ascii").strip().rstrip("/")
        size = int(header[48:58])
        if size < 0 or offset + 60 + size > len(raw):
            raise ModelError("runtime_archive_invalid")
        if name.startswith("data.tar"):
            payload = raw[offset + 60 : offset + 60 + size]
        offset += 60 + size + (size % 2)
    if payload is None:
        raise ModelError("runtime_archive_invalid")
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:*") as archive:
        candidates = [m for m in archive if m.isfile() and Path(m.name).name.startswith("libgomp.so.")]
        if len(candidates) != 1 or candidates[0].size > 1 << 20:
            raise ModelError("runtime_archive_invalid")
        with archive.extractfile(candidates[0]) as src, (Path(target) / "libgomp.so.1").open("wb") as out:
            shutil.copyfileobj(src, out)
        (Path(target) / "libgomp.so.1").chmod(0o644)


class TaskSetup(NativeArtifacts):
    artifact_transport_factory = TaskArtifactTransport

    def __init__(self, service):
        self.service = service
        self.owner = service.local_ai
        self.cache = self.owner.cache
        self.root = self.owner.root / "task-setup"
        os.close(safe_directory(self.root))
        self.cancel_download = Event()
        self.force_requested = False
        self.response = None
        self.thread = None
        self.process = None
        self.current = None
        self.closing = False
        self.setup_lock = RLock()
        self.recheck_timer = None
        self.pins = json.loads(files("spl.personal").joinpath("task-engine-lock.json").read_text())
        path = self.root / "current.json"
        if path.is_file():
            self.current = json.loads(path.read_text())
            if not self.current.get("end_confirmed"):
                from .model_pool import RecoveredProcess

                ended = self.current.get("dispatched") is False
                if self.current.get("process_directory"):
                    self.process = RecoveredProcess(self.current["process_directory"], self.current["process_identity"])
                    ended = self.process.ended()
                if self.current.get("docker_journal"):
                    from .task_docker import cleanup
                    from spl.daemon.docker_source import DockerSourceError

                    try:
                        ended = cleanup(self.current["docker_journal"]) and (
                            ended or not self.current.get("process_directory")
                        )
                    except (OSError, ValueError, DockerSourceError):
                        ended = False
                self._state(
                    state="interrupted" if ended else "unknown",
                    end_confirmed=ended,
                    error="Personal restarted. Setup is not replayed; unconfirmed resources remain reserved.",
                )

    def _guard(self):
        if self.cancel_download.is_set() or self.closing:
            raise ModelError("task_cancelled")
        decision = next((p for p in self.service.placements.list() if p["id"] == self.current["placement_id"]), None)
        if decision is None or decision["revoked_at"] is not None:
            raise PythonFailure("placement_consent_required", 403, "The runtime placement consent was revoked.")

    def _record_process(self, process):
        self.process = process
        self._state(dispatched=True, process_identity=process.identity, process_directory=str(process.directory))
        if self.force_requested:
            process.close(force=True)

    def _build_hold(self):
        from .personal_admission import check

        demand = {"memory_bytes": 4 << 30, "cpu_millicores": 1000, "processes": 8, "disk_bytes": 4 << 30}
        with self.service.local_python.lock, self.owner.lock:
            check(self.service, demand)
            self._state(hold=demand)

    def _state(self, **changes):
        with self.owner.lock:
            self.current.update(changes)
            from .telemetry_generation import preparation_marker, reconcile

            telemetry = getattr(self.service, "telemetry", None)
            dirty = preparation_marker(self.current, "runtime") if telemetry else False
            write_json(self.root / "current.json", self.current)
            p = self.current["profile_id"]
            data = {**self.owner.models.get(p, {}), **self.current}
            self.owner.models[p] = data
            write_json(self.owner.root / ("model-" + p + ".json"), data)
            search = getattr(self.service, "search", None)
            if search:
                search.invalidate()
            if self.current["state"] == "unknown" and not self.current.get("end_confirmed"):
                self._schedule_recheck()
            saved = deepcopy(self.current) if dirty else None
        if saved is not None:
            reconcile(saved, telemetry)

    def _schedule_recheck(self):
        if self.closing or self.recheck_timer is not None:
            return
        self.recheck_timer = Timer(0.5, self._recheck_end)
        self.recheck_timer.daemon = True
        self.recheck_timer.start()

    def _recheck_end(self):
        self.recheck_timer = None
        if self.closing or not self.current or self.current.get("end_confirmed"):
            return
        if self.thread and self.thread.is_alive():
            self._schedule_recheck()
            return
        if self._end_proven():
            self.process = None
            self._state(
                state="interrupted",
                end_confirmed=True,
                hold={},
                error="Setup stopped. END confirmed; choose Set up to continue.",
            )
        else:
            self._schedule_recheck()

    def _end_proven(self, *, close=False, force=False):
        proven = self.current.get("dispatched") is False
        if self.process is None and self.current.get("process_directory"):
            from .model_pool import RecoveredProcess

            self.process = RecoveredProcess(self.current["process_directory"], self.current["process_identity"])
        if self.process:
            proven = self.process.close(force=force) if close else self.process.ended()
        if self.current.get("docker_journal"):
            from .task_docker import cleanup, DockerSourceError

            try:
                proven = cleanup(self.current["docker_journal"]) and (
                    proven or not self.current.get("process_directory")
                )
            except (OSError, ValueError, DockerSourceError):
                proven = False
        return proven

    def plan(self, profile):
        unique = {c["sha256"]: c for c in profile["components"]}
        present = []
        for component in unique.values():
            path = self._artifact(component)
            if path.is_file() and path.stat().st_size == component["bytes"]:
                present.append(component["sha256"])
        from .task_adapters import task_adapter, ADAPTERS

        memory = (
            task_adapter(profile, next(iter(profile["tasks"])))
            .estimate(profile, {}, "host", "cpu")
            .admission()["memory_bytes"]
            if profile["engine"]["id"] in ADAPTERS and profile["engine"]["id"] != "llama.cpp"
            else None
        )
        support = {}
        reason = None
        if profile["engine"]["id"] == "tesseract":
            support = {"host": False, "docker": True}
            reason = "Tesseract is Docker only. Pinned Debian binaries are extracted into a private runtime; no packages are installed on this computer."
        if profile["engine"]["id"] == "stable-diffusion.cpp":
            pins = self.pins["stable-diffusion.cpp"]
            machine = {"arm64": "aarch64", "amd64": "x86_64"}.get(platform.machine(), platform.machine())
            host_key = platform.system() + "-" + (platform.machine() if platform.system() == "Darwin" else machine)
            support["host"] = host_key in pins["artifacts"]
            if platform.system() == "Darwin":
                support["host"] = support["host"] and tuple(map(int, platform.mac_ver()[0].split(".")[:2])) >= (26, 0)
            docker = self.service.placements.docker()
            arch = {"arm64": "aarch64", "amd64": "x86_64"}.get(docker.get("architecture"), docker.get("architecture"))
            support["docker"] = "Linux-" + str(arch) in pins["artifacts"]
        return {
            "effective_placement": self.service.placements.preferred(profile) or "docker",
            "placement_requires_review": self.service.placements.resolve(profile) is None,
            "model_bytes": sum(c["bytes"] for c in unique.values()),
            "cached_bytes": sum(unique[sha]["bytes"] for sha in present),
            "cached_components": present,
            "runtime_memory_bytes": memory,
            "runtime_support": support,
            "runtime_support_reason": reason
            or (
                "This pinned image runtime provides macOS arm64 (macOS 26+) and Linux x86_64 CPU binaries. Linux arm64 Docker and CUDA binaries are unavailable."
                if support
                else None
            ),
            "free_disk_bytes": shutil.disk_usage(self.cache).free,
            "notice": "Stored files are verified again during setup. Runtime and media-worker files are pinned separately.",
        }

    def start(self, profile, value):
        with self.setup_lock:
            return self._start(profile, value)

    def _start(self, profile, value):
        self.service.local_python._mutation()
        if profile.get("task_runtime_available") is False:
            raise PythonFailure(
                "runtime_unavailable",
                409,
                "This build has no compatible standalone adapter for this imported task data.",
            )
        if self.current and not self.current.get("end_confirmed") and (not self.thread or not self.thread.is_alive()):
            raise PythonFailure(
                "task_end_unknown",
                409,
                "The previous setup has not confirmed END. Check its runtime before setting up another model.",
            )
        if self.thread and self.thread.is_alive():
            raise PythonFailure("model_busy", 409, "Finish or cancel the current model setup.")
        if (
            type(value) is not dict
            or set(value) - {"placement", "accelerator", "confirmations", "scope", "catalog_digest", "builder_image"}
            or not {"placement", "confirmations", "catalog_digest"} <= set(value)
            or value["catalog_digest"] != self.owner.digest
        ):
            raise PythonFailure(
                "catalog_changed", 409, "Review the current model files, license and placement before setup."
            )
        if type(value["confirmations"]) is not list or any(not isinstance(c, str) for c in value["confirmations"]):
            raise PythonFailure("invalid_schema", 422, "Review the exact setup confirmations.")
        if profile["license_details"]["commercial"] != "allowed" and "license_restricted" not in value["confirmations"]:
            raise PythonFailure("license_ack_required", 403, "Review and acknowledge the model license restriction.")
        if self.plan(profile).get("runtime_support", {}).get(value["placement"]) is False:
            raise PythonFailure(
                "runtime_unavailable",
                409,
                self.plan(profile)["runtime_support_reason"] + " Choose a supported placement before setup.",
            )
        if value["placement"] == "docker" and profile["engine"]["id"] != "llama.cpp":
            memory = self.plan(profile)["runtime_memory_bytes"]
            vm = self.service.placements.docker().get("memory_bytes")
            if vm and memory > max(0, vm - max(256 << 20, vm // 10)):
                from .memory_admission import gb

                raise PythonFailure(
                    "model_exceeds_docker_memory_limit",
                    409,
                    "This profile needs "
                    + gb(memory)
                    + " in Docker. Choose an explicit On this computer placement or configure enough Docker Desktop memory before setup.",
                )
        from .personal_admission import check

        with self.service.local_python.lock:
            check(self.service, {"memory_bytes": 128 << 20, "cpu_millicores": 1000, "processes": 0})
        decision = self.service.placements.choose(
            profile["engine"]["id"],
            {
                "placement": value["placement"],
                "risk_tier": profile["risk"]["engine_tier"],
                "engine_version": profile["engine"]["min_release"],
                "confirmations": value["confirmations"],
                "scope": value.get("scope", "profile:" + profile["id"]),
                "accelerator": value.get("accelerator", "auto"),
                **({"builder_image": value["builder_image"]} if value.get("builder_image") else {}),
            },
        )
        self.cancel_download.clear()
        self.force_requested = False
        self.process = None
        self._verified_artifacts = {}
        self.current = {
            "id": new_id(),
            "profile_id": profile["id"],
            "state": "setting_up",
            "hash_verified": False,
            "placement_id": decision["id"],
            "placement": decision["placement"],
            "runtime_accelerator": decision["accelerator"],
            "end_confirmed": False,
            "dispatched": False,
            "error": None,
            "error_code": None,
            "process_identity": None,
            "process_directory": None,
            "docker_journal": None,
            "hold": {"memory_bytes": 128 << 20, "cpu_millicores": 1000, "processes": 0},
            "created_at": time.time(),
        }
        self._state()
        self.thread = Thread(target=self._run, args=(profile, decision), daemon=True, name="task-model-setup")
        self.thread.start()
        return self.owner.model(profile["id"])

    def component(self, component):
        if not component.get("archive_member"):
            return self._fetch(component, weights=True)
        member = component["archive_member"]
        source = member["archive"]
        archive = {
            "format": source.get("format", "tar.bz2"),
            "bytes": source["bytes"],
            "sha256": source["sha256"],
            "sources": [source["url"]],
        }
        path = self._artifact(component)
        if path.is_file() and self._verify(component, path) == component["sha256"]:
            return path
        packed = self._fetch(archive)
        if packed is None:
            return None
        if path.is_symlink():
            raise ModelError("model_component_invalid")
        staged = path.with_name(path.name + ".extracting")
        if staged.is_symlink():
            raise ModelError("model_component_invalid")
        if archive["format"] == "zip":
            with zipfile.ZipFile(packed) as zipped:
                entry = zipped.getinfo(member["path"])
                mode = entry.external_attr >> 16
                if (
                    entry.is_dir()
                    or stat.S_IFMT(mode) not in {0, stat.S_IFREG}
                    or entry.flag_bits & 1
                    or entry.file_size != component["bytes"]
                ):
                    raise ModelError("model_component_invalid")
                with zipped.open(entry) as src, staged.open("wb") as out:
                    shutil.copyfileobj(src, out, 1 << 20)
        else:
            with tarfile.open(packed, "r:*") as tar:
                entry = tar.getmember(member["path"])
                if not entry.isfile() or entry.size != component["bytes"]:
                    raise ModelError("model_component_invalid")
                with tar.extractfile(entry) as src, staged.open("wb") as out:
                    shutil.copyfileobj(src, out)
        if self._verify(component, staged) != component["sha256"]:
            raise ModelError("model_component_invalid")
        staged.replace(path)
        return path

    def _engine(self, profile, decision):
        engine = profile["engine"]["id"]
        version = profile["engine"]["min_release"]
        docker = decision["placement"] == "docker"
        self.engine_backend = "CPU"
        self.engine_reason = None
        self.cuda_libraries = None
        if engine == "tesseract":
            from .task_debian import prepare

            return prepare(self, decision)
        if (
            engine == "stable-diffusion.cpp"
            and not docker
            and platform.system() == "Darwin"
            and decision.get("accelerator") != "cpu"
        ):
            self.engine_backend = "Metal"
        if engine == "onnxruntime":
            from .task_media_setup import prepare

            worker = prepare(self, decision["placement"])
            return str(Path(__file__).with_name("task_onnx_worker.py")), worker["lock_digest"]
        if engine == "llama.cpp" and not docker:
            self.engine_backend = self.owner.snapshot["runtime"].get("backend", "CPU")
        if engine == "llama.cpp" and not docker:
            spec = self.owner.snapshot["runtime"]
            directory = self.cache / ("runtime-" + spec["sha256"])
            binary = directory / "llama-server"
            if binary.is_file():
                return str(binary), spec["sha256"]
            packed = self._fetch(spec)
            if packed is None:
                raise ModelError("task_cancelled")
            if spec["os"] == "Linux":
                from .cpu_runtime import extract_cpu_runtime

                extract_cpu_runtime(
                    packed, directory, reserve_bytes=self.service.host.policy()["limits"]["disk_reserve_bytes"]
                )
            else:
                unpack(packed, directory)
                candidate = next(directory.rglob("llama-server"), None)
                if candidate is None:
                    raise ModelError("runtime_unavailable")
                # Existing runtime layout has its libraries adjacent to the binary.
                binary = candidate
            return str(binary), spec["sha256"]
        machine = {"arm64": "aarch64", "amd64": "x86_64"}.get(platform.machine(), platform.machine())
        if docker:
            facts = self.service.placements.docker()
            machine = {"arm64": "aarch64", "amd64": "x86_64"}.get(facts.get("architecture"), facts.get("architecture"))
            if not facts["available"]:
                raise PythonFailure("docker_unavailable", 409, facts["reason"])
        if (
            engine == "llama.cpp"
            and docker
            and platform.system() == "Linux"
            and self.service.host.policy()["limits"]["gpu_use"] != "off"
        ):
            installed = self.owner.official_cuda.installed(self.owner.hardware_view())
            if installed and facts.get("nvidia_runtime"):
                self.engine_backend = "CUDA"
                return installed["binary"], installed["sha256"]
            self.engine_reason = "Install the pinned official CUDA runtime in Model runtimes and NVIDIA Container Toolkit, then choose Check again and set up this profile again."
            if decision.get("accelerator") == "cuda":
                raise PythonFailure("docker_gpu_unavailable", 409, self.engine_reason)
        target = (
            self.cache
            / "task-engines"
            / engine
            / version
            / ("docker-" + str(machine) if docker else "host-" + platform.system() + "-" + machine)
        )
        if (
            engine == "whisper.cpp"
            and docker
            and platform.system() == "Linux"
            and self.service.host.policy()["limits"]["gpu_use"] != "off"
        ):
            if decision.get("builder_image"):
                from .task_cuda_build import whisper

                self.engine_backend = "CUDA"
                return whisper(self, decision, target)
            self.engine_reason = "CUDA Whisper requires an immutable local toolchain image, CMake and the pinned CUDA libraries. Review the builder image ID in model setup, then Check again. CPU remains available."
            if decision.get("accelerator") == "cuda":
                raise PythonFailure("cuda_build_prerequisites", 409, self.engine_reason)
        # Reuse an already verified local build, including this round's owner cache.
        cuda_host = False
        if (
            engine == "whisper.cpp"
            and not docker
            and platform.system() == "Linux"
            and self.service.host.policy()["limits"]["gpu_use"] != "off"
        ):
            from .gpu import selected_gpu

            gpu = (
                selected_gpu(self.owner.hardware_view(), self.service.host.policy()["limits"].get("gpu_device", -1))
                or {}
            )
            if gpu.get("vendor") == "NVIDIA":
                from .gpu_runtime import check_cuda_build

                try:
                    check_cuda_build(self.owner.hardware_view(), target)
                    cuda_host = True
                except ModelError as error:
                    self.engine_reason = (
                        str(error) + " Install the CUDA toolkit and CMake, rescan hardware, then set up again."
                    )
                    if decision.get("accelerator") == "cuda":
                        raise PythonFailure("cuda_build_prerequisites", 409, self.engine_reason) from error
        if engine == "whisper.cpp" and not docker and (platform.system() == "Darwin" or cuda_host):
            self.engine_backend = "CUDA" if cuda_host else "Metal"
            existing = target if cuda_host else self.cache / "task-engines" / engine / version
            existing.mkdir(parents=True, exist_ok=True)
            if (existing / "ready.json").is_file():
                receipt = json.loads((existing / "ready.json").read_text())
                binary = receipt["files"]["whisper-cli"]["path"]
                if (
                    receipt["source"]["source_commit"] == self.pins[engine]["source"]["source_commit"]
                    and Path(binary).is_file()
                    and hashlib.sha256(Path(binary).read_bytes()).hexdigest()
                    == receipt["files"]["whisper-cli"]["sha256"]
                ):
                    return binary, receipt["files"]["whisper-cli"]["sha256"]
            self._build_hold()
            source = self.pins[engine]["source"]
            packed = self._fetch({**source, "format": "tar.gz", "sources": [source["url"]]})
            if packed is None:
                raise ModelError("task_cancelled")
            directory = (
                self.cache / "task-engines" / engine / version / ("source-" + source["source_commit"] + "-" + new_id())
            )
            from .gpu_runtime import verify_source_archive

            verify_source_archive(packed, directory, source["source_tree"])
            build = directory / "build"
            self._state(
                phase="Building pinned whisper.cpp source",
                source_commit=source["source_commit"],
                source_tree=source["source_tree"],
            )
            commands = [
                [
                    "cmake",
                    "-S",
                    str(directory),
                    "-B",
                    str(build),
                    "-DCMAKE_BUILD_TYPE=Release",
                    "-DGGML_METAL=" + ("OFF" if cuda_host else "ON"),
                    "-DGGML_CUDA=" + ("ON" if cuda_host else "OFF"),
                    "-DGGML_NATIVE=OFF",
                    "-DBUILD_SHARED_LIBS=OFF",
                    "-DWHISPER_BUILD_TESTS=OFF",
                    "-DWHISPER_BUILD_EXAMPLES=ON",
                    "-DWHISPER_BUILD_SERVER=ON",
                ],
                [
                    "cmake",
                    "--build",
                    str(build),
                    "--config",
                    "Release",
                    "--parallel",
                    "1",
                    "--target",
                    "whisper-cli",
                    "whisper-server",
                ],
            ]
            deadline = time.monotonic() + 2700
            for command in commands:
                self._guard()
                folder = self.root / ("build-" + new_id())
                self._state(dispatched=True, process_identity=None, process_directory=str(folder))
                process = OwnedProcess(
                    folder, command, timeout=max(1, int(deadline - time.monotonic())), environment=host_environment()
                )
                self._record_process(process)
                while (
                    process.process.poll() is None
                    and not self.cancel_download.wait(0.1)
                    and time.monotonic() < deadline
                ):
                    pass
                if not process.close():
                    raise PythonFailure("task_end_unknown", 409, "The source build has not confirmed END.")
                if process.status().get("state") != "succeeded":
                    raise PythonFailure(
                        "runtime_unavailable",
                        409,
                        "The pinned source build failed or reached its 45-minute limit. Install CMake and the platform build tools, then retry.",
                    )
            self.process = None
            built = {}
            for name in ("whisper-cli", "whisper-server"):
                binary = build / "bin" / name
                built[name] = {"path": str(binary), "sha256": hashlib.sha256(binary.read_bytes()).hexdigest()}
            write_json(
                existing / "ready.json",
                {
                    "source": source,
                    "backend": self.engine_backend,
                    "toolkit": self.owner.hardware_view().get("cuda", {}).get("toolkit") if cuda_host else None,
                    "files": built,
                },
            )
            return built["whisper-cli"]["path"], built["whisper-cli"]["sha256"]
        if engine == "sherpa-onnx" and not docker and platform.system() == "Darwin":
            existing = self.cache / "task-engines" / engine / version
            if (existing / "ready.json").is_file():
                receipt = json.loads((existing / "ready.json").read_text())
                from .task_adapters import task_binary

                prior = Path(receipt["binary"])
                binary = prior.with_name(task_binary(profile))
                full = self.pins[engine].get("tts_artifacts", {}).get("Darwin-" + platform.machine(), {})
                compatible = "tts.speak" not in profile["tasks"] or receipt["artifact"]["sha256"] == full.get("sha256")
                if compatible and binary.is_file():
                    return str(binary), receipt["artifact"]["sha256"]
        if engine == "llama.cpp":
            from .gpu_runtime import ASSETS

            suffix, size, sha = ASSETS[("CPU", machine)]
            name = "llama-b12722-bin-" + suffix + ".tar.gz"
            artifact = {
                "bytes": size,
                "sha256": sha,
                "sources": ["https://github.com/ggml-org/llama.cpp/releases/download/b12722/" + name],
                "format": "tar.gz",
            }
        else:
            key = (
                ("Linux" if docker else platform.system())
                + "-"
                + (platform.machine() if platform.system() == "Darwin" and not docker else machine)
            )
            artifact = (
                self.pins[engine].get("tts_artifacts", self.pins[engine]["artifacts"]).get(key)
                if engine == "sherpa-onnx" and "tts.speak" in profile["tasks"]
                else self.pins[engine]["artifacts"].get(key)
            )
            if not artifact:
                raise PythonFailure(
                    "runtime_unavailable", 409, "No pinned runtime is available for this placement and architecture."
                )
        if engine == "sherpa-onnx" and "tts.speak" in profile["tasks"]:
            # The full TTS distribution must never overwrite an ASR process's
            # currently mapped libraries from the no-TTS distribution.
            target = target / ("tts-" + artifact["sha256"][:16])
            ready = target / "ready.json"
            if ready.is_file() and json.loads(ready.read_text()).get("sha256") == artifact["sha256"]:
                candidate = next(target.rglob("sherpa-onnx-offline-tts"), None)
                if candidate is not None:
                    return str(candidate), artifact["sha256"]
        if engine == "stable-diffusion.cpp":
            target = target / artifact["sha256"][:16]
            ready = target / "ready.json"
            if ready.is_file() and json.loads(ready.read_text()).get("sha256") == artifact["sha256"]:
                candidate = next(target.rglob("sd-cli"), None)
                if candidate is not None:
                    return str(candidate), artifact["sha256"]
        packed = self._fetch(artifact)
        if packed is None:
            raise ModelError("task_cancelled")
        unpack(packed, target)
        if docker:
            dependency = self.pins.get("dependencies", {}).get("Linux-" + machine)
            if dependency:
                packed_dependency = self._fetch(dependency)
                if packed_dependency is None:
                    raise ModelError("task_cancelled")
                unpack_libgomp(packed_dependency, target)
        from .task_adapters import task_binary

        name = task_binary(profile)
        binary = next(target.rglob(name), None)
        if binary is None:
            raise ModelError("runtime_unavailable")
        if engine == "sherpa-onnx" and "tts.speak" in profile["tasks"]:
            write_json(target / "ready.json", {"sha256": artifact["sha256"]})
        if engine == "stable-diffusion.cpp":
            write_json(target / "ready.json", {"sha256": artifact["sha256"]})
        return str(binary), artifact["sha256"]

    def _run(self, profile, decision):
        from spl.daemon.docker_source import DockerSourceError

        try:
            with (self.cache / "download.lock").open("a") as lease:
                while True:
                    try:
                        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if self.cancel_download.wait(0.1):
                            raise ModelError("task_cancelled")
                components = {}
                for c in profile["components"]:
                    self._guard()
                    path = self.component(c)
                    if path is None:
                        raise ModelError("task_cancelled")
                    components[c["role"]] = str(self.service.blobs.adopt(profile["id"], c, path))
                self._guard()
                binary, sha = self._engine(profile, decision)
                from .task_media_setup import prepare

                media_worker = prepare(self, decision["placement"])
                self._guard()
                self._state(
                    state="ready",
                    hash_verified=True,
                    model_path=components.get("weights", next(iter(components.values()))),
                    model_paths=list(components.values()),
                    task_components=components,
                    runtime_path=binary,
                    runtime_sha256=sha,
                    runtime_backend=self.engine_backend,
                    accelerator_reason=self.engine_reason,
                    runtime_libraries=self.cuda_libraries,
                    media_worker=media_worker,
                    end_confirmed=True,
                )
        except (
            OSError,
            ValueError,
            KeyError,
            ModelError,
            PythonFailure,
            tarfile.TarError,
            zipfile.BadZipFile,
            DockerSourceError,
        ) as error:
            ended = getattr(error, "code", None) != "task_end_unknown"
            ended = self._end_proven(close=True, force=self.force_requested) and ended
            self._state(
                state="unknown"
                if not ended
                else "paused"
                if self.cancel_download.is_set()
                else "waiting_docker"
                if getattr(error, "code", None) == "docker_unavailable"
                else "failed",
                error_code=getattr(error, "code", "runtime_unavailable"),
                error=getattr(
                    error, "public_message", "Runtime setup could not finish. Check the pinned files and retry."
                ),
                end_confirmed=ended,
            )

    def cancel(self, *, force=False):
        if self.current is None or self.current.get("end_confirmed"):
            return deepcopy(self.current)
        if force:
            self.force_requested = True
        self.cancel_download.set()
        if self.response:
            self.response.close()
        ended = self._end_proven(close=True, force=force)
        if not self.thread or not self.thread.is_alive():
            self._state(end_confirmed=ended, state="interrupted" if ended else "unknown")
        return deepcopy(self.current)

    def reservation(self):
        value = self.current.get("hold", {}) if self.current and not self.current.get("end_confirmed") else {}
        return {k: value.get(k, 0) for k in ("memory_bytes", "cpu_millicores", "processes")}

    def close(self):
        from .shutdown86 import remaining

        deadline = time.monotonic() + remaining(24)
        self.closing = True
        self.cancel()
        if self.recheck_timer:
            self.recheck_timer.cancel()
        if self.thread:
            self.thread.join(max(0, min(remaining(24), deadline - time.monotonic())))
        if self.thread and self.thread.is_alive() or self.current and not self.current.get("end_confirmed"):
            raise RuntimeError("Task setup has not confirmed END.")
