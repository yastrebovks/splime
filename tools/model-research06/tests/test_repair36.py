"""Review35 repair: actual entrypoints, inert own bytes, no inventory/native.

Host readings below are constructed fixtures, never modified real telemetry.
"""

from pathlib import Path
from copy import deepcopy
import contextlib
import hashlib
import io
import json
import os
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from spl.daemon.host_resources import HostAuthority
from splime_research06.core import Refusal, encoded
from splime_research06.upstream import ResearchRunner
from splime_research06.upstream_contract import authorization
from splime_research06.upstream_connector import FixtureConnector
from splime_research06 import upstream_cli as cli
from upstream35_fixtures import OwnTLS


def synthetic(_):
    def reading(value, unit="bytes"):
        return dict(value=value, unit=unit, source="REPAIR36_SYNTHETIC", kind="measured", confidence="high")

    return dict(
        schema_version=1,
        hardware_id="repair36-synthetic",
        sampled_at=time.time(),
        max_age_seconds=5,
        hardware=dict(
            os="Darwin", arch="arm64", physical_memory_bytes=32 << 30, logical_cpus=8, unified_memory=True
        ),
        readings=dict(
            available_memory=reading(16 << 30),
            physical_memory=reading(32 << 30),
            disk_free=reading(64 << 30),
            disk_total=reading(128 << 30),
            logical_cpus=reading(8, "count"),
            host_process_count=reading(8, "count"),
            cpu_load_1m=reading(0, "milliload"),
        ),
    )


class Fixture(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="repair36-")).resolve()
        self.tls = OwnTLS(self.base)
        self.addCleanup(lambda: self.tls.close() if self.tls.thread.is_alive() else None)
        (self.base / "home").mkdir()
        self.host = HostAuthority(self.base / "host", self.base / "home", sample=synthetic)
        self.runners = []
        self.rows = []

    def tearDown(self):
        for r in reversed(self.runners):
            if r.fds:
                r.close()
        self.host.close()
        self.tls.close()
        self.assertEqual(self.tls.errors, [])
        (self.base / "scenario.json").write_bytes(
            encoded(
                dict(
                    test=self.id(),
                    rows=self.rows,
                    requests=self.tls.requests,
                    cleanup=True,
                    inventory=0,
                    external=0,
                    native=False,
                )
            )
        )

    def make(self, kinds=("gguf",), **kw):
        plan = self.tls.plan(kinds)
        if kinds == ("gguf", "gguf"):
            plan["resources"][1]["url"] = self.tls.url("/p2")
        plan["store"] = str(self.base / f"run{len(self.runners)}")
        r = ResearchRunner(
            Path(plan["store"]), self.host, plan, connector=FixtureConnector(self.tls.origin), **kw
        )
        self.runners.append(r)
        return r

    def approve(self, r, key, phase="headers", observation=None, target=None):
        res = r.resource(key)
        return r.authorize(
            key,
            authorization(
                r.plan,
                res,
                phase,
                target or res["url"],
                observation=observation,
                approval="EXPLICIT OWN SYNTHETIC REPAIR36",
            ),
        )

    def header(self, r, key="payload-0", target=None):
        g = self.approve(r, key, target=target)
        value = r.perform("headers", key, g)
        self.assertEqual(value["logical"], "completed", value)
        return r.state["resources"][key]["header_observation"]["observation"]

    def body_grant(self, r, key="payload-0"):
        return self.approve(r, key, "body", self.header(r, key))

    def body(self, r, key="payload-0"):
        return r.perform("body", key, self.body_grant(r, key))

    def refusal(self, code, f):
        with self.assertRaises(Refusal) as caught:
            f()
        self.assertEqual(caught.exception.code, code)


