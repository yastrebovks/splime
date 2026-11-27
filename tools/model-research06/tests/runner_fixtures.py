"""Own inert TLS bytes and certificates. Never a runtime/model fixture."""

import datetime
import socket
import ssl
import threading
import uuid
from pathlib import Path
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from splime_research06.core import digest
from splime_research06.fixture_tls import TLSFixtureOrigin
from fixtures import gguf, pack, tree


def certificates(root):
    now = datetime.datetime.now(datetime.timezone.utc)
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Own Research Test CA")])
    ca = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
        .sign(key, hashes.SHA256())
    )
    leafkey = ec.generate_private_key(ec.SECP256R1())
    leaf = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "research.test")]))
        .issuer_name(subject)
        .public_key(leafkey.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("research.test")]), False)
        .sign(key, hashes.SHA256())
    )
    pem = ca.public_bytes(serialization.Encoding.PEM).decode()
    cert = root / "leaf.pem"
    cert.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    private = root / "leaf.key"
    private.write_bytes(
        leafkey.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    private.chmod(0o600)
    return pem, digest(leaf.public_bytes(serialization.Encoding.DER)), cert, private


class TLSFixture:
    def __init__(self, root: Path, mode="good"):
        self.mode = mode
        self.requests = []
        self.snis = []
        self.errors = []
        ca, leaf, cert, key = certificates(root)
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.minimum_version = ssl.TLSVersion.TLSv1_2
        self.context.load_cert_chain(cert, key)
        self.context.set_servername_callback(lambda sock, name, ctx: self.snis.append(name))
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.sock.settimeout(0.05)
        self.nonce = uuid.uuid4().hex
        self.paths = {"/archive", "/gguf", "/gguf2", "/redir", "/other", "/error"}
        self.origin = TLSFixtureOrigin(
            self.sock,
            self.nonce,
            self.paths,
            hostname="research.test",
            ca_pem=ca,
            leaf_sha256=leaf,
            resolution=(("research.test", "127.0.0.1"),),
        )
        prefix, full = gguf()
        self.prefix = prefix
        self.full = full
        self.archive = pack(tree())
        self.payloads = {
            "/archive": self.archive,
            "/gguf": prefix,
            "/gguf2": prefix,
            "/redir": self.archive,
            "/other": b"other",
        }
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.serve, name="own-research-tls", daemon=False)
        self.thread.start()

    def plan(self, kinds=("archive", "gguf"), budget=4 << 20):
        rs = []
        for i, kind in enumerate(kinds):
            path = "/archive" if kind == "archive" else "/gguf" if i < 2 else "/gguf2"
            data = self.payloads[path]
            full = self.full if kind == "gguf" else len(data)
            fullsha = digest(data + bytes(full - len(data))) if kind == "gguf" else digest(data)
            rs.append(
                dict(
                    id="r-" + str(i),
                    kind=kind,
                    path=path,
                    bytes=len(data),
                    sha256=digest(data),
                    full_bytes=full,
                    full_sha256=fullsha,
                    etag='"fixture-v1"',
                    edges=[],
                    entry="bin/llama-cli" if kind == "archive" else None,
                    range=f"bytes=0-{len(data) - 1}" if kind == "gguf" else None,
                )
            )
        return dict(
            version=1,
            operation="op-" + uuid.uuid4().hex,
            resources=rs,
            budget=budget,
            disk_cap=8 << 20,
            strict_physical_disk=False,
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
                        req = b""
                        while not req.endswith(b"\r\n\r\n"):
                            part = c.recv(1024)
                            if not part:
                                break
                            req += part
                            assert len(req) <= 2048
                        if not req:
                            continue
                        self.requests.append(req.decode())
                        path = req.split()[1].decode()
                        mode = self.mode
                        if mode == "retry-once":
                            mode = "error" if len(self.requests) == 1 else "good"
                        prefix = b"Range:" in req
                        body = self.payloads.get(path, b"no")
                        code = 206 if prefix else 200
                        headers = {
                            "X-SPLime-Fixture": self.nonce,
                            "Content-Length": str(len(body)),
                            "ETag": '"fixture-v1"',
                        }
                        if prefix:
                            headers["Content-Range"] = f"bytes 0-{len(body) - 1}/{self.full}"
                        if path == "/redir":
                            code = 302
                            headers["Location"] = "/archive"
                        if mode == "redirect-other":
                            code = 302
                            headers["Location"] = "/other"
                        if mode == "redirect-absolute":
                            code = 302
                            headers["Location"] = "https://elsewhere.test/archive"
                        if mode == "redirect-loop":
                            code = 302
                            headers["Location"] = path
                        if mode == "error":
                            code = 503
                        if mode == "etag":
                            headers["ETag"] = '"changed"'
                        if mode == "range":
                            headers["Content-Range"] = "bytes 1-2/4"
                        if mode == "status":
                            code = 201
                        if mode == "length":
                            headers["Content-Length"] = str(len(body) + 1)
                        if mode == "encoding":
                            headers["Content-Encoding"] = "gzip"
                        if mode == "chunked":
                            headers["Transfer-Encoding"] = "chunked"
                        if mode == "no-length":
                            del headers["Content-Length"]
                        if mode == "headers":
                            headers["X-Big"] = "x" * 17000
                        if mode == "duplicate":
                            headers["etag"] = '"fixture-v1"'
                        if mode == "short":
                            body = body[:-1]
                        if mode == "extra":
                            body += b"!"
                        if mode == "hash":
                            body = b"x" * len(body)
                        message = (
                            f"HTTP/1.1 {code} OK\r\n"
                            + "".join(f"{k}: {v}\r\n" for k, v in headers.items())
                            + "\r\n"
                        )
                        c.sendall(message.encode() + body)
                except (OSError, ssl.SSLError):
                    pass
                except BaseException as e:
                    self.errors.append(repr(e))
