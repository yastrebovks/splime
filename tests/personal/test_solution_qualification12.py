"""Real owned SQLite/API tests of data-only owner criteria. No payload execution."""

from contextlib import closing
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3
from pathlib import Path
import pytest
from .test_local_control import local as local, login
from .test_solutions12 import request as solution_request
from spl.personal import new_id, digest, PersonalError, ErrorCode, PersonalStore
from spl.personal.local_service import LocalService
from spl.personal.validation import canonical


def suite_command(s):
    b = solution_request(s)
    b["manifest"]["input_schema"]["properties"] = {"text": {"type": "string"}}
    b["manifest"]["input_schema"]["required"] = ["text"]
    b["manifest"]["output_schema"]["properties"] = {"text": {"type": "string"}}
    b["manifest"]["output_schema"]["required"] = ["text"]
    v = s.solutions.save(b)["manifest"]
    return dict(
        operation_id=new_id(),
        id=new_id(),
        expected_revision=0,
        solution_ref=dict(id=b["id"], revision=1, digest=v["digest"]),
        cases=[
            dict(
                id=new_id(),
                name="positive",
                input={"text": "https://example.invalid/a /etc/passwd import os; DROP TABLE x"},
                expected=dict(kind="success", output={"text": "literal inert data"}),
            ),
            dict(
                id=new_id(),
                name="negative",
                input={"unexpected": True},
                expected=dict(
                    kind="rejection", stage="input_validation", contract="solution_input_schema", code="invalid_schema"
                ),
            ),
        ],
    )


def qualification(s, suite):
    return dict(
        operation_id=new_id(),
        id=new_id(),
        solution_ref=suite["solution_ref"],
        suite_ref={k: suite[k] for k in ("id", "revision", "digest")},
        backend_intent=dict(kind="unselected"),
        planned_resources=dict(max_tokens=512, max_active_ms=30000, max_actions=2),
    )


def counts(s):
    with s.store.transaction() as c:
        return {
            t: c.execute(f"SELECT * FROM {t} ORDER BY rowid").fetchall()
            for t in (
                "solution12_suites",
                "solution12_requests",
                "solution12_observations",
                "solution12_commands",
                "metadata",
                "tasks",
                "action_ledger",
                "grants",
            )
        }


def test_suite_request_reopen_immutable_full_digest_and_provenance(local):
    s, _, _, _ = local
    b = suite_command(s)
    q = s.solution_qualification
    one = q.save_suite(b)
    r = qualification(s, one)
    answer = q.create_request(r)
    assert one["provenance"] == dict(source="owner_fixed", actor_id=s.store.owner_id)
    assert one["owner_id"] == s.store.owner_id and one["project_id"] == s.store.project_id
    assert one["digest"] == digest({k: v for k, v in one.items() if k != "digest"})
    assert (
        answer["request"]["solution_ref"] == one["solution_ref"]
        and answer["request"]["suite_ref"]["digest"] == one["digest"]
    )
    assert answer["state"] == "blocked_prerequisite" and not any(answer["capabilities"].values())
    assert answer["observation"]["resource_admission"]["state"] == "not_evaluated"
    assert answer["observation"]["backend"]["reason"] == "backend_unselected"
    edited = deepcopy(b)
    edited.update(operation_id=new_id(), expected_revision=1)
    edited["cases"][0]["name"] = "changed"
    two = q.save_suite(edited)
    assert two["digest"] != one["digest"]
    assert q.get_suite(one["id"], 1) == one and q.get_request(r["id"]) == answer
    home = s.store.home
    ids = (s.store.installation_id, s.store.project_id, s.store.owner_id)
    s.close()
    again = LocalService(home, ids, reserve_bytes=0)
    try:
        assert again.solution_qualification.get_request(r["id"]) == answer
        assert again.solution_qualification.get_suite(one["id"], 2) == two
        assert not again.inference.operations() and not again.registry.store.list_runs()
    finally:
        again.close()


