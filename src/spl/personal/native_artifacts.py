"""Shared pinned native artifact transfer; caller owns consent and state."""

import hashlib
import json
import os
import time
from pathlib import Path
from .local_python.environment import write_json
from .model_transport import HTTPTransport, CHUNK
from .model_catalog import ModelError


def sha256(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class NativeArtifacts:
    # Explicit trusted test dependency; no environment or HTTP request can alter it.
    artifact_transport_factory = HTTPTransport

    def _lease_path(self, file):
        return self.cache / ((("import-" + file["import_id"]) if file.get("import_id") else file["sha256"]) + ".lease")

    def _artifact(self, file):
        if file.get("import_id"):
            from .validation import validate

            validate("personal_id", file["import_id"])
            from .task_import_facts import SUFFIXES
            import re

            name = file.get("name", "")
            if not isinstance(name, str) or not re.fullmatch(
                r"[a-z][a-z0-9_]{0,40}\.(?:gguf|onnx|safetensors|pt|pth|bin|ckpt|txt|json|data|dict|vocab)", name
            ):
                raise ModelError("import_artifact_invalid")
            return self.owner.imports.managed(file["import_id"]) / file["name"]
        blob = self.cache / "models" / "blobs" / file["sha256"]
        if file.get("format") in {"gguf", "ggml", "onnx", "safetensors", "pth", "txt", "data"} and blob.is_file():
            return blob
        return self._artifact_alias(file)

    def _artifact_alias(self, file):
        extension = {
            "gguf": ".gguf",
            "ggml": ".bin",
            "onnx": ".onnx",
            "safetensors": ".safetensors",
            "pth": ".pth",
            "txt": ".txt",
            "data": ".data",
            "zip": ".zip",
            "tar.bz2": ".tar.bz2",
            "whl": ".whl",
            "deb": ".deb",
        }.get(file.get("format"), ".tar.gz")
        return self.cache / (file["sha256"] + extension)

    def _verify(self, file, path):
        # One digest per unchanged file in this setup operation, with bounded
        # cancellation latency. Never infer verification from file size alone.
        stamp = path.stat()
        signature = (stamp.st_dev, stamp.st_ino, stamp.st_size, stamp.st_mtime_ns)
        verified = getattr(self, "_verified_artifacts", {})
        if verified.get(str(path)) == signature:
            return file["sha256"]
        digest = hashlib.sha256()
        count = 0
        last_reported = 0
        self._state(
            state="verifying",
            verified_bytes=0,
            verification_total_bytes=file["bytes"],
            verification_file=file.get("name", path.name),
        )
        with path.open("rb") as stream:
            while chunk := stream.read(1 << 20):
                if self.cancel_download.is_set():
                    return None
                digest.update(chunk)
                count += len(chunk)
                if count == file["bytes"] or time.monotonic() - last_reported >= 0.1:
                    self._state(verified_bytes=count)
                    last_reported = time.monotonic()
            if self.cancel_download.is_set():
                return None
        value = digest.hexdigest()
        if value == file["sha256"]:
            self._verified_artifacts = {**verified, str(path): signature}
        return value

    def _fetch(self, file, *, weights=False):
        self.last_fetch_cache_hit = False
        final = self._artifact(file)
        if final.is_file() and final.stat().st_size == file["bytes"] and self._verify(file, final) == file["sha256"]:
            self.last_fetch_cache_hit = True
            if weights:
                self._state(downloaded_bytes=file["bytes"])
            return final
        if file.get("import_id") and not file.get("sources"):
            raise ModelError("import_managed_file_missing")
        partial = final.with_suffix(final.suffix + ".part")
        metadata = partial.with_suffix(partial.suffix + ".json")
        offset = partial.stat().st_size if partial.is_file() else 0
        validator = json.loads(metadata.read_text()).get("etag") if metadata.is_file() else None
        if offset > file["bytes"] or offset and not validator:
            offset = 0
        if self.cancel_download.is_set():
            return None
        self._state(state="downloading")
        transport = self.artifact_transport_factory()
        response = transport.open(
            file["sources"][0], offset, validator, lambda count: None, deadline=time.monotonic() + 60
        )
        self.response = response
        try:
            if response.status == 200:
                offset = 0
            elif response.status == 206:
                expected = f"bytes {offset}-"
                if not response.headers.get("content-range", "").startswith(expected) or not response.headers[
                    "content-range"
                ].endswith("/" + str(file["bytes"])):
                    raise ModelError("download_range_invalid")
                if weights:
                    self._state(resumed_from_bytes=offset)
            else:
                raise ModelError("download_http_refused")
            write_json(metadata, {"etag": response.headers.get("etag")})
            last_reported = time.monotonic()
            with partial.open("ab" if offset else "wb") as output:
                while offset < file["bytes"]:
                    if self.cancel_download.is_set():
                        output.flush()
                        os.fsync(output.fileno())
                        return None
                    chunk = response.read(min(CHUNK, file["bytes"] - offset))
                    if not chunk:
                        raise ModelError("download_interrupted")
                    output.write(chunk)
                    offset += len(chunk)
                    if offset == file["bytes"] or time.monotonic() - last_reported >= 0.3:
                        if weights:
                            self._state(downloaded_bytes=offset)
                        elif getattr(self, "transfer_progress", None):
                            self.transfer_progress(offset, file["bytes"])
                        last_reported = time.monotonic()
                output.flush()
                os.fsync(output.fileno())
            verified = self._verify(file, partial)
            if verified is None:
                return None
            if verified != file["sha256"]:
                raise ModelError("download_hash_mismatch")
            partial.replace(final)
            return final
        finally:
            response.close()
            self.response = None
