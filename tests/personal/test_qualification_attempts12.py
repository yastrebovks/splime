"""12-C real SQLite/API/controller + controlled Docker wire. NO guest/Core/VM/model."""

import json
import struct
import sys
import sqlite3
import time
import copy
import hashlib
from pathlib import Path
import pytest
from spl.personal import new_id, digest, PersonalError, ErrorCode
from spl.personal.migrations import SCHEMA_VERSION
from spl.personal.validation import canonical
from spl.personal.local_service import LocalService
from spl.personal.launcher import identity
from spl.personal.control import create_local_app
from spl.personal.local_auth import LocalAuth
from spl.personal.qualification_attempts12 import ControlledQualificationRuntime
from spl.personal.sandbox_adapter12 import DockerSandboxAdapter, BackendError, FAMILY
from spl.daemon.store import RegistryStore


class ControlledDocker:
    def __init__(self):
        self.calls = []
        self.spec = None
        self.status = "running"
        self.outputs = None
        self.fault = None
        self.removed = False
        self.launches = 0
        self.deletes = 0

    def request(self, method, path, body, limit):
        self.calls.append((method, path, body))
        p = path.removeprefix("/v1.47")
        s = self.spec
        if p == "/info":
            return 200, canonical(
                dict(
                    ID="OWNED-CONTROLLED-ENGINE",
                    ServerVersion="27.5.1",
                    OSType="linux",
                    Architecture="aarch64",
                    MemoryLimit=True,
                    SwapLimit=True,
                    CpuCfsQuota=True,
                    PidsLimit=True,
                )
            )
        if p.startswith("/images/"):
            return 200, canonical(
                {
                    "RepoDigests": [self.profile["image"]],
                    "Config": dict(
                        Env=self.profile["image_environment"],
                        Labels=self.profile["image_labels"],
                        Volumes=None,
                        Healthcheck=None,
                    ),
                }
            )
        if p.startswith("/volumes/"):
            return 200, canonical(
                dict(
                    Name=self.profile["input_volume"],
                    Driver="local",
                    Options={},
                    Labels={
                        "splime.q12.manifest": self.profile["manifest_digest"],
                        "splime.q12.preparation": self.profile["preparation_digest"],
                    },
                )
            )
        if p.startswith("/containers/create"):
            self.spec = json.loads(body)
            self.launches += 1
            self.removed = False
            self.status = "created"
            self.cid = hashlib.sha256(self.spec["Labels"]["splime.q12.attempt_id"].encode()).hexdigest()
            if self.fault == "create_unknown":
                raise BackendError("synthetic_create_ACK_unknown", unknown=True)
            return 201, canonical(dict(Id=self.cid, Warnings=[]))
        if p.endswith("/start"):
            if self.fault == "start_unknown":
                raise BackendError("synthetic_start_ACK_unknown", unknown=True)
            self.status = "running"
            return 204, b""
        if p.endswith("/stop?t=1"):
            if self.fault == "cancel_unknown":
                raise BackendError("synthetic_cancel_ACK_unknown", unknown=True)
            if self.fault != "surviving_descendant":
                self.status = "exited"
            return 204, b""
        if p.endswith("/json"):
            if not s or self.removed:
                return 404, b"{}"
            state = dict(
                Running=self.status == "running",
                Pid=1 if self.status == "running" else 0,
                ExitCode=0,
                Dead=False,
                Status=self.status,
                FinishedAt="2026-01-01T00:00:01Z",
            )
            return 200, canonical(
                dict(
                    Id=self.cid,
                    Name="/splime-q12-" + s["Labels"]["splime.q12.attempt_id"],
                    Config={
                        k: s[k]
                        for k in [
                            "Image",
                            "Labels",
                            "Entrypoint",
                            "Cmd",
                            "Env",
                            "User",
                            "WorkingDir",
                            "Tty",
                            "OpenStdin",
                            "AttachStdout",
                            "AttachStderr",
                        ]
                    },
                    HostConfig=s["HostConfig"],
                    State=state,
                    Mounts=[dict(Type="volume", Name=self.profile["input_volume"], Destination="/inputs", RW=False)],
                )
            )
        if "/logs?" in p:
            call = json.loads(s["Cmd"][1])
            wire = dict(
                protocol=2,
                binding=call["binding"],
                cases=[dict(id=c["id"], status="ok", value={"text": "expected"}) for c in call["cases"]],
            )
            if self.outputs is not None:
                if isinstance(self.outputs, bytes):
                    return 200, self.outputs
                wire = self.outputs(call, wire)
            if set(wire) != {"protocol", "binding", "cases"}:
                raw = canonical(wire)
            else:
                records = []
                seq = 0
                for case in wire["cases"]:
                    seq += 1
                    records.append(
                        dict(
                            protocol=wire["protocol"],
                            binding=wire["binding"],
                            seq=seq,
                            event="case_started",
                            case_id=case["id"],
                            status="started",
                            value=None,
                        )
                    )
                    seq += 1
                    records.append(
                        dict(
                            protocol=wire["protocol"],
                            binding=wire["binding"],
                            seq=seq,
                            event="case_result",
                            case_id=case["id"],
                            status=case["status"],
                            value=case["value"],
                        )
                    )
                records.append(
                    dict(
                        protocol=wire["protocol"],
                        binding=wire["binding"],
                        seq=seq + 1,
                        event="batch_end",
                        case_id=None,
                        status="complete",
                        value=None,
                    )
                )
                raw = b"".join(canonical(r) + b"\n" for r in records)
            return 200, b"\x01\0\0\0" + struct.pack(">I", len(raw)) + raw
        if method == "DELETE":
            self.deletes += 1
            if self.fault == "cleanup_before":
                raise BackendError("synthetic_cleanup_unknown", unknown=True)
            self.removed = True
            if self.fault == "cleanup_after":
                raise BackendError("synthetic_cleanup_ACK_unknown", unknown=True)
            return 204, b""
        raise AssertionError((method, p))


