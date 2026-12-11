"""Read-only SQLite integrity and all-application-table row-count comparison."""

from pathlib import Path
import json
import sqlite3
import sys


def inspect(path):
    with sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("Database integrity check failed")
        if db.execute("PRAGMA foreign_key_check").fetchall():
            raise ValueError("Database foreign key check failed")
        tables = [
            x[0]
            for x in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        return {
            name: db.execute('SELECT count(*) FROM "' + name.replace('"', '""') + '"').fetchone()[0] for name in tables
        }


def main():
    if len(sys.argv) != 3:
        raise SystemExit("Usage: verify-database.py SOURCE.sqlite3 RESTORED.sqlite3")
    source, restored = map(inspect, sys.argv[1:])
    if source != restored:
        raise ValueError("Backup restore row counts differ")
    print(
        json.dumps({"matched": True, "integrity_check": "ok", "foreign_key_violations": 0, "tables": source}, indent=2)
    )


if __name__ == "__main__":
    main()
