"""New END-only factory over canonical owned metadata + controlled Engine wire.

This is NOT a physical crash/VM/Engine/Core proof. Only the new API is tested;
the accepted fixture supplies production schema/rights/enrolment construction.
"""

from copy import deepcopy
import json

import pytest
from .fixtures.factory_session95 import prepared_session85 as prepared_session85, physical_wire85
from .test_qualification_attempts12 import setup as setup
from spl.personal import new_id, digest, PersonalError
from spl.personal.sandbox_adapter12 import BackendError
from spl.personal.sandbox_adapter12 import OwnedUnixTransport
from spl.personal.validation import canonical
from spl.personal.task_executor import TaskExecutor
from spl.personal import solution_runtime85 as module


@pytest.fixture
def active95(prepared_session85):
    x = prepared_session85
    s = x["s"]
    x["append"]("command_result:OWN_SETUP", "observed", x["result"])
    s.enrol_solution_environment85(x["session"], x["profile"], x["guest"])
    q = s.qualification_attempts
    wire, wd = physical_wire85(x, q.runtime)
    req = new_id()
    s.solution_qualification.create_request(
        dict(
            operation_id=req,
            id=req,
            solution_ref=x["ref"],
            suite_ref={k: x["suite"][k] for k in ("id", "revision", "digest")},
            backend_intent=dict(
                kind="desired", family=q.runtime.profile["family"], profile_digest=digest(q.runtime.profile)
            ),
            planned_resources=dict(max_tokens=0, max_active_ms=5000, max_actions=6),
        )
    )
    aid = new_id()
    q.create(dict(operation_id=aid, id=aid, request_id=req))

    def command(method):
        return getattr(q, method)(
            aid, dict(operation_id=new_id(), expected_revision=q.get(aid)["observation"]["revision"])
        )

    command("advance")
    wire.status = "exited"
    command("reconcile")
    command("finalize")
    assert q.get(aid)["observation"]["verdict"] == "PASS_SOLUTION_TESTS"
    life = s.solutions.get(x["ref"]["id"])["lifecycle"]
    s.solution_lifecycle.change(
        x["ref"]["id"],
        "approve",
        dict(
            operation_id=new_id(),
            expected_revision=1,
            manifest_digest=x["ref"]["digest"],
            expected_state_revision=life["ordinal"],
        ),
    )
    s.engine = TaskExecutor(s)
    preview = s.solution_execution.compose(
        x["ref"]["id"],
        dict(operation_id=new_id(), solution_ref=x["ref"], arguments=dict(text="second"), effect_consent=True),
    )
    snap = preview["summary"]
    key = new_id()
    body = dict(
        request_key=key,
        request_digest=preview["request_digest"],
        draft_id=preview["draft"]["id"],
        draft_revision=1,
        core_version_id=snap["context"]["object_version_ids"][0],
        summary_digest=snap["summary_digest"],
    )
    s.engine.intent(body)
    out = s.admit(key, preview["request_digest"])
    tid = out["task"]["id"]
    s.solution_execution.step(tid)
    with s.store.transaction() as c:
        execution = json.loads(
            c.execute("SELECT body FROM solution12_executions WHERE task_id=?", (tid,)).fetchone()[0]
        )
    aid = execution["attempt_id"]
    assert q.get(aid)["observation"]["state"] == "active"
    q.close()  # No socket/IO handle is lent to the new controller.
    x.update(q=q, aid=aid, tid=tid, wd=wd, wire=wire)
    return x


def snapshot(x):
    s = x["s"]
    with s.store.transaction() as c:
        personal = {
            t: [tuple(r) for r in c.execute("SELECT *FROM " + t)]
            for t in ("tasks", "action_ledger", "grants", "solution12_attempt_events", "operations", "holds")
        }
    with s.host.transaction() as c:
        host = {
            t: [tuple(r) for r in c.execute("SELECT *FROM " + t)]
            for t in ("preparation_events", "allocations", "file_io", "physical_reconciliations")
        }
    return personal, host, len(x["wire"].calls), len(x["wd"].calls)


