"""Synthetic Host/identity seam; exact authority tests, NO physical proof."""

import copy
import sys
from pathlib import Path
import pytest
from spl.personal import new_id, PersonalError
from spl.personal.mcp_resources14 import ControlPermit, DEMAND
from spl.personal.local_auth import LocalFailure
from .test_mcp14 import mcp as mcp, setup as setup, connect


@pytest.mark.parametrize("alias", [False, True])
def test_transport_only_off_gate_keeps_capacity_policy_and_exact_process_binding(mcp, monkeypatch, alias):
    s, w, b = mcp
    connect(s, b)
    if alias and sys.platform != "darwin":
        pytest.skip("macOS known framework alias")
    exe = str(Path(sys.base_prefix) / "Resources/Python.app/Contents/MacOS/Python") if alias else sys.executable
    proof = dict(
        pid=12345,
        pgid=12345,
        ppid=12344,
        argv=[
            exe,
            "-I",
            "-B",
            "-m",
            "spl.personal.mcp_wrapper14",
            "--home",
            str(s.store.home),
            "--connection",
            b["id"],
            "--harness",
        ],
        fixture="NO OS PROCESS",
    )
    monkeypatch.setattr("spl.personal.mcp_wrapper14.verify_component", lambda: dict(digest="f" * 64))
    monkeypatch.setattr("spl.personal.mcp_resources14.identity", lambda *a: copy.deepcopy(proof))
    monkeypatch.setattr("spl.personal.mcp_resources14.alive", lambda _: True)
    monkeypatch.setattr("spl.daemon.host_resources.alive", lambda _: True)
    monkeypatch.setattr("spl.daemon.host_resources.ended", lambda _: True)
    monkeypatch.setattr(
        "spl.personal.dispatch_process.terminate_owned", lambda _: (_ for _ in ()).throw(AssertionError("no real kill"))
    )
    life = s.host.lifecycle()
    s.host.mutate(
        "lifecycle", dict(schema_version=1, operation_id=new_id(), expected_revision=life["revision"], action="stop")
    )
    permit = ControlPermit(s.mcp)
    key = "mcp14:" + new_id()
    bootstrap = key.removeprefix("mcp14:")
    try:
        entry = permit.prepare(b["id"], proof["pid"], bootstrap, harness=True)
        with s.host.transaction() as c:
            assert c.execute("SELECT state FROM allocations WHERE key=?", (key,)).fetchone()[0] == "reserved"
        with pytest.raises(PersonalError):
            s.host.request(
                entry["scope"], key, dict(DEMAND, processes=1), consumer=entry["consumer"], _control14=permit
            )
        with pytest.raises(PersonalError):
            s.host.request(
                entry["scope"], key + "foreign", copy.deepcopy(DEMAND), consumer=entry["consumer"], _control14=permit
            )
        with pytest.raises(PersonalError):
            with s.host.start_fence(key, preparation=True, _control14=permit):
                pass
        policy = s.host.policy()
        limits = dict(policy["limits"], processes=1)
        s.host.mutate(
            "policy", dict(schema_version=1, operation_id=new_id(), expected_revision=policy["revision"], limits=limits)
        )
        with pytest.raises(PersonalError):
            with s.host.start_fence(key, _control14=permit):
                pass
        assert not s.tasks() and not w.calls
    finally:
        permit.close()
    assert s.host._mcp_control14 is None


def test_partial_bridge_startup_releases_permit_and_preserves_foreign_socket_path(mcp):
    s, w, b = mcp
    connect(s, b)
    from spl.personal.mcp_bridge14 import MCPBridge

    path = s.store.home / "mcp14.sock"
    path.write_bytes(b"OWN TEST CANARY")
    with pytest.raises((PersonalError, LocalFailure)):
        MCPBridge(s.mcp)
    assert path.read_bytes() == b"OWN TEST CANARY" and s.host._mcp_control14 is None and s.mcp.bridge is None


def test_chmod_failure_after_bind_removes_only_own_created_socket(mcp, monkeypatch):
    from tempfile import TemporaryDirectory
    from types import SimpleNamespace
    from spl.personal.mcp_bridge14 import MCPBridge
    import os

    s, w, b = mcp
    # A short disposable UDS path is required on macOS. No child/Task starts.
    with TemporaryDirectory(prefix="spl-mcp14-") as folder:
        home = Path(folder)
        connections = SimpleNamespace(service=s, store=SimpleNamespace(home=home), bridge=None)
        chmod = os.chmod

        def fail(path, mode, *a, **kw):
            if Path(path) == home / "mcp14.sock":
                raise OSError("fixture chmod failure after owned bind")
            return chmod(path, mode, *a, **kw)

        monkeypatch.setattr("spl.personal.mcp_bridge14.os.chmod", fail)
        with pytest.raises(OSError):
            MCPBridge(connections)
        assert not (home / "mcp14.sock").exists() and connections.bridge is None and s.host._mcp_control14 is None
