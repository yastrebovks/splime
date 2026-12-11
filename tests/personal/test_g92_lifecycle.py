"""G92 software acceptance: production admission/worker/attempt/settlement.

Only runtime/environment/approval and Docker wire are deterministic fixtures.
No Task, execution attempt, result, ledger or END is seeded. No VM/Core runs.
"""

import copy
import json
import time
from datetime import timedelta
from types import SimpleNamespace

import pytest
from .test_qualification_attempts12 import setup as setup
from .test_mcp14 import connect, call
from .test_mcp14_grants import grant
from spl.personal import new_id, digest, PersonalError, ErrorCode
from spl.personal.database import encode, decode
from spl.personal.validation import utc_now, timestamp
from spl.personal.solution_runtime85 import SolutionAttempts
from spl.personal.task_executor import TaskExecutor
from spl.personal.local_service import LocalService
from spl.personal.sandbox_adapter12 import DockerSandboxAdapter
from spl.daemon import solution_scope85 as scope


@pytest.fixture
def lifecycle(setup, monkeypatch):
    s, wire, doc, suite, req, profile, runtime = setup
    # Installed control uses its private home as cwd, keeping AF_UNIX paths short.
    monkeypatch.chdir(s.store.home)
    s.engine.close()
    s.engine = TaskExecutor(s)  # real worker, explicit ticks
    s.qualification_attempts.close()

    class SoftwareAdapter(DockerSandboxAdapter):
        def _proof(self, *a, **kw):
            return dict(scope="SOFTWARE_WATCHDOG_ONLY")

        def arm(self, doc, cid):
            return dict(scope="SOFTWARE_WATCHDOG_ONLY", container_id=cid)

        def start(self, doc, cid, notify):
            return super().start(
                doc, cid, lambda kind, r: notify(kind, dict(r, watchdog=dict(scope="SOFTWARE_WATCHDOG_ONLY")))
            )

    runtime.adapter = SoftwareAdapter(profile, wire)
    runtime.require_current = lambda **kw: None
    runtime.require_solution = lambda *a, **kw: None
    env = SimpleNamespace(for_ref=lambda ref: runtime, runtimes={doc["digest"]: runtime})
    s.solution_environment85 = env
    s.qualification_attempts = SolutionAttempts(s, env)
    evidence = dict(suite_ref={k: suite[k] for k in ("id", "revision", "digest")}, runtime=runtime.identity())
    ref = dict(id=doc["solution"]["id"], revision=1, digest=doc["digest"])
    approval = dict(
        solution_ref=ref, evidence=evidence, actor=s.store.owner_id, scope="private_exact_revision", grants_created=0
    )
    approval["digest"] = digest(approval)
    with s.store.transaction() as c:
        c.execute(
            "INSERT INTO solution12_lifecycle VALUES(?,?,?,?)",
            (
                ref["id"],
                1,
                1,
                encode(
                    dict(
                        state="approved",
                        ordinal=1,
                        manifest_digest=doc["digest"],
                        approval=approval,
                        evidence=evidence,
                        actor=s.store.owner_id,
                        recorded_at=utc_now(),
                    )
                ),
            ),
        )

    class Secrets:
        def __init__(self):
            self.data = {}

        def put(self, key, value):
            self.data["file:" + key] = value
            return "file:" + key

        def get(self, key):
            return self.data[key]

        def delete(self, key):
            self.data.pop(key, None)

    s.mcp._secrets = Secrets()
    body = dict(
        operation_id=new_id(),
        id=new_id(),
        name="G92 software only",
        exports=[
            dict(
                solution_ref=ref,
                argument_constraints=dict(
                    type="object",
                    properties={"text": {"type": "string", "enum": ["second"]}},
                    required=["text"],
                    additionalProperties=False,
                ),
            )
        ],
        budget_limits=dict(max_tokens=1, max_actions=6, max_active_ms=180000, wall_seconds=600),
        expires_at=(timestamp(utc_now()) + timedelta(hours=1)).isoformat().replace("+00:00", "Z"),
    )
    monkeypatch.setattr("spl.personal.mcp_wrapper14.verify_component", lambda: dict(digest="b" * 64))
    return s, wire, body, req


