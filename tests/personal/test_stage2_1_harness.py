"""The golden harness must reclaim a controller even if __enter__ is interrupted."""

import importlib.util
from pathlib import Path
import subprocess
import sys
import pytest


def test_interrupted_personal_start_does_not_leave_its_process(monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "stage21_golden_support", Path(__file__).parents[2] / "qa/golden/support.py"
    )
    support = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(support)

    def interrupted(app):
        app.log = (app.root / "test.log").open("w")
        app.proc = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(60)"], start_new_session=True)
        raise KeyboardInterrupt

    monkeypatch.setattr(support.Personal, "start", interrupted)
    app = support.Personal()
    try:
        with pytest.raises(KeyboardInterrupt):
            app.__enter__()
        assert app.proc.poll() is not None, "Harness abandoned an owned process when startup was interrupted"
    finally:
        app.stop()
        app.temp.cleanup()
