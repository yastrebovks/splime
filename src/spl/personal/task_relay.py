"""Container PID 1: bounded JSON-lines over Docker attach, never a public port."""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import urllib.request

LIMIT = 16 << 20
_lock = threading.Lock()
_process = None


def send(value):
    with _lock:
        sys.stdout.write(json.dumps(value, separators=(",", ":")) + "\n")
        sys.stdout.flush()


def run(value):
    global _process
    try:
        command = value["command"]
        if (
            not isinstance(command, list)
            or not command
            or not command[0].startswith(("/opt/splime/engine/", "/opt/splime/media/bin/python"))
            or any(not isinstance(a, str) or len(a) > 65536 for a in command)
        ):
            raise ValueError("invalid command")
        output = Path("/outputs/engine-result.txt")
        with output.open("wb") as out:
            _process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                start_new_session=True,
                cwd="/outputs",
                env={
                    k: v
                    for k, v in os.environ.items()
                    if k in {"PATH", "HOME", "LANG", "LD_LIBRARY_PATH", "CUDA_VISIBLE_DEVICES"}
                },
            )
            code = _process.wait()
        send({"id": value["id"], "type": "end", "returncode": code})
    except (OSError, ValueError, KeyError):
        send({"id": value.get("id"), "type": "error", "code": "runtime_unavailable"})
    finally:
        _process = None


def main():
    worker = None
    while True:
        line = sys.stdin.buffer.readline(LIMIT + 1)
        if not line:
            break
        if len(line) > LIMIT:
            send({"type": "error", "code": "task_input_too_large"})
            break
        try:
            value = json.loads(line)
            if not isinstance(value, dict):
                raise ValueError
            if value.get("method") == "cancel":
                if _process and _process.poll() is None:
                    os.killpg(_process.pid, signal.SIGTERM)
            elif value.get("method") == "run" and not (worker and worker.is_alive()):
                worker = threading.Thread(target=run, args=(value,))
                worker.start()
            else:
                send({"id": value.get("id"), "type": "error", "code": "runtime_busy"})
        except (ValueError, OSError, KeyError):
            send({"type": "error", "code": "task_unsupported_input"})
    if _process and _process.poll() is None:
        os.killpg(_process.pid, signal.SIGKILL)
    if worker:
        worker.join(3)


if __name__ == "__main__":
    main()
