"""08 actual SQLite/Core processes; all payloads synthetic, no genuine model claim."""

from pathlib import Path
import base64
import hashlib
import json
import time
import pytest
from spl.personal import new_id
from spl.personal.local_service import LocalService
from spl.personal.launcher import identity
from spl.personal.task_tools import work, tool_authorization, validate_artifact
from spl.personal.errors import PersonalError


# These integration tests exercise real owned child processes. Select the
# supported admission profile explicitly; a fresh installation stays disabled.
pytestmark = pytest.mark.usefixtures("native_service")


@pytest.fixture(autouse=True)
def runtime_globals_restored():
    from spl.daemon import host_resources, host_telemetry
    from spl.personal import inference, model_assessment

    def providers():
        return (
            host_resources.HostAuthority.__init__.__kwdefaults__,
            host_telemetry.inventory,
            host_telemetry.command,
            model_assessment.hardware_v2,
            inference.hardware_v2,
        )

    before = providers()
    defaults = dict(before[0])
    yield
    for name, original, current in zip(
        ("HostAuthority defaults", "inventory", "command", "assessment hardware", "inference hardware"),
        before,
        providers(),
    ):
        assert current is original, name + " escaped its monkeypatch scope"
    assert host_resources.HostAuthority.__init__.__kwdefaults__ == defaults


@pytest.fixture
def monkeypatch(runtime_globals_restored):
    # Close services and undo every patch before checking the original providers.
    with pytest.MonkeyPatch.context() as scoped:
        yield scoped


@pytest.fixture
def native_service(request):
    # Do not construct a second service for tests owning a separate runtime fixture.
    if "service" not in request.fixturenames:
        return None
    s = request.getfixturevalue("service")
    if not s.native_selected():
        s.select_execution_profile(
            dict(
                schema_version=1,
                operation_id=new_id(),
                expected_revision=s.host.execution_profile()["revision"],
                mode="native_admission_monitoring",
                decision_ref="Synthetic owned-process integration test",
            )
        )
    return s


