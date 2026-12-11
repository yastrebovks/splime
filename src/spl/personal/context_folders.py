"""Explicit bounded directory inputs over ContextSources' existing journal/artifacts.

Draft implementation for the single product writer. No crawler, watcher, process,
network request, implicit parent grant, or independent permission registry.
"""

from __future__ import annotations

from contextlib import contextmanager
import fnmatch
import hashlib
import io
import os
from pathlib import Path, PurePosixPath
import stat
from typing import Any

from .context_policy import closed, redact
from .database import decode, encode
from .errors import ErrorCode, PersonalError
from .validation import digest, integer, new_id, text_bytes, validate

MAX_SOURCE = 65536
MAX_TOTAL = 262144
MAX_FILES = 16
MAX_ENTRIES = 256
MAX_DEPTH = 3
BLOCKED_DIRS = frozenset(
    (
        "runtime",
        "runtimes",
        "runtime-copies",
        "runtime-copy",
        "models",
        "weights",
        "model-cache",
        "context09",
        "index",
        "indexes",
        "indices",
        "node_modules",
        "__pycache__",
        "secrets",
        "credentials",
    )
)
SECRET_PREFIXES = (
    "secret",
    "credential",
    "password",
    "token",
    "api_key",
    "apikey",
    "access-key",
    "private-key",
    "id_rsa",
    "id_ed25519",
)


def _error(code: ErrorCode = ErrorCode.SCOPE_DENIED) -> PersonalError:
    return PersonalError(code)


def _relative(value: Any) -> str:
    text_bytes(value, 1024, nonempty=True)
    p = PurePosixPath(value)
    if value != str(p) or p.is_absolute() or any(x in (".", "..") for x in p.parts) or "\\" in value or "\x00" in value:
        raise _error()
    return value


def _identity(s: os.stat_result) -> dict:
    return dict(device=str(s.st_dev), inode=str(s.st_ino), owner=s.st_uid)


def _file_identity(s: os.stat_result) -> dict:
    # Nanosecond clock and inode integers may exceed canonical JSON's exact
    # IEEE754 integer bound. Decimal strings preserve exact readback bindings.
    return dict(**_identity(s), bytes=s.st_size, mtime_ns=str(s.st_mtime_ns), ctime_ns=str(s.st_ctime_ns))


@contextmanager
def _fds():
    fds = []
    primary = None
    try:
        yield fds
    except BaseException as exc:
        primary = exc
        raise
    finally:
        errors = []
        for fd in reversed(fds):
            try:
                os.close(fd)
            except OSError as exc:
                errors.append(exc)
        if errors:
            exc = BaseExceptionGroup("Context folder descriptor errors", ([primary] if primary else []) + errors)
            exc.physical_io_end_unknown = True
            raise exc


