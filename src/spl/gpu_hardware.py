"""Read-only Linux GPU/software facts. Commands are bounded; never install anything."""

import csv
from functools import lru_cache
import json
import os
import platform
from pathlib import Path
import re
import shutil
import subprocess
import sys

VENDORS = {0x10DE: "NVIDIA", 0x1002: "AMD", 0x8086: "Intel"}
# Official b12722 release.yml ubuntu-24.04-rocm GPU_TARGETS, pinned commit
# e6443bd7eb970d940b0669cd9ea0d82d91d620a1 (not merely a rocminfo presence check).
ROCM_TARGETS = set(
    "gfx908 gfx90a gfx942 gfx950 gfx1010 gfx1011 gfx1012 gfx1030 gfx1031 gfx1032 gfx1033 gfx1034 gfx1035 gfx1036 gfx1100 gfx1101 gfx1102 gfx1103 gfx1150 gfx1151 gfx1152 gfx1200 gfx1201".split()
)


def read(command):
    try:
        p = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
            env={**os.environ, "LC_ALL": "C", "LANG": "C"},
        )
        return p.stdout[:65536].strip() if p.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def text(path):
    try:
        return Path(path).read_text()[:65536].strip()
    except OSError:
        return ""


def parse_nvidia(raw):
    result = []
    for row in csv.reader(raw.splitlines()):
        if len(row) < 6:
            continue
        index, name, mem, driver, bus, cap = (s.strip() for s in row[:6])
        if not index.isdigit() or not re.fullmatch(r"\d+(?:\.\d+)?", mem):
            continue
        result.append(
            {
                "nvidia_index": int(index),
                "name": name,
                "memory_bytes": int(float(mem) * (1 << 20)),
                "driver_version": driver,
                "pci_bus": bus.lower(),
                "compute_capability": cap if re.fullmatch(r"\d+\.\d+", cap) else None,
                "cuda_uuid": row[6].strip()
                if len(row) > 6 and re.fullmatch(r"GPU-[0-9a-fA-F-]{36}", row[6].strip())
                else None,
            }
        )
    return result


def parse_nvidia_xml(raw):
    import xml.etree.ElementTree as ET

    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return []
    result = []
    for i, g in enumerate(root.findall("gpu")):
        mem = re.match(r"([0-9.]+) MiB", g.findtext("fb_memory_usage/total") or "")
        if not mem:
            continue
        result.append(
            {
                "nvidia_index": i,
                "name": g.findtext("product_name"),
                "memory_bytes": int(float(mem[1]) * (1 << 20)),
                "driver_version": root.findtext("driver_version"),
                "pci_bus": (g.findtext("pci/pci_bus_id") or g.get("id", "")).lower(),
                "compute_capability": g.findtext("compute_capability"),
                "cuda_uuid": g.findtext("uuid")
                if re.fullmatch(r"GPU-[0-9a-fA-F-]{36}", g.findtext("uuid") or "")
                else None,
            }
        )
    return result


def parse_vulkan_summary(raw):
    devices = []
    for index, block in enumerate(re.split(r"(?m)^GPU\d+:", raw)[1:]):
        fields = dict(re.findall(r"(?m)^\s*(\w+)\s*=\s*(.+)$", block))
        if not {"vendorID", "deviceID", "deviceName"} <= fields.keys():
            continue
        try:
            vendor = int(fields["vendorID"], 0)
            device = int(fields["deviceID"], 0)
        except ValueError:
            continue
        if "CPU" in fields.get("deviceType", "") or re.search(
            r"llvmpipe|lavapipe|software rasterizer", fields["deviceName"], re.I
        ):
            continue
        devices.append(
            {
                "index": index,
                "name": fields["deviceName"].strip(),
                "vendor_id": vendor,
                "device_id": device,
                "device_type": 2 if "DISCRETE" in fields.get("deviceType", "") else 1,
                "driver_version": fields.get("driverVersion"),
                "memory_bytes": None,
            }
        )
    return {"loader": bool(devices), "devices": devices}


def parse_driver(raw):
    m = re.search(r"(?:Kernel Module|Kernel Open Kernel Module).*?\b(\d{3}\.\d+(?:\.\d+)?)\b", raw)
    return m[1] if m else None