def prepare(s):
    core = s.solutions.options()["core_refs"][0]
    data = dict(type="object", properties={"text": {"type": "string"}}, required=["text"], additionalProperties=False)
    manifest = dict(
        title="CONTROLLED12",
        applicability="Software-only literal test",
        core_refs=[core["pin"]],
        input_schema=data,
        output_schema=data,
        dependencies=[],
        resource_policy=dict(max_tokens=0, max_active_ms=5000, max_actions=2),
        effect_policy="none",
        model_constraints=[],
        prompt_constraints=[],
        validator_refs=[],
        artifact_refs=[],
        evidence_refs=[],
    )
    doc = s.solutions.save(dict(operation_id=new_id(), id=new_id(), expected_revision=0, manifest=manifest))["manifest"]
    ref = dict(id=doc["solution"]["id"], revision=1, digest=doc["digest"])
    suite = s.solution_qualification.save_suite(
        dict(
            operation_id=new_id(),
            id=new_id(),
            expected_revision=0,
            solution_ref=ref,
            cases=[
                dict(
                    id=new_id(),
                    name="one",
                    input={"text": "/etc/passwd https://example.invalid import canary"},
                    expected=dict(kind="success", output={"text": "expected"}),
                ),
                dict(
                    id=new_id(),
                    name="two",
                    input={"text": "second"},
                    expected=dict(kind="success", output={"text": "expected"}),
                ),
                dict(
                    id=new_id(),
                    name="reject",
                    input={"wrong": True},
                    expected=dict(
                        kind="rejection",
                        stage="input_validation",
                        contract="solution_input_schema",
                        code="invalid_schema",
                    ),
                ),
            ],
        )
    )
    profile = dict(
        image_environment=[],
        image_labels={},
        daemon_ulimits=[],
        family=FAMILY,
        image="splime/qualification12@sha256:" + "1" * 64,
        runtime_digest="2" * 64,
        dependency_digests=[],
        input_volume="splime-q12-" + doc["digest"],
        manifest_digest=doc["digest"],
        preparation_digest="3" * 64,
        isolation_digest="4" * 64,
        daemon_id="OWNED-CONTROLLED-ENGINE",
        generation=new_id(),
        limits=dict(
            memory_bytes=128 << 20,
            cpu_millicores=1000,
            pids=16,
            tmp_bytes=1 << 20,
            output_bytes=65536,
            deadline_ms=5000,
            overhead_bytes=64 << 20,
            overhead_disk_bytes=1 << 30,
            overhead_cpu_millicores=100,
            overhead_processes=4,
        ),
    )
    req = dict(
        operation_id=new_id(),
        id=new_id(),
        solution_ref=ref,
        suite_ref={k: suite[k] for k in ("id", "revision", "digest")},
        backend_intent=dict(kind="desired", family=FAMILY, profile_digest=digest(profile)),
        planned_resources=dict(max_tokens=0, max_active_ms=5000, max_actions=2),
    )
    s.solution_qualification.create_request(req)
    return doc, suite, req, profile


@pytest.fixture
def setup(tmp_path, monkeypatch):
    from .fixtures.capacity40 import synthetic_only

    synthetic_only(monkeypatch)
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    monkeypatch.setenv("SPL_PERSONAL_HOST_ROOT", str(tmp_path / "host"))
    with RegistryStore(home / "core") as r:
        r.register_env("controlled12", sys.executable)
        r.register_object(
            "controlled12",
            "controlled12",
            "controlled12",
            yaml_text="- !DFunction\n  name: controlled12\n  inputs: []\n  outputs: [{name: default, type: int}]\n  body: return 17\n",
        )
    ids = identity(home)
    s = LocalService(home, ids, reserve_bytes=0, task_executor=False)
    s.select_execution_profile(
        dict(
            schema_version=1,
            operation_id=new_id(),
            expected_revision=0,
            mode="native_admission_monitoring",
            decision_ref="CONTROLLED12 software-only",
        )
    )
    s.host.mutate(
        "lifecycle",
        dict(schema_version=1, operation_id=new_id(), expected_revision=s.host.lifecycle()["revision"], action="start"),
    )
    s.store.set_execution_gates(enabled=True, paused=False)
    policy = s.host.policy()
    limits = dict(policy["limits"], processes=32)
    s.host.mutate(
        "policy", dict(schema_version=1, operation_id=new_id(), expected_revision=policy["revision"], limits=limits)
    )
    doc, suite, req, p = prepare(s)
    t = ControlledDocker()
    t.profile = p
    a = DockerSandboxAdapter(p, t)
    runtime = ControlledQualificationRuntime(a, s.store.installation_id, s.store.owner_id)
    from .fixtures.qualification_clock import controlled_infrastructure_clock

    with controlled_infrastructure_clock(s.host, monkeypatch):
        runtime.bind_infrastructure(s.host)
    s.qualification_attempts.runtime = runtime
    yield s, t, doc, suite, req, p, runtime
    s.close()


@pytest.fixture
def qualification_clock(setup, monkeypatch):
    from .fixtures.qualification_clock import QualificationClock

    clock = QualificationClock()
    clock.bind(setup[0].qualification_attempts, monkeypatch)
    return clock


