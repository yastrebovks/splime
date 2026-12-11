"""Receipt-aware current accounting, distinct from immutable Task history.

Reads canonical Personal + Host SQLite only. No HostAuthority/Service opener,
controller epoch, payload, effect permission or imported JSON proof is exposed.
A historical END receipt explains a ZERO ledger transition, never a fresh END.
"""

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
import os
import sqlite3
import stat
from .database import decode
from .domain import DomainStore, TERMINAL
from .errors import ErrorCode, PersonalError
from .validation import digest, validate


def require(ok, code=ErrorCode.PROCESS_UNCERTAIN):
    if not ok:
        raise PersonalError(code)


@contextmanager
def reader(path):
    path = Path(path)
    require(path.is_absolute() and path == path.resolve(), ErrorCode.SCOPE_DENIED)
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1, ErrorCode.SCOPE_DENIED)
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.25)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        yield connection
    finally:
        connection.close()


class _ReadStore:
    """Existing pure domain primitives over an already-open read snapshot."""

    _task_row = staticmethod(DomainStore._task_row)
    _ledger_projection = staticmethod(DomainStore._ledger_projection)
    _holds = staticmethod(DomainStore._holds)
    _task = DomainStore._task

    def __init__(self, home, c):
        self.home = Path(home)
        row = c.execute("SELECT *FROM identity").fetchall()
        require(len(row) == 1, ErrorCode.IDENTITY_MISMATCH)
        self.installation_id, self.project_id, self.owner_id = (row[0][k] for k in ("installation", "project", "owner"))
        for value in (self.installation_id, self.project_id, self.owner_id):
            validate("personal_id", value)


def accounting(c, h, store, host, task_id):
    """One trusted projection source for API and offline cleanup consumers."""
    row = store._task_row(c, task_id)
    historical = validate("budget", decode(row["budget"]))
    projected = store._ledger_projection(c, task_id, dict(historical))
    operations = c.execute(
        "SELECT *FROM operations WHERE operation='terminal_zero_admission96' AND task_id=?", (task_id,)
    ).fetchall()
    receipts = []
    if operations:
        from .terminal_admission96 import TerminalAdmission96

        require(len(operations) == 1 and h is not None and host is not None, ErrorCode.PIN_MISSING)
        operation = operations[0]
        body = decode(operation["snapshot"])
        request = body["request"]
        require(
            type(request) is dict and set(request) == {"task_id", "action_key", "command_id", "expected_revision"},
            ErrorCode.INVALID_SCHEMA,
        )
        for key in ("task_id", "action_key", "command_id"):
            validate("personal_id", request[key])
        require(
            type(request["expected_revision"]) is int
            and request["expected_revision"] >= 1
            and request["task_id"] == task_id,
            ErrorCode.REVISION_CONFLICT,
        )
        require(
            operation["caller"] == store.owner_id
            and operation["key"] == operation["commit_id"] == request["command_id"]
            and operation["revision"] == 1
            and operation["observation"] == "known"
            and operation["reason"] == "zero_marker_late_END96"
            and operation["source_schedule"] is None
            and operation["source_revision"] is None,
            ErrorCode.PIN_MISSING,
        )
        events = c.execute(
            "SELECT *FROM operation_events WHERE caller=? AND operation='terminal_zero_admission96' AND key=?",
            (store.owner_id, request["command_id"]),
        ).fetchall()
        require(
            len(events) == 1
            and events[0]["revision"] == 1
            and events[0]["status"] == "accepted"
            and events[0]["commit_id"] == request["command_id"]
            and events[0]["reason"] == "zero_marker_late_END96",
            ErrorCode.PIN_MISSING,
        )
        authority = h.execute("SELECT *FROM authority WHERE id=1").fetchone()
        require(
            authority is not None
            and authority["authority_id"] == host.authority_id
            and authority["home"] == str(store.home),
            ErrorCode.IDENTITY_MISMATCH,
        )
        consumer = TerminalAdmission96(SimpleNamespace(store=store, host=host))
        result = consumer._lookup(c, request)
        require(result is not None)
        consumer._receipt_proof(h, request, result)
        require(projected == result["current_ledger_projection"] and historical == result["original_budget"])
        receipts.append(
            dict(
                command_id=request["command_id"],
                action_key=request["action_key"],
                receipt_digest=digest(result),
                host_proof_digest=digest(result["host_proof"]),
            )
        )
    else:
        # A changed ledger with no trusted explanation must never silently
        # become a current projection. Ordinary accounting remains exact.
        require(projected == historical)
    return dict(
        schema_version=1,
        task_id=task_id,
        historical_budget=historical,
        current_budget=projected,
        source="trusted_terminal_ZERO_late_receipt" if receipts else "canonical_Task_and_ledger",
        late_receipts=receipts,
        historical_receipt_is_current_physical_END=False,
        replay_permitted=False,
    )


