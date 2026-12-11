"""Linux memory-pressure guard and optional user scopes; no idle monitor."""

import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

from .local_python.service import PythonFailure

PRESSURE_MESSAGE = "System memory pressure. The model was stopped to protect Personal. Use GPU, reduce context, choose a smaller model, or close other apps."


def pressure_sample():
    if sys.platform != "linux":
        return None
    try:
        memory = {
            line.split(":", 1)[0]: int(line.split()[1]) * 1024
            for line in Path("/proc/meminfo").read_text().splitlines()
            if line.startswith(("MemTotal:", "MemAvailable:"))
        }
        psi = {
            m[1]: float(m[2])
            for m in re.finditer(r"^(some|full) avg10=([0-9.]+)", Path("/proc/pressure/memory").read_text(), re.M)
        }
        return {
            "total": memory["MemTotal"],
            "available": memory["MemAvailable"],
            "some": psi.get("some", 0),
            "full": psi.get("full", 0),
        }
    except (OSError, ValueError, KeyError):
        return None


class MemoryPressure:
    def __init__(self, *, sample=None, clock=None):
        self.sample = sample or pressure_sample
        self.clock = clock or time.monotonic
        self.checked = -1.0
        self.since = None
        self.reason = None

    def stop_requested(self):
        now = self.clock()
        if now - self.checked < 0.5:
            return self.reason is not None
        self.checked = now
        value = self.sample()
        if value is None:
            self.reason = None
            return False  # macOS uses the shared admission check.
        low = value["available"] < max(512 << 20, value["total"] // 20)
        pressure = value["some"] >= 20 or value["full"] >= 10
        if low or pressure:
            if self.since is None:
                self.since = now
            if low or now - self.since >= 2:
                self.reason = PRESSURE_MESSAGE
        else:
            self.since = None
            self.reason = None
        return self.reason is not None

    def check(self):
        if self.stop_requested():
            raise PythonFailure("system_memory_pressure", 409, PRESSURE_MESSAGE)


def attach_scope(home, *, role, memory_bytes, pid=None):
    """Move this exact PID via systemd's user D-Bus; never reparent its worker.

    Personal and model scopes are siblings in app.slice: scopes cannot contain
    other scopes. Thus oomd can select a model without selecting the terminal.
    """
    if sys.platform != "linux":
        return {"available": False, "reason": "User systemd scopes are Linux-only; admission checks remain active."}
    bus = shutil.which("busctl")
    if not bus or not Path("/run/user", str(os.getuid()), "bus").exists():
        return {"available": False, "reason": "No user systemd session; running with admission and process END checks."}
    pid = pid or os.getpid()
    key = hashlib.sha256(str(Path(home).absolute()).encode()).hexdigest()[:12]
    unit = f"splime-{role}-{key}-{pid}.scope"
    high = max(64 << 20, int(memory_bytes * 1.1))
    maximum = max(high + (64 << 20), int(memory_bytes * 1.25))
    command = [
        bus,
        "--user",
        "call",
        "org.freedesktop.systemd1",
        "/org/freedesktop/systemd1",
        "org.freedesktop.systemd1.Manager",
        "StartTransientUnit",
        "ssa(sv)a(sa(sv))",
        unit,
        "fail",
        "5",
        "PIDs",
        "au",
        "1",
        str(pid),
        "Slice",
        "s",
        "app.slice",
        "MemoryAccounting",
        "b",
        "true",
        "MemoryHigh",
        "t",
        str(high),
        "MemoryMax",
        "t",
        str(maximum),
        "0",
    ]
    try:
        result = subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return {
            "available": False,
            "reason": "User systemd scope could not be created; admission and END checks remain active.",
        }
    if result.returncode:
        return {
            "available": False,
            "reason": "User systemd rejected the scope; admission and END checks remain active.",
            "exit_code": result.returncode,
        }
    return {"available": True, "unit": unit, "memory_high_bytes": high, "memory_max_bytes": maximum}