def reopen_held95(x, monkeypatch):
    s = x["s"]
    x["q"]._failure(
        x["aid"], BackendError("OWN_CONTROLLED_CRASH95", unknown=True), "controlled_restart", state="unknown_end"
    )
    s.engine._hold(x["tid"], dict(reason="CONTROLLED_INTERRUPTION95", attempt_id=x["aid"]))
    with s.host.transaction() as c:
        c.execute(
            "UPDATE allocations SET state='quarantined',uncertainty='controller_ended'WHERE key=?",
            ("sandbox12:" + x["aid"],),
        )

    def raw_wire(self, method, path, body, limit):
        if self.endpoint.name == "watchdog81.sock":
            value = json.loads(body)
            return 200, canonical(x["wd"].call(path.rsplit("/", 1)[-1], value["binding"], value["container_id"]))
        return x["wire"].request(method, path, body, limit)

    monkeypatch.setattr(OwnedUnixTransport, "request", raw_wire)
    return getattr(module, "open_existing_solution_end_only95")(s, x["session"], x["aid"])


@pytest.mark.parametrize("bad", ["missing", "attempt_digest", "runtime", "scope"])
def test_trusted_reconcile_rejects_unbound_canonical_END_before_hold_release(active95, monkeypatch, bad):
    """Adjacent trusted hook fixture; not a second physical recovery path."""
    x = active95
    s = x["s"]
    end = reopen_held95(x, monkeypatch)
    try:
        with monkeypatch.context() as m:
            m.setattr(
                end, "_settle", lambda *a, **k: (_ for _ in ()).throw(BackendError("OWN_SETTLEMENT_INTERRUPTED95"))
            )
            end.cancel(
                x["aid"], dict(operation_id=new_id(), expected_revision=end.get(x["aid"])["observation"]["revision"])
            )
        assert end.get(x["aid"])["observation"]["end"]
        t = s.store.task(x["tid"])
        s.store.request_cancel(x["tid"], expected_revision=t["revision"])
        key = "sandbox12:" + x["aid"]
        with s.host.transaction() as c:
            # Unsupported corruption only inside this disposable fixture DB.
            for row in c.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'AND tbl_name='physical_reconciliations'"
            ).fetchall():
                c.execute('DROP TRIGGER "' + row[0] + '"')
            body = json.loads(
                c.execute("SELECT body FROM physical_reconciliations WHERE allocation=?", (key,)).fetchone()[0]
            )
            if bad == "missing":
                c.execute("DELETE FROM physical_reconciliations WHERE allocation=?", (key,))
            elif bad == "scope":
                c.execute("UPDATE allocations SET scope='qualification12:foreign'WHERE key=?", (key,))
            else:
                if bad == "attempt_digest":
                    body["attempt_digest"] = "a" * 64
                else:
                    body["runtime"] = dict(body["runtime"], evidence_kind="FOREIGN")
                c.execute("UPDATE physical_reconciliations SET body=?WHERE allocation=?", (json.dumps(body), key))
        before = snapshot(x)
        with pytest.raises(BackendError, match="solution_reconciliation_canonical_END_missing"):
            end._reconcile_terminal85(end.get(x["aid"])["attempt"], "cancelled")
        assert snapshot(x) == before
        assert s.store.task(x["tid"])["effect_hold_refs"]
    finally:
        end.close()


