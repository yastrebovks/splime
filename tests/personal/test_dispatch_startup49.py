from pathlib import Path
import json
import os
import sys
import time
import pytest
from tests.personal.test_task08 import service, lifecycle, launch, wait, native_service

pytestmark = pytest.mark.usefixtures("native_service")


@pytest.mark.parametrize("shadow", ["normal", "different", "missing"])
def test_full_chain_identity(service, shadow):
    s = service
    p = s.store.home / "installation.json"
    if shadow == "different":
        from spl.personal.validation import new_id

        p.write_text(json.dumps({k: new_id() for k in ("installation_id", "project_id", "owner_id")}))
        p.chmod(0o600)
    elif shadow == "missing":
        p.unlink()
    before = p.read_bytes() if p.exists() else None
    tid, body, _ = launch(s)
    lifecycle(s, "start")
    v = wait(s, tid, {"succeeded"})
    res = s.task_result(tid)
    assert res["value"] == {"count": 3, "sum": 12}
    d = s.store.dispatch(tid)
    core = s.engine.bridge.admission.required(d["attempt_id"], d["digest"])
    assert core["start_permitted"] == 1 and core["outcome"]["status"] == "succeeded"
    assert Path(s.registry.store.get_run(d["run_id"])["run_dir"], "personal-core-done.json").is_file()
    assert (p.read_bytes() if p.exists() else None) == before
    assert s.engine.intent(body)["task"]["id"] == tid and len(s.registry.store.list_runs()) == 1
    before_budget = s.store.task(tid)["budget"]
    for _ in range(3):
        s.engine.bridge.reconcile(tid)
    assert s.store.task(tid)["budget"] == before_budget


def test_transient_child_identity_is_proven_within_startup_deadline(service, monkeypatch):
    s = service
    inject(s, monkeypatch, "child_identity_delayed")
    tid, _, _ = launch(s)
    lifecycle(s, "start")
    wait(s, tid, {"succeeded"})
    assert s.task_result(tid)["value"] == {"count": 3, "sum": 12}
    d = s.store.dispatch(tid)
    core = s.engine.bridge.admission.required(d["attempt_id"], d["digest"])
    assert core["start_permitted"] == 1 and core["child_identity"] is not None
    assert core["outcome"]["status"] == "succeeded"
    assert len(s.registry.store.list_runs()) == 1
    assert s.store.task(tid)["budget"]["used_actions"] == 1


def test_transient_child_binding_keeps_one_effect_and_charge(service, monkeypatch):
    s = service
    inject(s, monkeypatch, "child_bind_transient")
    tid, _, _ = launch(s)
    lifecycle(s, "start")
    wait(s, tid, {"succeeded"})
    assert s.task_result(tid)["value"] == {"count": 3, "sum": 12}
    d = s.store.dispatch(tid)
    core = s.engine.bridge.admission.required(d["attempt_id"], d["digest"])
    assert core["start_permitted"] == 1 and core["outcome"]["status"] == "succeeded"
    assert (s.store.home / "injected-child-bind").is_file()
    assert len(s.registry.store.list_runs()) == 1 and s.store.task(tid)["budget"]["used_actions"] == 1


def test_permanent_child_binding_refusal_releases_only_after_owned_end(service, monkeypatch):
    s = service
    inject(s, monkeypatch, "child_bind_permanent")
    tid, _, _ = launch(s)
    lifecycle(s, "start")
    wait(s, tid, {"failed"})
    d = s.store.dispatch(tid)
    core = s.engine.bridge.admission.required(d["attempt_id"], d["digest"])
    assert core["start_permitted"] == 0 and core["child_identity"] is None
    assert core["outcome"]["status"] == "failed" and core["outcome"]["active_ms"] == 0
    child = s.engine.bridge.children.get(d["attempt_id"])
    if child is not None:
        child.wait(timeout=5)
    s.host.reconcile()
    lease = s.host.linked(d["attempt_id"])
    assert lease["state"] == "released" and lease["uncertainty"] is None
    assert not s.store.task(tid)["effect_hold_refs"]
    assert s.store.task(tid)["budget"]["used_actions"] == 1
    rd = Path(s.registry.store.get_run(d["run_id"])["run_dir"])
    if (rd / "personal-core-done.json").exists():
        done = json.loads((rd / "personal-core-done.json").read_text())
        assert done["started"] is False and done["active_ms"] == 0
    assert not (rd / "personal-start.json").exists()


