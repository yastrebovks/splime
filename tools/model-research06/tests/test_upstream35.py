"""G2 scenario oracles exercise real entrypoints. Telemetry controls are synthetic."""

from copy import deepcopy
import json
import socket
import ssl
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from spl.daemon.host_resources import HostAuthority
from capacity42 import sample as synthetic
from splime_research06.core import Clock, Refusal, digest, encoded
from splime_research06.upstream import ResearchRunner
from splime_research06.upstream_contract import (
    CONTRACT,
    checked_plan,
    authorization,
    envelope,
    url_policy,
    request_bytes,
    connection_credit,
)
from splime_research06.upstream_connector import Connector, FixtureConnector
from upstream35_fixtures import OwnTLS


class Base(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="g2-control-")).resolve()
        self.tls = OwnTLS(self.base)
        home = self.base / "home"
        home.mkdir()
        self.host = HostAuthority(self.base / "host", home, sample=synthetic)
        self.runners = []

    def tearDown(self):
        for r in reversed(self.runners):
            if r.fds:
                r.close()
        self.host.close()
        self.tls.close()
        self.assertEqual(self.tls.errors, [])

    def make(self, plan=None, **kw):
        plan = plan or self.tls.plan()
        root = self.base / f"run{len(self.runners)}"
        plan["store"] = str(root)
        r = ResearchRunner(root, self.host, plan, connector=FixtureConnector(self.tls.origin), **kw)
        self.runners.append(r)
        return r

    def approve(self, r, key, phase="headers", target=None, observation=None):
        resource = r.resource(key)
        record = authorization(
            r.plan,
            resource,
            phase,
            target or resource["url"],
            observation=observation,
            approval="EXPLICIT OWN SYNTHETIC TEST APPROVAL",
        )
        return r.authorize(key, record)

    def header(self, r, key):
        grant = self.approve(r, key)
        result = r.perform("headers", key, grant)
        self.assertEqual(result["logical"], "completed", result)
        return r.state["resources"][key]["header_observation"]["observation"]

    def body(self, r, key):
        h = self.header(r, key)
        g = self.approve(r, key, "body", observation=h)
        return r.perform("body", key, g)


