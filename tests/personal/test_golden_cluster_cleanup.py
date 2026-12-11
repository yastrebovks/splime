"""Harness-only ownership/exception regressions; not runtime acceptance."""

import gzip
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from .test_golden_fit_diagnostics import load


def test_cluster_inherits_normal_cache_and_keeps_private_data_isolated(monkeypatch):
    module = load("cluster_support")
    monkeypatch.setenv("XDG_CACHE_HOME", "/normal/cache")
    proc = Mock()
    proc.pid = 12345
    monkeypatch.setattr(module.subprocess, "Popen", Mock(return_value=proc))
    monkeypatch.setattr(module, "worker_witness", lambda *args: {"pid": 12345}, raising=False)
    cluster = module.Services().__enter__()
    try:
        cluster.start("test", ["-m", "example"])
        env = module.subprocess.Popen.call_args.kwargs["env"]
        assert env["XDG_CACHE_HOME"] == "/normal/cache"
        assert env["XDG_CONFIG_HOME"] == str(cluster.root / "config")
        assert env["XDG_DATA_HOME"] == str(cluster.root / "data")
    finally:
        for log in cluster.logs:
            log.close()
        cluster.temp.cleanup()


def test_unknown_end_retains_temporary_root_and_finalizer_cannot_delete_it(monkeypatch):
    module = load("cluster_support")
    cluster = module.Services().__enter__()
    root = cluster.root
    (root / "receipt").write_text("retain")
    monkeypatch.setattr(cluster, "_stop_owned", lambda: False, raising=False)
    try:
        with pytest.raises(AssertionError, match="END"):
            cluster.__exit__(None, None, None)
        assert (root / "receipt").read_text() == "retain"
        assert cluster.temp._delete is False
    finally:
        cluster.temp.cleanup()


def test_cleanup_failure_keeps_primary_exception_and_both_diagnostics(monkeypatch, tmp_path):
    module = load("cluster_support")
    monkeypatch.setenv("SPL_GOLDEN_EVIDENCE", str(tmp_path))
    cluster = module.Services()
    primary = TimeoutError("primary https://user:password@example.test/?token=private-query")
    with pytest.raises(TimeoutError) as caught:
        with cluster:
            monkeypatch.setattr(cluster.temp, "cleanup", Mock(side_effect=OSError("cleanup known-secret")))
            cluster.token = "known-secret"
            raise primary
    assert caught.value is primary and cluster.root.exists()
    records = [json.loads(gzip.decompress(path.read_bytes())) for path in tmp_path.glob("cluster-failure-*.json.gz")]
    record = next(value for value in records if value.get("cleanup_errors"))
    text = json.dumps(record)
    assert "TimeoutError" in text and "primary" in text and "OSError" in text and "cleanup" in text
    assert all(secret not in text for secret in ("password", "private-query", "known-secret"))
    # Only the synthetic test root, after no services were started.
    Path(cluster.root).rmdir()


def test_confirmed_empty_cluster_deletes_its_temporary_root():
    module = load("cluster_support")
    with module.Services() as cluster:
        root = cluster.root
    assert not root.exists()


def test_owned_group_must_be_empty_even_after_leader_disappears(monkeypatch):
    module = load("cluster_support")
    cluster = module.Services().__enter__()
    witness = {
        "pid": 12345,
        "pgid": 12345,
        "started_at": 1,
        "kernel_started_at": 1,
        "command": ["owned"],
        "executable": "owned",
    }
    cluster.owned = {12345: witness}
    monkeypatch.setattr(cluster, "_capture_owned", lambda: None, raising=False)
    monkeypatch.setattr(module, "process_state", lambda value: "absent", raising=False)
    monkeypatch.setattr(module, "group_empty", lambda value: False, raising=False)
    monkeypatch.setattr(module, "stop_orphan", Mock(), raising=False)
    try:
        assert cluster._stop_owned() is False
        module.stop_orphan.assert_not_called()
    finally:
        cluster.temp.cleanup()


def test_changed_identity_cannot_authorize_signals_or_root_deletion(monkeypatch):
    module = load("cluster_support")
    cluster = module.Services().__enter__()
    cluster.owned = {12345: {"pid": 12345, "pgid": 12345}}
    monkeypatch.setattr(module, "process_state", lambda value: "alive")
    monkeypatch.setattr(module, "matches_worker", lambda value: False)
    monkeypatch.setattr(module, "stop_orphan", Mock())
    try:
        with pytest.raises(AssertionError, match="identity is unproven"):
            cluster.__exit__(None, None, None)
        assert cluster.root.exists()
        module.stop_orphan.assert_not_called()
    finally:
        cluster.temp.cleanup()


@pytest.mark.parametrize("arguments_changed", [False, True])
def test_ready_freezes_canonical_python_argv_but_rejects_changed_arguments(monkeypatch, arguments_changed):
    module = load("cluster_support")
    cluster = module.Services().__enter__()
    initial = {"pid": 12345, "executable": "/canonical/Python", "command": ["/venv/python", "-m", "spl.daemon"]}
    cluster.owned = {12345: initial}
    process = Mock()
    actual = ["/canonical/Python", "-m", "changed" if arguments_changed else "spl.daemon"]
    process.cmdline.return_value = actual
    process.exe.return_value = initial["executable"]
    monkeypatch.setattr(module.psutil, "Process", lambda pid=None: process)
    monkeypatch.setattr(module, "process_state", lambda value: "alive")
    monkeypatch.setattr(module, "worker_witness", lambda p, command: {**initial, "command": command})
    try:
        if arguments_changed:
            with pytest.raises(AssertionError, match="arguments changed"):
                cluster.ready(lambda: True, Mock(pid=12345))
            assert cluster.owned[12345] is initial
        else:
            cluster.ready(lambda: True, Mock(pid=12345))
            assert cluster.owned[12345]["command"] == actual
    finally:
        cluster.temp.cleanup()
