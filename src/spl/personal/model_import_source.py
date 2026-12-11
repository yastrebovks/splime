"""Data-only local GGUF previews and pinned public HF metadata."""

from contextlib import contextmanager
import hashlib
import json
import os
import re
import stat
import time
from pathlib import Path, PurePosixPath
from urllib.parse import quote
from .local_python.service import PythonFailure
from .model_facts import gguf
from .task_import_facts import SUFFIXES
from .model_catalog import ModelError
from .model_transport import HTTPTransport, CHUNK
from .validation import loads
from .errors import PersonalError


def error(code, message, status=422):
    raise PythonFailure(code, status, message)


def identity(info):
    # Nanosecond timestamps/inodes need exact strings, not unsafe JCS integers.
    return {
        key: str(getattr(info, attribute))
        for key, attribute in [
            ("device", "st_dev"),
            ("inode", "st_ino"),
            ("bytes", "st_size"),
            ("mtime_ns", "st_mtime_ns"),
            ("ctime_ns", "st_ctime_ns"),
        ]
    }


@contextmanager
def local_file(path, expected=None, *, allowed_suffixes=None):
    if not isinstance(path, str) or len(path) > 4096 or not Path(path).is_absolute():
        error("invalid_import_path", "Choose an absolute path to a regular GGUF file.")
    raw = Path(path)
    if raw.suffix.lower() not in (allowed_suffixes or SUFFIXES) or ".." in raw.parts:
        error("invalid_import_path", "Choose a .gguf file without parent path segments.")
    # Metadata only: reject links in every component before opening any content.
    # Resolve the OS /var→/private/var alias once; user-selected symlinks stay denied.
    parts = raw.parts
    current = Path(raw.anchor)
    for part in parts[1:]:
        current = current / part
        if str(current) == "/var" and current.is_symlink():
            continue
        if current.is_symlink():
            error(
                "invalid_import_path",
                "Symbolic links to files or folders cannot be imported. Choose the original GGUF file.",
            )
        if part.startswith(".") and part not in {".cache"}:
            error("invalid_import_path", "Choose a GGUF file outside hidden private folders.")
    fd = None
    try:
        # Walk anchored directory descriptors, so a concurrent parent replacement
        # cannot turn the metadata precheck into a content read through a link.
        directory = os.open(
            "/private/var" if path.startswith("/var/") else raw.anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        )
        walk = parts[2:] if path.startswith("/var/") else parts[1:]
        try:
            for part in walk[:-1]:
                next_directory = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                os.close(directory)
                directory = next_directory
            fd = os.open(walk[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        finally:
            os.close(directory)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not 24 <= info.st_size:
            error("invalid_import_file", "Choose a regular GGUF file, not a directory, link or device.")
        stamp = identity(info)
        if expected is not None and stamp != expected:
            error("import_source_changed", "The source changed after preview. Preview it again before importing.", 409)
        with os.fdopen(fd, "rb") as stream:
            fd = None
            yield stream, stamp
    except OSError:
        error(
            "import_source_unavailable",
            "The source cannot be opened as a regular file without following a symbolic link.",
        )
    finally:
        if fd is not None:
            os.close(fd)


def inspect_local(path, *, projector=False, limits=None):
    with local_file(path) as (stream, stamp):
        try:
            if Path(path).suffix.lower() == ".gguf":
                metadata = gguf(stream, imported=True, projector=projector, limits=limits)
            elif projector:
                error("invalid_import_file", "A projector must be GGUF data.")
            else:
                from .task_import_facts import inspect

                metadata = inspect(stream, Path(path).suffix.lower(), int(stamp["bytes"]))
        except (ModelError, PersonalError, ValueError, RecursionError) as exc:
            reason = getattr(exc, "public_message", None) or (
                "Split GGUF shards are not supported; import one complete GGUF file."
                if getattr(exc, "code", None) == "gguf_split_unsupported"
                else "This file does not contain supported, bounded GGUF metadata: "
                + str(getattr(exc, "code", "invalid metadata"))
                + "."
            )
            error(getattr(exc, "code", "gguf_metadata_invalid"), reason)
        if identity(os.fstat(stream.fileno())) != stamp:
            error("import_source_changed", "The source changed during preview. Preview it again.", 409)
    return {
        "kind": "local_file",
        "path": path,
        "filename": Path(path).name,
        "revision": None,
        "stat_identity": stamp,
        "bytes": int(stamp["bytes"]),
        "metadata": metadata,
    }


def pinned_hf(value):
    if (
        type(value) is not dict
        or set(value) - {"repo", "revision", "filename", "projector_filename", "template", "task"}
        or not {"repo", "revision", "filename"} <= set(value)
    ):
        error(
            "invalid_import_source", "Provide a public Hugging Face repo, exact40-character commit and GGUF filename."
        )
    repo, revision = value["repo"], value["revision"]
    if (
        not isinstance(repo, str)
        or re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,95}/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,95}", repo) is None
        or not isinstance(revision, str)
        or re.fullmatch("[a-f0-9]{40}", revision) is None
    ):
        error("invalid_import_source", "Use owner/repo and an exact lowercase40-character commit, not a branch or tag.")
    for name in ("filename", "projector_filename"):
        if value.get(name) is None and name == "projector_filename":
            continue
        filename = value.get(name)
        if (
            not isinstance(filename, str)
            or not 1 <= len(filename) <= 512
            or Path(filename).suffix.lower() not in SUFFIXES
            or filename.startswith("/")
            or "\\" in filename
            or any(p in {"", ".", ".."} for p in filename.split("/"))
            or any(ord(c) < 32 or ord(c) == 127 for c in filename)
        ):
            error("invalid_import_source", "Choose a relative GGUF filename without empty or parent path segments.")
    return repo, revision


