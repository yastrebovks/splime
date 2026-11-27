"""Reference-aware deletion shares the existing ordinary Personal writer fence."""

from __future__ import annotations

from datetime import timedelta
import sqlite3
from typing import Any

from spl.daemon import host_file_io
from .database import decode, encode
from .model_catalog import ModelError
from .validation import digest, new_id, timestamp, utc_now, validate


def references(conn: sqlite3.Connection, installation: dict[str, Any]) -> list[dict[str, str]]:
    technical = decode(installation["technical"])
    bundle = installation["bundle"]
    # Context/settings variants have independent pins but share physical bytes.
    # Resolve every immutable identity through the existing technical ledger.
    hashes = {f["sha256"] for f in technical["files"]}
    aliases = [decode(r[0]) for r in conn.execute("SELECT body FROM model_technical")]
    aliases = [t for t in aliases if hashes.intersection(f["sha256"] for f in t["files"])]
    pins = {(t["identity"]["id"], t["identity"]["revision"]) for t in aliases}
    model_ids = {p[0] for p in pins}
    bundles = {t["bundle_sha256"] for t in aliases} | {bundle}
    refs: list[dict[str, str]] = []
    for row in conn.execute("SELECT * FROM model_byte_refs"):
        if row["bundle"] not in bundles:
            continue
        if row["expires_at"] is None or timestamp(row["expires_at"]) > timestamp(utc_now()):
            refs.append({"kind": row["kind"], "reference": row["reference"]})

    def matches(context: dict[str, Any]) -> bool:
        pin = context.get("model_pin")
        return bool(pin and (pin["id"], pin["revision"]) in pins)

    cutoff = timestamp(utc_now()) - timedelta(days=30)
    for row in conn.execute("SELECT t.*,c.body FROM tasks t JOIN contexts c ON c.digest=t.context_digest"):
        if not matches(decode(row["body"])):
            continue
        held = conn.execute("SELECT 1 FROM holds WHERE task_id=? AND resolved=0 LIMIT 1", (row["id"],)).fetchone()
        if (
            row["state"] not in {"succeeded", "failed", "cancelled", "expired"}
            or held
            or timestamp(row["created_at"]) >= cutoff
        ):
            refs.append({"kind": "task_or_retained_history", "reference": row["id"]})
    for row in conn.execute("SELECT * FROM operations WHERE status='pending' AND snapshot IS NOT NULL"):
        if matches(decode(row["snapshot"])["context"]):
            refs.append({"kind": "draft_pending_intent", "reference": row["key"]})
    for row in conn.execute(
        "SELECT v.body FROM schedules s JOIN schedule_versions v ON s.id=v.id AND s.revision=v.revision WHERE s.deleted=0"
    ):
        body = decode(row[0])
        if matches(body["context"]):
            refs.append({"kind": "schedule", "reference": body["id"]})
    for row in conn.execute(
        "SELECT m.body FROM metadata m WHERE m.kind='solution' AND m.revision=(SELECT max(n.revision) FROM metadata n WHERE n.kind=m.kind AND n.id=m.id)"
    ):
        body = decode(row[0])
        if body["state"] == "approved" and (bundles | hashes).intersection(body["dependency_digests"]):
            refs.append({"kind": "solution", "reference": body["id"]})
    for row in conn.execute(
        "SELECT m.body FROM metadata m JOIN metadata_current p ON p.kind=m.kind AND p.id=m.id AND p.revision=m.revision WHERE m.kind='policy'"
    ):
        body = decode(row[0])
        if body["state"] == "approved" and model_ids.intersection(body["model_refs"]):
            refs.append({"kind": "policy", "reference": body["id"]})
    for row in conn.execute(
        "SELECT o.id,p.body FROM model_download_operations o JOIN model_download_plans p ON p.id=o.plan_id WHERE o.state NOT IN('completed','failed','cancelled','rejected')"
    ):
        plan = decode(row["body"])
        if hashes.intersection(f["sha256"] for f in plan.get("entry", {}).get("technical", {}).get("files", [])):
            refs.append({"kind": "preparation_operation", "reference": row["id"]})
    return sorted(refs, key=lambda r: (r["kind"], r["reference"]))


def installation(conn: sqlite3.Connection, installation_id: str) -> dict[str, Any]:
    validate("personal_id", installation_id)
    row = conn.execute("SELECT * FROM model_installations WHERE id=?", (installation_id,)).fetchone()
    if not row or row["state"] == "deleted":
        raise ModelError("installation_missing")
    return dict(row)


def shared_hashes(conn: sqlite3.Connection, item: dict[str, Any]) -> set[str]:
    return {
        f["sha256"]
        for row in conn.execute(
            "SELECT technical FROM model_installations WHERE id<>? AND state!='deleted'", (item["id"],)
        )
        for f in decode(row[0])["files"]
    }


def preview(manager: Any, installation_id: str) -> dict[str, Any]:
    with manager.store.transaction() as conn:
        item = installation(conn, installation_id)
        refs = references(conn, item)
        shared = shared_hashes(conn, item)
        unique = {f["sha256"]: f["bytes"] for f in decode(item["technical"])["files"]}
        result = {
            "action": "delete_files",
            "schema_version": 1,
            "id": new_id(),
            "installation_id": installation_id,
            "bundle_sha256": item["bundle"],
            "technical_digest": digest(decode(item["technical"])),
            "references": refs,
            "reclaimable_bytes": sum(n for sha, n in unique.items() if sha not in shared),
            "shared_retained_bytes": sum(n for sha, n in unique.items() if sha in shared),
            "historical_retention_days": 30,
            "runtime_action": False,
            "authorizes_execution": False,
        }
        result["digest"] = digest(result)
        conn.execute("INSERT INTO model_download_plans VALUES(?,?,?)", (result["id"], result["digest"], encode(result)))
    return result


