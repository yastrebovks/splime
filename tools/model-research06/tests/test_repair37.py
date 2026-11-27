"""Residual R35-02: real owned FDs/SQLite/Host, explicit synthetic capacity."""

from pathlib import Path
from copy import deepcopy
import errno
import hashlib
import json
import os
import ssl
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from spl.daemon.host_resources import HostAuthority
from splime_research06 import workspace
from splime_research06.core import Refusal, encoded, read_regular
from splime_research06.upstream import ResearchRunner
from splime_research06.upstream_connector import FixtureConnector
from test_repair36 import Fixture, synthetic


def live(fd):
    try:
        os.fstat(fd)
        return True
    except OSError as error:
        assert error.errno == errno.EBADF
        return False


class Primitives(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="r37-fd-")).resolve()
        self.rows = []

    def tearDown(self):
        (self.root / "scenario.json").write_bytes(encoded(dict(test=self.id(), rows=self.rows)))

    def test_anchor_normal_open_refusal_and_ambiguous_close(self):
        for case in ("normal", "open", "parent", "parent-and-child", "reused-parent"):
            base = self.root / case
            base.mkdir()
            child = base / "child"
            child.mkdir()
            real_open, real_close = os.open, os.close
            opened, attempts, victims, foreign = [], [], [], []
            armed = False

            def opening(path, flags, *args, **kw):
                nonlocal armed
                if str(path) == "child" and case == "open":
                    raise OSError(2, "owned missing directory fixture")
                fd = real_open(path, flags, *args, **kw)
                opened.append((fd, str(path)))
                if str(path) == "child":
                    armed = True
                return fd

            def closing(fd):
                nonlocal armed
                if armed:
                    attempts.append(fd)
                if armed and case in ("parent", "parent-and-child", "reused-parent") and not victims:
                    victims.append(fd)
                    if case == "reused-parent":
                        real_close(fd)
                        f = real_open(base, os.O_RDONLY | os.O_DIRECTORY)
                        self.assertEqual(f, fd)
                        foreign.append(f)
                    raise OSError(5, "ambiguous parent close")
                if case == "parent-and-child" and victims and fd == opened[-1][0]:
                    victims.append(fd)
                    raise OSError(11, "independent child cleanup")
                return real_close(fd)

            caught = None
            with patch("os.open", opening), patch("os.close", closing):
                try:
                    fd = workspace.anchor(child)
                except OSError as error:
                    caught = error
                else:
                    self.assertEqual(case, "normal")
                    self.assertEqual(os.fstat(fd).st_ino, child.stat().st_ino)
                    real_close(fd)
            if case == "open":
                self.assertFalse(caught.end_unknown)
                self.assertFalse(live(opened[-1][0]))
            elif case != "normal":
                self.assertTrue(caught.end_unknown)
                parent = victims[0]
                self.assertEqual(attempts.count(parent), 1, "must not retry ambiguous/reused slot")
                self.assertTrue(live(parent))
                child_fd = opened[-1][0]
                self.assertEqual(live(child_fd), case == "parent-and-child")
                self.assertEqual(
                    len(getattr(caught, "cleanup_failures", [])), int(case == "parent-and-child")
                )
                # Positive fixture teardown only; no product end claim follows.
                for fd in set(victims + foreign):
                    if live(fd):
                        real_close(fd)
            self.rows.append(
                dict(
                    case=case,
                    end_unknown=getattr(caught, "end_unknown", False),
                    cleanup=getattr(caught, "cleanup_failures", []),
                    attempts=attempts,
                )
            )

    def test_constructor_primary_and_all_reader_lock_errors(self):
        for case in ("normal", "primary-only", "two-readers", "readers-plus-lock"):
            base = self.root / case
            base.mkdir()
            prior = base / ("job-" + "1" * 32)
            prior.mkdir()
            report = prior / "result.json"
            report.write_bytes(
                encoded(dict(format_version="splime-research06/1", kind="gguf", profile_complete=False))
            )
            lock = base / ".research06.lock"
            lock.touch()
            targets = {report.stat().st_ino: 5, prior.stat().st_ino: 11, lock.stat().st_ino: 9}
            real_read, real_close = os.read, os.close
            leaks, unknown = [], []

            def reading(fd, n):
                if case != "normal" and os.fstat(fd).st_ino == report.stat().st_ino:
                    raise Refusal("PRIMARY_REPORT_READ")
                return real_read(fd, n)

            def closing(fd):
                ino = os.fstat(fd).st_ino
                fail = ino in targets and case in ("two-readers", "readers-plus-lock")
                if ino == lock.stat().st_ino and case != "readers-plus-lock":
                    fail = False
                if fail:
                    leaks.append(fd)
                    raise OSError(targets[ino], "independent close")
                return real_close(fd)

            error = None
            with patch("os.read", reading), patch("os.close", closing):
                try:
                    w = workspace.Workspace(
                        base, allow_existing=True, end_unknown=lambda: unknown.append(True)
                    )
                except Refusal as caught:
                    error = caught
            if case == "normal":
                w.cleanup()
                w.close()
                self.assertIsNone(error)
            else:
                self.assertEqual(error.code, "PRIMARY_REPORT_READ")
                expected = 3 if case == "readers-plus-lock" else 2 if case == "two-readers" else 0
                self.assertEqual(len(getattr(error, "cleanup_failures", [])), expected)
                self.assertEqual(len(leaks), expected)
                self.assertEqual(bool(unknown), bool(expected))
                machine = workspace.failure_dict(error)
                if expected:
                    details = json.loads(machine["detail"])
                    self.assertEqual([x["errno"] for x in details["cleanup_failures"]], [5, 11, 9][:expected])
            for fd in leaks:
                self.assertTrue(live(fd))
                real_close(fd)
            self.rows.append(
                dict(
                    case=case,
                    machine=workspace.failure_dict(error) if error else None,
                    live_fds=len(leaks),
                    unknown_callbacks=len(unknown),
                )
            )

    def test_publication_write_close_and_shared_reader_diagnostics(self):
        for case in ("normal", "write-only", "close-only", "write-and-close"):
            base = self.root / case
            base.mkdir()
            w = workspace.Workspace(base)
            real_write, real_close = os.write, os.close
            target = None
            leaks = []

            def writing(fd, data):
                nonlocal target
                target = fd
                if case in ("write-only", "write-and-close"):
                    raise OSError(28, "primary ENOSPC")
                return real_write(fd, data)

            def closing(fd):
                if fd == target and case in ("close-only", "write-and-close"):
                    leaks.append(fd)
                    raise OSError(5, "secondary close EIO")
                return real_close(fd)

            error = None
            with patch("os.write", writing), patch("os.close", closing):
                try:
                    w.publish(b"own inert bytes")
                except OSError as caught:
                    error = caught
            if case == "normal":
                self.assertIsNone(error)
            else:
                self.assertEqual(error.errno, 28 if "write" in case else 5)
                machine = workspace.failure_dict(error)
                if case == "write-and-close":
                    detail = json.loads(machine["detail"])
                    self.assertEqual(detail["primary_errno"], 28)
                    self.assertEqual([x["errno"] for x in detail["cleanup_failures"]], [5])
            for fd in leaks:
                self.assertTrue(live(fd))
                real_close(fd)
            w.cleanup()
            if leaks:
                with self.assertRaises(Refusal):
                    w.close()
                with self.assertRaises(Refusal):
                    w.close()  # no retry of unknown slots
            else:
                w.close()
            self.rows.append(dict(case=case, machine=workspace.failure_dict(error) if error else None))
        source = self.root / "read.bin"
        source.write_bytes(b"readable")
        self.assertEqual(read_regular(source, 8), b"readable")
        leaks = []
        real_close = os.close

        def close_reader(fd):
            if os.fstat(fd).st_ino == source.stat().st_ino:
                leaks.append(fd)
                raise OSError(5, "reader close")
            return real_close(fd)

        with patch("os.close", close_reader):
            with self.assertRaises(Refusal) as caught:
                read_regular(source, 1)
        self.assertEqual(caught.exception.code, "INPUT_LIMIT")
        self.assertEqual(len(caught.exception.cleanup_failures), 1)
        self.assertTrue(caught.exception.end_unknown)
        for fd in leaks:
            self.assertTrue(live(fd))
            real_close(fd)
        self.rows.append(
            dict(case="read-refusal-plus-close", machine=workspace.failure_dict(caught.exception))
        )

    def test_existing_result_schema_diagnostic_bound(self):
        from jsonschema import Draft202012Validator
        from importlib.resources import files

        # Serializer stays within the old detail1024/maxItems8; grammar unchanged.
        error = OSError(28, "primary")
        error.cleanup_failures = [dict(handle="h" * 24, type="t" * 16, errno=5) for _ in range(8)]
        d = workspace.failure_dict(error)
        self.assertLessEqual(len(d["detail"]), 1024)
        self.assertEqual(len(json.loads(d["detail"])["cleanup_failures"]), 8)
        self.assertEqual(set(d), {"code", "detail", "blocked"})
        schema = json.loads(files("splime_research06").joinpath("result-v1.schema.json").read_text())
        Draft202012Validator(schema["properties"]["failures"]).validate([d])

    def test_legacy_replay_guard_uses_real_reader_markers(self):
        from splime_research06.runner import Runner

        source = self.root / "legacy-reader.bin"
        source.write_bytes(b"readable")
        # Isolate the changed legacy wrapper while its bound operation uses the
        # actual shared reader. No Host row or positive-end witness is fabricated.
        runner = object.__new__(Runner)
        runner._replay_bound = lambda *_: read_regular(source, 1)
        real_close = os.close
        for case in ("primary-only", "primary-and-close"):
            runner.parse_end_unknown = False
            runner.closed_facts = True
            leaks = []

            def closing(fd):
                if case == "primary-and-close" and os.fstat(fd).st_ino == source.stat().st_ino:
                    leaks.append(fd)
                    raise OSError(5, "own legacy reader close")
                return real_close(fd)

            with patch("os.close", closing), self.assertRaises(Refusal) as caught:
                runner._replay({}, {})
            self.assertEqual(caught.exception.code, "INPUT_LIMIT")
            self.assertEqual(runner.parse_end_unknown, bool(leaks))
            self.assertEqual(runner.closed_facts, not bool(leaks))
            for fd in leaks:
                self.assertTrue(live(fd))
                real_close(fd)
            self.rows.append(
                dict(
                    case=case,
                    unknown=runner.parse_end_unknown,
                    machine=workspace.failure_dict(caught.exception),
                )
            )

    def test_archive_member_primary_and_cleanup_reader_controls(self):
        from fixtures import pack, provenance, tree
        from splime_research06.inspect import run, validate_result

        data = pack(tree())
        source = self.root / "input.tar.gz"
        source.write_bytes(data)
        for case in ("normal", "primary-only", "cleanup-only", "both"):
            output = self.root / case
            output.mkdir()
            real_open, real_read, real_close = os.open, os.read, os.close
            readers, leaks, unknown = set(), [], []

            def opening(path, flags, *args, **kw):
                fd = real_open(path, flags, *args, **kw)
                if str(path).startswith("member-") and flags & os.O_ACCMODE == os.O_RDONLY:
                    readers.add(fd)
                return fd

            def reading(fd, n):
                if fd in readers and case in ("primary-only", "both"):
                    raise Refusal("PRIMARY_MACHO_READ")
                return real_read(fd, n)

            def closing(fd):
                if fd in readers:
                    readers.remove(fd)
                    if case in ("cleanup-only", "both"):
                        leaks.append(fd)
                        raise OSError(5, "own member reader cleanup")
                return real_close(fd)

            with patch("os.open", opening), patch("os.read", reading), patch("os.close", closing):
                try:
                    result = run(
                        "archive",
                        source,
                        provenance(data),
                        output,
                        entry="bin/llama-cli",
                        end_unknown=lambda: unknown.append(True),
                        retain_unknown=True,
                    )
                except (Refusal, OSError) as error:
                    self.assertIn(case, ("cleanup-only", "both"))
                    self.assertTrue(error.end_unknown)
                    self.assertEqual(
                        error.code if isinstance(error, Refusal) else error.errno,
                        "PRIMARY_MACHO_READ" if case == "both" else 5,
                    )
                    machine = workspace.failure_dict(error)
                    if case == "both":
                        self.assertEqual(len(json.loads(machine["detail"])["cleanup_failures"]), 1)
                    self.assertTrue(error.parser_failures)
                else:
                    validate_result(result)
                    self.assertFalse(unknown)
                    self.assertEqual(result["status"], "OBSERVED" if case == "normal" else "FAILED")
                    if case == "primary-only":
                        self.assertEqual(result["failures"][0]["code"], "PRIMARY_MACHO_READ")
                    machine = result["failures"]
            for fd in leaks:
                self.assertTrue(live(fd))
                real_close(fd)
            self.rows.append(dict(case=case, diagnostic=machine, live_fds=len(leaks), unknown=bool(unknown)))

    def test_archive_writer_primary_and_cleanup_controls(self):
        from fixtures import pack, provenance, tree
        from splime_research06.inspect import run, validate_result

        data = pack(tree())
        source = self.root / "input.tar.gz"
        source.write_bytes(data)
        for case in ("normal", "primary-only", "cleanup-only", "both"):
            output = self.root / case
            output.mkdir()
            real_open, real_write, real_close = os.open, os.write, os.close
            readers, leaks, unknown = set(), [], []

            def opening(path, flags, *args, **kw):
                fd = real_open(path, flags, *args, **kw)
                if str(path).startswith("member-") and flags & os.O_ACCMODE == os.O_WRONLY:
                    readers.add(fd)
                return fd

            def writing(fd, data):
                if fd in readers and case in ("primary-only", "both"):
                    raise OSError(28, "primary archive ENOSPC")
                return real_write(fd, data)

            def closing(fd):
                if fd in readers:
                    readers.remove(fd)
                    if case in ("cleanup-only", "both"):
                        leaks.append(fd)
                        raise OSError(5, "own member reader cleanup")
                return real_close(fd)

            with patch("os.open", opening), patch("os.write", writing), patch("os.close", closing):
                try:
                    result = run(
                        "archive",
                        source,
                        provenance(data),
                        output,
                        entry="bin/llama-cli",
                        end_unknown=lambda: unknown.append(True),
                        retain_unknown=True,
                    )
                except (Refusal, OSError) as error:
                    self.assertIn(case, ("cleanup-only", "both"))
                    self.assertTrue(error.end_unknown)
                    self.assertEqual(
                        error.code if isinstance(error, Refusal) else error.errno,
                        28 if case == "both" else 5,
                    )
                    machine = workspace.failure_dict(error)
                    if case == "both":
                        self.assertEqual(len(json.loads(machine["detail"])["cleanup_failures"]), 1)
                    self.assertTrue(error.parser_failures)
                else:
                    validate_result(result)
                    self.assertFalse(unknown)
                    self.assertEqual(result["status"], "OBSERVED" if case == "normal" else "FAILED")
                    if case == "primary-only":
                        self.assertEqual(result["failures"][0]["code"], "FILESYSTEM_IO")
                        self.assertEqual(result["failures"][0]["detail"], "28")
                    machine = result["failures"]
            for fd in leaks:
                self.assertTrue(live(fd))
                real_close(fd)
            self.rows.append(dict(case=case, diagnostic=machine, live_fds=len(leaks), unknown=bool(unknown)))


