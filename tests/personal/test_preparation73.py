"""Review73 controlled software only: own SQLite, recorders, no VM/guest binary."""

import copy
import hashlib
import json
import os
import stat
import subprocess
import sys
import io
import tarfile
from pathlib import Path
from types import SimpleNamespace
import pytest
from .test_qualification_attempts12 import setup as setup
from spl.personal.validation import canonical, digest
from spl.personal.preparation_contract73 import STEPS, checked
from spl.personal.preparation_bridge73 import (
    PreparationRuntime,
    TrustedPreparationBridge,
    NativeCommands,
    control_root,
    checked_file,
)
from spl.personal.sandbox_preparation12 import PreparationDriver
from spl.personal.sandbox_adapter12 import BackendError


class Rights:
    def __init__(self, p):
        self.prefix = p
        self.revoked = False
        self.foreign = False
        self.calls = []
        self.task_id = "synthetic-task"
        self.grant_id = "synthetic-grant"

    def check(self, p, cleanup=False):
        self.calls.append(cleanup)
        if self.foreign or self.revoked and not cleanup:
            raise BackendError("preparation_revoked")


class Commands:
    controlled = True

    def __init__(self):
        self.effects = []
        self.lost = False
        self.reads = []

    def stage(self, d):
        self.effects.append("stage_inputs")
        if self.lost:
            raise OSError("controlled lost ACK")
        return dict(
            control_binding=dict(dev=1, ino=2),
            limactl={"sha256": "a" * 64, "bytes": 1},
            inventory={},
            config={"sha256": "a" * 64, "bytes": 1},
            bundle={"sha256": "a" * 64, "bytes": 1},
        )

    def run(self, d, step, argv, **kw):
        self.effects.append(step)
        return "{}"

    def observe(self, d, step):
        self.reads.append(step)
        return dict(recovered=True, physical=False)


@pytest.fixture
def env(setup, tmp_path):
    s, *_ = setup
    with s.host.transaction() as c:
        limits = json.loads(c.execute("SELECT limits FROM policy").fetchone()[0])
        limits.update(processes=128, memory_cap_bytes=8 << 30, cpu_millicores=4000)
        c.execute("UPDATE policy SET limits=?", (json.dumps(limits),))  # synthetic fixture only
    p = tmp_path / "own73"
    p.mkdir(mode=0o700)
    inputs = {
        n: b"fixture " + n.encode()
        for n in (
            "lima.yaml",
            "guest_prepare73.py",
            "guest_control73.py",
            "recipe.json",
            "daemon.json",
            "GUEST_LOCK.json",
            "requirements-linux-aarch64.lock",
        )
    }
    artifacts = {
        n: b"pinned " + n.encode()
        for n in (
            "lima.tar.gz",
            "ubuntu.img",
            "python.tar.gz",
            "docker-ce.deb",
            "docker-ce-cli.deb",
            "containerd.deb",
            "sdk.whl",
        )
    }
    plan = dict(
        schema_version=2,
        id="bridge73",
        owner_id=s.store.owner_id,
        installation_id=s.store.installation_id,
        authority_id=s.host.authority_id,
        prefix="task-owned/environment73",
        generation="test73",
        profile_digest="",
        steps=list(STEPS),
        platform="lima-2.0.3-vz-ubuntu24.04-arm64-engine27.5.1-api1.47",
        limits=dict(
            memory_bytes=2560 << 20, cpu_millicores=2000, processes=32, disk_bytes=24 << 30, control_bytes=256 << 20
        ),
        predecessor_plan=None,
        command_cap_ms=1000,
        max_actions=32,
    )
    for group, files in [("inputs", inputs), ("artifacts", artifacts)]:
        (p / group).mkdir(mode=0o700)
        plan[group] = {}
        for name, b in files.items():
            f = p / group / name
            f.write_bytes(b)
            f.chmod(0o600)
            plan[group][name] = dict(bytes=len(b), sha256=hashlib.sha256(b).hexdigest())
    profile = dict(
        generation=plan["generation"],
        platform=plan["platform"],
        limits=dict(
            overhead_bytes=2560 << 20, overhead_cpu_millicores=2000, overhead_processes=32, overhead_disk_bytes=24 << 30
        ),
    )
    plan["profile_digest"] = digest(profile)
    (p / "plan.json").write_bytes(canonical(plan))
    (p / "plan.json").chmod(0o600)
    runtime = PreparationRuntime(plan)
    runtime.bind(s.host)
    rights = Rights(p)
    cmd = Commands()
    bridge = TrustedPreparationBridge(rights, commands=cmd)

    def make():
        return PreparationDriver(
            s.host,
            runtime,
            plan,
            expected_digest=digest(plan),
            owner=plan["owner_id"],
            installation=plan["installation_id"],
            prefix=p,
            rights=None,
            backend=bridge,
        )

    return s, p, plan, runtime, rights, cmd, bridge, make


