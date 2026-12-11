"""Value snapshots for source-backed user functions, without pickle or eval."""

from __future__ import annotations

import ast
import math
from typing import Any

VALUE_TYPES = (int, float, str, bool, type(None), tuple, list, dict, frozenset)


def is_captured_value(value: Any) -> bool:
    return type(value) in VALUE_TYPES


def value_expression(value: Any, name: str) -> ast.expr:
    active: set[int] = set()

    def build(item: Any, depth: int) -> ast.expr:
        if not is_captured_value(item):
            raise TypeError(
                f"cannot capture global {name!r}: unsupported value type "
                f"{type(item).__module__}.{type(item).__qualname__}. "
                "Pass it as a function parameter or replace it with JSON-compatible values."
            )
        if depth > 100 or id(item) in active:
            raise ValueError(f"cannot capture global {name!r}: cyclic or excessively nested value; pass it explicitly")
        if type(item) is float and not math.isfinite(item):
            raise ValueError(f"cannot capture global {name!r} (float): use a finite number or pass it explicitly")
        if type(item) in (tuple, list, dict, frozenset):
            active.add(id(item))
            try:
                if type(item) is dict:
                    return ast.Dict(
                        keys=[build(k, depth + 1) for k in item], values=[build(v, depth + 1) for v in item.values()]
                    )
                children = [build(child, depth + 1) for child in item]
                if type(item) is list:
                    return ast.List(elts=children, ctx=ast.Load())
                if type(item) is frozenset:
                    children.sort(key=ast.dump)
                    return ast.Call(
                        func=ast.Name(id="frozenset", ctx=ast.Load()),
                        args=[ast.Tuple(elts=children, ctx=ast.Load())],
                        keywords=[],
                    )
                return ast.Tuple(elts=children, ctx=ast.Load())
            finally:
                active.remove(id(item))
        return ast.Constant(value=item)

    return build(value, 0)


class InlineValues(ast.NodeTransformer):
    def __init__(self, values: dict[str, Any]):
        self.values = values

    def visit_Name(self, node: ast.Name) -> ast.expr:
        if node.id in self.values and isinstance(node.ctx, ast.Load):
            return ast.copy_location(value_expression(self.values[node.id], node.id), node)
        return node
