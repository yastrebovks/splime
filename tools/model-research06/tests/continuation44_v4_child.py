"""Exact old producer, isolated process. Only the inherited own loopback TLS capability."""

from pathlib import Path
import json
import os
import socket
import sys

config = json.loads(Path(sys.argv[1]).read_bytes())
if config["mode"] == "source":
    sys.path[:0] = [os.environ["R44_OLD_PRODUCT"], os.environ["R44_OLD_RESEARCH"]]
sys.path.insert(0, os.environ["R44_OLD_TESTS"])
from capacity42 import install

install()  # Must precede every Host constructor; actual inventory is forbidden.
from spl.daemon.host_resources import HostAuthority
from splime_research06.core import encoded
from splime_research06.fixture_tls import TLSFixtureOrigin
from splime_research06.upstream import ResearchRunner
from splime_research06.upstream_connector import FixtureConnector
from splime_research06.upstream_contract import authorization

base = Path(config["base"])
(base / "home").mkdir()
listener = socket.socket(fileno=config["fd"])
origin = TLSFixtureOrigin(
    listener,
    config["nonce"],
    set(config["paths"]),
    hostname="research.test",
    ca_pem=config["ca"],
    leaf_sha256=config["leaf"],
    resolution=(("research.test", "127.0.0.1"),),
)
plan = json.loads(Path(config["plan_file"]).read_bytes())
host = HostAuthority(base / "host", base / "home")
r = ResearchRunner(Path(plan["store"]), host, plan, connector=FixtureConnector(origin))
for res in plan["resources"]:
    g = r.authorize(
        res["id"], authorization(plan, res, "headers", res["url"], approval="EXPLICIT SYNTHETIC INITIAL HEAD")
    )
    result = r.perform("headers", res["id"], g)
    assert result["logical"] == "completed" and result["physical"][-1]["state"] == "ended", result
assert r.readback()["combined_application_debit"] == len(plan["resources"]) * 20480
r.close()
host.close()
listener.close()
print(
    encoded(
        dict(
            status="OLD_V4_FIXTURE_CREATED_BY_EXACT_CODE",
            HEAD=len(plan["resources"]),
            work=15 * len(plan["resources"]),
            research_origin=__import__("splime_research06.upstream").__file__,
            network="OWN_LOOPBACK_ONLY",
        )
    ).decode()
)
