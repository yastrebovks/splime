"""Owner-profile versions, review, exact effects and shared reservations."""

from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4
import pytest
from .test_local_python import python_service as python_service, source
from spl.personal.local_python.service import PythonFailure


def approved(p, **changes):
    f = p.save(source(provenance="external", **changes))
    return p.approve_sandbox(
        f["id"],
        {
            "operation_id": str(uuid4()),
            "source_digest": f["source_digest"],
            "sandbox_digest": f["sandbox_digest"],
            "confirmations": f["sandbox_weakenings"],
        },
    )


def test_defaults_save_needs_exact_preview_revision_and_all_weakening_acknowledgements(python_service):
    manager = python_service.sandbox
    before = manager.settings()
    profile = deepcopy(before["profile"])
    profile.update(root=True, capabilities=["SYS_PTRACE"])
    profile["network"]["mode"] = "full"
    review = manager.preview({"profile": profile})
    assert set(review["sandbox_weakenings"]) == {"root", "capabilities", "network_full"}
    body = {
        "operation_id": str(uuid4()),
        "expected_revision": before["revision"],
        "preview_id": review["id"],
        "preview_digest": review["digest"],
        "confirmations": ["root", "capabilities"],
    }
    with pytest.raises(PythonFailure):
        manager.save_settings(body)
    assert manager.settings() == before
    body["confirmations"] = review["sandbox_weakenings"]
    saved = manager.save_settings(body)
    assert saved["revision"] == before["revision"] + 1 and manager.save_settings(body) == saved
    with pytest.raises(PythonFailure):
        manager.save_settings({**body, "operation_id": str(uuid4())})


def test_mount_identity_change_cannot_be_silently_reapproved(python_service, tmp_path):
    from spl.personal.sandbox_profile import checked

    manager = python_service.sandbox
    folder = tmp_path / "input"
    folder.mkdir()
    profile = manager.settings()["profile"]
    profile["mounts"] = [{"source": str(folder), "target": "/inputs/data", "mode": "ro"}]
    reviewed = manager.binding(profile)["sandbox_profile"]
    folder.rename(tmp_path / "old")
    folder.mkdir()
    with pytest.raises(PythonFailure) as error:
        checked(reviewed, manager.limits(), captured=True)
    assert error.value.code == "sandbox_mount_changed"


def test_non_owner_execution_never_prepares_a_trusted_venv(python_service, monkeypatch):
    p = python_service
    f = approved(p)

    def forbidden(*args, **kwargs):
        pytest.fail("Untrusted source reached trusted environment preparation")

    monkeypatch.setattr(p.environment, "function", forbidden)

    def unavailable(*args, **kwargs):
        raise PythonFailure("docker_unavailable", 409, "Install Docker Desktop to run generated code.")

    monkeypatch.setattr(p.sandbox, "preflight", unavailable)
    with pytest.raises(PythonFailure) as error:
        p.run({"operation_id": str(uuid4()), "solution_id": f["id"], "arguments": {"n": 2}, "timeout_seconds": 30})
    assert error.value.code == "docker_unavailable" and not p.list("tasks")


def test_approved_sandbox_export_explains_worker_limit_instead_of_requesting_approval_again(python_service):
    p = python_service
    f = approved(p)
    with pytest.raises(PythonFailure) as error:
        p.functions.export(f["id"])
    assert error.value.code == "worker_sandbox_unavailable" and error.value.status == 409
    assert "Docker" in error.value.public_message and "Personal" in error.value.public_message


@pytest.mark.parametrize(
    "field,value",
    [
        ("network", {"mode": [], "allowed_hosts": [], "allow_private_hosts": False}),
        ("capabilities", [{}]),
        ("root", 1),
        ("limits", {"memory_bytes": True}),
        ("image", "python:latest"),
    ],
)
def test_malformed_profile_is_a_public_refusal_not_a_type_error(python_service, field, value):
    manager = python_service.sandbox
    profile = manager.settings()["profile"]
    profile[field] = value
    with pytest.raises(PythonFailure):
        manager.preview({"profile": profile})


def test_container_arguments_cannot_override_a_saved_profile(python_service):
    p = python_service
    f = approved(p)
    with pytest.raises(PythonFailure) as error:
        p.run(
            {
                "operation_id": str(uuid4()),
                "solution_id": f["id"],
                "arguments": {"n": 2},
                "timeout_seconds": 30,
                "sandbox_profile": {"network": "full"},
            }
        )
    assert error.value.code == "invalid_schema" and not p.list("tasks")


def test_shared_admission_counts_legacy_tool_memory_before_dispatch(python_service, monkeypatch):
    from spl.personal.personal_admission import check
    from spl.daemon.host_resources import tool_demand, memory

    p = python_service
    wanted = tool_demand()
    amount = memory(wanted)
    monkeypatch.setattr(
        p.service.host,
        "resources",
        lambda: {
            "policy": {
                "revision": 1,
                "limits": {
                    "memory_cap_bytes": amount - 1,
                    "cpu_millicores": 100000,
                    "processes": 100,
                    "disk_reserve_bytes": 0,
                },
            },
            "usage": {"committed_memory_bytes": 0, "cpu_millicores": 0, "processes": 0},
            "inventory": {"readings": {"available_memory": {"value": 100 << 30}, "disk_free": {"value": 100 << 30}}},
        },
    )
    with pytest.raises(PythonFailure) as error:
        check(p.service, wanted)
    assert error.value.code == "model_exceeds_memory_limit"
    assert "Personal memory limit" in error.value.public_message


def test_configured_container_plus_proxy_reservation_is_kept_when_actual_usage_is_small(python_service):
    from spl.personal.sandbox_profile import demand

    p = python_service
    profile = p.sandbox.settings()["profile"]
    profile["network"] = {"mode": "allowlist", "allowed_hosts": ["api.example.com"], "allow_private_hosts": False}
    wanted = demand(profile)
    entity = __import__("spl.personal.validation", fromlist=["new_id"]).new_id()
    p._put(
        "tasks",
        {
            "id": entity,
            "state": "running",
            "admission": {"demand": wanted},
            "memory_bytes": 1,
            "cpu_millicores": 1,
            "processes": 1,
        },
    )
    usage = p.usage()
    assert usage == {k: wanted[k] for k in ("memory_bytes", "cpu_millicores", "processes")}
    assert usage["memory_bytes"] == profile["limits"]["memory_bytes"] + (96 << 20) + (128 << 20)


@pytest.mark.parametrize("mode", ["ro", "rw"])
def test_control_folders_and_parents_cannot_be_exposed_by_a_data_mount(python_service, mode):
    manager = python_service.sandbox
    profile = manager.settings()["profile"]
    profile["mounts"] = [{"source": str(python_service.store.home.parent), "target": "/inputs/data", "mode": mode}]
    with pytest.raises(PythonFailure) as error:
        manager.preview({"profile": profile})
    assert error.value.code == "sandbox_control_mount_denied"