class PlanAuthorization(Base):
    def test_full_payload_binding_includes_non_python_sdk_assets(self):
        from splime_research06.upstream_contract import verify_implementation

        plan = self.tls.plan(("archive",))
        self.assertEqual(len(plan["implementation"]["sdk_payload"]), 212)
        self.assertIn("personal/console/local/app.js", plan["implementation"]["sdk_payload"])
        self.assertIn("py.typed", plan["implementation"]["sdk_payload"])
        verify_implementation(plan)
        bad = deepcopy(plan)
        del bad["implementation"]["sdk_payload"]["personal/console/local/app.js"]
        with self.assertRaises(Refusal):
            verify_implementation(bad)

    def test_closed_contract_drift_and_old_plan_before_state(self):
        plan = self.tls.plan()
        self.assertEqual(envelope(plan["resources"]), plan["budget"])
        for path, value in [("version", 1), ("strict_host_total", True), ("budget", plan["budget"] + 1)]:
            bad = deepcopy(plan)
            bad[path] = value
            with self.assertRaises(Refusal):
                self.make(bad)
        self.assertEqual(self.tls.requests, [])
        self.assertFalse(list(self.base.glob("run*")))

    def test_missing_foreign_tampered_auth_no_payload(self):
        r = self.make()
        with self.assertRaises(Refusal):
            r.perform("headers", "payload-0", "a" * 64)
        rec = authorization(
            r.plan, r.resource("payload-0"), "headers", r.resource("payload-0")["url"], approval="own"
        )
        for k, v in [
            ("operation", "op-" + "a" * 32),
            ("phase", "body"),
            ("revision", "different"),
            ("range", "bytes=0-9"),
            ("version", 2),
        ]:
            bad = dict(rec)
            bad[k] = v
            with self.assertRaises(Refusal):
                r.authorize("payload-0", bad)
        self.assertEqual(self.tls.requests, [])
        self.assertEqual(r.db.execute("SELECT debit FROM policy").fetchone()[0], 0)

    def test_preview_json_cannot_create_authority_or_fixture_switch(self):
        plan = self.tls.plan()
        with self.assertRaises(Refusal):
            ResearchRunner(self.base / "denied", self.host, plan)
        self.assertFalse((self.base / "denied").exists())
        for url in [
            "http://github.com/x",
            "https://u:p@github.com/x",
            "https://github.com/x?token=a",
            "https://github.com:444/x",
            "https://github.com/x#fragment",
        ]:
            with self.assertRaises(Refusal):
                url_policy(url)

    def test_auth_write_error_no_grant(self):
        r = self.make()
        r.db.execute("PRAGMA query_only=ON")
        with self.assertRaises(sqlite3.Error):
            self.approve(r, "payload-0")
        r.db.execute("PRAGMA query_only=OFF")
        self.assertEqual(r.db.execute("SELECT count(*) FROM authorizations").fetchone()[0], 0)
        self.assertEqual(self.tls.requests, [])

    def test_another_session_root_cannot_reset_same_plan_budget(self):
        r = self.make(self.tls.plan(("archive",)))
        self.header(r, "payload-0")
        with self.assertRaises(Refusal):
            ResearchRunner(
                self.base / "other", self.host, r.plan, connector=FixtureConnector(self.tls.origin)
            )
        self.assertFalse((self.base / "other").exists())
        self.assertEqual(r.readback()["combined_application_debit"], connection_credit())

    def test_reopen_drift_leaves_ledger_exact(self):
        r = self.make(self.tls.plan(("archive",)))
        self.header(r, "payload-0")
        root = r.root
        plan = deepcopy(r.plan)
        dbpath = r.session.root / "ledger.sqlite"
        r.close()
        before = digest(dbpath.read_bytes())
        plan["resources"][0]["revision"] = "drift"
        with self.assertRaises(Refusal):
            ResearchRunner(root, self.host, plan, connector=FixtureConnector(self.tls.origin), reopen=True)
        self.assertEqual(digest(dbpath.read_bytes()), before)

    def test_unknown_redirect_separate_exact_target_cycle_and_head_unsupported(self):
        plan = self.tls.plan(("archive",))
        plan["resources"][0]["url"] = self.tls.url("/redirect")
        r = self.make(plan)
        h = self.header(r, "payload-0")
        obs = r.session.observation(h)
        self.assertEqual(len(self.tls.requests), 1)
        self.assertEqual(obs["location"], self.tls.url("/target"))
        with self.assertRaises(Refusal):
            self.approve(r, "payload-0", "body", target=self.tls.url("/redirect"), observation=h)
        grant = self.approve(r, "payload-0", target=self.tls.url("/target"), observation=h)
        value = r.perform("headers", "payload-0", grant)
        self.assertEqual(value["logical"], "completed")
        with self.assertRaises(Refusal):
            self.approve(r, "payload-0", target=self.tls.url("/redirect"))
        self.assertTrue(all(q["method"] == "HEAD" for q in self.tls.requests))
        self.tls.modes["/archive"] = "head-unsupported"
        r2 = self.make(self.tls.plan(("archive",)))
        h = self.header(r2, "payload-0")
        with self.assertRaises(Refusal):
            self.approve(r2, "payload-0", "body", observation=h)