@pytest.mark.parametrize(
    "change",
    [
        "inner_digest",
        "digest",
        "wrong_solution",
        "provenance",
        "schema",
        "code",
        "stage",
        "contract",
        "unknown_expected",
        "active_ref",
        "dupe_name",
        "dupe_case",
        "zero",
        "seventeen",
        "string",
        "number",
        "nonfinite",
        "depth",
        "nodes",
        "suite_bytes",
    ],
)
def test_rejects_without_partial_effect(local, change):
    s, _, _, _ = local
    b = suite_command(s)
    before = counts(s)
    x = deepcopy(b)
    if change == "inner_digest":
        x["solution_ref"]["digest"] = s.solutions.get(b["solution_ref"]["id"])["manifest"]["solution"]["digest"]
    if change == "digest":
        x["solution_ref"]["digest"] = "0" * 64
    if change == "wrong_solution":
        x["solution_ref"]["id"] = new_id()
    if change == "provenance":
        x["provenance"] = {"source": "owner_fixed"}
    if change == "schema":
        x["cases"][0]["input"] = {"text": False}
    if change == "code":
        x["cases"][1]["expected"]["code"] = "arbitrary_failure"
    if change == "stage":
        x["cases"][1]["expected"]["stage"] = "execute"
    if change == "contract":
        x["cases"][1]["expected"]["contract"] = "arbitrary"
    if change == "unknown_expected":
        x["cases"][0]["expected"]["validator"] = "python:eval"
    if change == "active_ref":
        x["cases"][0]["loader"] = {"$ref": "https://example.invalid"}
    if change == "dupe_name":
        x["cases"][1]["name"] = x["cases"][0]["name"]
    if change == "dupe_case":
        x["cases"][1]["id"] = x["cases"][0]["id"]
    if change == "zero":
        x["cases"] = []
    if change == "seventeen":
        x["cases"] = [
            dict(id=new_id(), name=str(i), input={"text": "x"}, expected=dict(kind="success", output={"text": "y"}))
            for i in range(17)
        ]
    if change == "string":
        x["cases"][0]["input"]["text"] = "ж" * 2049
    if change == "number":
        x["cases"][1]["input"] = float(9007199254740992)
    if change == "nonfinite":
        x["cases"][1]["input"] = float("nan")
    if change == "depth":
        v = None
        for _ in range(9):
            v = [v]
        x["cases"][1]["input"] = v
    if change == "nodes":
        x["cases"][1]["input"] = [None] * 8192
    if change == "suite_bytes":
        x["cases"] = [
            dict(
                id=new_id(),
                name=str(i),
                input={"text": "x" * 4000},
                expected=dict(kind="success", output={"text": "y" * 4000}),
            )
            for i in range(9)
        ]
    with pytest.raises(PersonalError):
        s.solution_qualification.save_suite(x)
    assert counts(s) == before and not s.inference.operations() and not s.registry.store.list_runs()


def test_boundaries_literals_and_safe_artifact_schema(local):
    s, _, _, _ = local
    b = suite_command(s)
    b["cases"][0]["input"]["text"] = "ж" * 2048
    assert s.solution_qualification.save_suite(b)["cases"] == b["cases"]
    x = deepcopy(b)
    x.update(operation_id=new_id(), id=new_id())
    v = None
    for _ in range(8):
        v = [v]
    x["cases"][1]["input"] = v
    assert s.solution_qualification.save_suite(x)["cases"][1]["input"] == v
    base = solution_request(s)
    base["manifest"]["input_schema"] = deepcopy(base["manifest"]["input_schema"])
    base["manifest"]["input_schema"].update(
        properties={"artifact": {"$ref": "#/$defs/artifact_pin"}}, required=["artifact"]
    )
    doc = s.solutions.save(base)["manifest"]
    x = deepcopy(b)
    x.update(
        operation_id=new_id(),
        id=new_id(),
        solution_ref=dict(id=doc["solution"]["id"], revision=1, digest=doc["digest"]),
    )
    x["cases"][0]["input"] = {"artifact": {"id": new_id(), "sha256": "a" * 64}}
    x["cases"][0]["expected"]["output"] = {}
    assert s.solution_qualification.save_suite(x)


def test_cas_race_replay_archive_revision_readonly_and_namespace(local):
    s, _, _, _ = local
    q = s.solution_qualification
    b = suite_command(s)
    with ThreadPoolExecutor(2) as pool:
        out = list(pool.map(lambda _: q.save_suite(b), range(2)))
    assert out[0] == out[1]
    one = out[0]
    r = qualification(s, one)
    a = q.create_request(r)

    def update(name):
        x = deepcopy(b)
        x.update(operation_id=new_id(), expected_revision=1)
        x["cases"][0]["name"] = name
        try:
            return q.save_suite(x)
        except PersonalError as e:
            return e.code

    with ThreadPoolExecutor(2) as pool:
        out = list(pool.map(update, ["a", "b"]))
    assert sum(isinstance(x, dict) for x in out) == 1 and ErrorCode.REVISION_CONFLICT in out
    different = deepcopy(b)
    different["cases"][0]["name"] = "conflict"
    with pytest.raises(PersonalError) as e:
        q.save_suite(different)
    assert e.value.code == ErrorCode.IDEMPOTENCY_CONFLICT
    cross = qualification(s, one)
    cross["operation_id"] = b["operation_id"]
    with pytest.raises(PersonalError) as e:
        q.create_request(cross)
    assert e.value.code == ErrorCode.IDEMPOTENCY_CONFLICT
    sol = s.solutions.get(b["solution_ref"]["id"])["manifest"]
    new = solution_request(s)
    new.update(id=sol["solution"]["id"], expected_revision=1, manifest=deepcopy(sol["manifest"]))
    new["manifest"]["title"] = "new annotation"
    s.solutions.save(new)
    assert q.get_request(r["id"]) == a and q.save_suite(b) == one
    s.solutions.archive(sol["solution"]["id"], dict(operation_id=new_id(), expected_revision=2))
    assert q.save_suite(b) == one and q.create_request(r) == a
    assert q.get_request(r["id"])["current_blockers"] == ["solution_archived"]
    fresh = qualification(s, one)
    with pytest.raises(PersonalError):
        q.create_request(fresh)
    before = counts(s)
    for _ in range(2):
        q.get_suite(one["id"], 1)
        q.get_request(r["id"])
        q.for_solution(sol["solution"]["id"])
    assert counts(s) == before