@pytest.mark.parametrize(
    "bad",
    ["missing", "changed", "symlink", "mode", "foreign", "revoked", "parent_retired", "parent_unknown", "plan_changed"],
)
def test_pre_effect_refusals(env, bad):
    s, p, plan, rt, rights, cmd, bridge, make = env
    f = p / "artifacts/docker-ce.deb"
    if bad == "missing":
        f.unlink()
    elif bad == "changed":
        f.write_bytes(b"x")
    elif bad == "symlink":
        f.unlink()
        f.symlink_to("/etc/hosts")
    elif bad == "mode":
        f.chmod(0o644)
    elif bad == "foreign":
        rights.foreign = True
    elif bad == "revoked":
        rights.revoked = True
    elif bad == "plan_changed":
        (p / "plan.json").write_bytes(b"{}")
    elif bad in {"parent_retired", "parent_unknown"}:
        with s.host.transaction() as c:
            c.execute(
                "UPDATE allocations SET state=?,uncertainty=? WHERE key=?",
                (
                    "released" if bad == "parent_retired" else "reserved",
                    None if bad == "parent_retired" else "preparation73_unknown",
                    rt.infrastructure["keys"]["process"],
                ),
            )
    with pytest.raises(Exception):
        make().advance()
    assert cmd.effects == []


def test_partial_restart_lost_ACK_never_duplicate_stage(env):
    s, p, plan, rt, rights, cmd, bridge, make = env
    cmd.lost = True
    with pytest.raises(OSError):
        make().advance()
    assert make().advance()["state"] == "unknown"
    assert cmd.effects == ["stage_inputs"]
    assert not make().readback()["ready"]
    cmd.lost = False
    bridge.observe(make(), "stage_inputs")
    assert cmd.effects == ["stage_inputs"] and cmd.reads == ["stage_inputs"]
    with s.host.transaction() as c:
        assert all(
            r[0] is None
            for r in c.execute(
                "SELECT uncertainty FROM allocations WHERE key IN (?,?)", tuple(rt.infrastructure["keys"].values())
            )
        )


def test_controlled_cleanup_cannot_issue_physical_proof(env):
    s, p, plan, rt, rights, cmd, bridge, make = env
    make().advance()
    rights.revoked = True
    assert make().cleanup()["reason"] == "controlled_receipt_not_physical_end"
    with s.host.transaction() as c:
        assert all(
            r[0] != "released"
            for r in c.execute(
                "SELECT state FROM allocations WHERE key IN (?,?)", tuple(rt.infrastructure["keys"].values())
            )
        )


def test_native_admission_refusal_closes_IO(env, monkeypatch):
    s, p, plan, rt, rights, cmd, bridge, make = env
    native = NativeCommands(s.host)
    bridge.commands = native
    calls = []
    original = s.host.request
    monkeypatch.setattr(s.host, "request", lambda *a, **k: (_ for _ in ()).throw(BackendError("injected_admission")))
    monkeypatch.setattr("spl.personal.preparation_bridge73.run_process_tree", lambda *a, **k: calls.append(a))
    try:
        with pytest.raises(BackendError, match="injected_admission"):
            native.run(make(), "create_vm", ["fixed"])
        with s.host.transaction() as c:
            assert not c.execute("SELECT 1 FROM file_io WHERE state!='ended'").fetchone()
        assert calls == []
    finally:
        native.close()


def install_fake_lima(d):
    p = Path(d.identity["prefix"])
    f = p / "components/lima/bin/limactl"
    f.parent.mkdir(parents=True, mode=0o700)
    (p / "components").chmod(0o700)
    (p / "components/lima").chmod(0o700)
    f.write_bytes(b"owned")
    f.chmod(0o700)
    config = p / "lima-rendered.yaml"
    config.write_bytes(b"closed")
    config.chmod(0o600)
    pin = lambda p: dict(bytes=p.stat().st_size, sha256=hashlib.sha256(p.read_bytes()).hexdigest())
    d.backend._event(
        d, "stage_outputs", "observed", dict(inventory={"bin/limactl": dict(**pin(f), mode=0o700)}, config=pin(config))
    )


