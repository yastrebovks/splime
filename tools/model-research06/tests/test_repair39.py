"""R38-01: exact parser/Runner/Host transitions, synthetic capacity, own TLS only."""

from pathlib import Path
import hashlib
import json
import ssl
import subprocess
import sys
from unittest.mock import patch
import os

from test_repair36 import Fixture, synthetic
from spl.daemon.host_resources import HostAuthority
from splime_research06.core import encoded
from splime_research06.upstream import ResearchRunner
from splime_research06.upstream_connector import FixtureConnector

MANIFESTATIONS = (
    "parser-open",
    "archive-open",
    "member-open",
    "publication-open",
    "publication-link",
    "publication-fsync",
    "cleanup-rmdir",
)
UNKNOWN = ("parser-close", "parser-io-both", "parser-cancel-both", "prior-unknown")


class Integration(Fixture):
    def test_seven_manifestations_and_owned_end_neighbors(self):
        cases = MANIFESTATIONS + (
            "parser-normal",
            "archive-normal",
            "replay-normal",
            "parser-primary",
            "parser-io",
            "parser-close",
            "parser-io-both",
            "parser-cancel",
            "parser-cancel-both",
            "prior-unknown",
        )
        for case in cases:
            with self.subTest(case=case):
                self.child(case)

    def child(self, case):
        archive = case in ("archive-open", "member-open", "archive-normal")
        r = self.make(("archive",) if archive else ("gguf", "gguf"))
        first = None if archive else self.body(r)
        resource = "payload-0" if archive else "payload-1"
        grant = self.body_grant(r, resource)
        if case == "replay-normal":
            self.assertEqual(r.perform("body", resource, grant)["logical"], "completed")
        pins = {
            str(p): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (r.root / "output").glob("*/result.json")
        }
        own = self.base / case
        own.mkdir()
        cfg = dict(
            case=case,
            resource=resource,
            plan=r.plan,
            root=str(r.root),
            host=str(self.host.root),
            home=str(self.base / "home"),
            fd=self.tls.sock.fileno(),
            nonce=self.tls.origin.nonce,
            paths=list(self.tls.origin.paths),
            ca=ssl.DER_cert_to_PEM_cert(self.tls.origin.context.get_ca_certs(binary_form=True)[0]),
            leaf=self.tls.origin.leaf_sha256,
            target="",
            grant=grant,
            proof=str(own / "proof.json"),
            source=str(Path(__import__("splime_research06").__file__).resolve().parent.parent),
            sdk_source=str(Path(__import__("spl").__file__).resolve().parent.parent),
        )
        config = own / "config.json"
        config.write_bytes(encoded(cfg))
        r.close()
        self.host.close()
        mode = "installed" if "site-packages" in cfg["source"] else "source"
        argv = [
            sys.executable,
            "-I",
            "-B",
            str(Path(__file__).with_name("repair39_child.py")),
            mode,
            str(config),
        ]
        proc = subprocess.run(argv, pass_fds=(self.tls.sock.fileno(),), capture_output=True, timeout=30)
        (own / "stdout").write_bytes(proc.stdout)
        (own / "stderr").write_bytes(proc.stderr)
        (own / "command.json").write_bytes(encoded(dict(command=argv, exit=proc.returncode)))
        self.host = HostAuthority(self.base / "host", self.base / "home", sample=synthetic)
        newer = ResearchRunner(
            r.root, self.host, r.plan, reopen=True, connector=FixtureConnector(self.tls.origin)
        )
        self.runners.append(newer)
        recovered = newer.resume()  # Completed wait is positive owner-end, never a fake ended row.
        self.assertEqual(proc.returncode, 73, proc.stderr.decode())
        proof = json.loads(Path(cfg["proof"]).read_bytes())
        pin = hashlib.sha256(Path(cfg["proof"]).read_bytes()).hexdigest()
        held = case in UNKNOWN
        self.assertEqual(proof["parse_end_unknown"], held)
        self.assertFalse(proof["session_end_unknown"])
        self.assertEqual(bool(proof["leaks"]), held)
        self.assertEqual(proof["after"]["physical"][-1]["state"], "physical-end-unknown" if held else "ended")
        self.assertEqual(proof["host_rows"][-1]["state"] == "ended", not held)
        if held:
            self.assertEqual(set(proof["refusals"]), {"perform", "replay", "resume", "settle", "close"})
            self.assertNotIn("ALLOWED", proof["refusals"].values())
            self.assertEqual(len(proof["attempts"]), 1)  # Single ambiguous close, no retry.
        else:
            self.assertFalse(proof["parser_fds_outstanding"])
            self.assertEqual(proof["close"], "ALLOWED")
        if case in MANIFESTATIONS:
            self.assertEqual(len(proof["open_denials"]) + len(proof["metadata_faults"]), 1)
            errors = proof["parser_results"][0]["failures"]
            self.assertEqual(errors[-1]["code"], "FILESYSTEM_IO")
            self.assertEqual(
                errors[-1]["detail"],
                "28"
                if case in ("publication-open", "publication-link")
                else "5"
                if case == "publication-fsync"
                else "13",
            )
            if case == "cleanup-rmdir":
                self.assertEqual(errors[0]["code"], "INPUT_CHANGED")
            self.assertEqual(proof["after"]["primary_failure"]["code"], "PARTIAL_OUTPUT_REQUIRES_REVIEW")
        if "cancel" in case:
            self.assertTrue(proof["after"]["cancel_ack"] and recovered["cancel_ack"])
            self.assertEqual(recovered["logical"], "cancelled")
        if first:
            self.assertEqual(proof["after"]["results"]["payload-0"], first["results"]["payload-0"])
        self.assertTrue(all(x["state"] == "ended" for x in recovered["physical"]))
        self.assertEqual(recovered["results"], proof["after"]["results"])
        self.assertEqual(
            recovered["combined_application_debit"], proof["after"]["combined_application_debit"]
        )
        self.assertTrue(all(hashlib.sha256(Path(p).read_bytes()).hexdigest() == h for p, h in pins.items()))
        self.assertEqual(hashlib.sha256(Path(cfg["proof"]).read_bytes()).hexdigest(), pin)
        self.rows.append(
            dict(
                case=case,
                proof=cfg["proof"],
                proof_sha256=pin,
                child_exit=73,
                held=held,
                recovered=recovered,
                pins=pins,
                requests=list(self.tls.requests),
            )
        )


