"""Measure the actual optional tray separately; no model or UI fixture is fabricated."""

import json
import os
import sys
import time
import tempfile
import subprocess
import resource
from pathlib import Path
import psutil

OUT = Path(os.environ["SPL_GOLDEN_EVIDENCE"])
with tempfile.TemporaryDirectory() as directory:
    home = Path(directory).resolve()
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    started = time.monotonic()
    proc = subprocess.Popen(
        [sys.executable, "-m", "spl.personal.tray", "--home", str(home)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    peak = 0
    cpu = 0
    sample = psutil.Process(proc.pid)
    while proc.poll() is None and time.monotonic() - started < 300:
        try:
            peak = max(peak, sample.memory_info().rss)
            times = sample.cpu_times()
            cpu = times.user + times.system
        except psutil.NoSuchProcess:
            break
        time.sleep(0.01)
    steady = proc.poll() is None
    if steady:
        proc.terminate()
    output = proc.communicate(timeout=10)[0]
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    result = {
        "available": steady,
        "seconds": time.monotonic() - started,
        "peak_rss_bytes": peak,
        "cpu_seconds": after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime,
        "steady_idle": "measured for 300 seconds"
        if steady
        else "NOT_RUN: optional tray backend is unavailable; process exits with the documented notice.",
        "notice": output.strip(),
    }
    assert steady or proc.returncode == 0 and "Tray unavailable:" in output, result
    (OUT / "tray.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))
