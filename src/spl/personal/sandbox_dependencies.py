"""Reviewed binary-only PyPI metadata and hash-bound offline Docker wheels."""

from pathlib import Path
import hashlib
import json
import os
import re
import shutil
import sys
import tomllib
import time
import fcntl
import difflib
from urllib.parse import urlsplit, unquote
from packaging.tags import compatible_tags, cpython_tags
from packaging.utils import parse_wheel_filename, canonicalize_name
from .local_python.service import PythonFailure
from .validation import digest

from .model_transport import HTTPTransport
from .model_catalog import ModelError


class PyPITransport(HTTPTransport):
    # Provider CRC32/MD5 hints are never identity: the reviewed SHA256 is required.
    ignored_response_headers = frozenset({"x-goog-hash"})

    def validate_url(self, url):
        u = urlsplit(url)
        if (
            not isinstance(url, str)
            or len(url) > 4096
            or any(ord(c) < 33 or ord(c) > 126 for c in url)
            or u.scheme != "https"
            or u.netloc != "files.pythonhosted.org"
            or u.query
            or u.fragment
            or "\\" in url
        ):
            raise ModelError("source_denied")
        return "https", "files.pythonhosted.org", 443, u.path or "/"


def error(code, message, status=422):
    raise PythonFailure(code, status, message)


def stdlib_module_name(value):
    if not isinstance(value, str):
        return None
    name = value.strip()
    if (
        re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*(?:\.[A-Za-z_][A-Za-z_0-9]*)*", name)
        and name.split(".")[0].lower() in sys.stdlib_module_names
    ):
        return name
    return None


def dependency_preview(requirements):
    """Classify declared names before *any* index/resolver access; never import them."""
    from packaging.requirements import Requirement

    stdlib = set(sys.stdlib_module_names) | {"__future__"}
    popular = {
        "requests",
        "numpy",
        "pandas",
        "pydantic",
        "scipy",
        "torch",
        "tensorflow",
        "flask",
        "django",
        "fastapi",
        "pillow",
        "beautifulsoup4",
        "httpx",
        "aiohttp",
        "sqlalchemy",
        "pytest",
        "jsonschema",
        "colorama",
        "urllib3",
        "pyyaml",
        "typing-extensions",
        "python-dateutil",
        "scikit-learn",
        "setuptools",
        "pip",
        "uv",
        "mcp",
        "openai",
    }
    installed = []
    standard = []
    suspicious = []
    for value in requirements:
        direct = stdlib_module_name(value)
        if direct:
            standard.append({"name": direct, "status": "standard library, not installed"})
            continue
        name = Requirement(value).name
        root = name.split(".")[0]
        if root.lower() in stdlib:
            standard.append({"name": name, "status": "standard library, not installed"})
            continue
        installed.append(value)
        normalized = canonicalize_name(name)
        choices = sorted(n for n in stdlib | popular if len(n) >= 4 and canonicalize_name(n) != normalized)
        if name not in popular:
            matches = difflib.get_close_matches(normalized, choices, n=1, cutoff=0.82)
            if matches:
                suspicious.append(
                    {
                        "name": name,
                        "similar_to": matches[0],
                        "warning": name
                        + " resembles "
                        + matches[0]
                        + ". Check the exact package spelling before contacting PyPI.",
                    }
                )
    return {"install": installed, "standard_library": standard, "suspicious": suspicious}


def uv_binary():
    # Use the SDK's pinned binary, independent of a user's PATH or temporary uvx.
    try:
        import uv

        return uv.find_uv_bin()
    except (ImportError, FileNotFoundError):
        error("sandbox_resolver_missing", "Install the SDK dependency uv==0.11.25 to review Docker dependencies.")


