"""Crash/Stop acceptance uses short owned scripts, never model weights."""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import psutil
import pytest
from .test_local_python import python_service as python_service

from spl.personal.local_python.environment import write_json
from spl.personal.local_python.supervisor import OwnedProcess
from spl.personal.model_pool import RecoveredProcess
from spl.personal.runtime_recovery import confirm_end, matches_worker
from spl.personal.local_python.process_guard import kernel_birth, process_metadata


def wait_for(predicate, seconds=5):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.025)
    raise AssertionError("Owned test process did not reach its checkpoint")


def launch(tmp_path, *, delay=0):
    ready = tmp_path / "ready"
    command = [
        sys.executable,
        "-c",
        f"import signal,time;from pathlib import Path;"
        f"signal.signal(signal.SIGTERM,lambda *_:(time.sleep({delay}),exit(0)));"
        f"Path({str(ready)!r}).touch();time.sleep(60)",
    ]
    process = OwnedProcess(tmp_path / "owned", command, timeout=90, stop_grace=max(1, delay + 1))
    wait_for(ready.exists)
    witness = json.loads((process.directory / "worker-identity.json").read_text())
    return process, witness


def worker_identity_diagnostic(witness):
    """Read-only assertion details; never authority to signal a process."""
    observed = {"pid": witness["pid"]}
    try:
        process = psutil.Process(witness["pid"])
    except (psutil.NoSuchProcess, psutil.AccessDenied) as error:
        observed["process_error"] = type(error).__name__
    else:
        for name, read in (
            ("status", process.status),
            ("started_at", process.create_time),
            ("kernel_started_at", lambda: kernel_birth(process)),
            ("executable", process.exe),
            ("command", process.cmdline),
        ):
            try:
                observed[name] = read()
            except (psutil.NoSuchProcess, psutil.AccessDenied) as error:
                observed[name + "_error"] = type(error).__name__
    try:
        observed["pgid"] = os.getpgid(witness["pid"])
    except (ProcessLookupError, PermissionError) as error:
        observed["pgid_error"] = type(error).__name__
    return {"witness": witness, "observed": observed}


def test_missing_supervisor_status_is_repaired_by_os_scan_in_current_session(tmp_path):
    process, witness = launch(tmp_path)
    try:
        os.kill(witness["pid"], signal.SIGKILL)
        process.process.kill()
        process.process.wait(timeout=5)
        wait_for(process.ended)
        proof = process.status()
        assert proof["exit_confirmed"] and proof["exit_confirmed_by"] == "os_scan"
        assert RecoveredProcess(process.directory, process.identity).ended()
    finally:
        assert process.close(force=True)


def test_live_orphan_with_full_identity_is_reaped_without_replaying(tmp_path):
    process, witness = launch(tmp_path)
    try:
        assert matches_worker(witness), worker_identity_diagnostic(witness)
        process.process.kill()
        process.process.wait(timeout=5)
        wait_for(RecoveredProcess(process.directory, process.identity).ended)
        assert process.status()["exit_confirmed"]
        assert not psutil.pid_exists(witness["pid"]) or psutil.Process(witness["pid"]).status() == psutil.STATUS_ZOMBIE
    finally:
        assert process.close(force=True)


