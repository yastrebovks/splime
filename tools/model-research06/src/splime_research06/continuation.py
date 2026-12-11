"""One closed v4 -> current implementation activation; no network authority.

The base PLAN/digest and old records stay immutable. Activation is an explicit,
locked SQLite transaction. An ordinary reopen never creates these tables or edits
implementation identities. This is not a general migration/version framework.
"""

from __future__ import annotations
from typing import Any, Callable, cast
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import stat
from .core import digest, encoded, read_regular, require
from .upstream_contract import (
    CONTRACT,
    CONTINUATION_RECORD_LIMIT,
    checked_plan,
    legacy_authorization,
    plan_hash,
    sha,
    verify_implementation,
    connection_credit,
)
from .freshness import POLICY, declared_expiry

BASE_IMPLEMENTATION_SHA256 = "5805903ced53b7d54a77f3125bcc5f3f50012bfb9287cc600901fabc977d1db5"
BASE_PLAN_DIGEST = "ce3cfa4a7d8692dc37803b17afa00babfa79109baf65514c18d9ada9cbd62605"
BASE_PLAN_FILE_SHA256 = "5acd41603ad179a024026f6c587592302ef16f0dafebee774202ec56c2d76435"
TABLES = dict(
    policy="rowid",
    resources="key",
    session_contract="rowid",
    stage_policy="rowid",
    authorizations="seq",
    observations="rowid",
    attempts="seq",
    owned_index="resource,name",
    stage_inputs="resource",
)


def _base(plan: dict[str, Any]) -> dict[str, Any]:
    checked_plan(plan, legacy=True)
    require(
        digest(encoded(plan["implementation"])) == BASE_IMPLEMENTATION_SHA256,
        "CONTINUATION_BASE_PAIR",
        blocked=True,
    )
    if plan["scope"] == "future-real":
        require(plan_hash(plan) == BASE_PLAN_DIGEST, "CONTINUATION_BASE_PLAN", blocked=True)
    return plan


def ledger_path(plan: dict[str, Any]) -> Path:
    return (
        Path(plan["store"])
        / "session"
        / ("research-" + digest(plan["operation"].encode())[:16])
        / "ledger.sqlite"
    )


def _node(path: Path, directory: bool) -> list[int]:
    s = path.lstat()
    require(
        not stat.S_ISLNK(s.st_mode)
        and s.st_uid == os.getuid()
        and (stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode) and s.st_nlink == 1),
        "CONTINUATION_IDENTITY",
        blocked=True,
    )
    return [s.st_dev, s.st_ino]


def identity(plan: dict[str, Any], host_root: Path, home: Path) -> dict[str, Any]:
    root = Path(plan["store"])
    ledger = ledger_path(plan)
    require(all(p.is_absolute() for p in (root, host_root, home)), "CONTINUATION_IDENTITY")
    roots = {
        k: _node(root / k if k != "root" else root, True) for k in ("root", "control", "session", "output")
    }
    require(
        root.stat().st_mode & 0o077 == 0 and ledger.parent.stat().st_mode & 0o077 == 0,
        "CONTINUATION_PERMISSIONS",
    )
    return dict(
        roots=roots,
        session_inode=_node(ledger.parent, True),
        ledger_inode=_node(ledger, False),
        io_lock=_node(root / "control/io.lock", False),
        owner_lock=_node(ledger.parent / "owner.lock", False),
        host_root=str(host_root),
        host_inode=_node(host_root, True),
        home=str(home),
        home_inode=_node(home, True),
    )


def _rows(db: sqlite3.Connection, table: str, limit: int | None = None) -> list[list[Any]]:
    sql = "SELECT * FROM " + table + " ORDER BY " + TABLES[table]
    return [
        list(x)
        for x in db.execute(
            sql + (" LIMIT ?" if limit is not None else ""), (limit,) if limit is not None else ()
        )
    ]


