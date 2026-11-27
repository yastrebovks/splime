"""Closed live own TLS fixture capability. No URL/JSON production authorization."""

from __future__ import annotations

from contextlib import contextmanager
import re
import socket
import ssl
import sys
import time
from typing import Any, Callable, Iterator

from .core import Clock, Refusal, digest, require
from .transport import FixtureOrigin, Session


class TLSFixtureOrigin:
    """Trusted harness supplies its live bound listener, CA and pinned leaf.

    Resolution is one bounded literal mapping, never system DNS/proxy lookup.
    Private root ownership is assumed; this capability is not a same-UID sandbox.
    """

    def __init__(
        self,
        listener: socket.socket,
        nonce: str,
        paths: set[str],
        *,
        hostname: str,
        ca_pem: str,
        leaf_sha256: str,
        resolution: tuple[tuple[str, str], ...],
    ) -> None:
        self.fixture = FixtureOrigin(listener, nonce, paths)
        require(re.fullmatch(r"[a-z][a-z0-9-]{0,50}\.test", hostname) is not None, "FIXTURE_TLS_NAME")
        require(resolution == ((hostname, "127.0.0.1"),), "FIXTURE_DNS")
        require(
            len(ca_pem.encode()) <= 16384 and re.fullmatch("[a-f0-9]{64}", leaf_sha256) is not None,
            "FIXTURE_TLS_IDENTITY",
        )
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_verify_locations(cadata=ca_pem)
        self.context, self.hostname, self.resolution = ctx, hostname, resolution
        self.ca_sha256, self.leaf_sha256 = digest(ca_pem.encode()), leaf_sha256
        self._identity = self.identity()

    @property
    def host(self) -> str:
        return self.fixture.host

    @property
    def port(self) -> int:
        return self.fixture.port

    @property
    def nonce(self) -> str:
        return self.fixture.nonce

    @property
    def paths(self) -> tuple[str, ...]:
        return tuple(sorted(self.fixture.paths))

    def identity(self) -> dict[str, Any]:
        return {
            "version": 1,
            "host": self.host,
            "port": self.port,
            "nonce": self.nonce,
            "paths": list(self.paths),
            "hostname": self.hostname,
            "resolution": self.resolution,
            "ca_sha256": self.ca_sha256,
            "leaf_sha256": self.leaf_sha256,
        }

    def valid(self) -> None:
        self.fixture.valid()
        require(self.identity() == self._identity, "FIXTURE_TLS_IDENTITY_CHANGED", blocked=True)
        require(self.resolution == ((self.hostname, "127.0.0.1"),), "FIXTURE_DNS")
        require(
            self.context.verify_mode == ssl.CERT_REQUIRED
            and self.context.check_hostname
            and self.context.minimum_version >= ssl.TLSVersion.TLSv1_2,
            "TLS_POLICY",
        )


class TLSSession(Session):
    """Same durable Session debit, request+response credits for the runner only."""

    origin: TLSFixtureOrigin

    def configure(
        self,
        *,
        event: Callable[[str], None],
        work: Callable[[], None],
        edges: tuple[tuple[str, int, str], ...],
    ) -> None:
        self.event, self.work, self.edges = event, work, edges

    def _event(self, name: str) -> None:
        self.event(name)

    def _clock_seconds(self) -> int:
        return 5

    def _connection_credit(self) -> None:
        self._event("connection-attempt")
        self.work()  # Durable active-work precredit before network work.
        self.charge(1024 + 16384)

    def _request(self, current: str, expected_bytes: int, prefix: bool, etag: str) -> bytes:
        return (
            f"GET {current} HTTP/1.1\r\nHost: {self.origin.hostname}:{self.origin.port}\r\n"
            f"X-SPLime-Fixture: {self.origin.nonce}\r\nAccept-Encoding: identity\r\n"
            f"If-Match: {etag}\r\n"
            + (f"Range: bytes=0-{expected_bytes - 1}\r\n" if prefix else "")
            + "Connection: close\r\n\r\n"
        ).encode("ascii")

    def _final_response(self, current: str) -> None:
        if self.edges:
            require(current == self.edges[-1][2], "REDIRECT_POLICY")

    def _redirect(self, current: str, target: str, status: int, hop: int) -> None:
        require(
            hop < len(self.edges) <= 3
            and self.edges[hop] == (current, status, target)
            and target in self.origin.paths,
            "REDIRECT_POLICY",
        )
        self._event("redirect-follow")

    @contextmanager
    def _connected(self, clock: Clock) -> Iterator[socket.socket]:
        self.origin.valid()
        raw = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        wrapped: ssl.SSLSocket | None = None
        try:
            raw.settimeout(min(2, max(0.001, clock.end - time.monotonic())))
            peer = (self.origin.host, self.origin.port)
            raw.connect(peer)  # Numeric literal; no resolver thread or global DNS mutation.
            require(raw.getpeername() == peer, "FIXTURE_PEER")
            wrapped = self.origin.context.wrap_socket(raw, server_hostname=self.origin.hostname)
            require(wrapped.getpeername() == peer, "FIXTURE_PEER")
            cert = wrapped.getpeercert(binary_form=True)
            require(cert is not None and digest(cert) == self.origin.leaf_sha256, "FIXTURE_CERTIFICATE")
            clock.check()
            yield wrapped
        except ssl.SSLError as e:
            raise Refusal("FIXTURE_TLS_VERIFY", str(e)[:256]) from e
        finally:
            original = sys.exception()
            for handle in (wrapped, raw):
                if handle is None:
                    continue
                try:
                    handle.close()
                except BaseException as e:
                    self.physical_end_unknown = True
                    if original is not None:
                        original.add_note("TLS close outcome unknown: " + repr(e))
                        raise original from e
                    raise
