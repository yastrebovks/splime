"""Versioned owner sandbox policy. Model/tool arguments never supply this policy."""

from copy import deepcopy
from pathlib import Path
import ipaddress
import os
import re
import stat
from .local_python.service import PythonFailure
from .validation import digest

BASE_IMAGE = "python@sha256:23b1477718ab33f0a4ce93553ba085a09ac7ea65171c7f4af028a9aca223ab5d"
BASE_COMPRESSED_BYTES = 43_324_952
NOTICE = "Container limits enforced by Docker"
CAPS = {
    "AUDIT_WRITE",
    "CHOWN",
    "DAC_OVERRIDE",
    "FOWNER",
    "FSETID",
    "KILL",
    "MKNOD",
    "NET_BIND_SERVICE",
    "NET_RAW",
    "SETFCAP",
    "SETGID",
    "SETPCAP",
    "SETUID",
    "SYS_CHROOT",
    "SYS_ADMIN",
    "NET_ADMIN",
    "SYS_PTRACE",
    "DAC_READ_SEARCH",
    "SYS_RESOURCE",
    "IPC_LOCK",
    "SYS_NICE",
}
WARNINGS = {
    "network_allowlist": "Allows HTTP(S) to the exact selected hosts through a job-only TLS proxy. Requests and redirects to other hosts and direct network connections remain blocked.",
    "network_full": "Full network allows arbitrary connections, host/LAN services and data exfiltration. Use this for databases or other protocols only if you accept this risk.",
    "private_hosts": "Allowed host names may resolve to private, loopback or link-local addresses. The code can reach the services behind those exact names.",
    "mounts_read": "Read access exposes all files in the selected host folders, including credentials stored there. Read-only does not make contained sockets safe.",
    "mounts_write": "Write access permits modification or deletion of files in the selected host folders.",
    "rootfs_write": "The container root filesystem becomes writable. Host paths are still limited to the selected mounts.",
    "image": "This custom pinned image becomes part of the executable environment. You are responsible for its contents and Python3.13+ support.",
    "capabilities": "Additional Linux capabilities weaken container isolation. Review each selected capability and the Docker security implications.",
    "root": "Strong warning: running as container root weakens isolation. Combined with host mounts or capabilities this can compromise host data. Enable only for code you reviewed and accept responsibility for.",
    "memory": "The memory limit is higher or removed. Container code may exhaust Docker Desktop or machine memory.",
    "cpu": "The CPU limit is higher or removed. Container code may monopolize available CPU.",
    "processes": "The process limit is higher or removed. Container code may exhaust processes or threads.",
    "time": "The profile time limit is higher or removed. Code may keep running until the calling task times out or you cancel it.",
}


def error(code, message, status=422):
    raise PythonFailure(code, status, message)