def create(setup):
    s, t, doc, suite, req, p, runtime = setup
    b = dict(operation_id=new_id(), id=new_id(), request_id=req["id"])
    s.qualification_attempts.create(b)
    return b["id"], b


def command(s, entity, method, **kw):
    b = dict(operation_id=new_id(), expected_revision=s.qualification_attempts.get(entity)["observation"]["revision"])
    b.update(kw)
    return getattr(s.qualification_attempts, method)(entity, b), b


def head(s, entity):
    return s.qualification_attempts.get(entity)["observation"]


@pytest.mark.parametrize("terminal", ["completed", "failed", "cancelled"])
def test_terminal_finalize_no_effect(setup, terminal):
    s, t, *_ = setup
    entity, _ = create(setup)
    # Durable terminal-state fixture, no payload. Actual complete path tested below.
    s.qualification_attempts._event(
        entity, "CONTROLLED_saved_terminal", state=terminal, end={"saved": True}, removed=True, container_id="c" * 64
    )
    before = len(t.calls)
    command(s, entity, "finalize")
    assert head(s, entity)["state"] == terminal and len(t.calls) == before


def test_positive_batch_and_reopen(setup):
    s, t, doc, suite, req, p, runtime = setup
    original = s.solution_qualification.get_request(req["id"])
    entity, b = create(setup)
    q = s.qualification_attempts
    assert q.create(b)["attempt_id"] == entity
    ack, cmd = command(s, entity, "advance")
    assert t.launches == 1 and head(s, entity)["state"] == "active"
    assert q.advance(entity, cmd) == ack and t.launches == 1
    spec = t.spec
    assert len(json.loads(spec["Cmd"][1])["cases"]) == 2 and "expected" not in json.loads(spec["Cmd"][1])
    assert (
        spec["HostConfig"]["NetworkMode"] == "none"
        and spec["HostConfig"]["ReadonlyRootfs"]
        and spec["HostConfig"]["Binds"] == []
        and spec["Env"] == []
    )
    assert head(s, entity)["outcomes"][0]["payload_executed"] is False
    t.status = "exited"
    command(s, entity, "reconcile")
    assert head(s, entity)["state"] == "ended" and t.deletes == 0
    command(s, entity, "finalize")
    h = head(s, entity)
    assert h["state"] == "completed" and h["verdict"] == "PASS_CONTROLLED"
    assert len(h["outcomes"]) == 3 and s.solutions.get(doc["solution"]["id"])["state"] == "draft"
    finalized = s.solution_qualification.get_request(req["id"])
    expected = copy.deepcopy(original)
    expected.update(
        state="completed", latest_attempt=dict(attempt=s.qualification_attempts.get(entity)["attempt"], observation=h)
    )
    assert finalized == expected
    with s.store.transaction() as c:
        ledger = [dict(r) for r in c.execute("SELECT * FROM action_ledger")]
        assert (
            len(ledger) == 2
            and sum(r["active_ms"] for r in ledger) == 5000
            and all(r["state"] == "charged" for r in ledger)
        )
    lease = s.host.linked(entity)
    assert lease["state"] == "released" and lease["uncertainty"] is None
    home = s.store.home
    ids = (s.store.installation_id, s.store.project_id, s.store.owner_id)
    s.close()
    again = LocalService(home, ids, reserve_bytes=0, task_executor=False, qualification_test_runtime=runtime)
    try:
        assert (
            again.qualification_attempts.get(entity)["observation"] == h
            and again.solution_qualification.get_request(req["id"]) == finalized
        )
        assert not again.registry.store.list_runs() and not again.inference.operations()
    finally:
        again.close()


@pytest.mark.parametrize("changed", ["runtime", "owner", "image", "dependencies", "manifest", "selection", "archive"])
def test_missing_changed_prerequisites_before_transport(setup, changed):
    s, t, doc, suite, req, p, runtime = setup
    entity, _ = create(setup)
    q = s.qualification_attempts
    if changed == "runtime":
        q.runtime = None
    if changed == "owner":
        q.runtime.owner_id = new_id()
    if changed == "image":
        q.runtime.adapter.profile["image"] = "other@sha256:" + "8" * 64
    if changed == "dependencies":
        q.runtime.profile["dependency_digests"] = ["9" * 64]
    if changed == "manifest":
        q.runtime.profile["manifest_digest"] = "0" * 64
    if changed == "selection":
        q.runtime.profile["generation"] = new_id()
    if changed == "archive":
        s.solutions.archive(doc["solution"]["id"], dict(operation_id=new_id(), expected_revision=1))
    try:
        command(s, entity, "advance")
    except PersonalError:
        pass
    assert t.launches == 0 and not t.calls
    with s.store.transaction() as c:
        assert not c.execute("SELECT 1 FROM tasks").fetchone()


def test_cas_duplicate_conflict_cancel_queued(setup):
    s, t, *_ = setup
    entity, b = create(setup)
    q = s.qualification_attempts
    with pytest.raises(PersonalError):
        q.create({**b, "request_id": new_id()})
    with pytest.raises(PersonalError):
        q.cancel(entity, dict(operation_id=new_id(), expected_revision=999))
    ack, cmd = command(s, entity, "cancel")
    assert head(s, entity)["state"] == "cancelled" and q.cancel(entity, cmd) == ack
    assert not t.calls and not s.tasks()