def resolve(dependencies, directory, *, machine, python, operation_id, aborted=None, on_accepted=None, host=False):
    preview = dependency_preview(dependencies)
    dependencies = preview["install"]
    directory = Path(directory)
    directory.mkdir(mode=0o700, exist_ok=True)
    source = directory / "requirements.in"
    source.write_text("\n".join(dependencies) + "\n")
    output = directory / "pylock.toml"
    architecture = {"aarch64": "aarch64", "arm64": "aarch64", "x86_64": "x86_64", "amd64": "x86_64"}.get(machine)
    if architecture is None:
        error(
            "sandbox_architecture_unsupported",
            "This Docker CPU architecture is not supported for reviewed binary dependencies.",
        )
    if not dependencies:
        lock = {
            "schema_version": 1,
            "python_version": "3.13",
            "machine": architecture,
            "packages": [],
            "total_bytes": 0,
            "resolver": "standard library, not installed",
        }
        return {**lock, "digest": digest(lock)}
    env = {k: v for k, v in os.environ.items() if k in {"PATH", "HOME", "TMPDIR", "SYSTEMROOT"}}
    target = (
        (architecture + "-apple-darwin" if sys.platform == "darwin" else architecture + "-unknown-linux-gnu")
        if host
        else architecture + "-manylinux_2_28"
    )
    python_version = str(sys.version_info.major) + "." + str(sys.version_info.minor) if host else "3.13"
    command = [
        uv_binary(),
        "--no-config",
        "--no-cache",
        "pip",
        "compile",
        str(source),
        "--format",
        "pylock.toml",
        "--output-file",
        str(output),
        "--python",
        sys.executable,
        "--python-version",
        python_version,
        "--python-platform",
        target,
        "--only-binary",
        ":all:",
        "--no-python-downloads",
        "--index-url",
        "https://pypi.org/simple",
        "--keyring-provider",
        "disabled",
    ]
    task = python.start_preparation(command, env, operation_id_value=operation_id, timeout=60)
    if on_accepted:
        on_accepted(task)
    deadline = time.monotonic() + 65
    while task["state"] not in {"succeeded", "failed", "cancelled", "timed_out", "interrupted", "unknown"}:
        if aborted and aborted():
            python.cancel(task["id"])
        if time.monotonic() >= deadline:
            python.cancel(task["id"])
            error(
                "sandbox_dependency_preparation_unknown",
                "Dependency preparation END is not confirmed. Its existing task reservation remains held; no code was executed.",
                409,
            )
        time.sleep(0.05)
        task = python.task(task["id"])
    if not task["exit_confirmed"]:
        error(
            "sandbox_dependency_preparation_unknown",
            "Dependency metadata helper END is unproven. Its task keeps the resource reservation; no code was executed.",
            409,
        )
    if task["state"] != "succeeded" or not output.is_file():
        error(
            "sandbox_dependency_resolution_failed",
            "Binary-only Linux/Python3.13 dependency metadata did not complete. Check its preparation task. No source/build hooks were executed.",
        )
    try:
        data = tomllib.loads(output.read_text())
    except (ValueError, OSError):
        error("sandbox_dependency_resolution_failed", "The dependency resolver returned invalid lock metadata.")
    platforms = ["manylinux_2_" + str(n) + "_" + architecture for n in range(28, 16, -1)] + [
        "manylinux2014_" + architecture,
        "linux_" + architecture,
    ]
    tags = list(cpython_tags((3, 13), platforms=platforms)) + list(
        compatible_tags((3, 13), interpreter="cp313", platforms=platforms)
    )
    rank = {t: i for i, t in enumerate(tags)}
    if host:
        from packaging.tags import sys_tags

        rank = {t: i for i, t in enumerate(sys_tags())}
    packages = data.get("packages")
    if data.get("lock-version") != "1.0" or type(packages) is not list or not 1 <= len(packages) <= 128:
        error("sandbox_dependency_resolution_failed", "Expected at most128 binary-only PyPI packages.")
    wheels = []
    for package in packages:
        if set(package) - {"name", "version", "wheels", "marker", "requires-python"} or "marker" in package:
            error(
                "sandbox_dependency_resolution_failed",
                "Conditional or non-wheel lock entries need a more specific dependency declaration.",
            )
        matches = []
        for wheel in package.get("wheels", []):
            u = urlsplit(wheel.get("url", ""))
            name = unquote(u.path.rsplit("/", 1)[-1])
            hash = wheel.get("hashes", {}).get("sha256")
            size = wheel.get("size")
            if (
                u.scheme != "https"
                or u.netloc != "files.pythonhosted.org"
                or u.query
                or u.fragment
                or not re.fullmatch("[A-Za-z0-9_.+-]+\\.whl", name)
                or type(size) is not int
                or not 0 < size <= 2 << 30
                or not isinstance(hash, str)
                or re.fullmatch("[a-f0-9]{64}", hash) is None
            ):
                error(
                    "sandbox_dependency_resolution_failed",
                    "Only exact HTTPS PyPI wheel URLs with size and SHA256 may enter this lock.",
                )
            try:
                distribution, wheel_version, _, wheel_tags = parse_wheel_filename(name)
            except ValueError:
                error("sandbox_dependency_resolution_failed", "The resolver returned an invalid wheel filename.")
            if (
                canonicalize_name(distribution) != canonicalize_name(package["name"])
                or str(wheel_version) != package["version"]
            ):
                error("sandbox_dependency_resolution_failed", "Wheel identity differs from its package lock.")
            compatible = wheel_tags & rank.keys()
            if compatible:
                matches.append(
                    (
                        min(rank[t] for t in compatible),
                        {
                            "name": package["name"],
                            "version": package["version"],
                            "filename": name,
                            "url": wheel["url"],
                            "bytes": size,
                            "sha256": hash,
                        },
                    )
                )
        if not matches:
            error(
                "sandbox_dependency_resolution_failed",
                "No compatible Linux/Python3.13 binary wheel for "
                + package["name"]
                + ". Source builds are unavailable.",
            )
        wheels.append(min(matches, key=lambda x: x[0])[1])
    lock = {
        "schema_version": 1,
        "python_version": python_version,
        "machine": architecture,
        "packages": wheels,
        "total_bytes": sum(w["bytes"] for w in wheels),
        "resolver": "uv0.11.25 binary-only PyPI",
    }
    if host:
        lock["platform"] = sys.platform
    return {**lock, "digest": digest(lock)}


