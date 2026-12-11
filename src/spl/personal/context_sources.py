"""Explicit text inputs in the existing artifact store; immutable generation manifests."""

from __future__ import annotations
import base64
import hashlib
import io
from typing import Any
from .database import decode, encode
from .validation import digest, integer, new_id, text_bytes, validate
from .errors import ErrorCode, PersonalError
from .context_policy import closed, redact

MAX_SOURCE = 65536
MAX_TOTAL = 262144


class ContextSources:
    def __init__(self, context: Any):
        self.context = context
        self.store = context.store
        from .context_folders import FolderSources

        self.folders = FolderSources(self)

    def folder_list(self):
        return self.folders.list()

    def folder_grant(self, b):
        return self.folders.grant(b)

    def folder_preview(self, b):
        return self.folders.preview(b)

    def folder_ingest(self, b):
        return self.folders.ingest(b)

    def folder_revoke(self, b):
        return self.folders.revoke(b)

    def list(self) -> dict:
        with self.store.transaction() as c:
            rows = [
                {**decode(r["body"]), "revoked": bool(r["revoked"])}
                for r in c.execute(
                    "SELECT * FROM context09_sources WHERE project_id=? ORDER BY id,revision", (self.store.project_id,)
                )
            ]
            corpora = [decode(r[0]) for r in c.execute("SELECT body FROM context09_corpora ORDER BY rowid")]
            for value in rows:
                if value["grant"] == "explicit_directory":
                    revoked = self.folders._revoked(c, value["folder"]["grant_ref"])
                    value["permission_state"] = (
                        "folder_revoked" if revoked else "folder_granted_current_file_check_required"
                    )
                    value["revoked"] = value["revoked"] or revoked
        return dict(
            schema_version=1, sources=rows, corpora=corpora, scope=self.store.project_id, automatic_indexing=False
        )

    def save(self, b: dict) -> dict:
        closed(b, {"operation_id", "id", "expected_revision", "name", "content_base64"})
        validate("personal_id", b["operation_id"])
        integer(b["expected_revision"])
        text_bytes(b["name"], 160, nonempty=True)
        # Selected text only. No process cwd, directory scan, hidden files or file URL.
        if (
            "/" in b["name"]
            or "\\" in b["name"]
            or b["name"].startswith(".")
            or not b["name"].lower().endswith((".txt", ".md"))
        ):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        if not isinstance(b["content_base64"], str) or len(b["content_base64"]) > 88000:
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        try:
            raw = base64.b64decode(b["content_base64"], validate=True)
            text = raw.decode("utf8")
        except (ValueError, UnicodeError):
            raise PersonalError(ErrorCode.INVALID_SCHEMA) from None
        if not raw or len(raw) > MAX_SOURCE or "\x00" in text:
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        if redact(text) != text:
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        entity = b["id"] or new_id()
        validate("personal_id", entity)
        with self.store.transaction() as c:
            old = self.context.policies._command(c, b["operation_id"], "source_save", b)
            if old:
                return old
            rev = c.execute("SELECT COALESCE(max(revision),0) FROM context09_sources WHERE id=?", (entity,)).fetchone()[
                0
            ]
            if rev != b["expected_revision"]:
                raise PersonalError(ErrorCode.REVISION_CONFLICT, current_revision=rev)
        # Upload already has bounded disk reserve / durable file publication. It is not
        # index preparation or implicit permission to send text into a model.
        ref = self.store.upload(
            io.BytesIO(raw), sha256=hashlib.sha256(raw).hexdigest(), size=len(raw), media_type="text/plain"
        )
        value = dict(
            schema_version=1,
            id=entity,
            revision=rev + 1,
            name=b["name"],
            project_id=self.store.project_id,
            owner_id=self.store.owner_id,
            artifact=ref,
            sha256=ref["sha256"],
            bytes=len(raw),
            grant="explicit_selected_text",
            state="selected_not_indexed",
        )
        with self.store.transaction() as c:
            old = self.context.policies._command(c, b["operation_id"], "source_save", b)
            if old:
                return old
            if (
                c.execute("SELECT COALESCE(max(revision),0) FROM context09_sources WHERE id=?", (entity,)).fetchone()[0]
                != rev
            ):
                raise PersonalError(ErrorCode.REVISION_CONFLICT)
            c.execute(
                "INSERT INTO context09_sources VALUES(?,?,?,?,0)",
                (entity, rev + 1, self.store.project_id, encode(value)),
            )
            c.execute(
                "INSERT OR IGNORE INTO artifact_roots VALUES(?,?,?)",
                (ref["id"], "context09_source", entity + ":" + str(rev + 1)),
            )
            return self.context.policies._receipt(c, b["operation_id"], "source_save", b, value)

    def get(self, ref: dict) -> dict:
        validate("revision_ref", ref)
        self.restore_permission15(ref)
        with self.store.transaction() as c:
            r = c.execute(
                "SELECT * FROM context09_sources WHERE id=? AND revision=? AND project_id=?",
                (ref["id"], ref["revision"], self.store.project_id),
            ).fetchone()
        if r is None:
            raise PersonalError(ErrorCode.MISSING_ENTITY)
        if r["revoked"]:
            raise PersonalError(ErrorCode.REVOKED)
        value = decode(r["body"])
        self.folders.check_source(value)
        raw = self.store.read_artifact(value["artifact"]["id"])
        if hashlib.sha256(raw).hexdigest() != value["sha256"]:
            raise PersonalError(ErrorCode.ARTIFACT_UNAVAILABLE)
        return value

    def revoke(self, b: dict) -> dict:
        closed(b, {"operation_id", "reference"})
        validate("revision_ref", b["reference"])
        with self.store.transaction() as c:
            old = self.context.policies._command(c, b["operation_id"], "source_revoke", b)
            if old:
                return old
            ref = b["reference"]
            r = c.execute(
                "SELECT project_id FROM context09_sources WHERE id=? AND revision=?", (ref["id"], ref["revision"])
            ).fetchone()
            if not r or r[0] != self.store.project_id:
                raise PersonalError(ErrorCode.SCOPE_DENIED)
            c.execute("UPDATE context09_sources SET revoked=1 WHERE id=? AND revision=?", (ref["id"], ref["revision"]))
            return self.context.policies._receipt(
                c,
                b["operation_id"],
                "source_revoke",
                b,
                dict(reference=ref, state="revoked", old_manifest="retained_unusable"),
            )

    def manifest(self, refs: list) -> dict:
        if not isinstance(refs, list) or not 1 <= len(refs) <= 16 or len({digest(r) for r in refs}) != len(refs):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        sources = sorted((self.get(r) for r in refs), key=lambda s: (s["id"], s["revision"]))
        if sum(s["bytes"] for s in sources) > MAX_TOTAL:
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        m = dict(
            schema_version=1,
            project_id=self.store.project_id,
            owner_id=self.store.owner_id,
            sources=[
                dict(id=s["id"], revision=s["revision"], sha256=s["sha256"], bytes=s["bytes"], artifact=s["artifact"])
                for s in sources
            ],
            bytes=sum(s["bytes"] for s in sources),
            format="bounded_utf8_text",
            excluded="unselected_files_hidden_directories_secrets_homes_caches",
        )
        m["generation"] = digest(m)
        return m

    def check_manifest(self, m: dict) -> None:
        current = self.manifest([dict(id=s["id"], revision=s["revision"]) for s in m["sources"]])
        if current != m:
            raise PersonalError(ErrorCode.SUMMARY_CHANGED)

    def check_current(self, c: Any, m: dict) -> None:
        """Cheap current permission fence; content verification remains separate."""
        if (m["project_id"], m["owner_id"]) != (self.store.project_id, self.store.owner_id):
            raise PersonalError(ErrorCode.SCOPE_DENIED)
        for ref in m["sources"]:
            self.restore_permission15(ref)
            row = c.execute(
                "SELECT project_id,revoked,body FROM context09_sources WHERE id=? AND revision=?",
                (ref["id"], ref["revision"]),
            ).fetchone()
            if not row or row["project_id"] != self.store.project_id or row["revoked"]:
                raise PersonalError(ErrorCode.REVOKED)
            value = decode(row["body"])
            if (
                value["owner_id"] != self.store.owner_id
                or value["grant"] not in ("explicit_selected_text", "explicit_directory")
                or any(value[k] != ref[k] for k in ("sha256", "bytes", "artifact"))
            ):
                raise PersonalError(ErrorCode.SUMMARY_CHANGED)
            self.folders.check_source(value, c)

    def restore_permission15(self, ref):
        marker = self.store.home / "restore15.json"
        if marker.exists():
            from .database import decode

            value = decode(marker.read_text())
            if dict(id=ref["id"], revision=ref["revision"]) in value.get("source_refs", []):
                raise PersonalError(ErrorCode.REVOKED)