def install_fake_home(d):
    from spl.personal.preparation_bridge73 import control_root as current_control_root

    cp = current_control_root(d)
    cp.mkdir(mode=0o700, exist_ok=True)
    home = cp / "home"
    home.mkdir(mode=0o700, exist_ok=True)
    cs = cp.stat()
    hs = home.stat()
    d.backend._event(
        d,
        "command_home_created",
        "observed",
        dict(
            path=str(home),
            binding=dict(dev=hs.st_dev, ino=hs.st_ino),
            control_binding=dict(dev=cs.st_dev, ino=cs.st_ino),
        ),
    )


def recorder(monkeypatch):
    calls = []
    w = dict(pid=888, ppid=os.getpid(), pgid=888, boot="b" * 64, argv=["/fixed"], start="controlled")
    # Stub the OS boundary; keep the actual same-child/two-observation guard.
    monkeypatch.setattr("spl.personal.preparation_identity81.identity", lambda *a: dict(w))
    monkeypatch.setattr("spl.personal.preparation_identity81.alive", lambda witness: True)
    monkeypatch.setattr("spl.personal.preparation_identity81.boot_identity", lambda: "b" * 64)
    monkeypatch.setattr("spl.personal.preparation_bridge73.identity", lambda *a: w)
    monkeypatch.setattr("spl.personal.preparation_control73.identity", lambda *a: w)
    monkeypatch.setattr("spl.personal.preparation_bridge73.ended", lambda v: True)
    monkeypatch.setattr("spl.daemon.host_resources.alive", lambda v: True)
    monkeypatch.setattr("spl.daemon.host_resources.ended", lambda v: True)

    def run(argv, **kw):
        w["argv"] = argv
        with kw["start_context"]() as spawned:
            calls.append((argv, kw))
            spawned(SimpleNamespace(pid=888, args=argv, poll=lambda: None))
        return subprocess.CompletedProcess(argv, 0, "{}", "")

    monkeypatch.setattr("spl.personal.preparation_bridge73.run_process_tree", run)
    return calls


@pytest.mark.parametrize(
    "mode", ["normal", "unknown_observe", "revoked_stop", "paused_stop", "foreign_unknown", "cap", "wrong_argv"]
)
def test_actual_native_command_composition(env, monkeypatch, mode):
    # This test substitutes the OS/runner. Its original 1000ms action budget
    # must not be spent on the test host's SQLite/I/O scheduling. Keep the real
    # two-observation guard, advancing one coherent clock on its finite waits.
    import time
    from spl.personal import preparation_bridge73, preparation_identity81, preparation_deadline75

    clock = SimpleNamespace(now=time.monotonic())

    def sleep(seconds):
        clock.now += seconds

    facade = SimpleNamespace(monotonic=lambda: clock.now, sleep=sleep)
    for module in (preparation_bridge73, preparation_identity81, preparation_deadline75):
        monkeypatch.setattr(module, "time", facade)
    s, p, plan, rt, rights, cmd, bridge, make = env
    native = NativeCommands(s.host)
    bridge.commands = native
    calls = recorder(monkeypatch)
    d = make()
    control = mode != "normal"
    step = "recovery_VM"
    monkeypatch.setattr("spl.personal.preparation_bridge73.control_root", lambda d: p / "controlled78")
    install_fake_home(d)
    install_fake_lima(d)  # all native paths verify the staged executable inventory
    argv = bridge.control_command(d, step) if control else ["/fixed", "command"]
    if mode in {"unknown_observe", "revoked_stop", "paused_stop"}:
        with s.host.transaction() as c:
            c.execute(
                "UPDATE allocations SET uncertainty='preparation73_unknown' WHERE key IN (?,?)",
                tuple(d.binding["keys"].values()),
            )
    if mode == "revoked_stop":
        rights.revoked = True
        step = "stop_VM"
        argv = bridge.control_command(d, step)
    if mode == "paused_stop":
        with s.host.transaction() as c:
            c.execute("UPDATE lifecycle SET paused=1")
        step = "stop_VM"
        argv = bridge.control_command(d, step)
    if mode == "foreign_unknown":
        with s.host.transaction() as c:
            c.execute(
                "UPDATE allocations SET uncertainty='foreign' WHERE key NOT IN (?,?)", tuple(d.binding["keys"].values())
            )
    if mode == "cap":
        with s.host.transaction() as c:
            value = json.loads(c.execute("SELECT limits FROM policy").fetchone()[0])
            value["memory_cap_bytes"] = 1
            c.execute("UPDATE policy SET limits=?", (json.dumps(value),))
    if mode == "wrong_argv":
        argv = ["/bin/anything", "GO"]
    try:
        if mode in {"foreign_unknown", "cap", "wrong_argv"}:
            with pytest.raises(Exception):
                native.run(d, step, argv, control=control)
            assert not calls
        else:
            native.run(d, step, argv, control=control)
            if mode == "unknown_observe":
                native.run(d, step, argv, control=True)  # fresh read attempt, no key reuse
            assert len(calls) == (2 if mode == "unknown_observe" else 1)
            assert calls[0][1]["max_output_bytes"] == 65536 and calls[0][1]["stdin_source"] == subprocess.DEVNULL
            compiled = calls[0][1]["env"]
            home = Path(compiled["HOME"])
            assert "DOCKER_HOST" not in compiled and home == p / "controlled78/home"
            assert home.is_dir() and home.stat().st_uid == os.getuid() and stat.S_IMODE(home.stat().st_mode) == 0o700
            assert compiled["SSH_AUTH_SOCK"] == "" and compiled["DOCKER_CONFIG"] == str(p / "docker-client")
        with s.host.transaction() as c:
            assert not c.execute("SELECT 1 FROM file_io WHERE state!='ended'").fetchone()
    finally:
        native.close()


