"""R70 regressions: real disposable SQLite + independently shaped wire, no payload."""

import json
import copy
import time
import struct
import hashlib
import pytest
from .test_qualification_attempts12 import (
    setup as setup,
    create,
    command,
    head,
    prepare,
    ControlledDocker,
    qualification_clock as qualification_clock,
)
from spl.personal import new_id, digest, PersonalError
from spl.personal.sandbox_adapter12 import DockerSandboxAdapter, BackendError


def finish(s, t, e):
    t.status = "exited"
    command(s, e, "reconcile")
    command(s, e, "finalize")


def pending(s):
    return s.store.pending_intent(s.store.owner_id, "admit")


def ledger(s):
    with s.store.transaction() as c:
        return [dict(r) for r in c.execute("SELECT * FROM action_ledger")]


def test_R70_01_sequential_and_admission_ack(setup):
    s, t, *_ = setup
    e, _ = create(setup)
    command(s, e, "advance")
    finish(s, t, e)
    assert head(s, e)["state"] == "completed" and pending(s) is None
    # Each created runtime has its own identity; no reused ccccc... fixture masking.
    e2, _ = create(setup)
    command(s, e2, "advance")
    assert head(s, e2)["state"] == "active"
    finish(s, t, e2)
    assert head(s, e)["container_id"] != head(s, e2)["container_id"] and pending(s) is None


class ProducerWire(ControlledDocker):
    """Producer fields are built from fixed contract/profile, not spec echo."""

    def __init__(self):
        super().__init__()
        self.image_env = []
        self.image_labels = {}
        self.warn = []
        self.drift = None
        self.image_extra = {}
        self.status = "created"

    def request(self, method, path, body, limit):
        p = path.removeprefix("/v1.47")
        if p == "/info":
            self.calls.append((method, path, body))
            return 200, json.dumps(
                dict(
                    ID=self.profile["daemon_id"],
                    ServerVersion="27.5.1",
                    OSType="linux",
                    Architecture="aarch64",
                    MemoryLimit=True,
                    SwapLimit=True,
                    CpuCfsQuota=True,
                    PidsLimit=True,
                )
            ).encode()
        if p.startswith("/images/"):
            self.calls.append((method, path, body))
            return 200, json.dumps(
                dict(
                    RepoDigests=[self.profile["image"]],
                    Config={
                        **dict(
                            Env=self.image_env or None, Labels=self.image_labels or None, Volumes=None, Healthcheck=None
                        ),
                        **self.image_extra,
                    },
                )
            ).encode()
        if p.startswith("/containers/create"):
            status, raw = super().request(method, path, body, limit)
            v = json.loads(raw)
            v["Warnings"] = self.warn
            return status, json.dumps(v).encode()
        if p.endswith("/start"):
            status, raw = super().request(method, path, body, limit)
            self.status = "running"
            return status, raw
        if p.endswith("/json"):
            status, raw = super().request(method, path, body, limit)
            if status != 200:
                return status, raw
            v = json.loads(raw)
            l = self.profile["limits"]
            cfg = v["Config"]
            cfg.update(
                User="65532:65532",
                WorkingDir="/output",
                Tty=False,
                OpenStdin=False,
                AttachStdout=False,
                AttachStderr=False,
                Env=self.image_env or None,
                Labels={**self.image_labels, **self.spec["Labels"]},
                Volumes=None,
                Healthcheck=None,
            )
            hc = v["HostConfig"]
            hc.update(
                CapAdd=None,
                Binds=None,
                VolumesFrom=None,
                Devices=None,
                DeviceRequests=None,
                PortBindings=None,
                ExtraHosts=None,
            )
            if self.profile.get("daemon_ulimits"):
                hc["Ulimits"] += self.profile["daemon_ulimits"]
            v["Mounts"] = [
                dict(
                    Type="volume",
                    Name=self.profile["input_volume"],
                    Destination="/inputs",
                    RW=False,
                    Driver="local",
                    Mode="z",
                    Propagation="",
                )
            ]
            if self.drift:
                self.drift(v)
            return status, json.dumps(v).encode()
        return super().request(method, path, body, limit)


def install_wire(st, wire):
    s, _, doc, suite, req, p, runtime = st
    wire.profile = p
    runtime.adapter = DockerSandboxAdapter(p, wire)
    return (s, wire, doc, suite, req, p, runtime)


def test_R70_02_lawful_producer_and_policy_owned_cleanup(setup):
    st = install_wire(setup, ProducerWire())
    s, t, *_ = st
    e, _ = create(st)
    command(s, e, "advance")
    assert head(s, e)["state"] == "active"
    command(s, e, "cancel")
    assert head(s, e)["state"] == "cancelled" and t.deletes == 1


