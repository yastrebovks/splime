"""Job-only bounded HTTP/1 proxy. Run only in its isolated Docker helper."""

import http.client
import ipaddress
import json
import re
import socket
import socketserver
import ssl
import sys
import threading
from urllib.parse import urlsplit

MAX_HEADERS = 16384
MAX_BODY = 4 << 20
MAX_RESPONSE = 16 << 20
HOP = {
    "connection",
    "proxy-connection",
    "keep-alive",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
    "proxy-authorization",
    "proxy-authenticate",
}


class Refused(ValueError):
    pass


def authority(raw, default_port):
    try:
        if not isinstance(raw, str) or any(ord(c) < 33 or ord(c) > 126 for c in raw) or any(c in raw for c in "/?#\\@"):
            raise Refused("Invalid host authority")
        u = urlsplit("http://" + raw)
        host = u.hostname
        port = u.port or default_port
        if not host or host != host.lower() or host.endswith(".") or not 1 <= port <= 65535:
            raise Refused("Invalid host authority")
        return host, port
    except ValueError:
        raise Refused("Invalid host authority") from None


def read_headers(stream):
    consumed = 0

    def line():
        nonlocal consumed
        value = stream.readline(8194)
        consumed += len(value)
        if not value.endswith(b"\r\n") or len(value) > 8192 or consumed > MAX_HEADERS:
            raise Refused("HTTP header limit")
        return value[:-2].decode("ascii")

    first = line()
    if any(ord(c) < 32 or ord(c) == 127 for c in first):
        raise Refused("Invalid request line")
    parts = first.split(" ")
    if len(parts) != 3 or parts[2] not in {"HTTP/1.0", "HTTP/1.1"}:
        raise Refused("HTTP/1 requests only")
    headers = {}
    for _ in range(65):
        value = line()
        if not value:
            return parts, headers
        key, colon, value = value.partition(":")
        key = key.lower()
        if (
            not colon
            or re.fullmatch("[a-z0-9-]{1,64}", key) is None
            or key in headers
            or any(ord(c) < 32 or ord(c) == 127 for c in value)
        ):
            raise Refused("Invalid or duplicate HTTP header")
        headers[key] = value.strip()
    raise Refused("HTTP header limit")


def public_ip(raw):
    ip = ipaddress.ip_address(raw)
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    if ip.version == 6 and (
        ip.sixtofour is not None
        or ip.teredo is not None
        or ip in ipaddress.ip_network("64:ff9b::/96")
        or ip in ipaddress.ip_network("64:ff9b:1::/48")
    ):
        return False
    return ip.is_global and not ip.is_multicast and not ip.is_unspecified


def connect_exact(host, port, allow_private):
    # Pin the selected DNS address for this connection; never re-resolve after checking.
    rows = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not rows or not allow_private and any(not public_ip(row[4][0]) for row in rows):
        raise Refused("This exact host resolves to a non-public address")
    family, kind, protocol, _, address = rows[0]
    sock = socket.socket(family, kind, protocol)
    sock.settimeout(15)
    try:
        sock.connect(address)
        return sock
    except OSError:
        sock.close()
        raise