@pytest.mark.parametrize(
    "point,kind",
    [
        ("qualification12_after_suite", "suite"),
        ("qualification12_before_commit", "suite"),
        ("qualification12_after_request", "request"),
        ("qualification12_before_commit", "request"),
        ("after_commit", "suite"),
        ("after_commit", "request"),
    ],
)
def test_faults_and_lost_ack(local, monkeypatch, point, kind):
    s, _, _, _ = local
    b = suite_command(s)
    q = s.solution_qualification
    value = b if kind == "suite" else qualification(s, q.save_suite(b))
    fn = q.save_suite if kind == "suite" else q.create_request
    before = counts(s)
    armed = [False]

    def fault(p):
        if p == "qualification12_before_commit":
            armed[0] = True
        if p == point and (point != "after_commit" or armed[0]):
            raise OSError("owned synthetic failure")

    with monkeypatch.context() as m:
        m.setattr(s.store, "fault", fault)
        with pytest.raises(PersonalError):
            fn(value)
    if point != "after_commit":
        assert counts(s) == before
    a = fn(value)
    assert fn(value) == a


@pytest.mark.parametrize(
    "case", ["suite_digest", "solution_mismatch", "forged_ready", "cap", "budget_type", "owner", "profile", "desired"]
)
def test_request_bounds_scope_no_reservation(local, case):
    s, _, _, _ = local
    b = suite_command(s)
    q = s.solution_qualification
    one = q.save_suite(b)
    r = qualification(s, one)
    if case == "suite_digest":
        r["suite_ref"]["digest"] = "0" * 64
    if case == "solution_mismatch":
        other = suite_command(s)
        r["solution_ref"] = other["solution_ref"]
    if case == "forged_ready":
        r["ready"] = True
    if case == "cap":
        r["planned_resources"]["max_tokens"] = 8193
    if case == "budget_type":
        r["planned_resources"]["max_actions"] = True
    if case == "owner":
        s.store.owner_id = new_id()
    if case == "profile":
        r["backend_intent"] = dict(kind="desired", family="native", profile_digest="no")
    if case == "desired":
        before = counts(s)
        r["backend_intent"] = dict(kind="desired", family="future-sandbox", profile_digest="a" * 64)
        a = q.create_request(r)
        assert (
            a["observation"]["backend"]["reason"] == "desired_backend_not_qualified"
            and a["observation"]["resource_admission"]["state"] == "not_evaluated"
        )
        after = counts(s)
        assert (
            after["tasks"] == before["tasks"]
            and after["action_ledger"] == before["action_ledger"]
            and after["grants"] == before["grants"]
            and after["metadata"] == before["metadata"]
        )
        return
    before = counts(s)
    with pytest.raises(PersonalError):
        q.create_request(r)
    assert counts(s) == before


