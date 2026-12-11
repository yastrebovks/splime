"""Trusted-local boundaries. Golden paths cover actual public execution separately."""

import json
from pathlib import Path
from uuid import uuid4

import pytest
from spl.personal.local_service import LocalService
from spl.personal.local_python import environment
from spl.personal.local_python.service import PythonFailure
from spl.personal.validation import new_id


@pytest.fixture
def python_service(tmp_path, monkeypatch):
    monkeypatch.setenv("SPL_PERSONAL_HOST_ROOT", str(tmp_path / "host"))
    service = LocalService(tmp_path / "personal", tuple(new_id() for _ in range(3)), reserve_bytes=0)
    yield service.local_python
    service.close()


def source(**changes):
    return {
        **dict(
            operation_id=str(uuid4()),
            source="def square(n: int) -> int:\n    return n * n\n",
            filename="square.py",
            entrypoint=None,
            name=None,
            dependencies=[],
            provenance="owner",
        ),
        **changes,
    }


def test_save_never_executes_source_and_operation_is_bound(python_service, tmp_path):
    value = source()
    marker = tmp_path / "unexpected"
    value["source"] = f'open({str(marker)!r}, "w").write("executed")\n' + value["source"]
    saved = python_service.save(value)
    assert saved["state"] == "draft" and not marker.exists()
    assert python_service.save(value) == saved
    with pytest.raises(PythonFailure) as error:
        python_service.save({**value, "name": "changed"})
    assert error.value.code == "idempotency_conflict"


@pytest.mark.parametrize("provenance", ["generated", "external"])
def test_non_owner_source_is_not_approved(python_service, provenance):
    value = source()
    value["provenance"] = provenance
    saved = python_service.save(value)
    with pytest.raises(PythonFailure) as error:
        python_service.approve(saved["id"], {"operation_id": str(uuid4()), "source_digest": saved["source_digest"]})
    assert error.value.status == 403
    assert python_service._get("solutions", saved["id"])["state"] == "draft"


def test_approval_is_bound_to_exact_source_and_dependencies(python_service):
    saved = python_service.save(source())
    with pytest.raises(PythonFailure) as error:
        python_service.approve(saved["id"], {"operation_id": str(uuid4()), "source_digest": "0" * 64})
    assert error.value.code == "source_changed"


@pytest.mark.parametrize(
    "requirement", ["--index-url=https://example.invalid", "numpy @ https://example.invalid/numpy.whl"]
)
def test_only_pypi_requirements_not_options_or_urls(python_service, requirement):
    value = source()
    value["dependencies"] = [requirement]
    with pytest.raises(PythonFailure) as error:
        python_service.save(value)
    assert error.value.code == "invalid_dependencies"


@pytest.mark.parametrize("exit_confirmed", [False, True])
def test_terminal_cancellation_is_not_published_before_supervisor_exit(python_service, exit_confirmed):
    entity = new_id()
    directory = python_service.root / entity
    directory.mkdir()
    python_service._put("tasks", {"id": entity, "state": "cancelling", "revision": 1, "exit_confirmed": False})
    (directory / "status.json").write_text(json.dumps({"state": "cancelled", "exit_confirmed": exit_confirmed}))
    assert python_service._snapshot(entity)["state"] == "cancelling"
    final = python_service._snapshot(entity, terminal=True)
    assert final["state"] == ("cancelled" if exit_confirmed else "unknown")


def test_missing_python_has_install_guidance_without_traceback(monkeypatch):
    monkeypatch.setattr(environment.sys, "executable", "/nonexistent/r1-python")
    monkeypatch.setattr(environment.shutil, "which", lambda name: None)
    with pytest.raises(environment.EnvironmentError) as error:
        environment.find_python()
    assert "Python 3.13" in str(error.value) and "python.org" in str(error.value)
    assert "Traceback" not in str(error.value)


def test_cancelling_does_not_revert_to_running_during_poll(python_service):
    entity = new_id()
    directory = python_service.root / entity
    directory.mkdir()
    python_service._put("tasks", {"id": entity, "state": "cancelling", "revision": 1, "exit_confirmed": False})
    (directory / "status.json").write_text(json.dumps({"state": "running", "exit_confirmed": False}))
    assert python_service._snapshot(entity)["state"] == "cancelling"


@pytest.mark.parametrize("annotation", ["complex", "dict[int, str]", "list[complex]"])
def test_signature_refusal_names_parameter_and_type(python_service, annotation):
    with pytest.raises(PythonFailure) as error:
        python_service.save(source(source=f"def public(payload: {annotation}):\n    return payload\n"))
    assert "payload" in error.value.public_message and annotation in error.value.public_message


def test_signature_defaults_are_validated_without_execution():
    from spl.personal.source_signature import inspect_source

    for default in ['"wrong"', "dangerous()"]:
        result = inspect_source({"text": f"def public(x: int = {default}):\n    return x\n", "entrypoint": None})
        assert result["functions"][0]["supported"] is False


def test_json_result_rejects_cycles_and_unsupported_nested_types():
    from spl.personal.local_python.runner import json_result

    cycle = []
    cycle.append(cycle)
    for value in [cycle, {"nested": object()}, {1: "non-string key"}]:
        with pytest.raises(TypeError, match="Return a JSON-compatible value"):
            json_result(value)


def test_existing_r1_record_recovers_order_without_changing_approval(python_service):
    saved = python_service.save(source(source="def public(z: int, a: int):\n    return z + a\n"))
    approved = python_service.approve(
        saved["id"], {"operation_id": str(uuid4()), "source_digest": saved["source_digest"]}
    )
    approved.pop("input_order")
    # Seed the actual retired storage boundary. New Core versions are immutable
    # and cannot be rewritten with the old private _put helper.
    legacy_id = new_id()
    for key in ("function_ref", "function_id", "execution_digest", "kind", "version"):
        approved.pop(key, None)
    approved["id"] = legacy_id
    from spl.personal.database import encode

    with python_service.store.transaction() as c:
        c.execute("CREATE TABLE IF NOT EXISTS python_solutions(id TEXT PRIMARY KEY,body TEXT NOT NULL)")
        c.execute("INSERT INTO python_solutions VALUES(?,?)", (legacy_id, encode(approved)))
    python_service.functions.migrate()
    for value in [
        python_service._get("solutions", legacy_id),
        next(v for v in python_service.list("solutions") if v["id"] == legacy_id),
    ]:
        assert value["input_order"] == ["z", "a"]
        assert value["state"] == "approved" and value["source_digest"] == saved["source_digest"]
