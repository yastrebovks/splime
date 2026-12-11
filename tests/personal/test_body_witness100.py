"""Production SDK -> HTTP Handler -> Authority -> live-root reader -> parser.

Only external Engine/proc/kernel records are fixtures. This is software contract
coverage, not evidence of Linux tmpfs visibility or an actual Task execution.
"""

import copy
import json
import os
import stat
import sys
import threading
import time
import tempfile
import errno
from pathlib import Path
from types import SimpleNamespace

import pytest
from spl.personal import body_witness100 as bw, solution_watchdog85 as wd, solution_registration85 as reg
from spl.personal.solution_runtime85 import SolutionWatchdog, _EndOnlyWatchdog95
from spl.personal.qualification_actual81 import WatchdogTransport
from spl.personal.sandbox_adapter12 import BackendError

UUID = "01a1f042-ac81-7091-af8f-38c8966830e2"


def inputs():
    ex = dict(task_id=UUID, attempt_digest="d" * 64, case_id=UUID, source_sha256="e" * 64, n=7, nonce=UUID)
    binding = dict(
        attempt_id=UUID,
        nonce=UUID,
        request_digest="1" * 64,
        manifest_digest="2" * 64,
        suite_digest="3" * 64,
        profile_digest="4" * 64,
        generation=UUID,
    )
    r = dict(
        solution_ref=dict(id=UUID, revision=2, digest="2" * 64),
        installation_id=UUID,
        owner_id=UUID,
        manifest_digest="2" * 64,
        core_ref=dict(version_id="f" * 32),
        source_sha256="e" * 64,
        dependency_digests=[],
        input_volume="splime-q12-" + "2" * 64,
        files={"bundle.json": dict(bytes=1, sha256="5" * 64), "f" * 32 + ".yaml": dict(bytes=1, sha256="6" * 64)},
        bundle_digest="7" * 64,
    )
    r["digest"] = reg.digest(r)
    r["input_names"] = {n: n for n in r["files"]}
    registrations = dict(schema_version=1, kind="TRUSTED_OFFLINE_SOLUTION_INPUTS85", registrations=[r])
    reg.checked(registrations)
    cfg = dict(
        cgroup_identity=dict(dev=1, ino=20),
        boot_id=UUID,
        source_sha256="c" * 64,
        scope="SOLUTION_RUNTIME85",
        solutions85=registrations,
        solutions85_digest=reg.digest(registrations),
        profile_generation=UUID,
        image="sha256:" + "8" * 64,
        cgroup="/sys/fs/cgroup/owned.slice",
    )
    request = dict(
        protocol=2,
        binding=binding,
        core_refs=[r["core_ref"]],
        cases=[dict(id=UUID, input=dict(n=7))],
        deadline_ms=20000,
    )
    raw = dict(
        Id="a" * 64,
        Image=cfg["image"],
        State=dict(Running=True, Pid=101, Status="running", Dead=False),
        Config=dict(
            Labels=dict(
                **{"splime.q12." + k: str(v) for k, v in binding.items()}, **{"splime.sol85.registration": r["digest"]}
            ),
            User="65532:65532",
            WorkingDir="/output",
            Entrypoint=["/opt/python/bin/python3.13", "-I", "-B", "-m", "spl.personal.solution_guest85"],
            Cmd=["--request-json", json.dumps(request)],
        ),
        HostConfig=dict(
            Mounts=[
                dict(
                    Type="volume",
                    Source=r["input_volume"],
                    Target="/inputs",
                    ReadOnly=True,
                    VolumeOptions=dict(NoCopy=True),
                )
            ],
            CgroupParent="splime-qualification12.slice",
            Memory=268435456,
            MemorySwap=268435456,
            PidsLimit=16,
            CpuQuota=50000,
            NetworkMode="none",
            ReadonlyRootfs=True,
        ),
    )
    current = dict(
        binding=binding,
        container_id=raw["Id"],
        start_count=1,
        go_returned=True,
        launch_closed=False,
        deadline_mono=time.monotonic() + 24,
        start_intent_mono=time.monotonic() - 1,
    )
    return ex, binding, cfg, raw, current