class Handler(socketserver.BaseRequestHandler):
    def deny(self, message="The sandbox HTTP(S) host policy refused this request."):
        raw = message.encode()
        self.request.sendall(
            b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\nContent-Type: text/plain\r\nContent-Length: "
            + str(len(raw)).encode()
            + b"\r\n\r\n"
            + raw
        )

    def handle(self):
        self.request.settimeout(15)
        stream = None
        upstream = None
        try:
            stream = self.request.makefile("rb", buffering=0)
            parts, headers = read_headers(stream)
            method, target, _ = parts
            encrypted = False
            outer = None
            if method == "CONNECT":
                outer = authority(target, 443)
                if outer[0] not in self.server.allowed:
                    raise Refused("Host is outside the approved allowlist")
                if "host" in headers and authority(headers["host"], 443) != outer:
                    raise Refused("CONNECT and Host differ")
                if "transfer-encoding" in headers or headers.get("content-length", "0") != "0":
                    raise Refused("CONNECT body is unavailable")
                self.request.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                stream.close()
                self.request = self.server.contexts[outer[0]].wrap_socket(self.request, server_side=True)
                self.request.settimeout(15)
                stream = self.request.makefile("rb", buffering=0)
                parts, headers = read_headers(stream)
                method, target, _ = parts
                encrypted = True
            if method not in {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}:
                raise Refused("This proxy carries HTTP requests only")
            if (
                "upgrade" in headers
                or "upgrade" in headers.get("connection", "").lower()
                or "transfer-encoding" in headers
            ):
                raise Refused("Raw tunnels, upgrades and streamed request bodies are unavailable")
            scheme = "https" if encrypted else "http"
            default_port = 443 if encrypted else 80
            if target.startswith("/"):
                if not outer or target.startswith("//"):
                    raise Refused("Use an absolute HTTP URL")
                address = outer
                path = target
            else:
                u = urlsplit(target)
                if u.scheme != scheme or not u.netloc or u.fragment or u.username is not None or u.password is not None:
                    raise Refused("Invalid HTTP URL")
                address = authority(u.netloc, default_port)
                path = (u.path or "/") + ("?" + u.query if "?" in target else "")
            if outer and address != outer:
                raise Refused("TLS tunnel and HTTP authority differ")
            if address[0] not in self.server.allowed:
                raise Refused("Host is outside the approved allowlist")
            if "host" not in headers or authority(headers["host"], default_port) != address:
                raise Refused("URL and Host differ")
            length = headers.get("content-length", "0")
            if re.fullmatch("[0-9]{1,8}", length) is None or int(length) > MAX_BODY:
                raise Refused("Request body limit")
            body = bytearray()
            while len(body) < int(length):
                part = stream.read(min(65536, int(length) - len(body)))
                if not part:
                    raise Refused("Truncated request")
                body.extend(part)
            upstream = connect_exact(*address, self.server.allow_private)
            if encrypted:
                upstream = self.server.upstream_tls.wrap_socket(upstream, server_hostname=address[0])
            clean = {k: v for k, v in headers.items() if k not in HOP and k not in {"host", "content-length"}}
            # Connection-listed hop headers are stripped as well.
            for key in headers.get("connection", "").lower().split(","):
                clean.pop(key.strip(), None)
            host = address[0] + (":" + str(address[1]) if address[1] != default_port else "")
            lines = [
                f"{method} {path} HTTP/1.1",
                f"Host: {host}",
                "Connection: close",
                f"Content-Length: {len(body)}",
                *[k + ": " + v for k, v in clean.items()],
            ]
            upstream.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii") + body)
            response = http.client.HTTPResponse(upstream, method=method)
            response.begin()
            if response.status == 101:
                raise Refused("Protocol upgrades are unavailable")
            raw = response.read(MAX_RESPONSE + 1)
            if len(raw) > MAX_RESPONSE:
                raise Refused("Response body limit")
            outgoing = [
                f"HTTP/1.1 {response.status} {response.reason}",
                "Connection: close",
                f"Content-Length: {len(raw)}",
            ]
            for key, value in response.getheaders():
                if key.lower() not in HOP | {"content-length"} and not any(ord(c) < 32 or ord(c) == 127 for c in value):
                    outgoing.append(key + ": " + value)
            # Redirects are returned, never followed. Every successor request is checked again.
            self.request.sendall(("\r\n".join(outgoing) + "\r\n\r\n").encode("latin1") + raw)
        except (Refused, OSError, ValueError, UnicodeError, http.client.HTTPException):
            try:
                self.deny()
            except OSError:
                pass
        finally:
            if stream:
                stream.close()
            if upstream:
                upstream.close()
            self.request.close()


class Proxy(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address, config):
        self.allowed = set(config["allowed_hosts"])
        self.allow_private = config["allow_private_hosts"]
        self.contexts = {}
        self.capacity = threading.BoundedSemaphore(4)
        self.upstream_tls = ssl.create_default_context(cafile=config.get("fixture_upstream_ca"))
        self.upstream_tls.set_alpn_protocols(["http/1.1"])
        for host, files in config["certificates"].items():
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            ctx.set_alpn_protocols(["http/1.1"])
            ctx.load_cert_chain(files["cert"], files["key"])

            def sni(sock, name, context, expected=host):
                if name != expected:
                    return ssl.ALERT_DESCRIPTION_ACCESS_DENIED

            ctx.set_servername_callback(sni)
            self.contexts[host] = ctx
        super().__init__(address, Handler)

    def process_request(self, request, address):
        if not self.capacity.acquire(blocking=False):
            request.close()
            return
        try:
            super().process_request(request, address)
        except (OSError, RuntimeError):
            self.capacity.release()
            request.close()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.capacity.release()


if __name__ == "__main__":
    config = json.loads(open(sys.argv[1]).read())
    with Proxy(("0.0.0.0", 3128), config) as proxy:
        print("SPLIME_PROXY_READY_V1", flush=True)
        proxy.serve_forever(poll_interval=0.1)
