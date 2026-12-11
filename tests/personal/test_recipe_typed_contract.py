"""Regressions preserved from independent build147 S3/S4/S5 evidence."""

from copy import deepcopy
import json
from pathlib import Path
from uuid import uuid4
import pytest
from spl.recipe_contract import RecipeError, checked_manifest, compatible_types
from spl.personal.hub_recipes import fields
from spl.personal.local_python.service import PythonFailure
from .test_local_python import python_service as python_service

FIXTURES = Path(__file__).with_name("fixtures") / "recipe_regressions"


def fixture(name):
    return json.loads((FIXTURES / name).read_text())


def save_function(python, source, name, dependencies=None):
    f = python.save(
        {
            "operation_id": str(uuid4()),
            "source": source,
            "filename": name + ".py",
            "entrypoint": name,
            "name": name,
            "dependencies": dependencies or [],
            "provenance": "owner",
            "side_effects": False,
        }
    )
    return python.approve(f["id"], {"operation_id": str(uuid4()), "source_digest": f["source_digest"]})


def test_independent_number_result_reaches_number_argument():
    m = fixture("binding-types.json")["compatible_number_to_number"]
    assert checked_manifest(m) == m


def test_independent_string_result_cannot_reach_object_argument():
    m = fixture("binding-types.json")["incompatible_string_to_object"]
    with pytest.raises(RecipeError) as error:
        checked_manifest(m)
    assert error.value.code == "recipe_binding_type"
    assert "consume" in str(error.value) and "value" in str(error.value)


def test_independent_object_input_installs_as_object_despite_multiline_control(python_service):
    f = fixture("object-workflow.json")
    m = f["manifest"]
    dep = save_function(python_service, f["source"], "ledger_pipeline")
    config = {
        "kind": "workflow",
        "fields": fields(m["recipe"]["input_schema"]),
        "steps": [{**step, "entity": dep["id"]} for step in m["recipe"]["steps"]],
        "budgets": {"seconds": 60, "tokens": 1024, "calls": 3},
    }
    config["steps"] = [{k: v for k, v in s.items() if k != "ref"} for s in config["steps"]]
    assert python_service.service.studio.checked(config) == config


@pytest.mark.parametrize(
    "source,target,expected",
    [
        ({"type": "array", "items": {"type": "string"}}, {"type": "array", "items": {"type": "number"}}, False),
        ({"anyOf": [{"type": "number"}, {"type": "null"}]}, {"type": "number"}, False),
        ({"anyOf": [{"type": "integer"}, {"type": "null"}]}, {"type": ["number", "null"]}, True),
        (
            {
                "type": "object",
                "properties": {"amount": {"type": "number"}},
                "required": ["amount"],
                "additionalProperties": False,
            },
            {"type": "object", "properties": {"amount": {"type": "string"}}, "required": ["amount"]},
            False,
        ),
    ],
)
def test_recursive_binding_schema_contract(source, target, expected):
    assert compatible_types(source, target) is expected


def signed(hub, manifest):
    import base64
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from spl.recipe_contract import sha

    envelope = deepcopy(hub.fixtures[0]["distribution"])
    envelope["manifest"] = manifest
    envelope["release_id"] = manifest["identity"]["release_id"]
    envelope["manifest_hash"] = sha(manifest)
    envelope["bundle_hash"] = manifest["bundle"]["sha256"]
    key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(hub._read("hub-fixture-signing")["key"]))
    envelope["signature"]["value"] = base64.b64encode(
        key.sign((envelope["manifest_hash"] + ":" + envelope["bundle_hash"]).encode())
    ).decode()
    return envelope


def test_nested_required_capability_rejected_before_plan_or_replay(python_service):
    from spl.personal.hub_recipes import HubRecipes

    hub = HubRecipes(python_service.service)
    m = fixture("object-workflow.json")["manifest"]
    m["requirements"][0]["capabilities"] = ["spl.independent.not_implemented.v999"]
    before = python_service.store._conn.execute(
        "SELECT count(*) FROM experience WHERE id LIKE 'hub-plan/%'"
    ).fetchone()[0]
    body = {"operation_id": str(uuid4()), "distribution": signed(hub, m), "variant_id": "stdlib", "bindings": {}}
    for _ in range(2):
        with pytest.raises(PythonFailure) as error:
            hub.preview(body)
        assert error.value.code == "recipe_capability_unsupported"
        assert "spl.independent.not_implemented.v999" in error.value.public_message
    assert (
        python_service.store._conn.execute("SELECT count(*) FROM experience WHERE id LIKE 'hub-plan/%'").fetchone()[0]
        == before
    )


