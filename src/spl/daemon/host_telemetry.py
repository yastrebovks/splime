"""Local host readings. Estimates/unknowns are not capacity or hard enforcement."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import time
from typing import Any

GIB = 1 << 30
MIB = 1 << 20


def command(args: list[str]) -> str | None:
    try:
        result = subprocess.run(args, capture_output=True, timeout=2, check=False, env={**os.environ, "LC_ALL": "C"})
        return result.stdout.decode().strip() if result.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        return None


def reading(value: int | str | None, unit: str, source: str, *, kind: str = "measured") -> dict[str, Any]:
    return {
        "value": value,
        "unit": unit,
        "source": source,
        "kind": kind if value is not None else "unknown",
        "confidence": "medium" if kind == "estimated" else "high" if value is not None else "unknown",
    }


def inventory(path: Path) -> dict[str, Any]:
    sampled = time.time()
    system, arch = platform.system(), platform.machine()
    physical = None
    available = None
    swap = None
    cpu = os.cpu_count()
    unified: bool | None = None
    available_source = "vm_stat.free+inactive"
    source = "unsupported_platform"
    if system == "Darwin":
        raw = command(["/usr/sbin/sysctl", "-n", "hw.memsize"])
        physical = int(raw) if raw and raw.isdigit() else None
        source = "sysctl.hw.memsize"
        unified = True if arch == "arm64" else None
        vm = command(["/usr/bin/vm_stat"])
        if vm:
            page = re.search(r"page size of (\d+) bytes", vm)
            free = re.search(r"Pages free:\s+(\d+)", vm)
            inactive = re.search(r"Pages inactive:\s+(\d+)", vm)
            if page and free and inactive:
                # vm_stat prints free_count - speculative_count. Restore the
                # disjoint speculative pages once to match Mach/psutil free.
                # https://github.com/apple-oss-distributions/system_cmds/blob/main/vm_stat/vm_stat.c
                speculative = re.search(r"Pages speculative:\s+(\d+)", vm)
                purgeable = re.search(r"Pages purgeable:\s+(\d+)", vm)
                reclaimable = max(int(inactive[1]), int(purgeable[1])) if purgeable else int(inactive[1])
                available = (int(free[1]) + (int(speculative[1]) if speculative else 0) + reclaimable) * int(page[1])
                if physical is not None:
                    available = min(physical, available)
                if purgeable:
                    available_source = "vm_stat.free+max(inactive,purgeable)"
                if speculative:
                    available_source = available_source.replace("vm_stat.free", "vm_stat.free+speculative")
        swap_raw = command(["/usr/sbin/sysctl", "-n", "vm.swapusage"])
        match = re.search(r"used = ([\d.]+)M", swap_raw or "")
        swap = int(float(match[1]) * MIB) if match else None
    elif system == "Linux":
        try:
            mem = Path("/proc/meminfo").read_text()

            def field(name: str) -> int | None:
                match = re.search(r"^" + name + r":\s+(\d+) kB", mem, re.M)
                return int(match[1]) * 1024 if match else None

            physical, available = field("MemTotal"), field("MemAvailable")
            total_swap, free_swap = field("SwapTotal"), field("SwapFree")
            swap = total_swap - free_swap if total_swap is not None and free_swap is not None else None
            source = "/proc/meminfo"
        except OSError:
            pass
    disk = shutil.disk_usage(path)
    process_rows = command(["/bin/ps", "-axo", "pid="])
    process_count = (
        len(process_rows.split()) if process_rows and all(p.isdigit() for p in process_rows.split()) else None
    )
    try:
        cpu_load = round(os.getloadavg()[0] * 1000)
    except (OSError, AttributeError):
        cpu_load = None
    hardware = {
        "os": system,
        "arch": arch,
        "physical_memory_bytes": physical,
        "logical_cpus": cpu,
        "unified_memory": unified,
    }
    hardware_id = hashlib.sha256(str(sorted(hardware.items())).encode()).hexdigest()
    return {
        "schema_version": 1,
        "hardware_id": hardware_id,
        "sampled_at": sampled,
        "max_age_seconds": 5,
        "hardware": hardware,
        "accelerator": {
            "cpu": "supported",
            "metal": "unknown" if system == "Darwin" and arch == "arm64" else "unsupported",
            "cuda": "unknown",
            "unknown": "unknown",
        },
        "readings": {
            "physical_memory": reading(physical, "bytes", source),
            "available_memory": reading(
                available,
                "bytes",
                available_source if system == "Darwin" else source,
                kind="estimated" if system == "Darwin" else "measured",
            ),
            "swap_used": reading(swap, "bytes", "sysctl.vm.swapusage" if system == "Darwin" else source),
            "memory_pressure": reading(None, "state", "not_qualified"),
            "logical_cpus": reading(cpu, "count", "os.cpu_count"),
            "cpu_load_1m": reading(cpu_load, "milliload", "os.getloadavg"),
            "host_process_count": reading(process_count, "count", "ps.pid"),
            "observed_managed_disk": reading(None, "bytes", "not_measured"),
            "disk_free": reading(disk.free, "bytes", "statvfs"),
            "disk_total": reading(disk.total, "bytes", "statvfs"),
        },
        "enforcement": {
            "native": {
                "memory": "admission_monitoring",
                "cpu_share": "admission_monitoring",
                "processes": "admission_monitoring",
                "disk_aggregate": "admission_monitoring",
                "per_file_bytes": "rlimit_available_requires_profile_qualification",
                "cpu_time_seconds": "rlimit_available_requires_profile_qualification",
                "security_sandbox": "unavailable",
            },
            "docker": {"available": False, "reason": "managed_backend_not_qualified"},
            "metal": {"available": False, "reason": "inference_stage07_not_implemented"},
        },
    }