def test_cancel_terminal_lost_ACK_replays_only_committed_settlement(active95, monkeypatch):
    x = active95
    s = x["s"]
    end = reopen_held95(x, monkeypatch)
    try:
        original = s.store.transition
        lost = []

        def transition(*a, **k):
            result = original(*a, **k)
            if k.get("state") == "cancelled" and not lost:
                lost.append(True)
                raise BackendError("OWN_TERMINAL_ACK_LOST95")
            return result

        monkeypatch.setattr(s.store, "transition", transition)
        value = dict(operation_id=new_id(), expected_revision=end.get(x["aid"])["observation"]["revision"])
        end.cancel(x["aid"], value)
        assert lost and s.store.task(x["tid"])["state"] == "cancelled"
        before = snapshot(x)
        task = s.store.task(x["tid"])
        end.cancel(x["aid"], value)  # Exact original command receipt, no new key.
        assert snapshot(x) == before
        end.finalize(
            x["aid"], dict(operation_id=new_id(), expected_revision=end.get(x["aid"])["observation"]["revision"])
        )
        after = snapshot(x)
        assert after[2:] == before[2:]
        assert after[0]["tasks"] == before[0]["tasks"] and after[0]["action_ledger"] == before[0]["action_ledger"]
        assert s.store.task(x["tid"]) == task
        h = end.get(x["aid"])["observation"]
        assert h["state"] == "cancelled" and h["first_error"]["code"] == "OWN_CONTROLLED_CRASH95"
        assert not task["effect_hold_refs"] and task["budget"]["reserved_actions"] == 0
    finally:
        end.close()


def test_saved_cancel_intent_then_finalize_keeps_task_and_attempt_cancelled(active95, monkeypatch):
    x = active95
    s = x["s"]
    end = reopen_held95(x, monkeypatch)
    try:
        t = s.store.task(x["tid"])
        s.store.request_cancel(x["tid"], expected_revision=t["revision"])
        x["wire"].status = "exited"
        end.reconcile(
            x["aid"], dict(operation_id=new_id(), expected_revision=end.get(x["aid"])["observation"]["revision"])
        )
        assert end.get(x["aid"])["observation"]["end"]
        end.finalize(
            x["aid"], dict(operation_id=new_id(), expected_revision=end.get(x["aid"])["observation"]["revision"])
        )
        assert s.store.task(x["tid"])["state"] == "cancelled"
        assert end.get(x["aid"])["observation"]["state"] == "cancelled"
    finally:
        end.close()


def test_cancel_arriving_at_finalize_settlement_has_one_consistent_terminal(active95, monkeypatch):
    x = active95
    s = x["s"]
    end = reopen_held95(x, monkeypatch)
    try:
        x["wire"].status = "exited"
        end.reconcile(
            x["aid"], dict(operation_id=new_id(), expected_revision=end.get(x["aid"])["observation"]["revision"])
        )
        original = end._settle

        def concurrent_cancel(*a, **k):
            task = s.store.task(x["tid"])
            s.store.request_cancel(x["tid"], expected_revision=task["revision"])
            return original(*a, **k)

        monkeypatch.setattr(end, "_settle", concurrent_cancel)
        end.finalize(
            x["aid"], dict(operation_id=new_id(), expected_revision=end.get(x["aid"])["observation"]["revision"])
        )
        assert s.store.task(x["tid"])["state"] == "cancelled"
        h = end.get(x["aid"])["observation"]
        assert h["state"] == "cancelled"
    finally:
        end.close()


def test_open_saved_exact_solution_end_only_without_mutation(active95):
    x = active95
    before = snapshot(x)
    factory = getattr(module, "open_existing_solution_end_only95")
    end = factory(x["s"], x["session"], x["aid"])
    try:
        assert end.runtime.identity() == x["q"].get(x["aid"])["attempt"]["runtime"]
        assert end.get(x["aid"])["observation"]["task_id"] == x["tid"]
        assert end.get(x["aid"])["scope"] == "SOLUTION_END_ONLY85"
        assert not any(end.get(x["aid"])["capabilities"].values())
        assert snapshot(x) == before
        for fn in (
            lambda: end.create({}),
            lambda: end.advance(x["aid"], {}),
            lambda: end._fund({}, x["tid"]),
            lambda: end.runtime.adapter.arm(end.get(x["aid"])["attempt"], "c" * 64),
            lambda: end.runtime.adapter.start(end.get(x["aid"])["attempt"], "c" * 64, lambda *a: None),
            lambda: end.runtime.adapter.watchdog.call("go", {}, "c" * 64),
            lambda: end.runtime.adapter.transport.request("POST", "/v1.47/containers/create", b"{}", 1024),
        ):
            with pytest.raises(BackendError):
                fn()
        assert snapshot(x) == before
    finally:
        end.close()


