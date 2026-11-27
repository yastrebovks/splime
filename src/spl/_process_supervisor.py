"""Hold one immutable process witness until its payload tree has finished."""

from __future__ import annotations

import os
import signal
import subprocess
import sys


def main() -> int:
    # All interpreter initialization and imports precede READY. The nonce stays
    # in this supervisor's argv for its entire life; this process never execs.
    _nonce, ready_text, gate_text, *command = sys.argv[1:]
    ready_fd, gate_fd = int(ready_text), int(gate_text)
    try:
        if os.write(ready_fd, b"R") != 1:
            raise RuntimeError("short supervisor readiness write")
    finally:
        os.close(ready_fd)
    try:
        permission = os.read(gate_fd, 1)
    finally:
        os.close(gate_fd)
    if permission != b"G":
        return 125

    # Inherit the supervisor's process group and original stdio. The parent
    # owns that whole group, including the payload and any descendants.
    child = subprocess.Popen(command, close_fds=True)
    result = child.wait()
    if result < 0:
        if -result != signal.SIGKILL:
            signal.signal(-result, signal.SIG_DFL)
        os.kill(os.getpid(), -result)
    return result


if __name__ == "__main__":
    raise SystemExit(main())
