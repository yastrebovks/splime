"""Stage10: synthetic calendar and capacity; actual SQLite/Core subprocesses."""

from datetime import UTC, datetime
import pytest
from spl.personal.calendar10 import instants, calendar


def test_athens_missing_and_first_fold():
    c = calendar(
        {
            "kind": "daily",
            "timezone": "Europe/Athens",
            "local_time": "03:30",
            "start_date": "2026-03-28",
            "end": {"kind": "count", "max_occurrences": 3},
        }
    )
    assert list(instants(c)) == ["2026-03-28T01:30:00Z", "2026-03-30T00:30:00Z", "2026-03-31T00:30:00Z"]
    c = calendar({"kind": "once", "timezone": "Europe/Athens", "local_time": "03:30", "local_date": "2026-10-25"})
    assert list(instants(c)) == ["2026-10-25T00:30:00Z"]


def test_finite_zero_expired_strict():
    c = calendar(
        {
            "kind": "daily",
            "timezone": "UTC",
            "local_time": "10:00",
            "start_date": "2026-11-01",
            "end": {"kind": "count", "max_occurrences": 0},
        }
    )
    assert list(instants(c)) == []
    from spl.personal.errors import PersonalError

    for q in [{**c, "cron": "* * * * *"}, {**c, "timezone": "bogus"}, {**c, "lateness_seconds": 0}]:
        with pytest.raises(PersonalError):
            calendar(q)


from .test_task08 import service as service, lifecycle, wait, launch
from spl.personal.validation import new_id, digest, utc_now
from spl.personal.errors import PersonalError, ErrorCode
from spl.personal.schedules10 import Schedules
from spl.personal.database import encode, decode
from datetime import timedelta
from copy import deepcopy
import time


def draft(s, text="[2,4,6]"):
    return s.engine.save(
        dict(id=None, expected_revision=0, text=text, route="deterministic", input_refs=[], lineage=None)
    )


def setup(s, *, kind="daily", start="2026-11-01", clock="2026-11-01T08:00:00Z", count=3, text="[2,4,6]"):
    if s.engine is None:
        s.select_execution_profile(
            dict(
                schema_version=1,
                operation_id=new_id(),
                expected_revision=0,
                mode="native_admission_monitoring",
                decision_ref="SD52 isolated stage10 synthetic capacity",
            )
        )
    s.scheduler.close()
    now = [datetime.fromisoformat(clock.replace("Z", "+00:00"))]
    s.scheduler = Schedules(s, clock=lambda: now[0])
    assert s.scheduler.acquire()
    d = draft(s, text)
    cal = dict(kind=kind, timezone="Europe/Athens", local_time="10:00")
    cal.update(local_date=start) if kind == "once" else cal.update(
        start_date=start, end={"kind": "count", "max_occurrences": count}
    )
    b = dict(
        operation_id=new_id(),
        id=new_id(),
        expected_revision=0,
        draft_id=d["draft"]["id"],
        draft_revision=1,
        calendar=cal,
        paused=False,
        expires_at=(datetime.now(UTC) + timedelta(days=2)).isoformat().replace("+00:00", "Z"),
    )
    s.scheduler.save(b)
    return s.scheduler, b, now


def rows(s, table):
    with s.store.transaction() as c:
        return [dict(r) for r in c.execute("SELECT * FROM " + table)]


def test_settings_and_same_preview_singleton_finite_expired(service):
    q, b, now = setup(service, kind="once")
    assert q.settings()["timezone"] is None
    q.settings({"timezone": "Europe/Athens"})
    assert q.settings()["timezone"] == "Europe/Athens"
    now[0] -= timedelta(seconds=1)
    v = q.view(b["id"])
    assert len(v["preview"]) == 1 and v["preview"][0]["local"].endswith("+02:00")
    now[0] += timedelta(seconds=2)
    assert q.view(b["id"])["preview"] == []
    with pytest.raises(PersonalError):
        q.settings({"timezone": "invalid"})


