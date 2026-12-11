#!/usr/bin/env python3
"""Crash recovery against disposable process witnesses and the real owner API."""

import json
from pathlib import Path
import os
import signal
import subprocess
import sys
import time

from support import Personal, main, wait
from task_models_support import note
from spl.personal.local_python.supervisor import OwnedProcess
from spl.personal.local_python.environment import write_json


def checkpoint(app, process):
    write_json(
        app.home / "local-ai/runtime.json",
        {
            "state": "loaded",
            "profile_id": "qwen3.5-4b",
            "memory_bytes": 32 << 20,
            "threads": 1,
            "context_tokens": 4096,
            "backend": "CPU",
            "idle_seconds": 3600,
            "last_used": time.monotonic(),
            "process_identity": process.identity,
            "process_directory": str(process.directory),
            "exit_confirmed": False,
        },
    )


def check():
    cases = [
        "tests/personal/test_memory_admission.py::test_linux_pressure_is_sustained_or_immediately_low_available_memory",
        "tests/personal/test_runtime_recovery.py::test_linux_guard_policy_with_injected_kernel_interfaces",
        "tests/personal/test_runtime_recovery.py::test_mismatched_live_command_is_not_signalled_and_resources_stay_held",
        "tests/personal/test_runtime_recovery.py::test_concurrent_graceful_and_force_close_claim_owner_fd_once",
        "tests/personal/test_runtime_recovery.py::test_native_output_is_private_bounded_and_not_a_log",
        "tests/personal/test_runtime_recovery.py::test_native_engine_sigkill_has_unknown_cause_and_positive_end",
        "tests/personal/test_runtime_recovery.py::test_owner_force_stop_includes_native_tasks_but_live_thread_keeps_hold",
        "tests/personal/test_runtime_recovery.py::test_loaded_idle_model_death_releases_memory_without_idle_timeout",
        "tests/personal/test_task_docker.py::test_docker_oom_reason_uses_bounded_worker_error_and_exact_end_fact",
        "tests/personal/test_task_docker.py::test_setup_cannot_release_hold_when_only_docker_bridge_has_ended",
        "tests/personal/test_task_docker.py::test_resident_relay_engine_death_stops_bridge_without_claiming_container_end",
        "tests/personal/test_task_docker.py::test_resident_docker_oom_reason_does_not_replace_container_end_or_owner_cancel",
    ]
    subprocess.run(
        [sys.executable, "-m", "pytest", "-o", "pythonpath=", "-q", *cases],
        cwd=Path(__file__).resolve().parents[2],
        check=True,
    )
    with Personal() as app:
        # Whole-session kill: no supervisor status can be relied upon.
        app.stop()
        folder = app.home / "local-ai/process-gp81-crash"
        ready = app.root / "model-ready"
        command = [
            sys.executable,
            "-c",
            f"from pathlib import Path;import time;Path({str(ready)!r}).touch();time.sleep(60)",
        ]
        process = OwnedProcess(folder, command, timeout=90, stop_grace=1)
        try:
            wait(ready.exists, bool, seconds=5)
            witness = json.loads((folder / "worker-identity.json").read_text())
            app.start()
            checkpoint(app, process)
            app.stop(crash=True)
            process.process.kill()
            process.process.wait(timeout=5)
            os.kill(witness["pid"], signal.SIGKILL)
            started = time.monotonic()
            app.start()
            runtime = wait(lambda: app.request("/local-ai/runtime"), lambda r: r["exit_confirmed"], seconds=5)
            release_seconds = time.monotonic() - started
            assert release_seconds <= 5
            assert runtime["reservation"]["memory_bytes"] == 0
            assert json.loads((folder / "status.json").read_text())["exit_confirmed_by"] == "os_scan"
            notice = app.request("/experience/recovery")
            assert notice and notice["models"][0]["profile_id"] == "qwen3.5-4b"
            assert notice["cleanup"][0]["end_confirmed"]
            app.request("/experience/recovery/dismiss", {})
            assert app.request("/experience/recovery") is None
        finally:
            assert process.close(force=True)
        # Orphan with complete witness: the owner cleans it on startup.
        app.stop()
        ready.unlink()
        process = OwnedProcess(app.home / "local-ai/process-gp81-orphan", command, timeout=90, stop_grace=1)
        try:
            wait(ready.exists, bool, seconds=5)
            checkpoint(app, process)
            process.process.kill()
            process.process.wait(timeout=5)
            app.start()
            runtime = wait(lambda: app.request("/local-ai/runtime"), lambda r: r["exit_confirmed"], seconds=5)
            assert runtime["reservation"]["memory_bytes"] == 0
        finally:
            assert process.close(force=True)
        # SIGHUP goes through the normal owner shutdown, with no crash banner.
        app.proc.send_signal(signal.SIGHUP)
        assert app.proc.wait(timeout=10) == 0
        app.start()
        assert app.request("/experience/recovery") is None
        app.stop()
        repaired = subprocess.run(
            [sys.executable, "-m", "spl.personal.launcher", "--home", str(app.home), "repair-runtime"],
            env=app.env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert repaired.returncode == 0 and "unloaded" in repaired.stdout
        note(
            81,
            {
                "whole_session_kill": "PASS",
                "orphan_cleanup": "PASS",
                "os_scan_positive_end": "PASS",
                "restart_release_seconds": round(release_seconds, 3),
                "crash_banner": "PASS",
                "sighup_clean_shutdown": "PASS",
                "repair_runtime": "PASS",
                "native_task_force_private_output_and_sigkill_unknown_cause": "PASS",
                "docker_setup_end_and_oom": "injected PASS",
                "linux_pressure_and_kernel_interfaces": "injected PASS",
                "linux": "Injected kernel interfaces and memory-pressure tests; hardware acceptance is manual.",
            },
        )


if __name__ == "__main__":
    main(81, check)
