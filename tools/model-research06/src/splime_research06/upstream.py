"""Versioned research adapter of Runner/Session and the existing HostIO lifecycle."""

from __future__ import annotations
import hashlib
import json
import os
import stat
from pathlib import Path
from typing import Any
from .core import Clock, Refusal, digest, encoded, read_regular, require
from .fd_lifecycle import has_unknown_end, owned_fd
from .inspect import run, validate_result
from .runner import Runner
from .workspace import anchor, bounded_names, Workspace
from .upstream_contract import CONTRACT, PARSER_LIMITS, checked_plan, plan_hash, verify_implementation
from .upstream_connector import Connector
from .upstream_session import Origin, UpstreamSession


def stream_pin(path: Path, cap: int, clock: Clock, binding: dict[str, Any] | None = None) -> dict[str, Any]:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as error:
        error.end_unknown = False  # No descriptor returned: proven no-start.
        raise
    with owned_fd(fd):
        s = os.fstat(fd)
        require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and 0 <= s.st_size <= cap, "STREAM_BOUND")
        result = dict(inode=[s.st_dev, s.st_ino], bytes=s.st_size)
        if binding is not None:
            require(
                result["inode"] == list(binding["inode"]) and s.st_size == binding["bytes"], "STREAM_IDENTITY"
            )
        h = hashlib.sha256()
        n = 0
        while n < s.st_size:
            clock.check()
            b = os.read(fd, min(65536, s.st_size - n))
            require(bool(b), "STREAM_TRUNCATED")
            h.update(b)
            n += len(b)
        require(not os.read(fd, 1), "STREAM_GREW")
        t = os.fstat(fd)
        require(
            (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
            == (t.st_dev, t.st_ino, t.st_size, t.st_mtime_ns, t.st_ctime_ns),
            "STREAM_CHANGED",
        )
        result["sha256"] = h.hexdigest()
        if binding is not None:
            require(result == binding, "STREAM_DIGEST")
        return result


class ResearchRunner(Runner):
    contract = CONTRACT
    disk_cap = CONTRACT["disk_cap"]
    work_cap = CONTRACT["work_cap_seconds"]
    max_physical_attempts = CONTRACT["physical_attempts"]
    input_disk_cap = 37520017
    session_prefix = "research-"
    check_plan = staticmethod(checked_plan)
    hash_plan = staticmethod(plan_hash)

    def __init__(
        self,
        root: Path,
        host: Any,
        plan: dict[str, Any],
        *,
        connector: Any = None,
        reopen: bool = False,
        event: Any = lambda _: None,
        continuation=None,
    ):
        continuation = json.loads(encoded(continuation)) if continuation is not None else None
        self.continuation = continuation
        self.continuation_hash = None
        if continuation is not None:
            from .continuation import active

            require(reopen, "CONTINUATION_REOPEN_ONLY", blocked=True)
            require(
                str(host.root) == continuation["identity"]["host_root"]
                and str(host.home) == continuation["identity"]["home"],
                "CONTINUATION_HOST_IDENTITY",
            )
            self.continuation_hash = active(plan, continuation)
            self.check_plan = lambda value, origin=None: checked_plan(value, legacy=True)
        plan = self.check_plan(plan)
        require(str(root) == plan["store"], "UPSTREAM_STORE_CHANGED", blocked=True)
        self.module_origins = verify_implementation(
            dict(implementation=continuation["implementation"]) if continuation is not None else plan
        )
        self.connector = connector if connector is not None else Connector()
        require(self.connector.scope == plan["scope"], "CONNECTOR_SCOPE")
        self.session_type = lambda *a, **kw: UpstreamSession(*a, plan=plan, continuation=continuation, **kw)
        super().__init__(root, host, Origin(self.connector, plan), plan, reopen=reopen, event=event)

    def authorize(self, resource: str, record: dict[str, Any]) -> str:
        require(not self.active, "RUNNER_BUSY")
        return self.session.authorize(self.resource(resource), record)

    def resource(self, key: str) -> dict[str, Any]:
        r = next((r for r in self.plan["resources"] if r["id"] == key), None)
        require(r is not None, "RESOURCE_UNKNOWN")
        return r

    def perform(self, phase: str, resource: str | None = None, grant: str | None = None) -> dict[str, Any]:
        require(phase in ("headers", "body", "refresh", "replay"), "UPSTREAM_PHASE")
        require(
            not self.active and self.pending_census is None,
            "RUNNER_ACCOUNTING_PERSISTENCE_PENDING",
            blocked=True,
        )
        p = self._physical()
        if p is not None and p["state"] != "ended":
            self._reconcile()  # Exact old-controller end only; never TTL/lock adoption.
        require(p is None or p["state"] == "ended", "RUNNER_SETTLEMENT_PENDING", blocked=True)
        require(self.state["accounting_failure"] is None, "RUNNER_ACCOUNTING_BLOCKED", blocked=True)
        require(not self.state["cancel_ack"], "CANCELLED", blocked=True)
        if phase != "replay":
            self.session.grant(self.resource(resource), grant, phase)
            if phase != "body" or self.state["resources"][resource]["publication"] is None:
                # Refuse stale/used/oversized requests before Host admission or work debit.
                self.session.preflight(self.resource(resource), grant, phase)
        else:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                count = self.db.execute("SELECT replay FROM stage_policy").fetchone()[0]
                require(count < 6, "REPLAY_LIMIT")
                self.db.execute("UPDATE stage_policy SET replay=replay+1")
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise
        self._work()  # One bounded physical admission/settlement control allowance.
        self.state.update(action=dict(phase=phase, resource=resource, grant=grant), logical="accepted")
        self._save()
        # Only this explicit staged entry creates payload authority. Public resume
        # is metadata-only and cannot accidentally execute a retained action.
        return super().resume()

    def start(self) -> dict[str, Any]:
        require(False, "STAGED_PERFORM_REQUIRED", blocked=True)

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
        if (self._cancelled() or self.state["cancel_ack"]) and self.state["logical"] != "completed":
            self.state.update(logical="cancelled", cancel_ack=True, outcome="CANCELLED")
            self._save()
        return self.readback()

    def replay(self) -> dict[str, Any]:
        require(self.state["logical"] == "completed", "RUNNER_NOT_COMPLETED")
        return self.perform("replay")

    def _reservation_bytes(self) -> int:
        return self.disk_cap  # Full new reservation; never treat unknown retained usage as free credit.

    def settle(self) -> dict[str, Any]:
        if (
            self.session.connector_pending
            and self.connector.observe_owned_end()
            and not self.session.fd_end_unknown
            and not self.parse_end_unknown
        ):
            self.session.connector_pending = False
            self.session.physical_end_unknown = False
            self.closed_facts = True
            if self._cancelled():
                self.state.update(logical="cancelled", cancel_ack=True, outcome="CANCELLED")
            self._finish_attempt(True)
        return super().settle()

    def _work(self, n: int = 5) -> None:
        self.session.work(n)
        self.state["work_debit_seconds"] = self.db.execute("SELECT work FROM stage_policy").fetchone()[0]
        self._save()

    def _checkpoint(self) -> None:
        self._anchors()
        v = os.fstatvfs(self.fds["root"])
        require(v.f_bavail * v.f_frsize >= (1 << 30) + 65536, "DISK_RESERVE")
        require(not self._cancelled(), "CANCELLED")

    def _disk(self, additional: int = 0) -> dict[str, int]:
        try:
            return self._disk_bound(additional)
        except BaseException as error:
            if has_unknown_end(error):
                self._unknown_end()
            raise

    def _disk_bound(self, additional: int = 0) -> dict[str, int]:
        self._anchors()
        self.session.retained()
        logical = rounded = allocated = objects = dirs = regular = directory_bytes = 0
        seen = set()

        def account(s: os.stat_result) -> None:
            nonlocal logical, rounded, allocated, objects, dirs, regular, directory_bytes
            require(s.st_dev == self.inodes["root"][0] and s.st_uid == os.getuid(), "CENSUS_VOLUME_OWNER")
            objects += 1
            key = (s.st_dev, s.st_ino)
            if key not in seen:
                allocated += s.st_blocks * 512
                seen.add(key)
            if stat.S_ISDIR(s.st_mode):
                dirs += 1
                directory_bytes += s.st_size
                rounded += max(4096, s.st_blocks * 512)
            else:
                require(stat.S_ISREG(s.st_mode) and s.st_nlink in (1, 2), "CENSUS_UNSAFE")
                logical += s.st_size
                regular += 1
                rounded += max(4096, (s.st_size + 4095) // 4096 * 4096)

        for fd in (*self.fds.values(), self.session.fd):
            account(os.fstat(fd))
        account(os.fstat(self.guard.fd))
        for name in bounded_names(self.session.fd, 9):
            account(os.stat(name, dir_fd=self.session.fd, follow_symlinks=False))
        jobs = {x["job"]: x for x in self.state["resources"].values() if x["job"] is not None}
        for name in bounded_names(self.fds["output"], 7):
            s = os.stat(name, dir_fd=self.fds["output"], follow_symlinks=False)
            if name == ".research06.lock":
                require(stat.S_ISREG(s.st_mode) and s.st_size <= 4096, "CENSUS_UNKNOWN")
                account(s)
                continue
            require(
                name in jobs
                and stat.S_ISDIR(s.st_mode)
                and [s.st_dev, s.st_ino] == list(jobs[name]["job_inode"] or []),
                "CENSUS_UNKNOWN",
                blocked=True,
            )
            account(s)
            fd = anchor(self.root / "output" / name)
            with owned_fd(fd, end_unknown=self._unknown_end, handle="census"):
                indexed = jobs[name]["publication"]
                names = bounded_names(fd, 514)
                if indexed is not None:
                    expected = {
                        x[0]
                        for x in self.db.execute(
                            "SELECT name FROM owned_index WHERE resource=?",
                            (next(k for k, v in self.state["resources"].items() if v is jobs[name]),),
                        )
                    }
                    require(
                        set(names) <= expected | {"result.json", "manifest.tmp"},
                        "CENSUS_UNKNOWN",
                        blocked=True,
                    )
                for n in names:
                    require(
                        n in ("result.json", "manifest.tmp")
                        or n.startswith("member-")
                        and len(n) == 11
                        and n[7:].isdigit(),
                        "CENSUS_UNKNOWN",
                        blocked=True,
                    )
                    st = os.stat(n, dir_fd=fd, follow_symlinks=False)
                    require(
                        st.st_size <= (1 << 20)
                        if n in ("result.json", "manifest.tmp")
                        else st.st_size <= 268435456,
                        "CENSUS_FILE_BOUND",
                    )
                    account(st)
        require(objects <= 600 and dirs <= 12 and regular <= 536, "CENSUS_COUNT")
        require(
            logical + additional <= CONTRACT["logical_cap"]
            and rounded + additional <= CONTRACT["rounded_cap"]
            and allocated + additional <= CONTRACT["allocated_cap"],
            "CENSUS_DISK_BOUND",
        )
        v = os.fstatvfs(self.fds["root"])
        free = v.f_bavail * v.f_frsize
        require(free >= (1 << 30) + additional, "DISK_RESERVE")
        return dict(
            logical_bytes=logical,
            allocated_bytes=allocated,
            conditional_charge_bytes=rounded,
            objects=objects,
            directories=dirs,
            regular_pathnames=regular,
            directory_logical_bytes=directory_bytes,
            free_bytes=free,
            reserve_bytes=1 << 30,
        )

    def _provenance(self, r: dict[str, Any]) -> dict[str, Any]:
        response = self.state["resources"][r["id"]]["transport"]["response"]
        return dict(
            kind=self.plan["scope"],
            url=r["url"],
            revision=r["revision"],
            full_bytes=r["full_bytes"],
            full_sha256=r["full_sha256"],
            response=dict(
                requested_range=r["range"],
                status=response["status"],
                etag=response["headers"]["etag"],
                content_range=response["headers"].get("content-range"),
            ),
        )

    def _execute(self) -> None:
        self._disk()
        action = self.state["action"]
        if action["phase"] == "replay":
            for r in self.plan["resources"]:
                rr = self.state["resources"][r["id"]]
                if rr["publication"] is not None:
                    self._replay(r, rr)
            return
        r = self.resource(action["resource"])
        rr = self.state["resources"][r["id"]]
        if action["phase"] == "body" and rr["publication"] is not None:
            self._replay(r, rr)
            return
        observed = self.session.observe(
            r, action["grant"], action["phase"], cancel=self._cancelled, event=self._event
        )
        self.state["connections"] = self.db.execute("SELECT count(*) FROM attempts").fetchone()[0]
        if action["phase"] in ("headers", "refresh"):
            # Full exact observations are immutable in Session SQLite, not repeated
            # six times inside the bounded Runner state.
            rr["header_observation"] = {k: v for k, v in observed.items() if k != "record"}
            self._save()
            return
        if not observed["replay"] or rr.get("transport") is None:
            rr["transport"] = observed
        require(rr.get("transport") is not None, "INPUT_OBSERVATION_UNKNOWN", blocked=True)
        key = observed["key"]
        row = self.db.execute("SELECT * FROM resources WHERE key=?", (key,)).fetchone()
        require(row is not None and row[3] == "complete" and row[7] == observed["sha256"], "INPUT_RECEIPT")
        binding = dict(inode=[row[5], row[4]], bytes=r["bytes"], sha256=row[7])
        try:
            stream_pin(self.session.root / key, r["bytes"], Clock(30, self._cancelled), binding)
        except BaseException as error:
            if has_unknown_end(error):
                self._unknown_end()
            raise
        rr["input"] = dict(binding, key=key)
        require(rr["job"] is None, "PARTIAL_OUTPUT_REQUIRES_REVIEW", blocked=True)
        require(rr["parses"] < 3, "PARSER_ATTEMPTS")
        rr["parses"] += 1
        self._work(30)
        import uuid

        rr["job"] = "job-" + uuid.uuid4().hex
        self._save()

        def bound(name: str, inode: tuple[int, int]) -> None:
            require(name == rr["job"] and rr["job_inode"] is None, "JOB_BINDING")
            rr["job_inode"] = list(inode)
            self._save()
            self._event("after-staging")

        def publish(work: Workspace, payload: bytes) -> None:
            self._work(5)
            self._event("before-publication")
            clock = Clock(5, self._cancelled)
            index = {}
            for name, inode in work.created.items():
                pin = stream_pin(self.root / "output" / work.name / name, 268435456, clock)
                require(pin["inode"] == list(inode), "PUBLICATION_INODE")
                index[name] = pin
            require(len(encoded(index)) <= 131072, "INDEX_BOUND")
            self.db.execute("BEGIN IMMEDIATE")
            try:
                for name, pin in index.items():
                    self.db.execute(
                        "INSERT INTO owned_index VALUES(?,?,?)", (r["id"], name, encoded(pin).decode())
                    )
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise
            rr["publication"] = dict(
                bytes=len(payload), sha256=digest(payload), index_sha256=digest(encoded(index))
            )
            self._save()
            self._event("publication-intent")
            self._disk(1 << 20)

        try:
            result = self._run_parser(r, row, key, rr, bound, publish)
        except BaseException as error:
            # Includes Workspace construction and prior-report reads before the
            # parser's internal try. Unwinding is not positive FD-end evidence.
            if has_unknown_end(error):
                self._unknown_end()
            raise
        self._event("after-publication")
        if result["published_job"] is None:
            rr["result"] = dict(status=result["status"], failures=result["failures"])
            self._save()  # Retain parser/cleanup diagnostics even for a held partial tree.
            require(
                not (self.root / "output" / rr["job"]).exists(),
                "PARTIAL_OUTPUT_REQUIRES_REVIEW",
                blocked=True,
            )
            rr["job"] = rr["job_inode"] = rr["publication"] = None
        else:
            self._replay(r, rr, charge=False)
        self._save()

    def _run_parser(self, r, row, key, rr, bound, publish):
        return run(
            r["kind"],
            self.session.root / key,
            self._provenance(r),
            self.root / "output",
            limits=PARSER_LIMITS,
            entry=r["entry"],
            cancel=self._cancelled,
            input_binding=dict(dev=row[5], ino=row[4], bytes=r["bytes"], sha256=row[7]),
            job_name=rr["job"],
            bind_job=bound,
            before_publish=publish,
            checkpoint=self._checkpoint,
            end_unknown=self._unknown_end,
            retain_unknown=True,
        )

    @staticmethod
    def _failure(error, phase):
        failure = Runner._failure(error, phase)
        failure["code"] = failure["code"][:64]
        failure["type"] = failure["type"][:64]
        if getattr(error, "cleanup_failures", None):
            failure["cleanup_failures"] = error.cleanup_failures
        if getattr(error, "cleanup_failures", None) or not isinstance(error, (Refusal, OSError)):
            from .workspace import failure_dict

            failure["diagnostic"] = failure_dict(error)
        if getattr(error, "parser_failures", None):
            failure["parser_failures"] = error.parser_failures
        return failure

    def _replay_bound(self, r: dict[str, Any], rr: dict[str, Any], *, charge: bool = True) -> None:
        if charge:
            self._work(30)
        clock = Clock(30, self._cancelled)
        binding = dict(rr["input"])
        key = binding.pop("key")
        stream_pin(self.session.root / key, r["bytes"], clock, binding)
        path = self.root / "output" / rr["job"]
        fd = anchor(path)
        with owned_fd(fd, end_unknown=self._unknown_end, handle="replay"):
            require([os.fstat(fd).st_dev, os.fstat(fd).st_ino] == rr["job_inode"], "JOB_BINDING")
            index = {
                n: json.loads(raw)
                for n, raw in self.db.execute(
                    "SELECT name,record FROM owned_index WHERE resource=?", (r["id"],)
                )
            }
            require(
                len(encoded(index)) <= 131072 and digest(encoded(index)) == rr["publication"]["index_sha256"],
                "INDEX_DRIFT",
            )
            require(set(bounded_names(fd, 514)) == set(index) | {"result.json"}, "PUBLICATION_LAYOUT")
            for name, pin in index.items():
                stream_pin(path / name, 268435456, clock, pin)
            data = read_regular(path / "result.json", 1 << 20, checkpoint=clock.check)
            require(
                len(data) == rr["publication"]["bytes"] and digest(data) == rr["publication"]["sha256"],
                "PUBLICATION_DIGEST",
            )
            result = json.loads(data)
            validate_result(result)
            require(
                result["published_job"] == rr["job"]
                and result["input"] == self._provenance(r)
                and result["hash_scope"]["observed_sha256"] == rr["input"]["sha256"],
                "PUBLICATION_IDENTITY",
            )
            rr["result"] = dict(
                status=result["status"],
                job=rr["job"],
                bytes=len(data),
                sha256=digest(data),
                runtime_qualified=False,
                profile_complete=False,
            )
            self._save()

    def _replay(self, r: dict[str, Any], rr: dict[str, Any], *, charge: bool = True) -> None:
        try:
            self._replay_bound(r, rr, charge=charge)
        except BaseException as error:
            if has_unknown_end(error):
                self._unknown_end()
            raise

    def readback(self) -> dict[str, Any]:
        value = super().readback()
        value.update(
            format_version="splime-staged-research/5",
            continuation=self.continuation_hash,
            historical_carry=self.continuation["historical_carry"] if self.continuation else 0,
            lifetime_application_debit=self.db.execute("SELECT debit FROM policy").fetchone()[0]
            + (self.continuation["historical_carry"] if self.continuation else 0),
            scope=self.plan["scope"],
            work_debit_seconds=self.db.execute("SELECT work FROM stage_policy").fetchone()[0],
            action=self.state.get("action"),
            authorization_count=self.db.execute("SELECT count(*) FROM authorizations").fetchone()[0],
            attempts=self.db.execute("SELECT resource,phase,target FROM attempts ORDER BY seq").fetchall(),
            observations=self.db.execute("SELECT hash FROM observations ORDER BY rowid").fetchall(),
            external_authorization="NONE"
            if self.plan["scope"] == "synthetic"
            else "SEPARATE_APPEND_ONLY_RECORDS",
        )
        return value