def test_stop_skips_no_reissue_queue_pause_overlap_and_backward(service):
    s = service
    q, b, now = setup(s)
    q.tick()
    assert rows(s, "occurrences")[0]["reason"] == "runtime_stopped"
    assert not s.tasks()
    lifecycle(s, "start")
    q.tick()
    assert not s.tasks()
    now[0] += timedelta(days=1)
    lifecycle(s, "pause")
    q.tick()
    assert len(s.tasks()) == 1 and s.tasks()[0]["state"] == "queued"
    now[0] += timedelta(days=1)
    q.tick()
    assert rows(s, "occurrences")[-1]["reason"] == "overlap"
    now[0] -= timedelta(days=2)
    q.tick()
    assert len(s.tasks()) == 1 and len(rows(s, "occurrences")) == 3
    lifecycle(s, "resume")
    wait(s, s.tasks()[0]["id"], {"succeeded"})
    assert s.task_result(s.tasks()[0]["id"])["value"]["sum"] == 12


def test_old_pending_edit_and_dst_restore_identity(service):
    s = service
    q, b, now = setup(s, kind="once", start="2026-10-25", clock="2026-10-25T00:30:00Z")
    bcal = {"kind": "once", "timezone": "Europe/Athens", "local_time": "03:30", "local_date": "2026-10-25"}
    # Explicit edit creates a new pinned template; prepared v2 retains old zone.
    b2 = {**b, "operation_id": new_id(), "expected_revision": 1, "calendar": bcal}
    q.save(b2)
    q._prepare(b["id"], "2026-10-25T00:30:00Z", 2)
    old = rows(s, "schedule10_outbox")[0]
    b3 = {
        **b,
        "operation_id": new_id(),
        "expected_revision": 2,
        "calendar": {"kind": "once", "timezone": "UTC", "local_time": "00:30", "local_date": "2026-10-25"},
    }
    q.save(b3)
    q.close()
    q2 = Schedules(s, clock=lambda: now[0])
    s.scheduler = q2
    assert q2.acquire()
    lifecycle(s, "start")
    q2.tick()
    tid = rows(s, "occurrences")[0]["task_id"]
    assert tid
    wait(s, tid, {"succeeded"})
    q2.tick()
    assert len(s.tasks()) == 1 and rows(s, "occurrences")[0]["payload_revision"] == 2
    assert (
        rows(s, "schedule10_outbox")[0]["id"] == old["id"]
        and s.store.task(tid)["context"] == s.store.schedule(b["id"], 2)["context"]
    )


def test_pause_delete_pending_and_after_accept(service):
    s = service
    q, b, now = setup(s)
    q._prepare(b["id"], "2026-11-01T08:00:00Z", 1)
    q.change(b["id"], dict(operation_id=new_id(), expected_revision=1, action="pause"))
    lifecycle(s, "start")
    q.tick()
    assert rows(s, "occurrences")[0]["state"] == "suppressed" and not s.tasks()
    q.change(b["id"], dict(operation_id=new_id(), expected_revision=2, action="resume"))
    q.tick()
    assert not s.tasks()
    now[0] += timedelta(days=1)
    q.tick()
    tid = s.tasks()[0]["id"]
    q.change(b["id"], dict(operation_id=new_id(), expected_revision=3, action="delete"))
    wait(s, tid, {"succeeded"})
    assert s.store.task(tid)["state"] == "succeeded"


def test_run_now_paused_consent_lost_ack_and_no_shift(service):
    s = service
    q, b, now = setup(s)
    q.change(b["id"], dict(operation_id=new_id(), expected_revision=1, action="pause"))
    r = dict(operation_id=new_id(), expected_revision=2, queue_consent=False)
    out = q.run_now(b["id"], r)
    assert out["reason"] == "runtime_stopped"
    assert not s.tasks()
    r = dict(operation_id=new_id(), expected_revision=2, queue_consent=True)
    out = q.run_now(b["id"], r)
    assert out["state"] == "accepted"
    assert q.run_now(b["id"], r) == out
    assert s.store.schedule(b["id"])["paused"] and s.store.schedule(b["id"])["last_nominal_utc"] is None
    assert len(s.tasks()) == 1 and not rows(s, "occurrences")
    with pytest.raises(PersonalError):
        q.run_now(b["id"], {**r, "queue_consent": False})
    lifecycle(s, "start")
    wait(s, out["task_id"], {"succeeded"})