def _capture(db: sqlite3.Connection) -> tuple[dict[str, Any], dict[str, Any], str]:
    tables = {}
    for table in TABLES:
        rows = _rows(db, table)
        require(len(rows) <= 64, "CONTINUATION_BASE_BOUND")
        tables[table] = dict(count=len(rows), sha256=digest(encoded(rows)))
    raw = db.execute("SELECT state FROM runner WHERE id=1").fetchone()[0]
    state = json.loads(raw)
    policy = db.execute("SELECT budget,disk,debit FROM policy").fetchall()
    stage = db.execute("SELECT digest,work,replay FROM stage_policy").fetchall()
    require(len(policy) == len(stage) == 1, "CONTINUATION_BASE_SHAPE")
    return (
        dict(
            tables=tables,
            state_sha256=digest(raw.encode()),
            policy=list(policy[0]),
            stage_policy=list(stage[0]),
        ),
        state,
        raw,
    )


def _idle(state: dict[str, Any]) -> None:
    require(
        state.get("logical") == "completed"
        and not state.get("cancel_ack")
        and state.get("accounting_failure") is None,
        "CONTINUATION_NOT_IDLE",
        blocked=True,
    )
    require(
        all(p.get("state") == "ended" and p.get("settlement") == "closed_joined" for p in state["physical"]),
        "CONTINUATION_PHYSICAL_UNKNOWN",
        blocked=True,
    )


def _base_history(
    db: sqlite3.Connection, plan: dict[str, Any], state: dict[str, Any]
) -> list[dict[str, Any]]:
    require(
        state.get("runner_version") == "0.3.5"
        and state["operation"] == plan["operation"]
        and state["plan_digest"] == plan_hash(plan),
        "CONTINUATION_BASE_STATE",
        blocked=True,
    )
    _idle(state)
    require(
        db.execute("SELECT version FROM session_contract").fetchall() == [("staged-upstream/1",)]
        and db.execute("SELECT digest FROM stage_policy").fetchall() == [(plan_hash(plan),)],
        "CONTINUATION_SESSION_VERSION",
        blocked=True,
    )
    # This continuation supports precisely the accepted initial-discovery shape.
    count = len(plan["resources"])
    require(
        all(
            db.execute("SELECT count(*) FROM " + t).fetchone()[0] == count
            for t in ("authorizations", "observations", "attempts")
        )
        and all(
            not db.execute("SELECT 1 FROM " + t).fetchone()
            for t in ("resources", "stage_inputs", "owned_index")
        ),
        "CONTINUATION_BASE_SHAPE",
    )
    require(
        db.execute("SELECT debit FROM policy").fetchall() == [(count * connection_credit(),)]
        and db.execute("SELECT work,replay FROM stage_policy").fetchall() == [(count * 15, 0)]
        and len(state["physical"]) == count
        and state["connections"] == count
        and state.get("primary_failure") is None,
        "CONTINUATION_BASE_ACCOUNTING",
        blocked=True,
    )
    require(
        [x[0] for x in db.execute("SELECT seq FROM authorizations ORDER BY seq")] == list(range(1, count + 1))
        and [x[0] for x in db.execute("SELECT seq FROM attempts ORDER BY seq")] == list(range(1, count + 1)),
        "CONTINUATION_BASE_ORDER",
    )
    previous = None
    sources = []
    for seq, h, prev, raw in db.execute("SELECT * FROM authorizations ORDER BY seq"):
        rec = json.loads(raw)
        res = next((r for r in plan["resources"] if r["id"] == rec["resource"]), None)
        require(
            res is not None
            and prev == previous
            and digest(raw.encode()) == h
            and rec == legacy_authorization(plan, res, "headers", res["url"], approval=rec["approval"]),
            "CONTINUATION_OLD_GRANT_DRIFT",
        )
        previous = h
    for r in plan["resources"]:
        attempts = db.execute("SELECT seq,phase,target FROM attempts WHERE resource=?", (r["id"],)).fetchall()
        obs = [
            (h, json.loads(raw))
            for h, raw in db.execute("SELECT hash,record FROM observations")
            if json.loads(raw).get("resource") == r["id"]
        ]
        require(
            len(attempts) == len(obs) == 1 and attempts[0][1:] == ("headers", r["url"]),
            "CONTINUATION_BASE_SHAPE",
        )
        h, ob = obs[0]
        require(
            digest(encoded(ob)) == h
            and ob["phase"] == "headers"
            and ob["target"] == r["url"]
            and ob["status"] in (301, 302, 303, 307, 308)
            and ob["body_reads"] == 0,
            "CONTINUATION_OLD_OBSERVATION_DRIFT",
        )
        require(not declared_expiry(r["url"])["signed"], "REFRESH_ORIGINAL_SIGNED", blocked=True)
        sources.append(
            dict(
                resource=r["id"],
                revision=r["revision"],
                target=r["url"],
                prior_attempt=attempts[0][0],
                observation=h,
            )
        )
    return sources


