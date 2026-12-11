from pathlib import Path
import sys
import sqlite3
import json
import hashlib

FIXTURES = Path(__file__).resolve().parent
if len(sys.argv) != 2:
    raise SystemExit("Usage: python " + Path(__file__).name + " OUTPUT_DIRECTORY (outside the source tree)")
BASE = Path(sys.argv[1]).resolve()
BASE.mkdir(mode=0o700, parents=True, exist_ok=True)
sys.path.insert(0, str(FIXTURES / "historical-schema10.zip"))
from spl.daemon.host_resources import HostAuthority, tool_demand
import spl.daemon.host_resources as old

# A deterministic old clock produces an already-expired queue receipt without
# sleeps, payloads, network, or editing a modern admission row.
old.time.time = lambda: 1000.0
home = BASE / "producer-host10-home"
home.mkdir(mode=0o700, exist_ok=True)
root = BASE / "producer-host10-root"
host = HostAuthority(root, home)
row = host.request("regression", "expired", tool_demand(), wait_seconds=1)
assert row["state"] == "queued"
assert "admission11" not in row
host.close()
with sqlite3.connect(root / "host.sqlite3") as c:
    assert c.execute("PRAGMA user_version").fetchone()[0] == 10
    raw = ("\n".join(c.iterdump()) + "\nPRAGMA user_version=10;\n").encode()
(BASE / "historical-host10.sql").write_bytes(raw)
(BASE / "historical-host10-provenance.json").write_text(
    json.dumps(
        dict(
            schema_version=10,
            producer_sdk="0.6.0.dev20",
            producer_source_provenance=json.loads((FIXTURES / "historical-schema10-provenance.json").read_text()),
            producer_file="historical-host10-producer.py",
            producer_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            fixture_sha256=hashlib.sha256(raw).hexdigest(),
            payload_execution=False,
            network=False,
            clock=1000.0,
        ),
        indent=2,
    )
    + "\n"
)
print("historical Host10 queued no-start fixture", len(raw))
