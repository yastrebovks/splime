"""S05-R09: real argv boundaries, legal paths and live managed SDK lifecycle."""

import copy
import ctypes
import json
import subprocess
import sys
import time

import pytest

from spl.daemon.home_lock import DaemonHomeLock
from spl.daemon.host_resources import HostAuthority, ended, tool_demand
from spl.daemon.server import create_app
from spl.daemon.store import RegistryStore
from spl.personal import new_id
from spl.personal.dispatch_argv import darwin_argv, native_argv
from spl.personal.dispatch_process import alive, identity, process_argv
from spl.personal.dispatch_recovery import same_process


def shape(argv):
    return {
        "pid": 123,
        "ppid": 100,
        "pgid": 123,
        "start": "known",
        "boot": "known",
        "nonce": "own-nonce",
        "argv_version": 2,
        "argv": argv,
        "command": " ".join(argv),
    }


def test_equal_displays_do_not_mean_equal_arguments():
    a = shape([sys.executable, "-m", "own.module", "a b", "own-nonce"])
    b = shape([sys.executable, "-m", "own.module", "a", "b", "own-nonce"])
    assert a["command"] == b["command"]
    assert not same_process(a, b)
    assert not same_process(b, a)
    assert same_process(a, json.loads(json.dumps(a)))
    assert process_argv({k: v for k, v in a.items() if k not in {"argv_version", "argv"}}) is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("argv_version", 3),
        ("argv_version", True),
        ("argv_version", None),
        ("argv", None),
        ("argv", []),
        ("argv", 42),
        ("argv", [True]),
        ("argv", ["/bin/python", "\0", "own-nonce"]),
        ("argv", ["/bin/python", "own-nonce"] * 129),
        ("command", 42),
        ("command", "/bin/python own-nonce"),
        ("pid", True),
    ],
)
def test_bad_versioned_witnesses_refuse_without_raw_exception(field, value):
    valid = shape([sys.executable, "-m", "own.module", "own-nonce"])
    bad = {**valid, field: value}
    assert process_argv(bad) is None
    assert not same_process(bad, valid)
    assert not same_process(valid, bad)
    assert not ended(bad)


def test_native_buffer_keeps_empty_and_literal_arguments_excludes_environment():
    argv = ["/own executable", "", "a 'b\" \\ λ", "own-nonce"]
    raw = len(argv).to_bytes(ctypes.sizeof(ctypes.c_int), sys.byteorder, signed=True)
    raw += b"/executable\0\0\0" + b"\0".join(a.encode() for a in argv) + b"\0SECRET=must-not-escape\0"
    assert darwin_argv(raw) == argv
    for bad in (b"", raw[:3], raw[:20], b"\xff" * 20):
        assert darwin_argv(bad) is None


@pytest.mark.parametrize("name", ["plain", "space  home", "Юникод λ", "apostrophe' double\"", "back\\slash"])
def test_real_lossless_witness_whole_end_and_reopen(tmp_path, monkeypatch, name):
    case = tmp_path / name
    case.mkdir()
    monkeypatch.setenv("SPL_PERSONAL_HOST_ROOT", str(case / "host"))
    script = case / "owned worker.py"
    script.write_text("import sys;sys.stdin.buffer.read()\n")
    exe = case / "python ' \" \\ λ"
    exe.symlink_to(sys.executable)
    argv = [str(exe), str(script), "", "literal a ' b \" c \\ λ", "own-nonce"]
    child = subprocess.Popen(argv, stdin=subprocess.PIPE, start_new_session=True)
    host = HostAuthority.open(case / "control")
    try:
        witness = identity(child.pid, "own-nonce")
        # macOS may expose its canonical interpreter, all other boundaries exact.
        assert native_argv(child.pid)[1:] == argv[1:]
        assert process_argv(witness)[1:] == argv[1:]
        assert alive(witness) and not ended(witness)
        bad = copy.deepcopy(witness)
        bad["argv"][-2:-1] = ["literal", "a ' b \" c \\ λ"]
        bad["command"] = " ".join(bad["argv"])
        assert bad["command"] == witness["command"]
        assert not alive(bad) and not same_process(bad, witness)
        host.select_execution_profile(
            dict(
                schema_version=1,
                operation_id=new_id(),
                expected_revision=0,
                mode="native_admission_monitoring",
                decision_ref="Synthetic managed SDK lifecycle test",
            )
        )
        host.mutate(
            "lifecycle", {"schema_version": 1, "operation_id": "start", "expected_revision": 1, "action": "start"}
        )
        host.request("own", "own", tool_demand())
        with host.start_fence("own") as bind:
            bind(witness)
        assert not host.release("own")
        host.close()
        host = HostAuthority.open(case / "control")
        assert not host.release("own")
        child.stdin.close()
        child.wait(timeout=3)
        assert ended(witness)
        host.reconcile()
        assert host.lookup("own")["state"] == "released"
    finally:
        if child.poll() is None:
            child.stdin.close()
            child.wait(timeout=3)
        host.close()


@pytest.mark.parametrize("name", ["plain", "space home"])
def test_managed_sdk_runs_twice_before_shutdown(tmp_path, monkeypatch, name):
    case = tmp_path / name
    monkeypatch.setenv("SPL_PERSONAL_HOST_ROOT", str(case / "host"))
    monkeypatch.setenv("SPL_DAEMON_HOME", str(case / "daemon"))
    monkeypatch.setenv("SPL_RUNS_HOME", str(case / "daemon/runs"))
    monkeypatch.setenv("SPL_DAEMON_SECRET_BACKEND", "file")
    host = HostAuthority.open(case / "control")
    lock = DaemonHomeLock(case / "daemon")
    ident = lock.acquire()
    store = RegistryStore(lock.home)
    store.register_env("own", sys.executable)
    obj = store.register_object(
        "own_r09",
        "own_r09",
        "own",
        yaml_text="""- !DFunction
  name: own_r09
  inputs:
  - name: text
    type: str
  outputs:
  - name: default
    type: str
  body: return text
""",
    )
    runtime = create_app(
        store, host_authority=host, auto_build_envs=False, daemon_identity=ident, daemon_home_lock=lock
    ).runtime
    try:
        host.select_execution_profile(
            dict(
                schema_version=1,
                operation_id=new_id(),
                expected_revision=0,
                mode="native_admission_monitoring",
                decision_ref="Synthetic managed SDK lifecycle test",
            )
        )
        host.mutate(
            "lifecycle", {"schema_version": 1, "operation_id": "start", "expected_revision": 1, "action": "start"}
        )
        runs = []
        for n in range(2):
            run = runtime.start_run(
                obj["name"], kwargs={"text": f"actual-{n}"}, timeout_seconds=2, report_local_run=False
            )
            until = time.monotonic() + 8
            while time.monotonic() < until:
                current = store.get_run(run["id"])
                host.reconcile()
                if current["status"] in {"succeeded", "failed"}:
                    break
                time.sleep(0.02)
            assert current["status"] == "succeeded", current
            runs.append(current["id"])
            # Terminal Run alone is not a physical proof: await normal release.
            while time.monotonic() < until:
                host.reconcile()
                if host.resources()["usage"]["reserved_memory_bytes"] == 0:
                    break
                time.sleep(0.02)
            assert host.resources()["usage"]["unknown_observation_allocations"] == 0
            assert host.resources()["usage"]["reserved_memory_bytes"] == 0
        assert len(set(runs)) == 2 and len(store.list_runs()) == 2
    finally:
        runtime.shutdown()
        host.close()
        store.close()
        lock.release()
