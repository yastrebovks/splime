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
        result = subprocess.run(command, capture_output=True, text=True, timeout=3, check=True, env={**os.environ,'LC_ALL':'C','LANG':'C'})
        return result.stdout[:32768].strip()
    except (OSError, subprocess.SubprocessError):
        return None


def macos_available_memory(raw, total_bytes=None):
    """Parse one vm_stat snapshot into a conservative reclaimable estimate.

    File-backed pages include active/inactive/speculative external pages, but
    not wired memory or compressor storage. Reclaim can require writeback; this
    is not a promise of immediate allocation or a physical minimum.
    """
    if not isinstance(raw, str):
        return None
    pages = re.findall(r'page size of ([0-9]{1,20}) bytes', raw)
    if len(pages) != 1 or not (size := int(pages[0])):
        return None
    total = total_bytes if type(total_bytes) is int and total_bytes > 0 else None
    if total is not None and size > total:
        return None
    labels = {'free': 'Pages free', 'inactive': 'Pages inactive',
              'purgeable': 'Pages purgeable', 'speculative': 'Pages speculative',
              'active': 'Pages active', 'file_backed': 'File-backed pages',
              'wired': 'Pages wired down', 'compressor': 'Pages occupied by compressor'}
    counts, present = {}, set()
    for name, label in labels.items():
        rows = re.findall(r'^' + re.escape(label) + r':[^\n]*$', raw, re.M)
        if rows:
            present.add(name)
        match = re.fullmatch(re.escape(label) + r':\s+([0-9]{1,20})\.\s*', rows[0]) if len(rows) == 1 else None
        if match:
            count = int(match[1])
            if total is None or count * size <= total:
                counts[name] = count
    if not {'free', 'inactive'} <= counts.keys():
        return None
    free, inactive = counts['free'], counts['inactive']
    speculative, purgeable = counts.get('speculative', 0), counts.get('purgeable', 0)
    reclaimable = max(inactive, purgeable)
    legacy = free + speculative + reclaimable
    source = 'vm_stat.free' + ('+speculative' if 'speculative' in counts else '')
    source += '+max(inactive,purgeable)' if 'purgeable' in counts else '+inactive'
    available = legacy
    external = counts.get('file_backed')
    coherent = (total is not None and external is not None and external >= speculative
                and (free + external) * size <= total
                and not (present - counts.keys()))
    if coherent and 'active' in counts:
        coherent = external <= counts['active'] + inactive + speculative
    if coherent:
        nonreclaimable = counts.get('wired', 0) + counts.get('compressor', 0)
        coherent = (free + external + nonreclaimable) * size <= total
    if coherent:
        # Apple vm_stat.c subtracts speculative from displayed free. XNU
        # vm_resident.c accounts speculative in pageable_external (host.c's
        # external_page_count), so neither speculative nor inactive can be
        # added to file-backed a second time.
        # https://github.com/apple-oss-distributions/xnu/blob/main/osfmk/kern/host.c
        # https://github.com/apple-oss-distributions/system_cmds/blob/main/vm_stat/vm_stat.c
        available = max(legacy, free + external)
        source = 'max(' + source + ',vm_stat.free+file-backed); reclaimable estimate'
    value = available * size
    return {'available_bytes': min(total, value) if total is not None else value,
            'source': source, 'purgeable_bytes': purgeable * size if 'purgeable' in counts else None,
            'file_backed_bytes': external * size if coherent else None}


def available_memory(memory, system, vm_stat=None):
    available = memory.available
    purgeable = None
    method = 'psutil.available'
    if system == 'Darwin':
        raw = vm_stat if vm_stat is not None else _read(['/usr/bin/vm_stat'])
        parsed = macos_available_memory(raw, memory.total)
        if parsed:
            purgeable = parsed['purgeable_bytes']
            available = max(available, parsed['available_bytes'])
            method = 'max(psutil.available, ' + parsed['source'] + '); estimated reclaimable, not guaranteed allocation'
    return {'total_bytes':memory.total, 'available_bytes':min(memory.total, available),
            'purgeable_bytes':purgeable, 'availability_method':method}


def hardware(rescan=False):
    epoch_path=cache_directory()/'hardware-rescan.json'
    if rescan:
        # A read-time invalidation marker lets CLI/SDK rescan refresh a running
        # Personal on its next profile read, without a daemon/session restart.
        from spl.personal.database import safe_directory
        from spl.personal.local_python.environment import write_json
        import secrets
        os.close(safe_directory(cache_directory()))
        write_json(epoch_path,{'rescan':secrets.token_hex(16)})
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
                "available": metal['available'],
                "unified_memory": True,
                "id":"metal", "discrete":False, "state":metal['state'],
                "driver":{"installed":True,"loaded":True,"version":"macOS "+platform.mac_ver()[0]},
                "reason":metal['reason'],
                "install_steps":{"steps":["Metal is supplied by macOS. There is no separate driver or toolkit to install. Use macOS Software Update yourself if a system update is needed."],"commands":[],"links":[]},
            }
        )
    if system == "Linux":
        from spl.gpu_hardware import linux_gpus
        generation=epoch_path.stat().st_mtime_ns if epoch_path.is_file() else None
        gpu = [dict(g) for g in linux_gpus(generation)]
    if system=='Linux':
        # Free VRAM is a live reading, not part of cached device/driver identity.
        for g in gpu:
            if g['vendor']=='NVIDIA' and g.get('nvidia_index') is not None:
                free=_read(['nvidia-smi','-i',str(g['nvidia_index']),'--query-gpu=memory.free','--format=csv,noheader,nounits'])
                if free and re.fullmatch(r'\d+(?:\.\d+)?',free):g['available_memory_bytes']=int(float(free)*(1<<20))
            if g['vendor']=='AMD':
                try:
                    used=int(((Path(g['sysfs_device']) if g.get('sysfs_device') else Path('/sys/class/drm')/g['id']/'device')/'mem_info_vram_used').read_text())
                    g['available_memory_bytes']=max(0,(g.get('memory_bytes') or 0)-used)
                except (OSError,ValueError):pass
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
