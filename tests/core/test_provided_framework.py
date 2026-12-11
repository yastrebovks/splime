"""Exact requirements for a provided SDK never become installer inputs."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from spl import runtime_environment as runtime
from spl.daemon_client import ClientError
from spl.public_contract import CURRENT_PROCESS_CONTRACT


def lock(requirements=None, artifacts=None):
    return {
        **runtime.runtime_lock_document(
            python="3.13",
            requirements=[],
            executor=runtime.PUBLIC_EMBEDDED_EXECUTOR,
            artifacts=artifacts or [],
            policy={
                "name": runtime.PUBLIC_RUNTIME_POLICY_NAME,
                "version": runtime.PUBLIC_RUNTIME_POLICY_VERSION,
                "spdx_allowlist": list(runtime.PUBLIC_RUNTIME_SPDX_ALLOWLIST),
                "wheel_policy": "non-yanked-universal-pure-python-only",
            },
            resolver={"name": runtime.PUBLIC_RUNTIME_RESOLVER_NAME, "version": 1},
            **({"framework_requirements": requirements} if requirements is not None else {}),
        ),
        "names": ["root"],
    }


def provided(monkeypatch, version="0.6.3"):
    monkeypatch.setattr(runtime, "installed_framework_distribution", lambda: SimpleNamespace(version=version))


def test_v4_is_separate_and_v3_identity_is_unchanged(monkeypatch):
    provided(monkeypatch)
    old = lock()
    new = lock([{"requirement": "splime==0.6.3", "extras": []}])
    assert old["schema"] == "spl.public_runtime_lock.v3" and old["schema_version"] == 3
    assert "framework_requirements" not in old
    assert new["schema"] == "spl.public_runtime_lock.v4" and new["schema_version"] == 4
    assert new["requirements"] == new["artifacts"] == []
    assert new["framework_requirements"] == [{"requirement": "splime==0.6.3", "extras": []}]
    assert runtime.validate_runtime_lock({**new, "names": ["root"]}) == {**new, "names": ["root"]}
    assert lock() == old
    assert runtime.environment_identity(new, interpreter_abi="test") != runtime.environment_identity(
        old, interpreter_abi="test"
    )
    changed = deepcopy(new)
    changed["framework_requirements"][0]["requirement"] = "splime==0.6.4"
    with pytest.raises(ValueError, match="hash"):
        runtime.validate_runtime_lock({**changed, "names": ["root"]})


@pytest.mark.parametrize(
    "requirements",
    [
        [],
        [{"requirement": "httpx==0.28.1", "extras": []}],
        [{"requirement": "splime[other]==0.6.3", "extras": []}],
        [{"requirement": "splime==0.6.3", "extras": ["other"]}],
        [{"requirement": "splime @ https://example.test/sdk.whl", "extras": []}],
        [{"requirement": "splime", "extras": []}],
    ],
)
def test_framework_requirements_are_closed_and_cannot_request_installation(requirements):
    with pytest.raises(ValueError):
        lock(requirements)


def test_exact_framework_mismatch_fails_before_environment_or_execution(monkeypatch):
    provided(monkeypatch, "0.6.4")
    requirements = [{"requirement": "splime==0.6.3", "extras": []}]
    with pytest.raises(ValueError, match="splime==0.6.3.*0.6.4"):
        runtime.validate_framework_requirements(requirements)
    with pytest.raises(ValueError, match="splime==0.6.3"):
        runtime.environment_identity(lock(requirements), interpreter_abi="test")
    # A precomputed authority does not bypass the explicit compatibility check.
    with pytest.raises(ValueError, match="splime==0.6.3"):
        runtime.environment_identity(
            lock(requirements),
            interpreter_abi="test",
            framework_identity={"project": "splime", "version": "0.6.4", "contract": "spl.public_embedded_host.v1"},
        )


def test_framework_constraints_include_transitive_specifiers(monkeypatch):
    provided(monkeypatch)
    requirements = [{"requirement": "splime>=0.6.0,<0.7", "extras": []}, {"requirement": "splime==0.6.3", "extras": []}]
    assert runtime.validate_framework_requirements(requirements)["version"] == "0.6.3"
    with pytest.raises(ValueError, match="0.7"):
        runtime.validate_framework_requirements(requirements + [{"requirement": "splime>=0.7", "extras": []}])


def test_current_process_requires_capability_and_checks_framework_before_user_code(monkeypatch):
    from spl import public_inprocess

    provided(monkeypatch)
    monkeypatch.setattr(public_inprocess, "installed_framework_distribution", lambda: SimpleNamespace(version="0.6.3"))
    manifest = {
        "kind": "function",
        "framework_requirements": [{"requirement": "splime==0.6.3", "extras": []}],
        "required_capabilities": [CURRENT_PROCESS_CONTRACT["framework"], "spl.public_provided_framework.v1"],
    }
    public_inprocess.admit(manifest, args=[], kwargs={}, timeout_seconds=None)
    missing = deepcopy(manifest)
    missing["required_capabilities"].pop()
    with pytest.raises(ClientError, match="public_framework_incompatible"):
        public_inprocess.admit(missing, args=[], kwargs={}, timeout_seconds=None)
    provided(monkeypatch, "0.6.4")
    with pytest.raises(ClientError, match="public_framework_incompatible.*splime==0.6.3"):
        public_inprocess.admit(manifest, args=[], kwargs={}, timeout_seconds=None)


def test_v4_runtime_requires_manifest_capability_before_materialization(monkeypatch):
    from spl.embedded import EmbeddedBackend

    provided(monkeypatch)
    document = lock([{"requirement": "splime==0.6.3", "extras": []}])
    manifest = {"runtime_locks": [document]}
    backend = object.__new__(EmbeddedBackend)
    with pytest.raises(ClientError, match="provided-framework capability"):
        backend._runtime_locks(manifest)
    manifest["required_capabilities"] = ["spl.public_provided_framework.v1"]
    assert backend._runtime_locks(manifest) == [document]


def test_v4_cannot_omit_an_included_transitive_framework_constraint():
    from .test_prompt03d_runtime_closure import _artifact, _wheel

    artifact = _artifact(
        "bridge",
        "1",
        _wheel("bridge", "1"),
        source={"kind": "official-pypi", "url": "https://files.pythonhosted.org/packages/bridge.whl"},
    )
    constraint = {
        "requirement": 'splime>=0.7; python_version >= "3.13"',
        "marker": 'python_version >= "3.13"',
        "extras": [],
        "included": True,
    }
    artifact["evaluated_requirements"] = [constraint]
    with pytest.raises(ValueError, match="included.*framework"):
        lock([{"requirement": "splime==0.6.3", "extras": []}], artifacts=[artifact])
    complete = [
        {"requirement": "splime==0.6.3", "extras": []},
        {"requirement": constraint["requirement"], "extras": []},
    ]
    assert lock(complete, artifacts=[artifact])["framework_requirements"] == complete
    artifact["evaluated_requirements"][0]["included"] = False
    assert lock([{"requirement": "splime==0.6.3", "extras": []}], artifacts=[artifact])["schema_version"] == 4