def test_kernel_identity_survives_different_psutil_clock_caches(tmp_path, monkeypatch):
    from spl.personal.runtime_recovery import process_state

    process, witness = launch(tmp_path)
    try:
        assert witness["kernel_started_at"] == kernel_birth(psutil.Process(witness["pid"]))
        persisted = json.loads((process.directory / "identity.json").read_text())
        assert persisted["kernel_started_at"] == process.identity["kernel_started_at"]
        status = wait_for(lambda: process.status() if "worker_kernel_started_at" in process.status() else None)
        assert status["worker_kernel_started_at"] == witness["kernel_started_at"]
        with monkeypatch.context() as change:
            backend = psutil._psplatform
            if hasattr(backend, "INIT_BOOT_TIME"):
                # Simulate an old importer versus a fresh guard. No OS clock
                # changes: only psutil's process-local adjustment cache differs.
                boot = backend.boot_time()
                change.setattr(backend, "boot_time", lambda: boot)
                change.setattr(backend, "INIT_BOOT_TIME", boot)
                before = process_metadata(psutil.Process(witness["pid"]))
                change.setattr(backend, "INIT_BOOT_TIME", boot + 1)
            else:
                before = process_metadata(psutil.Process(witness["pid"]))
                original = psutil.Process.create_time
                change.setattr(psutil.Process, "create_time", lambda self: original(self) + 1)
            shifted = process_metadata(psutil.Process(witness["pid"]))
            assert shifted["started_at"] == before["started_at"] + 1
            assert shifted["kernel_started_at"] == before["kernel_started_at"]
            assert process_state(before) == "alive" and process_state(shifted) == "alive"
            assert process_state(process.identity) == "alive" and matches_worker(witness)
            # Existing records keep exact old semantics, without a tolerance.
            legacy = {key: before[key] for key in ("pid", "started_at")}
            assert process_state(legacy) == "absent"
            for changed in (
                {**witness, "kernel_started_at": witness["kernel_started_at"] + 1},
                {**witness, "pid": process.process.pid},
                {**witness, "pgid": witness["pgid"] + 1},
                {**witness, "executable": witness["executable"] + "-different"},
                {**witness, "command": [*witness["command"], "different-argument"]},
            ):
                assert not matches_worker(changed)
            assert process.process.poll() is None
    finally:
        assert process.close(force=True)


def test_unavailable_kernel_identity_is_unproven_without_legacy_fallback(monkeypatch):
    from types import SimpleNamespace
    from spl.personal.runtime_recovery import process_state

    fake = SimpleNamespace(pid=42, create_time=lambda: 123.0, status=lambda: psutil.STATUS_SLEEPING)
    proof = process_metadata(fake)
    assert proof == {"pid": 42, "started_at": 123.0, "kernel_started_at": None}
    monkeypatch.setattr(psutil, "Process", lambda pid: fake)
    assert process_state(proof) == "unproven"
    # A legacy test double remains supported only by the explicit legacy path.
    assert process_state({"pid": 42, "started_at": 123.0}) == "alive"


@pytest.mark.parametrize("identity", [(99, 123.0), (42, None), (42, float("nan")), (42, float("inf")), (42, True)])
def test_invalid_kernel_identity_cannot_authorize_process_ownership(identity):
    from types import SimpleNamespace

    fake = SimpleNamespace(pid=42, _get_ident=lambda: identity)
    assert kernel_birth(fake) is None


def test_mismatched_live_command_is_not_signalled_and_resources_stay_held(tmp_path):
    child = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(60)"], start_new_session=True)
    witness = {
        "pid": child.pid,
        "started_at": psutil.Process(child.pid).create_time(),
        "pgid": child.pid,
        "executable": psutil.Process(child.pid).exe(),
        "command": ["different-command"],
    }
    # An exited supervisor identity, independently attributable to this fixture.
    supervisor = subprocess.Popen([sys.executable, "-c", "pass"])
    identity = {"pid": supervisor.pid, "started_at": psutil.Process(supervisor.pid).create_time()}
    supervisor.wait(timeout=5)
    write_json(tmp_path / "worker-identity.json", witness)
    try:
        assert not confirm_end(tmp_path, identity, clean_orphan=True)
        assert child.poll() is None
        changed = {**witness, "started_at": witness["started_at"] - 10}
        assert not matches_worker(changed)
        assert not (tmp_path / "status.json").exists()
    finally:
        child.kill()
        child.wait(timeout=5)


def test_delayed_graceful_stop_waits_for_positive_end(tmp_path):
    process, witness = launch(tmp_path, delay=10)
    started = time.monotonic()
    try:
        assert process.close()
        assert 10 <= time.monotonic() - started <= 30
        assert process.status()["exit_confirmed"]
    finally:
        assert process.close(force=True)


def test_force_stop_does_not_wait_for_a_slow_term_handler(tmp_path):
    process, witness = launch(tmp_path, delay=10)
    started = time.monotonic()
    try:
        assert process.close(force=True)
        assert time.monotonic() - started < 5
    finally:
        assert process.close(force=True)