class Responses(Base):
    def test_request_and_header_exact_boundary(self):
        r = self.make(self.tls.plan(("archive",)))
        resource = r.resource("payload-0")
        url = "https://github.com/"
        base = len(request_bytes(resource, url, "headers"))
        exact = url + "a" * (CONTRACT["request_credit"] - base)
        self.assertEqual(len(request_bytes(resource, exact, "headers")), CONTRACT["request_credit"])
        with self.assertRaises(Refusal):
            request_bytes(resource, exact + "a", "headers")

        class Reader:
            def __init__(self, b):
                self.b = b
                self.n = 0

            def recv(self, n):
                self.n += 1
                out = self.b[:n]
                self.b = self.b[n:]
                return out

        prefix = b"HTTP/1.1 200 OK\r\nX-Pad: "
        end = b'\r\nContent-Length: 1\r\nETag: "a"\r\n\r\n'
        exact = prefix + b"x" * (16384 - len(prefix) - len(end)) + end
        reader = Reader(exact)
        self.assertEqual(r.session._headers(reader, Clock(5))[0], 200)
        self.assertEqual(reader.n, 16384)
        reader = Reader(exact[:-4] + b"x" + exact[-4:])
        with self.assertRaises(Refusal):
            r.session._headers(reader, Clock(5))
        self.assertEqual(reader.n, 16384)

    def test_header_then_body_drift_matrix_no_uncredited_body(self):
        cases = {
            "status": "RESPONSE_STATUS",
            "length": "RESPONSE_LENGTH",
            "range": "RESPONSE_RANGE",
            "etag": "RESPONSE_IDENTITY",
            "weak": "STRONG_VALIDATOR_REQUIRED",
            "chunked": "RESPONSE_FRAMING",
            "encoding": "RESPONSE_FRAMING",
            "no-length": "RESPONSE_FRAMING",
            "duplicate": "HTTP_HEADER",
            "headers": "HEADER_LIMIT",
            "short": "SHORT_BODY",
            "extra": "EXTRA_BODY",
        }
        for mode, code in cases.items():
            with self.subTest(mode=mode):
                self.tls.modes.clear()
                r = self.make(self.tls.plan(("gguf",)))
                h = self.header(r, "payload-0")
                g = self.approve(r, "payload-0", "body", observation=h)
                self.tls.modes[("GET", "/p1")] = mode
                v = r.perform("body", "payload-0", g)
                self.assertEqual(v["outcome"], code, v)
                self.assertEqual(v["physical"][-1]["state"], "ended")
                self.assertFalse(list(r.session.root.glob("input-*")))

    def test_archive_digest_failure_prefix_digest_not_full_hash(self):
        r = self.make(self.tls.plan(("archive",)))
        h = self.header(r, "payload-0")
        g = self.approve(r, "payload-0", "body", observation=h)
        self.tls.modes[("GET", "/archive")] = "hash"
        self.assertEqual(r.perform("body", "payload-0", g)["outcome"], "HTTP_HASH")
        self.tls.modes.clear()
        r2 = self.make(self.tls.plan(("gguf",)))
        v = self.body(r2, "payload-0")
        self.assertEqual(v["logical"], "completed", v)
        report = json.loads(
            (r2.root / "output" / r2.state["resources"]["payload-0"]["job"] / "result.json").read_bytes()
        )
        self.assertEqual(report["hash_scope"]["full_file_integrity"], "NOT_VERIFIED")
        self.assertNotEqual(report["hash_scope"]["observed_sha256"], r2.resource("payload-0")["full_sha256"])


