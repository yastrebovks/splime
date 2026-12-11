"""Personal environments built with the SDK's existing venv command strategy."""

from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
from threading import RLock

from spl.runtime_environment import default_venv_command_builder, venv_python_path
from spl.runtime_environment import provided_framework_dependencies, validate_provided_dependencies


class EnvironmentError(RuntimeError):
    """A bounded actionable setup diagnostic for the local owner."""


def write_json(path, value):
    path = Path(path)
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def find_python():
    candidates = [
        sys.executable,
        *(shutil.which(name) for name in ["python3", "python3.15", "python3.14", "python3.13"]),
    ]
    for candidate in dict.fromkeys(p for p in candidates if p):
        try:
            result = subprocess.run(
                [candidate, "-I", "-c", "import json,sys;print(json.dumps(list(sys.version_info[:3])))"],
                capture_output=True,
                text=True,
                timeout=5,
                check=True,
            )
            version = json.loads(result.stdout)
        except (OSError, subprocess.SubprocessError, ValueError):
            continue
        if compatible_version(version):
            return candidate, version
    raise EnvironmentError(
        "Python 3.13 or newer was not found. Install Python from python.org, then choose Set up Python again."
    )


def compatible_version(version):
    return (
        isinstance(version, list)
        and len(version) >= 2
        and all(type(n) is int for n in version[:2])
        and version[:2] >= [3, 13]
    )


def environment_version(path):
    """Read managed venv facts without running an older interpreter or .pth code."""
    cfg = Path(path) / "pyvenv.cfg"
    try:
        if not cfg.is_file() or cfg.stat().st_size > 8192:
            return None
        values = dict(line.split("=", 1) for line in cfg.read_text().splitlines() if "=" in line)
    except OSError:
        return None
    value = next((v.strip() for k, v in values.items() if k.strip() in {"version", "version_info"}), "")
    parts = value.split(".")
    return (
        [int(n) for n in parts[:2]] if len(parts) >= 2 and all(n.isascii() and n.isdigit() for n in parts[:2]) else None
    )


class Environment:
    def __init__(self, home):
        self.root = Path(home) / "python"
        self.root.mkdir(mode=0o700, exist_ok=True)
        self.lock = RLock()

    def status(self):
        path = self.root / "environment.json"
        if path.is_file():
            value = json.loads(path.read_text())
            if (
                compatible_version(value.get("version"))
                and isinstance(value.get("python"), str)
                and Path(value["python"]).is_file()
            ):
                return value
        return {
            "state": "not_ready",
            "python": None,
            "version": None,
            "trust_mode": "trusted_local",
            "notice": "Runs on this computer with your user permissions. Not a sandbox.",
        }

    def setup(self):
        with self.lock:
            current = self.status()
            if current["state"] == "ready":
                return current
            executable, version = find_python()
            path = self.root / "base"
            builder = default_venv_command_builder()
            spec = {"base_python": executable, "venv_path": path, "python_path": venv_python_path(path)}
            try:
                subprocess.run(builder.create_command(spec), capture_output=True, timeout=90, check=True)
            except (OSError, subprocess.SubprocessError) as exc:
                raise EnvironmentError(
                    "Python environment setup failed. Check available disk space and that Python includes venv, then try again."
                ) from exc
            result = {
                "state": "ready",
                "python": str(spec["python_path"]),
                "version": version,
                "base_python": executable,
                "builder": builder.name,
                "trust_mode": "trusted_local",
                "notice": "Runs on this computer with your user permissions. Not a sandbox.",
            }
            write_json(self.root / "environment.json", result)
            return result

    def function(self, solution):
        base = self.status()
        if base["state"] != "ready":
            raise EnvironmentError("Python is not ready. Open Setup and choose Set up Python.")
        if provided_framework_dependencies(solution["dependencies"]):
            if solution.get("code_placement") or solution.get("dependency_lock"):
                raise EnvironmentError(
                    "This Function has a reviewed artifact placement. It cannot use the provided SDK interpreter without verifying that exact artifact lock. Preserve this version and create a separately reviewed ordinary owner version to use the installed SDK."
                )
            try:
                validate_provided_dependencies(solution["dependencies"])
            except ValueError as exc:
                raise EnvironmentError(str(exc)) from exc
            return sys.executable, [], None
        if not solution["dependencies"]:
            return base["python"], [], None
        path = self.root / "environments" / solution["id"]
        path.parent.mkdir(mode=0o700, exist_ok=True)
        ready = path / "personal-ready.json"
        python = venv_python_path(path)
        if ready.is_file() and python.is_file():
            if not compatible_version(environment_version(path)):
                raise EnvironmentError(
                    "This Function environment needs Python 3.13 or newer. Create a new Function version to prepare a compatible environment; the old environment is preserved."
                )
            return str(python), [], None
        builder = default_venv_command_builder()
        spec = {"base_python": base["base_python"], "venv_path": path, "python_path": python}
        commands = [
            {"phase": "preparing_environment", "command": builder.create_command(spec)},
            {"phase": "installing_dependencies", "command": builder.install_command(spec, solution["dependencies"])},
        ]
        if solution.get("code_placement"):
            from ..sandbox_dependencies import transfer

            lock = solution.get("dependency_lock")
            if not lock:
                raise EnvironmentError("Review the exact host dependency lock before running this code.")
            wheels = transfer(lock, Path(solution["code_placement"]["wheel_directory"]))
            commands[1]["command"] = [
                str(python),
                "-I",
                "-m",
                "pip",
                "install",
                "--no-index",
                "--no-deps",
                "--disable-pip-version-check",
                *[str(wheels / w["filename"]) for w in lock["packages"]],
            ]
        return str(python), commands, str(ready)
