"""SIGTERM must run the same owned cleanup as the public Stop command."""

import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import psutil
from spl.personal.local_python.supervisor import OwnedProcess


def test_sigterm_closes_personal_gracefully_before_process_exit(tmp_path):
    root = tmp_path.resolve()
    home = root / "personal"
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {
        **os.environ,
        "SPL_PERSONAL_HOST_ROOT": str(root / "host"),
        "SPL_DAEMON_SECRET_BACKEND": "file",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    p = subprocess.Popen(
        [
            sys.executable,
            "-I",
            "-B",
            "-m",
            "spl.personal.launcher",
            "--home",
            str(home),
            "--port",
            str(port),
            "--reserve-bytes",
            "0",
            "serve",
        ],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 15
        while True:
            assert p.poll() is None, "Personal exited during startup"
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}", timeout=1) as r:
                    assert r.status == 200
                break
            except (urllib.error.URLError, TimeoutError):
                assert time.monotonic() < deadline, "Personal startup timed out"
                time.sleep(0.025)
        p.send_signal(signal.SIGTERM)
        assert p.wait(timeout=10) == 0, "SIGTERM bypassed graceful owner cleanup"
    finally:
        if p.poll() is None:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait(timeout=5)


def test_supervisor_reaps_its_child_when_control_storage_disappears(tmp_path):
    root = tmp_path.resolve()
    marker = root / "worker-pid"
    directory = root / "control"
    command = [
        sys.executable,
        "-c",
        f"import os,time;from pathlib import Path;Path({str(marker)!r}).write_text(str(os.getpid()));time.sleep(60)",
    ]
    owner = OwnedProcess(directory, command, timeout=90)
    worker = None
    try:
        deadline = time.monotonic() + 5
        while not marker.exists():
            assert time.monotonic() < deadline, "Owned worker did not start"
            time.sleep(0.025)
        worker = psutil.Process(int(marker.read_text()))
        birth = worker.create_time()

        def alive():
            try:
                return worker.is_running() and worker.create_time() == birth and worker.status() != psutil.STATUS_ZOMBIE
            except psutil.NoSuchProcess:
                return False

        directory.rename(root / "moved-control")
        deadline = time.monotonic() + 3
        while alive() and time.monotonic() < deadline:
            time.sleep(0.025)
        assert not alive(), "Supervisor storage failure orphaned its worker"
        assert owner.process.wait(timeout=3) != 0, "Storage loss must not be reported as successful execution"
    finally:
        if worker is not None and worker.is_running() and worker.create_time() == birth:
            worker.kill()
            worker.wait(timeout=3)
        if owner.owner_fd is not None:
            os.close(owner.owner_fd)
            owner.owner_fd = None
        owner.process.wait(timeout=5)