@pytest.mark.parametrize("fault", ["create_unknown", "start_unknown", "cancel_unknown", "surviving_descendant"])
def test_unknown_start_cancel_no_replay_or_release(setup, fault):
    s, t, *_ = setup
    entity, _ = create(setup)
    t.fault = fault
    ack, cmd = command(s, entity, "advance")
    q = s.qualification_attempts
    assert q.advance(entity, cmd) == ack and t.launches == 1
    if fault in {"cancel_unknown", "surviving_descendant"}:
        ack, cmd = command(s, entity, "cancel")
        assert q.cancel(entity, cmd) == ack
        with pytest.raises(PersonalError):
            command(s, entity, "cancel")
    lease = s.host.linked(entity)
    assert lease["state"] != "released" and not s.host.release(lease["key"])
    assert head(s, entity)["state"].startswith("unknown")


@pytest.mark.parametrize(
    "kind", ["partial", "mismatch", "invalid", "oversized", "foreign_binding", "hostile_path", "bool_protocol"]
)
def test_results_partial_invalid_mismatch_no_false_PASS(setup, kind):
    s, t, *_ = setup
    entity, _ = create(setup)
    command(s, entity, "advance")
    t.status = "exited"

    def output(call, wire):
        if kind == "partial":
            wire["cases"] = wire["cases"][:1]
        if kind == "mismatch":
            wire["cases"][0]["value"] = {"text": "wrong"}
        if kind == "invalid":
            wire["cases"][1]["value"] = {"text": False}
        if kind == "foreign_binding":
            wire["binding"]["nonce"] = new_id()
        if kind == "hostile_path":
            wire["result_path"] = "/etc/passwd"
        if kind == "bool_protocol":
            wire["protocol"] = True
        return wire

    t.outputs = b"\x01\0\0\0" + struct.pack(">I", 70000) + b"x" * 70000 if kind == "oversized" else output
    command(s, entity, "reconcile")
    command(s, entity, "finalize")
    h = head(s, entity)
    assert h["state"] == "failed" and h.get("verdict") != "PASS_CONTROLLED"
    assert not any(s.solutions.get(x["manifest"]["solution"]["id"])["state"] == "tested" for x in s.solutions.list())
    assert len(h["outcomes"]) == 3


@pytest.mark.parametrize("fault", ["cleanup_before", "cleanup_after"])
def test_cleanup_unknown_and_readonly_recovery(setup, fault):
    s, t, *_ = setup
    entity, _ = create(setup)
    command(s, entity, "advance")
    t.status = "exited"
    command(s, entity, "reconcile")
    t.fault = fault
    command(s, entity, "finalize")
    h = head(s, entity)
    assert h["state"] == "unknown_end" and h["cleanup_errors"]
    deletes = t.deletes
    with pytest.raises(PersonalError):
        command(s, entity, "finalize")
    command(s, entity, "reconcile")
    assert t.deletes == deletes
    if fault == "cleanup_after":
        assert head(s, entity)["state"] == "failed" and s.host.linked(entity)["state"] == "released"
    else:
        assert s.host.linked(entity)["state"] != "released"


def test_production_and_auth_API_cannot_make_ready(setup):
    import asyncio

    s, t, doc, suite, req, p, runtime = setup
    s.qualification_attempts.runtime = None
    auth = LocalAuth(s.store.installation_id, new_id(), "http://127.0.0.1:18770")
    app = create_local_app(s, auth)

    async def check():
        client = app.test_client()
        base = "/personal/v1"
        origin = auth.origin
        response = await client.get(base + "/solution-qualification-attempts/" + new_id())
        assert response.status_code in (401, 403)
        r = await client.post(
            base + "/bootstrap/exchange",
            json=dict(code=auth.issue_code(), installation_id=auth.installation, generation=auth.generation),
            headers={"Host": "127.0.0.1:18770", "Origin": origin},
        )
        session = (await r.get_json())["data"]
        headers = {
            "Host": "127.0.0.1:18770",
            "Origin": origin,
            "X-CSRF-Token": session["csrf"],
            "X-SPL-Generation": session["generation"],
        }
        b = dict(operation_id=new_id(), id=new_id(), request_id=req["id"])
        response = await client.post(
            base + "/solution-qualification-attempts", json={**b, "ready": True}, headers=headers
        )
        assert response.status_code == 400
        response = await client.post(base + "/solution-qualification-attempts", json=b, headers=headers)
        assert response.status_code == 200
        result = (await response.get_json())["data"]
        assert result["state"] == "blocked" and "sandbox_isolation_unqualified" in result["blockers"]
        response = await client.get(base + "/solution-qualification-attempts/" + b["id"], headers=headers)
        assert response.status_code == 200
        response = await client.post(
            base + "/solution-qualification-attempts/" + b["id"] + "/advance",
            json=dict(operation_id=new_id(), expected_revision=result["revision"]),
            headers={**headers, "X-SPL-Generation": new_id()},
        )
        assert response.status_code in (401, 403)

    asyncio.run(check())
    assert not t.calls and not s.tasks()


@pytest.mark.parametrize(
    "point",
    [
        "attempt12_after_intent",
        "attempt12_after_registration",
        "attempt12_after_created",
        "attempt12_after_started",
        "attempt12_after_cleanup_receipt",
    ],
)
def test_durable_faults_without_repeat_GO(setup, point):
    s, t, *_ = setup
    entity, _ = create(setup)
    q = s.qualification_attempts
    old = s.store.fault
    hit = []

    def fault(name):
        if name == point and not hit:
            hit.append(name)
            raise OSError("CONTROLLED_FAULT_ONLY")

    s.store.fault = fault
    ack, b = command(s, entity, "advance")
    assert q.advance(entity, b) == ack
    if point == "attempt12_after_cleanup_receipt":
        t.status = "exited"
        command(s, entity, "reconcile")
        command(s, entity, "finalize")
    s.store.fault = old
    assert hit
    launches = t.launches
    deletes = t.deletes
    command(s, entity, "reconcile")
    assert t.launches == launches and t.deletes == deletes
    if point == "attempt12_after_registration":
        with s.store.transaction() as c:
            assert not c.execute("SELECT 1 FROM pending_intents").fetchone()
    if point == "attempt12_after_cleanup_receipt":
        assert head(s, entity)["state"] == "failed" and s.host.linked(entity)["state"] == "released"
    elif launches:
        t.status = "exited"
        command(s, entity, "reconcile")
        command(s, entity, "finalize")
        assert s.host.linked(entity)["state"] == "released"


