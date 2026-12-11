"""SOFTWARE_ONLY: synthetic capacity/limits; owned SQLite and tiny processes.

No actual model, inventory, pressure probe, network transfer or strict OS claim.
"""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
import json
import time
import sys
import subprocess
import os
import pytest
from spl.personal import new_id, digest, PersonalError, ErrorCode
from spl.daemon.host_resources import HostAuthority, HostAccess, tool_demand
from .test_repair58 import quiet as quiet, initial, schedule, prepared, delivery, service as service
from .test_task08 import lifecycle
from .fixtures.admission11_adapter import FileAdapter, limits
from .fixtures.host_database import historical_host_schema


@pytest.fixture(autouse=True)
def capacity(monkeypatch):
    from .fixtures.capacity40 import synthetic_only

    synthetic_only(monkeypatch)


def demand(n=40 << 20, role="tool"):
    d = tool_demand()
    d.update(tool_bytes=n, loading_bytes=0, cpu_millicores=1, processes=1)
    if role == "residency":
        d.update(resource_class="model_residency", resident_bytes=n, tool_bytes=0)
    if role == "request":
        d.update(resource_class="request_scratch", scratch_bytes=n, tool_bytes=0)
    return d


def _parent_controller_binding(monkeypatch, tmp_path, owner, current):
    import sqlite3
    from types import SimpleNamespace
    from spl.daemon import admission11, host_resources

    monkeypatch.setattr(host_resources, "controller_identity", lambda: current)
    controller = json.dumps(owner)
    proof = dict(root=str(tmp_path), epoch=2, key="parent", scope="owner", task_id="task", controller=controller)
    with sqlite3.connect(":memory:") as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE allocations(key,state,epoch,scope,controller,consumer,process,prep,uncertainty)")
        conn.execute(
            "INSERT INTO allocations VALUES(?,?,?,?,?,?,?,?,?)",
            (
                "parent",
                "reserved",
                2,
                "owner",
                controller,
                json.dumps(dict(kind="task11", task_id="task")),
                None,
                None,
                None,
            ),
        )
        return admission11._parent(SimpleNamespace(root=tmp_path, epoch=2), conn, proof) is not None


def _typed_parent_controller():
    return dict(
        pid=71,
        start="exact birth",
        pgid=70,
        command="exact owned command",
        boot="a" * 64,
        os_session=dict(
            provider="darwin-kern.bootsessionuuid-v1",
            session_uuid="055f8330-5b26-4bb8-a9c5-81bebfc7191c",
            legacy_boot_sha256="a" * 64,
        ),
    )


def test_task_parent_accepts_only_valid_same_session_clock_drift(monkeypatch, tmp_path):
    owner = _typed_parent_controller()
    current = deepcopy(owner)
    current["boot"] = "b" * 64
    current["os_session"]["legacy_boot_sha256"] = current["boot"]
    assert _parent_controller_binding(monkeypatch, tmp_path, owner, current)


@pytest.mark.parametrize(
    "field,value", [("pid", 72), ("start", "another birth"), ("pgid", 72), ("command", "another command")]
)
def test_task_parent_clock_drift_never_relaxes_process_binding(monkeypatch, tmp_path, field, value):
    owner = _typed_parent_controller()
    current = deepcopy(owner)
    current["boot"] = "b" * 64
    current["os_session"]["legacy_boot_sha256"] = current["boot"]
    current[field] = value
    assert not _parent_controller_binding(monkeypatch, tmp_path, owner, current)


@pytest.mark.parametrize(
    "change",
    ["uuid", "provider", "missing", "invalid_owner", "invalid_current", "inconsistent_owner", "inconsistent_current"],
)
def test_task_parent_rejects_unrelated_or_malformed_typed_sessions(monkeypatch, tmp_path, change):
    owner = _typed_parent_controller()
    current = deepcopy(owner)
    if change == "uuid":
        current["os_session"]["session_uuid"] = "155f8330-5b26-4bb8-a9c5-81bebfc7191c"
    elif change == "provider":
        current["os_session"]["provider"] = "linux-proc-boot-id-v1"
    elif change == "missing":
        current.pop("os_session")
    elif change == "invalid_owner":
        owner["os_session"] = None
    elif change == "invalid_current":
        current["os_session"] = {}
    elif change == "inconsistent_owner":
        owner["os_session"]["legacy_boot_sha256"] = "b" * 64
    else:
        current["os_session"]["legacy_boot_sha256"] = "b" * 64
    assert not _parent_controller_binding(monkeypatch, tmp_path, owner, current)


