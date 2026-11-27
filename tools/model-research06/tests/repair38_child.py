"""Own active owner; real pin/SQLite/Host/CLI paths, synthetic capacity only."""

from pathlib import Path
import contextlib
import hashlib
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
        sys.path[:0] = [cfg["source"], cfg["sdk_source"]]
    sys.path.insert(0, str(Path(__file__).parent))
    from test_repair36 import synthetic
    from spl.daemon.host_resources import HostAuthority
    import spl.daemon.host_telemetry as telemetry
    from splime_research06 import upstream, workspace, upstream_cli as cli
    from splime_research06.core import Refusal, encoded
    from splime_research06.fixture_tls import TLSFixtureOrigin
    from splime_research06.upstream_connector import FixtureConnector

    def forbidden(*a, **kw):
        raise AssertionError("NO_CAPACITY_INVENTORY")

    telemetry.inventory = telemetry.sample = forbidden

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
    before = r.readback()
    stage, variant = cfg["stage"], cfg["variant"]
    ro, rr, rc = os.open, os.read, os.close
    realpin, realparser, realworkclose = upstream.stream_pin, r._run_parser, workspace.Workspace.close
    flag = dict(pin=False, parser=False, final=False)
    pinfd = None
    leaks = []
    pin_errors = []
    parser_errors = []
    denied = []
    parser_calls = []
    attempts = []

    def auth(op, table, column, db, trigger):
        wanted = "runner" if stage == "bind" else "stage_policy"
        if op == sqlite3.SQLITE_UPDATE and table == wanted and variant in ("db", "both") and not denied:
            denied.append(dict(operation=op, table=table, column=column))
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    def parser(*a, **kw):
        flag["parser"] = True
        parser_calls.append(a[0]["id"])
        if stage in ("bind", "publication"):
            r.db.set_authorizer(auth)
        try:
            return realparser(*a, **kw)
        except BaseException as e:
            parser_errors.append(e)
            raise
        finally:
            r.db.set_authorizer(None)
            flag["parser"] = False

    def pin(path, *a, **kw):
        selected = (
            stage == "pin"
            or stage == "retained-input"
            or stage in ("publication-member", "retained-member")
            and Path(path).name.startswith("member-")
        )
        flag["pin"] = selected
        if selected and variant in ("cancel", "cancel-both"):
            r.cancel()
        try:
            return realpin(path, *a, **kw)
        except BaseException as e:
            pin_errors.append(e)
            raise
        finally:
            flag["pin"] = False

    def opening(path, flags, *a, **kw):
        nonlocal pinfd
        if flag["pin"] and variant == "open":
            raise OSError(2, "own proven no-start")
        fd = ro(path, flags, *a, **kw)
        if flag["pin"]:
            pinfd = fd
        return fd

    def reading(fd, n):
        if flag["pin"] and fd == pinfd:
            if variant in ("primary", "both"):
                return b""
            if variant in ("io", "io-both"):
                raise OSError(5, "own primary read fault")
        return rr(fd, n)

    def closing(fd):
        pinfail = flag["pin"] and fd == pinfd and variant in ("close", "both", "cancel-both", "io-both")
        dbfail = stage in ("bind", "publication") and (
            variant == "close"
            and flag["final"]
            or variant == "both"
            and (stage == "bind" and denied and flag["parser"] or stage == "publication" and flag["final"])
        )
        if pinfail or dbfail:
            attempts.append(fd)
            leaks.append(fd)
            raise OSError(5, "own owned handle close failure")
        return rc(fd)

    def workclose(w):
        flag["final"] = True
        try:
            return realworkclose(w)
        finally:
            flag["final"] = False

    with (
        patch.object(upstream, "stream_pin", pin),
        patch.object(r, "_run_parser", parser),
        patch.object(workspace.Workspace, "close", workclose),
        patch("os.open", opening),
        patch("os.read", reading),
        patch("os.close", closing),
    ):
        after = (
            r.replay() if stage.startswith("retained-") else r.perform("body", cfg["resource"], cfg["grant"])
        )
    expected_unknown = bool(leaks)
    assert r.parse_end_unknown == expected_unknown, (stage, variant, after)
    assert after["physical"][-1]["state"] == ("physical-end-unknown" if expected_unknown else "ended")
    for fd in leaks:
        os.fstat(fd)
    assert len(set(leaks)) == len(leaks), attempts
    for key, value in before["results"].items():
        if value is not None:
            assert after["results"][key] == value
    if stage in ("bind", "publication") and variant in ("db", "both"):
        assert (
            len(denied) == 1
            and len(parser_errors) == 1
            and isinstance(parser_errors[0], sqlite3.DatabaseError)
        )
        error = parser_errors[0]
        assert (
            after["primary_failure"]["type"] == "DatabaseError"
            and after["primary_failure"]["code"] == "DATABASEERROR"
        )
        assert len(getattr(error, "cleanup_failures", [])) == (3 if variant == "both" else 0)
        assert len(after["primary_failure"].get("cleanup_failures", [])) == (3 if variant == "both" else 0)
        if variant == "both":
            detail = json.loads(after["primary_failure"]["diagnostic"]["detail"])
            assert detail["primary_type"] == "DatabaseError" and len(detail["cleanup_failures"]) == 3
    else:
        error = pin_errors[0] if pin_errors else (parser_errors[0] if parser_errors else None)
    if stage == "pin":
        if variant in ("primary", "both"):
            assert error.code == "STREAM_TRUNCATED"
        if variant in ("cancel", "cancel-both"):
            assert error.code == "CANCELLED" and after["cancel_ack"]
        if variant not in ("normal",):
            assert not parser_calls
        if variant in ("io", "open"):
            assert error.end_unknown is False
    # A successful census does not erase a previously proven unknown end.
    try:
        fresh_census = r._disk()
    except Refusal as census_error:
        # Failed bind rolled back the job inode: correct census blocker, not
        # evidence that the lost binding or physical end has been recovered.
        assert stage == "bind" and variant in ("db", "both")
        assert census_error.code == "CENSUS_UNKNOWN"
        fresh_census = dict(refusal=census_error.code)
    assert r.parse_end_unknown == expected_unknown
    with host.transaction() as db:
        host_rows = [dict(x) for x in db.execute("SELECT * FROM file_io")]
    assert (host_rows[-1]["state"] != "ended") == expected_unknown
    refused = {}
    if expected_unknown:
        for name, fn in (
            ("perform", lambda: r.perform("replay")),
            ("replay", r.replay),
            ("resume", r.resume),
            ("settle", r.settle),
            ("close", r.close),
        ):
            try:
                fn()
            except Refusal as e:
                refused[name] = e.code
            else:
                raise AssertionError(name + " lost hold")
    proof = dict(
        stage=stage,
        variant=variant,
        before=before,
        after=after,
        denied=denied,
        live_fds=[dict(fd=fd, inode=os.fstat(fd).st_ino) for fd in leaks],
        refused=refused,
        host_rows=host_rows,
        post_error_census=fresh_census,
        parser_calls=parser_calls,
        error=None
        if error is None
        else dict(
            type=type(error).__name__,
            code=getattr(error, "code", None),
            errno=getattr(error, "errno", None),
            end_unknown=getattr(error, "end_unknown", None),
            cleanup_failures=getattr(error, "cleanup_failures", []),
        ),
    )

    # Actual main/receipt serializer; fixture scope/constructor selection is the
    # only seam. Error object below was produced by the affected actual parser.
    planfile = Path(cfg["proof"]).with_name("cli-plan.json")
    planfile.write_bytes(encoded(r.plan))
    checked = cli.checked_plan

    def fixture_plan(value):
        return dict(checked(value), scope="future-real")

    def current(*a, **kw):
        return r

    def authority(*a, **kw):
        return host

    def invoke(label, constructor, late=False):
        receipt = Path(cfg["proof"]).with_name(label + ".receipt.json")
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
            str(receipt),
        ]
        stdout = io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(cli, "checked_plan", fixture_plan))
            stack.enter_context(patch.object(upstream, "ResearchRunner", constructor))
            stack.enter_context(patch("spl.daemon.host_resources.HostAuthority", authority))
            stack.enter_context(contextlib.redirect_stdout(stdout))
            if late:
                stack.enter_context(patch("os.fsync", side_effect=OSError(5, "own late receipt fault")))
            code = cli.main(argv)
        packet = json.loads(stdout.getvalue())
        canonical = json.loads(receipt.read_bytes()) if receipt.exists() else None
        if late:
            assert (
                code == 2
                and not packet["receipt_saved"]
                and any(x["phase"] == "receipt" for x in packet["errors"])
            )
        else:
            assert packet["receipt_saved"] and packet["receipt_artifact"]["acknowledged"]
            assert (
                canonical["status"] == "UNACKNOWLEDGED"
                and canonical["exit_code"] is None
                and canonical["receipt_saved"] is False
            )
            assert packet["receipt_artifact"]["sha256"] == hashlib.sha256(receipt.read_bytes()).hexdigest()
        return dict(argv=argv, exit=code, stdout=packet, canonical=canonical)

    proof["cli_nested"] = invoke("nested", current)
    assert proof["cli_nested"]["stdout"]["result"]["primary_failure"] == after["primary_failure"]
    if isinstance(error, sqlite3.Error):

        def actual_error(*a, **kw):
            raise error

        for label, late in (("primary", False), ("primary-late", True)):
            value = invoke(label, actual_error, late)
            failure = next(x for x in value["stdout"]["errors"] if x["phase"] == "primary")
            assert failure["type"] == "DatabaseError" and failure["diagnostic"]["code"] == "DATABASEERROR"
            detail = json.loads(failure["diagnostic"]["detail"])
            assert len(detail.get("cleanup_failures", [])) == len(getattr(error, "cleanup_failures", []))
            proof["cli_" + label] = value
    proof["CLI_seam"] = (
        "Only synthetic fixture scope/constructors. Actual parser exception/current Runner state, real main and receipt4 protocol; not public production init qualification."
    )
    proof["origins"] = {
        n: dict(
            path=str(Path(m.__file__).resolve()),
            sha256=hashlib.sha256(Path(m.__file__).read_bytes()).hexdigest(),
        )
        for n, m in sys.modules.copy().items()
        if n.startswith(("splime_research06", "spl."))
        and getattr(m, "__file__", None)
        and Path(m.__file__).is_file()
    }
    if mode == "installed":
        assert all("/site-packages/" in x["path"] for x in proof["origins"].values())
    proof.update(inventory=0, native=False, external=0, inference=0, synthetic_capacity=True)
    for fd in leaks:
        os.fstat(fd)
    Path(cfg["proof"]).write_bytes(encoded(proof))
    os._exit(73)


if __name__ == "__main__":
    main()
