"""Owned process live-FD proof. Parent waitpid exit is the recovery evidence."""

from pathlib import Path
import json
import os
import sys
from unittest.mock import patch
import socket

mode, filename = sys.argv[1:]
cfg = json.loads(Path(filename).read_bytes())
if mode == "source":
    sys.path.insert(0, cfg["source"])
sys.path.insert(0, str(Path(__file__).parent))
from test_repair36 import synthetic  # noqa: E402 — explicit isolated source bootstrap
from spl.daemon.host_resources import HostAuthority  # noqa: E402 — explicit isolated source bootstrap
from splime_research06.fixture_tls import TLSFixtureOrigin  # noqa: E402 — explicit isolated source bootstrap
from splime_research06.upstream_connector import FixtureConnector  # noqa: E402 — explicit isolated source bootstrap
from splime_research06.upstream import ResearchRunner  # noqa: E402 — explicit isolated source bootstrap
from splime_research06.core import Refusal, encoded  # noqa: E402 — explicit isolated source bootstrap

sock = socket.socket(fileno=cfg["fd"])
origin = TLSFixtureOrigin(
    sock,
    cfg["nonce"],
    set(cfg["paths"]),
    hostname="research.test",
    ca_pem=cfg["ca"],
    leaf_sha256=cfg["leaf"],
    resolution=(("research.test", "127.0.0.1"),),
)
host = HostAuthority(Path(cfg["host"]), Path(cfg["home"]), sample=synthetic)
r = ResearchRunner(Path(cfg["root"]), host, cfg["plan"], reopen=True, connector=FixtureConnector(origin))
first = r.readback()["results"]["payload-0"]
st = Path(cfg["report"]).stat()
original = os.close
leaked = []
attempted = []

fault = cfg.get("fault", "constructor")
closing_workspace = False
input_closes = 0
from splime_research06.workspace import Workspace  # noqa: E402 — explicit isolated source bootstrap

workspace_close = Workspace.close


def close_workspace(work):
    global closing_workspace
    closing_workspace = True
    try:
        return workspace_close(work)
    finally:
        closing_workspace = False


def close(fd):
    global input_closes
    s = os.fstat(fd)
    target = (s.st_dev, s.st_ino) == (st.st_dev, st.st_ino)
    if fault == "parser":
        key = "input-" + __import__("hashlib").sha256(b"payload-1").hexdigest()
        path = r.session.root / key
        target = path.exists() and s.st_ino == path.stat().st_ino
        if target:
            input_closes += 1
            target = input_closes == 2  # after initial streaming input pin
    elif fault == "publication":
        job = r.state["resources"]["payload-1"]["job"]
        path = r.root / "output" / job / "manifest.tmp" if job else None
        target = path is not None and path.exists() and s.st_ino == path.stat().st_ino
    elif fault == "cleanup":
        target = closing_workspace
    if target and not leaked:
        leaked.append(fd)
        raise OSError(5, "primary " + fault + " close")
    if leaked:
        attempted.append(fd)
        if fault == "constructor" and len(leaked) == 1:
            leaked.append(fd)
            raise OSError(5, "secondary constructor cleanup close")
    return original(fd)


with patch("os.close", close), patch.object(Workspace, "close", close_workspace):
    value = r.perform("replay") if fault == "replay" else r.perform("body", "payload-1", cfg["grant"])
assert all(os.fstat(fd) for fd in leaked)
assert r.parse_end_unknown
assert value["physical"][-1]["state"] == "physical-end-unknown", value
assert value["results"]["payload-0"] == first
refused = {}
for name, f in (("perform", lambda: r.perform("replay")), ("resume", r.resume), ("close", r.close)):
    try:
        f()
    except Refusal as error:
        refused[name] = error.code
    else:
        raise AssertionError(name + " released live ownership")
with host.transaction() as db:
    rows = [dict(x) for x in db.execute("SELECT * FROM file_io")]
assert rows[-1]["state"] != "ended", rows
proof = dict(
    fault=fault,
    live_fd=True,
    live_fds=leaked,
    cleanup_attempts=attempted,
    cleanup_failures=value["primary_failure"].get("cleanup_failures"),
    guard_held=bool(refused) and bool(r.fds),
    refused=refused,
    physical=value["physical"],
    host_rows=rows,
    first=first,
    debit=value["combined_application_debit"],
    after=value,
    inventory=0,
    external=0,
    recovery="requires parent wait for exact owner process exit",
)
proof["origins"] = {
    name: str(Path(module.__file__).resolve())
    for name, module in sys.modules.copy().items()
    if name.startswith(("splime_research06", "spl.")) and getattr(module, "__file__", None)
}
if mode == "source":
    assert all(
        Path(path).is_relative_to(cfg["source"])
        for name, path in proof["origins"].items()
        if name.startswith("splime_research06")
    )
else:
    assert all("/site-packages/" in path for path in proof["origins"].values())
Path(cfg["proof"]).write_bytes(encoded(proof))
os._exit(73)