@pytest.mark.parametrize("change", ["warning", "user", "tty", "mount", "volume", "health"])
def test_R70_03_policy_before_GO(setup, change):
    st = install_wire(setup, ProducerWire())
    s, t, *_ = st
    if change == "warning":
        t.warn = ["Your kernel does not support memory limit capabilities. Limitation discarded."]
    elif change == "volume":
        t.image_extra = {"Volumes": {"/unknown": {}}}
    elif change == "health":
        t.image_extra = {"Healthcheck": {"Test": ["CMD", "unsafe"]}}
    elif change == "user":
        t.drift = lambda v: v["Config"].__setitem__("User", "0:0")
    elif change == "tty":
        t.drift = lambda v: v["Config"].__setitem__("Tty", True)
    else:
        t.drift = lambda v: v["Mounts"].append(dict(Type="volume", Name="unexpected", Destination="/extra", RW=True))
    e, _ = create(st)
    command(s, e, "advance")
    assert not any(p.endswith("/start") for _, p, _ in t.calls)


def test_R70_04_infrastructure_retained_after_container(setup):
    s, t, *_ = setup
    e, _ = create(setup)
    command(s, e, "advance")
    finish(s, t, e)
    with s.host.transaction() as c:
        live = [
            json.loads(r[0])
            for r in c.execute(
                "SELECT demand FROM allocations WHERE state IN ('reserved','active','starting','quarantined')"
            )
        ]
    assert sum(d["disk_bytes"] for d in live) >= 1 << 30
    assert sum(d["loading_bytes"] for d in live) >= 64 << 20


@pytest.mark.parametrize("kind", ["empty", "partial", "malformed"])
def test_R70_05_missing_is_unknown_after_start(setup, kind):
    s, t, *_ = setup
    e, _ = create(setup)
    command(s, e, "advance")
    t.status = "exited"
    t.outputs = (
        b""
        if kind == "empty"
        else b"broken"
        if kind == "malformed"
        else lambda call, wire: {**wire, "cases": wire["cases"][:1]}
    )
    command(s, e, "reconcile")
    command(s, e, "finalize")
    h = head(s, e)
    assert h["state"] == "failed"
    missing = [o for o in h["outcomes"] if o["status"] not in {"PASS", "PASS_INPUT_VALIDATION_REJECTION"}]
    assert missing and all(o.get("payload_executed") is None and o["status"] == "RESULT_NOT_OBSERVED" for o in missing)


def test_R70_06_pipeline_metadata_blocker(setup, monkeypatch):
    s, t, *_ = setup
    # Actual metadata projection, candidate never imported: kind differs from pin.
    original = s.solutions._core

    def core(version):
        return {**original(version), "kind": "pipeline"}

    monkeypatch.setattr(s.solutions, "_core", core)
    e, _ = create(setup)
    h = head(s, e)
    assert h["state"] == "blocked" and h["reason"] == "unsupported_core_kind_pipeline" and not t.calls


def test_R70_07_expired_create_no_GO(setup, monkeypatch):
    s, t, *_ = setup
    e, _ = create(setup)
    original = t.request
    # Controlled clock jump, no real sleeping or system-clock alteration.
    import spl.personal.qualification_attempts12 as qm

    tick = [time.monotonic()]
    wall = [time.time()]
    monkeypatch.setattr(qm.time, "monotonic", lambda: tick[0])
    monkeypatch.setattr(qm.time, "time", lambda: wall[0])

    def wire(method, path, body, limit):
        result = original(method, path, body, limit)
        if "/containers/create?" in path:
            tick[0] += 6
            wall[0] += 6
            t.status = "created"
        return result

    t.request = wire
    command(s, e, "advance")
    assert not any(p.endswith("/start") for _, p, _ in t.calls)


class Crash71(BaseException):
    pass


