from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.error import HTTPError

import pytest

import spl.server_client as server_client_module
from spl.server_client import SPLExternalTokenClient, SPLServerClient


class RecordingServerClient(SPLServerClient):
    def __init__(self) -> None:
        super().__init__("external-token", base_url="http://server.local")
        self.requests: list[tuple[str, str, dict[str, Any] | None]] = []
        self.byte_paths: list[str] = []
        self.run_state: dict[str, Any] = {
            "id": "run-1",
            "status": "succeeded",
            "result": {"value": 7},
        }

    def _json_request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> Any:
        self.requests.append((method, path, payload))
        if method == "POST" and path == "/remote-runs":
            return {"id": "run-1", "status": "queued"}
        if method == "GET" and path == "/remote-runs/run-1":
            return dict(self.run_state)
        if method == "GET" and path == "/remote-runs/run-1/detail":
            return {
                "run": {"id": "run-1", "status": "succeeded"},
                "result": {"value": {"score": 0.91}, "artifacts": []},
                "artifacts": [],
            }
        if method == "GET" and path == "/remote-runs/run-1/artifacts":
            return [{"name": "score.json"}]
        if method == "POST" and path == "/remote-runs/run-1/cancel":
            return {"id": "run-1", "status": "cancelled"}
        if method == "POST" and path == "/remote-runs/run-1/retry":
            return {"id": "run-2", "status": "queued"}
        return []

    def _bytes_request(self, path: str) -> bytes:
        self.byte_paths.append(path)
        return b'{"score": 0.91}'


def test_server_client_uses_bearer_token_headers() -> None:
    client = RecordingServerClient()

    assert client._headers() == {
        "Accept": "application/json",
        "Authorization": "Bearer external-token",
    }


def test_direct_server_client_surfaces_actionable_redirect_error(monkeypatch) -> None:
    def refuse_redirect(request: Any, **kwargs: Any) -> None:
        del kwargs
        raise HTTPError(
            request.full_url,
            308,
            "HTTP 308 redirect refused: configure the client with the final HTTPS endpoint instead",
            {},
            BytesIO(),
        )

    monkeypatch.setattr(server_client_module, "urlopen_verified", refuse_redirect)

    with pytest.raises(server_client_module.ServerClientError, match="final HTTPS endpoint"):
        SPLServerClient("external-token").objects()


def test_server_client_signature_uses_owner_library_path() -> None:
    client = RecordingServerClient()

    client.signature("fraud_score", owner="alice", library="risk")

    assert client.requests[-1] == (
        "GET",
        "/owners/alice/libraries/risk/objects/fraud_score/signature",
        None,
    )


def test_server_client_signature_can_select_internal_function() -> None:
    client = RecordingServerClient()

    client.signature("demo_pipeline", library="risk", function="inner_add")

    assert client.requests[-1] == (
        "GET",
        "/objects/demo_pipeline/signature?function=inner_add&library=risk",
        None,
    )


def test_server_client_library_token_paths_without_owner() -> None:
    client = RecordingServerClient()

    client.objects(library="risk", compact=True)
    client.decomposition("fraud_score", library="risk", version=3)

    assert client.requests[0] == ("GET", "/objects?library=risk&view=summary", None)
    assert client.requests[1] == (
        "GET",
        "/objects/fraud_score/decomposition?version=3&library=risk",
        None,
    )


def test_server_client_decomposition_uses_owner_library_path() -> None:
    client = RecordingServerClient()

    client.decomposition("fraud_score", owner="alice", library="risk", version=3)

    assert client.requests[-1] == (
        "GET",
        "/owners/alice/libraries/risk/objects/fraud_score/decomposition?version=3",
        None,
    )


def test_server_client_start_sends_remote_run_payload() -> None:
    client = RecordingServerClient()

    run = client.start(
        "fraud_score",
        target_machine="gpu-a",
        owner="alice",
        library="risk",
        kwargs={"customer_id": 42},
        output="score",
        function="score_customer",
        offline_policy="queue",
    )

    assert run.id == "run-1"
    assert client.requests[-1] == (
        "POST",
        "/remote-runs",
        {
            "object": "fraud_score",
            "target_machine_id": "gpu-a",
            "object_owner_id": "alice",
            "library": "risk",
            "kwargs": {"customer_id": 42},
            "output": "score",
            "function": "score_customer",
            "offline_policy": "queue",
        },
    )


