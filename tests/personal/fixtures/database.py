"""Construct historical SQL schemas in disposable test directories."""
import sqlite3
from pathlib import Path

from spl.personal import migrations


def legacy_database(home: Path, ids: tuple[str, str, str], version: int) -> None:
    home.mkdir(mode=0o700)
    database = home / "personal.sqlite3"
    with sqlite3.connect(database) as conn:
        for statement in migrations.STATEMENTS:
            conn.execute(statement)
        conn.execute("INSERT INTO identity VALUES(?,?,?)", ids)
        for prior in range(1, version):
            for statement in getattr(migrations, f"UPGRADE_{prior}_TO_{prior + 1}"):
                conn.execute(statement)
        conn.execute(f"PRAGMA user_version={version}")
    database.chmod(0o600)


def historical_schema(conn, version: int) -> None:
    """Remove later DDL from a disposable fixture while retaining old rows."""
    with sqlite3.connect(":memory:") as old:
        for statement in migrations.STATEMENTS:
            old.execute(statement)
        for prior in range(1, version):
            for statement in getattr(migrations, f"UPGRADE_{prior}_TO_{prior + 1}"):
                old.execute(statement)
        expected = {(kind, name) for kind, name in old.execute(
            "SELECT type,name FROM sqlite_master WHERE sql IS NOT NULL"
        )}
    objects = conn.execute(
        "SELECT type,name FROM sqlite_master WHERE sql IS NOT NULL ORDER BY rowid DESC"
    ).fetchall()
    for kind in ("trigger", "index", "view", "table"):
        for actual_kind, name in objects:
            if actual_kind == kind and (kind, name) not in expected:
                conn.execute(f'DROP {kind} "{name}"')
    conn.execute(f"PRAGMA user_version={version}")
