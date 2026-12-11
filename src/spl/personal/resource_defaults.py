"""Initial Personal presets. Admission still rechecks actual availability."""

import os
import platform
import subprocess

GIB = 1 << 30


def cpu_tiers():
    """Use macOS performance tiers (including Super), otherwise usable CPUs.

    Never mistake the fastest tier for the whole performance cluster. Unknown
    tier names fall back to the usable CPU count instead of guessing.
    """
    fallback = os.cpu_count() or 1
    if hasattr(os, "sched_getaffinity"):
        try:
            fallback = len(os.sched_getaffinity(0)) or fallback
        except OSError:
            pass
    if platform.system() == "Darwin":
        try:
            count = subprocess.run(
                ["/usr/sbin/sysctl", "-n", "hw.nperflevels"], capture_output=True, text=True, timeout=2, check=True
            )
            levels = int(count.stdout.strip())
            if not 1 <= levels <= 8:
                return dict(performance=None, efficiency=None, usable=fallback, known=False)
            keys = [f"hw.perflevel{i}.{field}" for i in range(levels) for field in ("name", "physicalcpu")]
            result = subprocess.run(["/usr/sbin/sysctl", *keys], capture_output=True, text=True, timeout=2, check=True)
            values = dict(line.split(": ", 1) for line in result.stdout.strip().splitlines())
            names = [values[f"hw.perflevel{i}.name"].strip().lower() for i in range(levels)]
            if all(name in {"performance", "super", "efficiency"} for name in names):
                cores = sum(
                    int(values[f"hw.perflevel{i}.physicalcpu"])
                    for i, name in enumerate(names)
                    if name in {"performance", "super"}
                )
                if 1 <= cores <= fallback:
                    efficiency = sum(
                        int(values[f"hw.perflevel{i}.physicalcpu"])
                        for i, name in enumerate(names)
                        if name == "efficiency"
                    )
                    return dict(performance=cores, efficiency=efficiency, usable=fallback, known=True)
        except (OSError, subprocess.SubprocessError, ValueError, KeyError):
            pass
    return dict(performance=None, efficiency=None, usable=fallback, known=False)


def performance_cores():
    tiers = cpu_tiers()
    return tiers["performance"] or tiers["usable"]


def catalog_memory():
    """Compatibility baseline; catalog additions never affect a preset."""
    return 4 * GIB


def presets(sample, *, cores=None, selected=()):
    hardware = sample["hardware"]
    physical = hardware.get("physical_memory_bytes")
    available = sample["readings"]["available_memory"]["value"]
    logical = hardware.get("logical_cpus") or 1
    cores = max(1, min(cores if cores is not None else performance_cores(), logical, 256))
    reserve = min(physical // 2, max(2 * GIB, int(physical * 0.15))) if physical else GIB
    headroom = min(physical - reserve, max(0, available)) if physical and available is not None else GIB
    # Unknown capacity stays unknown; the macOS reading is an explicit estimate.
    room = max(1 << 20, headroom)
    target = max(catalog_memory(), sum(selected))
    result = {}
    for name, memory, threads in [
        ("low", min(target // 2, 2 * GIB), max(1, cores // 2)),
        ("balanced", max(target, int((physical - reserve if physical else room) * 0.60)), cores),
        ("high", max(target, int((physical - reserve if physical else room) * 0.85)), cores),
    ]:
        planned = max(1 << 20, min(memory, room))
        if planned >= GIB:
            planned = min(
                (int(room) // GIB) * GIB,
                max(((int(target) + GIB - 1) // GIB) * GIB if name != "low" else 0, (int(planned) // GIB) * GIB),
            )
        result[name] = dict(
            memory_cap_bytes=planned,
            os_reserve_bytes=reserve,
            # Model threads and the existing staging I/O owner overlap.
            # This admission budget includes both; it is not an OS cap.
            cpu_millicores=threads * 1000 + 100,
            processes=32,
            disk_reserve_bytes=GIB,
            model_cpu_threads=threads,
            gpu_use="auto",
            gpu_layers=-1,
            model_storage_quota_bytes=64 * GIB,
            model_context_tokens=4096,
            model_slots=1,
            model_resident_limit=0,
        )
    return result


def initial_limits(sample):
    return presets(sample)["balanced"]