class Kernel:
    def __init__(self, ex):
        self.ex = ex
        self.fds = {}
        self.closed = []
        self.next = 10
        self.missing = False
        self.ended = False
        self.reused = False
        self.replaced = False
        self.proc_reads = 0
        self.bad = None
        self.data = json.dumps(
            dict(kind="SPLIME_CORE_BODY96", n=7, nonce=UUID, pid=3, entered_mono_ns=time.monotonic_ns())
        ).encode()

    def __getattr__(self, k):
        return getattr(os, k)

    def alloc(self, key):
        self.next += 1
        self.fds[self.next] = [key, 0]
        return self.next

    def open(self, path, flags, *, dir_fd=None):
        p = str(path)
        if dir_fd is not None:
            p = self.fds[dir_fd][0] + "/" + p
        allowed = {
            "/proc/101/root",
            "/proc/101/root/output",
            "/proc/101/root/output/splime-body96-7.json",
            "/sys/fs/cgroup/owned.slice/cid",
            "/sys/fs/cgroup/owned.slice/cid/cgroup.procs",
        }
        for pid in (101, 102, 103):
            allowed.update("/proc/" + str(pid) + "/" + n for n in ("stat", "status", "cgroup", "cmdline"))
        assert p in allowed, ("unbounded_read", p)
        if self.missing and p.endswith(".json"):
            raise FileNotFoundError(2, "fixture")
        if self.bad == "symlink" and p.endswith(".json"):
            raise OSError(errno.ELOOP, "fixture")
        return self.alloc(p)

    def read(self, fd, n):
        path, pos = self.fds[fd]
        if path.endswith(".json"):
            data = self.data
        elif path.endswith("/cgroup.procs"):
            data = b"101\n102\n103\n"
        elif path.endswith("/cgroup"):
            data = b"0::/owned.slice/cid\n"
        elif path.endswith("/stat"):
            self.proc_reads += 1
            pid = int(path.split("/")[2])
            fields = (
                ["S", str(pid - 1 if pid != 101 else 1)]
                + ["0"] * 17
                + [str(200 + pid + (1 if self.reused and self.proc_reads > 3 else 0))]
            )
            data = (str(pid) + " (worker) " + " ".join(fields)).encode()
        elif path.endswith("/status"):
            pid = int(path.split("/")[2])
            data = f"NSpid:\t{pid} {pid - 100}\nUid:\t65532 65532 65532 65532\nGid:\t65532 65532 65532 65532\n".encode()
        else:
            pid = int(path.split("/")[2])
            base = "/output/" + UUID
            a = (
                [
                    "/opt/python/bin/python3.13",
                    "-I",
                    "-B",
                    "-m",
                    "spl.daemon.worker",
                    "--object-yaml",
                    "/inputs/" + "f" * 32 + ".yaml",
                    "--entrypoint",
                    "solve",
                    "--input",
                    base + "/input.json",
                    "--result",
                    base + "/result.json",
                    "--artifacts-dir",
                    base + "/artifacts",
                    "--env-spec",
                    base + "/env.json",
                    "--remote-signatures",
                    base + "/remote.json",
                    "--daemon-url",
                    "http://127.0.0.1:0",
                ]
                if pid == 103
                else ["/sbin/tini"]
                if pid == 101
                else inputs()[3]["Config"]["Entrypoint"] + inputs()[3]["Config"]["Cmd"]
            )
            data = ("\0".join(a) + "\0").encode()
        out = data[pos : pos + n]
        self.fds[fd][1] += len(out)
        return out

    def info(self, key):
        isfile = key.endswith(".json")
        uid = 65532 if key.endswith("/output") or isfile or key.endswith("/cwd") else 0
        return SimpleNamespace(
            st_dev=1,
            st_ino=30 if key.endswith("/output") or key.endswith("/cwd") else 40 if isfile else 20,
            st_uid=uid,
            st_gid=uid,
            st_nlink=1,
            st_size=len(self.data) if isfile else 0,
            st_mtime_ns=1,
            st_ctime_ns=1,
            st_mode=stat.S_IFREG | 0o600 if isfile else stat.S_IFDIR | 0o700,
        )

    def stat(self, path, *, dir_fd=None, follow_symlinks=True):
        p = str(path)
        if dir_fd is not None:
            p = self.fds[dir_fd][0] + "/" + p
        if "/ns/" in p:
            return SimpleNamespace(st_ino=11 if p.endswith("/pid") else 12)
        st = self.info(p)
        if self.replaced and p.endswith(".json"):
            st.st_ino += 1
        return st

    def fstat(self, fd):
        return self.info(self.fds[fd][0])

    def pidfd_open(self, pid):
        return self.alloc("pidfd:" + str(pid))

    def close(self, fd):
        self.closed.append(fd)
        del self.fds[fd]

    def poll(self):
        kernel = self

        class Poll:
            def register(self, *args):
                pass

            def poll(self, *args):
                return [(1, 1)] if kernel.ended else []

        return Poll()


