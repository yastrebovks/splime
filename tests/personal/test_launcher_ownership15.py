"""Native ownership negatives; simulated telemetry, no native launch or signal."""

import asyncio
import json
import os
import sqlite3
import subprocess
from pathlib import Path
from types import SimpleNamespace as NS
import pytest
from spl.personal import launcher, launcher_ownership15 as own, PersonalError
from spl.personal.deployment15 import write, read


def setup(tmp_path, monkeypatch):
    home = tmp_path / "install/data/home"
    home.mkdir(parents=True, mode=0o700)
    write(home / "deployment15.json", dict(format=15))
    app = Path(own.expected(home))
    app.parent.mkdir(parents=True, mode=0o700)
    app.write_bytes(b"owned stable carrier")
    monkeypatch.setattr(own, "boot_identity", lambda: "boot")
    return home, app


def witness(pid=71):
    return dict(pid=pid, ppid=1, pgid=pid, start="birth" + str(pid), state="S", command="owned applet", boot="boot")


def test_foreign_image_cannot_be_adopted_by_spoofed_argv0(tmp_path, monkeypatch):
    home, app = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(own, "snapshot", lambda pid: {**witness(pid), "command": str(app)})
    monkeypatch.setattr(own, "executable_path", lambda _: "/foreign/python")
    with pytest.raises(RuntimeError, match="process_uncertain"):
        own.register(home, 71)
    assert not (home / "launcher15-owner.json").exists()


def test_distinct_live_carriers_retained_and_deduplicated(tmp_path, monkeypatch):
    home, app = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(own, "snapshot", witness)
    monkeypatch.setattr(own, "executable_path", lambda _: str(app))
    assert own.register(home, 71) is True
    assert own.register(home, 72) is True
    assert own.register(home, 71) is True
    live, known = own.observe(home)
    assert known and {v["pid"] for v in live} == {71, 72}
    assert len(read(home / "launcher15-owner.json")["owners"]) == 2


def test_failed_snapshot_not_positive_end_or_cleanup(tmp_path, monkeypatch):
    home, app = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(own, "snapshot", witness)
    monkeypatch.setattr(own, "executable_path", lambda _: str(app))
    own.register(home, 71)
    monkeypatch.setattr(own, "snapshot", lambda _: None)
    monkeypatch.setattr(own, "absent", lambda _: False)
    monkeypatch.setattr(own.os, "kill", lambda *a: pytest.fail("uncertain witness must not be signalled"))
    live, known = own.observe(home)
    assert len(live) == 1 and not known and own.close(home) is False
    monkeypatch.setattr(own, "absent", lambda _: True)
    assert own.observe(home) == ([], True) and own.close(home) is True


@pytest.mark.parametrize(
    "result", [NS(returncode=1, stdout=b""), NS(returncode=0, stdout=b"bad"), NS(returncode=0, stdout=b"")]
)
def test_failed_or_malformed_census_is_not_absence(monkeypatch, result):
    monkeypatch.setattr(own.subprocess, "run", lambda *a, **k: result)
    assert not own.absent(71)


def test_carrier_file_replacement_retains_unknown_owner(tmp_path, monkeypatch):
    home, app = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(own, "snapshot", witness)
    monkeypatch.setattr(own, "executable_path", lambda _: str(app))
    own.register(home, 71)
    app.write_bytes(b"replaced carrier")
    assert own.observe(home)[1] is False
    monkeypatch.setattr(own.os, "kill", lambda *a: pytest.fail("changed carrier must not be signalled"))
    assert own.close(home) is False


def test_close_targets_all_exact_owned_pids_then_requires_census(tmp_path, monkeypatch):
    home, app = setup(tmp_path, monkeypatch)
    live = {71, 72}
    signals = []
    monkeypatch.setattr(own, "snapshot", lambda pid: witness(pid) if pid in live else None)
    monkeypatch.setattr(own, "executable_path", lambda _: str(app))
    own.register(home, 71)
    own.register(home, 72)

    def kill(pid, sig):
        signals.append(pid)
        live.remove(pid)

    monkeypatch.setattr(own.os, "kill", kill)
    monkeypatch.setattr(own, "absent", lambda pid: pid not in live)
    assert own.close(home) and signals == [71, 72]


@pytest.mark.parametrize("accepted", [False, True])
def test_native_registration_precedes_compute_constructor(tmp_path, monkeypatch, accepted):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    monkeypatch.chdir(home)
    events = []
    monkeypatch.setattr(own, "register", lambda *a: events.append("registered") or accepted)

    def construct(*a, **k):
        events.append("constructed")
        raise RuntimeError("fixture_constructor")

    monkeypatch.setattr(launcher, "LocalService", construct)
    with pytest.raises(RuntimeError, match="fixture_constructor" if accepted else "native_owner_unavailable"):
        asyncio.run(launcher._run(home, 18998, 0, False, native_parent=71))
    assert events == (["registered", "constructed"] if accepted else ["registered"])


