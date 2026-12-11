"""Closed portable Agent/Workflow manifests, independent of legacy Object IR."""

from __future__ import annotations
import base64
from copy import deepcopy
import hashlib
import json
import re
from urllib.parse import urlsplit
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from referencing import Registry
from referencing.jsonschema import DRAFT202012

CAPABILITY = "spl.public.recipes.v1"
IMPORT_CAPABILITY = "spl.personal.recipe_import.v1"
DISTRIBUTION = "spl.public_recipe_distribution.v1"
AGENT = "spl.public_agent_recipe_manifest.v1"
WORKFLOW = "spl.public_workflow_recipe_manifest.v1"
HASH = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
NAME = {"type": "string", "pattern": "^[A-Za-z][A-Za-z0-9_-]*$", "maxLength": 128}
TEXT = {"type": "string", "minLength": 1}
UINT = {"type": "integer", "minimum": 0}
POS = {"type": "integer", "minimum": 1}


def obj(properties, required=None):
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": properties,
        "required": list(properties) if required is None else required,
    }


def arr(items):
    return {"type": "array", "items": items}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def sha(value):
    return hashlib.sha256(canonical(value)).hexdigest()


ARTIFACT = obj(
    {
        "role": TEXT,
        "format": TEXT,
        "bytes": POS,
        "sha256": HASH,
        "upstream_revision": TEXT,
        "url": {"type": "string", "pattern": "^https://[^ ]+$"},
    }
)
BUDGETS = obj({"steps": POS, "tokens": POS, "tool_calls": UINT, "seconds": POS, "depth": UINT, "fanout": UINT})
BINDING = {
    "oneOf": [
        obj({"field": NAME}),
        obj({"value": {}}),
        obj({"step": obj({"id": NAME, "output": {"enum": ["text", "json_text", "result"]}})}),
    ]
}
AGENT_DEF = obj(
    {
        "ref": NAME,
        "name": TEXT,
        "instructions": TEXT,
        "model_ref": NAME,
        "settings_ref": NAME,
        "tools": arr(obj({"name": NAME, "dependency_ref": NAME, "approval": {"enum": ["auto", "ask"]}})),
        "delegates": arr(obj({"name": NAME, "agent_ref": NAME})),
        "budgets": BUDGETS,
        "repair_attempts": UINT,
        "output_schema": {"type": "object"},
    },
    ["ref", "name", "instructions", "model_ref", "settings_ref", "tools", "delegates", "budgets", "repair_attempts"],
)
RECIPE = obj(
    {
        "kind": {"enum": ["agent", "workflow"]},
        "entrypoint": NAME,
        "input_schema": {"type": "object"},
        "output_schema": {"type": "object"},
        "agents": arr(AGENT_DEF),
        "steps": arr(
            obj(
                {
                    "id": NAME,
                    "kind": {"enum": ["function", "agent"]},
                    "ref": NAME,
                    "prompt": {"type": "string"},
                    "bindings": {"type": "object", "additionalProperties": BINDING},
                },
                ["id", "kind", "ref", "bindings"],
            )
        ),
        "edges": arr(obj({"from": NAME, "to": NAME})),
        "outputs": {"type": "object", "additionalProperties": BINDING},
        "concurrency": POS,
        "on_error": {"enum": ["stop", "continue"]},
    },
    [
        "kind",
        "entrypoint",
        "input_schema",
        "output_schema",
        "agents",
        "steps",
        "edges",
        "outputs",
        "concurrency",
        "on_error",
    ],
)
MANIFEST_SCHEMA = obj(
    {
        "schema": {"enum": [AGENT, WORKFLOW]},
        "identity": obj(
            {
                "owner": {"type": "string", "pattern": "^@[a-z0-9][a-z0-9._-]*$"},
                "library": NAME,
                "name": NAME,
                "release_id": TEXT,
                "version_id": TEXT,
                "version": POS,
            }
        ),
        "title": TEXT,
        "summary": TEXT,
        "required_capabilities": arr(TEXT),
        "minimum_consumer_version": TEXT,
        "recipe": RECIPE,
        "variants": arr(
            obj({"id": NAME, "title": TEXT, "model_refs": arr(NAME), "settings_ref": NAME, "requirements_ref": NAME})
        ),
        "models": arr(
            obj(
                {
                    "ref": NAME,
                    "architecture": TEXT,
                    "modality": {"enum": ["text", "vision", "image", "audio"]},
                    "quantization": TEXT,
                    "artifacts": arr(ARTIFACT),
                    "runtime_ref": NAME,
                    "capability_requirements": arr(TEXT),
                }
            )
        ),
        "runtimes": arr(
            obj(
                {
                    "ref": NAME,
                    "engine": TEXT,
                    "release": TEXT,
                    "contract": TEXT,
                    "backend": TEXT,
                    "artifacts": arr(obj({"os": TEXT, "arch": TEXT, "artifact": ARTIFACT})),
                }
            )
        ),
        "settings": arr(
            obj(
                {
                    "ref": NAME,
                    "thinking": {"enum": ["on", "off"]},
                    "context_tokens": POS,
                    "max_output_tokens": POS,
                    "sampling": obj(
                        {
                            "temperature": {"type": "number", "minimum": 0},
                            "top_p": {"type": "number", "minimum": 0, "maximum": 1},
                        },
                        [],
                    ),
                    "kv_type": TEXT,
                    "slots": POS,
                    "offload": {"enum": ["cpu", "gpu", "hybrid"]},
                }
            )
        ),
        "dependencies": arr(
            obj(
                {
                    "ref": NAME,
                    "kind": {"const": "function"},
                    "registry_origin": TEXT,
                    "release_id": TEXT,
                    "manifest_hash": HASH,
                    "source_digest": HASH,
                    "input_schema": {"type": "object"},
                    "output_schema": {"type": "object"},
                }
            )
        ),
        "permissions": arr(
            obj(
                {
                    "id": NAME,
                    "kind": {"enum": ["tool", "network", "filesystem", "generated_code"]},
                    "description": TEXT,
                    "required": {"type": "boolean"},
                }
            )
        ),
        "budgets": BUDGETS,
        "requirements": arr(
            obj(
                {
                    "ref": NAME,
                    "capabilities": arr(TEXT),
                    "supported_targets": arr(obj({"os": TEXT, "arch": TEXT, "backend": TEXT})),
                    "memory_model": obj(
                        {
                            "weights_bytes": UINT,
                            "kv_bytes_per_token": UINT,
                            "workspace_bytes": UINT,
                            "reserve_bytes": UINT,
                            "uncertainty_bytes": UINT,
                            "source": TEXT,
                        }
                    ),
                }
            )
        ),
        "licenses": obj(
            {"recipe": TEXT, "code": TEXT, "models": arr(obj({"ref": NAME, "license": TEXT, "url": TEXT}))}
        ),
        "provenance": obj(
            {
                "publisher": TEXT,
                "source_release": {"type": ["string", "null"]},
                "source_revision": TEXT,
                "traffic_class": {"enum": ["user", "curator_fixture"]},
            }
        ),
        "quality_evidence": arr(
            obj(
                {
                    "evidence_id": TEXT,
                    "tested_variant": NAME,
                    "tester": TEXT,
                    "method": TEXT,
                    "revision": TEXT,
                    "sha256": HASH,
                }
            )
        ),
        "bundle": obj(
            {"sha256": HASH, "bytes": UINT, "members": arr(obj({"name": TEXT, "sha256": HASH, "bytes": UINT}))}
        ),
    }
)
# Optional completeness is explicit; zero geometry is never inferred as known.
MANIFEST_SCHEMA["properties"]["requirements"]["items"]["properties"]["memory_model"]["properties"]["complete"] = {
    "type": "boolean"
}
MANIFEST_SCHEMA.update(
    {"$schema": "https://json-schema.org/draft/2020-12/schema", "$id": "spl.public_recipe_manifest.v1"}
)
ENVELOPE_SCHEMA = obj(
    {
        "schema": {"const": DISTRIBUTION},
        "origin": TEXT,
        "release_id": TEXT,
        "manifest": MANIFEST_SCHEMA,
        "manifest_hash": HASH,
        "bundle_hash": HASH,
        "signature": obj({"algorithm": {"const": "ed25519"}, "value": TEXT, "key_id": TEXT}),
    }
)


