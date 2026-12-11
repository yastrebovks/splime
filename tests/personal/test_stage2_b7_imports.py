"""Managed GGUF provenance: file identity is not a catalog-file alias."""

import io
import json
import os
import struct
import time
from pathlib import Path
from uuid import uuid4
import pytest
from .test_local_python import python_service as python_service
from spl.personal.local_python.service import PythonFailure
from spl.personal.model_catalog import ModelError


def text(value):
    raw = value.encode()
    return struct.pack("<Q", len(raw)) + raw


def gguf(path, *, arch="qwen2", split=1):
    rows = [
        ("general.architecture", 8, arch),
        ("general.name", 8, "Synthetic GGUF metadata fixture"),
        ("general.file_type", 4, 15),
        (arch + ".context_length", 4, 4096),
        (arch + ".block_count", 4, 4),
        (arch + ".embedding_length", 4, 128),
        (arch + ".attention.head_count", 4, 4),
        (arch + ".attention.head_count_kv", 4, 2),
        ("tokenizer.chat_template", 8, "{{ messages[0].content }}"),
        ("split.count", 4, split),
    ]
    raw = b"GGUF" + struct.pack("<IQQ", 3, 1, len(rows) + 1)
    for key, kind, value in rows:
        raw += text(key) + struct.pack("<I", kind) + (text(value) if kind == 8 else struct.pack("<I", value))
    raw += text("tokenizer.ggml.tokens") + struct.pack("<IIQ", 9, 8, 1) + text("token")
    path.write_bytes(raw + b"\0" * 256)
    return path


@pytest.fixture
def imports(python_service, tmp_path, monkeypatch):
    owner = python_service.service.local_ai
    cache = tmp_path / "synthetic-model-cache"
    cache.mkdir()
    monkeypatch.setattr(owner, "cache", cache)
    return owner.imports


def preview(imports, path):
    return imports.preview({"path": str(path)})


def start(imports, review, **changes):
    return imports.create(
        {
            "operation_id": str(uuid4()),
            "preview_id": review["id"],
            "preview_digest": review["digest"],
            "name": "Synthetic imported model",
            "lineage": [],
            "license": "Not provided",
            "consent": True,
            **changes,
        }
    )


def test_preview_never_follows_a_symlink_or_opens_a_fifo(imports, tmp_path):
    actual = gguf(tmp_path / "actual.gguf")
    link = tmp_path / "alias.gguf"
    link.symlink_to(actual)
    pipe = tmp_path / "pipe.gguf"
    os.mkfifo(pipe)
    before = time.monotonic()
    for path in [link, pipe, tmp_path]:
        with pytest.raises(PythonFailure):
            preview(imports, path)
    assert time.monotonic() - before < 1
    assert not imports.list()


def test_changed_source_identity_requires_a_fresh_preview(imports, tmp_path):
    original = gguf(tmp_path / "original.gguf")
    review = preview(imports, original)
    replacement = gguf(tmp_path / "replacement.gguf")
    replacement.replace(original)
    with pytest.raises(PythonFailure) as error:
        start(imports, review)
    assert error.value.code == "import_source_changed"
    assert not imports.list()


