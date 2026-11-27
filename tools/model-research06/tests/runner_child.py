"""Own disposable controller crash harness. Parent owns fixture server throughout."""

import json
import os
import socket
import ssl
import sys
from pathlib import Path
from spl.daemon.host_resources import HostAuthority
from splime_research06.fixture_tls import TLSFixtureOrigin
from splime_research06.runner import Runner
from splime_research06.core import Refusal, encoded
from test_runner24 import synthetic_sample

c = json.loads(Path(sys.argv[1]).read_text())
boundary = sys.argv[2]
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


def event(n):
    if boundary in ("unknown-close", "cancel-close-unknown") and n == "after-send":
        r.session.physical_end_unknown = True  # Explicit injected close uncertainty.
        if boundary == "cancel-close-unknown":
            r.cancel()
            raise Refusal("CANCELLED")
        raise Refusal("INJECTED_CLOSE_UNKNOWN", blocked=True)
    if boundary == "pause:after-begin" and n == "after-begin":
        print("OWN_CONTROLLER_LIVE", flush=True)
        sys.stdin.buffer.read(1)
    elif n == boundary:
        os._exit(71)


r = Runner(Path(c["root"]), h, origin, c["plan"], event=event)
receipt = r.start()
if boundary == "replay-close-unknown":
    assert receipt["logical"] == "completed"
    target = r.state["resources"]["r-0"]["input"]
    original_close = os.close
    leaked = []

    def uncertain_close(fd):
        try:
            value = os.fstat(fd)
        except OSError:
            return original_close(fd)
        if (value.st_dev, value.st_ino) == (target["dev"], target["ino"]):
            leaked.append(fd)
            raise OSError(5, "own injected actual reader FD left open")
        return original_close(fd)

    os.close = uncertain_close
    try:
        receipt = r.replay()
    finally:
        os.close = original_close
    assert leaked and all(os.fstat(fd).st_ino == target["ino"] for fd in leaked)
if boundary in ("unknown-close", "replay-close-unknown", "cancel-close-unknown"):
    Path(c["root"]).with_suffix(".unknown.json").write_bytes(encoded(receipt))
    try:
        r.close()
        raise AssertionError("unknown close released ownership")
    except Refusal as e:
        assert e.code == "RUNNER_SETTLEMENT_PENDING"
    print("OWN_END_UNKNOWN", flush=True)
    sys.stdin.buffer.read(1)
    os._exit(71)  # Actual owned controller end, no invented row reset.
r.close()
h.close()
listener.close()
raise SystemExit(0 if boundary.startswith("pause:") else 72)
