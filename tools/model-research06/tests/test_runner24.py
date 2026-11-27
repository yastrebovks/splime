"""Review24 own TLS/file/SQLite scenarios; synthetic telemetry explicitly labelled."""

from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from spl.daemon import host_file_io as io
from spl.daemon.host_resources import HostAuthority
from spl.daemon.host_telemetry import inventory
from splime_research06.core import Refusal, encoded
from splime_research06.fixture_tls import TLSFixtureOrigin
from splime_research06.runner import Runner
from runner_fixtures import TLSFixture


def synthetic_sample(root):
    s = inventory(root)
    s["hardware"]["physical_memory_bytes"] = 32 << 30
    s["readings"]["available_memory"]["value"] = 16 << 30
    return s


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="runner24-")).resolve()
        self.tls = TLSFixture(self.base)
        home = self.base / "home"
        home.mkdir()
        self.host = HostAuthority(self.base / "host", home, sample=synthetic_sample)
        self.runners = []

    def make(self, plan=None, **kwargs):
        r = Runner(
            self.base / ("run" + str(len(self.runners))),
            self.host,
            self.tls.origin,
            plan or self.tls.plan(),
            **kwargs,
        )
        self.runners.append(r)
        return r

    def tearDown(self):
        for r in reversed(self.runners):
            if r.fds:
                r.close()
        self.host.close()
        self.tls.close()
        self.assertEqual(self.tls.errors, [])

    def completed(self, r):
        v = r.start()
        self.assertEqual(v["logical"], "completed", v)
        self.assertEqual(v["physical"][-1]["state"], "ended")
        return v

    def test_serial_archive_prefix_and_third_resource_one_lease(self):
        r = self.make(self.tls.plan(("archive", "gguf", "gguf")))
        v = self.completed(r)
        self.assertEqual(len(v["physical"]), 1)
        self.assertEqual(len(self.tls.requests), 3)
        self.assertEqual(
            v["combined_application_debit"], 3 * 17408 + len(self.tls.archive) + 2 * len(self.tls.prefix) + 3
        )
        self.assertEqual(v["connections"], 3)
        self.assertEqual(set(self.tls.snis), {"research.test"})
        self.assertTrue(
            all(
                x["runtime_qualified"] is False and x["production_payload_budget"] == 0
                for x in v["results"].values()
            )
        )
        with self.host.transaction() as c:
            rows = c.execute("SELECT * FROM file_io").fetchall()
            self.assertEqual(len(rows), 1)
            d = json.loads(rows[0]["demand"])
            self.assertGreaterEqual(d["tool_bytes"], 144 << 20)
            self.assertEqual(c.execute("SELECT count(*) FROM allocations").fetchone()[0], 0)
        before = v["combined_application_debit"]
        v2 = r.replay()
        self.assertEqual(v2["logical"], "completed")
        self.assertEqual(len(self.tls.requests), 3)
        self.assertEqual(v2["combined_application_debit"], before)
        self.assertNotEqual(v2["physical"][0]["key"], v2["physical"][1]["key"])
        self.assertEqual(v["results"], v2["results"])
        self.assertGreater(v2["retained"]["allocated_bytes"], 0)

    def test_native_default_admission(self):
        # This one uses unmodified native telemetry/default policy, separate from controls.
        self.host.sample = inventory
        r = self.make()
        sample = inventory(self.host.root)
        v = r.start()
        evidence = {
            "sample": sample,
            "policy": self.host.policy(),
            "receipt": v,
            "status": "PASS" if v["logical"] == "completed" else "ENVIRONMENT_BLOCKED",
        }
        (self.base / "native-default.json").write_bytes(encoded(evidence))
        if v["logical"] == "waiting":
            self.assertEqual(v["outcome"], "RESOURCE_WAIT")
            self.assertEqual(self.tls.requests, [])
        else:
            self.assertEqual(v["logical"], "completed", v)

    def test_low_actual_configured_policy_before_payload(self):
        limits = dict(self.host.policy()["limits"])
        low = dict(limits, memory_cap_bytes=1 << 20)
        self.host.mutate(
            "policy", dict(schema_version=1, operation_id="low", expected_revision=1, limits=low)
        )
        r = self.make()
        v = r.start()
        self.assertEqual(v["logical"], "waiting", v)
        self.assertEqual(self.tls.requests, [])
        self.assertEqual(v["combined_application_debit"], 0)
        self.host.mutate(
            "policy", dict(schema_version=1, operation_id="restore", expected_revision=2, limits=limits)
        )
        v = r.resume()
        self.assertEqual(v["logical"], "completed")
        self.assertEqual(len(v["physical"]), 2)

    def test_lost_begin_ack_no_start_compensation(self):
        r = self.make()

        def event(name):
            if name == "after-begin":
                raise OSError("own injected ACK loss")

        r.event = event
        v = r.start()
        self.assertEqual(v["logical"], "failed")
        self.assertEqual(self.tls.requests, [])
        self.assertEqual(v["physical"][-1]["state"], "ended")
        r.event = lambda _: None
        self.assertEqual(r.resume()["logical"], "completed")

    def test_before_after_begin_bind_start_faults(self):
        for boundary in ("before-begin", "after-begin", "after-bind", "before-start"):
            with self.subTest(boundary=boundary):
                r = self.make()
                r.event = lambda n, b=boundary: (_ for _ in ()).throw(RuntimeError(b)) if n == b else None
                v = r.start()
                self.assertEqual(v["physical"][-1]["state"], "ended")
                self.assertEqual(v["combined_application_debit"], 0)
                r.event = lambda _: None
                self.assertEqual(r.resume()["logical"], "completed")

    def test_finished_ack_loss_retains_guard_and_closed_facts(self):
        r = self.make()
        count = [0]

        def event(n):
            if n == "after-finish" and not count[0]:
                count[0] += 1
                raise OSError("lost finish ACK")

        r.event = event
        v = r.start()
        self.assertEqual(v["physical"][-1]["state"], "physical-settlement-pending")
        self.assertTrue(r.closed_facts)
        with self.assertRaises(Refusal):
            r.close()
        other = io.IOGuard(r.root / "control")
        try:
            self.assertFalse(other.acquire())
        finally:
            other.close()
        v = r.settle()
        self.assertEqual(v["logical"], "completed")
        self.assertEqual(v["physical"][-1]["state"], "ended")

    def test_publication_ack_replay_no_second_tree_or_parse(self):
        r = self.make()
        fired = [False]

        def fault(n):
            if n == "after-publication" and not fired[0]:
                fired[0] = True
                raise RuntimeError("own lost publication ACK")

        r.event = fault
        v = r.start()
        self.assertEqual(v["logical"], "failed")
        self.assertEqual(len(self.tls.requests), 1)
        job = r.state["resources"]["r-0"]["job"]
        self.assertTrue((r.root / "output" / job / "result.json").exists())
        r.event = lambda _: None
        v = r.resume()
        self.assertEqual(v["logical"], "completed", v)
        self.assertEqual(len(self.tls.requests), 2)
        self.assertEqual(r.state["resources"]["r-0"]["parses"], 1)
        self.assertEqual(r.state["resources"]["r-0"]["job"], job)
        self.assertEqual(len(list((r.root / "output").glob("job-*"))), 2)

    def test_cancel_fetch_parse_publication_request_then_ack(self):
        for boundary in ("before-send", "before-staging", "after-staging", "before-publication"):
            with self.subTest(boundary=boundary):
                r = self.make()

                def event(n, b=boundary):
                    if n == b:
                        v = r.cancel()
                        self.assertEqual(v["status"], "CANCEL_REQUEST_PENDING")
                        self.assertFalse(v["acknowledged"])

                r.event = event
                v = r.start()
                self.assertTrue(v["cancel_ack"])
                self.assertEqual(v["logical"], "cancelled", v)
                self.assertEqual(v["physical"][-1]["state"], "ended")
                before = v["combined_application_debit"]
                self.assertEqual(r.resume()["combined_application_debit"], before)

    def test_combined_credit_exact_boundary_and_no_refund(self):
        exact = 17408 + len(self.tls.archive) + 1
        for budget in (17407, 17408, exact - 1, exact):
            with self.subTest(budget=budget):
                r = self.make(self.tls.plan(("archive",), budget=budget))
                v = r.start()
                self.assertLessEqual(v["combined_application_debit"], budget)
                if budget == exact:
                    self.assertEqual(v["logical"], "completed")
                else:
                    self.assertEqual(v["outcome"], "APPLICATION_BUDGET")
                    before = v["combined_application_debit"]
                    v = r.resume()
                    self.assertGreaterEqual(v["combined_application_debit"], before)
                    self.assertNotEqual(v["logical"], "completed")

    def test_exact_redirect_and_retry_share_budget(self):
        plan = self.tls.plan(("archive",))
        r0 = plan["resources"][0]
        r0["path"] = "/redir"
        r0["edges"] = [["/redir", 302, "/archive"]]
        r = self.make(plan)
        v = self.completed(r)
        self.assertEqual(v["redirects"], 1)
        self.assertEqual(v["combined_application_debit"], 2 * 17408 + len(self.tls.archive) + 1)
        self.tls.mode = "retry-once"
        self.tls.requests.clear()
        r = self.make(self.tls.plan(("archive",)))
        v = self.completed(r)
        self.assertEqual(v["combined_application_debit"], 2 * 17408 + len(self.tls.archive) + 1)

    def test_real_tls_http_negative_matrix_cleanup(self):
        cases = {
            "etag": "HTTP_IDENTITY",
            "range": "HTTP_RANGE",
            "status": "HTTP_STATUS",
            "length": "HTTP_LENGTH_ENCODING",
            "encoding": "HTTP_LENGTH_ENCODING",
            "chunked": "UNSUPPORTED_BODY_FRAMING",
            "no-length": "UNSUPPORTED_BODY_FRAMING",
            "headers": "HEADER_LIMIT",
            "duplicate": "HTTP_HEADER",
            "short": "SHORT_BODY",
            "extra": "EXTRA_BODY",
            "hash": "HTTP_HASH",
            "redirect-other": "REDIRECT_POLICY",
            "redirect-absolute": "REDIRECT_POLICY",
            "redirect-loop": "REDIRECT_POLICY",
        }
        for mode, code in cases.items():
            with self.subTest(mode=mode):
                self.tls.mode = mode
                r = self.make(self.tls.plan(("gguf",)))
                v = r.start()
                self.assertEqual(v["outcome"], code, v)
                self.assertEqual(v["physical"][-1]["state"], "ended")
                self.assertFalse(list(r.session.root.glob("input-*")))

    def test_tls_wrong_leaf_hostname_context_and_dns(self):
        original = self.tls.origin
        for which in ("leaf", "hostname"):
            with self.subTest(which=which):
                origin = TLSFixtureOrigin(
                    self.tls.sock,
                    self.tls.nonce,
                    self.tls.paths,
                    hostname="wrong.test" if which == "hostname" else "research.test",
                    ca_pem=(self.base / "leaf.pem").read_text(),
                    leaf_sha256="a" * 64 if which == "leaf" else original.leaf_sha256,
                    resolution=((("wrong.test" if which == "hostname" else "research.test"), "127.0.0.1"),),
                )
                # The leaf is not a CA; trust it only for this controlled negative certificate check.
                r = Runner(
                    self.base / ("run" + str(len(self.runners))),
                    self.host,
                    origin,
                    self.tls.plan(("archive",)),
                )
                self.runners.append(r)
                v = r.start()
                self.assertIn(v["outcome"], ("FIXTURE_CERTIFICATE", "FIXTURE_TLS_VERIFY"))
        with self.assertRaises(Refusal):
            TLSFixtureOrigin(
                self.tls.sock,
                self.tls.nonce,
                self.tls.paths,
                hostname="research.test",
                ca_pem="bad",
                leaf_sha256="a" * 64,
                resolution=(("research.test", "127.0.0.2"),),
            )
        original.context.check_hostname = False
        try:
            with self.assertRaises(Refusal):
                self.make()
        finally:
            original.context.check_hostname = True

    def test_plan_and_endpoint_change_refuse_reopen_without_budget_reset(self):
        plan = self.tls.plan()
        r = self.make(plan)
        v = self.completed(r)
        root = r.root
        r.close()
        altered = deepcopy(plan)
        altered["resources"][0]["etag"] = '"changed"'
        with self.assertRaises(Refusal) as e:
            Runner(root, self.host, self.tls.origin, altered, reopen=True)
        self.assertEqual(e.exception.code, "RUNNER_IDENTITY_CHANGED")
        r2 = Runner(root, self.host, self.tls.origin, plan, reopen=True)
        self.runners.append(r2)
        self.assertEqual(r2.readback()["combined_application_debit"], v["combined_application_debit"])
        self.assertEqual(r2.readback()["logical"], "completed")

    def test_foreign_sentinel_root_change_and_strict_cap(self):
        plan = self.tls.plan()
        plan["strict_physical_disk"] = True
        with self.assertRaises(Refusal):
            self.make(plan)
        r = self.make()
        sentinel = r.root / "output" / "foreign"
        sentinel.write_bytes(b"untouched")
        v = r.start()
        self.assertEqual(v["outcome"], "RUNNER_OUTPUT_UNKNOWN")
        self.assertEqual(sentinel.read_bytes(), b"untouched")
        self.assertEqual(self.tls.requests, [])

    def test_actual_child_crash_debit_resume_same_fixture(self):
        # Inherited exact own listener FD, same live parent TLS server/CA/nonce.
        plan = self.tls.plan()
        root = self.base / "crash-run"
        home = self.base / "crash-home"
        home.mkdir()
        config = {
            "root": str(root),
            "host": str(self.base / "crash-host"),
            "home": str(home),
            "plan": plan,
            "fd": self.tls.sock.fileno(),
            "nonce": self.tls.nonce,
            "paths": list(self.tls.paths),
            "ca": self.tls.origin.context.get_ca_certs(binary_form=True)[0].hex(),
            "leaf": self.tls.origin.leaf_sha256,
        }
        path = self.base / "child-config.json"
        path.write_bytes(encoded(config))
        child = Path(__file__).with_name("runner_child.py")
        p = subprocess.run(
            [sys.executable, "-B", str(child), str(path), "after-body-credit"],
            pass_fds=(self.tls.sock.fileno(),),
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(p.returncode, 71, p.stderr.decode())
        own = HostAuthority(self.base / "crash-host", home, sample=synthetic_sample)
        try:
            r = Runner(root, own, self.tls.origin, plan, reopen=True)
            before = r.readback()
            self.assertGreater(before["combined_application_debit"], 0)
            self.assertEqual(len(self.tls.requests), 1)  # Constructor did not resume.
            try:
                v = r.resume()
                self.assertEqual(v["logical"], "completed", v)
                self.assertGreater(v["combined_application_debit"], before["combined_application_debit"])
                self.assertEqual(v["physical"][0]["settlement"], "recovered_io_ended")
            finally:
                r.close()
        finally:
            own.close()

    def test_disk_census_includes_roots_inputs_metadata_and_rounding(self):
        r = self.make()
        self.completed(r)
        # Independent metadata-only census while the next replay holds admission.
        checked = []

        def event(name):
            if name == "before-resource" and not checked:
                measured = r._disk()
                count = 1
                allocated = r.root.lstat().st_blocks * 512
                logical = 0
                charge = 4096
                for parent, dirs, files in os.walk(r.root):
                    for item in dirs + files:
                        p = Path(parent) / item
                        s = p.lstat()
                        count += 1
                        allocated += s.st_blocks * 512
                        if p.is_file():
                            logical += s.st_size
                            charge += max(4096, ((s.st_size + 4095) // 4096) * 4096)
                        else:
                            charge += 4096
                self.assertEqual(measured["objects"], count)
                self.assertEqual(measured["allocated_bytes"], allocated)
                self.assertEqual(measured["logical_bytes"], logical)
                self.assertEqual(measured["conditional_charge_bytes"], charge)
                checked.append(measured)

        r.event = event
        self.assertEqual(r.replay()["logical"], "completed")
        self.assertEqual(len(checked), 1)
