"""Installed framework compatibility uses Python package version ordering."""

from types import SimpleNamespace
from pathlib import Path
import sys

import pytest

from spl import runtime_environment


@pytest.mark.parametrize("version", ["0.6.0.dev195+local120.1", "0.4.9+local", "0.4.13"])
def test_newer_framework_versions_satisfy_embedded_minimum(monkeypatch, version):
    monkeypatch.setattr(
        runtime_environment, "installed_framework_distribution", lambda: SimpleNamespace(version=version)
    )
    assert (
        runtime_environment.validate_installed_framework(runtime_environment.PUBLIC_EMBEDDED_EXECUTOR)["version"]
        == version
    )


@pytest.mark.parametrize("version", ["0.4.8", "0.4.9rc1", "invalid"])
def test_older_or_invalid_framework_versions_remain_incompatible(monkeypatch, version):
    monkeypatch.setattr(
        runtime_environment, "installed_framework_distribution", lambda: SimpleNamespace(version=version)
    )
    with pytest.raises(ValueError, match="required minimum version"):
        runtime_environment.validate_installed_framework(runtime_environment.PUBLIC_EMBEDDED_EXECUTOR)


def test_embedded_health_probe_accepts_the_installed_development_build():
    from spl.embedded import EmbeddedBackend

    assert EmbeddedBackend._environment_healthy(Path(sys.executable))