def head(s, aid):
    return s.qualification_attempts.get(aid)["observation"]


def command(s, aid, name):
    return getattr(s.qualification_attempts, name)(
        aid, dict(operation_id=new_id(), expected_revision=head(s, aid)["revision"])
    )


def attempt(s, tid):
    with s.store.transaction() as c:
        return decode(c.execute("SELECT body FROM solution12_executions WHERE task_id=?", (tid,)).fetchone()[0])[
            "attempt_id"
        ]


def ledger(s, tid):
    with s.store.transaction() as c:
        return [dict(r) for r in c.execute("SELECT * FROM action_ledger WHERE task_id=? ORDER BY action_key", (tid,))]


def start(lifecycle):
    s, w, b, _ = lifecycle
    _, token = connect(s, b)
    request = call(b)
    g = grant(s, b, request)
    scope.enrol(s.host, g)
    out = s.mcp.invoke(token, request)
    return token, request, out, g


def test_exact_qualification_binding_replay(lifecycle):
    s, w, b, req = lifecycle
    key = new_id()
    q = s.qualification_attempts
    request = dict(operation_id=new_id(), id=new_id(), request_id=req["id"], task_key=key)
    ack = q.create(request)
    assert q.get(request["id"])["attempt"]["task_key"] == key and q.create(request) == ack
    g = grant(s, b, dict(operation_key=key, solution_ref=b["exports"][0]["solution_ref"], arguments={}))
    g["source"]["calls"][0].update(kind="test", caller_id=s.store.owner_id, arguments_digest=None)
    scope.enrol(s.host, g)
    command(s, request["id"], "advance")
    h = head(s, request["id"])
    assert h["state"] == "active", h
    tid = h["task_id"]
    assert len(s.tasks()) == 1 and w.launches == 1
    assert q.create(request) == ack and len(s.tasks()) == 1
    with pytest.raises(PersonalError):
        q.create(dict(request, operation_id=new_id(), id=new_id()))
    with pytest.raises(PersonalError):
        q.create(dict(request, task_key=new_id()))
    command(s, request["id"], "cancel")
    assert head(s, request["id"])["state"] == "cancelled", head(s, request["id"])
    assert all(r["state"] == "charged" for r in ledger(s, tid))


def test_exact_qualification_cancel_after_controller_clock_drift(lifecycle, monkeypatch):
    from spl.daemon import host_file_io
    from spl.personal import os_session

    s, w, b, req = lifecycle
    actual_session = os_session.session_witness()
    clock = {"boot": "a" * 64}
    monkeypatch.setattr(os_session, "session_witness", lambda: {**actual_session, "legacy_boot_sha256": clock["boot"]})
    monkeypatch.setattr(host_file_io, "boot_identity", lambda: clock["boot"])
    key = new_id()
    q = s.qualification_attempts
    request = dict(operation_id=new_id(), id=new_id(), request_id=req["id"], task_key=key)
    q.create(request)
    g = grant(s, b, dict(operation_key=key, solution_ref=b["exports"][0]["solution_ref"], arguments={}))
    g["source"]["calls"][0].update(kind="test", caller_id=s.store.owner_id, arguments_digest=None)
    scope.enrol(s.host, g)
    command(s, request["id"], "advance")
    h = head(s, request["id"])
    assert h["state"] == "active", h
    assert w.launches == 1
    with s.host.transaction() as c:
        saved = dict(c.execute("SELECT * FROM file_io WHERE key=?", (h["control_io_key"],)).fetchone())
    assert json.loads(saved["controller"])["version"] == 2
    clock["boot"] = "b" * 64
    command(s, request["id"], "cancel")
    h = head(s, request["id"])
    assert h["state"] == "cancelled" and h["removed"] and h["end"], h
    assert not h["cleanup_errors"]
    assert s.store.task(h["task_id"])["state"] == "cancelled"
    assert all(r["state"] == "charged" for r in ledger(s, h["task_id"]))
    with s.host.transaction() as c:
        ended = dict(c.execute("SELECT * FROM file_io WHERE key=?", (h["control_io_key"],)).fetchone())
    assert ended["state"] == "ended"
    assert all(ended[k] == saved[k] for k in ("owner", "controller", "demand", "epoch"))


