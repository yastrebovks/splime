"""New exact campaign scope: bounded SQLite fixtures, no Host or process start."""

from contextlib import contextmanager
from copy import deepcopy
from importlib.resources import files
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

from spl.personal import PersonalStore
from spl.personal.model_catalog import CatalogProvider, ModelError, validate_catalog
from spl.personal.validation import canonical, digest, new_id
from spl.personal.context_policy import ContextPolicy
from spl.daemon import scoped_campaign11 as campaign


class Host:
    def __init__(self, root):
        self.root, self.authority_id, self.epoch = root, new_id(), 1
        root.mkdir()
        self.c = sqlite3.connect(root / "host.sqlite3", isolation_level=None)
        self.c.row_factory = sqlite3.Row
        self.c.executescript(
            "CREATE TABLE qualification11_trials(id TEXT PRIMARY KEY,digest TEXT,body TEXT);"
            "CREATE TABLE completion_intents11(trial_id,operation_id,kind,ordinal,body);"
            "CREATE TABLE campaign11_events(seq INTEGER PRIMARY KEY AUTOINCREMENT,id TEXT,body TEXT);"
        )

    @contextmanager
    def transaction(self):
        self.c.execute("BEGIN IMMEDIATE")
        try:
            yield self.c
            self.c.commit()
        except BaseException:
            self.c.rollback()
            raise


@pytest.fixture
def scope(tmp_path):
    home = tmp_path / "personal"
    home.mkdir()
    c = sqlite3.connect(home / "personal.sqlite3")
    c.executescript(
        "CREATE TABLE tasks(id TEXT,state TEXT,original_request TEXT);CREATE TABLE action_ledger(task_id TEXT,action_key TEXT,tokens INTEGER,active_ms INTEGER,state TEXT);"
        "CREATE TABLE task08_actions(task_id,action_key,kind,state,body);"
        "CREATE TABLE context09_commands(id,kind,digest,result);"
        "CREATE TABLE context09_plans(digest,body);"
        "CREATE TABLE runtime07_operations(id,body,generation,state);"
    )
    c.commit()
    c.close()
    host = Host(tmp_path / "host")
    store = SimpleNamespace(home=home, installation_id=new_id())
    body = dict(
        id=new_id(),
        authority_id=host.authority_id,
        grant_digest="a" * 64,
        implementation_digest="b" * 64,
        home=str(home),
        installation_id=store.installation_id,
        baseline_tasks=[],
        limits=dict(
            campaign.MAXIMA,
            tasks=2,
            actions=8,
            POST=2,
            charged_tokens=2048,
            canonical_ms=240000,
            self_tests=0,
            max_output_tokens=256,
        ),
        limits_version="bounded-sub-envelope95-v1",
        expires_at=__import__("time").time() + 60,
        allowed_self_tests=[],
        source=dict(kind="STAGE16_EXACT_QUALIFICATION95"),
    )
    try:
        yield host, store, body
    finally:
        host.c.close()


def test_new_version_allows_explicit_256_only(scope):
    host, store, body = scope
    campaign.enrol(host, store, body)
    actual, event = campaign.active(host.c)
    assert actual["limits"]["max_output_tokens"] == 256
    assert actual["limits_version"] == "bounded-sub-envelope95-v1"
    assert event["state"] == "active"
    assert campaign.MAXIMA["max_output_tokens"] == 64  # old scope immutable


@pytest.mark.parametrize(
    "version,output,allowed",
    [
        ("bounded-sub-envelope85-v1", 64, True),
        ("bounded-sub-envelope85-v1", 256, False),
        ("bounded-sub-envelope95-v1", 64, True),
        ("bounded-sub-envelope95-v1", 257, False),
        ("bounded-sub-envelope95-typo", 256, False),
        (None, 256, False),
    ],
)
def test_versions_do_not_borrow_authority(scope, version, output, allowed):
    host, store, body = scope
    body["limits"]["max_output_tokens"] = output
    if version is None:
        body.pop("limits_version")
    else:
        body["limits_version"] = version
    if allowed:
        campaign.enrol(host, store, body)
    else:
        with pytest.raises(ModelError, match="campaign_invalid_scope"):
            campaign.enrol(host, store, body)
        assert host.c.execute("SELECT count(*) FROM qualification11_trials").fetchone()[0] == 0


