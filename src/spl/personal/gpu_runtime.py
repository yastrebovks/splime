"""Pinned official runtimes and explicit user-owned CUDA build prerequisites."""

from pathlib import Path
import platform
import shutil
import hashlib
import json
import re
from .model_catalog import ModelError

RELEASE = "b12722"
SOURCE_COMMIT = "e6443bd7eb970d940b0669cd9ea0d82d91d620a1"
SOURCE_TREE = "9e377a46531826119de2e43f7cee82860b3a4a61"
SOURCE_URL = "https://github.com/ggml-org/llama.cpp/archive/" + SOURCE_COMMIT + ".tar.gz"
# Sizes and SHA256 from the official GitHub release asset API, 2026-11-27.
ASSETS = {
    ("CPU", "x86_64"): ("ubuntu-x64", 23388415, "52644621cbcbd34d276786c1250a1c7c7506d300e513cc28e840b405847f0351"),
    ("CPU", "aarch64"): ("ubuntu-arm64", 18944490, "5c9961b64c13b48a26135707f95e1e247622aecf4c589eb01b7b94c8499e103b"),
    ("Vulkan", "x86_64"): (
        "ubuntu-vulkan-x64",
        37095957,
        "c41f31f5d7375b9427f28d2ef3ade24161dcd01488e191e7dc6430fc7b110ee6",
    ),
    ("Vulkan", "aarch64"): (
        "ubuntu-vulkan-arm64",
        30074654,
        "75ce50d37e581345fda270ad1d394f4ca2525ddc3e2fbf2b0332748b2874b26e",
    ),
    ("ROCm", "x86_64"): (
        "ubuntu-rocm-10.0-x64",
        277140109,
        "50909f42d569f26dec4d1e61939060a2274494bebd8e1f3404194f6d5d8aba59",
    ),
    ("Metal", "arm64"): ("macos-arm64", 16827533, "e940a93856765eff3b2d9c663d123bbeafa06f3220ceaafb0f2382f33983ea3f"),
}

# Official release API: https://api.github.com/repos/ggml-org/llama.cpp/releases/tags/b12722
# release.yml uses GGML_NATIVE=OFF and the defaults in ggml-cuda/CMakeLists.txt:
CUDA_WORKFLOW = (
    "https://github.com/ggml-org/llama.cpp/blob/" + SOURCE_COMMIT + "/.github/workflows/release.yml#L335-L455"
)
CUDA_ARCH_SOURCE = (
    "https://github.com/ggml-org/llama.cpp/blob/" + SOURCE_COMMIT + "/ggml/src/ggml-cuda/CMakeLists.txt#L21-L67"
)
CUDA_DRIVER_SOURCE = "https://docs.nvidia.com/deploy/cuda-compatibility/latest/minor-version-compatibility.html"
CUDA_12_NOTES = "https://docs.nvidia.com/cuda/archive/12.8.2/cuda-toolkit-release-notes/index.html"
CUDA_13_NOTES = "https://docs.nvidia.com/cuda/cuda-toolkit-release-notes/"
CUDA_PTX_SOURCE = "https://docs.nvidia.com/cuda/ampere-compatibility-guide/index.html#application-compatibility-on-the-nvidia-ampere-gpu-architecture"
CUDA_TARGETS = {
    "12.8": (
        "50-virtual",
        "61-virtual",
        "70-virtual",
        "75-virtual",
        "80-virtual",
        "86-real",
        "89-real",
        "90-virtual",
        "120a-real",
    ),
    "13.5": ("75-virtual", "80-virtual", "86-real", "89-real", "90-virtual", "103-real", "120a-real", "121a-real"),
}
# Family compatibility floors from NVIDIA, plus an advertised API >= the toolkit
# version. The latter deliberately avoids older-driver PTX JIT limitations of
# minor compatibility; bundled cudart supplies libraries, never a kernel driver.
CUDA_MIN_DRIVER = {"12.8": (525, 60, 13), "13.5": (580, 0, 0)}
CUDA_ASSETS = {
    ("12.8", "x86_64"): (
        (220557912, "98bd142911d8efa1da39819e74bc9443d99c8e0d7125fde435b75e26c253fee3"),
        (594376843, "0735c0748e48494694dc183a5009199eb949723e7a14968578c49f8415185c18"),
    ),
    ("13.5", "x86_64"): (
        (224910033, "bed377f46228a28637c51c57049acfcc69980660e6b610013eaf4ebdc3377710"),
        (444078956, "f23133fe0739124ea5add75b520001870d2cec514d3061004ef519741d8ce8b0"),
    ),
    ("13.5", "aarch64"): (
        (219833587, "5da054ee72a3bee48d3c7f8cb15f7756d8c6ba76508bec2b73fa3d9db960ab02"),
        (559873324, "4c6b8772e1cae152f67ccf4013b6ca6375fd10821bcf92569812aca13d0e8423"),
    ),
}