class Heads(Fixture):
    def test_head_full_separate_body_archive_and_prefix(self):
        for kind in ("gguf", "archive"):
            r = self.make((kind,))
            res = r.resource("payload-0")
            h = self.header(r)
            head = r.session.observation(h)
            self.assertEqual(head["status"], 200)
            self.assertEqual(int(head["headers"]["content-length"]), res["full_bytes"])
            self.assertIsNone(head["range"])
            records = [json.loads(x[0]) for x in r.db.execute("SELECT record FROM authorizations")]
            self.assertIsNone(records[-1]["range"])
            self.assertNotIn("Range:", self.tls.requests[-1]["request"])
            self.assertEqual(r.readback()["results"], {"payload-0": None})
            before = len(self.tls.requests)
            self.refusal("NOT_AUTHORIZED", lambda: r.perform("body", "payload-0", "0" * 64))
            self.assertEqual(len(self.tls.requests), before)
            grant = self.approve(r, "payload-0", "body", h)
            value = r.perform("body", "payload-0", grant)
            self.assertEqual(value["logical"], "completed", value)
            get = self.tls.requests[-1]["request"]
            self.assertIn('If-Match: "fixture-g2"', get)
            self.assertEqual("Range:" in get, kind == "gguf")
            first = deepcopy(value)
            value = r.replay()
            self.assertEqual(first["results"], value["results"])
            self.assertEqual(first["combined_application_debit"], value["combined_application_debit"])
            self.assertEqual(len(self.tls.requests), before + 1)
            self.rows.append(dict(kind=kind, head=head, first=first, replay=value))

    def test_head_blockers_never_get_or_read_payload(self):
        modes = [
            ("head-unsupported", "HEAD_UNSUPPORTED"),
            ("head-501", "HEAD_UNSUPPORTED"),
            ("head-206", "HEAD_STATUS"),
            ("no-etag", "STRONG_VALIDATOR_REQUIRED"),
            ("no-length", "HEAD_LENGTH_REQUIRED"),
            ("weak", "STRONG_VALIDATOR_REQUIRED"),
            ("length", "HEAD_LENGTH"),
            ("range", "HEAD_RANGE"),
            ("chunked", "HEAD_FRAMING"),
            ("encoding", "HEAD_FRAMING"),
        ]
        for mode, code in modes:
            r = self.make()
            self.tls.modes[("HEAD", "/p1")] = mode
            h = self.header(r)
            before = len(self.tls.requests)
            self.refusal(code, lambda: self.approve(r, "payload-0", "body", h))
            self.assertEqual(len(self.tls.requests), before)
            self.assertEqual(r.session.observation(h)["body_reads"], 0)
            self.rows.append(dict(mode=mode, code=code))
            self.tls.modes.clear()
        # Missing/weak ETag, 501, artificial 206 and contradictory facts use the
        # real phase validator directly; transport fixtures above check the gate.
        res = r.resource("payload-0")
        good = {"content-length": str(res["full_bytes"]), "etag": '"strong"'}
        for status, headers, code in [
            (501, good, "HEAD_UNSUPPORTED"),
            (206, good, "HEAD_STATUS"),
            (200, {"content-length": str(res["full_bytes"])}, "STRONG_VALIDATOR_REQUIRED"),
            (200, dict(good, **{"content-length": str(res["bytes"])}), "HEAD_LENGTH"),
        ]:
            self.refusal(code, lambda: r.session.check_head(res, status, headers))

    def test_get_validation_before_body_and_archive_integrity(self):
        modes = [
            ("status", "RESPONSE_STATUS"),
            ("length", "RESPONSE_LENGTH"),
            ("range", "RESPONSE_RANGE"),
            ("full-range", "RESPONSE_RANGE"),
            ("etag", "RESPONSE_IDENTITY"),
            ("weak", "STRONG_VALIDATOR_REQUIRED"),
            ("chunked", "RESPONSE_FRAMING"),
            ("encoding", "RESPONSE_FRAMING"),
            ("duplicate", "HTTP_HEADER"),
        ]
        for mode, expected in modes:
            r = self.make()
            g = self.body_grant(r)
            self.tls.modes[("GET", "/p1")] = mode
            value = r.perform("body", "payload-0", g)
            self.assertEqual(
                value["logical"],
                "failed" if mode not in ("status", "chunked", "encoding", "weak") else "blocked-unknown",
                value,
            )
            self.assertEqual(value["primary_failure"]["code"], expected, value)
            self.assertEqual(r.db.execute("SELECT sum(written) FROM resources").fetchone()[0], 0)
            self.rows.append(dict(mode=mode, outcome=value))
            self.tls.modes.clear()
        for mode, expected in [("length", "RESPONSE_LENGTH"), ("hash", "HTTP_HASH")]:
            r = self.make(("archive",))
            g = self.body_grant(r)
            self.tls.modes[("GET", "/archive")] = mode
            value = r.perform("body", "payload-0", g)
            self.assertEqual(value["primary_failure"]["code"], expected, value)
            self.assertIsNone(value["results"]["payload-0"])
            self.tls.modes.clear()
        res = r.resource("payload-0")
        self.refusal(
            "RESPONSE_LENGTH",
            lambda: r.session.check_response(
                res, 200, {"content-length": str(res["full_bytes"] + 1), "etag": '"s"'}
            ),
        )

    def test_redirect_is_observation_then_separate_exact_grant(self):
        r = self.make(("archive",))
        self.tls.modes[("HEAD", "/archive")] = "redirect"
        h = self.header(r)
        before = len(self.tls.requests)
        self.refusal("HEAD_STATUS", lambda: self.approve(r, "payload-0", "body", h))
        self.assertEqual(len(self.tls.requests), before)
        h2 = self.header(r, target=self.tls.url("/target"))
        g = self.approve(r, "payload-0", "body", h2, self.tls.url("/target"))
        value = r.perform("body", "payload-0", g)
        self.assertEqual(value["logical"], "completed", value)
        self.assertEqual([x["path"] for x in self.tls.requests], ["/archive", "/target", "/target"])


