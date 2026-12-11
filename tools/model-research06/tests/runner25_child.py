"""Own controller: actually retain a reader until actual process exit, never reset SQL."""

import json
import os
from pathlib import Path
import socket
import ssl
import sys
from unittest.mock import patch

from spl.daemon.host_resources import HostAuthority
from spl.daemon import host_file_io as io
from splime_research06.core import Refusal, encoded
from splime_research06.fixture_tls import TLSFixtureOrigin
from splime_research06.runner import Runner
from test_runner24 import synthetic_sample

c = json.loads(Path(sys.argv[1]).read_text())
mode = sys.argv[2]
listener = socket.socket(fileno=c["fd"])
origin = TLSFixtureOrigin(
    listener,
    c["nonce"],
    set(c["paths"]),
    hostname="research.test",
    ca_pem=ssl.DER_cert_to_PEM_cert(bytes.fromhex(c["ca"])),
    leaf_sha256=c["leaf"],
    resolution=(("research.test", "127.0.0.1"),),
)
h = HostAuthority(Path(c["host"]), Path(c["home"]), sample=synthetic_sample)
r = Runner(Path(c["root"]), h, origin, c["plan"])
seed = None
if mode == "cached-close":
    work = r._work

    def stop():
        row = r.db.execute("SELECT state FROM resources").fetchone()
        if row is not None and row[0] == "complete":
            raise RuntimeError("own interruption after durable input, before job intent")
        work()

    r._work = stop
    seed = r.start()
    r._work = work
    assert seed["logical"] == "failed" and seed["physical"][-1]["state"] == "ended"
    target = r.state["resources"]["r-0"]["input"]
    assert target and r.state["resources"]["r-0"]["job"] is None
else:
    target = {}

    def published(name):
        if name == "after-publication":
            target.update(dict(zip(("dev", "ino"), r.state["resources"]["r-0"]["job_inode"])))

    r.event = published

original = os.close
leaked = []


def close(fd):
    s = os.fstat(fd)
    if (s.st_dev, s.st_ino) == (target.get("dev"), target.get("ino")):
        leaked.append(fd)
        raise OSError(5, "own actual descriptor intentionally left open")
    original(fd)


with patch("os.close", side_effect=close):
    receipt = r.resume() if seed else r.start()
assert len(leaked) == 1
s = os.fstat(leaked[0])
sample = None
if seed:
    os.lseek(leaked[0], 0, os.SEEK_SET)
    sample = os.read(leaked[0], 8).hex()
    assert sample.startswith("1f8b")
assert receipt["physical"][-1]["state"] == "physical-end-unknown"
assert receipt["logical"] == "blocked-unknown"
physical_count = len(receipt["physical"])
try:
    r.resume()
    raise AssertionError("successor admitted with live reader")
except Refusal as e:
    assert e.code == "RUNNER_PHYSICAL_END_UNKNOWN"
assert len(r.state["physical"]) == physical_count
if seed:
    assert r.session.physical_end_unknown
    for action in (
        r.session.close,
        lambda: r.session.fetch("/archive", 1, 1, "0" * 64, '"own"', prefix=False),
    ):
        try:
            action()
            raise AssertionError("standalone Session forgot unknown reader")
        except Refusal as e:
            assert e.code == "INPUT_PHYSICAL_END_UNKNOWN"
for action in (r.close,):
    try:
        action()
        raise AssertionError("unknown end released guard")
    except Refusal as e:
        assert e.code == "RUNNER_SETTLEMENT_PENDING"
g = io.IOGuard(r.root / "control")
assert not g.acquire()
g.close()
assert os.fstat(leaked[0]).st_ino == s.st_ino
with h.transaction() as db:
    rows = [dict(x) for x in db.execute("SELECT key,state,reason FROM file_io")]
assert rows[-1]["state"] != "ended"
Path(c["record"]).write_bytes(
    encoded(
        dict(
            status="PASS",
            seed=seed,
            receipt=r.readback(),
            host_rows=rows,
            reader=dict(fd=leaked[0], dev=s.st_dev, ino=s.st_ino, sample_hex=sample),
            actual_open_before_exit=True,
            guard_held=True,
            successor_refused=True,
        )
    )
)
print("OWN_LIVE_READER_HELD", flush=True)
sys.stdin.buffer.read(1)
os._exit(73)  # Positive own controller end closes the real descriptor; no guessed release.
