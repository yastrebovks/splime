"""Round A failure boundaries; real interface/worker execution is GP13–15."""

from uuid import uuid4

import pytest

from .test_local_python import python_service as python_service, source
from spl.personal.local_python.service import PythonFailure
from spl.personal.registry_mcp_service import NativeBackend, tools
from spl.personal.validation import new_id
from spl.personal.database import encode
from spl.personal.local_auth import LocalFailure
from spl.personal.errors import PersonalError


def approve(python, saved):
    return python.approve(saved["id"], {"operation_id": str(uuid4()), "source_digest": saved["source_digest"]})


def test_new_definitions_only_exist_in_core_and_duplicate_names_are_distinct(python_service):
    a = approve(python_service, python_service.save(source()))
    first = tools(python_service)[0]["name"]
    b = approve(python_service, python_service.save(source()))
    exported = tools(python_service)
    assert len({t["name"] for t in exported}) == 2
    assert next(t["name"] for t in exported if t["solution_id"] == a["id"]) == first
    assert a["function_ref"]["object_id"] != b["function_ref"]["object_id"]
    with python_service.store.transaction() as c:
        assert not {"python_solutions", "python_operations"} & {
            r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    record = python_service.service.registry.store.get_object_version(
        a["function_ref"]["version_id"], include_yaml=True
    )
    assert (
        record["kind"] == "function"
        and a["source"]
        in __import__("spl.personal.registry_functions", fromlist=["read_definition"]).read_definition(record)["source"]
    )


def test_corrupt_registry_source_does_not_reuse_approval(python_service):
    saved = approve(python_service, python_service.save(source()))
    store = python_service.service.registry.store
    with store._lock, store._conn:
        store._conn.execute(
            "UPDATE object_versions SET yaml_text=replace(yaml_text,?,?) WHERE id=?",
            ("return n * n", "return n + n", saved["function_ref"]["version_id"]),
        )
    with pytest.raises(PythonFailure, match="changed"):
        python_service._get("solutions", saved["id"])


def test_two_connections_with_the_same_function_cannot_read_each_others_tasks(python_service, monkeypatch):
    from spl.daemon.secret_store import SecretStore

    monkeypatch.setenv("SPL_DAEMON_SECRET_BACKEND", "file")
    service = python_service.service
    service.mcp._secrets = SecretStore(service.store.home)
    saved = approve(python_service, python_service.save(source()))

    def connection():
        return service.registry_mcp.create(
            {"operation_id": str(uuid4()), "name": "test", "exports": [saved["function_ref"]], "expires_seconds": 120}
        )["id"]

    a, b = connection(), connection()
    task = {
        "id": new_id(),
        "solution_id": saved["id"],
        "function_ref": saved["function_ref"],
        "mcp_connection_id": a,
        "state": "unknown",
        "result": None,
    }
    python_service._put("tasks", task)
    assert NativeBackend(service, a).call("status", {"handle": task["id"]})["state"] == "unknown"
    with pytest.raises(PersonalError):
        NativeBackend(service, b).call("result", {"handle": task["id"]})
    with pytest.raises(PersonalError):
        NativeBackend(service, b).call("cancel", {"handle": task["id"]})


def test_revocation_applies_to_cached_protocol_sessions(python_service, monkeypatch):
    from spl.daemon.secret_store import SecretStore

    monkeypatch.setenv("SPL_DAEMON_SECRET_BACKEND", "file")
    service = python_service.service
    service.mcp._secrets = SecretStore(service.store.home)
    saved = approve(python_service, python_service.save(source()))
    body = {"operation_id": str(uuid4()), "name": "test", "exports": [saved["function_ref"]], "expires_seconds": 120}
    connection = service.registry_mcp.create(body)
    assert service.registry_mcp.create(body) == connection
    backend = NativeBackend(service, connection["id"])
    assert backend.call("catalog", {})["tools"]
    service.registry_mcp.revoke(connection["id"], {"operation_id": str(uuid4())})
    with pytest.raises(LocalFailure):
        backend.call("catalog", {})


def test_partial_migration_preserves_original_readback_without_execution(python_service):
    # Invalid pre-upgrade digest is a migration refusal, not authority to fix
    # and approve the source or make the whole old library unreadable.
    value = {
        **source(),
        "entrypoint": "square",
        "id": new_id(),
        "state": "approved",
        "created_at": 1,
        "trust_mode": "trusted_local",
        "notice": "historical",
        "input_schema": {
            "type": "object",
            "properties": {"n": {"type": "integer"}},
            "required": ["n"],
            "additionalProperties": False,
        },
        "input_order": ["n"],
        "source_digest": "0" * 64,
    }
    with python_service.store.transaction() as c:
        c.execute("CREATE TABLE IF NOT EXISTS python_solutions(id TEXT PRIMARY KEY,body TEXT NOT NULL)")
        c.execute("INSERT INTO python_solutions VALUES(?,?)", (value["id"], encode(value)))
    python_service.functions.migrate()
    report = python_service.functions.migration()
    assert report["state"] == "blocked" and report["blocked_ids"] == [value["id"]]
    assert report["imported"] == 0
    read = python_service._get("solutions", value["id"])
    assert read["source"] == value["source"] and read["state"] == "migration_pending"
    with pytest.raises(PythonFailure):
        python_service.run(
            {"operation_id": str(uuid4()), "solution_id": value["id"], "arguments": {"n": 7}, "timeout_seconds": 10}
        )


@pytest.mark.parametrize("failure", ["backup", "core"])
def test_migration_io_failure_keeps_original_source_readable_and_non_executable(python_service, monkeypatch, failure):
    import os
    from pathlib import Path
    from spl.personal.registry_functions import Functions
    from spl.personal.validation import digest

    value = {
        **source(),
        "entrypoint": "square",
        "id": new_id(),
        "state": "approved",
        "created_at": 1,
        "trust_mode": "trusted_local",
        "notice": "historical",
        "input_schema": {
            "type": "object",
            "properties": {"n": {"type": "integer"}},
            "required": ["n"],
            "additionalProperties": False,
        },
        "input_order": ["n"],
    }
    value["source_digest"] = digest({k: value[k] for k in ("source", "dependencies", "entrypoint")})
    with python_service.store.transaction() as c:
        c.execute("CREATE TABLE IF NOT EXISTS python_solutions(id TEXT PRIMARY KEY,body TEXT NOT NULL)")
        c.execute("INSERT INTO python_solutions VALUES(?,?)", (value["id"], encode(value)))
    if failure == "backup":
        original = os.open

        def fail(path, *args, **kwargs):
            if Path(path).name.startswith("function-migration-"):
                raise OSError("injected backup refusal")
            return original(path, *args, **kwargs)

        monkeypatch.setattr("spl.personal.registry_functions.os.open", fail)
    else:

        def fail(*args, **kwargs):
            raise OSError("injected Core refusal")

        monkeypatch.setattr(python_service.service.registry.store, "register_object", fail)
    python_service.functions = Functions(python_service)
    report = python_service.functions.migration()
    assert report["state"] == "blocked" and report["blocked_ids"] == [value["id"]]
    assert report["reason"] == "function_migration_unavailable" and report["imported"] == 0
    saved = python_service._get("solutions", value["id"])
    assert saved["source"] == value["source"] and saved["state"] == "migration_pending"
    with pytest.raises(PythonFailure):
        python_service.run(
            {"operation_id": str(uuid4()), "solution_id": value["id"], "arguments": {"n": 7}, "timeout_seconds": 10}
        )


@pytest.mark.parametrize("old_schema", [22, 23])
def test_pre_migration_schema_reader_is_rejected_before_old_projection_writes(python_service, monkeypatch, old_schema):
    from spl.personal import PersonalStore
    from spl.personal.errors import ErrorCode

    s = python_service.store
    with s.transaction() as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] >= 24
    # The pre-existing compatibility gate in an R1 reader only knows schema22.
    # It must fail before journal/writer setup; it cannot revive old approvals.
    monkeypatch.setattr("spl.personal.database.SCHEMA_VERSION", old_schema)
    with pytest.raises(PersonalError) as refused:
        PersonalStore(s.home, s.installation_id, s.project_id, s.owner_id, reserve_bytes=0)
    assert refused.value.code == ErrorCode.SCHEMA_TOO_NEW