@pytest.mark.parametrize(
    "point",
    [
        "record_intent",
        "admission_ack",
        "attempt12_after_registration",
        "attempt12_after_admission_action_settled",
        "attempt12_after_admission_intent_settled",
        "attempt12_after_admission_settlement",
        "attempt12_after_task_bound",
    ],
)
@pytest.mark.parametrize("crash", [False, True])
def test_R01_exact_recovery_at_each_commit(setup, point, crash, monkeypatch, qualification_clock):
    s, t, *_ = setup
    e, _ = create(setup)
    hit = []
    original = s.store.fault

    def fail(name):
        if name == point and not hit:
            hit.append(name)
            if crash:
                raise Crash71()
            raise OSError("owned71_fault")

    if point == "record_intent":
        old = s.store.register_operation

        def refuse(*args, **kw):
            fail(point)
            return old(*args, **kw)

        monkeypatch.setattr(s.store, "register_operation", refuse)
    s.store.fault = fail
    try:
        if crash:
            with pytest.raises(Crash71):
                command(s, e, "advance")
        else:
            command(s, e, "advance")
    finally:
        s.store.fault = original
    assert hit
    before = s.store.lookup_operation(
        s.store.owner_id,
        "admit",
        s.qualification_attempts.get(e)["attempt"]["task_key"],
        digest(head(s, e)["task_snapshot"]),
    )
    command(s, e, "reconcile")
    h = head(s, e)
    assert h["state"] == "failed" and pending(s) is None
    assert all(r["state"] == "charged" and r["actual_ms"] == 0 for r in ledger(s))
    after = s.store.lookup_operation(
        s.store.owner_id, "admit", s.qualification_attempts.get(e)["attempt"]["task_key"], digest(h["task_snapshot"])
    )
    if before["status"] == "accepted":
        assert before == after
    count = len(s.tasks())
    command(s, e, "reconcile")
    assert len(s.tasks()) == count and t.launches == 0
    e2, _ = create(setup)
    command(s, e2, "advance")
    assert head(s, e2)["state"] == "active"
    finish(s, t, e2)


@pytest.mark.parametrize("terminal", ["completed", "failed", "cancelled", "no_start"])
def test_R01_ordinary_owner_after_settled_attempt(setup, terminal):
    s, t, *_ = setup
    e, _ = create(setup)
    if terminal == "no_start":
        t.warn = True  # use mandatory warning via producer
    if terminal == "no_start":
        st = install_wire(setup, ProducerWire())
        s, t, *_ = st
        t.warn = ["discarded cap"]
    command(s, e, "advance")
    if terminal != "no_start":
        if terminal == "cancelled":
            command(s, e, "cancel")
        else:
            if terminal == "failed":
                t.outputs = b"bad"
            finish(s, t, e)
    assert head(s, e)["state"] in {"completed", "failed", "cancelled"} and pending(s) is None
    snap = copy.deepcopy(head(s, e)["task_snapshot"])
    snap["draft_id"] = new_id()
    snap.pop("summary_digest")
    snap["summary_digest"] = digest(snap)
    key = new_id()
    s.store.save_draft(
        dict(
            id=snap["draft_id"],
            installation_id=s.store.installation_id,
            owner_id=s.store.owner_id,
            project_id=s.store.project_id,
            revision=1,
            payload=snap["payload"],
            lineage=None,
            launch_summary_digest=snap["summary_digest"],
        ),
        expected_revision=0,
    )
    s.store.record_intent(s.store.owner_id, "admit", key, digest(snap), draft_id=snap["draft_id"], draft_revision=1)
    s.store.register_operation(s.store.owner_id, "admit", key, snap)
    ack = s.store.admit(s.store.owner_id, "admit", key, digest(snap), criteria=["ordinary owner"])
    assert ack["status"] == "accepted"
    s.store.settle_action(ack["task_id"], key, tokens=0, active_ms=0)
    s.store.settle_intent(
        s.store.owner_id, "admit", key, digest(snap), commit_id=ack["commit_id"], revision=ack["revision"]
    )


def test_R01_foreign_pending_preserved(setup):
    s, t, *_ = setup
    e, _ = create(setup)
    key = new_id()
    s.store.record_intent(s.store.owner_id, "admit", key, "a" * 64, draft_id=new_id(), draft_revision=1)
    old = pending(s)
    command(s, e, "advance")
    assert head(s, e)["state"] == "failed" and pending(s) == old and t.launches == 0


def test_R01_terminal_does_not_hide_pending(setup):
    s, t, *_ = setup
    e, _ = create(setup)
    command(s, e, "advance")
    h = head(s, e)
    s.qualification_attempts._event(e, "CONTROLLED_impossible_old_terminal", state="failed")
    with pytest.raises(PersonalError):
        command(s, e, "reconcile")
    assert any(r["state"] == "reserved" for r in ledger(s))