def _implementation(value: dict[str, Any]) -> dict[str, str]:
    require(
        type(value) is dict
        and set(value) == {"research_payload", "sdk_payload", "research_wheel_sha256", "sdk_wheel_sha256"}
        and sha(value["research_wheel_sha256"])
        and sha(value["sdk_wheel_sha256"]),
        "CONTINUATION_IMPLEMENTATION",
    )
    return verify_implementation(dict(implementation=value))


def prepare(
    plan: dict[str, Any],
    implementation: dict[str, Any],
    host_root: Path,
    home: Path,
    *,
    historical_carry: int,
    base_file_sha256: str,
) -> dict[str, Any]:
    """Read-only draft. No Host object, payload, grants, lock creation or migration."""
    _base(plan)
    require(type(historical_carry) is int and historical_carry == 104448, "CONTINUATION_CARRY")
    require(sha(base_file_sha256), "CONTINUATION_BASE_FILE")
    if plan["scope"] == "future-real":
        require(base_file_sha256 == BASE_PLAN_FILE_SHA256, "CONTINUATION_BASE_FILE")
    _implementation(implementation)
    path = ledger_path(plan)
    require(
        not path.with_name("ledger.sqlite-journal").exists(), "CONTINUATION_RECOVERY_REQUIRED", blocked=True
    )
    before = read_regular(path, CONTRACT["ledger_cap"])
    db = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
    try:
        snapshot, state, _ = _capture(db)
        sources = _base_history(db, plan, state)
    finally:
        db.close()
    ident = identity(plan, host_root, home)
    require(
        state["roots"] == ident["roots"] and list(state["session_inode"]) == ident["session_inode"],
        "CONTINUATION_IDENTITY",
        blocked=True,
    )
    require(read_regular(path, CONTRACT["ledger_cap"]) == before, "CONTINUATION_SNAPSHOT_CHANGED")
    snapshot["ledger_sha256"] = digest(before)
    value = dict(
        version=1,
        kind="splime-discovery-continuation/1",
        status="DRAFT_NOT_APPROVED",
        base_plan_file_sha256=base_file_sha256,
        base_plan_canonical_sha256=digest(encoded(plan)),
        base_plan_digest=plan_hash(plan),
        base_implementation_sha256=BASE_IMPLEMENTATION_SHA256,
        operation=plan["operation"],
        store=plan["store"],
        identity=ident,
        snapshot=snapshot,
        implementation=implementation,
        contract=CONTRACT,
        historical_carry=historical_carry,
        refresh_sources=sources,
        freshness_policy=POLICY,
        network_authority=0,
    )
    value = json.loads(encoded(value))  # Never expose mutable module policy/implementation aliases.
    validate(plan, value)
    return cast(dict[str, Any], value)