def test_mcp_worker_complete_canonical_caller(lifecycle):
    s, w, b, _ = lifecycle
    token, request, out, g = start(lifecycle)
    tid = out["task_id"]
    s.engine._run_task11(tid)
    aid = attempt(s, tid)
    assert head(s, aid)["state"] == "active", head(s, aid)
    assert w.launches == 1 and s.qualification_attempts.get(aid)["attempt"]["task_key"] == request["operation_key"]
    w.status = "exited"
    s.engine._run_task11(tid)
    assert s.store.task(tid)["state"] == "succeeded", head(s, aid)
    result = s.task_result(tid)
    assert result["value"] == {"text": "expected"}
    before = ledger(s, tid)
    s.solution_execution.settle_admission(tid)
    command(s, aid, "finalize")
    assert ledger(s, tid) == before and all(r["state"] == "charged" for r in before)
    with s.store.transaction() as c:
        row = s.solution_execution._admission(c, tid)
        assert row["caller"] == b["id"] and row["key"] == request["operation_key"]
        assert not c.execute("SELECT 1 FROM pending_intents").fetchone()
    assert s.mcp.invoke(token, request) == out and len(s.tasks()) == 1 and w.launches == 1


@pytest.mark.parametrize("mismatch", ["unassigned", "solution", "owner", "installation", "kind"])
def test_qualification_exact_scope_refused_before_task(lifecycle, mismatch):
    s, w, b, req = lifecycle
    key = new_id()
    g = grant(s, b, dict(operation_key=key, solution_ref=b["exports"][0]["solution_ref"], arguments={}))
    item = g["source"]["calls"][0]
    item.update(kind="test", caller_id=s.store.owner_id, arguments_digest=None)
    if mismatch == "unassigned":
        key = new_id()
    elif mismatch == "solution":
        item["solution_ref"] = dict(item["solution_ref"], id=new_id())
    elif mismatch == "kind":
        item.update(kind="ordinary", arguments_digest=digest({}))
    elif mismatch == "owner":
        item.update(owner_id=new_id(), caller_id=new_id())
    elif mismatch == "installation":
        item["installation_id"] = new_id()
    if mismatch == "owner":
        item["caller_id"] = item["owner_id"]
    scope.enrol(s.host, g)
    q = s.qualification_attempts
    body = dict(operation_id=new_id(), id=new_id(), request_id=req["id"], task_key=key)
    q.create(body)
    command(s, body["id"], "advance")
    h = head(s, body["id"])
    assert h["state"] == "failed" and h["first_error"]["code"].startswith("mcp14_physical_"), h
    assert not s.tasks() and w.launches == 0
    with s.host.transaction() as c:
        assert not c.execute("SELECT 1 FROM completion_intents11 WHERE trial_id=?", (g["id"],)).fetchone()


