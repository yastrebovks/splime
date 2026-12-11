"""Small genuine owned Python children only; no VM/guest/Core or user process."""

import os
import sys
import subprocess
import time
import pytest
from spl._process import run_process_tree, BoundedProcessError


def test_bounded_happy_and_no_deadline():
    r = run_process_tree(
        [sys.executable, "-c", 'print("owned73")'], max_output_bytes=1024, timeout=None, stdin_source=subprocess.DEVNULL
    )
    assert r.stdout == "owned73\n" and r.returncode == 0


@pytest.mark.parametrize(
    "code,limit,expected",
    [('print("x"*100000)', 100, "process_output_limit"), ("import time;time.sleep(10)", 100, "process_deadline")],
)
def test_bound_output_deadline(code, limit, expected):
    with pytest.raises(BoundedProcessError, match=expected):
        run_process_tree([sys.executable, "-c", code], max_output_bytes=limit, timeout=0.2)


def test_callback_failure_bounded_cleanup():
    from contextlib import contextmanager

    owned = []

    @contextmanager
    def fence():
        def callback(p):
            owned.append(p)
            raise RuntimeError("primary-bind-failure")

        yield callback

    with pytest.raises(RuntimeError, match="primary-bind-failure"):
        run_process_tree(
            [sys.executable, "-c", 'print("x"*1000000);import time;time.sleep(10)'],
            timeout=0.2,
            max_output_bytes=100,
            start_context=fence,
        )
    assert owned[0].poll() is not None and owned[0].stdout.closed and owned[0].stderr.closed


def test_selector_constructor_failure_closes_child(monkeypatch):
    import spl._process as m

    owned = []
    popen = m.subprocess.Popen

    def child(*a, **kw):
        p = popen(*a, **kw)
        owned.append(p)
        return p

    monkeypatch.setattr(m.subprocess, "Popen", child)
    monkeypatch.setattr(m.selectors, "DefaultSelector", lambda: (_ for _ in ()).throw(OSError("selector-create")))
    with pytest.raises(BoundedProcessError, match="OSError"):
        m.run_process_tree([sys.executable, "-c", "import time;time.sleep(10)"], timeout=0.2, max_output_bytes=100)
    assert owned[0].poll() is not None and owned[0].stdout.closed and owned[0].stderr.closed


def test_permission_gate_binds_before_fast_exec_and_no_GO_on_rejection(tmp_path):
    from contextlib import contextmanager

    proof = tmp_path / "effect"
    events = []

    @contextmanager
    def good():
        def bind(p):
            assert not proof.exists()
            events.append(p.pid)

        yield bind

    r = run_process_tree(
        [
            sys.executable,
            "-c",
            'import pathlib,sys;pathlib.Path(sys.argv[1]).write_text("owned");print("ok")',
            str(proof),
        ],
        timeout=2,
        max_output_bytes=1024,
        start_context=good,
        permission_gate=True,
    )
    assert proof.read_text() == "owned" and r.stdout == "ok\n" and events
    proof.unlink()

    @contextmanager
    def reject():
        def bind(p):
            raise RuntimeError("refuse-before-GO")

        yield bind

    with pytest.raises(RuntimeError, match="refuse-before-GO"):
        run_process_tree(
            [sys.executable, "-c", 'import pathlib,sys;pathlib.Path(sys.argv[1]).write_text("bad")', str(proof)],
            timeout=2,
            max_output_bytes=1024,
            start_context=reject,
            permission_gate=True,
        )
    assert not proof.exists()


def test_context_exit_failure_still_owns_child():
    from contextlib import contextmanager

    children = []

    @contextmanager
    def fence():
        yield lambda p: children.append(p)
        raise RuntimeError("fence-exit-primary")

    with pytest.raises(RuntimeError, match="fence-exit-primary"):
        run_process_tree(
            [sys.executable, "-c", "import time;time.sleep(10)"],
            timeout=2,
            max_output_bytes=100,
            start_context=fence,
            permission_gate=True,
        )
    assert children[0].poll() is not None and children[0].stdout.closed and children[0].stderr.closed
