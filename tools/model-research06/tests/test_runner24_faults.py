"""Independent boundary scenarios for the runner composition, real own child crashes."""

import json
import select
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch

from spl.daemon import host_file_io as io
from spl.daemon.host_resources import HostAuthority
from spl.personal.errors import PersonalError
from splime_research06.core import Refusal, encoded
from splime_research06.fixture_tls import TLSFixtureOrigin
from splime_research06.runner import Runner
import test_runner24 as base
from runner_fixtures import certificates, TLSFixture


class FaultTests(unittest.TestCase):
    setUp = base.RunnerTests.setUp
    tearDown = base.RunnerTests.tearDown
    make = base.RunnerTests.make
    completed = base.RunnerTests.completed

    def test_real_child_crash_matrix(self):
        boundaries = (
            "before-begin",
            "after-begin",
            "after-bind",
            "before-start",
            "before-connection-credit",
            "after-connection-credit",
            "after-send",
            "before-read",
            "after-read",
            "after-staging",
            "publication-intent",
            "after-publication",
            "before-finish",
            "after-finish",
        )
        for i, boundary in enumerate(boundaries):
            with self.subTest(boundary=boundary):
                plan = self.tls.plan(("archive",))
                root = self.base / f"crash-run-{i}"
                home = self.base / f"crash-home-{i}"
                home.mkdir()
                config = {
                    "root": str(root),
                    "host": str(self.base / f"crash-host-{i}"),
                    "home": str(home),
                    "plan": plan,
                    "fd": self.tls.sock.fileno(),
                    "nonce": self.tls.nonce,
                    "paths": list(self.tls.paths),
                    "ca": self.tls.origin.context.get_ca_certs(binary_form=True)[0].hex(),
                    "leaf": self.tls.origin.leaf_sha256,
                }
                path = self.base / f"child-{i}.json"
                path.write_bytes(encoded(config))
                p = subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        str(Path(__file__).with_name("runner_child.py")),
                        str(path),
                        boundary,
                    ],
                    pass_fds=(self.tls.sock.fileno(),),
                    capture_output=True,
                    timeout=30,
                )
                (self.base / f"child-{i}.stdout").write_bytes(p.stdout)
                (self.base / f"child-{i}.stderr").write_bytes(p.stderr)
                self.assertEqual(p.returncode, 71, p.stderr.decode())
                h = HostAuthority(Path(config["host"]), home, sample=base.synthetic_sample)
                try:
                    r = Runner(root, h, self.tls.origin, plan, reopen=True)
                    before = r.readback()
                    requests = len(self.tls.requests)
                    try:
                        after = r.resume()
                        self.assertGreaterEqual(
                            after["combined_application_debit"], before["combined_application_debit"]
                        )
                        self.assertEqual(after["physical"][-1]["state"], "ended")
                        if boundary in ("after-staging", "publication-intent"):
                            self.assertEqual(after["logical"], "blocked-unknown", after)
                            self.assertIn(
                                after["outcome"], ("RUNNER_PARTIAL_OUTPUT", "RUNNER_OUTPUT_UNKNOWN")
                            )
                            self.assertEqual(len(self.tls.requests), requests)
                        else:
                            self.assertEqual(after["logical"], "completed", after)
                        if boundary in ("after-publication", "before-finish", "after-finish"):
                            self.assertEqual(
                                after["combined_application_debit"], before["combined_application_debit"]
                            )
                            self.assertEqual(len(self.tls.requests), requests)
                            self.assertEqual(r.state["resources"]["r-0"]["parses"], 1)
                        (self.base / f"crash-{i}-receipt.json").write_bytes(
                            encoded(
                                {"boundary": boundary, "exit": p.returncode, "before": before, "after": after}
                            )
                        )
                    finally:
                        r.close()
                finally:
                    h.close()

    def test_live_cancel_joins_worker_before_finish(self):
        # Worker creates/uses/closes its SQLite connection in that same thread.
        entered = threading.Event()
        release = threading.Event()
        box = {}
        fail = []

        def worker():
            try:
                r = Runner(self.base / "thread-run", self.host, self.tls.origin, self.tls.plan())
                box["runner"] = r

                def event(n):
                    if n == "after-send":
                        entered.set()
                        self.assertTrue(release.wait(3))

                r.event = event
                try:
                    box["receipt"] = r.start()
                finally:
                    r.close()
            except BaseException as e:
                fail.append(e)

        t = threading.Thread(target=worker, name="own-runner-controller")
        t.start()
        self.assertTrue(entered.wait(4))
        r = box["runner"]
        reply = r.cancel()
        self.assertFalse(reply["acknowledged"])
        guard = io.IOGuard(r.root / "control")
        try:
            self.assertFalse(guard.acquire())
        finally:
            guard.close()
        with self.host.transaction() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM file_io WHERE state!='ended'").fetchone()[0], 1)
        with self.assertRaises(Refusal):
            r.readback()
        release.set()
        t.join(5)
        self.assertFalse(t.is_alive())
        self.assertEqual(fail, [])
        v = box["receipt"]
        self.assertTrue(v["cancel_ack"])
        self.assertEqual(v["logical"], "cancelled")
        self.assertEqual(v["physical"][-1]["state"], "ended")

    def test_finish_commit_failure_keeps_closed_facts(self):
        r = self.make()
        real = io.finish
        count = [0]

        def fail(*args, **kwargs):
            if not count[0]:
                count[0] += 1
                raise sqlite_error()
            return real(*args, **kwargs)

        with patch.object(io, "finish", side_effect=fail):
            v = r.start()
            self.assertEqual(v["physical"][-1]["state"], "physical-settlement-pending")
            self.assertEqual(r.settle()["physical"][-1]["state"], "ended")

    def test_lookup_unknown_no_start_retains_and_retries(self):
        r = self.make()
        real = io.begin

        def lost(*args, **kwargs):
            real(*args, **kwargs)
            raise OSError("own begin ACK lost")

        with (
            patch.object(io, "begin", side_effect=lost),
            patch.object(io, "lookup", side_effect=OSError("own ledger unavailable")),
        ):
            v = r.start()
            self.assertEqual(v["physical"][-1]["state"], "admission-unknown")
            self.assertFalse(r.active)
            with self.assertRaises(Refusal):
                r.close()
        r.event = lambda _: None
        self.assertEqual(r.resume()["logical"], "completed")
        self.assertEqual(len(r.state["physical"]), 2)

    def test_actual_wrong_ca_and_peer_fault(self):
        other = self.base / "other-ca"
        other.mkdir()
        ca, _, _, _ = certificates(other)
        origin = TLSFixtureOrigin(
            self.tls.sock,
            self.tls.nonce,
            self.tls.paths,
            hostname="research.test",
            ca_pem=ca,
            leaf_sha256=self.tls.origin.leaf_sha256,
            resolution=(("research.test", "127.0.0.1"),),
        )
        r = Runner(self.base / "wrong-ca", self.host, origin, self.tls.plan(("archive",)))
        self.runners.append(r)
        self.assertEqual(r.start()["outcome"], "FIXTURE_TLS_VERIFY")
        original = socket.socket.getpeername

        def wrong(sock):
            peer = original(sock)
            return (
                ("127.0.0.1", peer[1] + 1) if threading.current_thread() is threading.main_thread() else peer
            )

        r = self.make(self.tls.plan(("archive",)))
        with patch.object(socket.socket, "getpeername", wrong):
            self.assertEqual(r.start()["outcome"], "FIXTURE_PEER")
        self.assertEqual(r.readback()["physical"][-1]["state"], "ended")

    def test_retry_exhaustion_survives_explicit_resume(self):
        self.tls.mode = "error"
        r = self.make(self.tls.plan(("archive",)))
        v = r.start()
        self.assertEqual(v["outcome"], "ATTEMPTS_EXHAUSTED")
        self.assertEqual(v["combined_application_debit"], 3 * 17408)
        requests = len(self.tls.requests)
        v2 = r.resume()
        self.assertEqual(v2["combined_application_debit"], v["combined_application_debit"])
        self.assertEqual(len(self.tls.requests), requests)

    def test_corrupt_own_result_and_unbound_partial_block_without_get(self):
        r = self.make(self.tls.plan(("archive",)))
        self.completed(r)
        old = len(self.tls.requests)
        job = r.state["resources"]["r-0"]["job"]
        path = r.root / "output" / job / "result.json"
        original = path.read_bytes()
        obj = json.loads(original)
        obj["input"]["revision"] = "different-but-valid"
        path.write_bytes(encoded(obj))
        v = r.replay()
        self.assertEqual(v["outcome"], "RUNNER_PUBLICATION_BINDING")
        self.assertEqual(len(self.tls.requests), old)
        self.assertEqual(v["physical"][-1]["state"], "ended")

    def test_reserve_disk_full_and_same_volume_controls(self):
        r = self.make(self.tls.plan(("archive",)))

        class Low:
            f_bavail = 1
            f_frsize = 4096

        fired = [False]

        def event(n):
            if n == "before-resource" and not fired[0]:
                fired[0] = True
                with patch("os.fstatvfs", return_value=Low()):
                    with self.assertRaises(Refusal) as e:
                        r._disk(1)
                    self.assertEqual(e.exception.code, "DISK_RESERVE")

        r.event = event
        self.completed(r)
        r = self.make(self.tls.plan(("archive",)))

        def full(fd, data):
            raise OSError(28, "own ENOSPC injection")

        with patch("splime_research06.transport.os.write", side_effect=full):
            v = r.start()
        self.assertEqual(v["outcome"], "OSERROR")
        self.assertEqual(v["physical"][-1]["state"], "ended")
        self.assertFalse(list(r.session.root.glob("input-*")))
        # Same-volume refusal uses an own metadata fault, never a second volume payload.
        original_stat = os.stat

        def bad_stat(path, *args, **kwargs):
            value = original_stat(path, *args, **kwargs)
            if path == self.host.root:
                values = list(value)
                values[2] = value.st_dev + 1
                return os.stat_result(values)
            return value

        with patch("os.stat", side_effect=bad_stat):
            with self.assertRaises(Refusal) as e:
                self.make(self.tls.plan(("archive",)))
            self.assertEqual(e.exception.code, "RUNNER_VOLUME")

    def test_live_and_unknown_child_hold_until_actual_end(self):
        for i, boundary in enumerate(
            ("pause:after-begin", "unknown-close", "replay-close-unknown", "cancel-close-unknown")
        ):
            with self.subTest(boundary=boundary):
                plan = self.tls.plan(("archive",))
                root = self.base / f"live-run-{i}"
                home = self.base / f"live-home-{i}"
                home.mkdir()
                config = {
                    "root": str(root),
                    "host": str(self.base / f"live-host-{i}"),
                    "home": str(home),
                    "plan": plan,
                    "fd": self.tls.sock.fileno(),
                    "nonce": self.tls.nonce,
                    "paths": list(self.tls.paths),
                    "ca": self.tls.origin.context.get_ca_certs(binary_form=True)[0].hex(),
                    "leaf": self.tls.origin.leaf_sha256,
                }
                path = self.base / f"live-child-{i}.json"
                path.write_bytes(encoded(config))
                child = Path(__file__).with_name("runner_child.py")
                p = subprocess.Popen(
                    [sys.executable, "-B", str(child), str(path), boundary],
                    pass_fds=(self.tls.sock.fileno(),),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                try:
                    self.assertTrue(select.select([p.stdout], [], [], 10)[0])
                    line = p.stdout.readline()
                    self.assertIn(b"OWN_", line)
                    with self.assertRaises(PersonalError):
                        HostAuthority(Path(config["host"]), home, sample=base.synthetic_sample)
                    g = io.IOGuard(root / "control")
                    try:
                        self.assertFalse(g.acquire())
                    finally:
                        g.close()
                    if boundary in ("unknown-close", "replay-close-unknown", "cancel-close-unknown"):
                        receipt = json.loads(root.with_suffix(".unknown.json").read_text())
                        self.assertEqual(receipt["physical"][-1]["state"], "physical-end-unknown")
                        self.assertEqual(receipt["logical"], "blocked-unknown")
                    out, err = p.communicate(b"x", timeout=10)
                    self.assertEqual(p.returncode, 0 if boundary.startswith("pause:") else 71, err.decode())
                finally:
                    if p.poll() is None:
                        # Release only this own child via its own control pipe; no foreign signals.
                        p.communicate(b"x", timeout=10)
                h = HostAuthority(Path(config["host"]), home, sample=base.synthetic_sample)
                try:
                    r = Runner(root, h, self.tls.origin, plan, reopen=True)
                    try:
                        before = r.readback()
                        previous_requests = len(self.tls.requests)
                        after = r.resume()
                        self.assertEqual(
                            after["logical"],
                            "cancelled" if boundary == "cancel-close-unknown" else "completed",
                            after,
                        )
                        if boundary == "cancel-close-unknown":
                            self.assertTrue(after["cancel_ack"])
                            self.assertEqual(len(self.tls.requests), previous_requests)
                        self.assertGreaterEqual(
                            after["combined_application_debit"], before["combined_application_debit"]
                        )
                    finally:
                        r.close()
                finally:
                    h.close()

    def test_tls_deadline_and_endpoint_rebinding_refuse(self):
        r = self.make(self.tls.plan(("archive",)))
        import splime_research06.transport as transport

        real_clock = transport.Clock

        class Expired(real_clock):
            def check(self):
                super().check()
                if self.steps > 5:
                    raise Refusal("DEADLINE")

        with patch.object(transport, "Clock", Expired):
            v = r.start()
        self.assertEqual(v["outcome"], "DEADLINE")
        self.assertEqual(v["physical"][-1]["state"], "ended")
        old = r.root
        plan = r.plan
        r.close()
        otherdir = self.base / "rebind"
        otherdir.mkdir()
        other = TLSFixture(otherdir)
        try:
            with self.assertRaises(Refusal) as e:
                Runner(old, self.host, other.origin, plan, reopen=True)
            self.assertEqual(e.exception.code, "RUNNER_IDENTITY_CHANGED")
        finally:
            other.close()

    def test_native_sqlite_finish_commit_failure_and_ack_loss(self):
        import sqlite3

        real_connect = sqlite3.connect
        for lost in (False, True):
            with self.subTest(lost_ack=lost):
                r = self.make(self.tls.plan(("archive",)))
                fired = [False]

                class Connection(sqlite3.Connection):
                    finishing = False

                    def execute(self, sql, *args, **kwargs):
                        if "UPDATE file_io SET state='ended',reason='io_handles_closed_joined'" in sql:
                            self.finishing = True
                        return super().execute(sql, *args, **kwargs)

                    def commit(self):
                        if self.finishing and not fired[0]:
                            fired[0] = True
                            if lost:
                                super().commit()
                            raise sqlite3.OperationalError("own injected Host COMMIT/ACK")
                        return super().commit()

                def connect(*args, **kwargs):
                    if args and str(args[0]) == str(self.host.root / "host.sqlite3"):
                        kwargs["factory"] = Connection
                    return real_connect(*args, **kwargs)

                with patch("sqlite3.connect", side_effect=connect):
                    v = r.start()
                    self.assertTrue(fired[0])
                    self.assertTrue(r.closed_facts)
                    self.assertEqual(v["physical"][-1]["state"], "physical-settlement-pending")
                    self.assertEqual(r.settle()["logical"], "completed")

    def test_parent_replacement_and_invalid_range_before_payload(self):
        plan = self.tls.plan(("gguf",))
        plan["resources"][0]["range"] = "bytes=1-3"
        with self.assertRaises(Refusal) as e:
            self.make(plan)
        self.assertEqual(e.exception.code, "RUNNER_RANGE")
        r = self.make()
        out = r.root / "output"
        saved = self.base / "owned-output-saved"
        out.rename(saved)
        foreign = self.base / "foreign-output"
        foreign.mkdir()
        sentinel = foreign / "sentinel"
        sentinel.write_bytes(b"foreign unchanged")
        out.symlink_to(foreign, target_is_directory=True)
        try:
            with self.assertRaises(Refusal):
                r.start()
            self.assertEqual(self.tls.requests, [])
            self.assertEqual(sentinel.read_bytes(), b"foreign unchanged")
        finally:
            out.unlink()
            saved.rename(out)  # Harness restores only its own deliberate substitution.


def sqlite_error():
    import sqlite3

    return sqlite3.OperationalError("own injected before finish commit")
