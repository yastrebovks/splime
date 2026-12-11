"""Signed-CDN compatibility: exact raw targets and staged authority, isolated inert TLS."""

from copy import deepcopy
import contextlib
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from spl.daemon.host_resources import HostAuthority
from spl.personal.model_catalog import ModelError
from spl.personal.model_transport import HTTPTransport, PRODUCTION_HOSTS
from splime_research06 import upstream_cli as cli
from splime_research06.core import Refusal, digest, encoded
from splime_research06.upstream import ResearchRunner
from splime_research06.upstream_connector import Connector, FixtureConnector
from splime_research06.upstream_contract import (
    CONTRACT,
    authorization,
    checked_plan,
    connection_credit,
    envelope,
    human_view,
    request_bytes,
    url_policy,
)
from capacity42 import sample
from upstream35_fixtures import OwnTLS

QUERY = "X-Amz-Signature=synthetic%2Fab%2f&part=2&part=1&Policy=TEST%2BONLY%3D"
SIGNED = "/target?" + QUERY


class SignedFixture(FixtureConnector):
    """Own live listener + exact synthetic targets. Never selectable by CLI/JSON."""

    def __init__(self, origin, targets=(SIGNED,)):
        super().__init__(origin)
        self.targets = frozenset(targets)

    def validate_url(self, url):
        self.origin.valid()
        host, port, target = url_policy(url, fixture=True)
        if host == self.origin.hostname and port == self.origin.port and target in self.targets:
            return "https", host, port, target
        return super().validate_url(url)


