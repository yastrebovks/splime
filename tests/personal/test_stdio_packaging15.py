"""Real installed stdio discovery, metadata fixture only; no Task/VM/Core body."""

from pathlib import Path
import sys
from .test_mcp14 import mcp as mcp, setup as setup
from spl.personal.deployment15 import write


def test_current_installed_component_real_stdio_discovery_and_cleanup(mcp, monkeypatch):
    s, wire, body = mcp
    assert "site-packages" in Path(sys.modules["spl"].__file__).parts
    write(s.store.home / "deployment15.json", dict(format=15))
    monkeypatch.chdir(s.store.home)  # Same explicit launcher contract as installed daemon.
    from spl.daemon.secret_store import SecretStore

    monkeypatch.setenv("SPL_DAEMON_SECRET_BACKEND", "file")
    s.mcp._secrets = SecretStore(s.store.home)
    s.mcp.create(body)
    try:
        assert s.mcp.activate_control()
        cfg = s.mcp.config(body["id"])
        assert cfg["available"] and next(iter(cfg["config"]["mcpServers"].values()))["command"] == sys.executable
        result = s.mcp.check(body["id"])
        assert (
            result["status"] == "handshake_discovery_pass"
            and result["tasks_created"] == 0
            and result["server_exit"] == 0
        )
        assert not s.tasks() and wire.launches == 0
        with s.host.transaction() as c:
            assert not c.execute("SELECT 1 FROM file_io WHERE state!='ended'").fetchone()
    finally:
        from spl.personal import new_id
        import json

        s.mcp.change(
            body["id"], "revoke", dict(operation_id=new_id(), expected_revision=s.mcp.get(body["id"])["revision"])
        )
        assert json.loads((s.store.home / "daemon-secrets.json").read_bytes()) == {}