def parse_rocm(raw):
    agents = []
    for block in re.split(r"(?m)^\s*Agent\s+\d+", raw)[1:]:
        name = re.search(r"(?m)^\s*Name:\s*(gfx[\w]+)", block)
        if name and re.search(r"(?m)^\s*Device Type:\s*GPU", block):
            marketing = re.search(r"(?m)^\s*Marketing Name:\s*(.+)", block)
            chip = re.search(r"(?m)^\s*Chip ID:\s*(\d+)", block)
            agents.append(
                {
                    "isa": name[1],
                    "name": marketing[1].strip() if marketing else name[1],
                    "device_id": int(chip[1]) if chip else None,
                    "index": len(agents),
                }
            )
    return agents


def install_steps(gpu, distro):
    if gpu.get("state") == "Unsupported" or gpu.get("vendor") not in VENDORS.values():
        return {
            "reason": "This GPU has no supported llama.cpp backend. Models run on CPU",
            "steps": ["This GPU has no supported llama.cpp backend. Models run on CPU"],
            "commands": [],
            "links": [],
        }
    family = distro.get("ID", "") + " " + distro.get("ID_LIKE", "")
    if "ubuntu" in family:
        commands = (
            ["ubuntu-drivers devices", "ubuntu-drivers install", "apt install libvulkan1 vulkan-tools"]
            if gpu["vendor"] == "NVIDIA"
            else ["apt install libvulkan1 mesa-vulkan-drivers vulkan-tools"]
        )
        distro_url = (
            "https://documentation.ubuntu.com/server/how-to/graphics/install-nvidia-drivers/"
            if gpu["vendor"] == "NVIDIA"
            else "https://packages.ubuntu.com/noble/mesa-vulkan-drivers"
        )
    elif "debian" in family:
        commands = [
            "apt install libvulkan1 vulkan-tools "
            + ("nvidia-driver nvidia-vulkan-icd" if gpu["vendor"] == "NVIDIA" else "mesa-vulkan-drivers")
        ]
        distro_url = (
            "https://wiki.debian.org/NvidiaGraphicsDrivers"
            if gpu["vendor"] == "NVIDIA"
            else "https://wiki.debian.org/Vulkan"
        )
    elif "fedora" in family:
        commands = (
            ["dnf install akmod-nvidia xorg-x11-drv-nvidia-cuda vulkan-loader vulkan-tools"]
            if gpu["vendor"] == "NVIDIA"
            else ["dnf install vulkan-loader vulkan-tools mesa-vulkan-drivers"]
        )
        distro_url = (
            "https://rpmfusion.org/Howto/NVIDIA"
            if gpu["vendor"] == "NVIDIA"
            else "https://packages.fedoraproject.org/pkgs/mesa/mesa-vulkan-drivers/"
        )
    elif "arch" in family:
        commands = [
            "pacman -S vulkan-icd-loader vulkan-tools "
            + (
                "nvidia-open nvidia-utils"
                if gpu["vendor"] == "NVIDIA"
                else "vulkan-radeon"
                if gpu["vendor"] == "AMD"
                else "vulkan-intel"
            )
        ]
        distro_url = "https://wiki.archlinux.org/title/" + (
            "NVIDIA" if gpu["vendor"] == "NVIDIA" else "AMDGPU" if gpu["vendor"] == "AMD" else "Intel_graphics"
        )
    else:
        commands = []
        distro_url = "https://vulkan.lunarg.com/doc/sdk/latest/linux/getting_started.html"
    reason = gpu.get("reason", "")
    steps = [
        "Install the driver for this GPU using your distribution or the vendor instructions. splime never runs these commands."
    ]
    if gpu["vendor"] == "NVIDIA":
        steps.append(
            "Choose the driver branch that supports this GPU in the linked instructions; repository defaults may no longer support older GPUs."
        )
        if "fedora" in family:
            steps.append(
                "Enable RPM Fusion using its official instructions first. With Secure Boot, enroll the akmods signing key (MOK), wait for the module build, then reboot. Check the linked Secure Boot guide."
            )
        if "arch" in family:
            steps.append(
                "The nvidia-open command is for Turing and newer GPUs with a matching kernel. Older GPUs require a compatible legacy driver branch; do not install nvidia-open for them."
            )
    if gpu.get("driver", {}).get("installed") and not gpu["driver"].get("loaded"):
        steps.append(
            "The driver is installed but its kernel module is not loaded. Reboot after installation; check Secure Boot module signing and conflicts with nouveau using your distribution instructions."
        )
    steps += [
        "Check the loaded driver with nvidia-smi."
        if gpu["vendor"] == "NVIDIA"
        else "Check the loaded driver in the status above or with lspci -k.",
        (
            "For optional Vulkan fallback, install the Vulkan loader and the ICD for this device, then choose Rescan hardware."
            if gpu["vendor"] == "NVIDIA"
            else "Install the Vulkan loader and the ICD for this device, then choose Rescan hardware."
        ),
    ]
    if gpu["vendor"] == "NVIDIA":
        steps.append(
            "CUDA toolkit is not needed for the official CUDA runtime with bundled libraries; only a compatible loaded NVIDIA driver is required. Optional Advanced source build requires your installed CUDA toolkit, CMake and C++ compiler."
        )
    if gpu["vendor"] == "AMD":
        steps.append(
            "Optional ROCm backend: install compatible ROCm 10.x yourself and verify the GPU with rocminfo. Other ROCm versions or unsupported GPU targets use Vulkan."
        )
    if gpu.get("hybrid"):
        steps.append(
            "Hybrid graphics: splime pins GGML_VK_VISIBLE_DEVICES to the discrete GPU and sets PRIME render offload. If the discrete GPU is absent from Vulkan, fix the driver/ICD first; splime will not silently select the integrated GPU."
        )
    return {
        "reason": reason,
        "steps": steps,
        "commands": commands,
        "commands_notice": "Copy for an administrator terminal; splime never executes these commands or requests sudo.",
        "links": [
            {"title": "Distribution instructions", "url": distro_url},
            *(
                [
                    {
                        "title": "NVIDIA driver",
                        "url": "https://docs.nvidia.com/datacenter/tesla/driver-installation-guide/",
                    },
                    *(
                        [
                            {"title": "Secure Boot key enrollment", "url": "https://rpmfusion.org/Howto/Secure%20Boot"},
                            {
                                "title": "Fedora Secure Boot explanation",
                                "url": "https://fedoraproject.org/wiki/Changes/NvidiaInstallationWithSecureboot",
                            },
                        ]
                        if "fedora" in family
                        else []
                    ),
                ]
                if gpu["vendor"] == "NVIDIA"
                else [{"title": "AMD ROCm", "url": "https://rocm.docs.amd.com/projects/install-on-linux/en/latest/"}]
                if gpu["vendor"] == "AMD"
                else []
            ),
            {"title": "Vulkan (LunarG)", "url": "https://vulkan.lunarg.com/doc/sdk/latest/linux/getting_started.html"},
        ],
    }