def test_owner_sdk_worker_neighbor(lifecycle):
    s, w, b, _ = lifecycle
    ref = b["exports"][0]["solution_ref"]
    key = new_id()
    composed = s.solution_execution.compose(
        ref["id"], dict(operation_id=new_id(), solution_ref=ref, arguments={"text": "second"}, effect_consent=True)
    )
    snap = composed["summary"]
    g = grant(s, dict(id=s.store.owner_id), dict(operation_key=key, solution_ref=ref, arguments={"text": "second"}))
    scope.enrol(s.host, g)
    s.engine.intent(
        dict(
            request_key=key,
            request_digest=digest(snap),
            draft_id=snap["draft_id"],
            draft_revision=1,
            core_version_id=snap["context"]["object_version_ids"][0],
            summary_digest=snap["summary_digest"],
        )
    )
    out = s.admit(key, digest(snap))
    tid = out["task"]["id"]
    s.engine._run_task11(tid)
    aid = attempt(s, tid)
    assert head(s, aid)["state"] == "active", head(s, aid)
    w.status = "exited"
    s.engine._run_task11(tid)
    assert s.store.task(tid)["state"] == "succeeded" and s.task_result(tid)["value"] == {"text": "expected"}
    with s.store.transaction() as c:
        assert s.solution_execution._admission(c, tid)["caller"] == s.store.owner_id


@pytest.mark.parametrize("mode", ["queued", "running", "cancel_unknown", "start_unknown"])
def test_cancel_reconcile_worker_restart_keeps_caller_and_end(lifecycle, mode):
    s, w, b, _ = lifecycle
    token, request, out, g = start(lifecycle)
    tid = out["task_id"]
    if mode != "queued":
        if mode == "start_unknown":
            w.fault = "start_unknown"
        s.engine._run_task11(tid)
        aid = attempt(s, tid)
        if mode == "cancel_unknown":
            w.fault = "cancel_unknown"
    s.mcp.cancel(token, out["handle"], s.store.task(tid)["revision"])
    if mode in {"cancel_unknown", "start_unknown"}:
        assert s.store.task(tid)["state"] == "cancel_requested"
        lease = s.host.linked(aid)
        assert lease["state"] != "released" and not s.host.release(lease["key"])
        before = ledger(s, tid)
        assert any(r["state"] != "charged" for r in before)
        # New real worker/controller reads the same immutable Task and attempt.
        s.engine.close()
        s.engine = TaskExecutor(s)
        w.fault = None
        w.status = "exited"
        s.engine.reconcile(tid)
        assert w.launches == 1
    assert s.store.task(tid)["state"] == "cancelled", s.task_view(tid)
    before = ledger(s, tid)
    s.engine.reconcile(tid)
    s.solution_execution.settle_admission(tid)
    assert ledger(s, tid) == before and all(r["state"] == "charged" for r in before)
    with s.store.transaction() as c:
        assert s.solution_execution._admission(c, tid)["caller"] == b["id"]
        assert not c.execute("SELECT 1 FROM pending_intents").fetchone()
    if mode == "queued":
        assert not w.launches


@pytest.mark.parametrize(
    "point",
    [
        "mcp14_invocation_ack",
        "attempt12_after_admission_action_settled",
        "attempt12_after_admission_intent_settled",
        "attempt12_after_cleanup_receipt",
    ],
)
def test_lost_ack_worker_recovery_same_identity(lifecycle, point):
    s, w, b, _ = lifecycle
    _, token = connect(s, b)
    request = call(b)
    g = grant(s, b, request)
    scope.enrol(s.host, g)
    seen = []

    def fault(p):
        if p == point and not seen:
            seen.append(p)
            raise OSError("SOFTWARE lost ACK " + p)

    s.store.fault = fault
    if point == "mcp14_invocation_ack":
        with pytest.raises(PersonalError):
            s.mcp.invoke(token, request)
        s.store.fault = lambda _: None
    out = s.mcp.invoke(token, request)
    tid = out["task_id"]
    s.engine._run_task11(tid)
    aid = attempt(s, tid)
    if point != "mcp14_invocation_ack" and not seen:
        w.status = "exited"
        s.engine._run_task11(tid)
    assert seen
    s.store.fault = lambda _: None
    if s.store.task(tid)["state"] not in {"succeeded", "failed", "cancelled"}:
        w.status = "exited"
        s.engine.reconcile(tid)
    if s.store.task(tid)["state"] not in {"succeeded", "failed", "cancelled"}:
        s.engine._run_task11(tid)
    assert s.store.task(tid)["state"] in {"succeeded", "failed", "cancelled"}, head(s, aid)
    before = ledger(s, tid)
    s.engine.reconcile(tid)
    assert ledger(s, tid) == before and all(r["state"] == "charged" for r in before)
    assert s.mcp.invoke(token, request) == out and len(s.tasks()) == 1 and w.launches == 1