@pytest.fixture
def chain(tmp_path, monkeypatch):
    ex, binding, cfg, raw, current = inputs()
    kernel = Kernel(ex)
    monkeypatch.setattr(bw, "os", kernel)
    monkeypatch.setattr(bw, "select", SimpleNamespace(poll=kernel.poll, POLLIN=1))
    monkeypatch.setitem(sys.modules, "body_witness100", bw)
    monkeypatch.setitem(sys.modules, "solution_registration85", reg)
    authority = wd.Authority.__new__(wd.Authority)
    authority.cfg = cfg
    authority.current = current
    authority.lock = threading.RLock()
    authority.view = lambda: pytest.fail("body must not write or establish END")
    authority.save = lambda: pytest.fail("body must not save")
    calls = []
    hooks = []

    def engine(method, path, body=None, *, deadline=None):
        assert method == "GET" and path == "/containers/" + "a" * 64 + "/json" and body is None and deadline is not None
        calls.append(path)
        if hooks:
            hooks.pop(0)(raw)
        return copy.deepcopy(raw)

    monkeypatch.setattr(wd, "engine", engine)
    temporary = tempfile.TemporaryDirectory(prefix="b100-", dir=Path("/tmp").resolve())
    prefix = Path(temporary.name)
    prefix.chmod(0o700)
    authority.fd = os.open(prefix, os.O_RDONLY | os.O_DIRECTORY)
    st = os.fstat(authority.fd)
    cfg["cgroup_identity"] = dict(dev=st.st_dev, ino=st.st_ino)
    server = wd.Server(str(prefix / "watchdog81.sock"), wd.Handler)
    server.authority = authority
    os.chmod(prefix / "watchdog81.sock", 0o600)
    thread = threading.Thread(target=server.serve_forever, kwargs=dict(poll_interval=0.01))
    thread.start()
    client = SolutionWatchdog(prefix)
    client.deadline = time.monotonic() + 8
    value = SimpleNamespace(
        ex=ex,
        binding=binding,
        cfg=cfg,
        raw=raw,
        current=current,
        kernel=kernel,
        authority=authority,
        client=client,
        calls=calls,
        hooks=hooks,
    )
    value.context = dict(
        registration_digest=cfg["solutions85"]["registrations"][0]["digest"],
        core_version_id="f" * 32,
        cgroup=cfg["cgroup"],
        deadline_ms=20000,
        boot_id=UUID,
        watchdog_source="c" * 64,
        cgroup_identity=cfg["cgroup_identity"],
    )
    value.call = lambda **kw: client.call(
        "body100",
        kw.pop("binding", binding),
        kw.pop("cid", "a" * 64),
        body_witness=kw.pop("ex", ex),
        budget_ms=kw.pop("budget_ms", 1500),
        body_context=value.context,
        **kw,
    )
    yield value
    server.shutdown()
    server.server_close()
    thread.join(1)
    os.close(authority.fd)
    temporary.cleanup()
    assert not thread.is_alive() and not kernel.fds


