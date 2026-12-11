"""Development release identity check; no plugin runtime dependency."""

from pathlib import Path
import json
import tomllib
from tools.generate_release_identity import render_sdk_client_pin
from tools.release_chain import ReleaseChainError
import pytest


def test_release_identity_updates_a_stale_jupyter_sdk_pin():
    source = '[project]\ndependencies = ["splime==0.6.0", "jupyter_server>=2"]\n'
    result = tomllib.loads(render_sdk_client_pin(source, "0.6.2"))
    assert result["project"]["dependencies"] == ["splime==0.6.2", "jupyter_server>=2"]
    with pytest.raises(ReleaseChainError):
        render_sdk_client_pin("[project]\ndependencies=[]", "0.6.2")


def test_optional_workspace_plugin_cannot_lag_the_sdk_release_contract():
    sdk = Path(__file__).parents[2]
    plugin = sdk.parent / "spl-plugin/pyproject.toml"
    version = json.loads((sdk / "release-contract.json").read_text())["version"]
    assert tomllib.loads((sdk / "pyproject.toml").read_text())["project"]["version"] == version
    if plugin.is_file():
        assert f"splime=={version}" in tomllib.loads(plugin.read_text())["project"]["dependencies"]
