"""Current disable is a durable fence, not policy Off or physical END.

SQLite metadata and a controlled Host gate only; no process/payload is started.
"""

from contextlib import contextmanager
from types import SimpleNamespace
import sqlite3
import pytest
from spl.personal.context_components18 import change, require, state
from spl.personal.context_policy import ContextPolicy
from spl.personal.database import encode
from spl.personal.errors import PersonalError, ErrorCode
from spl.personal.model_catalog import ModelError
from spl.personal.validation import digest, new_id, SAFE_INTEGER


@pytest.fixture
def control(tmp_path):
    c = sqlite3.connect(":memory:", isolation_level=None)
    c.row_factory = sqlite3.Row
    c.executescript(
        "CREATE TABLE context09_components(digest PRIMARY KEY,body); CREATE TABLE context09_commands(id PRIMARY KEY,kind,digest,result);"
    )
    descriptor = dict(
        component="xerj", version="synthetic-pinned-test", executable=str(tmp_path / "context09/components/xerj")
    )
    target = digest(descriptor)
    c.execute("INSERT INTO context09_components VALUES(?,?)", (target, encode(descriptor)))
    gate = []

    @contextmanager
    def transaction():
        c.execute("BEGIN IMMEDIATE")
        try:
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise

    @contextmanager
    def host_gate():
        gate.append("held")
        try:
            yield None
        finally:
            gate.pop()

    store = SimpleNamespace(home=tmp_path, transaction=transaction, _hit=lambda _: None)
    context = SimpleNamespace(store=store, host=SimpleNamespace(transaction=host_gate))
    context.policies = SimpleNamespace(_receipt=lambda *args: receipt(*args))

    def receipt(*args):
        assert gate == ["held"], "mutation must share the Host start fence"
        return ContextPolicy._receipt(SimpleNamespace(store=store), *args)

    yield context, c, descriptor, target
    c.close()


def test_disable_replay_cas_reopen_and_enable_preserve_distinct_scopes(control):
    ctx, c, d, target = control
    before = list(c.iterdump())
    require(c, d)
    body = dict(operation_id=new_id(), target=target, expected_revision=0, enabled=False)
    result = change(ctx, body)
    assert (
        result["physical_end"] == "not_asserted"
        and not result["source_grants_changed"]
        and not result["files_deleted"]
        and not result["tasks_resumed"]
    )
    with pytest.raises(ModelError, match="context_component_disabled"):
        require(c, d)
    assert state(c, target) == dict(target=target, revision=1, enabled=False)
    assert change(ctx, body) == result
    assert c.execute("SELECT count(*) FROM context09_commands").fetchone()[0] == 1
    with pytest.raises(PersonalError) as err:
        change(ctx, {**body, "enabled": True})
    assert err.value.code == ErrorCode.IDEMPOTENCY_CONFLICT
    with pytest.raises(PersonalError) as err:
        change(ctx, {**body, "operation_id": new_id()})
    assert err.value.code == ErrorCode.REVISION_CONFLICT
    assert state(c, target)["enabled"] is False  # durable, independent of controller instance
    enabled = change(ctx, dict(operation_id=new_id(), target=target, expected_revision=1, enabled=True))
    require(c, d)
    assert enabled["revision"] == 2 and not enabled["tasks_resumed"]
    assert c.execute("SELECT body FROM context09_components").fetchone()[0] == encode(d)
    assert not any("policy" in row or "sources" in row for row in before)


def test_disable_commit_rollback_keeps_original_state_and_same_key(control):
    ctx, c, d, target = control
    body = dict(operation_id=new_id(), target=target, expected_revision=0, enabled=False)
    original = ctx.policies._receipt

    def fail(*args):
        original(*args)
        raise OSError("synthetic commit interruption")

    ctx.policies._receipt = fail
    with pytest.raises(OSError):
        change(ctx, body)
    assert state(c, target)["enabled"] and c.execute("SELECT count(*) FROM context09_commands").fetchone()[0] == 0
    ctx.policies._receipt = original
    assert change(ctx, body)["enabled"] is False


def test_deleted_or_restored_cannot_enable_but_committed_receipt_survives(control):
    ctx, c, d, target = control
    body = dict(operation_id=new_id(), target=target, expected_revision=0, enabled=False)
    result = change(ctx, body)
    c.execute(
        "INSERT INTO context09_commands VALUES(?,?,?,?)",
        (new_id(), "context15_delete", "x", encode(dict(kind="component", target=target))),
    )
    with pytest.raises(PersonalError) as err:
        change(ctx, dict(operation_id=new_id(), target=target, expected_revision=1, enabled=True))
    assert err.value.code == ErrorCode.REVOKED
    assert change(ctx, body) == result