def test_owner_revoke_blocks_new_actions_but_preserves_saved_plan_and_results(python_service):
    from spl.personal.hub_recipes import HubRecipes

    hub = HubRecipes(python_service.service)
    m = fixture("object-workflow.json")["manifest"]
    dist = signed(hub, m)
    original = dist["origin"]
    target = "http://127.0.0.1:44445"
    dist["origin"] = target
    kid = dist["signature"]["key_id"]
    key = hub.fixture_trust[original][kid]
    hub.trust(
        {"operation_id": str(uuid4()), "origin": target, "key_id": kid, "public_key": key, "reviewed_fingerprint": kid}
    )
    p = hub.preview({"operation_id": str(uuid4()), "distribution": dist, "variant_id": "stdlib", "bindings": {}})
    before = deepcopy(hub._read("hub-plan/" + p["id"]))
    body = {"operation_id": str(uuid4()), "origin": target, "key_id": kid, "reviewed_fingerprint": kid, "confirm": True}
    after = hub.revoke_trust(body)
    assert hub.revoke_trust(body) == after and not after["custom_keys"]
    assert hub._read("hub-plan/" + p["id"]) == before
    assert hub.get(p["id"])["policy"]["code"] == "recipe_trust_required"
    with pytest.raises(PythonFailure) as error:
        hub.install(p["id"], {"operation_id": str(uuid4()), "plan_digest": p["plan_digest"]})
    assert error.value.code == "recipe_trust_required" and error.value.details["action"] == "review_hub_trust"
    with pytest.raises(PythonFailure) as official:
        hub.revoke_trust({**body, "operation_id": str(uuid4()), "origin": "https://splime.io"})
    assert official.value.code == "recipe_official_trust_pinned"


def test_saved_workflow_export_prepares_public_review_without_inputs_bindings_or_execution(python_service):
    from spl.personal.hub_recipes import HubRecipes
    from spl.personal.hub_export import RecipeExporter

    f = save_function(python_service, "def echo(value: float) -> float:\n    return value\n", "echo")
    s = python_service.service
    hub = HubRecipes(s)
    config = {
        "kind": "workflow",
        "fields": [{"id": "value", "label": "Value", "type": "number", "required": True, "default": 987654321}],
        "steps": [{"id": "echo", "kind": "function", "entity": f["id"], "bindings": {"value": {"field": "value"}}}],
        "budgets": {"seconds": 60, "tokens": 1024, "calls": 2},
    }
    card = s.studio.save({"name": "Saved echo", "config": config})
    exporter = RecipeExporter(hub)
    request = {
        "source": {"kind": "workflow", "id": card["id"], "version": 1},
        "identity": {"owner": "@owner", "library": "math", "name": "echo"},
        "metadata": {
            "title": "Echo exact numbers",
            "summary": "Return an explicit supplied number.",
            "recipe_license": "MIT",
            "code_license": "MIT",
        },
    }
    missing = exporter.prepare(request)
    assert missing["state"] == "needs_dependencies"
    assert (
        missing["required_functions"][0]["ref"] == "function_1" and missing["manifest_template"]["dependencies"] == []
    )
    assert (
        missing["required_functions"][0]["portable_object"]["metadata"]["recipe_source"]["digest"] == f["source_digest"]
    )
    memory = missing["manifest_template"]["requirements"][0]["memory_model"]
    assert memory["weights_bytes"] == 0 and memory["kv_bytes_per_token"] == 0 and memory["complete"] is False
    assert "required_dependencies" not in missing
    assert f["id"] not in json.dumps(missing) and card["id"] not in json.dumps(missing)
    assert f["function_ref"]["version_id"] not in json.dumps(missing)
    dep = verified_public_dependency(exporter, f)
    result = exporter.prepare({**request, "dependencies": {f["id"]: dep}})
    manifest = result["manifest"]
    assert checked_manifest(manifest) == manifest
    serialized = json.dumps(manifest)
    assert f["id"] not in serialized and card["id"] not in serialized and "987654321" not in serialized
    assert (
        manifest["dependencies"][0]["source_digest"] == f["source_digest"]
        and manifest["recipe"]["steps"][0]["ref"] == "function_1"
    )
    assert result["state"] == "review" and result["published"] is False and result["executed"] is False
    assert result["review"]["functions"][0]["source"] == f["source"] and not s.studio.history()
    assert s.studio.get(card["id"])["config"] == config


