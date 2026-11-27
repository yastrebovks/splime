"""Only an owned loopback listener capability can fetch. Production is disabled, budget zero.

Ledger debits conservative response-header credit and each body allowance BEFORE reads.
Unknown crash credit is never refunded; retries/reopen cannot reset attempts or debits.
"""

from __future__ import annotations

import fcntl
import errno
import hashlib
import ipaddress
import os
import re
import socket
import sqlite3
import ssl
import stat
import time
import threading
import sys
from pathlib import Path
from dataclasses import dataclass
from typing import Any, Callable, Protocol, Iterator
from collections.abc import Collection
from contextlib import contextmanager
from urllib.parse import urlsplit

from .core import Clock, Refusal, digest, encoded, require
from .workspace import anchor, bounded_names


def production_fetch(*args: Any, **kwargs: Any) -> None:
    raise Refusal("PRODUCTION_PAYLOAD_NOT_AUTHORIZED", blocked=True)


def https_url_policy(url: str, allowlist: set[str], context: ssl.SSLContext) -> str:
    p = urlsplit(url)
    require(
        url in allowlist
        and p.scheme == "https"
        and p.hostname is not None
        and not p.username
        and not p.password
        and p.port in (None, 443)
        and not p.fragment
        and not p.query
        and "%" not in p.netloc
        and "\\" not in url,
        "HTTPS_URL_POLICY",
    )
    require(
        context.check_hostname
        and context.verify_mode == ssl.CERT_REQUIRED
        and context.minimum_version >= ssl.TLSVersion.TLSv1_2,
        "TLS_POLICY",
    )
    return str(p.hostname)


def https_boundary(
    url: str,
    allowlist: set[str],
    resolved: list[str],
    peer: str,
    context: ssl.SSLContext,
    server_hostname: str,
    tls_version: str,
) -> dict[str, Any]:
    """Controlled boundary proof, not a network connection or external TLS test."""
    hostname = https_url_policy(url, allowlist, context)
    require(0 < len(resolved) <= 16, "DNS_BOUND")
    ips = [ipaddress.ip_address(x) for x in resolved]
    require(all(x.is_global and not getattr(x, "ipv4_mapped", None) for x in ips), "DNS_NOT_PUBLIC")
    connected = ipaddress.ip_address(peer)
    require(connected in ips and connected.is_global, "PEER_NOT_PINNED")
    require(
        context.check_hostname
        and context.verify_mode == ssl.CERT_REQUIRED
        and server_hostname == hostname
        and tls_version in ("TLSv1.2", "TLSv1.3"),
        "TLS_POLICY",
    )
    return {
        "status": "PASS_CONTROLLED_BOUNDARY",
        "external_https": "NOT_RUN",
        "public_peer": peer,
        "proxy_auth_cookies": "ABSENT_BY_TRANSPORT_CONSTRUCTION",
    }


class PeerHandle(Protocol):
    def getpeername(self) -> tuple[str, int]: ...
    def close(self) -> None: ...


class TLSHandle(PeerHandle, Protocol):
    def version(self) -> str: ...


def controlled_https_connect(
    url: str,
    allowlist: set[str],
    context: ssl.SSLContext,
    resolve: Callable[[str, int, float], list[str]],
    connect_ip: Callable[[str, int, float], PeerHandle],
    wrap_tls: Callable[[PeerHandle, ssl.SSLContext, str], TLSHandle],
) -> TLSHandle:
    """Executable connector boundary for injected controlled fixtures ONLY.

    No default resolver/socket adapter exists here, no production entrypoint calls it.
    All DNS answers are checked, connection receives the checked numeric IP, TLS gets
    the original SNI/verified context, and peer is checked before and after TLS.
    A real resolver's physical end/admission must be qualified before future activation.
    """
    hostname = https_url_policy(url, allowlist, context)
    clock = Clock(5)
    addresses = resolve(str(hostname), 443, 2.0)
    clock.check()
    require(bool(addresses), "DNS_BOUND")
    https_boundary(url, allowlist, addresses, addresses[0], context, str(hostname), "TLSv1.3")
    raw = connect_ip(addresses[0], 443, 2.0)
    wrapped = None
    try:
        clock.check()
        require(raw.getpeername()[1] == 443 and raw.getpeername()[0] == addresses[0], "PEER_NOT_PINNED")
        wrapped = wrap_tls(raw, context, str(hostname))
        clock.check()
        peer, port = wrapped.getpeername()
        require(port == 443, "PEER_NOT_PINNED")
        https_boundary(url, allowlist, addresses, peer, context, str(hostname), wrapped.version())
        return wrapped
    except BaseException:
        if wrapped is not None:
            wrapped.close()
        raw.close()
        raise


