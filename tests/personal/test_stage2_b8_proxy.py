"""Real HTTP/TLS exact-authority proxy probes over disposable loopback fixtures."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
import http.client
import socket
import ssl
import pytest


@contextmanager
def servers(tmp_path, monkeypatch, *, tls=False):
    from spl.personal import sandbox_proxy as proxy
    from spl.personal.sandbox_certificates import prepare

    ca, certificates = prepare(tmp_path / "certs", ["allowed.test"])
    ca_path = tmp_path / "ca.pem"
    ca_path.write_bytes(ca)
    certs = {h: {k: str(tmp_path / "certs" / Path(v).name) for k, v in row.items()} for h, row in certificates.items()}
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            calls.append((self.path, self.headers["Host"]))
            if self.path.startswith("/redirect"):
                self.send_response(302)
                self.send_header(
                    "Location",
                    "http://"
                    + ("blocked.test" if self.path == "/redirect-out" else "allowed.test")
                    + ":"
                    + str(upstream.server_port)
                    + "/final",
                )
                body = b""
            else:
                self.send_response(200)
                body = b"exact-host-fixture"
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    if tls:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(**{"certfile": certs["allowed.test"]["cert"], "keyfile": certs["allowed.test"]["key"]})
        upstream.socket = ctx.wrap_socket(upstream.socket, server_side=True)
    config = {
        "allowed_hosts": ["allowed.test"],
        "allow_private_hosts": True,
        "certificates": certs,
        "fixture_upstream_ca": str(ca_path),
    }
    server = proxy.Proxy(("127.0.0.1", 0), config)
    original = socket.getaddrinfo

    def addresses(host, port, *args, **kwargs):
        return original("127.0.0.1" if host == "allowed.test" else host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", addresses)
    workers = [Thread(target=s.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True) for s in [upstream, server]]
    for t in workers:
        t.start()
    try:
        yield proxy, server, upstream, calls, ca
    finally:
        for s in [server, upstream]:
            s.shutdown()
            s.server_close()
        for t in workers:
            t.join(2)
            assert not t.is_alive()


def request(server, url, *, host=None, extra=None):
    c = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=3)
    try:
        c.request("GET", url, headers={"Host": host or url.split("/")[2], **(extra or {})})
        r = c.getresponse()
        return r.status, r.read(), dict(r.getheaders())
    finally:
        c.close()


def test_only_exact_http_host_is_forwarded_and_each_redirect_is_rechecked(tmp_path, monkeypatch):
    with servers(tmp_path, monkeypatch) as (_, server, upstream, calls, _):
        base = "http://allowed.test:" + str(upstream.server_port)
        assert request(server, base + "/ok")[:2] == (200, b"exact-host-fixture")
        assert request(server, base + "/wrong", host="blocked.test:" + str(upstream.server_port))[0] == 403
        status, _, headers = request(server, base + "/redirect-out")
        assert status == 302
        assert request(server, headers["Location"])[0] == 403
        status, _, headers = request(server, base + "/redirect-in")
        assert status == 302
        assert request(server, headers["Location"])[0] == 200
        assert [p for p, _ in calls] == ["/ok", "/redirect-out", "/redirect-in", "/final"]
        assert request(server, base + "/upgrade", extra={"Connection": "Upgrade", "Upgrade": "websocket"})[0] == 403


def tls_client(server, port, ca, *, sni="allowed.test"):
    raw = socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=3)
    raw.sendall(
        ("CONNECT allowed.test:" + str(port) + " HTTP/1.1\r\nHost: allowed.test:" + str(port) + "\r\n\r\n").encode()
    )
    response = b""
    while not response.endswith(b"\r\n\r\n"):
        response += raw.recv(1)
    assert response.startswith(b"HTTP/1.1 200 ")
    try:
        return ssl.create_default_context(cadata=ca.decode()).wrap_socket(raw, server_hostname=sni)
    except ssl.SSLError:
        raw.close()
        raise


def test_tls_sni_inner_host_and_connect_authority_must_all_match(tmp_path, monkeypatch):
    with servers(tmp_path, monkeypatch, tls=True) as (_, server, upstream, calls, ca):
        with tls_client(server, upstream.server_port, ca) as c:
            c.sendall(("GET /tls-ok HTTP/1.1\r\nHost: allowed.test:" + str(upstream.server_port) + "\r\n\r\n").encode())
            r = http.client.HTTPResponse(c)
            r.begin()
            assert r.status == 200 and r.read() == b"exact-host-fixture"
        with tls_client(server, upstream.server_port, ca) as c:
            c.sendall(b"GET /blocked HTTP/1.1\r\nHost: blocked.test\r\n\r\n")
            r = http.client.HTTPResponse(c)
            r.begin()
            assert r.status == 403
            r.read()
        with pytest.raises((ssl.SSLError, ConnectionError)):
            with tls_client(server, upstream.server_port, ca, sni="blocked.test") as c:
                c.sendall(b"GET /bad HTTP/1.1\r\nHost: blocked.test\r\n\r\n")
                c.recv(1)
        with tls_client(server, upstream.server_port, ca) as c:
            c.sendall(b"POSTGRES-OTHER-PROTOCOL\r\n\r\n")
            r = http.client.HTTPResponse(c)
            r.begin()
            assert r.status == 403
            r.read()
        assert [p for p, _ in calls] == ["/tls-ok"]


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "169.254.169.254",
        "10.0.0.1",
        "172.17.0.1",
        "::1",
        "::ffff:127.0.0.1",
        "64:ff9b::a9fe:a9fe",
        "2002:7f00:1::1",
    ],
)
def test_private_mapped_and_translation_addresses_need_explicit_owner_ack(address):
    from spl.personal.sandbox_proxy import public_ip

    assert not public_ip(address)