def validate(plan: dict[str, Any], record: dict[str, Any]) -> str:
    _base(plan)
    keys = {
        "version",
        "kind",
        "status",
        "base_plan_file_sha256",
        "base_plan_canonical_sha256",
        "base_plan_digest",
        "base_implementation_sha256",
        "operation",
        "store",
        "identity",
        "snapshot",
        "implementation",
        "contract",
        "historical_carry",
        "refresh_sources",
        "freshness_policy",
        "network_authority",
    }
    require(
        type(record) is dict
        and set(record) == keys
        and type(record["version"]) is int
        and record["version"] == 1
        and record["kind"] == "splime-discovery-continuation/1",
        "CONTINUATION_VERSION",
        blocked=True,
    )
    require(
        record["status"] == "DRAFT_NOT_APPROVED"
        and record["network_authority"] == 0
        and type(record["historical_carry"]) is int
        and record["historical_carry"] == 104448
        and encoded(record["freshness_policy"]) == encoded(POLICY)
        and encoded(record["contract"]) == encoded(CONTRACT),
        "CONTINUATION_CONTRACT",
        blocked=True,
    )
    require(
        record["base_plan_digest"] == plan_hash(plan)
        and record["base_plan_canonical_sha256"] == digest(encoded(plan))
        and record["base_implementation_sha256"] == BASE_IMPLEMENTATION_SHA256
        and record["operation"] == plan["operation"]
        and record["store"] == plan["store"]
        and sha(record["base_plan_file_sha256"]),
        "CONTINUATION_BINDING",
        blocked=True,
    )
    if plan["scope"] == "future-real":
        require(record["base_plan_file_sha256"] == BASE_PLAN_FILE_SHA256, "CONTINUATION_BASE_FILE")
    require(len(encoded(record)) <= CONTINUATION_RECORD_LIMIT, "CONTINUATION_RECORD_BOUND")
    require(
        set(record["snapshot"]) == {"tables", "state_sha256", "policy", "stage_policy", "ledger_sha256"}
        and set(record["snapshot"]["tables"]) == set(TABLES),
        "CONTINUATION_SNAPSHOT",
    )
    require(
        sha(record["snapshot"]["state_sha256"])
        and sha(record["snapshot"]["ledger_sha256"])
        and record["snapshot"]["policy"][:2] == [plan["budget"], 37520017]
        and record["snapshot"]["stage_policy"][0] == plan_hash(plan),
        "CONTINUATION_SNAPSHOT",
    )
    require(
        type(record["refresh_sources"]) is list and len(record["refresh_sources"]) == len(plan["resources"]),
        "CONTINUATION_REFRESH_SOURCES",
    )
    for source, r in zip(record["refresh_sources"], plan["resources"]):
        require(
            set(source) == {"resource", "revision", "target", "prior_attempt", "observation"}
            and source["resource"] == r["id"]
            and source["revision"] == r["revision"]
            and source["target"] == r["url"]
            and type(source["prior_attempt"]) is int
            and source["prior_attempt"] > 0
            and sha(source["observation"]),
            "CONTINUATION_REFRESH_SOURCES",
        )
    _implementation(record["implementation"])
    return digest(encoded(record))


def activation_permission(record: dict[str, Any], approval: Any) -> dict[str, Any]:
    require(
        type(approval) is str and 1 <= len(approval) <= 256 and not approval.startswith("DRAFT"),
        "EXPLICIT_CONTINUATION_APPROVAL",
        blocked=True,
    )
    return dict(
        version=1,
        action="activate-continuation",
        continuation=digest(encoded(record)),
        approval=approval,
        network_authority=0,
    )