@pytest.mark.parametrize(
    "change,code",
    [
        (lambda m: m["runtimes"][0].update(contract="unsupported.server.v999"), "recipe_runtime_incompatible"),
        (
            lambda m: m["models"][0].update(capability_requirements=["unimplemented_model_capability"]),
            "recipe_capability_unsupported",
        ),
        (lambda m: m["requirements"][0]["supported_targets"][0].update(backend="Quantum"), "recipe_target_unsupported"),
    ],
)
def test_selected_variant_declared_facts_gate_before_drafts(python_service, monkeypatch, change, code):
    from .test_hub_recipes import ready_hub, fixture_manifest

    hub, mapping = ready_hub(python_service, monkeypatch)
    m = fixture_manifest()
    change(m)
    with pytest.raises(PythonFailure) as error:
        hub.preview(
            {
                "operation_id": str(uuid4()),
                "distribution": signed(hub, m),
                "variant_id": "balanced",
                "bindings": mapping,
                "allow_derived": True,
            }
        )
    assert error.value.code == code
    assert not python_service.service.agents.list()


def test_preexisting_unsupported_plan_cannot_install_through_file_or_action_replay(python_service):
    from spl.personal.hub_recipes import HubRecipes

    hub = HubRecipes(python_service.service)
    m = fixture("object-workflow.json")["manifest"]
    p = hub.preview(
        {"operation_id": str(uuid4()), "distribution": signed(hub, m), "variant_id": "stdlib", "bindings": {}}
    )
    m["requirements"][0]["capabilities"] = ["spl.independent.not_implemented.v999"]
    saved = hub._read("hub-plan/" + p["id"])
    saved["distribution"] = signed(hub, m)
    hub._write("hub-plan/" + p["id"], saved)
    assert hub.get(p["id"])["allowed_actions"] == ["diff"]
    for _ in range(2):
        with pytest.raises(PythonFailure) as error:
            hub.install(p["id"], {"operation_id": str(uuid4()), "plan_digest": p["plan_digest"]})
        assert error.value.code == "recipe_capability_unsupported"
    assert not saved["installed"]["preset_id"]


