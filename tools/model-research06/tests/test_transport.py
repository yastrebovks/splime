import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from unittest.mock import patch
from splime_research06.core import Refusal, digest
from splime_research06.transport import FixtureOrigin, Session, https_boundary, production_fetch


class Server:
    def __init__(self, mode="good"):
        self.mode = mode
        self.nonce = uuid.uuid4().hex
        self.requests = []
        self.errors = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.sock.settimeout(0.1)
        self.stop = threading.Event()
        self.entered = threading.Event()
        self.release = threading.Event()
        self.thread = threading.Thread(target=self.serve, name="own-research-fixture", daemon=False)
        self.origin = FixtureOrigin(
            self.sock, self.nonce, {"/good", "/redirect", "/error", "/again", "/other"}
        )
        self.thread.start()

    def close(self):
        self.release.set()
        self.stop.set()
        self.thread.join(3)
        assert not self.thread.is_alive()
        self.sock.close()

    def serve(self):
        while not self.stop.is_set():
            try:
                c, _ = self.sock.accept()
            except socket.timeout:
                continue
            with c:
                try:
                    c.settimeout(2)
                    request = b""
                    while not request.endswith(b"\r\n\r\n"):
                        b = c.recv(1024)
                        if not b:
                            break
                        request += b
                        if len(request) > 2048:
                            raise AssertionError("unbounded request")
                    self.requests.append(request.decode())
                    path = request.split()[1].decode()
                    mode = self.mode
                    if mode == "error_then_good":
                        mode = "error" if len(self.requests) == 1 else "good"
                    if path == "/redirect":
                        mode = "redirect"
                    if path == "/error":
                        mode = "error"
                    headers = {
                        "X-SPLime-Fixture": self.nonce,
                        "Content-Length": "4",
                        "ETag": '"v1"',
                        "Content-Range": "bytes 0-3/10",
                    }
                    code = 206 if b"Range:" in request else 200
                    body = b"data"
                    if mode == "200":
                        code = 200
                    if mode == "range":
                        headers["Content-Range"] = "bytes 1-4/10"
                    if mode == "length":
                        headers["Content-Length"] = "5"
                    if mode == "encoding":
                        headers["Content-Encoding"] = "gzip"
                    if mode == "etag":
                        headers["ETag"] = '"v2"'
                    if mode == "no_length":
                        del headers["Content-Length"]
                    if mode == "chunked":
                        headers["Transfer-Encoding"] = "chunked"
                    if mode == "headers":
                        headers["X-Large"] = "x" * 17000
                    if mode == "duplicate":
                        headers["etag"] = '"v1"'
                    if mode == "short":
                        body = b"da"
                    if mode == "extra":
                        body += b"!"
                    if mode == "redirect":
                        code = 302
                        headers["Location"] = "/good"
                        body = b"NEVER_READ_ERROR_BODY" * 100
                    if mode == "off_origin":
                        code = 302
                        headers["Location"] = "http://127.0.0.1:1/secret"
                    if mode == "redirect_loop":
                        code = 302
                        headers["Location"] = "/again"
                    if mode == "error":
                        code = 503
                        body = b"NEVER_READ_ERROR_BODY" * 100
                    if mode == "stall":
                        self.entered.set()
                        self.release.wait(2)
                    response = (
                        f"HTTP/1.1 {code} fixture\r\n".encode()
                        + b"".join(f"{k}: {v}\r\n".encode() for k, v in headers.items())
                        + b"\r\n"
                    )
                    c.sendall(response)
                    if mode == "fragment":
                        for b in body:
                            c.sendall(bytes([b]))
                            time.sleep(0.005)
                    else:
                        c.sendall(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                except BaseException as e:
                    self.errors.append(repr(e))


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def session(self, mode="good", budget=300000, disk=16):
        srv = Server(mode)
        self.addCleanup(srv.close)
        name = "fixture-" + uuid.uuid4().hex[:16]
        s = Session(self.root, name, budget, disk, srv.origin)
        self.addCleanup(s.close)
        return srv, s, name

    def fetch(self, s, path="/good", prefix=True, expected=None, cancel=lambda: False):
        return s.fetch(
            path,
            4,
            10 if prefix else 4,
            expected if prefix else digest(b"data"),
            '"v1"',
            prefix=prefix,
            cancel=cancel,
        )

    def test_real_loopback_206_hash_replay_and_single_copy(self):
        srv, s, name = self.session()
        r = self.fetch(s)
        self.assertEqual(r["status"], "OBSERVED")
        self.assertEqual(r["bytes"], 4)
        self.assertEqual(r["durable_debit"], 16384 + 5)
        self.assertEqual(r["actual_body_bytes"], 4)
        self.assertEqual(s.retained()["retained_input_bytes"], 4)
        self.assertEqual(len(list(s.root.glob("input-*"))), 1)
        s.close()
        r2 = Session(self.root, name, 300000, 16, srv.origin, reopen=True)
        self.addCleanup(r2.close)
        self.assertTrue(self.fetch(r2)["replay"])
        self.assertEqual(len(srv.requests), 1)
        self.assertEqual(r2.db.execute("SELECT debit FROM policy").fetchone()[0], 16389)

    def test_full_file_hash_and_wrong_hash(self):
        srv, s, _ = self.session()
        self.assertEqual(self.fetch(s, prefix=False)["scope"], "full-file")
        srv, s, _ = self.session()
        with self.assertRaisesRegex(Refusal, "HTTP_HASH"):
            self.fetch(s, expected="a" * 64)
        self.assertEqual(s.retained()["retained_input_bytes"], 0)

    def test_response_policy_errors(self):
        modes = {
            "200": "HTTP_STATUS",
            "range": "HTTP_RANGE",
            "length": "HTTP_LENGTH_ENCODING",
            "encoding": "HTTP_LENGTH_ENCODING",
            "etag": "HTTP_IDENTITY",
            "no_length": "UNSUPPORTED_BODY_FRAMING",
            "chunked": "UNSUPPORTED_BODY_FRAMING",
            "headers": "HEADER_LIMIT",
            "duplicate": "HTTP_HEADER",
            "short": "SHORT_BODY",
            "extra": "EXTRA_BODY",
            "off_origin": "REDIRECT_POLICY",
            "redirect_loop": "REDIRECT_POLICY",
        }
        for mode, code in modes.items():
            with self.subTest(mode=mode):
                srv, s, _ = self.session(mode)
                with self.assertRaisesRegex(Refusal, code):
                    self.fetch(s)
                self.assertEqual(s.retained()["retained_input_bytes"], 0)
                self.assertEqual(len(list(s.root.glob("input-*"))), 0)
                self.assertLessEqual(s.db.execute("SELECT debit FROM policy").fetchone()[0], 300000)
                self.assertEqual(srv.errors, [])

    def test_redirect_error_retry_durable_accounting(self):
        srv, s, _ = self.session()
        r = self.fetch(s, path="/redirect")
        self.assertEqual(r["durable_debit"], 2 * 16384 + 5)
        self.assertEqual(r["actual_body_bytes"], 4)
        self.assertEqual(len(srv.requests), 2)
        srv, s, _ = self.session("error_then_good")
        r = self.fetch(s)
        self.assertEqual(r["durable_debit"], 2 * 16384 + 5)
        self.assertEqual(len(srv.requests), 2)
        srv, s, name = self.session("error")
        with self.assertRaisesRegex(Refusal, "ATTEMPTS_EXHAUSTED"):
            self.fetch(s)
        self.assertEqual(s.db.execute("SELECT debit FROM policy").fetchone()[0], 3 * 16384)
        s.close()
        other = Session(self.root, name, 300000, 16, srv.origin, reopen=True)
        self.addCleanup(other.close)
        with self.assertRaisesRegex(Refusal, "ATTEMPTS_EXHAUSTED"):
            self.fetch(other)
        self.assertEqual(len(srv.requests), 3)

    def test_budget_zero_and_partial_credit_stop(self):
        srv, s, _ = self.session(budget=0)
        with self.assertRaisesRegex(Refusal, "APPLICATION_BUDGET"):
            self.fetch(s)
        self.assertEqual(len(srv.requests), 0)
        srv, s, _ = self.session(budget=16387)
        with self.assertRaisesRegex(Refusal, "APPLICATION_BUDGET"):
            self.fetch(s)
        self.assertEqual(s.retained()["retained_input_bytes"], 0)
        self.assertEqual(s.db.execute("SELECT debit FROM policy").fetchone()[0], 16384)

    def test_fragmented_body_does_not_multiply_credit(self):
        srv, s, _ = self.session("fragment")
        r = self.fetch(s)
        self.assertEqual(r["durable_debit"], 16389)

    def test_cancel_restart_no_implicit_fetch_or_credit_reset(self):
        srv, s, name = self.session()
        flag = threading.Event()
        actual = os.fsync

        def sync(fd):
            actual(fd)
            if any(s.root.glob("input-*")):
                flag.set()

        with patch("os.fsync", side_effect=sync):
            with self.assertRaisesRegex(Refusal, "CANCELLED"):
                self.fetch(s, cancel=flag.is_set)
        self.assertEqual(s.retained()["retained_input_bytes"], 0)
        debit = s.db.execute("SELECT debit FROM policy").fetchone()[0]
        s.close()
        count = len(srv.requests)
        nxt = Session(self.root, name, 300000, 16, srv.origin, reopen=True)
        self.addCleanup(nxt.close)
        self.assertEqual(len(srv.requests), count)
        self.assertEqual(nxt.db.execute("SELECT debit FROM policy").fetchone()[0], debit)
        self.assertEqual(self.fetch(nxt)["status"], "OBSERVED")
        self.assertEqual(len(srv.requests), count + 1)

    def test_process_crash_after_write_counts_stale_before_retry(self):
        srv = Server()
        self.addCleanup(srv.close)
        name = "fixture-" + uuid.uuid4().hex[:16]
        code = """import socket,sys,os\nfrom pathlib import Path\nfrom splime_research06.transport import Session,FixtureOrigin\nlistener=socket.socket(fileno=int(sys.argv[1]))\norigin=FixtureOrigin(listener,sys.argv[2],{'/good'})\ns=Session(Path(sys.argv[3]),sys.argv[4],300000,4,origin)\nreal=os.fsync\ndef crash(fd):\n real(fd)\n if list(s.root.glob('input-*')):os._exit(77)\nos.fsync=crash\ns.fetch('/good',4,10,None,'"v1"',prefix=True)\n"""
        p = subprocess.run(
            [sys.executable, "-B", "-c", code, str(srv.sock.fileno()), srv.nonce, str(self.root), name],
            pass_fds=(srv.sock.fileno(),),
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(p.returncode, 77, p.stderr.decode())
        s = Session(self.root, name, 300000, 4, srv.origin, reopen=True)
        self.addCleanup(s.close)
        self.assertEqual(s.retained()["retained_input_bytes"], 4)
        self.assertEqual(s.db.execute("SELECT written FROM resources").fetchone()[0], 0)
        before = s.db.execute("SELECT debit FROM policy").fetchone()[0]
        self.assertEqual(before, 16389)
        self.assertEqual(self.fetch(s)["status"], "OBSERVED")
        self.assertEqual(s.retained()["retained_input_bytes"], 4)
        self.assertEqual(len(list(s.root.glob("input-*"))), 1)

    def test_concurrent_owner_lock_and_thread_guard(self):
        srv, s, name = self.session()
        with self.assertRaises(BlockingIOError):
            Session(self.root, name, 300000, 16, srv.origin, reopen=True)
        s.busy.acquire()
        try:
            with self.assertRaisesRegex(Refusal, "SESSION_BUSY"):
                self.fetch(s)
        finally:
            s.busy.release()
        self.assertEqual(len(srv.requests), 0)

    def test_aggregate_disk_stale_and_identity(self):
        srv, s, _ = self.session(disk=4)
        self.fetch(s)
        with self.assertRaisesRegex(Refusal, "INPUT_DISK_CAP"):
            self.fetch(s, path="/other")
        with self.assertRaisesRegex(Refusal, "RESOURCE_IDENTITY_CHANGED"):
            s.fetch("/good", 4, 11, None, '"v1"', prefix=True)
        (s.root / "input-unknown").write_bytes(b"x")
        with self.assertRaisesRegex(Refusal, "STALE_OWNERSHIP_UNKNOWN"):
            self.fetch(s)

    def test_real_filesystem_substitution_no_escape_or_delete(self):
        srv, s, _ = self.session()
        target = self.root / "foreign"
        target.write_bytes(b"unchanged")
        key = "input-" + digest(b"/good")
        (s.root / key).symlink_to(target)
        with self.assertRaisesRegex(Refusal, "SESSION_UNSAFE_OBJECT"):
            self.fetch(s)
        self.assertEqual(target.read_bytes(), b"unchanged")
        self.assertEqual(len(srv.requests), 0)

    def test_disk_write_failure_keeps_debit_no_copy(self):
        srv, s, _ = self.session()
        with patch("os.write", side_effect=OSError(28, "synthetic ENOSPC")):
            with self.assertRaises(OSError):
                self.fetch(s)
        self.assertEqual(s.retained()["retained_input_bytes"], 0)
        self.assertEqual(s.db.execute("SELECT debit FROM policy").fetchone()[0], 16389)

    def test_https_dns_tls_peer_boundary_only(self):
        url = "https://example.org/pinned"
        allow = {url}
        context = ssl.create_default_context()
        r = https_boundary(url, allow, ["8.8.8.8"], "8.8.8.8", context, "example.org", "TLSv1.3")
        self.assertEqual(r["external_https"], "NOT_RUN")
        cases = [
            (url, allow, ["127.0.0.1"], "127.0.0.1", context, "example.org", "TLSv1.3"),
            (url, allow, ["8.8.8.8", "10.0.0.1"], "8.8.8.8", context, "example.org", "TLSv1.3"),
            (url, allow, ["8.8.8.8"], "1.1.1.1", context, "example.org", "TLSv1.3"),
            (url, allow, ["::ffff:8.8.8.8"], "::ffff:8.8.8.8", context, "example.org", "TLSv1.3"),
            (url, allow, ["8.8.8.8"], "8.8.8.8", context, "other", "TLSv1.3"),
            (url, allow, ["8.8.8.8"], "8.8.8.8", context, "example.org", "TLSv1.1"),
        ]
        for args in cases:
            with self.assertRaises(Refusal):
                https_boundary(*args)
        for evil in (
            "http://example.org/pinned",
            "https://user:secret@example.org/pinned",
            "https://example.org:444/pinned",
            "https://example.org/pinned?token=x",
            "https://localhost/pinned",
        ):
            with self.assertRaises(Refusal):
                https_boundary(evil, {evil}, ["8.8.8.8"], "8.8.8.8", context, "example.org", "TLSv1.3")
        insecure = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        insecure.check_hostname = False
        insecure.verify_mode = ssl.CERT_NONE
        with self.assertRaises(Refusal):
            https_boundary(url, allow, ["8.8.8.8"], "8.8.8.8", insecure, "example.org", "TLSv1.3")

    def test_production_disabled_before_dns_socket_proxy(self):
        with (
            patch("socket.socket", side_effect=AssertionError("egress")),
            patch("socket.getaddrinfo", side_effect=AssertionError("DNS")),
        ):
            with self.assertRaisesRegex(Refusal, "PRODUCTION_PAYLOAD_NOT_AUTHORIZED"):
                production_fetch("https://github.com/payload", plan={"budget": 123})
        srv, s, _ = self.session()
        with patch.dict(
            os.environ,
            {"HTTP_PROXY": "http://secret:pw@10.0.0.1", "HTTPS_PROXY": "http://secret:pw@10.0.0.1"},
        ):
            self.fetch(s)
        self.assertFalse(
            any(x in srv.requests[0].lower() for x in ("authorization", "cookie", "secret", "proxy"))
        )


if __name__ == "__main__":
    unittest.main()
