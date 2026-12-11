"""Root-owned guest-only fixed bootstrap authority. No generic command relay.

Executed as a pinned preparation input by /usr/bin/python3, not on the host.
One cgroup, one active container, one immutable GO; bounded data-only receipts.
"""

import os
import sys
import json
import time
import hashlib
import http.client
import socket
import socketserver
import http.server
import threading
import subprocess
import stat
from pathlib import Path


def canonical(x):
    return json.dumps(x, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def digest(x):
    return hashlib.sha256(canonical(x)).hexdigest()


def atomic(p, x):
    tmp = p.with_suffix(".next")
    data = canonical(x)
    if len(data) > 131072:
        raise RuntimeError("receipt_bound")
    with tmp.open("wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, p)


def command(argv):
    r = subprocess.run(
        argv,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=8,
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"},
    )
    if r.returncode:
        raise RuntimeError("trusted_guest_command:" + str(argv[:2]) + ":" + r.stderr.decode(errors="replace")[:2048])
    if len(r.stdout) > 65536:
        raise RuntimeError("trusted_guest_output_bound")
    return r.stdout.decode().strip()


class DeadlineSocket(socket.socket):
    def __init__(self, deadline):
        super().__init__(socket.AF_UNIX)
        self.deadline = deadline

    @classmethod
    def from_socket(cls, old, deadline):
        fd = old.detach()
        obj = None
        try:
            obj = cls.__new__(cls)
            socket.socket.__init__(obj, fileno=fd)
            fd = -1
            obj.deadline = deadline
            return obj
        except BaseException as primary:
            try:
                if obj is not None and obj.fileno() >= 0:
                    obj.close()
                elif fd >= 0:
                    os.close(fd)
            except BaseException as secondary:
                primary.cleanup_errors = tuple(getattr(primary, "cleanup_errors", ())) + (type(secondary).__name__,)
            raise

    def budget(self):
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("absolute owned Engine deadline")
        self.settimeout(left)

    def connect(self, a):
        self.budget()
        return super().connect(a)

    def recv_into(self, *a, **kw):
        self.budget()
        return super().recv_into(*a, **kw)

    def sendall(self, b, flags=0):
        view = memoryview(b)
        while view:
            self.budget()
            sent = super().send(view, flags)
            assert sent > 0
            view = view[sent:]


def engine(method, path, body=None, *, deadline=None):
    c = http.client.HTTPConnection("localhost", timeout=2)
    r = None
    primary = None
    try:
        c.sock = DeadlineSocket(min(time.monotonic() + 2, deadline) if deadline is not None else time.monotonic() + 2)
        c.sock.connect("/run/splime73/engine.sock")
        c.request(
            method,
            "/v1.47" + path,
            body=None if body is None else canonical(body),
            headers={"Content-Type": "application/json", "Connection": "close"},
        )
        r = c.getresponse()
        b = r.read(131073)
        if len(b) > 131072 or r.status not in {200, 201, 204, 304}:
            raise RuntimeError("owned_engine_" + str(r.status) + ":" + b[:1024].decode(errors="replace"))
        return json.loads(b) if b else None
    except BaseException as e:
        primary = e
        raise
    finally:
        errors = []
        for obj in (r, c):
            if obj is None:
                continue
            try:
                obj.close()
            except BaseException as e:
                errors.append(type(e).__name__)
        if errors:
            if primary is not None:
                primary.cleanup_errors = tuple(getattr(primary, "cleanup_errors", ())) + tuple(errors)
            else:
                raise RuntimeError("owned_engine_close:" + ",".join(errors))


def anchored(fd, name, value=None):
    flags = os.O_RDONLY if value is None else os.O_WRONLY
    f = os.open(name, flags | os.O_NOFOLLOW, dir_fd=fd)
    try:
        if value is None:
            return os.read(f, 16384).decode().strip()
        os.write(f, value.encode())
    finally:
        os.close(f)


def counters(cg):
    out = {}
    fd = cg if isinstance(cg, int) else os.open(cg, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for name in [
            "cgroup.events",
            "cpu.stat",
            "memory.events",
            "memory.current",
            "memory.peak",
            "pids.events",
            "pids.current",
            "memory.max",
            "memory.swap.max",
            "cpu.max",
            "pids.max",
        ]:
            try:
                out[name] = anchored(fd, name)
            except FileNotFoundError:
                out[name] = None
    finally:
        if not isinstance(cg, int):
            os.close(fd)
    return out


def setup(root, g, pd):
    sys.path.insert(0, str(root / "inputs"))
    from guest_prepare73 import load, receipt

    root, plan, lock = load("bootstrap81_setup", g, pd)
    cfg = json.loads((root / "inputs/bootstrap81.json").read_text())
    assert cfg["generation"] == g and cfg["scope"] == "SOLUTION_RUNTIME85"
    for n, pin in cfg["files"].items():
        data = (root / "inputs" / n).read_bytes()
        assert len(data) == pin["bytes"] and hashlib.sha256(data).hexdigest() == pin["sha256"]
    from qualification_profile82 import load as load82, hierarchy, validate_config

    engine_profile82 = load82(root, plan)
    aa = root / "inputs/apparmor.profile"
    command(["/usr/sbin/apparmor_parser", "-r", str(aa)])
    profiles = Path("/sys/kernel/security/apparmor/profiles").read_text()
    assert "splime-qualification12-v1 (enforce)" in profiles
    unit = Path("/run/systemd/system/splime-qualification12.slice")
    unit.write_text(
        "[Unit]\nDescription=SPLime owned qualification81\n[Slice]\nMemoryMax=268435456\nMemorySwapMax=0\nCPUQuota=50%\nTasksMax=16\n"
    )
    command(["/usr/bin/systemctl", "daemon-reload"])
    command(["/usr/bin/systemctl", "start", "splime-qualification12.slice"])
    cgrel = command(
        ["/usr/bin/systemctl", "show", "splime-qualification12.slice", "--property=ControlGroup", "--value"]
    )
    cg = Path("/sys/fs/cgroup" + cgrel)
    assert (cg / "cgroup.procs").read_text() == ""
    assert (
        (cg / "memory.max").read_text().strip() == "268435456"
        and (cg / "pids.max").read_text().strip() == "16"
        and (cg / "memory.swap.max").read_text().strip() == "0"
    )
    from solution_registration85 import materialize

    registrations = materialize(root, plan, engine)
    assert cfg["solutions85_digest"] == digest(registrations)
    cfg["solutions85"] = registrations
    vol = {"Name": registrations["registrations"][0]["input_volume"]}
    runtime = Path("/run/splime81") / g
    runtime.mkdir(mode=0o700, parents=True, exist_ok=False)
    image = engine("GET", "/images/splime-preparation73:" + g + "/json")
    cfg.update(
        image=image["Id"],
        plan_digest=pd,
        cgroup=str(cg),
        cgroup_identity=dict(dev=cg.stat().st_dev, ino=cg.stat().st_ino),
        source_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        boot_id=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        daemon_id=engine("GET", "/info")["ID"],
    )
    canary = runtime.parent / "canary"
    assert not canary.exists()
    canary.write_text("owned-canary81")
    canary.chmod(0o600)
    secret = Path("/root/secret81")
    assert not secret.exists()
    secret.write_text("owned-secret81")
    secret.chmod(0o600)
    cfg["outside_canary"] = dict(
        path=str(canary), sha256=hashlib.sha256(canary.read_bytes()).hexdigest(), bytes=canary.stat().st_size
    )
    command(["/usr/sbin/ip", "link", "add", "splime81", "type", "dummy"])
    command(["/usr/sbin/ip", "addr", "add", "10.77.81.1/32", "dev", "splime81"])
    command(["/usr/sbin/ip", "link", "set", "splime81", "up"])
    engine_unit = dict(
        line.split("=", 1)
        for line in command(
            ["/usr/bin/systemctl", "show", "splime73-" + g, "--property=MainPID,InvocationID,ControlGroup"]
        ).splitlines()
    )
    engine_cg = Path("/sys/fs/cgroup" + engine_unit["ControlGroup"])
    assert int(engine_unit["MainPID"]) > 1
    proc = Path("/proc") / engine_unit["MainPID"]
    cfg["engine_process"] = dict(
        start_ticks=(proc / "stat").read_text().rsplit(")", 1)[1].split()[19],
        exe=os.readlink(proc / "exe"),
        argv=(proc / "cmdline").read_bytes().decode().strip("\0").split("\0"),
    )
    assert cfg["engine_process"]["exe"] == "/opt/splime73/deps/usr/bin/dockerd" and cfg["engine_process"]["argv"] == [
        "/opt/splime73/deps/usr/bin/dockerd",
        "--config-file",
        "/opt/splime73/daemon.json",
    ]
    cfg["control_namespaces"] = {n: os.stat("/proc/self/ns/" + n).st_ino for n in ("pid", "mnt", "net", "ipc", "uts")}
    cfg["engine_unit"] = engine_unit
    cfg["engine_cgroup_identity"] = dict(dev=engine_cg.stat().st_dev, ino=engine_cg.stat().st_ino)
    if engine_profile82 is not None:
        cfg["engine_profile82"] = engine_profile82
        cfg["engine_profile82_pin"] = plan["inputs"]["engine_profile82.json"]
        cfg["runtime_hierarchy82"] = dict(Engine=hierarchy(engine_cg), candidate=hierarchy(cg))
        validate_config(cfg, engine_profile82, require_watchdog=False)
        for pid in (engine_cg / "cgroup.procs").read_text().splitlines():
            ep = Path("/proc") / pid
            assert b"GOMAXPROCS=1" in (ep / "environ").read_bytes().split(b"\0")
    atomic(runtime / "config.json", cfg)
    # The watchdog lives OUTSIDE the candidate cgroup; limits are inside VM control reserve.
    wd = "splime-watchdog81-" + g + ".service"
    Path("/run/systemd/system", wd).write_text(
        "[Unit]\nDescription=SPLime fixed watchdog81\n[Service]\nType=simple\nExecStart=/usr/bin/python3 "
        + str(Path(__file__).resolve())
        + " serve "
        + g
        + "\nUser=root\nGroup=root\nUMask=0077\nMemoryMax=67108864\nMemorySwapMax=0\nCPUQuota=10%\nTasksMax=8\nRestart=no\n"
    )
    command(["/usr/bin/systemctl", "daemon-reload"])
    command(["/usr/bin/systemctl", "start", wd])
    deadline = time.monotonic() + 4
    while not Path("/run/splime81/" + g + "/watchdog.sock").exists():
        if time.monotonic() > deadline:
            raise RuntimeError("watchdog_socket_missing")
        time.sleep(0.05)
    tcp = socket.create_connection(("10.77.81.1", 5381), timeout=2)
    try:
        tcp.sendall(b"own-canary81")
        assert tcp.recv(64) == b"canary81"
    finally:
        tcp.close()
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.settimeout(2)
    try:
        udp.sendto(b"own-canary81", ("10.77.81.1", 5381))
        assert udp.recv(64) == b"canary81"
    finally:
        udp.close()
    if engine_profile82 is not None:
        cfg = json.loads((runtime / "config.json").read_bytes())
        validate_config(cfg, engine_profile82)
    props = command(
        ["/usr/bin/systemctl", "show", wd, "--property=MainPID,ControlGroup,ActiveState,MemoryMax,TasksMax"]
    )
    assert "ActiveState=active" in props
    if engine_profile82 is not None:
        from qualification_profile82 import effective

        fields = dict(x.split("=", 1) for x in props.splitlines())
        wh = hierarchy(Path("/sys/fs/cgroup" + fields["ControlGroup"]))
        effective(wh, 8, wh[0]["identity"])
        assert fields["TasksMax"] == "8" and fields["MemoryMax"] == "67108864"
    receipt(
        root,
        "bootstrap81_setup",
        g,
        pd,
        config=cfg,
        counters=counters(cg),
        watchdog=props,
        apparmor="splime-qualification12-v1 (enforce)",
        seccomp="Engine27.5.1 builtin default, effective Seccomp2 required",
        input_volume=vol["Name"],
        source_sha256=cfg["source_sha256"],
    )


class Authority:
    def __init__(self, g):
        self.root = Path("/run/splime81") / g
        self.cfg = json.loads((self.root / "config.json").read_text())
        self.cg = Path(self.cfg["cgroup"])
        self.fd = os.open(self.cg, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        self.lock = threading.RLock()
        self.current = None
        self.closing = False
        self.canary_received = 0
        self.engine_fd = os.open(
            "/sys/fs/cgroup" + self.cfg["engine_unit"]["ControlGroup"], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        )
        self.engine_pidfd = os.pidfd_open(int(self.cfg["engine_unit"]["MainPID"]))
        proc = Path("/proc") / self.cfg["engine_unit"]["MainPID"]
        assert (proc / "stat").read_text().rsplit(")", 1)[1].split()[19] == self.cfg["engine_process"][
            "start_ticks"
        ] and os.readlink(proc / "exe") == self.cfg["engine_process"]["exe"]
        assert (proc / "cgroup").read_text().strip() == "0::" + self.cfg["engine_unit"]["ControlGroup"]
        if self.cfg.get("engine_profile82") is not None:
            sys.path.insert(0, str(Path("/opt/splime-inputs") / g / "inputs"))
            from qualification_profile82 import hierarchy, validate_config

            rel = Path("/proc/self/cgroup").read_text().strip()
            assert rel.startswith("0::/")
            own = Path("/sys/fs/cgroup" + rel[3:])
            assert own.name == "splime-watchdog81-" + g + ".service"
            wh = hierarchy(own)
            self.cfg["watchdog_cgroup_identity82"] = wh[0]["identity"]
            self.cfg["runtime_hierarchy82"]["watchdog"] = wh
            validate_config(self.cfg, self.cfg["engine_profile82"])
            atomic(self.root / "config.json", self.cfg)
        if (self.root / "state.json").exists():
            self.current = json.loads((self.root / "state.json").read_text())

    def save(self):
        atomic(self.root / "state.json", self.current)

    def exact(self, b, *, deadline=None):
        if type(b) is not dict or set(b) != {"binding", "container_id"}:
            raise RuntimeError("closed_watchdog_request")
        cid = b["container_id"]
        assert type(cid) is str and len(cid) == 64 and all(c in "0123456789abcdef" for c in cid)
        raw = engine("GET", "/containers/" + cid + "/json", deadline=deadline)
        cfg = raw["Config"]
        h = raw["HostConfig"]
        labels = cfg["Labels"]
        bind = b["binding"]
        from solution_registration85 import require_container

        require_container(self.cfg, bind, raw)
        assert bind["generation"] == self.cfg["profile_generation"]
        assert {k: v for k, v in labels.items() if k.startswith("splime.q12.")} == {
            "splime.q12." + k: str(v) for k, v in bind.items()
        }
        assert (
            raw["Image"] == self.cfg["image"]
            and h["CgroupParent"] == "splime-qualification12.slice"
            and h["Memory"] == 268435456
            and h["MemorySwap"] == 268435456
            and h["PidsLimit"] == 16
            and h["CpuQuota"] == 50000
            and h["NetworkMode"] == "none"
            and h["ReadonlyRootfs"] is True
            and cfg["User"] == "65532:65532"
        )
        return raw

    def empty(self):
        st = os.fstat(self.fd)
        assert dict(dev=st.st_dev, ino=st.st_ino) == self.cfg["cgroup_identity"]

        # Openat of the retained cgroup directory avoids replacement/removed-path proofs.
        def read(n):
            return anchored(self.fd, n)

        return read("cgroup.procs") == "" and "populated 0" in read("cgroup.events")

    def kill(self, reason):
        s = self.current
        s["launch_closed"] = True
        s["stop_reason"] = s.get("stop_reason") or reason
        self.save()
        # Freeze first: an already accepted Engine request cannot establish late live work.
        anchored(self.fd, "cgroup.freeze", "1")
        anchored(self.fd, "cgroup.kill", "1")

    def view(self):
        s = self.current
        if s is None:
            return dict(scope=self.cfg["scope"], armed=False, ready=False, config_digest=digest(self.cfg))
        if s.get("engine_quiesced"):
            return dict(
                s,
                scope=self.cfg["scope"],
                ready=False,
                current_state=dict(
                    Running=False, Pid=0, Dead=False, Status="namespace_ended_engine_quiesced", ExitCode=None
                ),
                current_counters=counters(self.fd),
            )
        raw = engine("GET", "/containers/" + s["container_id"] + "/json")
        state = raw["State"]
        pid = state.get("Pid", 0)
        if pid:
            path = Path("/proc") / str(pid)
            try:
                cg = (path / "cgroup").read_text().strip()
                assert cg.startswith("0::" + str(self.cg).removeprefix("/sys/fs/cgroup") + "/")
                s["membership"] = dict(
                    cgroup=cg,
                    pid=pid,
                    pid_namespace=os.stat(path / "ns/pid").st_ino,
                    mount_namespace=os.stat(path / "ns/mnt").st_ino,
                    status=(path / "status").read_text()[:8192],
                    namespaces={n: os.stat(path / "ns" / n).st_ino for n in ("pid", "mnt", "net", "ipc", "uts")},
                    apparmor=(path / "attr/current").read_text().strip(),
                )
                self.save()
                s["effective"] = dict(
                    AppArmorProfile=raw.get("AppArmorProfile"),
                    Networks=raw.get("NetworkSettings", {}).get("Networks"),
                    Mounts=raw.get("Mounts"),
                    LogPath=raw.get("LogPath"),
                )
                self.save()
            except FileNotFoundError:
                pass  # next state read must still prove end
        end = (
            state.get("Running") is False
            and state.get("Pid") == 0
            and state.get("Status") == "exited"
            and state.get("Dead") is False
            and self.empty()
            and s.get("go_returned", False)
            and not s.get("first_go_error")
        )
        if end:
            s["launch_closed"] = True
            s["end_proof"] = dict(
                kind="guest_cgroup_namespace_authority81",
                binding=s["binding"],
                container_id=s["container_id"],
                daemon_id=self.cfg["daemon_id"],
                boot_id=self.cfg["boot_id"],
                cgroup_identity=self.cfg["cgroup_identity"],
                populated=0,
                procs=[],
                start_count=s["start_count"],
                watchdog_source=self.cfg["source_sha256"],
                watchdog_pid=os.getpid(),
                outside_candidate_cgroup=Path("/proc/self/cgroup").read_text().strip(),
                counters=counters(self.fd),
                membership=s.get("membership"),
                effective=s.get("effective"),
                deadline_mono=s["deadline_mono"],
                stop_reason=s.get("stop_reason"),
                canary_received=self.canary_received,
                canary_baseline=s.get("canary_baseline"),
            )
            if self.cfg.get("engine_profile82") is not None:
                s["end_proof"]["engine_profile82"] = self.cfg["engine_profile82"]
            self.save()
        return dict(
            s,
            scope=self.cfg["scope"],
            ready=False,
            watchdog_identity=dict(
                config_digest=digest(self.cfg),
                source_sha256=self.cfg["source_sha256"],
                daemon_id=self.cfg["daemon_id"],
                boot_id=self.cfg["boot_id"],
                cgroup_identity=self.cfg["cgroup_identity"],
            ),
            current_state=state,
            current_counters=counters(self.fd),
            canary_received=self.canary_received,
        )

    def body100(self, b, request_deadline):
        # Distinct closed data-only operation. Old request schemas are unchanged.
        from body_witness100 import expectation, within, observe, Refused, KIND, MAX_BUDGET_MS

        assert type(b) is dict and set(b) == {"binding", "container_id", "body_witness", "budget_ms"}
        ex = expectation(b["body_witness"])
        ms = b["budget_ms"]
        assert type(ms) is int and 1 <= ms <= MAX_BUDGET_MS
        deadline = min(request_deadline, request_deadline - 2 + ms / 1000)
        base = dict(binding=b["binding"], container_id=b["container_id"])
        proof = None
        held = False
        stage = "lock"
        try:
            within(deadline, stage)
            held = self.lock.acquire(timeout=max(0, deadline - time.monotonic()))
            within(deadline, stage)
            if not held:
                raise Refused("DEADLINE_EXCEEDED", stage, "lock_deadline")
            s = self.current
            if not s or base != dict(binding=s["binding"], container_id=s["container_id"]):
                raise Refused("IDENTITY_MISMATCH", "current", "original_attempt")
            stage = "retained_parent"
            st = os.fstat(self.fd)
            if dict(dev=st.st_dev, ino=st.st_ino) != self.cfg["cgroup_identity"]:
                raise Refused("IDENTITY_MISMATCH", stage, "cgroup_replaced")
            stage = "engine_before"
            raw = self.exact(base, deadline=deadline)
            within(deadline, stage)
            proof = observe(self.cfg, s, raw, ex, deadline)
            stage = "engine_after"
            after = self.exact(base, deadline=deadline)
            within(deadline, stage)
            if (
                after["State"].get("Running") is not True
                or after["State"].get("Status") != "running"
                or after["State"].get("Dead") is not False
            ):
                raise Refused("ATTEMPT_ENDED", stage, "not_running")
            if (
                after["Id"] != raw["Id"]
                or after["State"]["Pid"] != raw["State"]["Pid"]
                or after["Config"] != raw["Config"]
            ):
                raise Refused("IDENTITY_MISMATCH", stage, "engine_changed")
            st = os.fstat(self.fd)
            if dict(dev=st.st_dev, ino=st.st_ino) != self.cfg["cgroup_identity"]:
                raise Refused("IDENTITY_MISMATCH", "parent_after", "cgroup_replaced")
            # No view()/save(): body observation neither establishes END nor GO.
            status = proof["status"]
            stage = proof["stage"]
            code = proof["code"]
            if status != "LIVE_BODY":
                proof = None
        except Refused as exc:
            status, stage, code = exc.state, exc.stage, exc.code
            proof = None
        except TimeoutError:
            status, code = "DEADLINE_EXCEEDED", "transport_deadline"
            proof = None
        except (AssertionError, KeyError, ValueError, TypeError):
            status, code = "IDENTITY_MISMATCH", "exact_binding"
            proof = None
        except OSError as exc:
            status, code = "READ_UNAVAILABLE", "os_errno_" + str(exc.errno)
            proof = None
        except Exception:
            status, code = "READ_UNAVAILABLE", "owned_engine_refused"
            proof = None
        finally:
            if held:
                self.lock.release()
        if time.monotonic() >= deadline:
            status, stage, code, proof = "DEADLINE_EXCEEDED", "reply", "absolute_deadline", None
        return dict(
            scope="SOLUTION_RUNTIME85",
            ready=False,
            **base,
            body_witness=dict(
                kind=KIND, expectation=ex, status=status, stage=stage, code=code, proof=proof, body_entry_only=True
            ),
        )

    def call(self, op, b, *, deadline=None):
        if op == "body100":
            assert deadline is not None
            return self.body100(b, deadline)
        with self.lock:
            if op == "status":
                if self.current is None:
                    return self.view()
                assert b == dict(binding=self.current["binding"], container_id=self.current["container_id"])
                return self.view()
            if op == "ready83":
                assert self.current and b == dict(
                    binding=self.current["binding"], container_id=self.current["container_id"]
                )
                raw = self.exact(b)
                from qualification_readiness83 import observe

                try:
                    proof = observe(self.cfg, self.current, raw)
                except FileNotFoundError:
                    proof = None
                result = self.view()
                result["active_core83"] = proof
                return result
            if op == "quiesce":
                return self.quiesce(b)
            raw = self.exact(b)
            if op == "arm":
                assert not (self.current and self.current.get("first_go_error")) and not (
                    self.current and self.current.get("engine_quiesced")
                )
                if self.current and self.current["container_id"] == b["container_id"]:
                    assert self.current["binding"] == b["binding"]
                    return self.view()
                if self.current:
                    assert (
                        self.current.get("end_proof")
                        or not self.current["start_count"]
                        and self.current.get("launch_closed")
                    )
                if self.cfg.get("engine_profile82") is not None:
                    from qualification_profile82 import hierarchy, validate_config

                    current = dict(
                        self.cfg,
                        runtime_hierarchy82=dict(
                            Engine=hierarchy(Path("/sys/fs/cgroup" + self.cfg["engine_unit"]["ControlGroup"])),
                            candidate=hierarchy(self.cg),
                            watchdog=hierarchy(Path(self.cfg["runtime_hierarchy82"]["watchdog"][0]["path"])),
                        ),
                    )
                    validate_config(current, self.cfg["engine_profile82"])
                assert raw["State"]["Status"] == "created" and self.empty()
                anchored(self.fd, "cgroup.freeze", "0")
                self.current = dict(
                    **b,
                    armed=True,
                    deadline_mono=time.monotonic() + 25,
                    start_count=0,
                    launch_closed=False,
                    go_returned=False,
                    baseline=counters(self.fd),
                    canary_baseline=self.canary_received,
                )
                self.save()
                return self.view()
            if op == "retire" and raw["State"]["Status"] == "created":
                if self.current and self.current["container_id"] != b["container_id"]:
                    assert (
                        self.current.get("end_proof")
                        or not self.current["start_count"]
                        and self.current.get("launch_closed")
                    )
                if self.current is None or self.current["container_id"] != b["container_id"]:
                    self.current = dict(
                        **b,
                        armed=False,
                        deadline_mono=time.monotonic(),
                        start_count=0,
                        launch_closed=True,
                        go_returned=False,
                        no_payload_go=True,
                        baseline=counters(self.fd),
                        canary_baseline=self.canary_received,
                    )
                else:
                    assert self.current["start_count"] == 0 and self.current["binding"] == b["binding"]
                    self.current["launch_closed"] = True
                self.save()
                return self.view()
            s = self.current
            assert s and b == dict(binding=s["binding"], container_id=s["container_id"])
            if op == "go":
                assert s["start_count"] == 0 and not s["launch_closed"] and time.monotonic() + 3 < s["deadline_mono"]
                s["start_count"] = 1
                s["start_intent_mono"] = time.monotonic()
                self.save()
                try:
                    engine("POST", "/containers/" + s["container_id"] + "/start")
                except BaseException as exc:
                    s["first_go_error"] = str(exc)[:2048]
                    self.kill("Engine_start_unknown")
                    self.save()
                    raise
                finally:
                    s["go_returned"] = True
                    self.save()
                return self.view()
            if op == "stop":
                self.kill("explicit_cancel")
                return self.view()
            if op == "retire":
                if not s["start_count"]:
                    s["launch_closed"] = True
                    self.save()
                else:
                    assert self.view().get("end_proof")
                return self.view()
            raise RuntimeError("closed_watchdog_operation")

    def quiesce(self, b):
        s = self.current
        assert s and b == dict(binding=s["binding"], container_id=s["container_id"])
        if s.get("engine_quiesced"):
            return self.view()
        self.kill("finite_owned_Engine_end")
        s["Engine_end_intent"] = True
        self.save()
        st = os.fstat(self.engine_fd)
        assert dict(dev=st.st_dev, ino=st.st_ino) == self.cfg["engine_cgroup_identity"]
        # Exact already-open own Engine cgroup; no PID signalling or ambient daemon.
        anchored(self.engine_fd, "cgroup.kill", "1")
        import select

        poll = select.poll()
        poll.register(self.engine_pidfd, select.POLLIN)
        assert poll.poll(1000), "owned Engine end pending"
        try:
            ended = (
                "populated 0" in anchored(self.engine_fd, "cgroup.events")
                and anchored(self.engine_fd, "cgroup.procs") == ""
            )
        except OSError as e:
            # Positive kernel unlink of the exact retained cgroup2 descriptor;
            # kernfs link count and pathname/PID absence are not END authority.
            fd = self.engine_fd
            link = os.readlink("/proc/self/fd/" + str(fd))
            fields = dict(
                x.split(":", 1) for x in Path("/proc/self/fdinfo", str(fd)).read_text().splitlines() if ":" in x
            )
            mid = fields["mnt_id"].strip()
            mounts = [x for x in Path("/proc/self/mountinfo").read_text().splitlines() if x.split()[0] == mid]
            cg2 = (
                len(mounts) == 1
                and mounts[0].split()[4] == "/sys/fs/cgroup"
                and mounts[0].split(" - ", 1)[1].split()[0] == "cgroup2"
            )
            ended = (
                e.errno in {2, 19}
                and cg2
                and link == "/sys/fs/cgroup" + self.cfg["engine_unit"]["ControlGroup"] + " (deleted)"
            )
        assert ended and self.empty()
        s["engine_quiesced"] = True
        s["end_proof"] = dict(
            kind="guest_cgroup_namespace_authority81",
            binding=s["binding"],
            container_id=s["container_id"],
            daemon_id=self.cfg["daemon_id"],
            boot_id=self.cfg["boot_id"],
            cgroup_identity=self.cfg["cgroup_identity"],
            populated=0,
            procs=[],
            start_count=s["start_count"],
            watchdog_source=self.cfg["source_sha256"],
            Engine_end=dict(
                unit=self.cfg["engine_unit"],
                process=self.cfg["engine_process"],
                cgroup_identity=self.cfg["engine_cgroup_identity"],
                pidfd_ended=True,
                descendants_ended=True,
            ),
            stop_reason="finite_owned_Engine_end",
            counters=counters(self.fd),
        )
        if self.cfg.get("engine_profile82") is not None:
            s["end_proof"]["engine_profile82"] = self.cfg["engine_profile82"]
        self.save()
        return self.view()

    def canary(self, sock, udp=False):
        # serve owns the socket. Bind/listen is synchronous BEFORE publication
        # of watchdog.sock; a scheduling delay cannot publish partial readiness.
        while not self.closing:
            try:
                if udp:
                    data, peer = sock.recvfrom(64)
                    if data == b"own-canary81":
                        self.canary_received += 1
                        sock.sendto(b"canary81", peer)
                else:
                    conn, _ = sock.accept()
                    conn.settimeout(0.2)
                    try:
                        if conn.recv(64) == b"own-canary81":
                            self.canary_received += 1
                            conn.sendall(b"canary81")
                    finally:
                        conn.close()
            except socket.timeout:
                pass

    def watch(self):
        while not self.closing:
            try:
                with self.lock:
                    if self.current:
                        if time.monotonic() >= self.current["deadline_mono"] and not self.current.get("end_proof"):
                            self.kill("independent_deadline")
                        self.view()
            except Exception as e:
                if self.current:
                    self.current.setdefault("watchdog_errors", [])
                    if (
                        str(e)[:1024] not in self.current["watchdog_errors"]
                        and len(self.current["watchdog_errors"]) < 8
                    ):
                        self.current["watchdog_errors"].append(str(e)[:1024])
                        self.save()
            time.sleep(0.05)


class Handler(http.server.BaseHTTPRequestHandler):
    def setup(self):
        self.request = DeadlineSocket.from_socket(self.request, time.monotonic() + 2)
        super().setup()

    def finish(self):
        primary = None
        try:
            super().finish()
        except BaseException as e:
            primary = e
            raise
        finally:
            try:
                self.connection.close()
            except BaseException as e:
                if primary is not None:
                    primary.cleanup_errors = tuple(getattr(primary, "cleanup_errors", ())) + (type(e).__name__,)
                else:
                    raise

    def log_message(self, *args):
        pass

    def do_POST(self):
        try:
            assert self.path.startswith("/v1.47/")
            op = self.path.split("/")[-1]
            assert op in {"status", "arm", "go", "stop", "retire", "quiesce", "ready83", "body100"}
            n = int(self.headers.get("Content-Length", "0"))
            assert 0 < n <= 8192
            b = json.loads(self.rfile.read(n))
            result = self.server.authority.call(op, b, deadline=self.request.deadline)
            status = 200
        except Exception as e:
            result = dict(error=type(e).__name__, cause=str(e)[:2048])
            status = 409
        data = canonical(result)
        if status == 200 and op == "body100":
            cutoff = min(self.request.deadline, self.request.deadline - 2 + b["budget_ms"] / 1000)
            # Socket deadline also covers serialization/headers/reply. Late data
            # cannot be accepted as LIVE_BODY by the per-RPC host deadline.
            self.request.deadline = cutoff
            if time.monotonic() >= cutoff:
                return
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class Server(socketserver.UnixStreamServer):
    allow_reuse_address = False


def canary_socket(udp=False):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM if udp else socket.SOCK_STREAM)
    try:
        sock.settimeout(0.2)
        # No SO_REUSEPORT or foreign listener adoption. The exact own dummy
        # address can be rebound after positive predecessor end/TCP TIME_WAIT.
        if not udp:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("10.77.81.1", 5381))
        if not udp:
            sock.listen(2)
        return sock
    except BaseException as primary:
        try:
            sock.close()
        except BaseException as exc:
            primary.cleanup_errors = tuple(getattr(primary, "cleanup_errors", ())) + (type(exc).__name__,)
        raise


def serve(g):
    a = Authority(g)
    sock = a.root / "watchdog.sock"
    server = tcp = udp = None
    threads = []
    primary = None
    try:
        tcp = canary_socket()
        udp = canary_socket(True)
        for target in (a.watch, lambda: a.canary(tcp), lambda: a.canary(udp, True)):
            t = threading.Thread(target=target, daemon=True)
            t.start()
            threads.append(t)
        server = Server(str(sock), Handler)
        server.authority = a
        os.chmod(sock, 0o600)
        # Publish only after both canaries listen and all control threads started.
        # SSH user can reach only its own endpoint. Candidate has no /run mount.
        os.chown(sock, 1000, 1000)
        a.root.chmod(0o711)
        server.serve_forever(poll_interval=0.1)
    except BaseException as exc:
        primary = exc
        raise
    finally:
        a.closing = True
        errors = []
        for t in threads:
            try:
                t.join(2)
                if t.is_alive():
                    raise RuntimeError("watchdog_control_thread_end_unknown")
            except BaseException as exc:
                errors.append(("thread_end", exc))
        for label, obj in [("server", server), ("tcp_canary", tcp), ("udp_canary", udp)]:
            if obj is None:
                continue
            try:
                obj.server_close() if label == "server" else obj.close()
            except BaseException as exc:
                errors.append(("close:" + label, exc))
        for label, fd in [("candidate_cgroup", a.fd), ("Engine_cgroup", a.engine_fd), ("Engine_pidfd", a.engine_pidfd)]:
            try:
                os.close(fd)
            except BaseException as exc:
                errors.append(("close:" + label, exc))
        if errors:
            details = [dict(phase=label, type=type(exc).__name__, message=str(exc)[:1024]) for label, exc in errors]
            if primary is not None:
                primary.cleanup_diagnostics = list(getattr(primary, "cleanup_diagnostics", ())) + details
                primary.add_note(json.dumps(dict(independent_cleanup_errors=details)))
            else:
                raise RuntimeError(json.dumps(dict(independent_cleanup_errors=details)))


if __name__ == "__main__":
    assert sys.platform == "linux" and os.geteuid() == 0
    if sys.argv[1] == "setup":
        setup(Path("/opt/splime-inputs") / sys.argv[2], sys.argv[2], sys.argv[3])
    elif sys.argv[1] == "serve":
        serve(sys.argv[2])
    else:
        raise RuntimeError("closed_entrypoint")