def test_file_primary_and_independent_close_error(tmp_path, monkeypatch):
    p = tmp_path / "owned"
    p.mkdir(mode=0o700)
    f = p / "file"
    f.write_bytes(b"a")
    f.chmod(0o600)
    close = os.close
    count = []

    def broken(fd):
        close(fd)
        count.append(fd)
        raise OSError("injected close")

    monkeypatch.setattr(os, "close", broken)
    with pytest.raises(BackendError, match="preparation_input_changed") as e:
        checked_file(p, "file", dict(bytes=1, sha256="b" * 64))
    assert len(e.value.cleanup_errors) == 2 and len(count) == 2


def test_storage_own_foreign_replaced_and_partial(tmp_path):
    from spl.personal.preparation_storage73 import remove_owned

    p = tmp_path / "owned"
    p.mkdir(mode=0o700)
    s = p.stat()
    binding = dict(dev=s.st_dev, ino=s.st_ino)
    (p / "components").mkdir(mode=0o700)
    (p / "components/f").write_text("own")
    (p / "outside-history").write_text("foreign")
    remove_owned(p, binding=binding)
    assert (p / "outside-history").exists()
    remove_owned(p, binding=binding, already_intended=True)
    with pytest.raises(BackendError, match="replaced"):
        remove_owned(p, binding=dict(dev=0, ino=0))
    (p / "components").mkdir()
    (p / "components/link").symlink_to("/etc/hosts")
    with pytest.raises(BackendError, match="foreign"):
        remove_owned(p, binding=binding)
    with pytest.raises(BackendError, match="unknown"):
        remove_owned(p, binding=binding, already_intended=True)


def test_archive_no_traversal_links_and_modes(tmp_path):
    from spl.personal.preparation_staging73 import extract_lima

    def archive(name, link=False):
        p = tmp_path / (name.replace("/", "_") + ".tgz")
        with tarfile.open(p, "w:gz") as t:
            i = tarfile.TarInfo(name)
            i.mode = 0o755
            i.size = 1
            if link:
                i.type = tarfile.SYMTYPE
                i.linkname = "/etc/hosts"
                i.size = 0
            t.addfile(i, io.BytesIO(b"x"))
        return p

    out = tmp_path / "valid"
    v = extract_lima(archive("bin/limactl"), out)
    assert v["bin/limactl"]["mode"] == 0o700
    for index, name in enumerate(["../outside", "/absolute", "symlink"]):
        with pytest.raises(BackendError):
            extract_lima(archive(name, name == "symlink"), tmp_path / ("bad" + str(index)))


