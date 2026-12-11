"""Stage 2 retains Python 3.13 as the minimum, including task environments."""

import json
from pathlib import Path
from types import SimpleNamespace
import pytest
from spl.personal.local_python import environment


def test_local_environment_never_selects_python_312(monkeypatch):
    attempts = []
    monkeypatch.setattr(environment.sys, "executable", "/test/python3.12")
    monkeypatch.setattr(environment.shutil, "which", lambda name: "/test/" + name)

    def probe(args, **kwargs):
        attempts.append(args[0])
        version = [3, 13, 7] if args[0] == "/test/python3.13" else [3, 12, 9]
        return SimpleNamespace(stdout=json.dumps(version))

    monkeypatch.setattr(environment.subprocess, "run", probe)
    selected, version = environment.find_python()
    assert selected == "/test/python3.13" and version[:2] == [3, 13]
    assert "/test/python3.11" not in attempts and "/test/python3.10" not in attempts


def test_no_compatible_python_has_actionable_minimum_diagnostic(monkeypatch):
    monkeypatch.setattr(environment.sys, "executable", "/test/python3.12")
    monkeypatch.setattr(environment.shutil, "which", lambda _: None)
    monkeypatch.setattr(environment.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout="[3,12,9]"))
    with pytest.raises(environment.EnvironmentError, match=r"Python 3\.13"):
        environment.find_python()


def test_existing_312_task_environment_is_not_ready(tmp_path):
    env = environment.Environment(tmp_path)
    python = tmp_path / "python312"
    python.touch()
    environment.write_json(
        env.root / "environment.json", {"state": "ready", "python": str(python), "version": [3, 12, 9]}
    )
    assert env.status()["state"] == "not_ready"


def test_existing_function_venv_cannot_keep_running_python_312(tmp_path):
    from spl.runtime_environment import venv_python_path

    env = environment.Environment(tmp_path)
    base = tmp_path / "base-python"
    base.touch()
    environment.write_json(
        env.root / "environment.json",
        {"state": "ready", "python": str(base), "version": [3, 13, 14], "base_python": str(base)},
    )
    function = {"id": "function-id", "dependencies": ["example==1.0"]}
    directory = env.root / "environments" / function["id"]
    directory.mkdir(parents=True)
    python = venv_python_path(directory)
    python.parent.mkdir(parents=True, exist_ok=True)
    python.touch()
    (directory / "pyvenv.cfg").write_text("implementation = CPython\nversion_info = 3.12.9.final.0\n")
    environment.write_json(directory / "personal-ready.json", {"ready": True, "dependencies": function["dependencies"]})
    with pytest.raises(environment.EnvironmentError, match=r"Python 3\.13"):
        env.function(function)
