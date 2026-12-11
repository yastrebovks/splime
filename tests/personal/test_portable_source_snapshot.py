"""Portable public facts retain exact source without private approval context."""

from copy import deepcopy
import json
from uuid import uuid4

import pytest

from spl.personal.hub_export import RecipeExporter
from spl.personal.hub_recipes import HubRecipes
from spl.personal.hub_required_tools import source_facts, same_source
from spl.personal.local_python.service import PythonFailure
from spl.portable_function_source import SOURCE_SCHEMA, source_digest
from .test_local_python import python_service as python_service, source


def exported(python):
    function = python.save(
        source(
            source="def echo(value: int) -> int:\n    return value\n",
            entrypoint="echo",
            dependencies=["HTTPX == 0.28.1", "splime==0.6.3"],
            side_effects=False,
        )
    )
    obj = RecipeExporter(HubRecipes(python.service)).portable_function(function, "echo", "MIT")["portable_object"]
    return function, obj


def members(obj):
    return {
        "object.yaml": obj["yaml"].encode(),
        "object.json": json.dumps(
            {key: obj[key] for key in ("metadata", "entrypoint", "runtime_config", "distributions")}
        ).encode(),
    }


def dependency(obj):
    facts = obj["metadata"]["recipe_source"]
    return {
        "source_digest": facts["digest"],
        "input_schema": facts["input_schema"],
        "output_schema": facts["output_schema"],
    }


def test_raw_requirements_round_trip_exactly_and_legacy_owner_shape_is_unchanged(python_service):
    function, obj = exported(python_service)
    facts = obj["metadata"]["recipe_source"]
    assert facts["schema"] == SOURCE_SCHEMA and facts["schema_version"] == 2
    assert facts["snapshot"] == {
        "source": function["source"],
        "entrypoint": "echo",
        "dependencies": function["dependencies"],
        "side_effects": False,
    }
    recovered = source_facts(members(obj), dependency(obj))
    assert same_source(function, recovered) and recovered["dependencies"] == function["dependencies"]
    canonical = python_service.save(
        source(
            source=function["source"],
            entrypoint="echo",
            dependencies=["HTTPX==0.28.1", "splime==0.6.3"],
            side_effects=False,
        )
    )
    legacy = RecipeExporter(HubRecipes(python_service.service)).portable_function(canonical, "echo", "MIT")[
        "portable_object"
    ]
    assert set(legacy["metadata"]["recipe_source"]) == {"digest", "input_schema", "output_schema"}
    assert legacy["metadata"]["recipe_source"]["digest"] == canonical["source_digest"]
    assert same_source(canonical, source_facts(members(legacy), dependency(legacy)))


@pytest.mark.parametrize("damage", ["source", "dependencies", "order", "private", "schema", "version", "digest"])
def test_snapshot_is_strictly_bound_to_wrapper_yaml_schemas_and_public_digest(python_service, damage):
    _, original = exported(python_service)
    obj = deepcopy(original)
    facts = obj["metadata"]["recipe_source"]
    snapshot = facts["snapshot"]
    if damage == "source":
        snapshot["source"] += "\n# different exact source\n"
    elif damage == "dependencies":
        snapshot["dependencies"][0] = "HTTPX == 0.28.2"
    elif damage == "order":
        snapshot["dependencies"].reverse()
    elif damage == "private":
        snapshot["reviewed_from"] = {"version_id": "private-approval-id"}
    elif damage == "schema":
        facts["input_schema"]["properties"]["value"] = {"type": "string"}
    elif damage == "version":
        facts["schema_version"] = 3
    facts["digest"] = source_digest(snapshot)
    if damage == "digest":
        facts["digest"] = "f" * 64
    with pytest.raises(PythonFailure) as error:
        source_facts(members(obj), dependency(obj))
    assert error.value.code == "recipe_tool_source_unsupported"
    assert not python_service.list("tasks")


def test_adoption_exports_public_identity_and_never_private_review_ids(python_service):
    function = python_service.save(
        source(
            source="def echo(value: int) -> int:\n    return value\n",
            entrypoint="echo",
            provenance="external",
            side_effects=False,
        )
    )
    adopted = python_service.adopt(
        function["id"],
        {"operation_id": str(uuid4()), "source_digest": function["source_digest"], "confirm_manual_review": True},
    )
    before = deepcopy(adopted)
    out = RecipeExporter(HubRecipes(python_service.service)).portable_function(adopted, "echo", "MIT")
    assert (
        out["source_digest"]
        == source_digest({"source": adopted["source"], "dependencies": [], "entrypoint": "echo", "side_effects": False})
        != adopted["source_digest"]
    )
    assert all(value not in json.dumps(out) for value in adopted["reviewed_from"].values())
    assert same_source(adopted, source_facts(members(out["portable_object"]), dependency(out["portable_object"])))
    assert python_service.functions.get(adopted["id"]) == before
    assert not python_service.list("tasks")


def test_direct_portable_export_cannot_drop_local_model_access(python_service):
    function, obj = exported(python_service)
    changed = {**function, "model_access": {"private": "not portable"}}
    with pytest.raises(PythonFailure) as error:
        RecipeExporter(HubRecipes(python_service.service)).portable_function(changed, "echo", "MIT")
    assert error.value.code == "recipe_export_dependency_unportable"
    assert python_service.functions.get(function["id"]) == function
