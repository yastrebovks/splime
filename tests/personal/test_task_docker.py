import json
import socket
import struct
import pytest
from spl.personal.task_docker import Attach, container_config, cleanup
from spl.daemon.docker_source import DockerSourceError


def test_attach_demultiplexes_fragmented_json_and_rejects_eof():
    a, b = socket.socketpair()
    transport = object.__new__(Attach)
    transport.socket = a
    transport.buffer = bytearray()
    transport.lines = bytearray()
    try:
        raw = b'{"id":"task","type":"end","returncode":0}\n'
        frame = b"\x01\0\0\0" + struct.pack(">I", len(raw)) + raw
        b.sendall(frame[:12])
        assert transport.receive() == []
        b.sendall(frame[12:])
        assert transport.receive() == [{"id": "task", "type": "end", "returncode": 0}]
        b.close()
        with pytest.raises(DockerSourceError, match="without a relay END"):
            transport.receive()
    finally:
        a.close()
        b.close()


def test_container_is_offline_nonroot_and_mounts_only_selected_files(tmp_path):
    config = container_config(
        engine_root=tmp_path / "engine",
        inputs=tmp_path / "inputs",
        outputs=tmp_path / "outputs",
        components={"weights": tmp_path / "one-model"},
        worker_root=tmp_path / "worker",
        job_path=tmp_path / "job",
        media_volume="locked-media",
        memory_bytes=1 << 30,
        cpu_millicores=1000,
    )
    host = config["HostConfig"]
    assert (
        host["NetworkMode"] == "none"
        and host["ReadonlyRootfs"]
        and host["CapDrop"] == ["ALL"]
        and config["User"] == "65532:65532"
    )
    assert (
        host["SecurityOpt"] == ["no-new-privileges:true"]
        and host["Memory"] == 1 << 30
        and host["NanoCpus"] == 1_000_000_000
    )
    assert [m["Target"] for m in host["Mounts"] if not m["ReadOnly"]] == ["/outputs"]
    assert "PortBindings" not in host and "ExposedPorts" not in config and "DeviceRequests" not in host


def test_missing_container_never_proves_end_and_durable_end_precedes_delete(tmp_path, monkeypatch):
    path = tmp_path / "journal.json"
    record = {
        "endpoint": "socket",
        "engine_id": "engine",
        "name": "exact",
        "cid": "cid",
        "labels": {"splime.invocation": "one"},
        "create_attempted": True,
        "end_confirmed": False,
    }
    path.write_text(json.dumps(record))

    class Engine:
        def __init__(self, *args):
            pass

        def verify(self):
            pass

        def inspect(self, target):
            return None

        def call(self, *args):
            assert json.loads(path.read_text())["end_confirmed"] is True
            raise OSError("daemon disconnected after END")

    monkeypatch.setattr("spl.personal.task_docker.Engine", Engine)
    assert cleanup(path) is False and not json.loads(path.read_text())["end_confirmed"]
    Engine.inspect = lambda self, target: {
        "Id": "cid",
        "Name": "/exact",
        "Config": {"Labels": record["labels"]},
        "State": {"Running": False, "Status": "exited", "ExitCode": 0},
    }
    with pytest.raises(OSError):
        cleanup(path)
    assert cleanup(path) is True


def test_attach_bounds_each_json_line_after_fragmented_coalescing():
    from threading import Thread

    a, b = socket.socketpair()
    a.settimeout(1)
    transport = object.__new__(Attach)
    transport.socket = a
    transport.buffer = bytearray()
    transport.lines = bytearray()
    raw = json.dumps({"data": "x" * 40000}).encode() + b"\n"
    frame = lambda data: b"\x01\0\0\0" + struct.pack(">I", len(data)) + data
    writer = Thread(target=lambda: b.sendall(frame(raw[:30000]) + frame(raw[30000:] + raw)))
    try:
        writer.start()
        records = []
        while len(records) < 2:
            records += transport.receive()
        assert records == [{"data": "x" * 40000}] * 2
    finally:
        a.close()
        b.close()
        writer.join(1)


def test_resident_docker_process_needs_supervisor_and_container_end(tmp_path, monkeypatch):
    from spl.personal.docker_llama import DockerProcess

    monkeypatch.setattr(
        "spl.personal.local_python.supervisor.OwnedProcess.status", lambda self: {"exit_confirmed": True}
    )
    process = object.__new__(DockerProcess)
    process.directory = tmp_path
    assert process.status()["exit_confirmed"] is False
    journal = tmp_path / "docker-ownership.json"
    journal.write_text(json.dumps({"end_confirmed": False}))
    assert process.status()["exit_confirmed"] is False
    journal.write_text(json.dumps({"end_confirmed": True}))
    assert process.status()["exit_confirmed"] is True


def test_gpu_device_request_is_exact_and_cpu_never_requests_devices(tmp_path):
    kwargs = {
        "engine_root": tmp_path / "engine",
        "inputs": tmp_path / "inputs",
        "outputs": tmp_path / "outputs",
        "components": {},
        "worker_root": tmp_path / "worker",
        "job_path": tmp_path / "job",
        "media_volume": "locked-media",
        "memory_bytes": 1 << 30,
        "cpu_millicores": 1000,
    }
    config = container_config(**kwargs, gpu="GPU-12345678")
    assert config["HostConfig"]["DeviceRequests"] == [
        {"Driver": "nvidia", "DeviceIDs": ["GPU-12345678"], "Capabilities": [["gpu"]]}
    ]
    with pytest.raises(ValueError):
        container_config(**kwargs, gpu=True)