class Legacy(Fixture):
    def test_actual_legacy_parser_no_start_has_positive_end(self):
        from runner_fixtures import TLSFixture
        from splime_research06.runner import Runner
        from splime_research06 import runner

        # Replace only the own fixture transport, retaining synthetic Host construction.
        self.tls.close()
        self.tls = TLSFixture(self.base)
        r = Runner(self.base / "legacy-run", self.host, self.tls.origin, self.tls.plan(("gguf",)))
        self.runners.append(r)
        realrun = runner.run
        realopen = os.open
        active = False
        denied = []

        def parsing(*a, **kw):
            nonlocal active
            active = True
            try:
                return realrun(*a, **kw)
            finally:
                active = False

        def opening(path, flags, *a, **kw):
            if active and Path(path).name.startswith("input-"):
                denied.append(str(path))
                raise OSError(13, "own no-start before FD return")
            return realopen(path, flags, *a, **kw)

        with patch.object(runner, "run", parsing), patch("os.open", opening):
            value = r.start()
        self.assertEqual(len(denied), 1)
        self.assertFalse(r.parse_end_unknown)
        self.assertEqual(value["physical"][-1]["state"], "ended")
        with self.host.transaction() as db:
            hostrows = [dict(x) for x in db.execute("SELECT * FROM file_io")]
        self.assertTrue(all(x["state"] == "ended" for x in hostrows))
        r.close()
        self.rows.append(dict(case="legacy-parser-open", after=value, denied=denied, host=hostrows))
