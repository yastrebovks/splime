"""Tiny exec trampoline: Linux parent-death/OOM policy and durable identity.

Executed by absolute package path so it also works in a prepared Python venv.
It does not spawn another process or import the Personal controller.
"""

import ctypes
import json
import math
import os
from pathlib import Path
import shutil
import signal
import sys

import psutil


def kernel_birth(process):
    """Use psutil's PID-reuse identity, without its wall-clock adjustment."""
    read = getattr(process, "_get_ident", None)
    if not callable(read):
        return None
    identity = read()
    if (
        type(identity) is not tuple
        or len(identity) != 2
        or type(identity[0]) is not int
        or identity[0] != process.pid
        or type(identity[1]) not in (int, float)
        or not math.isfinite(identity[1])
        or identity[1] < 0
    ):
        return None
    return identity[1]


def process_metadata(process):
    # started_at remains the historical public timestamp. New ownership proof
    # has an explicit, exact kernel identity; an unavailable proof stays unknown.
    return {"pid": process.pid, "started_at": process.create_time(), "kernel_started_at": kernel_birth(process)}


def configure_linux(parent):
    if sys.platform != "linux":
        return
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "PR_SET_PDEATHSIG failed")
    # Close the race in which the supervisor died before prctl was installed.
    if os.getppid() != parent:
        os.kill(os.getpid(), signal.SIGKILL)
    Path("/proc/self/oom_score_adj").write_text("1000")


def main():
    parent = int(sys.argv[1])
    directory = Path(sys.argv[2])
    command = sys.argv[3:]
    configure_linux(parent)
    if sys.platform == "linux":
        from spl.personal.linux_memory import attach_scope

        job = json.loads((directory / "job.json").read_text())
        scope = attach_scope(
            directory,
            role="model" if "server_command" in job else "worker",
            memory_bytes=job.get("memory_limit_bytes", 512 << 20),
        )
        (directory / "memory-scope.json").write_text(json.dumps(scope))
    executable = shutil.which(command[0])
    if executable is None:
        raise FileNotFoundError(command[0])
    actual_command = list(command)
    actual_executable = str(Path(executable).resolve())
    if sys.platform == "darwin" and Path(executable).samefile(sys.executable):
        # python.org's macOS launcher execs Python.app and rewrites argv[0].
        actual_executable = psutil.Process().exe()
        actual_command[0] = actual_executable
    record = {
        **process_metadata(psutil.Process()),
        "pgid": os.getpgrp(),
        "executable": actual_executable,
        "command": actual_command,
    }
    target = directory / "worker-identity.json"
    temporary = directory / "worker-identity.tmp"
    with temporary.open("w") as stream:
        os.chmod(temporary, 0o600)
        json.dump(record, stream)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, target)
    os.execvpe(command[0], command, os.environ)


if __name__ == "__main__":
    main()