@pytest.mark.parametrize("stage", ["task", "created"])
def test_revocation_before_effect_and_before_start(setup, stage):
    s, t, *_ = setup
    entity, _ = create(setup)
    old = s.store.fault

    def fault(name):
        if name == ("attempt12_after_created" if stage == "created" else "attempt12_after_task_bound"):
            with s.store.transaction() as c:
                for r in c.execute("SELECT id,body FROM grants"):
                    b = json.loads(r["body"])
                    b["revoked"] = True
                    c.execute("UPDATE grants SET body=? WHERE id=?", (json.dumps(b), r["id"]))

    s.store.fault = fault
    command(s, entity, "advance")
    s.store.fault = old
    assert not any(p.endswith("/start") for _, p, _ in t.calls)
    assert t.launches == (stage == "created")
    if t.launches:
        t.status = "created"
        command(s, entity, "reconcile")
        command(s, entity, "finalize")
        assert s.host.linked(entity)["state"] == "released"


@pytest.mark.parametrize("limit", ["memory", "cpu", "processes"])
def test_real_admission_refusal_has_no_transport(setup, limit):
    s, t, *_ = setup
    entity, _ = create(setup)
    policy = s.host.policy()
    limits = dict(policy["limits"])
    limits[{"memory": "memory_cap_bytes", "cpu": "cpu_millicores", "processes": "processes"}[limit]] = {
        "memory": 64 << 20,
        "cpu": 100,
        "processes": 8,
    }[limit]
    s.host.mutate(
        "policy", dict(schema_version=1, operation_id=new_id(), expected_revision=policy["revision"], limits=limits)
    )
    command(s, entity, "advance")
    h = head(s, entity)
    assert (
        h["state"] == "failed"
        and h["first_error"]["code"].startswith("admission_")
        and h["lease"]["admission_refusal"]["reason"]
    )
    assert all(method == "GET" for method, _, _ in t.calls)  # preflight precedes admission
    with s.store.transaction() as c:
        assert sum(r[0] or 0 for r in c.execute("SELECT actual_ms FROM action_ledger")) == 0


@pytest.mark.parametrize("end", ["exited", "running"])
def test_deadline_one_cancel_and_no_ttl_release(setup, end):
    s, t, *_ = setup
    entity, _ = create(setup)
    command(s, entity, "advance")
    q = s.qualification_attempts
    t.fault = "surviving_descendant" if end == "running" else None
    q.check_deadlines(head(s, entity)["started_epoch_ms"] + 5001)
    stops = sum(p.endswith("/stop?t=1") for _, p, _ in t.calls)
    assert stops == 1 and head(s, entity)["first_error"]["code"] == "deadline_exceeded"
    q.check_deadlines(head(s, entity)["started_epoch_ms"] + 6000)
    assert sum(p.endswith("/stop?t=1") for _, p, _ in t.calls) == 1
    assert (s.host.linked(entity)["state"] == "released") == (end == "exited")


@pytest.mark.parametrize("state", ["active", "ended"])
def test_reconcile_bounded_no_journal_exhaustion(setup, state, qualification_clock):
    s, t, *_ = setup
    entity, _ = create(setup)
    command(s, entity, "advance")
    assert s.qualification_attempts.get(entity)["attempt"]["limits"]["max_active_ms"] == 5000
    if state == "ended":
        t.status = "exited"
        command(s, entity, "reconcile")
    before = head(s, entity)["revision"]
    clock_before = (qualification_clock.time(), qualification_clock.monotonic())
    stop, guard = s.qualification_attempts._guards[entity]
    assert stop.wait_entered.wait(3)
    assert stop.wait_deadline == head(s, entity)["active_deadline_mono"]
    assert guard.is_alive()
    for _ in range(140):
        command(s, entity, "reconcile")
    assert head(s, entity)["revision"] == before
    assert (qualification_clock.time(), qualification_clock.monotonic()) == clock_before
    assert s.qualification_attempts._guards[entity][1] is guard and guard.is_alive()
    command(s, entity, "cancel" if state == "active" else "finalize")
    assert s.host.linked(entity)["state"] == "released"


