import ast
import builtins
import dis
import inspect
import sys
import textwrap
import typing
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from types import CodeType, FunctionType
from typing import Annotated, Any, Generator, cast

from spl.core._yaml import yaml

import spl.core.entities.node as m_node
from spl.core.entities.control import DSPLImport
from spl.core.entities.captured_values import InlineValues, is_captured_value, value_expression
from spl.core.entities.distribution import get_dependencies_from_module_name
from spl.core.entities.node import DEFAULT_PORT, InputPort, OutputPort
from spl.core.ir.common import DBase
from spl.core.ir.parse import _attach, _branch, ir_parse
from spl.core.ir.unparse import ir_unparse

LOCATION_DUNDER_NAME = "__spl_location__"
METADATA_DUNDER_NAME = "__spl_metadata__"


@dataclass
class _body:  # noqa: N801
    value: str


yaml.add_representer(
    _body, lambda dumper, data: dumper.represent_scalar("tag:yaml.org,2002:str", data.value, style="|")
)


@dataclass(frozen=True)
class DFunction(DBase):
    name: str
    body: str
    inputs: list[InputPort]
    outputs: list[OutputPort] | None

    def __hash__(self) -> int:
        return hash((self.name, self.body, tuple(self.inputs), tuple(self.outputs or ())))

    def __repr__(self) -> str:
        return "{}({})".format(self.__class__.__name__, repr(self.name))


yaml.add_representer(
    DFunction,
    lambda dumper, data: dumper.represent_mapping(
        "!DFunction",
        {
            "name": data.name,
            "inputs": list(map(lambda x: {"name": x.name, "type": x.typ_, "default": x.default}, data.inputs)),
            "outputs": None
            if data.outputs is None
            else list(map(lambda x: {"name": x.name, "type": x.typ_}, data.outputs)),
            "body": _body(data.body),
        },
    ),
)


yaml.add_constructor(
    "!DFunction",
    lambda loader, node: (
        lambda data: DFunction(
            name=data["name"],
            body=data["body"],
            inputs=[InputPort(name=x["name"], typ_=x["type"], default=x.get("default")) for x in data["inputs"]],
            outputs=[OutputPort(name=x["name"], typ_=x["type"]) for x in data["outputs"]],
        )
    )(cast(dict[str, Any], loader.construct_mapping(cast(Any, node), deep=True))),
)


def get_dependency_names_from_bytecode(f: FunctionType | CodeType | str) -> Generator[str]:
    """Yield external names while respecting bindings in nested code objects."""

    def scan(
        value: FunctionType | CodeType | str,
        enclosing_bindings: frozenset[str],
    ) -> Generator[str]:
        if isinstance(value, FunctionType):
            code: CodeType | None = value.__code__
        elif isinstance(value, CodeType):
            code = value
        else:
            code = None

        local_bindings = frozenset((*code.co_varnames, *code.co_cellvars)) if code is not None else frozenset()
        child_bindings = local_bindings | frozenset(code.co_freevars) if code is not None else frozenset()
        for instruction in dis.Bytecode(value):
            match instruction.opname:
                case "LOAD_GLOBAL" | "LOAD_NAME" | "LOAD_DEREF" | "LOAD_CLASSDEREF":
                    name = cast(str, instruction.argval)
                    if name not in enclosing_bindings | local_bindings:
                        yield name
                case "LOAD_CONST":
                    if isinstance(instruction.argval, CodeType):
                        yield from scan(
                            instruction.argval,
                            enclosing_bindings | child_bindings,
                        )

    yield from scan(f, frozenset())


def get_dependencies_from_bytecode(frame_offset: int, f: FunctionType | CodeType | str) -> Generator[Any]:
    g = sys._getframe(1 + frame_offset).f_globals

    names = sorted(filter(lambda x: x not in vars(builtins), set(get_dependency_names_from_bytecode(f))))

    if missing_names := (set(names) - set(g.keys())):
        raise ValueError("missing names: {}".format(", ".join(sorted(missing_names))))

    for name in names:
        if not is_captured_value(g[name]):
            yield ir_parse(g[name], name)


def get_dependencies_from_ast(frame_offset: int, tree: ast.FunctionDef) -> Generator[Any]:
    for value in map(ast.unparse, filter(None, [x.annotation for x in tree.args.args])):
        yield from get_dependencies_from_bytecode(frame_offset + 1, value)
    for value in map(ast.unparse, tree.args.defaults):
        yield from get_dependencies_from_bytecode(frame_offset + 1, value)

    yield from get_static_import_dependencies(tree)