class BudgetRecovery(Base):
    def test_attempt_work_and_append_caps_exact_and_one_beyond(self):
        r = self.make(self.tls.plan(("archive",)))
        resource = r.resource("payload-0")
        for i in range(48):
            rec = authorization(r.plan, resource, "headers", resource["url"], approval=f"own approval {i}")
            r.authorize(resource["id"], rec)
        rec = authorization(r.plan, resource, "headers", resource["url"], approval="one beyond")
        with self.assertRaises(Refusal):
            r.authorize(resource["id"], rec)
        self.assertEqual(r.db.execute("SELECT count(*) FROM authorizations").fetchone()[0], 48)
        for i in range(4):
            r.session.credit(resource, "headers", self.tls.url(f"/p{i + 1}"))
        before = r.readback()["combined_application_debit"]
        with self.assertRaises(Refusal):
            r.session.credit(resource, "headers", self.tls.url("/p5"))
        self.assertEqual(r.readback()["combined_application_debit"], before)
        r.db.execute("UPDATE stage_policy SET work=2395")
        r.db.commit()
        r.session.work(5)
        with self.assertRaises(Refusal):
            r.session.work(1)
        self.assertEqual(r.db.execute("SELECT work FROM stage_policy").fetchone()[0], 2400)
        self.assertEqual(self.tls.requests, [])

    def test_explicit_retry_exhaustion_and_no_refund(self):
        r = self.make(self.tls.plan(("gguf",)))
        h = self.header(r, "payload-0")
        g = self.approve(r, "payload-0", "body", observation=h)
        self.tls.modes[("GET", "/p1")] = "short"
        for i in range(3):
            self.assertEqual(r.perform("body", "payload-0", g)["outcome"], "SHORT_BODY")
        count = len(self.tls.requests)
        before = r.readback()["combined_application_debit"]
        self.assertEqual(r.perform("body", "payload-0", g)["outcome"], "ATTEMPTS_EXHAUSTED")
        self.assertEqual(len(self.tls.requests), count)
        self.assertEqual(r.readback()["combined_application_debit"], before)

    def test_budget_exact_and_one_short_with_reopen(self):
        size = len(self.tls.payloads["/archive"])
        exact = 2 * connection_credit() + size + 1
        for budget in (connection_credit() - 1, connection_credit(), exact - 1, exact):
            with self.subTest(budget=budget):
                plan = self.tls.plan(("archive",))
                plan["budget"] = budget
                r = self.make(plan)
                g = self.approve(r, "payload-0")
                v = r.perform("headers", "payload-0", g)
                if budget < connection_credit():
                    self.assertEqual(v["outcome"], "APPLICATION_BUDGET")
                    continue
                h = r.state["resources"]["payload-0"]["header_observation"]["observation"]
                g = self.approve(r, "payload-0", "body", observation=h)
                v = r.perform("body", "payload-0", g)
                self.assertLessEqual(v["combined_application_debit"], budget)
                self.assertEqual(v["logical"] == "completed", budget == exact, v)
                debit = v["combined_application_debit"]
                root = r.root
                r.close()
                reopened = ResearchRunner(
                    root, self.host, plan, connector=FixtureConnector(self.tls.origin), reopen=True
                )
                self.runners.append(reopened)
                self.assertEqual(reopened.readback()["combined_application_debit"], debit)

    def test_six_resources_replay_index_not_embedded_no_duplicate_get(self):
        r = self.make()
        for key in [x["id"] for x in r.plan["resources"]]:
            self.assertEqual(self.body(r, key)["logical"], "completed")
        before = r.readback()
        gets = len(self.tls.requests)
        v = r.perform("replay")
        self.assertEqual(v["logical"], "completed", v)
        self.assertEqual(len(self.tls.requests), gets)
        self.assertEqual(v["combined_application_debit"], before["combined_application_debit"])
        self.assertEqual(v["results"], before["results"])
        self.assertEqual(len(v["results"]), 6)
        self.assertLess(len(encoded(r.state)), 131072)
        self.assertNotIn("observations", encoded(r.state).decode())
        self.assertEqual(
            r.db.execute("SELECT count(*) FROM resources WHERE state='complete'").fetchone()[0], 6
        )
        with self.host.transaction() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM file_io WHERE state!='ended'").fetchone()[0], 0)

    def test_cancel_credit_and_lost_publication_ack_no_reparse(self):
        r = self.make(self.tls.plan(("archive",)))
        h = self.header(r, "payload-0")
        g = self.approve(r, "payload-0", "body", observation=h)
        r.event = lambda n: r.cancel() if n == "after-body-credit" else None
        v = r.perform("body", "payload-0", g)
        self.assertEqual(v["logical"], "cancelled", v)
        self.assertTrue(v["cancel_ack"])
        self.assertGreater(v["combined_application_debit"], 2 * connection_credit())
        with self.assertRaises(Refusal):
            r.perform("body", "payload-0", g)
        r2 = self.make(self.tls.plan(("archive",)))
        h = self.header(r2, "payload-0")
        g = self.approve(r2, "payload-0", "body", observation=h)
        r2.event = lambda n: (
            (_ for _ in ()).throw(RuntimeError("lost ACK")) if n == "after-publication" else None
        )
        v = r2.perform("body", "payload-0", g)
        before = len(self.tls.requests)
        self.assertEqual(v["logical"], "failed")
        r2.event = lambda _: None
        v = r2.perform("body", "payload-0", g)
        self.assertEqual(v["logical"], "completed", v)
        self.assertEqual(len(self.tls.requests), before)
        self.assertEqual(r2.state["resources"]["payload-0"]["parses"], 1)

    def test_unknown_census_preserves_primary_and_published_results(self):
        r = self.make(self.tls.plan(("archive",)))
        self.body(r, "payload-0")
        original = deepcopy(r.readback()["results"])
        sentinel = r.root / "output" / "foreign"
        sentinel.write_bytes(b"OWN TEST FOREIGN SENTINEL")
        v = r.perform("replay")
        self.assertIsNotNone(v["accounting_failure"])
        self.assertEqual(v["retained_status"], "UNKNOWN")
        self.assertEqual(v["results"], original)
        self.assertEqual(sentinel.read_bytes(), b"OWN TEST FOREIGN SENTINEL")
        with self.assertRaises(Refusal):
            r.perform("replay")