def test_worker_wrapper_does_not_shadow_valid_parameter_names(python_service):
    from spl.daemon.metadata import load_object_ir

    saved = python_service.save(
        source(
            source="def result(definition: int, execute_definition: int, locals: int) -> int:\n    return definition + execute_definition + locals\n"
        )
    )
    record = python_service.service.registry.store.get_object_version(
        saved["function_ref"]["version_id"], include_yaml=True
    )
    root = load_object_ir(record["yaml"], record["entrypoint"]).root
    # Compile the actual generated Core Function body; no controller or mock
    # execution backend. GP15 also runs this IR on the real SDK worker.
    namespace = {}
    exec(
        "def wrapper(definition, execute_definition, locals):\n"
        + "".join("    " + line + "\n" for line in root.body.splitlines()),
        namespace,
    )
    assert namespace["wrapper"](1, 2, 3) == 6


def test_failed_or_excess_sessions_cannot_exhaust_other_connections(python_service, monkeypatch):
    from spl.daemon.secret_store import SecretStore

    monkeypatch.setenv("SPL_DAEMON_SECRET_BACKEND", "file")
    service = python_service.service
    service.mcp._secrets = SecretStore(service.store.home)
    saved = approve(python_service, python_service.save(source()))

    def connection():
        return service.registry_mcp.create(
            {"operation_id": str(uuid4()), "name": "test", "exports": [saved["function_ref"]], "expires_seconds": 120}
        )["id"]

    a, b = connection(), connection()
    manager = service.registry_mcp
    for n in range(64):
        session, result = manager.protocol(
            a, None, {"jsonrpc": "2.0", "id": n, "method": "initialize", "params": {}}, "test"
        )
        assert result["error"]["code"] == -32602
        assert session is None and not manager.sessions
    valid = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}},
    }
    for n in range(8):
        session, result = manager.protocol(a, None, valid, "test")
        assert result["result"]["serverInfo"]["name"] == "splime-approved-solutions"
        assert session in manager.sessions
    with pytest.raises(LocalFailure, match="mcp_session_conflict"):
        manager.protocol(a, None, valid, "test")
    session, result = manager.protocol(b, None, valid, "test")
    assert session in manager.sessions and "result" in result


def test_temporary_mcp_python_requires_a_stable_explicit_interpreter(monkeypatch, tmp_path):
    from spl.personal.registry_mcp_config import config

    monkeypatch.setattr(
        "spl.personal.registry_mcp_config.sys.executable", str(tmp_path / "uv/archive-v0/hash/bin/python")
    )
    with pytest.raises(ValueError, match="Temporary uv/uvx interpreter.*stable"):
        config(tmp_path)
    stable = tmp_path / "stable/bin/python"
    stable.parent.mkdir(parents=True)
    stable.write_text("")
    assert config(tmp_path, str(stable))["mcpServers"]["splime-functions"]["command"] == str(stable)
