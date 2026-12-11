"""Review07: compatible persisted integers and bounded, size-independent recovery."""

from __future__ import annotations

from copy import deepcopy
import errno
from pathlib import Path
import importlib.util
import subprocess
import sys
import time

import pytest

from spl.personal import ErrorCode, PersonalError, PersonalStore, digest, loads, new_id, validate
from spl.personal.validation import SAFE_INTEGER, next_counter, revision_integer
from .conftest import context, register, snapshot
from .test_review06 import file_snapshot, wal_task_clone


@pytest.mark.parametrize("raw", [b"1", b"1.0", b"1e0"])
def test_integral_loader_context_replans_and_exact_reads(store, ids, raw):
    ctx = context()
    ctx["revision"] = loads(raw)
    original = deepcopy(ctx)
    assert type(validate("execution_context", ctx)["revision"]) is int
    assert ctx == original and type(ctx["revision"]) is type(original["revision"])
    draft, snap = snapshot(store, execution_context=ctx)
    draft["revision"] = loads(raw)
    saved = store.save_draft(draft, expected_revision=0)
    assert type(saved["revision"]) is int
    assert store.draft(saved["id"], loads(raw)) == saved
    key, hashed = register(store, snap)
    receipt = store.admit(store.owner_id, "admit", key, hashed)
    tid = receipt["task_id"]
    prior = store.task(tid)
    with store.transaction() as conn:
        immutable = conn.execute("SELECT snapshot FROM tasks WHERE id=?", (tid,)).fetchone()[0]
    home = store.home
    store.close()
    with PersonalStore(home, *ids, core_version_exists=lambda _: True, reserve_bytes=0) as opened:
        assert opened.admit(ids[2], "admit", key, hashed) == receipt
        for rev in (2.0, 3):
            old = opened.task(tid)
            ctx["revision"] = rev
            summary = digest(
                {"task_id": tid, "task_revision": old["revision"], "context": ctx, "budget": old["budget"]}
            )
            result = opened.replan(tid, expected_revision=old["revision"], context=ctx, summary_digest=summary)
            assert type(result["context"]["revision"]) is int
            assert result["budget"] == prior["budget"]
            assert result["accepted_snapshot"] == prior["accepted_snapshot"]
        with opened.transaction() as conn:
            assert conn.execute("SELECT snapshot FROM tasks WHERE id=?", (tid,)).fetchone()[0] == immutable


@pytest.mark.parametrize(
    "value", [True, False, 1.5, -1, SAFE_INTEGER + 1, float(SAFE_INTEGER + 1), float("nan"), float("inf")]
)
def test_invalid_revision_state_unchanged(store, value):
    draft, _ = snapshot(store)
    draft["revision"] = value
    with store.transaction() as conn:
        before = list(conn.iterdump())
    with pytest.raises(PersonalError):
        store.save_draft(draft, expected_revision=0)
    with store.transaction() as conn:
        assert list(conn.iterdump()) == before
    with pytest.raises(PersonalError):
        revision_integer(value, minimum=1)


@pytest.mark.parametrize("value", [0, 0.0, 1, 1.0, SAFE_INTEGER, float(SAFE_INTEGER)])
def test_safe_integer_boundaries(value):
    result = revision_integer(value)
    assert type(result) is int and result == value
    if result == SAFE_INTEGER:
        with pytest.raises(PersonalError) as error:
            next_counter(value)
        assert error.value.code == ErrorCode.REVISION_CONFLICT
    else:
        assert next_counter(value) == result + 1


@pytest.mark.parametrize("value", [1.0, 1.5, 1e21, 1e30, 5e-324])
def test_number_values_keep_binary64(value):
    args = {"x": {"type": "number", "value": value}}
    result = validate("typed_arguments", args)
    assert type(result["x"]["value"]) is float
    assert digest(result) == digest(args)
    ints = validate("typed_arguments", {"x": {"type": "integer", "value": 1.0}})
    assert type(ints["x"]["value"]) is int