def classify(gpu, vulkan, rocm, arch="x86_64"):
    driver = gpu["driver"]
    candidates = [
        v
        for v in vulkan.get("devices", [])
        if v["vendor_id"] == gpu["vendor_id"]
        and (
            v["device_id"] == gpu["device_id"]
            or v.get("pci_bus")
            and v["pci_bus"][-12:] == gpu.get("pci_bus", "")[-12:]
        )
    ]
    exact = next(
        (v for v in candidates if v.get("pci_bus") and v["pci_bus"][-12:] == gpu.get("pci_bus", "")[-12:]), None
    )
    visible = exact or (candidates[0] if len(candidates) == 1 else None)
    if visible:
        gpu["name"] = visible["name"]
        gpu["device_id"] = visible["device_id"]
        gpu["discrete"] = visible["device_type"] == 2
        gpu["unified_memory"] = visible["device_type"] == 1
    gpu["vulkan"] = {"loader": vulkan.get("loader", False), "icd_visible": visible is not None, "device": visible}
    supported = next(
        (
            a
            for a in rocm
            if a.get("device_id") == gpu["device_id"] or gpu["name"] and a["name"].lower() == gpu["name"].lower()
        ),
        None,
    )
    recognized = supported
    rocm_version = text("/opt/rocm/.info/version") or text("/opt/rocm/.info/version-dev")
    rocm_compatible = bool(re.match(r"^10\.", rocm_version))
    supported = (
        recognized
        if recognized and recognized["isa"] in ROCM_TARGETS and arch == "x86_64" and rocm_compatible
        else None
    )
    gpu["rocm"] = {
        "installed": Path("/opt/rocm").is_dir() or bool(rocm),
        "supported": bool(supported),
        "agent": recognized,
        "version": rocm_version or None,
        "reason": None
        if supported
        else "The pinned runtime requires ROCm 10.x and a matching GPU ISA; compatible software or GPU support was not confirmed.",
    }
    if not driver["installed"]:
        reason = "Install a driver for this GPU."
    elif not driver["loaded"]:
        reason = "The driver is installed but its kernel module is not loaded."
    elif gpu["vendor"] == "AMD" and supported:
        reason = None
    elif not vulkan.get("loader"):
        reason = "Install the Vulkan loader and the device ICD."
    elif len(candidates) > 1 and not exact:
        reason = (
            "Multiple matching Vulkan devices have no unique PCI identity. No GPU was selected; repair the driver ICD."
        )
    elif visible is None:
        reason = "The GPU is not visible to Vulkan. Install or repair its device ICD."
    else:
        reason = None
    gpu.update(
        state="Needs software" if reason else "Ready",
        reason=reason,
        backend=("ROCm" if gpu["vendor"] == "AMD" and supported else "Vulkan") if not reason else None,
        available=not bool(reason),
    )
    if gpu["vendor"] not in VENDORS.values():
        gpu.update(
            state="Unsupported",
            backend=None,
            available=False,
            reason="This GPU has no supported llama.cpp backend. Models run on CPU",
        )
    return gpu