class APIs(Fixture):
    def test_all_bulk_entries_limit_reopen_and_body_reconciliation(self):
        r = self.make()
        grant = self.body_grant(r)
        first = r.perform("body", "payload-0", grant)
        for i in range(6):
            value = r.replay() if i % 2 else r.perform("replay")
            self.assertEqual(value["logical"], "completed", value)
            self.assertEqual(r.db.execute("SELECT replay FROM stage_policy").fetchone()[0], i + 1)
        before = r.readback()
        requests = len(self.tls.requests)
        for f in (r.replay, lambda: r.perform("replay")):
            self.refusal("REPLAY_LIMIT", f)
            self.assertEqual(r.readback(), before)
        r.close()
        newer = ResearchRunner(
            r.root, self.host, r.plan, reopen=True, connector=FixtureConnector(self.tls.origin)
        )
        self.runners.append(newer)
        self.refusal("REPLAY_LIMIT", newer.replay)
        self.refusal("REPLAY_LIMIT", lambda: newer.perform("replay"))
        self.assertEqual(len(newer.resume()["physical"]), len(before["physical"]))
        self.refusal("STAGED_PERFORM_REQUIRED", newer.start)
        value = newer.perform("body", "payload-0", grant)
        self.assertEqual(value["logical"], "completed", value)
        self.assertEqual(value["results"], first["results"])
        self.assertEqual(value["combined_application_debit"], first["combined_application_debit"])
        self.assertEqual(newer.state["resources"]["payload-0"]["parses"], 1)
        self.assertEqual(newer.db.execute("SELECT replay FROM stage_policy").fetchone()[0], 6)
        self.assertEqual(len(self.tls.requests), requests)
        self.rows.append(dict(first=first, after=value))

    def test_fresh_failed_cancelled_no_implicit_action(self):
        r = self.make()
        fresh = r.readback()
        self.refusal("STAGED_PERFORM_REQUIRED", r.start)
        self.assertEqual(r.resume(), fresh)
        self.refusal("RUNNER_NOT_COMPLETED", r.replay)
        self.assertEqual(r.readback(), fresh)
        grant = self.body_grant(r)
        self.tls.modes[("GET", "/p1")] = "status"
        failed = r.perform("body", "payload-0", grant)
        self.assertEqual(r.resume(), failed)
        self.refusal("STAGED_PERFORM_REQUIRED", r.start)
        self.tls.modes.clear()
        value = r.perform("body", "payload-0", grant)
        self.assertEqual(value["logical"], "completed", value)
        r = self.make()
        r.cancel()
        r.resume()
        before = r.readback()
        self.refusal("CANCELLED", lambda: r.perform("replay"))
        self.refusal("STAGED_PERFORM_REQUIRED", r.start)
        self.assertEqual(r.resume(), before)
        self.assertEqual(r.readback()["combined_application_debit"], before["combined_application_debit"])