def test_remote_import_refuses_floating_revisions_and_arbitrary_urls_before_network(imports, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Invalid import source reached the network")

    monkeypatch.setattr(imports, "_hf_metadata", forbidden)
    for value in [
        {"repo": "owner/repo", "revision": "main", "filename": "model.gguf"},
        {"repo": "owner/repo", "revision": "a" * 40, "filename": "../model.gguf"},
        {"repo": "https://outside.invalid/repo", "revision": "a" * 40, "filename": "model.gguf"},
    ]:
        with pytest.raises(PythonFailure):
            imports.preview(value)
    assert not imports.list()


def test_unsupported_split_file_has_a_clear_reason(imports, tmp_path):
    path = gguf(tmp_path / "first-shard.gguf", split=2)
    with pytest.raises(PythonFailure) as error:
        preview(imports, path)
    assert "shard" in error.value.public_message.lower() or "split" in error.value.public_message.lower()


def test_imported_metadata_mode_does_not_relax_legacy_identity_validation(tmp_path):
    from spl.personal.model_facts import gguf as inspect_gguf

    path = gguf(tmp_path / "model.gguf", arch="qwen3")
    with path.open("rb") as stream:
        with pytest.raises(ModelError):
            inspect_gguf(stream)
    with path.open("rb") as stream:
        facts = inspect_gguf(stream, imported=True)
    assert facts["architecture"] == "qwen3" and facts["context_tokens"] == 4096
    assert facts["runtime_self_test"] == "NOT_RUN" and facts["tensor_integrity"] == "covered_by_whole_file_sha_only"


def test_import_never_changes_the_builtin_catalog_snapshot(imports, tmp_path):
    ai = imports.owner
    before = json.dumps(ai.snapshot, sort_keys=True)
    tag = ai.digest
    review = preview(imports, gguf(tmp_path / "source.gguf"))
    assert review["metadata"]["runtime_self_test"] == "NOT_RUN"
    assert ai.digest == tag and json.dumps(ai.snapshot, sort_keys=True) == before


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_imported_nonfinite_metadata_is_a_public_refusal(imports, tmp_path, value):
    path = gguf(tmp_path / "nonfinite.gguf")
    raw = path.read_bytes()
    # Replace the first uint metadata value (general.file_type) with a float.
    marker = text("general.file_type") + struct.pack("<II", 4, 15)
    replacement = text("general.file_type") + struct.pack("<I", 6) + struct.pack("<f", value)
    assert marker in raw
    path.write_bytes(raw.replace(marker, replacement, 1))
    with pytest.raises(PythonFailure) as error:
        preview(imports, path)
    assert "metadata" in error.value.public_message.lower()
    assert not imports.list()


@pytest.mark.parametrize(
    "headers,body,expected",
    [
        ({"content-length": "5"}, b"hello", b"hello"),
        ({"transfer-encoding": "chunked"}, b"2\r\nhe\r\n3\r\nllo\r\n0\r\n\r\n", b"hello"),
        ({}, b"hello", b"hello"),
    ],
)
def test_repository_metadata_body_is_framed_and_bounded(headers, body, expected):
    from types import SimpleNamespace
    from spl.personal.model_import_source import metadata_body

    response = SimpleNamespace(
        headers=headers, stream=io.BytesIO(body), socket=SimpleNamespace(settimeout=lambda _: None)
    )
    assert metadata_body(response, time.monotonic() + 1, limit=5) == expected


@pytest.mark.parametrize(
    "headers,body",
    [
        ({"content-length": "6"}, b"hello!"),
        ({"content-length": "5"}, b"no"),
        ({"content-length": "5", "transfer-encoding": "chunked"}, b"hello"),
        ({"content-encoding": "gzip"}, b"hello"),
        ({"transfer-encoding": "chunked"}, b"6\r\nhello!\r\n0\r\n\r\n"),
        ({"transfer-encoding": "chunked"}, b"5;ext=yes\r\nhello\r\n0\r\n\r\n"),
        ({"transfer-encoding": "chunked"}, b"5\r\nhello\r\n0\r\nX-Private: nope\r\n\r\n"),
    ],
)
def test_invalid_or_oversized_metadata_does_not_reach_gguf_or_a_download(headers, body):
    from types import SimpleNamespace
    from spl.personal.model_import_source import metadata_body

    response = SimpleNamespace(
        headers=headers, stream=io.BytesIO(body), socket=SimpleNamespace(settimeout=lambda _: None)
    )
    with pytest.raises(PythonFailure):
        metadata_body(response, time.monotonic() + 1, limit=5)


def test_import_metadata_can_be_missing_a_template_but_execution_requires_reviewed_jinja(imports, tmp_path):
    path = gguf(tmp_path / "without-template.gguf")
    raw = path.read_bytes()
    # Keep the metadata count stable with a non-template string of equal length.
    raw = raw.replace(b"tokenizer.chat_template", b"tokenizer.other_metadat", 1)
    path.write_bytes(raw)
    review = preview(imports, path)
    assert review["metadata"]["template_digest"] is None
    with pytest.raises(PythonFailure) as error:
        start(imports, review)
    assert error.value.code == "import_template_required" and not imports.list()


def test_unknown_gguf_geometry_is_not_reported_as_zero_kv_or_a_fit(imports, tmp_path):
    from spl.personal.model_import_profile import make_profile
    from spl.personal.local_ai import estimate
    from spl.hardware import hardware

    review = preview(imports, gguf(tmp_path / "unknown-geometry.gguf"))
    metadata = {**review["metadata"], "facts": {}}
    file = {**review["files"][0], "sha256": "a" * 64}
    profile = make_profile(
        "01a20000-0000-7000-8000-000000000001",
        "Unknown geometry",
        file,
        metadata,
        [],
        "Not provided",
        runtime=imports.owner.snapshot["runtime"],
    )
    facts = estimate(profile, hardware())
    assert profile["compatibility_unknown"] and facts["status"] == "Unknown"
    assert facts["terms"]["kv_bytes"] is None and facts["terms"]["resident_bytes"] is None
    assert facts["terms"]["resident_lower_bound_bytes"] > file["bytes"]
    assert facts["capacity"]["status"].startswith("Not assessed") and facts["availability"]["status"].startswith(
        "Not assessed"
    )


def test_import_profile_reads_do_not_wait_for_the_model_owner_lock(imports):
    # Agent/connection validation can already hold the DB lock. Model requests
    # hold the model lock before checking that DB; taking both reverses order.
    from threading import Thread, Event
    from spl.personal.validation import new_id

    identity = new_id()
    profile = {"id": "import-" + identity, "origin": "imported", "deleted": False}
    imports._save({"id": identity, "profile": profile, "state": "ready"})
    locked = Event()
    release = Event()
    read = Event()
    values = []

    def hold():
        with imports.owner.lock:
            locked.set()
            assert release.wait(3)

    def lookup():
        values.append(imports.owner.profile(profile["id"]))
        read.set()

    worker = Thread(target=hold)
    worker.start()
    assert locked.wait(2)
    reader = Thread(target=lookup)
    reader.start()
    try:
        assert read.wait(0.5), "Profile metadata read inverted the model/DB lock order"
    finally:
        release.set()
        worker.join(2)
        reader.join(2)
    assert not worker.is_alive() and not reader.is_alive() and values == [profile]


def test_pinned_repository_body_timeout_is_a_public_error_and_closes_transport():
    from types import SimpleNamespace
    from spl.personal.model_import_source import hf_metadata

    closed = []

    class SlowBody:
        def read(self, count):
            raise TimeoutError("controlled metadata body timeout")

    response = SimpleNamespace(
        status=200,
        headers={"content-type": "application/json", "content-length": "10"},
        stream=SlowBody(),
        socket=SimpleNamespace(settimeout=lambda _: None),
        close=lambda: closed.append(True),
    )

    class Transport:
        def open(self, *args, **kwargs):
            return response

    with pytest.raises(PythonFailure) as error:
        hf_metadata(
            {"repo": "owner/model", "revision": "a" * 40, "filename": "weights.gguf"}, transport_factory=Transport
        )
    assert error.value.code == "import_metadata_unavailable" and closed == [True]


@pytest.mark.parametrize("browser_upload", [False, True])
def test_isolated_imports_still_count_existing_cache_bytes_before_copy(imports, tmp_path, browser_upload):
    original = gguf(tmp_path / "quota.gguf")
    size = original.stat().st_size
    (imports.owner.cache / "existing.bin").write_bytes(b"x" * size)
    required = size * 2 if browser_upload else size + imports.owner.snapshot["runtime"]["bytes"] * 4
    policy = imports.owner.service.host.policy()
    imports.owner.service.host.mutate(
        "policy",
        {
            "schema_version": 1,
            "operation_id": str(uuid4()),
            "expected_revision": policy["revision"],
            "limits": {**policy["limits"], "model_storage_quota_bytes": required + size - 1},
        },
    )
    assert imports.owner.storage_bytes() == size
    with pytest.raises(PythonFailure) as error:
        if browser_upload:
            imports.upload_start({"operation_id": str(uuid4()), "filename": "quota.gguf", "bytes": size})
        else:
            start(imports, preview(imports, original))
    assert error.value.code == "model_storage_limit"
    assert not imports.list() and not list(imports.upload_root.iterdir())
    assert original.stat().st_size == size and imports.owner.storage_bytes() == size


def test_copy_uses_reviewed_inspection_budget_when_active_profile_changes(imports, tmp_path):
    from spl.personal.workload_limits import current, profiles

    s = imports.owner.service
    review = preview(imports, gguf(tmp_path / "reviewed.gguf"))
    assert review["inspection_limits"]["metadata_bytes"] == 16 << 20
    small = current(s)
    small["metadata_bytes"] = 128
    profiles(s, {"name": "Small future inspections", "limits": small})
    job = start(imports, review)
    imports.thread.join(5)
    result = imports.get(job["id"])
    assert result["state"] == "ready" and result["completed_bytes"] == review["total_bytes"]