def defaults(limits):
    return {
        "schema_version": 1,
        "image": BASE_IMAGE,
        "network": {"mode": "none", "allowed_hosts": [], "allow_private_hosts": False},
        "mounts": [],
        "root": False,
        "read_only": True,
        "capabilities": [],
        "limits": {
            "memory_bytes": min(512 << 20, max(64 << 20, limits["memory_cap_bytes"] // 4)),
            "cpu_millicores": min(1000, limits["cpu_millicores"]),
            "processes": max(1, min(8, limits["processes"] - 4)),
            "timeout_seconds": 120,
        },
    }


def host_name(value):
    if not isinstance(value, str) or len(value) > 253 or value != value.lower() or value.endswith("."):
        error(
            "sandbox_host_invalid",
            "Use exact lowercase ASCII DNS names, without wildcards, ports, paths or trailing dots.",
        )
    try:
        ipaddress.ip_address(value)
    except ValueError:
        pass
    else:
        error("sandbox_host_invalid", "Use exact DNS host names, not an IP address. Other protocols use Full network.")
    if any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", p) for p in value.split(".")):
        error("sandbox_host_invalid", "Use exact DNS host names; wildcard and IP-to-port tiers are unavailable.")
    return value


def mount_identity(path):
    try:
        raw = Path(path)
        if not raw.is_absolute() or raw.is_symlink():
            error("sandbox_mount_invalid", "Select an absolute existing host directory, not a symbolic link.")
        resolved = raw.resolve(strict=True)
        info = resolved.stat()
        if not stat.S_ISDIR(info.st_mode):
            error("sandbox_mount_invalid", "Select a host directory, not a file, socket or device.")
        return str(resolved), {"device": str(info.st_dev), "inode": str(info.st_ino)}
    except OSError:
        error("sandbox_mount_invalid", "The selected host directory is unavailable.")


def checked(value, limits, *, captured=False):
    keys = {"schema_version", "image", "network", "mounts", "root", "read_only", "capabilities", "limits"}
    if (
        type(value) is not dict
        or set(value) != keys
        or type(value["schema_version"]) is not int
        or value["schema_version"] != 1
    ):
        error("sandbox_profile_invalid", "Use the complete version1 sandbox profile. Model arguments cannot change it.")
    image = value["image"]
    if (
        not isinstance(image, str)
        or len(image) > 256
        or re.fullmatch(r"(?:[A-Za-z0-9][A-Za-z0-9._:/-]*@)?sha256:[a-f0-9]{64}", image) is None
    ):
        error(
            "sandbox_image_invalid",
            "Use a pinned image@sha256 digest or an exact installed sha256 image ID. Tags alone are not approved identities.",
        )
    network = value["network"]
    if (
        type(network) is not dict
        or set(network) != {"mode", "allowed_hosts", "allow_private_hosts"}
        or not isinstance(network["mode"], str)
        or network["mode"] not in {"none", "allowlist", "full"}
        or type(network["allowed_hosts"]) is not list
        or len(network["allowed_hosts"]) > 32
        or type(network["allow_private_hosts"]) is not bool
    ):
        error("sandbox_network_invalid", "Choose None, exact HTTP(S) hosts or Full network.")
    names = [host_name(n) for n in network["allowed_hosts"]]
    if (
        len(set(names)) != len(names)
        or (network["mode"] == "allowlist") != bool(names)
        or network["mode"] != "allowlist"
        and network["allow_private_hosts"]
    ):
        error(
            "sandbox_network_invalid",
            "Only the HTTP(S) allowlist may contain distinct host names and an explicit private-address acknowledgement.",
        )
    if type(value["root"]) is not bool or type(value["read_only"]) is not bool:
        error("sandbox_profile_invalid", "Root and read-only must be booleans.")
    capabilities = value["capabilities"]
    if (
        type(capabilities) is not list
        or any(not isinstance(c, str) or c not in CAPS for c in capabilities)
        or len(set(capabilities)) != len(capabilities)
    ):
        error(
            "sandbox_capabilities_invalid",
            "Select distinct supported Linux capabilities; privileged mode is unavailable.",
        )
    provided = value["limits"]
    bounds = {
        "memory_bytes": (16 << 20, 2 << 40),
        "cpu_millicores": (1, 1024000),
        "processes": (1, 65536),
        "timeout_seconds": (1, 86400),
    }
    if type(provided) is not dict or set(provided) != set(bounds):
        error(
            "sandbox_limits_invalid", "Provide memory, CPU, processes and time limits, or explicit null to remove one."
        )
    for key, (minimum, maximum) in bounds.items():
        n = provided[key]
        if n is not None and (type(n) is not int or not minimum <= n <= maximum):
            error("sandbox_limits_invalid", "Sandbox " + key.replace("_", " ") + " is outside its supported range.")
    mounts = value["mounts"]
    if type(mounts) is not list or len(mounts) > 16:
        error("sandbox_mount_invalid", "Select at most16 explicit host folders.")
    normalized = []
    targets = set()
    for m in mounts:
        expected = {"source", "target", "mode"} | ({"identity"} if captured else set())
        if (
            type(m) is not dict
            or set(m) != expected
            or not isinstance(m["mode"], str)
            or m["mode"] not in {"ro", "rw"}
            or not isinstance(m["source"], str)
            or not 1 <= len(m["source"]) <= 4096
            or any(ord(c) < 32 for c in m["source"])
            or not isinstance(m["target"], str)
            or re.fullmatch(r"/(?:inputs|outputs)/[A-Za-z0-9_-]{1,64}", m["target"]) is None
            or m["target"] in targets
        ):
            error(
                "sandbox_mount_invalid", "Use a host folder, ro/rw and a distinct /inputs/name or /outputs/name target."
            )
        source, stamp = mount_identity(m["source"])
        targets.add(m["target"])
        if captured and (m["identity"] != stamp or source != m["source"]):
            error(
                "sandbox_mount_changed",
                "A selected host folder changed identity. Create and approve a new profile.",
                409,
            )
        normalized.append({"source": source, "target": m["target"], "mode": m["mode"], "identity": stamp})
    return {
        **deepcopy(value),
        "mounts": normalized,
        "network": {**deepcopy(network), "allowed_hosts": sorted(names)},
        "capabilities": sorted(capabilities),
    }


def weakenings(profile, limits):
    baseline = defaults(limits)
    found = []
    mode = profile["network"]["mode"]
    if mode == "allowlist":
        found.append("network_allowlist")
    if mode == "full":
        found.append("network_full")
    if profile["network"]["allow_private_hosts"]:
        found.append("private_hosts")
    if any(m["mode"] == "ro" for m in profile["mounts"]):
        found.append("mounts_read")
    if any(m["mode"] == "rw" for m in profile["mounts"]):
        found.extend(["mounts_read", "mounts_write"])
    if not profile["read_only"]:
        found.append("rootfs_write")
    if profile["image"] != BASE_IMAGE:
        found.append("image")
    if profile["capabilities"]:
        found.append("capabilities")
    if profile["root"]:
        found.append("root")
    for key, label in [
        ("memory_bytes", "memory"),
        ("cpu_millicores", "cpu"),
        ("processes", "processes"),
        ("timeout_seconds", "time"),
    ]:
        if profile["limits"][key] is None or profile["limits"][key] > baseline["limits"][key]:
            found.append(label)
    return list(dict.fromkeys(found))


def confirmations(keys, value):
    if (
        type(value) is not list
        or any(not isinstance(k, str) for k in value)
        or len(set(value)) != len(value)
        or set(value) != set(keys)
    ):
        error("sandbox_confirmation_required", "Explicitly confirm every listed sandbox weakening separately.", 403)


def warning(key, profile, limits):
    base = defaults(limits)
    detail = {
        "network_allowlist": "Hosts: " + ", ".join(profile["network"]["allowed_hosts"]),
        "private_hosts": "Hosts: " + ", ".join(profile["network"]["allowed_hosts"]),
        "network_full": "Network: none → full (all hosts and protocols)",
        "mounts_read": "Folders: "
        + "; ".join(m["source"] + " → " + m["target"] + " · " + m["mode"] for m in profile["mounts"]),
        "mounts_write": "Folders: "
        + "; ".join(m["source"] + " → " + m["target"] + " · rw" for m in profile["mounts"] if m["mode"] == "rw"),
        "rootfs_write": "Root filesystem: read-only → writable",
        "image": "Image: " + base["image"] + " → " + profile["image"],
        "capabilities": "Capabilities: none → " + ", ".join(profile["capabilities"]),
        "root": "User: non-root (65532) → root (0)",
    }
    for field, label in [
        ("memory_bytes", "memory"),
        ("cpu_millicores", "cpu"),
        ("processes", "processes"),
        ("timeout_seconds", "time"),
    ]:
        after = profile["limits"][field]

        def human(n):
            if n is None:
                return "removed (unlimited)"
            if field == "memory_bytes":
                unit, factor = ("GiB", 1 << 30) if n >= 1 << 30 else ("MiB", 1 << 20)
                return format(n / factor, ".3f").rstrip("0").rstrip(".") + " " + unit
            if field == "cpu_millicores":
                return format(n / 1000, ".3f").rstrip("0").rstrip(".") + (" core" if n == 1000 else " cores")
            return str(n) + (" seconds" if field == "timeout_seconds" else " processes")

        detail[label] = (
            {"memory": "Memory", "cpu": "CPU", "processes": "Processes", "time": "Time"}[label]
            + ": "
            + human(base["limits"][field])
            + " → "
            + human(after)
        )
    return detail[key] + ". " + WARNINGS[key]


def bind(profile, limits):
    saved = checked(profile, limits)
    keys = weakenings(saved, limits)
    return {
        "sandbox_profile": saved,
        "sandbox_digest": digest(saved),
        "sandbox_weakenings": keys,
        "sandbox_warnings": {k: warning(k, saved, limits) for k in keys},
        "sandbox_baseline": defaults(limits)["limits"],
        "sandbox_warning_details": {
            label: field.replace("_", " ")
            + ": "
            + str(defaults(limits)["limits"][field])
            + " → "
            + ("removed (unlimited)" if saved["limits"][field] is None else str(saved["limits"][field]))
            for field, label in [
                ("memory_bytes", "memory"),
                ("cpu_millicores", "cpu"),
                ("processes", "processes"),
                ("timeout_seconds", "time"),
            ]
            if label in keys
        },
    }


def demand(profile, dependency_bytes=0):
    limits = profile["limits"]
    proxy = profile["network"]["mode"] == "allowlist"
    # Configured maximum plus owned supervisor/client and optional proxy, once.
    return {
        "memory_bytes": (limits["memory_bytes"] or 512 << 20) + (96 << 20) + (128 << 20 if proxy else 0),
        "cpu_millicores": (limits["cpu_millicores"] or 1000) + 200 + (250 if proxy else 0),
        "processes": (limits["processes"] or 8) + 3 + (8 if proxy else 0),
        "disk_bytes": (1 << 20) + dependency_bytes,
    }