def task(store, task_id):
    """Public typed Task: budget is current; persisted row/events are history."""
    with store.transaction() as c:
        row = store._task_row(c, task_id)
        late = c.execute(
            "SELECT 1 FROM operations WHERE operation='terminal_zero_admission96' AND task_id=?", (task_id,)
        ).fetchone()
        if not late:
            if row["state"] in TERMINAL:
                accounting(c, None, store, None, task_id)
            return store._task(c, task_id)
    host = getattr(store, "accounting_host97", None)
    require(host is not None, ErrorCode.PIN_MISSING)
    # Host READ snapshot before Personal writer: no reverse acquisition of a
    # Host writer, and no reconstruction of a controller just to read a receipt.
    with reader(host.root / "host.sqlite3") as h:
        h.execute("SELECT authority_id FROM authority WHERE id=1").fetchone()
        with store.transaction() as c:
            current = accounting(c, h, store, host, task_id)
            value = store._task(c, task_id)
            value["budget"] = current["current_budget"]
            return value


def view(store, task_id):
    host = getattr(store, "accounting_host97", None)
    if host is None:
        with store.transaction() as c:
            return accounting(c, None, store, None, task_id)
    with reader(host.root / "host.sqlite3") as h:
        h.execute("SELECT authority_id FROM authority WHERE id=1").fetchone()
        with store.transaction() as c:
            return accounting(c, h, store, host, task_id)


def canonical_snapshot(home, host_root, identity=None):
    """Supported receipt-aware offline snapshot, not caller-supplied proof."""
    home = Path(home)
    root = Path(host_root)
    with reader(root / "host.sqlite3") as h:
        authority = h.execute("SELECT *FROM authority WHERE id=1").fetchone()
        require(authority is not None, ErrorCode.IDENTITY_MISMATCH)
        host = SimpleNamespace(root=root, authority_id=authority["authority_id"])
        with reader(home / "personal.sqlite3") as c:
            store = _ReadStore(home, c)
            # A second installation can share the producer's Host during an
            # explicitly enrolled Solution campaign. Its immutable canonical
            # grant, never an arbitrary caller-supplied identity, binds the pair.
            if authority["home"] != str(home):
                bound = False
                for trial in h.execute("SELECT body,digest FROM qualification11_trials"):
                    body = decode(trial["body"])
                    if body.get("scope") != "SOLUTIONS85_FINITE_AUTHORIZATION_V1":
                        continue
                    pin = body.get("homes", {}).get(str(home))
                    if pin is None:
                        continue
                    require(
                        digest(body) == trial["digest"]
                        and body.get("authority_id") == host.authority_id
                        and body.get("root") == str(root),
                        ErrorCode.IDENTITY_MISMATCH,
                    )
                    require(
                        tuple(pin.get(k) for k in ("installation_id", "project_id", "owner_id"))
                        == (store.installation_id, store.project_id, store.owner_id),
                        ErrorCode.IDENTITY_MISMATCH,
                    )
                    bound = True
                require(bound, ErrorCode.IDENTITY_MISMATCH)
            if identity is not None:
                require(
                    tuple(identity[k] for k in ("installation_id", "project_id", "owner_id", "authority_id"))
                    == (store.installation_id, store.project_id, store.owner_id, host.authority_id),
                    ErrorCode.IDENTITY_MISMATCH,
                )
            tasks = [dict(r) for r in c.execute("SELECT *FROM tasks ORDER BY id")]
            current = {t["id"]: accounting(c, h, store, host, t["id"]) for t in tasks}
            return dict(
                home=str(home),
                host_root=str(root),
                tasks=tasks,
                ledger=[dict(r) for r in c.execute("SELECT *FROM action_ledger ORDER BY task_id,action_key")],
                holds=[dict(r) for r in c.execute("SELECT *FROM holds ORDER BY id")],
                accounting=current,
            )


def terminal_snapshot(home, host_root, identity=None):
    """Logical accounting gate ONLY; physical/controller/FileIO END is separate."""
    value = canonical_snapshot(home, host_root, identity)
    tasks = value["tasks"]
    ledger = value["ledger"]
    require(all(t["state"] in TERMINAL for t in tasks))
    require(not any(h["resolved"] != 1 for h in value["holds"]), ErrorCode.HOLD_ACTIVE)
    require(all(a["state"] in ("charged", "unknown") and a["task_id"] in value["accounting"] for a in ledger))
    for t in tasks:
        rows = [a for a in ledger if a["task_id"] == t["id"]]
        b = value["accounting"][t["id"]]["current_budget"]
        require(b["reserved_actions"] == 0 and b["used_actions"] == len(rows))
        for a in rows:
            require(
                (a["actual_tokens"] is None and a["actual_ms"] is None)
                if a["state"] == "unknown"
                else (
                    type(a["actual_tokens"]) is int
                    and type(a["actual_ms"]) is int
                    and 0 <= a["actual_tokens"] <= a["tokens"]
                    and 0 <= a["actual_ms"] <= a["active_ms"]
                )
            )
        require(
            b["charged_tokens"] == sum(a["actual_tokens"] if a["state"] == "charged" else a["tokens"] for a in rows)
            and b["active_ms"] == sum(a["actual_ms"] if a["state"] == "charged" else a["active_ms"] for a in rows)
        )
    return value
