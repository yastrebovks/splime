"""Public Personal requests: source inspection is static and limits are real."""

import pytest
from spl.personal import new_id
from .test_local_control import local as local, login
from .test_inference07 import runtime as runtime, load
from .test_models06 import models as models


@pytest.mark.asyncio
async def test_source_signature_without_executing_source(local):
    service, auth, _, app = local
    client, headers = await login(app, auth)
    source = 'raise RuntimeError("MUST NOT EXECUTE")\ndef add(a: int, b: int = 2) -> int:\n    return a + b\n'
    response = await client.post(
        "/personal/v1/solution-sources/inspect", headers=headers, json={"text": source, "entrypoint": None}
    )
    assert response.status_code == 200
    data = (await response.get_json())["data"]
    assert data["selected"] == "add"
    assert data["functions"][0]["input_schema"] == {
        "type": "object",
        "properties": {"a": {"type": "integer"}, "b": {"type": "integer", "default": 2}},
        "required": ["a"],
        "additionalProperties": False,
    }
    assert service.registry.store.list_runs() == []


def test_threads_default_respects_cores_and_existing_preparation_reserve(monkeypatch):
    from spl.personal.launch_options import defaults, command_arguments

    monkeypatch.setattr("spl.personal.resource_defaults.performance_cores", lambda: 8)
    assert defaults({"cpu_millicores": 6000})["model_cpu_threads"] == 5
    assert defaults({"cpu_millicores": 10000})["model_cpu_threads"] == 8
    assert defaults({"cpu_millicores": 2000})["model_cpu_threads"] == 1
    assert command_arguments({"cpu_threads": 3, "gpu_layers": 12}) == [
        "--threads",
        "3",
        "--threads-batch",
        "3",
        "--n-gpu-layers",
        "12",
    ]


def test_gpu_selection_uses_only_the_selected_supported_runtime(monkeypatch):
    from spl.personal.launch_options import resolve
    from spl.personal.model_catalog import ModelError

    monkeypatch.setattr("spl.personal.launch_options.platform.system", lambda: "Darwin")
    entry = {"technical": {"runtime": {"platform": {"accelerator": "metal"}}}}
    limits = {"cpu_millicores": 6000, "gpu_use": "on", "gpu_layers": 7}
    assert resolve(limits, entry)["gpu_layers"] == 7
    assert resolve(dict(limits, gpu_use="off"), entry)["gpu_layers"] == 0
    entry["technical"]["runtime"]["platform"]["accelerator"] = "cpu"
    assert resolve(dict(limits, gpu_use="auto"), entry)["gpu_layers"] == 0
    with pytest.raises(ModelError, match="gpu_runtime_unsupported"):
        resolve(limits, entry)


def test_launch_preference_change_invalidates_old_qualification_without_changing_loaded_model(runtime):
    service, entry, _ = runtime
    op, loaded = load(runtime)
    original = loaded["result"]["entry"]
    exact = service._tuple(original)
    policy = service.host.policy()
    service.host.mutate(
        "policy",
        dict(
            schema_version=1,
            operation_id=new_id(),
            expected_revision=policy["revision"],
            limits=dict(policy["limits"], cpu_millicores=3000, model_cpu_threads=2),
        ),
    )
    assert service._tuple(original) == exact
    changed = service._entry(entry["id"], entry["revision"], entry["technical"]["settings"])
    assert service._tuple(changed)["digest"] != exact["digest"]
    assert service.operation(op)["state"] == "ready"
    assert original["launch_options"]["cpu_threads"] == 1


def test_traceback_exports_object_frames_and_owner_requested_exception_text():
    from spl.personal.solution_guest85 import bounded_traceback

    raw = b'Traceback (most recent call last):\n  File "/private/secret/project/abc.yaml", line 8, in divide\n    return SECRET / 0\nZeroDivisionError: division by zero\n'
    value = bounded_traceback(raw, "divide")
    assert (
        value
        == 'Traceback (most recent call last):\n  File "<Object divide>", line 8, in divide\nZeroDivisionError: division by zero'
    )
    assert "secret" not in value and "SECRET" not in value
    assert bounded_traceback(b"ZeroDivisionError: private text", "divide") is None


