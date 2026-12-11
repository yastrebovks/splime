#!/usr/bin/env python3
"""R1 data fixture -> canonical versioned Functions, through public routes."""

import json
from pathlib import Path
import sqlite3
from support import APIError, Personal, main, operation

FIXTURE = Path(__file__).with_name("fixtures") / "r1-function.json"


def seed_r1(app, old):
    from spl.personal.validation import digest

    with sqlite3.connect(app.home / "personal.sqlite3") as db:
        db.execute("CREATE TABLE IF NOT EXISTS python_solutions(id TEXT PRIMARY KEY, body TEXT NOT NULL)")
        db.execute(
            "CREATE TABLE IF NOT EXISTS python_operations(id TEXT PRIMARY KEY, digest TEXT NOT NULL, entity TEXT NOT NULL)"
        )
        db.execute("INSERT INTO python_solutions VALUES(?,?)", (old["solution"]["id"], json.dumps(old["solution"])))
        db.execute("INSERT INTO python_tasks VALUES(?,?)", (old["task"]["id"], json.dumps(old["task"])))
        db.execute(
            "INSERT INTO python_operations VALUES(?,?,?)",
            (old["run_operation"], digest(old["run_request"]), old["task"]["id"]),
        )


def legacy_tables(app):
    with sqlite3.connect(app.home / "personal.sqlite3") as db:
        return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")} & {
            "python_solutions",
            "python_operations",
        }


def refused(call, status):
    try:
        call()
    except APIError as exc:
        assert exc.status == status, exc
    else:
        raise AssertionError("Unauthorized/stale operation was accepted")


def check():
    old = json.loads(FIXTURE.read_text())
    with Personal() as app:
        app.stop()
        # A frozen public R1 record is data, not a call into new implementation.
        # Seed only the three old tables; no source imports or effects on upgrade.
        seed_r1(app, old)
        app.start()
        migrated = app.request("/functions/" + old["solution"]["id"])
        assert migrated["kind"] == "Function" and migrated["state"] == "approved"
        assert migrated["source"] == old["solution"]["source"]
        assert migrated["source_digest"] == old["solution"]["source_digest"]
        assert migrated["function_ref"]["object_id"] and migrated["function_ref"]["version_id"]
        export = app.request("/functions/" + migrated["id"] + "/export")
        assert export["kind"] == "Function" and export["entrypoint"] == old["solution"]["entrypoint"]
        assert export["function_ref"] == migrated["function_ref"] and "yaml" in export
        assert app.request("/python/tasks/" + old["task"]["id"])["result"] == 42
        app.setup()
        prior = app.run(old["solution"], {}, key=old["run_operation"])
        assert prior["id"] == old["task"]["id"], "Migration replayed an accepted effect"
        backup = app.request("/functions/migration")
        assert backup["state"] == "complete" and backup["backup"]["solutions"] == 1
        assert backup["backup"]["tasks"] == 1 and backup["backup"]["operations"] == 1
        manifest = json.loads((app.home / backup["backup"]["path"]).read_text())
        assert manifest["solutions"][0] == old["solution"] and manifest["tasks"][0] == old["task"]
        assert not legacy_tables(app), "Verified R1 projections were not retired"
        request = {
            k: old["solution"][k] for k in ["source", "filename", "entrypoint", "name", "dependencies", "provenance"]
        }
        request.update(
            operation_id=operation(), source="def migrated_increment(value: int = 41) -> int:\n    return value + 2\n"
        )
        fresh = app.request("/functions/" + migrated["id"] + "/versions", request)
        assert fresh["function_ref"]["object_id"] == migrated["function_ref"]["object_id"]
        assert fresh["function_ref"]["version_id"] != migrated["function_ref"]["version_id"]
        assert fresh["state"] == "draft", "Approval transferred to a changed execution tuple"
        heads = app.request("/functions")
        selected = next(s for s in heads if s["function_id"] == migrated["function_id"])
        assert selected["id"] == migrated["id"], "A draft hid the latest approved Function"
        assert selected["pending_version"]["id"] == fresh["id"] and selected["pending_version"]["version"] == 2
        assert app.request("/python/mcp/tools")[0]["solution_id"] == selected["id"]
        refused(lambda: app.run(fresh, {}), 403)
        app.approve(fresh)
        assert app.finish(app.run(fresh, {}))["result"] == 43
        assert app.finish(app.run(migrated, {}))["result"] == 42, "Pinned old version drifted to latest"
        versions = app.request("/functions/" + migrated["id"] + "/versions")
        assert len(versions) == 2
        app.stop()
        app.start()
        assert app.request("/functions/" + migrated["id"] + "?version=latest")["function_ref"] == fresh["function_ref"]
        assert len(app.request("/python/tasks")) == 3
        assert app.request("/python/solutions/" + migrated["id"])["function_ref"] == migrated["function_ref"]
        revoked = app.request(
            "/functions/" + fresh["id"] + "/revoke",
            {"operation_id": operation(), "source_digest": fresh["source_digest"]},
        )
        assert revoked["state"] == "revoked"
        refused(lambda: app.run(fresh, {}), 403)

    broken = json.loads(FIXTURE.read_text())
    broken["solution"]["source_digest"] = "0" * 64
    with Personal() as app:
        app.stop()
        seed_r1(app, broken)
        app.start()
        report = app.request("/functions/migration")
        assert report["state"] == "blocked" and report["reason"]
        assert report["blocked_ids"] == [broken["solution"]["id"]]
        assert legacy_tables(app) == {"python_solutions", "python_operations"}
        assert app.request("/functions/" + broken["solution"]["id"])["state"] == "migration_pending"
    with Personal() as app:
        app.stop()
        seed_r1(app, old)
        row_id = old["solution"]["id"]
        mismatched = {**old["solution"], "id": old["task"]["id"]}
        with sqlite3.connect(app.home / "personal.sqlite3") as db:
            db.execute("UPDATE python_solutions SET body=? WHERE id=?", (json.dumps(mismatched), row_id))
        app.start()
        report = app.request("/functions/migration")
        assert report["state"] == "blocked" and row_id in report["blocked_ids"], "A row/body ID mismatch was retired"
        assert legacy_tables(app) == {"python_solutions", "python_operations"}
        read = app.request("/functions/" + row_id)
        assert read["id"] == row_id and read["state"] == "migration_pending"
        snapshot = json.loads((app.home / report["backup"]["path"]).read_text())
        assert snapshot["row_ids"]["solutions"] == [row_id]


if __name__ == "__main__":
    main(13, check)
