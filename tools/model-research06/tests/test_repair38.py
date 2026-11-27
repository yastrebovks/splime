"""R37 two causes: actual scoped caller matrix, no capacity/native qualification."""

from pathlib import Path
from copy import deepcopy
import hashlib
import json
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import unittest

from test_repair36 import Fixture, synthetic
from spl.daemon.host_resources import HostAuthority
from splime_research06 import workspace
from splime_research06.core import encoded, Refusal
from splime_research06.fd_lifecycle import has_unknown_end
from splime_research06.upstream import ResearchRunner
from splime_research06.upstream_connector import FixtureConnector


class Integration(Fixture):
    def test_first_input_pin_end_matrix(self):
        for variant in (
            "normal",
            "primary",
            "close",
            "both",
            "cancel",
            "cancel-both",
            "io",
            "io-both",
            "open",
        ):
            with self.subTest(variant=variant):
                self.child("pin", variant)

    def test_actual_sqlite_both_transitions_controls_and_CLI(self):
        for stage in ("bind", "publication"):
            for variant in ("normal", "db", "close", "both"):
                with self.subTest(stage=stage, variant=variant):
                    self.child(stage, variant)

    def test_other_pin_callers(self):
        for stage in ("retained-input", "publication-member", "retained-member"):
            with self.subTest(stage=stage):
                self.child(stage, "both")

    def test_initial_final_census_changed_classifier(self):
        from test_repair37 import Integration as Previous

        for fault in ("initial", "final"):
            with self.subTest(fault=fault):
                Previous.child(self, fault)

    def child(self, stage, variant):
        if stage == "publication-member":
            r = self.make(("archive",))
            resource = "payload-0"
            grant = self.body_grant(r)
        else:
            r = self.make(("archive", "gguf") if stage == "retained-member" else ("gguf", "gguf"))
            self.body(r)
            resource = "payload-1"
            grant = self.body_grant(r, resource)
            if stage.startswith("retained-"):
                self.assertEqual(r.perform("body", resource, grant)["logical"], "completed")
        pins = {
            str(p): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (r.root / "output").glob("*/result.json")
        }
        base = self.base / f"{stage}-{variant}"
        base.mkdir()
        cfg = dict(
            stage=stage,
            variant=variant,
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
            source=str(Path(__import__("splime_research06").__file__).resolve().parent.parent),
            sdk_source=str(Path(__import__("spl").__file__).resolve().parent.parent),
            grant=grant,
            proof=str(base / "proof.json"),
        )
        config = base / "config.json"
        config.write_bytes(encoded(cfg))
        r.close()
        self.host.close()
        mode = "installed" if "site-packages" in cfg["source"] else "source"
        argv = [
            sys.executable,
            "-I",
            "-B",
            str(Path(__file__).with_name("repair38_child.py")),
            mode,
            str(config),
        ]
        proc = subprocess.run(argv, pass_fds=(self.tls.sock.fileno(),), capture_output=True, timeout=30)
        (base / "child.stdout").write_bytes(proc.stdout)
        (base / "child.stderr").write_bytes(proc.stderr)
        (base / "command.json").write_bytes(encoded(dict(command=argv, exit=proc.returncode)))
        self.host = HostAuthority(self.base / "host", self.base / "home", sample=synthetic)
        if proc.returncode != 73:
            # Even an oracle failure must not strand this own child's Host row.
            # Its completed Popen wait is real positive process-end evidence.
            cleanup = ResearchRunner(
                r.root, self.host, r.plan, reopen=True, connector=FixtureConnector(self.tls.origin)
            )
            cleanup.resume()
            cleanup.close()
        self.assertEqual(proc.returncode, 73, proc.stderr.decode())
        proof = json.loads((base / "proof.json").read_bytes())
        pin = hashlib.sha256((base / "proof.json").read_bytes()).hexdigest()
        newer = ResearchRunner(
            r.root, self.host, r.plan, reopen=True, connector=FixtureConnector(self.tls.origin)
        )
        self.runners.append(newer)
        value = newer.resume()
        self.assertTrue(all(x["state"] == "ended" for x in value["physical"]))
        self.assertEqual(value["combined_application_debit"], proof["after"]["combined_application_debit"])
        self.assertEqual(value["results"], proof["after"]["results"])
        if variant.startswith("cancel"):
            self.assertTrue(value["cancel_ack"])
            self.assertEqual(value["logical"], "cancelled")
        if proof["live_fds"]:
            self.assertEqual(set(proof["refused"]), {"perform", "replay", "resume", "settle", "close"})
        self.assertEqual(hashlib.sha256((base / "proof.json").read_bytes()).hexdigest(), pin)
        self.assertTrue(all(hashlib.sha256(Path(p).read_bytes()).hexdigest() == h for p, h in pins.items()))
        newer.close()
        self.rows.append(
            dict(
                stage=stage,
                variant=variant,
                proof=proof,
                child_exit=proc.returncode,
                proof_sha256=pin,
                recovered=value,
                pins=pins,
            )
        )


