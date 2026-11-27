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