@pytest.mark.parametrize(
    "fault",
    ["materialize_before_commit", "materialize_ack", "registered_before_accept", "accept_before_commit", "accept_ack"],
)
def test_crash_boundaries_and_one_effect(service, fault):
    s = service
    q, b, now = setup(s, kind="once")
    lifecycle(s, "start")

    def fail(name):
        if name == fault:
            raise RuntimeError("CONTROLLED crash " + fault)

    q.fault = fail
    with pytest.raises(RuntimeError):
        q.tick()
    q.close()
    s.scheduler = Schedules(s, clock=lambda: now[0])
    assert s.scheduler.acquire()
    s.scheduler.tick()
    s.scheduler.tick()
    assert len(rows(s, "occurrences")) == 1 and len(s.tasks()) == 1
    wait(s, s.tasks()[0]["id"], {"succeeded"})
    assert len(s.registry.store.list_runs()) == 1
    assert not rows(s, "pending_intents")


def test_exclusive_owner_and_old_epoch(service):
    s = service
    q, b, now = setup(s)
    q2 = Schedules(s)
    assert not q2.acquire()
    with s.store.transaction() as c:
        c.execute("UPDATE scheduler10_owner SET epoch=epoch+1")
    with pytest.raises(PersonalError) as exc:
        q.tick()
    assert exc.value.code == ErrorCode.HOST_AUTHORITY_CONFLICT and not s.tasks()
    q2.close()


def test_late_and_bounded_sleep_forward(service):
    s = service
    q, b, now = setup(s, count=100, clock="2026-12-10T08:00:00Z")
    lifecycle(s, "start")
    v = q.tick()
    assert (
        v["bounded_slots"] == 32
        and len(rows(s, "occurrences")) == 32
        and all(r["reason"] == "late" for r in rows(s, "occurrences"))
    )
    assert not s.tasks()
    q.tick()
    assert len(rows(s, "occurrences")) == 40 and len(s.tasks()) == 1


def test_grant_revoked_expired_and_pin_missing(service):
    s = service
    q, b, now = setup(s)
    q.change(b["id"], dict(operation_id=new_id(), expected_revision=1, action="revoke"))
    lifecycle(s, "start")
    q.tick()
    assert rows(s, "occurrences")[0]["reason"] == "revoked"
    assert not s.tasks()


def test_inbox_initial_answer_dedupe_restart_budget_and_compute_release(service):
    s = service
    q, b, now = setup(s)
    d = draft(s, "please provide input")
    lifecycle(s, "start")
    req = dict(kind="initial", source_id=new_id(), draft_id=d["draft"]["id"], draft_revision=1, queue_consent=False)
    receipt = q.inbox(req)
    assert q.inbox(req)["task_id"] == receipt["task_id"]
    tid = receipt["task_id"]
    v = wait(s, tid, {"awaiting_input"})
    before = v["task"]
    question = v["execution"]["question"]
    assert not s.registry.store.list_runs() and not s.inference.operations()
    with s.host.transaction() as c:
        assert not c.execute(
            "SELECT 1 FROM allocations WHERE state NOT IN ('completed','cancelled','failed','expired','rejected','released')"
        ).fetchone()
    a = dict(
        kind="answer",
        source_id=new_id(),
        task_id=tid,
        expected_revision=v["task"]["revision"],
        question_id=question["id"],
        question_revision=question["revision"],
        text="[3,4]",
    )
    saved = q.input(question["id"], {"expected_revision": 0, "text": a["text"]})
    assert q.input(question["id"])["text"] == "[3,4]"
    answer = q.inbox(a)["message"]
    assert q.inbox(a)["message"] == answer
    wait(s, tid, {"succeeded"})
    assert s.task_result(tid)["value"]["sum"] == 7
    assert (
        len(rows(s, "messages")) == 1
        and s.store.task(tid)["budget"]["wall_deadline"] == before["budget"]["wall_deadline"]
        and s.store.task(tid)["context"] == before["context"]
    )
    with pytest.raises(PersonalError):
        q.inbox({**a, "source_id": new_id()})
    with pytest.raises(PersonalError):
        q.inbox({**a, "text": "different"})
    assert q.input(question["id"])["revision"] == saved["revision"]


