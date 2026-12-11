"""GPU planning and positive observations within Personal's single resource owner."""

import json
import math
import os
import platform
import sys
from pathlib import Path
import re
import subprocess
import psutil


def selected_gpu(host, device=-1):
    gpus = host.get("gpus", [])
    if device >= 0:
        return gpus[device] if device < len(gpus) else None
    # Prefer discrete hardware even when its software is missing: never silently
    # run a hybrid notebook on its integrated GPU.
    return next(
        (g for g in gpus if g.get("discrete")), next((g for g in gpus if g.get("available")), gpus[0] if gpus else None)
    )


def offload_plan(profile, fit, gpu, use, layers, held_vram=0):
    resident = fit["terms"]["resident_bytes"]
    gpu = gpu or {}
    plan = {
        "backend": "CPU",
        "device_id": gpu.get("id"),
        "layers": 0,
        "vram_bytes": 0,
        "ram_bytes": resident,
        "reason": "GPU disabled." if use == "off" else "No supported GPU software is ready.",
    }
    if use == "off" or not gpu.get("available"):
        return plan
    if gpu.get("unified_memory"):
        return {
            **plan,
            "backend": gpu["backend"],
            "layers": layers,
            "reason": "CPU and GPU share one memory reservation.",
        }
    capacity = min(
        max(0, (gpu.get("memory_bytes") or 0) - held_vram),
        gpu.get("available_memory_bytes", gpu.get("memory_bytes") or 0),
    )
    # The GGUF block count is mandatory for a partial-offload estimate.
    count = profile.get("layers")
    projector = profile.get("projector_bytes", 0)
    weights = profile["bytes"] - projector
    if type(count) is not int or not 1 <= count <= 65536:
        count = None
    overhead = projector + sum(fit["terms"].get(k, 0) or 0 for k in ("kv_bytes", "workspace_bytes", "recurrent_bytes"))
    full = weights + overhead
    if capacity >= full:
        chosen = -1 if layers < 0 else min(layers, count or layers)
        reserved = full if chosen < 0 or not count else overhead + math.ceil(weights * chosen / count) if chosen else 0
    elif count:
        chosen = min(count, max(0, math.floor((capacity - overhead) * count / max(1, weights))))
        if layers >= 0:
            chosen = min(chosen, layers)
        reserved = overhead + math.ceil(weights * chosen / count) if chosen else 0
    else:
        chosen = reserved = 0
    if not chosen:
        return {**plan, "reason": "Not enough free VRAM for a safe GPU layer estimate; CPU selected."}
    reserved = min(resident, reserved)
    return {
        **plan,
        "backend": gpu["backend"],
        "layers": chosen,
        "vram_bytes": reserved,
        "ram_bytes": resident - reserved,
        "reason": "Full GPU offload fits VRAM."
        if chosen < 0 or chosen == count
        else f"Partial GPU offload: {chosen}/{count} layers fit the remaining VRAM.",
    }


def vulkan_index(gpu, devices):
    from .model_catalog import ModelError

    candidates = [
        d for d in devices if d["vendor_id"] == gpu.get("vendor_id") and d["device_id"] == gpu.get("device_id")
    ]
    exact = [d for d in candidates if d.get("pci_bus") and d["pci_bus"][-12:] == (gpu.get("pci_bus") or "")[-12:]]
    identified = bool(gpu.get("pci_bus") and any(d.get("pci_bus") for d in candidates))
    chosen = exact[0] if len(exact) == 1 else candidates[0] if not identified and len(candidates) == 1 else None
    if chosen is None:
        raise ModelError("gpu_device_identity_unproven")
    return chosen["index"]


def runtime_environment(gpu):
    from .model_catalog import ModelError

    env = {**os.environ, "LC_ALL": "C", "LANG": "C"}
    # Never inherit another task's device steering.
    for k in ("GGML_VK_VISIBLE_DEVICES", "CUDA_VISIBLE_DEVICES", "ROCR_VISIBLE_DEVICES", "HIP_VISIBLE_DEVICES"):
        env.pop(k, None)
    if gpu and gpu.get("backend") == "Vulkan" and gpu.get("vulkan", {}).get("device"):
        env["GGML_VK_VISIBLE_DEVICES"] = str(gpu["vulkan"]["device"]["index"])
        if gpu.get("hybrid") and gpu.get("vendor") == "NVIDIA":
            env.update(__NV_PRIME_RENDER_OFFLOAD="1", __GLX_VENDOR_LIBRARY_NAME="nvidia")
            if platform.system() == "Linux":
                # PRIME can reorder Vulkan's enumeration. Rebind the same PCI
                # device under the exact launch environment, never reuse a stale
                # pre-PRIME numeric index that could select the integrated GPU.
                try:
                    checked = subprocess.run(
                        [sys.executable, "-I", "-m", "spl.gpu_probe"],
                        capture_output=True,
                        text=True,
                        timeout=5,
                        check=True,
                        env=env,
                    )
                    env["GGML_VK_VISIBLE_DEVICES"] = str(vulkan_index(gpu, json.loads(checked.stdout)["devices"]))
                except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, ModelError) as exc:
                    from .local_python.service import PythonFailure

                    raise PythonFailure(
                        "gpu_device_identity_unproven",
                        409,
                        "The discrete GPU could not be matched after PRIME offload. Rescan hardware and repair the driver ICD; no integrated GPU was selected.",
                    ) from exc
    if gpu and gpu.get("backend") == "CUDA":
        from .model_catalog import ModelError

        if not gpu.get("cuda_uuid"):
            raise ModelError("cuda_device_uuid_unavailable")
        env["CUDA_VISIBLE_DEVICES"] = gpu["cuda_uuid"]
    if gpu and gpu.get("backend") == "ROCm" and gpu.get("rocm", {}).get("agent"):
        env["ROCR_VISIBLE_DEVICES"] = str(gpu["rocm"]["agent"].get("index", 0))
    return env


