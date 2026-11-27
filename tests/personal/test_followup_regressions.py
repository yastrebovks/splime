"""Boundary probes added before repairs; oracle is the accepted contract."""

import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from spl.personal import PersonalError, PersonalStore, new_id, validate
from .conftest import CORE_ID, accepted_task, snapshot
from .test_files import upload


def test_finite_binary64_roundtrip_number_argument():
    value = {"amount": {"type": "number", "value": float(2**68)}}
    result = validate("typed_arguments", value)
    assert result["amount"]["value"] == float(2**68)
    from spl.personal.database import encode, decode

    assert decode(encode(result)) == value


def test_diagnostic_log_redacts_synthetic_secret(store):
    task, action, _ = accepted_task(store)
    canary = "SYNTHETIC_CANARY_NOT_A_SECRET"
    store.append_log(task, action, ("authorization: Bearer " + canary).encode())
    with store.transaction() as conn:
        raw = conn.execute("SELECT body FROM action_logs").fetchone()[0]
    assert canary.encode() not in raw


def test_output_publication_recovery_keeps_owner_pin(store):
    task, _, _ = accepted_task(store)

    def crash(point):
        if point == "after_file_publication":
            raise RuntimeError("injected")

    store.fault = crash
    with pytest.raises(RuntimeError):
        upload(store, scope="task_output", task_id=task)
    store.fault = lambda _: None
    store.recover_files()
    with store.transaction() as conn:
        artifact_id = conn.execute("SELECT id FROM artifacts").fetchone()[0]
    assert {"kind": "task_output", "root_id": task} in store.gc_preview(artifact_id)["blockers"]


def test_correlation_digest_cannot_be_overwritten_by_orphan_close(store):
    key = new_id()
    store.record_intent(store.owner_id, "admit", key, "a" * 64, draft_id=new_id(), draft_revision=1)
    with pytest.raises(PersonalError):
        store.close_operation(store.owner_id, "admit", key, "b" * 64)


def test_recovery_preserves_corrupt_referenced_evidence(store):
    ref = upload(store)
    draft, _ = snapshot(store, [ref])
    store.save_draft(draft, expected_revision=0)
    blob = store.home / "blobs" / ref["id"]
    blob.write_bytes(b"corrupt evidence, preserve while referenced")
    store.recover_files()
    assert blob.is_file()
    assert store.gc_preview(ref["id"])["blockers"]


def test_gc_and_new_draft_ref_serialized(store):
    ref = upload(store)
    draft, _ = snapshot(store, [ref])
    other = PersonalStore(
        store.home,
        store.installation_id,
        store.project_id,
        store.owner_id,
        core_version_exists=lambda v: v == CORE_ID,
        reserve_bytes=0,
    )
    checked, release = Event(), Event()

    def hook(point):
        if point == "gc_checked":
            checked.set()
            assert release.wait(5)

    store.fault = hook

    def save():
        try:
            return other.save_draft(draft, expected_revision=0)
        except PersonalError as exc:
            return exc.code

    with ThreadPoolExecutor(2) as pool:
        purger = pool.submit(store.expire_artifact, ref["id"])
        assert checked.wait(5)
        saver = pool.submit(save)
        release.set()
        assert purger.result()["state"] == "expired"
        assert not isinstance(saver.result(), dict)
    other.close()


def test_process_death_after_publication_recovery(tmp_path, ids):
    home = tmp_path / "process-files"
    code = """import io,os,sys,hashlib
from pathlib import Path
from spl.personal import PersonalStore
def fault(p):
 if p=='after_file_publication': os._exit(78)
with PersonalStore(Path(sys.argv[1]),*sys.argv[2:],reserve_bytes=0,fault=fault) as s:
 s.upload(io.BytesIO(b'synthetic'),sha256=hashlib.sha256(b'synthetic').hexdigest(),size=9,media_type='text/plain')
"""
    result = subprocess.run([sys.executable, "-c", code, str(home), *ids], capture_output=True)
    assert result.returncode == 78
    with PersonalStore(home, *ids, reserve_bytes=0) as store:
        assert store.recover_files()["adopted"] == 1
        with store.transaction() as conn:
            artifact_id = conn.execute("SELECT id FROM artifacts").fetchone()[0]
        assert store.read_artifact(artifact_id) == b"synthetic"
