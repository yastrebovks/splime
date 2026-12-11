"""R94-01: production reconciliation over bounded memory SQLite fixtures.

No Host constructor, process, OS-session producer, workload or network is used.
The producer hook tests exercise the adjacent trusted API, not a live runtime.
"""

from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

from spl.daemon import host_context as hc
from spl.personal.context_policy import ContextPolicy
from spl.personal.context_reconciliation import ContextReconciliation
from spl.personal.database import decode, encode
from spl.personal.domain import DomainStore
from spl.personal.errors import PersonalError
from spl.personal.validation import digest, new_id


LEGACY = dict(pid=20202, start="synthetic controller", boot="a" * 64)
TYPED = dict(
    **LEGACY,
    os_session=dict(
        provider="darwin-kern.bootsessionuuid-v1",
        session_uuid="055f8330-5b26-4bb8-a9c5-81bebfc7191c",
        legacy_boot_sha256="a" * 64,
    ),
)
PAIRS = [(LEGACY, LEGACY), (TYPED, TYPED), (TYPED, LEGACY), (LEGACY, TYPED)]
STATES = ["running", "unknown", "retained", "unrecognised", None]


class MemoryHost:
    def __init__(self):
        self.root = Path("/synthetic-review95-host-no-directory")
        self.authority_id, self.epoch = new_id(), 7
        self.c = sqlite3.connect(":memory:", isolation_level=None)
        self.c.row_factory = sqlite3.Row
        self.c.executescript("""
            CREATE TABLE authority(id,home);
            CREATE TABLE allocations(key,scope,digest,link,controller,prep,process,uncertainty,
                                    no_start_proven,consumer,state,reason,epoch);
            CREATE TABLE file_io(controller,state);
            CREATE TABLE preparation_events(allocation,ordinal,body);
            CREATE TABLE physical_reconciliations(allocation PRIMARY KEY,body);
        """)

    @contextmanager
    def transaction(self):
        self.c.execute("BEGIN IMMEDIATE")
        try:
            yield self.c
            self.c.commit()
        except BaseException:
            self.c.rollback()
            raise

    context_end_fence = hc.context_end_fence
    record_context_io_end = hc.record_context_io_end


class MemoryStore:
    _change = DomainStore._change
    _event = DomainStore._event
    _ledger_projection = staticmethod(DomainStore._ledger_projection)

    def __init__(self):
        self.home = Path("/synthetic-review95-home-no-directory")
        self.installation_id, self.project_id, self.owner_id = new_id(), new_id(), new_id()
        self.c = sqlite3.connect(":memory:", isolation_level=None)
        self.c.row_factory = sqlite3.Row
        self.c.executescript("""
            CREATE TABLE context09_jobs(id,digest,body,state,reason,lease,process,result);
            CREATE TABLE context09_commands(id PRIMARY KEY,kind,digest,result);
            CREATE TABLE contexts(digest,body);
            CREATE TABLE tasks(id,revision,seq,state,phase,reason,budget,context_digest);
            CREATE TABLE holds(id,task_id,evidence_digest,resolved,resolution_digest);
            CREATE TABLE action_ledger(task_id,action_key,tokens,active_ms,state,actual_tokens,actual_ms);
            CREATE TABLE task_events(task_id,seq,kind,body,created_at);
            CREATE TABLE artifact_roots(artifact_id,kind,root_id);
            CREATE TABLE runtime07_operations(id,state);
            CREATE TABLE questions(id,revision,task_id,lifecycle,retired_event_seq);
        """)

    @contextmanager
    def transaction(self):
        self.c.execute("BEGIN IMMEDIATE")
        try:
            yield self.c
            self.c.commit()
        except BaseException:
            self.c.rollback()
            raise

    def _hit(self, *args):
        pass

    def _task_row(self, c, task_id):
        return c.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()


