"""Owned host bridge: private Unix HTTP to the offline resident attach relay."""

import base64
import http.server
import json
import os
import queue
import select
import signal
import socketserver
import sys
import threading
import time
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from spl.daemon.docker_source import Engine, DockerSourceError
from spl.personal.task_docker import Attach, cleanup
from spl.personal.local_python.environment import write_json


class Bridge:
    def __init__(self, attach, proof_path, runtime_id):
        self.attach = attach
        self.proof_path = proof_path
        self.runtime_id = runtime_id
        self.lock = threading.Lock()
        self.pending = {}
        self.stop = threading.Event()
        self.capacity = threading.BoundedSemaphore(16)

    def send(self, value):
        with self.lock:
            self.attach.send(value)

    def receive(self):
        try:
            while not self.stop.is_set():
                for value in self.attach.receive():
                    if value.get("type") == "runtime_end":
                        code = value.get("returncode")
                        if value.get("id") != self.runtime_id or type(code) is not int or not -255 <= code <= 255:
                            raise ValueError("Runtime END identity changed.")
                        write_json(self.proof_path.parent / "runtime-end.json", {"returncode": code})
                        self.stop.set()
                        return  # Main closes the exact container before END.
                    if value.get("type") == "gpu":
                        fact = value.get("fact", {})
                        n = fact.get("offloaded_layers")
                        total = fact.get("total_layers")
                        if (
                            set(fact) == {"offloaded_layers", "total_layers"}
                            and type(n) is int
                            and type(total) is int
                            and 0 <= n <= total <= 65536
                        ):
                            write_json(self.proof_path, fact)
                        continue
                    waiting = self.pending.get(value.get("id"))
                    if waiting:
                        waiting.put(value, timeout=1)
        except (OSError, ValueError, DockerSourceError, queue.Full):
            self.stop.set()

    def request(self, handler):
        entity = str(uuid4())
        waiting = queue.Queue(64)
        if not self.capacity.acquire(blocking=False):
            handler.send_error(503)
            return
        self.pending[entity] = waiting
        try:
            seconds = int(handler.headers.get("X-Splime-Timeout", "180"))
            if not 1 <= seconds <= 600:
                raise ValueError("timeout bound")
            length = int(handler.headers.get("Content-Length", "0"))
            if not 0 <= length <= 32 << 20:
                raise ValueError("body bound")
            headers = {
                k: handler.headers[k]
                for k in ("Authorization", "Content-Type", "Accept", "Connection")
                if k in handler.headers
            }
            self.send(
                {
                    "id": entity,
                    "method": "http_start",
                    "verb": handler.command,
                    "path": handler.path,
                    "headers": headers,
                    "seconds": seconds,
                }
            )
            remaining = length
            while remaining:
                raw = handler.rfile.read(min(32768, remaining))
                if not raw:
                    raise OSError("incomplete owner request")
                remaining -= len(raw)
                self.send({"id": entity, "method": "http_chunk", "data": base64.b64encode(raw).decode()})
            self.send({"id": entity, "method": "http_run"})
            deadline = time.monotonic() + seconds
            started = False
            while not self.stop.is_set() and time.monotonic() < deadline:
                try:
                    value = waiting.get(timeout=0.2)
                except queue.Empty:
                    if select.select([handler.connection], [], [], 0)[0] and not handler.connection.recv(1, 2):
                        break
                    continue
                if value["type"] == "headers":
                    handler.send_response_only(value["status"])
                    for key, text in value["headers"].items():
                        handler.send_header(key, text)
                    handler.send_header("Connection", "close")
                    handler.end_headers()
                    started = True
                elif value["type"] == "data":
                    handler.wfile.write(base64.b64decode(value["data"], validate=True))
                    handler.wfile.flush()
                elif value["type"] == "http_end":
                    return
                else:
                    raise OSError("runtime reply unavailable")
            if not started:
                handler.send_error(502, "Runtime unavailable")
        except (OSError, ValueError, DockerSourceError):
            if not handler.wfile.closed:
                try:
                    handler.send_error(502, "Runtime unavailable")
                except OSError:
                    pass
        finally:
            self.pending.pop(entity, None)
            self.capacity.release()
            handler.close_connection = True
            try:
                self.send({"id": entity, "method": "http_cancel"})
            except OSError:
                self.stop.set()


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.bridge.request(self)

    def do_POST(self):
        self.server.bridge.request(self)


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    block_on_close = False


def main():
    spec = json.loads(Path(sys.argv[1]).read_text())
    engine = Engine(spec["endpoint"], spec["engine_id"])
    engine.verify()
    journal = Path(spec["journal"])
    record = {
        "endpoint": engine.endpoint,
        "engine_id": engine.identity,
        "cid": None,
        "name": spec["name"],
        "labels": spec["labels"],
        "create_attempted": False,
        "end_confirmed": False,
    }
    write_json(journal, record)
    attach = None
    bridge = None
    listener = None
    stopping = threading.Event()

    def stop(signum, frame):
        stopping.set()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        record["create_attempted"] = True
        write_json(journal, record)
        record["cid"] = engine.call(
            "POST", "/containers/create?name=" + record["name"], {**spec["config"], "Labels": record["labels"]}
        )["Id"]
        write_json(journal, record)
        attach = Attach(engine.endpoint, record["cid"])
        engine.call("POST", "/containers/" + record["cid"] + "/start")
        runtime_id = str(uuid4())
        bridge = Bridge(attach, journal.parent / "runtime-gpu.json", runtime_id)
        receiver = threading.Thread(target=bridge.receive, daemon=True)
        receiver.start()
        bridge.send({"id": runtime_id, "method": "start", "command": spec["command"]})
        socket_path = spec["socket"]
        listener = Server(socket_path, Handler)
        listener.bridge = bridge
        listener.timeout = 0.2
        os.chmod(socket_path, 0o600)
        while not stopping.is_set() and not bridge.stop.is_set():
            listener.handle_request()
    finally:
        if listener:
            listener.server_close()
        if bridge:
            bridge.stop.set()
        if attach:
            attach.close()
        if not cleanup(journal):
            raise RuntimeError("Resident Docker END remains unproven")
        socket_path = Path(spec["socket"])
        directory = Path(spec["socket_directory"])
        if socket_path.parent == directory and socket_path.name == "native.sock":
            socket_path.unlink(missing_ok=True)
            try:
                directory.rmdir()
            except OSError:
                pass


if __name__ == "__main__":
    main()