def test_production_chain_and_only_two_readonly_inspects(chain):
    out = chain.call()
    w = out["body_witness"]
    assert w["status"] == "LIVE_BODY" and w["proof"]["worker"]["pid"] == 103
    assert len(chain.calls) == 2 and "end_proof" not in out and "start_count" not in out
    assert chain.current == inputs()[4] or set(chain.current) == {
        "binding",
        "container_id",
        "start_count",
        "go_returned",
        "launch_closed",
        "deadline_mono",
        "start_intent_mono",
    }


@pytest.mark.parametrize(
    "kind,expected",
    [
        ("missing", "NOT_YET_PUBLISHED"),
        ("nonce", "IDENTITY_MISMATCH"),
        ("source", "IDENTITY_MISMATCH"),
        ("malformed", "INVALID_DATA"),
        ("deep_json", "INVALID_DATA"),
        ("oversized", "INVALID_DATA"),
        ("ended", "IDENTITY_MISMATCH"),
        ("reused", "IDENTITY_MISMATCH"),
        ("replaced", "IDENTITY_MISMATCH"),
        ("symlink", "IDENTITY_MISMATCH"),
        ("wrong_case", "IDENTITY_MISMATCH"),
        ("wrong_cid", "IDENTITY_MISMATCH"),
        ("ended_current", "ATTEMPT_ENDED"),
        ("engine_pid_after", "IDENTITY_MISMATCH"),
        ("engine_ended_after", "ATTEMPT_ENDED"),
        ("transport", "READ_UNAVAILABLE"),
    ],
)
def test_adjacent_refusals(chain, kind, expected):
    kw = {}
    if kind == "missing":
        chain.kernel.missing = True
    if kind == "nonce":
        kw["ex"] = dict(chain.ex, nonce="11" + UUID[2:])
    if kind == "source":
        kw["ex"] = dict(chain.ex, source_sha256="c" * 64)
    if kind == "malformed":
        chain.kernel.data = b"{"
    if kind == "deep_json":
        chain.kernel.data = b"[" * 1000 + b"0" + b"]" * 1000
    if kind == "oversized":
        chain.kernel.data = b"x" * 2049
    if kind == "ended":
        chain.kernel.ended = True
    if kind == "reused":
        chain.kernel.reused = True
    if kind == "replaced":
        chain.kernel.replaced = True
    if kind == "symlink":
        chain.kernel.bad = "symlink"
    if kind == "wrong_case":
        kw["ex"] = dict(chain.ex, case_id="11" + UUID[2:])
    if kind == "wrong_cid":
        kw["cid"] = "b" * 64
    if kind == "ended_current":
        chain.current["launch_closed"] = True
    if kind == "engine_pid_after":
        chain.hooks.extend([lambda raw: None, lambda raw: raw["State"].update(Pid=104)])
    if kind == "engine_ended_after":
        chain.hooks.extend([lambda raw: None, lambda raw: raw["State"].update(Running=False)])
    if kind == "transport":
        chain.hooks.append(lambda raw: (_ for _ in ()).throw(ConnectionError()))
    out = chain.call(**kw)
    assert out["body_witness"]["status"] == expected and out["body_witness"]["proof"] is None


def test_missing_marker_with_identity_loss_is_not_absence(chain):
    chain.kernel.missing = True
    chain.kernel.ended = True
    assert chain.call()["body_witness"]["status"] == "IDENTITY_MISMATCH"


def test_closed_paths_and_legacy_protocols(chain):
    with pytest.raises(BackendError):
        chain.client.call(
            "body100", chain.binding, "a" * 64, body_witness=dict(chain.ex, path="/etc/passwd"), budget_ms=1500
        )
    with pytest.raises(BackendError):
        WatchdogTransport(chain.client.prefix).call("body100", chain.binding, "a" * 64)
    c = _EndOnlyWatchdog95(chain.client.prefix, chain.binding, "a" * 64)
    c.deadline = time.monotonic() + 1
    with pytest.raises(BackendError):
        c.call("body100", chain.binding, "a" * 64, body_witness=chain.ex, budget_ms=500)
    with pytest.raises(BackendError):
        chain.client.call("go", chain.binding, "a" * 64, body_witness=chain.ex)
    assert not chain.calls


