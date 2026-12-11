"""Reference-aware derived context removal. Source files/grants are never targets."""

from __future__ import annotations
from contextlib import nullcontext
import os
from pathlib import Path
import shutil
import stat
from .database import decode, encode
from .model_catalog import ModelError
from .validation import digest, new_id, validate


def deleted(c, kind, target):
    row = c.execute(
        "SELECT max(rowid) FROM context09_commands WHERE kind='context15_delete' AND json_extract(result,'$.kind')=? AND json_extract(result,'$.target')=?",
        (kind, target),
    ).fetchone()[0]
    if row is None:
        return False
    if kind == "index":
        rebuilt = c.execute(
            "SELECT max(rowid) FROM context09_commands WHERE kind='context15_index_rebuilt' AND json_extract(result,'$.target')=?",
            (target,),
        ).fetchone()[0]
        if rebuilt is not None and rebuilt > row:
            return False
    return True


def rebuild_allowed(c, target):
    row = c.execute(
        "SELECT result FROM context09_commands WHERE kind='context15_delete' AND json_extract(result,'$.kind')='index' AND json_extract(result,'$.target')=? ORDER BY rowid DESC LIMIT 1",
        (target,),
    ).fetchone()
    if not row:
        return False
    op = decode(row[0])["operation_id"]
    return (
        c.execute(
            "SELECT 1 FROM context09_commands WHERE kind='context15_delete_end' AND json_extract(result,'$.operation_id')=?",
            (op,),
        ).fetchone()
        is not None
    )


def references(c, kind, target):
    refs = []
    # Immutable accepted contexts and policies are retained consumers, including
    # unknown holds/history. A preview is never permission to bypass their pins.
    needles = {target}
    if kind == "component":
        row = c.execute("SELECT body FROM context09_components WHERE digest=?", (target,)).fetchone()
        if row:
            needles.add(decode(row[0])["executable_sha256"])
        for r in c.execute("SELECT id,body FROM context09_corpora"):
            if not deleted(c, "index", r["id"]) and any(n in r["body"] for n in needles):
                refs.append(dict(kind="corpus", reference=r["id"]))
    for r in c.execute("SELECT task_id,plan_digest FROM context09_task_plans"):
        p = c.execute("SELECT body FROM context09_plans WHERE digest=?", (r["plan_digest"],)).fetchone()
        if p and any(n in p[0] for n in needles):
            refs.append(dict(kind="task_context", reference=r["task_id"]))
    for table, key, col in [
        ("contexts", "digest", "body"),
        ("operations", "key", "snapshot"),
        ("schedule_versions", "id", "body"),
        ("policy09_versions", "id", "body"),
    ]:
        # Policy table names differ between old stores; discover without writes.
        if not c.execute('SELECT 1 FROM sqlite_master WHERE type="table" AND name=?', (table,)).fetchone():
            continue
        columns = {x[1] for x in c.execute("PRAGMA table_info(" + table + ")")}
        if not {key, col} <= columns:
            continue
        for r in c.execute("SELECT " + key + "," + col + " FROM " + table):
            if r[1] and any(n in r[1] for n in needles):
                refs.append(dict(kind=table, reference=r[0]))
    for r in c.execute("SELECT id,revision,body FROM metadata WHERE kind='policy'"):
        if any(n in r["body"] for n in needles):
            refs.append(dict(kind="policy", reference=r["id"] + ":" + str(r["revision"])))
    for r in c.execute("SELECT id,body FROM context09_jobs WHERE state IN('accepted','running','unknown')"):
        # Any unresolved XERJ owner fences removal, even if its manifest is old.
        refs.append(dict(kind="owned_job_end_unknown", reference=r["id"]))
    return sorted(refs, key=lambda x: (x["kind"], x["reference"]))


def target_info(context, c, kind, target, *, allow_deleted=False):
    if kind == "index":
        if len(target) != 64 or any(x not in "0123456789abcdef" for x in target):
            raise ModelError("context_target_invalid")
        row = c.execute("SELECT body FROM context09_corpora WHERE id=?", (target,)).fetchone()
        if not row:
            raise ModelError("context_target_missing")
        path = context.store.home / "context09/corpora" / target
    elif kind == "component":
        row = c.execute("SELECT body FROM context09_components WHERE digest=?", (target,)).fetchone()
        if not row:
            raise ModelError("context_target_missing")
        path = Path(decode(row[0])["executable"])
        if not path.is_relative_to(context.store.home / "context09/components"):
            raise ModelError("context_target_invalid")
    else:
        raise ModelError("context_target_invalid")
    if deleted(c, kind, target) and not allow_deleted:
        raise ModelError("context_target_deleted")
    if path != path.resolve():
        raise ModelError("context_path_denied")
    files = list(path.rglob("*")) if path.is_dir() else [path] if path.exists() else []
    size = 0
    for p in files:
        s = p.lstat()
        if (
            p.is_symlink()
            or s.st_uid != os.getuid()
            or (not stat.S_ISDIR(s.st_mode) and (not stat.S_ISREG(s.st_mode) or s.st_nlink != 1))
        ):
            raise ModelError("context_path_denied")
        if p.is_file():
            size += s.st_size
    if size > 256 << 20:
        raise ModelError("context_retention_size_limit")
    return path, size


