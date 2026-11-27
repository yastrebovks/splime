"""Daemon schema6: compact Personal dispatch identity survives Run retention."""

from __future__ import annotations
from typing import Any

MIGRATION = "20261102_personal_dispatch_v1"
STATEMENTS = [
    """CREATE TABLE personal_dispatch_inbox(scope TEXT NOT NULL, key TEXT NOT NULL, digest TEXT NOT NULL,
       document TEXT NOT NULL, run_id TEXT, receipt TEXT NOT NULL, accepted_epoch INTEGER NOT NULL,
       state TEXT NOT NULL, cancel_requested INTEGER NOT NULL DEFAULT 0, writer_token TEXT,
       writer_epoch INTEGER NOT NULL DEFAULT 0, supervisor_identity TEXT, child_identity TEXT,
       start_permitted INTEGER NOT NULL DEFAULT 0, outcome TEXT, observation TEXT, PRIMARY KEY(scope,key))""",
    """CREATE TRIGGER personal_dispatch_identity BEFORE UPDATE ON personal_dispatch_inbox
       WHEN NEW.scope!=OLD.scope OR NEW.key!=OLD.key OR NEW.digest!=OLD.digest OR NEW.document!=OLD.document
       OR NEW.receipt!=OLD.receipt OR NEW.accepted_epoch!=OLD.accepted_epoch
       OR (OLD.run_id IS NOT NULL AND NEW.run_id IS NOT OLD.run_id)
       OR (OLD.outcome IS NOT NULL AND NEW.outcome IS NOT OLD.outcome)
       BEGIN SELECT RAISE(ABORT,'immutable dispatch receipt'); END""",
    "CREATE TRIGGER keep_personal_dispatch BEFORE DELETE ON personal_dispatch_inbox BEGIN SELECT RAISE(ABORT,'dispatch tombstone'); END",
]


def migrate(storage: Any, fault: Any = lambda _: None) -> None:
    with storage._lock, storage._conn:
        storage._conn.execute("BEGIN IMMEDIATE")
        found = storage._conn.execute("SELECT 1 FROM schema_migrations WHERE id=?", (MIGRATION,)).fetchone()
        if found:
            if not storage._conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='personal_dispatch_inbox'"
            ).fetchone():
                raise RuntimeError("daemon_dispatch_schema_invalid")
            storage._conn.execute("PRAGMA user_version=6")
            return
        # Explicit transaction is required: sqlite3 does not implicitly begin on DDL.
        for sql in STATEMENTS:
            storage._conn.execute(sql)
            fault("daemon_dispatch_migration_statement")
        storage._conn.execute(
            "INSERT INTO schema_migrations VALUES(?,strftime('%Y-%m-%dT%H:%M:%fZ','now'))", (MIGRATION,)
        )
        fault("daemon_dispatch_migration_before_version")
        storage._conn.execute("PRAGMA user_version=6")
