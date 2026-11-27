"""Actual read-only native observations; no reservation, purge, policy edit or signal."""

from __future__ import annotations

import os
import platform
import re
import resource
import subprocess
from pathlib import Path
from typing import Any

from .core import require
from .workspace import anchor


def inspect(parent: Path, needed_disk: int, os_reserve: int = 4294967296) -> dict[str, Any]:
    require(
        type(needed_disk) is int
        and 0 <= needed_disk <= 2**31
        and type(os_reserve) is int
        and os_reserve >= 0,
        "PREFLIGHT_POLICY",
    )
    available = None
    method = "unsupported"
    if platform.system() == "Darwin":
        try:
            proc = subprocess.run(["/usr/bin/vm_stat"], capture_output=True, text=True, timeout=2, check=True)
            raw = proc.stdout
        except (OSError, subprocess.SubprocessError):
            raw = ""
        page = re.search(r"page size of (\d+) bytes", raw)
        vals = dict(re.findall(r"^(Pages [^:]+):\s+(\d+)\.", raw, re.M))
        if page and all(k in vals for k in ("Pages free", "Pages speculative")):
            available = int(page[1]) * sum(int(vals[k]) for k in ("Pages free", "Pages speculative"))
            method = (
                "native vm_stat free+speculative; estimated, same conservative inputs as Host05; not grant"
            )
    elif platform.system() == "Linux":
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                available = int(line.split()[1]) * 1024
                method = "native proc MemAvailable; advisory"
    fd = anchor(parent)
    try:
        v = os.fstatvfs(fd)
    finally:
        os.close(fd)
    free = v.f_bavail * v.f_frsize
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    rss *= 1 if platform.system() == "Darwin" else 1024
    incremental = 134217728
    return {
        "os": platform.system(),
        "arch": platform.machine(),
        "pid": os.getpid(),
        "memory_available_bytes": available,
        "memory_method": method,
        "controller_peak_rss_bytes": rss,
        "incremental_memory_budget_bytes": incremental,
        "os_reserve_bytes": os_reserve,
        "test_policy_conditioned": os_reserve != 4294967296,
        "disk_available_bytes": free,
        "disk_block_bytes": v.f_frsize,
        "disk_reserve_bytes": 1073741824,
        "needed_disk_logical_bytes": needed_disk,
        "memory_status": "PASS"
        if available is not None and available >= os_reserve + incremental
        else "BLOCKED",
        "disk_status": "PASS" if free >= 1073741824 + needed_disk else "BLOCKED",
        "concurrency": 1,
        "host_admission": "NOT_GRANTED_READ_ONLY_OBSERVATION",
        "strict_host_total": "NOT_RUN",
        "production_payload_budget": 0,
    }