@pytest.mark.parametrize("default", ["env", "label", "ulimit", "full"])
def test_R02_bound_defaults_and_semantic_nil(setup, default):
    st = install_wire(setup, ProducerWire())
    s, t, doc, suite, req, p, runtime = st
    if default in {"env", "full"}:
        p["image_environment"] = ["PATH=/usr/local/bin:/usr/bin:/bin"]
        t.image_env = p["image_environment"]
    if default in {"label", "full"}:
        p["image_labels"] = {"org.opencontainers.image.title": "pinned"}
        t.image_labels = p["image_labels"]
    if default in {"ulimit", "full"}:
        p["daemon_ulimits"] = [dict(Name="nproc", Soft=64, Hard=64)]
    runtime.profile = copy.deepcopy(p)
    runtime.adapter.profile = copy.deepcopy(p)
    # New immutable desired request for the new explicit profile, same owner-fixed suite.
    # Existing parent profile binding cannot silently change: use a fresh generation.
    p["generation"] = new_id()
    runtime.profile = copy.deepcopy(p)
    runtime.adapter.profile = copy.deepcopy(p)
    runtime.bind_infrastructure(s.host)
    req = copy.deepcopy(req)
    req.update(
        id=new_id(),
        operation_id=new_id(),
        backend_intent=dict(kind="desired", family=runtime.adapter.family, profile_digest=digest(p)),
    )
    s.solution_qualification.create_request(req)
    st = (s, t, doc, suite, req, p, runtime)
    if default == "full":

        def producer(v):
            v["Config"].update(
                Hostname=v["Id"][:12],
                Domainname="",
                AttachStdin=False,
                StdinOnce=False,
                ArgsEscaped=False,
                StopSignal="",
                StopTimeout=None,
                Shell=None,
                ExposedPorts=None,
                OnBuild=None,
                NetworkDisabled=False,
                MacAddress="",
            )
            # Static producer shape, no specification-derived defaults.
            v["HostConfig"].update(
                ConsoleSize=[0, 0],
                RestartPolicy={"Name": "no", "MaximumRetryCount": 0},
                Runtime="runc",
                CpuCount=0,
                IOMaximumIOps=0,
                IOMaximumBandwidth=0,
                MaskedPaths=[
                    "/proc/asound",
                    "/proc/acpi",
                    "/proc/interrupts",
                    "/proc/kcore",
                    "/proc/keys",
                    "/proc/latency_stats",
                    "/proc/timer_list",
                    "/proc/timer_stats",
                    "/proc/sched_debug",
                    "/proc/scsi",
                    "/sys/firmware",
                    "/sys/devices/virtual/powercap",
                ],
                ReadonlyPaths=["/proc/bus", "/proc/fs", "/proc/irq", "/proc/sys", "/proc/sysrq-trigger"],
            )

        t.drift = producer
    e, _ = create(st)
    command(s, e, "advance")
    assert head(s, e)["state"] == "active"
    command(s, e, "cancel")
    assert head(s, e)["state"] == "cancelled"


@pytest.mark.parametrize(
    "field,value",
    [
        ("Env", False),
        ("Env", {}),
        ("Labels", []),
        ("Env", ["SECRET=notbound"]),
        ("Healthcheck", {"Test": ["CMD", "bad"]}),
    ],
)
def test_R02_unbound_image_defaults_no_create(setup, field, value):
    st = install_wire(setup, ProducerWire())
    s, t, *_ = st
    t.image_extra = {field: value}
    e, _ = create(st)
    command(s, e, "advance")
    assert t.launches == 0 and head(s, e)["state"] == "failed"


@pytest.mark.parametrize("change", ["warning", "user", "tty", "mount", "pause", "revoke", "cap", "deadline"])
def test_R03_created_refusal_cleans_without_GO(setup, change, monkeypatch):
    st = install_wire(setup, ProducerWire())
    s, t, *_ = st
    e, _ = create(st)
    if change == "warning":
        t.warn = ["discarded cap"]
    elif change in {"user", "tty", "mount"}:
        t.drift = lambda v: (
            v["Config"].__setitem__("User", "0")
            if change == "user"
            else v["Config"].__setitem__("Tty", True)
            if change == "tty"
            else v["Mounts"].append({"Type": "bind", "RW": True})
        )
    else:
        original = s.qualification_attempts._arm

        def arm(doc, cid):
            original(doc, cid)
            if change == "pause":
                s.host.mutate(
                    "lifecycle",
                    dict(
                        schema_version=1,
                        operation_id=new_id(),
                        expected_revision=s.host.lifecycle()["revision"],
                        action="pause",
                    ),
                )
            if change == "revoke":
                task = s.store.task(head(s, e)["task_id"])
                s.store.revoke(task["id"], expected_revision=task["revision"])
            if change == "cap":
                policy = s.host.policy()
                s.host.mutate(
                    "policy",
                    dict(
                        schema_version=1,
                        operation_id=new_id(),
                        expected_revision=policy["revision"],
                        limits=dict(policy["limits"], memory_cap_bytes=64 << 20),
                    ),
                )
            if change == "deadline":
                s.qualification_attempts._event(
                    e, "CONTROLLED_clock_expired", active_deadline_mono=time.monotonic() - 1
                )

        monkeypatch.setattr(s.qualification_attempts, "_arm", arm)
    command(s, e, "advance")
    h = head(s, e)
    assert not any(p.endswith("/start") for _, p, _ in t.calls) and t.deletes == 1 and h["removed"]
    assert h["state"] == "failed" and s.host.linked(e)["state"] == "released" and pending(s) is None
    assert all(r["state"] == "charged" and r["actual_ms"] == 0 for r in ledger(s))


