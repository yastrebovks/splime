from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from spl.personal import ErrorCode, PersonalError, digest, new_id
from .conftest import context, proof, register, snapshot
from .test_files import upload


def schedule_pair(store, refs=None):
    schedule_id, authorization_id = new_id(), new_id()
    draft, snap = snapshot(store, refs, parent={"id": authorization_id, "revision": 1})
    store.save_draft(draft, expected_revision=0)
    now = datetime.now(UTC)
    auth = {
        "id": authorization_id,
        "installation_id": store.installation_id,
        "owner_id": store.owner_id,
        "issuer_id": store.owner_id,
        "revision": 1,
        "binding": {"kind": "schedule", "schedule_id": schedule_id},
        "exports": [{"context": context(), "argument_schema_digest": None, "effects": "read_selected_write_task"}],
        "input_scope": {"kind": "selected", "input_refs": snap["scope"]["input_refs"]},
        "output_policy": "new_task_owned",
        "max_argument_bytes": 65536,
        "budget_limits": snap["budget_limits"],
        "issued_at": now.isoformat().replace("+00:00", "Z"),
        "expires_at": (now + timedelta(days=2)).isoformat().replace("+00:00", "Z"),
        "revoked": False,
    }
    schedule = {
        "id": schedule_id,
        "revision": 1,
        "calendar": {
            "kind": "daily",
            "timezone": "Europe/Athens",
            "local_time": "10:00",
            "start_date": "2026-11-01",
            "end": {"kind": "never"},
            "lateness_seconds": 300,
            "dst_missing": "skip",
            "dst_fold": "first_once",
        },
        "processed_nominal_count": 0,
        "last_nominal_utc": None,
        "context": context(),
        "payload": draft["payload"],
        "authorization_template_ref": {"id": authorization_id, "revision": 1},
        "paused": False,
        "fence_epoch": 0,
    }
    return schedule, auth, snap


def test_schedule_auth_atomic_version_occurrence_identity_pause(store):
    schedule, auth, snap = schedule_pair(store)
    store.save_schedule(schedule, expected_revision=0, authorization=auth)
    first = store.prepare_occurrence(schedule["id"], "2026-11-02T08:00:00Z", expected_revision=1)
    updated = deepcopy(schedule)
    updated.update(revision=2, fence_epoch=1)
    updated["calendar"]["local_time"] = "11:00"
    store.save_schedule(updated, expected_revision=1)
    assert store.prepare_occurrence(schedule["id"], "2026-11-02T08:00:00.000Z", expected_revision=2) == first
    assert first["payload_revision"] == 1
    updated.update(revision=3, fence_epoch=2, paused=True)
    store.save_schedule(updated, expected_revision=2)
    suppressed = store.prepare_occurrence(schedule["id"], "2026-11-02T08:00:00Z", expected_revision=3)
    assert suppressed["state"] == "suppressed"
    assert store.schedule(schedule["id"], 1) == schedule


def test_manual_run_parent_overlap_holds_revoke_and_budget(store):
    ref = upload(store)
    schedule, auth, snap = schedule_pair(store, [ref])
    store.save_schedule(schedule, expected_revision=0, authorization=auth)
    caller = schedule["id"]
    key, hashed = register(store, snap, caller=caller, operation="manual_run", schedule_id=caller, schedule_revision=1)
    outcome = store.admit(caller, "manual_run", key, hashed)
    task_id = outcome["task_id"]
    task = store.task(task_id)
    task = store.transition(
        task_id, expected_revision=task["revision"], state="running", reason="start", proof=proof("start_guards")
    )
    hold = store.add_hold(task_id, expected_revision=task["revision"], evidence_digest="e" * 64)
    task = store.task(task_id)
    store.transition(task_id, expected_revision=task["revision"], state="cancelled", reason="stop")
    store.settle_intent(caller, "manual_run", key, hashed, commit_id=outcome["commit_id"], revision=outcome["revision"])
    key2, hashed2 = register(
        store, snap, caller=caller, operation="manual_run", schedule_id=caller, schedule_revision=1
    )
    with pytest.raises(PersonalError) as exc:
        store.admit(caller, "manual_run", key2, hashed2)
    assert exc.value.code == ErrorCode.HOLD_ACTIVE
    store.resolve_hold(hold, proof=proof("authoritative_reconciliation"))
    auth2 = deepcopy(auth)
    auth2.update(revision=2, revoked=True)
    store.put_authorization(auth2, expected_revision=1)
    with pytest.raises(PersonalError) as exc:
        store.admit(caller, "manual_run", key2, hashed2)
    assert exc.value.code == ErrorCode.REVOKED
    assert any(r["kind"] == "schedule" for r in store.gc_preview(ref["id"])["blockers"])


