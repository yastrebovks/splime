"""N1: Studio presentation must preserve a signed recipe's nullable contract."""

from copy import deepcopy

import pytest

from spl.personal.hub_recipes import fields
from spl.personal.local_python.service import PythonFailure
from spl.personal.studio_presets import field_schema, input_values
from spl.recipe_contract import RecipeError, checked_manifest
from .test_recipe_typed_contract import fixture


CASES = [
    ("integer", {"minimum": 2}, 7, 1.5),
    ("number", {"minimum": 2}, 7.25, True),
    ("string", {"minLength": 1}, "null", ""),
    (
        "object",
        {"properties": {"count": {"type": "integer"}}, "required": ["count"], "additionalProperties": False},
        {"count": 7},
        {"count": "7"},
    ),
    ("array", {"items": {"type": "integer"}, "minItems": 1}, [7, 9], ["7"]),
]


def nullable(kind, constraints, encoding):
    spec = (
        {"type": [kind, "null"], **deepcopy(constraints)}
        if encoding == "type_array"
        else {encoding: [{"type": kind, **deepcopy(constraints)}, {"type": "null"}]}
    )
    return {**spec, "title": "Exact value", "description": "A nullable typed input.", "default": None}


@pytest.mark.parametrize("encoding", ["type_array", "anyOf", "oneOf"])
@pytest.mark.parametrize("kind,constraints,value,invalid", CASES)
def test_nullable_field_preserves_schema_null_and_exact_values(encoding, kind, constraints, value, invalid):
    spec = nullable(kind, constraints, encoding)
    original = deepcopy(spec)
    (field,) = fields({"type": "object", "properties": {"value": spec}, "required": ["value"]})
    assert spec == original and field["value_schema"] == original
    assert field["value_schema"] is not spec and field_schema(field) == original
    assert field["default"] is None and field["required"] is True
    assert input_values([field], {}) == {"value": None}
    assert input_values([field], {"value": None}) == {"value": None}
    result = input_values([field], {"value": value})["value"]
    assert result == value and type(result) is type(value)
    with pytest.raises(PythonFailure) as error:
        input_values([field], {"value": invalid})
    assert error.value.code == "preset_invalid"
    assert error.value.details["field"] == "inputs.value"


def test_union_is_not_reduced_to_its_first_type():
    spec = {"type": ["integer", "string", "null"]}
    (field,) = fields({"properties": {"value": spec}, "required": ["value"]})
    assert field_schema(field) == spec
    for value in (None, 7, "seven"):
        result = input_values([field], {"value": value})["value"]
        assert result == value and type(result) is type(value)
    with pytest.raises(PythonFailure):
        input_values([field], {"value": False})


@pytest.mark.parametrize(
    "spec",
    [
        {"type": []},
        {"type": ["integer", {}]},
        {"type": ["integer", "integer"]},
        {"anyOf": []},
        {"anyOf": [1]},
        {"oneOf": []},
    ],
)
def test_invalid_nullable_schema_is_a_manifest_validation_error(spec):
    manifest = fixture("object-workflow.json")["manifest"]
    manifest["recipe"]["input_schema"] = {"type": "object", "properties": {"value": spec}, "required": ["value"]}
    with pytest.raises(RecipeError) as error:
        checked_manifest(manifest)
    assert error.value.code == "recipe_schema_invalid"