def version(value):
    return (
        tuple(int(x) for x in value.split("."))
        if isinstance(value, str) and re.fullmatch(r"\d+(?:\.\d+){0,2}", value)
        else ()
    )


def cuda_architecture(capability, targets):
    cc = version(capability)
    if len(cc) != 2:
        return False
    number = cc[0] * 10 + cc[1]
    # PTX is forward compatible; architecture-specific *a cubins are not.
    # For Blackwell use the exact compiled *a target; future targets stay unproven.
    numbers = [int(re.match(r"\d+", t)[0]) for t in targets]
    if number >= 120:
        return str(number) + "a-real" in targets
    return number <= max(numbers) and any(
        (t.endswith("-virtual") and number >= int(t.split("-")[0]))
        or (
            t.endswith("-real")
            and "a" not in t
            and number // 10 == int(t.split("-")[0]) // 10
            and number >= int(t.split("-")[0])
        )
        for t in targets
    )


def cuda_spec(cuda, arch):
    artifacts = []
    suffix = "x64" if arch == "x86_64" else "arm64"
    for prefix, (size, sha) in zip(("llama-", "cudart-llama-"), CUDA_ASSETS[cuda, arch]):
        name = prefix + RELEASE + "-bin-ubuntu-cuda-" + cuda + "-" + suffix + ".tar.gz"
        artifacts.append(
            {
                "name": name,
                "bytes": size,
                "sha256": sha,
                "sources": ["https://github.com/ggml-org/llama.cpp/releases/download/" + RELEASE + "/" + name],
            }
        )
    identity = hashlib.sha256(
        json.dumps([(f["sha256"], f["bytes"]) for f in artifacts], separators=(",", ":")).encode()
    ).hexdigest()
    return {
        "release": RELEASE,
        "os": "Linux",
        "arch": arch,
        "backend": "CUDA",
        "official_cuda": True,
        "cuda_version": cuda,
        "bytes": sum(f["bytes"] for f in artifacts),
        "sha256": identity,
        "artifacts": artifacts,
        "sources": [f["sources"][0] for f in artifacts],
        "license": "MIT; bundled NVIDIA CUDA redistributables",
        "architectures": list(CUDA_TARGETS[cuda]),
        "minimum_driver": ".".join(map(str, CUDA_MIN_DRIVER[cuda])),
    }


def runtime_files(runtime):
    return runtime.get("artifacts", [runtime])


