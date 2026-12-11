"""Public source identity for optional portable Function snapshots.

Snapshots are signed data, never execution/approval grants. The legacy three
field metadata remains unchanged when its digest can be reconstructed exactly.
"""

import ast
from copy import deepcopy
import hashlib
import re

from jsonschema import Draft202012Validator, SchemaError
from packaging.requirements import Requirement
import rfc8785

SOURCE_SCHEMA = "spl.public_function_source.v2"
PUBLICATION_CAPABILITY = "spl.public_portable_function_source.v2"


def source_digest(snapshot):
    return hashlib.sha256(rfc8785.dumps(snapshot)).hexdigest()


def public_snapshot(function):
    """Keep exact public source/effects; private approval preimages stay local."""
    if function.get("model_access"):
        raise ValueError(
            "This Function has installation-local model access. Keep its saved version; create a portable version with explicit public model bindings before publication."
        )
    base = {key: deepcopy(function[key]) for key in ("source", "dependencies", "entrypoint")}
    for extra in ({}, {"side_effects": True}, {"side_effects": False}):
        candidate = {**base, **extra}
        if source_digest(candidate) == function["source_digest"]:
            return candidate
    # Adoption, placement and approval context are private execution authority.
    # Publishing the same code creates its public identity from public facts.
    if type(function.get("side_effects", True)) is not bool:
        raise ValueError("Review explicit Function effects before publication.")
    return {**base, "side_effects": function.get("side_effects", True)}


def checked_source_metadata(metadata):
    value = metadata.get("recipe_source") if isinstance(metadata, dict) else None
    legacy = {"digest", "input_schema", "output_schema"}
    if (
        not isinstance(value, dict)
        or not isinstance(value.get("digest"), str)
        or not re.fullmatch("[0-9a-f]{64}", value["digest"])
    ):
        raise ValueError("The portable Function needs exact public source identity and schemas.")
    if set(value) != legacy:
        if (
            set(value) != legacy | {"schema", "schema_version", "snapshot"}
            or value.get("schema") != SOURCE_SCHEMA
            or type(value.get("schema_version")) is not int
            or value["schema_version"] != 2
        ):
            raise ValueError("The portable Function source snapshot format is unsupported.")
        snapshot = value["snapshot"]
        if not isinstance(snapshot, dict) or not {"source", "dependencies", "entrypoint"} <= set(snapshot) <= {
            "source",
            "dependencies",
            "entrypoint",
            "side_effects",
        }:
            raise ValueError("Use only the public source/dependencies/entrypoint/effects snapshot.")
        if (
            not isinstance(snapshot["source"], str)
            or not isinstance(snapshot["entrypoint"], str)
            or not isinstance(snapshot["dependencies"], list)
            or any(not isinstance(raw, str) for raw in snapshot["dependencies"])
            or "side_effects" in snapshot
            and type(snapshot["side_effects"]) is not bool
        ):
            raise ValueError("The public source snapshot is malformed.")
        if source_digest(snapshot) != value["digest"]:
            raise ValueError("The public source snapshot digest differs from its exact preimage.")
    for key in ("input_schema", "output_schema"):
        if not isinstance(value[key], dict):
            raise ValueError("Use supported JSON Function schemas.")
        try:
            Draft202012Validator.check_schema(value[key])
        except SchemaError as exc:
            raise ValueError("Use valid Function input/output schemas.") from exc
    return value


