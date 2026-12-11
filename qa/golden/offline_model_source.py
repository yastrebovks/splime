"""Explicit local HTTP source for verified pinned bytes; never a CDN proxy."""

from contextlib import AbstractContextManager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
import re
import time


class CachedSource(AbstractContextManager):
    def __init__(self, files):
        self.files = files
        self.requests = []

    def __enter__(self):
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                name = self.path.removeprefix("/")
                if name not in owner.files:
                    self.send_error(404)
                    return
                path = owner.files[name]
                size = path.stat().st_size
                etag = '"' + name + '"'
                requested = self.headers.get("Range")
                range_match = re.fullmatch(r"bytes=(\d+)-", requested or "")
                offset = int(range_match[1]) if range_match and self.headers.get("If-Range") == etag else 0
                if offset >= size:
                    self.send_error(416)
                    return
                status = 206 if offset else 200
                owner.requests.append({"artifact": name, "range": requested, "offset": offset, "status": status})
                self.send_response(status)
                self.send_header("Content-Length", str(size - offset))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("ETag", etag)
                if offset:
                    self.send_header("Content-Range", f"bytes {offset}-{size - 1}/{size}")
                self.end_headers()
                try:
                    with path.open("rb") as stream:
                        stream.seek(offset)
                        while data := stream.read(65536):
                            self.wfile.write(data)
                            time.sleep(0.001)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # Expected pause closes its owned transport.

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.origin = "http://127.0.0.1:" + str(self.server.server_port)
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)
        assert not self.thread.is_alive()