def test_task_parent_legacy_binding_keeps_exact_boot_semantics(monkeypatch, tmp_path):
    owner = _typed_parent_controller()
    owner.pop("os_session")
    current = _typed_parent_controller()
    assert _parent_controller_binding(monkeypatch, tmp_path, owner, current)
    current["boot"] = "b" * 64
    current["os_session"]["legacy_boot_sha256"] = current["boot"]
    assert not _parent_controller_binding(monkeypatch, tmp_path, owner, current)
    current.pop("os_session")
    assert not _parent_controller_binding(monkeypatch, tmp_path, owner, current)
    current["boot"] = owner["boot"]
    assert _parent_controller_binding(monkeypatch, tmp_path, owner, current)


def policy(s, mem=100 << 20, models=()):
    p = FileAdapter(s.store.home / "fixture11").initial_policy(s.host.authority_id, s.store.installation_id)
    p["root"] = limits(mem + 20 * 1024**2, 100, 400000, 512 << 20, 10000)
    p["control_reserve"] = limits(20 << 20, 10, 100000, 64 << 20, 1000)
    p["workload"] = limits(mem, 90, 300000, 448 << 20, 9000)
    for key in models:
        ceiling = {
            k: dict(mode="inherit")
            for k in ("memory_bytes", "swap_bytes", "cpu_quota_us", "pids", "storage_bytes", "inodes")
        }
        ceiling["memory_bytes"] = dict(mode="cap", value=80 << 20)
        p["models"].append(
            dict(
                model_key=key,
                scope_id=new_id(),
                cache_domain="model_private_inode_first_charge",
                membership=[dict(profile_id=key, profile_revision=1, technical_digest="a" * 64)],
                membership_digest=digest(
                    dict(key=key, members=[dict(profile_id=key, profile_revision=1, technical_digest="a" * 64)])
                ),
                limits=ceiling,
            )
        )
    from spl.daemon.resource_contract import validate_policy

    validate_policy(p, authority=s.host.authority_id, installation=s.store.installation_id)
    with s.host.transaction() as c:
        row = c.execute("SELECT body FROM resource_state WHERE id=1").fetchone()
        b = json.loads(row[0])
        b["effective"] = p
        c.execute("UPDATE resource_state SET body=? WHERE id=1", (json.dumps(b),))
    return p


def set_state(s, **kw):
    with s.host.transaction() as c:
        b = json.loads(c.execute("SELECT body FROM resource_state WHERE id=1").fetchone()[0])
        b.update(kw)
        c.execute("UPDATE resource_state SET body=? WHERE id=1", (json.dumps(b),))


def go(s):
    lifecycle(s, "start")


def group(key):
    return dict(model=dict(profile_id=key, profile_revision=1, technical_digest="a" * 64))


def test_two_atomic_children_below_caps_cannot_exceed_parent(quiet):
    s = quiet
    go(s)
    keys = [new_id(), new_id()]
    policy(s, 100 << 20, keys)

    def one(i):
        return s.host.request("children", str(i), demand(60 << 20), scheduling=group(keys[i]))

    with ThreadPoolExecutor(2) as p:
        rows = list(p.map(one, range(2)))
    assert sorted(r["state"] for r in rows) == ["queued", "reserved"]
    wait = next(r for r in rows if r["state"] == "queued")
    assert wait["reason"].startswith("group_parent_")
    assert s.host.resources()["usage"]["committed_memory_bytes"] == 60 << 20
    assert s.host.resources()["admission11"]["profile"]["expanded_concurrency"] == "disabled"