def cuda_offer(host, device=-1):
    from .gpu import selected_gpu

    gpu = selected_gpu(host, device)
    arch = {"arm64": "aarch64"}.get(host.get("arch"), host.get("arch"))
    variants = []
    chosen = None
    for cuda in ("13.5", "12.8"):
        reason = None
        if host.get("os") != "Linux" or not gpu or gpu.get("vendor") != "NVIDIA":
            reason = "Official CUDA requires Linux with an NVIDIA GPU."
        elif (cuda, arch) not in CUDA_ASSETS:
            reason = "No official CUDA " + cuda + " archive for " + str(arch) + "."
        elif not gpu.get("driver", {}).get("loaded") or not version(gpu["driver"].get("version")):
            reason = "A loaded NVIDIA driver with a known version is required."
        elif (version(gpu["driver"]["version"]) + (0, 0))[:3] < CUDA_MIN_DRIVER[cuda]:
            reason = (
                "Driver "
                + gpu["driver"]["version"]
                + " is below the CUDA "
                + cuda
                + " compatibility minimum "
                + ".".join(map(str, CUDA_MIN_DRIVER[cuda]))
                + "."
            )
        elif version(gpu.get("cuda", {}).get("driver_max_version")) < version(cuda):
            reason = (
                "Driver "
                + gpu["driver"]["version"]
                + " advertises CUDA "
                + str(gpu.get("cuda", {}).get("driver_max_version") or "Unknown")
                + "; CUDA "
                + cuda
                + " API/PTX support is required."
            )
        elif not cuda_architecture(gpu.get("compute_capability"), CUDA_TARGETS[cuda]):
            reason = (
                "Compute capability "
                + str(gpu.get("compute_capability") or "Unknown")
                + " is outside the pinned CUDA "
                + cuda
                + " architecture coverage."
            )
        candidate = None if reason else cuda_spec(cuda, arch)
        variants.append(
            {
                "cuda_version": cuda,
                "eligible": not bool(reason),
                "reason": reason or "Loaded driver and compiled architectures match.",
            }
        )
        if chosen is None and candidate:
            chosen = candidate
    return {
        "runtime": chosen,
        "variants": variants,
        "reason": (
            "Official CUDA "
            + chosen["cuda_version"]
            + " is compatible. Only the NVIDIA driver is needed; CUDA toolkit is not needed."
            if chosen
            else " ".join(v["reason"] for v in variants)
        ),
    }


def runtime_choice(
    host, device=-1, use="auto", *, installed_cuda=None, built_cuda=None, preference="auto", rejected=()
):
    normal = official_runtime(host, device, use)
    cpu = official_runtime({**host, "gpus": []}, device, "off")
    if use == "off" or preference == "CPU":
        return cpu or normal, "GPU Off; CPU selected."
    options = {
        "CUDA": installed_cuda,
        "Vulkan": normal if normal and normal["backend"] == "Vulkan" else None,
        "user-CUDA": built_cuda,
        "CPU": cpu,
    }
    if preference != "auto":
        chosen = options.get(preference)
        return chosen, "Explicit " + preference + " selection for the next load."
    if installed_cuda and installed_cuda["sha256"] not in rejected:
        return installed_cuda, "Consented official CUDA runtime installed; no toolkit required."
    if normal and normal["backend"] != "CPU" and normal["sha256"] not in rejected:
        from .gpu import selected_gpu

        gpu = selected_gpu(host, device) or {}
        reason = (
            "official CUDA needs separate consent or is incompatible."
            if host.get("os") == "Linux" and gpu.get("vendor") == "NVIDIA"
            else "native device software is available."
        )
        return normal, normal["backend"] + " selected; " + reason
    if (
        built_cuda
        and built_cuda["sha256"] not in rejected
        and not (installed_cuda and installed_cuda["sha256"] in rejected)
    ):
        return built_cuda, "Explicitly built CUDA runtime selected; no ready official CUDA or Vulkan runtime."
    return cpu or normal, "CPU selected; no supported GPU runtime is ready."


def official_runtime(host, device=-1, use="auto"):
    from .gpu import selected_gpu

    gpu = selected_gpu(host, device)
    backend = gpu["backend"] if gpu and gpu.get("available") else "CPU"
    if host["os"] == "Linux" and use == "off":
        backend = "CPU"
    arch = {"arm64": "aarch64"}.get(host["arch"], host["arch"]) if host["os"] == "Linux" else host["arch"]
    asset = ASSETS.get((backend, arch))
    if asset is None or host["os"] not in {"Linux", "Darwin"}:
        return None
    if host["os"] == "Darwin" and backend != "Metal" or host["os"] == "Linux" and backend == "Metal":
        return None
    suffix, size, sha = asset
    return {
        "release": RELEASE,
        "bytes": size,
        "sha256": sha,
        "sources": [
            "https://github.com/ggml-org/llama.cpp/releases/download/"
            + RELEASE
            + "/llama-"
            + RELEASE
            + "-bin-"
            + suffix
            + ".tar.gz"
        ],
        "os": host["os"],
        "arch": host["arch"],
        "license": "MIT",
        "backend": backend,
    }


