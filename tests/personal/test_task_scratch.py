import json
import time
from pathlib import Path
from types import SimpleNamespace
import pytest
from spl.personal.task_scratch import inventory, plan, execute
from spl.personal.validation import new_id
from spl.personal.local_python.service import PythonFailure
from spl.personal.database import encode
from .test_local_python import python_service as python_service
from .test_task_media import uploaded


def row():
    return {
        "id": new_id(),
        "name": "Ended fixture",
        "task": "asr.transcribe",
        "end_confirmed": True,
        "finished_at": time.time() - 40 * 86400,
    }


def scratch(root, value):
    p = root / value["id"]
    (p / "inputs").mkdir(parents=True)
    (p / "inputs/file.wav").write_bytes(b"copied input")
    (p / "outputs").mkdir()
    (p / "outputs/result.json").write_text("{}")
    (p / "docker-ownership.json").write_text("END proof")
    (p / "diagnostic.zip").write_bytes(b"owner archive")
    return p


def test_cleanup_only_deletes_reviewed_copies_and_preserves_end_proof_and_archives(tmp_path):
    value = row()
    p = scratch(tmp_path, value)
    review = plan(tmp_path, [value], time.time())
    assert review["tasks"] == 1 and review["bytes"] == 14 and review["items"][0]["entries"] == 4
    execute(tmp_path, review["items"])
    assert not (p / "inputs").exists() and not (p / "outputs").exists()
    assert (p / "docker-ownership.json").read_text() == "END proof" and (p / "diagnostic.zip").exists()
    assert plan(tmp_path, [value], time.time())["tasks"] == 0


@pytest.mark.parametrize("change", [{"end_confirmed": False}, {"pinned": True}, {"finished_at": time.time() + 86400}])
def test_active_unknown_pinned_and_unexpired_work_never_enters_cleanup(tmp_path, change):
    value = {**row(), **change}
    scratch(tmp_path, value)
    assert plan(tmp_path, [value], time.time())["tasks"] == 0


def test_changed_files_refuse_the_whole_reviewed_batch_before_deletion(tmp_path):
    one = row()
    two = row()
    p = scratch(tmp_path, one)
    q = scratch(tmp_path, two)
    review = plan(tmp_path, [one, two], time.time())
    (q / "inputs/file.wav").write_bytes(b"changed after preview")
    with pytest.raises(ValueError):
        execute(tmp_path, review["items"])
    assert (p / "inputs/file.wav").exists() and (q / "inputs/file.wav").exists()


def test_symlinks_are_kept_without_following_them(tmp_path):
    value = row()
    p = scratch(tmp_path, value)
    outside = tmp_path / "outside"
    outside.write_bytes(b"keep")
    (p / "outputs/link").symlink_to(outside)
    review = plan(tmp_path, [value], time.time())
    assert review["tasks"] == 0 and review["protected"][0]["task_id"] == value["id"] and outside.read_bytes() == b"keep"


def test_media_plan_has_names_and_exact_digest_and_protects_new_pins(python_service):
    service = python_service.service
    media = service.media
    obj = uploaded(media, scope=("owner", service.store.owner_id))
    value = row()
    p = scratch(service.task_models.root, value)
    with service.store.transaction() as c:
        c.execute("INSERT INTO task_model_runs VALUES(?,?,?)", (value["id"], value["id"], encode(value)))
    media.retention_service = service
    future = time.time() + 31 * 86400
    review = media.cleanup([], now=future)
    assert review["items"][0]["names"] == ["audio.wav"] and review["scratch"]["tasks"] == 1
    media.pin(obj["media_ref"], ("owner", service.store.owner_id))
    with pytest.raises(PythonFailure) as error:
        media.cleanup([], now=future, execute=True, expected_digest=review["plan_digest"])
    assert error.value.code == "media_cleanup_changed" and (p / "inputs/file.wav").exists()
    current = media.cleanup([], now=future)
    media.cleanup([], now=future, execute=True, expected_digest=current["plan_digest"])
    assert media.resolve(obj["media_ref"], ("owner", service.store.owner_id)) and not (p / "inputs").exists()


def test_promoted_output_survives_expired_temporary_copy_cleanup(python_service):
    from .test_task_media import wav

    service = python_service.service
    media = service.media
    value = row()
    p = scratch(service.task_models.root, value)
    audio = p / "outputs/final.wav"
    audio.write_bytes(wav())
    ref = media.ingest_output(audio, ("task", value["id"]))
    with service.store.transaction() as c:
        c.execute("INSERT INTO task_model_runs VALUES(?,?,?)", (value["id"], value["id"], encode(value)))
    media.retention_service = service
    future = time.time() + 31 * 86400
    review = media.cleanup([("task", value["id"])], now=future)
    assert review["objects"] == 0 and review["scratch"]["tasks"] == 1
    media.cleanup([("task", value["id"])], now=future, execute=True, expected_digest=review["plan_digest"])
    assert not audio.exists()
    with media.opened(ref, ("task", value["id"])) as (stream, _):
        assert stream.read() == wav()