class ConnectorPolicy(unittest.TestCase):
    def test_mixed_private_public_dns_and_no_second_resolution(self):
        connector = Connector()
        for addresses in [("8.8.8.8", "127.0.0.1"), ("10.0.0.1",), ("169.254.1.1",), ("::ffff:8.8.8.8",)]:
            with self.subTest(addresses=addresses):
                connector._resolve = lambda h, p, a=addresses: [
                    (socket.AF_INET, socket.SOCK_STREAM, 6, "", (x, 443)) for x in a
                ]
                with self.assertRaises(Refusal):
                    connector._addresses("github.com", 443, Clock(5))
        connector._resolve = lambda h, p: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]
        self.assertEqual(connector._addresses("github.com", 443, Clock(5))[0][4], ("8.8.8.8", 443))

    def test_cancel_resolver_retains_unknown_until_actual_join(self):
        connector = Connector()
        started = threading.Event()
        release = threading.Event()
        cancel = threading.Event()

        def resolve(h, p):
            started.set()
            release.wait(3)
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]

        connector._resolve = resolve
        cancel.set()
        try:
            with self.assertRaises(Refusal):
                connector._addresses("github.com", 443, Clock(5, cancel.is_set))
            self.assertTrue(started.wait(1))
            self.assertFalse(connector.end_proven)
            with self.assertRaises(Refusal):
                connector.valid()
        finally:
            release.set()
            connector.resolver.join(3)
        self.assertTrue(connector.observe_owned_end())

    def test_numeric_before_after_tls_sni_ca_and_close(self):
        class Sock:
            def __init__(self, peer):
                self.peer = peer
                self.closed = False
                self.target = None

            def connect(self, target):
                self.target = target

            def settimeout(self, x):
                pass

            def getpeername(self):
                return self.peer

            def close(self):
                self.closed = True

            def version(self):
                return "TLSv1.3"

        for before, after in [("8.8.8.8", "8.8.8.8"), ("1.1.1.1", "8.8.8.8"), ("8.8.8.8", "1.1.1.1")]:
            c = Connector()
            raw = Sock((before, 443))
            tls = Sock((after, 443))
            snis = []
            c._resolve = lambda h, p: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]
            c._new_socket = lambda f: raw

            class Context:
                check_hostname = True
                verify_mode = ssl.CERT_REQUIRED
                minimum_version = ssl.TLSVersion.TLSv1_2

                def wrap_socket(self, s, server_hostname):
                    snis.append(server_hostname)
                    return tls

            c._context = Context
            if before == after == "8.8.8.8":
                self.assertIs(c.connect("https://github.com/x", Clock(5)), tls)
                self.assertEqual(snis, ["github.com"])
                self.assertEqual(raw.target, ("8.8.8.8", 443))
                c.close_owned()
                self.assertTrue(c.end_proven)
            else:
                with self.assertRaises(Refusal):
                    c.connect("https://github.com/x", Clock(5))
                self.assertTrue(raw.closed)


