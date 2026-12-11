"""Local owner authority. Only the private controller can issue bootstrap grants."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from dataclasses import asdict
import hashlib
import os
from pathlib import Path
import secrets
import stat
import tempfile
from threading import RLock
import time


class LocalFailure(Exception):
    def __init__(self, code: str, status: int):
        self.code, self.status = code, status
        super().__init__(code)


@dataclass
class Session:
    nonce: str = field(repr=False)
    csrf: str = field(repr=False)
    created: float
    seen: float
    family: str = field(repr=False)


class LocalAuth:
    """One installation/origin; persistent sessions contain only token hashes."""

    def __init__(
        self, installation: str, generation: str, origin: str, *, clock: Callable[[], float] = time.monotonic, home=None
    ):
        self.installation, self.generation, self.origin = installation, generation, origin
        self.clock = clock
        self._lock = RLock()
        self._codes: dict[str, float] = {}
        self._attempts: deque[float] = deque()
        self._sessions: dict[str, Session] = {}
        self._retired: dict[str, Session] = {}
        self._tickets: dict[str, float] = {}
        self.ticket_files = {}
        self.path = Path(home) / "local-sessions.json" if home is not None else None
        self._restore()

    @staticmethod
    def _key(token):
        return hashlib.sha256((token or "").encode()).hexdigest()

    def _read(self):
        from .validation import loads

        fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_nlink != 1
                or info.st_mode & 0o077
            ):
                raise RuntimeError("unsafe_local_sessions")
            return loads(os.read(fd, 262145), max_bytes=262144)
        finally:
            os.close(fd)

    def _restore(self):
        if self.path is None:
            return
        try:
            value = self._read()
        except FileNotFoundError:
            return
        if (
            not isinstance(value, dict)
            or set(value) != {"version", "installation_id", "sessions", "retired"}
            or value["version"] != 1
            or value["installation_id"] != self.installation
        ):
            raise RuntimeError("unsafe_local_sessions")
        for name, target in [("sessions", self._sessions), ("retired", self._retired)]:
            rows = value[name]
            if not isinstance(rows, dict) or len(rows) > 64:
                raise RuntimeError("unsafe_local_sessions")
            for key, body in rows.items():
                if (
                    not isinstance(key, str)
                    or len(key) != 64
                    or any(c not in "0123456789abcdef" for c in key)
                    or not isinstance(body, dict)
                    or set(body) != {"nonce", "csrf", "created", "seen", "family"}
                    or any(
                        not isinstance(body[k], str) or not 1 <= len(body[k]) <= 128
                        for k in ("nonce", "csrf", "family")
                    )
                    or any(type(body[k]) not in (int, float) or body[k] < 0 for k in ("created", "seen"))
                ):
                    raise RuntimeError("unsafe_local_sessions")
                target[key] = Session(**body)

    def _persist(self):
        if self.path is None:
            return
        from .validation import canonical

        try:
            self._read()  # Refuse a replaced symlink/hardlink or foreign file.
        except FileNotFoundError:
            pass
        raw = canonical(
            {
                "version": 1,
                "installation_id": self.installation,
                "sessions": {k: asdict(v) for k, v in self._sessions.items()},
                "retired": {k: asdict(v) for k, v in self._retired.items()},
            }
        )
        fd, name = tempfile.mkstemp(prefix=".local-sessions-", dir=self.path.parent)
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, raw)
            os.fsync(fd)
            os.close(fd)
            fd = None
            os.replace(name, self.path)
        finally:
            if fd is not None:
                os.close(fd)
            Path(name).unlink(missing_ok=True)

    def issue_ticket(self):
        with self._lock:
            now = self.clock()
            for key, expires in list(self._tickets.items()):
                if expires <= now:
                    del self._tickets[key]
                    path = self.ticket_files.pop(key, None)
                    if path is not None:
                        path.unlink(missing_ok=True)
            if len(self._tickets) >= 128:
                raise LocalFailure("bootstrap_rate_limited", 429)
            ticket = secrets.token_urlsafe(32)
            self._tickets[ticket] = now + 60
            return ticket

    def exchange_ticket(self, ticket, installation, generation):
        with self._lock:
            if installation != self.installation or generation != self.generation:
                raise LocalFailure("identity_mismatch", 403)
            if not isinstance(ticket, str) or self._tickets.get(ticket, 0) <= self.clock():
                raise LocalFailure("bootstrap_invalid", 401)
            del self._tickets[ticket]
            path = self.ticket_files.pop(ticket, None)
            if path is not None:
                path.unlink(missing_ok=True)
            return self._new(self.clock())

    def issue_code(self) -> str:
        with self._lock:
            now = self.clock()
            self._codes = {code: expires for code, expires in self._codes.items() if expires > now}
            # Never retire a still-valid code to make room for another issuer.
            if len(self._codes) >= 128:
                raise LocalFailure("bootstrap_rate_limited", 429)
            for _ in range(16):
                code = f"{secrets.randbelow(100_000_000):08d}"
                if code not in self._codes:
                    self._codes[code] = now + 60
                    return code
            raise LocalFailure("bootstrap_rate_limited", 429)

    def exchange(self, code: str, installation: str, generation: str) -> tuple[str, Session]:
        with self._lock:
            now = self.clock()
            while self._attempts and self._attempts[0] <= now - 60:
                self._attempts.popleft()
            if len(self._attempts) >= 5:
                raise LocalFailure("bootstrap_rate_limited", 429)
            self._attempts.append(now)
            if installation != self.installation or generation != self.generation:
                raise LocalFailure("identity_mismatch", 403)
            self._codes = {value: expires for value, expires in self._codes.items() if expires > now}
            matched = next((value for value in self._codes if secrets.compare_digest(code, value)), None)
            if matched is None:
                raise LocalFailure("bootstrap_invalid", 401)
            del self._codes[matched]
            return self._new(now)

    def _new(self, now: float, *, created: float | None = None, family: str | None = None) -> tuple[str, Session]:
        token = secrets.token_urlsafe(32)
        session = Session(
            secrets.token_urlsafe(24),
            secrets.token_urlsafe(32),
            now if created is None else created,
            now,
            family or secrets.token_urlsafe(24),
        )
        # A launcher restart preserves only explicitly granted sessions.
        # Keep the existing bounded count to prevent unbounded memory use.
        if len(self._sessions) >= 64:
            oldest = min(self._sessions, key=lambda k: self._sessions[k].seen)
            del self._sessions[oldest]
        while len(self._retired) > 64:
            del self._retired[min(self._retired, key=lambda k: self._retired[k].seen)]
        self._sessions[self._key(token)] = session
        self._persist()
        return token, session

    def session(self, token: str | None) -> Session:
        with self._lock:
            found = self._sessions.get(self._key(token))
            now = self.clock()
            if found is None:
                self._sessions.pop(self._key(token), None)
                raise LocalFailure("session_expired", 401)
            found.seen = now
            return found

    def revoke(self, token: str) -> None:
        with self._lock:
            self._sessions.pop(self._key(token), None)
            self._persist()

    def rotate(self, token: str) -> tuple[str, Session]:
        with self._lock:
            prior = self.session(token)
            del self._sessions[self._key(token)]
            self._retired[self._key(token)] = prior
            return self._new(self.clock(), created=prior.created, family=prior.family)

    def logout_session(self, token: str | None) -> Session:
        """Rotation tombstones authorize family logout only, never a private read."""
        with self._lock:
            session = self._sessions.get(self._key(token)) or self._retired.get(self._key(token))
            if session is None:
                raise LocalFailure("session_expired", 401)
            return session

    def logout(self, token: str) -> None:
        with self._lock:
            family = self.logout_session(token).family
            self._sessions = {k: s for k, s in self._sessions.items() if s.family != family}
            self._retired = {k: s for k, s in self._retired.items() if s.family != family}
            self._persist()