def test_cached_requirements_local_fit_pagination_needs_no_plan_probe_or_upload(python_service, monkeypatch):
    from spl.personal.hub_recipes import HubRecipes
    import spl.personal.hub_recipes as module
    from .test_hub_recipes import fixture_manifest

    monkeypatch.setattr(python_service.service.local_ai, "cache", python_service.store.home / "empty-owned-model-cache")
    hub = HubRecipes(python_service.service, fixtures=[])
    m = fixture_manifest()
    index = {
        k: deepcopy(m[k])
        for k in ("required_capabilities", "minimum_consumer_version", "requirements", "models", "runtimes", "settings")
    }
    index.update(
        schema="spl.public_recipe_requirements.v1",
        input_schema=m["recipe"]["input_schema"],
        output_schema=m["recipe"]["output_schema"],
    )
    item = {
        "release_id": m["identity"]["release_id"],
        "title": m["title"],
        "variants": m["variants"],
        "requirements_index": index,
    }
    seen = []
    monkeypatch.setattr(
        hub,
        "_hardware",
        lambda: {
            "memory": {"total_bytes": 128 << 30, "available_bytes": 80 << 30},
            "gpus": [{"available": True, "backend": "Metal", "unified_memory": True}],
            "os": "Darwin",
            "arch": "arm64",
        },
    )

    def remote(method, url, **kwargs):
        seen.append((url, kwargs.get("params")))
        if url.endswith("/catalog/search"):
            return {"items": [], "next_cursor": "legacy-page-2"}
        if url.endswith("/capabilities"):
            return {"capabilities": ["spl.public.recipes.v1"]}
        return {
            "schema": "spl.public_recipe_catalog.v1",
            "items": [deepcopy(item)],
            "has_more": True,
            "next_offset": 48,
            "next_cursor": "page-3",
            "offset": 24,
            "limit": 24,
        }

    monkeypatch.setattr(module, "remote_json", remote)
    before = python_service.store._conn.execute(
        "SELECT count(*) FROM experience WHERE id LIKE 'hub-plan/%'"
    ).fetchone()[0]
    result = hub.catalog(
        "http://127.0.0.1:44447",
        "public task",
        offset=24,
        limit=24,
        cursor="page-2",
        legacy_cursor="legacy-page-1",
        backend="Metal",
        author="@curator",
    )
    assert (
        result["next_cursor"] == "page-3"
        and result["next_offset"] == 48
        and result["legacy_next_cursor"] == "legacy-page-2"
    )
    fit = result["items"][0]["fit"]
    assert fit["runtime_support"]["status"] == "unknown" and fit["estimated_memory"]["unified_memory_counted_once"]
    assert (
        result["items"][0]["missing_download_bytes"]
        == sum(a["bytes"] for model in m["models"] for a in model["artifacts"])
        + m["runtimes"][0]["artifacts"][0]["artifact"]["bytes"]
    )
    assert (
        "legacy_cursor" not in seen[-1][1]
        and seen[0][1]["cursor"] == "legacy-page-1"
        and seen[-1][1]["author"] == "@curator"
    )
    assert all("hardware" not in str(params) and "memory" not in str(params) for _, params in seen)
    assert (
        python_service.store._conn.execute("SELECT count(*) FROM experience WHERE id LIKE 'hub-plan/%'").fetchone()[0]
        == before
    )


def test_function_return_annotations_cover_scalar_array_and_nullable_without_execution():
    from spl.personal.source_signature import inspect_source

    for annotation, expected in [
        ("float", {"type": "number"}),
        ("list[float]", {"type": "array", "items": {"type": "number"}}),
        ("list[float] | None", {"anyOf": [{"type": "array", "items": {"type": "number"}}, {"type": "null"}]}),
    ]:
        data = inspect_source(
            {"text": f"def result(value: {annotation}) -> {annotation}:\n    return value\n", "entrypoint": "result"}
        )
        assert data["functions"][0]["output_schema"] == expected
    # General JSON union dictionaries are valid Function outputs even though
    # the separate constrained model-output adapter cannot emit this schema.
    result = inspect_source(
        {
            "text": 'def result(value: list[float] | None) -> dict:\n    return {"value": value}\n',
            "entrypoint": "result",
        }
    )
    assert result["functions"][0]["output_schema"] == {"type": "object"}


def test_saved_agent_export_uses_immutable_public_artifacts_and_exact_settings(python_service, monkeypatch):
    from .test_hub_recipes import ready_hub
    from spl.personal.hub_export import RecipeExporter

    hub, mapping = ready_hub(python_service, monkeypatch)
    p = hub.preview(
        {
            "operation_id": str(uuid4()),
            "distribution": hub.fixtures[0]["distribution"],
            "variant_id": "balanced",
            "bindings": mapping,
        }
    )
    p = hub.install(p["id"], {"operation_id": str(uuid4()), "plan_digest": p["plan_digest"]})
    entity = p["installed"]["agent_ids"]["analyst"]
    a = python_service.service.agents.get(entity)
    out = RecipeExporter(hub).prepare(
        {
            "source": {"kind": "agent", "id": entity},
            "identity": {"owner": "@owner", "library": "analysis", "name": "review"},
            "metadata": {
                "title": "Saved Agent",
                "summary": "Use exact reviewed analysis tools.",
                "recipe_license": "MIT",
                "code_license": "Apache-2.0",
            },
        }
    )
    assert out["state"] == "review" and checked_manifest(out["manifest"]) == out["manifest"]
    m = out["manifest"]
    assert m["recipe"]["agents"][0]["instructions"] == a["definition"]["instructions"]
    assert m["settings"][0]["context_tokens"] == a["definition"]["model_settings"]["context_tokens"]
    assert m["models"][0]["artifacts"][0]["sha256"] == p["bindings"]["models"]["main"]["artifacts"][0]
    serialized = json.dumps(m)
    assert entity not in serialized and "qwen3.6-35b-a3b" not in serialized and "model_profile" not in serialized
    assert python_service.service.agents.get(entity) == a


