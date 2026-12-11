"""Fresh homes cannot inherit a host decision by downloading or restarting."""

import pytest
from .test_local_python import python_service as python_service
from spl.personal.local_python.service import PythonFailure
from spl.personal.runtime_placements import Placements


def test_fresh_load_requires_owner_placement_before_any_runtime_work(python_service):
    service = python_service.service
    owner = service.local_ai
    assert service.placements.resolve(owner.profile("qwen3.5-4b")) is None
    with pytest.raises(PythonFailure) as caught:
        owner.load({"profile_id": "qwen3.5-4b"})
    assert caught.value.code == "placement_consent_required" and "Where to run" in caught.value.public_message
    assert owner.server is None and owner.reservation()["memory_bytes"] == 0
    service.placements.choose(
        "llama.cpp",
        {
            "placement": "host",
            "risk_tier": "A",
            "engine_version": "b12722",
            "confirmations": ["host_not_isolated"],
            "scope": "engine",
        },
    )
    with pytest.raises(PythonFailure) as caught:
        owner.load({"profile_id": "qwen3.5-4b"})
    assert caught.value.code == "model_not_ready"  # Consent passed; files still need owner setup.


def test_schema_28_ready_model_does_not_create_migration_consent_on_restart(python_service):
    service = python_service.service
    owner = service.local_ai
    owner.models["qwen3.5-4b"] = {"state": "ready", "placement": "host"}
    prior = service.store.opened_schema_version
    try:
        service.store.opened_schema_version = 28
        choices = Placements(service)
        assert choices.resolve(owner.profile("qwen3.5-4b")) is None
        assert not choices.list()
        service.store.opened_schema_version = 27
        choices = Placements(service)
        inherited = choices.resolve(owner.profile("qwen3.5-4b"))
        assert inherited["source"] == "migration_0_7" and inherited["placement"] == "host"
        # A later restart keeps that exact recorded decision.
        service.store.opened_schema_version = 28
        assert Placements(service).resolve(owner.profile("qwen3.5-4b"))["id"] == inherited["id"]
    finally:
        service.store.opened_schema_version = prior
        owner.models.pop("qwen3.5-4b", None)
