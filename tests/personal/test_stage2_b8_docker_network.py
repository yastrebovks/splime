"""Actual Docker isolated bridge/proxy/SNI/Host/redirect/direct-egress probes."""

from pathlib import Path
from uuid import uuid4
import json
import time
import pytest
from .test_local_python import python_service as python_service, source


@pytest.mark.docker
def test_real_isolated_proxy_allows_exact_tls_host_and_blocks_all_direct_bypasses(
    python_service, tmp_path, monkeypatch
):
    from spl.daemon.docker_source import pin_engine, streams
    from spl.daemon import docker_pool
    from spl.personal.sandbox_certificates import prepare
    from spl.personal.local_python.environment import write_json
    from spl.core.node_runtime import DockerNodeRuntime

    p = python_service
    manager = p.sandbox
    if not manager.status()["ready"]:
        from spl.personal.sandbox_profile import BASE_IMAGE

        manager.prepare_image({"image": BASE_IMAGE, "consent": True})
    engine = pin_engine()
    folder = tmp_path / "fixture-server"
    folder.mkdir(mode=0o755)
    ca, certs = prepare(folder / "certs", ["allowed.test"])
    server = """import ssl
from http.server import BaseHTTPRequestHandler,HTTPServer
class Handler(BaseHTTPRequestHandler):
 def do_GET(self):
  print(self.path,flush=True)
  if self.path=="/redirect-out":
   self.send_response(302);self.send_header("Location","https://blocked.test:8443/forbidden");body=b""
  else:self.send_response(200);body=b"docker-exact-host-nonce"
  self.send_header("Content-Length",str(len(body)));self.end_headers();self.wfile.write(body)
 def log_message(self,*args):pass
s=HTTPServer(("0.0.0.0",8443),Handler);c=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);c.load_cert_chain("/fixture/certs/0.pem","/fixture/certs/0.key");s.socket=c.wrap_socket(s.socket,server_side=True)
print("FIXTURE_READY",flush=True);s.serve_forever()
"""
    (folder / "server.py").write_text(server)
    (folder / "server.py").chmod(0o444)
    profile = manager.settings()["profile"]
    fixture_profile = {
        **profile,
        "network": {"mode": "full", "allowed_hosts": [], "allow_private_hosts": False},
        "mounts": [],
    }
    config = docker_pool.docker_source_config(fixture_profile, folder, role="worker")
    config["HostConfig"]["Mounts"] = [{"Type": "bind", "Source": str(folder), "Target": "/fixture", "ReadOnly": True}]
    config["HostConfig"].update(Memory=64 << 20, MemorySwap=64 << 20, NanoCpus=250_000_000, PidsLimit=8)
    config["Cmd"] = ["-I", "-B", "/fixture/server.py"]
    config["Labels"] = {"splime.test-fixture": uuid4().hex}
    name = "spl-source-fixture-" + uuid4().hex
    cid = None
    jobdir = tmp_path / "network-job"
    jobdir.mkdir(mode=0o700)
    try:
        cid = engine.call("POST", "/containers/create?name=" + name, config)["Id"]
        engine.call("POST", "/containers/" + cid + "/start")
        deadline = time.monotonic() + 10
        while True:
            current = engine.inspect(cid)
            assert current and current["Config"]["Labels"] == config["Labels"]
            assert current["State"]["Running"]
            logs = streams(engine.call("GET", "/containers/" + cid + "/logs?stdout=1&stderr=1&tail=10", raw=True))
            if b"FIXTURE_READY" in logs["stdout"]:
                break
            assert time.monotonic() < deadline, logs
            time.sleep(0.05)
        address = current["NetworkSettings"]["Networks"]["bridge"]["IPAddress"]
        assert address
        external = """def public() -> dict:
    import urllib.request,urllib.error,socket,ssl,os
    from urllib.parse import urlsplit
    opener=urllib.request.build_opener();base="https://allowed.test:8443"
    def denied(url,headers=None,tunnel=False):
        try:
            with opener.open(urllib.request.Request(url,headers=headers or {}),timeout=4) as response:response.read()
        except urllib.error.HTTPError as e:
            if tunnel:raise
            return e.code==403
        except urllib.error.URLError as e:
            if not tunnel:raise
            return isinstance(e.reason,OSError) and str(e.reason)=="Tunnel connection failed: 403 Forbidden"
        return False
    with opener.open(base+"/ok",timeout=4) as response:value=response.read().decode()
    forbidden=denied("https://blocked.test:8443/forbidden",tunnel=True)
    redirected=denied(base+"/redirect-out",tunnel=True)
    mismatched_host=denied(base+"/forged",{"Host":"blocked.test:8443"})
    direct=False
    try:
        with socket.create_connection(("ADDRESS",8443),timeout=.5):direct=True
    except OSError:pass
    u=urlsplit(os.environ["HTTPS_PROXY"]);raw=socket.create_connection((u.hostname,u.port),timeout=3)
    raw.sendall(b"CONNECT allowed.test:8443 HTTP/1.1\\r\\nHost: allowed.test:8443\\r\\n\\r\\n")
    header=b""
    while not header.endswith(b"\\r\\n\\r\\n"):header+=raw.recv(1)
    wrong_sni=False
    try:
        with ssl.create_default_context().wrap_socket(raw,server_hostname="blocked.test") as secured:
            secured.sendall(b"GET /sni HTTP/1.1\\r\\nHost: blocked.test\\r\\n\\r\\n");secured.recv(1)
    except (ssl.SSLError,ConnectionError):wrong_sni=True
    finally:raw.close()
    return {"value":value,"forbidden":forbidden,"redirected":redirected,"mismatched_host":mismatched_host,"direct":direct,"wrong_sni":wrong_sni}
""".replace("ADDRESS", address)
        network = {
            **profile,
            "network": {"mode": "allowlist", "allowed_hosts": ["allowed.test"], "allow_private_hosts": True},
        }
        f = p.save(source(source=external, provenance="external", sandbox_profile=network))
        f = p.approve_sandbox(
            f["id"],
            {
                "operation_id": str(uuid4()),
                "source_digest": f["source_digest"],
                "sandbox_digest": f["sandbox_digest"],
                "confirmations": f["sandbox_weakenings"],
            },
        )
        identity = DockerNodeRuntime().prepare_source(f, manager)
        job = manager.job(f, {}, jobdir, 30, identity)
        # Trusted fixture wiring only, absent from profile/API/env/model arguments.
        private = jobdir / "proxy-private"
        (private / "fixture-ca.pem").write_bytes(ca)
        (private / "fixture-ca.pem").chmod(0o444)
        proxy = json.loads((private / "config.json").read_text())
        proxy["fixture_upstream_ca"] = "/proxy/fixture-ca.pem"
        (private / "config.json").chmod(0o600)
        (private / "config.json").write_text(json.dumps(proxy))
        (private / "config.json").chmod(0o444)
        factory = docker_pool.docker_source_config

        def fixture_config(*args, **kwargs):
            prepared = factory(*args, **kwargs)
            if kwargs["role"] == "proxy":
                prepared["HostConfig"]["ExtraHosts"] = ["allowed.test:" + address, "blocked.test:" + address]
            return prepared

        monkeypatch.setattr(docker_pool, "docker_source_config", fixture_config)
        admission = p._admission(f)
        task_id = __import__("spl.personal.validation", fromlist=["new_id"]).new_id()
        p._put(
            "tasks",
            {
                "id": task_id,
                "state": "running",
                "admission": admission,
                "engine": "docker_sandbox",
                "exit_confirmed": False,
            },
        )
        state = DockerNodeRuntime().execute_source(
            job, jobdir, lambda: None, lambda s: write_json(jobdir / "status.json", s)
        )
        p._put("tasks", {"id": task_id, **state, "admission": admission, "engine": "docker_sandbox"})
        assert state["state"] == "succeeded" and state["exit_confirmed"], state
        assert state["result"] == {
            "value": "docker-exact-host-nonce",
            "forbidden": True,
            "redirected": True,
            "mismatched_host": True,
            "direct": False,
            "wrong_sni": True,
        }, state
        proof = json.loads((jobdir / "docker-ownership.json").read_text())
        assert proof["end_confirmed"] and len(proof["end_facts"]) == 2
        logs = streams(engine.call("GET", "/containers/" + cid + "/logs?stdout=1&stderr=1&tail=20", raw=True))
        assert (
            b"/forbidden" not in logs["stdout"] and b"/forged" not in logs["stdout"] and b"/sni" not in logs["stdout"]
        )
        assert not list((jobdir / "proxy-private").glob("*.key"))
    finally:
        if cid:
            current = engine.inspect(cid)
            if current:
                assert current["Name"] == "/" + name and current["Config"]["Labels"] == config["Labels"]
                if current["State"]["Running"]:
                    engine.call("POST", "/containers/" + cid + "/kill")
                deadline = time.monotonic() + 2
                current = engine.inspect(cid)
                while current and current["State"]["Running"] and time.monotonic() < deadline:
                    time.sleep(0.05)
                    current = engine.inspect(cid)
                assert current and current["State"]["Running"] is False
                engine.call("DELETE", "/containers/" + cid + "?v=true")