def test_terminal_pending_not_ignored_and_reconcile_settles_once(lifecycle):
    s, w, b, _ = lifecycle
    token, request, out, g = start(lifecycle)
    tid = out["task_id"]
    s.engine._run_task11(tid)
    aid = attempt(s, tid)
    w.status = "exited"
    s.engine._run_task11(tid)
    with s.store.transaction() as c:
        row = s.solution_execution._admission(c, tid)
        snap = decode(row["snapshot"])
    # A delayed durable producer observation uses the original canonical API.
    # Inject only a delayed pending marker; Task/result/identity/charge all came
    # through production. record_intent itself won't resurrect settled markers.
    with s.store.transaction() as c:
        c.execute("INSERT INTO pending_intents VALUES(?,?,?)", (b["id"], "admit", row["key"]))
    with pytest.raises(PersonalError) as e:
        command(s, aid, "finalize")
    assert e.value.code == ErrorCode.PROCESS_UNCERTAIN
    before = ledger(s, tid)
    s.engine.reconcile(tid)
    command(s, aid, "finalize")
    assert ledger(s, tid) == before
    with s.store.transaction() as c:
        assert not c.execute("SELECT 1 FROM pending_intents").fetchone()


@pytest.mark.parametrize("kind", ["missing", "ambiguous", "caller", "parent", "snapshot", "digest", "task", "attempt"])
def test_corrupt_admission_relations_refused_without_settlement(lifecycle, kind):
    s, w, b, _ = lifecycle
    token, request, out, g = start(lifecycle)
    tid = out["task_id"]
    ex = s.solution_execution._binding(tid)
    before = ledger(s, tid)

    class Cursor:
        def __init__(self, rows):
            self.rows = rows

        def fetchall(self):
            return self.rows

        def fetchone(self):
            return self.rows[0] if self.rows else None

    class ReadFault:
        """Read corruption only; real immutable production DB is untouched."""

        def __init__(self, c):
            self.c = c

        def execute(self, sql, args=()):
            result = self.c.execute(sql, args)
            if sql.startswith("SELECT * FROM operations WHERE operation="):
                rows = [dict(r) for r in result.fetchall()]
                if kind == "missing":
                    rows = []
                elif kind == "ambiguous":
                    rows = rows + rows
                elif kind in {"caller", "digest", "snapshot"}:
                    rows[0] = dict(rows[0])
                    if kind == "snapshot":
                        rows[0]["snapshot"] = encode(dict(decode(rows[0]["snapshot"]), draft_id=new_id()))
                    else:
                        rows[0][kind] = new_id() if kind == "caller" else "0" * 64
                return Cursor(rows)
            if kind == "parent" and sql == "SELECT body FROM grants WHERE task_id=?":
                rows = [dict(r) for r in result.fetchall()]
                body = decode(rows[0]["body"])
                body["parent_authorization_ref"] = None
                return Cursor([(encode(body),)])
            return result

    with s.store.transaction() as c:
        if kind in {"task", "attempt"}:
            ex = copy.deepcopy(ex)
            ex["task_id" if kind == "task" else "attempt_id"] = new_id()
            with pytest.raises(PersonalError):
                s.solution_execution._execution_identity(c, ex)
        else:
            with pytest.raises(PersonalError):
                s.solution_execution._admission(ReadFault(c), tid)
    assert ledger(s, tid) == before and not w.launches