@pytest.mark.parametrize("role", ["residency", "request", "task"])
def test_serial_role_is_host_atomic_and_busy_not_evicted(quiet, role):
    s = quiet
    go(s)

    def one(i):
        return s.host.request(
            "serial",
            str(i),
            demand(1 << 20, role),
            consumer=dict(kind={"residency": "model07", "request": "inference07", "task": "task11"}[role]),
        )

    with ThreadPoolExecutor(2) as p:
        a, b = list(p.map(one, range(2)))
    assert sorted([a["state"], b["state"]]) == ["queued", "reserved"]
    waiting = next(r for r in [a, b] if r["state"] == "queued")
    active = next(r for r in [a, b] if r["state"] == "reserved")
    assert waiting["reason"] == "serial_" + role + "_busy"
    s.host.cancel_wait(waiting["key"])
    assert s.host.lookup(active["key"])["state"] == "reserved"
    assert s.host.resources()["usage"]["reserved_memory_bytes"] == 1 << 20


def test_same_model_residency_once_scratch_each_request(quiet):
    s = quiet
    go(s)
    k = new_id()
    policy(s, 150 << 20, [k])
    a = s.host.request("mem", "load", demand(60 << 20, "residency"), consumer=dict(kind="model07"), scheduling=group(k))
    b = s.host.request("mem", "r1", demand(16 << 20, "request"), consumer=dict(kind="inference07"), scheduling=group(k))
    c = s.host.request("mem", "r2", demand(16 << 20, "request"), consumer=dict(kind="inference07"), scheduling=group(k))
    assert a["state"] == b["state"] == "reserved" and c["state"] == "queued"
    assert s.host.resources()["usage"]["reserved_memory_bytes"] == 76 << 20
    s.host.cancel_wait("r1")
    assert (
        s.host.request(
            "mem", "r2", demand(16 << 20, "request"), consumer=dict(kind="inference07"), scheduling=group(k)
        )["state"]
        == "reserved"
    )
    assert s.host.lookup("load")["state"] == "reserved"


def test_configuration_required_not_infinite_wait_or_head_block(quiet):
    s = quiet
    go(s)
    policy(s)
    a = s.host.request("queue", "impossible", demand(101 << 20))
    assert a["state"] == "expired" and a["reason"].startswith("configuration_required:")
    assert s.host.request("queue", "impossible", demand(101 << 20), renew=True)["state"] == "expired"
    assert s.host.request("queue", "possible", demand(1 << 20))["state"] == "reserved"


def test_deadline_renew_cancel_and_scope_quota(quiet):
    s = quiet
    go(s)
    s.host.request("owner", "occupier", demand(1 << 30))  # queued waits take no physical reservation
    a = s.host.request("queue", "deadline", demand(), wait_seconds=1)
    time.sleep(1.06)
    b = s.host.request("queue", "deadline", demand(), wait_seconds=1, renew=True)
    assert b["state"] == "expired" and b["wait_deadline"] == a["wait_deadline"]
    for n in range(16):
        s.host.request("quota", str(n), demand())
    with pytest.raises(PersonalError) as e:
        s.host.request("quota", "overflow", demand())
    assert e.value.code == ErrorCode.QUEUE_FULL
    s.host.cancel_wait("0")
    assert s.host.lookup("0")["state"] == "cancelled"
    assert s.host.resources()["usage"]["reserved_memory_bytes"] == 1 << 30


def test_bounded_bypass_priority_aging(quiet):
    s = quiet
    go(s)
    policy(s, 100 << 20)
    s.host.request("fair", "occupier", demand(60 << 20))
    head = s.host.request("fair", "large", demand(80 << 20), scheduling=dict(priority=0))
    # Age to highest effective priority without resetting the accepted deadline.
    with s.host.transaction() as c:
        m = json.loads(c.execute("SELECT admission11 FROM allocations WHERE key='large'").fetchone()[0])
        m["created_at"] -= 11
        c.execute("UPDATE allocations SET admission11=? WHERE key='large'", (json.dumps(m),))
    for n in range(2):
        r = s.host.request("fair", "small" + str(n), demand(1 << 20), scheduling=dict(priority=2))
        assert r["state"] == "reserved"
        s.host.cancel_wait(r["key"])
    r = s.host.request("fair", "third", demand(1 << 20), scheduling=dict(priority=2))
    assert r["reason"] == "fairness_head_wait"
    s.host.cancel_wait("occupier")
    assert s.host.request("fair", "large", demand(80 << 20), scheduling=dict(priority=0))["state"] == "reserved"
    s.host.cancel_wait("large")
    s.host.cancel_wait("third")
    assert s.host.resources()["usage"]["reserved_memory_bytes"] == 0


