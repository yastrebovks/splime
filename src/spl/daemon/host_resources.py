"""Opt-in, per-OS-owner durable admission. No imports launch a process or open a home."""

from __future__ import annotations

from contextlib import contextmanager
from importlib.resources import files
import json
import os
import re
from pathlib import Path
import sqlite3
import stat
from threading import RLock, local
import time
from typing import Any, Callable, Iterator

from jsonschema import Draft202012Validator
from spl.personal.errors import ErrorCode, PersonalError
from spl.personal.validation import digest, new_id
from spl.personal.dispatch_process import (
    alive,
    boot_identity,
    group_members,
    snapshot,
    publish,
    read_json,
    process_argv,
)
from spl.personal.launcher_ownership15 import canonical_start, same_start
from .host_telemetry import GIB, MIB, inventory


def _flock(fd: int, *, nonblocking: bool = False) -> None:
    try:
        import fcntl
    except ImportError as exc:
        raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE) from exc
    if nonblocking:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return
    deadline = time.monotonic() + 5
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError as exc:
            if time.monotonic() >= deadline:
                raise PersonalError(ErrorCode.STORAGE_BUSY) from exc
            time.sleep(0.01)


@contextmanager
def _mutex(lock: Any) -> Iterator[None]:
    if not lock.acquire(timeout=5):
        raise PersonalError(ErrorCode.STORAGE_BUSY)
    try:
        yield
    finally:
        lock.release()


SCHEMA = json.loads(files("spl.daemon").joinpath("host-v1.json").read_text())
LIVE = {"preparing", "reserved", "starting", "active", "quarantined", "draining"}
UNCERTAINTY = {
    "preparation_start_unwitnessed",
    "child_start_unwitnessed",
    "workload_start_unwitnessed",
    "v1_preparation_unknown",
    "legacy04_start_unknown",
}
MAX_ADMITTED = 32
_LOCKS: dict[str, RLock] = {}
_SHARED: dict[str, tuple[HostAuthority, int]] = {}
_SHARED_LOCK = RLock()


class HostAdmissionRefusal(PersonalError):
    """Compatible wait category with the exact immutable Host decision."""

    def __init__(self, receipt: dict[str, Any]):
        super().__init__(ErrorCode.RESOURCE_WAIT)
        self.admission_refusal = receipt


class StartBinding:
    """Existing start fence capability, plus bounded owned-preparation observations."""

    def __init__(self, bind: Callable, record: Callable):
        self.bind, self.record = bind, record

    def __call__(self, witness: dict[str, Any]) -> None:
        self.bind(witness)


def _infrastructure_owned(row: Any) -> bool:
    from .host_dependencies12 import owned

    return owned(row)


def _consumer(row: Any) -> dict:
    from .host_dependencies12 import decoded

    return decoded(row)


def _physical_binding(row: Any) -> dict[str, Any]:
    return {
        k: row[k]
        for k in ("key", "scope", "digest", "link", "controller", "prep", "process", "uncertainty", "no_start_proven")
    }


def validate(name: str, value: Any) -> dict[str, Any]:
    if not Draft202012Validator({"$ref": "#/$defs/" + name, "$defs": SCHEMA["$defs"]}).is_valid(value):
        raise PersonalError(ErrorCode.INVALID_SCHEMA)

    # JSON schema integral floats normalize elsewhere; this private trusted API uses strict integers.
    def check(item: Any) -> None:
        if isinstance(item, dict):
            for val in item.values():
                check(val)
        elif isinstance(item, list):
            for val in item:
                check(val)
        elif isinstance(item, float):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)

    if not name.endswith("_output"):
        check(value)
    try:
        encoded = json.dumps(value, allow_nan=False)
    except (ValueError, TypeError) as exc:
        raise PersonalError(ErrorCode.INVALID_SCHEMA) from exc
    return json.loads(encoded)  # type: ignore[no-any-return]


def tool_demand() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "resource_class": "tool",
        "resident_bytes": 0,
        "scratch_bytes": 0,
        "loading_bytes": 128 * MIB,
        "tool_bytes": 128 * MIB,
        "vram_bytes": 0,
        "cpu_millicores": 1000,
        "processes": 2,
        "disk_bytes": MIB,
        "required_enforcement": "admission_monitoring",
    }


def memory(demand: dict[str, Any]) -> int:
    return sum(demand[k] for k in ["resident_bytes", "scratch_bytes", "loading_bytes", "tool_bytes"])


def root_path() -> Path:
    override = os.environ.get("SPL_PERSONAL_HOST_ROOT")
    path = Path(override) if override else Path.home() / "Library/Application Support/SPLime/host-authority-v1"
    if not path.is_absolute() or path != path.resolve():
        raise PersonalError(ErrorCode.SCOPE_DENIED)
    return path


def safe_file(path: Path) -> int:
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid() or info.st_mode & 0o077:
        os.close(fd)
        raise PersonalError(ErrorCode.SCOPE_DENIED)
    return fd


def controller_session_identity(value: dict[str, Any]) -> tuple[str, str] | None:
    """Compare trusted controller bindings; this alone grants no live/END proof."""
    if "os_session" not in value:
        return ("legacy", value["boot"]) if "boot" in value else None
    from uuid import UUID

    try:
        old = value["os_session"]
        if (
            set(old) == {"provider", "session_uuid", "legacy_boot_sha256"}
            and old["provider"] in {"darwin-kern.bootsessionuuid-v1", "linux-proc-boot-id-v1"}
            and str(UUID(old["session_uuid"])) == old["session_uuid"]
            and UUID(old["session_uuid"]).int
            and old["legacy_boot_sha256"] == value["boot"]
            and isinstance(value["boot"], str)
            and re.fullmatch(r"[0-9a-f]{64}", value["boot"])
        ):
            return old["provider"], old["session_uuid"]
    except (KeyError, TypeError, ValueError, AttributeError):
        pass
    return None


def controller_identity() -> dict[str, Any]:
    from spl.personal.os_session import session_witness

    value = snapshot(os.getpid())
    if value is None:
        raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
    session = session_witness()
    return {**value, "boot": session["legacy_boot_sha256"], "os_session": session}


def controller_live(value: dict[str, Any]) -> bool:
    current = snapshot(value["pid"])
    exact_process = bool(
        current
        and not current["state"].startswith("Z")
        and all(current[k] == value[k] for k in ["start", "command", "pgid"])
    )
    if not exact_process:
        return False
    if "os_session" not in value:
        # Existing owners retain their conservative legacy semantics. Never
        # repair an old witness or infer a new session from its live PID.
        return boot_identity() == value["boot"]
    from spl.personal.os_session import session_witness

    try:
        now = session_witness()
        old_session = controller_session_identity(value)
        return old_session is not None and old_session == controller_session_identity(
            {"boot": now["legacy_boot_sha256"], "os_session": now}
        )
    except (KeyError, TypeError, ValueError, AttributeError, PersonalError):
        return False


def ended(value: dict[str, Any]) -> bool:
    """A mismatching live/reused leader is not authority to kill, adopt, or release it."""
    if process_argv(value, legacy_run_path=True) is None:
        return False
    current = snapshot(value["pid"])
    if current and not current["state"].startswith("Z"):
        return False
    return not any(not row["state"].startswith("Z") for row in group_members(value["pgid"]))