@pytest.fixture
def make_case():
    opened = []

    def make(owner=TYPED, io=None, state="running", kind="context_task_helper", io_known=True):
        st, host = MemoryStore(), MemoryHost()
        opened.extend((st.c, host.c))
        op, tid, profile = new_id(), new_id(), "e" * 64
        action = op if kind == "context_task_helper" else new_id()
        scope = "context09:" + st.installation_id
        lease = scope + ":" + op
        result = dict(
            primary="controlled_failure",
            physical_end="unknown",
            process_end="unknown",
            io_end="parent_handles_closed" if io_known else "unknown",
            diagnostic=dict(physical_io_end_unknown=not io_known),
        )
        manifest = dict(project_id=st.project_id, owner_id=st.owner_id, generation="f" * 64, sources=[])
        budget = dict(
            max_actions=12,
            max_tokens=8192,
            max_active_ms=600000,
            wall_deadline="2026-12-01T00:00:00Z",
            reserved_actions=0,
            used_actions=2,
            charged_tokens=67,
            active_ms=60004,
        )
        st.c.execute(
            "INSERT INTO tasks VALUES(?,1,1,?,?,?,?,?)",
            (tid, "needs_review", "reconcile", "process_end_unknown", encode(budget), profile),
        )
        st.c.execute("INSERT INTO contexts VALUES(?,?)", (profile, encode(dict(context_plan_digest=profile))))
        st.c.execute(
            "INSERT INTO context09_jobs VALUES(?,?,?,?,?,?,NULL,?)",
            (
                op,
                "d" * 64,
                encode(dict(task_id=tid, manifest=manifest)),
                "unknown",
                "process_end_unknown",
                lease,
                encode(result),
            ),
        )
        receipt = dict(task_id=tid, action_key=action)
        if kind == "context_task_helper":
            receipt["request"] = dict(
                kind="task_context", accepted_plan_digest=profile, manifest_digest=manifest["generation"]
            )
        st.c.execute("INSERT INTO context09_commands VALUES(?,?,?,?)", (op, kind, "c" * 64, encode(receipt)))
        hold = (
            digest(dict(context_helper=op, result=result))
            if kind == "context_task_helper"
            else digest(dict(operation_id=op, reason="process_end_unknown", result=result))
        )
        st.c.execute("INSERT INTO holds VALUES(?,?,?,0,NULL)", (new_id(), tid, hold))
        st.c.execute("INSERT INTO action_ledger VALUES(?,?,64,60000,'unknown',NULL,NULL)", (tid, action))
        st.c.execute("INSERT INTO action_ledger VALUES(?,?,3,4,'charged',3,4)", (tid, new_id()))
        host.c.execute("INSERT INTO authority VALUES(1,?)", (str(st.home),))
        host.c.execute(
            "INSERT INTO allocations VALUES(?,?,?,NULL,?,NULL,NULL,NULL,1,?,'reserved',NULL,?)",
            (
                lease,
                scope,
                "b" * 64,
                json.dumps(owner),
                json.dumps(dict(kind="xerj_lexical09", operation_id=op)),
                host.epoch,
            ),
        )
        if io is not None:
            host.c.execute("INSERT INTO file_io VALUES(?,?)", (io if isinstance(io, str) else json.dumps(io), state))
        policy = ContextPolicy.__new__(ContextPolicy)
        policy.store = st
        ctx = SimpleNamespace(
            store=st,
            host=host,
            policies=policy,
            retrieval=SimpleNamespace(
                unresolved=True, thread=None, lease=None, witness=None, child=None, cleanup_errors=[]
            ),
        )
        reconciliation = ContextReconciliation(ctx)
        with st.transaction() as c:
            binding = reconciliation._binding(c, op)
        return SimpleNamespace(
            st=st,
            host=host,
            op=op,
            tid=tid,
            r=reconciliation,
            binding=binding,
            lease=lease,
            owner=owner,
            result=result,
            budget=budget,
            ctx=ctx,
        )

    yield make
    for c in opened:
        c.close()


def snapshot(case):
    return tuple(tuple(db.iterdump()) for db in (case.host.c, case.st.c))


def refused_without_settlement(case, call):
    before = snapshot(case)
    with pytest.raises(PersonalError, match="process_uncertain"):
        call()
    assert snapshot(case) == before
    assert case.ctx.retrieval.unresolved


@pytest.mark.parametrize("kind", ["context_budget", "context_task_helper"])
@pytest.mark.parametrize("owner,io", PAIRS)
@pytest.mark.parametrize("state", STATES)
def test_nonended_io_prevents_task_and_host_settlement(make_case, owner, io, state, kind):
    f = make_case(owner, io, state, kind)
    refused_without_settlement(f, lambda: f.r.reconcile(f.op, command_id=new_id()))


@pytest.mark.parametrize("owner,io", PAIRS)
@pytest.mark.parametrize("state", STATES)
def test_trusted_hook_does_not_override_nonended_io(make_case, monkeypatch, owner, io, state):
    f = make_case(owner, io, state)
    monkeypatch.setattr(hc, "controller_identity", lambda: deepcopy(owner))
    producer = SimpleNamespace(host=f.host, store=f.st, job_op=f.op, context_io_end_proven=lambda: True)
    refused_without_settlement(f, lambda: f.host.record_context_io_end(f.lease, f.binding, producer))


