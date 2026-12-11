"""Data-only extraction of pinned Debian OCR binaries; execution is Docker only."""

import io
import json
from pathlib import Path, PurePosixPath
import re
import tarfile
import time

from .local_python.environment import write_json
from .local_python.service import PythonFailure
from .validation import digest, new_id

LIBRARY = re.compile(r"lib[^/]+\.so(?:\.[0-9]+)*$")


def data_archive(path):
    raw = Path(path).read_bytes()
    if len(raw) > 32 << 20 or not raw.startswith(b"!<arch>\n"):
        raise ValueError("Invalid Debian archive")
    offset = 8
    while offset < len(raw):
        header = raw[offset : offset + 60]
        if len(header) != 60 or header[58:] != b"`\n":
            raise ValueError("Invalid Debian archive")
        size = int(header[48:58].strip())
        name = header[:16].decode("ascii").strip().rstrip("/")
        offset += 60
        if size < 0 or offset + size > len(raw):
            raise ValueError("Invalid Debian member")
        if name in {"data.tar.xz", "data.tar.gz", "data.tar.bz2"}:
            return io.BytesIO(raw[offset : offset + size])
        offset += size + (size % 2)
    raise ValueError("Missing Debian data")


def extract(packages, target):
    """Copy only ELF files, local library aliases and copyright, never scripts."""
    target = Path(target)
    aliases = {}
    total = 0
    for folder in ("bin", "lib", "legal"):
        (target / folder).mkdir(parents=True, exist_ok=True)
    for name, path in packages:
        with tarfile.open(fileobj=data_archive(path), mode="r:*") as archive:
            for entry in archive:
                path = PurePosixPath(entry.name)
                if path.is_absolute() or ".." in path.parts:
                    raise ValueError("Invalid Debian path")
                binary = path.as_posix().removeprefix("./") == "usr/bin/tesseract"
                library = bool(LIBRARY.fullmatch(path.name)) and "lib" in path.parts
                legal = path.name == "copyright" and path.parts[-4:-1] == ("share", "doc", name)
                if not (binary or library or legal):
                    continue
                destination = target / (
                    "bin/tesseract" if binary else "legal/" + name + "-copyright.txt" if legal else "lib/" + path.name
                )
                if entry.issym() and library:
                    link = PurePosixPath(entry.linkname)
                    if link.is_absolute() or not LIBRARY.fullmatch(link.name):
                        raise ValueError("Invalid library alias")
                    aliases[destination] = link.name
                    continue
                if not entry.isfile() or not 0 < entry.size <= 64 << 20:
                    raise ValueError("Invalid Debian file")
                total += entry.size
                if total > 256 << 20:
                    raise ValueError("OCR runtime exceeds its bound")
                with archive.extractfile(entry) as source:
                    raw = source.read(entry.size + 1)
                if len(raw) != entry.size or not legal and not raw.startswith(b"\x7fELF"):
                    raise ValueError("Invalid runtime file")
                if destination.is_symlink():
                    raise ValueError("Runtime file is a symlink")
                if destination.exists() and destination.read_bytes() != raw:
                    raise ValueError("Conflicting runtime files")
                destination.write_bytes(raw)
                destination.chmod(0o755 if binary else 0o644)
    for destination, name in aliases.items():
        seen = {destination.name}
        while target / "lib" / name in aliases:
            if name in seen or len(seen) > 64:
                raise ValueError("Cyclic library alias")
            seen.add(name)
            name = aliases[target / "lib" / name]
        source = target / "lib" / name
        if not source.is_file() or source.is_symlink():
            raise ValueError("Unresolved library alias")
        if destination.exists():
            if destination.read_bytes() != source.read_bytes():
                raise ValueError("Conflicting library alias")
        else:
            destination.symlink_to(name)
    if not (target / "bin/tesseract").is_file():
        raise ValueError("Missing Tesseract binary")


