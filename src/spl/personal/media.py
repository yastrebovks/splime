"""Scoped, content-addressed media. Header inspection never loads a decoder."""

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import time
from threading import RLock, Timer

from .database import encode, decode, safe_directory
from .local_python.service import PythonFailure, operation_id
from .validation import new_id, validate, digest

MAX_FILE_BYTES = 2 << 30
CHUNK_BYTES = 8 << 20
REF = re.compile(r"^media:([a-f0-9]{64})\.([a-f0-9-]{36})$")


def fail(code, message, status=422):
    raise PythonFailure(code, status, message)


def inspect_header(raw, size):
    """Best-effort bounded headers. Unknown metadata stays None."""
    result = {"duration_s": None, "pages": None, "width": None, "height": None}
    if raw.startswith(b"\x89PNG\r\n\x1a\n") and len(raw) >= 24:
        kind = "image/png"
        result["width"], result["height"] = struct.unpack(">II", raw[16:24])
    elif raw.startswith(b"\xff\xd8\xff"):
        kind = "image/jpeg"
        pos = 2
        while pos + 4 < len(raw):
            if raw[pos] != 255:
                break
            marker = raw[pos + 1]
            pos += 2
            if marker in (0xD8, 0xD9):
                continue
            length = int.from_bytes(raw[pos : pos + 2], "big")
            if length < 2:
                break
            if marker in (
                0xC0,
                0xC1,
                0xC2,
                0xC3,
                0xC5,
                0xC6,
                0xC7,
                0xC9,
                0xCA,
                0xCB,
                0xCD,
                0xCE,
                0xCF,
            ) and pos + 7 < len(raw):
                result["height"], result["width"] = struct.unpack(">HH", raw[pos + 3 : pos + 7])
                break
            pos += length
    elif raw.startswith((b"GIF87a", b"GIF89a")) and len(raw) >= 10:
        kind = "image/gif"
        result["width"], result["height"] = struct.unpack("<HH", raw[6:10])
    elif raw.startswith((b"II*\0", b"MM\0*")):
        kind = "image/tiff"
    elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        kind = "image/webp"
        if raw[12:16] == b"VP8X" and len(raw) >= 30:
            result["width"] = 1 + int.from_bytes(raw[24:27], "little")
            result["height"] = 1 + int.from_bytes(raw[27:30], "little")
    elif raw[:4] == b"RIFF" and raw[8:12] == b"WAVE":
        kind = "audio/wav"
        pos = 12
        rate = None
        while pos + 8 <= len(raw):
            name = raw[pos : pos + 4]
            length = int.from_bytes(raw[pos + 4 : pos + 8], "little")
            if name == b"fmt " and length >= 16 and pos + 24 <= len(raw):
                rate = int.from_bytes(raw[pos + 16 : pos + 20], "little")
            if name == b"data" and rate:
                result["duration_s"] = length / rate
                break
            pos += 8 + length + (length % 2)
    elif raw.startswith(b"fLaC"):
        kind = "audio/flac"
        if len(raw) >= 26 and raw[4] & 127 == 0:
            packed = int.from_bytes(raw[18:26], "big")
            rate = packed >> 44
            count = packed & ((1 << 36) - 1)
            if rate:
                result["duration_s"] = count / rate
    elif raw.startswith(b"OggS"):
        kind = "audio/ogg"
    elif raw.startswith(b"ID3") or len(raw) > 1 and raw[0] == 255 and raw[1] & 0xE0 == 0xE0:
        kind = "audio/mpeg"
    elif len(raw) >= 12 and raw[4:8] == b"ftyp":
        kind = "video/mp4"
    elif raw.startswith(b"\x1aE\xdf\xa3"):
        kind = "video/webm" if b"webm" in raw[:128] else "video/x-matroska"
    elif raw.startswith(b"%PDF-"):
        kind = "application/pdf"
        counts = [int(n) for n in re.findall(rb"/Count\s+([0-9]{1,6})\b", raw)]
        if counts:
            result["pages"] = max(counts)
    else:
        fail(
            "task_unsupported_input",
            "Choose a supported audio, video, raster image or PDF. SVG, HTML and unknown files are unavailable.",
        )
    if any(v is not None and (v <= 0 or v > 100000) for v in (result["width"], result["height"])):
        fail("task_unsupported_input", "The image dimensions are invalid or exceed supported bounds.")
    return {"media_type": kind, **result}


