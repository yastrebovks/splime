"""Fixture inputs must survive a component-only clone; temporary outputs are allowed."""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def external_file_ancestors(source: str, filename: Path) -> list[int]:
    violations = []
    for node in ast.walk(ast.parse(source)):
        if not (
            isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Attribute)
            and node.value.attr == "parents"
            and isinstance(node.slice, ast.Constant)
            and isinstance(node.slice.value, int)
        ):
            continue
        base = node.value.value
        if not any(isinstance(item, ast.Name) and item.id == "__file__" for item in ast.walk(base)):
            continue
        ancestor = filename.resolve().parents[node.slice.value]
        if not ancestor.is_relative_to(ROOT):
            violations.append(node.lineno)
    return violations


def test_all_test_source_fixture_ancestors_stay_in_component():
    violations = []
    for filename in [*(ROOT / "tests").rglob("*.py"), *(ROOT / "integration_tests").rglob("*.py")]:
        violations.extend(
            f"{filename.relative_to(ROOT)}:{line}" for line in external_file_ancestors(filename.read_text(), filename)
        )
    assert not violations, "External checkout fixture dependency: " + ", ".join(violations)


def test_fixture_guard_rejects_workspace_parent_but_accepts_component_and_temporary_paths():
    filename = ROOT / "tests" / "core" / "sample.py"
    assert external_file_ancestors('p = Path(__file__).resolve().parents[3] / "artifacts"', filename) == [1]
    assert external_file_ancestors('p = Path(__file__).resolve().parents[2] / "tests"', filename) == []
    assert external_file_ancestors('p = tmp_path / "generated.db"', filename) == []