def test_schedule_atomic_invalid_authorization(store):
    schedule, auth, _ = schedule_pair(store)
    auth["binding"]["schedule_id"] = new_id()
    with pytest.raises(PersonalError):
        store.save_schedule(schedule, expected_revision=0, authorization=auth)
    with store.transaction() as conn:
        assert conn.execute("SELECT count(*) FROM schedules").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM authorizations").fetchone()[0] == 0


def test_model_policy_exact_pin_immutable_revision(store):
    model_id, policy_id = new_id(), new_id()
    model = {
        "id": model_id,
        "revision": 1,
        "artifact_sha256": "a" * 64,
        "source_revision": "immutable-source",
        "quantization": "synthetic-Q4",
        "tokenizer_digest": "b" * 64,
        "template_digest": "c" * 64,
        "projector_digest": None,
        "runtime_digest": "d" * 64,
        "context_tokens": 4096,
        "serving_settings_digest": "e" * 64,
        "files": "absent",
        "process": "unavailable",
        "evidence": "estimated_unqualified",
    }
    policy = {
        "id": policy_id,
        "revision": 1,
        "template": "Synthetic prompt only",
        "digest": digest("Synthetic prompt only"),
        "state": "approved",
        "active_for_new_tasks": True,
        "model_refs": [model_id],
    }
    store.put_metadata("model", model)
    store.put_metadata("policy", policy)
    ctx = context()
    ctx.update(
        route="model_only",
        object_version_ids=[],
        model_pin={
            "id": model_id,
            "revision": 1,
            "artifact_sha256": model["artifact_sha256"],
            "runtime_digest": model["runtime_digest"],
            "prompt_digest": policy["digest"],
        },
    )
    draft, snap = snapshot(store, execution_context=ctx)
    store.save_draft(draft, expected_revision=0)
    key, hashed = register(store, snap)
    assert store.admit(store.owner_id, "admit", key, hashed)["status"] == "accepted"
    changed = deepcopy(model)
    changed["tokenizer_digest"] = "f" * 64
    with pytest.raises(PersonalError):
        store.put_metadata("model", changed)
    assert store.metadata("model", model_id, 1) == model