def _history(db: sqlite3.Connection, record: dict[str, Any], old_raw: str) -> dict[str, Any]:
    snap = record["snapshot"]
    old = json.loads(old_raw)
    require(digest(old_raw.encode()) == snap["state_sha256"], "CONTINUATION_ARCHIVE_DRIFT")
    for table, expected in snap["tables"].items():
        if table in ("policy", "stage_policy"):
            continue
        rows = _rows(db, table, expected["count"])
        require(
            len(rows) == expected["count"] and digest(encoded(rows)) == expected["sha256"],
            "CONTINUATION_HISTORY_DRIFT",
        )
    policy = list(db.execute("SELECT * FROM policy").fetchone())
    stage = list(db.execute("SELECT * FROM stage_policy").fetchone())
    require(
        policy[:2] == snap["policy"][:2]
        and policy[2] >= snap["policy"][2]
        and stage[0] == snap["stage_policy"][0]
        and stage[1] >= snap["stage_policy"][1]
        and stage[2] >= snap["stage_policy"][2],
        "CONTINUATION_CREDIT_DRIFT",
    )
    state = json.loads(db.execute("SELECT state FROM runner WHERE id=1").fetchone()[0])
    require(
        state["physical"][: len(old["physical"])] == old["physical"]
        and state["operation"] == old["operation"]
        and state["plan_digest"] == old["plan_digest"]
        and state["roots"] == old["roots"]
        and state["session_inode"] == old["session_inode"],
        "CONTINUATION_HISTORY_DRIFT",
    )
    return cast(dict[str, Any], state)


def active(plan: dict[str, Any], record: dict[str, Any]) -> str:
    """Read-only gate before Runner's ordinary reopen can write anything."""
    h = validate(plan, record)
    ident = identity(plan, Path(record["identity"]["host_root"]), Path(record["identity"]["home"]))
    require(ident == record["identity"], "CONTINUATION_IDENTITY", blocked=True)
    path = ledger_path(plan)
    require(
        not path.with_name("ledger.sqlite-journal").exists(), "CONTINUATION_RECOVERY_REQUIRED", blocked=True
    )
    db = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
    try:
        exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='continuations'"
        ).fetchone()
        require(exists is not None, "CONTINUATION_NOT_ACTIVATED", blocked=True)
        row = db.execute("SELECT hash,record,permission,old_state FROM continuations WHERE id=1").fetchone()
        require(
            row is not None and row[0] == h and row[1] == encoded(record).decode(),
            "CONTINUATION_ACTIVE_BINDING",
            blocked=True,
        )
        permission = json.loads(row[2])
        require(
            encoded(permission) == encoded(activation_permission(record, permission.get("approval"))),
            "CONTINUATION_PERMISSION_DRIFT",
        )
        state = _history(db, record, row[3])
        require(
            state["runner_version"] == CONTRACT["package"] and state.get("continuation") == h,
            "CONTINUATION_ACTIVE_BINDING",
            blocked=True,
        )
    finally:
        db.close()
    return h


