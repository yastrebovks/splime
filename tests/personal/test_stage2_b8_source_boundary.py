"""Draft B8 provenance and approval contracts; no Docker install or image pull."""

from pathlib import Path
from uuid import uuid4
import pytest
from .test_local_python import python_service as python_service, source
from spl.personal.local_python.service import PythonFailure


@pytest.mark.parametrize("provenance", ["generated", "external"])
def test_registry_wrapper_never_executes_non_owner_source_on_the_host(tmp_path, provenance):
    from spl.registry_function_runtime import execute_definition

    marker = tmp_path / "host-must-not-be-written"
    value = {
        "source": f'open({str(marker)!r},"w").write("unsafe")\ndef public() -> int:\n    return 1\n',
        "filename": "public.py",
        "entrypoint": "public",
        "provenance": provenance,
        "input_schema": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
    }
    with pytest.raises(RuntimeError, match="Docker|sandbox"):
        execute_definition(value, {})
    assert not marker.exists()


@pytest.mark.parametrize("provenance", ["generated", "external"])
def test_default_non_owner_function_is_a_strict_versioned_docker_draft(python_service, provenance):
    p = python_service
    f = p.save(source(provenance=provenance))
    assert f["state"] == "draft" and f["trust_mode"] == "docker_sandbox"
    profile = f["sandbox_profile"]
    assert profile["network"]["mode"] == "none" and profile["mounts"] == []
    assert profile["root"] is False and profile["capabilities"] == [] and profile["read_only"] is True
    assert profile["limits"]["memory_bytes"] > 0 and profile["limits"]["cpu_millicores"] > 0
    assert profile["limits"]["processes"] > 0 and profile["limits"]["timeout_seconds"] > 0
    assert profile["image"].startswith("python@sha256:")
    assert f["sandbox_digest"] and not f["sandbox_weakenings"]
    with pytest.raises(PythonFailure):
        p.approve(f["id"], {"operation_id": str(uuid4()), "source_digest": f["source_digest"]})
    approved = p.approve_sandbox(
        f["id"],
        {
            "operation_id": str(uuid4()),
            "source_digest": f["source_digest"],
            "sandbox_digest": f["sandbox_digest"],
            "confirmations": [],
        },
    )
    assert approved["state"] == "approved" and approved["provenance"] == provenance
    assert approved["notice"] == "Container limits enforced by Docker"


def test_profile_changes_make_a_new_unapproved_function_version(python_service):
    p = python_service
    f = p.save(source(provenance="external"))
    f = p.approve_sandbox(
        f["id"],
        {
            "operation_id": str(uuid4()),
            "source_digest": f["source_digest"],
            "sandbox_digest": f["sandbox_digest"],
            "confirmations": [],
        },
    )
    profile = {**f["sandbox_profile"], "network": {"mode": "full", "allowed_hosts": [], "allow_private_hosts": False}}
    changed = p.save(source(provenance="external", sandbox_profile=profile), function_id=f["function_id"])
    assert changed["state"] == "draft" and changed["sandbox_digest"] != f["sandbox_digest"]
    assert changed["source_digest"] != f["source_digest"] and changed["execution_digest"] != f["execution_digest"]
    assert changed["sandbox_weakenings"] and p.functions.get(f["id"])["sandbox_profile"]["network"]["mode"] == "none"
    with pytest.raises(PythonFailure):
        p.approve_sandbox(
            changed["id"],
            {
                "operation_id": str(uuid4()),
                "source_digest": changed["source_digest"],
                "sandbox_digest": f["sandbox_digest"],
                "confirmations": changed["sandbox_weakenings"],
            },
        )
    with pytest.raises(PythonFailure):
        p.approve_sandbox(
            changed["id"],
            {
                "operation_id": str(uuid4()),
                "source_digest": changed["source_digest"],
                "sandbox_digest": changed["sandbox_digest"],
                "confirmations": [],
            },
        )


def test_manual_owner_adoption_creates_a_draft_and_keeps_old_generated_history(python_service):
    p = python_service
    f = p.save(source(provenance="generated"))
    with pytest.raises(PythonFailure):
        p.adopt(
            f["id"], {"operation_id": str(uuid4()), "source_digest": f["source_digest"], "confirm_manual_review": False}
        )
    adopted = p.adopt(
        f["id"], {"operation_id": str(uuid4()), "source_digest": f["source_digest"], "confirm_manual_review": True}
    )
    assert adopted["state"] == "draft" and adopted["provenance"] == "owner" and adopted["trust_mode"] == "trusted_local"
    assert adopted["reviewed_from"] == f["function_ref"] and adopted["version"] != f["version"]
    assert p.functions.get(f["id"])["provenance"] == "generated"
    assert not adopted.get("sandbox_profile")