@pytest.mark.parametrize("field", ["tasks", "actions", "canonical_ms", "charged_tokens", "POST", "self_tests"])
def test_new_version_keeps_all_other_maxima(scope, field):
    host, store, body = scope
    body["limits"][field] = campaign.MAXIMA[field] + 1
    with pytest.raises(ModelError, match="campaign_invalid_scope"):
        campaign.enrol(host, store, body)


def test_new_version_requires_exact_source_kind(scope):
    host, store, body = scope
    body["source"]["kind"] = "STAGE15_EXACT_INSTALLED_MODEL_SMOKE"
    with pytest.raises(ModelError, match="campaign_invalid_scope"):
        campaign.enrol(host, store, body)


def test_new_grant_does_not_raise_per_grant_post_cap(scope):
    host, store, body = scope
    body["limits"]["max_output_tokens"] = 64
    campaign.enrol(host, store, body)
    with pytest.raises(ModelError, match="campaign_output_cap"):
        campaign.completion(host, host.c, new_id(), self_test=False, ordinal=0, max_tokens=65, home=store.home)
    assert host.c.execute("SELECT count(*) FROM completion_intents11").fetchone()[0] == 0


def test_closed_grant_cannot_reactivate(scope):
    host, store, body = scope
    campaign.enrol(host, store, body)
    host.c.execute("INSERT INTO campaign11_events(id,body) VALUES(?,?)", (body["id"], json.dumps(dict(state="closed"))))
    with pytest.raises(ModelError, match="campaign_closed"):
        campaign.enrol(host, store, body)


def sequence_fixture(scope):
    host, store, body = scope
    op, tid, key = new_id(), new_id(), new_id()
    requests = [dict(plan_digest="c" * 64, schema=dict(type="object"), max_tokens=64)] * 2
    request = dict(kind="bounded_model_sequence", requests=requests)
    command = dict(request=request, tokens=2048, active_ms=120000, plan_digest="c" * 64)
    intent = dict(kind="context_budget_intent", operation_id=op, command_body=command)
    runtime = dict(
        kind="inference",
        generation=1,
        requests09=[
            dict(
                prompt="ContextPlan09",
                schema=r["schema"],
                max_tokens=r["max_tokens"],
                context09=dict(plan_digest=r["plan_digest"]),
            )
            for r in requests
        ],
    )
    with sqlite3.connect(store.home / "personal.sqlite3") as c:
        c.execute("INSERT INTO tasks VALUES(?,?,?)", (tid, "running", json.dumps(dict(context_job=request))))
        c.execute("INSERT INTO action_ledger VALUES(?,?,?,?,?)", (tid, key, 2048, 120000, "reserved"))
        policy = object.__new__(ContextPolicy)
        policy.store = SimpleNamespace(_hit=lambda _: None)
        policy._receipt(
            c, op, "context_budget", command, dict(task_id=tid, action_key=key, request_digest=digest(command))
        )
        c.execute("INSERT INTO context09_plans VALUES(?,?)", (digest(intent), json.dumps(intent)))
        c.execute("INSERT INTO runtime07_operations VALUES(?,?,?,?)", (op, json.dumps(runtime), 1, "generating"))
        c.execute(
            "INSERT INTO runtime07_operations VALUES(?,?,?,?)",
            (new_id(), json.dumps(dict(kind="load", settings=dict(context_tokens=1024))), 1, "ready"),
        )
    campaign.enrol(host, store, body)
    return op, tid, key, request, runtime


def test_current_sequence_funding_is_on_original_context_task(scope):
    host, store, _ = scope
    op, tid, *_ = sequence_fixture(scope)
    for i in range(2):
        out = campaign.completion(host, host.c, op, self_test=False, ordinal=i, max_tokens=64, home=store.home)
        assert out["task_id"] == tid and out["canonical_cost"]["charged_tokens"] == 2048
    with pytest.raises(ModelError, match="campaign_completion_already_attempted"):
        campaign.completion(host, host.c, op, self_test=False, ordinal=1, max_tokens=64, home=store.home)


