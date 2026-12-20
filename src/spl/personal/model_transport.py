"""Bounded raw HTTP transport with pinned actual connection addresses.

No proxies, credentials, compression, chunked bodies, remote code or extraction.
The fixture subclass is an explicit trusted test dependency, never a URL switch.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import ssl
import time
from threading import Thread
from typing import Any, Callable, cast
from urllib.parse import urljoin, urlsplit

import certifi

from .model_catalog import ModelError, safe_query

HEADER_LIMIT = 8192
CHUNK = 65536
MAX_REDIRECTS = 3
MAX_ATTEMPTS = 3
# Bound pathological resolver output, without treating a normal CDN address
# pool (or duplicate resolver rows) as an unsafe destination.
MAX_DNS_ROWS = 1024
PRODUCTION_HOSTS = frozenset(
    {
        "huggingface.co",
        "cdn-lfs.huggingface.co",
        "cdn-lfs-us-1.huggingface.co",
        "cas-bridge.xethub.hf.co",
        "us.aws.cdn.hf.co",
        "github.com",
        "release-assets.githubusercontent.com",
    }
)


def resolve_location(base: str, location: str) -> str:
    """RFC join while retaining an explicitly empty query (including query-only ?).

    Parsing a URL is not permission to drop a signed/empty query delimiter. The
    caller still enforces its own host, fragment, scheme and redirect policy.
    """
    resolved = urljoin(base, location)
    if "?" in location and location.split("?", 1)[1].split("#", 1)[0] == "":
        main, marker, fragment = resolved.partition("#")
        resolved = main.split("?", 1)[0] + "?" + (marker + fragment if marker else "")
    return resolved


def public_address(value: str) -> bool:
    try:
        if "%" in value:
            return False
        address = ipaddress.ip_address(value)
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        return address.is_global and not address.is_multicast and not address.is_unspecified
    except ValueError:
        return False


class Response:
    def __init__(self, sock: socket.socket, stream: Any, status: int, headers: dict[str, str]):
        self.socket, self.stream, self.status, self.headers = sock, stream, status, headers

    def read(self, count: int) -> bytes:
        if type(count) is not int or not 1 <= count <= CHUNK:
            raise ModelError("transport_bound")
        # Fill one pre-debited chunk without read-ahead. Short reads never
        # refund spent application credits, and EOF retains unused credit.
        value = bytearray()
        while len(value) < count:
            part = self.stream.read(count - len(value))
            if not part:
                break
            value.extend(part)
        return bytes(value)

    def close(self) -> None:
        try:
            self.stream.close()
        finally:
            self.socket.close()


class HTTPTransport:
    ignored_response_headers = frozenset()
    fixture = False
    configuration = "production-https-v1"
    allowed_hosts = PRODUCTION_HOSTS

    def validate_url(self, url: str) -> tuple[str, str, int, str]:
        try:
            if not isinstance(url, str) or len(url) > 4096 or any(ord(c) < 33 or ord(c) > 126 for c in url):
                raise ValueError
            u = urlsplit(url)
            if (
                u.scheme != "https"
                or u.hostname not in self.allowed_hosts
                or u.port not in (None, 443)
                or u.username is not None
                or u.password is not None
                or "#" in url
                or "\\" in url
            ):
                raise ValueError
            safe_query(u.query)
            return u.scheme, u.hostname, 443, (u.path or "/") + ("?" + u.query if "?" in url else "")
        except ValueError:
            raise ModelError("source_denied") from None

    def addresses(self, host: str, port: int) -> list[tuple[Any, ...]]:
        answer: list[Any] = []

        def resolve() -> None:
            try:
                answer.append(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
            except (OSError, UnicodeError):
                answer.append(None)

        self.resolver = Thread(target=resolve, name="splime-model-dns", daemon=True)
        self.resolver.start()
        self.resolver.join(2)
        if self.resolver.is_alive():
            self.observation({'kind': 'dns_error', 'host': host, 'code': 'source_dns_timeout'})
            raise ModelError("source_dns_timeout")
        rows = answer[0]
        if not rows:
            self.observation({'kind': 'dns_error', 'host': host, 'code': 'source_dns_failed'})
            raise ModelError('source_dns_failed')
        if len(rows) > MAX_DNS_ROWS:
            self.observation({'kind': 'dns_error', 'host': host, 'code': 'source_dns_limit', 'rows': len(rows)})
            raise ModelError('source_dns_limit')
        if any(not public_address(r[4][0]) for r in rows):
            self.observation({'kind': 'dns_error', 'host': host, 'code': 'source_address_denied', 'rows': len(rows)})
            raise ModelError("source_address_denied")
        self.observation({'kind': 'dns', 'host': host, 'rows': len(rows)})
        return cast(list[tuple[Any, ...]], rows)

    def wait_owned(self) -> None:
        resolver = getattr(self, "resolver", None)
        if resolver is not None:
            resolver.join()

    def _connect(self, scheme: str, host: str, port: int, timeout: float) -> socket.socket:
        rows = self.addresses(host, port)
        selected = rows[0]
        sock = socket.socket(selected[0], socket.SOCK_STREAM)
        sock.settimeout(timeout)
        try:
            sock.connect(selected[4])
            peer = ipaddress.ip_address(sock.getpeername()[0])
            expected = ipaddress.ip_address(selected[4][0])
            if peer != expected:
                self.observation({'kind': 'connection_error', 'host': host, 'code': 'source_connection_address_mismatch'})
                raise ModelError('source_connection_address_mismatch')
            if not self.fixture and not public_address(str(peer)):
                raise ModelError("source_address_denied")
            if scheme == "https":
                context = ssl.create_default_context(cafile=certifi.where())
                sock = context.wrap_socket(sock, server_hostname=host)
            return sock
        except BaseException:
            sock.close()
            raise

    def observation(self, value: dict[str, Any]) -> None:
        """Durable private diagnostic; never a source of authority."""
        observer = getattr(self, "observer", None)
        if observer is not None:
            observer(value)

    def open(
        self, url: str, offset: int, validator: str | None, debit: Callable[[int], object], *, deadline: float
    ) -> Response:
        if (
            type(offset) is not int
            or not 0 <= offset
            or (offset and validator is None)
            or (
                validator is not None
                and (not isinstance(validator, str) or re.fullmatch(r'"[\x21\x23-\x7e]{1,254}"', validator) is None)
            )
        ):
            raise ModelError("source_validator_invalid")
        for hop in range(MAX_REDIRECTS + 1):
            scheme, host, port, path = self.validate_url(url)
            if time.monotonic() >= deadline:
                raise ModelError("transfer_timeout")
            target = path or "/"
            extra = f"Range: bytes={offset}-\r\nIf-Range: {validator}\r\n" if offset else ""
            raw_request = (
                f"GET {target} HTTP/1.1\r\nHost: {host}:{port}\r\nAccept-Encoding: identity\r\nConnection: close\r\nCache-Control: no-cache\r\nPragma: no-cache\r\n"
                + extra
                + "\r\n"
            ).encode("ascii")
            if len(raw_request) > HEADER_LIMIT:
                raise ModelError("request_headers_invalid")
            debit(2 * HEADER_LIMIT)  # Bounded request + response headers.
            self.observation({"kind": "request", "url": url, "method": "GET", "hop": hop, "offset": offset, "at": time.time()})
            sock = None
            stream = None
            phase = "connect"
            try:
                sock = self._connect(scheme, host, port, min(10.0, max(0.05, deadline - time.monotonic())))
                self.observation({"kind": "connected", "url": url, "peer": list(sock.getpeername()), "tls": sock.version() if isinstance(sock, ssl.SSLSocket) else None})
                phase = "send_request"
                sock.sendall(raw_request)
                # Unbuffered SocketIO prevents library read-ahead past body credit.
                stream = sock.makefile("rb", buffering=0)
                phase = "read_headers"
                header = bytearray()
                while not header.endswith(b"\r\n\r\n"):
                    if len(header) >= HEADER_LIMIT or time.monotonic() >= deadline:
                        raise ModelError("response_headers_invalid")
                    byte = stream.read(1)
                    if not byte:
                        raise ModelError("response_truncated")
                    header.extend(byte)
                lines = header.decode("ascii").split("\r\n")
                match = re.fullmatch(r"HTTP/1\.[01] ([0-9]{3})(?: [\x20-\x7e]*)?", lines[0])
                if not match:
                    raise ModelError("response_headers_invalid")
                status = int(match[1])
                headers: dict[str, str] = {}
                for line in lines[1:-2]:
                    name, sep, value = line.partition(":")
                    name = name.lower()
                    if (
                        not sep
                        or not re.fullmatch("[a-z0-9-]{1,64}", name)
                        or any(ord(c) < 32 for c in value)
                    ):
                        raise ModelError("response_headers_invalid")
                    if name in self.ignored_response_headers:
                        continue
                    if name in headers:
                        raise ModelError('response_headers_invalid')
                    headers[name] = value.strip()
                self.observation({"kind": "headers", "url": url, "status": status, "headers": headers, "at": time.time()})
                if status in {301, 302, 303, 307, 308}:
                    if hop == MAX_REDIRECTS or "location" not in headers:
                        raise ModelError("redirect_denied")
                    url = resolve_location(url, headers["location"])
                    self.validate_url(url)  # Validate before another connection.
                    # This exact successor was observed in the current HTTPS
                    # operation. The CDN validates its signature; Date/expiry
                    # metadata is evidence, never client-side follow authority.
                    self.observation({"kind": "redirect", "target": url, "headers": headers})
                    stream.close()
                    stream = None
                    sock.close()
                    sock = None
                    continue
                if status in {401, 403}:
                    # Refusal precedes body reads and successful-response ETag
                    # validation. No automatic retry of a denied signature.
                    raise ModelError("source_http_refused")
                response = Response(sock, stream, status, headers)
                sock = None
                stream = None
                return response
            except UnicodeError:
                raise ModelError("response_headers_invalid") from None
            except (OSError, TimeoutError) as exc:
                self.observation({"kind": "transport_error", "url": url, "hop": hop,
                                  "phase": phase, "type": type(exc).__name__, "errno": getattr(exc, "errno", None)})
                raise ModelError("transfer_io") from exc
            finally:
                if stream is not None:
                    stream.close()
                if sock is not None:
                    sock.close()
        raise ModelError("redirect_denied")


class FixtureTransport(HTTPTransport):
    """Exactly one explicit disposable loopback origin, with no production switch."""

    fixture = True

    def __init__(self, origin: str):
        u = urlsplit(origin)
        if (
            u.scheme != "http"
            or u.hostname != "127.0.0.1"
            or not u.port
            or u.path not in ("", "/")
            or u.query
            or u.username
            or u.password
        ):
            raise ModelError("fixture_configuration_invalid")
        self.origin = f"http://127.0.0.1:{u.port}"
        self.configuration = "EXPLICIT-LOCAL-FIXTURE:" + self.origin

    def validate_url(self, url: str) -> tuple[str, str, int, str]:
        try:
            u = urlsplit(url)
            if (
                not isinstance(url, str)
                or len(url) > 4096
                or any(ord(c) < 33 or ord(c) > 126 for c in url)
                or u.scheme != "http"
                or u.netloc != self.origin.removeprefix("http://")
                or u.username
                or u.password
                or u.fragment
            ):
                raise ValueError
            return "http", "127.0.0.1", cast(int, u.port), (u.path or "/") + ("?" + u.query if "?" in url else "")
        except (ValueError, TypeError):
            raise ModelError("source_denied") from None

    def addresses(self, host: str, port: int) -> list[tuple[Any, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]