def test_package_static_closed_recipe():
    import ast
    import yaml

    root = Path(__file__).resolve().parents[1] / "fixtures/personal-history/bridge"
    a = (root / "guest_prepare73.py").read_text()
    b = (root / "guest_control73.py").read_text()
    ast.parse(a)
    ast.parse(b)
    assert "'--extract'" in a and "'--require-hashes'" in a and "'--no-index'" in a
    assert "dpkg -i" in a and "'--unit=splime73-'" in b and "'image','import'" in b and "'image','inspect'" in b
    assert "buildx" not in b and "docker pull" not in a + b


def canonical_task(s, pd):
    from spl.personal import new_id

    core = s.registry.plans()[0]["id"]
    saved = s.save(
        dict(id=None, expected_revision=0, text="Trusted environment preparation73:" + pd, core_version_id=core)
    )
    key = new_id()
    body = dict(
        request_key=key,
        request_digest=saved["request_digest"],
        draft_id=saved["draft"]["id"],
        draft_revision=saved["draft"]["revision"],
        core_version_id=core,
        summary_digest=saved["summary"]["summary_digest"],
    )
    s.intent(body)
    out = s.admit(key, saved["request_digest"])
    tid = out["task"]["id"]
    with s.store.transaction() as c:
        gid = c.execute("SELECT id FROM grants WHERE task_id=?", (tid,)).fetchone()[0]
    return tid, gid


@pytest.mark.parametrize("case", ["exact", "different_plan", "different_task", "revoked", "revoked_cleanup"])
def test_real_canonical_Task_grant_binding(env, case):
    from spl.personal.preparation_bridge73 import TaskPreparationRights

    s, p, plan, rt, stub, cmd, bridge, make = env
    pd = digest(plan)
    tid, gid = canonical_task(s, pd)
    rights = TaskPreparationRights(s.store, tid, gid, pd)
    value = copy.deepcopy(plan)
    if case == "different_plan":
        value["max_actions"] = 31
    if case == "different_task":
        rights.task_id = "0" * 32
    if case.startswith("revoked"):
        with s.store.transaction() as c:
            row = c.execute("SELECT body FROM grants WHERE id=?", (gid,)).fetchone()
            g = json.loads(row[0])
            g["revoked"] = True
            c.execute("UPDATE grants SET body=? WHERE id=?", (json.dumps(g), gid))
    if case in {"exact", "revoked_cleanup"}:
        assert rights.check(value, cleanup=case == "revoked_cleanup")
    else:
        with pytest.raises(Exception):
            rights.check(value)


def test_cleanup_crash_after_copy_removal_recovers_without_plan_file(env, monkeypatch):
    from spl.personal.preparation_storage73 import remove_owned

    s, p, plan, rt, rights, cmd, bridge, make = env
    d = make()
    with s.host.transaction() as c:
        d._append(c, d._rows(c), "cleanup", "intent", dict(plan=plan))
        d._append(c, d._rows(c), "remove_storage", "intent")
    remove_owned(p, binding=d.identity["prefix_binding"])
    assert not (p / "plan.json").exists()
    bridge.authorize(make(), cleanup=True)
    replacement = p.with_name("replaced")
    p.rename(replacement)
    p.mkdir(mode=0o700)
    with pytest.raises(BackendError, match="journal_foreign"):
        bridge.authorize(make(), cleanup=True)


def test_control_live_child_refusal(env, monkeypatch):
    s, p, plan, rt, rights, cmd, bridge, make = env
    d = make()
    install_fake_lima(d)
    native = NativeCommands(s.host)
    bridge.commands = native
    calls = recorder(monkeypatch)
    monkeypatch.setattr("spl.daemon.host_dependencies12.children", lambda *a: True)
    try:
        with pytest.raises(BackendError, match="children_live"):
            native.run(d, "stop_VM", bridge.control_command(d, "stop_VM"), control=True)
        assert not calls
    finally:
        native.close()