def metal_system_memory():
    try:
        result = subprocess.run(
            ["/usr/sbin/ioreg", "-l", "-w0", "-r", "-c", "IOAccelerator"],
            capture_output=True,
            text=True,
            timeout=3,
            check=True,
        )
        raw = result.stdout[: 1 << 20]
        allocated = re.findall(r'"Alloc system memory"\s*=\s*(\d+)', raw)
        used = re.findall(r'"In use system memory"\s*=\s*(\d+)', raw)
        if allocated and used:
            return {"allocated_bytes": sum(map(int, allocated)), "in_use_bytes": sum(map(int, used))}
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def memory_observation(gpu, server):
    if not gpu:
        return None
    if gpu.get("backend") == "Metal":
        # Metal has unified memory and no independent VRAM counter. The native
        # backend reports successful device buffer allocations, including mapped
        # weights. Preserve those bounded numeric facts beyond stderr's cap.
        try:
            fact = json.loads((server.directory / "runtime-gpu-memory.json").read_text())
            n = sum(fact["buffers_bytes"].values())
            system = metal_system_memory()
            if n > 0 and system and system["allocated_bytes"] > 0 and system["in_use_bytes"] > 0:
                return {
                    "bytes": n,
                    "source": "llama.cpp Metal buffers + IOKit device counters",
                    "scope": "owned native buffers; OS counters cover the whole GPU, including other apps",
                    "system_memory_bytes": system["in_use_bytes"],
                    "system_allocated_bytes": system["allocated_bytes"],
                }
            return None
        except (OSError, ValueError, KeyError, TypeError):
            return None
    if gpu.get("vendor") == "NVIDIA":
        try:
            owned = (
                server.gpu_processes()
                if hasattr(server, "gpu_processes")
                else {p.pid for p in psutil.Process(server.identity["pid"]).children(recursive=True)}
            )
            result = subprocess.run(
                ["nvidia-smi", "--query-compute-apps=pid,used_gpu_memory", "--format=csv,noheader,nounits"],
                capture_output=True,
                text=True,
                timeout=3,
                check=True,
            )
            total = 0
            for line in result.stdout.splitlines():
                pid, _, mib = line.partition(",")
                if pid.strip().isdigit() and int(pid) in owned and re.fullmatch(r"\s*\d+(?:\.\d+)?\s*", mib):
                    total += int(float(mib) * (1 << 20))
            if not total and gpu.get("backend") != "CUDA":
                # Vulkan is a graphics client on some NVIDIA drivers and is
                # absent from --query-compute-apps. pmon includes both C and G.
                graphics = subprocess.run(
                    ["nvidia-smi", "pmon", "-c", "1", "-s", "m"], capture_output=True, text=True, timeout=3, check=True
                )
                for line in graphics.stdout.splitlines():
                    parts = line.split()
                    if (
                        len(parts) >= 4
                        and parts[0].isdigit()
                        and parts[1].isdigit()
                        and int(parts[1]) in owned
                        and parts[3].isdigit()
                    ):
                        if gpu.get("nvidia_index") is None or int(parts[0]) == gpu["nvidia_index"]:
                            total += int(parts[3]) * (1 << 20)
            return (
                {"bytes": total, "source": "nvidia-smi owned process VRAM", "scope": "owned runtime processes"}
                if total
                else None
            )
        except (OSError, subprocess.SubprocessError, psutil.Error):
            return None
    if gpu.get("vendor") == "AMD":
        try:
            device = (
                Path(gpu["sysfs_device"]) if gpu.get("sysfs_device") else Path("/sys/class/drm") / gpu["id"] / "device"
            )
            n = int((device / "mem_info_vram_used").read_text())
            if gpu.get("unified_memory") and (device / "mem_info_gtt_used").is_file():
                n += int((device / "mem_info_gtt_used").read_text())
            return (
                {
                    "bytes": n,
                    "source": "AMD sysfs VRAM" + (" and shared GTT" if gpu.get("unified_memory") else ""),
                    "scope": "whole device; may include other apps",
                }
                if n > 0
                else None
            )
        except (OSError, ValueError):
            return None
    return None


def validate_gpu_offload(fact, layers):
    if layers and fact.get("offloaded_layers") == 0:
        from .model_catalog import ModelError

        raise ModelError("gpu_offload_refused")


def confirmed_observation(fact, gpu, server, layers):
    observation = memory_observation(gpu, server) if layers else None
    proven = bool(fact.get("offloaded_layers") and observation and observation["bytes"] > 0)
    return {
        **fact,
        "backend": gpu["backend"] if gpu and layers else "CPU",
        "gpu_verified": proven,
        "gpu_memory": observation,
        "metal": proven if gpu and gpu.get("backend") == "Metal" else False,
        "gpu_observation": fact["gpu_observation"]
        + (
            " Device memory allocation observed."
            if proven
            else " Unverified: device memory allocation not observed."
            if layers
            else ""
        ),
    }