class FolderSources:
    def __init__(self, sources: Any):
        self.sources = sources
        self.context = sources.context
        self.store = sources.store

    def _protected_roots(self) -> tuple[Path, ...]:
        roots = [self.store.home]
        host = getattr(self.context, "host", None)
        if host is not None:
            roots.append(host.root)
        return tuple(Path(os.path.abspath(x)) for x in roots)

    def _excluded(self, path: str, grant: dict, *, directory: bool) -> str | None:
        parts = PurePosixPath(path).parts
        if any(x.startswith(".") for x in parts):
            return "hidden_or_git"
        if any(x.lower() in BLOCKED_DIRS for x in (parts if directory else parts[:-1])):
            return "runtime_index_or_secret_directory"
        if not directory and parts[-1].lower().startswith(SECRET_PREFIXES):
            return "secret_name"
        absolute = Path(grant["path"]).joinpath(*parts)
        if any(absolute == p or absolute.is_relative_to(p) for p in self._protected_roots()):
            return "application_or_host_home"
        if any(
            fnmatch.fnmatchcase(path, pattern)
            or path == pattern.removesuffix("/**")
            or path.startswith(pattern.removesuffix("/**") + "/")
            for pattern in grant["exclusions"]
        ):
            return "user_exclusion"
        if not directory and not parts[-1].lower().endswith((".txt", ".md")):
            return "unsupported_format"
        return None

    @contextmanager
    def _root(self, path: str, expected: dict | None = None):
        # Walk every ancestor without following symlinks. No realpath/resolve
        # shortcut may turn a symlink selection into a different grant.
        with _fds() as fds:
            fd = self._open_absolute(path, fds)
            info = os.fstat(fd)
            if (
                info.st_uid != os.getuid()
                or info.st_mode & 0o022
                or (expected is not None and _identity(info) != expected)
            ):
                raise _error(ErrorCode.SUMMARY_CHANGED)
            yield fd, _identity(info)
            # Re-open the selected pathname: renaming the granted root while an
            # old descriptor remains open is not permission to a replacement.
            current = self._open_absolute(path, fds)
            linked = os.fstat(current)
            if not stat.S_ISDIR(linked.st_mode) or _identity(linked) != _identity(info):
                raise _error(ErrorCode.SUMMARY_CHANGED)

    @staticmethod
    def _open_absolute(path: str, fds: list[int]) -> int:
        fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        fds.append(fd)
        for part in Path(path).parts[1:]:
            fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            fds.append(fd)
        return fd

    def _revoked(self, c: Any, reference: dict) -> bool:
        return (
            c.execute(
                "SELECT 1 FROM context09_commands WHERE kind='folder_revoke' AND json_extract(result,'$.grant_ref.id')=? AND json_extract(result,'$.grant_ref.revision')=? LIMIT 1",
                (reference["id"], reference["revision"]),
            ).fetchone()
            is not None
        )

    def _grant(self, reference: dict, c: Any = None) -> dict:
        from .restore15 import require_new

        require_new(self.store.home, "folder", reference["id"])
        validate("revision_ref", reference)
        if c is None:
            with self.store.transaction() as conn:
                return self._grant(reference, conn)
        row = c.execute(
            "SELECT result FROM context09_commands WHERE id=? AND kind='folder_grant'", (reference["id"],)
        ).fetchone()
        if row is None or reference["revision"] != 1:
            raise _error()
        grant = decode(row[0])
        if grant["grant_ref"] != reference or (grant["installation_id"], grant["project_id"], grant["owner_id"]) != (
            self.store.installation_id,
            self.store.project_id,
            self.store.owner_id,
        ):
            raise _error()
        if self._revoked(c, reference):
            raise _error(ErrorCode.REVOKED)
        return grant

    def list(self) -> dict:
        with self.store.transaction() as c:
            values = [
                decode(r[0])
                for r in c.execute("SELECT result FROM context09_commands WHERE kind='folder_grant' ORDER BY rowid")
            ]
            values = [
                {**g, "state": "revoked" if self._revoked(c, g["grant_ref"]) else "granted_not_indexed"}
                for g in values
                if (g["installation_id"], g["project_id"], g["owner_id"])
                == (self.store.installation_id, self.store.project_id, self.store.owner_id)
            ]
            from .restore15 import archived

            values = [
                {**g, "state": "restore_rebind_required"}
                if archived(self.store.home, "folder", g["grant_ref"]["id"])
                else g
                for g in values
            ]
        return dict(schema_version=1, grants=values, automatic_indexing=False)

    def grant(self, b: dict) -> dict:
        closed(b, {"operation_id", "path", "exclusions", "limits"})
        validate("personal_id", b["operation_id"])
        text_bytes(b["path"], 2048, nonempty=True)
        path = Path(b["path"])
        if (
            not path.is_absolute()
            or str(path) != b["path"]
            or str(path) != os.path.abspath(path)
            or "\x00" in str(path)
        ):
            raise _error()
        if any(x.startswith(".") or x.lower() in BLOCKED_DIRS for x in path.parts[1:]) or any(
            path == x or path.is_relative_to(x) for x in self._protected_roots()
        ):
            raise _error()
        closed(b["limits"], {"max_files", "max_bytes", "max_file_bytes"})
        for key, cap in (("max_files", MAX_FILES), ("max_bytes", MAX_TOTAL), ("max_file_bytes", MAX_SOURCE)):
            integer(b["limits"][key])
            if not 1 <= b["limits"][key] <= cap:
                raise _error(ErrorCode.INPUT_TOO_LARGE)
        if (
            b["limits"]["max_file_bytes"] > b["limits"]["max_bytes"]
            or not isinstance(b["exclusions"], list)
            or len(b["exclusions"]) > 32
            or any(not isinstance(x, str) for x in b["exclusions"])
            or len(set(b["exclusions"])) != len(b["exclusions"])
        ):
            raise _error(ErrorCode.INVALID_SCHEMA)
        for item in b["exclusions"]:
            _relative(item.removesuffix("/**"))
            if len(item) > 128:
                raise _error(ErrorCode.INPUT_TOO_LARGE)
        with self.store.transaction() as c:
            old = self.context.policies._command(c, b["operation_id"], "folder_grant", b)
            if old:
                return old
        with self._root(str(path)) as (_, root_identity):
            result = dict(
                schema_version=1,
                grant_ref=dict(id=b["operation_id"], revision=1),
                path=str(path),
                root_identity=root_identity,
                installation_id=self.store.installation_id,
                project_id=self.store.project_id,
                owner_id=self.store.owner_id,
                exclusions=list(b["exclusions"]),
                limits=dict(b["limits"]),
                max_depth=MAX_DEPTH,
                state="granted_not_indexed",
                effects="bounded_selected_utf8_text_only_no_process_no_network",
            )
            with self.store.transaction() as c:
                old = self.context.policies._command(c, b["operation_id"], "folder_grant", b)
                return old or self.context.policies._receipt(c, b["operation_id"], "folder_grant", b, result)

    def _read(self, grant: dict, relative: str) -> tuple[bytes, dict]:
        relative = _relative(relative)
        if self._excluded(relative, grant, directory=False):
            raise _error()
        parts = PurePosixPath(relative).parts
        if len(parts) - 1 > MAX_DEPTH:
            raise _error()
        with self._root(grant["path"], grant["root_identity"]) as (fd, _), _fds() as fds:
            lineage = []
            for part in parts[:-1]:
                parent = fd
                fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
                fds.append(fd)
                info = os.fstat(fd)
                if info.st_uid != os.getuid() or info.st_mode & 0o022:
                    raise _error()
                lineage.append((parent, part, info))
            self.store._hit("context_folder_before_read")
            child = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            fds.append(child)
            before = os.fstat(child)
            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_uid != os.getuid()
                or before.st_nlink != 1
                or before.st_mode & 0o022
                or not 0 < before.st_size <= grant["limits"]["max_file_bytes"]
            ):
                raise _error()
            raw = bytearray()
            while chunk := os.read(child, min(65536, grant["limits"]["max_file_bytes"] - len(raw) + 1)):
                raw.extend(chunk)
                if len(raw) > grant["limits"]["max_file_bytes"]:
                    raise _error(ErrorCode.INPUT_TOO_LARGE)
            after = os.fstat(child)
            linked = os.stat(parts[-1], dir_fd=fd, follow_symlinks=False)
            if (
                _file_identity(before) != _file_identity(after)
                or _file_identity(before) != _file_identity(linked)
                or linked.st_nlink != 1
            ):
                raise _error(ErrorCode.SUMMARY_CHANGED)
            for parent, part, info in lineage:
                linked_dir = os.stat(part, dir_fd=parent, follow_symlinks=False)
                if not stat.S_ISDIR(linked_dir.st_mode) or _identity(linked_dir) != _identity(info):
                    raise _error(ErrorCode.SUMMARY_CHANGED)
            try:
                text = raw.decode("utf8")
            except UnicodeError:
                raise _error(ErrorCode.UNSUPPORTED_FORMAT) from None
            if "\x00" in text or redact(text) != text:
                raise _error()
            return bytes(raw), dict(**_file_identity(before), sha256=hashlib.sha256(raw).hexdigest())

    def preview(self, b: dict) -> dict:
        closed(b, {"grant_ref"})
        grant = self._grant(b["grant_ref"])
        files, excluded, entries = [], [], 0
        limited = False

        def skip(name: str, reason: str):
            if len(excluded) < 64:
                excluded.append(dict(path=name, reason=reason))

        def walk(fd: int, prefix: str, depth: int):
            nonlocal entries, limited
            with os.scandir(fd) as scan:
                for item in scan:
                    entries += 1
                    if entries > MAX_ENTRIES:
                        limited = True
                        return
                    name = prefix + item.name
                    info = item.stat(follow_symlinks=False)
                    isdir = stat.S_ISDIR(info.st_mode)
                    reason = self._excluded(name, grant, directory=isdir)
                    if reason:
                        skip(name, reason)
                    elif isdir:
                        if depth >= MAX_DEPTH:
                            skip(name, "depth_limit")
                        else:
                            with _fds() as fds:
                                child = os.open(
                                    item.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd
                                )
                                fds.append(child)
                                child_info = os.fstat(child)
                                if (
                                    _identity(child_info) != _identity(info)
                                    or child_info.st_uid != os.getuid()
                                    or child_info.st_mode & 0o022
                                ):
                                    raise _error(ErrorCode.SUMMARY_CHANGED)
                                walk(child, name + "/", depth + 1)
                                linked = os.stat(item.name, dir_fd=fd, follow_symlinks=False)
                                if not stat.S_ISDIR(linked.st_mode) or _identity(linked) != _identity(child_info):
                                    raise _error(ErrorCode.SUMMARY_CHANGED)
                    elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        skip(name, "symlink_hardlink_or_nonregular")
                    elif len(files) >= grant["limits"]["max_files"]:
                        skip(name, "file_count_limit")
                        limited = True
                    else:
                        try:
                            raw, identity = self._read(grant, name)
                        except (OSError, PersonalError) as exc:
                            skip(name, str(getattr(exc, "code", "unreadable_or_changed")))
                        else:
                            if sum(x["bytes"] for x in files) + len(raw) > grant["limits"]["max_bytes"]:
                                skip(name, "total_bytes_limit")
                                limited = True
                            else:
                                files.append(
                                    dict(path=name, bytes=len(raw), sha256=identity["sha256"], identity=identity)
                                )

        with self._root(grant["path"], grant["root_identity"]) as (fd, _):
            walk(fd, "", 0)
        self._grant(b["grant_ref"])
        value = dict(
            schema_version=1,
            grant_ref=b["grant_ref"],
            files=sorted(files, key=lambda x: x["path"]),
            excluded=sorted(excluded, key=lambda x: x["path"]),
            bounds=grant["limits"],
            scanned_entries=min(entries, MAX_ENTRIES),
            partial=limited,
            effects="preview_only_no_artifacts_no_index_no_task_no_process_no_network",
        )
        value["preview_digest"] = digest(value)
        with self.store.transaction() as c:
            c.execute(
                "INSERT OR IGNORE INTO context09_plans VALUES(?,?)",
                (value["preview_digest"], encode(dict(kind="folder_preview", **value))),
            )
        return value

    def ingest(self, b: dict) -> dict:
        closed(b, {"operation_id", "grant_ref", "preview_digest", "selected"})
        validate("personal_id", b["operation_id"])
        with self.store.transaction() as c:
            old = self.context.policies._command(c, b["operation_id"], "folder_ingest", b)
            if old:
                return old
        grant = self._grant(b["grant_ref"])
        if (
            not isinstance(b["selected"], list)
            or not 1 <= len(b["selected"]) <= grant["limits"]["max_files"]
            or any(not isinstance(x, str) for x in b["selected"])
            or len(set(b["selected"])) != len(b["selected"])
        ):
            raise _error(ErrorCode.INVALID_SCHEMA)
        for name in b["selected"]:
            _relative(name)
        # The preview is a complete immutable request binding. A changed root,
        # file, excluded set, or permission needs a fresh explicit preview.
        current = self.preview({"grant_ref": b["grant_ref"]})
        if current["preview_digest"] != b["preview_digest"]:
            raise _error(ErrorCode.SUMMARY_CHANGED)
        available = {x["path"]: x for x in current["files"]}
        if not set(b["selected"]) <= available.keys():
            raise _error()
        staged = []
        for name in b["selected"]:
            raw, identity = self._read(grant, name)
            if identity != available[name]["identity"]:
                raise _error(ErrorCode.SUMMARY_CHANGED)
            ref = self.store.upload(io.BytesIO(raw), sha256=identity["sha256"], size=len(raw), media_type="text/plain")
            staged.append((name, identity, ref))
        with self.store.transaction() as c:
            old = self.context.policies._command(c, b["operation_id"], "folder_ingest", b)
            if old:
                return old
            self._grant(b["grant_ref"], c)
            result_sources = []
            for name, identity, artifact in staged:
                old_source = c.execute(
                    "SELECT id,revision FROM context09_sources WHERE project_id=? AND json_extract(body,'$.folder.grant_ref.id')=? AND json_extract(body,'$.folder.relative_path')=? ORDER BY revision DESC LIMIT 1",
                    (self.store.project_id, b["grant_ref"]["id"], name),
                ).fetchone()
                entity, rev = (old_source["id"], old_source["revision"] + 1) if old_source else (new_id(), 1)
                value = dict(
                    schema_version=1,
                    id=entity,
                    revision=rev,
                    name=PurePosixPath(name).name,
                    project_id=self.store.project_id,
                    owner_id=self.store.owner_id,
                    artifact=artifact,
                    sha256=artifact["sha256"],
                    bytes=artifact["bytes"],
                    grant="explicit_directory",
                    folder=dict(grant_ref=b["grant_ref"], relative_path=name, identity=identity),
                    state="selected_not_indexed",
                )
                self.check_source(value, c)
                c.execute(
                    "INSERT INTO context09_sources VALUES(?,?,?,?,0)",
                    (entity, rev, self.store.project_id, encode(value)),
                )
                c.execute(
                    "INSERT OR IGNORE INTO artifact_roots VALUES(?,?,?)",
                    (artifact["id"], "context09_source", entity + ":" + str(rev)),
                )
                result_sources.append(value)
            result = dict(
                schema_version=1,
                grant_ref=b["grant_ref"],
                sources=result_sources,
                effects="selected_text_snapshots_only_no_index_no_task_no_process_no_network",
            )
            return self.context.policies._receipt(c, b["operation_id"], "folder_ingest", b, result)

    def revoke(self, b: dict) -> dict:
        closed(b, {"operation_id", "grant_ref"})
        validate("personal_id", b["operation_id"])
        with self.store.transaction() as c:
            old = self.context.policies._command(c, b["operation_id"], "folder_revoke", b)
            if old:
                return old
            self._grant(b["grant_ref"], c)
            return self.context.policies._receipt(
                c,
                b["operation_id"],
                "folder_revoke",
                b,
                dict(
                    schema_version=1,
                    grant_ref=b["grant_ref"],
                    state="revoked",
                    history="retained_unusable_for_new_reads",
                ),
            )

    def check_source(self, source: dict, c: Any = None) -> None:
        if source["grant"] != "explicit_directory":
            return
        folder = source["folder"]
        grant = self._grant(folder["grant_ref"], c)
        raw, identity = self._read(grant, folder["relative_path"])
        if identity != folder["identity"] or hashlib.sha256(raw).hexdigest() != source["sha256"]:
            raise _error(ErrorCode.SUMMARY_CHANGED)