@pytest.mark.parametrize("end", ["exited", "running"])
def test_stationary_journal_clock_preserves_owned_deadline(setup, qualification_clock, monkeypatch, end):
    from threading import Event

    s, t, *_ = setup
    entity, _ = create(setup)
    q = s.qualification_attempts
    command(s, entity, "advance")
    stop, guard = q._guards[entity]
    before = copy.deepcopy(head(s, entity))
    assert q.get(entity)["attempt"]["limits"]["max_active_ms"] == 5000
    assert before["active_deadline_mono"] - qualification_clock.monotonic() == 5
    assert before["watchdog"]["deadline_mono"] == before["active_deadline_mono"]
    assert before["watchdog"]["binding"] == q.runtime.adapter.binding(q.get(entity)["attempt"])
    assert stop.wait_entered.wait(3)
    assert stop.wait_deadline == before["active_deadline_mono"]
    assert guard.is_alive()
    clock_before = (qualification_clock.time(), qualification_clock.monotonic())
    for _ in range(140):
        command(s, entity, "reconcile")
    assert head(s, entity) == before
    assert (qualification_clock.time(), qualification_clock.monotonic()) == clock_before
    assert q._guards[entity][1] is guard and guard.is_alive()

    stop_ack = Event()
    original = t.request

    def wire(method, path, body, limit):
        result = original(method, path, body, limit)
        if path.endswith("/stop?t=1"):
            stop_ack.set()
        return result

    monkeypatch.setattr(t, "request", wire)
    t.fault = "surviving_descendant" if end == "running" else None
    qualification_clock.advance_ms(5001)
    assert stop_ack.wait(3)
    guard.join(3)
    assert not guard.is_alive() and q._guards[entity][1] is guard
    assert head(s, entity)["first_error"]["code"] == "deadline_exceeded"
    assert sum(path.endswith("/stop?t=1") for _, path, _ in t.calls) == 1
    with q.lock:
        command(s, entity, "reconcile")
    assert head(s, entity)["state"] == ("cancelled" if end == "exited" else "unknown_end")
    assert (s.host.linked(entity)["state"] == "released") == (end == "exited")
    qualification_clock.advance_ms(1000)
    with q.lock:
        command(s, entity, "reconcile")
    assert sum(path.endswith("/stop?t=1") for _, path, _ in t.calls) == 1
    assert (s.host.linked(entity)["state"] == "released") == (end == "exited")


@pytest.mark.parametrize("change", ["Image", "Env", "NetworkMode", "Mounts", "Memory"])
def test_inspection_altered_configuration_retains_hold(setup, change):
    s, t, *_ = setup
    entity, _ = create(setup)
    command(s, entity, "advance")
    t.status = "exited"
    if change in ("Image", "Env"):
        t.spec[change] = "foreign" if change == "Image" else ["SECRET=forged"]
    else:
        t.spec["HostConfig"][change] = "foreign"
    command(s, entity, "reconcile")
    if change == "Image":
        assert (
            head(s, entity)["state"] == "unknown_end"
            and s.host.linked(entity)["state"] != "released"
            and t.deletes == 0
        )
    else:
        assert (
            head(s, entity)["state"] == "ended"
            and head(s, entity)["first_error"]
            and head(s, entity)["verdict"] == "FAIL"
        )
        command(s, entity, "finalize")
        assert head(s, entity)["state"] == "failed" and s.host.linked(entity)["state"] == "released"


@pytest.mark.parametrize("fault", ["none", "attempt12_migration_statement", "attempt12_migration_before_version"])
def test_schema13_upgrade_old_bytes_ACK_rollback(setup, fault):
    from spl.personal import PersonalStore

    s, t, doc, suite, req, *_ = setup
    home = s.store.home
    ids = (s.store.installation_id, s.store.project_id, s.store.owner_id)
    s.close()
    path = home / "personal.sqlite3"
    with sqlite3.connect(path) as c:
        from .fixtures.database import historical_schema

        historical_schema(c, 13)
    tables = [
        "solution12_manifests",
        "solution12_suites",
        "solution12_requests",
        "solution12_observations",
        "solution12_commands",
    ]

    def read():
        with sqlite3.connect(path) as c:
            return c.execute("PRAGMA user_version").fetchone()[0], {
                n: list(c.execute("SELECT * FROM " + n + " ORDER BY rowid")) for n in tables
            }

    before = read()
    seen = []

    def fail(name):
        if name == fault:
            seen.append(name)
            raise OSError("CONTROLLED_migration_fault")

    if fault != "none":
        with pytest.raises(PersonalError):
            PersonalStore(home, *ids, core_version_exists=lambda _: True, reserve_bytes=0, fault=fail)
        assert seen and read() == before
    st = PersonalStore(home, *ids, core_version_exists=lambda _: True, reserve_bytes=0)
    st.close()
    assert read() == (SCHEMA_VERSION, before[1])
    st = PersonalStore(home, *ids, core_version_exists=lambda _: True, reserve_bytes=0)
    st.close()
    assert read() == (SCHEMA_VERSION, before[1])


@pytest.mark.parametrize("kind", ["pickle", "duplicate_json", "runtime_refused", "duplicate_case"])
def test_hostile_or_refused_data_only_output(setup, kind, tmp_path):
    s, t, *_ = setup
    entity, _ = create(setup)
    command(s, entity, "advance")
    t.status = "exited"
    canary = tmp_path / "HOST_CANARY_MUST_NOT_EXIST"
    if kind == "pickle":
        payload = b"cos\nsystem\n(S'touch " + str(canary).encode() + b"'\ntR."
        t.outputs = b"\x01\0\0\0" + struct.pack(">I", len(payload)) + payload
    elif kind == "duplicate_json":
        payload = b'{"protocol":1,"protocol":1,"binding":{},"cases":[]}'
        t.outputs = b"\x01\0\0\0" + struct.pack(">I", len(payload)) + payload
    else:

        def output(call, wire):
            if kind == "runtime_refused":
                wire["cases"][0]["status"] = "runtime_refused"
            else:
                wire["cases"].append(wire["cases"][0])
            return wire

        t.outputs = output
    command(s, entity, "reconcile")
    command(s, entity, "finalize")
    assert head(s, entity)["state"] == "failed" and not canary.exists() and len(head(s, entity)["outcomes"]) == 3


