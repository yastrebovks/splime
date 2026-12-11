"""Bounded, parser-only function inspection. This grants no execution authority."""

from __future__ import annotations

import ast
from typing import Any
from jsonschema import Draft202012Validator, SchemaError

from .errors import ErrorCode, PersonalError
from .validation import canonical


def annotation(node: ast.expr | None, *, schema_bytes=8192) -> dict[str, Any]:
    """JSON input types only; unknown annotations must never become untyped JSON."""
    if node is None:
        return {}
    if isinstance(node, ast.Constant):
        if node.value is None:
            return {"type": "null"}
        if isinstance(node.value, str):
            return annotation(ast.parse(node.value, mode="eval").body, schema_bytes=schema_bytes)
    if isinstance(node, ast.Name):
        kind = {
            "int": "integer",
            "float": "number",
            "str": "string",
            "bool": "boolean",
            "list": "array",
            "dict": "object",
            "None": "null",
        }.get(node.id)
        if kind:
            return {"type": kind}
        if node.id == "Any":
            return {}
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return {
            "anyOf": [
                annotation(node.left, schema_bytes=schema_bytes),
                annotation(node.right, schema_bytes=schema_bytes),
            ]
        }
    if isinstance(node, ast.Subscript):
        name = (
            node.value.id
            if isinstance(node.value, ast.Name)
            else node.value.attr
            if isinstance(node.value, ast.Attribute)
            else ""
        )
        if name == "Annotated":
            values = node.slice.elts if isinstance(node.slice, ast.Tuple) else []
            if len(values) != 2:
                raise ValueError("Use one literal JSON schema annotation")
            base = annotation(values[0], schema_bytes=schema_bytes)
            metadata = ast.literal_eval(values[1])
            if (
                type(metadata) is not dict
                or set(metadata) != {"json_schema"}
                or type(metadata["json_schema"]) is not dict
            ):
                raise ValueError("Use a literal json_schema object")
            schema = metadata["json_schema"]
            try:
                encoded = canonical(schema)
            except PersonalError:
                raise ValueError("Use finite JSON schema data") from None
            if len(encoded) > schema_bytes:
                raise ValueError("The annotated schema is too large")

            def local(value, depth=0):
                if depth > 32:
                    return False
                if isinstance(value, dict):
                    return all(
                        (key not in {"$ref", "$dynamicRef"} or isinstance(child, str) and child.startswith("#"))
                        and local(child, depth + 1)
                        for key, child in value.items()
                    )
                return all(local(child, depth + 1) for child in value) if isinstance(value, list) else True

            if not local(schema):
                raise ValueError("Only local schema references are supported")
            try:
                Draft202012Validator.check_schema(schema)
            except SchemaError:
                raise ValueError("Invalid annotated JSON schema") from None
            # Intersect with the declared Python type; metadata cannot widen it.
            return {
                **base,
                **{k: schema[k] for k in ("format", "x-media-accept", "x-advanced") if k in schema},
                "allOf": [schema],
            }
        if name in ("list", "List"):
            return {"type": "array", "items": annotation(node.slice, schema_bytes=schema_bytes)}
        if name in ("dict", "Dict"):
            values = node.slice.elts if isinstance(node.slice, ast.Tuple) else []
            if len(values) == 2 and isinstance(values[0], ast.Name) and values[0].id == "str":
                return {"type": "object", "additionalProperties": annotation(values[1], schema_bytes=schema_bytes)}
        if name == "Optional":
            return {"anyOf": [annotation(node.slice, schema_bytes=schema_bytes), {"type": "null"}]}
        if name == "Literal":
            choices = node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]
            values = [ast.literal_eval(choice) for choice in choices]
            if values and all(type(v) in (str, int, float, bool, type(None)) for v in values):
                canonical(values)
                return {"enum": values}
    raise ValueError("Unsupported annotation")


def nullable(spec):
    return (
        spec.get("type") == "null"
        or any(nullable(part) for part in spec.get("anyOf", []))
        or ("enum" in spec and None in spec["enum"])
    )


