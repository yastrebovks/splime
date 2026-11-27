"""R38 parser scoped-end actual Runner/Host child; only own exit proves unknown end."""

from pathlib import Path
import hashlib
import json
import os
import socket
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
    from splime_research06 import upstream
    from splime_research06.core import Refusal, encoded
    from splime_research06.fixture_tls import TLSFixtureOrigin
    from splime_research06.upstream_connector import FixtureConnector

    def forbidden(*a, **kw):
        raise AssertionError("CAPACITY_INVENTORY_FORBIDDEN")

    telemetry.inventory = telemetry.sample = forbidden
    network = []

    def audit(event, args):
        if event == "socket.getaddrinfo":
            raise AssertionError("DNS_FORBIDDEN")
        if event == "socket.connect":
            assert args[1][0] == "127.0.0.1"
            network.append(str(args[1]))
        if event == "subprocess.Popen":
            argv = args[1]
            identity = (
                argv[:3] == ["/bin/ps", "-ww", "-p"]
                and str(argv[3]).isdigit()
                and argv[4:]
                == ["-o", "lstart=", "-o", "ppid=", "-o", "pgid=", "-o", "stat=", "-o", "command="]
            )
            boot = argv == ["/usr/sbin/sysctl", "-n", "kern.boottime"]
            rss = (
                len(argv) == 5
                and argv[:2] == ["/bin/ps", "-p"]
                and str(argv[2]).isdigit()
                and argv[3:] == ["-o", "rss="]
            )
            child = len(argv) > 3 and argv[1:3] == ["-I", "-B"] and argv[3] == str(Path(__file__).resolve())
            assert identity or boot or rss or child, args
        if event in ("os.system", "os.posix_spawn"):
            raise AssertionError("UNEXPECTED_CHILD")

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
    case = cfg["case"]
    real_pin, real_anchor = upstream.stream_pin, upstream.anchor
    real_open, real_read, real_close = os.open, os.read, os.close
    active_pin = False
    active_anchor = False
    in_finish = False
    armed = False
    pin_fd = None
    children = []
    leaks = []
    attempts = []
    errors = []
    parser_calls = []
    real_finish, real_parser = r._finish_attempt, r._run_parser
    parser_results = []
    prior_fd = None
    active_parser = False
    parser_fds = {}
    parser_close_ok = []
    open_denials = []
    metadata_faults = []
    real_link, real_fsync, real_rmdir = os.link, os.fsync, os.rmdir
    parser_io_fd = None

    def finish(granted):
        nonlocal in_finish
        in_finish = True
        try:
            return real_finish(granted)
        finally:
            in_finish = False

    def parser(*a, **kw):
        nonlocal active_parser, prior_fd
        if case == "prior-unknown":
            own = next(
                r.session.root.glob("input-*")
            )  # Existing own retained input; no root-schema mutation.
            prior_fd = real_open(own, os.O_RDONLY)
            from splime_research06.fd_lifecycle import close_owned

            try:
                close_owned(prior_fd, end_unknown=r._unknown_end, handle="prior-reader")
            except OSError:
                pass
        parser_calls.append(a[0]["id"])
        active_parser = True
        try:
            value = real_parser(*a, **kw)
            parser_results.append(value)
            return value
        finally:
            active_parser = False

    def pin(path, *a, **kw):
        nonlocal active_pin, armed
        # Initial downloaded input is the first stream_pin in body phase. The replay
        # case starts with a completed operation and targets its first retained input.
        active_pin = case.startswith("pin-") or case.startswith("replay-pin-")
        armed = active_pin
        if active_pin and case in ("pin-cancel", "pin-cancel-both"):
            r.cancel()
        try:
            return real_pin(path, *a, **kw)
        except BaseException as error:
            errors.append(
                dict(
                    type=type(error).__name__,
                    code=getattr(error, "code", None),
                    errno=getattr(error, "errno", None),
                    end_unknown=getattr(error, "end_unknown", None),
                    cleanup=getattr(error, "cleanup_failures", []),
                )
            )
            raise
        finally:
            active_pin = False

    def anchor(path):
        nonlocal active_anchor
        active_anchor = (
            str(path) == cfg["target"]
            and case.startswith("census-")
            and (case != "census-final" or in_finish)
        )
        try:
            return real_anchor(path)
        finally:
            active_anchor = False

    def opening(path, flags, *a, **kw):
        nonlocal pin_fd, parser_io_fd
        if active_anchor and str(path) == Path(cfg["target"]).name and case == "census-open":
            raise OSError(2, "owned no-start missing leaf")
        deny = (
            active_pin
            and case == "pin-open"
            or active_parser
            and (
                case in ("parser-open", "archive-open")
                and Path(path).name.startswith("input-")
                or case == "member-open"
                and str(path).startswith("member-")
                and flags == (os.O_RDONLY | os.O_NOFOLLOW)
                or case == "publication-open"
                and str(path) == "manifest.tmp"
            )
        )
        if deny:
            open_denials.append(dict(path=str(path), flags=flags))
            raise OSError(13 if case != "publication-open" else 28, "own open denied before FD exists")
        fd = real_open(path, flags, *a, **kw)
        if active_parser:
            parser_fds[fd] = dict(fd=fd, path=str(path), inode=os.fstat(fd).st_ino)
            if Path(path).name.startswith("input-"):
                parser_io_fd = fd
        if active_parser and fd == parser_io_fd and case in ("parser-cancel", "parser-cancel-both"):
            r.cancel()  # Actual durable cancellation, next parser checkpoint observes it.
        if active_pin:
            pin_fd = fd
        if active_anchor and str(path) == Path(cfg["target"]).name:
            children.append(fd)
        return fd

    def reading(fd, n):
        if active_pin and fd == pin_fd and case in ("pin-io", "pin-io-both"):
            raise OSError(5, "own primary read I/O")
        if active_parser and fd == parser_io_fd and case in ("parser-primary", "cleanup-rmdir"):
            return b""
        if active_parser and fd == parser_io_fd and case in ("parser-io", "parser-io-both"):
            raise OSError(5, "own parser primary read I/O")
        if active_pin and fd == pin_fd and case in ("pin-primary", "pin-both", "replay-pin-both"):
            return b""  # Actual stream_pin require raises STREAM_TRUNCATED.
        return real_read(fd, n)

    def closing(fd):
        if (
            active_pin
            and fd == pin_fd
            and case in ("pin-close", "pin-both", "replay-pin-both", "pin-cancel-both", "pin-io-both")
        ):
            attempts.append(dict(fd=fd, where="pin", inode=os.fstat(fd).st_ino))
            leaks.append(fd)
            raise OSError(5, "own live pin FD close failure")
        if (
            active_anchor
            and children
            and not leaks
            and fd != children[-1]
            and case in ("census-initial", "census-final")
        ):
            attempts.append(dict(fd=fd, where="anchor-parent", inode=os.fstat(fd).st_ino))
            leaks.append(fd)
            raise OSError(5, "own live census parent close failure")
        if (
            active_parser
            and fd == parser_io_fd
            and case in ("parser-close", "parser-io-both", "parser-cancel-both")
        ) or (case == "prior-unknown" and fd == prior_fd):
            attempts.append(dict(fd=fd, where="parser-input", inode=os.fstat(fd).st_ino))
            leaks.append(fd)
            raise OSError(5, "own parser live close failure")
        value = real_close(fd)
        if active_parser and fd in parser_fds:
            parser_close_ok.append(parser_fds.pop(fd))
        return value

    def linking(*a, **kw):
        if active_parser and case == "publication-link" and not metadata_faults:
            metadata_faults.append(dict(operation="link", args=[str(x) for x in a]))
            raise OSError(28, "own hard-link metadata failure")
        return real_link(*a, **kw)

    def fsyncing(fd):
        if (
            active_parser
            and case == "publication-fsync"
            and not metadata_faults
            and fd in parser_fds
            and parser_fds[fd]["path"].startswith("job-")
            and any(x["path"] == "manifest.tmp" for x in parser_close_ok)
        ):
            metadata_faults.append(dict(operation="fsync", fd=fd))
            raise OSError(5, "own directory fsync failure")
        return real_fsync(fd)

    def removing(path, *a, **kw):
        if active_parser and case == "cleanup-rmdir" and not metadata_faults and str(path).startswith("job-"):
            metadata_faults.append(dict(operation="rmdir", path=str(path)))
            raise OSError(13, "own cleanup directory permission failure")
        return real_rmdir(path, *a, **kw)

    with (
        patch.object(upstream, "stream_pin", pin),
        patch.object(upstream, "anchor", anchor),
        patch.object(r, "_finish_attempt", finish),
        patch.object(r, "_run_parser", parser),
        patch("os.open", opening),
        patch("os.read", reading),
        patch("os.close", closing),
        patch("os.link", linking),
        patch("os.fsync", fsyncing),
        patch("os.rmdir", removing),
    ):
        after = r.replay() if case.startswith("replay-") else r.perform("body", cfg["resource"], cfg["grant"])

    leak_facts = [dict(fd=fd, inode=os.fstat(fd).st_ino) for fd in leaks]
    parse_unknown = r.parse_end_unknown
    session_unknown = r.session.physical_end_unknown
    census = r._disk()
    assert r.parse_end_unknown == parse_unknown
    with host.transaction() as db:
        host_rows = [dict(x) for x in db.execute("SELECT * FROM file_io")]
    refusals = {}
    if parse_unknown:
        for name, call in (
            ("perform", lambda: r.perform("replay")),
            ("replay", r.replay),
            ("resume", r.resume),
            ("settle", r.settle),
            ("close", r.close),
        ):
            try:
                call()
            except Refusal as e:
                refusals[name] = e.code
            else:
                refusals[name] = "ALLOWED"
        close_result = refusals["close"]
    else:
        try:
            r.close()
            close_result = "ALLOWED"
        except Refusal as e:
            close_result = e.code
    live_after_close = [dict(fd=fd, inode=os.fstat(fd).st_ino) for fd in leaks]
    origins = {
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
        assert all("/site-packages/" in x["path"] for x in origins.values())
    else:
        assert all(
            cfg["source"] in x["path"] for n, x in origins.items() if n.startswith("splime_research06")
        )
    record = dict(
        case=case,
        before=before,
        after=after,
        errors=errors,
        leaks=leak_facts,
        live_after_close=live_after_close,
        close=close_result,
        refusals=refusals,
        host_rows=host_rows,
        parse_end_unknown=parse_unknown,
        session_end_unknown=session_unknown,
        post_error_census=census,
        parser_results=parser_results,
        attempts=attempts,
        children=children,
        parser_calls=parser_calls,
        origins=origins,
        parser_fds_outstanding=parser_fds,
        parser_close_ok=parser_close_ok,
        open_denials=open_denials,
        metadata_faults=metadata_faults,
        network=network,
        inventory=0,
        native=False,
        inference=0,
        external=0,
        synthetic_host=True,
    )
    Path(cfg["proof"]).write_bytes(encoded(record))
    os._exit(73)


if __name__ == "__main__":
    main()