def reopen(s, *, running_control_fixture=False):
    home = s.store.home
    ids = (s.store.installation_id, s.store.project_id, s.store.owner_id)
    env = s.solution_environment85
    secrets = s.mcp._secrets
    s.close()
    again = LocalService(home, ids, reserve_bytes=0, task_executor=False)
    again.qualification_attempts.close()
    again.solution_environment85 = env
    again.qualification_attempts = SolutionAttempts(again, env)
    if running_control_fixture:
        # Only physical control-channel reopening needs actual enrolled parent
        # metadata. All worker/attempt/admission/budget/END paths remain real.
        again.qualification_attempts._reopen_io = lambda entity: None
    again.mcp._secrets = secrets
    again.engine = TaskExecutor(again)
    return again


@pytest.mark.parametrize("phase", ["queued", "terminal", "running_unknown"])
def test_full_service_reopen_original_task_and_accounting(lifecycle, phase):
    s, w, b, _ = lifecycle
    token, request, out, g = start(lifecycle)
    tid = out["task_id"]
    if phase != "queued":
        s.engine._run_task11(tid)
        aid = attempt(s, tid)
        if phase == "terminal":
            w.status = "exited"
            s.engine._run_task11(tid)
        else:
            w.fault = "cancel_unknown"
            s.mcp.cancel(token, out["handle"], s.store.task(tid)["revision"])
            assert s.host.linked(aid)["state"] != "released"
    before = ledger(s, tid)
    launches = w.launches
    again = reopen(s, running_control_fixture=phase == "running_unknown")
    try:
        assert len(again.tasks()) == 1 and ledger(again, tid) == before
        found = again.mcp.operation(b["id"], request["operation_key"])
        assert found["task_id"] == tid and found["handle"] == out["handle"]
        with again.store.transaction() as c:
            assert again.solution_execution._admission(c, tid)["caller"] == b["id"]
        if phase == "queued":
            again.solution_execution.cancel(tid, again.store.task(tid)["revision"])
        elif phase == "terminal":
            again.engine.reconcile(tid)
        else:
            assert again.host.linked(aid)["state"] != "released"
            w.fault = None
            w.status = "exited"
            again.engine.reconcile(tid)
        assert again.store.task(tid)["state"] == ("succeeded" if phase == "terminal" else "cancelled"), (
            head(again, aid) if phase != "queued" else again.task_view(tid)
        )
        assert w.launches == launches and all(r["state"] == "charged" for r in ledger(again, tid))
    finally:
        again.close()


def test_qualification_create_lost_ack_full_reopen(lifecycle):
    s, w, b, req = lifecycle
    key = new_id()
    body = dict(operation_id=new_id(), id=new_id(), request_id=req["id"], task_key=key)
    ack = s.qualification_attempts.create(body)
    again = reopen(s)
    try:
        assert again.qualification_attempts.create(body) == ack
        assert again.qualification_attempts.get(body["id"])["attempt"]["task_key"] == key
        with pytest.raises(PersonalError):
            again.qualification_attempts.create(dict(body, operation_id=new_id(), id=new_id()))
        assert not again.tasks() and not w.launches
    finally:
        again.close()


@pytest.mark.parametrize("via", ["mcp", "worker"])
def test_queued_attempt_before_advance_cancel_same_task(lifecycle, via):
    s, w, b, _ = lifecycle
    token, request, out, g = start(lifecycle)
    tid = out["task_id"]
    ex = s.solution_execution._binding(tid)
    s.qualification_attempts.create(
        dict(operation_id=ex["attempt_id"], id=ex["attempt_id"], request_id=ex["request_id"])
    )
    assert head(s, ex["attempt_id"])["task_id"] is None
    if via == "mcp":
        s.mcp.cancel(token, out["handle"], s.store.task(tid)["revision"])
    else:
        s.store.request_cancel(tid, expected_revision=s.store.task(tid)["revision"])
        s.engine._run_task11(tid)
    assert s.store.task(tid)["state"] == "cancelled", s.task_view(tid)
    assert not w.launches and all(r["state"] == "charged" for r in ledger(s, tid))
    assert s.mcp.invoke(token, request) == out and len(s.tasks()) == 1
