"""R57 regressions: own SQLite/Host, synthetic capacity, no payload execution."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
import pytest
from .test_task08 import service as service, lifecycle
from spl.personal import new_id, digest, PersonalError, ErrorCode
from spl.personal.local_service import LocalService
from spl.personal.schedules10 import Schedules


@pytest.fixture
def quiet(service):
    s = service
    s.select_execution_profile(
        dict(
            schema_version=1,
            operation_id=new_id(),
            expected_revision=0,
            mode="native_admission_monitoring",
            decision_ref="repair58 isolated synthetic capacity; no payload",
        )
    )
    s.engine.close()
    s.scheduler.close()
    s.scheduler = Schedules(s, clock=lambda: datetime(2026, 11, 13, 8, tzinfo=UTC))
    assert s.scheduler.acquire()
    yield s
    if not s.store._closed:
        assert not s.registry.store.list_runs() and not s.inference.operations()


def initial(s, **kw):
    d = s.engine.save(
        dict(id=None, expected_revision=0, text="[1,2]", route="deterministic", input_refs=[], lineage=None)
    )
    b = dict(kind="initial", source_id=new_id(), draft_id=d["draft"]["id"], draft_revision=1, queue_consent=True)
    b.update(kw)
    return b, d


def schedule(s):
    _, d = initial(s)
    b = dict(
        operation_id=new_id(),
        id=new_id(),
        expected_revision=0,
        draft_id=d["draft"]["id"],
        draft_revision=1,
        calendar=dict(kind="once", timezone="UTC", local_date="2026-11-13", local_time="08:00"),
        paused=False,
        expires_at=(datetime.now(UTC) + timedelta(days=2)).isoformat().replace("+00:00", "Z"),
    )
    s.scheduler.save(b)
    return b


def prepared(s, b, kind):
    q = s.scheduler
    if kind == "automatic":
        q._prepare(b["id"], "2026-11-13T08:00:00Z", s.store.schedule(b["id"])["revision"])
        with s.store.transaction() as c:
            return c.execute(
                "SELECT id FROM schedule10_outbox WHERE schedule_id=? ORDER BY rowid DESC", (b["id"],)
            ).fetchone()[0]
    fd = q.fd
    q.fd = -1
    try:
        key = new_id()
        q.run_now(
            b["id"], dict(operation_id=key, expected_revision=s.store.schedule(b["id"])["revision"], queue_consent=True)
        )
        return key
    finally:
        q.fd = fd


def delivery(s, key):
    with s.store.transaction() as c:
        return dict(c.execute("SELECT * FROM schedule10_outbox WHERE id=?", (key,)).fetchone())


@pytest.mark.parametrize("kind", ["automatic", "manual"])
@pytest.mark.parametrize("old_revision", [False, True])
def test_revoke_all_prepared_revisions_restart_regrant(quiet, kind, old_revision):
    s = quiet
    q = s.scheduler
    b = schedule(s)
    key = prepared(s, b, kind)
    lifecycle(s, "start")
    if old_revision:
        q.save({**b, "operation_id": new_id(), "expected_revision": 1})
    rev = s.store.schedule(b["id"])["revision"]
    request = dict(operation_id=new_id(), expected_revision=rev, action="revoke")
    receipt = q.change(b["id"], request)
    assert q.change(b["id"], request) == receipt
    q.close()
    s.scheduler = Schedules(s, clock=q.clock)
    assert s.scheduler.acquire()
    q = s.scheduler
    q.deliver(key)
    q.deliver(key)
    assert delivery(s, key)["reason"] == "revoked" and not s.tasks()
    view = q.view(b["id"])
    assert view["authorization"]["revoked"] is True
    assert view["authorization_pinned"]["revoked"] is False
    q.save({**b, "operation_id": new_id(), "expected_revision": rev})
    q.deliver(key)
    assert not s.tasks()  # New grant never revives an old refusal.
    new = prepared(s, b, "manual")
    q.deliver(new)
    q.deliver(new)
    assert delivery(s, new)["state"] == "accepted" and len(s.tasks()) == 1


@pytest.mark.parametrize("kind", ["automatic", "manual"])
def test_edit_without_revoke_and_revoke_after_accept_preserve_snapshot(quiet, kind):
    s = quiet
    q = s.scheduler
    b = schedule(s)
    key = prepared(s, b, kind)
    q.save({**b, "operation_id": new_id(), "expected_revision": 1})
    lifecycle(s, "start")
    q.deliver(key)
    before = deepcopy(s.store.task(s.tasks()[0]["id"]))
    out = delivery(s, key)
    q.change(b["id"], dict(operation_id=new_id(), expected_revision=2, action="revoke"))
    q.deliver(key)
    assert delivery(s, key) == out and s.store.task(before["id"]) == before
    with s.store.transaction() as c:
        with pytest.raises(PersonalError) as e:
            s.store._parent(c, before["accepted_snapshot"], b["id"])
        assert e.value.code == ErrorCode.REVOKED


@pytest.mark.parametrize("case", ["stopped", "queue_full", "pin_before_register", "pin_after_register"])
def test_initial_definitive_refusal_remedy_old_retry_new_identity(quiet, case, monkeypatch):
    s = quiet
    q = s.scheduler
    b, d = initial(s, queue_consent=case != "stopped")
    original = s.admit
    if case == "queue_full":
        for _ in range(32):
            q.inbox({**b, "source_id": new_id()})
    if case == "pin_before_register":
        s.store.core_version_exists = lambda _: False
    if case == "pin_after_register":

        def removed(*a, **kw):
            s.store.core_version_exists = lambda _: False
            return original(*a, **kw)

        monkeypatch.setattr(s, "admit", removed)
    reason = {
        "stopped": "runtime_unavailable",
        "queue_full": "queue_full",
        "pin_before_register": "pin_missing",
        "pin_after_register": "pin_missing",
    }[case]
    out = q.inbox(b)
    assert out["state"] == "rejected" and out["reason"] == reason
    assert s.store.pending_intent(s.store.owner_id, "admit") is None
    s.store.core_version_exists = s.registry.exists
    monkeypatch.setattr(s, "admit", original)
    if case == "queue_full":
        task = s.tasks()[0]
        s.engine.cancel(task["id"], task["revision"])
    assert q.inbox(b) == out
    fresh = {**b, "source_id": new_id(), "queue_consent": True}
    accepted = q.inbox(fresh)
    assert accepted["state"] == "accepted" and q.inbox(fresh) == accepted
    assert s.store.pending_intent(s.store.owner_id, "admit") is None
    with pytest.raises(PersonalError) as e:
        q.inbox({**b, "queue_consent": not b["queue_consent"]})
    assert e.value.code == ErrorCode.IDEMPOTENCY_CONFLICT


@pytest.mark.parametrize("point", ["inbox_before_projection", "inbox_projection_ack"])
@pytest.mark.parametrize("accepted", [False, True])
def test_initial_canonical_commit_projection_ack_reopen(quiet, point, accepted):
    s = quiet
    q = s.scheduler
    b, d = initial(s, queue_consent=accepted)

    def lose(name):
        if name == point:
            raise OSError("controlled ACK loss, no payload")

    q.fault = lose
    with pytest.raises(OSError):
        q.inbox(b)
    home = s.store.home
    ids = (s.store.installation_id, s.store.project_id, s.store.owner_id)
    s.close()
    again = LocalService(home, ids, reserve_bytes=0)
    try:
        again.engine.close()
        again.scheduler.close()
        result = again.scheduler.inbox(b)
        assert result["state"] == ("accepted" if accepted else "rejected")
        assert len(again.tasks()) == int(accepted)
        assert not again.store.pending_intent(again.store.owner_id, "admit")
        assert again.scheduler.inbox(b) == result
    finally:
        again.close()


def test_registration_refusal_normal_task_consumer_settles(quiet):
    s = quiet
    b, d = initial(s)
    s.store.core_version_exists = lambda _: False
    req = dict(
        request_key=new_id(),
        request_digest=d["request_digest"],
        draft_id=d["draft"]["id"],
        draft_revision=1,
        core_version_id=d["summary"]["context"]["object_version_ids"][0],
        summary_digest=d["summary"]["summary_digest"],
    )
    out = s.engine.intent(req)
    assert (
        out["outcome"]["status"] == "registration_refused"
        and out["outcome"]["reason"] == "pin_missing"
        and out["settled"]
    )
    s.store.core_version_exists = s.registry.exists
    assert s.engine.intent(req)["outcome"] == out["outcome"] and not s.tasks()


@pytest.mark.parametrize("state", ["orphan", "registered", "unknown", "accepted", "rejected"])
def test_legacy_pending_supported_resolution_without_invented_history(quiet, state, monkeypatch):
    s = quiet
    q = s.scheduler
    b, d = initial(s)
    orig = s.engine.intent

    def interrupt(_):
        raise PersonalError(ErrorCode.STORAGE_IO)

    monkeypatch.setattr(s.engine, "intent", interrupt)
    with pytest.raises(PersonalError):
        q.inbox(b)
    monkeypatch.setattr(s.engine, "intent", orig)
    key = b["source_id"]
    h = d["request_digest"]
    owner = s.store.owner_id
    s.store.record_intent(owner, "admit", key, h, draft_id=d["draft"]["id"], draft_revision=1)
    if state != "orphan":
        s.store.register_operation(owner, "admit", key, d["summary"])
    if state == "unknown":
        s.store.mark_operation_unknown(owner, "admit", key, h, observed_revision=1)
    if state == "accepted":
        s.store.admit(owner, "admit", key, h, criteria=d["launch"].get("criteria", []))
    if state == "rejected":
        s.store.reject_admission(owner, "admit", key, h, reason="pin_missing")
    out = q.resolve_initial(key, close_unaccepted=True)
    if state == "unknown":
        assert out["state"] == "pending" and out["reason"] == "receipt_unknown"
        assert s.store.pending_intent(owner, "admit")["key"] == key and not s.tasks()
    else:
        assert out["state"] == ("accepted" if state == "accepted" else "rejected")
        if state in ("orphan", "registered"):
            assert out["reason"] == "owner_closed_unaccepted"
        assert not s.store.pending_intent(owner, "admit")
        assert q.inbox(b) == out
        assert len(s.tasks()) == int(state == "accepted")


@pytest.mark.parametrize("case", ["missing_preview", "model_unavailable", "storage_io", "storage_busy"])
def test_early_initial_boundary_and_technical_uncertainty(quiet, case, monkeypatch):
    from spl.personal.model_catalog import ModelError

    s = quiet
    q = s.scheduler
    b, d = initial(s)
    original = s.engine.intent
    if case == "missing_preview":
        b["draft_id"] = new_id()
    else:

        def refuse(_):
            if case.startswith("storage_"):
                raise PersonalError(ErrorCode.STORAGE_IO if case == "storage_io" else ErrorCode.STORAGE_BUSY)
            raise ModelError("model_unavailable")

        monkeypatch.setattr(s.engine, "intent", refuse)
    if case.startswith("storage_"):
        with pytest.raises(PersonalError):
            q.inbox(b)
        result = q.resolve_initial(b["source_id"], close_unaccepted=True)
        assert (
            result["state"] == "pending"
            and result["reason"] == "receipt_unknown"
            and not result["can_close_unaccepted"]
        )
        monkeypatch.setattr(s.engine, "intent", original)
        assert q.inbox(b) == result and not s.tasks()
    else:
        result = q.inbox(b)
        assert result["state"] == "rejected" and result["reason"] == (
            "missing_entity" if case == "missing_preview" else "model_unavailable"
        )
        monkeypatch.setattr(s.engine, "intent", original)
        assert q.inbox(b) == result and not s.tasks()
        fresh, _ = initial(s)
        assert q.inbox(fresh)["state"] == "accepted"


@pytest.mark.parametrize("point", ["revoke_before_commit", "change_ack"])
def test_revoke_commit_ack_recovery_and_missing_pins(quiet, point):
    s = quiet
    q = s.scheduler
    b = schedule(s)
    key = prepared(s, b, "manual")
    q.save({**b, "operation_id": new_id(), "expected_revision": 1})
    request = dict(operation_id=new_id(), expected_revision=2, action="revoke")
    s.store.core_version_exists = lambda _: False

    def lose(name):
        if name == point:
            raise OSError("controlled revoke boundary")

    q.fault = lose
    with pytest.raises((OSError, PersonalError)):
        q.change(b["id"], request)
    q.close()
    s.scheduler = Schedules(s, clock=q.clock)
    q = s.scheduler
    assert q.acquire()
    receipt = q.change(b["id"], request)
    assert q.change(b["id"], request) == receipt
    s.store.core_version_exists = s.registry.exists
    q.deliver(key)
    assert delivery(s, key)["reason"] == "revoked" and not s.tasks()


def test_normal_intent_orphan_and_unknown_not_reconstructed(quiet):
    s = quiet
    b, d = initial(s)
    key = new_id()
    h = d["request_digest"]
    owner = s.store.owner_id
    req = dict(
        request_key=key,
        request_digest=h,
        draft_id=d["draft"]["id"],
        draft_revision=1,
        core_version_id=d["summary"]["context"]["object_version_ids"][0],
        summary_digest=d["summary"]["summary_digest"],
    )
    s.store.record_intent(owner, "admit", key, h, draft_id=d["draft"]["id"], draft_revision=1)
    assert s.engine.intent(req)["outcome"]["status"] == "unknown"
    assert s.admit(key, h)["outcome"]["status"] == "unknown" and not s.tasks()
    s.store.register_operation(owner, "admit", key, d["summary"])
    s.store.mark_operation_unknown(owner, "admit", key, h, observed_revision=1)
    assert s.engine.intent(req)["outcome"]["observation"] == "unknown"
    assert s.admit(key, h)["outcome"]["observation"] == "unknown" and not s.tasks()


def test_answer_cas_pins_budget_and_global_initial_identity_neighbor(quiet):
    s = quiet
    b, d = initial(s)
    out = s.scheduler.inbox(b)
    tid = out["task_id"]
    t = s.store.task(tid)
    s.store.transition(
        tid,
        expected_revision=t["revision"],
        state="running",
        reason="controlled no payload",
        proof=dict(kind="start_guards", digest="a" * 64),
    )
    t = s.store.task(tid)
    q = s.store.ask(
        tid, expected_revision=t["revision"], text="Numbers?", proof=dict(kind="compute_released", digest="a" * 64)
    )
    t = s.store.task(tid)
    answer = dict(
        kind="answer",
        source_id=new_id(),
        task_id=tid,
        expected_revision=t["revision"],
        question_id=q["id"],
        question_revision=1,
        text="[3,4]",
    )
    result = s.scheduler.inbox(answer)["message"]
    assert s.scheduler.inbox(answer)["message"] == result
    after = s.store.task(tid)
    assert after["accepted_snapshot"] == t["accepted_snapshot"] and after["budget"] == t["budget"]
    assert after["context"] == t["context"] and len(s.tasks()) == 1
    for invalid in [{**answer, "source_id": b["source_id"]}, {**answer, "source_id": new_id()}]:
        with pytest.raises(PersonalError):
            s.scheduler.inbox(invalid)


@pytest.mark.asyncio
async def test_authenticated_inbox_refusal_repeat_new_and_recovery_API(quiet, monkeypatch):
    from spl.personal.local_auth import LocalAuth
    from spl.personal.control import create_local_app
    from .test_local_control import login

    s = quiet
    auth = LocalAuth(s.store.installation_id, new_id(), "http://127.0.0.1:18903")
    app = create_local_app(s, auth)
    client, headers = await login(app, auth)
    b, d = initial(s, queue_consent=False)
    response = await client.post("/personal/v1/inbox", headers=headers, json=b)
    rejected = (await response.get_json())["data"]
    assert response.status_code == 200 and rejected["reason"] == "runtime_unavailable"
    replay = await client.post("/personal/v1/inbox", headers=headers, json=b)
    assert (await replay.get_json())["data"] == rejected
    fresh = {**b, "source_id": new_id(), "queue_consent": True}
    accepted = await client.post("/personal/v1/inbox", headers=headers, json=fresh)
    assert (await accepted.get_json())["data"]["state"] == "accepted"
    listing = (await (await client.get("/personal/v1/inbox", headers=headers)).get_json())["data"]
    assert any(x["reason"] == "runtime_unavailable" for x in listing["entries"])
    orphan, _ = initial(s)
    orig = s.engine.intent

    def interrupted(_):
        raise PersonalError(ErrorCode.STORAGE_IO)

    monkeypatch.setattr(s.engine, "intent", interrupted)
    with pytest.raises(PersonalError):
        s.scheduler.inbox(orphan)
    monkeypatch.setattr(s.engine, "intent", orig)
    preview = s.engine._preview(orphan["draft_id"], 1)["snapshot"]
    s.store.record_intent(
        s.store.owner_id, "admit", orphan["source_id"], digest(preview), draft_id=orphan["draft_id"], draft_revision=1
    )
    path = "/personal/v1/inbox/" + orphan["source_id"] + "/close-unaccepted"
    denied = await client.post(path, headers={k: v for k, v in headers.items() if k != "X-CSRF-Token"}, json={})
    assert denied.status_code == 403
    closed = await client.post(path, headers=headers, json={})
    assert (await closed.get_json())["data"]["reason"] == "owner_closed_unaccepted"
    assert len(s.tasks()) == 1 and not s.registry.store.list_runs()


@pytest.mark.parametrize("first", ["revoke", "accept"])
def test_concurrent_revoke_accept_share_one_writer_boundary(quiet, first):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    s = quiet
    q = s.scheduler
    b = schedule(s)
    key = prepared(s, b, "manual")
    q.save({**b, "operation_id": new_id(), "expected_revision": 1})
    entered, release, attempted, finished = Event(), Event(), Event(), Event()
    request = dict(operation_id=new_id(), expected_revision=2, action="revoke")

    def pause(point):
        if point == ("revoke_before_commit" if first == "revoke" else "accept_before_commit"):
            entered.set()
            assert release.wait(3)

    q.fault = pause

    def revoke():
        return q.change(b["id"], request)

    def accept():
        return q.deliver(key)

    lead, follow = (revoke, accept) if first == "revoke" else (accept, revoke)

    def follower():
        attempted.set()
        try:
            return follow()
        finally:
            finished.set()

    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(lead)
        try:
            assert entered.wait(2)
            second = pool.submit(follower)
            assert attempted.wait(2)
            assert not finished.wait(0.05)  # The second boundary cannot overtake the held writer.
        finally:
            release.set()
        a.result(timeout=3)
        second.result(timeout=3)
    assert len(s.tasks()) == int(first == "accept")
    assert delivery(s, key)["state"] == ("accepted" if first == "accept" else "skipped")
    assert q.view(b["id"])["authorization_status"] == "revoked"
    if first == "accept":
        task = deepcopy(s.store.task(s.tasks()[0]["id"]))
        q.deliver(key)
        assert s.store.task(task["id"]) == task