@dataclass(frozen=True, init=False)
class FixtureOrigin:
    listener: socket.socket
    host: str
    port: int
    nonce: str
    paths: frozenset[str]

    def __init__(self, listener: socket.socket, nonce: str, paths: set[str]) -> None:
        # SO_ACCEPTCONN is not implemented by Darwin getsockopt. The trusted fixture
        # harness passes its bound listener FD; never an arbitrary hostname/URL.
        require(
            listener.family == socket.AF_INET
            and listener.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) == socket.SOCK_STREAM,
            "OWNED_LISTENER_REQUIRED",
        )
        try:
            listener.getpeername()
        except OSError as e:
            require(e.errno == errno.ENOTCONN, "OWNED_LISTENER_REQUIRED")
        else:
            raise Refusal("OWNED_LISTENER_REQUIRED")
        host, port = listener.getsockname()[:2]
        require(host == "127.0.0.1" and 0 < port < 65536, "FIXTURE_ORIGIN")
        require(re.fullmatch("[a-f0-9]{32}", nonce) is not None, "FIXTURE_NONCE")
        require(
            0 < len(paths) <= 32 and all(re.fullmatch(r"/[A-Za-z0-9/_-]{1,128}", p) for p in paths),
            "FIXTURE_PATH",
        )
        for name, value in {
            "listener": listener,
            "host": host,
            "port": port,
            "nonce": nonce,
            "paths": frozenset(paths),
        }.items():
            object.__setattr__(self, name, value)

    def valid(self) -> None:
        require(
            self.listener.fileno() >= 0
            and self.host == "127.0.0.1"
            and self.listener.getsockname() == (self.host, self.port),
            "FIXTURE_ORIGIN",
        )


class LocalOrigin(Protocol):
    @property
    def host(self) -> str: ...
    @property
    def port(self) -> int: ...
    @property
    def nonce(self) -> str: ...
    @property
    def paths(self) -> Collection[str]: ...
    def valid(self) -> None: ...