def test_common_deadline_and_timed_lock(chain):
    chain.hooks.append(lambda raw: time.sleep(0.03))
    with pytest.raises(BackendError):
        chain.call(budget_ms=10)
    chain.client.deadline = time.monotonic() - 1
    with pytest.raises(BackendError):
        chain.call()


def test_parser_rejects_task_attempt_cid_nonce_source_and_authority_additions(chain):
    out = chain.call()
    for key in ("task_id", "attempt_digest", "nonce", "source_sha256"):
        changed = dict(chain.ex)
        changed[key] = "b" * 64 if key.endswith("digest") or key == "source_sha256" else "11" + UUID[2:]
        with pytest.raises(bw.Refused):
            bw.validate(out, binding=chain.binding, cid="a" * 64, ex=changed, context=chain.context)
    with pytest.raises(bw.Refused):
        bw.validate(out, binding=chain.binding, cid="b" * 64, ex=chain.ex, context=chain.context)
    for key in ("end_proof", "go_returned"):
        changed = dict(out, **{key: True})
        with pytest.raises(bw.Refused):
            bw.validate(changed, binding=chain.binding, cid="a" * 64, ex=chain.ex, context=chain.context)


def test_legacy_probe_source_guard_unchanged():
    from spl.personal.qualification_readiness83 import observe

    with pytest.raises(RuntimeError, match="readiness83_source"):
        # import uses standalone preparation namespace, supplied by test only.
        from spl.personal import qualification_probe83
        from unittest.mock import patch

        with patch.dict(sys.modules, qualification_probe83=qualification_probe83):
            observe(dict(core_source_sha256="b" * 64), {}, {})


def test_closed_parser_rejects_impossible_and_incomplete_live_receipts(chain):
    out = chain.call()
    mutations = [
        lambda p: p.pop("marker_identity"),
        lambda p: p.update(registration_digest="f" * 64),
        lambda p: p["worker"].update(pid=True),
        lambda p: p["init"].update(pid_namespace=0),
        lambda p: p["worker"].update(argv=["foreign"]),
        lambda p: p["guest"].update(parent_pid=999),
        lambda p: p.update(child_cgroup_identity=[0, 0]),
        lambda p: p["marker_identity"].__setitem__(5, 2049),
    ]
    for mutate in mutations:
        value = copy.deepcopy(out)
        mutate(value["body_witness"]["proof"])
        with pytest.raises((bw.Refused, KeyError, TypeError)):
            bw.validate(value, binding=chain.binding, cid="a" * 64, ex=chain.ex, context=chain.context)


def test_all_fds_closed_even_after_independent_close_failure(chain):
    close = chain.kernel.close
    fail = [True]

    def closer(fd):
        close(fd)
        if fail[0]:
            fail[0] = False
            raise OSError(5, "fixture")

    chain.kernel.close = closer
    result = chain.call()
    assert result["body_witness"]["status"] == "READ_UNAVAILABLE" and not chain.kernel.fds


def test_original_parent_identity_and_expired_current_fail_closed(chain):
    chain.cfg["cgroup_identity"] = dict(dev=0, ino=0)
    assert chain.call()["body_witness"]["status"] == "IDENTITY_MISMATCH"
    chain.cfg["cgroup_identity"] = chain.context["cgroup_identity"]
    chain.current["deadline_mono"] = time.monotonic() - 1
    assert chain.call()["body_witness"]["status"] == "ATTEMPT_ENDED"


