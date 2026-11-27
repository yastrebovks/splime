from __future__ import annotations

import hashlib
import io
import os

import pytest

from spl.personal import ErrorCode, PersonalError, PersonalStore, new_id
from .conftest import accepted_task, snapshot


def upload(store, raw=b"synthetic file\n", **kwargs):
    return store.upload(
        io.BytesIO(raw),
        sha256=hashlib.sha256(raw).hexdigest(),
        size=len(raw),
        media_type=kwargs.pop("media_type", "text/plain"),
        **kwargs,
    )


@pytest.mark.parametrize(
    "point,adopted",
    [
        ("upload_intent_committed", False),
        ("upload_chunk", False),
        ("before_file_publication", False),
        ("after_file_publication", True),
        ("before_file_reference_commit", True),
        ("after_file_reference_commit", True),
    ],
)
def test_crash_file_db_boundaries(store, point, adopted):
    def crash(p):
        if p == point:
            raise RuntimeError("injected process interruption")

    store.fault = crash
    with pytest.raises(RuntimeError):
        upload(store)
    store.fault = lambda _: None
    with store.transaction() as conn:
        artifact_id = conn.execute("SELECT id FROM artifacts").fetchone()[0]
    store.recover_files()
    if adopted:
        assert store.artifact(artifact_id)["state"] == "ready"
        assert store.read_artifact(artifact_id) == b"synthetic file\n"
    else:
        with pytest.raises(PersonalError):
            store.artifact(artifact_id)
    assert not list((store.home / "blobs").glob("*.part"))
    assert store.health()["integrity_check"] == "ok"


def test_missing_corrupt_links_and_opaque_paths(store, tmp_path):
    for mode in ["missing", "corrupt", "symlink", "hardlink"]:
        ref = upload(store)
        blob = store.home / "blobs" / ref["id"]
        original = tmp_path / (mode + "-original")
        original.write_bytes(b"foreign original")
        blob.unlink()
        if mode == "corrupt":
            blob.write_bytes(b"wrong")
        elif mode == "symlink":
            blob.symlink_to(original)
        elif mode == "hardlink":
            os.link(original, blob)
        with pytest.raises(PersonalError):
            store.artifact(ref["id"])
        store.recover_files()
        assert original.read_bytes() == b"foreign original"
    for value in ["../foreign", str(tmp_path), new_id() + "/../escape"]:
        with pytest.raises(PersonalError):
            store.read_artifact(value)


def test_directory_replacement_detected(store):
    ref = upload(store)
    blob_dir = store.home / "blobs"
    blob_dir.rename(store.home / "old-blobs")
    blob_dir.mkdir()
    with pytest.raises(PersonalError):
        store.read_artifact(ref["id"])


def test_original_detach_pins_gc_expiry_tombstone(store, tmp_path):
    source = tmp_path / "selected-source.txt"
    source.write_text("исходный synthetic файл", encoding="utf-8")
    before = source.read_bytes()
    ref = store.import_file(source, media_type="text/plain")
    draft, _ = snapshot(store, [ref])
    store.save_draft(draft, expected_revision=0)
    assert store.gc_preview(ref["id"])["blockers"][0]["kind"] == "draft"
    with pytest.raises(PersonalError):
        store.expire_artifact(ref["id"])
    draft["revision"] = 2
    draft["payload"]["input_refs"] = []
    draft["launch_summary_digest"] = None
    store.save_draft(draft, expected_revision=1)
    assert store.expire_artifact(ref["id"])["state"] == "expired"
    with pytest.raises(PersonalError) as exc:
        store.artifact(ref["id"])
    assert exc.value.code == ErrorCode.ARTIFACT_EXPIRED
    store.recover_files()
    with store.transaction() as conn:
        assert conn.execute("SELECT state FROM artifacts WHERE id=?", (ref["id"],)).fetchone()[0] == "expired"
    assert source.read_bytes() == before


def test_gc_task_root_and_output_ownership(store):
    ref = upload(store)
    task_id, _, _ = accepted_task(store, [ref])
    assert {r["kind"] for r in store.gc_preview(ref["id"])["blockers"]} >= {"draft", "task"}
    with pytest.raises(PersonalError):
        store.release_task_files(task_id)
    with pytest.raises(PersonalError):
        upload(store, scope="task_output", task_id=new_id())
    result = upload(store, scope="task_output", task_id=task_id)
    assert store.gc_preview(result["id"])["blockers"][0] == {"kind": "task_output", "root_id": task_id}


def test_size_hash_csv_json_format_reserve_and_io_failures(store):
    with pytest.raises(PersonalError):
        store.upload(io.BytesIO(b"1234"), sha256="0" * 64, size=3, media_type="text/plain")
    with pytest.raises(PersonalError):
        store.upload(io.BytesIO(b"123"), sha256="0" * 64, size=3, media_type="text/plain")
    with pytest.raises(PersonalError):
        store.upload(io.BytesIO(), sha256="0" * 64, size=10485761, media_type="text/plain")
    with pytest.raises(PersonalError):
        upload(store, b"zip", media_type="application/zip")
    with pytest.raises(PersonalError):
        upload(store, b'{"a":1,"a":2}', media_type="application/json")
    with pytest.raises(PersonalError):
        upload(store, b"a\n" * 100001, media_type="text/csv")
    good = upload(store, b"a\n" * 100000, media_type="text/csv")
    assert good["bytes"] == 200000
    store.reserve_bytes = 10**30
    with pytest.raises(PersonalError) as exc:
        upload(store)
    assert exc.value.code == ErrorCode.STORAGE_RESERVE
    store.reserve_bytes = 0

    def full(point):
        if point == "upload_chunk":
            raise OSError(28, "injected ENOSPC, not real host disk exhaustion")

    store.fault = full
    with pytest.raises(PersonalError) as exc:
        upload(store)
    assert exc.value.code == ErrorCode.STORAGE_IO
    store.fault = lambda _: None
    store.recover_files()


def test_other_installation_cannot_read(store, tmp_path):
    ref = upload(store)
    with PersonalStore(tmp_path / "other-install", new_id(), new_id(), new_id(), reserve_bytes=0) as other:
        with pytest.raises(PersonalError):
            other.read_artifact(ref["id"])


def test_exact_file_and_log_caps_real_sqlite_files(store):
    # Exact published10MiB file and5MiB/action log, no host disk filling.
    raw = b"x" * 10485760
    artifact = upload(store, raw)
    assert store.read_artifact(artifact["id"]) == raw
    task_id, action, _ = accepted_task(store)
    assert store.append_log(task_id, action, b"x" * 5242880) == 5242880
    with pytest.raises(PersonalError):
        store.append_log(task_id, action, b"x")
    with store.transaction() as conn:
        assert conn.execute("SELECT length(body) FROM action_logs").fetchone()[0] == 5242880