@pytest.fixture
def service(tmp_path, monkeypatch):
    from .fixtures.capacity40 import synthetic_only

    synthetic_only(monkeypatch)
    monkeypatch.setenv("SPL_PERSONAL_HOST_ROOT", str(tmp_path / "host"))
    import subprocess

    original = subprocess.Popen

    def capture(command, *args, **kwargs):
        if isinstance(command, list) and "spl.personal.dispatch_worker" in command and "supervise" in command:
            with (tmp_path / "owned-supervisor.stderr").open("ab") as log:
                kwargs["stderr"] = log
                return original(command, *args, **kwargs)
        return original(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", capture)
    home = tmp_path / "home"
    home.mkdir()
    s = LocalService(home, identity(home), reserve_bytes=0)
    yield s
    s.close()


@pytest.fixture
def inference_service(tmp_path, monkeypatch):
    from .fixtures.task08_runtime import service as controlled_service

    monkeypatch.setenv("SPL_PERSONAL_HOST_ROOT", str(tmp_path / "host"))
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    s = controlled_service(home, identity(home), monkeypatch=monkeypatch)
    yield s
    s.close()


def lifecycle(s, action):
    v = s.host.lifecycle()
    return s.host.mutate(
        "lifecycle",
        {"schema_version": 1, "operation_id": new_id(), "expected_revision": v["revision"], "action": action},
    )


def launch(s, text="[2,4,6]", route="deterministic", refs=None):
    saved = s.engine.save(
        {"id": None, "expected_revision": 0, "text": text, "route": route, "input_refs": refs or [], "lineage": None}
    )
    key = new_id()
    body = {
        "request_key": key,
        "request_digest": saved["request_digest"],
        "draft_id": saved["draft"]["id"],
        "draft_revision": saved["draft"]["revision"],
        "core_version_id": saved["summary"]["context"]["object_version_ids"][0],
        "summary_digest": saved["summary"]["summary_digest"],
    }
    s.engine.intent(body)
    out = s.admit(key, saved["request_digest"])
    assert out["outcome"]["status"] == "accepted"
    return out["task"]["id"], body, saved


def wait(s, task_id, states):
    until = time.monotonic() + 18
    while time.monotonic() < until:
        v = s.task_view(task_id)
        if v["task"]["state"] in states:
            return v
        if v["task"]["state"] in {"failed", "needs_review", "cancelled", "expired"}:
            pytest.fail(str(v) + " scan_error=" + str(s.engine.scan_error))
        time.sleep(0.04)
    pytest.fail("Task timeout " + str(s.task_view(task_id)) + " scan_error=" + str(s.engine.scan_error))


def test_deterministic_actual_Core_file_and_restart(service):
    s = service
    task_id, b, saved = launch(s)
    assert not s.inference.operations()
    lifecycle(s, "start")
    v = wait(s, task_id, {"succeeded"})
    result = s.task_result(task_id)
    assert result["value"] == {"count": 3, "sum": 12}
    assert result["validation"] == "independent_decimal_count_sum_and_actual_file_sha256"
    assert s.store.read_artifact(result["artifact"]["id"]) == b'{"count":3,"sum":12}'
    assert len(s.registry.store.list_runs()) == 1 and v["execution"]["run_id"]
    assert not s.inference.operations()
    old = s.store.task(task_id)
    draft = s.engine.lineage(task_id)
    assert draft["draft"]["lineage"] == task_id and s.store.task(task_id) == old
    assert s.engine.intent(b)["task"]["id"] == task_id and len(s.registry.store.list_runs()) == 1
    home = s.store.home
    ids = (s.store.installation_id, s.store.project_id, s.store.owner_id)
    s.close()
    again = LocalService(home, ids, reserve_bytes=0)
    try:
        assert again.task_result(task_id) == result and len(again.registry.store.list_runs()) == 1
    finally:
        again.close()


def test_question_revision_and_cumulative_budget(service):
    s = service
    task_id, _, _ = launch(s, "Please sum my numbers")
    lifecycle(s, "start")
    v = wait(s, task_id, {"awaiting_input"})
    q = v["execution"]["question"]
    before = v["task"]["budget"]
    assert not s.inference.operations() and not s.registry.store.list_runs()
    b = {
        "expected_revision": v["task"]["revision"],
        "question_id": q["id"],
        "question_revision": q["revision"],
        "operation_key": new_id(),
        "text": "[2,4,6]",
    }
    s.engine.answer(task_id, b)
    s.engine.answer(task_id, b)
    v = wait(s, task_id, {"succeeded"})
    assert s.task_result(task_id)["value"] == {"count": 3, "sum": 12}
    with s.store.transaction() as c:
        assert c.execute("SELECT count(*) FROM messages WHERE task_id=?", (task_id,)).fetchone()[0] == 1
    assert (
        v["task"]["budget"]["used_actions"] >= before["used_actions"]
        and v["task"]["budget"]["wall_deadline"] == before["wall_deadline"]
    )
    with pytest.raises(PersonalError):
        s.engine.answer(task_id, {**b, "operation_key": new_id(), "text": "[10]"})


def test_exact_grant_denies_wrong_tool_target_args_before_effect(service):
    s = service
    ref = s.engine.upload({"name": "synthetic.json", "content_base64": base64.b64encode(b"[2,4,6]").decode()})[
        "artifact"
    ]
    task_id, _, _ = launch(s, refs=[ref])
    p = s.engine.profile
    valid = {"tool": p["tool_digest"], "input": ref["id"], "operation": "sum", "target": "task:" + task_id}
    for bad in (
        {**valid, "tool": "0" * 64},
        {**valid, "target": "/tmp/foreign"},
        {**valid, "target": "task:" + new_id()},
        {**valid, "input": new_id()},
        {**valid, "shell": "echo nope"},
        "raw action",
    ):
        with pytest.raises(PersonalError):
            s.engine.validate_action(task_id, bad, [2, 4, 6])
    with s.store.transaction() as c:
        c.execute(
            "UPDATE task08_work SET arguments=? WHERE task_id=?",
            (json.dumps({"operation": "sum", "numbers": [9]}), task_id),
        )
    with pytest.raises(PersonalError):
        with s.store.transaction() as c:
            tool_authorization(s.store, c, s.store._task_row(c, task_id), p and s.engine.profile_digest)
    assert not s.registry.store.list_runs()


def reserve_inference(engine, task_id, body):
    w = work(engine.store, task_id)
    assert w["plan"]["context"] == engine.store.task(task_id)["context"]
    assert w["plan"]["context"]["model_pin"]["id"] == w["plan"]["entry"]["technical"]["identity"]["id"]
    assert w["plan"]["entry"]["technical"]["settings"]["context_tokens"] == 512
    return engine._reserve(task_id, "inference", body)


def run_inference(engine, task_id, work_item, values):
    assert work_item["plan"] == work(engine.store, task_id)["plan"]
    return engine._infer(task_id, work_item, values)


def test_controlled_router_preserves_current_policy_guards(inference_service):
    s = inference_service
    policies = s.context.policies
    rules = policies.active()
    selected, decision = s.context.router.select(rules, "Synthetic request", {})
    assert decision["selected"]["eligible"] and decision["selected"]["runtime_qualified"]
    assert selected["id"] == rules["context09"]["model_selection"]["reference"]["id"]
    policies.retire(dict(operation_id=new_id(), reference=dict(id=rules["id"], revision=rules["revision"])))
    from spl.personal.model_catalog import ModelError

    with pytest.raises(ModelError, match="^no_eligible_installed_profile$"):
        s.context.router.select(rules, "Synthetic request", {})
    assert not s.inference.operations() and not s.registry.store.list_runs()


def test_inference_rejects_changed_accepted_context_before_reservation(inference_service):
    from copy import deepcopy
    from spl.personal import ErrorCode

    s = inference_service
    tid, _, _ = launch(s, "Synthetic bounded answer", route="answer")
    saved = work(s.store, tid)
    changed = deepcopy(saved)
    changed["plan"]["context"]["revision"] += 1
    before = s.store.task(tid)["budget"]
    with pytest.raises(PersonalError) as refused:
        s.engine._infer(tid, changed, None)
    assert refused.value.code == ErrorCode.SUMMARY_CHANGED
    assert work(s.store, tid) == saved and s.store.task(tid)["budget"] == before
    assert not s.engine._actions(tid) and not s.inference.operations()


def test_phase_and_total_budget_reservation_never_reset(inference_service):
    s = inference_service
    task_id, _, _ = launch(s, route="file")
    a = reserve_inference(s.engine, task_id, {"load_op": new_id(), "request_op": new_id(), "values": None})
    s.engine._settle(a, {"state": "failed", "reason": "synthetic usage lost"})
    s.engine._settle(a, {"state": "failed", "reason": "synthetic usage lost"})
    before = s.store.task(task_id)["budget"]
    assert before["charged_tokens"] == 512 and before["active_ms"] == 120000
    reserve_inference(s.engine, task_id, {"load_op": new_id(), "request_op": new_id(), "values": None})
    with pytest.raises(PersonalError):
        reserve_inference(s.engine, task_id, {})
    with pytest.raises(PersonalError):
        s.store.reserve_action(task_id, new_id(), tokens=8192, active_ms=0)
    after = s.store.task(task_id)["budget"]
    assert after["charged_tokens"] == 1024 and after["active_ms"] == 240000


def test_pause_ack_fences_new_task_and_independent_bad_result(service):
    s = service
    lifecycle(s, "start")
    lifecycle(s, "pause")
    task_id, _, _ = launch(s)
    time.sleep(0.25)
    assert not s.registry.store.list_runs()
    assert s.store.task(task_id)["state"] == "queued"
    lifecycle(s, "resume")
    wait(s, task_id, {"succeeded"})
    result = s.task_result(task_id)
    assert result["value"]["sum"] == 12
    with pytest.raises(PersonalError):
        validate_artifact(s.store, task_id, {"count": 3, "sum": 13}, result["artifact"])


def test_unknown_input_and_cancel_no_effect(service):
    s = service
    task_id, _, _ = launch(s, "unknown input")
    lifecycle(s, "start")
    v = wait(s, task_id, {"awaiting_input"})
    assert not s.registry.store.list_runs()
    v = s.engine.cancel(task_id, v["task"]["revision"])
    assert v["task"]["state"] == "cancelled" and not v["task"]["effect_hold_refs"]


# Contract outcomes below are synthetic; Core subprocesses and SQLite are real.
def test_interrupted_usage_recovery_consumes_completed_once(inference_service, monkeypatch):
    s = inference_service
    task_id, _, _ = launch(s, route="file")
    e = s.engine
    a = reserve_inference(e, task_id, {"load_op": new_id(), "request_op": new_id(), "values": None})
    result = {
        "state": "completed",
        "result": {
            "physical_end": "owned_tree_ended",
            "validation": "closed-json-v1",
            "value": {"answer": "synthetic recovered"},
        },
    }
    # Use deterministic data action: completed action is never dispatched anew.
    values = [2, 4, 6]
    result["result"]["value"] = {
        "tool": e.profile["tool_digest"],
        "input": "task-clarification",
        "operation": "sum",
        "target": "task:" + task_id,
    }
    # Immutable body is already None values; separate fixture invocation for recovery.
    monkeypatch.setattr(s.inference, "operation", lambda op: result)
    monkeypatch.setattr(
        e, "_consume", lambda tid, r, v: e._change(tid, "queued", "tool", "synthetic_completed_consumed")
    )
    e._recover()
    e._recover()
    t = s.store.task(task_id)
    assert t["budget"]["charged_tokens"] == 512 and t["budget"]["active_ms"] == 120000
    assert e._actions(task_id)[0]["state"] == "completed" and not s.inference.operations()
    assert not s.registry.store.list_runs()


def test_unknown_usage_hold_then_explicit_positive_reconciliation(inference_service, monkeypatch):
    s = inference_service
    task_id, _, _ = launch(s, route="file")
    e = s.engine
    a = reserve_inference(e, task_id, {"load_op": new_id(), "request_op": new_id(), "values": None})
    monkeypatch.setattr(s.inference, "operation", lambda op: {"state": "unknown", "reason": "synthetic_end_unknown"})
    e._recover()
    assert s.store.task(task_id)["state"] == "needs_review"
    e.reconcile(task_id, allow_recovery=True)
    assert s.store.task(task_id)["effect_hold_refs"]
    monkeypatch.setattr(
        s.inference, "operation", lambda op: {"state": "paused", "reason": "recovered_owned_tree_ended"}
    )
    e.reconcile(task_id, allow_recovery=True)
    t = s.store.task(task_id)
    assert t["state"] == "failed" and not t["effect_hold_refs"]
    assert t["budget"]["charged_tokens"] == 512 and not s.registry.store.list_runs()


def test_bounded_schema_repair_and_no_third_inference(inference_service, monkeypatch):
    s = inference_service
    task_id, _, _ = launch(s, "Synthetic bounded answer", route="answer")
    e = s.engine
    w = work(s.store, task_id)
    calls = []
    monkeypatch.setattr(s.inference, "_check", lambda _, *, files=True: None)
    monkeypatch.setattr(s.inference, "_tuple", lambda _: ("fixture",))
    monkeypatch.setattr(s.models.catalog, "resolve", lambda *args: {})
    monkeypatch.setattr(s.inference, "load", lambda op, *args: calls.append(("load", op)))
    monkeypatch.setattr(s.inference, "infer", lambda op, *args, **kwargs: calls.append(("infer", op)))

    def outcome(tid, op, wanted, end):
        return (
            {"state": "ready", "generation": 1}
            if wanted == {"ready"}
            else {"state": "failed", "reason": "structured_output_invalid"}
        )

    monkeypatch.setattr(e, "_wait", outcome)
    run_inference(e, task_id, w, None)
    from spl.personal.model_catalog import ModelError

    with pytest.raises(ModelError):
        run_inference(e, task_id, w, None)
    with pytest.raises(PersonalError):
        run_inference(e, task_id, w, None)
    assert len([x for x in calls if x[0] == "infer"]) == 2 and len(e._actions(task_id)) == 2
    assert s.store.task(task_id)["budget"]["charged_tokens"] == 1024


def test_multiple_clarifications_have_durable_limit(service):
    s = service
    task_id, _, _ = launch(s, "unknown")
    lifecycle(s, "start")
    for n in range(2):
        v = wait(s, task_id, {"awaiting_input"})
        q = v["execution"]["question"]
        s.engine.answer(
            task_id,
            {
                "expected_revision": v["task"]["revision"],
                "question_id": q["id"],
                "question_revision": q["revision"],
                "operation_key": new_id(),
                "text": "still unknown",
            },
        )
    v = wait(s, task_id, {"failed"})
    assert v["task"]["reason"] == "budget_exhausted"
    assert len(s.engine._actions(task_id)) == 2 and not s.registry.store.list_runs() and not s.inference.operations()


def test_missing_model_draft_and_explicit_resource_resume(service):
    s = service
    draft = s.engine.save(
        {
            "id": None,
            "expected_revision": 0,
            "text": "keep my unsaved request",
            "route": "answer",
            "input_refs": [],
            "lineage": None,
        }
    )
    assert draft["launch"]["blocked_reason"]
    assert s.store.draft(draft["draft"]["id"])["payload"]["text"] == "keep my unsaved request"
    task_id, _, _ = launch(s)
    s.engine._failure(task_id, "resource_wait")
    t = s.store.task(task_id)
    before = t["budget"]
    assert t["state"] == "waiting_resources" and not s.registry.store.list_runs()
    lifecycle(s, "start")
    s.engine.resume(task_id, t["revision"])
    v = wait(s, task_id, {"succeeded"})
    assert v["task"]["budget"]["wall_deadline"] == before["wall_deadline"]


def test_controlled_process_answer_file_and_restart(tmp_path, monkeypatch):
    from .fixtures.task08_runtime import service as fixture_service
    from spl.personal.launcher import identity

    monkeypatch.setenv("SPL_PERSONAL_HOST_ROOT", str(tmp_path / "fixture-host"))
    home = tmp_path / "home"
    home.mkdir()
    ids = identity(home)
    s = fixture_service(home, ids, monkeypatch=monkeypatch)
    results = []
    try:
        for batch in range(2):
            if batch:
                s = fixture_service(home, ids, monkeypatch=monkeypatch)
            for tid, res in results:
                assert s.task_result(tid) == res
            lifecycle(s, "start")
            for route in ("answer", "file"):
                refs = []
                if route == "file":
                    refs = [
                        s.engine.upload(
                            {"name": "synthetic.json", "content_base64": base64.b64encode(b"[2,4,6]").decode()}
                        )["artifact"]
                    ]
                tid, _, _ = launch(s, "SYNTHETIC controlled process request", route, refs)
                v = wait(s, tid, {"succeeded"})
                res = s.task_result(tid)
                results.append((tid, res))
                assert v["execution"]["run_id"]
                assert res["value"] == (
                    {"count": 3, "sum": 12} if route == "file" else {"answer": "SYNTHETIC controlled process answer 4"}
                )
                assert not s.inference.resident and all(a["state"] == "completed" for a in s.engine._actions(tid))
            lifecycle(s, "stop")
            s.close()
    finally:
        s.close()


def test_controlled_answer_after_restart_uses_stable_parent_session_and_positive_end(tmp_path, monkeypatch):
    from .fixtures.task08_runtime import service as fixture_service
    from spl.daemon import host_resources

    monkeypatch.setenv("SPL_PERSONAL_HOST_ROOT", str(tmp_path / "fixture-host"))
    home = tmp_path / "home"
    home.mkdir()
    ids = identity(home)
    s = fixture_service(home, ids, monkeypatch=monkeypatch)
    try:
        lifecycle(s, "start")
        first, _, _ = launch(s, "SYNTHETIC controlled process request", "answer")
        wait(s, first, {"succeeded"})
        saved = s.task_result(first)
        lifecycle(s, "stop")
        s.close()
        s = fixture_service(home, ids, monkeypatch=monkeypatch)
        original = host_resources.controller_identity
        samples = []

        def drifting_legacy_clock():
            value = original()
            boot = ("a" if len(samples) % 2 else "b") * 64
            samples.append(boot)
            return {**value, "boot": boot, "os_session": {**value["os_session"], "legacy_boot_sha256": boot}}

        monkeypatch.setattr(host_resources, "controller_identity", drifting_legacy_clock)
        lifecycle(s, "start")
        second, _, _ = launch(s, "SYNTHETIC controlled process request", "answer")
        view = wait(s, second, {"succeeded"})
        assert second != first and s.task_result(first) == saved
        assert s.task_result(second)["value"] == {"answer": "SYNTHETIC controlled process answer 4"}
        assert (
            view["execution"]["run_id"]
            and len(s.registry.store.list_runs()) == 2
            and set(samples) == {"a" * 64, "b" * 64}
        )
        assert s.inference.resident is None and all(a["state"] == "completed" for a in s.engine._actions(second))
        assert all(op["state"] == "completed" for op in s.inference.operations())
        with s.host.transaction() as c:
            rows = c.execute(
                "SELECT state,process FROM allocations WHERE json_extract(consumer,'$.kind') IN ('model07','inference07')"
            ).fetchall()
            assert rows and all(row["state"] == "released" and row["process"] for row in rows)
            assert c.execute("SELECT count(*) FROM admission_refusals").fetchone()[0] == 0
        lifecycle(s, "stop")
    finally:
        s.close()


def test_request_parent_refusal_releases_only_after_owned_process_end(inference_service, monkeypatch):
    from spl.daemon import admission11

    s = inference_service
    original = admission11.dependency_valid
    refused = []

    def refuse_bound_request(host, conn, meta):
        if meta.get("role") == "request" and meta.get("dependency11"):
            # The owner capability is checked once at admission and again at start.
            # Refuse the latter only, after an actual child was attached to this request.
            if conn.execute(
                "SELECT 1 FROM allocations WHERE json_extract(consumer,'$.kind')='inference07' AND process IS NOT NULL AND state='reserved'"
            ).fetchone():
                refused.append(True)
                return False
        return original(host, conn, meta)

    monkeypatch.setattr(admission11, "dependency_valid", refuse_bound_request)
    lifecycle(s, "start")
    tid, _, _ = launch(s, "SYNTHETIC controlled process request", "answer")
    until = time.monotonic() + 18
    while time.monotonic() < until:
        ops = [op for op in s.inference.operations() if op["kind"] == "inference"]
        if ops and ops[-1]["state"] in {"unavailable", "unknown", "failed", "cancelled"}:
            break
        time.sleep(0.04)
    assert refused and len(ops) == 1 and ops[0]["state"] == "unavailable", ops
    result = s.inference.operation(ops[0]["operation_id"])["result"]
    assert result["admission_refusal"]["reason"] == "dependency_owner_unavailable"
    assert result["step_diagnostic"]["request_count"] == 0 and "transport_end" not in result
    assert s.inference.resident is None and not s.registry.store.list_runs()
    with s.host.transaction() as c:
        rows = c.execute(
            "SELECT state,process FROM allocations WHERE json_extract(consumer,'$.kind') IN ('model07','inference07')"
        ).fetchall()
        assert rows and all(row["state"] == "released" and row["process"] for row in rows)


def test_process_unknown_is_hold_not_failure(service):
    s = service
    tid, _, _ = launch(s)
    s.engine._failure(tid, "process_uncertain")
    t = s.store.task(tid)
    assert t["state"] == "needs_review" and t["effect_hold_refs"]


def test_supervisor_observes_same_owned_child_before_binding(service, monkeypatch):
    from spl.personal import dispatch as module

    s = service
    tid, _, _ = launch(s)
    s.engine.stop.set()
    s.engine.thread.join(2)
    lifecycle(s, "start")
    original = module.process_identity
    calls = []

    def delayed(pid, nonce):
        calls.append(pid)
        if len(calls) == 1:
            from spl.personal.errors import ErrorCode

            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        return original(pid, nonce)

    monkeypatch.setattr(module, "process_identity", delayed)
    s.engine._step(tid)
    assert len(set(calls)) == 1 and len(calls) >= 2
    until = time.monotonic() + 12
    while time.monotonic() < until:
        s.engine._step(tid)
        if s.store.task(tid)["state"] == "succeeded":
            break
        time.sleep(0.03)
    assert s.store.task(tid)["state"] == "succeeded" and len(s.registry.store.list_runs()) == 1


@pytest.mark.parametrize("point", ["dispatch_after_B_before_C", "dispatch_after_C"])
def test_crash_commit_recovery_keeps_one_Core_effect_and_charge(service, point):
    s = service
    s.engine.stop.set()
    s.engine.thread.join(2)
    tid, _, _ = launch(s)
    lifecycle(s, "start")
    home = s.store.home
    ids = (s.store.installation_id, s.store.project_id, s.store.owner_id)

    def crash(where):
        if where == point:
            raise RuntimeError("synthetic controller crash")

    s.engine.bridge.fault = crash
    with pytest.raises(RuntimeError):
        s.engine._step(tid)
    assert len(s.registry.store.list_runs()) == 1
    s.close()
    again = LocalService(home, ids, reserve_bytes=0)
    try:
        v = wait(again, tid, {"succeeded"})
        assert len(again.registry.store.list_runs()) == 1
        assert v["task"]["budget"]["used_actions"] == 1 and v["task"]["budget"]["reserved_actions"] == 0
    finally:
        again.close()


def test_actual_controlled_inference_crash_before_usage_not_free(tmp_path, monkeypatch):
    from .fixtures.task08_runtime import service as fixture_service

    monkeypatch.setenv("SPL_PERSONAL_HOST_ROOT", str(tmp_path / "fixture-host"))
    home = tmp_path / "home"
    home.mkdir()
    ids = identity(home)
    s = fixture_service(home, ids, monkeypatch=monkeypatch)
    s.engine.stop.set()
    s.engine.thread.join(2)
    tid, _, _ = launch(s, "SYNTHETIC answer", "answer")
    lifecycle(s, "start")
    # Synchronous owned controller step: all local process work genuinely completed,
    # then the controller dies before its Task usage/result commit.
    s.engine.stop.clear()

    def crash(point):
        if point == "task08_after_inference_before_usage":
            raise RuntimeError("synthetic crash before usage")

    s.engine.fault = crash
    try:
        with pytest.raises(RuntimeError):
            s.engine._step(tid)
        operations = len([r for r in s.inference.operations() if r["kind"] == "inference"])
        assert operations == 1
        s.close()
        s = fixture_service(home, ids, monkeypatch=monkeypatch)
        v = wait(s, tid, {"succeeded"})
        assert len([r for r in s.inference.operations() if r["kind"] == "inference"]) == 1
        assert v["task"]["budget"]["charged_tokens"] == 512 and len(s.registry.store.list_runs()) == 1
    finally:
        s.close()


def test_cancel_after_phase_reserve_before_model_dispatch_never_starts(inference_service, monkeypatch):
    s = inference_service
    tid, _, _ = launch(s, "Synthetic bounded answer", route="answer")
    e = s.engine
    e.stop.set()
    e.thread.join(2)
    w = work(s.store, tid)
    calls = []
    monkeypatch.setattr(s.inference, "_check", lambda _, *, files=True: None)
    monkeypatch.setattr(s.inference, "_tuple", lambda _: ("fixture",))
    monkeypatch.setattr(s.models.catalog, "resolve", lambda *a: {})
    monkeypatch.setattr(s.inference, "load", lambda *a: calls.append("load"))
    monkeypatch.setattr(s.inference, "infer", lambda *a: calls.append("inference"))
    monkeypatch.setattr(
        e,
        "_wait",
        lambda tid, op, wanted, end: (
            {"state": "ready", "generation": 1}
            if wanted == {"ready"}
            else {"state": "failed", "reason": "synthetic_failure"}
        ),
    )

    def cancel_after_reserve(point):
        if point == "task08_reserved_before_dispatch":
            e.cancel(tid, s.store.task(tid)["revision"])

    e.fault = cancel_after_reserve
    try:
        run_inference(e, tid, w, None)
    except Exception:
        pass
    assert calls == [], "model dispatch occurred after terminal cancel ACK"
    assert s.store.task(tid)["state"] == "cancelled" and s.store.task(tid)["budget"]["charged_tokens"] == 512


def test_cancel_unknown_preserves_pending_identity_then_reconciles_positive_end(inference_service, monkeypatch):
    s = inference_service
    tid, _, _ = launch(s, route="file")
    e = s.engine
    a = reserve_inference(e, tid, {"load_op": new_id(), "request_op": new_id(), "values": None})
    e._settle(a, {"state": "unknown", "reason": "synthetic_unknown_completion"})
    monkeypatch.setattr(s.inference, "operation", lambda _: {"state": "unknown", "reason": "synthetic_unknown"})
    e._recover()
    v = e.cancel(tid, s.store.task(tid)["revision"])
    assert v["task"]["effect_hold_refs"]
    assert e._actions(tid)[0]["state"] != "completed"
    monkeypatch.setattr(s.inference, "operation", lambda _: {"state": "paused", "reason": "recovered_owned_tree_ended"})
    v = e.reconcile(tid, allow_recovery=True)
    assert v["task"]["state"] == "cancelled" and not v["task"]["effect_hold_refs"]
    assert v["task"]["budget"]["charged_tokens"] == 512 and not s.registry.store.list_runs()


@pytest.mark.parametrize(
    "outcome",
    [
        "completed",
        "unknown_then_completed",
        "unknown_then_paused",
        "completed_reason_overwritten",
        "completed_no_cancel",
    ],
)
def test_durable_cancel_survives_interrupted_controller_recovery(inference_service, monkeypatch, outcome):
    """Real SQLite, synthetic registered inference outcome; no model/Core effect."""
    s = inference_service
    e = s.engine
    e.stop.set()
    e.thread.join(2)
    tid, _, _ = launch(s, route="file")
    a = reserve_inference(e, tid, {"load_op": new_id(), "request_op": new_id(), "values": [2, 4, 6]})
    e._change(tid, "running", "inference", "synthetic_registered_request")
    cancelled = outcome != "completed_no_cancel"
    if cancelled:
        s.store.request_cancel(tid, expected_revision=s.store.task(tid)["revision"])
    if outcome == "completed_reason_overwritten":
        e._change(tid, "running", "recovery", "synthetic_reason_changed")
    done = {
        "state": "completed",
        "result": {
            "physical_end": "owned_tree_ended",
            "validation": "closed-json-v1",
            "value": {
                "tool": e.profile["tool_digest"],
                "input": "task-clarification",
                "operation": "sum",
                "target": "task:" + tid,
            },
        },
    }
    unknown = outcome.startswith("unknown")
    monkeypatch.setattr(
        s.inference, "operation", lambda _: {"state": "unknown", "reason": "synthetic_end_unknown"} if unknown else done
    )

    def no_effect(*args, **kwargs):
        raise AssertionError("new consumer after durable cancellation")

    monkeypatch.setattr(s.inference, "load", no_effect)
    monkeypatch.setattr(s.inference, "infer", no_effect)
    monkeypatch.setattr(e.bridge, "execute", no_effect)
    e._recover()
    if unknown:
        for _ in range(2):
            t = s.store.task(tid)
            assert t["state"] == "needs_review" and t["effect_hold_refs"]
            e.cancel(tid, t["revision"])
            e._recover()
            e.reconcile(tid, allow_recovery=True)
        assert e._actions(tid)[0]["state"] != "completed"
        resolved = (
            {"state": "paused", "reason": "recovered_owned_tree_ended"} if outcome == "unknown_then_paused" else done
        )
        monkeypatch.setattr(s.inference, "operation", lambda _: resolved)
        monkeypatch.setattr(s.inference, "reconcile", lambda: None)
        e.reconcile(tid, allow_recovery=True)
    t = s.store.task(tid)
    before = t["budget"]
    revision = t["revision"]
    args = work(s.store, tid)["arguments"]
    assert t["state"] == ("cancelled" if cancelled else "queued") and not t["effect_hold_refs"]
    assert args == (None if cancelled else {"operation": "sum", "numbers": [2, 4, 6]})
    for _ in range(2):
        e._recover()
        e.reconcile(tid, allow_recovery=True)
        if cancelled:
            e.cancel(tid, s.store.task(tid)["revision"])
            e._step(tid)
    t = s.store.task(tid)
    assert t["revision"] == revision and t["budget"] == before and work(s.store, tid)["arguments"] == args
    assert t["budget"]["charged_tokens"] == 512 and t["budget"]["active_ms"] == 120000
    assert not s.registry.store.list_runs() and not s.inference.operations()


def test_cancel_committed_during_consume_validation_fences_tool_transition(inference_service, monkeypatch):
    s = inference_service
    e = s.engine
    e.stop.set()
    e.thread.join(2)
    tid, _, _ = launch(s, route="file")
    a = reserve_inference(e, tid, {"load_op": new_id(), "request_op": new_id(), "values": [2, 4, 6]})
    e._change(tid, "running", "inference", "synthetic_registered_request")
    done = {
        "state": "completed",
        "result": {
            "physical_end": "owned_tree_ended",
            "validation": "closed-json-v1",
            "value": {
                "tool": e.profile["tool_digest"],
                "input": "task-clarification",
                "operation": "sum",
                "target": "task:" + tid,
            },
        },
    }
    e._settle(a, done)
    original = e.validate_action

    def commit_cancel_after_initial_check(*args):
        checked = original(*args)
        s.store.request_cancel(tid, expected_revision=s.store.task(tid)["revision"])
        return checked

    monkeypatch.setattr(e, "validate_action", commit_cancel_after_initial_check)
    e._consume(tid, done, [2, 4, 6])
    t = s.store.task(tid)
    assert t["state"] == "cancelled" and work(s.store, tid)["arguments"] is None
    assert t["budget"]["charged_tokens"] == 512 and not s.registry.store.list_runs()


@pytest.mark.parametrize("ended", [True, False])
def test_cancel_during_load_preserves_known_or_unknown_end(inference_service, monkeypatch, ended):
    s = inference_service
    e = s.engine
    e.stop.set()
    e.thread.join(2)
    tid, _, _ = launch(s, "Synthetic bounded answer", route="answer")
    w = work(s.store, tid)
    monkeypatch.setattr(s.inference, "_check", lambda _, *, files=True: None)
    monkeypatch.setattr(s.inference, "_tuple", lambda _: ("fixture",))
    monkeypatch.setattr(s.models.catalog, "resolve", lambda *args: {})
    starts = []
    monkeypatch.setattr(s.inference, "load", lambda *args: starts.append("load"))
    monkeypatch.setattr(s.inference, "infer", lambda *args: starts.append("inference"))

    def load_cancel(tid, op, wanted, deadline):
        s.store.request_cancel(tid, expected_revision=s.store.task(tid)["revision"])
        return {
            "state": "cancelled" if ended else "unknown",
            "reason": "cancel_positive_end" if ended else "synthetic_end_unknown",
        }

    monkeypatch.setattr(e, "_wait", load_cancel)
    run_inference(e, tid, w, None)
    t = s.store.task(tid)
    assert starts == ["load"] and t["state"] == ("cancelled" if ended else "needs_review")
    assert bool(t["effect_hold_refs"]) is not ended
    assert (
        t["budget"]["charged_tokens"] == 512
        and work(s.store, tid)["arguments"] is None
        and not s.registry.store.list_runs()
    )


@pytest.mark.parametrize("cancelled", [True, False])
def test_completed_request_without_end_proof_keeps_recovery_hold(inference_service, monkeypatch, cancelled):
    s = inference_service
    e = s.engine
    e.stop.set()
    e.thread.join(2)
    tid, _, _ = launch(s, route="file")
    reserve_inference(e, tid, {"load_op": new_id(), "request_op": new_id(), "values": [2, 4, 6]})
    e._change(tid, "running", "inference", "synthetic_registered_request")
    if cancelled:
        s.store.request_cancel(tid, expected_revision=s.store.task(tid)["revision"])
    outcome = {
        "state": "completed",
        "result": {
            "validation": "closed-json-v1",
            "value": {
                "tool": e.profile["tool_digest"],
                "input": "task-clarification",
                "operation": "sum",
                "target": "task:" + tid,
            },
        },
    }
    monkeypatch.setattr(s.inference, "operation", lambda _: outcome)
    monkeypatch.setattr(s.inference, "reconcile", lambda: None)
    e._recover()
    e.reconcile(tid, allow_recovery=True)
    t = s.store.task(tid)
    assert t["state"] == "needs_review" and t["effect_hold_refs"] and work(s.store, tid)["arguments"] is None
    assert e._actions(tid)[0]["state"] != "completed" and t["budget"]["charged_tokens"] == 512
    outcome["result"]["physical_end"] = "owned_tree_ended"
    e.reconcile(tid, allow_recovery=True)
    t = s.store.task(tid)
    assert t["state"] == ("cancelled" if cancelled else "queued") and not t["effect_hold_refs"]
    assert t["budget"]["charged_tokens"] == 512 and not s.registry.store.list_runs()


def test_cancelled_known_end_failure_boundary_does_not_fail_task(inference_service):
    s = inference_service
    e = s.engine
    e.stop.set()
    e.thread.join(2)
    tid, _, _ = launch(s, route="file")
    a = reserve_inference(e, tid, {"load_op": new_id(), "request_op": new_id(), "values": None})
    e._change(tid, "running", "inference", "synthetic_registered_request")
    s.store.request_cancel(tid, expected_revision=s.store.task(tid)["revision"])
    e._settle(a, {"state": "cancelled", "reason": "cancel_positive_end"})
    e._failure(tid, "inference_cancelled")
    t = s.store.task(tid)
    assert (
        t["state"] == "cancelled"
        and not t["effect_hold_refs"]
        and t["budget"]["charged_tokens"] == 512
        and not s.registry.store.list_runs()
    )