def test_host_reserves_extra_carriers_and_preserves_uncertain_observation(tmp_path, monkeypatch):
    import spl.daemon.host_resources as hr
    import spl.daemon.host_file_io as io
    import spl.daemon.host_telemetry as telemetry

    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    write(home / "deployment15.json", dict(format=15))
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE allocations(key,state)")
    c.execute("CREATE TABLE authority(id,home,owner,active)")
    c.execute("INSERT INTO authority VALUES(1,?,?,1)", (str(home), json.dumps(witness(73))))
    monkeypatch.setattr(hr, "controller_live", lambda _: True)
    monkeypatch.setattr(hr, "snapshot", witness)
    monkeypatch.setattr(telemetry, "command", lambda _: "1024")
    monkeypatch.setattr(io, "totals", lambda _: {})
    monkeypatch.setattr(own, "observe", lambda _: ([witness(71), witness(72)], True))
    host = object.__new__(hr.HostAccess)
    r = host._totals(c)
    assert r["cpu_millicores"] == 650 and r["processes"] == 6
    assert r["reserved_memory_bytes"] == 704 << 20 and r["observed_owned_bytes"] == 3 << 20
    monkeypatch.setattr(own, "observe", lambda _: ([witness(71), witness(72)], False))
    r = host._totals(c)
    assert r["unknown_observation_allocations"] == 1 and r["reserved_memory_bytes"] == 704 << 20
    c.close()


@pytest.mark.parametrize("registered", [True, False])
def test_native_busy_before_service_registration_never_leaves_unowned_error_ui(
    tmp_path, monkeypatch, capsys, registered
):
    from spl.personal import deployment15 as d

    events = []

    def register(*args):
        events.append("registered")
        return registered

    def start(**kwargs):
        events.append("start")
        raise d.Refusal("owner_busy")

    manager = NS(
        home=tmp_path, native_helper=lambda: NS(register=register), start=start, native_failure=lambda error: None
    )
    monkeypatch.setattr(d, "Manager", lambda _: manager)
    monkeypatch.setattr(d.sys, "argv", ["bootstrap.py", "native-open", "--destination", str(tmp_path)])
    if registered:
        d.main()
        assert capsys.readouterr().out == "!ERROR15\nowned_start_failed\n"
        assert events == ["registered", "start"]
    else:
        with pytest.raises(SystemExit):
            d.main()
        assert "!ERROR15" not in capsys.readouterr().out and events == ["registered"]


def test_quiesce_without_control_still_requires_native_positive_end(tmp_path, monkeypatch):
    from .test_packaging15 import fixture_manager
    from spl.personal.deployment15 import Refusal

    m = fixture_manager(tmp_path)
    write(m.home / "launcher15-owner.json", dict(owners=[]))
    monkeypatch.setattr(m, "native_helper", lambda **kw: NS(close=lambda _: False))
    with pytest.raises(Refusal, match="native_owner_end_unknown"):
        m.stop()
    assert (m.home / "maintenance15.json").exists()


def test_maintenance_refuses_late_registration_without_forgetting_existing(tmp_path, monkeypatch):
    home, app = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(own, "snapshot", witness)
    monkeypatch.setattr(own, "executable_path", lambda _: str(app))
    own.register(home, 71)
    before = (home / "launcher15-owner.json").read_bytes()
    write(home / "maintenance15.json", dict(pending=True))
    with pytest.raises(own.OwnerError, match="maintenance_pending"):
        own.register(home, 72)
    assert before == (home / "launcher15-owner.json").read_bytes()


def test_bootstrap_loads_only_checked_bytes_ignoring_planted_pyc(tmp_path):
    from spl.personal import deployment15 as d
    import hashlib
    import py_compile

    m = d.Manager(tmp_path / "destination")
    release = m.root / "releases" / "temporary"
    bundle = release / "bundle"
    bundle.mkdir(parents=True, mode=0o700)
    path = bundle / "native-carrier15.py"
    path.write_text("raise RuntimeError('PLANTED_PYC_EXECUTED')\n")
    py_compile.compile(str(path), doraise=True, invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
    path.write_text("checked_value='verified bytes'\n")
    import importlib.util

    spec = importlib.util.spec_from_file_location("unsafe_loader_oracle15", path)
    with pytest.raises(RuntimeError, match="PLANTED_PYC_EXECUTED"):
        spec.loader.exec_module(importlib.util.module_from_spec(spec))
    d.write(bundle / "manifest.json", dict(files={"native-carrier15.py": dict(sha256=d.sha(path))}))
    pin = d.sha(bundle / "manifest.json")
    release.rename(release.with_name(pin))
    d.write(m.config_path, dict(format=15, uid=os.getuid(), destination=str(m.root), instance_id="a" * 32, port=18915))
    d.write(m.root / "CURRENT.json", dict(release=pin))
    assert m.native_helper().checked_value == "verified bytes"
