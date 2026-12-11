"""Resident llama.cpp relay: private attach JSON-lines, no published port."""

import base64
import http.client
import json
import os
import re
import signal
import subprocess
import sys
import threading

MAX_BODY = 32 << 20
_lock = threading.Lock()
_jobs = {}
_pending = {}
_server = None


def send(value):
    with _lock:
        sys.stdout.write(json.dumps(value, separators=(",", ":"), allow_nan=False) + "\n")
        sys.stdout.flush()


def http_request(entity, value, job):
    connection = job["connection"]
    try:
        if job["cancel"].is_set():
            raise OSError("request cancelled")
        connection.request(value["verb"], value["path"], bytes(value["body"]), value["headers"])
        response = connection.getresponse()
        headers = {
            k: v
            for k, v in response.getheaders()
            if k.lower() not in {"transfer-encoding", "connection", "content-length"}
        }
        send({"id": entity, "type": "headers", "status": response.status, "headers": headers})
        total = 0
        while data := response.read1(32768):
            total += len(data)
            if total > 8 << 20:
                raise ValueError("response bound")
            send({"id": entity, "type": "data", "data": base64.b64encode(data).decode()})
        send({"id": entity, "type": "http_end"})
    except (OSError, ValueError, http.client.HTTPException):
        send({"id": entity, "type": "error", "code": "runtime_unavailable"})
    finally:
        connection.close()
        _jobs.pop(entity, None)


def diagnostics(stream, entity):
    tail = b""
    previous = None
    count = 0
    while raw := stream.read1(4096):
        tail = (tail + raw)[-8192:]
        gpu_match = re.search(rb"\boffloaded ([0-9]{1,6})/([0-9]{1,6}) layers to GPU\b", tail)
        if gpu_match and count < 16:
            current, total = map(int, gpu_match.groups())
            fact = {"offloaded_layers": current, "total_layers": total}
            if 0 <= current <= total <= 65536 and fact != previous:
                send({"id": entity, "type": "gpu", "fact": fact})
                previous = fact
                count += 1
    stream.close()


def runtime_end(process, entity):
    code = process.wait()
    try:
        send({"id": entity, "type": "runtime_end", "returncode": code})
    except BrokenPipeError:
        pass  # Owner closed attach during normal cleanup.


def main():
    global _server
    for _ in range(1_000_000):
        line = sys.stdin.buffer.readline(65537)
        if not line or len(line) > 65536:
            break
        value = None
        try:
            value = json.loads(line)
            method = value["method"]
            entity = value["id"]
            if not isinstance(entity, str) or not re.fullmatch("[a-f0-9-]{36}", entity):
                raise ValueError
            if method == "start" and _server is None:
                command = value["command"]
                if (
                    not isinstance(command, list)
                    or not command
                    or not command[0].startswith("/opt/splime/engine/")
                    or any(not isinstance(a, str) or len(a) > 65536 for a in command)
                ):
                    raise ValueError
                os.makedirs("/outputs/slot-cache", exist_ok=True)
                _server = subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    close_fds=True,
                    start_new_session=True,
                )
                threading.Thread(target=diagnostics, args=(_server.stderr, entity), daemon=True).start()
                send({"id": entity, "type": "started"})
                threading.Thread(target=runtime_end, args=(_server, entity), daemon=True).start()
            elif method == "http_start":
                path = value["path"]
                verb = value["verb"]
                headers = value["headers"]
                seconds = value.get("seconds", 180)
                if type(seconds) is not int or not 1 <= seconds <= 600:
                    raise ValueError
                if (
                    len(_pending) + len(_jobs) >= 16
                    or entity in _pending
                    or entity in _jobs
                    or verb not in {"GET", "POST"}
                    or not isinstance(path, str)
                    or len(path) > 2048
                    or not re.fullmatch(
                        r"/(?:health|props|slots(?:/[0-9]+\?action=erase)?|apply-template|tokenize|v1/chat/completions/input_tokens|v1/chat/completions|v1/embeddings|v1/rerank|embedding)",
                        path,
                    )
                ):
                    raise ValueError
                if (
                    not isinstance(headers, dict)
                    or set(headers) - {"Authorization", "Content-Type", "Accept", "Connection"}
                    or any(not isinstance(v, str) or len(v) > 4096 or "\n" in v or "\r" in v for v in headers.values())
                ):
                    raise ValueError
                _pending[entity] = {
                    "verb": verb,
                    "path": path,
                    "headers": headers,
                    "seconds": seconds,
                    "body": bytearray(),
                }
            elif method == "http_chunk":
                data = base64.b64decode(value["data"], validate=True)
                pending = _pending[entity]
                if len(data) > 32768 or len(pending["body"]) + len(data) > MAX_BODY:
                    raise ValueError
                pending["body"].extend(data)
            elif method == "http_run":
                pending = _pending.pop(entity)
                job = {
                    "connection": http.client.HTTPConnection("127.0.0.1", 8080, timeout=pending["seconds"]),
                    "cancel": threading.Event(),
                }
                _jobs[entity] = job
                threading.Thread(target=http_request, args=(entity, pending, job), daemon=True).start()
            elif method == "http_cancel":
                _pending.pop(entity, None)
                job = _jobs.get(entity)
                connection = job["connection"] if job else None
                if job:
                    job["cancel"].set()
                if connection and connection.sock:
                    try:
                        connection.sock.shutdown(2)
                    except OSError:
                        pass
                if connection:
                    connection.close()
            else:
                raise ValueError
        except (ValueError, TypeError, KeyError, OSError):
            send(
                {
                    "id": value.get("id") if isinstance(value, dict) else None,
                    "type": "error",
                    "code": "runtime_unavailable",
                }
            )
    for job in tuple(_jobs.values()):
        job["cancel"].set()
        job["connection"].close()
    if _server and _server.poll() is None:
        os.killpg(_server.pid, signal.SIGKILL)
        _server.wait()


if __name__ == "__main__":
    main()