def preview(context, b):
    if set(b) != {"kind", "target"}:
        raise ModelError("context_target_invalid")
    with context.store.transaction() as c:
        path, size = target_info(context, c, b["kind"], b["target"])
        refs = references(c, b["kind"], b["target"])
        result = dict(
            schema_version=1,
            id=new_id(),
            kind=b["kind"],
            target=b["target"],
            references=refs,
            physical_bytes=size,
            shared_retained_bytes=size if refs else 0,
            reclaimable_bytes=0 if refs else size,
            source_files_affected=False,
            source_grants_revoked=False,
            authorizes_execution=False,
        )
        result["digest"] = digest(result)
        c.execute(
            "INSERT INTO context09_commands VALUES(?,?,?,?)",
            (result["id"], "context15_delete_preview", result["digest"], encode(result)),
        )
        return result


def remove(context, b):
    if set(b) != {"operation_id", "preview_id", "preview_digest"}:
        raise ModelError("context_target_invalid")
    validate("personal_id", b["operation_id"])
    hashed = digest(b)
    owner = context.retrieval
    with owner.lock if owner else nullcontext():
        if owner:
            owner._require_owner_available()
        with context.service.models.verification_io():
            with context.store.transaction() as c:
                prior = c.execute(
                    "SELECT digest,result FROM context09_commands WHERE id=?", (b["operation_id"],)
                ).fetchone()
                if prior:
                    if prior[0] != hashed:
                        raise ModelError("idempotency_conflict")
                    intent = decode(prior[1])
                    ended = c.execute(
                        "SELECT result FROM context09_commands WHERE kind='context15_delete_end' AND json_extract(result,'$.operation_id')=?",
                        (b["operation_id"],),
                    ).fetchone()
                    if ended:
                        return decode(ended[0])
                else:
                    row = c.execute(
                        "SELECT result FROM context09_commands WHERE id=? AND kind='context15_delete_preview' AND digest=?",
                        (b["preview_id"], b["preview_digest"]),
                    ).fetchone()
                    if not row:
                        raise ModelError("context_preview_missing")
                    plan = decode(row[0])
                    path, size = target_info(context, c, plan["kind"], plan["target"])
                    context.store._hit("context15_before_ref_check")
                    if references(c, plan["kind"], plan["target"]):
                        raise ModelError("context_references_active")
                    intent = dict(
                        schema_version=1,
                        operation_id=b["operation_id"],
                        kind=plan["kind"],
                        target=plan["target"],
                        state="deletion_committed_cleanup_pending",
                        preview_id=b["preview_id"],
                        preview_digest=b["preview_digest"],
                        physical_bytes=size,
                        source_files_affected=False,
                        source_grants_revoked=False,
                        task_created=False,
                        budget_refund=0,
                    )
                    # Tombstone commits BEFORE any file mutation. New consumers
                    # see an unavailable target, even after interruption/ENOSPC.
                    c.execute(
                        "INSERT INTO context09_commands VALUES(?,?,?,?)",
                        (b["operation_id"], "context15_delete", hashed, encode(intent)),
                    )
            if intent["kind"] == "component" and owner and digest(owner.descriptor) == intent["target"]:
                context.retrieval = None
            context.store._hit("context15_delete_committed_before_io")
            with context.store.transaction() as c:
                path, _ = target_info(context, c, intent["kind"], intent["target"], allow_deleted=True)
            if path.exists():
                if path.is_dir():
                    shutil.rmtree(path)
                else:
                    path.unlink()
            # A failed/unknown physical cleanup keeps the original same-key
            # pending receipt. Retrying never recreates a Task/refund/effect.
            result = {**intent, "state": "deleted", "physical_end": "owned_files_absent"}
            with context.store.transaction() as c:
                c.execute(
                    "INSERT INTO context09_commands VALUES(?,?,?,?)",
                    (new_id(), "context15_delete_end", hashed, encode(result)),
                )
            return result


def listing(context):
    with context.store.transaction() as c:
        indexes = [
            dict(kind="index", target=r["id"], deleted=deleted(c, "index", r["id"]))
            for r in c.execute("SELECT DISTINCT id FROM context09_corpora")
        ]
        components = [
            dict(
                kind="component",
                target=r["digest"],
                version=decode(r["body"])["version"],
                deleted=deleted(c, "component", r["digest"]),
            )
            for r in c.execute("SELECT digest,body FROM context09_components")
        ]
    return dict(indexes=indexes, components=components)


def resume(context, b):
    if set(b) != {"operation_id"}:
        raise ModelError("context_target_invalid")
    validate("personal_id", b["operation_id"])
    with context.store.transaction() as c:
        intent = c.execute(
            "SELECT result FROM context09_commands WHERE id=? AND kind='context15_delete'", (b["operation_id"],)
        ).fetchone()
        if not intent:
            raise ModelError("context_delete_intent_missing")
        intent = decode(intent[0])
    return remove(
        context,
        dict(operation_id=b["operation_id"], preview_id=intent["preview_id"], preview_digest=intent["preview_digest"]),
    )
