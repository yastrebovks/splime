"""Data-only fixture producer using hash-verified historical dev38 source."""

from pathlib import Path
import hashlib
import importlib.util
import json
import os
import sqlite3
import sys

FIXTURES = Path(__file__).resolve().parent
if len(sys.argv) != 2:
    raise SystemExit("Usage: python " + Path(__file__).name + " OUTPUT_DIRECTORY (outside the source tree)")
BASE = Path(sys.argv[1]).resolve()
BASE.mkdir(mode=0o700, parents=True, exist_ok=True)
SRC = FIXTURES / "historical-schema12.zip"
sys.path.insert(0, str(SRC))
provenance = json.loads((FIXTURES / "historical-schema12-provenance.json").read_text())["producer_source_provenance"]
import zipfile

with zipfile.ZipFile(SRC) as archive:
    for relative, expected in provenance["payload"].items():
        if relative not in provenance["excluded_frontend"]:
            assert hashlib.sha256(archive.read(relative)).hexdigest() == expected, relative
CAPACITY = FIXTURES / "capacity40.py"
spec = importlib.util.spec_from_file_location("capacity40_fixture", CAPACITY)
capacity = importlib.util.module_from_spec(spec)
spec.loader.exec_module(capacity)
capacity.install()
os.environ["SPL_PERSONAL_HOST_ROOT"] = str(BASE / "producer-schema12-host")
os.environ["SPL_DAEMON_SECRET_BACKEND"] = "file"
from spl.personal import PersonalStore, digest, new_id
from spl.personal.local_service import LocalService
from spl.personal.migrations import SCHEMA_VERSION

assert SCHEMA_VERSION == 12
home = BASE / "producer-schema12-home"
ids = tuple(new_id() for _ in range(3))
service = LocalService(home, ids, reserve_bytes=0, task_executor=False)
try:
    service.registry.store.register_env("synthetic", sys.executable)
    service.registry.store.register_object(
        "constant",
        "constant",
        "synthetic",
        yaml_text="- !DFunction\n  name: constant\n  inputs: []\n  outputs:\n  - name: default\n    type: int\n  body: return 17\n",
    )
    core = service.solutions.options()["core_refs"][0]
    empty = dict(type="object", properties={}, required=[], additionalProperties=False)
    manifest = dict(
        title="Historical dev38 fixture",
        applicability="Synthetic metadata only; no execution.",
        core_refs=[
            dict(
                version_id=core["version_id"],
                content_hash=core["content_hash"],
                environment_digest=digest(core["environment"]),
            )
        ],
        input_schema=empty,
        output_schema=empty,
        dependencies=[],
        resource_policy=dict(max_tokens=512, max_active_ms=30000, max_actions=2),
        effect_policy="none",
        model_constraints=[],
        prompt_constraints=[],
        validator_refs=[],
        artifact_refs=[],
        evidence_refs=[],
    )
    request = dict(operation_id=new_id(), id=new_id(), expected_revision=0, manifest=manifest)
    first = service.solutions.save(request)
    second = service.solutions.save(
        {
            **request,
            "operation_id": new_id(),
            "expected_revision": 1,
            "manifest": {**manifest, "title": "Historical dev38 revision 2"},
        }
    )
    payload = dict(kind="freeform", text="Historical dev38 synthetic request", input_refs=[])
    context = dict(
        revision=1,
        route="deterministic_core",
        object_version_ids=[core["version_id"]],
        solution_ref=None,
        model_pin=None,
        tool_digests=[],
        validator_digests=[],
    )
    draft_id = new_id()
    accepted = dict(
        draft_id=draft_id,
        draft_revision=1,
        payload=payload,
        context=context,
        budget_limits=dict(max_actions=12, max_tokens=8192, max_active_ms=600000, wall_seconds=86400),
        scope=dict(input_refs=[], tool_digests=[], effects="read_selected_write_task", output_policy="new_task_owned"),
        authorization_template_ref=None,
    )
    accepted["summary_digest"] = digest(accepted)
    draft = dict(
        id=draft_id,
        installation_id=ids[0],
        project_id=ids[1],
        owner_id=ids[2],
        revision=1,
        payload=payload,
        lineage=None,
        launch_summary_digest=accepted["summary_digest"],
    )
    service.store.save_draft(draft, expected_revision=0)
    key, hashed = new_id(), digest(accepted)
    service.store.record_intent(ids[2], "admit", key, hashed, draft_id=draft_id, draft_revision=1)
    service.store.register_operation(ids[2], "admit", key, accepted)
    outcome = service.store.admit(ids[2], "admit", key, hashed)
    assert not service.inference.operations()
    assert not service.registry.store.list_runs()
    expected = dict(
        ids=ids,
        request=request,
        first=first,
        second=second,
        task=service.store.task(outcome["task_id"]),
        acceptance=accepted,
    )
finally:
    service.close()
with sqlite3.connect(home / "personal.sqlite3") as connection:
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    assert version == 12
    assert connection.execute("SELECT count(*) FROM tasks").fetchone()[0] == 1
    assert connection.execute("SELECT count(*) FROM solution12_manifests").fetchone()[0] == 2
    dump = "\n".join(connection.iterdump()) + "\nPRAGMA user_version=12;\n"
(BASE / "historical-schema12.sql").write_text(dump)
(BASE / "historical-schema12-expected.json").write_text(json.dumps(expected, ensure_ascii=False, indent=2) + "\n")
producer = Path(__file__)
meta = dict(
    schema_version=12,
    producer_sdk="0.6.0.dev38",
    producer_file=str(producer),
    producer_sha256=hashlib.sha256(producer.read_bytes()).hexdigest(),
    producer_source_provenance=provenance,
    original_helper="/Users/kirill/Projects/SPL_v2/artifacts/personal-local/12/20261113-criteria64/prior12.py",
    resource_fixture=str(CAPACITY),
    resource_fixture_sha256=hashlib.sha256(CAPACITY.read_bytes()).hexdigest(),
    fixture_sha256=hashlib.sha256(dump.encode()).hexdigest(),
    payload_execution=False,
    network=False,
)
(BASE / "historical-schema12-provenance.json").write_text(json.dumps(meta, indent=2) + "\n")
print(
    json.dumps(
        dict(
            schema_version=version,
            tasks=1,
            solution_revisions=2,
            historical_python_files=210,
            fixture_sha256=meta["fixture_sha256"],
        )
    )
)
