"""Read-only, timestamped local hardware inventory. Never installs drivers."""

from datetime import datetime, timezone
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import psutil
from spl.personal.resource_defaults import cpu_tiers


def cache_directory():
    override = os.environ.get("SPL_MODEL_CACHE")
    if override:
        path = Path(override).expanduser()
        if not path.is_absolute():
            raise ValueError("SPL_MODEL_CACHE must be an absolute directory")
        return path
    system = platform.system()
    if system == "Darwin":
        return Path.home() / "Library/Caches/splime/native-models"
    if system == "Windows":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / "splime/native-models"
    return Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "splime/native-models"


def _read(command):
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=3,
            check=True,
            env={**os.environ, "LC_ALL": "C", "LANG": "C"},
        )
        return result.stdout[:32768].strip()
    except (OSError, subprocess.SubprocessError):
        return None


def available_memory(memory, system, vm_stat=None):
    available = memory.available
    purgeable = None
    method = "psutil.available"
    if system == "Darwin":
        raw = vm_stat if vm_stat is not None else _read(["/usr/bin/vm_stat"])
        page = re.search(r"page size of (\d+) bytes", raw or "")
        counts = {k: int(v) for k, v in re.findall(r"Pages (free|inactive|purgeable|speculative):\s+(\d+)", raw or "")}
        if page and {"free", "inactive", "purgeable"} <= counts.keys():
            size = int(page[1])
            purgeable = counts["purgeable"] * size
            # Purgeable pages overlap active/inactive queues. Taking a maximum
            # is a conservative union bound, not an additive double count.
            available = max(
                available,
                (counts["free"] + counts.get("speculative", 0) + max(counts["inactive"], counts["purgeable"])) * size,
            )
            method = "max(psutil.available, vm_stat.free + speculative + max(inactive, purgeable)); conservative reclaimable estimate"
    return {
        "total_bytes": memory.total,
        "available_bytes": min(memory.total, available),
        "purgeable_bytes": purgeable,
        "availability_method": method,
    }


def hardware(rescan=False):
    epoch_path = cache_directory() / "hardware-rescan.json"
    if rescan:
        # A read-time invalidation marker lets CLI/SDK rescan refresh a running
        # Personal on its next profile read, without a daemon/session restart.
        from spl.personal.database import safe_directory
        from spl.personal.local_python.environment import write_json
        import secrets

        os.close(safe_directory(cache_directory()))
        write_json(epoch_path, {"rescan": secrets.token_hex(16)})
        from spl.gpu_hardware import linux_gpus

        linux_gpus.cache_clear()
        from spl.personal.metal_probe import metal_available

        metal_available.cache_clear()

    memory = psutil.virtual_memory()
    path = cache_directory()
    while not path.exists():
        path = path.parent
    disk = shutil.disk_usage(path)
    system = platform.system()
    logical = psutil.cpu_count() or 1
    physical = psutil.cpu_count(logical=False)
    tiers = cpu_tiers()
    chip = _read(["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"]) if system == "Darwin" else platform.processor()
    gpu = []
    if system == "Darwin" and platform.machine() == "arm64":
        from spl.personal.metal_probe import metal_status

        metal = metal_status()
        gpu.append(
            {
                "vendor": "Apple",
                "name": chip,
                "backend": "Metal",
                "available": metal["available"],
                "unified_memory": True,
                "id": "metal",
                "discrete": False,
                "state": metal["state"],
                "driver": {"installed": True, "loaded": True, "version": "macOS " + platform.mac_ver()[0]},
                "reason": metal["reason"],
                "install_steps": {
                    "steps": [
                        "Metal is supplied by macOS. There is no separate driver or toolkit to install. Use macOS Software Update yourself if a system update is needed."
                    ],
                    "commands": [],
                    "links": [],
                },
            }
        )
    if system == "Linux":
        from spl.gpu_hardware import linux_gpus

        generation = epoch_path.stat().st_mtime_ns if epoch_path.is_file() else None
        gpu = [dict(g) for g in linux_gpus(generation)]
    if system == "Linux":
        # Free VRAM is a live reading, not part of cached device/driver identity.
        for g in gpu:
            if g["vendor"] == "NVIDIA" and g.get("nvidia_index") is not None:
                free = _read(
                    [
                        "nvidia-smi",
                        "-i",
                        str(g["nvidia_index"]),
                        "--query-gpu=memory.free",
                        "--format=csv,noheader,nounits",
                    ]
                )
                if free and re.fullmatch(r"\d+(?:\.\d+)?", free):
                    g["available_memory_bytes"] = int(float(free) * (1 << 20))
            if g["vendor"] == "AMD":
                try:
                    used = int(
                        (
                            (
                                Path(g["sysfs_device"])
                                if g.get("sysfs_device")
                                else Path("/sys/class/drm") / g["id"] / "device"
                            )
                            / "mem_info_vram_used"
                        ).read_text()
                    )
                    g["available_memory_bytes"] = max(0, (g.get("memory_bytes") or 0) - used)
                except (OSError, ValueError):
                    pass
    return {
        "schema_version": 1,
        "sampled_at": datetime.now(timezone.utc).isoformat(),
        "os": system,
        "arch": platform.machine(),
        "cpu": {
            "name": chip or None,
            "logical": logical,
            "physical": physical,
            "performance": tiers["performance"],
            "efficiency": tiers["efficiency"],
            "tiers_known": tiers["known"],
            "recommended_model_threads": tiers["performance"] or tiers["usable"],
        },
        "memory": available_memory(memory, system),
        "disk": {"total_bytes": disk.total, "free_bytes": disk.free},
        "gpus": gpu,
    }
