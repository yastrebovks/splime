"""Serial trusted own-fixture research through the existing HostAuthority.

No scheduler, production URL adapter, payload execution or automatic resume.
The Session SQLite is the single durable lifetime debit/intent store.
"""

from __future__ import annotations

from dataclasses import asdict
import json
import os
from pathlib import Path
import re
import stat
import threading
from typing import Any, Callable, cast
import uuid

from .core import Clock, Limits, Refusal, digest, encoded, read_regular, require
from .fixture_tls import TLSFixtureOrigin, TLSSession
from .inspect import run, validate_result
from .workspace import Workspace, anchor, bounded_names
from .fd_lifecycle import has_unknown_end

LIMITS = Limits(
    chunk=4096,
    archive_bytes=65536,
    expanded=1048576,
    member_bytes=1048576,
    members=32,
    tar_overhead=65536,
    prefix=65536,
    metadata=64,
    tensors=256,
    array=4096,
    string=16384,
    commands=64,
    command_bytes=65536,
    manifest=65536,
    seconds=5,
)
DISK_CAP = 8 << 20
WORK_CAP = 180  # Five-second active-work allowances, not hard kernel wall time.


RUNNER_CONTRACT = {
    "version": 1,
    "package": "0.2.2",
    "receipt": 2,
    "parser": "0.1.3",
    "sdk": "0.5.3.dev7",
    "host_sqlite": 6,
    "incremental_bytes": 144 << 20,
    "cpu_millicores": 1000,
    "processes": 1,
    "disk_cap": DISK_CAP,
    "work_cap_seconds": WORK_CAP,
    "request_credit": 1024,
    "header_credit": 16384,
    "eof_credit": 1,
}


def plan_hash(plan: dict[str, Any], origin: TLSFixtureOrigin) -> str:
    return digest(
        encoded(
            {
                "plan": plan,
                "fixture": origin.identity(),
                "limits": asdict(LIMITS),
                "contract": RUNNER_CONTRACT,
            }
        )
    )


def bridge() -> Any:
    # Optional dependency: standalone parser/CLI never imports the product SDK.
    try:
        from importlib.metadata import version, PackageNotFoundError

        require(version("splime") == "0.5.3.dev7", "RUNNER_SDK_VERSION", blocked=True)
        from spl.daemon import host_file_io

        require(
            callable(host_file_io.lookup) and callable(host_file_io.requested_profile),
            "RUNNER_SDK_CONTRACT",
            blocked=True,
        )
        return host_file_io
    except (ImportError, PackageNotFoundError) as e:
        raise Refusal("RUNNER_SDK_MISSING", blocked=True) from e


def checked_plan(plan: dict[str, Any], origin: TLSFixtureOrigin) -> dict[str, Any]:
    require(
        type(plan) is dict
        and set(plan) == {"version", "operation", "resources", "budget", "disk_cap", "strict_physical_disk"},
        "RUNNER_PLAN",
    )
    require(
        type(plan["version"]) is int
        and plan["version"] == 1
        and type(plan["operation"]) is str
        and re.fullmatch(r"op-[a-f0-9]{32}", plan["operation"]) is not None,
        "RUNNER_PLAN",
    )
    require(
        type(plan["budget"]) is int
        and 0 <= plan["budget"] <= 4 << 20
        and type(plan["disk_cap"]) is int
        and plan["disk_cap"] == DISK_CAP
        and type(plan["strict_physical_disk"]) is bool,
        "RUNNER_BOUNDS",
    )
    require(not plan["strict_physical_disk"], "PHYSICAL_DISK_CAP_NOT_PROVEN", blocked=True)
    resources = plan["resources"]
    require(type(resources) is list and 1 <= len(resources) <= 6, "RUNNER_RESOURCES")
    ids: set[str] = set()
    paths: set[str] = set()
    archives = 0
    for r in resources:
        require(
            type(r) is dict
            and set(r)
            == {
                "id",
                "kind",
                "path",
                "bytes",
                "sha256",
                "full_bytes",
                "full_sha256",
                "etag",
                "edges",
                "entry",
                "range",
            },
            "RUNNER_RESOURCE",
        )
        require(
            type(r["id"]) is str
            and re.fullmatch(r"r-[a-z0-9-]{1,32}", r["id"]) is not None
            and r["id"] not in ids
            and r["path"] in origin.paths
            and r["path"] not in paths,
            "RUNNER_RESOURCE_ID",
        )
        ids.add(r["id"])
        paths.add(r["path"])
        require(
            r["kind"] in ("archive", "gguf")
            and type(r["bytes"]) is int
            and 0 < r["bytes"] <= 65536
            and type(r["full_bytes"]) is int
            and r["bytes"] <= r["full_bytes"] < 2**63,
            "RUNNER_RESOURCE_BOUND",
        )
        for k in ("sha256", "full_sha256"):
            require(
                type(r[k]) is str and re.fullmatch("[a-f0-9]{64}", r[k]) is not None, "RUNNER_RESOURCE_HASH"
            )
        require(
            type(r["etag"]) is str and re.fullmatch(r'"[A-Za-z0-9_-]{1,64}"', r["etag"]) is not None,
            "ETAG_REQUIRED",
        )
        require(r["entry"] is None or type(r["entry"]) is str and len(r["entry"]) <= 240, "RUNNER_ENTRY")
        require(r["range"] == (f"bytes=0-{r['bytes'] - 1}" if r["kind"] == "gguf" else None), "RUNNER_RANGE")
        archives += int(r["kind"] == "archive")
        if r["kind"] == "archive":
            require(r["bytes"] == r["full_bytes"] and r["sha256"] == r["full_sha256"], "RUNNER_ARCHIVE_PIN")
        require(type(r["edges"]) is list and len(r["edges"]) <= 3, "REDIRECT_POLICY")
        seen = {r["path"]}
        current = r["path"]
        for edge in r["edges"]:
            require(
                type(edge) is list
                and len(edge) == 3
                and edge[0] == current
                and type(edge[1]) is int
                and edge[1] in (301, 302, 303, 307, 308)
                and edge[2] in origin.paths
                and edge[2] not in seen,
                "REDIRECT_POLICY",
            )
            current = edge[2]
            seen.add(current)
    require(archives <= 1 and len(encoded(plan)) <= 16384, "RUNNER_PLAN_BOUND")
    # Canonical copy prevents mutable caller JSON changing authorization mid-operation.
    return cast(dict[str, Any], json.loads(encoded(plan)))