@lru_cache(maxsize=1)
def linux_gpus(generation=None):
    nvidia = (
        parse_nvidia(
            read(
                [
                    "nvidia-smi",
                    "--query-gpu=index,name,memory.total,driver_version,pci.bus_id,compute_cap,uuid",
                    "--format=csv,noheader,nounits",
                ]
            )
        )
        if shutil.which("nvidia-smi")
        else []
    )
    if not nvidia and shutil.which("nvidia-smi"):
        nvidia = parse_nvidia_xml(read(["nvidia-smi", "-q", "-x"]))
    banner = read(["nvidia-smi"]) if nvidia else ""
    cuda = re.search(r"CUDA Version:\s*([\d.]+)", banner)
    toolkit = read(["nvcc", "--version"]) if shutil.which("nvcc") else ""
    toolkit_version = re.search(r"release\s+([\d.]+)", toolkit)
    modules = read(["lsmod"])
    nvproc = text("/proc/driver/nvidia/version")
    result = []
    devices = []
    seen = set()
    for item in sorted(Path("/sys/class/drm").glob("card[0-9]*")):
        if re.fullmatch(r"card\d+", item.name):
            devices.append((item.name, item / "device"))
            seen.add((item / "device").resolve().name.lower())
    # Detect physical display/3D PCI devices even before a driver creates DRM.
    for pci in sorted(Path("/sys/bus/pci/devices").glob("*")):
        if pci.name.lower() not in seen and text(pci / "class").startswith("0x03"):
            devices.append(("pci-" + pci.name, pci))
            seen.add(pci.name.lower())
    for identifier, device in devices:
        try:
            vendor = int(text(device / "vendor"), 16)
            product = int(text(device / "device"), 16)
        except ValueError:
            continue
        bus = device.resolve().name.lower()
        nv = next((n for n in nvidia if n["pci_bus"].endswith(bus) or n["pci_bus"][-12:] == bus[-12:]), {})
        driver_path = device / "driver"
        module = "nvidia" if vendor == 0x10DE else "amdgpu" if vendor == 0x1002 else "i915"
        module_version = read(["modinfo", "-F", "version", module]) if shutil.which("modinfo") else ""
        installed = driver_path.exists() or bool(nv) or bool(module_version) or vendor == 0x10DE and bool(nvproc)
        loaded = (
            driver_path.exists()
            or bool(re.search(r"(?m)^" + module + r"\s", modules))
            or vendor == 0x10DE
            and bool(nvproc)
        )
        vram = text(device / "mem_info_vram_total")
        pci_name = read(["lspci", "-D", "-s", bus]) if shutil.which("lspci") else ""
        if ": " in pci_name:
            pci_name = pci_name.split(": ", 1)[1]
        gpu = {
            "id": identifier,
            "sysfs_device": str(device),
            "vendor_id": vendor,
            "device_id": product,
            "pci_bus": bus,
            "vendor": VENDORS.get(vendor, "Unknown"),
            "name": nv.get("name") or pci_name or f"{VENDORS.get(vendor, 'GPU')} PCI {vendor:04x}:{product:04x}",
            "memory_bytes": nv.get("memory_bytes") or (int(vram) if vram.isdigit() else None),
            "discrete": vendor == 0x10DE or text(device / "boot_vga") == "0",
            "unified_memory": False,
            "driver": {
                "installed": bool(installed),
                "loaded": bool(loaded),
                "module": driver_path.resolve().name if driver_path.exists() else module,
                "version": (nv.get("driver_version") or parse_driver(nvproc) or module_version or None)
                if vendor == 0x10DE
                else text("/sys/module/" + module + "/version") or module_version or None,
            },
            "compute_capability": nv.get("compute_capability"),
            "cuda_uuid": nv.get("cuda_uuid"),
            "nvidia_index": nv.get("nvidia_index"),
            "cuda": {
                "driver_max_version": cuda[1] if cuda else None,
                "toolkit": shutil.which("nvcc"),
                "toolkit_version": toolkit_version[1] if toolkit_version else None,
            },
        }
        result.append(gpu)
    for nv in nvidia:
        if any(g.get("pci_bus", "")[-12:] == nv["pci_bus"][-12:] for g in result):
            continue
        result.append(
            {
                "id": "nvidia-" + str(nv["nvidia_index"]),
                "vendor": "NVIDIA",
                "vendor_id": 0x10DE,
                "device_id": None,
                "name": nv["name"],
                "memory_bytes": nv["memory_bytes"],
                "pci_bus": nv["pci_bus"],
                "discrete": True,
                "unified_memory": False,
                "driver": {
                    "installed": True,
                    "loaded": True,
                    "version": nv["driver_version"],
                    "module": "Reported by nvidia-smi; kernel module visibility may be restricted",
                },
                "compute_capability": nv.get("compute_capability"),
                "cuda_uuid": nv.get("cuda_uuid"),
                "nvidia_index": nv["nvidia_index"],
                "cuda": {
                    "driver_max_version": cuda[1] if cuda else None,
                    "toolkit": shutil.which("nvcc"),
                    "toolkit_version": toolkit_version[1] if toolkit_version else None,
                },
            }
        )
    try:
        vulkan = json.loads(read([sys.executable, "-I", "-m", "spl.gpu_probe"]) or "{}")
    except ValueError:
        vulkan = {"loader": False, "devices": [], "reason": "The isolated Vulkan probe failed."}
    if not vulkan.get("devices") and shutil.which("vulkaninfo"):
        fallback = parse_vulkan_summary(read(["vulkaninfo", "--summary"]))
        if fallback["devices"]:
            vulkan = fallback
    rocm = parse_rocm(read(["rocminfo"]) if shutil.which("rocminfo") else "")
    # Vulkan can enumerate a working GPU even when DRM render nodes are not exposed.
    for v in vulkan.get("devices", []):
        if v.get("device_type") == 4:
            continue
        if any(g["vendor_id"] == v["vendor_id"] and g["device_id"] == v["device_id"] for g in result):
            continue
        result.append(
            {
                "id": "vulkan-" + str(v["index"]),
                "vendor": VENDORS.get(v["vendor_id"], "Unknown"),
                "vendor_id": v["vendor_id"],
                "device_id": v["device_id"],
                "name": v["name"],
                "memory_bytes": v["memory_bytes"],
                "discrete": v["device_type"] == 2,
                "unified_memory": v["device_type"] == 1,
                "driver": {"installed": True, "loaded": True, "version": str(v["driver_version"])},
                "compute_capability": None,
                "cuda": {"toolkit": shutil.which("nvcc")},
            }
        )
    for gpu in result:
        classify(gpu, vulkan, rocm, platform.machine())
    hybrid = any(not g["discrete"] for g in result) and any(g["discrete"] for g in result)
    try:
        distro = dict(
            line.split("=", 1) for line in text("/etc/os-release").replace('"', "").splitlines() if "=" in line
        )
    except ValueError:
        distro = {}
    for gpu in result:
        gpu["hybrid"] = hybrid
        gpu["prime_mode"] = (read(["prime-select", "query"]) if shutil.which("prime-select") else "") or (
            "Session render offload enabled" if os.environ.get("__NV_PRIME_RENDER_OFFLOAD") == "1" else "Not reported"
        )
        gpu["kernel_modesetting"] = text("/sys/module/nvidia_drm/parameters/modeset") or None
        if not gpu.get("memory_bytes") and gpu["vulkan"].get("device"):
            gpu["memory_bytes"] = gpu["vulkan"]["device"]["memory_bytes"]
        if gpu["vulkan"].get("device"):
            gpu["name"] = gpu["vulkan"]["device"]["name"]
        gpu["install_steps"] = install_steps(gpu, distro)
    return result
