"""Resident Docker placement subordinate to the existing native model owner."""

from pathlib import Path
import json
import os
import shutil
import socket
import stat
import sys
import time
from .inference_adapter import BoundedConnection
from .local_python.supervisor import OwnedProcess
from .local_python.environment import write_json
from .runtime_placements import host_environment
from .task_docker import container_config, cleanup
from .validation import new_id
from spl.daemon.docker_source import Engine, pin_engine, DockerSourceError


class UnixConnection(BoundedConnection):
    def __init__(self, path, *, seconds):
        super().__init__(0, timeout=seconds, seconds=seconds)
        self.path = str(path)

    def connect(self):
        if self.interrupted:
            raise OSError("The native request was interrupted")
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)
        self.last_socket = self.sock


class DockerProcess(OwnedProcess):
    def gpu_processes(self):
        import datetime
        import platform
        import psutil
        from .task_docker import owned

        if platform.system() != "Linux":
            return set()
        try:
            record = json.loads((self.directory / "docker-ownership.json").read_text())
            engine = Engine(record["endpoint"], record["engine_id"])
            if engine.verify().get("KernelVersion") != platform.release():
                return set()
            container = owned(engine, record)
            if not container or not container["State"].get("Running"):
                return set()
            process = psutil.Process(container["State"]["Pid"])
            started = datetime.datetime.fromisoformat(
                container["State"]["StartedAt"].replace("Z", "+00:00")
            ).timestamp()
            if abs(process.create_time() - started) > 5:
                return set()
            return {process.pid, *[p.pid for p in process.children(recursive=True)]}
        except (OSError, ValueError, KeyError, DockerSourceError, psutil.Error):
            return set()

    def status(self):
        value = super().status()
        journal = self.directory / "docker-ownership.json"
        if not journal.is_file():
            return {**value, "exit_confirmed": False}
        record = json.loads(journal.read_text())
        if record.get("end_confirmed") and record.get("end_fact", {}).get("state", {}).get("OOMKilled") is True:
            value = {
                **value,
                "state": "failed",
                "error": {
                    "type": "system_out_of_memory",
                    "message": "Stopped by the system: out of memory. Use GPU, reduce context, choose a smaller model, or close other apps.",
                },
            }
        if value.get("exit_confirmed"):
            return {**value, "exit_confirmed": bool(record.get("end_confirmed"))}
        if record.get("cid") and time.monotonic() - getattr(self, "sampled_at", 0) > 0.5:
            try:
                stats = Engine(record["endpoint"], record["engine_id"]).call(
                    "GET", "/containers/" + record["cid"] + "/stats?stream=false&one-shot=true"
                )
                self.container_memory = stats.get("memory_stats", {}).get("usage", 0)
                self.sampled_at = time.monotonic()
            except (OSError, ValueError, DockerSourceError):
                self.container_memory = 0
        return {
            **value,
            "memory_bytes": getattr(self, "container_memory", 0),
            "memory_measurement": "Container cgroup memory usage",
        }

    def close(self, *, force=False):
        ended = super().close(force=force)
        journal = self.directory / "docker-ownership.json"
        if not ended:
            return False
        if not journal.is_file():
            return False
        try:
            return cleanup(journal)
        except (OSError, ValueError, DockerSourceError):
            return False


def start(ai, data, command, memory, threads, gpu=None, *, process_directory=None):
    engine = pin_engine()
    folder = process_directory or ai.root / ("process-" + new_id())
    folder.mkdir(mode=0o700)
    outputs = folder / "outputs"
    inputs = folder / "inputs"
    scripts = folder / "worker"
    for path in (outputs, inputs, scripts):
        path.mkdir(mode=0o755)
    outputs.chmod(0o777)
    (outputs / "slot-cache").mkdir(mode=0o777)
    (outputs / "slot-cache").chmod(0o777)
    relay = Path(__file__).with_name("task_llama_relay.py")
    shutil.copyfile(relay, scripts / relay.name)
    binary = Path(data["runtime_path"])
    root = binary.parent.parent if binary.parent.name == "bin" else binary.parent
    for path in root.rglob("*"):
        if not path.is_symlink():
            path.chmod(0o755 if path.is_dir() or path.stat().st_mode & 0o111 else 0o644)
    components = dict(data.get("task_components", {}))
    components.setdefault("weights", data["model_path"])
    mapped = {str(binary): "/opt/splime/engine/" + str(binary.relative_to(root))}
    for role, filename in components.items():
        Path(filename).chmod(0o644)
        mapped[filename] = "/models/" + role
    if "--chat-template-file" in command:
        source = command[command.index("--chat-template-file") + 1]
        components["template"] = source
        mapped[source] = "/models/template"
        Path(source).chmod(0o644)
    rewritten = [mapped.get(part, part) for part in command]
    for flag, replacement in [("--port", "8080"), ("--slot-save-path", "/outputs/slot-cache/")]:
        rewritten[rewritten.index(flag) + 1] = replacement
    from .database import safe_directory

    ipc = Path("/tmp").resolve() / ("splime-native-" + str(os.getuid()))
    os.close(safe_directory(ipc))
    if ipc.stat().st_uid != os.getuid() or stat.S_IMODE(ipc.stat().st_mode) != 0o700:
        raise OSError("The native IPC directory is not private.")
    socket_directory = ipc / new_id()
    os.close(safe_directory(socket_directory))
    token = new_id().replace("-", "")
    spec = folder / "resident-job.json"
    journal = folder / "docker-ownership.json"
    socket_path = socket_directory / "native.sock"
    config = container_config(
        engine_root=root,
        inputs=inputs,
        outputs=outputs,
        components=components,
        worker_root=scripts,
        job_path=spec,
        media_volume=data["media_worker"]["volume"],
        memory_bytes=memory,
        cpu_millicores=threads * 1000,
        gpu=(gpu or {}).get("cuda_uuid"),
    )
    config["Cmd"] = ["/usr/local/bin/python", "-I", "-B", "/opt/splime/worker/task_llama_relay.py"]
    write_json(
        spec,
        {
            "endpoint": engine.endpoint,
            "engine_id": engine.identity,
            "config": config,
            "journal": str(journal),
            "socket": str(socket_path),
            "name": "spl-model-" + token,
            "labels": {"splime.kind": "model-runtime", "splime.invocation": token},
            "command": rewritten,
            "socket_directory": str(socket_directory),
        },
    )
    process = DockerProcess(
        folder,
        [sys.executable, "-I", str(Path(__file__).with_name("task_llama_bridge.py")), str(spec)],
        timeout=86400,
        environment=host_environment(),
    )
    return process, str(socket_path)
