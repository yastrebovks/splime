"""R25 own TLS/SQLite/FD regressions; memory inventory explicitly synthetic."""

import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from spl.daemon import host_file_io as io
from spl.daemon.host_resources import HostAuthority
from splime_research06.core import Refusal, encoded
from splime_research06.runner import Runner
from runner_fixtures import TLSFixture
from test_runner24 import synthetic_sample


class Repair25Tests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="repair25-")).resolve()
        self.tls = TLSFixture(self.base)
        self.home = self.base / "home"
        self.home.mkdir()
        self.host = HostAuthority(self.base / "host", self.home, sample=synthetic_sample)
        self.runners = []

    def make(self, **kw):
        r = Runner(
            self.base / ("run" + str(len(self.runners))),
            self.host,
            self.tls.origin,
            self.tls.plan(("archive",)),
            **kw,
        )
        self.runners.append(r)
        return r

    def tearDown(self):
        for r in self.runners:
            if r.fds:
                r.close()
        self.host.close()
        self.tls.close()
        self.assertEqual(self.tls.errors, [])

    def test_actual_cached_reader_and_census_close_hold_then_controller_end(self):
        for i, mode in enumerate(("cached-close", "census-close")):
            with self.subTest(mode=mode):
                home = self.base / f"child-home-{i}"
                home.mkdir()
                cfg = dict(
                    root=str(self.base / f"child-run-{i}"),
                    host=str(self.base / f"child-host-{i}"),
                    home=str(home),
                    plan=self.tls.plan(("archive",)),
                    fd=self.tls.sock.fileno(),
                    nonce=self.tls.nonce,
                    paths=list(self.tls.paths),
                    ca=self.tls.origin.context.get_ca_certs(binary_form=True)[0].hex(),
                    leaf=self.tls.origin.leaf_sha256,
                    record=str(self.base / f"child-record-{i}.json"),
                )
                config = self.base / f"child-config-{i}.json"
                config.write_bytes(encoded(cfg))
                argv = [
                    sys.executable,
                    "-B",
                    str(Path(__file__).with_name("runner25_child.py")),
                    str(config),
                    mode,
                ]
                p = subprocess.Popen(
                    argv,
                    pass_fds=(self.tls.sock.fileno(),),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                try:
                    self.assertTrue(select.select([p.stdout], [], [], 15)[0])
                    line = p.stdout.readline()
                    self.assertEqual(line.strip(), b"OWN_LIVE_READER_HELD")
                    before = json.loads(Path(cfg["record"]).read_text())
                    g = io.IOGuard(Path(cfg["root"]) / "control")
                    try:
                        self.assertFalse(g.acquire())
                    finally:
                        g.close()
                    out, err = p.communicate(b"x", timeout=15)
                    self.assertEqual(p.returncode, 73, err.decode())
                finally:
                    if p.poll() is None:
                        out, err = p.communicate(b"x", timeout=15)
                    (self.base / f"child-{i}.stdout").write_bytes(line + out)
                    (self.base / f"child-{i}.stderr").write_bytes(err)
                h = HostAuthority(Path(cfg["host"]), home, sample=synthetic_sample)
                try:
                    r = Runner(Path(cfg["root"]), h, self.tls.origin, cfg["plan"], reopen=True)
                    try:
                        gets = len(self.tls.requests)
                        metadata = r.readback()
                        after = r.resume()
                        self.assertEqual(
                            after["combined_application_debit"],
                            before["receipt"]["combined_application_debit"],
                        )
                        self.assertEqual(len(self.tls.requests), gets)
                        self.assertTrue(all(x["state"] == "ended" for x in after["physical"]))
                        if mode == "cached-close":
                            self.assertEqual(after["logical"], "completed", after)
                            self.assertEqual(len(list((r.root / "output").glob("job-*"))), 1)
                        else:
                            self.assertNotEqual(after["logical"], "completed")
                            self.assertEqual(after["accounting_failure"]["code"], "OSERROR")
                            self.assertEqual(len(after["physical"]), len(metadata["physical"]))
                        (self.base / f"child-proof-{i}.json").write_bytes(
                            encoded(
                                dict(
                                    argv=argv,
                                    exit=p.returncode,
                                    before=before,
                                    reopened=metadata,
                                    after=after,
                                    new_GET=0,
                                    no_SQL_reset=True,
                                )
                            )
                        )
                    finally:
                        r.close()
                finally:
                    h.close()

    def test_cached_resume_positive_no_get_or_credit_reset(self):
        r = self.make()
        work = r._work

        def stop():
            row = r.db.execute("SELECT state FROM resources").fetchone()
            if row is not None and row[0] == "complete":
                raise Refusal("OWN_INTERRUPTION")
            work()

        r._work = stop
        first = r.start()
        r._work = work
        last = r.resume()
        self.assertEqual(first["logical"], "failed")
        self.assertEqual(last["logical"], "completed")
        self.assertEqual(last["combined_application_debit"], first["combined_application_debit"])
        self.assertEqual(len(self.tls.requests), 1)

    def test_final_unknown_output_durable_blocker_reopen_resume_metadata_only(self):
        r = self.make()
        sentinel = r.root / "output" / "foreign-sentinel"

        def event(n):
            if n == "after-publication":
                sentinel.write_bytes(b"own unexpected object never adopted or deleted")

        r.event = event
        first = r.start()
        self.assertEqual(first["logical"], "blocked-unknown")
        self.assertEqual(first["outcome"], "RUNNER_OUTPUT_UNKNOWN")
        self.assertEqual(first["accounting_failure"]["phase"], "final_census")
        self.assertEqual(first["primary_failure"], first["accounting_failure"])
        self.assertEqual(first["retained_status"], "UNKNOWN")
        self.assertIsNone(first["retained"])
        self.assertEqual(first["reservation_credit_bytes"], 0)
        self.assertEqual(first["physical"][-1]["state"], "ended")
        self.assertIsNotNone(first["results"]["r-0"])
        r.close()
        with patch(
            "splime_research06.runner.read_regular",
            side_effect=AssertionError("payload read without admission"),
        ):
            reopened = Runner(r.root, self.host, self.tls.origin, r.plan, reopen=True)
            self.runners.append(reopened)
            self.assertEqual(reopened.readback(), first)
            self.assertEqual(reopened.resume(), first)
        self.assertTrue(sentinel.exists())
        self.assertEqual(len(self.tls.requests), 1)
        (self.base / "blocker.json").write_bytes(encoded(first))

    def test_primary_failure_and_cancel_preserved_with_secondary_census(self):
        for cancel in (False, True):
            with self.subTest(cancel=cancel):
                r = self.make()

                def event(n):
                    if n == "after-publication":
                        (r.root / "output" / "foreign-sentinel").write_bytes(b"own sentinel")
                        if cancel:
                            r.cancel()
                        else:
                            raise Refusal("OWN_PRIMARY")

                r.event = event
                first = r.start()
                self.assertEqual(first["outcome"], "CANCELLED" if cancel else "OWN_PRIMARY")
                self.assertEqual(first["primary_failure"]["code"], first["outcome"])
                self.assertEqual(first["accounting_failure"]["code"], "RUNNER_OUTPUT_UNKNOWN")
                self.assertEqual(first["cancel_ack"], cancel)
                self.assertEqual(first["physical"][-1]["state"], "ended")
                self.assertEqual(r.resume(), first)
                r.close()
                new = Runner(r.root, self.host, self.tls.origin, r.plan, reopen=True)
                self.runners.append(new)
                self.assertEqual(new.resume(), first)

    def test_known_output_over_disk_cap_is_failed_census_not_success(self):
        r = self.make()

        def event(n):
            if n == "after-publication":
                job = r.state["resources"]["r-0"]["job"]
                member = next((r.root / "output" / job).glob("member-*"))
                with member.open("r+b") as f:
                    f.truncate(9 << 20)  # Bounded sparse own fixture; never fill user disk.

        r.event = event
        receipt = r.start()
        self.assertEqual(receipt["outcome"], "RUNNER_DISK_CAP")
        self.assertEqual(receipt["retained_status"], "UNKNOWN")
        self.assertIsNone(receipt["retained"])
        self.assertEqual(receipt["physical"][-1]["state"], "ended")
        self.assertEqual(r.resume(), receipt)

    def test_final_reserve_and_enospc_stat_failures_are_durable(self):
        for enospc in (False, True):
            with self.subTest(enospc=enospc):
                r = self.make()
                published = [False]
                r.event = lambda n: published.__setitem__(0, True) if n == "after-publication" else None
                real_stat, real_free = os.stat, os.fstatvfs

                def stat_fault(path, *args, **kwargs):
                    if enospc and published[0] and path == ".research06.lock":
                        raise OSError(28, "own bounded census stat ENOSPC")
                    return real_stat(path, *args, **kwargs)

                def reserve(fd):
                    caller = sys._getframe(1)
                    census = False
                    for _ in range(6):
                        if caller is None:
                            break
                        census |= caller.f_code.co_name == "_disk"
                        caller = caller.f_back
                    if not enospc and published[0] and census:

                        class Low:
                            f_bavail = 1
                            f_frsize = 4096

                        return Low()
                    return real_free(fd)

                with patch("os.stat", side_effect=stat_fault), patch("os.fstatvfs", side_effect=reserve):
                    result = r.start()
                code = "OSERROR" if enospc else "DISK_RESERVE"
                self.assertEqual(result["outcome"], code)
                self.assertEqual(result["accounting_failure"]["code"], code)
                self.assertEqual(result["retained_status"], "UNKNOWN")
                self.assertEqual(result["physical"][-1]["state"], "ended")
                self.assertEqual(r.resume(), result)

    def test_positive_census_reopen_is_stale_until_explicit_admitted_replay(self):
        r = self.make()
        first = r.start()
        self.assertEqual(first["format_version"], "splime-research-runner/2")
        self.assertEqual(first["retained_status"], "CHECKPOINT")
        self.assertGreater(first["retained"]["logical_bytes"], 0)
        r.close()
        new = Runner(r.root, self.host, self.tls.origin, r.plan, reopen=True)
        self.runners.append(new)
        stale = new.readback()
        self.assertEqual(stale["retained_status"], "STALE")
        self.assertIsNone(stale["retained"])
        self.assertEqual(stale["retained_last_checkpoint"], first["retained"])
        self.assertEqual(stale["reservation_credit_bytes"], 0)
        self.assertEqual(new.resume(), stale)
        replay = new.replay()
        self.assertEqual(replay["retained_status"], "CHECKPOINT")
        self.assertEqual(replay["results"], first["results"])
        self.assertEqual(replay["combined_application_debit"], first["combined_application_debit"])
        self.assertEqual(len(self.tls.requests), 1)

    def test_census_commit_failure_and_lost_ack_preserve_measurement_before_finish(self):
        import sqlite3

        original = sqlite3.connect
        for failed_census in (False, True):
            for lost_ack in (False, True):
                with self.subTest(failed_census=failed_census, lost_ack=lost_ack):
                    fired = [False]

                    class Connection(sqlite3.Connection):
                        census = False

                        def execute(self, sql, *args, **kwargs):
                            if sql.startswith("UPDATE runner SET state="):
                                state = json.loads(args[0][0])
                                self.census = state["retained_status"] == (
                                    "UNKNOWN" if failed_census else "CHECKPOINT"
                                )
                            return super().execute(sql, *args, **kwargs)

                        def commit(self):
                            if self.census and not fired[0]:
                                fired[0] = True
                                if lost_ack:
                                    super().commit()
                                raise sqlite3.OperationalError("own final census COMMIT/ACK failure")
                            return super().commit()

                    def connect(*a, **kw):
                        if str(a[0]).endswith("ledger.sqlite"):
                            kw["factory"] = Connection
                        return original(*a, **kw)

                    with patch("sqlite3.connect", side_effect=connect):
                        r = self.make()
                    if failed_census:

                        def sentinel(n):
                            if n == "after-publication":
                                (r.root / "output" / "foreign-sentinel").write_bytes(b"own never delete")

                        r.event = sentinel
                    with self.assertRaises(sqlite3.OperationalError):
                        r.start()
                    self.assertTrue(fired[0])
                    self.assertIsNotNone(r.pending_census)
                    self.assertTrue(r.closed_facts)
                    with self.assertRaises(Refusal) as e:
                        r.readback()
                    self.assertEqual(e.exception.code, "RUNNER_ACCOUNTING_PERSISTENCE_PENDING")
                    with self.host.transaction() as db:
                        row = db.execute(
                            "SELECT state FROM file_io WHERE key=?", (r._physical()["key"],)
                        ).fetchone()
                    self.assertEqual(row["state"], "running")
                    receipt = r.settle()
                    self.assertIsNone(r.pending_census)
                    self.assertEqual(receipt["physical"][-1]["state"], "ended")
                    self.assertEqual(
                        receipt["outcome"],
                        "RUNNER_OUTPUT_UNKNOWN" if failed_census else "OBSERVATIONS_RECORDED",
                    )
                    self.assertEqual(receipt["logical"], "blocked-unknown" if failed_census else "completed")
                    self.assertEqual(receipt["combined_application_debit"], 17408 + len(self.tls.archive) + 1)
                    self.assertEqual(r.resume(), receipt)