@pytest.mark.parametrize("why", ["stale", "unknown", "over"])
def test_telemetry_and_real_cap_not_disguised(quiet, why):
    s = quiet
    go(s)
    old = s.host.sample

    def sample(p):
        v = old(p)
        if why == "stale":
            v["sampled_at"] -= 6
        if why == "unknown":
            v["readings"]["available_memory"]["value"] = None
        return v

    s.host.sample = sample
    r = s.host.request("data", why, demand((2 << 30) if why == "over" else 1 << 20))
    assert r["state"] != "reserved"
    assert (
        r["reason"]
        == (
            {
                "stale": "telemetry_stale",
                "unknown": "telemetry_unknown",
                "over": "configuration_required:configured_memory",
            }[why]
        )
    )
    assert r["admission_refusal"]["reason"] == r["reason"]


def test_current_tightened_start_and_pending_policy_cancel(quiet):
    s = quiet
    go(s)
    policy(s, 100 << 20)
    s.host.request("current", "pinned", demand(60 << 20))
    policy(s, 50 << 20)
    with pytest.raises(PersonalError) as e:
        with s.host.start_fence("pinned"):
            pytest.fail("GO forbidden")
    assert e.value.admission_refusal["reason"].startswith("configuration_required:")
    set_state(s, pending="fixture-pending-operation")
    with pytest.raises(PersonalError) as e:
        s.host.request("current", "new", demand())
    assert e.value.resource_refusal["reason"] == "policy_drain_pending"
    set_state(s, pending=None)
    s.host.cancel_wait("pinned")
    assert s.host.request("current", "after-cancel", demand())["state"] == "reserved"


def test_two_homes_one_rendezvous_shared_parent_no_second_ledger(quiet, tmp_path):
    s = quiet
    go(s)
    before = s.host.resources()["policy"]
    other = HostAuthority.open(tmp_path / "other-home")
    assert other is s.host
    other.close()  # releasing one handle must not close the common writer
    peer = HostAccess(s.host.root, s.host.authority_id, s.host.epoch, sample=s.host.sample)
    assert peer.binding() == s.host.binding()
    s.host.request("peer", "one", demand(600 << 20))
    assert peer.request("other", "two", demand(600 << 20))["state"] == "queued"
    assert peer.resources()["policy"] == before


def test_migration_keeps_rows_receipts_policy_and_history(quiet):
    s = quiet
    go(s)
    s.host.request("legacy", "x", demand())
    with s.host.transaction() as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == 14
        old = [tuple(r) for r in c.execute("SELECT key,digest,demand,consumer,wait_deadline FROM allocations")]
        assert c.execute("SELECT count(*) FROM operations").fetchone()[0] >= 1
    # Read-only attached handle, exactly the existing epoch/ledger.
    peer = HostAccess(s.host.root, s.host.authority_id, s.host.epoch, sample=s.host.sample)
    assert peer.lookup("x")["demand"] == s.host.lookup("x")["demand"]
    with peer.transaction() as c:
        assert [tuple(r) for r in c.execute("SELECT key,digest,demand,consumer,wait_deadline FROM allocations")] == old


@pytest.mark.parametrize("gate", ["pause", "stop", "pending"])
def test_scheduler_pins_sleep_lost_receipt_current_fence(quiet, gate):
    s = quiet
    b = schedule(s)
    key = prepared(s, b, "manual")
    go(s)
    if gate in ("pause", "stop"):
        lifecycle(s, gate)
    else:
        set_state(s, pending="controlled-drain")
    before = s.store.schedule(b["id"])
    s.scheduler.deliver(key)
    first = delivery(s, key)
    s.scheduler.deliver(key)
    assert delivery(s, key) == first and s.store.schedule(b["id"]) == before
    # A delayed wake may deliver only this occurrence, never backfill a new ID.
    with s.store.transaction() as c:
        assert c.execute("SELECT count(*) FROM schedule10_outbox WHERE id=?", (key,)).fetchone()[0] == 1
    if s.tasks():
        task = s.tasks()[0]
        snap = deepcopy(task["accepted_snapshot"]) if "accepted_snapshot" in task else deepcopy(task["context"])
        with pytest.raises(PersonalError):
            s.host.request("tool", "late-tool", demand())
        assert s.tasks()[0]["context"] == task["context"]