def get_static_import_dependencies(tree: ast.FunctionDef) -> Generator[Any]:
    """Capture distribution ownership for imports that remain in a function body."""

    # Imports in a function body are deliberately absent from bytecode's global
    # reads.  Record their import-root ownership while still leaving the import
    # at its original (lazy) location in the function body.
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.partition(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.partition(".")[0])
    for root in sorted(roots - {"spl", "_spl_components"}):
        yield from get_dependencies_from_module_name(root)


def serialize_function_output(func: FunctionType, tree: ast.FunctionDef) -> list[OutputPort]:
    name = DEFAULT_PORT

    return_type = cast(Any, func.__annotations__).get("return")
    if (return_type is not None) and (typing.get_origin(return_type) == Annotated):
        (_, name, *_) = typing.get_args(return_type)

    return [OutputPort(name=name, typ_=ast.unparse(tree.returns) if (tree.returns is not None) else None)]


def _validate_live_function(func: FunctionType, tree: ast.FunctionDef) -> None:
    """Reject callable features that ``!DFunction`` cannot represent."""
    if inspect.iscoroutinefunction(func) or inspect.isasyncgenfunction(func) or inspect.isgeneratorfunction(func):
        raise ValueError(
            f"cannot serialize function {func.__qualname__!r}: async and generator entrypoints are unsupported"
        )
    args = tree.args
    unsupported: list[str] = []
    if args.posonlyargs:
        unsupported.append("positional-only parameters")
    if args.kwonlyargs or args.kw_defaults:
        unsupported.append("keyword-only parameters")
    if args.vararg is not None:
        unsupported.append("*args")
    if args.kwarg is not None:
        unsupported.append("**kwargs")

    signature = "{}{}".format(func.__name__, inspect.signature(func))
    if unsupported:
        raise ValueError(
            "cannot serialize function {!r}: unsupported parameter kinds: {}. "
            "splime 0.4.x publishes functions with plain positional-or-keyword parameters only; "
            "refactor `{}` into explicit parameters.".format(
                func.__qualname__,
                ", ".join(unsupported),
                signature,
            )
        )

    # Only the function's own freevars are captures from an outer scope.
    # Nested code objects use freevars for ordinary comprehensions, genexprs,
    # lambdas, and inner defs that read this function's parameters or locals.
    captured = sorted(func.__code__.co_freevars)
    if captured:
        raise ValueError(
            "cannot serialize function {!r}: captured closure variables: {}. "
            "splime 0.4.x cannot publish closure cells; move the function to module level "
            "or pass captured values as explicit parameters.".format(func.__qualname__, ", ".join(captured))
        )


def serialize_function(func: FunctionType, tree: ast.FunctionDef | None = None) -> DFunction:
    """Serialize a supported live function into the legacy ``!DFunction`` shape.

    This is the fail-closed boundary used by live publication and ``lift``.
    splime 0.4.x only represents positional-or-keyword parameters and cannot
    represent closure cells, so unsupported live callables are rejected here.
    Already-serialized YAML is loaded directly as :class:`DFunction` and does
    not pass through this guard; its schema and registration behavior remain
    unchanged.
    """
    if tree is None:
        # dedent: getsource keeps the original indentation, so a function
        # defined inside an ``if``/``with``/function body would not parse.
        [node] = ast.parse(textwrap.dedent(inspect.getsource(func))).body
        tree = cast(ast.FunctionDef, node)

    _validate_live_function(func, tree)
    args = tree.args

    names = set(get_dependency_names_from_bytecode(func))
    for expr in [*args.defaults, *(a.annotation for a in args.args if a.annotation is not None)]:
        names.update(get_dependency_names_from_bytecode(ast.unparse(expr)))
    values = {
        name: func.__globals__[name]
        for name in sorted(names)
        if name in func.__globals__ and is_captured_value(func.__globals__[name])
    }
    assignments = [
        ast.Assign(targets=[ast.Name(id=name, ctx=ast.Store())], value=value_expression(value, name))
        for name, value in values.items()
    ]
    inline = InlineValues(values)

    return DFunction(
        name=tree.name,
        body=ast.unparse(ast.fix_missing_locations(ast.Module(body=[*assignments, *tree.body], type_ignores=[]))),
        inputs=[
            InputPort(
                name=a.arg,
                typ_=ast.unparse(inline.visit(a.annotation)) if a.annotation is not None else None,
                default=ast.unparse(inline.visit(d)) if d is not None else None,
            )
            for a, d in zip(args.args, [*[None] * (len(args.args) - len(args.defaults)), *args.defaults], strict=True)
        ],
        outputs=serialize_function_output(func, tree),
    )