def test_restart_unknown_same_instance_no_GO(setup, qualification_clock):
    # Keep the real owned watchdog, under the same controlled clock across
    # restart; an unrelated .1s timer tick must not race this manual CAS test.
    s, t, doc, suite, req, p, runtime = setup
    entity, _ = create(setup)
    t.fault = "start_unknown"
    command(s, entity, "advance")
    launches = t.launches
    home = s.store.home
    ids = (s.store.installation_id, s.store.project_id, s.store.owner_id)
    s.close()
    again = LocalService(home, ids, reserve_bytes=0, task_executor=False, qualification_test_runtime=runtime)
    try:
        command(again, entity, "reconcile")
        assert t.launches == launches and head(again, entity)["state"] in {"unknown_launch", "unknown_end"}
        t.status = "exited"
        command(again, entity, "reconcile")
        command(again, entity, "finalize")
        assert again.host.linked(entity)["state"] == "released"
    finally:
        again.close()


def test_authenticated_controlled_API_full_readback(setup, qualification_clock):
    import asyncio

    s, t, doc, suite, req, *_ = setup
    auth = LocalAuth(s.store.installation_id, new_id(), "http://127.0.0.1:18770")
    app = create_local_app(s, auth)

    async def check():
        client = app.test_client()
        base = "/personal/v1"
        headers = {"Host": "127.0.0.1:18770", "Origin": auth.origin}
        r = await client.post(
            base + "/bootstrap/exchange",
            json=dict(code=auth.issue_code(), installation_id=auth.installation, generation=auth.generation),
            headers=headers,
        )
        assert r.status_code == 200
        session = (await r.get_json())["data"]
        headers.update({"X-CSRF-Token": session["csrf"], "X-SPL-Generation": session["generation"]})
        b = dict(operation_id=new_id(), id=new_id(), request_id=req["id"])
        url = base + "/solution-qualification-attempts"
        r = await client.post(url, json=b, headers=headers)
        assert r.status_code == 200
        ack = (await r.get_json())["data"]
        for action in ("advance", "reconcile", "finalize"):
            if action == "reconcile":
                t.status = "exited"
            body = dict(operation_id=new_id(), expected_revision=head(s, b["id"])["revision"])
            r = await client.post(url + "/" + b["id"] + "/" + action, json=body, headers=headers)
            assert r.status_code == 200
            saved = await r.get_json()
            r = await client.post(url + "/" + b["id"] + "/" + action, json=body, headers=headers)
            assert await r.get_json() == saved
        assert head(s, b["id"])["state"] == "completed" and t.launches == 1 and t.deletes == 1
        r = await client.get(base + "/solution-qualification-requests/" + req["id"] + "/attempts", headers=headers)
        assert r.status_code == 200 and len((await r.get_json())["data"]) == 1
        r = await client.get(url + "/" + b["id"] + "?ready=true", headers=headers)
        assert r.status_code == 400
        original = s.store.owner_id
        s.store.owner_id = new_id()
        try:
            r = await client.get(url + "/" + b["id"], headers=headers)
            assert r.status_code in (400, 404)
        finally:
            s.store.owner_id = original

    asyncio.run(check())


def test_owned_reconcile_deadline_survives_forward_wall_shift(setup, qualification_clock, monkeypatch):
    from types import SimpleNamespace
    import spl.personal.qualification_attempts12 as qm

    s, t, *_ = setup
    entity, _ = create(setup)
    q = s.qualification_attempts
    command(s, entity, "advance")
    before = copy.deepcopy(head(s, entity))
    stop, guard = q._guards[entity]
    assert before["state"] == "active" and q.get(entity)["attempt"]["limits"]["max_active_ms"] == 5000
    assert stop.wait_entered.wait(3) and stop.wait_deadline == before["active_deadline_mono"]
    monkeypatch.setattr(
        qm,
        "time",
        SimpleNamespace(time=lambda: qualification_clock.time() + 3600, monotonic=qualification_clock.monotonic),
    )
    command(s, entity, "reconcile")
    assert head(s, entity) == before and guard.is_alive()
    t.status = "exited"
    command(s, entity, "reconcile")
    assert head(s, entity)["state"] == "ended" and head(s, entity)["verdict"] == "PASS_CONTROLLED"
    command(s, entity, "finalize")
    assert head(s, entity)["state"] == "completed" and t.launches == 1 and t.deletes == 1
    assert head(s, entity)["active_deadline_mono"] == before["active_deadline_mono"]


@pytest.mark.parametrize("end", ["exited", "running"])
def test_owned_monotonic_expiry_survives_backward_wall_shift(setup, qualification_clock, monkeypatch, end):
    from threading import Event
    from types import SimpleNamespace
    import spl.personal.qualification_attempts12 as qm

    s, t, *_ = setup
    entity, _ = create(setup)
    q = s.qualification_attempts
    command(s, entity, "advance")
    before = copy.deepcopy(head(s, entity))
    stop, guard = q._guards[entity]
    assert stop.wait_entered.wait(3) and stop.wait_deadline == before["active_deadline_mono"]
    stop_ack = Event()
    original = t.request

    def wire(method, path, body, limit):
        result = original(method, path, body, limit)
        if path.endswith("/stop?t=1"):
            stop_ack.set()
        return result

    monkeypatch.setattr(t, "request", wire)
    monkeypatch.setattr(
        qm,
        "time",
        SimpleNamespace(time=lambda: qualification_clock.time() - 3600, monotonic=qualification_clock.monotonic),
    )
    t.fault = "surviving_descendant" if end == "running" else None
    qualification_clock.advance_ms(5001)
    assert stop_ack.wait(3)
    guard.join(3)
    assert not guard.is_alive() and q._guards[entity][1] is guard
    assert head(s, entity)["first_error"]["code"] == "deadline_exceeded"
    assert head(s, entity)["active_deadline_mono"] == before["active_deadline_mono"]
    with q.lock:
        command(s, entity, "reconcile")
    assert head(s, entity)["state"] == ("cancelled" if end == "exited" else "unknown_end")
    assert (s.host.linked(entity)["state"] == "released") == (end == "exited")
    assert sum(path.endswith("/stop?t=1") for _, path, _ in t.calls) == 1
    assert sum(path.endswith("/start") for _, path, _ in t.calls) == 1


