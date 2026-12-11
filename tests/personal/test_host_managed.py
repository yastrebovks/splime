"""Managed payloads start only after their stable supervisor is witnessed."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

import pytest

from spl.daemon import host_managed
from spl import _process as process_module
from spl.daemon.host_managed import ManagedRuns
from spl.personal import dispatch_process
from spl.personal.dispatch_argv import same_argv
from spl.personal.errors import ErrorCode, PersonalError


RUN_ID = "a" * 32


def _manager(tmp_path, bind):
    @contextmanager
    def start_fence(key):
        assert key == "allocation"
        yield bind

    manager = ManagedRuns(
        SimpleNamespace(store=SimpleNamespace(home=Path(tmp_path))),
        SimpleNamespace(start_fence=start_fence),
    )
    manager.runs[RUN_ID] = "allocation"
    return manager


def _record_starts(monkeypatch, command, *, finish_direct_payload=False):
    starts = []
    popen = subprocess.Popen

    def record_start(args, **kwargs):
        child = popen(args, **kwargs)
        if RUN_ID in args:
            starts.append(child)
            # Model a parent descheduled until its instant direct child exits.
            # A held supervisor cannot run this payload before Host binding.
            if finish_direct_payload and list(args) == command:
                child.wait(timeout=3)
        return child

    monkeypatch.setattr(subprocess, "Popen", record_start)
    return starts


def test_instant_payload_waits_for_identity_and_host_bind(monkeypatch, tmp_path):
    payload = tmp_path / "payload.json"
    command = [
        sys.executable,
        "-c",
        "import json,os,pathlib,sys; pathlib.Path(sys.argv[1]).write_text(json.dumps({'pid':os.getpid(),'pgid':os.getpgrp()})); print('done')",
        str(payload),
        RUN_ID,
    ]
    witnesses = []
    observations = []
    observe = host_managed.identity

    def identity(pid, nonce):
        assert not payload.exists(), "payload ran before OS identity was established"
        observations.append(pid)
        return observe(pid, nonce)

    def bind(witness):
        assert not payload.exists(), "payload ran before Host binding"
        assert dispatch_process.alive(witness)
        witnesses.append(witness)

    monkeypatch.setattr(host_managed, "identity", identity)
    starts = _record_starts(monkeypatch, command, finish_direct_payload=True)
    result = _manager(tmp_path, bind).process(RUN_ID, command, timeout=3)

    assert result.returncode == 0
    assert result.stdout == "done\n"
    assert result.stderr == ""
    assert len(starts) == len(observations) == len(witnesses) == 1
    witness = witnesses[0]
    assert witness["pid"] == starts[0].pid == observations[0]
    assert witness["nonce"] == RUN_ID
    assert same_argv(witness["argv"], starts[0].args)
    actual = json.loads(payload.read_text())
    assert actual["pid"] != witness["pid"]
    assert actual["pgid"] == witness["pgid"] == witness["pid"]
    assert starts[0].poll() == 0


@pytest.mark.parametrize("failure", ["identity", "bind"])
def test_unproven_identity_or_host_binding_never_sends_go(monkeypatch, tmp_path, failure):
    payload = tmp_path / "payload"
    command = [
        sys.executable,
        "-c",
        "import pathlib,sys; pathlib.Path(sys.argv[1]).write_text('ran')",
        str(payload),
        RUN_ID,
    ]
    observations = []
    bindings = []
    observe = host_managed.identity

    def identity(pid, nonce):
        observations.append(pid)
        assert not payload.exists()
        if failure == "identity":
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        return observe(pid, nonce)

    def bind(witness):
        bindings.append(witness)
        assert not payload.exists()
        raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)

    monkeypatch.setattr(host_managed, "identity", identity)
    starts = _record_starts(monkeypatch, command)
    with pytest.raises(PersonalError) as refusal:
        _manager(tmp_path, bind).process(RUN_ID, command, timeout=3)

    assert refusal.value.code == ErrorCode.PROCESS_UNCERTAIN
    assert refusal.value.process_created is True
    assert refusal.value.payload_permission_sent is False
    assert len(observations) == len(starts) == 1
    assert len(bindings) == (failure == "bind")
    assert not payload.exists()
    assert starts[0].poll() is not None


@pytest.mark.parametrize("ready", ["", "X"])
def test_supervisor_must_acknowledge_readiness_before_identity(monkeypatch, tmp_path, ready):
    payload = tmp_path / "payload"
    helper = tmp_path / "_process_supervisor.py"
    helper.write_text(f"import os,sys; os.write(int(sys.argv[2]), {ready.encode()!r})\n")
    monkeypatch.setattr(process_module, "__file__", str(tmp_path / "_process.py"))
    observations = []
    monkeypatch.setattr(host_managed, "identity", lambda *args: observations.append(args))
    command = [
        sys.executable,
        "-c",
        "import pathlib,sys; pathlib.Path(sys.argv[1]).write_text('ran')",
        str(payload),
        RUN_ID,
    ]
    starts = _record_starts(monkeypatch, command)
    with pytest.raises(RuntimeError, match="supervisor exited before readiness") as refusal:
        _manager(tmp_path, lambda _: pytest.fail("unexpected Host bind")).process(RUN_ID, command, timeout=3)
    assert refusal.value.payload_permission_sent is False
    assert len(starts) == 1 and starts[0].poll() is not None
    assert not observations
    assert not payload.exists()


def test_host_binding_uses_original_deadline_without_starting_payload(monkeypatch, tmp_path):
    payload = tmp_path / "payload"
    command = [
        sys.executable,
        "-c",
        "import pathlib,sys; pathlib.Path(sys.argv[1]).write_text('ran')",
        str(payload),
        RUN_ID,
    ]
    elapsed = 0
    clock = SimpleNamespace(monotonic=lambda: time.monotonic() + elapsed, sleep=time.sleep)
    monkeypatch.setattr(process_module, "time", clock)
    bindings = []

    def bind(witness):
        nonlocal elapsed
        assert not payload.exists()
        bindings.append(witness)
        elapsed = 10

    starts = _record_starts(monkeypatch, command)
    with pytest.raises(subprocess.TimeoutExpired) as refusal:
        _manager(tmp_path, bind).process(RUN_ID, command, timeout=3)
    assert refusal.value.payload_permission_sent is False
    assert len(bindings) == len(starts) == 1
    assert starts[0].poll() is not None
    assert not payload.exists()


def test_supervisor_identity_stays_live_and_unchanged_while_payload_runs(tmp_path):
    witnesses = []
    manager = _manager(tmp_path, witnesses.append)
    with tempfile.TemporaryDirectory(prefix="spl-managed-") as directory:
        endpoint = str(Path(directory) / "ready.sock")
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(endpoint)
            listener.listen(1)
            listener.settimeout(3)
            command = [
                sys.executable,
                "-c",
                "import json,os,socket,sys; s=socket.socket(socket.AF_UNIX); s.connect(sys.argv[1]); s.sendall(json.dumps({'pid':os.getpid(),'pgid':os.getpgrp()}).encode()+b'\\n'); assert s.recv(1)==b'G'; print('done')",
                endpoint,
                RUN_ID,
            ]
            with ThreadPoolExecutor(max_workers=1) as executor:
                result = executor.submit(manager.process, RUN_ID, command, timeout=3)
                connection, _ = listener.accept()
                with connection:
                    connection.settimeout(3)
                    actual = json.loads(connection.makefile("rb").readline())
                    (witness,) = witnesses
                    assert actual["pid"] != witness["pid"]
                    assert actual["pgid"] == witness["pgid"] == witness["pid"]
                    assert dispatch_process.alive(witness)
                    assert same_argv(dispatch_process.native_argv(witness["pid"]), witness["argv"])
                    connection.sendall(b"G")
                completed = result.result(timeout=3)
    assert completed.returncode == 0
    assert completed.stdout == "done\n"
    assert not dispatch_process.alive(witness)


@pytest.mark.parametrize("termination_signal", [signal.SIGTERM, signal.SIGKILL])
def test_supervisor_preserves_payload_signal_result(tmp_path, termination_signal):
    command = [
        sys.executable,
        "-c",
        "import os,sys; os.kill(os.getpid(), int(sys.argv[1]))",
        str(termination_signal),
        RUN_ID,
    ]
    witnesses = []
    result = _manager(tmp_path, witnesses.append).process(RUN_ID, command, timeout=3)
    assert result.returncode == -termination_signal
    assert result.stdout == result.stderr == ""
    (witness,) = witnesses
    assert not dispatch_process.alive(witness)