@pytest.mark.parametrize("unknown", [False, True])
def test_reopened_restricted_cancel_END_settles_only_original(active95, monkeypatch, unknown):
    x = active95
    s = x["s"]
    if unknown:
        x["q"]._failure(
            x["aid"], BackendError("OWN_CONTROLLED_CRASH95", unknown=True), "controlled_restart", state="unknown_end"
        )
        s.engine._hold(x["tid"], dict(reason="CONTROLLED_INTERRUPTION95", attempt_id=x["aid"]))
        with s.host.transaction() as c:
            c.execute(
                "UPDATE allocations SET state='quarantined',uncertainty='controller_ended'WHERE key=?",
                ("sandbox12:" + x["aid"],),
            )
    before = snapshot(x)
    original = s.store.task(x["tid"])

    def raw_wire(self, method, path, body, limit):
        if self.endpoint.name == "watchdog81.sock":
            value = json.loads(body)
            op = path.rsplit("/", 1)[-1]
            return 200, canonical(x["wd"].call(op, value["binding"], value["container_id"]))
        return x["wire"].request(method, path, body, limit)

    monkeypatch.setattr(OwnedUnixTransport, "request", raw_wire)
    end = getattr(module, "open_existing_solution_end_only95")(s, x["session"], x["aid"])
    try:
        end.cancel(
            x["aid"], dict(operation_id=new_id(), expected_revision=end.get(x["aid"])["observation"]["revision"])
        )
        h = end.get(x["aid"])["observation"]
        assert h.get("end"), {k: h.get(k) for k in ("state", "reason", "first_error", "cleanup_errors")}
        if h["state"] not in {"completed", "failed", "cancelled", "blocked"}:
            end.finalize(x["aid"], dict(operation_id=new_id(), expected_revision=h["revision"]))
        h = end.get(x["aid"])["observation"]
        assert h["state"] == "cancelled" and h["end"] and h["removed"], {
            k: h.get(k) for k in ("state", "reason", "first_error", "cleanup_errors", "removed")
        }
        end._admission_settle(end.get(x["aid"])["attempt"])
        task = s.store.task(x["tid"])
        assert task["state"] == "cancelled" and task["accepted_snapshot"] == original["accepted_snapshot"]
        assert task["budget"]["reserved_actions"] == 0
        with s.store.transaction() as c:
            after_tasks = [r[0] for r in c.execute("SELECT id FROM tasks")]
            ledger = [dict(r) for r in c.execute("SELECT *FROM action_ledger WHERE task_id=?", (x["tid"],))]
        assert len(after_tasks) == len(before[0]["tasks"])
        assert all(r["state"] == "charged" for r in ledger)
        if unknown:
            assert h["first_error"]["unknown"] is True and h["first_error"]["code"] == "OWN_CONTROLLED_CRASH95"
            assert sum(r["actual_ms"] for r in ledger) >= 120000
        assert task["effect_hold_refs"] == []
        assert s.host.linked(x["aid"])["state"] == "released"
        with s.host.transaction() as c:
            assert c.execute(
                "SELECT body FROM physical_reconciliations WHERE allocation=?", ("sandbox12:" + x["aid"],)
            ).fetchone()
            assert (
                len(
                    [
                        r
                        for r in c.execute("SELECT body FROM preparation_events")
                        if json.loads(r[0]).get("step") == "solution85_enrolment"
                    ]
                )
                == 1
            )
        assert not any(op in {"arm", "go"} for op in x["wd"].calls[before[3] :])
        assert not any(
            "/containers/create" in path or path.endswith("/start")
            for method, path, body in x["wire"].calls[before[2] :]
        )
    finally:
        end.close()


