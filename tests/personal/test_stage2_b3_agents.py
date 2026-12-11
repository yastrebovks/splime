"""Draft Agent structured-output definition contracts, execute after B5 gate."""

from copy import deepcopy
import pytest
from .test_local_python import python_service as python_service, source
from .test_agents import publish, approve
from spl.personal.local_python.service import PythonFailure

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["color"],
    "properties": {"color": {"type": "string", "enum": ["violet-739"]}},
}


def test_agent_schema_and_thinking_are_immutable_versioned_choices(python_service):
    s = python_service.service
    a = approve(s, publish(s, output_schema=SCHEMA, thinking="on"))
    pinned = s.agents._pin(a)
    assert pinned["definition"]["output_schema"] == SCHEMA and pinned["definition"]["thinking"] == "on"
    r = s.agents._new_run(pinned, "Return the object.", caller={"kind": "owner"})
    assert "/no_think" not in r["messages"][0]["content"]
    assert "violet-739" not in r["messages"][0]["content"] + r["messages"][1]["content"]
    off = approve(s, publish(s, output_schema=SCHEMA, thinking="off"))
    assert a["definition_digest"] != off["definition_digest"]


@pytest.mark.parametrize(
    "change",
    [
        {"output_schema": {"type": "array", "items": {"type": "string"}, "maxItems": 3}},
        {"output_schema": {"type": "object", "additionalProperties": True}},
        {
            "output_schema": {
                "type": "object",
                "additionalProperties": False,
                "properties": {"x": {"$ref": "https://example.invalid/schema"}},
            }
        },
        {"thinking": True},
        {"thinking": "auto"},
        {"thinking": None},
    ],
)
def test_agent_rejects_unsupported_output_contract_before_publishing(python_service, change):
    s = python_service.service
    with pytest.raises(PythonFailure):
        publish(s, **change)
    assert not s.agents.list()


def test_default_agent_backwards_compatibility_keeps_the_original_definition(python_service):
    s = python_service.service
    a = approve(s, publish(s))
    pinned = s.agents._pin(a)
    assert "thinking" not in a["definition"] and "output_schema" not in a["definition"]
    assert pinned["definition"] == a["definition"]