def test_approved_solution_exact_typed_arguments_and_retention(store):
    from .conftest import CORE_ID

    artifact = upload(store)
    entity = {
        "id": new_id(),
        "revision": 1,
        "object_version_ids": [CORE_ID],
        "input_schema": {
            "type": "object",
            "properties": {"count": {"type": "integer", "minimum": 1, "maximum": 5}},
            "required": ["count"],
            "additionalProperties": False,
        },
        "output_schema": {"type": "string"},
        "dependency_digests": [],
        "effect_class": "read_selected_write_task",
        "visibility": "private",
    }
    entity["digest"] = digest(entity)
    entity.update(state="approved", test_evidence_refs=[new_id()], approval_digest=entity["digest"])
    store.put_metadata("solution", entity, input_refs=[artifact["id"]])
    with pytest.raises(PersonalError):
        store.expire_artifact(artifact["id"])
    ctx = context()
    ref = {"id": entity["id"], "revision": 1, "digest": entity["digest"]}
    ctx.update(route="approved_solution", solution_ref=ref)
    draft, snap = snapshot(store, execution_context=ctx)
    payload = draft["payload"]
    payload.update(
        kind="solution",
        solution_ref=ref,
        input_schema_digest=digest(entity["input_schema"]),
        arguments={"count": {"type": "number", "value": 1}},
    )
    # JSON number1 satisfies integer schema structurally, but the declared
    # argument tag must agree too; no implicit type coercion/flattening.
    with pytest.raises(PersonalError):
        store.save_draft(draft, expected_revision=0)
    payload["arguments"]["count"]["type"] = "integer"
    snap["summary_digest"] = digest({k: v for k, v in snap.items() if k != "summary_digest"})
    draft["launch_summary_digest"] = snap["summary_digest"]
    store.save_draft(draft, expected_revision=0)
    key, hashed = register(store, snap)
    assert store.admit(store.owner_id, "admit", key, hashed)["status"] == "accepted"


def test_automatic_pause_fences_pending_admission_preserves_prepared_identity(store):
    schedule, auth, snap = schedule_pair(store)
    store.save_schedule(schedule, expected_revision=0, authorization=auth)
    occurrence = store.prepare_occurrence(schedule["id"], "2026-11-03T08:00:00Z", expected_revision=1)
    key, hashed = register(
        store,
        snap,
        caller=schedule["id"],
        operation="schedule_occurrence",
        schedule_id=schedule["id"],
        schedule_revision=1,
    )
    paused = deepcopy(schedule)
    paused.update(revision=2, paused=True, fence_epoch=1)
    current = store.save_schedule(paused, expected_revision=1)
    assert current["processed_nominal_count"] == 1
    result = store.admit(schedule["id"], "schedule_occurrence", key, hashed, nominal_utc="2026-11-03T08:00:00Z")
    assert result["status"] == "rejected" and result["reason"] == "schedule_paused"
    assert (
        store.prepare_occurrence(schedule["id"], "2026-11-03T08:00:00.000Z", expected_revision=2)["payload_revision"]
        == occurrence["payload_revision"]
    )
    assert store.delete_schedule(schedule["id"], expected_revision=2)["deleted"]


@pytest.mark.parametrize("malformed", [[{}], [1], {"bad": "shape"}])
def test_malformed_argument_required_typed(store, malformed):
    from .conftest import CORE_ID

    body = {
        "id": new_id(),
        "revision": 1,
        "object_version_id": CORE_ID,
        "argument_schema": {"type": "object", "properties": {}, "required": malformed, "additionalProperties": False},
        "effects": "read_selected_write_task",
        "targets": ["selected_inputs", "task_outputs"],
    }
    body["digest"] = digest(body)
    with pytest.raises(PersonalError):
        store.put_metadata("tool", body)


