"""Pinned official Linux CPU runtime for the tiny-model compatibility path.

This is a native preparation overlay, not a rewrite of published model manifests.
Archive identity is included in the native consent digest before any transfer.
"""

from pathlib import Path
import os
import platform
import secrets
import shutil
import tarfile
from .database import safe_directory
from .model_catalog import ModelError

ASSETS = {
    "aarch64": (18944490, "5c9961b64c13b48a26135707f95e1e247622aecf4c589eb01b7b94c8499e103b", "arm64"),
    "arm64": (18944490, "5c9961b64c13b48a26135707f95e1e247622aecf4c589eb01b7b94c8499e103b", "arm64"),
    "x86_64": (23388415, "52644621cbcbd34d276786c1250a1c7c7506d300e513cc28e840b405847f0351", "x64"),
}


def official_cpu_runtime():
    if platform.system() != "Linux" or platform.machine() not in ASSETS:
        return None
    size, sha, arch = ASSETS[platform.machine()]
    return {
        "bytes": size,
        "sha256": sha,
        "release": "b12722",
        "license": "MIT",
        "platform": {"os": "Linux", "arch": platform.machine()},
        "sources": [
            "https://github.com/ggml-org/llama.cpp/releases/download/b12722/llama-b12722-bin-ubuntu-" + arch + ".tar.gz"
        ],
    }


def extract_cpu_runtime(
    packed,
    directory,
    *,
    max_file_bytes=200 << 20,
    max_total_bytes=400 << 20,
    reserve_bytes=0,
    require_server=True,
    allowed_names=None,
    cancelled=None,
):
    """The caller verified the full pinned archive with NativeArtifacts._fetch."""
    directory = Path(directory)
    os.close(safe_directory(directory))

    def selected(name):
        return (
            name in allowed_names
            if allowed_names is not None
            else name == "llama-server" or name.startswith("lib") and (name.endswith(".so") or ".so." in name)
        )

    with tarfile.open(packed, "r:gz") as archive:
        members = archive.getmembers()
        if len(members) > 2048:
            raise ModelError("runtime_archive_invalid")
        chosen = [m for m in members if selected(Path(m.name).name)]
        if len({Path(m.name).name for m in chosen}) != len(chosen):
            raise ModelError("runtime_archive_invalid")
        total = 0
        aliases = []
        for member in chosen:
            if cancelled and cancelled():
                raise ModelError("runtime_setup_cancelled")
            name = Path(member.name).name
            if member.issym():
                aliases.append(member)
                continue
            if not member.isfile() or member.size > max_file_bytes:
                raise ModelError("runtime_archive_invalid")
            total += member.size
            if total > max_total_bytes:
                raise ModelError("runtime_archive_invalid")
            if shutil.disk_usage(directory).free < member.size + reserve_bytes:
                raise ModelError("runtime_disk_reserve")
            temporary = directory / (name + "." + secrets.token_hex(8) + ".tmp")
            with archive.extractfile(member) as source, temporary.open("xb") as output:
                remaining = member.size
                while remaining:
                    if cancelled and cancelled():
                        raise ModelError("runtime_setup_cancelled")
                    chunk = source.read(min(1 << 20, remaining))
                    if not chunk:
                        raise ModelError("runtime_archive_invalid")
                    output.write(chunk)
                    remaining -= len(chunk)
            temporary.chmod(0o700 if name == "llama-server" else 0o600)
            temporary.replace(directory / name)
        for _ in range(len(aliases) + 1):
            pending = []
            for member in aliases:
                target = member.linkname
                if Path(target).name != target or target in {".", ".."} or not selected(target):
                    raise ModelError("runtime_archive_invalid")
                resolved = (directory / target).resolve()
                if not resolved.is_relative_to(directory.resolve()):
                    raise ModelError("runtime_archive_invalid")
                if not resolved.is_file():
                    pending.append(member)
                    continue
                temporary = directory / (Path(member.name).name + "." + secrets.token_hex(8) + ".tmp")
                temporary.symlink_to(target)
                temporary.replace(directory / Path(member.name).name)
            if not pending:
                break
            if len(pending) == len(aliases):
                raise ModelError("runtime_archive_invalid")
            aliases = pending
    binary = directory / "llama-server"
    if require_server and (not binary.is_file() or binary.is_symlink()):
        raise ModelError("runtime_archive_invalid")
    return binary