@pytest.mark.parametrize("kind", ["process", "storage"])
def test_R04_parent_cannot_be_retired_by_child_paths(setup, kind):
    s, t, doc, suite, req, p, runtime = setup
    b = runtime.infrastructure
    key = b["keys"][kind]
    assert not s.host.release(key)
    s.host.cancel_wait(key)
    with s.host.cancel_unstarted_fence(key, p["generation"], b["scope"]) as ok:
        assert not ok
    with pytest.raises(PersonalError):
        with s.host.start_fence(key):
            pytest.fail("infrastructure is not execution authority")
    s.host.reconcile()
    with s.host.transaction() as c:
        assert c.execute("SELECT state FROM allocations WHERE key=?", (key,)).fetchone()[0] == "reserved"


@pytest.mark.parametrize("reconciled", [False, True])
def test_R04_shared_parent_split_end_unknown_and_cleanup(setup, reconciled):
    s, t, doc, suite, req, p, runtime = setup
    b = copy.deepcopy(runtime.infrastructure)
    runtime.bind_infrastructure(s.host)
    assert runtime.infrastructure == b
    for _ in range(2):
        e, _ = create(setup)
        command(s, e, "advance")
        finish(s, t, e)
    with s.host.transaction() as c:
        rows = list(c.execute("SELECT * FROM allocations WHERE scope=?", (b["scope"],)))
        assert len(rows) == 2 and all(r["state"] == "reserved" for r in rows)
    # Cover both exact interleavings. The shared authority mutex excludes only
    # an unrelated background reconcile between these addressed operations.
    with s.host.lock:
        runtime.infrastructure_end(s.host, unknown=True)
        if reconciled:
            s.host.reconcile()
        for key in b["keys"].values():
            assert not s.host.release(key)
        runtime.infrastructure_end(s.host, process_end=True)
        with s.host.transaction() as c:
            rows = list(
                c.execute("SELECT state,uncertainty FROM allocations WHERE scope=? ORDER BY seq", (b["scope"],))
            )
            assert [r["state"] for r in rows] == ["released", "quarantined" if reconciled else "reserved"]
            assert rows[1]["uncertainty"] == "infrastructure_end_unknown"
    runtime.infrastructure_end(s.host, storage_removed=True)
    runtime.infrastructure_end(s.host, process_end=True, storage_removed=True)
    with s.host.transaction() as c:
        assert (
            c.execute(
                "SELECT count(*) FROM physical_reconciliations WHERE allocation IN (?,?)", tuple(b["keys"].values())
            ).fetchone()[0]
            == 2
        )
    e, _ = create(setup)
    command(s, e, "advance")
    assert head(s, e)["state"] == "failed"


def records(t, e, s):
    call = json.loads(t.spec["Cmd"][1])
    out = []
    for i, case in enumerate(call["cases"]):
        out.extend(
            [
                dict(
                    protocol=2,
                    binding=call["binding"],
                    seq=2 * i + 1,
                    event="case_started",
                    case_id=case["id"],
                    status="started",
                    value=None,
                ),
                dict(
                    protocol=2,
                    binding=call["binding"],
                    seq=2 * i + 2,
                    event="case_result",
                    case_id=case["id"],
                    status="ok",
                    value={"text": "expected"},
                ),
            ]
        )
    out.append(
        dict(
            protocol=2,
            binding=call["binding"],
            seq=len(out) + 1,
            event="batch_end",
            case_id=None,
            status="complete",
            value=None,
        )
    )
    return out


def frame(raw):
    return b"\x01\0\0\0" + struct.pack(">I", len(raw)) + raw


@pytest.mark.parametrize("tail", ["malformed", "truncated", "started", "empty", "foreign", "duplicate", "changed"])
def test_R05_prefix_survives_late_stream_failure(setup, tail):
    s, t, *_ = setup
    e, _ = create(setup)
    command(s, e, "advance")
    t.status = "exited"
    rs = records(t, e, s)
    raw = b"".join(json.dumps(r).encode() + b"\n" for r in rs[:2])
    if tail == "malformed":
        raw += b"broken\n"
    if tail == "truncated":
        raw += json.dumps(rs[2]).encode()[:40]
    if tail == "started":
        raw += json.dumps(rs[2]).encode() + b"\n"
    if tail == "foreign":
        rs[2]["binding"]["nonce"] = new_id()
        raw += json.dumps(rs[2]).encode() + b"\n"
    if tail in {"duplicate", "changed"}:
        if tail == "changed":
            rs[1]["value"] = {"text": "changed"}
        raw += json.dumps(rs[1]).encode() + b"\n"
    t.outputs = frame(raw)
    command(s, e, "reconcile")
    command(s, e, "finalize")
    h = head(s, e)
    assert h["state"] == "failed" and any(r["status"] == "PASS" for r in h["outcomes"])
    second = next(o for o in h["outcomes"] if o["id"] == rs[2]["case_id"])
    assert second["payload_executed"] is None
    assert second["status"] == ("DISPATCH_OBSERVED_RESULT_UNKNOWN" if tail == "started" else "RESULT_NOT_OBSERVED")


