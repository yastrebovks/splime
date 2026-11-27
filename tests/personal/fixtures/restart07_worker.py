# ruff: noqa: E402
"""Own crash controller; leaves only its witnessed synthetic server for recovery."""

from pathlib import Path
import json
import os
import sys

sys.path.insert(0, str(Path(__file__).parents[3]))  # tests only, never product src
from tests.personal.fixtures.capacity40 import install

install()
from spl.personal import PersonalStore
from tests.personal.test_inference07 import runtime, load

value = json.loads(Path(sys.argv[1]).read_text())
os.environ["SPL_PERSONAL_HOST_ROOT"] = value["host_root"]
store = PersonalStore(Path(value["home"]), *value["ids"], reserve_bytes=0)
gen = runtime.__wrapped__(store, Path(value["fixture"]), None)
s, e, d = next(gen)
op, receipt = load((s, e, d))
Path(value["result"]).write_text(
    json.dumps(
        {
            "operation_id": op,
            "receipt": receipt,
            "witness": s.witness,
            "lease": s._get(op)["lease"],
            "origin": __import__("spl.personal.inference", fromlist=[""]).__file__,
        }
    )
)
os._exit(73)