@pytest.mark.parametrize("bad", ["positive", "foreign_path", "SSH_foreign", "missing_driver"])
def test_primary_Lima_VZ_producer_owner_binding(env, monkeypatch, bad):
    s, p, plan, rt, rights, cmd, bridge, make = env
    d = make()
    native = NativeCommands(s.host)
    bridge.commands = native
    # Lima2.0.3 vm_darwin.go writes same hostagent PID into vz.pid; Instance
    # JSON's omitempty fields and fallback inspectStatusWithPIDFiles are real.
    cp = control_root(d)
    value = dict(
        name=plan["generation"],
        dir=str(cp / "lima" / plan["generation"]),
        vmType="vz",
        status="Running",
        sshLocalPort=60022,
        hostAgentPID=888,
        driverPID=888,
    )
    if bad == "missing_driver":
        value.pop("driverPID")
    argv = [
        bridge.ctl(d),
        "hostagent",
        "--pidfile",
        str(cp / "lima" / plan["generation"] / "ha.pid"),
        "--socket",
        str(cp / "lima" / plan["generation"] / "ha.sock"),
        plan["generation"],
    ]
    if bad == "foreign_path":
        argv = ["/foreign/limactl", "hostagent", "--pidfile", "/foreign/ha.pid"]
    monkeypatch.setattr("spl.personal.preparation_bridge73.native_argv", lambda pid: argv)
    monkeypatch.setattr("spl.personal.preparation_bridge73.identity", lambda *a: dict(pid=888, boot="b" * 64))
    monkeypatch.setattr("spl.personal.preparation_bridge73.alive", lambda w: True)
    monkeypatch.setattr(
        native, "run", lambda *a, **k: "p999\nn127.0.0.1:60022" if bad == "SSH_foreign" else "p888\nn127.0.0.1:60022"
    )
    try:
        if bad == "positive":
            assert len(native.capture(d, json.dumps(value))["witnesses"]) == 1
        else:
            with pytest.raises(BackendError):
                native.capture(d, json.dumps(value))
    finally:
        native.close()


def test_private_stage_closed_config_and_compiled_create(env, monkeypatch, tmp_path):
    from spl.personal.preparation_staging73 import stage, lima_template
    import yaml

    s, p, plan, rt, rights, cmd, bridge, make = env
    cp = tmp_path / "short73"
    monkeypatch.setattr("spl.personal.preparation_bridge73.control_root", lambda d: cp)
    archive = p / "artifacts/lima.tar.gz"
    with tarfile.open(archive, "w:gz") as t:
        i = tarfile.TarInfo("bin/limactl")
        i.mode = 0o755
        i.size = 1
        t.addfile(i, io.BytesIO(b"x"))
    (p / "inputs/lima.yaml").write_text(yaml.safe_dump(lima_template(plan)))
    (p / "inputs/recipe.json").write_text(
        json.dumps(dict(schema_version=1, engine="27.5.1", api="1.47", build="closed-rootfs-image-import-no-pull"))
    )
    for group in ("inputs", "artifacts"):
        for name in plan[group]:
            f = p / group / name
            plan[group][name] = dict(bytes=f.stat().st_size, sha256=hashlib.sha256(f.read_bytes()).hexdigest())
    (p / "plan.json").write_bytes(canonical(plan))
    d = make()
    out = stage(d)
    bridge._event(d, "stage_inputs", "observed", out)
    with tarfile.open(p / "bundle.tar") as t:
        names = t.getnames()
        assert "artifacts/ubuntu.img" not in names and "artifacts/lima.tar.gz" not in names
        assert all(m.mode == 0o600 and m.isfile() for m in t.getmembers())
    recorded = []
    monkeypatch.setattr(cmd, "run", lambda d, step, argv, **kw: recorded.append(argv) or "{}")
    bridge.perform(d, "create_vm")
    assert recorded[0][-1] == str(p / "lima-rendered.yaml")
    config = yaml.safe_load((p / "lima-rendered.yaml").read_text())
    assert config["images"][0]["location"] == str(p / "artifacts/ubuntu.img") and config["mounts"] == []
    assert config["ssh"]["loadDotSSHPubKeys"] is False and config["containerd"] == dict(user=False, system=False)
    assert stat.S_IMODE((p / "components/lima/bin/limactl").stat().st_mode) == 0o700
    bridge.perform(d, "create_vm")  # compiler alone is private; driver journal gates replay
    (p / "components/lima/bin/limactl").write_bytes(b"y")
    with pytest.raises(BackendError, match="changed"):
        bridge.perform(d, "create_vm")