class Runner:
    # Additive adapter seams. The legacy fixture contract remains byte-for-byte data
    # compatible; upstream overrides these instead of mutating process globals.
    contract = RUNNER_CONTRACT
    disk_cap = DISK_CAP
    work_cap = WORK_CAP
    max_physical_attempts = 8
    input_disk_cap = 6 * 65536
    session_prefix = "fixture-"
    session_type = TLSSession
    check_plan = staticmethod(checked_plan)
    hash_plan = staticmethod(plan_hash)

    def __init__(
        self,
        root: Path,
        host: Any,
        origin: TLSFixtureOrigin,
        plan: dict[str, Any],
        *,
        reopen: bool = False,
        event: Callable[[str], None] = lambda _: None,
    ) -> None:
        self.io = bridge()
        self.host, self.origin, self.root = host, origin, root
        origin.valid()
        self.plan = self.check_plan(plan, origin)
        self.plan_digest = self.hash_plan(self.plan, origin)
        self.event = event
        self.cancel_event = threading.Event()
        self.active = False
        self.thread_id = threading.get_ident()
        self.closed_facts = False
        self.parse_end_unknown = False
        self.pending_census: dict[str, Any] | None = None
        self.guard: Any = None
        self.session: TLSSession | None = None
        self.fds: dict[str, int] = {}
        self.inodes: dict[str, tuple[int, int]] = {}
        pfd = anchor(root.parent)
        try:
            if not reopen:
                os.mkdir(root.name, 0o700, dir_fd=pfd)
            fd = os.open(root.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=pfd)
            self.fds["root"] = fd
            require(
                os.fstat(fd).st_uid == os.getuid() and os.fstat(fd).st_mode & 0o077 == 0, "RUNNER_PERMISSIONS"
            )
            require(
                os.fstat(fd).st_dev == os.stat(host.root, follow_symlinks=False).st_dev,
                "RUNNER_VOLUME",
                blocked=True,
            )
            for name in ("control", "session", "output"):
                if not reopen:
                    os.mkdir(name, 0o700, dir_fd=fd)
                self.fds[name] = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            for k, v in self.fds.items():
                s = os.fstat(v)
                self.inodes[k] = (s.st_dev, s.st_ino)
                require(s.st_dev == os.fstat(fd).st_dev, "RUNNER_VOLUME", blocked=True)
            free = os.fstatvfs(fd)
            require(free.f_bavail * free.f_frsize >= (1 << 30) + (2 << 20), "DISK_RESERVE")
            self.guard = self.io.IOGuard(root / "control")
            require(self.guard.acquire(), "RUNNER_BUSY", blocked=True)
            session_name = self.session_prefix + digest(self.plan["operation"].encode())[:16]
            require(
                set(bounded_names(self.fds["root"], 3)) == {"control", "session", "output"},
                "RUNNER_UNKNOWN_OBJECT",
                blocked=True,
            )
            require(
                set(bounded_names(self.fds["control"], 1)) == {"io.lock"},
                "RUNNER_UNKNOWN_OBJECT",
                blocked=True,
            )
            existing_sessions = bounded_names(self.fds["session"], 1)
            require(
                existing_sessions == [session_name] if reopen else not existing_sessions,
                "RUNNER_IDENTITY_CHANGED",
                blocked=True,
            )
            # Bounded control/ledger bootstrap only. No retained input read/hash here.
            self.session = self.session_type(
                root / "session",
                session_name,
                self.plan["budget"],
                self.input_disk_cap,
                origin,
                reopen=reopen,
            )
            db = self.db
            if not reopen:
                db.execute("CREATE TABLE runner (id INTEGER PRIMARY KEY CHECK(id=1), state TEXT NOT NULL)")
                state = {
                    "runner_version": self.contract["package"],
                    "operation": self.plan["operation"],
                    "plan_digest": self.plan_digest,
                    "roots": self.inodes,
                    "session_inode": self.session.inode,
                    "logical": "accepted",
                    "outcome": None,
                    "cancel_ack": False,
                    "work_debit_seconds": 0,
                    "connections": 0,
                    "redirects": 0,
                    "retained_charge": 0,
                    "retained_status": "NOT_MEASURED",
                    "primary_failure": None,
                    "accounting_failure": None,
                    "physical": [],
                    "resources": {
                        r["id"]: {
                            "parses": 0,
                            "job": None,
                            "job_inode": None,
                            "input": None,
                            "publication": None,
                            "result": None,
                        }
                        for r in self.plan["resources"]
                    },
                }
                db.execute("INSERT INTO runner VALUES(1,?)", (encoded(state).decode(),))
                db.commit()
            require(
                db.execute("SELECT length(state) FROM runner WHERE id=1").fetchone()[0] <= 131072,
                "RUNNER_LEDGER_BOUND",
                blocked=True,
            )
            self.state = json.loads(db.execute("SELECT state FROM runner WHERE id=1").fetchone()[0])
            # 0.2.0 could falsely record positive end. Do not migrate/adopt its
            # work or reinterpret its digest. Refuse before any runner write.
            require(
                self.state.get("runner_version") == self.contract["package"],
                "RUNNER_CONTRACT_INCOMPATIBLE",
                blocked=True,
            )
            require(
                self.state["operation"] == self.plan["operation"]
                and self.state["plan_digest"] == self.plan_digest,
                "RUNNER_IDENTITY_CHANGED",
                blocked=True,
            )
            require(
                encoded(self.state["roots"]) == encoded(self.inodes)
                and encoded(self.state["session_inode"]) == encoded(self.session.inode),
                "RUNNER_ROOT_CHANGED",
                blocked=True,
            )
            self._anchors()
            if reopen:
                # A crash may have cleaned an object without saving a new census.
                # Without payload admission only zero is a proven retained lower bound.
                self.state["retained_charge"] = 0
                if self.state["retained_status"] == "CHECKPOINT":
                    self.state["retained_status"] = "STALE"
                self._save()
        except BaseException:
            # No payload has started here. Existing Host holds are never ended by construction.
            if self.session is not None:
                self.session.close()
            if self.guard is not None:
                self.guard.close()
            for fd in self.fds.values():
                os.close(fd)
            self.fds.clear()
            raise
        finally:
            os.close(pfd)

    @property
    def db(self) -> Any:
        require(self.session is not None and self.session.db is not None, "RUNNER_CLOSED")
        assert self.session is not None
        return self.session.db

    def _save(self) -> None:
        free = os.fstatvfs(self.fds["root"])
        require(free.f_bavail * free.f_frsize >= (1 << 30) + (2 << 20), "DISK_RESERVE")
        payload = encoded(self.state)
        require(len(payload) <= 131072, "RUNNER_LEDGER_BOUND", blocked=True)
        try:
            self.db.execute("UPDATE runner SET state=? WHERE id=1", (payload.decode(),))
            self.db.commit()
        except BaseException:
            self.db.rollback()
            # Read exact committed state after a lost ACK; never refund its counters.
            self.state = json.loads(self.db.execute("SELECT state FROM runner WHERE id=1").fetchone()[0])
            raise

    def _anchors(self) -> None:
        require(threading.get_ident() == self.thread_id, "RUNNER_THREAD", blocked=True)
        require(bool(self.fds), "RUNNER_CLOSED")
        for k, fd in self.fds.items():
            s = os.stat(self.root if k == "root" else self.root / k, follow_symlinks=False)
            require(
                stat.S_ISDIR(s.st_mode)
                and (s.st_dev, s.st_ino) == self.inodes[k]
                and s.st_dev == os.stat(self.host.root, follow_symlinks=False).st_dev,
                "RUNNER_ROOT_CHANGED",
                blocked=True,
            )
            require(
                (os.fstat(fd).st_dev, os.fstat(fd).st_ino) == self.inodes[k],
                "RUNNER_ROOT_CHANGED",
                blocked=True,
            )
        self.guard.check()
        require(
            set(bounded_names(self.fds["root"], 3)) == {"control", "session", "output"},
            "RUNNER_UNKNOWN_OBJECT",
            blocked=True,
        )
        require(
            set(bounded_names(self.fds["control"], 1)) == {"io.lock"}, "RUNNER_UNKNOWN_OBJECT", blocked=True
        )
        assert self.session is not None
        self.session.valid()
        require(
            bounded_names(self.fds["session"], 1) == [self.session.root.name],
            "RUNNER_UNKNOWN_OBJECT",
            blocked=True,
        )

    def _work(self) -> None:
        require(self.state["work_debit_seconds"] + 5 <= self.work_cap, "RUNNER_WORK_BUDGET")
        self.state["work_debit_seconds"] += 5
        self._save()

    def cancel(self) -> dict[str, Any]:
        # May be called from another thread; SQLite stays on its controller thread.
        if not self.active and self.state["logical"] in ("completed", "cancelled"):
            return {"status": "ALREADY_" + self.state["logical"].upper(), "acknowledged": True}
        self.cancel_event.set()
        return {"status": "CANCEL_REQUEST_PENDING", "acknowledged": False}

    def _cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def _event(self, name: str) -> None:
        if name in ("connection-attempt", "redirect-follow"):
            k = "connections" if name == "connection-attempt" else "redirects"
            require(self.state[k] < 72, "RUNNER_ATTEMPTS")
            self.state[k] += 1
            self._save()
        self.event(name)
        self._anchors()
        require(not self._cancelled(), "CANCELLED")

    def _disk(self, additional: int = 0) -> dict[str, int]:
        """Bounded stat census, after grant; no unknown file adoption or deletion."""
        self._anchors()
        assert self.session is not None
        self.session.retained()  # First verify Session ownership and its independent sub-cap.
        logical = allocated = objects = charge = directory_bytes = 0
        allocated_inodes: set[tuple[int, int]] = set()

        def account(s: os.stat_result) -> None:
            nonlocal logical, allocated, objects, charge, directory_bytes
            objects += 1
            inode = (s.st_dev, s.st_ino)
            if inode not in allocated_inodes:
                allocated += s.st_blocks * 512
                allocated_inodes.add(inode)
            if stat.S_ISDIR(s.st_mode):
                directory_bytes += s.st_size
                charge += 4096
            else:
                logical += s.st_size
                charge += max(4096, (s.st_size + 4095) // 4096 * 4096)

        for fd in (*self.fds.values(), self.session.fd):
            account(os.fstat(fd))
        control = os.fstat(self.guard.fd)
        require(control.st_size <= 4096, "RUNNER_CONTROL_BOUND", blocked=True)
        account(control)
        for name in bounded_names(self.session.fd, 9):
            account(os.stat(name, dir_fd=self.session.fd, follow_symlinks=False))
        allowed = {v["job"]: v for v in self.state["resources"].values() if v["job"] is not None}
        for name in bounded_names(self.fds["output"], 7):
            s = os.stat(name, dir_fd=self.fds["output"], follow_symlinks=False)
            if name == ".research06.lock":
                require(
                    stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_size <= 4096, "RUNNER_OUTPUT_LOCK"
                )
                account(s)
                continue
            require(
                name in allowed
                and stat.S_ISDIR(s.st_mode)
                and encoded((s.st_dev, s.st_ino)) == encoded(allowed[name]["job_inode"]),
                "RUNNER_OUTPUT_UNKNOWN",
                blocked=True,
            )
            account(s)
            fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.fds["output"])
            try:
                names = bounded_names(fd, 35)
                for n in names:
                    x = os.stat(n, dir_fd=fd, follow_symlinks=False)
                    require(
                        stat.S_ISREG(x.st_mode)
                        and x.st_nlink in (1, 2)
                        and (
                            n in ("manifest.tmp", "result.json")
                            or re.fullmatch("member-[0-9]{4}", n) is not None
                        ),
                        "RUNNER_OUTPUT_UNKNOWN",
                        blocked=True,
                    )
                    account(x)
            finally:
                try:
                    os.close(fd)
                except OSError:
                    self._unknown_end()
                    raise
        free = os.fstatvfs(self.fds["root"])
        available = free.f_bavail * free.f_frsize
        require(objects <= 256 and charge + additional <= DISK_CAP, "RUNNER_DISK_CAP")
        require(available >= (1 << 30) + additional, "DISK_RESERVE")
        return {
            "logical_bytes": logical,
            "directory_logical_bytes": directory_bytes,
            "allocated_bytes": allocated,
            "conditional_charge_bytes": charge,
            "objects": objects,
            "free_bytes": available,
            "reserve_bytes": 1 << 30,
        }

    def _checkpoint(self) -> None:
        self._disk(65536)  # Reserve checkpoint before bounded parser writes.

    def _physical(self) -> dict[str, Any] | None:
        return self.state["physical"][-1] if self.state["physical"] else None

    def _reconcile(self) -> None:
        p = self._physical()
        if p is None or p["state"] == "ended":
            return
        row = self.io.lookup(self.host, self.guard, p["key"])
        if row is None:
            require(p["state"] == "intent", "RUNNER_LEASE_UNKNOWN", blocked=True)
            p["state"] = "ended"
            p["settlement"] = "never_granted"
            self._save()
            return
        if row["state"] != "ended":
            # Acquiring our fence is not proof. Existing recovery observes exact controller.
            self.io.recover(self.host, self.guard)
            row = self.io.lookup(self.host, self.guard, p["key"])
        require(row is not None and row["state"] == "ended", "RUNNER_PHYSICAL_END_UNKNOWN", blocked=True)
        p["state"] = "ended"
        p["settlement"] = row["reason"]
        self._save()

    def _settle(self) -> bool:
        if self.pending_census is not None:
            try:
                self._persist_census()
            except Exception:
                return False
        p = self._physical()
        if p is None or p["state"] == "ended":
            self.closed_facts = False
            return True
        require(
            self.closed_facts
            and self.session is not None
            and not self.session.physical_end_unknown
            and not self.parse_end_unknown,
            "RUNNER_PHYSICAL_END_UNKNOWN",
            blocked=True,
        )
        p["state"] = "physical-settlement-pending"
        try:
            self._save()
            row = self.io.lookup(self.host, self.guard, p["key"])
            if row is None and not p.get("started", False):
                p["state"] = "ended"
                p["settlement"] = "never_granted"
            else:
                self.event("before-finish")
                ended = self.io.finish(self.host, self.guard, p["key"], handles_closed=True)
                self.event("after-finish")
                if not ended:
                    return False
                p["state"] = "ended"
                p["settlement"] = "closed_joined"
            if self.state["logical"] == "result-recorded":
                self.state["logical"] = "completed"
            self._save()
        except Exception:
            # Retain positive facts AND guard through Host/local commit or ACK failure.
            return False
        self.closed_facts = False
        return True

    def settle(self) -> dict[str, Any]:
        require(not self.active, "RUNNER_BUSY", blocked=True)
        self._settle()
        return self.readback()

    def start(self) -> dict[str, Any]:
        require(self.state["logical"] in ("accepted", "waiting"), "EXPLICIT_RESUME_REQUIRED", blocked=True)
        return self.resume()

    def _reservation_bytes(self) -> int:
        return max(0, self.disk_cap - self.state["retained_charge"])

    def resume(self) -> dict[str, Any]:
        require(not self.active, "RUNNER_BUSY", blocked=True)
        self._anchors()
        self.origin.valid()
        require(
            self.plan_digest == self.hash_plan(self.plan, self.origin),
            "RUNNER_IDENTITY_CHANGED",
            blocked=True,
        )
        if self.closed_facts:
            require(self._settle(), "RUNNER_SETTLEMENT_PENDING", blocked=True)
        self._reconcile()
        if self.state["cancel_ack"] and self.state["logical"] != "completed":
            # An acknowledged cancellation remains terminal after unknown-end recovery.
            self.state.update(logical="cancelled", outcome="CANCELLED")
            self._save()
        if self.state["logical"] in ("completed", "cancelled"):
            return self.readback()  # Metadata only; explicit completed replay uses replay().
        if self.state["accounting_failure"] is not None:
            # No cleanup/adoption API exists. A durable accounting blocker cannot
            # disappear on reopen/resume, nor trigger unadmitted payload probing.
            return self.readback()
        if self._cancelled():
            self.state.update(logical="cancelled", cancel_ack=True, outcome="CANCELLED")
            self._save()
            return self.readback()
        require(len(self.state["physical"]) < self.max_physical_attempts, "RUNNER_PHYSICAL_ATTEMPTS")
        p = {
            "key": "research24:" + uuid.uuid4().hex,
            "state": "intent",
            "settlement": None,
            "started": False,
            "disk_bytes": self._reservation_bytes(),
        }
        self.state["physical"].append(p)
        self.state["primary_failure"] = None
        self._save()
        self.closed_facts = True  # Proven no-start until synchronous payload work below.
        self.active = True
        granted = False
        try:
            self._event("before-begin")
            profile = {
                "version": 1,
                "incremental_bytes": self.contract["incremental_bytes"],
                "cpu_millicores": self.contract["cpu_millicores"],
                "processes": self.contract["processes"],
                "scope": self.plan_digest,
            }
            try:
                self.io.begin(self.host, self.guard, p["key"], p["disk_bytes"], profile=profile)
                granted = True
                self._event("after-begin")
            except BaseException:
                row = self.io.lookup(self.host, self.guard, p["key"])
                granted = row is not None and row["state"] == "running"
                raise
            p["state"] = "bound"
            self._save()
            self._event("after-bind")
            self.state["logical"] = "running"
            self._save()
            self._event("before-start")
            p["started"] = True
            self._save()
            self.closed_facts = False
            self._execute()
            self.state["logical"] = "result-recorded"
            self.state["outcome"] = "OBSERVATIONS_RECORDED"
            self._save()
        except Exception as e:
            failure = self._failure(e, "execution")
            self.state["primary_failure"] = failure
            code = failure["code"]
            self.state["outcome"] = code
            if code == "CANCELLED":
                self.state.update(logical="cancelled", cancel_ack=True)
            elif "RESOURCE_WAIT" in code:
                self.state["logical"] = "waiting"
            else:
                self.state["logical"] = "failed" if not getattr(e, "blocked", False) else "blocked-unknown"
            self._save()
        finally:
            try:
                self._finish_attempt(granted)
            finally:
                self.active = False
        return self.readback()

    @staticmethod
    def _failure(error: Exception, phase: str) -> dict[str, Any]:
        code = getattr(error, "code", type(error).__name__)
        return {
            "code": str(getattr(code, "value", code)).upper(),
            "type": type(error).__name__,
            "errno": error.errno if isinstance(error, OSError) else None,
            "blocked": bool(getattr(error, "blocked", False)),
            "phase": phase,
        }

    def _finish_attempt(self, granted: bool) -> None:
        # Stack unwind ended synchronous payload work unless a close failed.
        assert self.session is not None
        if not self.session.physical_end_unknown and not self.parse_end_unknown:
            self.closed_facts = True
        p = self._physical()
        assert p is not None
        if not granted:
            try:
                row = self.io.lookup(self.host, self.guard, p["key"])
            except Exception:
                p["state"] = "admission-unknown"
                self._save()
                return
            if row is None:
                p["state"] = "ended"
                p["settlement"] = "never_granted"
                self.closed_facts = False
                self._save()
                return
            granted = True
        if granted and not self.closed_facts:
            self.state["retained_status"] = "UNKNOWN"
            self.state["retained_charge"] = 0
            p["state"] = "physical-end-unknown"
            self.state["logical"] = "blocked-unknown"
            self.state["outcome"] = "PAYLOAD_END_UNKNOWN"
            self._save()
        if granted and self.closed_facts:
            try:
                stats = self._disk()
            except Exception as error:
                failure = self._failure(error, "final_census")
                self.state["accounting_failure"] = failure
                self.state["retained_status"] = "UNKNOWN"
                self.state["retained_charge"] = 0
                if self.state["primary_failure"] is None:
                    self.state["primary_failure"] = failure
                    self.state["logical"] = "blocked-unknown" if failure["blocked"] else "failed"
                    self.state["outcome"] = failure["code"]
                # Existing failure/cancel and ACK remain primary. The secondary
                # census failure stays separately visible, never a zero-byte fact.
            else:
                self.state["retained_charge"] = stats["conditional_charge_bytes"]
                self.state["disk"] = stats
                self.state["retained_status"] = "CHECKPOINT"
            if self.parse_end_unknown or self.session.physical_end_unknown:
                p["state"] = "physical-end-unknown"
                self.state["logical"] = "blocked-unknown"
                self.state["outcome"] = "PAYLOAD_END_UNKNOWN"
            # _save reads committed state on COMMIT/ACK failure. Preserve the
            # intended census separately so retry cannot forget a known blocker
            # or promote result-recorded before its measurement is durable.
            self.pending_census = json.loads(encoded(self.state))
            self._persist_census()
            if self.parse_end_unknown or self.session.physical_end_unknown:
                return
            self._settle()

    def _persist_census(self) -> None:
        assert self.pending_census is not None
        self.state = json.loads(encoded(self.pending_census))
        self._save()
        self.pending_census = None

    def _execute(self) -> None:
        assert self.session is not None
        self._disk()
        for r in self.plan["resources"]:
            self._event("before-resource")
            rr = self.state["resources"][r["id"]]
            self.session.configure(
                event=self._event, work=self._work, edges=tuple(tuple(e) for e in r["edges"])
            )
            if rr["result"] is not None or rr["publication"] is not None:
                self._replay(r, rr)
                continue
            require(rr["job"] is None, "RUNNER_PARTIAL_OUTPUT", blocked=True)
            self._work()  # Includes bounded cached-input verification before any parse intent.
            transport = self.session.fetch(
                r["path"],
                r["bytes"],
                r["full_bytes"],
                r["sha256"],
                r["etag"],
                prefix=r["kind"] == "gguf",
                cancel=self._cancelled,
            )
            key = "input-" + digest(r["path"].encode())
            row = self.db.execute("SELECT * FROM resources WHERE key=?", (key,)).fetchone()
            require(
                row is not None
                and row[3] == "complete"
                and row[7] == r["sha256"]
                and transport["sha256"] == r["sha256"],
                "RUNNER_INPUT_RECEIPT",
            )
            binding = {"dev": row[5], "ino": row[4], "bytes": r["bytes"], "sha256": row[7], "key": key}
            if rr["input"] is not None:
                require(rr["input"] == binding, "RUNNER_INPUT_CHANGED", blocked=True)
            rr["input"] = binding
            rr["transport"] = {
                **transport,
                "etag": r["etag"],
                "response": self._provenance(r)["response"],
                "fixture_identity_sha256": digest(encoded(self.origin.identity())),
            }
            require(rr["parses"] < 3, "RUNNER_PARSER_ATTEMPTS")
            rr["parses"] += 1
            self._work()
            rr["job"] = "job-" + uuid.uuid4().hex
            self._save()  # Input→resource→job intent BEFORE mkdir or output write.
            self._event("before-staging")
            provenance = self._provenance(r)

            def bound(name: str, inode: tuple[int, int]) -> None:
                require(rr["job"] == name and rr["job_inode"] is None, "RUNNER_JOB_BINDING")
                rr["job_inode"] = inode
                self._save()
                self.event("after-staging")

            def publishing(work: Workspace, payload: bytes) -> None:
                self._event("before-publication")
                self._work()
                publication_clock = Clock(5, self._cancelled)
                files: dict[str, Any] = {}
                for name, inode in work.created.items():
                    b = read_regular(
                        self.root / "output" / work.name / name,
                        LIMITS.member_bytes,
                        checkpoint=publication_clock.check,
                    )
                    s = os.stat(name, dir_fd=work.fd, follow_symlinks=False)
                    require((s.st_dev, s.st_ino) == inode, "RUNNER_JOB_BINDING")
                    files[name] = {"inode": inode, "bytes": len(b), "sha256": digest(b)}
                rr["publication"] = {"sha256": digest(payload), "bytes": len(payload), "files": files}
                self._save()
                self._event("publication-intent")
                publication_clock.check()

            try:
                result = run(
                    r["kind"],
                    self.session.root / key,
                    provenance,
                    self.root / "output",
                    limits=LIMITS,
                    entry=r["entry"],
                    cancel=self._cancelled,
                    input_binding=binding,
                    job_name=rr["job"],
                    bind_job=bound,
                    before_publish=publishing,
                    checkpoint=self._checkpoint,
                    end_unknown=self._unknown_end,
                )
            except BaseException as error:
                if has_unknown_end(error):
                    self._unknown_end()
                raise
            self._event("after-publication")
            if result["published_job"] is None:
                # A normal parser refusal positively cleaned its exact job; retain diagnostic.
                require(
                    not (self.root / "output" / rr["job"]).exists(), "RUNNER_PARTIAL_OUTPUT", blocked=True
                )
                rr["job"] = rr["job_inode"] = rr["publication"] = None
            rr["result"] = result
            self._save()

    def _unknown_end(self) -> None:
        self.parse_end_unknown = True
        self.closed_facts = False

    def _provenance(self, r: dict[str, Any]) -> dict[str, Any]:
        prefix = r["kind"] == "gguf"
        return {
            "kind": "synthetic",
            "url": f"https://{self.origin.hostname}:{self.origin.port}{r['path']}",
            "revision": "local-fixture:" + self.plan_digest,
            "full_bytes": r["full_bytes"],
            "full_sha256": r["full_sha256"],
            "response": {
                "requested_range": f"bytes=0-{r['bytes'] - 1}" if prefix else None,
                "status": 206 if prefix else 200,
                "etag": r["etag"],
                "content_range": f"bytes 0-{r['bytes'] - 1}/{r['full_bytes']}" if prefix else None,
            },
        }

    def _replay(self, r: dict[str, Any], rr: dict[str, Any]) -> None:
        try:
            self._replay_bound(r, rr)
        except BaseException as error:
            if has_unknown_end(error):
                self._unknown_end()
            raise

    def _replay_bound(self, r: dict[str, Any], rr: dict[str, Any]) -> None:
        assert self.session is not None
        self._work()
        clock = Clock(5, self._cancelled)
        binding = rr["input"]
        require(binding is not None, "RUNNER_INPUT_RECEIPT", blocked=True)
        read_regular(self.session.root / binding["key"], 65536, binding=binding, checkpoint=clock.check)
        if rr["job"] is None:
            require(rr["result"] is not None, "RUNNER_DIAGNOSTIC_UNKNOWN", blocked=True)
            validate_result(rr["result"])
            require(rr["result"]["input"] == self._provenance(r), "RUNNER_RESULT_IDENTITY", blocked=True)
            return
        self._disk()
        pub = rr["publication"]
        require(pub is not None and rr["job_inode"] is not None, "RUNNER_PARTIAL_OUTPUT", blocked=True)
        path = self.root / "output" / rr["job"]
        fd = anchor(path)
        try:
            require(
                encoded((os.fstat(fd).st_dev, os.fstat(fd).st_ino)) == encoded(rr["job_inode"]),
                "RUNNER_JOB_BINDING",
                blocked=True,
            )
            require(
                set(bounded_names(fd, 35)) == set(pub["files"]) | {"result.json"},
                "RUNNER_PARTIAL_OUTPUT",
                blocked=True,
            )
            for name, x in pub["files"].items():
                read_regular(
                    path / name,
                    LIMITS.member_bytes,
                    binding={
                        "dev": x["inode"][0],
                        "ino": x["inode"][1],
                        "bytes": x["bytes"],
                        "sha256": x["sha256"],
                    },
                    checkpoint=clock.check,
                )
            data = read_regular(path / "result.json", 65536, checkpoint=clock.check)
            require(
                len(data) == pub["bytes"] and digest(data) == pub["sha256"],
                "RUNNER_PUBLICATION_BINDING",
                blocked=True,
            )
            result = json.loads(data)
            validate_result(result)
            clock.check()
            require(
                result["input"] == self._provenance(r)
                and result["published_job"] == rr["job"]
                and result["hash_scope"].get("observed_sha256") == r["sha256"],
                "RUNNER_RESULT_IDENTITY",
                blocked=True,
            )
            rr["result"] = result
            self._save()
        finally:
            os.close(fd)

    def replay(self) -> dict[str, Any]:
        # Explicit payload verification goes through new admission under the same operation.
        require(self.state["logical"] == "completed", "RUNNER_NOT_COMPLETED")
        self.state["logical"] = "result-recorded"
        self._save()
        return self.resume()

    def readback(self) -> dict[str, Any]:
        require(not self.active, "RUNNER_BUSY", blocked=True)
        require(self.pending_census is None, "RUNNER_ACCOUNTING_PERSISTENCE_PENDING", blocked=True)
        self._anchors()
        return {
            "format_version": "splime-research-runner/2",
            "operation": self.state["operation"],
            "plan_digest": self.plan_digest,
            "logical": self.state["logical"],
            "outcome": self.state["outcome"],
            "cancel_ack": self.state["cancel_ack"],
            "combined_application_debit": self.db.execute("SELECT debit FROM policy").fetchone()[0],
            "work_debit_seconds": self.state["work_debit_seconds"],
            "connections": self.state["connections"],
            "redirects": self.state["redirects"],
            "physical": json.loads(encoded(self.state["physical"])),
            "primary_failure": self.state["primary_failure"],
            "accounting_failure": self.state["accounting_failure"],
            "retained_status": self.state["retained_status"],
            "retained": self.state.get("disk") if self.state["retained_status"] == "CHECKPOINT" else None,
            "retained_last_checkpoint": self.state.get("disk"),
            "reservation_credit_bytes": self.state["retained_charge"],
            "retained_measurement_phase": "payload_closed_before_settlement_metadata_commits",
            "results": {k: v["result"] for k, v in self.state["resources"].items()},
            "wire_bytes": "NOT_MEASURED",
            "global_physical_disk_cap": "NOT_PROVEN",
            "strict_host_total": "NOT_RUN",
            "production_payload_bytes": 0,
            "runtime_qualified": False,
        }

    def close(self) -> None:
        require(threading.get_ident() == self.thread_id, "RUNNER_THREAD", blocked=True)
        require(not self.active, "RUNNER_BUSY", blocked=True)
        p = self._physical()
        require(p is None or p["state"] == "ended", "RUNNER_SETTLEMENT_PENDING", blocked=True)
        assert self.session is not None
        self.session.close()
        self.guard.close()
        for fd in self.fds.values():
            os.close(fd)
        self.fds.clear()