def test_R05_crash_after_prefix_then_reopen(setup):
    s, t, doc, suite, req, p, runtime = setup
    e, _ = create(setup)
    command(s, e, "advance")
    t.status = "exited"
    old = s.store.fault
    count = []

    def fault(point):
        if point == "attempt12_after_case_receipt":
            count.append(point)
            if len(count) == 2:
                raise Crash71()

    s.store.fault = fault
    with pytest.raises(Crash71):
        command(s, e, "reconcile")
    s.store.fault = old
    prefix = copy.deepcopy(head(s, e)["outcomes"])
    assert any(r["status"] == "PASS" for r in prefix)
    from spl.personal.local_service import LocalService

    home = s.store.home
    ids = (s.store.installation_id, s.store.project_id, s.store.owner_id)
    s.close()
    again = LocalService(home, ids, reserve_bytes=0, task_executor=False, qualification_test_runtime=runtime)
    try:
        command(again, e, "reconcile")
        command(again, e, "finalize")
        assert head(again, e)["state"] == "completed" and len(head(again, e)["case_receipts"]) == 5
    finally:
        again.close()


def test_R06_real_pipeline_metadata_before_effects(setup):
    s, t, doc, suite, req, p, runtime = setup
    s.registry.store.register_object(
        "pipeline71",
        "pipeline71",
        "controlled12",
        yaml_text="- !DPipeline\n  name: pipeline71\n  nodes:\n  - !DNodeFunction\n    uuid: 11111111-1111-4111-8111-111111111111\n    func: lexical71\n  links: []\n  aliases: []\n- !DFunction\n  name: lexical71\n  inputs: []\n  outputs: [{name: default, type: int}]\n  body: return 17\n",
    )
    cores = s.solutions.options()["core_refs"]
    pipe = next(r for r in cores if r["kind"] == "pipeline")
    assert s.solutions._core(pipe["version_id"])["kind"] == "pipeline"
    manifest = copy.deepcopy(doc["manifest"])
    manifest.pop("solution", None)
    manifest["core_refs"] = [pipe["pin"]]
    doc2 = s.solutions.save(dict(operation_id=new_id(), id=new_id(), expected_revision=0, manifest=manifest))[
        "manifest"
    ]
    ref = dict(id=doc2["solution"]["id"], revision=1, digest=doc2["digest"])
    suite2 = s.solution_qualification.save_suite(
        dict(
            operation_id=new_id(),
            id=new_id(),
            expected_revision=0,
            solution_ref=ref,
            cases=[
                dict(
                    id=new_id(),
                    name="no payload",
                    input={"text": "one"},
                    expected=dict(kind="success", output={"text": "expected"}),
                )
            ],
        )
    )
    # Metadata-only producer, existing profile exact manifest must match.
    p = copy.deepcopy(p)
    p.update(generation=new_id(), manifest_digest=doc2["digest"])
    runtime.profile = p
    runtime.adapter.profile = copy.deepcopy(p)
    runtime.bind_infrastructure(s.host)
    req2 = dict(
        operation_id=new_id(),
        id=new_id(),
        solution_ref=ref,
        suite_ref={k: suite2[k] for k in ("id", "revision", "digest")},
        backend_intent=dict(kind="desired", family=runtime.adapter.family, profile_digest=digest(p)),
        planned_resources=req["planned_resources"],
    )
    s.solution_qualification.create_request(req2)
    e, _ = create((s, t, doc2, suite2, req2, p, runtime))
    assert head(s, e)["reason"] == "unsupported_core_kind_pipeline" and not t.calls and not s.registry.store.list_runs()