def check_cuda_build(host, directory):
    if host.get("os") != "Linux":
        raise ModelError("CUDA toolkit build is available only on Linux.")
    toolkit = host.get("cuda", {}).get("toolkit") or next(
        (g.get("cuda", {}).get("toolkit") for g in host.get("gpus", []) if g["vendor"] == "NVIDIA"), None
    )
    if not toolkit:
        raise ModelError("CUDA toolkit (nvcc) is missing. Install it yourself before building.")
    if not any(
        g.get("vendor") == "NVIDIA"
        and g.get("driver", {}).get("loaded")
        and g.get("cuda", {}).get("driver_max_version")
        for g in host.get("gpus", [])
    ):
        raise ModelError("A loaded NVIDIA CUDA driver and a visible NVIDIA GPU are required before building.")
    if not shutil.which("cmake") or not (shutil.which("c++") or shutil.which("g++")):
        raise ModelError("CMake and a C++ compiler are required. Install them yourself before building.")
    return {
        "commit": SOURCE_COMMIT,
        "tree_sha1": SOURCE_TREE,
        "source": SOURCE_URL,
        "license": "MIT",
        "toolkit": toolkit,
        "directory": str(Path(directory)),
    }


def verify_source_archive(packed, directory, expected_tree=SOURCE_TREE):
    """Verify every tar entry against the pinned Git tree BEFORE extraction/build.

    GitHub has no published source-tar SHA256. Git's recursive tree hash pins file
    contents, modes and names; the downloaded tar SHA256 is also recorded later.
    No source is fetched merely by importing or testing this module.
    """
    import hashlib
    import tarfile
    import os

    def git_hash(kind, data):
        return hashlib.sha1(kind.encode() + b" " + str(len(data)).encode() + b"\0" + data).digest()

    directory = Path(directory)
    tree = {}
    entries = []
    total = 0
    with tarfile.open(packed, "r:gz") as tar:
        for m in tar.getmembers():
            parts = Path(m.name).parts[1:]
            if not parts or m.isdir():
                continue
            if m.name.startswith("/") or any(p in {".", "..", ".git"} for p in parts) or not (m.isfile() or m.issym()):
                raise ModelError("source_archive_invalid")
            total += m.size
            if total > 512 << 20 or m.size > 128 << 20 or len(entries) > 50000:
                raise ModelError("source_archive_invalid")
            if m.issym():
                target = (directory / Path(*parts).parent / m.linkname).resolve()
                if not target.is_relative_to(directory.resolve()):
                    raise ModelError("source_archive_invalid")
                data = m.linkname.encode()
                mode = b"120000"
            else:
                data = tar.extractfile(m).read()
                mode = b"100755" if m.mode & 0o111 else b"100644"
            node = tree
            for p in parts[:-1]:
                if p in node and not isinstance(node[p], dict):
                    raise ModelError("source_archive_invalid")
                node = node.setdefault(p, {})
            if parts[-1] in node:
                raise ModelError("source_archive_invalid")
            node[parts[-1]] = (mode, git_hash("blob", data))
            entries.append((parts, m, data))

        def hash_tree(node):
            values = []
            for name, value in node.items():
                folder = isinstance(value, dict)
                mode, oid = (b"40000", hash_tree(value)) if folder else value
                values.append((name.encode() + (b"/" if folder else b""), mode + b" " + name.encode() + b"\0" + oid))
            return git_hash("tree", b"".join(v[1] for v in sorted(values)))

        if hash_tree(tree).hex() != expected_tree:
            raise ModelError("source_tree_mismatch")
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        for parts, m, data in entries:
            target = directory / Path(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            if m.issym():
                target.symlink_to(m.linkname)
            else:
                with target.open("xb") as output:
                    output.write(data)
                target.chmod(0o700 if m.mode & 0o111 else 0o600)
    return directory