@pytest.mark.parametrize(
    "bad",
    [
        "foreign_attempt",
        "wrong_kind",
        "changed_runtime",
        "duplicate_enrolment",
        "missing_enrolment",
        "registration",
        "uncertain_parent",
        "stale_parent_epoch",
        "wrong_plan",
        "wrong_session",
        "ordinary_identity",
    ],
)
def test_open_refuses_without_effect_or_unearned_settlement(active95, bad):
    x = active95
    s = x["s"]
    entity = x["aid"]
    session = x["session"]
    d = session.driver
    if bad == "foreign_attempt":
        entity = new_id()
    elif bad == "wrong_session":
        session = object()
    elif bad == "wrong_plan":
        d.identity = dict(d.identity, plan_digest="f" * 64)
    elif bad in {"uncertain_parent", "stale_parent_epoch"}:
        with s.host.transaction() as c:
            if bad == "uncertain_parent":
                c.execute(
                    "UPDATE allocations SET uncertainty='preparation73_unknown'WHERE key=?",
                    (d.binding["keys"]["process"],),
                )
            else:
                c.execute("UPDATE allocations SET epoch=epoch-1 WHERE key=?", (d.binding["keys"]["process"],))
    elif bad in {"duplicate_enrolment", "missing_enrolment", "registration"}:
        with s.host.transaction() as c:
            row = c.execute(
                "SELECT ordinal,body FROM preparation_events WHERE allocation=?AND json_extract(body,'$.step')='solution85_enrolment'",
                (d.binding["keys"]["process"],),
            ).fetchone()
            if bad != "duplicate_enrolment":
                # Corrupt only this disposable synthetic journal, to exercise
                # the read gate on unsupported persisted input.
                for trigger in c.execute(
                    "SELECT name FROM sqlite_master WHERE type='trigger'AND tbl_name='preparation_events'"
                ).fetchall():
                    c.execute('DROP TRIGGER "' + trigger[0] + '"')
            if bad == "missing_enrolment":
                c.execute(
                    "DELETE FROM preparation_events WHERE allocation=?AND ordinal=?",
                    (d.binding["keys"]["process"], row["ordinal"]),
                )
            elif bad == "duplicate_enrolment":
                d._append(c, d._rows(c), "solution85_enrolment", "observed", json.loads(row["body"])["receipt"])
            else:
                event = json.loads(row["body"])
                event["receipt"]["registration"]["source_sha256"] = "a" * 64
                c.execute(
                    "UPDATE preparation_events SET body=?WHERE allocation=?AND ordinal=?",
                    (json.dumps(event), d.binding["keys"]["process"], row["ordinal"]),
                )
    else:
        # Bounded fixture DB intentionally lacks immutable-row triggers here only.
        with s.store.transaction() as c:
            doc = json.loads(c.execute("SELECT body FROM solution12_attempts WHERE id=?", (entity,)).fetchone()[0])
            if bad == "wrong_kind":
                doc["runtime"]["evidence_kind"] = "ACTUAL_FIXED_BACKEND_PROBES81"
            elif bad == "changed_runtime":
                doc["runtime"]["profile_digest"] = "b" * 64
            else:
                doc["execution85"]["task_id"] = new_id()
                doc["digest"] = digest({k: v for k, v in doc.items() if k != "digest"})
            # Simulate an inconsistent persisted document without bypassing a
            # production trigger: replace fixture table schema, not real history.
            c.execute("DROP TRIGGER IF EXISTS solution12_attempts_immutable_update")
            triggers = c.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'AND tbl_name='solution12_attempts'AND sql LIKE '%UPDATE%' "
            ).fetchall()
            for row in triggers:
                c.execute('DROP TRIGGER "' + row[0] + '"')
            c.execute("UPDATE solution12_attempts SET body=?WHERE id=?", (json.dumps(doc), entity))
    before = snapshot(x)
    with pytest.raises((BackendError, PersonalError)):
        getattr(module, "open_existing_solution_end_only95")(s, session, entity)
    assert snapshot(x) == before