class Recovery(Base):
    def test_actual_stream_reader_close_failure_keeps_hold_until_child_exit(self):
        import subprocess
        import sys

        r = self.make(self.tls.plan(("archive",)))
        self.body(r, "payload-0")
        first = r.readback()
        root, plan = r.root, r.plan
        r.close()
        cfg = dict(
            plan=plan,
            root=str(root),
            host=str(self.host.root),
            home=str(self.base / "home"),
            fd=self.tls.sock.fileno(),
            nonce=self.tls.origin.nonce,
            paths=list(self.tls.origin.paths),
            ca=ssl.DER_cert_to_PEM_cert(self.tls.origin.context.get_ca_certs(binary_form=True)[0]),
            leaf=self.tls.origin.leaf_sha256,
            source=str(Path(__file__).parents[1] / "src"),
            boundary="unused",
            fault="stream-close",
            proof=str(self.base / "close-proof.json"),
        )
        path = self.base / "close-config.json"
        path.write_bytes(encoded(cfg))
        mode = "installed" if "site-packages" in str(__import__("splime_research06").__file__) else "source"
        self.host.close()
        proc = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                str(Path(__file__).with_name("upstream35_child.py")),
                mode,
                str(path),
            ],
            pass_fds=(self.tls.sock.fileno(),),
            capture_output=True,
            timeout=30,
        )
        self.host = HostAuthority(self.base / "host", self.base / "home", sample=synthetic)
        (self.base / "close-child.stdout").write_bytes(proc.stdout)
        (self.base / "close-child.stderr").write_bytes(proc.stderr)
        self.assertEqual(proc.returncode, 73, proc.stderr.decode())
        proof = json.loads((self.base / "close-proof.json").read_bytes())
        self.assertTrue(proof["live_fd"] and proof["close_refused"])
        count = len(self.tls.requests)
        newer = ResearchRunner(
            root, self.host, plan, connector=FixtureConnector(self.tls.origin), reopen=True
        )
        self.runners.append(newer)
        value = newer.perform("replay")
        self.assertEqual(value["logical"], "completed", value)
        self.assertEqual(len(self.tls.requests), count)
        self.assertEqual(value["results"], first["results"])
        self.assertEqual(value["combined_application_debit"], first["combined_application_debit"])

    def test_input_commit_ack_recover_without_second_get(self):
        r = self.make(self.tls.plan(("archive",)))
        h = self.header(r, "payload-0")
        g = self.approve(r, "payload-0", "body", observation=h)
        r.event = lambda n: (
            (_ for _ in ()).throw(RuntimeError("input ACK lost")) if n == "after-input-commit" else None
        )
        value = r.perform("body", "payload-0", g)
        self.assertEqual(value["logical"], "failed")
        count = len(self.tls.requests)
        r.event = lambda _: None
        value = r.perform("body", "payload-0", g)
        self.assertEqual(value["logical"], "completed", value)
        self.assertEqual(len(self.tls.requests), count)

    def test_real_sqlite_credit_commit_and_ack_fault(self):
        for boundary in ("before", "after"):
            with self.subTest(boundary=boundary):
                r = self.make(self.tls.plan(("archive",)))
                grant = self.approve(r, "payload-0")
                db = r.session.db

                class Proxy:
                    armed = False
                    done = False

                    def __getattr__(self, name):
                        return getattr(db, name)

                    def execute(self, sql, *a):
                        if sql.startswith("INSERT INTO attempts"):
                            self.armed = True
                        return db.execute(sql, *a)

                    def commit(self):
                        if self.armed and not self.done:
                            self.done = True
                            if boundary == "after":
                                db.commit()
                            raise sqlite3.OperationalError("own " + boundary + " COMMIT fault")
                        return db.commit()

                proxy = Proxy()
                r.session.db = proxy
                before = len(self.tls.requests)
                value = r.perform("headers", "payload-0", grant)
                self.assertEqual(value["logical"], "failed", value)
                self.assertEqual(len(self.tls.requests), before)
                debit = value["combined_application_debit"]
                self.assertEqual(debit, connection_credit() if boundary == "after" else 0)
                self.assertEqual(
                    r.db.execute("SELECT count(*) FROM attempts").fetchone()[0], int(boundary == "after")
                )

    def test_actual_child_crash_credit_reopen_positive_controller_end(self):
        import subprocess
        import sys

        plan = self.tls.plan(("archive",))
        r = self.make(plan)
        h = self.header(r, "payload-0")
        grant = self.approve(r, "payload-0", "body", observation=h)
        root = r.root
        r.close()
        cfg = dict(
            plan=plan,
            root=str(root),
            host=str(self.host.root),
            home=str(self.base / "home"),
            grant=grant,
            fd=self.tls.sock.fileno(),
            nonce=self.tls.origin.nonce,
            paths=list(self.tls.origin.paths),
            ca=ssl.DER_cert_to_PEM_cert(self.tls.origin.context.get_ca_certs(binary_form=True)[0]),
            leaf=self.tls.origin.leaf_sha256,
            source=str(Path(__file__).parents[1] / "src"),
            boundary="after-body-credit",
        )
        path = self.base / "crash-config.json"
        path.write_bytes(encoded(cfg))
        mode = "installed" if "site-packages" in str(__import__("splime_research06").__file__) else "source"
        self.host.close()  # Transfer the one own authority, do not bypass its owner lock.
        proc = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                str(Path(__file__).with_name("upstream35_child.py")),
                mode,
                str(path),
            ],
            pass_fds=(self.tls.sock.fileno(),),
            capture_output=True,
            timeout=30,
        )
        self.host = HostAuthority(self.base / "host", self.base / "home", sample=synthetic)
        (self.base / "child.stdout").write_bytes(proc.stdout)
        (self.base / "child.stderr").write_bytes(proc.stderr)
        self.assertEqual(proc.returncode, 73, proc.stderr.decode())
        count = len(self.tls.requests)
        newer = ResearchRunner(
            root, self.host, plan, connector=FixtureConnector(self.tls.origin), reopen=True
        )
        self.runners.append(newer)
        before = newer.readback()["combined_application_debit"]
        self.assertGreater(before, 2 * connection_credit())
        self.assertEqual(len(self.tls.requests), count)
        value = newer.perform("body", "payload-0", grant)
        self.assertEqual(value["logical"], "completed", value)
        self.assertGreater(value["combined_application_debit"], before)
        self.assertEqual(value["physical"][-2]["settlement"], "recovered_io_ended")

    def test_late_dns_end_holds_host_until_join_and_cancel_ack(self):
        r = self.make(self.tls.plan(("archive",)))
        h = self.header(r, "payload-0")
        g = self.approve(r, "payload-0", "body", observation=h)
        release = threading.Event()

        class Late(FixtureConnector):
            def _resolve(self, host, port):
                r.cancel()
                release.wait(3)
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]

            def connect(self, url, clock):
                return self._addresses("github.com", 443, clock)

        connector = Late(self.tls.origin)
        r.connector = connector
        r.session.connector = connector
        r.origin.connector = connector
        try:
            value = r.perform("body", "payload-0", g)
            self.assertEqual(value["physical"][-1]["state"], "physical-end-unknown", value)
            with self.assertRaises(Refusal):
                r.close()
            with self.assertRaises(Refusal):
                r.perform("body", "payload-0", g)
        finally:
            release.set()
            connector.resolver.join(3)
        value = r.settle()
        self.assertEqual(value["physical"][-1]["state"], "ended", value)
        self.assertTrue(value["cancel_ack"])
        self.assertEqual(value["logical"], "cancelled")