def test_production_service_readback_uses_existing_authority_and_no_native(env, monkeypatch):
    import shutil

    s, p, plan, rt, rights, cmd, bridge, make = env
    tid, gid = canonical_task(s, digest(plan))
    prefix = s.store.home / "tasks" / tid / "environment73"
    prefix.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    shutil.copytree(p, prefix)
    calls = []
    monkeypatch.setattr("spl.personal.preparation_service73.NativeCommands", lambda *a: calls.append(a))
    with s.preparation_session73(tid, gid, plan, digest(plan)) as session:
        assert session.readback()["state"] == "not_started"
        with pytest.raises(BackendError, match="readback_only"):
            session.advance()
    assert calls == []


def test_socket_forward_helper_mux_identity(tmp_path, monkeypatch):
    # Controlled AF_UNIX protocol, not an SSH or guest process.
    from spl.personal import preparation_socket73 as m
    import socket
    import struct
    import threading
    import tempfile
    import shutil

    p = Path(tempfile.mkdtemp(prefix="s73-test-", dir=str(Path("/tmp").resolve())))
    path = p / "engine-control.sock"
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(path))
    path.chmod(0o600)
    server.listen(1)

    def producer():
        conn, _ = server.accept()
        with conn:
            conn.recv(1024)
            conn.sendall(struct.pack("!III", 8, 1, 4))
            conn.recv(1024)
            conn.sendall(struct.pack("!IIII", 12, 0x80000005, 1, 888))

    thread = threading.Thread(target=producer)
    thread.start()
    argv = ["/usr/bin/ssh", "-S", str(path), "-L", str(p / "docker.sock") + ":/run/splime73/engine.sock"]
    monkeypatch.setattr(m, "native_argv", lambda pid: argv)
    monkeypatch.setattr(m, "identity", lambda *a: dict(pid=888, argv=argv))
    monkeypatch.setattr(m, "alive", lambda w: True)
    try:
        assert m.bind_forward(p) == dict(pid=888, argv=argv)
    finally:
        thread.join(2)
        server.close()
        shutil.rmtree(p)
        assert not thread.is_alive()


@pytest.mark.parametrize("field", ["memory_bytes", "cpu_millicores", "processes", "disk_bytes", "control_bytes"])
def test_fixed_recipe_cannot_underreserve(env, field):
    s, p, plan, rt, rights, cmd, bridge, make = env
    v = copy.deepcopy(plan)
    v["limits"][field] = 1
    with pytest.raises(BackendError):
        checked(
            v,
            expected_digest=digest(v),
            owner=v["owner_id"],
            installation=v["installation_id"],
            authority=v["authority_id"],
            prefix=p,
            profile_digest=v["profile_digest"],
            generation=v["generation"],
        )
    assert not cmd.effects


def test_changed_CTL_unknown_cleanup_has_zero_Popen(env, monkeypatch):
    s, p, plan, rt, rights, cmd, bridge, make = env
    d = make()
    install_fake_lima(d)
    native = NativeCommands(s.host)
    bridge.commands = native
    calls = recorder(monkeypatch)
    (p / "components/lima/bin/limactl").write_bytes(b"wrong")
    with s.host.transaction() as c:
        c.execute(
            "UPDATE allocations SET uncertainty='preparation73_unknown' WHERE key IN (?,?)",
            tuple(d.binding["keys"].values()),
        )
    rights.revoked = True
    try:
        with pytest.raises(BackendError, match="input_"):
            native.run(d, "stop_VM", bridge.control_command(d, "stop_VM"), control=True)
        assert not calls
    finally:
        native.close()


def test_partial_unstarted_admission_retirement(env):
    from spl.personal.preparation_bridge73 import retire_unstarted

    s, p, plan, rt, rights, cmd, bridge, make = env
    with s.host.transaction() as c:
        c.execute("DELETE FROM allocations WHERE key=?", (rt.infrastructure["keys"]["storage"],))
    assert retire_unstarted(s.host, plan)["state"] == "unstarted_admission_retired"
    with s.host.transaction() as c:
        assert (
            c.execute("SELECT state FROM allocations WHERE key=?", (rt.infrastructure["keys"]["process"],)).fetchone()[
                0
            ]
            == "released"
        )


