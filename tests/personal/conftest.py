from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from spl.personal import PersonalStore, digest, new_id

CORE_ID = "1" * 32


@pytest.fixture
def ids() -> tuple[str, str, str]:
    return new_id(), new_id(), new_id()


@pytest.fixture
def store(tmp_path: Path, ids: tuple[str, str, str]):
    value = PersonalStore(tmp_path / "personal", *ids, core_version_exists=lambda v: v == CORE_ID, reserve_bytes=0)
    yield value
    value.close()


def context() -> dict[str, Any]:
    return {
        "revision": 1,
        "route": "deterministic_core",
        "object_version_ids": [CORE_ID],
        "solution_ref": None,
        "model_pin": None,
        "tool_digests": [],
        "validator_digests": [],
    }


def snapshot(
    store: PersonalStore,
    refs: list[dict[str, Any]] | None = None,
    *,
    execution_context: dict[str, Any] | None = None,
    parent: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    payload = {"kind": "freeform", "text": "Синтетический запрос\nбез нормализации е\u0308", "input_refs": refs or []}
    draft_id = new_id()
    accepted = {
        "draft_id": draft_id,
        "draft_revision": 1,
        "payload": payload,
        "context": execution_context or context(),
        "budget_limits": {"max_actions": 12, "max_tokens": 8192, "max_active_ms": 600000, "wall_seconds": 86400},
        "scope": {
            "input_refs": [{"id": r["id"], "sha256": r["sha256"]} for r in refs or []],
            "tool_digests": (execution_context or context())["tool_digests"],
            "effects": "read_selected_write_task",
            "output_policy": "new_task_owned",
        },
        "authorization_template_ref": parent,
    }
    accepted["summary_digest"] = digest(accepted)
    draft = {
        "id": draft_id,
        "installation_id": store.installation_id,
        "project_id": store.project_id,
        "owner_id": store.owner_id,
        "revision": 1,
        "payload": payload,
        "lineage": None,
        "launch_summary_digest": accepted["summary_digest"],
    }
    return draft, accepted


def register(
    store: PersonalStore,
    accepted: dict[str, Any],
    *,
    caller: str | None = None,
    operation: str = "admit",
    **kwargs: Any,
) -> tuple[str, str]:
    caller = caller or store.owner_id
    key, hashed = new_id(), digest(accepted)
    store.record_intent(
        caller, operation, key, hashed, draft_id=accepted["draft_id"], draft_revision=accepted["draft_revision"]
    )
    store.register_operation(caller, operation, key, accepted, **kwargs)
    return key, hashed


def accepted_task(store: PersonalStore, refs: list[dict[str, Any]] | None = None) -> tuple[str, str, str]:
    draft, accepted = snapshot(store, refs)
    store.save_draft(draft, expected_revision=0)
    key, hashed = register(store, accepted)
    outcome = store.admit(store.owner_id, "admit", key, hashed)
    return outcome["task_id"], key, hashed


def proof(kind: str) -> dict[str, str]:
    return {"kind": kind, "digest": "a" * 64}


@pytest.fixture(autouse=True)
def isolated_host_authority_root(tmp_path: Path, monkeypatch):
    """All source Personal tests/descendants use a disposable host authority."""
    monkeypatch.setenv("SPL_PERSONAL_HOST_ROOT", str(tmp_path / "host-authority"))
