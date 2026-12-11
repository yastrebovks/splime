"""Wheel-only N-1 HTTP/daemon/worker and SQLite rollback acceptance.

Only disposable loopback services and synthetic fixture rows are used. Invoke
with --old-python and --new-python; neither interpreter may be editable.
"""

from pathlib import Path
import argparse
import importlib.metadata
import json
import os
import signal
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "qa/golden"))
from cluster_support import Services, http, port


def wait(read, predicate, seconds=30):
    deadline = time.monotonic() + seconds
    while True:
        value = read()
        if predicate(value):
            return value
        assert time.monotonic() < deadline, value
        time.sleep(0.05)


def increment(value: int) -> int:
    return value + 1


def pause(seconds: int) -> int:
    import time

    time.sleep(seconds)
    return seconds


def client(args):
    import spl
    from spl import SPLClient

    assert "site-packages" in str(spl.__file__), spl.__file__

    class Cluster(Services):
        def central(self):
            home = self.root / "server"
            command = [args.server_python, "-m", "daemon_server"]
            subprocess.run(command + ["init-db", "--home", str(home)], check=True, capture_output=True)
            result = subprocess.run(
                command
                + [
                    "bootstrap-admin",
                    "--home",
                    str(home),
                    "--user",
                    "qa-owner",
                    "--email",
                    "qa@example.invalid",
                    "--display-name",
                    "QA Owner",
                    "--session-minutes",
                    "60",
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            self.token = json.loads(result.stdout)["token"]["token"]
            p = port()
            self.server = f"http://127.0.0.1:{p}"
            log = (self.root / "server.log").open("wb")
            self.logs.append(log)
            proc = subprocess.Popen(
                command + ["serve", "--development", "--host", "127.0.0.1", "--port", str(p), "--home", str(home)],
                stdout=log,
                stderr=subprocess.STDOUT,
                env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
                start_new_session=True,
            )
            self.children.append(proc)

            def ready():
                from urllib.error import URLError

                try:
                    return http(self.server + "/health") is not None
                except URLError:
                    return False

            self.ready(ready, proc)

    with Cluster() as cluster:
        cluster.central()
        # Exercise the actual one-use sign-in exchange, not merely auth headers.
        exchange = http(cluster.server + "/auth/bootstrap-session", None, {"token": cluster.token}, "POST")
        cluster.token = exchange["token"]["token"]
        assert http(cluster.server + "/whoami", cluster.token)
        author = cluster.connected("author")
        worker = cluster.connected("worker")
        author.library.create("compat", display_name="Compatibility", visibility="private")
        author.library.update("compat", description="Release N-1 acceptance")
        assert author.library.get("compat")["description"] == "Release N-1 acceptance"
        assert any(x["slug"] == "compat" for x in author.library.list())
        author.publish(increment, name="compat_local")
        author.publish(increment, name="compat_increment", library="compat")
        local = author.call("compat_local", kwargs={"value": 40}, timeout_seconds=60, progress=False)
        assert local.output == 41
        remote = worker.submit(
            "compat_increment", library="compat", target_machine="worker", kwargs={"value": 41}, timeout_seconds=60
        )
        state = remote.wait(timeout_seconds=60, progress=False)
        assert state["status"] == "succeeded", state
        assert remote.collect(progress=False).output == 42
        from spl.server_client import SPLServerClient

        central = SPLServerClient(cluster.token, base_url=cluster.server)
        assert any(x["id"] == remote.id for x in central.runs())
        author.publish(pause, name="compat_pause", library="compat")
        # Published 0.4.13 registration returns before its asynchronous sync.
        wait(
            lambda: central.objects(library="compat"), lambda objects: any(x["name"] == "compat_pause" for x in objects)
        )
        server_version = http(cluster.server + "/version")["declared"]["version"]
        version_guard = "not required for legacy flows"
        if importlib.metadata.version("splime") == "0.6.0" and server_version == "0.4.13":
            from spl.server_client import ServerClientError
            from spl.daemon_client import ClientError

            running = worker.submit(
                "compat_pause", library="compat", target_machine="worker", kwargs={"seconds": 5}, timeout_seconds=60
            )
            wait(running.refresh, lambda r: r["status"] == "running")
            for cancel, error_type in [
                (lambda: central.cancel_run(running.id), ServerClientError),
                (lambda: worker.cancel(running), ClientError),
            ]:
                try:
                    cancel()
                except error_type as exc:
                    assert "requires spl-server 0.6.0 or newer" in str(exc), str(exc)
                else:
                    raise AssertionError("Old server falsely accepted running-worker cancellation")
            assert running.wait(timeout_seconds=30, progress=False)["status"] == "succeeded"
            version_guard = "PASS: direct SDK and daemon name spl-server >=0.6.0; no false cancellation"
        # Queued cancellation is the historical contract supported by 0.4.13.
        worker_process = cluster.children[-1]
        os.kill(worker_process.pid, signal.SIGTERM)
        worker_process.wait(timeout=10)
        queued = author.submit(
            "compat_pause", library="compat", target_machine="worker", kwargs={"seconds": 1}, timeout_seconds=60
        )
        assert queued.status == "queued", queued.state
        assert central.cancel_run(queued.id)["status"] == "cancelled"
        assert queued.refresh()["status"] == "cancelled"
        sync = wait(author.sync_status, lambda s: not s.get("pending_events", 0), seconds=30)
        rows = http(cluster.server + "/machines", cluster.token)
        assert rows
        snapshot = wait(
            lambda: http(cluster.server + "/machines/author/library-snapshots/latest", cluster.token),
            lambda s: s["item_count"] >= 3,
        )
        result = dict(
            client=importlib.metadata.version("splime"),
            server=server_version,
            version_guard=version_guard,
            flows=[
                "auth/session",
                "library create/update/list",
                "publish",
                "daemon run",
                "worker run/result/status",
                "queued cancellation old path",
                "catalogue sync",
            ],
            catalogue_sync=sync,
            passed=True,
        )
        result["catalogue_items"] = snapshot["item_count"]
        # Persist facts only: sync status is reduced to non-secret counters.
        result["catalogue_sync"] = {
            k: v for k, v in sync.items() if k in {"pending_events", "last_sync_at", "state", "status", "last_error"}
        }
        args.output.write_text(json.dumps(result, indent=2) + "\n")


def snapshot(path):
    with sqlite3.connect(path) as db:
        tables = ["users", "libraries", "objects", "object_versions", "remote_runs", "machines", "machine_connections"]
        return {table: db.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0] for table in tables}


def migration(args):
    with tempfile.TemporaryDirectory(prefix="splime-release-migration-") as temporary:
        root = Path(temporary)
        home = root / "database"
        home.mkdir()
        database = home / "daemon_server.sqlite3"
        fixture = args.migration_fixture
        with sqlite3.connect(database) as db:
            db.executescript(fixture.read_text())
        old = [args.old_python, "-m", "daemon_server"]
        new = [args.new_python, "-m", "daemon_server"]

        def run(cmd, *tail):
            result = subprocess.run(cmd + list(tail), capture_output=True, text=True)
            assert result.returncode == 0, result.stderr
            return result

        run(old, "migrate", "--home", str(home), "--apply")
        # Expand genuine production-schema rows; retain all original fixtures.
        # No schema, migration receipt, or constraint is fabricated by the test.
        with sqlite3.connect(database) as db:
            db.row_factory = sqlite3.Row
            row = dict(db.execute("SELECT * FROM remote_runs LIMIT 1").fetchone())
            columns = list(row)
            sql = (
                "INSERT INTO remote_runs ("
                + ",".join('"' + c + '"' for c in columns)
                + ") VALUES ("
                + ",".join("?" for c in columns)
                + ")"
            )
            for index in range(1000):
                value = dict(
                    row,
                    id=f"release-fixture-{index}",
                    status="running" if index == 0 else "queued" if index == 1 else "succeeded",
                )
                if index < 2:
                    for c in ("finished_at", "result_json", "error"):
                        if c in value:
                            value[c] = None
                db.execute(sql, [value[c] for c in columns])
        old_status = json.loads(run(old, "migrate", "--home", str(home), "--check").stdout)
        assert old_status["before_version"] == old_status["target_version"] == 49, old_status
        before = snapshot(database)
        assert all(before[k] for k in ["users", "libraries", "objects", "object_versions", "remote_runs"])
        with sqlite3.connect(database) as db:
            states = dict(db.execute("SELECT status,count(*) FROM remote_runs GROUP BY status"))
        assert states.get("running", 0) and states.get("succeeded", 0), states
        backup = root / "before.sqlite3"
        with sqlite3.connect(database) as src, sqlite3.connect(backup) as dst:
            src.backup(dst)
        dry = json.loads(run(new, "migrate", "--home", str(home), "--check").stdout)
        assert dry["before_version"] == 49 and dry["target_version"] == 54
        start = time.monotonic()
        forward = json.loads(run(new, "migrate", "--home", str(home), "--apply").stdout)
        seconds = time.monotonic() - start
        assert forward["applied"] == [50, 51, 52, 53, 54], forward
        assert snapshot(database) == before
        again = json.loads(run(new, "migrate", "--home", str(home), "--apply").stdout)
        assert again["applied"] == [], again
        old_on_new = subprocess.run(old + ["init-db", "--home", str(home)], capture_output=True, text=True)
        assert old_on_new.returncode != 0 and "newer than this server" in old_on_new.stderr, old_on_new.stderr
        restore = root / "restore"
        restore.mkdir()
        with sqlite3.connect(database) as src, sqlite3.connect(restore / database.name) as dst:
            src.backup(dst)
        run(new, "restore-db", "--home", str(restore), "--backup", str(backup), "--service-stopped")
        run(old, "init-db", "--home", str(restore))
        assert snapshot(restore / database.name) == before
        with sqlite3.connect(database) as db:
            assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        args.output.write_text(
            json.dumps(
                dict(
                    passed=True,
                    before_schema=49,
                    target_schema=54,
                    counts=before,
                    run_states=states,
                    bytes=backup.stat().st_size,
                    migration_seconds=seconds,
                    forward=forward,
                    idempotent=True,
                    old_server_on_54="REFUSED",
                    rollback="Verified restore of schema-49 backup required",
                ),
                indent=2,
            )
            + "\n"
        )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--old-python", required=True)
    p.add_argument("--new-python", required=True)
    p.add_argument("--server-python")
    p.add_argument(
        "--migration-fixture",
        type=Path,
        required=True,
        help="Explicit production-schema fixture from the server checkout",
    )
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--worker", choices=["client", "migration"])
    args = p.parse_args()
    if args.worker:
        return {"client": client, "migration": migration}[args.worker](args)
    args.output.mkdir(parents=True, exist_ok=True)
    for name, client_python, server_python in [
        ("old-new", args.old_python, args.new_python),
        ("new-old", args.new_python, args.old_python),
        ("new-new", args.new_python, args.new_python),
    ]:
        subprocess.run(
            [
                client_python,
                "-B",
                str(Path(__file__).resolve()),
                "--worker",
                "client",
                "--old-python",
                args.old_python,
                "--new-python",
                args.new_python,
                "--server-python",
                server_python,
                "--migration-fixture",
                str(args.migration_fixture),
                "--output",
                str(args.output / (name + ".json")),
            ],
            check=True,
        )
        print(name + " PASS", flush=True)
    subprocess.run(
        [
            args.new_python,
            "-B",
            str(Path(__file__).resolve()),
            "--worker",
            "migration",
            "--old-python",
            args.old_python,
            "--new-python",
            args.new_python,
            "--migration-fixture",
            str(args.migration_fixture),
            "--output",
            str(args.output / "migration.json"),
        ],
        check=True,
    )
    print("schema migration/rollback PASS", flush=True)


if __name__ == "__main__":
    main()
