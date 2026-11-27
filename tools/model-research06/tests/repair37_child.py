"""Owned live-FD fault child. Only parent-observed exit permits Host recovery."""

from pathlib import Path
import contextlib
import io
import json
import os
import socket
import sqlite3
import sys
from unittest.mock import patch


def main():
    mode, filename = sys.argv[1:]
    cfg = json.loads(Path(filename).read_bytes())
    if mode == "source":
        sys.path.insert(0, cfg["source"])
    sys.path.insert(0, str(Path(__file__).parent))
    from test_repair36 import synthetic
    from spl.daemon.host_resources import HostAuthority
    from splime_research06.fixture_tls import TLSFixtureOrigin
    from splime_research06.upstream_connector import FixtureConnector
    from splime_research06 import upstream, workspace, upstream_cli as cli
    from splime_research06.core import Refusal, encoded
    import spl.daemon.host_telemetry as telemetry

    def forbidden(*a, **kw):
        raise AssertionError("INVENTORY_FORBIDDEN")

    telemetry.inventory = forbidden

    def audit(event, args):
        if event == "socket.getaddrinfo":
            raise AssertionError("NO_DNS")
        if event == "socket.connect":
            assert args[1][0] == "127.0.0.1"

    sys.addaudithook(audit)
    origin = TLSFixtureOrigin(
        socket.socket(fileno=cfg["fd"]),
        cfg["nonce"],
        set(cfg["paths"]),
        hostname="research.test",
        ca_pem=cfg["ca"],
        leaf_sha256=cfg["leaf"],
        resolution=(("research.test", "127.0.0.1"),),
    )
    host = HostAuthority(Path(cfg["host"]), Path(cfg["home"]), sample=synthetic)
    r = upstream.ResearchRunner(
        Path(cfg["root"]), host, cfg["plan"], reopen=True, connector=FixtureConnector(origin)
    )
    fault = cfg["fault"]
    target = Path(cfg["report"]).parent
    first = r.readback()["results"]["payload-0"]
    real_open, real_close, real_read, real_write = os.open, os.close, os.read, os.write
    real_anchor, real_finish, real_parser = upstream.anchor, r._finish_attempt, r._run_parser
    in_target = in_finish = in_parser = False
    anchor_children, leaks, attempts = [], [], []
    injected = False
    primary_read = False
    parser_error = None
    publication_fd = None
    closing_work = False
    workspace_close = workspace.Workspace.close
    lock = target.parent / ".research06.lock"
    ctor_targets = {Path(cfg["report"]).stat().st_ino: 5, target.stat().st_ino: 11, lock.stat().st_ino: 9}

    def finish(granted):
        nonlocal in_finish
        in_finish = True
        try:
            return real_finish(granted)
        finally:
            in_finish = False

    def anchored(path):
        nonlocal in_target
        in_target = (path == target and (fault == "initial" or in_finish)) and fault not in (
            "constructor-diag",
            "publish-diag",
            "final-close",
        )
        try:
            return real_anchor(path)
        finally:
            in_target = False

    def opening(path, flags, *args, **kw):
        fd = real_open(path, flags, *args, **kw)
        if in_target and str(path) == target.name:
            anchor_children.append(fd)
        return fd

    def reading(fd, n):
        nonlocal primary_read
        if (
            fault == "constructor-diag"
            and in_parser
            and os.fstat(fd).st_ino == Path(cfg["report"]).stat().st_ino
        ):
            primary_read = True
            raise Refusal("PRIMARY_REPORT_READ")
        return real_read(fd, n)

    def writing(fd, data):
        nonlocal publication_fd
        if fault == "publish-diag" and in_parser:
            job = r.state["resources"]["payload-1"]["job"]
            path = r.root / "output" / job / "manifest.tmp"
            if path.exists() and os.fstat(fd).st_ino == path.stat().st_ino:
                publication_fd = fd
                raise OSError(28, "primary ENOSPC publication")
        return real_write(fd, data)

    def closing(fd):
        nonlocal injected
        ino = os.fstat(fd).st_ino
        attempts.append(dict(fd=fd, inode=ino, target=in_target, final=in_finish))
        if in_target and anchor_children and not injected and fd != anchor_children[-1]:
            injected = True
            leaks.append(fd)
            raise OSError(5, "anchor parent close")
        if fault == "final-cleanup" and in_target and injected and fd == anchor_children[-1]:
            leaks.append(fd)
            raise OSError(11, "anchor child cleanup")
        if fault == "constructor-diag" and in_parser and primary_read and ino in ctor_targets:
            leaks.append(fd)
            raise OSError(ctor_targets[ino], "independent constructor close")
        if fault == "publish-diag" and fd == publication_fd:
            leaks.append(fd)
            raise OSError(5, "publication close")
        if fault == "final-close" and closing_work:
            leaks.append(fd)
            raise OSError(5, "final workspace close")
        return real_close(fd)

    def parser(*a, **kw):
        nonlocal in_parser, parser_error
        in_parser = True
        try:
            return real_parser(*a, **kw)
        except BaseException as error:
            parser_error = error
            raise
        finally:
            in_parser = False

    def close_work(work):
        nonlocal closing_work
        closing_work = True
        try:
            return workspace_close(work)
        finally:
            closing_work = False

    # Actual SQLite pre-COMMIT/lost-ACK, only at pending census persistence.
    db = r.session.db
    persist_faulted = False

    class DB:
        def __getattr__(self, name):
            return getattr(db, name)

        def execute(self, sql, *a):
            nonlocal persist_faulted
            if (
                fault == "final-precommit"
                and r.pending_census is not None
                and sql.startswith("UPDATE runner")
                and not persist_faulted
            ):
                persist_faulted = True
                raise sqlite3.OperationalError("owned pre-COMMIT census fault")
            return db.execute(sql, *a)

        def commit(self):
            nonlocal persist_faulted
            value = db.commit()
            if fault == "final-ack" and r.pending_census is not None and not persist_faulted:
                persist_faulted = True
                raise OSError(5, "owned post-COMMIT lost ACK")
            return value

    r.session.db = DB()
    if fault == "cancel-final":
        r.event = lambda name: r.cancel() if name == "before-read" else None
    persistence = None
    with (
        patch.object(upstream, "anchor", anchored),
        patch.object(r, "_finish_attempt", finish),
        patch.object(r, "_run_parser", parser),
        patch.object(workspace.Workspace, "close", close_work),
        patch("os.open", opening),
        patch("os.read", reading),
        patch("os.write", writing),
        patch("os.close", closing),
    ):
        try:
            after = r.perform("body", "payload-1", cfg["grant"])
        except (OSError, sqlite3.Error) as error:
            assert r.pending_census is not None
            persistence = dict(type=type(error).__name__, intended=json.loads(encoded(r.pending_census)))
            try:
                r.readback()
            except Refusal as pending:
                assert pending.code == "RUNNER_ACCOUNTING_PERSISTENCE_PENDING"
            else:
                raise AssertionError("pending census exposed as durable")
    if persistence is not None:
        try:
            r.settle()
        except Refusal as error:
            assert error.code == "RUNNER_PHYSICAL_END_UNKNOWN"
        else:
            raise AssertionError("persistence retry must not prove FD end")
        after = r.readback()
        assert after["accounting_failure"] == persistence["intended"]["accounting_failure"]
        assert after["primary_failure"] == persistence["intended"]["primary_failure"]
    assert leaks and all(os.fstat(fd) for fd in leaks)
    assert after["physical"][-1]["state"] == "physical-end-unknown"
    assert after["results"]["payload-0"] == first and r.parse_end_unknown
    if fault in ("final", "final-cleanup", "final-precommit", "final-ack"):
        assert all(x is not None and x["status"] == "OBSERVED" for x in after["results"].values()), after
        assert after["accounting_failure"]["phase"] == "final_census"
    if fault == "constructor-diag":
        assert after["primary_failure"]["code"] == "PRIMARY_REPORT_READ"
        assert [x["errno"] for x in after["primary_failure"]["cleanup_failures"]] == [5, 11, 9]
    if fault == "publish-diag":
        assert after["primary_failure"]["errno"] == 28
        assert [x["errno"] for x in after["primary_failure"]["cleanup_failures"]] == [5]
        assert json.loads(after["primary_failure"]["diagnostic"]["detail"])["primary_errno"] == 28
    # A fresh successful census/private inspection cannot clear sticky end facts.
    census = r._disk()
    assert census and r.parse_end_unknown
    r._finish_attempt(True)
    after = r.readback()
    refused = {}
    for name, call in (
        ("perform", lambda: r.perform("replay")),
        ("replay", r.replay),
        ("resume", r.resume),
        ("settle", r.settle),
        ("close", r.close),
    ):
        try:
            call()
        except Refusal as error:
            refused[name] = error.code
        else:
            raise AssertionError(name + " discarded unknown")
    assert after["physical"] == r.readback()["physical"]
    with host.transaction() as connection:
        host_rows = [dict(x) for x in connection.execute("SELECT * FROM file_io")]
    assert host_rows[-1]["state"] != "ended"
    if fault == "cancel-final":
        assert after["cancel_ack"] and after["primary_failure"]["code"] == "CANCELLED"
    proof = dict(
        fault=fault,
        after=after,
        live_fds=[dict(fd=fd, inode=os.fstat(fd).st_ino) for fd in leaks],
        attempts=attempts,
        children=anchor_children,
        refused=refused,
        host_rows=host_rows,
        persistence=persistence,
        post_error_census=census,
        inventory=0,
        external=0,
    )

    # Controlled fixture construction seams only: actual existing ResearchRunner
    # and real main/receipt4 consumer, no public grants/network/capacity sampling.
    planfile = Path(cfg["proof"]).with_name("cli-plan.json")
    planfile.write_bytes(encoded(r.plan))
    real_checked = cli.checked_plan

    def checked(value):
        return dict(real_checked(value), scope="future-real")

    def current_runner(*a, **kw):
        return r

    def current_host(*a, **kw):
        return host

    argv = [
        "readback",
        "--plan",
        str(planfile),
        "--root",
        str(r.root),
        "--host",
        cfg["host"],
        "--home",
        cfg["home"],
        "--receipt",
        str(Path(cfg["proof"]).with_name("cli-receipt.json")),
    ]
    stdout = io.StringIO()
    with (
        patch.object(cli, "checked_plan", checked),
        patch.object(upstream, "ResearchRunner", current_runner),
        patch("spl.daemon.host_resources.HostAuthority", current_host),
        contextlib.redirect_stdout(stdout),
    ):
        code = cli.main(argv)
    consumer = json.loads(stdout.getvalue())
    assert code == 2 and consumer["result"]["primary_failure"] == after["primary_failure"]
    assert consumer["receipt_saved"] and consumer["status"] == "ERROR"
    canonical = json.loads(Path(argv[-1]).read_bytes())
    assert (
        canonical["status"] == "UNACKNOWLEDGED"
        and canonical["exit_code"] is None
        and not canonical["receipt_saved"]
    )
    proof["CLI"] = dict(
        exit=code,
        stdout=consumer,
        canonical=canonical,
        argv=argv,
        seam="Only fixture scope/constructor selection; actual Runner state and real receipt publication",
    )
    if parser_error is not None and getattr(parser_error, "cleanup_failures", None):

        def failed_constructor(*a, **kw):
            raise parser_error

        argv[-1] = str(Path(cfg["proof"]).with_name("cli-primary-receipt.json"))
        stdout = io.StringIO()
        with (
            patch.object(cli, "checked_plan", checked),
            patch.object(upstream, "ResearchRunner", failed_constructor),
            patch("spl.daemon.host_resources.HostAuthority", current_host),
            contextlib.redirect_stdout(stdout),
        ):
            code = cli.main(argv)
        primary_cli = json.loads(stdout.getvalue())
        primary = next(x for x in primary_cli["errors"] if x["phase"] == "primary")
        detail = json.loads(primary["diagnostic"]["detail"])
        assert len(detail["cleanup_failures"]) == len(parser_error.cleanup_failures)
        proof["CLI_primary"] = primary_cli
    proof["origins"] = {
        n: str(Path(m.__file__).resolve())
        for n, m in sys.modules.copy().items()
        if n.startswith(("splime_research06", "spl.")) and getattr(m, "__file__", None)
    }
    if mode == "source":
        assert all(
            Path(p).is_relative_to(cfg["source"])
            for n, p in proof["origins"].items()
            if n.startswith("splime_research06")
        )
    else:
        assert all("/site-packages/" in p for p in proof["origins"].values())
    Path(cfg["proof"]).write_bytes(encoded(proof))
    os._exit(73)  # OS closes unknown descriptors. Parent wait is the end proof.


if __name__ == "__main__":
    main()