class MediaStore:
    def __init__(self, store, *, reserve_bytes=None, max_bytes=MAX_FILE_BYTES):
        self.store = store
        self.lock = RLock()
        self.max_bytes = max_bytes
        self.reserve_bytes = store.reserve_bytes if reserve_bytes is None else reserve_bytes
        self.root = store.home / "media"
        self.fd = safe_directory(self.root)
        self.fds = {}
        self.retention_timer = None
        self.retention_service = None
        try:
            for name in ("objects", "uploads"):
                try:
                    os.mkdir(name, 0o700, dir_fd=self.fd)
                except FileExistsError:
                    pass
                self.fds[name] = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.fd)
        except BaseException:
            self.close()
            raise

    def start_retention(self, service):
        self.retention_service = service
        self._retain()

    def terminal_scopes(self):
        service = self.retention_service
        scopes = set()
        with self.store.transaction() as conn:
            for table, kind, field in (
                ("task_model_runs", "task", "end_confirmed"),
                ("python_tasks", "function", "exit_confirmed"),
                ("agent_runs", "agent", "end_confirmed"),
            ):
                scopes.update(
                    (kind, r[0])
                    for r in conn.execute("SELECT id FROM " + table + " WHERE json_extract(body,'$." + field + "')=1")
                )
            # A conversation remains active while a reply or attachment task is running.
            scopes.update(
                ("chat", r[0]) for r in conn.execute("SELECT id FROM chats WHERE json_extract(body,'$.active') IS NULL")
            )
            # Connections own uploaded refs, while accepted work owns separate
            # task/Function refs. Expiry cannot collect that work before END.
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for table, prefix in (("function_mcp_connections", ""), ("model_api_connections", "model-api:")):
                if table in tables:
                    scopes.update(
                        ("mcp", prefix + r[0])
                        for r in conn.execute(
                            "SELECT id FROM "
                            + table
                            + " WHERE json_extract(body,'$.revoked')=1 OR json_extract(body,'$.expires_at')<=?",
                            (time.time(),),
                        )
                    )
        native = getattr(service, "native_schedules", None)
        if native:
            for saved in native.list():
                if saved["status"] in {"revoked", "expired"} and all(
                    o.get("end_confirmed") for o in saved["occurrences"]
                ):
                    scopes.add(("schedule", saved["id"]))
        studio = getattr(service, "studio", None)
        if studio:
            with self.store.transaction() as conn:
                scopes.update(
                    ("preset", r[0])
                    for r in conn.execute(
                        "SELECT json_extract(body,'$.id') FROM experience WHERE id LIKE 'studio-run/%' AND json_extract(body,'$.end_confirmed')=1"
                    )
                )
        scopes.update(
            ("qualification", r["id"])
            for r in tuple(service.local_ai.qualifications.jobs.values())
            if r.get("end_confirmed")
        )
        return scopes

    def _retain(self):
        with self.lock:
            if self.fd is None or getattr(self.retention_service, "_closing", False):
                return
            self.cleanup(self.terminal_scopes(), execute=True)
            self.retention_timer = Timer(86400, self._retain)
            self.retention_timer.daemon = True
            self.retention_timer.name = "media-retention"
            self.retention_timer.start()

    def close(self):
        with self.lock:
            if self.retention_timer:
                self.retention_timer.cancel()
                self.retention_timer = None
            for fd in self.fds.values():
                os.close(fd)
            self.fds = {}
            if self.fd is not None:
                os.close(self.fd)
                self.fd = None

    def _checked(self):
        if self.fd is None:
            fail("media_missing", "Media storage is closed.", 409)
        st = os.stat(self.root, follow_symlinks=False)
        opened = os.fstat(self.fd)
        if (st.st_dev, st.st_ino) != (opened.st_dev, opened.st_ino):
            fail("media_missing", "Media storage changed. Restart Personal to check it.", 409)

    def _upload(self, conn, entity):
        validate("personal_id", entity)
        row = conn.execute("SELECT body FROM media_uploads WHERE id=?", (entity,)).fetchone()
        if not row:
            fail("media_missing", "The upload was not found.", 404)
        return decode(row[0])

    def start(self, value, scope):
        if (
            not isinstance(value, dict)
            or set(value) != {"operation_id", "filename", "bytes"}
            or not isinstance(value["filename"], str)
            or not 1 <= len(value["filename"]) <= 255
            or Path(value["filename"]).name != value["filename"]
            or any(ord(c) < 32 for c in value["filename"])
            or type(value["bytes"]) is not int
            or not 1 <= value["bytes"] <= self.max_bytes
        ):
            fail("task_input_too_large", "Choose one file up to the configured media file limit.")
        operation_id(value["operation_id"])
        scope = self._scope(scope)
        command = digest({"value": value, "scope": list(scope)})
        with self.lock, self.store.transaction() as conn:
            self._checked()
            prior = conn.execute(
                "SELECT body FROM media_uploads WHERE operation_id=?", (value["operation_id"],)
            ).fetchone()
            if prior:
                prior = decode(prior[0])
                if prior["command_digest"] != command:
                    fail("idempotency_conflict", "This upload operation has different file details.", 409)
                return prior
            pending = sum(
                max(0, u["bytes"] - u["offset"])
                for u in (decode(r[0]) for r in conn.execute("SELECT body FROM media_uploads"))
                if u["state"] == "uploading"
            )
            if shutil.disk_usage(self.root).free < self.reserve_bytes + pending + value["bytes"]:
                fail("media_storage_limit", "Free disk space above the storage reserve, then resume.", 409)
            entity = new_id()
            fd = os.open(
                entity, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self.fds["uploads"]
            )
            os.close(fd)
            job = {
                **value,
                "id": entity,
                "scope": list(scope),
                "command_digest": command,
                "offset": 0,
                "state": "uploading",
                "created_at": time.time(),
            }
            conn.execute("INSERT INTO media_uploads VALUES(?,?,?)", (entity, value["operation_id"], encode(job)))
            return job

    def status(self, entity, scope):
        with self.store.transaction() as conn:
            job = self._upload(conn, entity)
            if tuple(job["scope"]) != self._scope(scope):
                fail("media_scope_denied", "This upload belongs to another scope.", 403)
            return job

    def chunk(self, entity, raw, offset, sha256, scope):
        if (
            not isinstance(raw, bytes)
            or not 1 <= len(raw) <= CHUNK_BYTES
            or type(offset) is not int
            or offset < 0
            or hashlib.sha256(raw).hexdigest() != sha256
        ):
            fail("invalid_upload_chunk", "Provide a chunk up to 8 MiB with its exact offset and SHA-256.")
        with self.lock, self.store.transaction() as conn:
            self._checked()
            job = self._upload(conn, entity)
            if tuple(job["scope"]) != self._scope(scope):
                fail("media_scope_denied", "This upload belongs to another scope.", 403)
            end = offset + len(raw)
            if job["state"] != "uploading" or offset > job["offset"] or end > job["bytes"]:
                fail("upload_changed", "Resume from the recorded upload offset.", 409)
            fd = os.open(entity, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.fds["uploads"])
            with os.fdopen(fd, "r+b", buffering=0) as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    fail("media_missing", "The upload file changed.", 409)
                stream.seek(offset)
                if offset < job["offset"]:
                    if end > job["offset"] or stream.read(len(raw)) != raw:
                        fail("upload_changed", "A repeated chunk changed.", 409)
                else:
                    if shutil.disk_usage(self.root).free < len(raw) + self.reserve_bytes:
                        fail("media_storage_limit", "Free disk space and resume this upload.", 409)
                    stream.write(raw)
                    os.fsync(stream.fileno())
                    job["offset"] = end
            conn.execute("UPDATE media_uploads SET body=? WHERE id=?", (encode(job), entity))
            return job

    @staticmethod
    def _scope(scope):
        if (
            not isinstance(scope, (tuple, list))
            or len(scope) != 2
            or scope[0]
            not in {"owner", "task", "agent", "chat", "function", "mcp", "qualification", "schedule", "preset"}
            or not isinstance(scope[1], str)
            or not 1 <= len(scope[1]) <= 160
        ):
            fail("media_scope_denied", "Provide an authorized media scope.", 403)
        return tuple(scope)

    def _new_ref(self, conn, sha, scope, *, pinned=False):
        ref = "media:" + sha + "." + new_id()
        conn.execute(
            "INSERT INTO media_refs VALUES(?,?,?,?,?,?)", (ref, sha, *self._scope(scope), time.time(), int(pinned))
        )
        conn.execute("UPDATE media_objects SET last_used_at=? WHERE sha256=?", (time.time(), sha))
        return ref

    def finish(self, entity, sha256, scope):
        result = self._finish(entity, sha256, scope)
        # Publication and its reference are committed before staging is removed.
        try:
            os.unlink(entity, dir_fd=self.fds["uploads"])
        except FileNotFoundError:
            pass
        return result

    def _finish(self, entity, sha256, scope):
        if not isinstance(sha256, str) or not re.fullmatch("[a-f0-9]{64}", sha256):
            fail("invalid_upload_digest", "Provide the completed file SHA-256.")
        with self.lock, self.store.transaction() as conn:
            self._checked()
            job = self._upload(conn, entity)
            if tuple(job["scope"]) != self._scope(scope):
                fail("media_scope_denied", "This upload belongs to another scope.", 403)
            if job["state"] == "ready":
                if job["sha256"] != sha256:
                    fail("upload_changed", "The completed file digest changed.", 409)
                return job
            if job["offset"] != job["bytes"]:
                fail("upload_incomplete", "Upload all remaining chunks before finishing.", 409)
            fd = os.open(entity, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.fds["uploads"])
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size != job["bytes"]:
                    fail("upload_changed", "The upload file changed.", 409)
                actual = hashlib.file_digest(stream, "sha256").hexdigest()
                stream.seek(0)
                metadata = inspect_header(stream.read(1 << 20), info.st_size)
            if actual != sha256:
                fail("upload_changed", "The completed file digest does not match.", 409)
            try:
                os.mkdir(sha256[:2], 0o700, dir_fd=self.fds["objects"])
            except FileExistsError:
                pass
            folder = os.open(sha256[:2], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.fds["objects"])
            try:
                prior = conn.execute("SELECT * FROM media_objects WHERE sha256=?", (sha256,)).fetchone()
                if prior:
                    existing = os.stat(sha256, dir_fd=folder, follow_symlinks=False)
                    if not stat.S_ISREG(existing.st_mode) or existing.st_size != job["bytes"]:
                        fail("media_missing", "The stored media object changed.", 409)
                else:
                    # Preserve staging until the transaction commits. A crash
                    # after publication can resume against this same identity.
                    try:
                        os.link(
                            entity, sha256, src_dir_fd=self.fds["uploads"], dst_dir_fd=folder, follow_symlinks=False
                        )
                    except FileExistsError:
                        fd = os.open(sha256, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
                        with os.fdopen(fd, "rb") as stream:
                            info = os.fstat(stream.fileno())
                            if (
                                not stat.S_ISREG(info.st_mode)
                                or info.st_size != job["bytes"]
                                or hashlib.file_digest(stream, "sha256").hexdigest() != sha256
                            ):
                                fail("media_missing", "The stored media object changed.", 409)
                    os.fsync(folder)
                    now = time.time()
                    conn.execute(
                        "INSERT INTO media_objects VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (
                            sha256,
                            job["bytes"],
                            metadata["media_type"],
                            metadata["duration_s"],
                            metadata["pages"],
                            metadata["width"],
                            metadata["height"],
                            now,
                            now,
                            "input",
                        ),
                    )
                ref = self._new_ref(conn, sha256, scope)
                job.update(state="ready", sha256=sha256, media_ref=ref, **metadata)
                conn.execute("UPDATE media_uploads SET body=? WHERE id=?", (encode(job), entity))
                return job
            finally:
                os.close(folder)

    def ingest_prepared(self, path, scope):
        return self._ingest_file(path, scope, 16 << 20)

    def ingest_output(self, path, scope):
        """Immutable task outputs live with their task, beyond input retention."""
        if self._scope(scope)[0] not in {"task", "function", "agent", "qualification"}:
            fail("media_scope_denied", "Outputs require a task or Function scope.", 403)
        ref = self._ingest_file(path, scope, self.max_bytes)
        with self.store.transaction() as conn:
            obj = self._resolve(conn, ref, scope)
            conn.execute("UPDATE media_objects SET retention='output' WHERE sha256=?", (obj["sha256"],))
        return ref

    def _ingest_file(self, path, scope, maximum):
        path = Path(path)
        size = path.stat().st_size
        if path.is_symlink() or not stat.S_ISREG(path.stat().st_mode) or not 0 < size <= maximum:
            fail("task_input_too_large", "The prepared media exceeds its task output limit.")
        job = self.start({"operation_id": new_id(), "filename": path.name, "bytes": size}, scope)
        whole = hashlib.sha256()
        offset = 0
        with path.open("rb") as stream:
            while raw := stream.read(CHUNK_BYTES):
                whole.update(raw)
                self.chunk(job["id"], raw, offset, hashlib.sha256(raw).hexdigest(), scope)
                offset += len(raw)
        return self.finish(job["id"], whole.hexdigest(), scope)["media_ref"]

    def resolve(self, ref, scope):
        with self.store.transaction() as conn:
            return self._resolve(conn, ref, scope)

    def metadata(self, ref, scope):
        """Return a filename only from this exact authorized upload reference."""
        with self.store.transaction() as conn:
            obj = self._resolve(conn, ref, scope)
            saved = conn.execute(
                "SELECT body FROM media_uploads WHERE json_extract(body,'$.media_ref')=?", (ref,)
            ).fetchone()
            name = None
            if saved:
                job = decode(saved[0])
                if tuple(job["scope"]) == self._scope(scope):
                    name = job["filename"]
            return {
                key: obj.get(key)
                for key in ("media_ref", "bytes", "media_type", "duration_s", "pages", "width", "height")
            } | {"filename": name or "Source media"}

    def _resolve(self, conn, ref, scope):
        if not isinstance(ref, str) or not REF.fullmatch(ref):
            fail("media_missing", "The media reference was not found.", 404)
        row = conn.execute(
            "SELECT o.*,r.scope_kind,r.scope_id,r.pinned FROM media_refs r JOIN media_objects o ON o.sha256=r.sha256 WHERE r.ref=?",
            (ref,),
        ).fetchone()
        if row is None:
            fail("media_missing", "The media reference was not found.", 404)
        if (row["scope_kind"], row["scope_id"]) != self._scope(scope):
            fail("media_scope_denied", "This media belongs to another task or conversation.", 403)
        return {**dict(row), "media_ref": ref}

    def grant(self, ref, source_scope, target_scope):
        with self.lock, self.store.transaction() as conn:
            obj = self._resolve(conn, ref, source_scope)
            new = self._new_ref(conn, obj["sha256"], target_scope)
            return {**obj, "media_ref": new, "scope_kind": target_scope[0], "scope_id": target_scope[1]}

    def bind(self, value, source_scope, target_scope, *, conn=None):
        """Transfer only references present in an owner-authorized call's inputs."""
        grants = {}

        def walk(v):
            if isinstance(v, str) and v.startswith("media:"):
                if v not in grants:
                    if conn is None:
                        grants[v] = self.grant(v, source_scope, target_scope)["media_ref"]
                    else:
                        obj = self._resolve(conn, v, source_scope)
                        grants[v] = self._new_ref(conn, obj["sha256"], target_scope)
                return grants[v]
            if isinstance(v, dict):
                return {k: walk(c) for k, c in v.items()}
            if isinstance(v, list):
                return [walk(c) for c in v]
            return v

        return walk(value)

    @contextmanager
    def opened(self, ref, scope):
        obj = self.resolve(ref, scope)
        self._checked()
        folder = os.open(obj["sha256"][:2], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.fds["objects"])
        try:
            fd = os.open(obj["sha256"], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
        finally:
            os.close(folder)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size != obj["bytes"]:
                fail("media_missing", "The media object changed.", 409)
            yield stream, obj

    def pin(self, ref, scope, pinned=True):
        with self.lock, self.store.transaction() as conn:
            self._resolve(conn, ref, scope)
            conn.execute("UPDATE media_refs SET pinned=? WHERE ref=?", (int(pinned), ref))
            return {"media_ref": ref, "pinned": pinned}

    def usage(self):
        with self.store.transaction() as conn:
            row = conn.execute("SELECT count(*),coalesce(sum(bytes),0) FROM media_objects").fetchone()
            setting = conn.execute("SELECT body FROM task_model_settings WHERE key='media_retention_days'").fetchone()
            scratch = conn.execute(
                "SELECT coalesce(sum(json_extract(body,'$.scratch_bytes')),0),sum(CASE WHEN json_extract(body,'$.scratch_bytes') IS NULL THEN 1 ELSE 0 END) FROM task_model_runs WHERE json_extract(body,'$.end_confirmed')=1"
            ).fetchone()
            return {
                "objects": row[0],
                "bytes": row[1],
                "retention_days": decode(setting[0]) if setting else 30,
                "max_file_bytes": self.max_bytes,
                "scratch_bytes": scratch[0],
                "scratch_unmeasured_tasks": scratch[1] or 0,
            }

    def retention(self, days):
        if type(days) is not int or not 1 <= days <= 3650:
            fail("invalid_retention", "Choose 1–3650 days for input media.")
        with self.store.transaction() as conn:
            conn.execute("INSERT OR REPLACE INTO task_model_settings VALUES('media_retention_days',?)", (encode(days),))
        return self.usage()

    def cleanup(self, terminal_scopes, *, execute=False, now=None, expected_digest=None):
        """Caller supplies proven terminal scopes; active work is never collected."""
        terminal_scopes = set(map(tuple, terminal_scopes))
        cutoff = (time.time() if now is None else now) - self.usage()["retention_days"] * 86400
        with self.lock, self.store.transaction() as conn:
            candidates = []
            items = []
            more = False
            for obj in conn.execute(
                "SELECT * FROM media_objects WHERE retention='input' AND last_used_at<? ORDER BY last_used_at,sha256",
                (cutoff,),
            ):
                refs = list(conn.execute("SELECT * FROM media_refs WHERE sha256=?", (obj["sha256"],)))
                if any(
                    r["pinned"]
                    or r["scope_kind"] != "owner"
                    and (r["scope_kind"], r["scope_id"]) not in terminal_scopes
                    for r in refs
                ):
                    continue
                if len(candidates) >= 1000:
                    more = True
                    break
                candidates.append(dict(obj))
                names = sorted(
                    {
                        decode(r[0])["filename"]
                        for r in conn.execute(
                            "SELECT body FROM media_uploads WHERE json_extract(body,'$.sha256')=?", (obj["sha256"],)
                        )
                    }
                )
                items.append(
                    {
                        "sha256": obj["sha256"],
                        "bytes": obj["bytes"],
                        "media_type": obj["media_type"],
                        "last_used_at": obj["last_used_at"],
                        "names": names[:3],
                        "references": len(refs),
                    }
                )
            tasks = getattr(self.retention_service, "task_models", None)
            scratch = {"items": [], "tasks": 0, "bytes": 0, "more": False}
            if tasks:
                from .task_scratch import plan

                rows = (
                    {"id": r[0], "name": r[1], "task": r[2], "finished_at": r[3], "end_confirmed": True}
                    for r in conn.execute(
                        "SELECT id,json_extract(body,'$.name'),json_extract(body,'$.task'),json_extract(body,'$.finished_at') FROM task_model_runs WHERE json_extract(body,'$.end_confirmed')=1 AND coalesce(json_extract(body,'$.pinned'),0)=0 AND json_extract(body,'$.finished_at')<? ORDER BY rowid",
                        (cutoff,),
                    )
                )
                pinned = [
                    r[0]
                    for r in conn.execute(
                        "SELECT DISTINCT scope_id FROM media_refs WHERE scope_kind='task' AND pinned=1"
                    )
                ]
                scratch = plan(tasks.root, rows, cutoff, pinned)
            identity = digest({"inputs": items, "scratch": scratch})
            if expected_digest is not None and expected_digest != identity:
                fail(
                    "media_cleanup_changed",
                    "The cleanup candidates changed. Review the current plan before deleting anything.",
                    409,
                )
            if execute:
                if tasks:
                    from .task_scratch import execute as clean_scratch

                    try:
                        clean_scratch(tasks.root, scratch["items"])
                    except (ValueError, FileNotFoundError):
                        fail(
                            "media_cleanup_changed",
                            "Temporary files changed. Review the current cleanup plan before continuing.",
                            409,
                        )
                    for item in scratch["items"]:
                        conn.execute(
                            "UPDATE task_model_runs SET body=json_set(body,'$.scratch_bytes',0,'$.scratch_cleaned_at',?) WHERE id=?",
                            (time.time(), item["task_id"]),
                        )
                for obj in candidates:
                    sha = obj["sha256"]
                    folder = os.open(sha[:2], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.fds["objects"])
                    try:
                        os.unlink(sha, dir_fd=folder)
                    finally:
                        os.close(folder)
                    conn.execute("DELETE FROM media_refs WHERE sha256=?", (sha,))
                    conn.execute("DELETE FROM media_objects WHERE sha256=?", (sha,))
            return {
                "objects": len(candidates),
                "bytes": sum(o["bytes"] for o in candidates),
                "items": items,
                "scratch": scratch,
                "plan_digest": identity,
                "more": more or scratch["more"],
                "deleted": execute,
            }
