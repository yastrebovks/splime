"""Console-only post releases preserve the exact server compatibility identity."""

from copy import deepcopy
import pytest
from tools.build_console_artifact import _validate_contract, ConsoleArtifactError
from tools.generate_release_identity import console_build_identity, console_source_identity
from tools.deploy_console_release import console_base_version
from tools.release_chain import load_json
from pathlib import Path

BASE = load_json(Path(__file__).resolve().parents[2] / "release-contract.json")


def contract(version="0.6.3.post1", identity="splime-0.6.3"):
    c = deepcopy(BASE)
    c.update(version="0.6.3", source_tag="v0.6.3", release_id=identity)
    for component in ("framework", "daemon", "server"):
        c["components"][component].update(version="0.6.3", source_ref="v0.6.3")
    c["components"]["console"].update(version=version, source_ref="v" + version)
    return c


def test_post_release_accepts_exact_server_base():
    c = contract()
    _validate_contract(c)
    b = console_build_identity(c, source_commit="a" * 40, built_at="2026-12-03T00:00:00+00:00")
    assert b["version"] == "0.6.3.post1" and b["release_id"] == "splime-0.6.3"
    assert console_base_version(b["version"]) == "0.6.3"


def test_post_release_source_identity_preserves_component_version_without_build_evidence():
    c = contract()
    c["components"]["console"]["source_commit"] = "a" * 40

    declaration = console_source_identity(c)

    assert declaration["version"] == "0.6.3.post1"
    assert declaration["release_id"] == "splime-0.6.3"
    assert declaration["evidence_state"] == "declared"
    assert declaration["source"]["ref"] == "v0.6.3.post1"
    assert declaration["source"]["commit"] is None
    assert declaration["build"] == {"built_at": None}


@pytest.mark.parametrize(
    "version,identity",
    [
        ("0.6.4.post1", "splime-0.6.3"),
        ("0.6.3.dev1", "splime-0.6.3"),
        ("0.6.3+local", "splime-0.6.3"),
        ("0.6.3.rc1", "splime-0.6.3"),
        ("0.6.3.post1", "splime-0.6.4"),
    ],
)
def test_post_release_rejects_other_versions_and_identities(version, identity):
    with pytest.raises(ConsoleArtifactError):
        _validate_contract(contract(version, identity))


def test_deploy_checks_both_server_identity_authorities():
    from tools.deploy_console_release import assert_server_identity

    good = {
        "declared": {"version": "0.6.3", "release_id": "splime-0.6.3"},
        "deployment": {"version": "0.6.3", "release_id": "splime-0.6.3"},
    }
    assert_server_identity(good, "0.6.3.post1")
    for key in ["declared", "deployment"]:
        for field, value in [
            ("version", "0.6.4"),
            ("version", "0.6.3.dev1"),
            ("version", "0.6.3+local"),
            ("release_id", "splime-0.6.4"),
        ]:
            bad = deepcopy(good)
            bad[key][field] = value
            with pytest.raises(ValueError):
                assert_server_identity(bad, "0.6.3.post1")


@pytest.mark.parametrize("version", ["0.6.4.post1", "0.6.3.dev1", "0.6.3+local", "0.6.3.rc1"])
def test_deployer_refuses_wrong_console_base_or_suffix(version):
    from tools.deploy_console_release import assert_server_identity

    good = {
        "declared": {"version": "0.6.3", "release_id": "splime-0.6.3"},
        "deployment": {"version": "0.6.3", "release_id": "splime-0.6.3"},
    }
    with pytest.raises(ValueError):
        assert_server_identity(good, version)


def test_builder_refuses_mismatched_server_component():
    c = contract()
    c["components"]["server"]["version"] = "0.6.4"
    with pytest.raises(ConsoleArtifactError):
        _validate_contract(c)