@pytest.mark.parametrize(
    "change",
    [
        "legacy_scope",
        "changed_runtime",
        "changed_request",
        "no_intent",
        "wrong_receipt",
        "no_reservation",
        "not_running",
        "ordinal",
        "output",
        "no_resident",
        "generation",
        "resident_context",
        "underfunded",
    ],
)
def test_sequence_funding_refuses_adjacent_mismatch(scope, change):
    host, store, body = scope
    op, tid, key, request, runtime = sequence_fixture(scope)
    ordinal, output = 0, 64
    if change == "legacy_scope":
        body["limits_version"] = "bounded-sub-envelope85-v1"
        body["limits"]["max_output_tokens"] = 64
        host.c.execute("DELETE FROM campaign11_events")
        host.c.execute("DELETE FROM qualification11_trials")
        campaign.enrol(host, store, body)
    with sqlite3.connect(store.home / "personal.sqlite3") as c:
        if change == "changed_runtime":
            runtime["requests09"][0]["context09"]["plan_digest"] = "d" * 64
            c.execute("UPDATE runtime07_operations SET body=?WHERE id=?", (json.dumps(runtime), op))
        if change == "changed_request":
            c.execute("UPDATE tasks SET original_request=?", (json.dumps(dict(context_job={})),))
        if change == "no_intent":
            c.execute("DELETE FROM context09_plans")
        if change == "wrong_receipt":
            c.execute("UPDATE context09_commands SET digest=?", ("e" * 64,))
        if change == "no_reservation":
            c.execute("UPDATE action_ledger SET state='charged'")
        if change == "not_running":
            c.execute("UPDATE tasks SET state='needs_review'")
        if change == "no_resident":
            c.execute("UPDATE runtime07_operations SET state='completed'WHERE json_extract(body,'$.kind')='load'")
        if change == "generation":
            c.execute("UPDATE runtime07_operations SET generation=2 WHERE id=?", (op,))
        if change == "resident_context":
            c.execute(
                "UPDATE runtime07_operations SET body=?WHERE json_extract(body,'$.kind')='load'",
                (json.dumps(dict(kind="load", settings=dict(context_tokens=2048))),),
            )
        if change == "underfunded":
            c.execute("UPDATE action_ledger SET tokens=128")
    if change == "ordinal":
        ordinal = 2
    if change == "output":
        output = 63
    with pytest.raises(ModelError, match="campaign_canonical_funding_required"):
        campaign.completion(host, host.c, op, self_test=False, ordinal=ordinal, max_tokens=output, home=store.home)
    assert host.c.execute("SELECT count(*) FROM completion_intents11").fetchone()[0] == 0


def test_manual_context1024_is_new_identity_same_originals(tmp_path):
    store = PersonalStore(tmp_path / "home", new_id(), new_id(), new_id(), reserve_bytes=0)
    try:
        provider = CatalogProvider(store)
        current = provider.current()
        entry = current["entries"][0]
        assert entry["revision"] == 2
        assert entry["technical"]["settings"]["context_tokens"] == 1024
        assert entry["technical"]["identity"]["evidence"] == "estimated_unqualified"
        history = json.loads(files("spl.personal").joinpath("model-catalog-history.json").read_bytes())
        old = next(p for p in history if p["catalog_revision"] == 3)
        previous = old["entries"][0]
        assert previous["revision"] == 1 and previous["technical"]["settings"]["context_tokens"] == 512
        assert entry["technical"]["files"] == previous["technical"]["files"]
        assert entry["technical"]["runtime"] == previous["technical"]["runtime"]
        assert entry["technical"]["bundle_sha256"] == previous["technical"]["bundle_sha256"]
        assert digest(entry["technical"]) != digest(previous["technical"])
        assert entry["technical"]["identity"]["serving_settings_digest"] == digest(entry["technical"]["settings"])
        assert provider.update_error is None
        assert validate_catalog(canonical(current), old) == current
        with store.transaction() as c:
            assert c.execute("SELECT count(*) FROM tasks").fetchone()[0] == 0
            assert c.execute("SELECT count(*) FROM runtime07_evidence").fetchone()[0] == 0
            retained = json.loads(c.execute("SELECT body FROM model_catalogs WHERE revision=3").fetchone()[0])
            assert retained == old
    finally:
        store.close()