class Lifecycle(Fixture):
    def test_normal_second_resource_and_replay(self):
        r = self.make(("gguf", "gguf"))
        first = self.body(r)
        second = self.body(r, "payload-1")
        self.assertEqual(second["logical"], "completed", second)
        self.assertEqual(second["results"]["payload-0"], first["results"]["payload-0"])
        self.assertEqual(r.replay()["results"], second["results"])
        self.rows.append(dict(first=first, second=second))

    def test_live_fd_boundaries_and_positive_process_end(self):
        for fault in ("constructor", "parser", "publication", "cleanup", "replay"):
            with self.subTest(fault=fault):
                self.child_boundary(fault)

    def child_boundary(self, fault):
        r = self.make(("gguf", "gguf"))
        first_grant = self.body_grant(r)
        first = r.perform("body", "payload-0", first_grant)
        grant = self.body_grant(r, "payload-1")
        expected = r.readback()
        report = r.root / "output" / r.state["resources"]["payload-0"]["job"] / "result.json"
        pin = hashlib.sha256(report.read_bytes()).hexdigest()
        cfg = dict(
            plan=r.plan,
            root=str(r.root),
            host=str(self.host.root),
            home=str(self.base / "home"),
            fd=self.tls.sock.fileno(),
            nonce=self.tls.origin.nonce,
            paths=list(self.tls.origin.paths),
            ca=ssl.DER_cert_to_PEM_cert(self.tls.origin.context.get_ca_certs(binary_form=True)[0]),
            fault=fault,
            leaf=self.tls.origin.leaf_sha256,
            source=str(Path(__import__("splime_research06").__file__).resolve().parent.parent),
            report=str(report),
            grant=grant,
            proof=str(self.base / (fault + "-proof.json")),
        )
        config = self.base / (fault + "-child.json")
        config.write_bytes(encoded(cfg))
        r.close()
        self.host.close()
        mode = "installed" if "site-packages" in str(__import__("splime_research06").__file__) else "source"
        proc = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                str(Path(__file__).with_name("repair36_child.py")),
                mode,
                str(config),
            ],
            pass_fds=(self.tls.sock.fileno(),),
            capture_output=True,
            timeout=30,
        )
        (self.base / (fault + "-child.stdout")).write_bytes(proc.stdout)
        (self.base / (fault + "-child.stderr")).write_bytes(proc.stderr)
        self.host = HostAuthority(self.base / "host", self.base / "home", sample=synthetic)
        self.assertEqual(proc.returncode, 73, proc.stderr.decode())
        proof = json.loads((self.base / (fault + "-proof.json")).read_bytes())
        self.assertTrue(proof["live_fd"] and proof["guard_held"])
        self.assertEqual(proof["first"], first["results"]["payload-0"])
        if fault == "constructor":
            self.assertTrue(proof["cleanup_failures"])
        self.assertEqual(hashlib.sha256(report.read_bytes()).hexdigest(), pin)
        newer = ResearchRunner(
            r.root, self.host, r.plan, reopen=True, connector=FixtureConnector(self.tls.origin)
        )
        self.runners.append(newer)
        # Only positive child exit permits the existing Host recovery to end its lease.
        recovered = newer.resume()
        self.assertTrue(all(x["state"] == "ended" for x in recovered["physical"]))
        count = len(self.tls.requests)
        value = newer.perform("body", "payload-0", first_grant)
        self.assertEqual(value["results"]["payload-0"], first["results"]["payload-0"])
        self.assertEqual(len(self.tls.requests), count)
        self.assertGreaterEqual(value["combined_application_debit"], expected["combined_application_debit"])
        self.assertEqual(value["combined_application_debit"], proof["debit"])
        self.rows.append(
            dict(fault=fault, proof=proof, recovered=recovered, after=value, child_exit=proc.returncode)
        )


