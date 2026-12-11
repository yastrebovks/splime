"""Docker protocol authority; response data cannot forge process END or ownership."""

from copy import deepcopy
from pathlib import Path
import json
import pytest
from .test_local_python import python_service as python_service


def execute(p, tmp_path, monkeypatch, *, case="ok", payload=None):
    from spl.daemon import docker_source as d

    profile = p.sandbox.settings()["profile"]
    directory = tmp_path / "invocation"
    directory.mkdir()
    (directory / "public").mkdir()
    events = []
    objects = {}
    counter = [0]
    frame = b"" if payload is None else b"\x1eSPLIME_RESULT_V1 " + json.dumps(payload).encode() + b"\n"

    class Engine:
        def __init__(self, *args):
            pass

        def verify(self):
            return {"ID": "owned-engine"}

        def inspect(self, target):
            current = objects.get(target) or next((v for v in objects.values() if v["Name"] == "/" + target), None)
            if case == "missing" and current and current.get("started"):
                return None
            if case == "wrong_labels" and current and current.get("started"):
                return {**current, "Config": {"Labels": {"splime.task": "other-owner"}}}
            return current

        def call(self, method, path, body=None, **kwargs):
            events.append((method, path))
            if path.startswith("/images/"):
                return {"Config": {}}
            if path.startswith("/containers/create"):
                counter[0] += 1
                identity = "a" * 63 + str(counter[0])
                objects[identity] = {
                    "Id": identity,
                    "Name": "/" + path.split("name=")[1],
                    "Config": {"Labels": body["Labels"]},
                    "State": {"Running": False, "Status": "created", "ExitCode": 0, "OOMKilled": False},
                }
                if case == "create_ack_lost":
                    raise OSError("lost create ACK")
                return {"Id": identity}
            identity = path.split("?", 1)[0].split("/")[2] if path.startswith("/containers/") else None
            current = objects.get(identity)
            if path.endswith("/start"):
                current["started"] = True
                current["State"].update(
                    Running=case == "start_ack_lost",
                    Status="running" if case == "start_ack_lost" else "exited",
                    ExitCode=137 if case == "oom" else 7 if case == "nonzero" else 0,
                    OOMKilled=case == "oom",
                )
                if case == "start_ack_lost":
                    raise OSError("lost start ACK")
                return None
            if path.endswith("/kill"):
                current["State"].update(Running=False, Status="exited", ExitCode=137)
                return None
            if "/logs?" in path:
                return b"\x01\x00\x00\x00" + len(frame).to_bytes(4, "big") + frame
            if method == "DELETE" and path.startswith("/containers/"):
                saved = json.loads((directory / "docker-ownership.json").read_text())
                assert saved["end_confirmed"] and saved["end_facts"], "Removal preceded durable exact END"
                assert any(f["cid"] == identity for f in saved["end_facts"])
                return None
            pytest.fail("Unexpected Docker request " + method + " " + path)

    monkeypatch.setattr(d, "Engine", Engine)
    snapshots = []
    job = {
        "docker": {"endpoint": "/controlled/docker.sock", "engine_id": "owned-engine"},
        "sandbox_profile": profile,
        "sandbox_digest": "fixed",
        "sandbox_weakenings": [],
        "sandbox_warnings": {},
        "timeout_seconds": 30,
    }
    value = d.execute_source(
        job, directory, lambda: None, lambda state: snapshots.append(deepcopy(state)), cleanup_continue=lambda: False
    )
    return value, json.loads((directory / "docker-ownership.json").read_text()), events


def test_os_exit_without_a_result_is_known_failure_and_removal_follows_exact_end(python_service, tmp_path, monkeypatch):
    state, proof, events = execute(python_service, tmp_path, monkeypatch)
    assert state["state"] == "failed" and state["error"]["type"] == "InvalidResult" and state["exit_confirmed"]
    assert proof["end_confirmed"] and len(proof["end_facts"]) == 1


@pytest.mark.parametrize("case", ["missing", "wrong_labels"])
def test_missing_container_or_different_owner_never_implies_end(python_service, tmp_path, monkeypatch, case):
    state, proof, events = execute(python_service, tmp_path, monkeypatch, case=case)
    assert state["state"] == "unknown" and not state["exit_confirmed"] and not proof["end_confirmed"]
    assert not any(m in {"DELETE"} or p.endswith("/kill") for m, p in events)


@pytest.mark.parametrize("case", ["create_ack_lost", "start_ack_lost"])
def test_lost_create_or_start_ack_drains_exact_owner_without_replay(python_service, tmp_path, monkeypatch, case):
    state, proof, events = execute(python_service, tmp_path, monkeypatch, case=case)
    assert state["state"] == "failed" and state["exit_confirmed"] and proof["end_confirmed"]
    assert sum("/containers/create" in p for _, p in events) == 1
    assert sum(p.endswith("/start") for _, p in events) == (case == "start_ack_lost")
    assert sum(p.endswith("/kill") for _, p in events) == (case == "start_ack_lost")


def test_untrusted_result_cannot_replace_process_authority(python_service, tmp_path, monkeypatch):
    state, proof, _ = execute(
        python_service,
        tmp_path,
        monkeypatch,
        payload={"state": "succeeded", "result": 1, "error": None, "exit_confirmed": True},
    )
    assert state["state"] == "failed" and state["exit_confirmed"] and proof["end_confirmed"]
    assert state["error"]["type"] == "InvalidResult"


def test_docker_oom_is_reported_from_engine_not_guessed_from_text(python_service, tmp_path, monkeypatch):
    state, proof, _ = execute(python_service, tmp_path, monkeypatch, case="oom")
    assert state["state"] == "failed" and state["exit_confirmed"]
    assert state["error"]["type"] == "ContainerOutOfMemory" and proof["end_facts"][0]["state"]["OOMKilled"]


def test_success_data_never_hides_nonzero_container_exit(python_service, tmp_path, monkeypatch):
    state, proof, _ = execute(
        python_service,
        tmp_path,
        monkeypatch,
        case="nonzero",
        payload={"state": "succeeded", "result": 1, "error": None},
    )
    assert state["state"] == "failed" and state["exit_confirmed"] and state["error"]["exit_code"] == 7


def test_recovery_does_not_create_start_or_replay_source(tmp_path, monkeypatch):
    from spl.daemon import docker_source as d

    record = {
        "endpoint": "/controlled",
        "engine_id": "owner",
        "containers": [{"cid": "a" * 64, "name": "exact", "create_attempted": True, "labels": {"task": "one"}}],
        "networks": [],
        "end_confirmed": False,
    }
    (tmp_path / "docker-ownership.json").write_text(json.dumps(record))
    calls = []

    class Engine:
        def __init__(self, *args):
            pass

        def verify(self):
            return {"ID": "owner"}

        def inspect(self, identity):
            return {
                "Id": "a" * 64,
                "Name": "/exact",
                "Config": {"Labels": {"task": "one"}},
                "State": {"Running": False, "Status": "exited", "ExitCode": 137, "OOMKilled": False},
            }

        def call(self, method, path, **kwargs):
            calls.append((method, path))
            assert method == "DELETE"

    monkeypatch.setattr(d, "Engine", Engine)
    assert d.recover_source(tmp_path) is True and len(calls) == 1
    assert json.loads((tmp_path / "docker-ownership.json").read_text())["recovery"] == "cleanup_only_no_replay"