def read_portable_wrapper(text, entrypoint):
    """Recover the original source from the existing strict wrapper via AST."""
    from spl.daemon.metadata import load_object_ir

    ir = load_object_ir(text, entrypoint)
    if len(ir.documents) != 1 or type(ir.root).__name__ != "DFunction":
        raise ValueError("Choose one portable Function.")
    dependencies = []
    for item in ir.documents[0][1]:
        if type(item).__name__ != "DDistribution" or not item.version:
            raise ValueError("Use exact portable distributions.")
        dependencies.append(item.package + "==" + str(item.version))
    body = ast.parse(ir.root.body).body
    if (
        len(body) != 3
        or not isinstance(body[0], ast.Assign)
        or len(body[0].targets) != 1
        or not isinstance(body[0].targets[0], ast.Name)
    ):
        raise ValueError("Unsupported portable source wrapper.")
    namespace = body[0].targets[0].id
    if not re.fullmatch("_splime_public_module_*", namespace) or ast.literal_eval(body[0].value) != {
        "__name__": "__splime_public_function__"
    }:
        raise ValueError("Unsupported portable source namespace.")
    call = body[1].value if isinstance(body[1], ast.Expr) else None
    if (
        not isinstance(call, ast.Call)
        or not isinstance(call.func, ast.Name)
        or call.func.id != "exec"
        or len(call.args) != 2
        or call.keywords
        or not isinstance(call.args[0], ast.Constant)
        or not isinstance(call.args[0].value, str)
        or not isinstance(call.args[1], ast.Name)
        or call.args[1].id != namespace
    ):
        raise ValueError("Unsupported portable source literal.")
    source = call.args[0].value
    names = [port.name for port in ir.root.inputs]
    expected = (
        namespace
        + " = {'__name__': '__splime_public_function__'}\nexec("
        + repr(source)
        + ", "
        + namespace
        + ")\nreturn "
        + namespace
        + "["
        + repr(entrypoint)
        + "]("
        + ", ".join(name + "=" + name for name in names)
        + ")\n"
    )
    if ast.dump(ast.parse(ir.root.body), include_attributes=False) != ast.dump(
        ast.parse(expected), include_attributes=False
    ):
        raise ValueError("The portable wrapper changed.")
    return source, dependencies


def validated_snapshot(facts, source, entrypoint, yaml_dependencies):
    """Bind snapshot to the exact wrapper, distributions and native schemas."""
    facts = checked_source_metadata({"recipe_source": facts})
    if facts.get("schema") != SOURCE_SCHEMA:
        raise ValueError("Choose the versioned public source snapshot.")
    snapshot = facts["snapshot"]
    if snapshot["source"] != source or snapshot["entrypoint"] != entrypoint:
        raise ValueError("The public source snapshot differs from the exact wrapper.")
    dependencies = []
    for raw in snapshot["dependencies"]:
        requirement = Requirement(raw)
        specifiers = list(requirement.specifier)
        if (
            len(specifiers) != 1
            or specifiers[0].operator != "=="
            or "*" in specifiers[0].version
            or requirement.marker
            or requirement.extras
            or requirement.url
        ):
            raise ValueError("The public source snapshot needs exact portable requirements.")
        dependencies.append(requirement.name + "==" + specifiers[0].version)
    if dependencies != yaml_dependencies:
        raise ValueError("The public source snapshot differs from the exact YAML dependencies/order.")
    # Reuse the native parser, never import/evaluate owner source. The transport
    # already bounds the document; derive parser allowances from these bytes.
    from spl.personal.source_signature import inspect_source
    from spl.personal.errors import PersonalError

    schema_bytes = len(rfc8785.dumps([facts["input_schema"], facts["output_schema"]])) + len(source.encode()) + 1
    try:
        inspected = inspect_source(
            {"text": source, "entrypoint": entrypoint},
            limits={"source_bytes": len(source.encode()) + 1, "schema_bytes": schema_bytes},
        )
    except PersonalError as exc:
        raise ValueError("The public source snapshot does not have a supported native signature.") from exc
    function = next((item for item in inspected["functions"] if item["name"] == entrypoint), None)
    if (
        not function
        or not function["supported"]
        or function["input_schema"] != facts["input_schema"]
        or function["output_schema"] != facts["output_schema"]
    ):
        raise ValueError("The public source snapshot schemas differ from the exact source.")
    return deepcopy(snapshot)