def inspect_source(value: Any, *, limits=None) -> dict[str, Any]:
    if type(value) is not dict or set(value) != {"text", "entrypoint"}:
        raise PersonalError(ErrorCode.INVALID_SCHEMA)
    from .workload_limits import current

    limits = limits or current()
    text, selected = value["text"], value["entrypoint"]
    if not isinstance(text, str) or len(text.encode()) > limits["source_bytes"]:
        raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
    if selected is not None and (not isinstance(selected, str) or len(selected) > 200):
        raise PersonalError(ErrorCode.INVALID_SCHEMA)
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return {"functions": [], "selected": None, "diagnostic": "invalid_python"}
    functions = []
    for function in tree.body:
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)) or function.name.startswith("_"):
            continue
        if len(functions) >= 32:
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        args = function.args
        supported = not (args.posonlyargs or args.vararg or args.kwarg or isinstance(function, ast.AsyncFunctionDef))
        properties, required, diagnostics = {}, [], []
        order = []
        defaults = [None] * (len(args.args) - len(args.defaults)) + list(args.defaults)
        for arg, default in zip(args.args + args.kwonlyargs, defaults + args.kw_defaults):
            order.append(arg.arg)
            try:
                spec = annotation(arg.annotation, schema_bytes=limits["schema_bytes"])
            except (ValueError, TypeError, SyntaxError, RecursionError, OverflowError):
                spec = {}
                supported = False
                diagnostics.append(
                    f"Unsupported signature: parameter {arg.arg!r} has type {ast.unparse(arg.annotation)}."
                )
            if default is None:
                if not nullable(spec):
                    required.append(arg.arg)
            else:
                try:
                    # Literal AST only: never eval, import, or invoke a default.
                    literal = ast.literal_eval(default)
                    if len(canonical(literal)) > 4096:
                        raise ValueError
                    if not Draft202012Validator(spec).is_valid(literal):
                        raise ValueError
                    spec["default"] = literal
                except (ValueError, TypeError, SyntaxError, RecursionError, OverflowError):
                    supported = False
            properties[arg.arg] = spec
        output = output_annotation(function, properties)
        functions.append(
            {
                "name": function.name,
                "supported": supported,
                "output_supported": output is not None,
                "input_order": [n for n in order if n in required] + [n for n in order if n not in required],
                "diagnostic": " ".join(diagnostics) or None,
                "input_schema": {
                    "type": "object",
                    "properties": properties,
                    "required": required,
                    "additionalProperties": False,
                },
                "output_schema": output,
            }
        )
    names = [f["name"] for f in functions]
    selected = selected if selected in names else names[0] if len(names) == 1 else None
    return {"functions": functions, "selected": selected, "diagnostic": None}


def output_annotation(function, properties):
    """Suggest a schema only for syntactically clear dictionary returns."""

    def infer(node):
        if isinstance(node, ast.Constant):
            kind = {int: "integer", float: "number", str: "string", bool: "boolean", type(None): "null"}.get(
                type(node.value)
            )
            return {"type": kind} if kind else None
        if isinstance(node, ast.Name):
            spec = properties.get(node.id)
            return {k: v for k, v in spec.items() if k != "default"} if spec else None
        if isinstance(node, ast.BinOp):
            left, right = infer(node.left), infer(node.right)
            if left and right and left.get("type") == right.get("type") and left["type"] in ("integer", "number"):
                return {"type": "number" if isinstance(node.op, ast.Div) else left["type"]}
        if isinstance(node, ast.Dict) and len(node.keys) <= 32:
            result = {}
            for key, value in zip(node.keys, node.values):
                spec = infer(value)
                if not isinstance(key, ast.Constant) or not isinstance(key.value, str) or spec is None:
                    return None
                result[key.value] = spec
            return {"type": "object", "properties": result, "required": list(result), "additionalProperties": False}
        return None

    # Walk the function body, excluding nested definitions and their returns.
    def returns(nodes):
        for node in nodes:
            if isinstance(node, ast.Return):
                yield infer(node.value)
            elif not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                yield from returns(list(ast.iter_child_nodes(node)))

    schemas = list(returns(function.body))
    declared = None
    if function.returns is not None:
        try:
            declared = annotation(function.returns)
        except (ValueError, TypeError, SyntaxError, RecursionError, OverflowError):
            declared = None
        if declared and (
            not schemas or not schemas[0] or schemas[0].get("type") != "object" or any(v != schemas[0] for v in schemas)
        ):
            return declared
    if not schemas or any(s != schemas[0] for s in schemas) or not schemas[0] or schemas[0].get("type") != "object":
        return None
    from .inference_adapter import output_schema
    from .model_catalog import ModelError

    try:
        return output_schema(schemas[0])
    except ModelError:
        return declared