@pytest.mark.parametrize(
    "case", ["wrong_identity", "wrong_digest", "before_claim", "after_claim", "child_identity_failure"]
)
def test_startup_refusal_delivered(service, monkeypatch, case):
    s = service
    inject(s, monkeypatch, case)
    tid, _, _ = launch(s)
    lifecycle(s, "start")
    v = wait(s, tid, {"failed"})
    assert v["task"]["state"] == "failed" and not v["task"]["effect_hold_refs"]
    d = s.store.dispatch(tid)
    core = s.engine.bridge.admission.required(d["attempt_id"], d["digest"])
    assert core["start_permitted"] == 0 and core["child_identity"] is None and core["outcome"]["status"] == "failed"
    rd = Path(s.registry.store.get_run(d["run_id"])["run_dir"])
    diagnostics = list(rd.glob("personal-startup-*.json"))
    assert len(diagnostics) == 1
    diag = json.loads(diagnostics[0].read_text())
    assert diag["phase"] and diag["primary"]["code"]
    if case != "child_identity_failure":
        assert not (rd / "personal-core-done.json").exists()
    budget = s.store.task(tid)["budget"]
    events = s.store.events(tid) if hasattr(s.store, "events") else None
    for _ in range(3):
        s.engine.bridge.reconcile(tid)
    assert s.store.task(tid)["budget"] == budget and len(s.registry.store.list_runs()) == 1
    assert s.store.task(tid)["budget"]["used_actions"] == 1


def inject(s, monkeypatch, case):
    import subprocess

    orig = subprocess.Popen

    def spawn(command, *a, **kw):
        if isinstance(command, list) and "spl.personal.dispatch_worker" in command and "supervise" in command:
            if case.startswith("wrong_"):
                b = json.loads(kw["env"].get("SPL_PERSONAL_DISPATCH_BINDING", "{}"))
                if case == "wrong_identity":
                    from spl.personal.validation import new_id

                    foreign_owner = new_id()
                    b["scope"] = {
                        "installation_id": new_id(),
                        "project_id": new_id(),
                        "owner_id": foreign_owner,
                        "caller_id": foreign_owner,
                    }
                else:
                    b["dispatch_digest"] = "0" * 64
                kw["env"]["SPL_PERSONAL_DISPATCH_BINDING"] = json.dumps(b)
            else:
                point = (
                    "supervisor_before_claim"
                    if case == "before_claim"
                    else "unused_test_point"
                    if case.startswith(("child_identity_", "child_bind_"))
                    else "supervisor_claimed"
                )
                error = "RESOURCE_WAIT" if case == "resource_wait" else "PIN_MISSING"
                # Test-only module overlay retains the exact supported -m argv; no production fault env.
                import spl.personal.dispatch_worker as w

                overlay = s.store.home.parent / ("overlay-" + case)
                pkg = overlay / "spl"
                personal = pkg / "personal"
                personal.mkdir(parents=True)
                root = Path(w.__file__).parents[1]
                for item in root.iterdir():
                    if item.name == "personal":
                        continue
                    (pkg / item.name).symlink_to(item)
                for item in (root / "personal").iterdir():
                    if item.name == "dispatch_worker.py":
                        continue
                    (personal / item.name).symlink_to(item)
                raw = Path(w.__file__).read_text()
                if case == "before_claim":
                    raw = raw.replace(
                        'registry = LocalRegistry(home / "core")',
                        "registry = (_ for _ in ()).throw(PersonalError(ErrorCode.PIN_MISSING))",
                    )
                raw = raw.replace(
                    "        observe_only=args.observe_only,",
                    "        observe_only=args.observe_only,\n        fault=lambda p: (_ for _ in ()).throw(PersonalError(ErrorCode."
                    + error
                    + ")) if p=="
                    + repr(point)
                    + " else None,",
                )
                if case == "child_identity_failure":
                    raw = raw.replace(
                        'if __name__ == "__main__":',
                        '_original_identity = identity\nidentity = lambda pid, nonce: (_ for _ in ()).throw(PersonalError(ErrorCode.PROCESS_UNCERTAIN)) if pid != os.getpid() else _original_identity(pid, nonce)\n\nif __name__ == "__main__":',
                    )
                if case == "child_identity_delayed":
                    raw = raw.replace(
                        'if __name__ == "__main__":',
                        """_original_identity = identity
_first_child_observation = None
def identity(pid, nonce):
    global _first_child_observation
    if pid != os.getpid():
        if _first_child_observation is None:
            _first_child_observation = time.monotonic()
        if time.monotonic() - _first_child_observation < 1.2:
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
    return _original_identity(pid, nonce)

if __name__ == "__main__":""",
                    )
                if case.startswith("child_bind_"):
                    raw = raw.replace(
                        'if __name__ == "__main__":',
                        """from contextlib import contextmanager
_original_fence = HostAccess.start_fence
@contextmanager
def _binding_fault(self, key, **kwargs):
    with _original_fence(self, key, **kwargs) as bind:
        first = True
        def observe(witness):
            nonlocal first
            if first or """
                        + repr(case == "child_bind_permanent")
                        + """:
                first = False
                Path("""
                        + repr(str(s.store.home / "injected-child-bind"))
                        + """).write_text('injected')
                raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
            return bind(witness)
        yield observe if kwargs.get('child_bootstrap') else bind
HostAccess.start_fence = _binding_fault

if __name__ == "__main__":""",
                    )
                (personal / "dispatch_worker.py").write_text(raw)
                kw["env"]["PYTHONPATH"] = str(overlay)
        return orig(command, *a, **kw)

    monkeypatch.setattr(subprocess, "Popen", spawn)


