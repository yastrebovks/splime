"""Data-only Solution metadata. No candidate execution, models or host paths."""

from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
import pytest
from .test_local_control import local as local, login
from spl.personal import new_id, digest, PersonalError, ErrorCode
from spl.personal.local_service import LocalService
from spl.personal.model_catalog import ModelError
from .test_files import upload
from spl.personal import PersonalStore
import json
import os
import sqlite3
import subprocess


def request(s):
    core = s.solutions.options()["core_refs"][0]
    empty = dict(type="object", properties={}, required=[], additionalProperties=False)
    m = dict(
        title="Synthetic private draft",
        applicability="Only the stated metadata; untested.",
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
    return dict(operation_id=new_id(), id=new_id(), expected_revision=0, manifest=m)


def test_durable_revisions_exact_digest_archive_and_reopen(local):
    s, _, _, _ = local
    b = request(s)
    one = s.solutions.save(b)
    assert s.solutions.save(b) == one
    assert one["state"] == "draft" and one["visibility"] == "private" and not any(one["capabilities"].values())
    edit = {
        **b,
        "operation_id": new_id(),
        "expected_revision": 1,
        "manifest": {**b["manifest"], "title": "Edited synthetic draft"},
    }
    two = s.solutions.save(edit)
    assert (
        two["manifest"]["digest"] != one["manifest"]["digest"]
        and two["manifest"]["solution"]["digest"] != one["manifest"]["solution"]["digest"]
    )
    assert s.solutions.get(b["id"], 1) == one and s.solutions.save(b) == one
    home = s.store.home
    ids = (s.store.installation_id, s.store.project_id, s.store.owner_id)
    s.close()
    again = LocalService(home, ids, reserve_bytes=0)
    try:
        assert again.solutions.get(b["id"]) == two and again.solutions.get(b["id"], 1) == one
    finally:
        again.close()


def test_concurrent_cas_idempotency_and_atomic_rollback(local, monkeypatch):
    s, _, _, _ = local
    b = request(s)
    with ThreadPoolExecutor(2) as pool:
        out = list(pool.map(lambda _: s.solutions.save(b), range(2)))
    assert out[0] == out[1] and len(s.solutions.list()) == 1

    def update(title):
        try:
            return s.solutions.save(
                {**b, "operation_id": new_id(), "expected_revision": 1, "manifest": {**b["manifest"], "title": title}}
            )
        except PersonalError as e:
            return e.code

    with ThreadPoolExecutor(2) as pool:
        out = list(pool.map(update, ["one", "two"]))
    assert sum(isinstance(x, dict) for x in out) == 1 and ErrorCode.REVISION_CONFLICT in out
    bad = {**b, "manifest": {**b["manifest"], "title": "different"}}
    with pytest.raises(PersonalError) as e:
        s.solutions.save(bad)
    assert e.value.code == ErrorCode.IDEMPOTENCY_CONFLICT
    fresh = request(s)
    original = s.store._hit

    def fault(point):
        if point == "solution12_before_commit":
            raise OSError("synthetic before commit")
        original(point)

    with monkeypatch.context() as m:
        m.setattr(s.store, "_hit", fault)
        with pytest.raises(PersonalError):
            s.solutions.save(fresh)
    with s.store.transaction() as c:
        assert not c.execute("SELECT 1 FROM metadata WHERE id=?", (fresh["id"],)).fetchone()
        assert not c.execute("SELECT 1 FROM solution12_commands WHERE id=?", (fresh["operation_id"],)).fetchone()
    assert s.solutions.save(fresh)["manifest"]["solution"]["revision"] == 1


@pytest.mark.parametrize(
    "case",
    [
        "core_path",
        "hash",
        "env",
        "ref_path",
        "external_schema",
        "extra",
        "state",
        "dependency_path",
        "resource",
        "huge",
    ],
)
def test_bounded_metadata_and_refs_fail_closed(local, case):
    s, _, _, _ = local
    b = request(s)
    m = b["manifest"]
    if case == "core_path":
        m["core_refs"][0]["version_id"] = "../../etc/passwd"
    if case == "hash":
        m["core_refs"][0]["content_hash"] = "0" * 64
    if case == "env":
        m["core_refs"][0]["environment_digest"] = "0" * 64
    if case == "ref_path":
        m["artifact_refs"] = [{"path": "/etc/passwd"}]
    if case == "external_schema":
        m["output_schema"] = {"$ref": "https://example.invalid/remote"}
    if case == "extra":
        m["source"] = "import os"
    if case == "state":
        m["state"] = "approved"
    if case == "dependency_path":
        m["dependencies"] = [dict(name="../host", version="1", digest="0" * 64)]
    if case == "resource":
        m["resource_policy"]["max_tokens"] = 8193
    if case == "huge":
        m["applicability"] = "x" * 70000
    with pytest.raises((PersonalError, ModelError)):
        s.solutions.save(b)
    assert not s.solutions.list() and not s.inference.operations() and not s.registry.store.list_runs()


def test_archive_keeps_old_versions_and_blocks_promotion_storage(local):
    s, _, _, _ = local
    b = request(s)
    v = s.solutions.save(b)
    body = dict(operation_id=new_id(), expected_revision=1)
    assert s.solutions.archive(b["id"], body) == s.solutions.archive(b["id"], body)
    assert not s.solutions.list() and s.solutions.get(b["id"], 1)["archived"]
    promoted = deepcopy(v["manifest"]["solution"])
    promoted.update(revision=2, state="approved", approval_digest=promoted["digest"], test_evidence_refs=[new_id()])
    promoted["digest"] = digest(
        {k: x for k, x in promoted.items() if k not in {"digest", "approval_digest", "state", "test_evidence_refs"}}
    )
    promoted["approval_digest"] = promoted["digest"]
    with pytest.raises(PersonalError) as e:
        s.store.put_metadata("solution", promoted)
    assert e.value.code == ErrorCode.RUNTIME_UNAVAILABLE


def test_safe_projection_and_artifact_validator_prompt_refs(local, monkeypatch):
    s, _, _, _ = local

    def forbidden(*a, **kw):
        raise AssertionError("ordinary runtime projection/source/interpreter probe forbidden")

    monkeypatch.setattr(s.registry.store, "get_object_version", forbidden)
    monkeypatch.setattr(s.registry.store, "list_objects", forbidden)
    b = request(s)
    a = upload(s.store, b"synthetic bounded evidence")
    policy = dict(
        id=new_id(),
        revision=1,
        template="data-only declaration",
        digest=digest("data-only declaration"),
        state="draft",
        active_for_new_tasks=False,
        model_refs=[],
    )
    validator = dict(id=new_id(), revision=1, criteria=["Data-only criterion, no executable validator"])
    validator["digest"] = digest(validator)
    s.store.put_metadata("policy", policy)
    s.store.put_metadata("validator", validator)
    b["manifest"].update(
        artifact_refs=[a],
        evidence_refs=[a],
        prompt_constraints=[{k: policy[k] for k in ("id", "revision", "digest")}],
        validator_refs=[{k: validator[k] for k in ("id", "revision", "digest")}],
    )
    one = s.solutions.save(b)
    assert not any(one["capabilities"].values()) and s.store.read_artifact(a["id"]) == b"synthetic bounded evidence"
    for key in ("prompt_constraints", "validator_refs"):
        bad = deepcopy(b)
        bad.update(id=new_id(), operation_id=new_id())
        bad["manifest"][key][0]["digest"] = "0" * 64
        with pytest.raises(PersonalError) as e:
            s.solutions.save(bad)
        assert e.value.code == ErrorCode.PIN_MISSING


def test_lost_commit_ack_replays_durable_result(local, monkeypatch):
    s, _, _, _ = local
    b = request(s)
    armed = [False]

    def fault(point):
        if point == "solution12_before_commit":
            armed[0] = True
        if point == "after_commit" and armed[0]:
            armed[0] = False
            raise OSError("synthetic lost commit acknowledgement")

    with monkeypatch.context() as m:
        m.setattr(s.store, "fault", fault)
        with pytest.raises(PersonalError):
            s.solutions.save(b)
    out = s.solutions.save(b)
    assert len(s.solutions.list()) == 1 and out["manifest"]["solution"]["revision"] == 1


@pytest.mark.parametrize("interrupt", [False, True])
def test_actual_schema11_migration_is_atomic_and_preserves_rows(tmp_path, interrupt):
    executable = os.environ.get("REPAIR62_SCHEMA11_PYTHON")
    if not executable:
        pytest.skip("Explicit pinned prior schema11 consumer required")
    home = tmp_path / "prior11"
    ids = tuple(new_id() for _ in range(3))
    entity = new_id()
    code = "from pathlib import Path;import sys;from spl.personal import PersonalStore,digest; s=PersonalStore(Path(sys.argv[1]),*sys.argv[2:5],core_version_exists=lambda _:True,reserve_bytes=0);v=dict(id=sys.argv[5],revision=1,criteria=['synthetic prior11']);v['digest']=digest(v);s.put_metadata('validator',v);s.close()"
    argv = [executable, "-I", "-B", "-c", code, str(home), *ids, entity]
    child = subprocess.run(argv, capture_output=True)
    (tmp_path / "schema11-child.json").write_text(
        json.dumps(
            dict(
                argv=argv,
                cwd=os.getcwd(),
                exit=child.returncode,
                positive_wait=True,
                stdout=child.stdout.decode(),
                stderr=child.stderr.decode(),
            ),
            indent=2,
        )
    )
    assert child.returncode == 0

    def read():
        c = sqlite3.connect((home / "personal.sqlite3").as_uri() + "?mode=ro", uri=True)
        version = c.execute("PRAGMA user_version").fetchone()[0]
        rows = c.execute("SELECT * FROM metadata").fetchall()
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        c.close()
        return version, rows, tables

    before = read()
    assert before[0] == 11
    if interrupt:

        def fault(point):
            if point == "solution12_migration_statement":
                raise RuntimeError("synthetic migration interruption")

        with pytest.raises(RuntimeError):
            PersonalStore(home, *ids, core_version_exists=lambda _: True, reserve_bytes=0, fault=fault)
        assert read() == before
    store = PersonalStore(home, *ids, core_version_exists=lambda _: True, reserve_bytes=0)
    try:
        after = read()
        assert (
            after[0] == __import__("spl.personal.migrations", fromlist=["SCHEMA_VERSION"]).SCHEMA_VERSION
            and after[1] == before[1]
            and {"solution12_manifests", "solution12_commands", "solution12_archives"} <= after[2]
        )
        assert store.metadata("validator", entity, 1)["criteria"] == ["synthetic prior11"]
    finally:
        store.close()


@pytest.mark.asyncio
async def test_authenticated_api_private_scope_revision_and_execution_denied(local, tmp_path):
    s, auth, _, app = local
    b = request(s)
    anon = app.test_client()
    assert (await anon.get("/personal/v1/solution-drafts", headers={"Host": "127.0.0.1:18903"})).status_code == 401
    client, h = await login(app, auth)
    r = await client.post("/personal/v1/solution-drafts", headers=h, json=b)
    assert r.status_code == 200
    one = (await r.get_json())["data"]
    assert (
        await client.post("/personal/v1/solution-drafts", headers={**h, "X-CSRF-Token": "bad"}, json=b)
    ).status_code == 403
    for action in ["run", "test", "approve", "promote", "generate", "retire", "export"]:
        r = await client.post("/personal/v1/solution-drafts/" + b["id"] + "/" + action, headers=h, json={})
        assert r.status_code != 200 and (await r.get_json())["error"]["code"] == (
            "invalid_schema" if action in {"approve", "retire"} else "runtime_unavailable"
        )
    assert (await client.get("/personal/v1/solution-drafts/" + b["id"] + "/revisions/1", headers=h)).status_code == 200
    assert (await client.get("/personal/v1/solution-drafts/" + b["id"] + "?owner=other", headers=h)).status_code == 400
    other = LocalService(tmp_path / "other", tuple(new_id() for _ in range(3)), reserve_bytes=0)
    try:
        with pytest.raises(PersonalError):
            other.solutions.get(b["id"])
    finally:
        other.close()
    assert s.solutions.get(b["id"]) == one and not s.inference.operations() and not s.registry.store.list_runs()