class StreamingPublication(Base):
    def test_insufficient_prefix_is_typed_without_larger_range(self):
        self.tls.payloads["/p1"] = b"GGUF" + b"\x03\0\0\0"
        r = self.make(self.tls.plan(("gguf",)))
        v = self.body(r, "payload-0")
        self.assertEqual(v["logical"], "completed", v)
        self.assertEqual(v["results"]["payload-0"]["status"], "BLOCKED")
        self.assertEqual(v["results"]["payload-0"]["failures"][0]["code"], "INCOMPLETE_PREFIX")
        self.assertEqual([q["method"] for q in self.tls.requests], ["HEAD", "GET"])

    def test_maximal_streaming_six_inputs_512members_256mib_and_replay(self):
        import resource

        before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        self.tls.maximal()
        r = self.make()
        for resource_row in r.plan["resources"]:
            result = self.body(r, resource_row["id"])
            self.assertEqual(result["logical"], "completed", result)
        value = r.readback()
        count = len(self.tls.requests)
        replay = r.perform("replay")
        self.assertEqual(replay["logical"], "completed", replay)
        self.assertEqual(len(self.tls.requests), count)
        self.assertEqual(value["results"], replay["results"])
        self.assertEqual(r.db.execute("SELECT count(*) FROM owned_index").fetchone()[0], 512)
        self.assertLess(r.db.execute("SELECT length(state) FROM runner").fetchone()[0], 131072)
        self.assertLess(replay["retained"]["allocated_bytes"], CONTRACT["allocated_cap"])
        self.assertLessEqual(replay["retained"]["objects"], 600)
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        scale = 1 if __import__("sys").platform == "darwin" else 1024
        self.assertLess((peak - before) * scale, CONTRACT["incremental_bytes"])
        (self.base / "measured-streaming.json").write_bytes(
            encoded(
                dict(
                    before_ru_maxrss=before,
                    after_ru_maxrss=peak,
                    scale=scale,
                    profile_incremental=CONTRACT["incremental_bytes"],
                    receipt=replay,
                    synthetic_inert_expanded_bytes=268435456,
                    members=512,
                )
            )
        )

    def test_max_archive_input_and_overlimit_refusal(self):
        self.tls.payloads["/archive"] = b"A" * 16548497
        r = self.make(self.tls.plan(("archive",)))
        value = self.body(r, "payload-0")
        self.assertEqual(value["logical"], "completed", value)
        self.assertEqual(value["results"]["payload-0"]["status"], "FAILED")
        self.assertEqual(r.db.execute("SELECT written FROM resources").fetchone()[0], 16548497)
        bad = self.tls.plan(("archive",))
        bad["resources"][0]["bytes"] += 1
        bad["resources"][0]["full_bytes"] += 1
        with self.assertRaises(Refusal):
            checked_plan(bad)


if __name__ == "__main__":
    unittest.main()