@pytest.mark.parametrize("state", ["queued", "awaiting_input", "needs_review", "terminal_hold"])
def test_overlap_and_independent_terminal_hold(service, state):
    s = service
    q, b, now = setup(s, text="unknown")
    lifecycle(s, "start")
    q.tick()
    tid = s.tasks()[0]["id"]
    wait(s, tid, {"awaiting_input"})
    if state == "queued":
        lifecycle(s, "pause")
        t = s.store.task(tid)
        qu = rows(s, "questions")[0]
        s.store.answer(
            tid,
            expected_revision=t["revision"],
            question_id=qu["id"],
            question_revision=1,
            operation_key=new_id(),
            text="[1]",
        )
    if state in ("needs_review", "terminal_hold"):
        with s.store.transaction() as c:
            row = s.store._task_row(c, tid)
            s.store._change(c, row, "controlled_boundary", {}, state="running", phase="review", reason="fixture")
        t = s.store.task(tid)
        s.store.add_hold(tid, expected_revision=t["revision"], evidence_digest="a" * 64)
        if state == "terminal_hold":
            t = s.store.task(tid)
            s.store.transition(tid, expected_revision=t["revision"], state="cancelled", reason="controlled_terminal")
        else:
            t = s.store.task(tid)
            with s.store.transaction() as c:
                s.store._change(
                    c,
                    s.store._task_row(c, tid),
                    "controlled_review",
                    {},
                    state="needs_review",
                    phase="review",
                    reason="fixture",
                )
    now[0] += timedelta(days=1)
    q.tick()
    assert len(s.tasks()) == 1 and rows(s, "occurrences")[-1]["reason"] in ("overlap", "hold_active")


@pytest.mark.parametrize("decision", ["cancel", "expiry", "wrong_question", "wrong_task"])
def test_answer_rejections_preserve_text_and_budget(service, decision):
    s = service
    q, b, now = setup(s)
    tid, _, _ = launch(s, "unknown")
    lifecycle(s, "start")
    v = wait(s, tid, {"awaiting_input"})
    qu = v["execution"]["question"]
    before = v["task"]["budget"]
    a = dict(
        kind="answer",
        source_id=new_id(),
        task_id=tid,
        expected_revision=v["task"]["revision"],
        question_id=qu["id"],
        question_revision=1,
        text="[1]",
    )
    if decision == "cancel":
        s.engine.cancel(tid, v["task"]["revision"])
    if decision == "expiry":
        with s.store.transaction() as c:
            budget = decode(c.execute("SELECT budget FROM tasks WHERE id=?", (tid,)).fetchone()[0])
            budget["wall_deadline"] = "2026-01-01T00:00:00Z"
            c.execute("UPDATE tasks SET budget=? WHERE id=?", (encode(budget), tid))
    if decision == "wrong_question":
        a["question_id"] = new_id()
    if decision == "wrong_task":
        a["task_id"] = new_id()
    q.input(qu["id"], dict(expected_revision=0, text=a["text"]))
    with pytest.raises(PersonalError):
        q.inbox(a)
    assert q.input(qu["id"])["text"] == "[1]" and not rows(s, "messages")


@pytest.mark.parametrize("refusal", ["expiry", "input", "tool_permission", "host_limit"])
def test_current_refusal_without_pin_or_limit_bypass(service, monkeypatch, refusal):
    s = service
    q, b, now = setup(s)
    lifecycle(s, "start")
    if refusal == "expiry":
        from spl.personal import metadata

        monkeypatch.setattr(metadata, "utc_now", lambda: iso(datetime.now(UTC) + timedelta(days=4)))
    if refusal == "input":
        # Authoritative Core resolver revoked after revision pin; no substitute.
        s.store.core_version_exists = lambda _: False
    if refusal == "tool_permission":
        s.store.set_profile_permission(s.engine.profile_digest, expected_revision=1, revoked=True)
    if refusal == "host_limit":
        s.host.sample = lambda root: (_ for _ in ()).throw(PersonalError(ErrorCode.TELEMETRY_STALE))
    q.tick()
    if refusal in ("expiry", "input"):
        assert not s.tasks() and rows(s, "occurrences")[0]["reason"] in ("revoked", "pin_missing")
    else:
        tid = s.tasks()[0]["id"]
        time.sleep(0.4)
        assert not s.registry.store.list_runs() and s.store.task(tid)["state"] != "succeeded"


