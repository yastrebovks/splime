"""Existing SDK HTTPTransport boundary, narrowed to staged numeric public443.

Only ResearchRunner calls this after exact authorization and HostIO admission.
No proxy/URL opener/library re-resolution. A timed-out DNS worker remains owned.
"""

from __future__ import annotations
import ipaddress
import socket
import ssl
import threading
import time
from typing import Any
from spl.personal.model_transport import HTTPTransport, public_address
from .core import Clock, Refusal, require, digest
from .fixture_tls import TLSFixtureOrigin
from .upstream_contract import url_policy


class Connector(HTTPTransport):
    configuration = "staged-public443/1"
    scope = "future-real"

    def __init__(self) -> None:
        self.resolver: threading.Thread | None = None
        self.handles: list[Any] = []
        self.close_unknown = False
        self.last_connection: dict[str, Any] = {}

    def valid(self) -> None:
        require(not self.close_unknown, "CONNECTION_END_UNKNOWN", blocked=True)
        require(self.resolver is None or not self.resolver.is_alive(), "DNS_END_UNKNOWN", blocked=True)

    @property
    def end_proven(self) -> bool:
        return (
            not self.close_unknown
            and not self.handles
            and (self.resolver is None or not self.resolver.is_alive())
        )

    def validate_url(self, url: str) -> tuple[str, str, int, str]:
        host, port, path = url_policy(url)
        # Existing product host allowlist; no ambient proxy/auth/query handling.
        super().validate_url(url)
        return "https", host, port, path

    def _resolve(self, host: str, port: int) -> list[Any]:
        return socket.getaddrinfo(
            host, port, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP
        )

    def _addresses(self, host: str, port: int, clock: Clock) -> list[Any]:
        self.valid()
        answer: list[Any] = []

        def worker() -> None:
            try:
                answer.append(self._resolve(host, port))
            except BaseException as e:
                answer.append(e)

        self.resolver = threading.Thread(target=worker, name="splime-research-owned-dns", daemon=True)
        self.resolver.start()
        until = min(clock.end, time.monotonic() + 2)
        while self.resolver.is_alive() and time.monotonic() < until and not clock.cancel():
            self.resolver.join(min(0.02, max(0, until - time.monotonic())))
        require(not self.resolver.is_alive(), "DNS_END_UNKNOWN", blocked=True)
        clock.check()
        require(len(answer) == 1 and type(answer[0]) is list and 0 < len(answer[0]) <= 16, "DNS_BOUND")
        rows = answer[0]
        for row in rows:
            require(
                len(row) == 5
                and row[0] in (socket.AF_INET, socket.AF_INET6)
                and row[1] == socket.SOCK_STREAM
                and row[4][1] == 443
                and public_address(row[4][0])
                and "%" not in row[4][0]
                and not getattr(ipaddress.ip_address(row[4][0]), "ipv4_mapped", None)
                and ipaddress.ip_address(row[4][0]).version == (4 if row[0] == socket.AF_INET else 6),
                "DNS_NOT_PUBLIC",
            )
        return rows

    def _new_socket(self, family: int) -> Any:
        return socket.socket(family, socket.SOCK_STREAM, socket.IPPROTO_TCP)

    def _context(self) -> ssl.SSLContext:
        import certifi

        ctx = ssl.create_default_context(cafile=certifi.where())
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        return ctx

    def connect(self, url: str, clock: Clock) -> Any:
        _, host, port, _ = self.validate_url(url)
        rows = self._addresses(host, port, clock)
        selected = rows[0]
        numeric = selected[4]
        raw = self._new_socket(selected[0])
        self.handles.append(raw)
        raw.settimeout(min(2, max(0.001, clock.end - time.monotonic())))
        try:
            raw.connect(numeric)  # Numeric sockaddr, no second DNS lookup.
            before = raw.getpeername()
            expected = ipaddress.ip_address(numeric[0])
            require(
                ipaddress.ip_address(raw.getpeername()[0]) == expected and raw.getpeername()[1] == port,
                "PEER_NOT_PINNED",
            )
            clock.check()
            ctx = self._context()
            require(
                ctx.check_hostname
                and ctx.verify_mode == ssl.CERT_REQUIRED
                and ctx.minimum_version >= ssl.TLSVersion.TLSv1_2,
                "TLS_POLICY",
            )
            wrapped = ctx.wrap_socket(raw, server_hostname=host)
            self.handles.append(wrapped)
            peer = wrapped.getpeername()
            require(
                ipaddress.ip_address(peer[0]) == expected
                and peer[1] == port
                and public_address(peer[0])
                and wrapped.version() in ("TLSv1.2", "TLSv1.3"),
                "TLS_PEER_NOT_PINNED",
            )
            clock.check()
            self.last_connection = dict(
                resolved=[r[4][0] for r in rows],
                selected=numeric[0],
                before=before[0],
                after=peer[0],
                port=port,
                sni=host,
                tls=wrapped.version(),
            )
            return wrapped
        except BaseException as e:
            try:
                self.close_owned()
            except BaseException as close:
                e.add_note("connection cleanup unknown: " + repr(close))
            raise

    def close_owned(self) -> None:
        errors = []
        for handle in reversed(self.handles):
            try:
                handle.close()
            except BaseException as e:
                errors.append(e)
        if errors:
            self.close_unknown = True
            raise Refusal("CONNECTION_CLOSE_UNKNOWN", blocked=True) from errors[0]
        self.handles.clear()
        require(self.resolver is None or not self.resolver.is_alive(), "DNS_END_UNKNOWN", blocked=True)

    def observe_owned_end(self) -> bool:
        # No new DNS, connect or payload. An explicit settle may observe a late worker end.
        if self.resolver is not None:
            self.resolver.join(0)
        return self.end_proven


class FixtureConnector(Connector):
    """Not selectable by production JSON/CLI. Requires a live exact listener capability."""

    configuration = "staged-own-tls-fixture/1"
    scope = "synthetic"

    def __init__(self, origin: TLSFixtureOrigin) -> None:
        require(type(origin) is TLSFixtureOrigin, "FIXTURE_CAPABILITY_REQUIRED")
        super().__init__()
        self.origin = origin

    def valid(self) -> None:
        self.origin.valid()
        super().valid()

    def validate_url(self, url: str) -> tuple[str, str, int, str]:
        self.origin.valid()
        host, port, path = url_policy(url, fixture=True)
        require(
            host == self.origin.hostname and port == self.origin.port and path in self.origin.paths,
            "FIXTURE_CAPABILITY_REQUIRED",
        )
        return "https", host, port, path

    def connect(self, url: str, clock: Clock) -> Any:
        self.valid()
        _, host, port, _ = self.validate_url(url)
        raw = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.handles.append(raw)
        try:
            raw.settimeout(min(2, max(0.001, clock.end - time.monotonic())))
            raw.connect(("127.0.0.1", port))
            require(raw.getpeername() == ("127.0.0.1", port), "FIXTURE_PEER")
            wrapped = self.origin.context.wrap_socket(raw, server_hostname=host)
            self.handles.append(wrapped)
            require(
                wrapped.getpeername() == ("127.0.0.1", port)
                and digest(wrapped.getpeercert(binary_form=True)) == self.origin.leaf_sha256,
                "FIXTURE_PEER",
            )
            clock.check()
            return wrapped
        except BaseException as e:
            try:
                self.close_owned()
            except BaseException as close:
                e.add_note("fixture cleanup unknown: " + repr(close))
            raise
