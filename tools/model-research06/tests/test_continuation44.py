"""Review44: discriminating continuation/refresh/clock/bounds scenarios, no external I/O."""

from copy import deepcopy
from email.utils import formatdate
import contextlib
import io
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from capacity42 import install, sample

install()  # Synthetic capacity is installed before any Host construction.
from spl.daemon.host_resources import HostAuthority
from spl.personal.model_transport import HTTPTransport, resolve_location
from spl.personal.model_catalog import ModelError
from splime_research06 import upstream_cli as cli
from splime_research06 import freshness as fresh
from splime_research06.core import Refusal, digest, encoded, load_json
from splime_research06.continuation import prepare, activate, active, activation_permission, ledger_path
from splime_research06.upstream import ResearchRunner
from splime_research06.upstream_contract import (
    CONTRACT,
    authorization,
    request_bytes,
    AUTHORIZATION_RECORD_LIMIT,
    SELECTED_HEADERS_LIMIT,
    OBSERVATION_RECORD_LIMIT,
    REVALIDATION_HEADERS,
    url_policy,
)
from splime_research06.upstream_approval import grouped
from splime_research06.upstream_session import UpstreamSession
from continuation44_fixtures import TLS44, ExactConnector, create_v4
from upstream35_fixtures import implementation


class TimingAndBounds(unittest.TestCase):
    def test_freshness_neighbors_clock_jump_http_time_and_delayed_approval(self):
        now = dict(utc_ns=1_793_900_000 * fresh.NS, monotonic_ns=10_000 * fresh.NS)
        ob = dict(
            headers={"date": formatdate(now["utc_ns"] / fresh.NS, usegmt=True), "age": "0"},
            timing=dict(
                before=dict(utc_ns=now["utc_ns"] - fresh.NS, monotonic_ns=now["monotonic_ns"] - fresh.NS),
                after_headers=now,
            ),
        )

        def target(seconds):
            return (
                "https://us.aws.cdn.hf.co/a?Expires="
                + str(now["utc_ns"] // fresh.NS + seconds)
                + "&Signature=SYNTHETIC"
            )

        for sec, expected in (
            (300, "DECLARED_FRESH_WITHIN_CLIENT_BOUNDS"),
            (-1, "DECLARED_ELAPSED"),
            (37, "INSUFFICIENT"),
            (38, "DECLARED_FRESH_WITHIN_CLIENT_BOUNDS"),
        ):
            self.assertEqual(fresh.decision(ob, target(sec), now=now)["status"], expected)
        for url in (
            "https://us.aws.cdn.hf.co/a?Key-Pair-Id=SYNTHETIC",
            "https://us.aws.cdn.hf.co/a?Signature=SYNTHETIC",
            target(300) + "&Expires=1",
            target(300) + "&Policy=invalid",
        ):
            self.assertFalse(fresh.decision(ob, url, now=now)["allowed"])
        for headers in (
            {},
            {"age": "1"},
            {"date": "invalid"},
            {"date": formatdate(now["utc_ns"] / fresh.NS - 100, usegmt=True), "age": "0"},
            {"date": formatdate(now["utc_ns"] / fresh.NS, usegmt=True), "age": "-1"},
            {"expires": "invalid"},
        ):
            bad = deepcopy(ob)
            bad["headers"] = headers
            self.assertFalse(fresh.decision(bad, target(300), now=now)["allowed"])
        for field in ("utc_ns", "monotonic_ns"):
            bad = deepcopy(now)
            bad[field] += 10 * fresh.NS
            self.assertFalse(fresh.decision(ob, target(300), now=bad)["allowed"])
        late = {k: v + 400 * fresh.NS for k, v in now.items()}
        self.assertFalse(fresh.decision(ob, target(300), now=late)["allowed"])
        self.assertFalse(fresh.decision({}, target(300), now=now)["allowed"])
        self.assertTrue(fresh.decision({}, "https://github.com/original", now=now)["allowed"])
        # Independent URL and Policy deadlines must agree; skew/cache causes stay unknown.
        import base64

        policy = (
            base64.b64encode(
                encoded(
                    {
                        "Statement": [
                            {"Condition": {"DateLessThan": {"EpochTime": now["utc_ns"] // fresh.NS + 200}}}
                        ]
                    }
                )
            )
            .decode()
            .replace("+", "-")
            .replace("=", "_")
            .replace("/", "~")
        )
        self.assertEqual(
            fresh.decision(ob, target(300) + "&Policy=" + policy, now=now)["declared"]["state"], "AMBIGUOUS"
        )

    def test_sdk_three_empty_query_forms_and_signed_control_actual_open(self):
        base = "https://github.com/base?old=1"
        for location, expected in [
            ("https://github.com/next?", "/next?"),
            ("/next?", "/next?"),
            ("?", "/base?"),
            (
                "/target?Signature=SYNTHETIC%2Fab%2f&part=2&part=1",
                "/target?Signature=SYNTHETIC%2Fab%2f&part=2&part=1",
            ),
        ]:
            sent = []

            class Sock:
                def __init__(self, reply):
                    self.reply = reply

                def sendall(self, raw):
                    sent.append(raw)

                def makefile(self, *a, **k):
                    return io.BytesIO(self.reply)

                def close(self):
                    pass

            replies = [
                Sock(f"HTTP/1.1 302 OK\r\nLocation: {location}\r\nContent-Length: 0\r\n\r\n".encode()),
                Sock(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n"),
            ]
            charges = []
            with patch.object(HTTPTransport, "_connect", side_effect=replies):
                response = HTTPTransport().open(base, 0, None, charges.append, deadline=time.monotonic() + 5)
                response.close()
            self.assertEqual(sent[-1].split(b" ")[1], expected.encode())
            self.assertEqual(charges, [16384] * 2)
            self.assertEqual(resolve_location(base, location), "https://github.com" + expected)

    def test_joint_head_get_refresh_request_bounds_and_json_caps(self):
        r = dict(range="bytes=0-4194303")
        for phase in ("headers", "body", "refresh"):
            for nonce in (None, "n" * 64):
                kw = dict(
                    validator='"' + "v" * 254 + '"', fixture_nonce=nonce, revalidation=phase == "refresh"
                )
                url = "https://github.com/"
                base = len(request_bytes(r, url, phase, **kw))
                exact = url + "a" * (4096 - base)
                self.assertEqual(len(request_bytes(r, exact, phase, **kw)), 4096)
                with self.assertRaisesRegex(Refusal, "REQUEST_HEADER_LIMIT"):
                    request_bytes(r, exact + "a", phase, **kw)
        for tail in (
            "?token=x",
            "?%74oken=x",
            "?%2574oken=x",
            "#",
            "\\bad",
            "?" + "&".join("x=1" for _ in range(33)),
        ):
            with self.assertRaises((Refusal, ModelError)):
                url_policy("https://github.com/a" + tail)
        for bad in (
            "http://github.com/a",
            "https://u:p@github.com/a",
            "https://github.com:444/a",
            "https://evil.test/a",
        ):
            with self.assertRaises((Refusal, ModelError)):
                HTTPTransport().validate_url(bad)
        base = Path(tempfile.mkdtemp(dir=os.environ["R44_TMP"], prefix="bounds44-"))
        for size in (AUTHORIZATION_RECORD_LIMIT, AUTHORIZATION_RECORD_LIMIT + 1):
            f = base / str(size)
            raw = b'{"x":"' + b"a" * (size - 8) + b'"}'
            self.assertEqual(len(raw), size)
            f.write_bytes(raw)
            if size == AUTHORIZATION_RECORD_LIMIT:
                self.assertEqual(len(load_json(f, AUTHORIZATION_RECORD_LIMIT)["x"]), size - 8)
            else:
                with self.assertRaisesRegex(Refusal, "INPUT_LIMIT"):
                    load_json(f, AUTHORIZATION_RECORD_LIMIT)

        class Sock:
            def __init__(self, raw):
                self.raw = io.BytesIO(raw)

            def recv(self, n):
                return self.raw.read(n)

        class Clock:
            def check(self):
                pass

        raw = (
            b"HTTP/1.1 302 OK\r\nLocation: https://github.com/"
            + b"a" * 4200
            + b"\r\nDate: Fri, 06 Nov 2026 00:00:00 GMT\r\nAge: 0\r\n\r\n"
        )
        _, headers, _ = UpstreamSession._headers(None, Sock(raw), Clock())
        self.assertGreater(len(encoded(headers)), 4096)
        self.assertLessEqual(len(encoded(headers)), SELECTED_HEADERS_LIMIT)
        with self.assertRaisesRegex(Refusal, "HEADER_LIMIT"):
            UpstreamSession._headers(
                None, Sock(b"HTTP/1.1 302 OK\r\nX: " + b"a" * 16384 + b"\r\n\r\n"), Clock()
            )


class ContinuationScenarios(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(dir=os.environ["R44_TMP"], prefix="continuation44-")).resolve()
        self.tls = TLS44(self.base)
        self.runners = []
        self.rows = []
        self.host = None

    def tearDown(self):
        try:
            for r in reversed(self.runners):
                if r.fds:
                    r.close()
            if self.host is not None:
                with self.host.transaction() as db:
                    self.assertEqual(
                        db.execute("SELECT count(*) FROM file_io WHERE state!='ended'").fetchone()[0], 0
                    )
                self.host.close()
        finally:
            self.tls.close()
            (self.base / "scenario.json").write_bytes(
                encoded(
                    dict(
                        test=self.id(),
                        rows=self.rows,
                        requests=self.tls.requests,
                        external=0,
                        actual_inventory="FORBIDDEN",
                        data="OWN_SYNTHETIC_INERT_ONLY",
                    )
                )
            )

    def old(self, kinds=("archive",), plain=False):
        self.plan = self.tls.plan(kinds, legacy=True)
        for res in self.plan["resources"]:
            self.tls.redirects[res["url"].split(f":{self.tls.origin.port}", 1)[1]] = (
                "/target" if plain else self.tls.signed(-500)
            )
        self.planfile = create_v4(self.base, self.tls, self.plan, os.environ["R44_MODE"])
        self.host = HostAuthority(self.base / "host", self.base / "home", sample=sample)
        self.cont = prepare(
            self.plan,
            implementation(),
            self.base / "host",
            self.base / "home",
            historical_carry=104448,
            base_file_sha256=digest(self.planfile.read_bytes()),
        )
        return self.cont

    def permission(self):
        return activation_permission(self.cont, "EXPLICIT SYNTHETIC ACTIVATION; NETWORK AUTHORITY ZERO")

    def open(self):
        r = ResearchRunner(
            Path(self.plan["store"]),
            self.host,
            self.plan,
            connector=ExactConnector(self.tls.origin, set(self.tls.paths)),
            reopen=True,
            continuation=self.cont,
        )
        self.runners.append(r)
        return r

    def activate(self):
        result = activate(self.plan, self.cont, self.permission(), self.host)
        self.assertEqual(result["network_authority"], 0)
        self.rows.append(result)
        return self.open()

    def refresh_grant(self, r):
        source = self.cont["refresh_sources"][0]
        res = r.resource("payload-0")
        rec = authorization(
            r.plan,
            res,
            "refresh",
            res["url"],
            observation=source["observation"],
            approval="EXPLICIT SYNTHETIC REFRESH",
            continuation=r.continuation_hash,
            prior_attempt=source["prior_attempt"],
            revalidation=True,
        )
        return r.authorize("payload-0", rec), rec

    def refresh(self, r):
        target = self.tls.signed(300)
        r.connector.targets.add(target)
        self.tls.redirects["/archive"] = target
        g, rec = self.refresh_grant(r)
        out = r.perform("refresh", "payload-0", g)
        self.rows.append(out)
        self.assertEqual(out["logical"], "completed", out)
        self.assertEqual(out["physical"][-1]["state"], "ended")
        h = r.state["resources"]["payload-0"]["header_observation"]["observation"]
        return h, target, g

    def approve(self, r, phase, target, parent):
        res = r.resource("payload-0")
        rec = authorization(
            r.plan,
            res,
            phase,
            target,
            observation=parent,
            approval="EXPLICIT SYNTHETIC EXACT EDGE",
            continuation=r.continuation_hash,
        )
        return r.authorize("payload-0", rec)

    def body(self, r):
        h, target, _ = self.refresh(r)
        g = self.approve(r, "headers", self.tls.url(target), h)
        out = r.perform("headers", "payload-0", g)
        self.rows.append(out)
        self.assertEqual(out["logical"], "completed", out)
        parent = r.state["resources"]["payload-0"]["header_observation"]["observation"]
        return self.approve(r, "body", self.tls.url(target), parent), parent

    def test_v4_six_history_explicit_activation_refresh_successor_body_and_reopen(self):
        self.old(("archive", "gguf", "gguf", "gguf", "gguf", "gguf"))
        dbpath = ledger_path(self.plan)
        old = digest(dbpath.read_bytes())
        with self.assertRaises(Refusal):
            ResearchRunner(Path(self.plan["store"]), self.host, self.plan, reopen=True)
        self.assertEqual(digest(dbpath.read_bytes()), old)
        with self.assertRaisesRegex(Refusal, "NOT_ACTIVATED"):
            self.open()
        self.assertEqual(digest(dbpath.read_bytes()), old)
        r = self.activate()
        self.assertEqual(r.readback()["lifetime_application_debit"], 227328)
        grant, parent = self.body(r)
        before = len(self.tls.requests)
        # A body proposal contains exact inert limits, no usable approval/grant.
        proposal = grouped(
            self.plan,
            [dict(sha256=parent, record=r.session.observation(parent))],
            "body",
            continuation=r.continuation_hash,
            fixture_nonce=self.tls.origin.nonce,
        )
        self.assertEqual(proposal["authority_now"], 0)
        self.assertIsNone(proposal["rows"][0]["authorization_template"]["approval"])
        out = r.perform("body", "payload-0", grant)
        self.rows.append(out)
        self.assertEqual(out["logical"], "completed", out)
        self.assertEqual(len(self.tls.requests), before + 1)
        self.assertEqual([x["method"] for x in self.tls.requests], ["HEAD"] * 8 + ["GET"])
        self.assertIn("Cache-Control: no-cache\r\n", self.tls.requests[6]["raw"])
        self.assertIn("Pragma: no-cache\r\n", self.tls.requests[6]["raw"])
        debit = out["combined_application_debit"]
        results = deepcopy(out["results"])
        r.close()
        r = self.open()
        replay = r.perform("body", "payload-0", grant)
        self.rows.append(replay)
        self.assertEqual(replay["combined_application_debit"], debit)
        self.assertEqual(replay["results"], results)
        self.assertEqual(len(self.tls.requests), before + 1)
        self.assertEqual(
            r.db.execute("SELECT count(*) FROM request_times WHERE after IS NULL").fetchone()[0], 0
        )
        self.assertEqual(active(self.plan, self.cont), r.continuation_hash)

    def test_bad_binding_version_pair_identity_and_host_unknown_refuse_before_writes(self):
        self.old()
        path = ledger_path(self.plan)
        original = digest(path.read_bytes())
        for field, value in [
            ("version", 99),
            ("operation", "op-" + "f" * 32),
            ("historical_carry", 0),
            ("base_plan_digest", "e" * 64),
        ]:
            bad = deepcopy(self.cont)
            bad[field] = value
            with self.assertRaises(Refusal):
                activate(self.plan, bad, activation_permission(bad, "EXPLICIT"), self.host)
            self.assertEqual(digest(path.read_bytes()), original)
        bad = deepcopy(self.cont)
        bad["identity"]["roots"]["root"][1] += 1
        with self.assertRaises(Refusal):
            activate(self.plan, bad, activation_permission(bad, "EXPLICIT"), self.host)
        self.assertEqual(digest(path.read_bytes()), original)
        with self.host.transaction() as db:
            db.execute("UPDATE file_io SET state='physical-end-unknown'")
        with self.assertRaisesRegex(Refusal, "HOST_UNKNOWN"):
            activate(self.plan, self.cont, self.permission(), self.host)
        self.assertEqual(digest(path.read_bytes()), original)
        with self.host.transaction() as db:
            db.execute("UPDATE file_io SET state='ended'")

    def test_drift_active_unknown_and_old_version_refused_without_repair(self):
        self.old()
        path = ledger_path(self.plan)
        db = sqlite3.connect(path)
        raw = db.execute("SELECT state FROM runner").fetchone()[0]
        state = json.loads(raw)
        for mode in ("active", "physical-end-unknown"):
            changed = deepcopy(state)
            changed["physical"][0]["state"] = mode
            db.execute("UPDATE runner SET state=?", (encoded(changed).decode(),))
            db.commit()
            before = digest(path.read_bytes())
            with self.assertRaises(Refusal):
                prepare(
                    self.plan,
                    implementation(),
                    self.base / "host",
                    self.base / "home",
                    historical_carry=104448,
                    base_file_sha256=digest(self.planfile.read_bytes()),
                )
            self.assertEqual(digest(path.read_bytes()), before)
        db.execute("UPDATE runner SET state=?", (raw,))
        db.execute("UPDATE authorizations SET previous='bad'")
        db.commit()
        before = digest(path.read_bytes())
        with self.assertRaises(Refusal):
            activate(self.plan, self.cont, self.permission(), self.host)
        self.assertEqual(digest(path.read_bytes()), before)
        db.close()

    def test_atomic_before_after_commit_faults_idempotent_activation_no_refund(self):
        self.old()
        path = ledger_path(self.plan)
        old = digest(path.read_bytes())

        def before(name):
            if name == "before-continuation-commit":
                raise OSError("SYNTHETIC before COMMIT")

        with self.assertRaises(OSError):
            activate(self.plan, self.cont, self.permission(), self.host, event=before)
        self.assertEqual(digest(path.read_bytes()), old)

        def after(name):
            if name == "after-continuation-commit":
                raise OSError("SYNTHETIC lost COMMIT ACK")

        with self.assertRaises(OSError):
            activate(self.plan, self.cont, self.permission(), self.host, event=after)
        committed = digest(path.read_bytes())
        self.assertEqual(active(self.plan, self.cont), digest(encoded(self.cont)))
        self.assertEqual(
            activate(self.plan, self.cont, self.permission(), self.host)["status"], "ALREADY_ACTIVATED"
        )
        self.assertEqual(digest(path.read_bytes()), committed)
        r = self.open()
        self.assertEqual(r.readback()["combined_application_debit"], 20480)
        self.assertEqual(r.db.execute("SELECT work FROM stage_policy").fetchone()[0], 15)

    def test_duplicate_missing_foreign_stale_used_refresh_and_cap_no_io(self):
        self.old()
        r = self.activate()
        res = r.resource("payload-0")
        count = len(self.tls.requests)
        start = r.readback()["combined_application_debit"]
        oldgrant = r.db.execute("SELECT hash FROM authorizations").fetchone()[0]
        with self.assertRaises(Refusal):
            r.perform("refresh", "payload-0", oldgrant)
        with self.assertRaises(Refusal):
            r.perform("refresh", "payload-0", "a" * 64)
        with self.assertRaisesRegex(Refusal, "ALREADY_OBSERVED"):
            r.authorize(
                "payload-0",
                authorization(
                    self.plan,
                    res,
                    "headers",
                    res["url"],
                    approval="new ordinary",
                    continuation=r.continuation_hash,
                ),
            )
        source = self.cont["refresh_sources"][0]
        rec = authorization(
            self.plan,
            res,
            "refresh",
            res["url"],
            observation=source["observation"],
            prior_attempt=source["prior_attempt"],
            approval="refresh",
            continuation=r.continuation_hash,
        )
        for field, value in [
            ("continuation", "f" * 64),
            ("observation", "f" * 64),
            ("prior_attempt", 999),
            ("target", self.tls.url("/target")),
        ]:
            bad = deepcopy(rec)
            bad[field] = value
            with self.assertRaises(Refusal):
                r.authorize("payload-0", bad)
        self.assertEqual(len(self.tls.requests), count)
        self.assertEqual(r.readback()["combined_application_debit"], start)
        h, target, g = self.refresh(r)
        spent = r.readback()["combined_application_debit"]
        work = r.db.execute("SELECT work FROM stage_policy").fetchone()[0]
        with self.assertRaisesRegex(Refusal, "REFRESH_ALREADY_USED"):
            r.perform("refresh", "payload-0", g)
        self.assertEqual(r.readback()["combined_application_debit"], spent)
        self.assertEqual(r.db.execute("SELECT work FROM stage_policy").fetchone()[0], work)
        self.assertEqual(len(self.tls.requests), count + 1)

    def test_delayed_approval_refusal_pre_host_and_group_proposal_no_authority(self):
        self.old()
        r = self.activate()
        h, target, _ = self.refresh(r)
        head = r.session.observation(h)
        group = grouped(
            self.plan,
            [dict(sha256=h, record=head)],
            "headers",
            continuation=r.continuation_hash,
            fixture_nonce=self.tls.origin.nonce,
        )
        self.assertEqual(group["status"], "DRAFT_NOT_APPROVED")
        self.assertIsNone(group["rows"][0]["authorization_template"]["approval"])
        g = self.approve(r, "headers", self.tls.url(target), h)
        n = len(self.tls.requests)
        work = r.db.execute("SELECT work FROM stage_policy").fetchone()[0]
        stamp = fresh.stamp()
        late = {k: v + 400 * fresh.NS for k, v in stamp.items()}
        with patch.object(fresh, "stamp", return_value=late):
            with self.assertRaisesRegex(Refusal, "FRESHNESS_DECLARED_ELAPSED"):
                r.perform("headers", "payload-0", g)
        self.assertEqual(len(self.tls.requests), n)
        self.assertEqual(r.db.execute("SELECT work FROM stage_policy").fetchone()[0], work)

    def test_cancel_after_refresh_credit_never_refunds_or_retries(self):
        self.old()
        r = self.activate()
        g, _ = self.refresh_grant(r)
        n = len(self.tls.requests)
        r.event = lambda name: r.cancel() if name == "after-connection-credit" else None
        out = r.perform("refresh", "payload-0", g)
        self.rows.append(out)
        self.assertEqual(out["logical"], "cancelled", out)
        self.assertEqual(len(self.tls.requests), n)
        self.assertEqual(out["combined_application_debit"], 40960)
        self.assertEqual(out["physical"][-1]["state"], "ended")
        with self.assertRaises(Refusal):
            r.perform("refresh", "payload-0", g)

    def test_unknown_owned_worker_end_blocks_then_positive_join_settles(self):
        self.old()
        r = self.activate()
        g, _ = self.refresh_grant(r)
        release = threading.Event()

        class Late(ExactConnector):
            def _resolve(self, host, port):
                release.wait(3)
                return [(2, 1, 6, "", ("8.8.8.8", 443))]

            def connect(self, url, clock):
                r.cancel()
                return self._addresses("github.com", 443, clock)

        late = Late(self.tls.origin, self.tls.paths)
        r.connector = r.session.connector = r.origin.connector = late
        try:
            out = r.perform("refresh", "payload-0", g)
            self.rows.append(out)
            self.assertEqual(out["physical"][-1]["state"], "physical-end-unknown", out)
            with self.assertRaises(Refusal):
                r.close()
            with self.assertRaises(Refusal):
                r.perform("refresh", "payload-0", g)
        finally:
            release.set()
            late.resolver.join(3)
        settled = r.settle()
        self.rows.append(settled)
        self.assertEqual(settled["physical"][-1]["state"], "ended")
        self.assertEqual(settled["combined_application_debit"], 40960)

    def test_body_error_and_lost_publication_ack_preserve_results_and_credit(self):
        self.old()
        r = self.activate()
        grant, parent = self.body(r)
        target = r.session.observation(parent)["target"]
        path = url_policy(target, fixture=True)[2]
        self.tls.modes[("GET", path)] = "short"
        out = r.perform("body", "payload-0", grant)
        self.rows.append(out)
        self.assertEqual(out["outcome"], "SHORT_BODY", out)
        spent = out["combined_application_debit"]
        self.tls.modes.pop(("GET", path))
        r.event = lambda n: (
            (_ for _ in ()).throw(OSError("SYNTHETIC publication ACK")) if n == "after-publication" else None
        )
        out = r.perform("body", "payload-0", grant)
        self.rows.append(out)
        self.assertEqual(out["logical"], "failed", out)
        count = len(self.tls.requests)
        r.event = lambda _: None
        out = r.perform("body", "payload-0", grant)
        self.rows.append(out)
        self.assertEqual(out["logical"], "completed", out)
        self.assertEqual(len(self.tls.requests), count)
        self.assertGreater(out["combined_application_debit"], spent)
        self.assertEqual(r.state["resources"]["payload-0"]["parses"], 1)

    def test_four_total_head_nodes_refuse_refresh_without_request_or_grant(self):
        self.old(plain=True)
        r = self.activate()
        parent = self.cont["refresh_sources"][0]["observation"]
        self.tls.redirects["/target"] = "/p1"
        self.tls.redirects["/p1"] = "/p2"
        for path in ("/target", "/p1", "/p2"):
            g = self.approve(r, "headers", self.tls.url(path), parent)
            out = r.perform("headers", "payload-0", g)
            self.assertEqual(out["logical"], "completed", out)
            parent = r.state["resources"]["payload-0"]["header_observation"]["observation"]
        before = r.readback()
        work = r.db.execute("SELECT work FROM stage_policy").fetchone()[0]
        count = len(self.tls.requests)
        with self.assertRaisesRegex(Refusal, "ATTEMPTS_EXHAUSTED"):
            self.refresh_grant(r)
        self.assertEqual(len(self.tls.requests), count)
        self.assertEqual(r.readback()["combined_application_debit"], before["combined_application_debit"])
        self.assertEqual(r.readback()["authorization_count"], before["authorization_count"])
        self.assertEqual(r.db.execute("SELECT work FROM stage_policy").fetchone()[0], work)

    def test_research_empty_query_forms_actual_predecessor_grant_and_wire(self):
        (self.base / "home").mkdir()
        self.host = HostAuthority(self.base / "host", self.base / "home", sample=sample)
        for i, (location, expected) in enumerate(
            [
                (self.tls.url("/target?"), "/target?"),
                ("/target?", "/target?"),
                ("?", "/archive?"),
                ("/target?part=2&part=1&x=%2Fab%2f", "/target?part=2&part=1&x=%2Fab%2f"),
            ]
        ):
            plan = self.tls.plan()
            plan["store"] = str(self.base / f"query-{i}")
            plan["resources"][0]["url"] = self.tls.url("/archive?old=1")
            self.tls.redirects["/archive?old=1"] = location
            r = ResearchRunner(
                Path(plan["store"]),
                self.host,
                plan,
                connector=ExactConnector(self.tls.origin, {"/archive?old=1", expected}),
            )
            self.runners.append(r)
            res = r.resource("payload-0")
            grant = r.authorize(
                res["id"], authorization(plan, res, "headers", res["url"], approval="SYNTHETIC original")
            )
            out = r.perform("headers", res["id"], grant)
            self.assertEqual(out["logical"], "completed", out)
            parent = r.state["resources"]["payload-0"]["header_observation"]["observation"]
            ob = r.session.observation(parent)
            self.assertEqual(ob["location"], self.tls.url(expected))
            grant = r.authorize(
                res["id"],
                authorization(
                    plan,
                    res,
                    "headers",
                    self.tls.url(expected),
                    observation=parent,
                    approval="SYNTHETIC exact successor",
                ),
            )
            out = r.perform("headers", res["id"], grant)
            self.assertEqual(out["logical"], "completed", out)
            self.assertEqual(self.tls.requests[-1]["path"], expected)
            self.rows.append(out)
            r.close()

    def test_dispatch_rechecks_after_owned_tls_connect_before_any_http_send(self):
        self.old()
        r = self.activate()
        h, target, _ = self.refresh(r)
        g = self.approve(r, "headers", self.tls.url(target), h)
        count = len(self.tls.requests)
        now = fresh.stamp()
        late = {k: v + 400 * fresh.NS for k, v in now.items()}
        mock = None

        def event(name):
            nonlocal mock
            if name == "before-send":
                mock = patch.object(fresh, "stamp", return_value=late)
                mock.start()

        r.event = event
        try:
            out = r.perform("headers", "payload-0", g)
        finally:
            if mock is not None:
                mock.stop()
        self.rows.append(out)
        self.assertEqual(out["outcome"], "FRESHNESS_DECLARED_ELAPSED", out)
        self.assertEqual(out["physical"][-1]["state"], "ended")
        self.assertEqual(out["combined_application_debit"], 61440)
        self.assertEqual(len(self.tls.requests), count)

    def test_oversized_request_refuses_before_host_admission_debit_dns_or_send(self):
        (self.base / "home").mkdir()
        self.host = HostAuthority(self.base / "host", self.base / "home", sample=sample)
        plan = self.tls.plan()
        res = plan["resources"][0]
        url = self.tls.url("/archive")
        n = len(request_bytes(res, url, "headers", fixture_nonce=self.tls.origin.nonce))
        res["url"] = url + "a" * (4097 - n)
        r = ResearchRunner(
            Path(plan["store"]),
            self.host,
            plan,
            connector=ExactConnector(self.tls.origin, {url_policy(res["url"], fixture=True)[2]}),
        )
        self.runners.append(r)
        grant = r.authorize(
            res["id"], authorization(plan, res, "headers", res["url"], approval="SYNTHETIC overflow")
        )
        before = r.readback()
        work = r.db.execute("SELECT work FROM stage_policy").fetchone()[0]
        with patch.object(r.connector, "connect", side_effect=AssertionError("connect forbidden")):
            with self.assertRaisesRegex(Refusal, "REQUEST_HEADER_LIMIT"):
                r.perform("headers", res["id"], grant)
        self.assertEqual(r.readback()["combined_application_debit"], 0)
        self.assertEqual(r.db.execute("SELECT work FROM stage_policy").fetchone()[0], work)
        self.assertEqual(r.readback()["physical"], before["physical"])
        self.assertEqual(self.tls.requests, [])

    def test_actual_cli_maximum_auth_json_read_and_one_over_without_host(self):
        # Production CLI path, isolated synthetic metadata/capacity, no payload dispatch.
        plan = self.tls.plan(("archive", "gguf", "gguf", "gguf", "gguf", "gguf"))
        plan["scope"] = "future-real"
        for i, res in enumerate(plan["resources"]):
            res["url"] = "https://github.com/SYNTHETIC-NO-SEND/" + str(i)
        res = plan["resources"][0]
        res["revision"] = "\U00010000" * 256
        base = "https://github.com/"
        n = len(request_bytes(res, base, "headers"))
        res["url"] = base + '"' * (4096 - n)
        planfile = self.base / "CLI_PLAN.json"
        planfile.write_bytes(encoded(plan))
        (self.base / "home").mkdir()
        roots = [
            "--root",
            plan["store"],
            "--host",
            str(self.base / "host"),
            "--home",
            str(self.base / "home"),
        ]

        def call(action, extra):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = cli.main([action, "--plan", str(planfile), *roots, *extra])
            return code, json.loads(output.getvalue())

        code, out = call("init", [])
        self.assertEqual(code, 0, out)
        from splime_research06.upstream_contract import plan_hash

        rec = authorization(plan, res, "headers", res["url"], approval="\U00010000" * 256)
        record = self.base / "auth4.json"
        record.write_bytes(encoded(rec))
        self.assertGreater(record.stat().st_size, 8192)
        self.assertLessEqual(record.stat().st_size, AUTHORIZATION_RECORD_LIMIT)
        receipt = self.base / "auth4.receipt.json"
        code, out = call(
            "authorize",
            [
                "--resource",
                res["id"],
                "--confirm-plan-digest",
                plan_hash(plan),
                "--record",
                str(record),
                "--receipt",
                str(receipt),
            ],
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(out["receipt_artifact"]["sha256"], digest(receipt.read_bytes()))
        code, again = call(
            "authorize",
            ["--resource", res["id"], "--confirm-plan-digest", plan_hash(plan), "--record", str(record)],
        )
        self.assertEqual(code, 0, again)
        self.assertEqual(again["result"]["status"], "AUTHORIZATION_ALREADY_PRESENT")
        too = self.base / "auth-too-large.json"
        too.write_bytes(b'{"x":"' + b"a" * (AUTHORIZATION_RECORD_LIMIT + 1 - 8) + b'"}')
        with patch(
            "spl.daemon.host_resources.HostAuthority.__init__",
            side_effect=AssertionError("Host forbidden for oversized record"),
        ):
            code, out = call(
                "authorize",
                ["--resource", res["id"], "--confirm-plan-digest", plan_hash(plan), "--record", str(too)],
            )
        self.assertEqual(code, 2)
        self.assertEqual(out["errors"][0]["code"], "INPUT_LIMIT")
        self.assertEqual(self.tls.requests, [])

    def test_v4_credit_work_or_order_drift_cannot_be_blessed_by_prepare(self):
        self.old()
        path = ledger_path(self.plan)
        db = sqlite3.connect(path)
        for statement, restore in [
            ("UPDATE policy SET debit=0", "UPDATE policy SET debit=20480"),
            ("UPDATE stage_policy SET work=0", "UPDATE stage_policy SET work=15"),
            ("UPDATE attempts SET seq=9", "UPDATE attempts SET seq=1"),
        ]:
            db.execute(statement)
            db.commit()
            before = digest(path.read_bytes())
            with self.assertRaises(Refusal):
                prepare(
                    self.plan,
                    implementation(),
                    self.base / "host",
                    self.base / "home",
                    historical_carry=104448,
                    base_file_sha256=digest(self.planfile.read_bytes()),
                )
            self.assertEqual(digest(path.read_bytes()), before)
            db.execute(restore)
            db.commit()
        db.close()

    def test_typed_dto_caps_and_one_over_real_shared_producer_checks(self):
        from splime_research06.upstream_contract import select_headers, observation_bytes

        # Independent untrusted DTO sizes; the earlier 16384 HTTP cap remains separate.
        value = {"location": "a" * (SELECTED_HEADERS_LIMIT - len(encoded({"location": ""})))}
        self.assertEqual(len(encoded(value)), SELECTED_HEADERS_LIMIT)
        self.assertEqual(select_headers(value), value)
        with self.assertRaisesRegex(Refusal, "HEADER_OBSERVATION_BOUND"):
            select_headers({"location": value["location"] + "a"})
        record = {"data": "a" * (OBSERVATION_RECORD_LIMIT - len(encoded({"data": ""})))}
        self.assertEqual(len(observation_bytes(record)), OBSERVATION_RECORD_LIMIT)
        with self.assertRaisesRegex(Refusal, "OBSERVATION_RECORD_BOUND"):
            observation_bytes({"data": record["data"] + "a"})

    def test_refresh_still_stale_stops_without_follow_or_second_refresh(self):
        self.old()
        r = self.activate()
        g, _ = self.refresh_grant(r)
        before = len(self.tls.requests)
        out = r.perform("refresh", "payload-0", g)
        self.rows.append(out)
        self.assertEqual(out["logical"], "completed", out)
        h = r.state["resources"]["payload-0"]["header_observation"]["observation"]
        ob = r.session.observation(h)
        proposal = grouped(
            self.plan,
            [dict(sha256=h, record=ob)],
            "headers",
            continuation=r.continuation_hash,
            fixture_nonce=self.tls.origin.nonce,
        )
        self.assertEqual(proposal["status"], "NOT_READY")
        self.assertEqual(proposal["next"], "STOP")
        self.assertEqual(proposal["rows"][0]["freshness"]["status"], "DECLARED_ELAPSED")
        self.assertEqual(len(self.tls.requests), before + 1)
        with self.assertRaises(Refusal):
            r.perform("refresh", "payload-0", g)
        self.assertEqual(r.db.execute("SELECT count(*) FROM attempts WHERE phase='body'").fetchone()[0], 0)

    def test_caller_mutation_cannot_rewrite_active_carry_or_closed_headers(self):
        self.old()
        r = self.activate()
        self.cont["historical_carry"] = 0
        self.assertEqual(r.readback()["lifetime_application_debit"], 124928)
        g, rec = self.refresh_grant(r)
        bad = deepcopy(rec)
        bad["request_headers"]["Authorization"] = "SYNTHETIC-SECRET"
        with self.assertRaises(Refusal):
            r.authorize("payload-0", bad)
        # Modifying a returned grant template must not alter the closed profile.
        rec["request_headers"]["Authorization"] = "SYNTHETIC-SECRET"
        self.assertEqual(REVALIDATION_HEADERS, {"Cache-Control": "no-cache", "Pragma": "no-cache"})
        with self.assertRaises(Refusal):
            r.authorize("payload-0", rec)