@ir_parse.register(lambda x: isinstance(x, FunctionType) and (getattr(x, "__module__", None) == "__main__"))
def _ir_parse__function(x: FunctionType, name: str | None = None) -> _attach | _branch:

    if hasattr(x, LOCATION_DUNDER_NAME):
        # We imported this function using SPL, using it's metadata.
        return _attach(chain([DSPLImport(*getattr(x, LOCATION_DUNDER_NAME))]))

    [node] = ast.parse(textwrap.dedent(inspect.getsource(x))).body
    tree = cast(ast.FunctionDef, node)
    return _branch(
        x,
        lambda: serialize_function(x, tree),
        lambda frame_offset: chain(
            get_dependencies_from_bytecode(frame_offset, x), get_dependencies_from_ast(frame_offset, tree)
        ),
    )


def get_function_metadata(func: FunctionType) -> DFunction:
    if hasattr(func, METADATA_DUNDER_NAME):
        # We imported this function using SPL, using it's metadata.
        return cast(DFunction, getattr(func, METADATA_DUNDER_NAME))
    return serialize_function(func)


@ir_parse.register(lambda x: isinstance(x, FunctionType) and hasattr(x, METADATA_DUNDER_NAME))
def _ir_parse__function_metadata(x: FunctionType, name: str | None = None) -> _branch:
    del name
    return _branch(x, lambda: get_function_metadata(x), lambda frame_offset: ())


@ir_unparse.register(lambda x: isinstance(x, DFunction))
def _ir_unparse__function(x: DFunction, source: Path) -> Generator[ast.stmt]:
    outputs = x.outputs or []
    yield ast.FunctionDef(
        name=x.name,
        body=ast.parse(x.body).body,
        # TODO: add support for multiple outputs
        returns=ast.parse(outputs[0].typ_, mode="eval").body if outputs and outputs[0].typ_ is not None else None,
        args=ast.arguments(
            args=[
                ast.arg(
                    arg=port.name, annotation=ast.parse(port.typ_, mode="eval").body if port.typ_ is not None else None
                )
                for port in x.inputs
            ],
            defaults=[ast.parse(port.default, mode="eval").body for port in x.inputs if port.default is not None],
        ),
    )

    # Importing helpers
    yield ast.ImportFrom(
        module=m_node.__name__, names=[ast.alias(name="InputPort"), ast.alias(name="OutputPort")], level=0
    )

    yield ast.ImportFrom(module=__name__, names=[ast.alias(name="DFunction")], level=0)

    # Marking function as spl-imported
    yield ast.Expr(
        value=ast.Call(
            func=ast.Name(id="setattr", ctx=ast.Load()),
            args=[
                ast.Name(id=x.name, ctx=ast.Load()),
                ast.Constant(value=LOCATION_DUNDER_NAME),
                ast.Tuple(elts=[ast.Constant(value=str(source.absolute())), ast.Constant(value=x.name)]),
            ],
        )
    )

    # Adding metadata
    yield ast.Expr(
        value=ast.Call(
            func=ast.Name(id="setattr", ctx=ast.Load()),
            args=[
                ast.Name(id=x.name, ctx=ast.Load()),
                ast.Constant(value=METADATA_DUNDER_NAME),
                ast.Call(
                    func=ast.Name(id="DFunction", ctx=ast.Load()),
                    keywords=[
                        ast.keyword(arg="name", value=ast.Constant(value=x.name)),
                        ast.keyword(arg="body", value=ast.Constant(value=x.body)),
                        ast.keyword(
                            arg="inputs",
                            value=ast.List(
                                elts=[
                                    ast.Call(
                                        func=ast.Name(id="InputPort", ctx=ast.Load()),
                                        keywords=[
                                            ast.keyword(arg="name", value=ast.Constant(value=port.name)),
                                            ast.keyword(arg="typ_", value=ast.Constant(value=port.typ_)),
                                            ast.keyword(arg="default", value=ast.Constant(value=port.default)),
                                        ],
                                    )
                                    for port in x.inputs
                                ],
                                ctx=ast.Load(),
                            ),
                        ),
                        ast.keyword(
                            arg="outputs",
                            value=ast.List(
                                elts=[
                                    ast.Call(
                                        func=ast.Name(id="OutputPort", ctx=ast.Load()),
                                        keywords=[
                                            ast.keyword(arg="name", value=ast.Constant(value=port.name)),
                                            ast.keyword(arg="typ_", value=ast.Constant(value=port.typ_)),
                                        ],
                                    )
                                    for port in outputs
                                ],
                                ctx=ast.Load(),
                            ),
                        ),
                    ],
                ),
            ],
        )
    )