class HostAccess:
    def __init__(
        self, root: Path, authority_id: str, epoch: int, *, sample: Callable[[Path], dict[str, Any]] = inventory
    ):
        self.root, self.authority_id, self.epoch, self.sample = root, authority_id, epoch, sample
        self.lock = _LOCKS.setdefault(str(root), RLock())
        self.scope = ""
        self._profile_fence = local()

    @contextmanager
    def transaction(self, *, current: bool = True) -> Iterator[sqlite3.Connection]:
        with _mutex(self.lock):
            fd = safe_file(self.root / "gate.lock")
            try:
                _flock(fd)
            except BaseException:
                os.close(fd)
                raise
            try:
                conn = sqlite3.connect(self.root / "host.sqlite3", timeout=5, isolation_level=None)
            except BaseException:
                os.close(fd)
                raise
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA synchronous=FULL")
                conn.execute("BEGIN IMMEDIATE")
                if current:
                    self._current(conn)
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            finally:
                conn.close()
                os.close(fd)

    def _current(self, conn: sqlite3.Connection) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM authority WHERE id=1").fetchone()
        if (
            row is None
            or row["authority_id"] != self.authority_id
            or row["epoch"] != self.epoch
            or not row["active"]
            or not controller_live(json.loads(row["owner"]))
        ):
            raise PersonalError(ErrorCode.HOST_AUTHORITY_CONFLICT)
        return dict(row)

    def binding(self) -> dict[str, Any]:
        return {"root": str(self.root), "authority_id": self.authority_id, "epoch": self.epoch}

    def execution_profile(self) -> dict[str, Any]:
        from .resource_modes import current

        # A start callback already holds the exact same gate.lock. Read the
        # immutable profile captured under that fence, without a second flock.
        pinned = getattr(self._profile_fence, "profile", None)
        if pinned is not None:
            return json.loads(json.dumps(pinned))
        # Provisional readback must not invert Personal SQL -> Host gate against
        # the final Host gate -> Personal SQL GO check. It grants no launch.
        conn = sqlite3.connect(
            (self.root / "host.sqlite3").as_uri() + "?mode=ro", uri=True, timeout=5, isolation_level=None
        )
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("BEGIN")
            self._current(conn)
            return current(self, conn)
        except sqlite3.Error as exc:
            raise PersonalError(ErrorCode.STORAGE_IO) from exc
        finally:
            conn.rollback()
            conn.close()

    def select_execution_profile(self, body: dict[str, Any]) -> dict[str, Any]:
        from .resource_modes import select

        return select(self, body)

    def require_boundary(self, kind: str, *, always: bool = False, _control14: Any = None) -> None:
        from spl.personal.restore15 import pending as restore_pending

        home = getattr(self, "home", None)
        if (
            home is not None
            and (
                any((home / name).exists() for name in ("maintenance15.json", "moved15.json")) or restore_pending(home)
            )
            and _control14 is None
        ):
            raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
        # The install plan describes the selected parent+MCP mode. Individual
        # IO/small inference paths still use their real demand in _totals;
        # a static full-mode estimate must not replace ordinary admission.
        from .resource_boundary import require_launch

        require_launch(self, kind, always=always, _control14=_control14)

    def policy(self) -> dict[str, Any]:
        with self.transaction() as conn:
            return self._policy(conn)

    def _policy(self, conn: sqlite3.Connection) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM policy WHERE id=1").fetchone()
        return validate(
            "policy_output",
            {
                "schema_version": 1,
                "revision": row["revision"],
                "limits": json.loads(row["limits"]),
                "profile": "native-small-trusted-v1",
                "last_operation_id": row["operation_id"],
            },
        )

    def lifecycle(self) -> dict[str, Any]:
        with self.transaction() as conn:
            return self._lifecycle(conn)

    def _lifecycle(self, conn: sqlite3.Connection) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM lifecycle WHERE id=1").fetchone()
        actions = [
            {"allocation_id": r["key"], "state": r["state"]}
            for r in conn.execute(
                "SELECT key,state FROM allocations WHERE state IN ('starting','active','quarantined','draining') ORDER BY seq"
            )
        ]
        unresolved = any(r["state"] == "quarantined" for r in actions)
        preparing = [
            {
                "allocation_id": r["key"],
                "state": "ready"
                if r["process"]
                else "preparing"
                if r["prep"] or r["state"] == "preparing"
                else "admitted",
            }
            for r in conn.execute(
                "SELECT key,state,process,prep FROM allocations WHERE state IN ('reserved','preparing') "
                "AND NOT(state='reserved' AND no_start_proven=1 AND uncertainty IS NULL "
                "AND process IS NULL AND prep IS NULL AND "
                "(SELECT enabled=0 OR paused=1 FROM lifecycle WHERE id=1)) ORDER BY seq"
            )
        ]
        unresolved = unresolved or bool(
            conn.execute("SELECT 1 FROM allocations WHERE state='preparing' AND prep IS NULL LIMIT 1").fetchone()
        )
        unresolved = unresolved or bool(
            conn.execute("SELECT 1 FROM allocations WHERE uncertainty IS NOT NULL LIMIT 1").fetchone()
        )
        return validate(
            "lifecycle_output",
            {
                "schema_version": 1,
                "revision": row["revision"],
                "execution_enabled": bool(row["enabled"]),
                "queue_paused": bool(row["paused"]),
                "epoch": row["epoch"],
                "already_starting_running": actions,
                "preparing_actions": preparing,
                "barrier": "unknown" if unresolved else "acknowledged",
                "drain": "draining"
                if (actions or preparing) and not row["enabled"]
                else "stopped"
                if not row["enabled"]
                else "enabled",
                "last_operation_id": row["operation_id"],
            },
        )

    def operation(self, operation_id: str) -> dict[str, Any]:
        if not isinstance(operation_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", operation_id):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        with self.transaction() as conn:
            row = conn.execute("SELECT result FROM operations WHERE key=?", (operation_id,)).fetchone()
            if row is None:
                raise PersonalError(ErrorCode.RECEIPT_PENDING)
            return validate("operation_output", json.loads(row[0]))

    def mutate(self, kind: str, body: dict[str, Any]) -> dict[str, Any]:
        body = validate("policy_mutation" if kind == "policy" else "lifecycle_mutation", body)
        hashed = digest({"kind": kind, "body": body})
        sample = self.sample(self.root)
        with self.transaction() as conn:
            old_op = conn.execute("SELECT * FROM operations WHERE key=?", (body["operation_id"],)).fetchone()
            if old_op:
                if old_op["digest"] != hashed:
                    raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
                return validate("operation_output", json.loads(old_op["result"]))
            old = self._policy(conn) if kind == "policy" else self._lifecycle(conn)
            if old["revision"] != body["expected_revision"]:
                raise PersonalError(ErrorCode.REVISION_CONFLICT, current_revision=old["revision"])
            if kind == "policy":
                limits = body["limits"]
                hw = sample["hardware"]
                physical = hw["physical_memory_bytes"]
                disk = sample["readings"]["disk_total"]["value"]
                if physical is None or hw["logical_cpus"] is None or disk is None:
                    raise PersonalError(ErrorCode.TELEMETRY_STALE)
                # Model preferences account for the existing 100 mCPU staging
                # owner, including when threads are later lowered. This bounded
                # soft allowance is absent from generic legacy policies.
                cpu_allowance = 100 if "model_cpu_threads" in limits else 0
                if (
                    limits["os_reserve_bytes"] >= physical
                    or limits["memory_cap_bytes"] > physical - limits["os_reserve_bytes"]
                    or limits["cpu_millicores"] > hw["logical_cpus"] * 1000 + cpu_allowance
                    or limits["disk_reserve_bytes"] > disk
                    or limits.get("model_cpu_threads", 1) > hw["logical_cpus"]
                ):
                    raise PersonalError(ErrorCode.INVALID_SCHEMA)
                conn.execute(
                    "UPDATE policy SET revision=revision+1,limits=?,operation_id=? WHERE id=1",
                    (json.dumps(limits), body["operation_id"]),
                )
                result = self._policy(conn)
            else:
                if body["action"] == "start":
                    from spl.personal.restore15 import pending as restore_pending

                    home = getattr(self, "home", None)
                    if home is not None and (
                        any((home / name).exists() for name in ("maintenance15.json", "moved15.json"))
                        or restore_pending(home)
                    ):
                        raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
                field, value = {
                    "pause": ("paused", 1),
                    "resume": ("paused", 0),
                    "stop": ("enabled", 0),
                    "start": ("enabled", 1),
                }[body["action"]]
                conn.execute(
                    f"UPDATE lifecycle SET revision=revision+1,epoch=epoch+1,{field}=?,operation_id=? WHERE id=1",
                    (value, body["operation_id"]),
                )
                if body["action"] in {"pause", "stop"}:
                    # Retain already-admitted capacity. Re-entering FIFO here
                    # could overflow its32 slots and cannot be allowed to fail
                    # a lifecycle stop. No Popen can cross this closed gate.
                    conn.execute(
                        "UPDATE allocations SET reason='start_gate_closed' WHERE state='reserved' "
                        "AND no_start_proven=1 AND uncertainty IS NULL AND process IS NULL AND prep IS NULL"
                    )
                result = self._lifecycle(conn)
            receipt = {"schema_version": 1, "operation_id": body["operation_id"], "kind": kind, "result": result}
            conn.execute("INSERT INTO operations VALUES(?,?,?)", (body["operation_id"], hashed, json.dumps(receipt)))
            return validate("operation_output", receipt)

    def _totals(
        self,
        conn: sqlite3.Connection,
        *,
        exclude_key: str | None = None,
        replacement_demand: dict[str, Any] | None = None,
        allocation_keys: list[str] | None = None,
    ) -> dict[str, int]:
        """Separate logical reservations from unique, positively identified RSS.

        Overlapping physical members connect allocations into one component.
        max(sum reservations, unique RSS) is charged per component; unrelated
        processes remain additive. Replacement retains the own physical witness.
        """
        total = {
            k: 0
            for k in (
                "reserved_memory_bytes",
                "observed_owned_bytes",
                "committed_memory_bytes",
                "cpu_millicores",
                "processes",
                "disk_bytes",
                "unknown_observation_allocations",
            )
        }
        records = []
        physical: dict[int, set[tuple[str, int, str]]] = {}
        groups: dict[tuple[str, int, str], set[int]] = {}
        replaced = False
        for row in conn.execute(
            "SELECT * FROM allocations WHERE state IN ('reserved','preparing','starting','active','quarantined','draining')"
        ):
            if allocation_keys is not None and row["key"] not in allocation_keys and row["key"] != exclude_key:
                continue
            demand = json.loads(row["demand"])
            if row["key"] == exclude_key and replacement_demand is not None:
                demand, replaced = replacement_demand, True
            from .host_nested81 import projection as nested_projection, remote_observed

            nested = nested_projection(self, conn, row, demand, allocation_keys)
            if nested is not None:
                records.append({"demand": nested, "known": remote_observed(conn, row), "tokens": set()})
                continue
            witnesses = [json.loads(row[k]) for k in ("prep", "process") if row[k]]
            known = bool(row["no_start_proven"]) and not witnesses
            tokens: set[tuple[str, int, str]] = set()
            if witnesses:
                known = True
                for witness in witnesses:
                    if alive(witness):
                        # The existing census producer has pid/ppid/pgid/state,
                        # not lstart. Enrich only its owned group members and
                        # revalidate membership; never infer a birth identity.
                        members = []
                        for member in group_members(witness["pgid"]):
                            if member["state"].startswith("Z"):
                                continue
                            current = snapshot(member["pid"])
                            if not current or current["pgid"] != witness["pgid"] or current["state"].startswith("Z"):
                                known = False
                                continue
                            members.append(current)
                        if not any(
                            m["pid"] == witness["pid"] and same_start(m.get("start"), witness["start"]) for m in members
                        ):
                            known = False
                        for member in members:
                            if not isinstance(member.get("start"), str):
                                known = False
                                continue
                            token = (
                                witness["boot"],
                                member["pid"],
                                canonical_start(member["start"]) or member["start"],
                            )
                            physical.setdefault(member["pid"], set()).add(token)
                            tokens.add(token)
                            groups.setdefault(token, set()).add(witness["pgid"])
                    elif not ended(witness):
                        known = False
            records.append({"demand": demand, "known": known and row["uncertainty"] is None, "tokens": tokens})
        if allocation_keys is None:
            authority = conn.execute("SELECT home,owner,active FROM authority WHERE id=1").fetchone()
            if authority and authority["active"] and (Path(authority["home"]) / "deployment15.json").exists():
                # Installed control is part of this same aggregate admission,
                # not a second scheduler or an uncharged background process.
                demand = dict(
                    resident_bytes=192 * MIB,
                    scratch_bytes=0,
                    loading_bytes=0,
                    tool_bytes=0,
                    cpu_millicores=250,
                    processes=1,
                    disk_bytes=0,
                )
                owner = json.loads(authority["owner"])
                known = controller_live(owner)
                tokens = set()
                if known:
                    token = (owner["boot"], owner["pid"], canonical_start(owner["start"]) or owner["start"])
                    tokens.add(token)
                    physical.setdefault(owner["pid"], set()).add(token)
                    groups.setdefault(token, set()).add(owner["pgid"])
                from spl.personal.launcher_ownership15 import observe

                launcher, launcher_known = observe(Path(authority["home"]))
                records.append(dict(demand=demand, known=known, tokens=tokens))
                launcher_tokens = set()
                for witness in launcher:
                    token = (witness["boot"], witness["pid"], canonical_start(witness["start"]) or witness["start"])
                    launcher_tokens.add(token)
                    if launcher_known:
                        physical.setdefault(witness["pid"], set()).add(token)
                        groups.setdefault(token, set()).add(witness["pgid"])
                # Reserve one UI even before first native launch; extra live or
                # uncertain carriers remain additive. A serialized manager,
                # shell and RPC get an always-present separate phase reserve.
                count = max(1, len(launcher))
                records.append(
                    dict(
                        demand=dict(
                            resident_bytes=128 * MIB * count,
                            scratch_bytes=0,
                            loading_bytes=0,
                            tool_bytes=0,
                            cpu_millicores=100 * count,
                            processes=count,
                            disk_bytes=0,
                        ),
                        known=launcher_known,
                        tokens=launcher_tokens,
                    )
                )
                records.append(
                    dict(
                        demand=dict(
                            resident_bytes=256 * MIB,
                            scratch_bytes=0,
                            loading_bytes=0,
                            tool_bytes=0,
                            cpu_millicores=200,
                            processes=3,
                            disk_bytes=0,
                        ),
                        known=True,
                        tokens=set(),
                    )
                )
        # Each positively identified PID is measured once across all allocations.
        observed: dict[tuple[str, int, str], int] = {}
        from .host_telemetry import command

        for pid, identities in physical.items():
            if len(identities) != 1:
                continue  # Contradictory reuse/census is unknown, never an alias discount.
            token = next(iter(identities))
            before = snapshot(pid)
            raw = command(["/bin/ps", "-p", str(pid), "-o", "rss="])
            after = snapshot(pid)
            if (
                before
                and after
                and same_start(before["start"], after["start"])
                and same_start(before["start"], token[2])
                and groups[token] == {before["pgid"]} == {after["pgid"]}
                and not before["state"].startswith("Z")
                and not after["state"].startswith("Z")
                and raw
                and raw.strip().isdigit()
            ):
                observed[token] = int(raw.strip()) * 1024
        parents = list(range(len(records)))

        def find(index: int) -> int:
            while parents[index] != index:
                parents[index] = parents[parents[index]]
                index = parents[index]
            return index

        owners: dict[tuple[str, int, str], int] = {}
        for index, record in enumerate(records):
            for token in record["tokens"]:
                if token in owners:
                    parents[find(index)] = find(owners[token])
                owners[token] = index
        components: dict[int, dict[str, Any]] = {}
        for index, record in enumerate(records):
            demand = record["demand"]
            reserved = memory(demand)
            total["reserved_memory_bytes"] += reserved
            if not record["known"] or any(token not in observed for token in record["tokens"]):
                total["unknown_observation_allocations"] += 1
            for key in ("cpu_millicores", "processes", "disk_bytes"):
                total[key] += demand[key]
            component = components.setdefault(find(index), {"reserved": 0, "tokens": set()})
            component["reserved"] += reserved
            component["tokens"].update(record["tokens"])
        for component in components.values():
            rss = sum(observed.get(token, 0) for token in component["tokens"])
            total["observed_owned_bytes"] += rss
            total["committed_memory_bytes"] += max(component["reserved"], rss)
        if replacement_demand is not None and not replaced:
            queued = conn.execute("SELECT * FROM allocations WHERE key=?", (exclude_key or "",)).fetchone()
            if queued is not None:
                from .host_nested81 import projection as nested_projection

                replacement_demand = (
                    nested_projection(self, conn, queued, replacement_demand, allocation_keys) or replacement_demand
                )
            reserved = memory(replacement_demand)
            total["reserved_memory_bytes"] += reserved
            total["committed_memory_bytes"] += reserved
            for key in ("cpu_millicores", "processes", "disk_bytes"):
                total[key] += replacement_demand[key]
        from .host_file_io import totals as file_io_totals

        for key, value in file_io_totals(conn).items():
            total[key] += value
        return total

    def _availability(
        self,
        conn: sqlite3.Connection,
        demand: dict[str, Any],
        sample: dict[str, Any],
        *,
        exclude_key: str | None = None,
        decision: dict[str, Any] | None = None,
    ) -> str | None:
        assessed_at = time.time()
        limits = self._policy(conn)
        totals = self._totals(conn, exclude_key=exclude_key, replacement_demand=demand)
        admitted = conn.execute(
            "SELECT count(*) FROM allocations WHERE state IN ('reserved','preparing','starting','active','quarantined','draining') AND key<>?",
            (exclude_key or "",),
        ).fetchone()[0]
        admitted += conn.execute("SELECT count(*) FROM file_io WHERE state!='ended'").fetchone()[0]
        own = conn.execute("SELECT state FROM allocations WHERE key=?", (exclude_key or "",)).fetchone()
        used = {
            "assessed_at": assessed_at,
            "sampled_at": sample["sampled_at"],
            "available_memory_bytes": sample["readings"]["available_memory"]["value"],
            "physical_memory_bytes": sample["hardware"]["physical_memory_bytes"],
            "disk_free_bytes": sample["readings"]["disk_free"]["value"],
            "disk_total_bytes": sample["readings"]["disk_total"]["value"],
        }
        if decision is not None:
            decision.update(
                totals=totals,
                readings=used,
                policy=limits,
                demand=demand,
                exclude_key=exclude_key,
                admitted_other_allocations=admitted,
            )
        reason = None
        available, physical, disk, disk_total = (
            used[k] for k in ("available_memory_bytes", "physical_memory_bytes", "disk_free_bytes", "disk_total_bytes")
        )
        if demand["required_enforcement"] != "admission_monitoring":
            reason = "enforcement_unavailable"
        elif admitted >= MAX_ADMITTED and not (own and own["state"] in LIVE):
            reason = "admitted_capacity"
        elif demand["vram_bytes"] and sample["hardware"]["unified_memory"] is not False:
            reason = "unified_vram_must_not_duplicate_ram"
        elif demand["vram_bytes"]:
            reason = "accelerator_unavailable"
        elif not 0 <= time.time() - sample["sampled_at"] <= 5:
            reason = "telemetry_stale"
        elif totals["unknown_observation_allocations"]:
            reason = "telemetry_unknown"
        elif (
            type(available) is not int
            or type(physical) is not int
            or not 0 <= available <= physical
            or physical <= 0
            or type(disk) is not int
            or type(disk_total) is not int
            or not 0 <= disk <= disk_total
        ):
            reason = "telemetry_unknown"
        elif totals["committed_memory_bytes"] > limits["limits"]["memory_cap_bytes"]:
            reason = "configured_memory_cap"
        elif totals["committed_memory_bytes"] > max(
            0, available + totals["observed_owned_bytes"] - limits["limits"]["os_reserve_bytes"]
        ):
            reason = "external_memory_headroom"
        elif totals["disk_bytes"] > max(0, disk - limits["limits"]["disk_reserve_bytes"]):
            reason = "disk_reserve"
        else:
            for key in ("cpu_millicores", "processes"):
                if totals[key] > limits["limits"][key]:
                    reason = "configured_" + key
                    break
        # File-I/O and other existing callers also cross the same current
        # parent/workload fence; model association is checked by request/start.
        from . import admission11

        if reason is None:
            _, pending = admission11.policy(conn)
            reason = pending
            for label, cap, _ in admission11.caps(self, conn, dict(role="tool", model=None)):
                if any(totals[field] > limit for field, limit in cap.items()):
                    reason = reason or "group_" + label + "_cap"
                    break
        if decision is not None:
            decision["reason"] = reason
        return reason

    def _refusal(
        self,
        conn: sqlite3.Connection,
        key: str,
        stage: str,
        reason: str,
        decision: dict[str, Any],
        lifecycle: dict[str, Any],
    ) -> dict[str, Any]:
        row = conn.execute("SELECT scope FROM allocations WHERE key=?", (key,)).fetchone()
        receipt = {
            "schema_version": 1,
            "receipt_id": new_id(),
            "allocation_id": key,
            "authority_id": self.authority_id,
            "epoch": self.epoch,
            "scope": row[0] if row else None,
            "stage": stage,
            **decision,
            "reason": reason,
            "lifecycle": lifecycle,
        }
        body = json.dumps(receipt, allow_nan=False)
        if len(body.encode()) > 16384:
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        conn.execute("INSERT INTO admission_refusals VALUES(?,?,?)", (receipt["receipt_id"], key, body))
        return receipt

    def admission_refusals(self, key: str | None = None) -> list[dict[str, Any]]:
        with self.transaction() as conn:
            return [
                json.loads(row[0])
                for row in conn.execute(
                    "SELECT body FROM admission_refusals WHERE (? IS NULL OR allocation=?) ORDER BY rowid", (key, key)
                )
            ]

    def resources(self) -> dict[str, Any]:
        sample = self.sample(self.root)
        with self.transaction() as conn:
            totals = self._totals(conn)
            policy = self._policy(conn)
            age = time.time() - sample["sampled_at"]
            totals["observed_owned_lower_bound_bytes"] = totals["observed_owned_bytes"]
            if totals["unknown_observation_allocations"]:
                totals["observed_owned_bytes"] = None  # type: ignore[assignment]
            disk_free = sample["readings"]["disk_free"]["value"]
            disk_over = disk_free is not None and totals["disk_bytes"] > max(
                0, disk_free - policy["limits"]["disk_reserve_bytes"]
            )
            return validate(
                "resources_output",
                {
                    "schema_version": 1,
                    "policy": policy,
                    "inventory": sample,
                    "age_seconds": max(0, age),
                    "sample_state": "fresh" if 0 <= age <= 5 else "stale",
                    "usage": totals,
                    "over_limit": disk_over
                    or totals["committed_memory_bytes"] > policy["limits"]["memory_cap_bytes"]
                    or any(totals[k] > policy["limits"][k] for k in ["cpu_millicores", "processes"]),
                    "lifecycle": self._lifecycle(conn),
                    "waiting": [
                        {"allocation_id": row["key"], "reason": row["reason"], "wait_deadline": row["wait_deadline"]}
                        for row in conn.execute(
                            "SELECT key,reason,wait_deadline FROM allocations WHERE state='queued' ORDER BY seq"
                        )
                    ],
                    "enforcement_grade": "admission_monitoring",
                    "physical_lease_is_not_effect_hold": True,
                    "admission11": __import__("spl.daemon.admission11", fromlist=["status"]).status(self, conn),
                    "last_admission_refusal": next(
                        (
                            json.loads(r[0])
                            for r in conn.execute("SELECT body FROM admission_refusals ORDER BY rowid DESC LIMIT 1")
                        ),
                        None,
                    ),
                },
            )

    def request(
        self,
        scope: str,
        key: str,
        demand: dict[str, Any],
        *,
        consumer: dict[str, Any] | None = None,
        wait_seconds: int = 30,
        renew: bool = False,
        scheduling: dict[str, Any] | None = None,
        _control14: Any = None,
    ) -> dict[str, Any]:
        demand = validate("demand", demand)
        control14 = False
        if _control14 is not None:
            from spl.personal.mcp_resources14 import control_permitted

            control14 = control_permitted(self, _control14, scope, key, demand, consumer)
            if not control14:
                raise PersonalError(ErrorCode.SCOPE_DENIED)
        self.require_boundary("request", _control14=(_control14, scope, key, demand, consumer) if control14 else None)
        if (
            not isinstance(scope, str)
            or not 1 <= len(scope) <= 200
            or not isinstance(key, str)
            or not 1 <= len(key) <= 200
            or type(wait_seconds) is not int
            or not 1 <= wait_seconds <= 30
        ):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        if demand["required_enforcement"] != "admission_monitoring":
            raise PersonalError(ErrorCode.ENFORCEMENT_UNAVAILABLE)
        from . import admission11
        from .host_dependencies12 import consumer as checked_consumer

        checked_consumer(consumer)  # validate without rewriting null in immutable identity
        meta = admission11.metadata(consumer, scheduling, wait_seconds)
        meta["scope"] = scope
        demand_role = {"model_residency": "residency", "request_scratch": "request", "loading": "residency"}.get(
            demand["resource_class"]
        )
        if demand_role:
            if scheduling is not None and scheduling.get("role", demand_role) != demand_role:
                raise PersonalError(ErrorCode.INVALID_SCHEMA)
            meta["role"] = demand_role
        sample = self.sample(self.root)
        if demand["vram_bytes"]:
            raise PersonalError(
                ErrorCode.INVALID_SCHEMA
                if sample["hardware"]["unified_memory"] is not False
                else ErrorCode.RUNTIME_UNAVAILABLE
            )
        identity = {"scope": scope, "key": key, "demand": demand, "consumer": consumer}
        if scheduling is not None:
            identity["scheduling11"] = scheduling
        hashed = digest(identity)
        with self.transaction() as conn:
            admission11.expire_waits(conn, exclude=key)
            from .qualification11 import attach

            attach(self, conn, meta, consumer)
            dependency = admission11.dependency(self, conn)
            if dependency is not None and (consumer or {}).get("kind") in ("xerj_lexical09", "model07", "inference07"):
                meta["dependency11"] = dependency
            row = conn.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
            if row:
                if row["digest"] != hashed:
                    raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
                if row["admission11"] is not None:
                    meta = admission11.decode(row)
                    # Renew cannot erase the age/deadline of a stage11 intent.
                    renew = False
                if row["state"] != "queued" and not (row["state"] == "expired" and renew):
                    return dict(row)
                if row["wait_deadline"] < time.time() and not renew:
                    admission11.finish_wait(conn, key, row["wait_deadline"])
                    conn.execute(
                        "UPDATE allocations SET state='expired',reason='resource_wait_expired' WHERE key=?", (key,)
                    )
                    return dict(conn.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone())
                if renew:
                    if (
                        row["state"] != "queued"
                        and conn.execute("SELECT count(*) FROM allocations WHERE state='queued'").fetchone()[0] >= 32
                    ):
                        raise PersonalError(ErrorCode.QUEUE_FULL)
                    conn.execute(
                        "UPDATE allocations SET state='queued',no_start_proven=1,wait_deadline=? WHERE key=?",
                        (time.time() + wait_seconds, key),
                    )
            else:
                if (
                    conn.execute(
                        "SELECT count(*) FROM allocations WHERE state='queued' AND scope=?", (scope,)
                    ).fetchone()[0]
                    >= 16
                ):
                    raise PersonalError(ErrorCode.QUEUE_FULL)
                if conn.execute("SELECT count(*) FROM allocations WHERE state='queued'").fetchone()[0] >= 32:
                    raise PersonalError(ErrorCode.QUEUE_FULL)
                conn.execute(
                    "INSERT INTO allocations(key,scope,digest,demand,consumer,state,reason,wait_deadline,epoch,policy_revision,controller,no_start_proven) VALUES(?,?,?,?,?,'queued','resource_wait',?,?,?,?,1)",
                    (
                        key,
                        scope,
                        hashed,
                        json.dumps(demand),
                        json.dumps(consumer),
                        time.time() + wait_seconds,
                        self.epoch,
                        self._policy(conn)["revision"],
                        json.dumps(controller_identity()),
                    ),
                )
            from .host_dependencies12 import require as require_dependency

            require_dependency(self, conn, scope, consumer)
            conn.execute(
                "UPDATE allocations SET admission11=COALESCE(admission11,?) WHERE key=?", (json.dumps(meta), key)
            )
            lifecycle = self._lifecycle(conn)
            decision: dict[str, Any] = {}
            group_reason = admission11.reason(self, conn, demand, key, meta, decision)
            availability = self._availability(conn, demand, sample, exclude_key=key, decision=decision)
            reason = (
                "execution_disabled"
                if not lifecycle["execution_enabled"] and not control14
                else "queue_paused"
                if lifecycle["queue_paused"] and not control14
                else group_reason or availability
            )
            # An impossible head never blocks a feasible waiter forever.
            for older in admission11.ordered(conn, key, self):
                head_meta = admission11.decode(older)
                head_reason = admission11.reason(self, conn, json.loads(older["demand"]), older["key"], head_meta, {})
                if head_reason and head_reason.startswith("configuration_required:"):
                    admission11.finish_wait(conn, older["key"], time.time())
                    conn.execute(
                        "UPDATE allocations SET state='expired',reason=? WHERE key=?", (head_reason, older["key"])
                    )
                    continue
                if not reason and admission11.predecessor_blocks_parent(self, conn, meta, older, head_reason):
                    continue
                if not reason:
                    head_reason = head_reason or self._availability(
                        conn, json.loads(older["demand"]), sample, exclude_key=older["key"]
                    )
                    if head_reason is None or older["bypasses"] >= 2:
                        reason = "fairness_head_wait"
                    else:
                        conn.execute("UPDATE allocations SET bypasses=bypasses+1 WHERE key=?", (older["key"],))
                break
            if time.time() > meta["deadline"]:
                reason = "resource_wait_expired"
            if reason and (reason.startswith("configuration_required:") or reason == "resource_wait_expired"):
                meta["ended_at"] = meta.get("ended_at") or (
                    meta["deadline"] if reason == "resource_wait_expired" else time.time()
                )
                conn.execute("UPDATE allocations SET admission11=? WHERE key=?", (json.dumps(meta), key))
            if reason is None:
                meta["admitted_at"] = meta.get("admitted_at") or time.time()
                conn.execute("UPDATE allocations SET admission11=? WHERE key=?", (json.dumps(meta), key))
            conn.execute(
                "UPDATE allocations SET state=?,reason=?,epoch=?,policy_revision=?,controller=? WHERE key=?",
                (
                    "expired"
                    if reason and (reason.startswith("configuration_required:") or reason == "resource_wait_expired")
                    else "queued"
                    if reason
                    else "reserved",
                    reason or "reserved",
                    self.epoch,
                    self._policy(conn)["revision"],
                    json.dumps(controller_identity()),
                    key,
                ),
            )
            result = dict(conn.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone())
            if reason:
                result["admission_refusal"] = self._refusal(conn, key, "request", reason, decision, lifecycle)
            return result

    def import_quarantine(
        self,
        scope: str,
        key: str,
        action_id: str,
        process: dict[str, Any] | None,
        supervisor: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Trusted legacy receipt bridge; never an execution/no-start proof.

        Only complete consistent existing daemon witnesses can resolve the
        legacy-specific missing-evidence marker. Other uncertainty is sticky.
        """
        if key != "upgrade04:" + action_id or not scope.startswith("personal:"):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        valid_child, valid_prep = process_argv(process) is not None, process_argv(supervisor) is not None
        complete = valid_child and valid_prep
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
            if row is not None:
                if row["scope"] != scope or row["link"] != action_id:
                    raise PersonalError(ErrorCode.SCOPE_DENIED)
                # Never replace a known physical lineage, even with another
                # otherwise valid witness from the same OS owner.
                for field, value, valid in (("process", process, valid_child), ("prep", supervisor, valid_prep)):
                    if row[field] is not None and valid and json.loads(row[field]) != value:
                        raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
                if row["uncertainty"] not in (None, "legacy04_start_unknown"):
                    return dict(row)
                if complete and (
                    row["uncertainty"] == "legacy04_start_unknown" or row["prep"] is None or row["process"] is None
                ):
                    conn.execute(
                        "UPDATE allocations SET prep=?,process=?,uncertainty=NULL,no_start_proven=0,"
                        "state='quarantined',reason='pre05_physical_usage_unknown',epoch=? WHERE key=?",
                        (json.dumps(supervisor), json.dumps(process), self.epoch, key),
                    )
                elif not complete:
                    conn.execute(
                        "UPDATE allocations SET prep=COALESCE(prep,?),process=COALESCE(process,?),"
                        "uncertainty='legacy04_start_unknown',no_start_proven=0,"
                        "state='quarantined',reason='legacy04_start_unknown',epoch=? WHERE key=?",
                        (
                            json.dumps(supervisor) if valid_prep else None,
                            json.dumps(process) if valid_child else None,
                            self.epoch,
                            key,
                        ),
                    )
            else:
                limits = self._policy(conn)["limits"]
                demand = tool_demand()
                demand.update(
                    tool_bytes=limits["memory_cap_bytes"],
                    loading_bytes=0,
                    cpu_millicores=limits["cpu_millicores"],
                    processes=limits["processes"],
                )
                conn.execute(
                    "INSERT INTO allocations(key,scope,digest,demand,consumer,state,reason,wait_deadline,epoch,"
                    "policy_revision,controller,process,link,prep,uncertainty) "
                    "VALUES(?,?,?,?,?,'quarantined',?,?,?,?,?,?,?,?,?)",
                    (
                        key,
                        scope,
                        digest({"legacy_attempt": action_id}),
                        json.dumps(demand),
                        json.dumps({"legacy_attempt_id": action_id}),
                        "pre05_physical_usage_unknown" if complete else "legacy04_start_unknown",
                        time.time(),
                        self.epoch,
                        self._policy(conn)["revision"],
                        json.dumps(controller_identity()),
                        json.dumps(process) if valid_child else None,
                        action_id,
                        json.dumps(supervisor) if valid_prep else None,
                        None if complete else "legacy04_start_unknown",
                    ),
                )
            return dict(conn.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone())

    def lookup(self, key: str) -> dict[str, Any] | None:
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
            return dict(row) if row else None

    def link(self, key: str, action_id: str) -> None:
        with self.transaction() as conn:
            row = conn.execute("SELECT link,epoch FROM allocations WHERE key=?", (key,)).fetchone()
            if row is None or row["epoch"] != self.epoch or row["link"] not in (None, action_id):
                raise PersonalError(ErrorCode.REVISION_CONFLICT)
            conn.execute("UPDATE allocations SET link=? WHERE key=?", (action_id, key))

    def linked(self, action_id: str) -> dict[str, Any] | None:
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM allocations WHERE link=? ORDER BY seq DESC LIMIT 1", (action_id,)
            ).fetchone()
            return dict(row) if row else None

    def defer_bootstrap(self, key: str) -> None:
        """Trusted supervisor knows it has not attempted a Core child Popen."""
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
            if (
                row is None
                or row["state"] != "reserved"
                or row["process"] is not None
                or row["prep"] is None
                or json.loads(row["prep"])["pid"] != os.getpid()
            ):
                raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
            conn.execute(
                "UPDATE allocations SET state='draining',reason='deferred_preparation_draining' WHERE key=?", (key,)
            )

    def prove_v1_preparation(
        self, key: str, attempt_id: str, supervisor: dict[str, Any], child: dict[str, Any]
    ) -> None:
        """Only the scoped PrivateAdmission owner may bridge its existing exact witnesses."""
        if not all(alive(w) or ended(w) for w in (supervisor, child)):
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
            if (
                row is None
                or row["reason"] != "v1_preparation_unknown"
                or row["link"] != attempt_id
                or not row["scope"].startswith("personal:")
            ):
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            if row["process"] is not None and json.loads(row["process"]) != child:
                raise PersonalError(ErrorCode.IDENTITY_MISMATCH)
            conn.execute(
                "UPDATE allocations SET prep=?,process=?,uncertainty=NULL,reason='v1_dual_witness_verified' WHERE key=?",
                (json.dumps(supervisor), json.dumps(child), key),
            )

    def requeue_unstarted(self, key: str) -> None:
        # Internal consumer calls only after it proved no GO and physical tree end.
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
            if row is None or row["epoch"] != self.epoch or not row["process"] or not ended(json.loads(row["process"])):
                raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
            conn.execute(
                "UPDATE allocations SET state='draining',reason='deferred_preparation_draining',controller=?,wait_deadline=? WHERE key=?",
                (json.dumps(controller_identity()), time.time() + 30, key),
            )

    def defer_preparation(self, key: str) -> None:
        """Personal only: no host link/physical witness means its before-A work never launched.

        A concurrent winner may already link the row; leave that row unchanged.
        This is a wait transition, never a Task effect/budget release.
        """
        with self.transaction() as conn:
            conn.execute(
                "UPDATE allocations SET reason='preparation_deferred' WHERE key=? AND epoch=? AND state='reserved' AND no_start_proven=1 AND uncertainty IS NULL AND link IS NULL AND process IS NULL AND prep IS NULL AND scope LIKE 'personal:%'",
                (key, self.epoch),
            )

    def personal_candidate(
        self, scope: str, task_id: str, previous_attempt_id: str | None = None
    ) -> dict[str, Any] | None:
        with self.transaction() as conn:
            for row in conn.execute(
                "SELECT * FROM allocations WHERE scope=? AND link IS NULL ORDER BY seq DESC", (scope,)
            ):
                consumer = json.loads(row["consumer"])
                if (
                    isinstance(consumer, dict)
                    and consumer.get("kind") != "task11"
                    and consumer.get("task_id") == task_id
                    and consumer.get("body", {}).get("previous_attempt_id") == previous_attempt_id
                ):
                    return dict(row)
        return None

    def cancel_wait(self, key: str) -> None:
        from . import admission11

        with self.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM allocations WHERE key=? AND no_start_proven=1 AND uncertainty IS NULL AND process IS NULL AND prep IS NULL AND state IN ('queued','reserved','expired')",
                (key,),
            ).fetchone()
            if _infrastructure_owned(row):
                return
            if row is not None:
                admission11.finish_wait(
                    conn,
                    key,
                    row["wait_deadline"]
                    if row["state"] == "expired" and row["reason"] == "resource_wait_expired"
                    else time.time(),
                )
            conn.execute(
                "UPDATE allocations SET state='cancelled',reason='waiting_cancelled' WHERE key=? "
                "AND no_start_proven=1 AND uncertainty IS NULL AND process IS NULL AND prep IS NULL "
                "AND state IN ('queued','reserved','expired')",
                (key,),
            )

    def pending(self, scope: str, *, after_seq: int = 0) -> list[dict[str, Any]]:
        with self.transaction() as conn:
            from . import admission11

            admission11.expire_waits(conn)
            return [
                dict(row)
                for row in conn.execute(
                    "SELECT * FROM allocations WHERE scope=? AND seq>? AND (state='queued' OR (state='reserved' AND link IS NULL AND process IS NULL)) ORDER BY seq LIMIT 32",
                    (scope, after_seq),
                )
            ]

    @contextmanager
    def cancel_unstarted_fence(self, key: str, action_id: str, scope: str) -> Iterator[bool]:
        """Retire a positively unstarted receipt, then serialize cross-store settlement.

        No process launch capability is yielded. A crash after this commit can
        replay the same cancelled tombstone without enabling execution.
        """
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
            proven = bool(
                row is not None
                and not _infrastructure_owned(row)
                and row["scope"] == scope
                and row["link"] == action_id
                and row["no_start_proven"]
                and row["uncertainty"] is None
                and row["prep"] is None
                and row["process"] is None
                and row["state"] in {"queued", "reserved", "expired", "cancelled", "released"}
            )
            if proven:
                conn.execute("UPDATE allocations SET state='cancelled',reason='no_start_cancelled' WHERE key=?", (key,))
                conn.commit()
            yield proven

    @contextmanager
    def startup_refusal_fence(self, key: str, scope: str, lineage: dict[str, str]) -> Iterator[dict[str, Any] | None]:
        """Exact owned supervisor end, never a launch or a no-preparation claim.

        The Host gate stays held while Core atomically checks absence of GO.
        A missing wait, child-start uncertainty, or deferred exit proves nothing.
        """
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
            proof = None
            if (
                row is not None
                and row["scope"] == scope
                and row["link"] == lineage["attempt_id"]
                and _consumer(row).get("task_id") == lineage["task_id"]
                and row["state"] == "released"
                and row["uncertainty"] is None
                and row["process"] is None
            ):
                events = [
                    json.loads(r[0])
                    for r in conn.execute(
                        "SELECT body FROM preparation_events WHERE allocation=? ORDER BY ordinal", (key,)
                    )
                ]
                # Use only the latest launch intent; never settle a newer owner from an old wait.
                intents = [e for e in events if e["kind"] == "intent"]
                owner = intents[-1]["owner"] if intents else None
                if (
                    owner
                    and intents[-1]["authority_id"] == self.authority_id
                    and all(owner.get(k) == lineage[k] for k in ("task_id", "attempt_id", "run_id"))
                ):
                    waits = [
                        e
                        for e in events
                        if e["kind"] == "wait"
                        and e["owner"] == owner
                        and e["authority_id"] == self.authority_id
                        and e["epoch"] == intents[-1]["epoch"]
                    ]
                    prep = json.loads(row["prep"]) if row["prep"] else None
                    if (
                        len(waits) == 1
                        and type(waits[0]["details"].get("returncode")) is int
                        and waits[0]["details"]["returncode"] not in (0, 75)
                        and (
                            (
                                prep is not None
                                and prep["nonce"] == owner["nonce"]
                                and prep["pid"] == waits[0]["details"]["pid"]
                                and ended(prep)
                            )
                            or (
                                prep is None
                                and waits[0]["details"].get("proof") == "owned_preparation_wait_before_ready"
                            )
                        )
                    ):
                        proof = {
                            "schema_version": 1,
                            "authority_id": self.authority_id,
                            "allocation": key,
                            "lineage": lineage,
                            "owner": owner,
                            "preparation": prep,
                            "wait": waits[0],
                            "proof": "owned_preparation_end_requires_atomic_Core_no_GO",
                        }
            yield proof

    @contextmanager
    def result_recovery_fence(self, key: str, action_id: str, scope: str) -> Iterator[dict[str, Any] | None]:
        """Bounded control-plane reconciliation only, including released receipts.

        Never yields Popen/GO permission. Both exact physical groups must be
        described and ended; uncertainty remains independent of Task outcome.
        """
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
            proven = bool(
                row is not None
                and not _infrastructure_owned(row)
                and row["scope"] == scope
                and row["link"] == action_id
                and row["uncertainty"] is None
                and row["prep"] is not None
                and row["process"] is not None
                and ended(json.loads(row["prep"]))
                and ended(json.loads(row["process"]))
            )
            yield dict(row) if proven else None

    @contextmanager
    def start_fence(
        self,
        key: str,
        *,
        preparation: bool = False,
        observe_only: bool = False,
        child_bootstrap: bool = False,
        preparation_owner: dict[str, str] | None = None,
        continuation: bool = False,
        before_start: Callable[[], None] | None = None,
        _control14: Any = None,
    ) -> Iterator[StartBinding]:
        """Fence spans durable starting commit through actual workload permission/GO."""
        control_boundary14 = None
        if _control14 is not None:
            with self.transaction() as pre:
                entry = pre.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
                if entry is None:
                    raise PersonalError(ErrorCode.SCOPE_DENIED)
                control_boundary14 = (_control14, entry["scope"], key, json.loads(entry["demand"]), _consumer(entry))
        self.require_boundary("start_fence", _control14=control_boundary14)
        with _mutex(self.lock):
            fd = safe_file(self.root / "gate.lock")
            try:
                _flock(fd)
            except BaseException:
                os.close(fd)
                raise
            try:
                conn = sqlite3.connect(self.root / "host.sqlite3", isolation_level=None)
            except BaseException:
                os.close(fd)
                raise
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA synchronous=FULL")
                conn.execute("BEGIN IMMEDIATE")
                self._current(conn)
                row = conn.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
                life = self._lifecycle(conn)
                control14 = False
                if _control14 is not None:
                    from spl.personal.mcp_resources14 import control_permitted

                    control14 = row is not None and control_permitted(
                        self, _control14, row["scope"], key, json.loads(row["demand"]), _consumer(row)
                    )
                    if not control14 or preparation or observe_only or child_bootstrap or continuation:
                        raise PersonalError(ErrorCode.SCOPE_DENIED)
                observer = (
                    preparation
                    and observe_only
                    and row is not None
                    and row["state"] in LIVE
                    and row["uncertainty"] is None
                    and row["process"] is not None
                    and (alive(json.loads(row["process"])) or ended(json.loads(row["process"])))
                )
                if observe_only and (not observer or child_bootstrap):
                    raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
                if observer:
                    if row["prep"] and not ended(json.loads(row["prep"])):
                        raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
                if not observer:
                    decision: dict[str, Any] = {}
                    reason = None
                    if row is None:
                        reason = "allocation_missing"
                    elif json.loads(row["demand"])["resource_class"] == "retained_storage" or _infrastructure_owned(
                        row
                    ):
                        reason = "storage_allocation_no_execution"
                    elif row["state"] != "reserved" and not (continuation is True and row["state"] == "active"):
                        reason = "allocation_not_reserved"
                    elif row["uncertainty"] is not None:
                        reason = "allocation_uncertain"
                    elif row["epoch"] != self.epoch:
                        reason = "allocation_epoch_changed"
                    elif not life["execution_enabled"] and not control14:
                        reason = "execution_disabled"
                    elif life["queue_paused"] and not control14:
                        reason = "queue_paused"
                    if row is not None:
                        available_reason = self._availability(
                            conn, json.loads(row["demand"]), self.sample(self.root), exclude_key=key, decision=decision
                        )
                        from . import admission11

                        group_reason = admission11.reason(
                            self, conn, json.loads(row["demand"]), key, admission11.decode(row), decision
                        )
                        reason = reason or group_reason or available_reason
                    if reason:
                        receipt = self._refusal(conn, key, "start", reason, decision, life)
                        # No start mutation/GO has occurred. Commit the refusal under
                        # this same gate; the context manager's error rollback must
                        # not erase the only evidence of the decision.
                        conn.commit()
                        raise HostAdmissionRefusal(receipt)
                if continuation and (
                    preparation
                    or observe_only
                    or child_bootstrap
                    or row["state"] != "active"
                    or row["process"] is None
                    or not alive(json.loads(row["process"]))
                ):
                    raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
                from .host_dependencies12 import require as require_dependency

                require_dependency(self, conn, row["scope"], _consumer(row))
                if before_start is not None:
                    before_start()
                previous_state = row["state"]
                if preparation_owner is not None:
                    if (
                        not preparation
                        or child_bootstrap
                        or observe_only
                        or set(preparation_owner) != {"task_id", "attempt_id", "run_id", "nonce"}
                        or row["link"] != preparation_owner["attempt_id"]
                        or _consumer(row).get("task_id") != preparation_owner["task_id"]
                        or not row["scope"].startswith("personal:")
                    ):
                        raise PersonalError(ErrorCode.SCOPE_DENIED)
                if preparation:
                    if not child_bootstrap and row["prep"] and not ended(json.loads(row["prep"])):
                        raise PersonalError(ErrorCode.RESOURCE_WAIT)
                    if not observer and row["process"]:
                        raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
                    column = "process" if child_bootstrap else "prep"
                    marker = "child_start_unwitnessed" if child_bootstrap else "preparation_start_unwitnessed"
                    conn.execute(
                        f"UPDATE allocations SET state='preparing',{column}=NULL,reason=?,uncertainty=?,no_start_proven=0,controller=? WHERE key=?",
                        (marker, marker, json.dumps(controller_identity()), key),
                    )
                else:
                    conn.execute(
                        "UPDATE allocations SET state='starting',no_start_proven=0,"
                        "uncertainty=CASE WHEN process IS NULL THEN 'workload_start_unwitnessed' ELSE uncertainty END,"
                        "controller=?,policy_revision=? WHERE key=?",
                        (json.dumps(controller_identity()), self._policy(conn)["revision"], key),
                    )
                conn.commit()

                def record(kind: str, details: dict[str, Any]) -> None:
                    if preparation_owner is None or kind not in {"intent", "created", "failed", "bound"}:
                        raise PersonalError(ErrorCode.SCOPE_DENIED)
                    body = {
                        "kind": kind,
                        "owner": preparation_owner,
                        "details": details,
                        "authority_id": self.authority_id,
                        "epoch": self.epoch,
                    }
                    if len(json.dumps(body)) > 4096:
                        raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
                    # A bind/write may have failed with an open transaction.
                    # The durable pre-Popen marker was already committed.
                    conn.rollback()
                    try:
                        conn.execute("BEGIN IMMEDIATE")
                        ordinal = conn.execute(
                            "SELECT COALESCE(MAX(ordinal),0)+1 FROM preparation_events WHERE allocation=?", (key,)
                        ).fetchone()[0]
                        conn.execute("INSERT INTO preparation_events VALUES(?,?,?)", (key, ordinal, json.dumps(body)))
                        if kind == "bound":
                            conn.execute(
                                "UPDATE allocations SET state='reserved',uncertainty=NULL,reason='preparation_witnessed' WHERE key=?",
                                (key,),
                            )
                        if kind == "failed":
                            # The parent still holds this gate: the supervisor cannot
                            # cross its child-bootstrap fence. Positive wait of that
                            # owned Popen therefore proves this preparation tree end.
                            if details.get("end") in {"no_child", "owned_preparation_wait"}:
                                if details["end"] == "owned_preparation_wait" and (
                                    type(details.get("returncode")) is not int or type(details.get("pid")) is not int
                                ):
                                    raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
                                conn.execute(
                                    "UPDATE allocations SET state=?,reason=?,uncertainty=NULL,no_start_proven=? WHERE key=?",
                                    (
                                        "cancelled" if details["end"] == "no_child" else "released",
                                        details["end"],
                                        int(details["end"] == "no_child"),
                                        key,
                                    ),
                                )
                            else:
                                conn.execute(
                                    "UPDATE allocations SET state='quarantined',reason=COALESCE(uncertainty,'physical_tree_unknown') WHERE key=?",
                                    (key,),
                                )
                        conn.commit()
                    except BaseException:
                        conn.rollback()
                        raise

                if preparation_owner is not None:
                    record("intent", {"controller": controller_identity(), "gate_held": True})

                def bind(witness: dict[str, Any]) -> None:
                    if not alive(witness):
                        raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
                    conn.execute("BEGIN IMMEDIATE")
                    if preparation:
                        conn.execute(
                            f"UPDATE allocations SET {'process' if child_bootstrap else 'prep'}=?,state=?,uncertainty=?,reason=? WHERE key=?",
                            (
                                json.dumps(witness),
                                "preparing" if preparation_owner else previous_state if observer else "reserved",
                                "preparation_start_unwitnessed" if preparation_owner else None,
                                "preparation_bind_pending" if preparation_owner else "preparation_witnessed",
                                key,
                            ),
                        )
                    else:
                        conn.execute(
                            "UPDATE allocations SET process=?,state='active',uncertainty=NULL,no_start_proven=0 WHERE key=?",
                            (json.dumps(witness), key),
                        )
                    conn.commit()

                from .resource_modes import current as current_profile

                self._profile_fence.profile = current_profile(self, conn)
                try:
                    yield StartBinding(bind, record)
                finally:
                    self._profile_fence.profile = None
            except BaseException:
                conn.rollback()
                raise
            finally:
                conn.close()
                os.close(fd)

    def attach_ready(self, key: str, witness: dict[str, Any]) -> None:
        if not alive(witness):
            raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
            if row is None or row["state"] != "reserved" or row["epoch"] != self.epoch:
                raise PersonalError(ErrorCode.RESOURCE_WAIT)
            conn.execute("UPDATE allocations SET process=?,no_start_proven=0 WHERE key=?", (json.dumps(witness), key))

    def release(self, key: str) -> bool:
        with self.transaction(current=False) as conn:
            row = conn.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
            if row is None or row["epoch"] != self.epoch:
                return False
            if row["state"] in {"released", "cancelled", "expired"}:
                return True
            witnesses = [json.loads(row[k]) for k in ("prep", "process") if row[k]]
            if (
                json.loads(row["demand"])["resource_class"] == "retained_storage" or _infrastructure_owned(row)
            ) and not conn.execute("SELECT 1 FROM physical_reconciliations WHERE allocation=?", (key,)).fetchone():
                return False
            if row["uncertainty"] is not None:
                proven = False
            elif witnesses:
                proven = all(ended(w) for w in witnesses)
            else:
                proven = bool(row["no_start_proven"]) and row["state"] in {"reserved", "queued"}
            state = "released" if proven else "quarantined"
            conn.execute(
                "UPDATE allocations SET state=?,reason=? WHERE key=?",
                (
                    state,
                    "physical_tree_ended"
                    if proven
                    else row["uncertainty"]
                    if row["uncertainty"] is not None
                    else "physical_tree_unknown",
                    key,
                ),
            )
            return proven

    def reconcile(self) -> list[dict[str, Any]]:
        with self.transaction() as conn:
            for row in conn.execute(
                "SELECT * FROM allocations WHERE state IN ('reserved','preparing','starting','active','draining','quarantined')"
            ).fetchall():
                witnesses = [json.loads(row[k]) for k in ("prep", "process") if row[k]]
                if row["uncertainty"] is not None:
                    conn.execute(
                        "UPDATE allocations SET state='quarantined',reason=uncertainty WHERE key=?", (row["key"],)
                    )
                elif witnesses and all(ended(w) for w in witnesses):
                    if row["reason"] == "deferred_preparation_draining":
                        conn.execute(
                            "UPDATE allocations SET state='reserved',reason='start_gate_closed',no_start_proven=1,prep=NULL,process=NULL,epoch=?,controller=?,wait_deadline=? WHERE key=?",
                            (self.epoch, json.dumps(controller_identity()), time.time() + 30, row["key"]),
                        )
                    else:
                        conn.execute(
                            "UPDATE allocations SET state='released',reason='physical_tree_ended' WHERE key=?",
                            (row["key"],),
                        )
                elif row["no_start_proven"] and not witnesses:
                    continue
                elif row["epoch"] != self.epoch or not controller_live(json.loads(row["controller"])):
                    conn.execute(
                        "UPDATE allocations SET state='quarantined',reason=? WHERE key=?",
                        (
                            row["reason"]
                            if row["reason"] == "deferred_preparation_draining"
                            else "owner_or_tree_unknown",
                            row["key"],
                        ),
                    )
            return [dict(row) for row in conn.execute("SELECT * FROM allocations ORDER BY seq")]

    def checkpoint_preparation(self, key: str, lineage: dict[str, str]) -> dict[str, Any]:
        """Trusted Dispatch recovery only; record this OS session before a user reboot."""
        from spl.personal.os_session import session_witness

        witness = session_witness()
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
            if (
                row is None
                or set(lineage) != {"task_id", "attempt_id", "run_id", "dispatch_digest"}
                or row["link"] != lineage["attempt_id"]
                or _consumer(row).get("task_id") != lineage["task_id"]
                or row["uncertainty"] != "preparation_start_unwitnessed"
                or row["process"] is not None
                or row["prep"] is not None
                or row["no_start_proven"]
                or not row["scope"].startswith("personal:")
                or json.loads(row["controller"]).get("boot") != witness["legacy_boot_sha256"]
            ):
                raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
            body = {
                "schema_version": 1,
                "authority_id": self.authority_id,
                "root": str(self.root),
                "allocation": _physical_binding(row),
                "lineage": lineage,
                "os_session": witness,
                "purpose": "physical_end_only_no_success_no_GO",
            }
            old = conn.execute("SELECT body FROM os_session_checkpoints WHERE allocation=?", (key,)).fetchone()
            if old:
                if json.loads(old[0]) != body:
                    raise PersonalError(ErrorCode.IDEMPOTENCY_CONFLICT)
                return {"checkpoint_id": digest(body), **body}
            conn.execute("INSERT INTO os_session_checkpoints VALUES(?,?,?)", (key, digest(body), json.dumps(body)))
            return {"checkpoint_id": digest(body), **body}

    def record_child_bootstrap_wait(self, key: str, nonce: str, pid: int, returncode: int) -> None:
        """Trusted owned supervisor: fixed child ended before identity/GO publication."""
        if type(pid) is not int or type(returncode) is not int:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
            prep = json.loads(row["prep"]) if row and row["prep"] else None
            if (
                prep is None
                or prep["pid"] != os.getpid()
                or prep["nonce"] != nonce
                or not alive(prep)
                or row["process"] is not None
                or row["uncertainty"] != "child_start_unwitnessed"
            ):
                raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
            events = [
                json.loads(r[0])
                for r in conn.execute("SELECT body FROM preparation_events WHERE allocation=? ORDER BY ordinal", (key,))
            ]
            owners = [e["owner"] for e in events if e["kind"] == "intent" and e["owner"]["nonce"] == nonce]
            if len(owners) != 1:
                raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
            body = {
                "kind": "child_wait_before_ready",
                "owner": owners[0],
                "authority_id": self.authority_id,
                "epoch": self.epoch,
                "details": {"pid": pid, "returncode": returncode, "proof": "owned_fixed_execute_wait_before_GO"},
            }
            conn.execute("INSERT INTO preparation_events VALUES(?,?,?)", (key, len(events) + 1, json.dumps(body)))
            conn.execute(
                "UPDATE allocations SET state='reserved',uncertainty=NULL,reason='child_bootstrap_ended' WHERE key=?",
                (key,),
            )

    def record_preparation_wait(self, attempt_id: str, pid: int, returncode: int) -> None:
        """Positive parent wait is retained even when it alone cannot prove tree end."""
        if type(pid) is not int or type(returncode) is not int:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM allocations WHERE link=?", (attempt_id,)).fetchone()
            if row is None:
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            events = [
                json.loads(r[0])
                for r in conn.execute(
                    "SELECT body FROM preparation_events WHERE allocation=? ORDER BY ordinal", (row["key"],)
                )
            ]
            created = [
                e
                for e in events
                if e["kind"] == "created" and e["owner"]["attempt_id"] == attempt_id and e["details"].get("pid") == pid
            ]
            lost_created = False
            if not created:
                current_owner = controller_identity()
                intents = [
                    e
                    for e in events
                    if e["kind"] == "intent"
                    and e["owner"]["attempt_id"] == attempt_id
                    and e["epoch"] == self.epoch
                    and all(
                        k in e["details"].get("controller", {})
                        and k in current_owner
                        and e["details"]["controller"][k] == current_owner[k]
                        for k in ("pid", "start", "pgid", "command", "boot")
                    )
                ]
                if (
                    len(intents) != 1
                    or row["uncertainty"] != "preparation_start_unwitnessed"
                    or row["process"] is not None
                    or any(e["kind"] == "bound" for e in events)
                ):
                    # No old PID/epoch can be adopted as a new parent's Popen.
                    raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
                # Trusted parent still owns its Popen/wait; only the created
                # INSERT was lost. Bind this new wait to its durable intent,
                # explicitly retaining the missing earlier receipt.
                created, lost_created = intents, True
            owner = created[-1]["owner"]
            body = {
                "kind": "wait",
                "owner": owner,
                "details": {
                    "pid": pid,
                    "returncode": returncode,
                    "created_receipt_lost": lost_created,
                    "proof": "owned_supervisor_wait_only",
                },
                "authority_id": self.authority_id,
                "epoch": self.epoch,
            }
            if any(e["kind"] == "wait" and e["owner"] == owner for e in events):
                return
            unpublished = (
                row["uncertainty"] == "preparation_start_unwitnessed"
                and row["process"] is None
                and not any(e["kind"] == "bound" and e["owner"] == owner for e in events)
            )
            if unpublished:
                # Readiness was never published under the gate, so this exact
                # supervisor could not bootstrap a Core child. Retry only the
                # lost receipt, never the Popen or user effect.
                body["details"]["proof"] = "owned_preparation_wait_before_ready"
                conn.execute(
                    "UPDATE allocations SET state='released',reason='owned_preparation_wait',uncertainty=NULL WHERE key=?",
                    (row["key"],),
                )
            conn.execute(
                "INSERT INTO preparation_events VALUES(?,?,?)", (row["key"], len(events) + 1, json.dumps(body))
            )

    def recover_preparation_session(self, key: str, checkpoint_id: str, lineage: dict[str, str]) -> dict[str, Any]:
        """Append physical end only. Neither a Task outcome nor permission to replay."""
        from spl.personal.os_session import session_witness, prior_session_ended

        witness = session_witness()
        with self.transaction() as conn:
            cp = conn.execute(
                "SELECT * FROM os_session_checkpoints WHERE allocation=? AND digest=?", (key, checkpoint_id)
            ).fetchone()
            if cp is None:
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            checkpoint = json.loads(cp["body"])
            if (
                checkpoint["authority_id"] != self.authority_id
                or checkpoint["root"] != str(self.root)
                or checkpoint["lineage"] != lineage
                or digest(checkpoint) != checkpoint_id
            ):
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            old = conn.execute("SELECT body FROM physical_reconciliations WHERE allocation=?", (key,)).fetchone()
            if old:
                return json.loads(old[0])
            row = conn.execute("SELECT * FROM allocations WHERE key=?", (key,)).fetchone()
            if (
                row is None
                or _physical_binding(row) != checkpoint["allocation"]
                or not prior_session_ended(checkpoint["os_session"], witness)
            ):
                raise PersonalError(ErrorCode.PROCESS_UNCERTAIN)
            receipt = {
                "schema_version": 1,
                "allocation": key,
                "checkpoint_id": checkpoint_id,
                "lineage": lineage,
                "previous": checkpoint["allocation"],
                "current_os_session": witness,
                "proof": "qualified_prior_os_session_ended",
                "task_success": False,
                "no_start_proven": False,
                "replay_permitted": False,
            }
            conn.execute("INSERT INTO physical_reconciliations VALUES(?,?)", (key, json.dumps(receipt)))
            conn.execute(
                "UPDATE allocations SET state='released',reason='prior_os_session_ended',uncertainty=NULL,epoch=? WHERE key=?",
                (self.epoch, key),
            )
            return receipt

    def checkpoint_context(self, key, lineage):
        from .host_context import checkpoint_context

        return checkpoint_context(self, key, lineage)

    def recover_context_session(self, key, checkpoint_id, lineage):
        from .host_context import recover_context_session

        return recover_context_session(self, key, checkpoint_id, lineage)

    def context_end_fence(self, key, lineage):
        from .host_context import context_end_fence

        return context_end_fence(self, key, lineage)

    def record_context_io_end(self, key, lineage, producer):
        from .host_context import record_context_io_end

        return record_context_io_end(self, key, lineage, producer)

    def context_file_end_fence(self, key, lineage):
        from .host_context import context_file_end_fence

        return context_file_end_fence(self, key, lineage)

    def missing_context_end_fence96(self, lineage, command_id):
        from .host_context_missing96 import missing_context_end_fence96

        return missing_context_end_fence96(self, lineage, command_id)


class HostAuthority(HostAccess):
    @classmethod
    def open(cls, home: Path, *, initial_limits=None) -> HostAuthority:
        root = root_path()
        with _SHARED_LOCK:
            cached = _SHARED.get(str(root))
            if cached and cached[0].pid == os.getpid():
                _SHARED[str(root)] = cached[0], cached[1] + 1
                return cached[0]
            value = cls(root, home, initial_limits=initial_limits)
            _SHARED[str(root)] = value, 1
            return value

    def __init__(
        self, root: Path, home: Path, *, sample: Callable[[Path], dict[str, Any]] = inventory, initial_limits=None
    ):
        if os.name != "posix":
            raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
        if not root.is_absolute() or root != root.resolve():
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = root.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        database = root / "host.sqlite3"
        if database.exists() or database.is_symlink():
            fd = safe_file(database)
            os.close(fd)
            preflight = sqlite3.connect(f"file:{database}?mode=ro&immutable=1", uri=True)
            try:
                version = preflight.execute("PRAGMA user_version").fetchone()[0]
                if version > 14:
                    raise PersonalError(ErrorCode.SCHEMA_TOO_NEW)
                if version not in {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14}:
                    marker = root / "store-identity.json"
                    owned = read_json(marker) if marker.exists() else {}
                    info = database.lstat()
                    intent_path = root / "creation-intent.json"
                    intent = read_json(intent_path) if intent_path.exists() else {}
                    root_info = root.lstat()
                    pinned = (
                        owned.get("schema_version") == 1
                        and owned.get("uid") == os.getuid()
                        and owned.get("device") == info.st_dev
                        and owned.get("inode") == info.st_ino
                    )
                    initial = (
                        intent.get("schema_version") == 1
                        and intent.get("uid") == os.getuid()
                        and intent.get("directory_device") == root_info.st_dev
                        and intent.get("directory_inode") == root_info.st_ino
                    )
                    if version != 0 or not (pinned or initial):
                        raise PersonalError(ErrorCode.UNSUPPORTED_FORMAT)
            finally:
                preflight.close()
        self.owner_lock = safe_file(root / "authority.lock")
        try:
            _flock(self.owner_lock, nonblocking=True)
        except BlockingIOError as exc:
            os.close(self.owner_lock)
            raise PersonalError(ErrorCode.HOST_AUTHORITY_CONFLICT) from exc
        except BaseException:
            os.close(self.owner_lock)
            raise
        self.pid, self.home = os.getpid(), home.resolve()
        self.closed = False
        super().__init__(root, "", 0, sample=sample)
        try:
            if not database.exists():
                root_info = root.lstat()
                publish(
                    root / "creation-intent.json",
                    {
                        "schema_version": 1,
                        "uid": os.getuid(),
                        "directory_device": root_info.st_dev,
                        "directory_inode": root_info.st_ino,
                    },
                )
            fd = safe_file(database)
            info = os.fstat(fd)
            os.close(fd)
            marker = root / "store-identity.json"
            if not marker.exists():
                publish(marker, {"schema_version": 1, "uid": os.getuid(), "device": info.st_dev, "inode": info.st_ino})
            with self.transaction(current=False) as conn:
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                if version > 14:
                    raise PersonalError(ErrorCode.SCHEMA_TOO_NEW)
                if version == 0:
                    if conn.execute("SELECT 1 FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' LIMIT 1").fetchone():
                        raise PersonalError(ErrorCode.UNSUPPORTED_FORMAT)
                    conn.execute(
                        "CREATE TABLE authority(id INTEGER PRIMARY KEY,authority_id TEXT,epoch INTEGER,owner TEXT,active INTEGER,home TEXT)"
                    )
                    conn.execute(
                        "CREATE TABLE policy(id INTEGER PRIMARY KEY,revision INTEGER,limits TEXT,operation_id TEXT)"
                    )
                    conn.execute(
                        "CREATE TABLE lifecycle(id INTEGER PRIMARY KEY,revision INTEGER,epoch INTEGER,enabled INTEGER,paused INTEGER,operation_id TEXT)"
                    )
                    conn.execute("CREATE TABLE operations(key TEXT PRIMARY KEY,digest TEXT,result TEXT)")
                    conn.execute(
                        "CREATE TABLE allocations(seq INTEGER PRIMARY KEY AUTOINCREMENT,key TEXT UNIQUE,scope TEXT,digest TEXT,demand TEXT,consumer TEXT,state TEXT,reason TEXT,wait_deadline REAL,epoch INTEGER,policy_revision INTEGER,controller TEXT,process TEXT,link TEXT,bypasses INTEGER DEFAULT 0,prep TEXT,uncertainty TEXT,no_start_proven INTEGER NOT NULL DEFAULT 0)"
                    )
                    limits = {
                        "memory_cap_bytes": GIB,
                        "os_reserve_bytes": 4 * GIB,
                        "cpu_millicores": 2000,
                        "processes": 8,
                        "disk_reserve_bytes": GIB,
                    }
                    if initial_limits is not None:
                        limits = validate("limits", initial_limits(self.sample(self.root)))
                    conn.execute("INSERT INTO policy VALUES(1,1,?,NULL)", (json.dumps(limits),))
                    conn.execute("INSERT INTO lifecycle VALUES(1,1,1,0,0,NULL)")
                    conn.execute("PRAGMA user_version=3")
                if version == 1:
                    conn.execute("ALTER TABLE allocations ADD COLUMN prep TEXT")
                    # v1 did not fence preparation: a linked no-witness row may
                    # already own an unrecorded supervisor. Never infer its death.
                    conn.execute(
                        "UPDATE allocations SET state='quarantined',reason='v1_preparation_unknown' WHERE scope LIKE 'personal:%' AND link IS NOT NULL"
                    )
                    version = 2
                if version == 2:
                    conn.execute("ALTER TABLE allocations ADD COLUMN uncertainty TEXT")
                    conn.execute("ALTER TABLE allocations ADD COLUMN no_start_proven INTEGER NOT NULL DEFAULT 0")
                    for old in conn.execute("SELECT * FROM allocations ORDER BY seq").fetchall():
                        uncertainty = old["reason"] if old["reason"] in UNCERTAINTY else None
                        if (
                            old["prep"] is not None
                            and old["process"] is None
                            and old["reason"] != "deferred_preparation_draining"
                        ):
                            uncertainty = uncertainty or "child_start_unwitnessed"
                        if (
                            old["state"] == "released"
                            and old["scope"].startswith("personal:")
                            and old["link"] is not None
                            and (old["prep"] is None or old["process"] is None)
                        ):
                            uncertainty = uncertainty or "v1_preparation_unknown"
                        no_start = (
                            not uncertainty
                            and old["prep"] is None
                            and old["process"] is None
                            and old["state"] in {"reserved", "queued", "expired", "cancelled"}
                        )
                        conn.execute(
                            "UPDATE allocations SET uncertainty=?,no_start_proven=?,state=?,reason=? WHERE key=?",
                            (
                                uncertainty,
                                int(bool(no_start)),
                                "quarantined" if uncertainty else old["state"],
                                uncertainty or old["reason"],
                                old["key"],
                            ),
                        )
                    # The old renew bug could persist more than32 unadmitted
                    # waits. Retire only the invalid newest surplus, retaining
                    # each exact receipt/seq/payload for explicit same-key renew.
                    conn.execute(
                        "UPDATE allocations SET state='expired',reason='legacy_queue_overflow_requires_renew' "
                        "WHERE no_start_proven=1 AND uncertainty IS NULL AND key IN "
                        "(SELECT key FROM allocations WHERE state='queued' ORDER BY seq LIMIT -1 OFFSET 32)"
                    )
                    conn.execute("PRAGMA user_version=3")
                    version = 3
                if version == 3:
                    # v3's upgrade04 bridge omitted preparation witnesses. Even
                    # its released tombstone is not proof the whole tree ended.
                    conn.execute(
                        "UPDATE allocations SET state='quarantined',reason=COALESCE(uncertainty,'legacy04_start_unknown'),"
                        "uncertainty=COALESCE(uncertainty,'legacy04_start_unknown'),no_start_proven=0 "
                        "WHERE scope LIKE 'personal:%' AND key='upgrade04:'||link "
                        "AND (prep IS NULL OR process IS NULL)"
                    )
                if version < 5:
                    conn.execute(
                        "CREATE TABLE file_io(key TEXT PRIMARY KEY,epoch INTEGER NOT NULL,owner TEXT NOT NULL,controller TEXT NOT NULL,demand TEXT NOT NULL,state TEXT NOT NULL,reason TEXT NOT NULL,policy_revision INTEGER NOT NULL)"
                    )
                if version < 6:
                    conn.execute("CREATE TABLE file_io_requests(key TEXT PRIMARY KEY,requested TEXT NOT NULL)")
                if version < 7:
                    conn.execute(
                        "CREATE TABLE preparation_events(allocation TEXT NOT NULL REFERENCES allocations(key),ordinal INTEGER NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)),PRIMARY KEY(allocation,ordinal))"
                    )
                    conn.execute(
                        "CREATE TABLE os_session_checkpoints(allocation TEXT PRIMARY KEY REFERENCES allocations(key),digest TEXT NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)))"
                    )
                    conn.execute(
                        "CREATE TABLE physical_reconciliations(allocation TEXT PRIMARY KEY REFERENCES allocations(key),body TEXT NOT NULL CHECK(json_valid(body)))"
                    )
                    for table in ("preparation_events", "os_session_checkpoints", "physical_reconciliations"):
                        for action in ("UPDATE", "DELETE"):
                            conn.execute(
                                f"CREATE TRIGGER {table}_{action.lower()} BEFORE {action} ON {table} BEGIN SELECT RAISE(ABORT,'immutable physical evidence'); END"
                            )
                if version < 8:
                    conn.execute(
                        "CREATE TABLE admission_refusals(id TEXT PRIMARY KEY,allocation TEXT NOT NULL,body TEXT NOT NULL CHECK(json_valid(body)))"
                    )
                    for action in ("UPDATE", "DELETE"):
                        conn.execute(
                            f"CREATE TRIGGER admission_refusals_{action.lower()} BEFORE {action} ON admission_refusals BEGIN SELECT RAISE(ABORT,'immutable admission evidence'); END"
                        )
                if version < 9:
                    from .resource_boundary import migrate

                    migrate(conn)
                if version < 10:
                    from .resource_modes import migrate as migrate_modes

                    migrate_modes(conn)
                if version < 11:
                    conn.execute(
                        "ALTER TABLE allocations ADD COLUMN admission11 TEXT CHECK(admission11 IS NULL OR json_valid(admission11))"
                    )
                if version < 12:
                    from .qualification11 import migrate as migrate_trial11

                    migrate_trial11(conn)
                if version < 13:
                    from .qualification11 import migrate_completions

                    migrate_completions(conn)
                if version < 14:
                    from .parallel_profiles11 import migrate as migrate_parallel11

                    migrate_parallel11(conn)
                conn.execute("PRAGMA user_version=14")
                previous = conn.execute("SELECT * FROM authority WHERE id=1").fetchone()
                self.authority_id = previous["authority_id"] if previous else new_id()
                self.epoch = previous["epoch"] + 1 if previous else 1
                conn.execute(
                    "INSERT OR REPLACE INTO authority VALUES(1,?,?,?,?,?)",
                    (self.authority_id, self.epoch, json.dumps(controller_identity()), 1, str(self.home)),
                )
                # Positive protocol facts survive epochs; absence of a PID does
                # not create them. Retained admission never consumes a FIFO slot.
                conn.execute(
                    "UPDATE allocations SET epoch=?,controller=? WHERE no_start_proven=1 "
                    "AND uncertainty IS NULL AND prep IS NULL AND process IS NULL",
                    (self.epoch, json.dumps(controller_identity())),
                )
                conn.execute(
                    "UPDATE allocations SET state='quarantined',reason=COALESCE(uncertainty,"
                    "CASE WHEN reason='deferred_preparation_draining' THEN reason ELSE 'authority_restarted' END) "
                    "WHERE state IN ('reserved','preparing','starting','active','draining') AND no_start_proven=0"
                )
            self.reconcile()
        except BaseException:
            os.close(self.owner_lock)
            self.closed = True
            raise

    def close(self) -> None:
        with _SHARED_LOCK:
            cached = _SHARED.get(str(self.root))
            if cached and cached[0] is self and cached[1] > 1:
                _SHARED[str(self.root)] = self, cached[1] - 1
                return
            if cached and cached[0] is self:
                _SHARED.pop(str(self.root))
            if self.closed:
                return
            with self.transaction(current=False) as conn:
                conn.execute(
                    "UPDATE authority SET active=0 WHERE authority_id=? AND epoch=?", (self.authority_id, self.epoch)
                )
            os.close(self.owner_lock)
            self.closed = True
