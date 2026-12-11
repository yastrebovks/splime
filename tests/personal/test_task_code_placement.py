import time
import pytest
from .test_local_python import python_service as python_service, source
from spl.personal.local_python.service import PythonFailure
from spl.personal.validation import new_id


def approve_host(p, provenance="generated", text=None):
    f = p.save(source(provenance=provenance, **({"source": text} if text else {})))
    manager = p.service.code_placements
    review = manager.review(f["id"], {"source_digest": f["source_digest"], "consent_metadata_lookup": True})
    value = {
        "operation_id": new_id(),
        "source_digest": f["source_digest"],
        "confirmations": ["host_" + provenance + "_code"],
        "review_id": review["id"],
        "review_digest": review["digest"],
    }
    return f, manager.approve(f["id"], value), value


@pytest.mark.parametrize("provenance", ["generated", "external"])
def test_host_approval_binds_version_and_lock_without_reclassifying_provenance(python_service, provenance):
    p = python_service
    old, new, value = approve_host(p, provenance)
    assert old["state"] == "draft" and old["trust_mode"] == "docker_sandbox"
    assert new["state"] == "approved" and new["provenance"] == provenance and new["trust_mode"] == "host_consented_code"
    assert new["function_ref"] != old["function_ref"] and new["execution_digest"] != old["execution_digest"]
    assert new["dependency_lock"]["packages"] == []
    assert p.service.code_placements.approve(old["id"], value)["id"] == new["id"]
    next_version = p.save(
        source(provenance=provenance, source="def square(n: int) -> int:\n    return n + 1\n"),
        function_id=new["function_id"],
    )
    assert (
        next_version["trust_mode"] == "docker_sandbox"
        and next_version["state"] == "draft"
        and "code_placement" not in next_version
    )
    p.service.placements.revoke(new["code_placement"]["id"])
    with pytest.raises(PythonFailure) as error:
        p.run({"operation_id": new_id(), "solution_id": new["id"], "arguments": {"n": 2}, "timeout_seconds": 5})
    assert error.value.code == "placement_consent_required"


def test_revoking_host_consent_stops_running_code_with_end(python_service):
    p = python_service
    p.setup({"operation_id": new_id()})
    _, f, _ = approve_host(p, text="def square(n: int) -> int:\n    import time\n    time.sleep(30)\n    return n\n")
    task = p.run({"operation_id": new_id(), "solution_id": f["id"], "arguments": {"n": 2}, "timeout_seconds": 40})
    deadline = time.monotonic() + 10
    while task["state"] == "queued" and time.monotonic() < deadline:
        time.sleep(0.03)
        task = p.task(task["id"])
    p.service.placements.revoke(f["code_placement"]["id"])
    while not task["exit_confirmed"] and time.monotonic() < deadline:
        time.sleep(0.05)
        task = p.task(task["id"])
    assert task["state"] == "cancelled" and task["exit_confirmed"] and task["result"] is None


def test_model_placement_is_platform_specific_and_revocation_fences_cached_decision(python_service, monkeypatch):
    p = python_service
    placements = p.service.placements
    profile = p.service.local_ai.profile("whisper-base")
    choice = placements.choose(
        "whisper.cpp",
        {"placement": "host", "risk_tier": "A", "confirmations": ["host_not_isolated"], "engine_version": "v1.9.6"},
    )
    assert placements.resolve(profile)["id"] == choice["id"]
    monkeypatch.setattr("spl.personal.runtime_placements.platform.machine", lambda: "another-machine")
    assert placements.resolve(profile) is None
    monkeypatch.undo()
    placements.revoke(choice["id"])
    assert placements.resolve(profile) is None


def test_revoking_latest_choice_does_not_reactivate_an_older_host_permission(python_service):
    p = python_service
    placements = p.service.placements
    profile = p.service.local_ai.profile("whisper-base")
    value = {"placement": "host", "risk_tier": "A", "confirmations": ["host_not_isolated"], "engine_version": "v1.9.6"}
    placements.choose("whisper.cpp", value)
    latest = placements.choose("whisper.cpp", value)
    placements.revoke(latest["id"])
    assert placements.resolve(profile) is None


@pytest.mark.parametrize("host", [False, True])
def test_reviewed_dependency_lock_keeps_python_and_package_versions_distinct(tmp_path, monkeypatch, host):
    import json
    import sys
    from pathlib import Path
    from types import SimpleNamespace
    from spl.personal.sandbox_dependencies import resolve
    from spl.personal.validation import digest

    sha = "4f1d9991f5acc0ca119f9d443620b77f9d6b33703e51011c16baf57afb285fc6"

    def prepare(command, env, **kwargs):
        output = Path(command[command.index("--output-file") + 1])
        output.write_text(
            'lock-version = "1.0"\n[[packages]]\nname = "colorama"\nversion = "0.4.6"\n[[packages.wheels]]\nurl = "https://files.pythonhosted.org/packages/fixture/colorama-0.4.6-py2.py3-none-any.whl"\nsize = 25335\n[packages.wheels.hashes]\nsha256 = "'
            + sha
            + '"\n'
        )
        return {"id": new_id(), "state": "succeeded", "exit_confirmed": True}

    monkeypatch.setattr("spl.personal.sandbox_dependencies.uv_binary", lambda: sys.executable)
    lock = resolve(
        ["colorama==0.4.6"],
        tmp_path,
        machine="arm64",
        python=SimpleNamespace(start_preparation=prepare),
        operation_id=new_id(),
        host=host,
    )
    wire = json.loads(json.dumps(lock))
    expected_python = f"{sys.version_info.major}.{sys.version_info.minor}" if host else "3.13"
    assert wire["python_version"] == expected_python and wire["packages"][0]["version"] == "0.4.6"
    assert lock["digest"] == digest({k: v for k, v in lock.items() if k != "digest"})


def test_data_weights_do_not_downgrade_python_runtime_or_reuse_a_lower_risk_decision(python_service):
    service = python_service.service
    profile = service.local_ai.profile("vosk-tts-ru-0.9-multi")
    placements = service.placements
    assert profile["risk"] == {"weights": "data", "engine_tier": "B"}
    placements.choose(
        "onnxruntime",
        {"placement": "host", "risk_tier": "A", "confirmations": ["host_not_isolated"], "engine_version": "1.32.0"},
    )
    assert placements.resolve(profile) is None
    choice = placements.choose(
        "onnxruntime",
        {"placement": "host", "risk_tier": "B", "confirmations": ["host_not_isolated"], "engine_version": "1.32.0"},
    )
    assert placements.resolve(profile)["id"] == choice["id"]
    placements.revoke(choice["id"])
    assert placements.resolve(profile) is None