def test_bounded_agent_exact_metadata_grant_and_one_ledger(store):
    from .conftest import CORE_ID

    # Synthetic identities in real storage: no model/tool is actually started.
    model = {
        "id": new_id(),
        "revision": 1,
        "artifact_sha256": "a" * 64,
        "source_revision": "synthetic-only",
        "quantization": "fixture",
        "tokenizer_digest": "b" * 64,
        "template_digest": "c" * 64,
        "projector_digest": None,
        "runtime_digest": "d" * 64,
        "context_tokens": 4096,
        "serving_settings_digest": "e" * 64,
        "files": "absent",
        "process": "unavailable",
        "evidence": "estimated_unqualified",
    }
    policy = {
        "id": new_id(),
        "revision": 1,
        "template": "Synthetic bounded policy",
        "digest": digest("Synthetic bounded policy"),
        "state": "approved",
        "active_for_new_tasks": True,
        "model_refs": [model["id"]],
    }
    tool = {
        "id": new_id(),
        "revision": 1,
        "object_version_id": CORE_ID,
        "argument_schema": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
        "effects": "read_selected_write_task",
        "targets": ["selected_inputs", "task_outputs"],
    }
    tool["digest"] = digest(tool)
    validator = {"id": new_id(), "revision": 1, "criteria": ["SYNTHETIC expected artifact hash"]}
    validator["digest"] = digest(validator)
    for kind, body in [("model", model), ("policy", policy), ("tool", tool), ("validator", validator)]:
        store.put_metadata(kind, body)
    ctx = context()
    ctx.update(
        route="bounded_agent",
        model_pin={
            "id": model["id"],
            "revision": 1,
            "artifact_sha256": model["artifact_sha256"],
            "runtime_digest": model["runtime_digest"],
            "prompt_digest": policy["digest"],
        },
        tool_digests=[tool["digest"]],
        validator_digests=[validator["digest"]],
    )
    draft, snap = snapshot(store, execution_context=ctx)
    store.save_draft(draft, expected_revision=0)
    key, hashed = register(store, snap)
    outcome = store.admit(store.owner_id, "admit", key, hashed)
    task_id = outcome["task_id"]
    task = store.task(task_id)
    grant_id = task["grant_refs"][0]
    assert store.grant(grant_id)["context"] == ctx == task["accepted_snapshot"]["context"]
    store.settle_action(task_id, key, tokens=0, active_ms=0)
    action = new_id()
    store.reserve_action(task_id, action, tokens=100, active_ms=1000)
    charged = store.settle_action(task_id, action, tokens=50, active_ms=500)
    task = store.task(task_id)
    task = store.transition(
        task_id,
        expected_revision=task["revision"],
        state="running",
        reason="synthetic_start_receipt",
        proof=proof("start_guards"),
    )
    q = store.ask(
        task_id, expected_revision=task["revision"], text="Synthetic clarification", proof=proof("compute_released")
    )
    task = store.task(task_id)
    store.answer(
        task_id,
        expected_revision=task["revision"],
        question_id=q["id"],
        question_revision=1,
        operation_key=new_id(),
        text="Continue unchanged scope",
    )
    task = store.task(task_id)
    assert task["budget"] == charged == store.grant(grant_id)["budget"]
    assert task["grant_refs"] == [grant_id] and task["accepted_snapshot"] == snap


@pytest.mark.parametrize(
    "field,cap", [("max_actions", 11), ("max_tokens", 4096), ("max_active_ms", 300000), ("wall_seconds", 60)]
)
def test_child_cannot_expand_parent_budget(store, field, cap):
    schedule, auth, snap = schedule_pair(store)
    auth = deepcopy(auth)
    auth["budget_limits"][field] = cap
    store.save_schedule(schedule, expected_revision=0, authorization=auth)
    key, hashed = register(
        store, snap, caller=schedule["id"], operation="manual_run", schedule_id=schedule["id"], schedule_revision=1
    )
    with pytest.raises(PersonalError) as exc:
        store.admit(schedule["id"], "manual_run", key, hashed)
    assert exc.value.code == ErrorCode.BUDGET_EXHAUSTED
    with store.transaction() as conn:
        assert conn.execute("SELECT count(*) FROM tasks").fetchone()[0] == 0


def test_child_deadline_clamped_by_parent_expiry(store):
    schedule, auth, snap = schedule_pair(store)
    auth["expires_at"] = (datetime.now(UTC) + timedelta(minutes=5)).isoformat().replace("+00:00", "Z")
    store.save_schedule(schedule, expected_revision=0, authorization=auth)
    key, hashed = register(
        store, snap, caller=schedule["id"], operation="manual_run", schedule_id=schedule["id"], schedule_revision=1
    )
    receipt = store.admit(schedule["id"], "manual_run", key, hashed)
    task = store.task(receipt["task_id"])
    assert task["budget"]["wall_deadline"] == auth["expires_at"]
    assert store.grant(task["grant_refs"][0])["expires_at"] == auth["expires_at"]