def test_guard_init_recover_primary_closes_guard(env, monkeypatch):
    s, *_ = env
    closed = []
    from spl.daemon import host_file_io
    from spl.personal import preparation_bridge73 as m

    close = m.close_owned_guard

    def cleanup(g):
        closed.append(True)
        return close(g)

    with monkeypatch.context() as patch:
        patch.setattr(m, "close_owned_guard", cleanup)
        patch.setattr(host_file_io, "recover", lambda *a: (_ for _ in ()).throw(OSError("recover-primary")))
        with pytest.raises(OSError, match="recover-primary"):
            NativeCommands(s.host)
        assert closed == [True]


def test_HostIO_idempotency_with_explicit_synthetic_producer(env, tmp_path, monkeypatch):
    # Reuse the unchanged precise legacy oracle. Its normal producer performs
    # real inventory, so substitute ONLY its inventory function in this isolated
    # software test; keep all journal/resource assertions intact.
    from . import test_host_io24 as legacy

    host = env[0].host
    monkeypatch.setattr(legacy, "inventory", host.sample)
    isolated = tmp_path / "HostIO-regression"
    isolated.mkdir(mode=0o700)
    legacy.test_closed_profile_idempotency_has_no_resampled_rss(isolated)


def test_owned_guard_close_attempts_both_and_preserves_primary(monkeypatch):
    from spl.personal.preparation_bridge73 import close_owned_guard

    a, b = os.pipe()
    guard = SimpleNamespace(fd=a, root_fd=b)
    close = os.close
    attempts = []

    def broken(fd):
        attempts.append(fd)
        close(fd)
        raise OSError("close-" + str(fd))

    with monkeypatch.context() as patch:
        patch.setattr(os, "close", broken)
        with pytest.raises(OSError, match="close-" + str(a)) as error:
            close_owned_guard(guard)
        assert attempts == [a, b] and len(error.value.cleanup_errors) == 1
    for fd in (a, b):
        with pytest.raises(OSError):
            os.fstat(fd)


def test_preparation_context_body_error_survives_close_failure():
    from spl.personal.preparation_service73 import PreparationSession

    session = PreparationSession.__new__(PreparationSession)

    def fail():
        raise BackendError("close_primary", cleanup_errors=("second_close",))

    session.close = fail
    original = BackendError("body_primary")
    with pytest.raises(BackendError, match="body_primary") as result:
        with session:
            raise original
    assert result.value is original and original.cleanup_errors == ("close_primary", "second_close")


def test_exact_Linux_wheel_filename_bounds(env):
    s, p, plan, rt, rights, cmd, bridge, make = env
    original = "markupsafe-3.0.4-cp313-cp313-manylinux2014_aarch64.manylinux_2_17_aarch64.manylinux_2_28_aarch64.whl"
    assert len(original) == 100

    def validate_name(name):
        value = copy.deepcopy(plan)
        value["artifacts"][name] = dict(bytes=1, sha256="a" * 64)
        return checked(
            value,
            expected_digest=digest(value),
            owner=plan["owner_id"],
            installation=plan["installation_id"],
            authority=plan["authority_id"],
            prefix=p,
            profile_digest=plan["profile_digest"],
            generation=plan["generation"],
        )

    for n in [original, "a" * 128]:
        assert n in validate_name(n)["artifacts"]
    for n in ["a" * 129, "../wheel.whl", "/wheel.whl", ".wheel.whl", "wheel/part.whl"]:
        with pytest.raises(BackendError, match="preparation_input_schema"):
            validate_name(n)


def test_future_operator_canonical_budget_recipe(env):
    import importlib.util

    s, p, plan, rt, rights, cmd, bridge, make = env
    path = Path(__file__).resolve().parents[1] / "fixtures/personal-history/bridge/task_recipe73.py"
    spec = importlib.util.spec_from_file_location("own_task_recipe73", path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    with pytest.raises(ValueError, match="task_executor=False"):
        m.create_owned_preparation_task(s, plan)
    s.engine.close()
    s.engine = None  # stop the fixture-only executor created by explicit synthetic scope selection
    out = m.create_owned_preparation_task(s, plan)
    from spl.personal.preparation_bridge73 import TaskPreparationRights

    assert TaskPreparationRights(s.store, out["task_id"], out["grant_id"], out["plan_digest"]).check(plan)
    task = s.store.task(out["task_id"])
    budget = task["budget"]
    assert (
        budget["max_actions"] == 32
        and budget["max_active_ms"] == 32000
        and budget["used_actions"] == 0
        and budget["reserved_actions"] == 1
    )
    assert not cmd.effects and not s.engine
