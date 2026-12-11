"""Controlled process, NO model/inference. Only tests invoke this file."""

import json
import sys
import time
from pathlib import Path
from http.server import BaseHTTPRequestHandler, HTTPServer

port, nonce, mode_file = int(sys.argv[1]), sys.argv[2], Path(sys.argv[3])


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if mode_file.read_text() == "load_slow":
            time.sleep(1)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"status":"ok"}' if self.path != "/slots" else b'[{"id":0,"is_processing":false}]')

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/apply-template":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"prompt": "\n".join(m["content"] for m in data["messages"])}).encode())
            return
        if self.path == "/slots/0?action=erase":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"id_slot":0,"n_erased":0}')
            return
        if self.path == "/tokenize":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"tokens": list(range(len(data["content"].split())))}).encode())
            return
        mode = mode_file.read_text()
        if "nonce" in data["json_schema"]["properties"]:
            value = {"nonce": data["json_schema"]["properties"]["nonce"]["enum"][0]}
            assert value["nonce"] not in data["prompt"]
            mode = "slow" if mode == "selftest_slow" else "protocol" if mode == "selftest_error" else "normal"
        else:
            schema = data["json_schema"]["properties"]
            value = (
                {k: v["enum"][0] for k, v in schema.items()}
                if "tool" in schema
                else {"answer": "SYNTHETIC controlled process answer 4"}
            )
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        if mode == "slow":
            time.sleep(2)
        if mode == "disconnect":
            return
        if mode == "protocol":
            self.wfile.write(b"data: {bad}\n\n")
            return
        if mode == "schema":
            value = {"answer": "wrong", "extra": True}
        content = json.dumps(value)
        parts = [
            {"content": content, "stop": False},
            {"content": "", "stop": True, "stopped_eos": True, "stopped_limit": mode == "truncated"},
        ]
        try:
            for part in parts:
                self.wfile.write(b"data: " + json.dumps(part).encode() + b"\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass


HTTPServer(("127.0.0.1", port), Handler).serve_forever()