@pytest.mark.asyncio
async def test_source_multiple_functions_requires_selection_and_never_evaluates_defaults(local):
    _, auth, _, app = local
    client, headers = await login(app, auth)
    source = (
        'def first(x: str = "hello") -> str:\n    return x\ndef second(n: int = dangerous()) -> int:\n    return n\n'
    )
    response = await client.post(
        "/personal/v1/solution-sources/inspect", headers=headers, json={"text": source, "entrypoint": None}
    )
    data = (await response.get_json())["data"]
    assert data["selected"] is None
    assert [f["name"] for f in data["functions"]] == ["first", "second"]
    assert data["functions"][1]["supported"] is False


@pytest.mark.asyncio
async def test_extended_launch_limits_persist_without_starting_execution(local):
    service, auth, _, app = local
    client, headers = await login(app, auth)
    policy = service.host.policy()
    limits = dict(policy["limits"], model_cpu_threads=1, gpu_use="off", gpu_layers=0, model_storage_quota_bytes=2**30)
    response = await client.patch(
        "/personal/v1/resource-policy",
        headers=headers,
        json={"schema_version": 1, "operation_id": new_id(), "expected_revision": policy["revision"], "limits": limits},
    )
    assert response.status_code == 200
    assert service.host.policy()["limits"] == limits
    assert service.host.lifecycle()["execution_enabled"] is False
    assert service.registry.store.list_runs() == []


@pytest.mark.parametrize("growing_partial", [False, True])
def test_model_quota_counts_live_unique_transfers_before_network(models, monkeypatch, growing_partial):
    from copy import deepcopy
    from hashlib import sha256
    from .test_models06 import plan, seal
    from spl.personal.model_catalog import ModelError, bundle_digest

    manager, data, requests, _ = models
    # Keep accepted work pending: this test checks admission, not downloads.
    monkeypatch.setattr(manager, "_start", lambda: None)
    first = plan(manager, data)
    size = sum(f["bytes"] for f in first["files"])
    policy = manager.host.policy()
    manager.host.mutate(
        "policy",
        dict(
            schema_version=1,
            operation_id=new_id(),
            expected_revision=policy["revision"],
            limits=dict(policy["limits"], model_storage_quota_bytes=size),
        ),
    )
    first = plan(manager, data)
    manager.accept(new_id(), first["id"], first["digest"])
    shared = plan(manager, data, context_tokens=1024)
    assert shared["blocked_reason"] is None
    manager.accept(new_id(), shared["id"], shared["digest"])
    updated = deepcopy(data)
    updated["catalog_revision"] = 2
    entry = updated["entries"][0]
    entry["revision"] = entry["technical"]["identity"]["revision"] = 2
    entry["technical"]["files"][0]["sha256"] = sha256(b"a different owned fixture artifact").hexdigest()
    entry["technical"]["bundle_sha256"] = bundle_digest(entry["technical"]["files"])
    entry["technical"]["identity"]["artifact_sha256"] = entry["technical"]["bundle_sha256"]
    manager.catalog.activate(seal(updated))
    if growing_partial:
        policy = manager.host.policy()
        manager.host.mutate(
            "policy",
            dict(
                schema_version=1,
                operation_id=new_id(),
                expected_revision=policy["revision"],
                limits=dict(
                    policy["limits"], model_storage_quota_bytes=size + entry["technical"]["files"][0]["bytes"] - 1
                ),
            ),
        )
    extra = manager.plan(entry["id"], 2, entry["technical"]["settings"])
    assert extra["blocked_reason"] == "model_storage_quota"
    if growing_partial:
        # Physical progress after a quota observation cannot erase the full
        # reservation. The old two-read calculation undercharged this growth.
        import os

        original = manager.files.storage_bytes
        sha = first["files"][0]["sha256"]

        def grow_after_observation(*args, **kwargs):
            observed = original(*args, **kwargs)
            with manager.files.opened("staging", sha, os.O_WRONLY | os.O_CREAT) as fd:
                os.write(fd, b"x" * (first["files"][0]["bytes"] // 2))
            return observed

        monkeypatch.setattr(manager.files, "storage_bytes", grow_after_observation)
    with pytest.raises(ModelError, match="model_storage_quota"):
        manager.accept(new_id(), extra["id"], extra["digest"])
    assert requests == []