def test_R07_delayed_start_commits_after_deadline_no_second_GO(setup, monkeypatch):
    import threading

    s, t, *_ = setup
    e, _ = create(setup)
    q = s.qualification_attempts
    original = t.request
    observed = []

    def request(method, path, body, limit):
        if path.endswith("/start"):
            # Deadline event executes on its own thread while advance owns service.lock.
            th = threading.Thread(
                target=lambda: (q._deadline_stop(q.get(e)["attempt"], t.cid), observed.append("checked"))
            )
            th.start()
            th.join(3)
            assert not th.is_alive() and observed == ["checked"]
            assert head(s, e).get("stop_sent") is not True and not head(s, e)["end"]
            # The in-flight start now really commits: ACK is late but cannot escape stop.
        return original(method, path, body, limit)

    t.request = request
    command(s, e, "advance")
    h = head(s, e)
    assert h["state"] == "cancelled" and h["end"] and t.deletes == 1
    assert (
        sum(path.endswith("/start") for _, path, _ in t.calls) == 1
        and sum(path.endswith("/stop?t=1") for _, path, _ in t.calls) == 1
    )
    q.check_deadlines()
    assert sum(path.endswith("/stop?t=1") for _, path, _ in t.calls) == 1


@pytest.mark.parametrize("delete", ["cleanup_before", "cleanup_after"])
def test_R03_R07_created_expired_lost_DELETE_retains_hold(setup, delete, monkeypatch):
    s, t, *_ = setup
    e, _ = create(setup)
    old = s.qualification_attempts._arm

    def arm(doc, cid):
        old(doc, cid)
        t.fault = delete
        s.qualification_attempts._event(e, "CONTROLLED_expiry", active_deadline_mono=time.monotonic() - 1)

    monkeypatch.setattr(s.qualification_attempts, "_arm", arm)
    command(s, e, "advance")
    assert head(s, e)["state"] == "unknown_end" and t.deletes == 1 and s.host.linked(e)["state"] != "released"
    command(s, e, "reconcile")
    assert t.deletes == 1
    if delete == "cleanup_after":
        assert head(s, e)["state"] == "failed" and s.host.linked(e)["state"] == "released"
    else:
        assert head(s, e)["state"] == "unknown_end" and s.host.linked(e)["state"] != "released"


@pytest.mark.parametrize("fact", ["missing_parent", "unknown_parent", "missing_storage"])
def test_R04_unavailable_parent_no_preflight(setup, fact):
    s, t, doc, suite, req, p, runtime = setup
    b = runtime.infrastructure
    if fact == "missing_parent":
        runtime.infrastructure = None
    elif fact == "unknown_parent":
        runtime.infrastructure_end(s.host, unknown=True)
    else:
        # Controlled simulation of interrupted binding: original journal row retained,
        # exact binding references a different/missing key; never erase real history.
        runtime.infrastructure = copy.deepcopy(b)
        runtime.infrastructure["keys"]["storage"] = "sandbox12infra:missing"
    e, _ = create(setup)
    if head(s, e)["state"] == "queued":
        command(s, e, "advance")
    assert head(s, e)["state"] in {"blocked", "failed"} and not t.calls


def test_R04_partial_parent_bind_can_end_without_losing_charge(setup, monkeypatch):
    from spl.personal.sandbox_lease12 import infrastructure_bind
    from spl.personal.qualification_attempts12 import ControlledQualificationRuntime

    s, t, doc, suite, req, p, runtime = setup
    p = copy.deepcopy(p)
    p["generation"] = new_id()
    other = ControlledQualificationRuntime(DockerSandboxAdapter(p, t), s.store.installation_id, s.store.owner_id)
    request = s.host.request

    def fail(scope, key, *args, **kw):
        if key.endswith(":storage"):
            raise BackendError("CONTROLLED_storage_admission_failed")
        return request(scope, key, *args, **kw)

    monkeypatch.setattr(s.host, "request", fail)
    with pytest.raises(BackendError):
        other.bind_infrastructure(s.host)
    binding = other.infrastructure
    assert binding and not s.host.release(binding["keys"]["process"])
    other.infrastructure_end(s.host, process_end=True)
    with s.host.transaction() as c:
        assert (
            c.execute("SELECT state FROM allocations WHERE key=?", (binding["keys"]["process"],)).fetchone()[0]
            == "released"
        )


def test_R04_end_rejects_live_child_and_invalid_facts(setup):
    s, t, doc, suite, req, p, runtime = setup
    e, _ = create(setup)
    command(s, e, "advance")
    with pytest.raises(BackendError):
        runtime.infrastructure_end(s.host, process_end=True)
    with pytest.raises(BackendError):
        runtime.infrastructure_end(s.host, storage_removed=True)
    with pytest.raises(BackendError):
        runtime.infrastructure_end(s.host, process_end=1)
    finish(s, t, e)
    with pytest.raises(BackendError):
        runtime.infrastructure_end(s.host, storage_removed=True)
    runtime.infrastructure_end(s.host, process_end=True)
    runtime.infrastructure_end(s.host, storage_removed=True)