def hf_metadata(value, *, transport_factory=HTTPTransport):
    repo, revision = pinned_hf(value)
    response = None
    deadline = time.monotonic() + 15
    try:
        try:
            response = transport_factory().open(
                "https://huggingface.co/api/models/" + repo + "/revision/" + revision + "?blobs=true",
                0,
                None,
                lambda count: None,
                deadline=deadline,
            )
            if response.status != 200:
                error("import_metadata_unavailable", "The pinned public repository metadata could not be read.")
            if not response.headers.get("content-type", "").startswith("application/json"):
                error("import_metadata_invalid", "The pinned repository did not return JSON metadata.")
            raw = metadata_body(response, deadline=deadline)
            data = loads(raw, max_bytes=1 << 20)
        finally:
            if response is not None:
                response.close()
    except (OSError, ModelError):
        error(
            "import_metadata_unavailable",
            "The pinned public repository metadata could not be read. Check the network and source, then preview again.",
        )
    except PersonalError:
        error("import_metadata_invalid", "The pinned repository returned invalid or unbounded JSON metadata.")
    if not isinstance(data, dict) or data.get("sha") != revision or not isinstance(data.get("siblings"), list):
        error("import_revision_unproven", "The server did not confirm the exact requested commit.")
    result = []
    for key in ("filename", "projector_filename"):
        name = value.get(key)
        if name is None:
            continue
        row = next((r for r in data["siblings"] if isinstance(r, dict) and r.get("rfilename") == name), None)
        lfs = row.get("lfs") if row else None
        if (
            not isinstance(lfs, dict)
            or not isinstance(lfs.get("sha256"), str)
            or re.fullmatch("[a-f0-9]{64}", lfs["sha256"]) is None
            or type(lfs.get("size")) is not int
            or not 24 <= lfs["size"]
        ):
            error(
                "import_digest_unavailable",
                "The pinned GGUF needs an advertised SHA256 and byte size. Import a verified local file instead.",
            )
        result.append(
            {
                "kind": "huggingface",
                "repo": repo,
                "revision": revision,
                "filename": name,
                "bytes": lfs["size"],
                "sha256": lfs["sha256"],
                "source": "https://huggingface.co/" + repo + "/resolve/" + revision + "/" + quote(name, safe="/"),
                "metadata": None,
                "role": "projector" if key == "projector_filename" else "weights",
            }
        )
    card = data.get("cardData", {})
    license = card.get("license") if isinstance(card, dict) else None
    if isinstance(license, list) and len(license) <= 16 and all(isinstance(x, str) for x in license):
        license = " / ".join(license)
    if not isinstance(license, str) or len(license) > 256:
        license = None
    return {
        "files": result,
        "license": license,
        "license_status": "Declared by repository; not verified by the catalog",
    }


def metadata_body(response, deadline, limit=1 << 20):
    encoding = response.headers.get("content-encoding", "identity")
    transfer = response.headers.get("transfer-encoding")
    if encoding != "identity" or transfer not in (None, "chunked") or transfer and "content-length" in response.headers:
        error("import_metadata_encoding", "Repository metadata uses unsupported or ambiguous HTTP framing.")

    def read_some(count):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            error("import_metadata_timeout", "Repository metadata lookup timed out.")
        response.socket.settimeout(min(1, remaining))
        return response.stream.read(min(count, CHUNK))

    def exact(count):
        data = bytearray()
        while len(data) < count:
            part = read_some(count - len(data))
            if not part:
                error("import_metadata_truncated", "Repository metadata was incomplete.")
            data.extend(part)
        return bytes(data)

    def line():
        data = bytearray()
        while not data.endswith(b"\r\n"):
            if len(data) >= 4096:
                error("import_metadata_headers", "Repository metadata chunk framing exceeds its limit.")
            data.extend(exact(1))
        return bytes(data[:-2])

    data = bytearray()
    if transfer == "chunked":
        while True:
            size = line()
            if re.fullmatch(rb"[0-9A-Fa-f]{1,8}", size) is None:
                error("import_metadata_headers", "Repository metadata has unsupported chunk framing.")
            count = int(size, 16)
            if count == 0:
                # Trailer fields are not authority; reject rather than interpreting them.
                if line() != b"":
                    error("import_metadata_headers", "Repository metadata trailers are unsupported.")
                break
            if count > limit - len(data):
                error("import_metadata_limit", "Repository metadata exceeds1MiB.")
            data.extend(exact(count))
            if exact(2) != b"\r\n":
                error("import_metadata_headers", "Repository metadata chunk framing is invalid.")
    elif "content-length" in response.headers:
        size = response.headers["content-length"]
        if re.fullmatch("[0-9]{1,7}", size) is None or int(size) > limit:
            error("import_metadata_limit", "Repository metadata exceeds1MiB.")
        data.extend(exact(int(size)))
    else:
        while True:
            part = read_some(min(CHUNK, limit - len(data) + 1))
            if not part:
                break
            data.extend(part)
            if len(data) > limit:
                error("import_metadata_limit", "Repository metadata exceeds1MiB.")
    return bytes(data)
