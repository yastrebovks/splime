"""Draft approval scope contracts. No fake model output counts as qualification."""

from copy import deepcopy
from uuid import uuid4
import pytest
from .test_local_python import python_service as python_service, source
from spl.personal.local_python.service import PythonFailure
from spl.personal.registry_functions import execution_digest

ACCESS = {"profiles": ["qwen3.5-4b"], "calls": 2, "tokens": 2048}


def test_function_model_permission_is_versioned_and_in_the_approval(python_service):
    f = python_service.save(source(model_access=ACCESS))
    assert f["model_access"] == ACCESS and f["state"] == "draft"
    python_service.approve(f["id"], {"operation_id": str(uuid4()), "source_digest": f["source_digest"]})
    altered = source(model_access={**ACCESS, "calls": 3})
    new = python_service.save(altered, function_id=f["function_id"])
    assert new["state"] == "draft" and new["version"] != f["version"]
    assert new["source_digest"] != f["source_digest"] and execution_digest(new) != execution_digest(f)
    assert python_service.functions.get(f["id"])["model_access"] == ACCESS
    with pytest.raises(PythonFailure):
        python_service.approve(new["id"], {"operation_id": str(uuid4()), "source_digest": f["source_digest"]})


@pytest.mark.parametrize(
    "changes",
    [
        {"profiles": []},
        {"profiles": ["missing-profile"]},
        {"profiles": ["qwen3-embedding-0.6b"]},
        {"calls": 0},
        {"calls": 65},
        {"calls": True},
        {"tokens": 0},
        {"tokens": 10000000},
        {"profiles": ["qwen3.5-4b", "qwen3.5-4b"]},
        {"owner_token": "not-allowed"},
    ],
)
def test_function_model_scope_is_finite_chat_only_and_owner_selected(python_service, changes):
    with pytest.raises(PythonFailure):
        python_service.save(source(model_access={**ACCESS, **changes}))
    assert not python_service.list("solutions")


def test_worker_wrapper_refuses_task_model_scope_before_executing_source(tmp_path):
    from spl.registry_function_runtime import execute_definition

    marker = tmp_path / "must-not-execute"
    definition = {
        "source": f'open({str(marker)!r},"w").write("bad")\ndef square(n: int):\n    return n*n\n',
        "entrypoint": "square",
        "filename": "square.py",
        "input_schema": {
            "type": "object",
            "properties": {"n": {"type": "integer"}},
            "required": ["n"],
            "additionalProperties": False,
        },
        "model_access": ACCESS,
        "provenance": "owner",
    }
    with pytest.raises(RuntimeError, match="model access"):
        execute_definition(definition, {"n": 3})
    assert not marker.exists()