@pytest.fixture
def refused(service, monkeypatch):
    s = service
    s.engine.stop.set()
    s.engine.thread.join(3)
    assert not s.engine.thread.is_alive()
    inject(s, monkeypatch, "before_claim")
    tid, _, _ = launch(s)
    lifecycle(s, "start")
    s.engine._step(tid)
    d = s.store.dispatch(tid)
    b = s.engine.bridge
    child = b.children[d["attempt_id"]]
    assert child.wait(timeout=8) == 1
    s.host.reconcile()
    return s, tid, d, child


@pytest.mark.parametrize(
    "case",
    [
        "positive",
        "owned_wait_before_loop_reap",
        "cancel",
        "missing_wait",
        "lost_wait_ack",
        "unknown_end",
        "stale_wait",
        "mismatched_pid",
        "lost_core_ack",
        "GO_control",
        "deferred75",
        "bad_diagnostic",
    ],
)
def test_receipt_fences_and_replay(refused, monkeypatch, case):
    s, tid, d, child = refused
    b = s.engine.bridge
    key = d["attempt_id"]
    lease = s.host.linked(key)
    if case in ("missing_wait", "stale_wait", "mismatched_pid", "deferred75"):
        b.children.pop(key)
    if case == "cancel":
        s.store.request_cancel(tid, expected_revision=s.store.task(tid)["revision"])
    if case in ("stale_wait", "mismatched_pid", "deferred75"):
        with s.host.transaction() as c:
            events = [
                json.loads(r[0])
                for r in c.execute(
                    "SELECT body FROM preparation_events WHERE allocation=? ORDER BY ordinal", (lease["key"],)
                )
            ]
            owner = dict(events[0]["owner"])
            if case == "stale_wait":
                owner["nonce"] = "stale"
            body = {
                "kind": "wait",
                "owner": owner,
                "authority_id": s.host.authority_id,
                "epoch": s.host.epoch,
                "details": {
                    "pid": child.pid + 1 if case == "mismatched_pid" else child.pid,
                    "returncode": 75 if case == "deferred75" else 1,
                    "proof": "owned_supervisor_wait_only",
                },
            }
            c.execute("INSERT INTO preparation_events VALUES(?,?,?)", (lease["key"], len(events) + 1, json.dumps(body)))
    elif case not in ("missing_wait", "owned_wait_before_loop_reap"):
        if case == "lost_wait_ack":
            original = s.host.record_preparation_wait

            def lost(*args):
                original(*args)
                raise OSError("synthetic ACK loss")

            monkeypatch.setattr(s.host, "record_preparation_wait", lost)
            assert not b.reap_preparation(key, child)
            monkeypatch.setattr(s.host, "record_preparation_wait", original)
        b.reap_preparation(key, child)
    if case == "unknown_end":
        import spl.daemon.host_resources as h

        monkeypatch.setattr(h, "ended", lambda _: False)
    if case == "GO_control":
        # Isolated test corruption/control: positive GO must veto the startup algorithm.
        with b.admission.storage._lock, b.admission.storage._conn:
            b.admission.storage._conn.execute(
                "UPDATE personal_dispatch_inbox SET start_permitted=1 WHERE key=?", (key,)
            )
    if case == "bad_diagnostic":
        from spl.personal.errors import PersonalError

        rd = Path(s.registry.store.get_run(d["run_id"])["run_dir"])
        p = next(rd.glob("personal-startup-*.json"))
        diag = json.loads(p.read_text())
        diag["pid"] += 1
        p.write_text(json.dumps(diag))
        with pytest.raises(PersonalError):
            b.reconcile(tid)
        assert b.admission.required(key, d["digest"])["outcome"] is None
        return
    if case == "lost_core_ack":

        def lost(point):
            if point == "startup_refusal_after_core_commit":
                raise OSError("synthetic ACK lost")

        b.fault = lost
        with pytest.raises(OSError):
            b.reconcile(tid)
        assert b.admission.required(key, d["digest"])["outcome"]["status"] == "failed"
        assert s.store.task(tid)["state"] == "queued"
        b.fault = lambda _: None
    before = s.store.task(tid)["budget"]
    b.reconcile(tid)
    if case in ("positive", "owned_wait_before_loop_reap", "cancel", "lost_wait_ack", "lost_core_ack"):
        assert s.store.task(tid)["state"] == ("cancelled" if case == "cancel" else "failed")
        assert not s.store.task(tid)["effect_hold_refs"]
        assert b.admission.required(key, d["digest"])["outcome"]["active_ms"] == 0
        budget = s.store.task(tid)["budget"]
        assert budget["used_actions"] == 1
        for _ in range(3):
            b.reconcile(tid)
        assert s.store.task(tid)["budget"] == budget
        from spl.personal.local_service import LocalService

        ids = (s.store.installation_id, s.store.project_id, s.store.owner_id)
        home = s.store.home
        s.close()
        again = LocalService(home, ids, reserve_bytes=0, task_executor=False)
        try:
            assert again.store.task(tid)["budget"] == budget and again.store.dispatch(tid)["run_id"] == d["run_id"]
        finally:
            again.close()
    elif case == "GO_control":
        assert b.admission.required(key, d["digest"])["outcome"] is None
    else:
        assert b.admission.required(key, d["digest"])["outcome"] is None
        assert s.store.task(tid)["state"] == "needs_review" and s.store.task(tid)["effect_hold_refs"]
        assert s.store.task(tid)["budget"]["active_ms"] == before["active_ms"]


