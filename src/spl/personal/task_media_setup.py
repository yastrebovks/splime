"""Locked decoder environments, prepared only by an explicit model setup."""

from importlib.resources import files
import json
from pathlib import Path
import platform
import shutil
import sys
import time
from urllib.parse import quote

from spl.daemon.docker_source import DockerSourceError, pin_engine, owned
from .local_python.environment import write_json
from .local_python.service import PythonFailure
from .local_python.supervisor import OwnedProcess
from .runtime_placements import host_environment
from .sandbox_profile import BASE_IMAGE
from .task_docker import cleanup
from .validation import digest, new_id


def prepare(setup, placement):
    docker = placement == "docker"
    engine = pin_engine() if docker else None
    architecture = engine.verify()["Architecture"] if docker else platform.machine()
    architecture = {"arm64": "aarch64", "amd64": "x86_64"}.get(architecture, architecture)
    key = ("linux-" + architecture) if docker else platform.system().lower() + "-" + platform.machine()
    lock = json.loads(files("spl.personal").joinpath("media-worker-lock.json").read_text())
    specs = lock["platforms"].get(key)
    if not specs:
        raise PythonFailure(
            "runtime_unavailable", 409, "No locked media worker supports this placement and architecture."
        )
    identity = digest({"platform": key, "wheels": specs})
    root = setup.cache / "task-media"
    root.mkdir(exist_ok=True, mode=0o700)
    if docker:
        volume = "splime-task-media-" + identity[:24]
        receipt = root / ("docker-" + identity + ".json")
        if receipt.is_file():
            saved = json.loads(receipt.read_text())
            current = engine.call("GET", "/volumes/" + saved["volume"], missing=True)
            if (
                saved.get("engine_id") == engine.identity
                and current
                and current.get("Labels", {}).get("splime.media.lock") == identity
            ):
                return saved
        current = engine.call("GET", "/volumes/" + volume, missing=True)
        if current and current.get("Labels", {}).get("splime.media.ready") == identity:
            return {"volume": volume, "lock_digest": identity}
    else:
        receipt = root / "ready.json"
        if receipt.is_file():
            saved = json.loads(receipt.read_text())
            if saved.get("lock_digest") == identity and Path(saved["python"]).is_file():
                return saved
    wheels = root / ("locked-" + identity)
    wheels.mkdir(exist_ok=True, mode=0o755)
    for spec in specs:
        cached = root / "wheels" / spec["filename"]
        if (
            not cached.is_file()
            or cached.stat().st_size != spec["bytes"]
            or setup._verify(spec, cached) != spec["sha256"]
        ):
            cached = setup._fetch({**spec, "format": "whl"})
        if cached is None or setup.cancel_download.is_set():
            raise PythonFailure("task_cancelled", 409, "Media worker setup was cancelled.")
        destination = wheels / spec["filename"]
        if not destination.exists():
            shutil.copyfile(cached, destination)
        destination.chmod(0o644)
    if not docker:
        target = root / ("venv-" + identity)
        commands = [
            [sys.executable, "-I", "-m", "venv", str(target)],
            [
                str(target / "bin/python"),
                "-I",
                "-m",
                "pip",
                "install",
                "--no-index",
                "--no-deps",
                "--disable-pip-version-check",
                *[str(wheels / spec["filename"]) for spec in specs],
            ],
        ]
        for command in commands:
            folder = setup.root / ("media-" + new_id())
            setup._state(dispatched=True, process_identity=None, process_directory=str(folder))
            process = OwnedProcess(folder, command, timeout=300, environment=host_environment())
            setup._record_process(process)
            while process.process.poll() is None and not setup.cancel_download.wait(0.1):
                pass
            if not process.close() or process.status().get("state") != "succeeded":
                raise PythonFailure("runtime_unavailable", 409, "The locked media worker could not be prepared.")
        setup.process = None
        saved = {"python": str(target / "bin/python"), "lock_digest": identity, "platform": key}
        write_json(root / "ready.json", saved)
        return saved
    if engine.call("GET", "/images/" + quote(BASE_IMAGE, safe="") + "/json", missing=True) is None:
        raise PythonFailure(
            "docker_unavailable", 409, "Prepare the pinned Python image in Setup, then choose Check again."
        )
    # A ready volume is immutable to inference containers. Failed preparation is
    # never promoted; each attempt uses a new staging volume.
    staging = volume + "-" + new_id().replace("-", "")[:12]
    engine.call(
        "POST",
        "/volumes/create",
        {"Name": staging, "Labels": {"splime.kind": "task-media-staging", "splime.media.lock": identity}},
    )
    token = new_id().replace("-", "")
    journal = setup.root / ("media-docker-" + token + ".json")
    record = {
        "endpoint": engine.endpoint,
        "engine_id": engine.identity,
        "name": "spl-media-" + token,
        "cid": None,
        "labels": {"splime.kind": "task-media-setup", "splime.invocation": token},
        "create_attempted": False,
        "end_confirmed": False,
    }
    write_json(journal, record)
    setup._state(docker_journal=str(journal), dispatched=True, process_identity=None, process_directory=None)
    code = "import subprocess,sys; subprocess.run([sys.executable,'-I','-m','venv','/opt/splime/media'],check=True); subprocess.run(['/opt/splime/media/bin/python','-I','-m','pip','install','--no-index','--no-deps','--disable-pip-version-check',*sys.argv[1:]],check=True)"
    config = {
        "Image": BASE_IMAGE,
        "User": "0:0",
        "Cmd": ["python", "-I", "-c", code, *["/wheels/" + s["filename"] for s in specs]],
        "Labels": record["labels"],
        "HostConfig": {
            "NetworkMode": "none",
            "ReadonlyRootfs": True,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges:true"],
            "PidsLimit": 64,
            "Memory": 512 << 20,
            "NanoCpus": 1_000_000_000,
            "Tmpfs": {"/tmp": "rw,nosuid,nodev,size=134217728,mode=1777"},
            "Mounts": [
                {"Type": "bind", "Source": str(wheels), "Target": "/wheels", "ReadOnly": True},
                {"Type": "volume", "Source": staging, "Target": "/opt/splime/media", "ReadOnly": False},
            ],
        },
    }
    succeeded = False
    try:
        record["create_attempted"] = True
        write_json(journal, record)
        record["cid"] = engine.call("POST", "/containers/create?name=" + record["name"], config)["Id"]
        write_json(journal, record)
        engine.call("POST", "/containers/" + record["cid"] + "/start")
        deadline = time.monotonic() + 300
        while not setup.cancel_download.wait(0.1) and time.monotonic() < deadline:
            current = owned(engine, record)
            if current is None:
                raise DockerSourceError("The media setup container disappeared before END.")
            if current["State"].get("Running") is False:
                succeeded = current["State"].get("ExitCode") == 0
                break
    finally:
        if not cleanup(journal):
            raise PythonFailure("task_end_unknown", 409, "Media worker Docker END is unproven.")
    if not succeeded:
        raise PythonFailure("runtime_unavailable", 409, "The locked media worker could not be prepared in Docker.")
    # Docker volumes cannot be renamed. The lock-labelled ready name points at
    # the prepared volume via a private receipt, and all mounts remain read-only.
    saved = {"volume": staging, "lock_digest": identity, "engine_id": engine.identity}
    write_json(root / ("docker-" + identity + ".json"), saved)
    return saved