@pytest.mark.parametrize(
    "io",
    [
        "null",
        "{bad",
        {},
        {"pid": True, "start": "x"},
        {**LEGACY, "start": None},
        {**TYPED, "os_session": {}},
        {**LEGACY, "boot": "b" * 64},
        {**TYPED, "os_session": {**TYPED["os_session"], "session_uuid": "155f8330-5b26-4bb8-a9c5-81bebfc7191c"}},
        {**LEGACY, "pid": 1},
        {**LEGACY, "pid": 2**31},
        {**LEGACY, "start": "different\u0000birth"},
        {**LEGACY, "start": "x" * 129},
    ],
)
@pytest.mark.parametrize("api", ["reconcile", "trusted_hook"])
def test_uncertain_io_is_not_excluded(make_case, monkeypatch, io, api):
    f = make_case(io=io)
    if api == "reconcile":
        call = lambda: f.r.reconcile(f.op, command_id=new_id())
    else:
        monkeypatch.setattr(hc, "controller_identity", lambda: deepcopy(f.owner))
        producer = SimpleNamespace(host=f.host, store=f.st, job_op=f.op, context_io_end_proven=lambda: True)
        call = lambda: f.host.record_context_io_end(f.lease, f.binding, producer)
    refused_without_settlement(f, call)


@pytest.mark.parametrize("io", [None, {**LEGACY, "pid": 30303}, {**TYPED, "start": "other birth"}])
def test_no_possibly_related_io_allows_exact_conservative_settlement(make_case, io):
    f = make_case(io=io)
    out = f.r.reconcile(f.op, command_id=new_id())
    assert not out["task_success"] and not out["replay_permitted"]
    assert f.st.c.execute("SELECT state FROM tasks").fetchone()[0] == "failed"
    assert f.st.c.execute("SELECT resolved FROM holds").fetchone()[0] == 1
    assert f.st.c.execute("SELECT count(*) FROM action_ledger").fetchone()[0] == 2
    assert decode(f.st.c.execute("SELECT budget FROM tasks").fetchone()[0])["charged_tokens"] == 67


@pytest.mark.parametrize("owner,io", PAIRS)
def test_positive_io_end_then_reconcile_once_preserves_history_and_cost(make_case, owner, io):
    f = make_case(owner, io)
    refused_without_settlement(f, lambda: f.r.reconcile(f.op, command_id=new_id()))
    # A supplied canonical END is a memory-fixture transition, not live FD proof.
    f.host.c.execute("UPDATE file_io SET state='ended'")
    key = new_id()
    out = f.r.reconcile(f.op, command_id=key)
    assert out["host_proof"]["fd_end"] == "proven"
    before = snapshot(f)
    assert f.r.reconcile(f.op, command_id=key) == out
    assert snapshot(f) == before
    assert decode(f.st.c.execute("SELECT result FROM context09_jobs").fetchone()[0])["historical_unknown"] == f.result
    assert f.host.c.execute("SELECT state FROM file_io").fetchone()[0] == "ended"


@pytest.mark.parametrize("kind", ["context_budget", "context_task_helper"])
def test_own_unknown_io_still_refuses_without_related_file_io(make_case, kind):
    f = make_case(kind=kind, io_known=False)
    refused_without_settlement(f, lambda: f.r.reconcile(f.op, command_id=new_id()))


@pytest.mark.parametrize(
    "current",
    [
        LEGACY,
        {**TYPED, "start": "different"},
        {**TYPED, "os_session": {}},
        {**TYPED, "os_session": {**TYPED["os_session"], "provider": "user"}},
        {**TYPED, "os_session": {**TYPED["os_session"], "session_uuid": "155f8330-5b26-4bb8-a9c5-81bebfc7191c"}},
    ],
)
def test_possible_relation_never_grants_positive_producer_authority(make_case, monkeypatch, current):
    f = make_case()
    monkeypatch.setattr(hc, "controller_identity", lambda: deepcopy(current))
    producer = SimpleNamespace(host=f.host, store=f.st, job_op=f.op, context_io_end_proven=lambda: True)
    refused_without_settlement(f, lambda: f.host.record_context_io_end(f.lease, f.binding, producer))
