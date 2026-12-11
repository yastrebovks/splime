"""Targeted golden-harness regressions; no real hardware or daemon fake PASS."""

import gzip
import importlib.util
import json
from pathlib import Path
import sys
import pytest

GOLDEN = Path(__file__).resolve().parents[2] / "qa/golden"


def load(name):
    if str(GOLDEN) not in sys.path:
        sys.path.insert(0, str(GOLDEN))
    spec = importlib.util.spec_from_file_location(name, GOLDEN / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def row(kind):
    limits = {
        "Personal memory limit": 100,
        "physical memory after the OS reserve": 100,
        "sustainably available memory": 80,
    }
    hard = []
    risk = False
    if kind == "configured_budget":
        limits["Personal memory limit"] = 10
        hard = ["Personal memory limit"]
    elif kind == "hardware_capacity":
        limits["physical memory after the OS reserve"] = 10
        limits["sustainably available memory"] = 8
        hard = ["physical memory after the OS reserve"]
    elif kind == "temporary_pressure":
        limits["sustainably available memory"] = 10
        risk = True
    labels = {
        "configured_budget": "Exceeds configured memory budget",
        "hardware_capacity": "Won't fit on this computer",
        "temporary_pressure": "Needs memory pressure review",
    }
    memory = {
        "memory_bytes": 20,
        "limits": limits,
        "blocked": True,
        "hard_exceeded": hard,
        "risk_required": risk,
        "risk_accepted": False,
        "physical_memory_bytes": 128,
        "actions": ["Review Resources"],
        "message": "Precise assessment",
    }
    return {
        "id": "fixture",
        "bytes": 12,
        "fit": {
            "status": "Won't fit",
            "estimate_placement": "host",
            "memory_class_bytes": 128,
            "terms": {"resident_bytes": 20, "weights_bytes": 12},
            "capacity": {"status": labels[kind], "bytes": min(limits.values())},
            "availability": {"status": memory["message"], "hint": "Review Resources"},
            "memory_assessment": memory,
            "reason": "test",
            "speed": "Not measured on this computer",
        },
    }


@pytest.mark.parametrize("kind", ["configured_budget", "hardware_capacity", "temporary_pressure"])
def test_fit_golden_checks_distinct_typed_constraints(kind):
    golden = load("gp17_hardware")
    assert golden.validate_fit(row(kind))["blocking_constraints"] == [kind]


def test_fit_golden_refuses_a_policy_label_without_its_numeric_limit():
    golden = load("gp17_hardware")
    data = row("configured_budget")
    data["fit"]["memory_assessment"]["limits"]["Personal memory limit"] = 100
    with pytest.raises(AssertionError):
        golden.validate_fit(data)


def test_uv_diagnostics_keep_exact_cause_longer_than_terminal_summary_and_redact_credentials(tmp_path):
    support = load("support")
    root = tmp_path / "owned"
    log = root / "worker/environment-builds/a/install.log"
    log.parent.mkdir(parents=True)
    text = (
        "UV_OFFLINE=1\n"
        + ("resolution detail\n" * 180)
        + "No cached distribution: package==9.4\nhttps://user:password@example.test/simple?token=private-query\nknown-credential\n"
    )
    log.write_text(text)
    out = tmp_path / "evidence"
    paths = support.preserve_environment_diagnostics(root, out, ["known-credential"])
    assert len(paths) == 1
    value = json.loads(gzip.decompress(Path(paths[0]).read_bytes()))
    saved = value["files"][0]
    assert (
        saved["truncated"] is False
        and "No cached distribution: package==9.4" in saved["content"]
        and len(saved["content"]) > 900
    )
    assert all(secret not in saved["content"] for secret in ("password", "private-query", "known-credential"))
    assert "resolution detail" in saved["content"]