class Policy(unittest.TestCase):
    def test_sdk_open_serializes_same_exact_target_without_external_io(self):
        captured = []

        class Sock:
            def sendall(self, raw):
                captured.append(raw)

            def makefile(self, *args, **kw):
                return io.BytesIO(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")

            def close(self):
                pass

        transport = HTTPTransport()
        debits = []
        with patch.object(transport, "_connect", return_value=Sock()):
            response = transport.open(
                "https://us.aws.cdn.hf.co" + SIGNED,
                1,
                '"strong"',
                debits.append,
                deadline=time.monotonic() + 5,
            )
            response.close()
        self.assertEqual(captured[0].split(b" ")[1], SIGNED.encode())
        self.assertIn(b'If-Range: "strong"\r\n', captured[0])
        self.assertEqual(debits, [16384])  # Existing product credit, distinct from staged Session.

    def test_signed_target_exact_bytes_hosts_and_plain(self):
        for host in ("release-assets.githubusercontent.com", "us.aws.cdn.hf.co", "github.com"):
            for suffix in ("/a%2Fb%2f?" + QUERY, "/plain", "/empty?"):
                url = "https://" + host + suffix
                self.assertEqual(url_policy(url)[2], suffix)
                self.assertEqual(Connector().validate_url(url)[3], suffix)
                self.assertEqual(HTTPTransport().validate_url(url)[3], suffix)
                for phase in ("headers", "body"):
                    raw = request_bytes(dict(range="bytes=0-4194303"), url, phase, validator='"strong"')
                    self.assertEqual(raw.split(b" ")[1], suffix.encode())
                    self.assertEqual(digest(raw.split(b" ")[1]), digest(suffix.encode()))
        self.assertIn("us.aws.cdn.hf.co", PRODUCTION_HOSTS)
        self.assertNotIn("*.hf.co", PRODUCTION_HOSTS)

    def test_joint_request_boundary_head_get_validator_range_nonce(self):
        resource = dict(range="bytes=0-4194303")
        for phase in ("headers", "body"):
            for nonce in (None, "n" * CONTRACT["fixture_nonce_limit"]):
                url = "https://github.com/"
                kw = dict(validator='"' + "v" * 254 + '"', fixture_nonce=nonce)
                base = len(request_bytes(resource, url, phase, **kw))
                exact = url + "a" * (CONTRACT["request_credit"] - base)
                raw = request_bytes(resource, exact, phase, **kw)
                self.assertEqual(len(raw), CONTRACT["request_credit"])
                self.assertLessEqual(len(exact), CONTRACT["url_limit"])
                with self.assertRaisesRegex(Refusal, "REQUEST_HEADER_LIMIT"):
                    request_bytes(resource, exact + "a", phase, **kw)
                signed = "https://us.aws.cdn.hf.co/a?Signature=" + "s" * 1200
                self.assertGreater(len(request_bytes(resource, signed, phase, **kw)), 1024)
        with self.assertRaises(Refusal):
            request_bytes(resource, url, "headers", fixture_nonce="x" * 65)
        with self.assertRaises(Refusal):
            request_bytes(dict(range="bytes=0-1\r\nAuthorization: secret"), url, "body", validator='"s"')

    def test_url_query_and_secret_refusals_sdk_fixture_scope(self):
        for tail in (
            "?token=x",
            "?%74oken=x",
            "?%2574oken=x",
            "?Authorization=x",
            "?password=x",
            "?" + "&".join("x=1" for _ in range(33)),
            "?x=" + "v" * 3072,
            "#",
            "#fragment",
            "\\unsafe",
            "\r\nHost:evil",
        ):
            with self.subTest(tail_digest=digest(tail.encode())):
                with self.assertRaises(Refusal):
                    url_policy("https://github.com/" + tail)
        for bad in (
            "http://github.com/x",
            "https://u:p@github.com/x",
            "https://@github.com/x",
            "https://github.com:444/x",
            "https://github.com/x" + "a" * 4096,
        ):
            with self.assertRaises(Refusal):
                url_policy(bad)
        for bad in (
            "https://us.aws.cdn.hf.co.evil/x",
            "https://elsewhere.hf.co/x",
            "https://127.0.0.1/x",
            "https://research.test:443/x",
        ):
            with self.assertRaises((Refusal, ModelError)):
                Connector().validate_url(bad)

    def test_human_view_preserves_private_record_without_signature_values(self):
        raw = dict(
            target="https://us.aws.cdn.hf.co" + SIGNED,
            headers=dict(location="/a?Signature=SYNTHETIC-CANARY"),
            attempts=[["payload-0", "headers", "https://github.com" + SIGNED]],
        )
        before = encoded(raw)
        visible = encoded(human_view(raw))
        self.assertNotIn(b"synthetic%2F", visible)
        self.assertNotIn(b"SYNTHETIC-CANARY", visible)
        self.assertIn(b'"host"', visible)
        self.assertIn(digest(raw["target"].encode()).encode(), visible)
        self.assertEqual(encoded(raw), before)


class StagedTLS(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="compat42-")).resolve()
        self.tls = OwnTLS(self.base)
        (self.base / "home").mkdir()
        self.host = HostAuthority(self.base / "host", self.base / "home", sample=sample)
        self.runners = []
        self.rows = []

    def tearDown(self):
        for r in reversed(self.runners):
            if r.fds:
                r.close()
        with self.host.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM file_io WHERE state!='ended'").fetchone()[0], 0)
        self.host.close()
        self.tls.close()
        self.assertEqual(self.tls.errors, [])
        (self.base / "scenario.json").write_bytes(
            encoded(
                dict(
                    test=self.id(),
                    rows=self.rows,
                    requests=self.tls.requests,
                    inventory="FORBIDDEN",
                    external=0,
                    synthetic=True,
                )
            )
        )

    def make(self, path="/redirect", budget=None):
        plan = self.tls.plan(("archive",))
        plan["resources"][0]["url"] = self.tls.url(path)
        plan["store"] = str(self.base / f"run{len(self.runners)}")
        if budget is not None:
            plan["budget"] = budget
        r = ResearchRunner(
            Path(plan["store"]), self.host, plan, connector=SignedFixture(self.tls.origin, (SIGNED, path))
        )
        self.runners.append(r)
        return r

    def approve(self, r, target=None, phase="headers", observation=None):
        res = r.resource("payload-0")
        return r.authorize(
            res["id"],
            authorization(
                r.plan,
                res,
                phase,
                target or res["url"],
                observation=observation,
                approval="EXPLICIT SYNTHETIC FIXTURE ONLY",
            ),
        )

    def head(self, r, g):
        result = r.perform("headers", "payload-0", g)
        self.assertEqual(result["logical"], "completed", result)
        self.assertEqual(result["physical"][-1]["state"], "ended")
        self.rows.append(result)
        return r.state["resources"]["payload-0"]["header_observation"]["observation"]

    def test_all_redirect_statuses_explicit_bound_edges_body_replay_reopen(self):
        for status in (301, 302, 303, 307, 308):
            with self.subTest(status=status):
                self.tls.redirect_status = status
                self.tls.redirect_location = SIGNED if status in (301, 303, 308) else self.tls.url(SIGNED)
                r = self.make()
                g = self.approve(r)
                start = len(self.tls.requests)
                parent = self.head(r, g)
                self.assertEqual(len(self.tls.requests), start + 1)
                obs = r.session.observation(parent)
                self.assertEqual(obs["status"], status)
                self.assertEqual(obs["body_reads"], 0)
                self.assertEqual(obs["location"], self.tls.url(SIGNED))
                for target, observation in (
                    (self.tls.url(SIGNED), None),
                    (self.tls.url(SIGNED), "f" * 64),
                    (self.tls.url(SIGNED + "x"), parent),
                ):
                    with self.assertRaises(Refusal):
                        self.approve(r, target, observation=observation)
                with self.assertRaisesRegex(Refusal, "HEAD_STATUS"):
                    self.approve(r, phase="body", observation=parent)
                g2 = self.approve(r, self.tls.url(SIGNED), observation=parent)
                head = self.head(r, g2)
                self.assertEqual(self.tls.requests[-1]["path"].encode(), SIGNED.encode())
                self.assertEqual(r.session.observation(head)["status"], 200)
                with self.assertRaises(Refusal):
                    self.approve(r, self.tls.url(SIGNED), observation=parent)
                with self.assertRaises(Refusal):
                    r.perform("body", "payload-0", g2)
                body = self.approve(r, self.tls.url(SIGNED), "body", head)
                out = r.perform("body", "payload-0", body)
                self.assertEqual(out["logical"], "completed", out)
                self.assertEqual(out["physical"][-1]["state"], "ended")
                self.assertEqual(
                    out["combined_application_debit"],
                    3 * connection_credit() + r.resource("payload-0")["bytes"] + 1,
                )
                self.assertEqual(self.tls.requests[-1]["path"], SIGNED)
                self.assertEqual([q["method"] for q in self.tls.requests[start:]], ["HEAD", "HEAD", "GET"])
                old_results = deepcopy(out["results"])
                r.close()
                r = ResearchRunner(
                    r.root, self.host, r.plan, connector=SignedFixture(self.tls.origin), reopen=True
                )
                self.runners.append(r)
                self.assertEqual(
                    r.readback()["combined_application_debit"], out["combined_application_debit"]
                )
                again = r.perform("body", "payload-0", body)
                self.assertEqual(again["results"], old_results)
                self.assertEqual(again["combined_application_debit"], out["combined_application_debit"])
                self.assertEqual(len(self.tls.requests), start + 3)
                self.rows.extend([out, again])

    def test_get_redirect_is_observation_not_body_or_implicit_follow(self):
        r = self.make("/target")
        head = self.head(r, self.approve(r))
        grant = self.approve(r, phase="body", observation=head)
        self.tls.modes[("GET", "/target")] = "redirect"
        self.tls.redirect_location = SIGNED
        result = r.perform("body", "payload-0", grant)
        self.assertEqual(result["outcome"], "REDIRECT_REQUIRES_HEADER_AUTHORIZATION")
        self.assertEqual(len(self.tls.requests), 2)
        self.assertEqual(result["combined_application_debit"], 2 * connection_credit())
        self.assertFalse(list(r.session.root.glob("input-*")))
        self.assertEqual(r.state["resources"]["payload-0"]["parses"], 0)
        self.rows.append(result)

    def test_request_overflow_precedes_credit_dns_connect_send(self):
        url = self.tls.url("/archive")
        base = len(request_bytes(dict(range=None), url, "headers", fixture_nonce=self.tls.origin.nonce))
        path = "/archive" + "a" * (CONTRACT["request_credit"] - base + 1)
        r = self.make(path)
        with patch.object(r.connector, "connect", side_effect=AssertionError("must not connect")) as connect:
            value = r.perform("headers", "payload-0", self.approve(r))
        self.assertEqual(value["outcome"], "REQUEST_HEADER_LIMIT", value)
        self.assertEqual(connect.call_count, 0)
        self.assertEqual(value["combined_application_debit"], 0)
        self.assertEqual(r.db.execute("SELECT count(*) FROM attempts").fetchone()[0], 0)
        self.assertEqual(self.tls.requests, [])
        self.rows.append(value)

    def test_old_contract_refusal_before_state_preview_redaction_and_canonical_ack(self):
        plan = self.tls.plan(("archive",))
        plan["resources"][0]["url"] = self.tls.url(SIGNED)
        plan["store"] = str(self.base / "not-created")
        bad = deepcopy(plan)
        bad["version"] = 3
        with self.assertRaisesRegex(Refusal, "UPSTREAM_CONTRACT"):
            checked_plan(bad)
        self.assertFalse(Path(plan["store"]).exists())
        p = self.base / "PLAN.json"
        p.write_bytes(encoded(plan))
        output = io.StringIO()
        canonical = self.base / "canonical.json"
        with contextlib.redirect_stdout(output):
            self.assertEqual(cli.main(["preview", "--plan", str(p), "--receipt", str(canonical)]), 0)
        receipt = json.loads(output.getvalue())
        self.assertEqual(receipt["result"]["application_cap"], envelope(plan["resources"]))
        self.assertEqual(receipt["receipt_artifact"]["sha256"], digest(canonical.read_bytes()))
        self.assertNotIn("synthetic%2F", output.getvalue())
        private = dict(
            status="RECORDED",
            exit_code=0,
            action="readback",
            errors=[],
            result=dict(target=self.tls.url(SIGNED)),
        )
        exact = self.base / "exact-canonical.json"
        ack, errors = cli.publish_receipt(exact, private)
        self.assertEqual(errors, [])
        self.assertEqual(ack["sha256"], digest(exact.read_bytes()))
        self.assertEqual(json.loads(exact.read_bytes())["result"], private["result"])
        self.assertEqual(json.loads(exact.read_bytes())["status"], "UNACKNOWLEDGED")
        self.assertNotIn(b"synthetic%2F", encoded(human_view(private)))
