"""Owner execution diagnostics retain user frames and preserve control exits."""

from pathlib import Path
import json
import pytest
from spl import RunFailedError
from spl.daemon.spl_free_runner import NodeStageError, execute


def invocation(tmp_path: Path, body: str):
    module = tmp_path / "user_function.py"
    module.write_text("def helper():\n    " + body + "\n\ndef divide():\n    return helper()\n")
    inputs = tmp_path / "inputs.json"
    inputs.write_text(json.dumps({"args": [], "kwargs": {}}))
    return dict(
        module_path=module,
        module_name="captured_user_function",
        entrypoint="divide",
        input_path=inputs,
        result_path=tmp_path / "result.json",
        artifacts_dir=tmp_path / "artifacts",
    )


def test_failure_retains_type_message_and_only_user_frames(tmp_path):
    with pytest.raises(NodeStageError) as error:
        execute(**invocation(tmp_path, "return 1 // 0"))
    detail = str(error.value)
    assert "ZeroDivisionError: integer division or modulo by zero" in detail
    frames = detail.partition("Traceback (user code):")[2]
    assert "in divide" in frames and "in helper" in frames
    assert "spl_free_runner.py" not in frames
    exc = RunFailedError("owned-run", "server", "failed", detail)
    assert exc.run_id == "owned-run"
    assert exc.exception_type == "ZeroDivisionError"
    assert exc.exception_message == "integer division or modulo by zero"
    assert exc.user_traceback == frames.strip()


@pytest.mark.parametrize("name,exception", [("SystemExit", SystemExit), ("KeyboardInterrupt", KeyboardInterrupt)])
def test_control_exits_are_not_wrapped_as_function_failures(tmp_path, name, exception):
    with pytest.raises(exception):
        execute(**invocation(tmp_path, "raise " + name + "(17)"))


def test_traceback_uses_object_identity_without_worker_filesystem_paths(tmp_path):
    module = tmp_path / "private-worker" / "generated-modules" / "object_module.py"
    module.parent.mkdir(parents=True)
    module.write_text("def divide():\n    return 1 // 0\n")
    inputs = tmp_path / "input.json"
    inputs.write_text('{"args":[],"kwargs":{}}')
    with pytest.raises(NodeStageError) as failure:
        execute(
            module_path=module,
            module_name="user_object",
            entrypoint="divide",
            input_path=inputs,
            result_path=tmp_path / "result.json",
            artifacts_dir=tmp_path / "artifacts",
        )
    text = str(failure.value)
    assert "Object divide" in text and "1 // 0" in text and "line 2" in text
    assert str(tmp_path) not in text and "generated-modules" not in text and "object_module.py" not in text
