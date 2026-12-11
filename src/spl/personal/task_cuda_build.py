"""Explicit offline source build in an owner's immutable CUDA toolchain image."""

from pathlib import Path
import hashlib
import json
import os
import re
import shutil
import time
from urllib.parse import quote
from spl.daemon.docker_source import pin_engine, owned, DockerSourceError
from .database import safe_directory
from .local_python.environment import write_json
from .local_python.service import PythonFailure
from .model_catalog import ModelError
from .task_docker import cleanup
from .validation import new_id


def whisper(setup, decision, target):
    image = decision.get("builder_image")
    host = setup.owner.hardware_view()
    runtime = setup.owner.official_cuda.installed(host)
    if not image or not runtime:
        raise PythonFailure(
            "cuda_build_prerequisites",
            409,
            "Prepare the pinned official CUDA libraries and an immutable CUDA toolchain image containing CMake and a C++ compiler. Review its image ID in model setup, then Check again. No builder image is pulled automatically.",
        )
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", image):
        raise PythonFailure(
            "invalid_schema", 422, "Use the exact local builder image ID, sha256 followed by 64 hexadecimal digits."
        )
    engine = pin_engine()
    facts = engine.verify()
    if "nvidia" not in facts.get("Runtimes", {}):
        raise PythonFailure("docker_gpu_unavailable", 409, "Install NVIDIA Container Toolkit, then choose Check again.")
    installed = engine.call("GET", "/images/" + quote(image, safe="") + "/json", missing=True)
    if not installed or installed.get("Id") != image:
        raise PythonFailure(
            "cuda_build_prerequisites",
            409,
            "The reviewed CUDA toolchain image is not present in the selected Docker engine. Prepare that exact image and Check again.",
        )
    source = setup.pins["whisper.cpp"]["source"]
    receipt = target / "ready.json"
    identity = {
        "source_commit": source["source_commit"],
        "source_tree": source["source_tree"],
        "builder_image": image,
        "cuda_libraries": runtime["sha256"],
        "cuda_version": runtime["cuda_version"],
    }
    if receipt.is_file() and not receipt.is_symlink():
        saved = json.loads(receipt.read_text())
        if saved.get("identity") == identity and all(
            Path(f["path"]).is_file()
            and not Path(f["path"]).is_symlink()
            and hashlib.sha256(Path(f["path"]).read_bytes()).hexdigest() == f["sha256"]
            for f in saved["files"].values()
        ):
            setup.cuda_libraries = str(Path(runtime["binary"]).parent)
            return saved["files"]["whisper-cli"]["path"], saved["files"]["whisper-cli"]["sha256"]
    setup._build_hold()
    packed = setup._fetch({**source, "format": "tar.gz", "sources": [source["url"]]})
    if packed is None:
        raise ModelError("task_cancelled")
    from .gpu_runtime import verify_source_archive

    root = target / ("build-" + new_id())
    os.close(safe_directory(root))
    tree = root / "source"
    verify_source_archive(packed, tree, source["source_tree"])
    # The source and outputs are the only host mounts. Neither weights nor user
    # inputs are available to the compiler, and inference never uses this image.
    for path in tree.rglob("*"):
        if not path.is_symlink():
            path.chmod(0o755 if path.is_dir() or path.stat().st_mode & 0o111 else 0o644)
    tree.chmod(0o755)
    output = root / "outputs"
    output.mkdir(mode=0o700 if os.getuid() else 0o777)
    if not os.getuid():
        output.chmod(0o777)
    from .gpu import selected_gpu

    gpu = selected_gpu(host, setup.service.host.policy()["limits"].get("gpu_device", -1)) or {}
    capability = gpu.get("compute_capability", "")
    if not re.fullmatch(r"[0-9]{1,2}\.[0-9]", capability):
        raise PythonFailure(
            "cuda_build_prerequisites",
            409,
            "Rescan hardware to identify the selected NVIDIA compute capability before building.",
        )
    cuda = runtime["cuda_version"]
    if not re.fullmatch(r"[0-9]{1,2}\.[0-9]", cuda):
        raise ModelError("runtime_unavailable")
    script = 'case "$(nvcc --version)" in *"release ' + cuda + ',"*) ;; *) exit 64;; esac\n'
    script += (
        "cmake -S /source -B /outputs/build -DCMAKE_BUILD_TYPE=Release -DGGML_CUDA=ON -DGGML_METAL=OFF -DGGML_NATIVE=OFF -DBUILD_SHARED_LIBS=OFF -DWHISPER_BUILD_TESTS=OFF -DWHISPER_BUILD_EXAMPLES=ON -DWHISPER_BUILD_SERVER=ON -DCMAKE_CUDA_ARCHITECTURES="
        + capability.replace(".", "")
        + "\n"
    )
    script += "cmake --build /outputs/build --config Release --parallel 1 --target whisper-cli whisper-server\n"
    token = new_id().replace("-", "")
    journal = root / "docker-ownership.json"
    record = {
        "endpoint": engine.endpoint,
        "engine_id": engine.identity,
        "cid": None,
        "name": "spl-whisper-build-" + token,
        "labels": {"splime.kind": "task-engine-build", "splime.invocation": token},
        "create_attempted": False,
        "end_confirmed": False,
    }
    write_json(journal, record)
    setup._state(
        docker_journal=str(journal),
        dispatched=True,
        process_identity=None,
        process_directory=None,
        phase="Building pinned whisper.cpp with CUDA (45-minute limit)",
    )
    config = {
        "Image": image,
        "User": (str(os.getuid()) + ":" + str(os.getgid())) if os.getuid() else "65532:65532",
        "WorkingDir": "/outputs",
        "Cmd": ["/bin/sh", "-eu", "-c", script],
        "Labels": record["labels"],
        "Env": ["PATH=/usr/local/cuda/bin:/usr/local/bin:/usr/bin:/bin", "HOME=/tmp", "LANG=C.UTF-8"],
        "HostConfig": {
            "NetworkMode": "none",
            "ReadonlyRootfs": True,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges:true"],
            "PidsLimit": 128,
            "Memory": 4 << 30,
            "MemorySwap": 4 << 30,
            "NanoCpus": 1_000_000_000,
            "LogConfig": {"Type": "none", "Config": {}},
            "Tmpfs": {"/tmp": "rw,nosuid,nodev,size=1073741824,mode=1777"},
            "Mounts": [
                {"Type": "bind", "Source": str(tree), "Target": "/source", "ReadOnly": True},
                {"Type": "bind", "Source": str(output), "Target": "/outputs", "ReadOnly": False},
            ],
        },
    }
    success = False
    try:
        record["create_attempted"] = True
        write_json(journal, record)
        record["cid"] = engine.call("POST", "/containers/create?name=" + record["name"], config)["Id"]
        write_json(journal, record)
        engine.call("POST", "/containers/" + record["cid"] + "/start")
        deadline = time.monotonic() + 2700
        while time.monotonic() < deadline and not setup.cancel_download.wait(0.2):
            current = owned(engine, record)
            if current is None:
                raise DockerSourceError("The source-build container disappeared before END.")
            if current["State"].get("Running") is False:
                success = current["State"].get("ExitCode") == 0
                break
    finally:
        if not cleanup(journal):
            raise PythonFailure(
                "task_end_unknown", 409, "CUDA source-build END is unproven. Its resources remain reserved."
            )
    if not success:
        raise PythonFailure(
            "runtime_unavailable",
            409,
            "The CUDA source build failed, was cancelled or reached its 45-minute limit. Check the reviewed builder toolchain; its nvcc must match CUDA "
            + cuda
            + ".",
        )
    built = {}
    destination = target / "bin"
    os.close(safe_directory(destination))
    for name in ("whisper-cli", "whisper-server"):
        binary = output / "build/bin" / name
        if (
            not binary.is_file()
            or any(p.is_symlink() for p in (binary, binary.parent, binary.parent.parent))
            or binary.stat().st_size > 200 << 20
        ):
            raise ModelError("runtime_archive_invalid")
        path = destination / name
        if path.is_symlink():
            raise ModelError("runtime_archive_invalid")
        shutil.copyfile(binary, path)
        path.chmod(0o755)
        built[name] = {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    write_json(receipt, {"identity": identity, "source": source, "backend": "CUDA", "files": built})
    setup.cuda_libraries = str(Path(runtime["binary"]).parent)
    return built["whisper-cli"]["path"], built["whisper-cli"]["sha256"]