def test_concurrent_graceful_and_force_close_claim_owner_fd_once(tmp_path, monkeypatch):
    from threading import Thread

    process, _ = launch(tmp_path, delay=10)
    fd = process.owner_fd
    closed = []
    results = []
    original = os.close

    def close(value):
        if value == fd:
            closed.append(value)
            time.sleep(0.05)
        return original(value)

    monkeypatch.setattr(os, "close", close)
    graceful = Thread(target=lambda: results.append(process.close()))
    try:
        graceful.start()
        wait_for(lambda: (process.directory / "cancel").exists())
        started = time.monotonic()
        assert process.close(force=True)
        graceful.join(3)
        assert not graceful.is_alive() and results == [True] and closed == [fd]
        assert time.monotonic() - started < 3 and process.status()["exit_confirmed"]
    finally:
        assert process.close(force=True)
        graceful.join(3)


@pytest.mark.parametrize("oversized", [False, True])
def test_native_output_is_private_bounded_and_not_a_log(tmp_path, oversized):
    output = tmp_path / "native.txt"
    size = (8 << 20) + 4096 if oversized else 100000
    process = OwnedProcess(
        tmp_path / "owned",
        [sys.executable, "-c", f'import os;os.write(1,b"x"*{size});os.write(2,b"private stderr")'],
        stdout_path=output,
    )
    try:
        process.process.wait(timeout=10)
        assert process.ended() and output.stat().st_size == min(size, 8 << 20)
        assert not (process.directory / "stdout.log").exists() and not (process.directory / "stderr.log").exists()
        assert process.status()["state"] == ("failed" if oversized else "succeeded")
        if oversized:
            assert process.status()["error"]["type"] == "runtime_invalid_output"
    finally:
        assert process.close(force=True)


def test_native_engine_sigkill_has_unknown_cause_and_positive_end(tmp_path):
    output = tmp_path / "native.txt"
    process = OwnedProcess(
        tmp_path / "owned",
        [sys.executable, "-c", "import os,signal;os.kill(os.getpid(),signal.SIGKILL)"],
        stdout_path=output,
    )
    try:
        process.process.wait(timeout=10)
        assert process.ended() and process.status()["error"]["type"] == "runtime_killed"
        assert "cause is not confirmed" in process.status()["error"]["message"]
    finally:
        assert process.close(force=True)


def test_owner_force_stop_includes_native_tasks_but_live_thread_keeps_hold(python_service, tmp_path):
    from threading import Event, Thread
    from spl.personal.database import encode

    process, _ = launch(tmp_path, delay=10)
    service = python_service.service
    tasks = service.task_models
    entity = "native-force-fixture"
    release = Event()
    thread = Thread(target=release.wait, daemon=True)
    thread.start()
    row = {
        "id": entity,
        "name": "Transcribe",
        "task": "asr.transcribe",
        "profile_id": "whisper-base",
        "state": "running",
        "end_confirmed": False,
        "exit_confirmed": False,
        "dispatched": True,
        "process_directory": str(process.directory),
        "process_identity": process.identity,
        "hold": {"memory_bytes": 32 << 20},
    }
    with service.store.transaction() as conn:
        conn.execute("INSERT INTO task_model_runs VALUES(?,?,?)", (entity, entity, encode(row)))
    tasks.holds[entity] = row["hold"]
    tasks.processes[entity] = process
    tasks.cancels[entity] = Event()
    tasks.threads[entity] = thread
    try:
        result = service.local_ai.force_stop("whisper-base")
        assert process.ended() and not result["exit_confirmed"] and result["task_runs"][0]["id"] == entity
        assert not tasks.status(entity)["end_confirmed"] and entity in tasks.holds
        release.set()
        thread.join(3)
        assert tasks.cancel(entity, force=True)["end_confirmed"] and entity not in tasks.holds
    finally:
        release.set()
        thread.join(3)
        assert process.close(force=True)
        tasks.cancel(entity, force=True)


