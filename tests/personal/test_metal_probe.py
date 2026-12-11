"""Metal detection must not load the driver into Personal's owner process."""

from pathlib import Path
from types import SimpleNamespace
import subprocess
import sys

import pytest

from spl.personal import metal_probe


@pytest.fixture(autouse=True)
def clear_probe():
    metal_probe.metal_available.cache_clear()
    yield
    metal_probe.metal_available.cache_clear()


@pytest.mark.parametrize(
    "reply,available,state", [("available\n", True, "Ready"), ("unavailable\n", False, "Unsupported")]
)
def test_actual_probe_is_isolated_bounded_and_cached(monkeypatch, reply, available, state):
    calls = []
    monkeypatch.setattr(metal_probe.platform, "system", lambda: "Darwin")

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(returncode=0, stdout=reply)

    monkeypatch.setattr(metal_probe.subprocess, "run", run)
    assert metal_probe.metal_available() is available
    assert metal_probe.metal_status()["state"] == state
    assert metal_probe.metal_available() is available
    assert len(calls) == 1
    command, options = calls[0]
    assert command == [sys.executable, "-I", "-B", str(Path(metal_probe.__file__).resolve()), "--check"]
    assert options == dict(
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=3, check=False
    )
    metal_probe.metal_available.cache_clear()
    assert metal_probe.metal_available() is available
    assert len(calls) == 2


@pytest.mark.parametrize("failure", ["timeout", "launch", "exit", "protocol"])
def test_probe_failure_is_unknown_not_confirmed_absence(monkeypatch, failure):
    monkeypatch.setattr(metal_probe.platform, "system", lambda: "Darwin")

    def run(command, **kwargs):
        if failure == "timeout":
            raise subprocess.TimeoutExpired(command, 3)
        if failure == "launch":
            raise OSError("test executable unavailable")
        return SimpleNamespace(returncode=2 if failure == "exit" else 0, stdout="invalid")

    monkeypatch.setattr(metal_probe.subprocess, "run", run)
    assert metal_probe.metal_available() is False  # Existing boolean API stays compatible.
    status = metal_probe.metal_status()
    assert status["available"] is None
    assert status["state"] == "Unknown"
    assert "Retry hardware detection" in status["reason"]


def test_non_macos_does_not_start_a_child(monkeypatch):
    monkeypatch.setattr(metal_probe.platform, "system", lambda: "Linux")
    monkeypatch.setattr(metal_probe.subprocess, "run", lambda *a, **k: pytest.fail("unexpected child"))
    assert metal_probe.metal_available() is False
    assert metal_probe.metal_status()["state"] == "Unsupported"


def test_hardware_inventory_preserves_unknown_detection(monkeypatch, tmp_path):
    from spl import hardware as inventory

    monkeypatch.setenv("SPL_MODEL_CACHE", str(tmp_path))
    monkeypatch.setattr(inventory.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(inventory.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(inventory, "_read", lambda command: None)
    monkeypatch.setattr(
        metal_probe,
        "metal_status",
        lambda: {"available": None, "state": "Unknown", "reason": "Retry hardware detection."},
    )
    gpu = inventory.hardware()["gpus"][0]
    assert gpu["available"] is None
    assert gpu["state"] == "Unknown"
    assert gpu["reason"] == "Retry hardware detection."