def replay(conn: sqlite3.Connection, command_id: str, hashed: str) -> dict[str, Any] | None:
    receipt = conn.execute("SELECT * FROM model_file_commands WHERE id=?", (command_id,)).fetchone()
    if receipt:
        if receipt["digest"] != hashed:
            raise ModelError("idempotency_conflict")
        return decode(receipt["result"])  # type: ignore[no-any-return]
    return None


def delete(manager: Any, command_id: str, plan_id: str, plan_digest: str) -> dict[str, Any]:
    validate("personal_id", command_id)
    validate("personal_id", plan_id)
    hashed = digest({"plan_id": plan_id, "digest": plan_digest})
    with manager.store.transaction() as conn:
        receipt = replay(conn, command_id, hashed)
        if receipt is not None:
            return receipt
        row = conn.execute(
            "SELECT body FROM model_download_plans WHERE id=? AND digest=?", (plan_id, plan_digest)
        ).fetchone()
        if not row:
            raise ModelError("plan_missing")
        plan = decode(row[0])
        if plan.get("action") != "delete_files":
            raise ModelError("plan_type_invalid")
    if not manager.file_lock.acquire(timeout=2):
        raise ModelError("model_files_busy")
    key = "model-delete:" + new_id()
    try:
        # The first lookup may precede a concurrent winner. Replays need no I/O
        # admission; the final writer below still makes the atomic decision.
        with manager.store.transaction() as conn:
            receipt = replay(conn, command_id, hashed)
            if receipt is not None:
                return receipt
        if not manager.guard.locked and not manager.guard.acquire():
            raise ModelError("model_files_busy")
        host_file_io.begin(manager.host, manager.guard, key, 0)
        try:
            with manager.store.transaction() as conn:
                receipt = replay(conn, command_id, hashed)
                if receipt is not None:
                    return receipt
                item = installation(conn, plan["installation_id"])
                if digest(decode(item["technical"])) != plan["technical_digest"]:
                    raise ModelError("plan_changed")
                manager.store._hit("model_delete_before_ref_check")
                if references(conn, item):
                    raise ModelError("model_references_active")
                # Current ordinary Task/Schedule/metadata writers cannot create
                # a new pin until after the final filesystem+DB boundary.
                shared = shared_hashes(conn, item)
                for artifact in decode(item["technical"])["files"]:
                    if artifact["sha256"] not in shared:
                        if conn.execute(
                            "SELECT 1 FROM model_transfers WHERE sha256=? AND io_key IS NOT NULL", (artifact["sha256"],)
                        ).fetchone():
                            raise ModelError("model_files_busy")
                        manager.files.unlink("bytes", artifact["sha256"])
                        conn.execute("UPDATE model_cache SET state='absent' WHERE sha256=?", (artifact["sha256"],))
                        conn.execute(
                            "UPDATE model_transfers SET state='paused',offset=0,validator=NULL,reason='cache_deleted' WHERE sha256=?",
                            (artifact["sha256"],),
                        )
                if not conn.execute(
                    "SELECT 1 FROM model_installations WHERE bundle=? AND id<>? AND state!='deleted'",
                    (item["bundle"], item["id"]),
                ).fetchone():
                    manager.files.unlink("bundles", item["bundle"])
                conn.execute("UPDATE model_installations SET state='deleted' WHERE id=?", (item["id"],))
                conn.execute(
                    "INSERT INTO model_file_tombstones VALUES(?,?,?) ON CONFLICT(bundle) DO NOTHING",
                    (item["bundle"], item["metadata"], utc_now()),
                )
                result = {
                    "schema_version": 1,
                    "command_id": command_id,
                    "installation_id": item["id"],
                    "state": "files_deleted",
                    "runtime_action": False,
                    "shared_bytes_retained": bool(shared),
                    "authorizes_execution": False,
                }
                conn.execute("INSERT INTO model_file_commands VALUES(?,?,?)", (command_id, hashed, encode(result)))
                manager.store._hit("model_delete_before_commit")
        finally:
            host_file_io.finish(manager.host, manager.guard, key, handles_closed=True)
        return result
    finally:
        manager.file_lock.release()


def retain(manager: Any, bundle: str, kind: str, reference: str, expires_at: str | None = None) -> None:
    """Trusted future consumers register byte roots, without granting execution."""
    if (
        kind not in {"runtime", "solution", "schedule", "policy", "rollback", "retention", "draft"}
        or not isinstance(reference, str)
        or not 1 <= len(reference) <= 200
    ):
        raise ModelError("reference_invalid")
    if expires_at is not None:
        timestamp(expires_at)
    with manager.store.transaction() as conn:
        if not conn.execute(
            "SELECT 1 FROM model_installations WHERE bundle=? AND state='verified'", (bundle,)
        ).fetchone():
            raise ModelError("installation_missing")
        conn.execute(
            "INSERT INTO model_byte_refs VALUES(?,?,?,?) ON CONFLICT(bundle,kind,reference) DO NOTHING",
            (bundle, kind, reference, expires_at),
        )