def test_metadata_historical_representation_and_retry(store):
    body = {"id": new_id(), "revision": 1.0, "criteria": ["SYNTHETIC acceptance"]}
    body["digest"] = digest(body)
    home, ids = store.home, (store.installation_id, store.project_id, store.owner_id)
    store.close()
    # Historical writer must create its supported v2 home before v3 upgrade.
    home = home.parent / "historical-v2"
    prior = (
        Path(__file__).resolve().parents[1] / "fixtures/personal-history/storage-v2"
    )
    spec = importlib.util.spec_from_file_location(
        "author_review07_prior", prior / "__init__.py", submodule_search_locations=[str(prior)]
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    with mod.PersonalStore(home, *ids, reserve_bytes=0) as old:
        historical = old.put_metadata("validator", body)
        assert type(historical["revision"]) is float
    store = PersonalStore(home, *ids, reserve_bytes=0)
    saved = store.put_metadata("validator", body)
    assert type(saved["revision"]) is int
    assert store.metadata("validator", body["id"], 1.0) == saved
    with store.transaction() as conn:
        immutable = conn.execute("SELECT body FROM metadata WHERE id=?", (body["id"],)).fetchone()[0]
    store.close()
    with PersonalStore(home, *ids, reserve_bytes=0) as opened:
        assert type(opened.metadata("validator", body["id"], 1.0)["revision"]) is int
        assert opened.put_metadata("validator", body) == saved
        with opened.transaction() as conn:
            assert conn.execute("SELECT body FROM metadata WHERE id=?", (body["id"],)).fetchone()[0] == immutable


@pytest.mark.parametrize("failure", ["enospc", "interrupt", "timeout", "reserve_after_query"])
def test_recovery_faults_cleanup_then_recover(store, tmp_path, ids, monkeypatch, failure):
    home, tid, _, _, _ = wal_task_clone(store, tmp_path)
    before = file_snapshot(home)

    from spl.personal import database

    def fault(point):
        if failure == "enospc" and point == "preflight_copy_chunk":
            raise OSError(errno.ENOSPC, "SYNTHETIC owned disk exhaustion")
        if failure == "interrupt" and point == "preflight_copy_chunk":
            raise KeyboardInterrupt
        if failure == "timeout" and point == "preflight_copy_chunk":
            time.sleep(0.02)
        if failure == "reserve_after_query" and point == "preflight_after_query":
            monkeypatch.setattr(
                database.os, "fstatvfs", lambda fd: type("Space", (), {"f_bavail": 0, "f_frsize": 4096})()
            )

    expected = KeyboardInterrupt if failure == "interrupt" else PersonalError
    with pytest.raises(expected):
        PersonalStore(
            home,
            *ids,
            reserve_bytes=1 if failure == "reserve_after_query" else 0,
            fault=fault,
            recovery_timeout_ms=10 if failure == "timeout" else 5000,
        )
    assert file_snapshot(home) == before
    assert not list(home.glob(".preflight-*"))
    monkeypatch.undo()
    with PersonalStore(home, *ids, reserve_bytes=0) as opened:
        assert opened.task(tid)["id"] == tid


@pytest.mark.parametrize("value", [True, -1, 1.0, 300001, "5000"])
def test_recovery_timeout_invalid_before_home_creation(tmp_path, ids, value):
    home = tmp_path / "invalid"
    with pytest.raises(PersonalError) as error:
        PersonalStore(home, *ids, recovery_timeout_ms=value)
    assert error.value.code == ErrorCode.INVALID_SCHEMA
    assert not home.exists()


def test_owned_partial_death_cleanup_precedes_space_budget(store, tmp_path, ids, monkeypatch):
    from spl.personal import database

    home, tid, _, _, _ = wal_task_clone(store, tmp_path)
    code = """import os,sys
from pathlib import Path
from spl.personal import PersonalStore
def hit(p):
 if p=='preflight_copy_chunk': os._exit(79)
PersonalStore(Path(sys.argv[1]),*sys.argv[2:],reserve_bytes=0,fault=hit)
"""
    child = subprocess.run([sys.executable, "-c", code, str(home), *ids], capture_output=True, timeout=10)
    assert child.returncode == 79
    assert list(home.glob(".preflight-*"))
    original = database.Database._recovery_space

    def check(self, required):
        # Only the newly allocated scratch may remain when allocation is budgeted.
        assert len(list(home.glob(".preflight-*"))) <= 1
        original(self, required)

    monkeypatch.setattr(database.Database, "_recovery_space", check)
    with PersonalStore(home, *ids, reserve_bytes=0) as opened:
        assert opened.task(tid)["id"] == tid
    assert not list(home.glob(".preflight-*"))