def test_owned_authority_reopens_v11_without_rewriting_history(quiet):
    s = quiet
    go(s)
    a = s.host.request("reopen", "x", demand())
    root = s.host.root
    home = s.store.home
    epoch = s.host.epoch
    s.close()
    reopened = HostAuthority.open(home)
    try:
        b = reopened.lookup("x")
        assert b["digest"] == a["digest"] and b["demand"] == a["demand"] and reopened.epoch == epoch + 1
        assert b["admission11"] == a["admission11"]
    finally:
        reopened.close()


def test_tool_keeps_task_slot_after_controller_return(quiet):
    s = quiet
    go(s)
    task1, task2 = new_id(), new_id()
    a = s.host.request("tools", "active-tool", demand(), consumer=dict(task_id=task1))
    b = s.host.request("tasks", "second", demand(0), consumer=dict(kind="task11", task_id=task2))
    assert b["state"] == "queued" and b["reason"] == "serial_task_busy"
    s.host.cancel_wait("active-tool")
    assert (
        s.host.request("tasks", "second", demand(0), consumer=dict(kind="task11", task_id=task2))["state"] == "reserved"
    )
    s.host.cancel_wait("second")
    assert s.host.resources()["usage"]["reserved_memory_bytes"] == 0


def test_deadline_crossed_during_accounting_never_admits(quiet, monkeypatch):
    s = quiet
    go(s)
    old = s.host._availability
    now = time.time()

    def crossing(*a, **kw):
        r = old(*a, **kw)
        monkeypatch.setattr(time, "time", lambda: now + 31)
        return r

    monkeypatch.setattr(s.host, "_availability", crossing)
    r = s.host.request("deadline", "crossed", demand(), wait_seconds=1)
    assert r["state"] == "expired" and r["reason"] == "resource_wait_expired"
    assert s.host.lookup("crossed")["no_start_proven"] == 1


@pytest.mark.parametrize("close_first", [False, True])
def test_two_production_services_share_authority_and_close_isolation(quiet, tmp_path, close_first):
    from spl.personal.local_service import LocalService
    from spl.personal.launcher import identity

    s = quiet
    go(s)
    other = tmp_path / "other-home"
    other.mkdir()
    peer = LocalService(other, identity(other), reserve_bytes=0, task_executor=False)
    try:
        assert peer.host is s.host and peer.host.root == s.host.root
        assert not peer.boundary.bound and s.boundary.bound
        p = policy(s, 100 << 20)
        assert s.host.request("one", "a", demand(60 << 20))["state"] == "reserved"
        assert peer.host.request("two", "b", demand(60 << 20))["state"] == "queued"
        if close_first:
            s.close()
            assert peer.host.lookup("a")["state"] == "reserved"
        else:
            peer.close()
            assert s.host.lookup("a")["state"] == "reserved"
    finally:
        if not peer.store._closed:
            peer.close()


def test_safe_task_wait_resumes_after_pending_drain_without_effect_retry(quiet, monkeypatch):
    s = quiet
    b, d = initial(s)
    entry = s.scheduler.inbox(b)
    tid = entry["task_id"]
    go(s)
    set_state(s, pending="owned-drain")
    try:
        s.engine._step(tid)
    except PersonalError as e:
        s.engine._failure(tid, e.resource_refusal["reason"])
    assert s.store.task(tid)["state"] == "waiting_resources"
    set_state(s, pending=None)
    hit = []
    monkeypatch.setattr(s.engine, "_step11", lambda t: hit.append(t))
    s.engine._step(tid)
    assert hit == [tid]
    assert not s.registry.store.list_runs() and not s.inference.operations()
    with s.host.transaction() as c:
        assert not c.execute(
            "SELECT 1 FROM allocations WHERE json_extract(consumer,'$.kind')='task11' AND state='reserved'"
        ).fetchone()


def test_current_file_io_workload_fence_uses_same_parent(quiet):
    s = quiet
    go(s)
    policy(s, 8 << 20)
    from spl.daemon import host_file_io

    # I/O carries positively read controller RSS plus bounded incremental bytes;
    # it cannot bypass the workload cap just because it is not a child process.
    with pytest.raises(PersonalError) as e:
        host_file_io.begin(s.host, s.models.guard, "io11", 1 << 20)
    assert e.value.admission_refusal["reason"].startswith("group_")
    assert s.host.resources()["usage"]["reserved_memory_bytes"] == 0