def observer_inputs(chain):
    from spl.personal.solution_runtime85 import SolutionAdapter
    from spl.personal.sandbox_adapter12 import OwnedUnixTransport
    from spl.personal.validation import digest

    root = Path(__file__).resolve().parents[1] / "fixtures/personal-history/body-observer"
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    import observer100

    r = chain.cfg["solutions85"]["registrations"][0]
    enrolment = dict(registration=r, guest=dict(config=chain.cfg))
    identity = dict(enrolment_digest=digest(enrolment))
    doc = dict(
        id=UUID,
        digest="d" * 64,
        nonce=UUID,
        request_digest="1" * 64,
        solution_ref=r["solution_ref"],
        suite_ref=dict(digest="3" * 64),
        profile_digest="4" * 64,
        limits=dict(max_active_ms=20000),
        execution85=dict(task_id=UUID, arguments=dict(n=7), case_id=UUID),
        runtime=identity,
    )
    a = SolutionAdapter.__new__(SolutionAdapter)
    a.profile = dict(generation=UUID)
    a.transport = OwnedUnixTransport(chain.client.prefix)
    a.watchdog = chain.client
    runtime = SimpleNamespace(enrolment=enrolment, adapter=a, identity=lambda: identity)
    q = SimpleNamespace(
        runtime=runtime,
        get=lambda _: dict(
            attempt=copy.deepcopy(doc), observation=dict(task_id=UUID, container_id="a" * 64, start_sent=True, end=None)
        ),
    )
    return observer100, q, doc


def test_operator_canonical_task_to_production_witness(chain):
    observer, q, doc = observer_inputs(chain)
    saved = []
    result = observer.observe_body(q, doc, n=7, nonce=UUID, save=saved.append)
    assert (
        result["body"]["n"] == 7
        and result["task_id"] == UUID
        and result["counters"]["archive_GETs"] == 0
        and saved == [result]
    )
    assert len(chain.calls) == 2


def test_operator_rejects_changed_original_task_before_read(chain):
    observer, q, doc = observer_inputs(chain)
    original = q.get
    saved = []

    def changed(aid):
        value = original(aid)
        value["attempt"]["execution85"]["task_id"] = "11" + UUID[2:]
        return value

    q.get = changed
    with pytest.raises(RuntimeError, match="observer_original_Task_attempt_changed"):
        observer.observe_body(q, doc, n=7, nonce=UUID, save=saved.append)
    assert not chain.calls and saved[-1]["status"] == "IDENTITY_MISMATCH"


def test_operator_rejects_changed_original_attempt_after_read(chain):
    observer, q, doc = observer_inputs(chain)
    original = q.get
    saved = []
    calls = []

    def changed(aid):
        calls.append(1)
        value = original(aid)
        if len(calls) == 3:
            value["attempt"]["digest"] = "f" * 64
        return value

    q.get = changed
    with pytest.raises(RuntimeError):
        observer.observe_body(q, doc, n=7, nonce=UUID, save=saved.append)
    assert len(chain.calls) == 2 and saved[-1]["kind"] == "BODY_NOT_OBSERVED100"


def test_operator_shared_deadline_includes_durable_save(chain, monkeypatch):
    observer, q, doc = observer_inputs(chain)
    saved = []
    monkeypatch.setattr(observer, "WINDOW_SECONDS", 0.08)

    def slow_save(x):
        saved.append(x)
        time.sleep(0.09)

    with pytest.raises(RuntimeError, match="body_deadline_exceeded"):
        observer.observe_body(q, doc, n=7, nonce=UUID, save=slow_save)
    assert saved[-1]["kind"] == "BODY_NOT_OBSERVED100" and saved[-1]["status"] == "DEADLINE_EXCEEDED"


@pytest.mark.parametrize("wire", [b"{", b"[]", b"null", b"[" * 1000 + b"0" + b"]" * 1000])
def test_corrupt_wire_receipt_has_typed_diagnostic(chain, wire):
    chain.client.request = lambda *args: (200, wire)
    with pytest.raises(BackendError) as caught:
        chain.call()
    assert caught.value.diagnostics[0]["state"] == "INVALID_DATA"
