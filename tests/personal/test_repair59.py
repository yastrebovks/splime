"""Bounded initial-registration/focus regressions. Isolated DB, synthetic Host; no payload."""

from copy import deepcopy
from pathlib import Path
import pytest
from .test_repair58 import quiet as quiet, initial, service as service
from spl.personal import PersonalError, ErrorCode, new_id, digest
from spl.personal.database import encode, decode


def seed(s, b, d, state):
    k = b["source_id"]
    h = d["request_digest"]
    o = s.store.owner_id
    with s.store.transaction() as c:
        c.execute("INSERT INTO inbox10 VALUES(?,?,?,NULL,'pending')", (k, digest(b), encode(b)))
    if state != "unregistered":
        s.store.record_intent(o, "admit", k, h, draft_id=b["draft_id"], draft_revision=b["draft_revision"])
        if state != "orphan":
            s.store.register_operation(o, "admit", k, d["summary"])
        if state == "unknown":
            s.store.mark_operation_unknown(o, "admit", k, h, observed_revision=1)
    return k, h


@pytest.mark.parametrize("state", ["registered", "orphan", "unknown"])
def test_other_lane_exact_preservation_and_explicit_new_close(quiet, state):
    s = quiet
    q = s.scheduler
    prior, p = initial(s)
    pk, ph = seed(s, prior, p, state)
    with s.store.transaction() as c:
        before = {
            t: [tuple(r) for r in c.execute(f"SELECT * FROM {t} WHERE key=?", (pk,))]
            for t in ("operations", "correlations", "pending_intents", "operation_events")
        }
    b, d = initial(s)
    with pytest.raises(PersonalError) as e:
        q.inbox(b)
    assert e.value.code == ErrorCode.RECEIPT_PENDING
    read = q.inbox_entry(b["source_id"])
    assert read["state"] == "pending" and read["can_close_unaccepted"]
    close = q.resolve_initial(b["source_id"], close_unaccepted=True)
    assert close["state"] == "rejected" and close["reason"] == "owner_closed_unaccepted"
    assert q.inbox(b) == close and q.resolve_initial(b["source_id"], close_unaccepted=True) == close
    with s.store.transaction() as c:
        after = {t: [tuple(r) for r in c.execute(f"SELECT * FROM {t} WHERE key=?", (pk,))] for t in before}
    assert before == after and not s.tasks()
    # A late callback must hit the new terminal fence, never create a Task.
    with pytest.raises(PersonalError):
        s.store.register_operation(s.store.owner_id, "admit", b["source_id"], d["summary"])
    if state != "unknown":
        q.resolve_initial(pk, close_unaccepted=True)
        fresh = {**b, "source_id": new_id()}
        accepted = q.inbox(fresh)
        assert accepted["state"] == "accepted" and q.inbox(fresh) == accepted and len(s.tasks()) == 1
    else:
        assert s.store.pending_intent(s.store.owner_id, "admit")["key"] == pk and not s.tasks()


@pytest.mark.parametrize("legacy", [False, True])
def test_pre_registration_new_owner_fence_is_atomic_and_preserves_identity(quiet, legacy, monkeypatch):
    s = quiet
    q = s.scheduler
    b, d = initial(s)
    if legacy:
        seed(s, b, d, "unregistered")
    else:

        def stop(*_):
            raise SystemExit(73)

        monkeypatch.setattr(s.engine, "_preview", stop)
        with pytest.raises(SystemExit):
            q.inbox(b)
    read = q.inbox_entry(b["source_id"])
    assert read["can_close_unaccepted"]
    before = deepcopy(read)

    def rollback(name):
        if name == "operation_decision_before_commit":
            raise OSError("owned rollback")

    s.store.fault = rollback
    with pytest.raises(PersonalError):
        q.resolve_initial(b["source_id"], close_unaccepted=True)
    s.store.fault = lambda _: None
    assert q.inbox_entry(b["source_id"]) == before
    out = q.resolve_initial(b["source_id"], close_unaccepted=True)
    assert out["state"] == "rejected" and out["reason"] == "owner_closed_unaccepted" and not s.tasks()
    assert q.inbox(b) == out
    with pytest.raises(PersonalError) as e:
        q.inbox({**b, "queue_consent": False})
    assert e.value.code == ErrorCode.IDEMPOTENCY_CONFLICT
    with s.store.transaction() as c:
        receipts = [decode(r[0]) for r in c.execute("SELECT result FROM commands10 WHERE kind='inbox_initial_close59'")]
        assert len(receipts) == 1 and receipts[0]["provenance"] == (
            "legacy_recovery_current_fence" if legacy else "received_phase_current_fence"
        )


@pytest.mark.parametrize("state", ["unknown", "registered", "orphan"])
def test_existing_canonical_receipts_remain_authoritative(quiet, state):
    s = quiet
    q = s.scheduler
    b, d = initial(s)
    k, h = seed(s, b, d, state)
    out = q.resolve_initial(k, close_unaccepted=True)
    assert out["state"] == ("pending" if state == "unknown" else "rejected")
    assert bool(out.get("can_close_unaccepted")) is False
    assert not s.tasks()