def test_exported_unknown_model_geometry_never_becomes_zero_working_memory():
    from .test_hub_recipes import fixture_manifest
    from spl.personal.hub_recipes import peak_memory

    m = fixture_manifest()
    m["requirements"][0]["memory_model"].update(
        complete=False, kv_bytes_per_token=0, workspace_bytes=0, reserve_bytes=0, uncertainty_bytes=0
    )
    fit = peak_memory(m, m["variants"][0], {"memory": {"total_bytes": 128 << 30, "available_bytes": 80 << 30}})
    assert fit["status"] == "unknown" and fit["required_bytes"] is None and not fit["geometry_complete"]
    assert fit["known_weights_bytes"] > 0 and "unknown" in fit["reason"]


def verified_public_dependency(exporter, function):
    """Real bounded HTTP metadata + Ed25519 verification, no bundle/run claim."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    import base64
    import hashlib
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from spl.recipe_contract import sha

    hub = exporter.hub
    fixture = hub.fixtures[0]["distribution"]
    kid = fixture["signature"]["key_id"]
    key = hub.fixture_trust[fixture["origin"]][kid]
    manifest = {
        "schema": "spl.public_object_manifest.v1",
        "kind": "function",
        "callable": True,
        "version_id": function["function_ref"]["version_id"],
        "bundle_hash": "a" * 64,
        "contracts": {"inputs": [{"name": n, "type": "float"} for n in function["input_order"]]},
    }
    mh = sha(manifest)
    private = Ed25519PrivateKey.from_private_bytes(base64.b64decode(hub._read("hub-fixture-signing")["key"]))
    envelope = {
        "schema": "spl.public_manifest_envelope.v1",
        "release_id": "exact-reviewed-public-function",
        "manifest": manifest,
        "manifest_hash": mh,
        "bundle_hash": "a" * 64,
        "signature": {
            "algorithm": "ed25519",
            "key_id": kid,
            "value": base64.b64encode(private.sign((mh + ":" + manifest["bundle_hash"]).encode())).decode(),
        },
    }

    class MetadataHub(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(envelope).encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), MetadataHub)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    target = "http://127.0.0.1:" + str(server.server_port)
    hub.trust(
        {"operation_id": str(uuid4()), "origin": target, "key_id": kid, "public_key": key, "reviewed_fingerprint": kid}
    )
    try:
        result = exporter.lookup_dependency(
            {"function_id": function["id"], "origin": target, "release_id": envelope["release_id"]}
        )
        assert result["signature_verified"] and result["source_version_matched"]
        return result["dependency"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_export_does_not_omit_private_function_model_scope_or_its_dependencies(python_service):
    from spl.personal.hub_recipes import HubRecipes
    from spl.personal.hub_export import RecipeExporter
    from .test_local_python import source

    access = {
        "tasks": {"asr.transcribe": {"profiles": ["auto"], "max_calls": 1, "max_audio_seconds": 120}},
        "max_calls": 1,
        "max_tokens": 4096,
    }
    f = python_service.save(
        {**source(source="def transcribe(audio: str) -> str:\n    return audio\n"), "model_access": access}
    )
    f = python_service.approve(f["id"], {"operation_id": str(uuid4()), "source_digest": f["source_digest"]})
    config = {
        "kind": "workflow",
        "fields": [{"id": "audio", "label": "Audio", "type": "text", "required": True}],
        "steps": [
            {"id": "transcribe", "kind": "function", "entity": f["id"], "bindings": {"audio": {"field": "audio"}}}
        ],
        "budgets": {"seconds": 60, "tokens": 4096, "calls": 1},
    }
    card = python_service.service.studio.save({"name": "Private model scope", "config": config})
    with pytest.raises(PythonFailure) as error:
        RecipeExporter(HubRecipes(python_service.service)).prepare({"source": {"kind": "workflow", "id": card["id"]}})
    assert (
        error.value.code == "recipe_export_dependency_unportable"
        and "installation-local model access" in error.value.public_message
    )
    assert python_service.service.studio.get(card["id"])["config"] == config and not python_service.list("tasks")


def test_export_source_read_validates_exact_old_saved_configuration(python_service):
    from spl.personal.hub_recipes import HubRecipes
    from spl.personal.hub_export import RecipeExporter

    f = save_function(python_service, "def echo(value: float) -> float:\n    return value\n", "echo")
    studio = python_service.service.studio
    config = {
        "kind": "workflow",
        "fields": [{"id": "value", "label": "Value", "type": "number"}],
        "steps": [{"id": "echo", "kind": "function", "entity": f["id"], "bindings": {"value": {"field": "value"}}}],
        "budgets": {"seconds": 60, "tokens": 1024, "calls": 2},
    }
    card = studio.save({"name": "Exact versions", "config": config})
    old = deepcopy(card["config"])
    new = deepcopy(config)
    new["budgets"]["seconds"] = 90
    current = studio.save(
        {"id": card["id"], "expected_revision": card["revision"], "name": "Exact versions", "config": new}
    )
    exporter = RecipeExporter(HubRecipes(python_service.service))
    assert current["selected_version"] == 2
    assert exporter.describe({"kind": "workflow", "id": card["id"], "version": 1})["source"]["version"] == 1
    assert exporter.describe({"kind": "workflow", "id": card["id"]})["source"]["version"] == 2
    assert exporter._source({"kind": "workflow", "id": card["id"], "version": 1})["config"] == old
    with pytest.raises(PythonFailure) as error:
        exporter.describe({"kind": "workflow", "id": card["id"], "version": 3})
    assert error.value.code == "preset_version_missing"
    assert (
        studio.get(card["id"])["config"] == new and studio.get(card["id"], 1)["config"] == old and not studio.history()
    )


def test_native_numeric_object_and_nullable_arrays_use_json_not_document_lines(python_service, monkeypatch):
    import spl.personal.studio_presets as module

    schema = {
        "properties": {
            "input": {
                "properties": {
                    "numbers": {"type": "array", "items": {"type": "number"}},
                    "objects": {"type": "array", "items": {"type": "object"}},
                    "nullable": {"type": "array", "items": {"anyOf": [{"type": "string"}, {"type": "null"}]}},
                    "documents": {"type": "array", "items": {"type": "string"}},
                }
            }
        }
    }

    monkeypatch.setattr(module, "contract", lambda task: schema)
    config = module.native_config("fixture")
    by_id = {f["id"]: f for f in config["fields"]}
    assert by_id["documents"]["presentation"] == "document-list"
    assert all("presentation" not in by_id[k] for k in ("numbers", "objects", "nullable"))
    values = {"numbers": [0.7, 4], "objects": [{"answer": 42}], "nullable": ["text", None], "documents": ["a", "b"]}
    assert module.input_values(config["fields"], values) == values
    assert (
        module.input_values(
            config["fields"],
            {**values, "numbers": "[0.7,4]", "objects": '[{"answer":42}]', "nullable": '["text",null]'},
        )
        == values
    )


def test_portable_function_handoff_is_canonical_and_preserves_future_annotations(python_service):
    from spl.personal.hub_recipes import HubRecipes
    from spl.personal.hub_export import RecipeExporter
    from spl.daemon.canonical import canonical_object_definition, canonicalize
    from spl.daemon.metadata import load_object_ir
    import hashlib

    f = save_function(
        python_service,
        "from __future__ import annotations\ndef identity(value: float) -> float:\n    return value\n",
        "identity",
    )
    handoff = RecipeExporter(HubRecipes(python_service.service)).portable_function(f, "function_1", "MIT")
    obj = handoff["portable_object"]
    expected = canonical_object_definition(
        yaml_text=obj["yaml"],
        entrypoint=obj["entrypoint"],
        env="portable",
        env_python_version=obj["env_python_version"],
        metadata=obj["metadata"],
        runtime_config=obj["runtime_config"],
    )
    assert hashlib.sha256(canonicalize(expected)).hexdigest() == obj["content_hash"]
    assert (
        f["id"] not in obj["yaml"]
        and f["function_ref"]["version_id"] not in obj["yaml"]
        and f["source"] in handoff["source"]
    )
    ir = load_object_ir(obj["yaml"], obj["entrypoint"]).root
    # Real execution of the generated standalone body. Preparation itself only
    # parsed and serialized source and granted no approval/publication.
    namespace = {"value": 0.7}
    exec("def invoke(value):\n" + "".join("    " + line + "\n" for line in ir.body.splitlines()), namespace)
    assert namespace["invoke"](0.7) == 0.7


def test_portable_function_uses_ordinary_object_distribution_metadata(python_service):
    from spl.personal.hub_export import RecipeExporter
    from spl.personal.hub_recipes import HubRecipes
    from spl.daemon.metadata import extract_metadata
    from spl.daemon.canonical import canonical_object_definition, canonicalize
    import hashlib

    dependencies = ["splime==0.6.3", "httpx==0.28.1"]
    function = save_function(
        python_service, "def identity(value: int) -> int:\n    return value\n", "identity", dependencies
    )
    exported = RecipeExporter(HubRecipes(python_service.service)).portable_function(function, "function_1", "MIT")
    obj = exported["portable_object"]
    ordinary = extract_metadata(obj["yaml"], obj["entrypoint"], runtime_config=obj["runtime_config"])
    assert (
        obj["distributions"]
        == ordinary["distributions"]
        == [{"package": "httpx", "version": "0.28.1"}, {"package": "splime", "version": "0.6.3"}]
    )
    assert exported["dependencies"] == dependencies
    assert obj["metadata"]["recipe_source"] == {
        "digest": function["source_digest"],
        "input_schema": function["input_schema"],
        "output_schema": function["output_schema"],
    }
    definition = canonical_object_definition(
        yaml_text=obj["yaml"],
        entrypoint=obj["entrypoint"],
        env="portable",
        env_python_version=obj["env_python_version"],
        metadata=obj["metadata"],
        runtime_config=obj["runtime_config"],
    )
    assert obj["content_hash"] == hashlib.sha256(canonicalize(definition)).hexdigest()


def test_required_typed_inputs_obey_schema_for_present_empty_values():
    from spl.personal.studio_presets import input_values

    values = {"array": [], "text": "", "number": 0, "boolean": False, "nullable": None}
    specs = {
        "array": {"type": "array"},
        "text": {"type": "string"},
        "number": {"type": "number"},
        "boolean": {"type": "boolean"},
        "nullable": {"type": ["string", "null"]},
    }
    fields = [
        {"id": key, "label": key, "type": "text", "required": True, "value_schema": spec} for key, spec in specs.items()
    ]
    assert input_values(fields, values) == values
    for key, minimum in [("array", {"minItems": 1}), ("text", {"minLength": 1})]:
        field = next(f for f in fields if f["id"] == key)
        with pytest.raises(PythonFailure):
            input_values([{**field, "value_schema": {**specs[key], **minimum}}], {key: values[key]})
    with pytest.raises(PythonFailure):
        input_values(fields, {key: value for key, value in values.items() if key != "nullable"})
    # Existing field-only configurations keep their original nonempty rule.
    for value in ("", []):
        with pytest.raises(PythonFailure):
            input_values([{"id": "legacy", "label": "Legacy", "type": "text", "required": True}], {"legacy": value})


@pytest.mark.parametrize("ref", ["$ref", "$dynamicRef"])
def test_recipe_rejects_external_schema_before_literal_validation(monkeypatch, ref):
    from jsonschema import Draft202012Validator

    manifest = fixture("object-workflow.json")["manifest"]
    step = manifest["recipe"]["steps"][0]
    dependency = manifest["dependencies"][0]
    argument = next(iter(dependency["input_schema"]["properties"]))
    dependency["input_schema"]["properties"][argument] = {ref: "https://untrusted.invalid/schema"}
    step["bindings"][argument] = {"value": {}}
    original = Draft202012Validator.is_valid

    def no_external_validation(validator, value, *args, **kwargs):
        assert ref not in validator.schema or not validator.schema[ref].startswith("https://"), (
            "External schema was evaluated before rejection"
        )
        return original(validator, value, *args, **kwargs)

    monkeypatch.setattr(Draft202012Validator, "is_valid", no_external_validation)
    with pytest.raises(RecipeError) as error:
        checked_manifest(manifest)
    assert error.value.code == "recipe_external_schema"


def test_agent_output_schema_external_reference_is_rejected():
    from .test_hub_recipes import fixture_manifest

    manifest = fixture_manifest()
    manifest["recipe"]["agents"][0]["output_schema"] = {"$ref": "https://untrusted.invalid/agent-output"}
    with pytest.raises(RecipeError) as error:
        checked_manifest(manifest)
    assert error.value.code == "recipe_external_schema"


@pytest.mark.parametrize("hardware", [{}, {"memory": {"total_bytes": 128 << 30, "available_bytes": 80 << 30}}])
def test_published_zero_function_memory_is_unknown_without_changing_facts(python_service, hardware):
    from spl.personal.hub_recipes import HubRecipes, peak_memory

    manifest = fixture("published-zero-function-memory.json")
    original = deepcopy(manifest)
    variant = manifest["variants"][0]
    assert manifest["models"] == [] and len(manifest["recipe"]["steps"]) == 3
    assert manifest["requirements"][0]["memory_model"]["complete"] is True
    fit = peak_memory(manifest, variant, hardware)
    assert fit["status"] == "unknown" and fit["required_bytes"] is None and fit["geometry_complete"] is False
    assert fit["known_weights_bytes"] == 0
    index = {
        "schema": "spl.public_recipe_requirements.v1",
        **{
            k: deepcopy(manifest[k])
            for k in (
                "requirements",
                "models",
                "runtimes",
                "settings",
                "required_capabilities",
                "minimum_consumer_version",
            )
        },
    }
    index["execution"] = {k: manifest["recipe"][k] for k in ("concurrency", "on_error")}
    index["execution"]["step_count"] = 3
    item = {"variants": deepcopy(manifest["variants"]), "requirements_index": index}
    HubRecipes(python_service.service, fixtures=[])._catalog_fit(item, hardware)
    assert item["fit"]["estimated_memory"]["required_bytes"] is None and item["missing_download_bytes"] == 0
    assert manifest == original and index["requirements"][0]["memory_model"]["complete"] is True


@pytest.mark.parametrize("name", ["$ref", "$dynamicRef"])
def test_reference_named_object_property_is_data_not_schema_keyword(name):
    from spl.personal.studio_presets import checked_field_schema, input_values

    schema = {
        "type": "object",
        "properties": {name: {"type": "string"}},
        "required": [name],
        "additionalProperties": False,
    }
    manifest = fixture("published-zero-function-memory.json")
    manifest["recipe"]["input_schema"]["properties"]["payload"] = schema
    assert checked_manifest(manifest) == manifest
    checked_field_schema(schema)
    value = {name: "https://public.example/literal"}
    assert input_values(
        [{"id": "payload", "type": "multiline", "label": "Payload", "required": True, "value_schema": schema}],
        {"payload": value},
    ) == {"payload": value}


@pytest.mark.parametrize("keyword", ["default", "enum", "const", "examples", "x-editor-data"])
def test_schema_json_literal_reference_names_are_not_external_references(keyword):
    from spl.personal.studio_presets import checked_field_schema, input_values

    value = {"$ref": "https://public.example/literal", "$dynamicRef": "https://public.example/also-data"}
    schema = {"type": "object", keyword: [value] if keyword in {"enum", "examples"} else value}
    manifest = fixture("published-zero-function-memory.json")
    manifest["recipe"]["input_schema"]["properties"]["payload"] = schema
    assert checked_manifest(manifest) == manifest
    checked_field_schema(schema)
    assert input_values(
        [{"id": "payload", "type": "multiline", "label": "Payload", "required": True, "value_schema": schema}],
        {"payload": value},
    ) == {"payload": value}


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "object", "$defs": {"bad": {"$ref": "https://untrusted.invalid/schema"}}},
        {"type": "object", "allOf": [{"$dynamicRef": "https://untrusted.invalid/schema"}]},
        {"type": "object", "additionalProperties": {"$ref": "https://untrusted.invalid/schema"}},
    ],
)
def test_real_nested_schema_references_still_fail_before_binding_validation(schema):
    from spl.personal.studio_presets import checked_field_schema

    manifest = fixture("published-zero-function-memory.json")
    manifest["recipe"]["input_schema"]["properties"]["payload"] = schema
    with pytest.raises(RecipeError) as error:
        checked_manifest(manifest)
    assert error.value.code == "recipe_external_schema"
    with pytest.raises(PythonFailure):
        checked_field_schema(schema)
