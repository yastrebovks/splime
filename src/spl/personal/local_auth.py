"""Opt-in, memory-only browser authority. No daemon bearer or secret storage."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
import secrets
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
    """One installation/generation/origin; trusted launcher alone issues codes."""

    def __init__(self, installation: str, generation: str, origin: str, *, clock: Callable[[], float] = time.monotonic):
        self.installation, self.generation, self.origin = installation, generation, origin
        self.clock = clock
        self._lock = RLock()
        self._codes: dict[str, float] = {}
        self._attempts: deque[float] = deque()
        self._sessions: dict[str, Session] = {}
        self._retired: dict[str, Session] = {}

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
        # Local sessions end on explicit revocation or launcher restart.
        # Keep the existing bounded count to prevent unbounded memory use.
        if len(self._sessions) >= 64:
            oldest = min(self._sessions, key=lambda k: self._sessions[k].seen)
            del self._sessions[oldest]
        while len(self._retired) > 64:
            del self._retired[min(self._retired, key=lambda k: self._retired[k].seen)]
        self._sessions[token] = session
        return token, session

    def session(self, token: str | None) -> Session:
        with self._lock:
            found = self._sessions.get(token or "")
            now = self.clock()
            if found is None:
                self._sessions.pop(token or "", None)
                raise LocalFailure("session_expired", 401)
            found.seen = now
            return found

    def revoke(self, token: str) -> None:
        with self._lock:
            self._sessions.pop(token, None)

    def rotate(self, token: str) -> tuple[str, Session]:
        with self._lock:
            prior = self.session(token)
            del self._sessions[token]
            self._retired[token] = prior
            return self._new(self.clock(), created=prior.created, family=prior.family)

    def logout_session(self, token: str | None) -> Session:
        """Rotation tombstones authorize family logout only, never a private read."""
        with self._lock:
            session = self._sessions.get(token or "") or self._retired.get(token or "")
            if session is None:
                raise LocalFailure("session_expired", 401)
            return session

    def logout(self, token: str) -> None:
        with self._lock:
            family = self.logout_session(token).family
            self._sessions = {k: s for k, s in self._sessions.items() if s.family != family}
            self._retired = {k: s for k, s in self._retired.items() if s.family != family}