def prepare(setup, decision):
    if decision["placement"] != "docker":
        raise PythonFailure(
            "runtime_unavailable", 409, "Tesseract is available only in Docker. Choose Docker before setup."
        )
    from spl.daemon.docker_source import pin_engine, owned
    from .task_docker import cleanup
    from .sandbox_profile import BASE_IMAGE
    from .personal_admission import check

    engine = pin_engine()
    arch = {"arm64": "aarch64", "amd64": "x86_64"}.get(engine.verify()["Architecture"], engine.verify()["Architecture"])
    spec = setup.pins["tesseract"]["artifacts"].get("Linux-" + arch)
    if not spec:
        raise PythonFailure(
            "runtime_unavailable", 409, "No pinned Tesseract runtime supports this Docker architecture."
        )
    identity = digest(spec)
    base = setup.cache / "task-engines/tesseract" / identity
    receipt = base / "ready.json"
    if (
        receipt.is_file()
        and json.loads(receipt.read_text()).get("identity") == identity
        and (base / "bin/tesseract").is_file()
    ):
        return str(base / "bin/tesseract"), identity
    demand = {
        "memory_bytes": 512 << 20,
        "cpu_millicores": 1000,
        "processes": 5,
        "disk_bytes": 512 << 20,
        "docker_memory_bytes": 256 << 20,
    }
    with setup.service.local_python.lock, setup.owner.lock:
        check(setup.service, demand)
        setup._state(hold=demand)
    packages = []
    for package in spec["packages"]:
        setup._guard()
        packed = setup._fetch(package)
        if packed is None:
            raise PythonFailure("task_cancelled", 409, "Tesseract setup was cancelled.")
        packages.append((package["name"], packed))
    staging = base.with_name(base.name + "-" + new_id())
    extract(packages, staging)
    proof = staging / "proof"
    proof.mkdir()
    proof.chmod(0o777)
    journal = setup.root / ("tesseract-" + new_id() + ".json")
    token = new_id().replace("-", "")
    record = {
        "endpoint": engine.endpoint,
        "engine_id": engine.identity,
        "name": "spl-ocr-setup-" + token,
        "cid": None,
        "labels": {"splime.kind": "task-runtime-setup", "splime.invocation": token},
        "create_attempted": False,
        "end_confirmed": False,
    }
    write_json(journal, record)
    setup._state(
        docker_journal=str(journal),
        dispatched=True,
        process_identity=None,
        process_directory=None,
        phase="Checking Tesseract libraries in Docker",
    )
    code = "import subprocess,json; a=subprocess.run(['ldd','/engine/bin/tesseract'],capture_output=True,text=True,timeout=15); b=subprocess.run(['/engine/bin/tesseract','--version'],capture_output=True,text=True,timeout=15); text=a.stdout+a.stderr+b.stdout+b.stderr; assert len(text)<65536 and a.returncode==b.returncode==0 and 'not found' not in text and 'version `' not in text and 'tesseract 5.5.0' in text; open('/proof/loader.json','w').write(json.dumps({'ldd':a.stdout,'version':b.stdout,'passed':True}))"
    config = {
        "Image": BASE_IMAGE,
        "User": "65532:65532",
        "Cmd": ["python", "-I", "-c", code],
        "Labels": record["labels"],
        "Env": ["LD_LIBRARY_PATH=/engine/lib", "PATH=/usr/local/bin:/usr/bin:/bin", "LANG=C.UTF-8"],
        "HostConfig": {
            "NetworkMode": "none",
            "ReadonlyRootfs": True,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges:true"],
            "PidsLimit": 32,
            "Memory": 256 << 20,
            "MemorySwap": 256 << 20,
            "NanoCpus": 1_000_000_000,
            "LogConfig": {"Type": "none", "Config": {}},
            "Mounts": [
                {"Type": "bind", "Source": str(staging), "Target": "/engine", "ReadOnly": True},
                {"Type": "bind", "Source": str(proof), "Target": "/proof", "ReadOnly": False},
            ],
        },
    }
    succeeded = False
    try:
        record["create_attempted"] = True
        write_json(journal, record)
        record["cid"] = engine.call("POST", "/containers/create?name=" + record["name"], config)["Id"]
        write_json(journal, record)
        engine.call("POST", "/containers/" + record["cid"] + "/start")
        deadline = time.monotonic() + 60
        while not setup.cancel_download.wait(0.1) and time.monotonic() < deadline:
            setup._guard()
            current = owned(engine, record)
            if current is None:
                break
            if current["State"].get("Running") is False:
                succeeded = current["State"].get("ExitCode") == 0
                break
    finally:
        if not cleanup(journal):
            raise PythonFailure("task_end_unknown", 409, "Tesseract setup has not confirmed Docker END.")
    if not succeeded or not (proof / "loader.json").is_file():
        raise PythonFailure(
            "runtime_unavailable",
            409,
            "Tesseract library compatibility failed in the pinned Docker image. Check Diagnostics; no host fallback was attempted.",
        )
    if base.exists():
        raise PythonFailure(
            "runtime_unavailable",
            409,
            "An incomplete Tesseract runtime exists. Review its diagnostics before cleanup and retry.",
        )
    staging.replace(base)
    write_json(
        receipt,
        {
            "identity": identity,
            "packages": spec["packages"],
            "loader": json.loads((base / "proof/loader.json").read_text()),
        },
    )
    return str(base / "bin/tesseract"), identity