def test_no_correlation_is_not_sufficient_for_legacy_close(quiet):
    s = quiet
    q = s.scheduler
    b, d = initial(s)
    k, h = seed(s, b, d, "unregistered")
    # An inconsistent own pending lane is not a proven pre-effect state.
    with s.store.transaction() as c:
        c.execute(
            "INSERT INTO correlations VALUES(?,?,?,?,?,?)", (s.store.owner_id, "manual_run", k, h, b["draft_id"], 1)
        )
    out = q.resolve_initial(k, close_unaccepted=True)
    assert out["state"] == "pending" and not out["can_close_unaccepted"]


def test_renderer_dynamic_fields_have_stable_ids():
    import spl.personal

    js = (Path(spl.personal.__file__).parent / "console/local/schedules10.js").read_text()
    assert 'id="question10-${e(q.id)}"' in js
    for field in ("date", "time", "end", "count", "last_date"):
        assert f'id="schedule-{field}10"' in js
    assert 'id="queue10-${e(s.id)}"' in js


@pytest.mark.parametrize("field", ["kind", "digest", "result"])
def test_conflicting_received_receipt_never_falls_back_to_legacy(quiet, field):
    from uuid import UUID, uuid5

    s = quiet
    q = s.scheduler
    b, d = initial(s)
    seed(s, b, d, "unregistered")
    values = dict(kind="inbox_initial_received59", digest=digest(b), result=encode(dict(protocol=999)))
    if field == "kind":
        values["kind"] = "other_command"
    if field == "digest":
        values["digest"] = "0" * 64
    with s.store.transaction() as c:
        c.execute(
            "INSERT INTO commands10 VALUES(?,?,?,?)",
            (
                str(uuid5(UUID(b["source_id"]), "inbox_initial_received59")),
                values["kind"],
                values["digest"],
                values["result"],
            ),
        )
    with pytest.raises(PersonalError) as e:
        q.resolve_initial(b["source_id"], close_unaccepted=True)
    assert e.value.code == ErrorCode.IDEMPOTENCY_CONFLICT and not s.tasks()


def test_received_commit_is_atomic_and_replay_after_rollback(quiet, monkeypatch):
    s = quiet
    q = s.scheduler
    b, d = initial(s)
    original = q._initial_phase

    def fail(c, body, phase, **kw):
        out = original(c, body, phase, **kw)
        if kw.get("write"):
            raise OSError("controlled before receipt commit")
        return out

    monkeypatch.setattr(q, "_initial_phase", fail)
    with pytest.raises(PersonalError):
        q.inbox(b)
    with s.store.transaction() as c:
        assert not c.execute("SELECT 1 FROM inbox10 WHERE source_id=?", (b["source_id"],)).fetchone()
        assert not c.execute("SELECT 1 FROM commands10 WHERE kind='inbox_initial_received59'").fetchone()
    monkeypatch.setattr(q, "_initial_phase", original)
    a = q.inbox(b)
    assert a["state"] == "accepted" and q.inbox(b) == a and len(s.tasks()) == 1


@pytest.mark.parametrize("malformation", ["source", "extra", "queue_type", "revision"])
def test_legacy_envelope_must_match_canonical_source_and_closed_schema(quiet, malformation):
    s = quiet
    q = s.scheduler
    b, d = initial(s)
    key = b["source_id"]
    bad = deepcopy(b)
    if malformation == "source":
        bad["source_id"] = new_id()
    if malformation == "extra":
        bad["extra"] = "untrusted"
    if malformation == "queue_type":
        bad["queue_consent"] = "true"
    if malformation == "revision":
        bad["draft_revision"] = True
    with s.store.transaction() as c:
        c.execute("INSERT INTO inbox10 VALUES(?,?,?,NULL,'pending')", (key, digest(bad), encode(bad)))
    with pytest.raises(PersonalError):
        q.resolve_initial(key, close_unaccepted=True)
    with s.store.transaction() as c:
        assert not c.execute("SELECT 1 FROM operations WHERE key=?", (key,)).fetchone()


@pytest.mark.parametrize("state", ["registered", "orphan"])
def test_original_entry_closes_after_previous_lane_legitimately_settles(quiet, state):
    s = quiet
    q = s.scheduler
    prior, p = initial(s)
    pk, h = seed(s, prior, p, state)
    b, d = initial(s)
    with pytest.raises(PersonalError):
        q.inbox(b)
    q.resolve_initial(pk, close_unaccepted=True)
    assert not s.store.pending_intent(s.store.owner_id, "admit")
    assert q.inbox(b)["can_close_unaccepted"]
    out = q.resolve_initial(b["source_id"], close_unaccepted=True)
    assert out["state"] == "rejected" and q.inbox(b) == out and not s.tasks()
    fresh = q.inbox({**b, "source_id": new_id()})
    assert fresh["state"] == "accepted" and len(s.tasks()) == 1


def test_count_exposes_text_selection_without_weakening_bounds():
    import spl.personal

    js = (Path(spl.personal.__file__).parent / "console/local/schedules10.js").read_text()
    assert (
        'type="text" inputmode="numeric" pattern="0*(?:[0-9]{1,5}|100000)" maxlength="6" required id="schedule-count10"'
        in js
    )