@pytest.mark.asyncio
async def test_auth_api_raw_parser_and_capabilities(local):
    s, auth, _, app = local
    b = suite_command(s)
    client, h = await login(app, auth)
    url = "/personal/v1/solution-suites"
    assert (
        await app.test_client().post(url, headers={"Host": h["Host"], "Origin": h["Origin"]}, json=b)
    ).status_code == 401
    assert (await client.post(url, headers={**h, "X-CSRF-Token": "bad"}, json=b)).status_code == 403
    from spl.personal.workload_limits import current

    raw = json.dumps(b)
    request_bytes = current(s)["request_bytes"]
    over_budget = raw + " " * (request_bytes + 1 - len(raw.encode("utf-8")))
    assert len(over_budget.encode("utf-8")) == request_bytes + 1
    for broken in [
        '{"id":1,"id":2}',
        raw.replace('"unexpected": true', '"unexpected": NaN'),
        "[" * 1100 + "0" + "]" * 1100,
        over_budget,
    ]:
        before = counts(s)
        res = await client.post(url, headers={**h, "Content-Type": "application/json"}, data=broken)
        assert res.status_code in (400, 413) and counts(s) == before
    # Valid JSON above the former 64 KiB ceiling fits the saved request profile.
    res = await client.post(url, headers={**h, "Content-Type": "application/json"}, data=raw + " " * 70000)
    assert res.status_code == 200
    one = (await res.get_json())["data"]
    r = qualification(s, one)
    res = await client.post("/personal/v1/solution-qualification-requests", headers=h, json=r)
    assert res.status_code == 200
    before = counts(s)
    for p in [
        f"/solution-suites/{one['id']}/revisions/1",
        f"/solution-qualification-requests/{r['id']}",
        f"/solution-drafts/{b['solution_ref']['id']}/criteria",
    ]:
        assert (await client.get("/personal/v1" + p, headers=h)).status_code == 200
    assert counts(s) == before
    for action in ["run", "test", "approve", "promote", "generate", "retire", "export"]:
        res = await client.post(
            "/personal/v1/solution-drafts/" + b["solution_ref"]["id"] + "/" + action, headers=h, json={}
        )
        assert (await res.get_json())["error"]["code"] == (
            "invalid_schema" if action in {"approve", "retire"} else "runtime_unavailable"
        )


@pytest.mark.parametrize("fault_point", [None, 1, 3, "version"])
def test_previous_schema12_upgrade_atomic(tmp_path, fault_point):
    from hashlib import sha256
    from spl.personal.migrations import SCHEMA_VERSION

    fixtures = Path(__file__).parent / "fixtures"
    raw = (fixtures / "historical-schema12.sql").read_bytes()
    provenance = json.loads((fixtures / "historical-schema12-provenance.json").read_text())
    expected = json.loads((fixtures / "historical-schema12-expected.json").read_text())
    assert provenance["producer_sdk"] == "0.6.0.dev38" and provenance["schema_version"] == 12
    assert sha256(raw).hexdigest() == provenance["fixture_sha256"]
    assert sha256((fixtures / provenance["producer_file"]).read_bytes()).hexdigest() == provenance["producer_sha256"]
    # Frozen output of the genuine SHA-verified historical dev38 producer, not
    # current DDL with a rewritten version or removed future tables.
    home = tmp_path / "prior"
    home.mkdir(mode=0o700)
    ids = expected["ids"]
    with closing(sqlite3.connect(home / "personal.sqlite3")) as conn, conn:
        conn.executescript(raw.decode())
    (home / "personal.sqlite3").chmod(0o600)

    def read():
        with closing(sqlite3.connect(home / "personal.sqlite3")) as c:
            tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
            return c.execute("PRAGMA user_version").fetchone()[0], {
                t: c.execute("SELECT * FROM " + t + " ORDER BY rowid").fetchall()
                for t in tables
                if t != "sqlite_sequence"
            }

    before = read()
    assert (
        before[0] == 12
        and before[1]["tasks"]
        and len(before[1]["solution12_manifests"]) == 2
        and before[1]["solution12_commands"]
    )
    if fault_point is not None:
        n = [0]

        def fault(p):
            if p == "qualification12_migration_statement":
                n[0] += 1
            if (
                isinstance(fault_point, int) and p == "qualification12_migration_statement" and n[0] == fault_point
            ) or (fault_point == "version" and p == "qualification12_migration_before_version"):
                raise RuntimeError("owned migration fault")

        with pytest.raises(RuntimeError):
            PersonalStore(home, *ids, core_version_exists=lambda _: True, reserve_bytes=0, fault=fault)
        assert read() == before
    st = PersonalStore(home, *ids, core_version_exists=lambda _: True, reserve_bytes=0)
    assert st.task(expected["task"]["id"]) == expected["task"]
    st.close()
    after = read()
    assert after[0] == SCHEMA_VERSION
    assert all(after[1][t] == rows for t, rows in before[1].items())
    st = PersonalStore(home, *ids, core_version_exists=lambda _: True, reserve_bytes=0)
    st.close()
    assert read() == after


def test_direct_sdk_refuses_large_dictionary_before_traversal(local):
    s, _, _, _ = local
    b = suite_command(s)
    b["cases"][1]["input"] = {str(i): None for i in range(8193)}
    before = counts(s)
    with pytest.raises(PersonalError) as e:
        s.solution_qualification.save_suite(b)
    assert e.value.code == ErrorCode.INPUT_TOO_LARGE and counts(s) == before
