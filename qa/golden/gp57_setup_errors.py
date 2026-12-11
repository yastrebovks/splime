#!/usr/bin/env python3
"""Loopback server-step failure classes, including a real untrusted TLS peer."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from pathlib import Path
from tempfile import TemporaryDirectory
import datetime
import ipaddress
import json
import socket
import ssl
from support import Personal, main


class Stub(BaseHTTPRequestHandler):
    mode = "ok"

    def log_message(self, *a):
        pass

    def do_GET(self):
        status = 200
        body = {}
        if self.path.endswith("/version"):
            if self.mode == "version":
                status = 409
                body = {"error": {"code": "server_version_unsupported", "message": "Fixture version mismatch"}}
        elif self.path.endswith("/whoami"):
            token = self.headers.get("Authorization")
            if token not in {"Bearer account-fixture", "Bearer worker-fixture"}:
                status = 401
                body = {"error": {"code": "unauthorized", "message": "Do not echo this TOKEN"}}
            elif token == "Bearer worker-fixture":
                body = {"machine_id": "machine-fixture"}
        else:
            status = 404
        self.send_response(status)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())


def check():
    with Personal() as app, TemporaryDirectory(prefix="splime-gp57-tls-") as tmp:
        server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = {
            "server_url": f"http://127.0.0.1:{server.server_port}/api",
            "user_token": "account-fixture",
            "machine_token": "worker-fixture",
            "machine_id": "machine-fixture",
            "display_name": "Fixture",
        }
        try:
            Stub.mode = "ok"
            assert app.request("/experience/server/test", base)["ok"]
            for change, code in [
                ({"user_token": "wrong-account"}, "account_token_rejected"),
                ({"machine_token": "wrong-worker"}, "worker_token_rejected"),
                ({"machine_id": "different-machine"}, "worker_token_rejected"),
            ]:
                value = app.request("/experience/server/test", {**base, **change})
                assert value["code"] == code and "TOKEN" not in value["message"], value
            Stub.mode = "version"
            assert app.request("/experience/server/test", base)["code"] == "server_version_mismatch"
        finally:
            server.shutdown()
            server.server_close()
            thread.join(3)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        assert (
            app.request("/experience/server/test", {**base, "server_url": f"http://127.0.0.1:{port}/api"})["code"]
            == "server_unreachable"
        )
        from cryptography import x509
        from cryptography.x509.oid import NameOID
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Fixture only")])
        now = datetime.datetime.now(datetime.timezone.utc)
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(
                x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False
            )
            .sign(key, hashes.SHA256())
        )
        root = Path(tmp)
        (root / "key.pem").write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
        )
        (root / "key.pem").chmod(0o600)
        (root / "cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        tls = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(root / "cert.pem", root / "key.pem")
        tls.socket = context.wrap_socket(tls.socket, server_side=True)
        thread = Thread(target=tls.serve_forever, daemon=True)
        thread.start()
        try:
            value = app.request(
                "/experience/server/test", {**base, "server_url": f"https://127.0.0.1:{tls.server_port}/api"}
            )
            assert value["code"] == "server_tls_error", value
        finally:
            tls.shutdown()
            tls.server_close()
            thread.join(3)


if __name__ == "__main__":
    main(57, check)