def test_server_client_call_waits_and_returns_value() -> None:
    client = RecordingServerClient()

    result = client.call(
        "fraud_score",
        library="risk",
        kwargs={"customer_id": 42},
        poll_interval=0,
        wait_timeout_seconds=1,
    )

    assert result.value == {"score": 0.91}
    assert result.artifacts == []
    assert [request[:2] for request in client.requests] == [
        ("POST", "/remote-runs"),
        ("GET", "/remote-runs/run-1"),
        ("GET", "/remote-runs/run-1/detail"),
    ]


def test_external_token_facade_exposes_restricted_surface() -> None:
    external = SPLServerClient.external_token(
        "external-token",
        base_url="http://server.local",
    )
    assert isinstance(external, SPLExternalTokenClient)
    external._client = RecordingServerClient()

    signature = external.signature("fraud_score", library="risk")
    result = external.call(
        "fraud_score",
        library="risk",
        kwargs={"customer_id": 42},
        poll_interval=0,
        wait_timeout_seconds=1,
    )

    assert signature == []
    assert result.value == {"score": 0.91}
    assert [request[:2] for request in external._client.requests] == [
        ("GET", "/objects/fraud_score/signature?library=risk"),
        ("POST", "/remote-runs"),
        ("GET", "/remote-runs/run-1"),
        ("GET", "/remote-runs/run-1/detail"),
    ]
    assert not hasattr(external, "cancel_run")
    assert not hasattr(external, "retry_run")
    assert not hasattr(external, "objects")


def test_server_remote_run_artifact_helpers(tmp_path: Path) -> None:
    client = RecordingServerClient()
    run = client.start("fraud_score", library="risk")

    assert run.artifact_names() == ["score.json"]
    assert run.artifact_bytes("score.json") == b'{"score": 0.91}'
    downloaded = run.download_artifact("score.json", tmp_path)
    downloaded_all = run.download_artifacts(tmp_path / "all")

    assert downloaded == tmp_path / "score.json"
    assert downloaded.read_bytes() == b'{"score": 0.91}'
    assert downloaded_all == {"score.json": tmp_path / "all" / "score.json"}
    assert downloaded_all["score.json"].read_bytes() == b'{"score": 0.91}'
    assert client.byte_paths == [
        "/remote-runs/run-1/artifacts/score.json",
        "/remote-runs/run-1/artifacts/score.json",
        "/remote-runs/run-1/artifacts/score.json",
    ]


def test_server_remote_run_cancel_and_retry_delegate_to_client_actions() -> None:
    client = RecordingServerClient()
    run = client.start("fraud_score", library="risk")

    cancelled = run.cancel()
    retried = run.retry()

    assert cancelled == {"id": "run-1", "status": "cancelled"}
    assert run.status == "cancelled"
    assert retried.id == "run-2"
    assert retried.status == "queued"
    assert retried.mode == "server"
    assert client.requests[-2:] == [
        ("POST", "/remote-runs/run-1/cancel", None),
        ("POST", "/remote-runs/run-1/retry", None),
    ]


def test_server_remote_run_wait_times_out() -> None:
    client = RecordingServerClient()
    run = client.start("fraud_score", library="risk")
    client.run_state = {"id": "run-1", "status": "running"}

    with pytest.raises(TimeoutError, match="'run-1' did not finish in time"):
        run.wait(poll_interval=0, timeout_seconds=0)

    assert run.status == "running"
    assert client.requests[-1] == ("GET", "/remote-runs/run-1", None)


def test_server_remote_run_collect_reports_unsuccessful_terminal_state() -> None:
    client = RecordingServerClient()
    run = client.start("fraud_score", library="risk")
    client.run_state = {
        "id": "run-1",
        "status": "failed",
        "error": "worker exploded",
    }

    with pytest.raises(RuntimeError, match=r"server run 'run-1' ended as 'failed': worker exploded"):
        run.collect(poll_interval=0)

    assert client.requests[-1] == ("GET", "/remote-runs/run-1", None)


def test_old_server_running_cancellation_names_required_version(monkeypatch):
    from spl.server_client import ServerClientError

    client = SPLServerClient("test", base_url="http://127.0.0.1:9876")
    calls = []

    def reject(method, path, payload=None):
        calls.append((method, path))
        raise ServerClientError(409, "only queued remote runs can be cancelled; current status is running")

    monkeypatch.setattr(client, "_json_request", reject)
    with pytest.raises(ServerClientError, match="requires spl-server 0.6.0 or newer"):
        client.cancel_run("running")
    assert calls == [("POST", "/remote-runs/running/cancel")]