def test_reconstructed_controller_preserves_wall_deadline_fallback(setup, qualification_clock, monkeypatch):
    from types import SimpleNamespace
    import spl.personal.qualification_attempts12 as qm

    s, t, *_ = setup
    entity, _ = create(setup)
    owner = s.qualification_attempts
    command(s, entity, "advance")
    before = copy.deepcopy(head(s, entity))
    recovered = qm.QualificationAttempts(s, test_runtime=owner.runtime)
    try:
        assert not recovered._guards
        monkeypatch.setattr(
            qm,
            "time",
            SimpleNamespace(time=lambda: qualification_clock.time() + 3600, monotonic=qualification_clock.monotonic),
        )
        t.status = "exited"
        recovered.reconcile(entity, dict(operation_id=new_id(), expected_revision=head(s, entity)["revision"]))
        h = head(s, entity)
        assert h["state"] == "ended" and h["first_error"]["code"] == "deadline_exceeded"
        assert h["active_deadline_mono"] == before["active_deadline_mono"]
        recovered.finalize(entity, dict(operation_id=new_id(), expected_revision=h["revision"]))
        assert head(s, entity)["state"] == "failed" and head(s, entity)["end"] and head(s, entity)["removed"]
        assert t.launches == 1 and t.deletes == 1
    finally:
        recovered.close()


def test_stopped_owned_guard_keeps_monotonic_deadline_after_wall_rollback(setup, qualification_clock, monkeypatch):
    from types import SimpleNamespace
    import spl.personal.qualification_attempts12 as qm

    s, t, *_ = setup
    entity, _ = create(setup)
    q = s.qualification_attempts
    command(s, entity, "advance")
    before = copy.deepcopy(head(s, entity))
    stop, guard = q._guards[entity]
    assert stop.wait_entered.wait(3)
    # The controller still owns this clock origin after its guard is stopped.
    stop.set()
    guard.join(3)
    assert not guard.is_alive()
    monkeypatch.setattr(
        qm,
        "time",
        SimpleNamespace(time=lambda: qualification_clock.time() - 3600, monotonic=qualification_clock.monotonic),
    )
    qualification_clock.advance_ms(5001)
    t.status = "exited"
    command(s, entity, "reconcile")
    h = head(s, entity)
    assert h["state"] == "ended" and h["first_error"]["code"] == "deadline_exceeded"
    assert h["active_deadline_mono"] == before["active_deadline_mono"]
    command(s, entity, "finalize")
    assert head(s, entity)["state"] == "failed" and head(s, entity)["end"] and head(s, entity)["removed"]
    assert t.launches == 1 and t.deletes == 1


def test_controlled_infrastructure_clock_is_coherent_finite_and_scoped(setup, monkeypatch):
    from .fixtures.qualification_clock import controlled_infrastructure_clock
    from spl.daemon import host_resources, admission11

    s, t, *_ = setup
    host = s.host
    before = (host_resources.time, admission11.time, host.sample, time.time, time.monotonic, time.sleep)
    demand = host_resources.tool_demand()
    with pytest.raises(RuntimeError, match="controlled setup failure"):
        with controlled_infrastructure_clock(host, monkeypatch) as clock:
            row = host.request(
                "controlled-setup-clock",
                new_id(),
                demand,
                consumer=dict(kind="controlled_clock_test", role="tool"),
                wait_seconds=1,
            )
            meta = json.loads(row["admission11"])
            assert row["state"] == "reserved" and row["wait_deadline"] == meta["deadline"] == clock.time() + 1
            assert meta["created_at"] == meta["admitted_at"] == host.sample(host.root)["sampled_at"] == clock.time()
            assert host.release(row["key"])
            sampler = host.sample

            def expires_before_decision(path):
                sample = sampler(path)
                clock.advance_ms(1001)
                return sample

            with monkeypatch.context() as scoped:
                scoped.setattr(host, "sample", expires_before_decision)
                row = host.request(
                    "controlled-setup-clock",
                    new_id(),
                    demand,
                    consumer=dict(kind="controlled_clock_test", role="tool"),
                    wait_seconds=1,
                )
            meta = json.loads(row["admission11"])
            receipt = row["admission_refusal"]
            assert row["state"] == "expired" and row["reason"] == "resource_wait_expired"
            assert (
                meta["deadline"] - meta["created_at"] == 1
                and meta["ended_at"] == meta["deadline"]
                and meta["admitted_at"] is None
            )
            assert row["no_start_proven"] == 1 and row["uncertainty"] is None
            assert 1 <= receipt["readings"]["assessed_at"] - receipt["readings"]["sampled_at"] < 5
            assert host_resources.time.monotonic is before[4] and host_resources.time.sleep is before[5]
            assert (time.time, time.monotonic, time.sleep) == before[3:]
            raise RuntimeError("controlled setup failure")
    assert (host_resources.time, admission11.time, host.sample, time.time, time.monotonic, time.sleep) == before
    assert not t.calls