def test_legitimate_deferred75_and_observe_only(service, monkeypatch):
    s = service
    s.engine.stop.set()
    s.engine.thread.join(3)
    import subprocess

    original = subprocess.Popen
    inject(s, monkeypatch, "resource_wait")
    tid, _, _ = launch(s)
    lifecycle(s, "start")
    s.engine._step(tid)
    b = s.engine.bridge
    d = s.store.dispatch(tid)
    ch = b.children[d["attempt_id"]]
    assert ch.wait(timeout=8) == 75
    b.reap_preparation(d["attempt_id"], ch)
    s.host.reconcile()
    b.reconcile(tid)
    assert (
        s.store.task(tid)["state"] == "queued" and b.admission.required(d["attempt_id"], d["digest"])["outcome"] is None
    )
    assert s.host.linked(d["attempt_id"])["prep"] is None

    def no_payload(command, *args, **kw):
        if "spl.personal.dispatch_worker" in command:
            raise AssertionError("observe-only cannot recompute")
        return original(command, *args, **kw)

    monkeypatch.setattr(subprocess, "Popen", no_payload)
    b._spawn(d, recover_only=True)
    monkeypatch.setattr(subprocess, "Popen", original)
    b._spawn(d)
    until = time.monotonic() + 10
    while time.monotonic() < until:
        s.host.reconcile()
        b.reconcile(tid)
        if s.store.task(tid)["state"] == "succeeded":
            break
        for key, child in list(b.children.items()):
            if child.poll() is not None:
                b.reap_preparation(key, child)
        time.sleep(0.04)
    assert s.store.task(tid)["state"] == "succeeded" and s.task_result(tid)["value"]["sum"] == 12
    assert len(s.registry.store.list_runs()) == 1 and s.store.task(tid)["budget"]["used_actions"] == 1