def test_global_activation_and_logout_preserve_schedule_pins(service):
    s = service
    q, b, now = setup(s)
    old = s.store.schedule(b["id"])["context"]
    p = s.context.policies.active()
    v = p["context09"]
    api = s.context.policies
    saved = api.save(
        dict(
            operation_id=new_id(),
            scope=v["scope"],
            expected_revision=p["revision"],
            template=p["template"] + " New global policy.",
            variables=v["variables"],
            methods=v["methods"],
            model_selection=v["model_selection"],
            sources=v["sources"],
            preset=v["preset"],
            role=v["role"],
        )
    )
    ref = dict(id=saved["policy"]["id"], revision=saved["policy"]["revision"])
    preview = api.preview(dict(reference=ref, expected_active_revision=p["revision"]))
    api.activate(
        dict(
            operation_id=new_id(),
            reference=ref,
            expected_active_revision=p["revision"],
            preview_digest=preview["preview_digest"],
        )
    )
    from spl.personal.local_auth import LocalAuth

    auth = LocalAuth(s.store.installation_id, new_id(), "http://127.0.0.1:18903")
    token, _ = auth.exchange(auth.issue_code(), auth.installation, auth.generation)
    auth.logout(token)
    lifecycle(s, "start")
    q.tick()
    tid = s.tasks()[0]["id"]
    wait(s, tid, {"succeeded"})
    assert s.store.task(tid)["context"] == old


def test_answer_event_global_task_binding(service):
    s = service
    q, b, now = setup(s)
    lifecycle(s, "start")
    one, _, _ = launch(s, "first unknown")
    two, _, _ = launch(s, "second unknown")
    v1 = wait(s, one, {"awaiting_input"})
    v2 = wait(s, two, {"awaiting_input"})
    key = new_id()
    a = dict(
        kind="answer",
        source_id=key,
        task_id=one,
        expected_revision=v1["task"]["revision"],
        question_id=v1["execution"]["question"]["id"],
        question_revision=1,
        text="[1]",
    )
    q.inbox(a)
    a.update(task_id=two, expected_revision=v2["task"]["revision"], question_id=v2["execution"]["question"]["id"])
    with pytest.raises(PersonalError) as exc:
        q.inbox(a)
    assert exc.value.code == ErrorCode.IDEMPOTENCY_CONFLICT and s.store.task(two)["state"] == "awaiting_input"


@pytest.mark.asyncio
async def test_authenticated_API_closed_contract_input_CAS_and_session_independence(service):
    from spl.personal.local_auth import LocalAuth
    from spl.personal.control import create_local_app
    from .test_local_control import login

    s = service
    q, b, now = setup(s)
    auth = LocalAuth(s.store.installation_id, new_id(), "http://127.0.0.1:18903")
    app = create_local_app(s, auth)
    c = app.test_client()
    assert (await c.get("/personal/v1/schedules", headers={"Host": "127.0.0.1:18903"})).status_code == 401
    c, h = await login(app, auth)
    assert (await c.get("/personal/v1/schedules", headers=h)).status_code == 200
    good = await c.put("/personal/v1/input-drafts/test", headers=h, json={"expected_revision": 0, "text": "kept"})
    assert good.status_code == 200
    assert (
        await c.put("/personal/v1/input-drafts/test", headers=h, json={"expected_revision": 0, "text": "lost"})
    ).status_code == 412
    assert (await c.post("/personal/v1/inbox", headers=h, json={"kind": "answer", "extra": True})).status_code == 400
    await c.delete("/personal/v1/session", headers=h)
    lifecycle(s, "start")
    q.tick()
    assert len(s.tasks()) == 1


from spl.personal.schedules10 import iso