def activate(
    plan: dict[str, Any],
    record: dict[str, Any],
    permission: dict[str, Any],
    host: Any,
    *,
    event: Callable[[str], None] = lambda _: None,
) -> dict[str, Any]:
    """Explicit atomic metadata activation only. Does not admit or execute payload."""
    h = validate(plan, record)
    require(
        encoded(permission) == encoded(activation_permission(record, permission.get("approval"))),
        "CONTINUATION_PERMISSION",
        blocked=True,
    )
    require(
        str(host.root) == record["identity"]["host_root"] and str(host.home) == record["identity"]["home"],
        "CONTINUATION_HOST_IDENTITY",
        blocked=True,
    )
    root = Path(plan["store"])
    path = ledger_path(plan)
    require(
        identity(plan, Path(record["identity"]["host_root"]), Path(record["identity"]["home"]))
        == record["identity"],
        "CONTINUATION_IDENTITY",
        blocked=True,
    )
    require(
        not path.with_name("ledger.sqlite-journal").exists(), "CONTINUATION_RECOVERY_REQUIRED", blocked=True
    )
    from spl.daemon.host_file_io import IOGuard, lookup

    guard = IOGuard(root / "control")
    owner = -1
    db = None
    try:
        require(guard.acquire(), "CONTINUATION_BUSY", blocked=True)
        owner = os.open(path.parent / "owner.lock", os.O_RDWR | os.O_NOFOLLOW)
        try:
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            require(False, "CONTINUATION_BUSY", blocked=True)
        require(
            identity(plan, Path(record["identity"]["host_root"]), Path(record["identity"]["home"]))
            == record["identity"],
            "CONTINUATION_IDENTITY",
            blocked=True,
        )
        require(
            [os.fstat(owner).st_dev, os.fstat(owner).st_ino] == record["identity"]["owner_lock"],
            "CONTINUATION_IDENTITY",
            blocked=True,
        )
        db = sqlite3.connect(path, timeout=0)
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='continuations'").fetchone():
            row = db.execute(
                "SELECT hash,record,permission,old_state FROM continuations WHERE id=1"
            ).fetchone()
            require(
                row is not None and row[:3] == (h, encoded(record).decode(), encoded(permission).decode()),
                "CONTINUATION_ACTIVE_BINDING",
                blocked=True,
            )
            current = _history(db, record, row[3])
            require(
                all(p.get("state") == "ended" for p in current["physical"])
                and current.get("accounting_failure") is None,
                "CONTINUATION_PHYSICAL_UNKNOWN",
                blocked=True,
            )
            return dict(status="ALREADY_ACTIVATED", continuation=h, network_authority=0)
        require(
            digest(read_regular(path, CONTRACT["ledger_cap"])) == record["snapshot"]["ledger_sha256"],
            "CONTINUATION_SNAPSHOT_DRIFT",
            blocked=True,
        )
        captured, state, old_raw = _capture(db)
        require(all(captured[k] == record["snapshot"][k] for k in captured), "CONTINUATION_SNAPSHOT_DRIFT")
        require(_base_history(db, plan, state) == record["refresh_sources"], "CONTINUATION_REFRESH_SOURCES")
        with host.transaction() as hostdb:
            own = []
            for row in hostdb.execute("SELECT key,state,owner FROM file_io"):
                if json.loads(row["owner"]).get("root") == str(root / "control"):
                    own.append(row)
            require(
                {row["key"] for row in own} == {p["key"] for p in state["physical"]}
                and all(row["state"] == "ended" for row in own),
                "CONTINUATION_HOST_UNKNOWN",
                blocked=True,
            )
        for p in state["physical"]:
            hold = lookup(host, guard, p["key"])
            require(
                hold is not None
                and hold["state"] == "ended"
                and hold["reason"] == "io_handles_closed_joined",
                "CONTINUATION_HOST_UNKNOWN",
                blocked=True,
            )
        db.execute("PRAGMA journal_mode=DELETE")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA max_page_count=" + str(CONTRACT["ledger_cap"] // 4096))
        db.execute("BEGIN IMMEDIATE")
        try:
            again, _, _ = _capture(db)
            require(again == captured, "CONTINUATION_SNAPSHOT_DRIFT")
            db.execute(
                "CREATE TABLE continuations (id INTEGER PRIMARY KEY CHECK(id=1),hash TEXT UNIQUE,record TEXT,permission TEXT,old_state TEXT)"
            )
            db.execute(
                "CREATE TABLE refresh_uses (resource TEXT PRIMARY KEY,continuation TEXT,grant_hash TEXT,attempt_seq INTEGER)"
            )
            db.execute(
                "CREATE TABLE request_times (attempt_seq INTEGER PRIMARY KEY,before TEXT,after TEXT,outcome TEXT)"
            )
            db.execute(
                "INSERT INTO continuations VALUES(1,?,?,?,?)",
                (h, encoded(record).decode(), encoded(permission).decode(), old_raw),
            )
            state.update(runner_version=CONTRACT["package"], continuation=h)
            db.execute("UPDATE runner SET state=? WHERE id=1", (encoded(state).decode(),))
            event("before-continuation-commit")
            db.commit()
        except BaseException:
            if db.in_transaction:
                db.rollback()
            raise
        event("after-continuation-commit")
        return dict(
            status="ACTIVATED_NO_NETWORK_AUTHORITY",
            continuation=h,
            historical_carry=record["historical_carry"],
            session_debit=record["snapshot"]["policy"][2],
            network_authority=0,
        )
    finally:
        if db is not None:
            db.close()
        if owner >= 0:
            os.close(owner)
        guard.close()
