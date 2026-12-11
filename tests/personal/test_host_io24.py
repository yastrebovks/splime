"""Closed composite HostIO profiles and persisted sqlite5 compatibility."""

import json
import sqlite3
from copy import deepcopy
from unittest.mock import patch

import pytest
from spl.daemon import host_file_io as io
from spl.daemon.host_resources import HostAuthority
from spl.daemon.host_telemetry import inventory
from spl.personal.errors import PersonalError, ErrorCode
from .fixtures.host_database import historical_host_schema
from .fixtures.controlled_host import allow_controlled_work


def sample(root):
    d = inventory(root)
    d["hardware"]["physical_memory_bytes"] = 32 << 30
    d["readings"]["available_memory"]["value"] = 16 << 30
    return d


def test_closed_profile_idempotency_has_no_resampled_rss(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    host = HostAuthority(tmp_path / "host", home, sample=sample)
    allow_controlled_work(host)
    guard = io.IOGuard(tmp_path / "control")
    assert guard.acquire()
    p = dict(version=1, incremental_bytes=144 << 20, cpu_millicores=1000, processes=1, scope="a" * 64)
    try:
        io.begin(host, guard, "own-key", 12345, profile=p)
        original = io.lookup(host, guard, "own-key")
        assert original["state"] == "running"
        with (
            patch("spl.daemon.host_telemetry.command", side_effect=AssertionError("must not resample")),
            patch.object(host, "sample", side_effect=AssertionError("must not resample telemetry")),
        ):
            assert io.begin(host, guard, "own-key", 12345, profile=p) == original
        for field, value in [
            ("incremental_bytes", 145 << 20),
            ("cpu_millicores", 999),
            ("processes", 2),
            ("scope", "b" * 64),
        ]:
            changed = deepcopy(p)
            changed[field] = value
            with pytest.raises(PersonalError) as e:
                io.begin(host, guard, "own-key", 12345, profile=changed)
            assert e.value.code == ErrorCode.IDEMPOTENCY_CONFLICT
        with pytest.raises(PersonalError) as e:
            io.begin(host, guard, "own-key", 12346, profile=p)
        assert e.value.code == ErrorCode.IDEMPOTENCY_CONFLICT
        assert io.finish(host, guard, "own-key", handles_closed=True)
        with pytest.raises(PersonalError):
            io.begin(host, guard, "own-key", 12345, profile=p)
    finally:
        guard.close()
        host.close()


def test_default_persisted_v5_rows_migrate_without_rewriting_demand(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    root = tmp_path / "host"
    host = HostAuthority(root, home, sample=sample)
    allow_controlled_work(host)
    g = io.IOGuard(tmp_path / "control")
    assert g.acquire()
    io.begin(host, g, "default-key", 4096)
    row = io.lookup(host, g, "default-key")
    d = json.loads(row["demand"])
    assert d["cpu_millicores"] == 100 and d["processes"] == 1 and d["tool_bytes"] >= 16 << 20
    assert io.finish(host, g, "default-key", handles_closed=True)
    g.close()
    host.close()
    # Construct an exact old-schema fixture from this own database; no recovery reset.
    c = sqlite3.connect(root / "host.sqlite3")
    historical_host_schema(c, 5)
    c.commit()
    c.close()
    host = HostAuthority(root, home, sample=sample)
    try:
        with host.transaction() as c:
            assert c.execute("PRAGMA user_version").fetchone()[0] == 14
            assert c.execute("SELECT demand FROM file_io WHERE key=?", ("default-key",)).fetchone()[0] == row["demand"]
            assert c.execute("SELECT count(*) FROM file_io_requests").fetchone()[0] == 0
    finally:
        host.close()


@pytest.mark.parametrize(
    "bad",
    [
        {},
        dict(version=True, incremental_bytes=1, cpu_millicores=1, processes=1, scope="x"),
        dict(version=2, incremental_bytes=1, cpu_millicores=1, processes=1, scope="x"),
        dict(version=1, incremental_bytes=0, cpu_millicores=1, processes=1, scope="x"),
        dict(version=1, incremental_bytes=1, cpu_millicores=1, processes=1, scope=""),
    ],
)
def test_invalid_profile_is_closed(bad):
    with pytest.raises(PersonalError):
        io.requested_profile(1, bad)


def test_running_default_row_without_requested_metadata_retries(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    h = HostAuthority(tmp_path / "host", home, sample=sample)
    allow_controlled_work(h)
    g = io.IOGuard(tmp_path / "control")
    assert g.acquire()
    try:
        io.begin(h, g, "legacy", 0)
        with h.transaction() as c:
            c.execute("DELETE FROM file_io_requests WHERE key=?", ("legacy",))
        assert io.begin(h, g, "legacy", 0)["state"] == "running"
        p = dict(version=1, incremental_bytes=144 << 20, cpu_millicores=1000, processes=1, scope="a" * 64)
        with pytest.raises(PersonalError) as e:
            io.begin(h, g, "legacy", 0, profile=p)
        assert e.value.code == ErrorCode.IDEMPOTENCY_CONFLICT
        assert io.finish(h, g, "legacy", handles_closed=True)
    finally:
        g.close()
        h.close()


@pytest.fixture
def file_io_session(monkeypatch):
    from spl.personal import os_session

    state = {"boot": "a" * 64}
    monkeypatch.setattr(io, "boot_identity", lambda: state["boot"])
    monkeypatch.setattr(
        os_session,
        "session_witness",
        lambda: {
            "provider": "darwin-kern.bootsessionuuid-v1",
            "session_uuid": "055f8330-5b26-4bb8-a9c5-81bebfc7191c",
            "legacy_boot_sha256": state["boot"],
        },
    )
    return state


def test_retry_and_finish_across_clock_drift_preserve_controller(tmp_path, file_io_session):
    home = tmp_path / "home"
    home.mkdir()
    host = HostAuthority(tmp_path / "host", home, sample=sample)
    allow_controlled_work(host)
    guard = io.IOGuard(tmp_path / "control")
    assert guard.acquire()
    try:
        io.begin(host, guard, "clock-drift", 12345)
        saved = io.lookup(host, guard, "clock-drift")
        assert json.loads(saved["controller"])["version"] == 2
        file_io_session["boot"] = "b" * 64
        with (
            patch("spl.daemon.host_telemetry.command", side_effect=AssertionError("must not resample")),
            patch.object(host, "sample", side_effect=AssertionError("must not resample")),
        ):
            assert io.begin(host, guard, "clock-drift", 12345) == saved
        with host.transaction() as c:
            totals = io.totals(c)
        assert totals["observed_owned_bytes"] > 0 and totals["unknown_observation_allocations"] == 0
        assert not io.finish(host, guard, "clock-drift", handles_closed=False)
        assert io.finish(host, guard, "clock-drift", handles_closed=True)
        ended = io.lookup(host, guard, "clock-drift")
        assert ended["state"] == "ended"
        assert all(ended[k] == saved[k] for k in ("owner", "controller", "demand", "epoch"))
    finally:
        guard.close()
        host.close()


def test_retain_and_retire_across_clock_drift_preserve_disk_charge(tmp_path, file_io_session):
    home = tmp_path / "home"
    home.mkdir()
    host = HostAuthority(tmp_path / "host", home, sample=sample)
    allow_controlled_work(host)
    guard = io.IOGuard(tmp_path / "control")
    assert guard.acquire()
    try:
        io.begin(host, guard, "runtime", 12345)
        original = io.lookup(host, guard, "runtime")
        file_io_session["boot"] = "b" * 64
        assert not io.retain_runtime(host, guard, "runtime", handles_closed=False)
        assert io.retain_runtime(host, guard, "runtime", handles_closed=True)
        with host.transaction() as c:
            assert io.totals(c)["disk_bytes"] == 12345
        io.begin(host, guard, "cleanup", 0)
        cleanup = io.lookup(host, guard, "cleanup")
        file_io_session["boot"] = "c" * 64
        assert not io.retire_runtime(host, guard, "runtime", "cleanup", files_removed=False)
        assert io.retire_runtime(host, guard, "runtime", "cleanup", files_removed=True)
        assert io.finish(host, guard, "cleanup", handles_closed=True)
        for key, saved in [("runtime", original), ("cleanup", cleanup)]:
            row = io.lookup(host, guard, key)
            assert row["state"] == "ended"
            assert all(row[k] == saved[k] for k in ("owner", "controller", "demand", "epoch"))
    finally:
        guard.close()
        host.close()


def test_legacy_running_controller_remains_strict_and_unchanged(tmp_path, file_io_session):
    home = tmp_path / "home"
    home.mkdir()
    host = HostAuthority(tmp_path / "host", home, sample=sample)
    allow_controlled_work(host)
    guard = io.IOGuard(tmp_path / "control")
    assert guard.acquire()
    legacy = {k: v for k, v in io.controller().items() if k != "os_session"}
    legacy["version"] = 1
    try:
        # The archived producer emitted this exact v1 shape; do not promote it.
        with patch.object(io, "controller", return_value=legacy):
            io.begin(host, guard, "legacy-controller", 0)
        saved = io.lookup(host, guard, "legacy-controller")
        file_io_session["boot"] = "b" * 64
        with pytest.raises(PersonalError) as error:
            io.begin(host, guard, "legacy-controller", 0)
        assert error.value.code == ErrorCode.PROCESS_UNCERTAIN
        assert io.observation(legacy) == "unknown"
        assert not io.finish(host, guard, "legacy-controller", handles_closed=True)
        assert io.lookup(host, guard, "legacy-controller") == saved
        file_io_session["boot"] = "a" * 64
        assert io.finish(host, guard, "legacy-controller", handles_closed=True)
        assert io.lookup(host, guard, "legacy-controller")["controller"] == saved["controller"]
    finally:
        guard.close()
        host.close()


def test_totals_deduplicates_same_process_across_legacy_clock_values(file_io_session, monkeypatch):
    first = io.controller()
    file_io_session["boot"] = "b" * 64
    second = io.controller()
    calls = []

    def rss(argv):
        calls.append(argv)
        assert len(calls) == 1
        return "1024"

    monkeypatch.setattr("spl.daemon.host_telemetry.command", rss)
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    try:
        c.execute("CREATE TABLE file_io(controller,demand,state)")
        demand = dict(tool_bytes=1024, cpu_millicores=100, processes=1, disk_bytes=7)
        for proof in (first, second):
            c.execute("INSERT INTO file_io VALUES(?,?,?)", (json.dumps(proof), json.dumps(demand), "running"))
        totals = io.totals(c)
        assert totals["observed_owned_bytes"] == 1024 * 1024
        assert totals["reserved_memory_bytes"] == 2048 and totals["disk_bytes"] == 14
        assert totals["unknown_observation_allocations"] == 0 and len(calls) == 1
    finally:
        c.close()


@pytest.mark.parametrize("changed", ["pid", "start", "argv", "session", "malformed"])
def test_changed_controller_cannot_release_running_io(tmp_path, file_io_session, changed):
    home = tmp_path / "home"
    home.mkdir()
    host = HostAuthority(tmp_path / "host", home, sample=sample)
    allow_controlled_work(host)
    guard = io.IOGuard(tmp_path / "control")
    assert guard.acquire()
    try:
        io.begin(host, guard, "own-io", 0)
        saved = io.lookup(host, guard, "own-io")
        current = io.controller()
        if changed == "pid":
            current["pid"] += 1
        elif changed == "start":
            current["start"] = "different birth"
        elif changed == "argv":
            current["argv"] = ["/usr/bin/python", "another-controller"]
        elif changed == "session":
            current["os_session"]["session_uuid"] = "155f8330-5b26-4bb8-a9c5-81bebfc7191c"
        else:
            current["os_session"] = None
        with patch.object(io, "controller", return_value=current):
            with pytest.raises(PersonalError) as error:
                io.begin(host, guard, "own-io", 0)
            assert error.value.code == ErrorCode.PROCESS_UNCERTAIN
            assert not io.finish(host, guard, "own-io", handles_closed=True)
            assert not io.retain_runtime(host, guard, "own-io", handles_closed=True)
        assert io.lookup(host, guard, "own-io") == saved
        assert io.finish(host, guard, "own-io", handles_closed=True)
    finally:
        guard.close()
        host.close()