def transfer(lock, directory, *, transport_factory=None, aborted=None):
    # Same bounded/range/SHA implementation as model artifacts, separate owned destination.
    from threading import Event
    from .native_artifacts import NativeArtifacts
    from .model_transport import HTTPTransport
    from .model_catalog import ModelError

    directory = Path(directory)
    from .database import safe_directory
    from spl.hardware import cache_directory

    os.close(safe_directory(directory))
    cache = cache_directory() / "sandbox-wheels"
    os.close(safe_directory(cache))

    class Cancel:
        def is_set(self):
            return bool(aborted and aborted())

    class Transfer(NativeArtifacts):
        cancel_download = Cancel()
        response = None
        cache = directory
        artifact_transport_factory = staticmethod(transport_factory or PyPITransport)

        def _artifact(self, file):
            return cache / (file["sha256"] + ".whl")

        def _state(self, **changes):
            pass

    try:
        with (cache / "download.lock").open("a") as lease:
            deadline = time.monotonic() + 60
            while True:
                try:
                    fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if aborted and aborted():
                        error(
                            "sandbox_dependency_download_cancelled",
                            "Dependency preparation was cancelled before execution.",
                            409,
                        )
                    if time.monotonic() >= deadline:
                        error(
                            "sandbox_dependency_transfer_busy",
                            "Another binary-wheel transfer did not finish within60seconds. No code was executed.",
                            409,
                        )
                    time.sleep(0.05)
            for wheel in lock["packages"]:
                artifact = Transfer()._fetch(
                    {
                        "name": wheel["filename"],
                        "bytes": wheel["bytes"],
                        "sha256": wheel["sha256"],
                        "sources": [wheel["url"]],
                    },
                    weights=False,
                )
                if artifact is None:
                    error(
                        "sandbox_dependency_download_cancelled",
                        "Dependency preparation was cancelled before source execution.",
                        409,
                    )
                target = directory / wheel["filename"]
                if not target.exists():
                    shutil.copyfile(artifact, target)
    except (OSError, ModelError):
        error(
            "sandbox_dependency_download_failed",
            "A reviewed binary wheel could not be downloaded and verified. No code was executed.",
        )
    for wheel in lock["packages"]:
        path = directory / wheel["filename"]
        if not path.is_file() or path.stat().st_size != wheel["bytes"]:
            error("sandbox_dependency_download_failed", "The reviewed wheel set is incomplete.")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != wheel["sha256"]:
                error("sandbox_dependency_download_failed", "A reviewed wheel changed after download.")
    return directory