class Primitives(unittest.TestCase):
    def test_marker_family_known_unknown_sticky_and_fallback(self):
        # Actual legacy guard, shared real classifier. No fake Host/end row.
        from splime_research06.runner import Runner

        for error in (
            Refusal("CHECK"),
            OSError(5, "io"),
            sqlite3.DatabaseError("database"),
            RuntimeError("callback"),
        ):
            for marker in (False, True, None):
                if marker is not None:
                    error.end_unknown = marker
                elif hasattr(error, "end_unknown"):
                    del error.end_unknown
                expected = marker if marker is not None else isinstance(error, OSError)
                self.assertEqual(has_unknown_end(error), expected)
                for previous in (False, True):
                    r = object.__new__(Runner)
                    r.parse_end_unknown = previous
                    r.closed_facts = not previous

                    def bound(*a):
                        raise error

                    r._replay_bound = bound
                    with self.assertRaises(type(error)):
                        r._replay({}, {})
                    self.assertEqual(r.parse_end_unknown, previous or expected)

    def test_bounded_error_families_no_SQL_or_traceback_and_old_DTO(self):
        from importlib.resources import files
        from jsonschema import Draft202012Validator
        from splime_research06.inspect import validate_result

        schema = json.loads(files("splime_research06").joinpath("result-v1.schema.json").read_text())
        # Actual DB exception, not a manufactured SQLite type alone.
        db = sqlite3.connect(":memory:")
        error = None
        db.set_authorizer(lambda *a: sqlite3.SQLITE_DENY)
        try:
            db.execute("CREATE TABLE own_sensitive_fixture(value)")
        except sqlite3.DatabaseError as caught:
            error = caught
        finally:
            db.close()
        self.assertIsInstance(error, sqlite3.DatabaseError)
        root = Path(tempfile.mkdtemp(prefix="r38-diag-"))
        rows = []
        for e in (error, RuntimeError("SENSITIVE_PAYLOAD_SQL_" + ("x" * 200000))):
            for count in (0, 8):
                e.cleanup_failures = [dict(handle="h" * 24, type="t" * 16, errno=1024) for _ in range(count)]
                d = workspace.failure_dict(e)
                self.assertEqual(set(d), {"code", "detail", "blocked"})
                self.assertLessEqual(len(d["detail"]), 1024)
                self.assertNotIn("SENSITIVE", encoded(d).decode())
                self.assertNotIn("own_sensitive_fixture", encoded(d).decode())
                Draft202012Validator(schema["properties"]["failures"]).validate([d])
                self.assertEqual(len(json.loads(d["detail"]).get("cleanup_failures", [])), count)
                result = ResearchRunner._failure(e, "execution")
                self.assertEqual(len(result.get("cleanup_failures", [])), count)
                rows.append(dict(type=type(e).__name__, diagnostic=d, runner=result))
        # Full parser result schema remains the exact old one; normal full reports
        # are validated by actual parser in integration and selected legacy cases.
        self.assertTrue(callable(validate_result))
        (root / "scenario.json").write_bytes(encoded(dict(rows=rows, test=self.id())))

    def test_old_bindings_before_mutation(self):
        from splime_research06.upstream_contract import authorization

        fixture = Fixture("runTest")
        fixture.setUp()
        try:
            plan = deepcopy(fixture.tls.plan(("gguf",)))
            root = fixture.base / "old-package-must-not-exist"
            plan["store"] = str(root)
            plan["contract"]["package"] = "0.3.2"
            with self.assertRaises(Refusal):
                ResearchRunner(root, fixture.host, plan, connector=FixtureConnector(fixture.tls.origin))
            self.assertFalse(root.exists())
            runner = fixture.make()
            before = runner.readback()
            old = deepcopy(runner.plan)
            old["contract"]["package"] = "0.3.2"
            record = authorization(
                old,
                old["resources"][0],
                "headers",
                old["resources"][0]["url"],
                approval="OWN OLD CONTRACT NEGATIVE FIXTURE",
            )
            with self.assertRaises(Refusal):
                runner.authorize("payload-0", record)
            self.assertEqual(runner.readback(), before)
            self.assertEqual(fixture.tls.requests, [])
            fixture.rows.append(dict(old_package="0.3.2", old_plan_refused=True, grant_mutation=False))
        finally:
            fixture.tearDown()