class RecipeError(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def error(code, message):
    raise RecipeError(code, message)


def origin(value):
    parts = urlsplit(value)
    if (
        parts.scheme not in {"https", "http"}
        or not parts.netloc
        or parts.username
        or parts.password
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        error("recipe_origin_invalid", "Choose an exact trusted Hub origin.")
    if parts.scheme == "http" and parts.hostname not in {"127.0.0.1", "localhost", "::1"}:
        error("recipe_origin_invalid", "HTTP is supported only for explicit loopback development origins.")
    return parts.scheme + "://" + parts.netloc


def schema_objects(schema):
    """Yield Draft2020-12 schema locations, never literal JSON annotations."""
    pending = [schema]
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            yield value
            pending.extend(DRAFT202012.subresources_of(value))


def memory_geometry_complete(terms):
    """A zero weight size is known; an executable total working set is not zero.

    Legacy exporters marked no-model Function workflows complete with every
    term zero. Preserve their signed facts while projecting unknown workspace.
    Positive declared estimates keep their existing semantics.
    """
    fields = ("weights_bytes", "workspace_bytes", "reserve_bytes", "uncertainty_bytes", "kv_bytes_per_token")
    return terms.get("complete", True) is not False and not all(terms.get(k) == 0 for k in fields)


def compatible_types(source, target):
    """Prove assignment for the portable JSON type subset, without coercion.

    Every nullable/union source branch must fit a destination branch. Arrays
    retain item schemas and objects retain required fields; an unknown source
    never proves a narrower destination. Runtime validation remains authoritative.
    """
    if source == target:
        return True
    if target is True or target == {}:
        return True
    if source is False:
        return True
    if target is False:
        return source is False
    if source is True or source == {}:
        return False
    if not isinstance(source, dict) or not isinstance(target, dict):
        return False

    def branches(spec):
        for key in ("anyOf", "oneOf"):
            if key in spec:
                base = {k: v for k, v in spec.items() if k != key}
                return [{**base, **b} for b in spec[key]]
        if isinstance(spec.get("type"), list):
            return [{**spec, "type": t} for t in spec["type"]]
        return None

    variants = branches(source)
    if variants is not None:
        return all(compatible_types(s, target) for s in variants)
    variants = branches(target)
    if variants is not None:
        return any(compatible_types(source, t) for t in variants)
    if "const" in source:
        return Draft202012Validator(target, registry=Registry()).is_valid(source["const"])
    if "enum" in source:
        return all(Draft202012Validator(target, registry=Registry()).is_valid(v) for v in source["enum"])
    if "const" in target or "enum" in target:
        return False
    a, b = source.get("type"), target.get("type")
    if b and (not a or a != b and not (a == "integer" and b == "number")):
        return False
    if a == "array" and b in (None, "array"):
        if not compatible_types(source.get("items", {}), target.get("items", {})):
            return False
        if "prefixItems" in target and source.get("prefixItems") != target["prefixItems"]:
            return False
    if a == "object" and b in (None, "object"):
        sp, tp = source.get("properties", {}), target.get("properties", {})
        if not set(target.get("required", [])) <= set(source.get("required", [])):
            return False
        for key, spec in tp.items():
            if key in sp and not compatible_types(sp[key], spec):
                return False
            if (
                key not in sp
                and source.get("additionalProperties", True) is not False
                and not compatible_types(source.get("additionalProperties", {}), spec)
            ):
                return False
        extra = target.get("additionalProperties", True)
        if extra is False:
            if source.get("additionalProperties", True) is not False or set(sp) - set(tp):
                return False
        elif isinstance(extra, dict):
            if any(not compatible_types(v, extra) for k, v in sp.items() if k not in tp):
                return False
            if not compatible_types(source.get("additionalProperties", {}), extra):
                return False
    for key in ("minimum", "exclusiveMinimum", "minLength", "minItems", "minProperties"):
        if key in target and (key not in source or source[key] < target[key]):
            return False
    for key in ("maximum", "exclusiveMaximum", "maxLength", "maxItems", "maxProperties"):
        if key in target and (key not in source or source[key] > target[key]):
            return False
    for key in ("pattern", "format", "multipleOf", "uniqueItems", "$ref", "$dynamicRef"):
        if key in target and source.get(key) != target[key]:
            return False
    if "allOf" in target and not all(
        compatible_types(source, {**{k: v for k, v in target.items() if k != "allOf"}, **branch})
        for branch in target["allOf"]
    ):
        return False
    return True


def result_schema(step, dependencies, agents):
    if step["kind"] == "function":
        return deepcopy(dependencies[step["ref"]]["output_schema"])
    return {"type": "string"}


def binding_schema(binding, input_schema, steps, dependencies, agents):
    if "field" in binding:
        return input_schema.get("properties", {}).get(binding["field"], {})
    if "step" in binding:
        output = binding["step"]["output"]
        return (
            {"type": "string"}
            if output in {"text", "json_text"}
            else result_schema(steps[binding["step"]["id"]], dependencies, agents)
        )
    return None


def checked_manifest(value):
    stack = [(value, 0)]
    nodes = 0
    while stack:
        item, depth = stack.pop()
        nodes += 1
        if depth > 64 or nodes > 1_000_000:
            error("recipe_metadata_budget", "Portable metadata exceeds the bounded distribution depth or node budget.")
        if isinstance(item, (dict, list)):
            if len(stack) + len(item) > 1_000_000:
                error("recipe_metadata_budget", "Portable metadata exceeds the bounded distribution node budget.")
            stack.extend((v, depth + 1) for v in (item.values() if isinstance(item, dict) else item))
    try:
        raw = canonical(value)
    except (ValueError, TypeError, RecursionError):
        error("recipe_schema_invalid", "Portable manifests require finite JSON values.")
    if len(raw) > 64 << 20:
        error("recipe_manifest_too_large", "Portable metadata exceeds the distribution envelope budget.")
    errors = next(Draft202012Validator(MANIFEST_SCHEMA).iter_errors(value), None)
    if errors:
        error(
            "recipe_schema_invalid",
            "Invalid recipe manifest at "
            + ".".join(str(p) for p in errors.absolute_path)
            + ": "
            + errors.message[:512],
        )
    # Reject external references before any literal/schema assignment checks can
    # evaluate owner-supplied schemas. Agent output schemas use the same policy.
    recipe = value["recipe"]
    schemas = (
        [recipe["input_schema"], recipe["output_schema"]]
        + [d[k] for d in value["dependencies"] for k in ("input_schema", "output_schema")]
        + [a["output_schema"] for a in recipe["agents"] if "output_schema" in a]
    )
    for schema in schemas:
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError:
            error("recipe_schema_invalid", "A recipe input/output schema is invalid.")
        for item in schema_objects(schema):
            if any(k in item and not item[k].startswith("#") for k in ("$ref", "$dynamicRef")):
                error("recipe_external_schema", "External schema references are unsupported.")
    if len(canonical(value)) > 64 << 20:
        error("recipe_manifest_too_large", "Portable metadata exceeds the distribution envelope budget.")
    if value["schema"] != (AGENT if value["recipe"]["kind"] == "agent" else WORKFLOW):
        error("recipe_schema_invalid", "Recipe kind and schema disagree.")
    for key in ("variants", "models", "runtimes", "settings", "dependencies", "requirements"):
        ids = [v["id" if key == "variants" else "ref"] for v in value[key]]
        if len(ids) != len(set(ids)):
            error("recipe_duplicate_ref", "Recipe references must be unique.")
    groups = {
        k: {v["ref"]: v for v in value[k]} for k in ("models", "runtimes", "settings", "dependencies", "requirements")
    }
    permission_ids = [p["id"] for p in value["permissions"]]
    if len(permission_ids) != len(set(permission_ids)):
        error("recipe_duplicate_ref", "Permission IDs must be unique.")
    if not value["variants"]:
        error("recipe_variant_missing", "A recipe needs an explicit variant.")
    for model in value["models"]:
        if model["runtime_ref"] not in groups["runtimes"] or not model["artifacts"]:
            error("recipe_model_incomplete", "A model needs its complete artifacts and exact runtime.")
        for artifact in model["artifacts"]:
            if artifact["upstream_revision"].lower() in {"main", "master", "latest", "head"}:
                error("recipe_revision_mutable", "Model revisions must be immutable.")
    for v in value["variants"]:
        if (
            value["recipe"]["agents"]
            and not v["model_refs"]
            or any(r not in groups["models"] for r in v["model_refs"])
            or v["settings_ref"] not in groups["settings"]
            or v["requirements_ref"] not in groups["requirements"]
        ):
            error("recipe_reference_missing", "The variant references an unavailable model, settings or requirement.")
    agents = {a["ref"]: a for a in value["recipe"]["agents"]}
    if len(agents) != len(value["recipe"]["agents"]):
        error("recipe_duplicate_ref", "Agent refs must be unique.")
    for a in agents.values():
        if a["model_ref"] not in groups["models"] or a["settings_ref"] not in groups["settings"]:
            error("recipe_reference_missing", "An Agent model or setting is missing.")
        aliases = [t["name"] for t in a["tools"] + a["delegates"]]
        if len(aliases) != len(set(aliases)):
            error("recipe_duplicate_alias", "Tool aliases must be unique.")
        if any(t["dependency_ref"] not in groups["dependencies"] for t in a["tools"]) or any(
            d["agent_ref"] not in agents for d in a["delegates"]
        ):
            error("recipe_reference_missing", "An Agent dependency is missing.")

    def visit(ref, seen):
        if ref in seen:
            error("recipe_cycle", "Agent delegation must be acyclic.")
        for child in agents[ref]["delegates"]:
            visit(child["agent_ref"], seen | {ref})

    for ref in agents:
        visit(ref, set())
    recipe = value["recipe"]
    steps = {s["id"]: s for s in recipe["steps"]}
    if len(steps) != len(recipe["steps"]):
        error("recipe_duplicate_ref", "Workflow step IDs must be unique.")
    if recipe["kind"] == "agent" and recipe["entrypoint"] not in agents:
        error("recipe_reference_missing", "The entry Agent is missing.")
    if recipe["kind"] == "workflow" and not steps:
        error("recipe_reference_missing", "A Workflow needs steps.")
    parents = {r: set() for r in steps}
    for edge in recipe["edges"]:
        if edge["from"] not in steps or edge["to"] not in steps:
            error("recipe_reference_missing", "Workflow edges reference missing steps.")
        parents[edge["to"]].add(edge["from"])
    ordered = []
    pending = set(steps)
    while pending:
        ready = [s["id"] for s in recipe["steps"] if s["id"] in pending and parents[s["id"]] <= set(ordered)]
        if not ready:
            error("recipe_cycle", "Workflow edges must be acyclic.")
        ordered.extend(ready)
        pending.difference_update(ready)
    ancestors = {}
    for ref in ordered:
        ancestors[ref] = parents[ref] | set().union(*(ancestors[p] for p in parents[ref])) if parents[ref] else set()
        s = steps[ref]
        if s["ref"] not in (agents if s["kind"] == "agent" else groups["dependencies"]):
            error("recipe_reference_missing", "Workflow dependency is missing.")
        for b in s["bindings"].values():
            if "field" in b and b["field"] not in recipe["input_schema"].get("properties", {}):
                error("recipe_binding_invalid", "A binding references an unknown input.")
            if "step" in b and b["step"]["id"] not in ancestors[ref]:
                error("recipe_binding_invalid", "A step binding needs a preceding dependency edge.")
            if "step" in b:
                prior = steps[b["step"]["id"]]
                if prior["kind"] == "agent" and b["step"]["output"] == "result":
                    error("recipe_binding_type", "Agent text must use text or explicit json_text.")
        if s["kind"] == "agent":
            prompt = s.get("prompt", "{{task}}")
            names = set(re.findall(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}", prompt))
            if names - set(recipe["input_schema"].get("properties", {})) - set(s["bindings"]):
                error(
                    "recipe_prompt_binding_invalid",
                    "The Agent prompt refers to a missing input or explicit step binding.",
                )
        if s["kind"] == "function":
            props = groups["dependencies"][s["ref"]]["input_schema"].get("properties", {})
            if set(groups["dependencies"][s["ref"]]["input_schema"].get("required", [])) - set(s["bindings"]):
                error("recipe_binding_required", "Bind every required Function argument before importing.")
            for target, b in s["bindings"].items():
                if target not in props:
                    error("recipe_binding_invalid", "A Function binding has an unknown argument.")
                actual = binding_schema(b, recipe["input_schema"], steps, groups["dependencies"], agents)
                if actual is not None and not compatible_types(actual, props[target]):
                    error(
                        "recipe_binding_type",
                        "Step "
                        + ref
                        + " argument "
                        + target
                        + " has an incompatible source schema. Choose a typed compatible output or explicit json_text serialization.",
                    )
                if "value" in b and not Draft202012Validator(props[target], registry=Registry()).is_valid(b["value"]):
                    error("recipe_binding_type", "A fixed Workflow input does not match its Function argument schema.")
    for target, binding in recipe["outputs"].items():
        if "step" in binding and binding["step"]["id"] not in steps:
            error("recipe_binding_invalid", "An output binding references an unknown step.")
        if "field" in binding and binding["field"] not in recipe["input_schema"].get("properties", {}):
            error("recipe_binding_invalid", "An output binding references an unknown input.")
        spec = recipe["output_schema"].get("properties", {}).get(target)
        actual = binding_schema(binding, recipe["input_schema"], steps, groups["dependencies"], agents)
        if spec is not None and actual is not None and not compatible_types(actual, spec):
            error("recipe_binding_type", "Workflow output " + target + " has an incompatible source schema.")
        if (
            spec is not None
            and "value" in binding
            and not Draft202012Validator(spec, registry=Registry()).is_valid(binding["value"])
        ):
            error("recipe_binding_type", "Workflow output " + target + " has an incompatible fixed value.")
    if recipe["kind"] == "workflow" and recipe["output_schema"].get("type") == "object":
        if set(recipe["output_schema"].get("required", [])) - set(recipe["outputs"]):
            error("recipe_output_binding_missing", "Bind every required Workflow output.")
    for member in value["bundle"]["members"]:
        name = member["name"]
        if name.startswith(("/", "\\")) or ".." in name.replace("\\", "/").split("/") or ":" in name:
            error("recipe_bundle_unsafe", "Archive members must be safe relative names.")
    if value["bundle"]["bytes"] > 64 << 20:
        error("recipe_bundle_too_large", "Model weights must be prepared separately from the 64 MiB code bundle.")
    return deepcopy(value)


def verify_distribution(value, trusted_keys):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    if not isinstance(value, dict):
        error("recipe_distribution_invalid", "Choose a supported signed recipe distribution.")
    checked_manifest(value.get("manifest"))
    e = next(Draft202012Validator(ENVELOPE_SCHEMA).iter_errors(value), None)
    if e:
        error("recipe_distribution_invalid", "Choose a supported signed recipe distribution.")
    o = origin(value["origin"])
    manifest = checked_manifest(value["manifest"])
    if (
        value["release_id"] != manifest["identity"]["release_id"]
        or value["manifest_hash"] != sha(manifest)
        or value["bundle_hash"] != manifest["bundle"]["sha256"]
    ):
        error("recipe_integrity_invalid", "The immutable release identity does not match its manifest.")
    sig = value["signature"]
    key = (trusted_keys or {}).get(o, {}).get(sig["key_id"])
    if key is None:
        error("recipe_trust_required", "This Hub signing key is not in the independently configured origin trust set.")
    try:
        raw = base64.b64decode(key, validate=True) if isinstance(key, str) else key
        if sig["key_id"] != "ed25519-sha256:" + hashlib.sha256(raw).hexdigest():
            error("recipe_trust_invalid", "Trusted key identity is inconsistent.")
        Ed25519PublicKey.from_public_bytes(raw).verify(
            base64.b64decode(sig["value"], validate=True),
            (value["manifest_hash"] + ":" + value["bundle_hash"]).encode("ascii"),
        )
    except (ValueError, InvalidSignature, TypeError) as exc:
        raise RecipeError("recipe_signature_invalid", "The recipe signature could not be verified.") from exc
    return manifest