def test_cuda_source_build_requires_an_immutable_owner_toolchain_before_any_docker_action(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from spl.personal.task_cuda_build import whisper
    from spl.personal.local_python.service import PythonFailure

    setup = SimpleNamespace(
        owner=SimpleNamespace(
            hardware_view=lambda: {}, official_cuda=SimpleNamespace(installed=lambda host: {"sha256": "one"})
        )
    )
    monkeypatch.setattr(
        "spl.personal.task_cuda_build.pin_engine", lambda: pytest.fail("Mutable builder reached Docker")
    )
    for value in (None, "nvidia/cuda:latest", "sha256:too-short"):
        with pytest.raises(PythonFailure) as error:
            whisper(setup, {"builder_image": value}, tmp_path)
        assert error.value.code in {"cuda_build_prerequisites", "invalid_schema"}


def test_recovery_of_prelaunch_intent_needs_its_supervisor_identity_and_positive_end(tmp_path):
    import psutil
    from spl.personal.model_pool import RecoveredProcess

    process = RecoveredProcess(tmp_path, None)
    (tmp_path / "status.json").write_text(json.dumps({"exit_confirmed": True}))
    assert process.ended() is False
    # The kernel identity belongs to an exited, attributable child, not an
    # arbitrary live PID or a directory-presence assumption.
    import subprocess
    import sys

    child = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.buffer.read(1)"], stdin=subprocess.PIPE)
    identity = {"pid": child.pid, "started_at": psutil.Process(child.pid).create_time()}
    child.communicate(b"x", timeout=5)
    (tmp_path / "identity.json").write_text(json.dumps(identity))
    (tmp_path / "identity.json").chmod(0o600)
    assert process.ended() is True
    (tmp_path / "docker-ownership.json").write_text(json.dumps({"end_confirmed": False}))
    assert process.ended() is False


def test_docker_oom_reason_uses_bounded_worker_error_and_exact_end_fact(tmp_path):
    import json
    from spl.personal.task_models import docker_failure

    journal = tmp_path / "journal.json"
    journal.write_text(json.dumps({"end_confirmed": True, "end_fact": {"state": {"OOMKilled": True}}}))
    code, message = docker_failure(tmp_path, journal, {"error_code": "docker_unavailable"})
    assert code == "system_out_of_memory" and "Use GPU" in message
    journal.write_text(json.dumps({"end_confirmed": True, "end_fact": {"state": {"OOMKilled": False}}}))
    assert docker_failure(tmp_path, journal, {"error_code": "task_cancelled"})[0] == "task_cancelled"
    (tmp_path / "error.json").write_text(json.dumps({"error_code": "system_out_of_memory"}))
    # An inner worker's label is not an independent OOM fact. SIGKILL alone
    # cannot override the exact ended container's negative OOMKilled receipt.
    assert docker_failure(tmp_path, journal, {"error_code": "runtime_unavailable"})[0] == "runtime_unavailable"
    (tmp_path / "error.json").write_text(json.dumps({"error_code": "runtime_killed"}))
    code, message = docker_failure(tmp_path, journal, {"error_code": "runtime_unavailable"})
    assert code == "runtime_killed" and "cause is unconfirmed" in message
    (tmp_path / "error.json").write_text("x" * 2049)
    assert docker_failure(tmp_path, journal, {"error_code": "runtime_unavailable"})[0] == "runtime_unavailable"


def test_setup_cannot_release_hold_when_only_docker_bridge_has_ended(monkeypatch):
    from types import SimpleNamespace
    from spl.personal.task_setup import TaskSetup

    setup = object.__new__(TaskSetup)
    setup.current = {"dispatched": True, "process_directory": "owned", "docker_journal": "journal"}
    setup.process = SimpleNamespace(ended=lambda: True, close=lambda **kw: True)
    monkeypatch.setattr("spl.personal.task_docker.cleanup", lambda journal: False)
    assert not setup._end_proven() and not setup._end_proven(close=True, force=True)
    monkeypatch.setattr("spl.personal.task_docker.cleanup", lambda journal: True)
    assert setup._end_proven()


def test_resident_relay_engine_death_stops_bridge_without_claiming_container_end(tmp_path):
    from types import SimpleNamespace
    from spl.personal.task_llama_bridge import Bridge

    attach = SimpleNamespace(receive=lambda: [{"id": "exact-runtime", "type": "runtime_end", "returncode": -9}])
    bridge = Bridge(attach, tmp_path / "runtime-gpu.json", "exact-runtime")
    bridge.receive()
    assert bridge.stop.is_set() and json.loads((tmp_path / "runtime-end.json").read_text()) == {"returncode": -9}
    assert not (tmp_path / "docker-ownership.json").exists()


def test_resident_docker_oom_reason_does_not_replace_container_end_or_owner_cancel(tmp_path, monkeypatch):
    from spl.personal.docker_llama import DockerProcess
    from spl.personal.local_python.supervisor import OwnedProcess

    monkeypatch.setattr(OwnedProcess, "status", lambda self: {"state": "succeeded", "exit_confirmed": True})
    process = object.__new__(DockerProcess)
    process.directory = tmp_path
    (tmp_path / "docker-ownership.json").write_text(json.dumps({"end_confirmed": False}))
    (tmp_path / "runtime-end.json").write_text(json.dumps({"returncode": -9}))
    assert "error" not in process.status(), "SIGKILL alone does not establish an OOM cause"
    assert not process.status()["exit_confirmed"]
    (tmp_path / "cancel").touch()
    assert "error" not in process.status()
    (tmp_path / "docker-ownership.json").write_text(
        json.dumps({"end_confirmed": True, "end_fact": {"state": {"OOMKilled": True}}})
    )
    assert process.status()["exit_confirmed"] and process.status()["error"]["type"] == "system_out_of_memory"
