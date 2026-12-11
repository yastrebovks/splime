"""Draft scoped SDK transport contracts; never owner credentials or arbitrary endpoints."""

from pathlib import Path
import json
import pytest
from spl.model_client import ModelClient, TaskTransport, ModelGenerationError, write_private


def transport(tmp_path):
    root = tmp_path / "control"
    root.mkdir()
    return TaskTransport({"directory": str(root), "capability": "task-specific-opaque-cap"}), root


def test_task_sdk_without_permission_never_falls_back_to_owner_client():
    client = ModelClient(transport=TaskTransport(None))
    with pytest.raises(ModelGenerationError, match="model access"):
        client.generate("Return an object.", profile="qwen3.5-4b")


def test_task_transport_submits_one_complete_scoped_request_and_only_reads_its_operation(tmp_path):
    client, root = transport(tmp_path)
    before = client.call("/local-ai/generate", {"prompt": "Read a note.", "thinking": "off", "max_tokens": 64})
    folder = root / before["id"]
    request = json.loads((folder / "request.json").read_text())
    assert request["operation_id"] == before["id"] and request["capability"] == "task-specific-opaque-cap"
    assert request["value"]["prompt"] == "Read a note." and request["main_thread"] is True
    assert client.call("/local-ai/generations/" + before["id"]) == {"id": before["id"], "state": "queued"}
    final = {"id": "native-id", "state": "succeeded", "request_end_confirmed": True, "text": "Hello"}
    write_private(folder / "response.json", final)
    assert client.call("/local-ai/generations/" + before["id"]) == final
    with pytest.raises(ValueError, match="scope"):
        client.call("/local-ai/generations/other-task-generation")
    for path in ["/agents", "/local-ai/runtime/load", "/registry/mcp/connections", "/resources"]:
        with pytest.raises(ValueError):
            client.call(path, {})
    assert len(list(root.iterdir())) == 1


def test_task_transport_cancellation_is_bound_to_its_own_request(tmp_path):
    client, root = transport(tmp_path)
    before = client.call("/local-ai/generate", {"prompt": "Hello"})
    assert client.call("/local-ai/generations/" + before["id"] + "/cancel", {})["state"] == "cancelling"
    assert json.loads((root / before["id"] / "cancel.json").read_text()) == {"capability": "task-specific-opaque-cap"}
    with pytest.raises(ValueError):
        client.call("/local-ai/generations/outside-task/cancel", {})


def test_task_response_cannot_be_read_through_a_replaced_symlink(tmp_path):
    client, root = transport(tmp_path)
    before = client.call("/local-ai/generate", {"prompt": "Hello"})
    private = tmp_path / "unrelated.json"
    private.write_text('{"secret":"not-a-model-result"}')
    (root / before["id"] / "response.json").symlink_to(private)
    with pytest.raises(OSError):
        client.call("/local-ai/generations/" + before["id"])