def test_R04_existing_Host_demand_guards_preserved(setup):
    from spl.daemon.host_resources import validate

    s, t, doc, suite, req, p, runtime = setup
    with s.host.transaction() as c:
        d = json.loads(
            c.execute(
                "SELECT demand FROM allocations WHERE key=?", (runtime.infrastructure["keys"]["storage"],)
            ).fetchone()[0]
        )
    assert d["resource_class"] == "retained_storage" and validate("demand", d) == d
    for patch in (
        {"processes": 1},
        {"cpu_millicores": 1},
        {"loading_bytes": 1},
        {"disk_bytes": 0},
        {"resource_class": "tool"},
    ):
        with pytest.raises(PersonalError):
            validate("demand", dict(d, **patch))


@pytest.mark.parametrize("field", ["PidsLimit", "MemoryLimit", "SwapLimit", "CpuCfsQuota"])
def test_R03_missing_runtime_caps_no_create(setup, field):
    st = install_wire(setup, ProducerWire())
    s, t, *_ = st
    old = t.request

    def wire(method, path, body, limit):
        status, raw = old(method, path, body, limit)
        if path.endswith("/info"):
            v = json.loads(raw)
            v[field] = False
            raw = json.dumps(v).encode()
        return status, raw

    t.request = wire
    e, _ = create(st)
    command(s, e, "advance")
    assert t.launches == 0 and head(s, e)["first_error"]["code"] == "mandatory_runtime_capability_unavailable"


@pytest.mark.parametrize("effect", ["own_policy", "foreign"])
def test_R02_cancel_running_ownership_separate_from_policy(setup, effect):
    s, t, *_ = setup
    e, _ = create(setup)
    command(s, e, "advance")
    if effect == "own_policy":
        t.spec["HostConfig"]["NetworkMode"] = "host"
    else:
        t.spec["Labels"]["splime.q12.nonce"] = new_id()
    command(s, e, "cancel")
    stops = sum(path.endswith("/stop?t=1") for _, path, _ in t.calls)
    if effect == "own_policy":
        assert stops == 1 and t.deletes == 1 and head(s, e)["state"] == "cancelled"
    else:
        assert stops == 0 and t.deletes == 0 and head(s, e)["state"] == "unknown_cancel"


def test_R07_slow_preflight_start0_no_Task(setup, monkeypatch):
    import spl.personal.qualification_attempts12 as qm

    s, t, *_ = setup
    e, _ = create(setup)
    tick = [time.monotonic()]
    monkeypatch.setattr(qm.time, "monotonic", lambda: tick[0])
    old = t.request

    def wire(method, path, body, limit):
        result = old(method, path, body, limit)
        if "/volumes/" in path:
            tick[0] += 6
        return result

    t.request = wire
    command(s, e, "advance")
    assert head(s, e)["state"] == "failed" and t.launches == 0 and not s.tasks()


def test_R07_watchdog_armed_before_GO_immutable_Cmd(setup):
    s, t, *_ = setup
    e, _ = create(setup)
    old = t.request
    seen = []

    def wire(method, path, body, limit):
        if path.endswith("/start"):
            h = head(s, e)
            assert h["watchdog"]["binding"] == s.qualification_attempts.runtime.adapter.binding(
                s.qualification_attempts.get(e)["attempt"]
            )
            assert (
                h["watchdog"]["deadline_mono"] == h["active_deadline_mono"]
                and s.qualification_attempts._guards[e][1].is_alive()
            )
            seen.append(copy.deepcopy(t.spec["Cmd"]))
        return old(method, path, body, limit)

    t.request = wire
    command(s, e, "advance")
    assert len(seen) == 1 and seen[0] == t.spec["Cmd"]
    finish(s, t, e)


@pytest.mark.parametrize(
    "patch",
    [
        {"image_environment": ["PATH=/usr/bin", "PATH=/other"]},
        {"daemon_ulimits": [{"Name": "nproc", "Soft": 10, "Hard": 2}]},
        {"daemon_ulimits": [{"Name": "nproc", "Soft": 2, "Hard": 2}] * 2},
    ],
)
def test_R02_ambiguous_prepared_defaults_refused(setup, patch):
    from spl.personal.sandbox_adapter12 import checked_profile

    p = copy.deepcopy(setup[5])
    p.update(patch)
    with pytest.raises(PersonalError):
        checked_profile(p)


def test_R04_unrelated_Host_no_start_release_preserved(setup):
    s, t, doc, suite, req, p, runtime = setup
    with s.host.transaction() as c:
        d = json.loads(
            c.execute(
                "SELECT demand FROM allocations WHERE key=?", (runtime.infrastructure["keys"]["process"],)
            ).fetchone()[0]
        )
    key = "unrelated71:" + new_id()
    row = s.host.request("test71", key, d, consumer=dict(kind="ordinary_tool", role="tool"))
    assert row["state"] == "reserved" and s.host.release(key)
