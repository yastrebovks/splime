"""Real PyPI advisory headers may repeat; framing/authORITY headers stay strict."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
import time
import pytest
from spl.personal.model_transport import FixtureTransport
from spl.personal.model_catalog import ModelError


@contextmanager
def host(headers):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            for k, v in headers:
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(b"wheel-test")

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield "http://127.0.0.1:" + str(server.server_port)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)


def test_pypi_ignores_repeated_advisory_hashes_but_default_transport_keeps_its_strict_policy():
    from spl.personal.sandbox_dependencies import PyPITransport

    class PyPIFixture(FixtureTransport):
        ignored_response_headers = PyPITransport.ignored_response_headers

    with host([("Content-Length", "10"), ("x-goog-hash", "crc32c=fixture"), ("x-goog-hash", "md5=fixture")]) as origin:
        with pytest.raises(ModelError):
            FixtureTransport(origin).open(origin, 0, None, lambda n: None, deadline=time.monotonic() + 3)
        response = PyPIFixture(origin).open(origin, 0, None, lambda n: None, deadline=time.monotonic() + 3)
        try:
            assert response.read(10) == b"wheel-test" and "x-goog-hash" not in response.headers
        finally:
            response.close()


@pytest.mark.parametrize("name", ["Content-Length", "Transfer-Encoding", "ETag", "Location"])
def test_pypi_never_ignores_duplicate_framing_or_identity_headers(name):
    from spl.personal.sandbox_dependencies import PyPITransport

    class PyPIFixture(FixtureTransport):
        ignored_response_headers = PyPITransport.ignored_response_headers

    with host([(name, "10"), (name, "10")]) as origin:
        with pytest.raises(ModelError):
            PyPIFixture(origin).open(origin, 0, None, lambda n: None, deadline=time.monotonic() + 3)