class Receipts(Fixture):
    def test_actual_main_preview_validate_and_fault_sequence(self):
        r = self.make()
        plan = self.base / "plan.json"
        plan.write_bytes(encoded(r.plan))
        original_open, original_read, original_unlink = Path.open, Path.read_bytes, Path.unlink
        # Real buffer faults exercise write/flush/close, not a mocked main result.
        for fault in (
            "normal",
            "validate",
            "partial",
            "flush",
            "close",
            "fsync",
            "readback",
            "mismatch",
            "cleanup",
            "primary",
            "existing",
        ):
            dest = self.base / (fault + ".receipt")
            if fault == "existing":
                dest.write_bytes(b"OLD_RECEIPT")
            if fault == "normal":
                self.saved_source = dest

            class File:
                def __init__(self, f):
                    self.f = f

                def fileno(self):
                    return self.f.fileno()

                def write(self, b):
                    if fault == "partial":
                        return self.f.write(b[:10])
                    return self.f.write(b)

                def flush(self):
                    if fault == "flush":
                        raise OSError(5, "flush fixture")
                    return self.f.flush()

                def close(self):
                    if fault == "close":
                        raise OSError(5, "close fixture")
                    self.f.close()

            opened = []

            def open_file(path, *a, **kw):
                f = original_open(path, *a, **kw)
                if path == dest and a == ("xb",):
                    opened.append(f)
                    return File(f)
                return f

            def read_file(path):
                if path == dest:
                    if fault in ("readback", "cleanup"):
                        raise OSError(5, "readback fixture")
                    if fault == "mismatch":
                        return b"DIFFERENT"
                return original_read(path)

            def unlink(path, *a, **kw):
                if path == dest and fault == "cleanup":
                    raise OSError(5, "cleanup fixture")
                return original_unlink(path, *a, **kw)

            action = "validate" if fault == "validate" else "preview"
            argv = [
                action,
                "--plan",
                str(plan if fault != "primary" else self.base / "missing"),
                "--receipt",
                str(dest),
            ]
            out = io.StringIO()
            with contextlib.ExitStack() as stack:
                stack.enter_context(patch.object(Path, "open", open_file))
                stack.enter_context(patch.object(Path, "read_bytes", read_file))
                stack.enter_context(patch.object(Path, "unlink", unlink))
                if fault in ("fsync", "primary"):
                    stack.enter_context(
                        patch.object(cli.os, "fsync", side_effect=OSError(5, "fsync fixture"))
                    )
                with contextlib.redirect_stdout(out):
                    code = cli.main(argv)
            value = json.loads(out.getvalue())
            if fault == "close":
                self.assertTrue(os.fstat(opened[0].fileno()))  # genuinely retained FD
                opened[0].close()  # own harness cleanup only, after command outcome
            disk = dest.read_bytes() if dest.exists() else None
            if fault in ("normal", "validate"):
                self.assertEqual(code, 0, value)
                record = json.loads(disk)
                self.assertEqual(record["status"], "UNACKNOWLEDGED")
                self.assertFalse(record["receipt_saved"])
                self.assertIsNone(record["exit_code"])
                self.assertTrue(value["receipt_saved"])
                self.assertEqual(value["receipt_artifact"]["sha256"], hashlib.sha256(disk).hexdigest())
            else:
                self.assertEqual(code, 2, value)
                self.assertFalse(value["receipt_saved"])
                if fault == "existing":
                    self.assertEqual(disk, b"OLD_RECEIPT")
                elif fault == "cleanup":
                    record = json.loads(disk)
                    self.assertEqual(record["status"], "UNACKNOWLEDGED")
                    self.assertEqual(value["receipt_artifact"]["cleanup"], "UNKNOWN")
                    self.assertIn("receipt_cleanup", [x["phase"] for x in value["errors"]])
                else:
                    self.assertIsNone(disk)
                if fault == "primary":
                    self.assertEqual({x["phase"] for x in value["errors"]}, {"primary", "receipt"})
            self.rows.append(
                dict(
                    fault=fault,
                    exit=code,
                    stdout=value,
                    disk_sha256=hashlib.sha256(disk).hexdigest() if disk else None,
                )
            )

    def test_stdout_ack_failure_leaves_only_unacknowledged_record(self):
        r = self.make()
        plan = self.base / "ack-plan.json"
        plan.write_bytes(encoded(r.plan))
        dest = self.base / "ack.receipt"

        class BrokenAck:
            def write(self, data):
                raise BrokenPipeError("own ACK channel failure")

            def flush(self):
                pass

        with contextlib.redirect_stdout(BrokenAck()):
            with self.assertRaises(BrokenPipeError):
                cli.main(["preview", "--plan", str(plan), "--receipt", str(dest)])
        value = json.loads(dest.read_bytes())
        self.assertEqual(value["status"], "UNACKNOWLEDGED")
        self.assertIsNone(value["exit_code"])
        self.assertFalse(value["receipt_saved"])
        self.rows.append(dict(stdout_ack="BROKEN_PIPE", canonical=value))

    def test_old_plan_rejected_before_state_change(self):
        p = Path(os.environ["R36_PROJECT"]) / "artifacts/personal-local/06/20261104-upstream35/PLAN.json"
        original = p.read_bytes()
        plan = json.loads(original)
        root = self.base / "old-contract"
        with self.assertRaises(Refusal) as caught:
            ResearchRunner(root, self.host, plan)
        self.assertEqual(caught.exception.code, "UPSTREAM_CONTRACT")
        self.assertFalse(root.exists())
        self.assertEqual(p.read_bytes(), original)

    def test_real_runner_readback_and_independent_errors(self):
        # Real production CLI constructors, only Host.sample is an explicitly
        # synthetic seam. No connector calls/real telemetry for init/readback.
        from splime_research06.upstream_contract import CONTRACT

        project = Path(os.environ["R36_PROJECT"])
        plan = json.loads(
            (project / "artifacts/personal-local/06/20261104-upstream35/PLAN.json").read_bytes()
        )
        plan.update(
            version=3,
            contract=CONTRACT,
            implementation=self.tls.plan()["implementation"],
            store=str(self.base / "cli-real-store"),
        )
        planfile = self.base / "runner-plan.json"
        planfile.write_bytes(encoded(plan))
        original_host = HostAuthority
        original_runner_close = ResearchRunner.close

        def own_host(root, home):
            return original_host(root, home, sample=synthetic)

        def bad_host_close(host):
            original_host_close(host)
            raise OSError(5, "host cleanup fixture")

        def bad_runner_close(runner):
            original_runner_close(runner)
            raise OSError(5, "runner cleanup fixture")

        original_host_close = HostAuthority.close
        common = [
            "--plan",
            str(planfile),
            "--root",
            plan["store"],
            "--host",
            str(self.base / "cli-host"),
            "--home",
            str(self.base / "home"),
        ]
        first = None
        for action in ("init", "readback", "headers"):
            dest = self.base / (action + ".runner-receipt")
            out = io.StringIO()
            with contextlib.ExitStack() as stack:
                stack.enter_context(patch("spl.daemon.host_resources.HostAuthority", own_host))
                if action == "headers":
                    stack.enter_context(patch.object(original_host, "close", bad_host_close))
                    stack.enter_context(patch.object(ResearchRunner, "close", bad_runner_close))
                    stack.enter_context(
                        patch.object(cli.os, "fsync", side_effect=OSError(5, "receipt fsync fixture"))
                    )
                argv = [action, *common, "--receipt", str(dest)]
                if action == "headers":
                    argv.extend(["--resource", "payload-0", "--grant", "0" * 64])
                with contextlib.redirect_stdout(out):
                    code = cli.main(argv)
            value = json.loads(out.getvalue())
            if action == "init":
                self.assertEqual(code, 0, value)
                first = value["result"]
            elif action == "readback":
                self.assertEqual(code, 0, value)
                self.assertEqual(value["result"], first)
            else:
                self.assertEqual(code, 2, value)
                self.assertEqual(
                    {x["phase"] for x in value["errors"]},
                    {"primary", "runner_close", "host_close", "receipt"},
                    value,
                )
                self.assertEqual(value["result"], first)
                self.assertFalse(value["receipt_saved"])
            self.rows.append(dict(action=action, exit=code, stdout=value))
