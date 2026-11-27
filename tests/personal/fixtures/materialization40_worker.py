# ruff: noqa: E402
"""Faulted own FD lifetime ends only with actual controller exit73, not test-close."""

from pathlib import Path
import json
import os
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[3]))
from tests.personal.fixtures.capacity40 import install

install()
from tests.personal.test_inference07 import (
    runtime,
    settled,
    test_production_spawn_branch_with_owned_controlled_executable_never_real_evidence,
)
from spl.personal import PersonalStore, new_id
from spl.personal.inference import InferenceService
from spl.personal.validation import canonical
from spl.daemon import host_file_io

config = json.loads(Path(sys.argv[1]).read_text())
root = Path(config["root"])
fault = config["fault"]
os.environ["SPL_PERSONAL_HOST_ROOT"] = str(root / "host")
store = PersonalStore(root / "home", *config["ids"], reserve_bytes=0)
gen = runtime.__wrapped__(store, root / "fixture", None)
s, e, d = next(gen)
test_production_spawn_branch_with_owned_controlled_executable_never_real_evidence((s, e, d))
e = s.models.catalog.current()["entries"][0]
(root / "catalog.json").write_bytes(canonical(s.models.catalog.current()))
native = InferenceService(s.models)
if fault == "cleanup_after_exit":
    op = new_id()
    native.load(op, e["id"], 1, e["technical"]["settings"])
    ready = settled(native, op)
    assert ready["state"] == "ready"
    unlink = Path.unlink

    def denied(path, *args, **kw):
        if path == native.materialization.directory(op) / "llama-server":
            raise OSError(13, "controlled retained staging")
        return unlink(path, *args, **kw)

    with patch.object(Path, "unlink", denied):
        assert native.unload(new_id(), ready["generation"])["state"] == "unknown"
    with store.transaction() as c:
        refs = c.execute("SELECT count(*) FROM model_byte_refs WHERE kind='runtime' AND reference=?", (op,)).fetchone()[
            0
        ]
    proof = {
        "op": op,
        "receipt": native.operation(op),
        "fds_alive": False,
        "io": host_file_io.lookup(s.host, s.models.guard, native.materialization.key(op)),
        "refs": refs,
        "slot": native.view()["slot"],
        "lease": s.host.lookup(native._get(op)["lease"]),
        "child_started": True,
        "child_live": False,
        "origin": __import__("spl.personal.inference", fromlist=[""]).__file__,
    }
    (root / "proof.json").write_text(json.dumps(proof, indent=2))
    os._exit(73)
actual_start = native._start_server
actual_open = s.models.files.open
actual_close = os.close
actual_path = Path.open
actual_read = os.read
active = [False]
readers = []
writers = []
close_calls = []


def start(*a, **kw):
    active[0] = True
    try:
        return actual_start(*a, **kw)
    finally:
        active[0] = False


def reader(*a, **kw):
    fd = actual_open(*a, **kw)
    if active[0] and a[0] == "bytes" and a[1] == e["technical"]["runtime"]["binary_sha256"]:
        readers.append(fd)
    return fd


def close(fd):
    if readers and fd == readers[0] and fault in {"reader_close", "primary_both_close"}:
        close_calls.append("reader")
        raise OSError(5, "ambiguous reader close before syscall")
    return actual_close(fd)


class Writer:
    def __init__(self, real):
        self.real = real

    def __getattr__(self, k):
        return getattr(self.real, k)

    def close(self):
        if fault in {"writer_close", "primary_both_close"}:
            close_calls.append("writer")
            raise OSError(5, "ambiguous writer close before syscall")
        return self.real.close()


def writer(path, *a, **kw):
    value = actual_path(path, *a, **kw)
    if active[0] and path.name == "llama-server" and a and a[0] == "xb":
        writers.append(value)
        return Writer(value)
    return value


def read(fd, n):
    if readers and fd == readers[0] and fault == "primary_both_close":
        raise OSError(5, "primary read EIO")
    return actual_read(fd, n)


with (
    patch.object(native, "_start_server", start),
    patch.object(s.models.files, "open", reader),
    patch.object(os, "close", close),
    patch.object(Path, "open", writer),
    patch.object(os, "read", read),
):
    op = new_id()
    native.load(op, e["id"], 1, e["technical"]["settings"])
    receipt = settled(native, op)
    assert receipt["state"] == "unknown", receipt
    assert native.cancel(op)["state"] == "unknown"
    assert native.reconcile()["slot"]["operation_id"] == op
    fds = ([readers[0]] if fault in {"reader_close", "primary_both_close"} else []) + (
        [writers[0].fileno()] if fault in {"writer_close", "primary_both_close"} else []
    )
    sizes = [os.fstat(fd).st_size for fd in fds]
    with store.transaction() as c:
        refs = c.execute("select count(*) from model_byte_refs where kind='runtime' and reference=?", (op,)).fetchone()[
            0
        ]
    proof = {
        "op": op,
        "receipt": native.operation(op),
        "fds_alive": len(sizes) == len(fds) > 0,
        "fds": fds,
        "sizes": sizes,
        "io": host_file_io.lookup(s.host, s.models.guard, native.materialization.key(op)),
        "refs": refs,
        "slot": native.view()["slot"],
        "lease": s.host.lookup(native._get(op)["lease"]),
        "child_started": native.child is not None,
        "child_live": native.child is not None,
        "close_attempts": close_calls,
        "origin": __import__("spl.personal.inference", fromlist=[""]).__file__,
    }
    (root / "proof.json").write_text(json.dumps(proof, indent=2))
os._exit(73)
