"""Only owned synthetic inert bytes/listener. No upstream metadata/network."""

import json
import socket
import ssl
import threading
import uuid
from pathlib import Path
from importlib.resources import files
from splime_research06.core import digest
from splime_research06.fixture_tls import TLSFixtureOrigin
from splime_research06.upstream_contract import CONTRACT, envelope
from runner_fixtures import certificates
from fixtures import gguf, pack, tree


def implementation():
    result = {}
    for package, key in [("splime_research06", "research_payload"), ("spl", "sdk_payload")]:
        root = Path(str(files(package)))
        result[key] = {
            str(p.relative_to(root)): digest(p.read_bytes())
            for p in root.rglob("*")
            if p.is_file() and p.suffix != ".pyc" and "__pycache__" not in p.parts
        }
    import os

    binding = os.environ.get("G2_PAIR")
    wheels = json.loads(Path(binding).read_bytes())["implementation"] if binding else {}
    # Zero placeholders exist only in synthetic development fixtures before a wheel exists.
    result.update(
        research_wheel_sha256=wheels.get("research_wheel_sha256", "0" * 64),
        sdk_wheel_sha256=wheels.get("sdk_wheel_sha256", "0" * 64),
    )
    return result


class OwnTLS:
    def __init__(self, root):
        self.root = root
        self.requests = []
        self.errors = []
        self.modes = {}
        self.snis = []
        self.redirect_status = 302
        self.redirect_location = "/target"
        ca, leaf, cert, key = certificates(root)
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.minimum_version = ssl.TLSVersion.TLSv1_2
        self.context.load_cert_chain(cert, key)
        self.context.set_servername_callback(lambda s, n, c: self.snis.append(n))
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.sock.settimeout(0.05)
        paths = {"/archive", "/redirect", "/target"} | {f"/p{i}" for i in range(1, 6)}
        self.origin = TLSFixtureOrigin(
            self.sock,
            uuid.uuid4().hex,
            paths,
            hostname="research.test",
            ca_pem=ca,
            leaf_sha256=leaf,
            resolution=(("research.test", "127.0.0.1"),),
        )
        prefix, full = gguf()
        self.full = full
        self.payloads = {"/archive": pack(tree())}
        self.payloads.update({f"/p{i}": prefix for i in range(1, 6)})
        self.payloads["/target"] = self.payloads["/archive"]
        self.payloads["/redirect"] = self.payloads["/archive"]
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.serve, name="g2-own-tls", daemon=False)
        self.thread.start()

    def url(self, path):
        return f"https://research.test:{self.origin.port}{path}"

    def maximal(self):
        """256MiB expanded/512regular members via a 64KiB generator, no huge allocation."""
        import gzip
        import io
        import tarfile

        class Zeros:
            def __init__(self, n):
                self.n = n

            def read(self, n):
                n = min(n, self.n, 65536)
                self.n -= n
                return bytes(n)

        target = io.BytesIO()
        entries = tree()
        used = sum(len(x[1]) for x in entries)
        with gzip.GzipFile(fileobj=target, mode="wb", mtime=0) as g:
            with tarfile.open(fileobj=g, mode="w|", format=tarfile.USTAR_FORMAT) as t:
                for name, data, typ in entries:
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    t.addfile(info, io.BytesIO(data))
                info = tarfile.TarInfo("data/large-inert")
                info.size = 268435456 - used
                t.addfile(info, Zeros(info.size))
                for i in range(508):
                    t.addfile(tarfile.TarInfo(f"data/empty-{i}"), io.BytesIO())
        self.payloads["/archive"] = target.getvalue()
        prefix = self.payloads["/p1"]
        prefix += bytes(4194304 - len(prefix))
        self.full = len(prefix) + 4
        self.payloads.update({f"/p{i}": prefix for i in range(1, 6)})

    def plan(self, kinds=("archive", "gguf", "gguf", "gguf", "gguf", "gguf")):
        resources = []
        for i, kind in enumerate(kinds):
            path = "/archive" if kind == "archive" else f"/p{max(1, i)}"
            data = self.payloads[path]
            resources.append(
                dict(
                    id=f"payload-{i}",
                    kind=kind,
                    url=self.url(path),
                    revision="synthetic-g2-v1",
                    bytes=len(data),
                    full_bytes=len(data) if kind == "archive" else self.full,
                    full_sha256=digest(data)
                    if kind == "archive"
                    else digest(data + bytes(self.full - len(data))),
                    entry="bin/llama-cli" if kind == "archive" else None,
                    range=None if kind == "archive" else f"bytes=0-{len(data) - 1}",
                    provenance={"scope": "OWN_SYNTHETIC_INERT_FIXTURE"},
                )
            )
        return dict(
            version=CONTRACT["version"],
            operation="op-" + uuid.uuid4().hex,
            scope="synthetic",
            contract=CONTRACT,
            implementation=implementation(),
            resources=resources,
            budget=envelope(resources),
            disk_cap=CONTRACT["disk_cap"],
            strict_physical_disk=False,
            strict_host_total=False,
            store=str(self.root / "planned-run"),
        )

    def close(self):
        self.stop.set()
        self.thread.join(4)
        assert not self.thread.is_alive()
        self.sock.close()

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
                            assert len(req) <= CONTRACT["request_credit"]
                        if not req:
                            continue
                        method, path = req.decode().split()[:2]
                        self.requests.append(dict(method=method, path=path, request=req.decode()))
                        assert f"X-SPLime-Fixture: {self.origin.nonce}\r\n".encode() in req
                        mode = self.modes.get((method, path), self.modes.get(path, "good"))
                        body = self.payloads[path.split("?", 1)[0]]
                        prefix = path.startswith("/p")
                        status = 206 if prefix and method == "GET" else 200
                        headers = {
                            "Content-Length": str(self.full if prefix and method == "HEAD" else len(body)),
                            "ETag": '"fixture-g2"',
                        }
                        if prefix and method == "GET":
                            headers["Content-Range"] = f"bytes 0-{len(body) - 1}/{self.full}"
                        if path == "/redirect" or mode in ("redirect", "cycle"):
                            status = self.redirect_status
                            headers["Location"] = "/redirect" if mode == "cycle" else self.redirect_location
                        if mode == "unknown-redirect":
                            status = 302
                            headers["Location"] = "https://elsewhere.test/unknown"
                        if mode == "head-unsupported":
                            status = 405
                        if mode == "head-501":
                            status = 501
                        if mode == "head-206":
                            status = 206
                        if mode == "no-etag":
                            headers.pop("ETag")
                        if mode == "full-range":
                            headers["Content-Range"] = f"bytes 0-{len(body) - 1}/{self.full + 1}"
                        if mode == "status":
                            status = 200 if prefix else 206
                        if mode == "length":
                            headers["Content-Length"] = str(len(body) + 1)
                        if mode == "range":
                            headers["Content-Range"] = "bytes 1-2/3"
                        if mode == "etag":
                            headers["ETag"] = '"drift"'
                        if mode == "weak":
                            headers["ETag"] = 'W/"weak"'
                        if mode == "chunked":
                            headers["Transfer-Encoding"] = "chunked"
                        if mode == "encoding":
                            headers["Content-Encoding"] = "gzip"
                        if mode == "duplicate":
                            headers["etag"] = '"duplicate"'
                        if mode == "headers":
                            headers["X-Large"] = "x" * 16384
                        if mode == "no-length":
                            headers.pop("Content-Length")
                        if mode == "short":
                            body = body[:-1]
                        if mode == "extra":
                            body += b"!"
                        if mode == "hash":
                            body = b"x" * len(body)
                        rawheader = (
                            f"HTTP/1.1 {status} OK\r\n"
                            + "".join(f"{k}: {v}\r\n" for k, v in headers.items())
                            + "\r\n"
                        ).encode()
                        c.sendall(rawheader)
                        if method == "GET":
                            c.sendall(body)
                except (OSError, ssl.SSLError):
                    pass
                except BaseException as e:
                    self.errors.append(repr(e))