class Integration(Fixture):
    def test_old_contract_and_grant_refuse_before_mutation(self):
        from splime_research06.upstream_contract import authorization

        plan = deepcopy(self.tls.plan(("gguf",)))
        root = self.base / "old-plan-must-not-exist"
        plan["store"] = str(root)
        plan["contract"]["package"] = "0.3.1"
        with self.assertRaises(Refusal) as caught:
            ResearchRunner(root, self.host, plan, connector=FixtureConnector(self.tls.origin))
        self.assertEqual(caught.exception.code, "UPSTREAM_CONTRACT")
        self.assertFalse(root.exists())
        runner = self.make()
        before = runner.readback()
        old = deepcopy(runner.plan)
        old["contract"]["package"] = "0.3.1"
        grant = authorization(
            old,
            old["resources"][0],
            "headers",
            old["resources"][0]["url"],
            approval="OWN OLD BINDING NEGATIVE FIXTURE",
        )
        with self.assertRaises(Refusal):
            runner.authorize("payload-0", grant)
        self.assertEqual(runner.readback(), before)
        self.assertEqual(self.tls.requests, [])
        self.rows.append(dict(old_state_plan_refused=True, grant_mutation=False, before=before))

    def test_both_census_transitions_owner_exit_and_persistence(self):
        for fault in ("initial", "final", "final-cleanup", "final-precommit", "final-ack", "cancel-final"):
            with self.subTest(fault=fault):
                self.child(fault)

    def test_parser_constructor_publication_final_close_diagnostics_to_receipt(self):
        for fault in ("constructor-diag", "publish-diag", "final-close"):
            with self.subTest(fault=fault):
                self.child(fault)

    def test_normal_first_second_replay_shared_boundary(self):
        r = self.make(("gguf", "gguf"))
        first = self.body(r)
        second = self.body(r, "payload-1")
        value = r.replay()
        self.assertEqual(value["logical"], "completed", value)
        self.assertEqual(value["results"]["payload-0"], first["results"]["payload-0"])
        self.assertEqual(value["results"], second["results"])
        self.assertEqual(value["combined_application_debit"], second["combined_application_debit"])
        self.rows.append(dict(first=first, second=second, replay=value))

    def child(self, fault):
        r = self.make(("gguf", "gguf"))
        first_grant = self.body_grant(r)
        first = r.perform("body", "payload-0", first_grant)
        second_grant = self.body_grant(r, "payload-1")
        report = r.root / "output" / r.state["resources"]["payload-0"]["job"] / "result.json"
        pin = hashlib.sha256(report.read_bytes()).hexdigest()
        base = self.base / fault
        base.mkdir()
        cfg = dict(
            fault=fault,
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
            report=str(report),
            grant=second_grant,
            proof=str(base / "proof.json"),
        )
        config = base / "config.json"
        config.write_bytes(encoded(cfg))
        r.close()
        self.host.close()
        mode = "installed" if "site-packages" in str(__import__("splime_research06").__file__) else "source"
        proc = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                str(Path(__file__).with_name("repair37_child.py")),
                mode,
                str(config),
            ],
            pass_fds=(self.tls.sock.fileno(),),
            capture_output=True,
            timeout=30,
        )
        (base / "child.stdout").write_bytes(proc.stdout)
        (base / "child.stderr").write_bytes(proc.stderr)
        self.host = HostAuthority(self.base / "host", self.base / "home", sample=synthetic)
        self.assertEqual(proc.returncode, 73, proc.stderr.decode())
        proof = json.loads((base / "proof.json").read_bytes())
        self.assertTrue(proof["live_fds"])
        self.assertEqual(proof["after"]["physical"][-1]["state"], "physical-end-unknown")
        self.assertEqual(hashlib.sha256(report.read_bytes()).hexdigest(), pin)
        self.assertEqual(proof["after"]["results"]["payload-0"], first["results"]["payload-0"])
        newer = ResearchRunner(
            r.root, self.host, r.plan, reopen=True, connector=FixtureConnector(self.tls.origin)
        )
        self.runners.append(newer)
        value = newer.resume()
        self.assertTrue(all(x["state"] == "ended" for x in value["physical"]))
        self.assertEqual(value["combined_application_debit"], proof["after"]["combined_application_debit"])
        self.assertEqual(value["results"], proof["after"]["results"])
        if fault == "cancel-final":
            self.assertTrue(value["cancel_ack"])
            self.assertEqual(value["logical"], "cancelled")
        if value["accounting_failure"] is not None or value["cancel_ack"]:
            with self.assertRaises(Refusal):
                newer.perform("body", "payload-0", first_grant)
        else:
            requests = len(self.tls.requests)
            recovered = newer.perform("body", "payload-0", first_grant)
            self.assertEqual(recovered["results"]["payload-0"], first["results"]["payload-0"])
            self.assertEqual(recovered["combined_application_debit"], value["combined_application_debit"])
            self.assertEqual(len(self.tls.requests), requests)
            if fault == "final-close":
                value2 = newer.perform("body", "payload-1", second_grant)
                self.assertEqual(value2["results"]["payload-1"]["status"], "OBSERVED")
                self.assertEqual(value2["results"]["payload-0"], first["results"]["payload-0"])
                self.assertEqual(len(self.tls.requests), requests)
                self.assertEqual(value2["combined_application_debit"], value["combined_application_debit"])
                self.assertEqual(newer.state["resources"]["payload-1"]["parses"], 1)
        newer.close()
        self.rows.append(dict(fault=fault, child_exit=proc.returncode, proof=proof, recovered=value))
