"""Private attach transport and exact Docker ownership for task runtimes."""

import json
import socket
import struct
import time
from pathlib import Path
from urllib.parse import quote

from spl.daemon.docker_source import DockerSourceError, Engine, owned
from .local_python.environment import write_json
from .sandbox_profile import BASE_IMAGE


class Attach:
    """Docker's hijacked, multiplexed stream; no published inference port."""

    def __init__(self, endpoint, container):
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.socket.settimeout(3)
        try:
            self.socket.connect(endpoint)
            path = "/v1.47/containers/" + quote(container, safe="") + "/attach?stream=1&stdin=1&stdout=1&stderr=1"
            self.socket.sendall(
                (
                    "POST "
                    + path
                    + " HTTP/1.1\r\nHost: localhost\r\nConnection: Upgrade\r\nUpgrade: tcp\r\nContent-Length: 0\r\n\r\n"
                ).encode()
            )
            header = bytearray()
            while not header.endswith(b"\r\n\r\n"):
                part = self.socket.recv(1)
                if not part or len(header) >= 8192:
                    raise DockerSourceError("The Docker attach handshake was truncated.")
                header.extend(part)
            if bytes(header).split(b"\r\n", 1)[0].split()[1] not in {b"101", b"200"}:
                raise DockerSourceError("Docker refused the private task attach stream.")
            self.socket.settimeout(0.2)
        except (OSError, DockerSourceError):
            self.close()
            raise
        self.buffer = bytearray()
        self.lines = bytearray()

    def send(self, value):
        data = json.dumps(value, allow_nan=False, separators=(",", ":")).encode() + b"\n"
        if len(data) > 65536:
            raise DockerSourceError("The relay command exceeds its bound.")
        self.socket.sendall(data)

    def receive(self):
        try:
            data = self.socket.recv(65536)
        except socket.timeout:
            return []
        if not data:
            raise DockerSourceError("The attach stream ended without a relay END.")
        self.buffer.extend(data)
        result = []
        while len(self.buffer) >= 8:
            kind, size = self.buffer[0], struct.unpack(">I", self.buffer[4:8])[0]
            if kind not in {1, 2} or self.buffer[1:4] != b"\0\0\0" or size > 1 << 20:
                raise DockerSourceError("Invalid Docker attach framing.")
            if len(self.buffer) < 8 + size:
                break
            data = bytes(self.buffer[8 : 8 + size])
            del self.buffer[: 8 + size]
            if kind == 2:
                continue  # Engine diagnostics never enter owner logs or model context.
            self.lines.extend(data)
            while b"\n" in self.lines:
                line, _, tail = self.lines.partition(b"\n")
                self.lines = bytearray(tail)
                if len(line) > 65536:
                    raise DockerSourceError("The task relay response exceeds its bound.")
                value = json.loads(line)
                if not isinstance(value, dict):
                    raise DockerSourceError("Invalid task relay response.")
                result.append(value)
            if len(self.lines) > 65536:
                raise DockerSourceError("The task relay response exceeds its bound.")
        return result

    def close(self):
        self.socket.close()


def container_config(
    *,
    engine_root,
    inputs,
    outputs,
    components,
    worker_root,
    job_path,
    media_volume,
    memory_bytes,
    cpu_millicores,
    gpu=None,
):
    mounts = [
        {"Type": "bind", "Source": str(engine_root), "Target": "/opt/splime/engine", "ReadOnly": True},
        {"Type": "bind", "Source": str(inputs), "Target": "/inputs", "ReadOnly": True},
        {"Type": "bind", "Source": str(outputs), "Target": "/outputs", "ReadOnly": False},
        {"Type": "bind", "Source": str(worker_root), "Target": "/opt/splime/worker", "ReadOnly": True},
        {"Type": "bind", "Source": str(job_path), "Target": "/opt/splime/job.json", "ReadOnly": True},
        {"Type": "volume", "Source": media_volume, "Target": "/opt/splime/media", "ReadOnly": True},
    ]
    mounts += [
        {"Type": "bind", "Source": str(path), "Target": "/models/" + role, "ReadOnly": True}
        for role, path in components.items()
    ]
    host = {
        "NetworkMode": "none",
        "ReadonlyRootfs": True,
        "CapDrop": ["ALL"],
        "SecurityOpt": ["no-new-privileges:true"],
        "PidsLimit": 64,
        "Memory": memory_bytes,
        "MemorySwap": memory_bytes,
        "OomScoreAdj": 1000,
        "NanoCpus": cpu_millicores * 1_000_000,
        "Mounts": mounts,
        "Tmpfs": {"/tmp": "rw,noexec,nosuid,nodev,size=134217728,mode=1777"},
        "LogConfig": {"Type": "none", "Config": {}},
    }
    if gpu:
        if not isinstance(gpu, str) or not gpu.startswith("GPU-") or len(gpu) > 100:
            raise ValueError("Select one identified NVIDIA GPU before starting Docker inference.")
        host["DeviceRequests"] = [{"Driver": "nvidia", "DeviceIDs": [gpu], "Capabilities": [["gpu"]]}]
    return {
        "Image": BASE_IMAGE,
        "User": "65532:65532",
        "WorkingDir": "/outputs",
        "Cmd": ["/usr/local/bin/python", "-I", "-B", "/opt/splime/worker/task_relay.py"],
        "OpenStdin": True,
        "StdinOnce": False,
        "AttachStdin": True,
        "AttachStdout": True,
        "AttachStderr": True,
        "Tty": False,
        "Env": [
            "PATH=/usr/local/bin:/usr/bin:/bin",
            "HOME=/tmp",
            "LANG=C.UTF-8",
            "LD_LIBRARY_PATH=/opt/splime/engine/lib:/opt/splime/engine",
            "PYTHONDONTWRITEBYTECODE=1",
        ],
        "HostConfig": host,
    }


def cleanup(journal):
    """Cleanup only. A missing container or a changed daemon never proves END."""
    journal = Path(journal)
    saved = json.loads(journal.read_text())
    if saved.get("end_confirmed"):
        return True
    if not saved.get("create_attempted"):
        saved.update(end_confirmed=True, no_dispatch=True)
        write_json(journal, saved)
        return True
    engine = Engine(saved["endpoint"], saved["engine_id"])
    engine.verify()
    current = owned(engine, saved)
    if current is None:
        return False
    if current["State"].get("Running"):
        engine.call("POST", "/containers/" + current["Id"] + "/kill")
        deadline = time.monotonic() + 2
        while current and current["State"].get("Running") and time.monotonic() < deadline:
            time.sleep(0.05)
            current = owned(engine, saved)
    if (
        current is None
        or current["State"].get("Running") is not False
        or current["State"].get("Status") not in {"created", "exited", "dead"}
    ):
        return False
    saved.update(
        end_confirmed=True,
        end_fact={"id": current["Id"], "labels": saved["labels"], "state": current["State"]},
        recorded_at=time.time(),
    )
    write_json(journal, saved)  # Durable exact END precedes removal.
    engine.call("DELETE", "/containers/" + current["Id"] + "?v=true")
    return True