def test_no_worker_witness_is_never_an_assumption_of_end(tmp_path):
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    identity = {"pid": child.pid, "started_at": psutil.Process(child.pid).create_time()}
    child.wait(timeout=5)
    assert not confirm_end(tmp_path, identity, clean_orphan=True)


def test_linux_guard_policy_with_injected_kernel_interfaces(monkeypatch):
    from spl.personal.local_python import process_guard

    calls = []
    monkeypatch.setattr(process_guard.sys, "platform", "linux")
    monkeypatch.setattr(
        process_guard.ctypes,
        "CDLL",
        lambda *a, **k: type("Lib", (), {"prctl": lambda self, *args: calls.append(args) or 0})(),
    )
    monkeypatch.setattr(process_guard.os, "getppid", lambda: 123)
    monkeypatch.setattr(process_guard.Path, "write_text", lambda self, value: calls.append((str(self), value)))
    process_guard.configure_linux(123)
    assert calls == [(1, signal.SIGKILL, 0, 0, 0), ("/proc/self/oom_score_adj", "1000")]


def test_session_marker_explains_crash_and_clean_shutdown_has_no_banner(tmp_path):
    from spl.personal.runtime_session import RuntimeSession

    first = RuntimeSession(tmp_path)
    second = RuntimeSession(tmp_path)
    assert second.notice["id"] == first.record["id"] and "possible out-of-memory" in second.notice["reason"]
    second.dismiss()
    assert second.notice is None
    second.close()
    third = RuntimeSession(tmp_path)
    assert third.notice is None
    third.close()


def test_current_owned_unknown_runtime_is_rechecked_without_restart(python_service, tmp_path):
    owner = python_service.service.local_ai
    process, witness = launch(tmp_path)
    owner.server = process
    owner.bound_profile = "qwen3.5-4b"
    owner.loaded = {
        "profile_id": "qwen3.5-4b",
        "state": "unknown",
        "memory_bytes": 32 << 20,
        "threads": 1,
        "process_identity": process.identity,
    }
    owner.slots = [{"busy": True, "namespace": None}]
    try:
        process.process.kill()
        process.process.wait(timeout=5)
        os.kill(witness["pid"], signal.SIGKILL)
        owner.maintenance.set()
        wait_for(lambda: owner.runtime()["exit_confirmed"])
        assert owner.reservation()["memory_bytes"] == 0 and owner.slots == []
    finally:
        assert process.close(force=True)
        owner.server = owner.loaded = None
        owner.slots = []


def test_loaded_idle_model_death_releases_memory_without_idle_timeout(python_service, tmp_path):
    owner = python_service.service.local_ai
    process, witness = launch(tmp_path)
    owner.server = process
    owner.bound_profile = "qwen3.5-4b"
    owner.loaded = {
        "profile_id": "qwen3.5-4b",
        "state": "loaded",
        "memory_bytes": 32 << 20,
        "threads": 1,
        "process_identity": process.identity,
        "last_used": time.monotonic(),
        "idle_seconds": 3600,
    }
    owner.slots = [{"busy": False, "namespace": None}]
    try:
        os.kill(witness["pid"], signal.SIGKILL)
        owner.maintenance.set()
        wait_for(lambda: owner.runtime()["exit_confirmed"], seconds=3)
        assert owner.reservation()["memory_bytes"] == 0
        assert owner.last_runtime.get("error_code") != "system_out_of_memory"
    finally:
        assert process.close(force=True)
        owner.server = owner.loaded = None
        owner.slots = []


def test_linux_crash_reason_uses_bounded_journal_metadata_without_raw_logs(monkeypatch):
    from spl.personal import runtime_session
    from types import SimpleNamespace

    calls = []
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/journalctl")

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(returncode=0, stdout=b"systemd-oomd: Killed private-command due to memory pressure")

    monkeypatch.setattr("subprocess.run", run)
    result = runtime_session.oom_evidence(1)
    assert result == ["user journal / systemd-oomd", "kernel journal"]
    assert all(c[1]["timeout"] == 1 and "--lines=20" in c[0] for c in calls)
    assert "private-command" not in str(result)