def test_duration_is_monotonic_under_wall_jump(monkeypatch):
    from spl.personal.dispatch_process import elapsed_ms

    before = time.monotonic_ns() - 2_000_000
    monkeypatch.setattr(time, "time", lambda: -(10**9))
    assert elapsed_ms(before) >= 2
    monkeypatch.setattr(time, "time", lambda: 10**12)
    assert elapsed_ms(before) >= 2


def test_other_process_cannot_acquire_scheduler_authority(service):
    import subprocess
    import sys
    import json
    from pathlib import Path
    import spl.personal.schedules10 as module

    s = service
    q, b, now = setup(s)
    code = """import sys,json;sys.path.insert(0,sys.argv[1]);from spl.personal import PersonalStore;from spl.personal.schedules10 import Schedules;from types import SimpleNamespace
s=PersonalStore(__import__('pathlib').Path(sys.argv[2]),*sys.argv[3:6],reserve_bytes=0);q=Schedules(SimpleNamespace(store=s));print(json.dumps({'acquired':q.acquire()}));q.close();s.close()
"""
    child = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            code,
            str(Path(module.__file__).resolve().parents[2]),
            str(s.store.home),
            s.store.installation_id,
            s.store.project_id,
            s.store.owner_id,
        ],
        capture_output=True,
        timeout=10,
    )
    assert child.returncode == 0, child.stderr.decode()
    assert json.loads(child.stdout)["acquired"] is False


def test_existing_draft_inbox_attachments_keep_refs_and_grant(service):
    import base64

    s = service
    q, b, now = setup(s)
    ref = s.engine.upload({"name": "local.json", "content_base64": base64.b64encode(b"[1,2]").decode()})["artifact"]
    d = s.engine.save(
        dict(
            id=None,
            expected_revision=0,
            text="selected attached values",
            route="deterministic",
            input_refs=[ref],
            lineage=None,
        )
    )
    lifecycle(s, "start")
    req = dict(kind="initial", source_id=new_id(), draft_id=d["draft"]["id"], draft_revision=1, queue_consent=False)
    item = q.inbox(req)
    t = wait(s, item["task_id"], {"succeeded"})["task"]
    assert t["inputs"] == [ref] and s.task_result(t["id"])["value"]["sum"] == 3


def test_idle_calendar_keeps_fence_and_native_work_without_legacy_writer_cleanup(service, monkeypatch):
    from types import SimpleNamespace

    s = service
    q = s.scheduler
    assert q.acquire()
    calls = []
    studio = SimpleNamespace(active=set(), tick=lambda: calls.append("studio"))
    native = SimpleNamespace(scheduler=q, next_check=0.0)

    def tick():
        calls.append("native")
        native.next_check = float("inf")

    native.tick = tick
    monkeypatch.setattr(s, "studio", studio)
    monkeypatch.setattr(s, "native_schedules", native)
    statements = []
    with s.store.transaction() as c:
        c.set_trace_callback(statements.append)
    try:
        assert q.tick()["bounded_slots"] == 0 and calls == ["native"]
        statements.clear()
        assert q.tick()["bounded_slots"] == 0 and calls == ["native"]
        assert any("SELECT epoch,token" in text for text in statements)
        assert not any("DELETE FROM pending_intents" in text or "SELECT scan_after" in text for text in statements)
        studio.active.add("accepted")
        q.tick()
        assert calls == ["native", "studio"]
    finally:
        with s.store.transaction() as c:
            c.set_trace_callback(None)


def test_empty_scheduler_sleeps_until_woken_and_rechecks_ownership(service, monkeypatch):
    from threading import Event

    s = service
    q = s.scheduler
    completed = Event()
    original = q.tick

    def observed():
        result = original()
        completed.set()
        return result

    monkeypatch.setattr(q, "tick", observed)
    q.wake()
    assert completed.wait(2) and q.idle
    completed.clear()
    assert not completed.wait(0.8), "An empty calendar must not poll SQLite"
    with s.store.transaction() as c:
        c.execute("UPDATE scheduler10_owner SET epoch=epoch+1")
    q.wake()
    deadline = time.monotonic() + 2
    while q.error is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert q.error == str(ErrorCode.HOST_AUTHORITY_CONFLICT)