def test_recovery_releases_logical_turn_keeps_independent_tool(quiet):
    s = quiet
    b, d = initial(s)
    tid = s.scheduler.inbox(b)["task_id"]
    go(s)
    s.host.request(s.engine.bridge.resource_scope, "orphan-turn", demand(0), consumer=dict(kind="task11", task_id=tid))
    s.host.request(s.engine.bridge.resource_scope, "independent-tool", demand(), consumer=dict(task_id=tid))
    from spl.personal.task_executor import TaskExecutor

    old = s.engine
    s.engine = TaskExecutor(s)
    assert s.host.lookup("orphan-turn")["state"] == "cancelled"
    assert s.host.lookup("independent-tool")["state"] == "reserved"
    assert (
        s.host.request("other", "next-turn", demand(0), consumer=dict(kind="task11", task_id=new_id()))["reason"]
        == "serial_task_busy"
    )


def test_same_home_controller_cannot_retire_live_turn(quiet):
    from spl.personal.task_executor import TaskExecutor
    from spl.personal.local_service import LocalService

    s = quiet
    s.engine = TaskExecutor(s)
    go(s)
    s.host.request(
        s.engine.bridge.resource_scope, "live-turn", demand(0), consumer=dict(kind="task11", task_id=new_id())
    )
    with pytest.raises(PersonalError):
        TaskExecutor(s)
    assert s.host.lookup("live-turn")["state"] == "reserved"
    ids = (s.store.installation_id, s.store.project_id, s.store.owner_id)
    with pytest.raises(PersonalError):
        LocalService(s.store.home, ids, reserve_bytes=0)
    assert s.host.lookup("live-turn")["state"] == "reserved"


def test_actual_v10_shape_migrates_without_rewriting_legacy_allocations(quiet):
    import sqlite3

    s = quiet
    go(s)
    s.host.request("v10", "legacy", demand())
    root = s.host.root
    home = s.store.home
    s.close()
    with sqlite3.connect(root / "host.sqlite3") as c:
        before = c.execute(
            "SELECT key,scope,digest,demand,consumer,wait_deadline,policy_revision FROM allocations"
        ).fetchall()
        receipts = c.execute("SELECT * FROM admission_refusals").fetchall()
        operations = c.execute("SELECT * FROM operations").fetchall()
        # Build the prior supported physical schema only in this disposable DB.
        historical_host_schema(c, 10)
    h = HostAuthority.open(home)
    try:
        with h.transaction() as c:
            assert c.execute("PRAGMA user_version").fetchone()[0] == 14
            assert [
                tuple(r)
                for r in c.execute(
                    "SELECT key,scope,digest,demand,consumer,wait_deadline,policy_revision FROM allocations"
                )
            ] == before
            assert [tuple(r) for r in c.execute("SELECT * FROM admission_refusals")] == receipts
            assert [tuple(r) for r in c.execute("SELECT * FROM operations")] == operations
        assert h.lookup("legacy")["admission11"] is None
    finally:
        h.close()


def test_shared_raw_task_id_different_home_does_not_exempt_serial_slot(quiet):
    s = quiet
    go(s)
    task = new_id()
    s.host.request("homeA", "toolA", demand(), consumer=dict(task_id=task))
    r = s.host.request("homeB", "taskB", demand(0), consumer=dict(kind="task11", task_id=task))
    assert r["state"] == "queued" and r["reason"] == "serial_task_busy"


def test_resource_class_cannot_omit_or_override_runtime_serial_role(quiet):
    s = quiet
    go(s)
    assert s.host.request("sdk", "model1", demand(1 << 20, "residency"))["state"] == "reserved"
    assert s.host.request("sdk", "model2", demand(1 << 20, "residency"))["reason"] == "serial_residency_busy"
    with pytest.raises(PersonalError):
        s.host.request("sdk", "wrong-role", demand(1 << 20, "request"), scheduling=dict(role="tool"))


