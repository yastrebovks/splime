from pathlib import Path
import sys
import json
import sqlite3
import hashlib

FIXTURES = Path(__file__).resolve().parent
if len(sys.argv) != 2:
    raise SystemExit("Usage: python " + Path(__file__).name + " OUTPUT_DIRECTORY (outside the source tree)")
BASE = Path(sys.argv[1]).resolve()
BASE.mkdir(mode=0o700, parents=True, exist_ok=True)
sys.path.insert(0, str(FIXTURES / "historical-schema10.zip"))
from spl.personal import PersonalStore, new_id
from spl.personal.migrations import SCHEMA_VERSION

assert SCHEMA_VERSION == 10
assert ".zip/" in __import__("spl.personal.database", fromlist=["database"]).__file__
old = json.loads((FIXTURES / "legacy_schedule_expected.json").read_text())
with sqlite3.connect(":memory:") as c:
    c.executescript((FIXTURES / "legacy_schedule.sql").read_text())
    schedule = json.loads(c.execute("SELECT body FROM schedule_versions").fetchone()[0])
    authorization = json.loads(c.execute("SELECT body FROM authorizations").fetchone()[0])
    draft = json.loads(c.execute("SELECT body FROM draft_versions").fetchone()[0])
# Reproduce the historical authorization at its recorded issuance time. The
# immutable archive still checks issued_at <= now < expires_at; wall-clock
# aging must not change whether this historical producer can be replayed.
from spl.personal import metadata as archived_metadata, store as archived_store, domain as archived_domain
from spl.personal.validation import timestamp

assert timestamp(authorization["issued_at"]) < timestamp(authorization["expires_at"])
archived_metadata.utc_now = archived_store.utc_now = archived_domain.utc_now = lambda: authorization["issued_at"]
home = BASE / "producer-schedule10-home"
home.mkdir(mode=0o700)
with PersonalStore(home, *old["ids"], core_version_exists=lambda _: True, reserve_bytes=0) as store:
    store.save_schedule(schedule, expected_revision=0, authorization=authorization)
    occurrence = store.prepare_occurrence(schedule["id"], "2026-11-02T08:00:00Z", expected_revision=1)
    store.save_draft(draft, expected_revision=0)
    accepted = old["task"]["accepted_snapshot"]
    caller = schedule["id"]
    operation = "manual_run"
    key = new_id()
    from spl.personal.validation import digest

    hashed = digest(accepted)
    store.record_intent(caller, operation, key, hashed, draft_id=draft["id"], draft_revision=1)
    store.register_operation(caller, operation, key, accepted, schedule_id=caller, schedule_revision=1)
    receipt = store.admit(caller, operation, key, hashed)
    task = store.task(receipt["task_id"])
    expected = dict(ids=old["ids"], schedule=store.schedule(schedule["id"]), occurrence=occurrence, task=task)
with sqlite3.connect(home / "personal.sqlite3") as c:
    assert c.execute("PRAGMA user_version").fetchone()[0] == 10
    raw = ("\n".join(c.iterdump()) + "\nPRAGMA user_version=10;\n").encode()
(BASE / "historical-schedule10.sql").write_bytes(raw)
(BASE / "historical-schedule10-expected.json").write_text(json.dumps(expected, ensure_ascii=False, indent=2) + "\n")
(BASE / "historical-schedule10-provenance.json").write_text(
    json.dumps(
        dict(
            schema_version=10,
            producer_sdk="0.6.0.dev20",
            producer_source_provenance=json.loads((FIXTURES / "historical-schema10-provenance.json").read_text()),
            producer_file="historical-schedule10-producer.py",
            producer_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            fixture_sha256=hashlib.sha256(raw).hexdigest(),
            payload_execution=False,
            network=False,
        ),
        indent=2,
    )
    + "\n"
)
print("genuine historical schedule10 fixture", len(raw))
