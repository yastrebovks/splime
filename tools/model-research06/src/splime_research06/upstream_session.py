"""Staged adapter of the existing Session; its SQLite is the one lifetime ledger."""

from __future__ import annotations
import hashlib
import json
import os
import re
from pathlib import Path
import sqlite3
from typing import Any
from spl.personal.model_transport import resolve_location
from .core import Clock, Refusal, digest, encoded, require
from .transport import Session
from .upstream_contract import (
    CONTRACT,
    authorization,
    connection_credit,
    plan_hash,
    request_bytes,
    REVALIDATION_HEADERS,
    AUTHORIZATION_RECORD_LIMIT,
    select_headers,
    observation_bytes,
)
from .freshness import stamp, guard as freshness_guard, declared_expiry


class Origin:
    def __init__(self, connector: Any, plan: dict[str, Any]):
        self.connector = connector
        self.plan = plan
        self.host = "staged-research"
        self.port = 443
        self.nonce = plan_hash(plan)
        self.paths = tuple(r["url"] for r in plan["resources"])

    def valid(self) -> None:
        require(self.connector.scope == self.plan["scope"], "CONNECTOR_SCOPE")
        self.connector.valid()


class UpstreamSession(Session):
    def __init__(self, *args: Any, plan: dict[str, Any], continuation=None, **kw: Any):
        self.continuation = continuation
        self.continuation_hash = digest(encoded(continuation)) if continuation is not None else None
        require(
            str(args[0]) == str(Path(plan["store"]) / "session")
            and args[1] == "research-" + digest(plan["operation"].encode())[:16],
            "UPSTREAM_STORE_CHANGED",
            blocked=True,
        )
        if kw.get("reopen", False):
            path = Path(args[0]) / args[1] / "ledger.sqlite"
            require(path.is_file() and not path.is_symlink(), "UPSTREAM_SESSION_IDENTITY", blocked=True)
            reader = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
            try:
                require(
                    reader.execute("SELECT digest FROM stage_policy").fetchall() == [(plan_hash(plan),)]
                    and reader.execute("SELECT budget,disk FROM policy").fetchall() == [(args[2], args[3])],
                    "UPSTREAM_SESSION_IDENTITY",
                    blocked=True,
                )
            except sqlite3.Error as e:
                raise Refusal("UPSTREAM_SESSION_IDENTITY", blocked=True) from e
            finally:
                reader.close()
        super().__init__(*args, contract="staged-upstream/1", **kw)
        self.plan = plan
        self.connector = self.origin.connector
        self.fd_end_unknown = False
        self.connector_pending = False
        try:
            if not kw.get("reopen", False):
                self.db.executescript("""
                CREATE TABLE stage_policy (digest TEXT, work INTEGER, replay INTEGER);
                CREATE TABLE authorizations (seq INTEGER PRIMARY KEY, hash TEXT UNIQUE, previous TEXT, record TEXT);
                CREATE TABLE observations (hash TEXT PRIMARY KEY, record TEXT);
                CREATE TABLE attempts (seq INTEGER PRIMARY KEY, resource TEXT, phase TEXT, target TEXT);
                CREATE TABLE owned_index (resource TEXT, name TEXT, record TEXT, PRIMARY KEY(resource,name));
                CREATE TABLE stage_inputs (resource TEXT PRIMARY KEY, observation TEXT);
                CREATE TABLE refresh_uses (resource TEXT PRIMARY KEY,continuation TEXT,grant_hash TEXT,attempt_seq INTEGER);
                CREATE TABLE request_times (attempt_seq INTEGER PRIMARY KEY,before TEXT,after TEXT,outcome TEXT);
                """)
                self.db.execute("INSERT INTO stage_policy VALUES(?,0,0)", (plan_hash(plan),))
                self.db.commit()
            require(
                self.db.execute("SELECT digest FROM stage_policy").fetchall() == [(plan_hash(plan),)],
                "UPSTREAM_SESSION_IDENTITY",
                blocked=True,
            )
        except BaseException:
            self.close()
            raise

    def work(self, n: int) -> None:
        require(type(n) is int and 0 < n <= 30, "WORK_CREDIT")
        self.db.execute("BEGIN IMMEDIATE")
        try:
            value = self.db.execute("SELECT work FROM stage_policy").fetchone()[0]
            require(value + n <= CONTRACT["work_cap_seconds"], "UPSTREAM_WORK_EXHAUSTED")
            self.db.execute("UPDATE stage_policy SET work=work+?", (n,))
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def _close_payload(self, fd: int) -> None:
        try:
            super()._close_payload(fd)
        except BaseException:
            self.fd_end_unknown = True
            raise

    def observation(self, h: str) -> dict[str, Any]:
        row = self.db.execute("SELECT record FROM observations WHERE hash=?", (h,)).fetchone()
        require(row is not None and digest(row[0].encode()) == h, "OBSERVATION_UNKNOWN")
        return json.loads(row[0])

    def _expected(self, r: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
        require(
            type(record) is dict
            and record.get("version") == 4
            and len(encoded(record)) <= AUTHORIZATION_RECORD_LIMIT,
            "AUTHORIZATION_VERSION",
        )
        expected = authorization(
            self.plan,
            r,
            record.get("phase"),
            record.get("target"),
            observation=record.get("observation"),
            approval=record.get("approval"),
            continuation=self.continuation_hash,
            prior_attempt=record.get("prior_attempt"),
            revalidation=record.get("request_headers") == REVALIDATION_HEADERS,
        )
        require(encoded(record) == encoded(expected), "AUTHORIZATION_DRIFT")
        return expected

    def _refresh_source(self, r: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
        require(self.continuation is not None, "CONTINUATION_REQUIRED", blocked=True)
        source = next((x for x in self.continuation["refresh_sources"] if x["resource"] == r["id"]), None)
        require(
            source is not None
            and record["target"] == source["target"] == r["url"]
            and record["observation"] == source["observation"]
            and record["prior_attempt"] == source["prior_attempt"],
            "REFRESH_BINDING",
            blocked=True,
        )
        require(
            self.db.execute(
                "SELECT resource,phase,target FROM attempts WHERE seq=?", (source["prior_attempt"],)
            ).fetchone()
            == (r["id"], "headers", r["url"]),
            "REFRESH_ATTEMPT_DRIFT",
        )
        old = self.observation(source["observation"])
        require(
            old["resource"] == r["id"] and old["target"] == r["url"] and old["phase"] == "headers",
            "REFRESH_OBSERVATION_DRIFT",
        )
        return source

    def authorize(self, r: dict[str, Any], record: dict[str, Any]) -> str:
        self._expected(r, record)
        h = digest(encoded(record))
        # Idempotent metadata replay never issues new rights/work or performs I/O.
        if self.db.execute("SELECT 1 FROM authorizations WHERE hash=?", (h,)).fetchone():
            return h
        if record["phase"] in ("headers", "refresh"):
            count = self.db.execute(
                "SELECT count(*) FROM attempts WHERE resource=? AND phase='headers'", (r["id"],)
            ).fetchone()[0]
            require(count < CONTRACT["head_nodes"], "ATTEMPTS_EXHAUSTED")
        prior = []
        for oh, raw in self.db.execute("SELECT hash,record FROM observations"):
            require(digest(raw.encode()) == oh, "OBSERVATION_DRIFT")
            prior.append(json.loads(raw))
        target = record["target"]
        if record["phase"] == "refresh":
            self._refresh_source(r, record)
            require(
                not any(
                    json.loads(x[0]).get("phase") == "refresh" and json.loads(x[0]).get("resource") == r["id"]
                    for x in self.db.execute("SELECT record FROM authorizations")
                ),
                "REFRESH_ALREADY_AUTHORIZED",
                blocked=True,
            )
            require(
                not self.db.execute("SELECT 1 FROM refresh_uses WHERE resource=?", (r["id"],)).fetchone(),
                "REFRESH_ALREADY_USED",
                blocked=True,
            )
        elif record["phase"] == "headers":
            parent = next(
                (
                    x
                    for x in prior
                    if digest(encoded(x)) == record["observation"]
                    and x["resource"] == r["id"]
                    and x["phase"] == "headers"
                    and x["status"] in (301, 302, 303, 307, 308)
                    and x.get("location") == target
                ),
                None,
            )
            require(
                target == r["url"] and record["observation"] is None or parent is not None,
                "AUTHORIZATION_UNKNOWN_EDGE",
                blocked=True,
            )
            seen = {x["target"] for x in prior if x["resource"] == r["id"] and x["phase"] == "headers"}
            require(target not in seen, "REDIRECT_CYCLE_OR_HEAD_ALREADY_OBSERVED", blocked=True)
            if parent is not None:
                freshness_guard(parent, target)
        else:
            head = self.observation(record["observation"])
            require(
                head["resource"] == r["id"] and head["target"] == target and head["phase"] == "headers",
                "AUTHORIZATION_OBSERVATION",
            )
            self.check_head(r, head["status"], head["headers"])
            freshness_guard(head, target)
        self.db.execute("BEGIN IMMEDIATE")
        try:
            count = self.db.execute("SELECT count(*) FROM authorizations").fetchone()[0]
            require(count < CONTRACT["auth_records"], "AUTHORIZATION_COUNT")
            work = self.db.execute("SELECT work FROM stage_policy").fetchone()[0]
            require(work + 5 <= CONTRACT["work_cap_seconds"], "UPSTREAM_WORK_EXHAUSTED")
            previous = self.db.execute("SELECT hash FROM authorizations ORDER BY seq DESC LIMIT 1").fetchone()
            self.db.execute(
                "INSERT INTO authorizations VALUES(?,?,?,?)",
                (count + 1, h, previous[0] if previous else None, encoded(record).decode()),
            )
            self.db.execute("UPDATE stage_policy SET work=work+5")
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        return h

    def grant(self, r: dict[str, Any], h: Any, phase: str) -> dict[str, Any]:
        previous = None
        found = None
        for seq, record_hash, prev, raw in self.db.execute("SELECT * FROM authorizations ORDER BY seq"):
            require(prev == previous and digest(raw.encode()) == record_hash, "AUTHORIZATION_LOG_DRIFT")
            previous = record_hash
            if record_hash == h:
                found = json.loads(raw)
        require(found is not None, "NOT_AUTHORIZED", blocked=True)
        require(found.get("version") == 4, "LEGACY_GRANT_NOT_EXECUTABLE", blocked=True)
        self._expected(r, found)
        require(found["phase"] == phase, "AUTHORIZATION_PHASE", blocked=True)
        if phase == "refresh":
            self._refresh_source(r, found)
        return found

    def preflight(self, r: dict[str, Any], h: Any, phase: str) -> dict[str, Any]:
        require(not self.uncertain and not self.physical_end_unknown, "SESSION_OUTCOME_UNKNOWN", blocked=True)
        grant = self.grant(r, h, phase)
        target = grant["target"]
        head = self.observation(grant["observation"]) if phase == "body" else None
        if phase == "refresh":
            require(
                not self.db.execute("SELECT 1 FROM refresh_uses WHERE resource=?", (r["id"],)).fetchone(),
                "REFRESH_ALREADY_USED",
                blocked=True,
            )
        if phase != "body":
            targets = self.db.execute(
                "SELECT target FROM attempts WHERE resource=? AND phase='headers'", (r["id"],)
            ).fetchall()
            require(len(targets) < CONTRACT["head_nodes"], "ATTEMPTS_EXHAUSTED")
            require(phase == "refresh" or (target,) not in targets, "HEAD_RETRY_NOT_ALLOWED", blocked=True)
        # A retained body can be replayed without requesting the expired URL again.
        retained = (
            phase == "body"
            and self.db.execute(
                "SELECT 1 FROM resources WHERE key=? AND state='complete'",
                ("input-" + digest(r["id"].encode()),),
            ).fetchone()
        )
        if head is not None:
            self.check_head(r, head["status"], head["headers"])
        if phase != "refresh" and grant["observation"] is not None and not retained:
            freshness_guard(self.observation(grant["observation"]), target)
        request_bytes(
            r,
            target,
            phase,
            validator=head["headers"]["etag"] if head else None,
            fixture_nonce=self.connector.origin.nonce if self.plan["scope"] == "synthetic" else None,
            revalidation=bool(grant["request_headers"]),
        )
        return grant

    @staticmethod
    def check_head(r: dict[str, Any], status: int, headers: dict[str, str]) -> None:
        # Strict discovery profile: full representation metadata, never a ranged HEAD.
        require(status not in (405, 501), "HEAD_UNSUPPORTED", blocked=True)
        require(status == 200, "HEAD_STATUS", blocked=True)
        require(
            "transfer-encoding" not in headers and headers.get("content-encoding", "identity") == "identity",
            "HEAD_FRAMING",
            blocked=True,
        )
        require(
            re.fullmatch(r"[0-9]{1,20}", headers.get("content-length", "")) is not None,
            "HEAD_LENGTH_REQUIRED",
            blocked=True,
        )
        require(int(headers["content-length"]) == r["full_bytes"], "HEAD_LENGTH", blocked=True)
        require("content-range" not in headers, "HEAD_RANGE", blocked=True)
        require(
            re.fullmatch(r'"[\x21\x23-\x7e]{1,254}"', headers.get("etag", "")) is not None,
            "STRONG_VALIDATOR_REQUIRED",
            blocked=True,
        )

    @staticmethod
    def check_response(r: dict[str, Any], status: int, headers: dict[str, str]) -> None:
        require(status == (206 if r["kind"] == "gguf" else 200), "RESPONSE_STATUS", blocked=True)
        require(
            "transfer-encoding" not in headers
            and headers.get("content-encoding", "identity") == "identity"
            and re.fullmatch(r"[0-9]{1,20}", headers.get("content-length", "")) is not None,
            "RESPONSE_FRAMING",
            blocked=True,
        )
        require(int(headers["content-length"]) == r["bytes"], "RESPONSE_LENGTH")
        require(
            re.fullmatch(r'"[\x21\x23-\x7e]{1,254}"', headers.get("etag", "")) is not None,
            "STRONG_VALIDATOR_REQUIRED",
            blocked=True,
        )
        require(
            headers.get("content-range")
            == (f"bytes 0-{r['bytes'] - 1}/{r['full_bytes']}" if r["kind"] == "gguf" else None),
            "RESPONSE_RANGE",
        )

    def credit(
        self, r: dict[str, Any], phase: str, target: str, *, grant: Any = None, before: Any = None
    ) -> int:
        self.retained()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            stored_phase = "headers" if phase == "refresh" else phase
            targets = self.db.execute(
                "SELECT target FROM attempts WHERE resource=? AND phase=?", (r["id"], stored_phase)
            ).fetchall()
            require(
                len(targets) < CONTRACT["head_nodes" if stored_phase == "headers" else "get_attempts"],
                "ATTEMPTS_EXHAUSTED",
            )
            if phase == "refresh":
                self._refresh_source(r, grant)
                require(
                    not self.db.execute("SELECT 1 FROM refresh_uses WHERE resource=?", (r["id"],)).fetchone(),
                    "REFRESH_ALREADY_USED",
                    blocked=True,
                )
            else:
                require(
                    phase != "headers" or (target,) not in targets, "HEAD_RETRY_NOT_ALLOWED", blocked=True
                )
            debit = self.db.execute("SELECT debit FROM policy").fetchone()[0]
            work = self.db.execute("SELECT work FROM stage_policy").fetchone()[0]
            require(debit + connection_credit() <= self.budget, "APPLICATION_BUDGET")
            require(work + 5 <= CONTRACT["work_cap_seconds"], "UPSTREAM_WORK_EXHAUSTED")
            seq = self.db.execute(
                "INSERT INTO attempts(resource,phase,target) VALUES(?,?,?)", (r["id"], stored_phase, target)
            ).lastrowid
            if phase == "refresh":
                self.db.execute(
                    "INSERT INTO refresh_uses VALUES(?,?,?,?)",
                    (r["id"], self.continuation_hash, digest(encoded(grant)), seq),
                )
            self.db.execute(
                "INSERT INTO request_times VALUES(?,?,NULL,NULL)", (seq, encoded(before or stamp()).decode())
            )
            self.db.execute("UPDATE policy SET debit=debit+?", (connection_credit(),))
            self.db.execute("UPDATE stage_policy SET work=work+5")
            self.db.commit()
            return seq
        except BaseException:
            self.db.rollback()
            raise

    def _headers(self, sock: Any, clock: Clock) -> tuple[int, dict[str, str], str]:
        buf = bytearray()
        while not buf.endswith(b"\r\n\r\n"):
            clock.check()
            require(len(buf) < CONTRACT["header_credit"], "HEADER_LIMIT")
            b = sock.recv(1)
            require(bool(b), "SHORT_HEADERS")
            buf.extend(b)
        try:
            lines = buf.decode("ascii").split("\r\n")
            require(re.fullmatch(r"HTTP/1\.[01] [0-9]{3}( [ -~]*)?", lines[0]) is not None, "HTTP_STATUS")
            status = int(lines[0].split()[1])
            headers = {}
            for line in lines[1:-2]:
                k, sep, v = line.partition(":")
                k = k.lower()
                require(
                    bool(sep)
                    and re.fullmatch("[a-z0-9-]{1,64}", k) is not None
                    and k not in headers
                    and all(32 <= ord(c) <= 126 for c in v),
                    "HTTP_HEADER",
                )
                headers[k] = v.strip()
        except UnicodeError as e:
            raise Refusal("HTTP_HEADER_ENCODING") from e
        selected = select_headers(headers)
        return status, selected, digest(buf)

    def observe(
        self,
        r: dict[str, Any],
        h: str,
        phase: str,
        *,
        cancel: Any = lambda: False,
        event: Any = lambda _: None,
    ) -> dict[str, Any]:
        require(not self.uncertain and not self.physical_end_unknown, "SESSION_OUTCOME_UNKNOWN", blocked=True)
        grant = self.preflight(r, h, phase)
        target = grant["target"]
        self.origin.valid()
        require(self.busy.acquire(blocking=False), "SESSION_BUSY")
        clock = Clock(30, cancel)
        fd = -1
        created = None
        key = "input-" + digest(r["id"].encode())
        row = None
        failure = None
        attempt_seq = None
        before = None
        try:
            self.connector.validate_url(target)
            head = self.observation(grant["observation"]) if phase == "body" else None
            if head is not None:
                self.check_head(r, head["status"], head["headers"])
                require(head["target"] == target and head["resource"] == r["id"], "AUTHORIZATION_OBSERVATION")
                row = self.db.execute("SELECT * FROM resources WHERE key=?", (key,)).fetchone()
                ident = encoded(r).decode()
                if row is not None:
                    require(row[1] == ident, "RESOURCE_IDENTITY_CHANGED")
                if row is not None and row[3] == "complete":
                    response = self.db.execute(
                        "SELECT observation FROM stage_inputs WHERE resource=?", (r["id"],)
                    ).fetchone()
                    require(response is not None, "INPUT_OBSERVATION_UNKNOWN", blocked=True)
                    return dict(
                        status="BODY_RETAINED",
                        key=key,
                        sha256=row[7],
                        bytes=row[6],
                        replay=True,
                        response=self.observation(response[0]),
                    )
                if row is not None:
                    self._remove_partial(key, row)
                else:
                    self.db.execute(
                        "INSERT INTO resources VALUES(?,?,0,'new',NULL,NULL,0,NULL)", (key, ident)
                    )
                    self.db.commit()
            request = request_bytes(
                r,
                target,
                phase,
                validator=head["headers"]["etag"] if head else None,
                fixture_nonce=self.connector.origin.nonce if self.plan["scope"] == "synthetic" else None,
                revalidation=bool(grant["request_headers"]),
            )
            clock.check()
            event("before-connection-credit")
            if phase != "refresh" and grant["observation"] is not None:
                freshness_guard(self.observation(grant["observation"]), target)
            before = stamp()
            attempt_seq = self.credit(r, phase, target, grant=grant, before=before)
            event("after-connection-credit")
            sock = self.connector.connect(target, clock)
            event("before-send")
            clock.check()
            if phase != "refresh" and grant["observation"] is not None:
                freshness_guard(self.observation(grant["observation"]), target)
            sock.sendall(request)
            event("after-send")
            status, headers, hh = self._headers(sock, clock)
            location = resolve_location(target, headers["location"]) if "location" in headers else None
            obs = dict(
                resource=r["id"],
                phase="headers" if phase == "refresh" else phase,
                action=phase,
                continuation=self.continuation_hash,
                refresh_of=grant["observation"] if phase == "refresh" else None,
                request_headers=grant["request_headers"],
                timing=dict(before=before, after_headers=stamp(), scope="REQUEST_THROUGH_RESPONSE_HEADERS"),
                declared=declared_expiry(location if location is not None else target),
                target=target,
                status=status,
                headers=headers,
                headers_sha256=hh,
                location=location,
                range=r["range"] if phase == "body" else None,
                body_reads=0,
            )
            raw = observation_bytes(obs)
            oh = digest(raw)
            self.db.execute("INSERT OR IGNORE INTO observations VALUES(?,?)", (oh, raw.decode()))
            self.db.commit()
            if phase in ("headers", "refresh"):
                return dict(
                    status="HEADER_OBSERVED" if status not in (405, 501) else "HEAD_UNSUPPORTED",
                    observation=oh,
                    record=obs,
                    no_follow=True,
                    body_reads=0,
                )
            require(
                status not in (301, 302, 303, 307, 308),
                "REDIRECT_REQUIRES_HEADER_AUTHORIZATION",
                blocked=True,
            )
            self.check_response(r, status, headers)
            require(headers["etag"] == head["headers"]["etag"], "RESPONSE_IDENTITY")
            self.db.execute("INSERT OR REPLACE INTO stage_inputs VALUES(?,?)", (r["id"], oh))
            self.db.commit()
            require(self.retained()["retained_input_bytes"] + r["bytes"] <= self.disk_cap, "INPUT_DISK_CAP")
            fd = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self.fd)
            st = os.fstat(fd)
            created = (st.st_dev, st.st_ino)
            self.db.execute(
                "UPDATE resources SET state='active',inode=?,dev=? WHERE key=?", (st.st_ino, st.st_dev, key)
            )
            self.db.commit()
            self.charge(r["bytes"] + 1)
            event("after-body-credit")
            n = 0
            hasher = hashlib.sha256()
            while n < r["bytes"]:
                clock.check()
                v = os.fstatvfs(self.fd)
                require(v.f_bavail * v.f_frsize >= (1 << 30) + 65536, "DISK_RESERVE")
                event("before-read")
                b = sock.recv(min(65536, r["bytes"] - n))
                event("after-read")
                require(bool(b), "SHORT_BODY")
                hasher.update(b)
                pos = 0
                while pos < len(b):
                    m = os.write(fd, b[pos:])
                    require(m > 0, "SHORT_WRITE")
                    pos += m
                n += len(b)
            clock.check()
            require(not sock.recv(1), "EXTRA_BODY")
            hashvalue = hasher.hexdigest()
            require(r["kind"] == "gguf" or hashvalue == r["full_sha256"], "HTTP_HASH")
            os.fsync(fd)
            self._close_payload(fd)
            fd = -1
            self.db.execute(
                "UPDATE resources SET state='complete',written=?,hash=? WHERE key=?", (n, hashvalue, key)
            )
            self.db.commit()
            event("after-input-commit")
            return dict(
                status="BODY_OBSERVED",
                key=key,
                sha256=hashvalue,
                bytes=n,
                replay=False,
                response=obs,
                full_file_integrity="NOT_VERIFIED" if r["kind"] == "gguf" else "MATCHED_METADATA_PIN",
            )
        except BaseException as e:
            failure = e
            raise
        finally:
            errors = []
            if fd >= 0:
                try:
                    self._close_payload(fd)
                except BaseException as e:
                    errors.append(e)
            try:
                self.connector.close_owned()
            except BaseException as e:
                errors.append(e)
            if not self.connector.end_proven:
                self.connector_pending = True
                self.physical_end_unknown = True
            if failure is not None and phase == "body" and not self.physical_end_unknown:
                try:
                    self.db.rollback()
                    row = self.db.execute("SELECT * FROM resources WHERE key=?", (key,)).fetchone()
                    if row is not None and row[3] != "complete":
                        self._remove_partial(key, row, created)
                except BaseException as e:
                    self.uncertain = True
                    errors.append(e)
            if attempt_seq is not None:
                try:
                    self.db.execute(
                        "UPDATE request_times SET after=?,outcome=? WHERE attempt_seq=? AND after IS NULL",
                        (
                            encoded(
                                dict(
                                    at=stamp(),
                                    physical_end_proven=self.connector.end_proven and not self.fd_end_unknown,
                                )
                            ).decode(),
                            "COMPLETED" if failure is None and not errors else "ERROR",
                            attempt_seq,
                        ),
                    )
                    self.db.commit()
                except BaseException as e:
                    errors.append(e)
            self.busy.release()
            if errors:
                self.physical_end_unknown = self.physical_end_unknown or not self.connector.end_proven
                from .fd_lifecycle import append_cleanup, cleanup_record

                if failure is not None:
                    append_cleanup(failure, [cleanup_record(e, "request-cleanup") for e in errors])
                else:
                    primary = errors[0]
                    append_cleanup(primary, [cleanup_record(e, "request-cleanup") for e in errors[1:]])
                    raise primary