@pytest.mark.parametrize("legacy", [True, False])
def test_saved_runtime_demand_is_serial_even_without_consumer_or_with_old_role(quiet, legacy):
    s = quiet
    go(s)
    s.host.request("saved", "old-runtime", demand(1 << 20, "residency"))
    with s.host.transaction() as c:
        row = c.execute("SELECT * FROM allocations WHERE key='old-runtime'").fetchone()
        old = dict(row)
        raw = json.loads(row["admission11"])
        raw["role"] = "tool"
        c.execute(
            "UPDATE allocations SET consumer='null',admission11=? WHERE key='old-runtime'",
            (None if legacy else json.dumps(raw),),
        )
    before = s.host.lookup("old-runtime")
    r = s.host.request("new", "new-runtime", demand(1 << 20, "residency"))
    assert r["state"] == "queued" and r["reason"] == "serial_residency_busy"
    after = s.host.lookup("old-runtime")
    assert before == after


def test_real_scheduler_preserves_synthetic_model_pin_budget_and_occurrence_under_tight_caps(quiet, monkeypatch):
    from datetime import UTC, datetime, timedelta

    s = quiet
    b, d = initial(s)
    p = deepcopy(s.engine._preview(b["draft_id"], 1))
    mid = new_id()
    model = dict(
        id=mid,
        revision=1,
        artifact_sha256="a" * 64,
        source_revision="SYNTHETIC11",
        quantization="SYNTHETIC",
        tokenizer_digest="b" * 64,
        template_digest="c" * 64,
        projector_digest=None,
        runtime_digest="d" * 64,
        context_tokens=512,
        serving_settings_digest="e" * 64,
        files="absent",
        process="unavailable",
        evidence="estimated_unqualified",
    )
    prompt = "Synthetic declaration for immutable pin; NEVER executed"
    s.store.put_metadata("model", model)
    s.store.put_metadata(
        "policy",
        dict(
            id=new_id(),
            revision=1,
            template=prompt,
            digest=digest(prompt),
            state="approved",
            active_for_new_tasks=False,
            model_refs=[mid],
        ),
    )
    ctx = {k: v for k, v in p["context"].items() if k not in ("resource_profile", "policy_ref", "context_plan_digest")}
    ctx.update(
        route="bounded_agent",
        model_pin=dict(
            id=mid, revision=1, artifact_sha256="a" * 64, runtime_digest="d" * 64, prompt_digest=digest(prompt)
        ),
    )
    p.update(context=ctx, context09=None)
    p["snapshot"]["context"] = ctx
    p["snapshot"]["summary_digest"] = digest({k: v for k, v in p["snapshot"].items() if k != "summary_digest"})
    request = dict(
        operation_id=new_id(),
        id=new_id(),
        expected_revision=0,
        draft_id=b["draft_id"],
        draft_revision=1,
        calendar=dict(kind="once", timezone="UTC", local_date="2026-11-13", local_time="08:00"),
        paused=False,
        expires_at=(datetime.now(UTC) + timedelta(days=2)).isoformat().replace("+00:00", "Z"),
    )
    # Only the inert declaration is synthetic; production save/prepare/deliver,
    # real SQLite grants/snapshots/receipts and Host current fence run unchanged.
    with monkeypatch.context() as m:
        m.setattr(s.engine, "_preview", lambda *args: deepcopy(p))
        s.scheduler.save(request)
    key = prepared(s, request, "automatic")
    go(s)
    s.scheduler.deliver(key)
    task = s.tasks()[0]
    before = deepcopy(s.store.task(task["id"]))
    out = delivery(s, key)
    policy(s, 50 << 20)
    lease = s.host.request(
        "pinned-model",
        "cap-after-accept",
        demand(60 << 20, "residency"),
        consumer=dict(kind="model07"),
        scheduling=group(mid),
    )
    assert lease["state"] == "expired" and lease["reason"].startswith("configuration_required:")
    s.scheduler.deliver(key)
    assert delivery(s, key) == out
    assert s.store.task(task["id"]) == before and before["context"]["model_pin"] == ctx["model_pin"]
    assert not s.inference.operations() and not s.registry.store.list_runs()
    with s.store.transaction() as c:
        assert c.execute("SELECT count(*) FROM occurrences WHERE schedule_id=?", (request["id"],)).fetchone()[0] == 1