class Session:
    """Single writer, bounded ledger/input store. Root must be NEW, or exact prior owned root.

    Trusted parent/root is not exposed to a hostile same-UID process. NOFOLLOW and inode
    checks handle filesystem substitution; this is not an OS sandbox against its owner.
    """

    def __init__(
        self,
        parent: Path,
        name: str,
        budget: int,
        disk_cap: int,
        origin: LocalOrigin,
        *,
        reopen: bool = False,
        contract: str = "fixture-v1",
    ) -> None:
        require(contract in ("fixture-v1", "staged-upstream/1"), "SESSION_CONTRACT")
        staged = contract == "staged-upstream/1"
        self.ledger_cap = (2 if staged else 1) << 20
        self.metadata_cap = 2 * self.ledger_cap
        prefix = "research-" if staged else "fixture-"
        require(re.fullmatch(prefix + r"[a-f0-9]{16}", name) is not None, "SESSION_NAME")
        if staged and reopen:
            # Refuse incompatible persisted schemas before SQLite recovery or writes.
            path = parent / name / "ledger.sqlite"
            require(path.is_file() and not path.is_symlink(), "SESSION_CONTRACT")
            reader = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
            try:
                try:
                    require(
                        reader.execute("SELECT version FROM session_contract").fetchall() == [(contract,)],
                        "SESSION_CONTRACT",
                    )
                except sqlite3.Error as error:
                    raise Refusal("SESSION_CONTRACT", blocked=True) from error
            finally:
                reader.close()
        require(
            type(budget) is int
            and 0 <= budget <= (134217728 if staged else 67108864)
            and type(disk_cap) is int
            and 0 < disk_cap <= 37520017,
            "FIXTURE_BUDGET",
        )
        self.pfd, self.fd, self.lock = anchor(parent), -1, -1
        self.db: sqlite3.Connection | None = None
        self.root = parent / name
        self.origin, self.disk_cap, self.budget = origin, disk_cap, budget
        self.fixture_identity = (origin.host, origin.port, origin.nonce, origin.paths)
        self.busy = threading.Lock()
        self.uncertain = False
        self.physical_end_unknown = False
        try:
            if not reopen:
                os.mkdir(name, 0o700, dir_fd=self.pfd)
            self.fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.pfd)
            opened = os.fstat(self.fd)
            self.inode = (opened.st_dev, opened.st_ino)
            require(self._root_inode() == self.inode, "SESSION_ROOT_CHANGED")
            require(
                os.fstat(self.fd).st_uid == os.getuid() and os.fstat(self.fd).st_mode & 0o077 == 0,
                "SESSION_PERMISSIONS",
            )
            flags = os.O_RDWR | os.O_NOFOLLOW | (0 if reopen else os.O_CREAT | os.O_EXCL)
            self.lock = os.open("owner.lock", flags, 0o600, dir_fd=self.fd)
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            # SQLite must not create/open a symlink. Parent remains private under this lock.
            for obj in ("ledger.sqlite", "ledger.sqlite-journal"):
                try:
                    s = os.stat(obj, dir_fd=self.fd, follow_symlinks=False)
                    require(
                        stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_uid == os.getuid(),
                        "LEDGER_UNSAFE",
                    )
                    require(s.st_size <= self.ledger_cap, "LEDGER_SIZE_LIMIT", blocked=True)
                except FileNotFoundError:
                    require(obj != "ledger.sqlite" or not reopen, "LEDGER_MISSING")
            self.db = sqlite3.connect(self.root / "ledger.sqlite", timeout=0)
            self.db.execute("PRAGMA journal_mode=DELETE")
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.execute("PRAGMA max_page_count=" + str(self.ledger_cap // 4096))
            if not reopen:
                self.db.executescript(
                    "CREATE TABLE policy (budget INTEGER, disk INTEGER, debit INTEGER);"
                    "CREATE TABLE resources (key TEXT PRIMARY KEY, identity TEXT, attempts INTEGER, "
                    "state TEXT, inode INTEGER, dev INTEGER, written INTEGER, hash TEXT);"
                )
                if staged:
                    self.db.execute("CREATE TABLE session_contract (version TEXT NOT NULL)")
                    self.db.execute("INSERT INTO session_contract VALUES(?)", (contract,))
                self.db.execute("INSERT INTO policy VALUES(?,?,0)", (budget, disk_cap))
                self.db.commit()
            row = self.db.execute("SELECT budget,disk FROM policy").fetchone()
            require(row == (budget, disk_cap), "SESSION_POLICY_CHANGED")
        except BaseException:
            self.close()
            raise

    def _root_inode(self) -> tuple[int, int]:
        s = os.stat(self.root.name, dir_fd=self.pfd, follow_symlinks=False)
        require(stat.S_ISDIR(s.st_mode), "SESSION_ROOT_CHANGED")
        return s.st_dev, s.st_ino

    def valid(self) -> None:
        require(self._root_inode() == self.inode, "SESSION_ROOT_CHANGED")

    def retained(self) -> dict[str, int]:
        if self.db is None:
            raise Refusal("SESSION_CLOSED")
        self.valid()
        rows = {row[0]: row for row in self.db.execute("SELECT * FROM resources")}
        logical = allocated = metadata = 0
        names = bounded_names(self.fd, 9)
        for name in names:
            s = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
            require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1, "SESSION_UNSAFE_OBJECT")
            allocated += s.st_blocks * 512
            if name in ("owner.lock", "ledger.sqlite", "ledger.sqlite-journal"):
                metadata += s.st_size
                continue
            require(
                name in rows and (s.st_ino, s.st_dev) == (rows[name][4], rows[name][5]),
                "STALE_OWNERSHIP_UNKNOWN",
            )
            logical += s.st_size
        require(logical <= self.disk_cap and metadata <= self.metadata_cap, "SESSION_DISK_CAP")
        return {"retained_input_bytes": logical, "metadata_bytes": metadata, "allocated_bytes": allocated}

    def close(self) -> None:
        require(self.busy.acquire(blocking=False), "SESSION_BUSY")
        try:
            # Releasing ownership while a synchronous fetch/close is still active
            # would turn a logical failure into a second physical writer.
            require(not self.physical_end_unknown, "INPUT_PHYSICAL_END_UNKNOWN", blocked=True)
            if self.db is not None:
                self.db.close()
                self.db = None
            for attr in ("lock", "fd", "pfd"):
                fd = getattr(self, attr, -1)
                if fd >= 0:
                    os.close(fd)
                    setattr(self, attr, -1)
        finally:
            self.busy.release()

    def charge(self, n: int) -> None:
        require(type(n) is int and n >= 0, "APPLICATION_CREDIT")
        if self.db is None:
            raise Refusal("SESSION_CLOSED")
        self.valid()
        self.retained()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            debit = self.db.execute("SELECT debit FROM policy").fetchone()[0]
            require(debit + n <= self.budget, "APPLICATION_BUDGET")
            self.db.execute("UPDATE policy SET debit=debit+?", (n,))
            self.db.commit()
        except BaseException as e:
            try:
                self.db.rollback()
            except BaseException as cleanup:
                self.uncertain = True
                e.add_note("credit rollback unknown: " + repr(cleanup))
            raise

    def _close_payload(self, fd: int) -> None:
        # A close error does not establish whether the descriptor is still live.
        # Preserve the primary read/write failure and keep ownership either way.
        original = sys.exception()
        try:
            os.close(fd)
        except BaseException as close_error:
            self.physical_end_unknown = True
            if original is not None:
                original.add_note("input close outcome unknown: " + repr(close_error))
                raise original from close_error
            raise

    @contextmanager
    def _socket(self) -> Iterator[socket.socket]:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            yield sock
        finally:
            original = sys.exception()
            try:
                sock.close()
            except BaseException as close_error:
                self.physical_end_unknown = True
                if original is not None:
                    original.add_note("socket close outcome unknown: " + repr(close_error))
                    raise original from close_error
                raise

    def _event(self, name: str) -> None:
        """Protected local adapter checkpoint; never an external proof."""

    def _clock_seconds(self) -> int:
        return 30

    def _connection_credit(self) -> None:
        self.charge(16384)

    @contextmanager
    def _connected(self, clock: Clock) -> Iterator[socket.socket]:
        with self._socket() as sock:
            sock.settimeout(min(2, max(0.001, clock.end - time.monotonic())))
            sock.connect((self.origin.host, self.origin.port))
            require(sock.getpeername() == (self.origin.host, self.origin.port), "FIXTURE_PEER")
            yield sock

    def _request(self, current: str, expected_bytes: int, prefix: bool, etag: str) -> bytes:
        return (
            f"GET {current} HTTP/1.1\r\nHost: 127.0.0.1:{self.origin.port}\r\n"
            f"X-SPLime-Fixture: {self.origin.nonce}\r\nAccept-Encoding: identity\r\n"
            + (f"Range: bytes=0-{expected_bytes - 1}\r\n" if prefix else "")
            + "Connection: close\r\n\r\n"
        ).encode()

    def _final_response(self, current: str) -> None:
        pass

    def _redirect(self, current: str, target: str, status: int, hop: int) -> None:
        require(hop < 3 and target in self.origin.paths, "REDIRECT_POLICY")

    def _remove_partial(self, key: str, row: tuple[Any, ...], created: tuple[int, int] | None = None) -> None:
        if self.db is None:
            raise Refusal("SESSION_CLOSED")
        _, _, _, state, ino, dev, written, _ = row
        try:
            s = os.stat(key, dir_fd=self.fd, follow_symlinks=False)
        except FileNotFoundError:
            require(written == 0, "PARTIAL_MISSING")
            return
        require(
            state != "complete"
            and stat.S_ISREG(s.st_mode)
            and s.st_nlink == 1
            and ((s.st_ino, s.st_dev) == (ino, dev) or (s.st_dev, s.st_ino) == created),
            "PARTIAL_OWNERSHIP_UNKNOWN",
        )
        os.unlink(key, dir_fd=self.fd)
        os.fsync(self.fd)
        self.db.execute("UPDATE resources SET written=0,inode=NULL,dev=NULL WHERE key=?", (key,))
        self.db.commit()

    def fetch(
        self,
        path: str,
        expected_bytes: int,
        full_size: int,
        expected_hash: str | None,
        etag: str,
        *,
        prefix: bool,
        cancel: Callable[[], bool] = lambda: False,
    ) -> dict[str, Any]:
        require(self.busy.acquire(blocking=False), "SESSION_BUSY")
        try:
            return self._fetch(
                path, expected_bytes, full_size, expected_hash, etag, prefix=prefix, cancel=cancel
            )
        finally:
            self.busy.release()

    def _fetch(
        self,
        path: str,
        expected_bytes: int,
        full_size: int,
        expected_hash: str | None,
        etag: str,
        *,
        prefix: bool,
        cancel: Callable[[], bool],
    ) -> dict[str, Any]:
        if self.db is None:
            raise Refusal("SESSION_CLOSED")
        require(not self.physical_end_unknown, "INPUT_PHYSICAL_END_UNKNOWN", blocked=True)
        require(not self.uncertain, "SESSION_STORAGE_OUTCOME_UNKNOWN", blocked=True)
        self.origin.valid()
        require(
            (self.origin.host, self.origin.port, self.origin.nonce, self.origin.paths)
            == self.fixture_identity,
            "FIXTURE_ORIGIN",
        )
        clock = Clock(self._clock_seconds(), cancel)
        clock.check()
        self.valid()
        self.retained()
        require(
            path in self.origin.paths
            and type(expected_bytes) is int
            and 0 < expected_bytes <= min(self.disk_cap, 16548497 if not prefix else 4194304),
            "RESOURCE_BOUND",
        )
        require(
            expected_bytes <= full_size < 2**63 and (prefix or expected_bytes == full_size), "RESOURCE_SIZE"
        )
        require(re.fullmatch(r'"[A-Za-z0-9_-]{1,64}"', etag) is not None, "ETAG_REQUIRED")
        require(
            expected_hash is None
            and prefix
            or type(expected_hash) is str
            and re.fullmatch("[a-f0-9]{64}", expected_hash) is not None,
            "HASH_IDENTITY",
        )
        ident = encoded([path, expected_bytes, full_size, expected_hash, etag, prefix]).decode()
        key = "input-" + digest(path.encode())
        row = self.db.execute("SELECT * FROM resources WHERE key=?", (key,)).fetchone()
        if row is None:
            require(self.db.execute("SELECT count(*) FROM resources").fetchone()[0] < 6, "RESOURCE_COUNT")
            self.db.execute("INSERT INTO resources VALUES(?,?,0,'new',NULL,NULL,0,NULL)", (key, ident))
            self.db.commit()
        else:
            require(row[1] == ident, "RESOURCE_IDENTITY_CHANGED")
            if row[3] == "complete":
                fd = os.open(key, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=self.fd)
                try:
                    s = os.fstat(fd)
                    require(
                        stat.S_ISREG(s.st_mode)
                        and s.st_nlink == 1
                        and s.st_size == expected_bytes
                        and (s.st_ino, s.st_dev) == (row[4], row[5]),
                        "COMPLETE_CHANGED",
                    )
                    sha = hashlib.sha256()
                    read = 0
                    while read < expected_bytes:
                        clock.check()
                        b = os.read(fd, min(65536, expected_bytes - read))
                        require(bool(b), "COMPLETE_CHANGED")
                        read += len(b)
                        sha.update(b)
                    extra = os.read(fd, 1)
                    end = os.fstat(fd)
                    require(
                        not extra
                        and sha.hexdigest() == row[7]
                        and (s.st_size, s.st_mtime_ns, s.st_ctime_ns)
                        == (end.st_size, end.st_mtime_ns, end.st_ctime_ns),
                        "COMPLETE_CHANGED",
                    )
                finally:
                    self._close_payload(fd)
                return {"status": "OBSERVED", "replay": True, "sha256": row[7], "bytes": expected_bytes}
            self._remove_partial(key, row)
        actual_headers = actual_body = 0
        while True:
            clock.check()
            attempts = self.db.execute("SELECT attempts FROM resources WHERE key=?", (key,)).fetchone()[0]
            require(attempts < 3, "ATTEMPTS_EXHAUSTED")
            self.db.execute("UPDATE resources SET attempts=attempts+1,state='active' WHERE key=?", (key,))
            self.db.commit()
            current = path
            created = None
            try:
                for hop in range(4):
                    clock.check()
                    self._event("before-connection-credit")
                    self._connection_credit()  # Durable precredit before connect/send/read.
                    self._event("after-connection-credit")
                    with self._connected(clock) as sock:
                        request = self._request(current, expected_bytes, prefix, etag)
                        require(len(request) <= 1024, "REQUEST_HEADER_LIMIT")
                        self._event("before-send")
                        sock.sendall(request)
                        self._event("after-send")
                        header = bytearray()
                        while not header.endswith(b"\r\n\r\n"):
                            clock.check()
                            require(len(header) < 16384, "HEADER_LIMIT")
                            b = sock.recv(1)
                            require(bool(b), "SHORT_HEADERS")
                            header.extend(b)
                            actual_headers += 1
                        try:
                            lines = header.decode("ascii").split("\r\n")
                            require(
                                re.fullmatch(r"HTTP/1\.[01] [0-9]{3}( [ -~]*)?", lines[0]) is not None,
                                "HTTP_STATUS",
                            )
                            status_code = int(lines[0].split()[1])
                            headers: dict[str, str] = {}
                            for line in lines[1:-2]:
                                k, sep, v = line.partition(":")
                                require(
                                    bool(sep)
                                    and re.fullmatch("[A-Za-z0-9-]+", k) is not None
                                    and k.lower() not in headers
                                    and all(32 <= ord(c) <= 126 for c in v),
                                    "HTTP_HEADER",
                                )
                                headers[k.lower()] = v.strip()
                        except UnicodeError as e:
                            raise Refusal("HTTP_HEADER_ENCODING") from e
                        require(headers.get("x-splime-fixture") == self.origin.nonce, "FIXTURE_AUTHENTICITY")
                        if status_code in (301, 302, 303, 307, 308):
                            location = headers.get("location", "")
                            self._redirect(current, location, status_code, hop)
                            current = location
                            continue  # Do not read redirect body.
                        if status_code in (500, 502, 503, 504):
                            raise Refusal("RETRYABLE_STATUS")  # Do not read error body.
                        self._final_response(current)
                        require(status_code == (206 if prefix else 200), "HTTP_STATUS")
                        require(
                            "transfer-encoding" not in headers
                            and headers.get("content-length", "").isdigit(),
                            "UNSUPPORTED_BODY_FRAMING",
                            blocked=True,
                        )
                        require(
                            int(headers["content-length"]) == expected_bytes
                            and headers.get("content-encoding", "identity") == "identity",
                            "HTTP_LENGTH_ENCODING",
                        )
                        require(headers.get("etag") == etag, "HTTP_IDENTITY")
                        require(
                            not prefix
                            or headers.get("content-range") == f"bytes 0-{expected_bytes - 1}/{full_size}",
                            "HTTP_RANGE",
                        )
                        total_retained = self.retained()["retained_input_bytes"]
                        require(total_retained + expected_bytes <= self.disk_cap, "INPUT_DISK_CAP")
                        fd = os.open(
                            key, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self.fd
                        )
                        try:
                            s = os.fstat(fd)
                            created = (s.st_dev, s.st_ino)
                            self.db.execute(
                                "UPDATE resources SET inode=?,dev=? WHERE key=?", (s.st_ino, s.st_dev, key)
                            )
                            self.db.commit()
                            sha = hashlib.sha256()
                            nread = 0
                            self.charge(
                                expected_bytes + 1
                            )  # One persistent body credit, including EOF probe.
                            self._event("after-body-credit")
                            while nread < expected_bytes:
                                clock.check()
                                n = min(65536, expected_bytes - nread)
                                require(
                                    os.fstatvfs(self.fd).f_bavail * os.fstatvfs(self.fd).f_frsize
                                    >= 1073741824 + n,
                                    "DISK_RESERVE",
                                )
                                self._event("before-read")
                                b = sock.recv(n)
                                self._event("after-read")
                                actual_body += len(b)
                                require(bool(b), "SHORT_BODY")
                                sha.update(b)
                                pos = 0
                                while pos < len(b):
                                    clock.check()
                                    m = os.write(fd, b[pos:])
                                    require(m > 0, "SHORT_WRITE")
                                    pos += m
                                nread += len(b)
                                os.fsync(fd)
                                self.db.execute("UPDATE resources SET written=? WHERE key=?", (nread, key))
                                self.db.commit()
                            clock.check()
                            extra = sock.recv(1)
                            actual_body += len(extra)
                            require(not extra, "EXTRA_BODY")
                            require(expected_hash is None or sha.hexdigest() == expected_hash, "HTTP_HASH")
                        except BaseException as error:
                            # A one-shot fstat fault must not lose the still-open
                            # O_EXCL object's identity. Persistent inability to
                            # identify it leaves it unknown, never guessed by path.
                            if created is None:
                                try:
                                    s = os.fstat(fd)
                                    created = (s.st_dev, s.st_ino)
                                except BaseException as proof_error:
                                    error.add_note("created input identity unknown: " + repr(proof_error))
                            raise
                        finally:
                            self._close_payload(fd)
                        self.db.execute(
                            "UPDATE resources SET state='complete',hash=? WHERE key=?", (sha.hexdigest(), key)
                        )
                        self.db.commit()
                        return {
                            "status": "OBSERVED",
                            "replay": False,
                            "sha256": sha.hexdigest(),
                            "bytes": nread,
                            "scope": "prefix" if prefix else "full-file",
                            "actual_header_bytes": actual_headers,
                            "actual_body_bytes": actual_body,
                            "durable_debit": self.db.execute("SELECT debit FROM policy").fetchone()[0],
                            "wire_traffic": "NOT_MEASURED",
                            "production_egress": False,
                        }
                raise Refusal("REDIRECT_POLICY")
            except BaseException as e:
                try:
                    require(not self.physical_end_unknown, "INPUT_PHYSICAL_END_UNKNOWN", blocked=True)
                    require(not self.uncertain, "SESSION_STORAGE_OUTCOME_UNKNOWN", blocked=True)
                    # Resolve a failed/lost COMMIT ACK before using a row as a
                    # durable fact. Rollback never refunds an already committed
                    # debit. This connection has the exclusive owner lock.
                    self.db.rollback()
                    row = self.db.execute("SELECT * FROM resources WHERE key=?", (key,)).fetchone()
                    require(row is not None and row[1] == ident, "RESOURCE_OUTCOME_UNKNOWN")
                    if row[3] == "complete":
                        # Completion committed but ACK was lost: retain for the
                        # normal bounded hash replay on the next explicit call.
                        e.add_note("input cleanup: COMPLETE_RETAINED; original failure preserved")
                    else:
                        self._remove_partial(key, row, created)
                        self.db.execute("UPDATE resources SET state='interrupted' WHERE key=?", (key,))
                        self.db.commit()
                        e.add_note("input cleanup: REMOVED_OR_ABSENT; original failure preserved")
                except BaseException as cleanup:
                    self.uncertain = True
                    e.add_note("input cleanup: UNKNOWN_RETAINED; " + repr(cleanup))
                    # The first exception is the diagnostic cause, including its
                    # storage type/detail; cleanup must never replace it.
                    raise e from cleanup
                if isinstance(e, Refusal) and e.code == "RETRYABLE_STATUS":
                    continue
                raise
