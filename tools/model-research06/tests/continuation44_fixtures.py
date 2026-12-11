"""Own loopback TLS/inert data and exact accepted v4 fixture producer. No live Session."""

from copy import deepcopy
from email.utils import formatdate
import json
import os
import socket
import ssl
import subprocess
import threading
import time
import uuid
from pathlib import Path
from splime_research06.core import digest, encoded
from splime_research06.fixture_tls import TLSFixtureOrigin
from splime_research06.upstream_connector import FixtureConnector
from splime_research06.upstream_contract import BASE_CONTRACT, CONTRACT, envelope, url_policy
from upstream35_fixtures import implementation
from runner_fixtures import certificates
from fixtures import pack, tree, gguf


class ExactConnector(FixtureConnector):
    def __init__(self, origin, targets):
        super().__init__(origin)
        self.targets = set(targets)

    def validate_url(self, url):
        self.origin.valid()
        host, port, path = url_policy(url, fixture=True)
        if host == self.origin.hostname and port == self.origin.port and path in self.targets:
            return "https", host, port, path
        return super().validate_url(url)


class TLS44:
    def __init__(self, root):
        self.root = root
        self.requests = []
        self.errors = []
        self.redirects = {}
        self.extra_headers = {}
        self.modes = {}
        ca, leaf, cert, key = certificates(root)
        self.ca = ca
        self.leaf = leaf
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.minimum_version = ssl.TLSVersion.TLSv1_2
        self.context.load_cert_chain(cert, key)
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.sock.settimeout(0.05)
        self.paths = {"/archive", "/target", "/p1", "/p2", "/p3", "/p4", "/p5"}
        self.origin = TLSFixtureOrigin(
            self.sock,
            uuid.uuid4().hex,
            self.paths,
            hostname="research.test",
            ca_pem=ca,
            leaf_sha256=leaf,
            resolution=(("research.test", "127.0.0.1"),),
        )
        prefix, self.full = gguf()
        self.payloads = {"/archive": pack(tree())}
        self.payloads["/target"] = self.payloads["/archive"]
        self.payloads.update({f"/p{i}": prefix for i in range(1, 6)})
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.serve, name="own-continuation44-TLS", daemon=False)
        self.thread.start()

    def url(self, path):
        return f"https://research.test:{self.origin.port}" + path

    def signed(self, seconds=300):
        return "/target?Expires=" + str(int(time.time()) + seconds) + "&Signature=SYNTHETIC-CANARY"

    def plan(self, kinds=("archive",), legacy=False):
        rs = []
        for i, kind in enumerate(kinds):
            path = "/archive" if kind == "archive" else f"/p{max(i, 1)}"
            data = self.payloads[path]
            rs.append(
                dict(
                    id=f"payload-{i}",
                    kind=kind,
                    url=self.url(path),
                    revision="SYNTHETIC-v4-fixture",
                    bytes=len(data),
                    full_bytes=len(data) if kind == "archive" else self.full,
                    full_sha256=digest(data)
                    if kind == "archive"
                    else digest(data + bytes(self.full - len(data))),
                    entry="bin/llama-cli" if kind == "archive" else None,
                    range=None if kind == "archive" else f"bytes=0-{len(data) - 1}",
                    provenance=dict(scope="OWN_SYNTHETIC_INERT"),
                )
            )
        impl = (
            deepcopy(json.loads(Path(os.environ["R44_BASE_PLAN"]).read_bytes())["implementation"])
            if legacy
            else implementation()
        )
        return dict(
            version=4 if legacy else 5,
            operation="op-" + uuid.uuid4().hex,
            scope="synthetic",
            contract=BASE_CONTRACT if legacy else CONTRACT,
            implementation=impl,
            resources=rs,
            budget=envelope(rs),
            disk_cap=CONTRACT["disk_cap"],
            strict_physical_disk=False,
            strict_host_total=False,
            store=str(self.root / "run"),
        )

    def serve(self):
        while not self.stop.is_set():
            try:
                raw, _ = self.sock.accept()
            except socket.timeout:
                continue
            with raw:
                try:
                    raw.settimeout(2)
                    with self.context.wrap_socket(raw, server_side=True) as c:
                        req = bytearray()
                        while not req.endswith(b"\r\n\r\n"):
                            b = c.recv(1)
                            if not b:
                                break
                            req.extend(b)
                            assert len(req) <= 4096
                        if not req:
                            continue
                        method, path, _ = req.decode().split("\r\n")[0].split(" ")
                        assert f"X-SPLime-Fixture: {self.origin.nonce}\r\n".encode() in req
                        self.requests.append(dict(method=method, path=path, raw=req.decode()))
                        body = self.payloads[path.split("?", 1)[0]]
                        prefix = path.startswith("/p")
                        headers = {
                            "Date": formatdate(usegmt=True),
                            "Age": "0",
                            "Cache-Control": "no-cache",
                            "Expires": formatdate(time.time() + 600, usegmt=True),
                            "ETag": '"fixture-44"',
                            "Content-Length": str(self.full if prefix and method == "HEAD" else len(body)),
                        }
                        status = 206 if prefix and method == "GET" else 200
                        if prefix and method == "GET":
                            headers["Content-Range"] = f"bytes 0-{len(body) - 1}/{self.full}"
                        if path in self.redirects:
                            status = 302
                            headers["Location"] = self.redirects[path]
                        headers.update(self.extra_headers)
                        mode = self.modes.get((method, path))
                        if mode == "short":
                            body = body[:-1]
                        if mode == "etag":
                            headers["ETag"] = '"changed"'
                        if mode == "redirect":
                            status = 302
                            headers["Location"] = "/archive"
                        c.sendall(
                            (
                                f"HTTP/1.1 {status} OK\r\n"
                                + "".join(f"{k}: {v}\r\n" for k, v in headers.items())
                                + "\r\n"
                            ).encode()
                        )
                        if method == "GET":
                            c.sendall(body)
                except (OSError, ssl.SSLError):
                    pass
                except BaseException as e:
                    self.errors.append(type(e).__name__ + ":" + str(e))

    def close(self):
        self.stop.set()
        self.thread.join(4)
        assert not self.thread.is_alive()
        self.sock.close()
        assert not self.errors, self.errors


def create_v4(root, tls, plan, mode):
    """A real old-code subprocess creates v4; parent does not fabricate an old ledger."""
    planfile = root / "BASE_PLAN.json"
    planfile.write_bytes(encoded(plan))
    config = root / "v4-config.json"
    config.write_bytes(
        encoded(
            dict(
                plan_file=str(planfile),
                base=str(root),
                fd=tls.sock.fileno(),
                ca=tls.ca,
                leaf=tls.leaf,
                nonce=tls.origin.nonce,
                paths=sorted(tls.paths),
                mode=mode,
            )
        )
    )
    argv = [
        os.environ["R44_OLD_PYTHON"],
        "-I",
        "-B",
        str(Path(__file__).with_name("continuation44_v4_child.py")),
        str(config),
    ]
    started = time.monotonic()
    p = subprocess.run(argv, cwd=root, capture_output=True, pass_fds=(tls.sock.fileno(),))
    (root / "v4.stdout").write_bytes(p.stdout)
    (root / "v4.stderr").write_bytes(p.stderr)
    (root / "v4-command.json").write_bytes(
        encoded(dict(command=argv, exit=p.returncode, positive_wait=True, elapsed=time.monotonic() - started))
    )
    assert p.returncode == 0, p.stderr.decode()[-2000:]
    return planfile
