"""Public source export/import snapshots module values into the published version."""

import importlib.util
import sys
from pathlib import Path

import pytest
from spl import spl_export_to_file, spl_import_from_file


def module(path: Path, source: str):
    path.write_text(source)
    spec = importlib.util.spec_from_file_location(path.stem, path)
    value = importlib.util.module_from_spec(spec)
    sys.modules[path.stem] = value
    spec.loader.exec_module(value)
    return value


def test_values_and_nested_helper_are_frozen_in_published_source(tmp_path):
    user = module(
        tmp_path / "captured_user.py",
        """
TAX = 0.2
DATA = {"count": 2, "label": "invoice", "enabled": True, "empty": None,
        "tuple": (3, 4), "list": [5, 6], "flags": frozenset(("b", "a"))}
def helper(amount):
    return amount * (1 + TAX)
def invoice(amount):
    return helper(amount), DATA
""",
    )
    expected = (12.0, dict(user.DATA))
    target = tmp_path / "invoice.yaml"
    try:
        spl_export_to_file(target, [user.invoice])
        user.TAX = 9
        user.DATA["count"] = 999
        namespace = {}
        spl_import_from_file(target, globals=namespace)
        assert namespace["invoice"](10) == expected
        assert "frozenset" in target.read_text()
    finally:
        sys.modules.pop(user.__name__)


@pytest.mark.parametrize(
    "definition, typename",
    [
        ("object()", "object"),
        ("{'nested': object()}", "object"),
        ("float('inf')", "float"),
    ],
)
def test_unsupported_global_names_its_type_and_fix(tmp_path, definition, typename):
    user = module(tmp_path / "bad_capture.py", f"BAD = {definition}\ndef read():\n    return BAD\n")
    try:
        with pytest.raises((TypeError, ValueError)) as caught:
            spl_export_to_file(tmp_path / "bad.yaml", [user.read])
        message = str(caught.value)
        assert "BAD" in message and typename in message
        assert "pass" in message.lower() or "parameter" in message.lower()
    finally:
        sys.modules.pop(user.__name__)


def test_cyclic_global_is_rejected_at_publication(tmp_path):
    user = module(tmp_path / "cycle_capture.py", "DATA=[]\nDATA.append(DATA)\ndef read():\n    return DATA\n")
    try:
        with pytest.raises(ValueError, match="DATA.*cyclic"):
            spl_export_to_file(tmp_path / "cycle.yaml", [user.read])
    finally:
        sys.modules.pop(user.__name__)
