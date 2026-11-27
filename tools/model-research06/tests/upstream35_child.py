"""Owned fault child, no external network. Parent retains the listener and config."""

from pathlib import Path
import json
import os
import socket
import sys


def main():
    mode, config = sys.argv[1:]
    cfg = json.loads(Path(config).read_bytes())
    if mode == "source":
        sys.path.insert(0, cfg["source"])
    sys.path.insert(0, str(Path(__file__).parent))
    from spl.daemon.host_resources import HostAuthority
    from splime_research06.upstream import ResearchRunner
    from splime_research06.upstream_connector import FixtureConnector
    from splime_research06.fixture_tls import TLSFixtureOrigin
    from test_upstream35 import synthetic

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
    r = ResearchRunner(
        Path(cfg["root"]),
        host,
        cfg["plan"],
        connector=FixtureConnector(origin),
        reopen=True,
        event=lambda n: os._exit(73) if n == cfg["boundary"] else None,
    )
    if cfg.get("fault") == "stream-close":
        key = next(iter(r.state["resources"].values()))["input"]["key"]
        target = (r.session.root / key).stat()
        close = os.close
        victims = []

        def fail_close(fd):
            value = os.fstat(fd)
            if (value.st_dev, value.st_ino) == (target.st_dev, target.st_ino):
                victims.append(fd)
                raise OSError(5, "own injected close leaves actual reader FD open")
            return close(fd)

        os.close = fail_close
        value = r.perform("replay")
        refused = False
        try:
            r.close()
        except Exception:
            refused = True
        assert victims and os.fstat(victims[0]).st_ino == target.st_ino
        assert value["physical"][-1]["state"] == "physical-end-unknown" and refused
        Path(cfg["proof"]).write_text(
            json.dumps(dict(receipt=value, live_fd=bool(victims), close_refused=refused))
        )
        os._exit(73)  # Only actual process end closes the retained reader.
    r.perform("body", "payload-0", cfg["grant"])
    raise SystemExit(99)


if __name__ == "__main__":
    main()
