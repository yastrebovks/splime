"""Draft deterministic cancellation race: child exit cannot erase a saved cancel."""

from pathlib import Path
import json
import os
import sys
from types import SimpleNamespace
from spl.personal.local_python import supervisor
from spl.personal.local_python.environment import write_json


def test_cancel_saved_as_the_worker_exits_still_returns_cancelled(tmp_path, monkeypatch):
    read_fd, owner_fd = os.pipe()
    job = tmp_path / "job.json"
    write_json(
        job,
        {
            "server_command": ["controlled-worker"],
            "commands": [],
            "environment_ready": None,
            "dependencies": [],
            "timeout_seconds": 30,
            "worker_result": str(tmp_path / "result.json"),
        },
    )

    def exited_worker(*args, **kwargs):
        # The owner cancellation is persisted after the pre-spawn check, and
        # the worker has already exited by the first poll. No process is spawned.
        (tmp_path / "cancel").touch()
        streams = {}
        for name in ("stdout", "stderr"):
            r, w = os.pipe()
            os.close(w)
            streams[name] = os.fdopen(r, "rb")
        return SimpleNamespace(pid=os.getpid(), returncode=0, poll=lambda: 0, **streams)

    monkeypatch.setattr(supervisor.subprocess, "Popen", exited_worker)
    monkeypatch.setattr(supervisor, "end_tree", lambda _: True)
    monkeypatch.setattr(sys, "argv", ["supervisor", str(job), str(read_fd)])
    try:
        supervisor.main()
    finally:
        os.close(owner_fd)
    result = json.loads((tmp_path / "status.json").read_text())
    assert result["state"] == "cancelled" and result["exit_confirmed"], result


def test_worker_result_cannot_replace_model_accounting_or_process_authority(tmp_path, monkeypatch):
    read_fd, owner_fd = os.pipe()
    job = tmp_path / "job.json"
    result = tmp_path / "result.json"
    write_json(
        job,
        {
            "server_command": ["controlled-worker"],
            "commands": [],
            "environment_ready": None,
            "dependencies": [],
            "timeout_seconds": 30,
            "worker_result": str(result),
        },
    )
    write_json(
        result,
        {
            "state": "succeeded",
            "result": {"ok": True},
            "error": None,
            "exit_confirmed": False,
            "model_calls": [],
            "model_usage": {"calls": 0, "tokens": 0},
            "admission": {"demand": {}},
            "supervisor": {"pid": 123},
        },
    )

    def exited_worker(*args, **kwargs):
        streams = {}
        for name in ("stdout", "stderr"):
            r, w = os.pipe()
            os.close(w)
            streams[name] = os.fdopen(r, "rb")
        return SimpleNamespace(pid=os.getpid(), returncode=0, poll=lambda: 0, **streams)

    monkeypatch.setattr(supervisor.subprocess, "Popen", exited_worker)
    monkeypatch.setattr(supervisor, "end_tree", lambda _: True)
    monkeypatch.setattr(sys, "argv", ["supervisor", str(job), str(read_fd)])
    try:
        supervisor.main()
    finally:
        os.close(owner_fd)
    status = json.loads((tmp_path / "status.json").read_text())
    assert status["state"] == "succeeded" and status["result"] == {"ok": True} and status["exit_confirmed"]
    assert not {"model_calls", "model_usage", "admission", "supervisor"} & set(status)


def _function_exit(tmp_path, monkeypatch, *, code, payload):
    read_fd, owner_fd = os.pipe()
    job = tmp_path / "job.json"
    result = tmp_path / "result.json"
    write_json(
        job,
        {
            "python": "controlled-worker",
            "runner": "controlled-runner.py",
            "commands": [],
            "environment_ready": None,
            "dependencies": [],
            "timeout_seconds": 30,
            "worker_result": str(result),
        },
    )
    if payload is not None:
        write_json(result, payload)

    def exited(*args, **kwargs):
        streams = {}
        for name in ("stdout", "stderr"):
            r, w = os.pipe()
            os.close(w)
            streams[name] = os.fdopen(r, "rb")
        return SimpleNamespace(pid=os.getpid(), returncode=code, poll=lambda: code, **streams)

    monkeypatch.setattr(supervisor.subprocess, "Popen", exited)
    monkeypatch.setattr(supervisor, "end_tree", lambda _: True)
    monkeypatch.setattr(sys, "argv", ["supervisor", str(job), str(read_fd)])
    try:
        supervisor.main()
    finally:
        os.close(owner_fd)
    return json.loads((tmp_path / "status.json").read_text())


def test_worker_success_frame_cannot_hide_a_nonzero_os_exit(tmp_path, monkeypatch):
    status = _function_exit(tmp_path, monkeypatch, code=7, payload={"state": "succeeded", "result": 7, "error": None})
    assert status["state"] == "failed" and status["exit_confirmed"]
    assert status["error"]["exit_code"] == 7


def test_worker_exit_zero_without_a_result_is_a_known_failure(tmp_path, monkeypatch):
    status = _function_exit(tmp_path, monkeypatch, code=0, payload=None)
    assert status["state"] == "failed" and status["exit_confirmed"]
    assert status["error"]["type"] == "ProcessExited" and status["error"]["exit_code"] == 0
