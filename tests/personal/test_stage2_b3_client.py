"""Draft owner SDK contract; execute as RED only after the frozen B5 gate."""

from copy import deepcopy
import pytest
from spl import SPLClient
from spl.model_client import ModelClient, ModelGenerationError

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["color"],
    "properties": {"color": {"type": "string", "enum": ["violet-739"]}},
}


class Transport:
    def __init__(self, **changes):
        self.calls = []
        self.final = {
            "id": "generation",
            "state": "succeeded",
            "request_end_confirmed": True,
            "text": '{"color":"violet-739"}',
            "result": {"color": "violet-739"},
            **changes,
        }

    def call(self, path, body=None):
        self.calls.append((path, deepcopy(body)))
        return {"id": "generation", "state": "queued"} if body is not None else deepcopy(self.final)


def test_owner_models_require_an_explicit_personal_home():
    with pytest.raises(ValueError, match="personal_home"):
        SPLClient().models


def test_owner_sdk_sends_schema_and_returns_only_the_strict_object(tmp_path):
    wire = Transport()
    c = ModelClient(transport=wire)
    result = c.generate(
        "Return the constrained object.", profile="qwen3.5-4b", schema=SCHEMA, thinking="on", max_tokens=256
    )
    assert result == {"color": "violet-739"}
    body = wire.calls[0][1]
    assert wire.calls[0][0] == "/local-ai/generate"
    assert body["schema"] == SCHEMA and body["thinking"] == "on" and body["profile_id"] == "qwen3.5-4b"
    assert "violet-739" not in body["prompt"]
    assert len([call for call in wire.calls if call[1] is not None]) == 1


@pytest.mark.parametrize("state,end", [("failed", True), ("unknown", False), ("cancelled", True)])
def test_sdk_does_not_parse_text_after_generation_failure(tmp_path, state, end):
    wire = Transport(state=state, request_end_confirmed=end, error="Strict output failed", result=None)
    c = ModelClient(transport=wire)
    with pytest.raises(ModelGenerationError):
        c.generate("Return an object.", profile="qwen3.5-4b", schema=SCHEMA, thinking="off")
    assert len([call for call in wire.calls if call[1] is not None]) == 1
