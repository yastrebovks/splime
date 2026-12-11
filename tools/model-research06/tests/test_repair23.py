"""Historical negative accounting equality, modern caps, document-only validation."""

import copy
import fcntl
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from splime_research06.core import Limits, Refusal, load_json
from splime_research06.inspect import run, validate_result
from fixtures import pack, provenance, tree
from test_repair22 import empty_archive
from test_repair21_contract import accounting

LEGACY = Path(__file__).parent / "fixtures/legacy-r23-equal-010.json"
LEGACY_SHA = "3a3046dd3a6862aafbfe3e8071cfd744042253f94b7dace773b1ab89c76c7dba"


def equality_archive():
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        info = tarfile.TarInfo("x")
        info.size = 1
        tar.addfile(info, io.BytesIO(b"x"))
    return gzip.compress(buffer.getvalue()[:2048], mtime=0)


class Repair23(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def legacy(self):
        return json.loads(LEGACY.read_bytes())

    def test_actual_old_report_byte_identical_public_and_file_API(self):
        original = LEGACY.read_bytes()
        self.assertEqual(hashlib.sha256(original).hexdigest(), LEGACY_SHA)
        d = self.legacy()
        self.assertEqual(d["parser_version"], "0.1.0")
        self.assertEqual(d["status"], "FAILED")
        self.assertEqual(d["failures"][0]["code"], "EMITTED_LIMIT")
        self.assertEqual(
            d["metrics"]["decompressed_emitted_bytes"],
            d["bounds"]["expanded"] + d["bounds"]["tar_overhead"] + d["bounds"]["chunk"],
        )
        before = copy.deepcopy(d)
        validate_result(d)
        p = self.root / "unchanged-old.json"
        p.write_bytes(original)
        validate_result(load_json(p))
        self.assertEqual(d, before)
        self.assertEqual(p.read_bytes(), original)
        self.assertEqual(LEGACY.read_bytes(), original)

    def test_historical_boundary_mutations_both_version_policies(self):
        # Except the untouched 0.1.0 fixture above, these are explicitly
        # document mutations/version-shaped controls, not old parser executions.
        for version in ("0.1.0", "0.1.1"):
            for delta, accepted in ((511, True), (512, True), (513, False), (2**40, False)):
                with self.subTest(version=version, overshoot=delta):
                    d = self.legacy()
                    d["parser_version"] = version
                    d["metrics"]["decompressed_emitted_bytes"] = 1024 + delta
                    if accepted:
                        validate_result(d)
                    else:
                        with self.assertRaisesRegex(Refusal, "RESULT_EMITTED_BOUND"):
                            validate_result(d)

    def test_invalid_negative_forms_do_not_gain_exception(self):
        mutations = [
            ("cause", lambda d: d["failures"][0].update(code="CANCELLED")),
            ("detail", lambda d: d["failures"][0].update(detail="other")),
            ("blocked-cause", lambda d: d["failures"][0].update(blocked=True)),
            ("no-failure", lambda d: d.update(failures=[])),
            ("observed", lambda d: d.update(status="OBSERVED")),
            ("blocked", lambda d: d.update(status="BLOCKED")),
            ("kind", lambda d: d.update(kind="gguf")),
            ("publication", lambda d: d.update(published_job="job-" + "a" * 32)),
            ("observations", lambda d: d.update(observations={"not-a-result": 1})),
            ("known", lambda d: d.update(known=["unexpected"])),
            (
                "hash",
                lambda d: d.update(
                    hash_scope={
                        "observed_sha256": d["input"]["full_sha256"],
                        "scope": "full-distribution",
                        "full_file_integrity": "MATCHED_CALLER_PIN_NOT_PUBLISHER_TRUST",
                    }
                ),
            ),
            ("zero-consumed", lambda d: d["metrics"].update(input_consumed_bytes=0)),
            ("too-much-consumed", lambda d: d["metrics"].update(input_consumed_bytes=75)),
            ("no-work", lambda d: d["metrics"].update(parser_steps=0)),
            ("written", lambda d: d["metrics"].update(output_written_bytes=2)),
            ("partial", lambda d: d["metrics"].update(partial_logical_bytes_before_cleanup=2)),
            ("missing-partial-pair", lambda d: d["metrics"].pop("partial_allocated_bytes_before_cleanup")),
            ("retained-logical", lambda d: d["metrics"].update(retained_logical_bytes=1)),
            ("retained-allocation", lambda d: d["metrics"].update(retained_allocated_bytes=4096)),
            ("missing-retained-pair", lambda d: d["metrics"].pop("retained_logical_bytes")),
            ("manifest", lambda d: d["metrics"].update(retained_manifest_bytes=1)),
        ]
        for version in ("0.1.0", "0.1.1"):
            for name, change in mutations:
                with self.subTest(version=version, mutation=name):
                    d = self.legacy()
                    d["parser_version"] = version
                    change(d)
                    with self.assertRaises(Refusal):
                        validate_result(d)
            # Explicit unknown-cleanup document control preserves bounded measured
            # retention. It does not claim this actual old fixture failed cleanup.
            d = self.legacy()
            d["parser_version"] = version
            d["blockers"] = ["OWNED_CLEANUP_REQUIRES_REVIEW:job-" + "a" * 32]
            d["failures"].append({"code": "OWNERSHIP_UNKNOWN", "detail": "", "blocked": True})
            d["metrics"].update(retained_logical_bytes=1, retained_allocated_bytes=4096)
            validate_result(d)

    def test_modern_actual_parser_strict_caps_truthful_cleanup_and_next_run(self):
        for name, data, limits, emitted, consumed, written in [
            ("minimal", empty_archive(), Limits(expanded=1, tar_overhead=1), 0, 0, 0),
            ("equality", equality_archive(), Limits(chunk=512, expanded=1, tar_overhead=1023), 1024, 74, 1),
        ]:
            with self.subTest(case=name):
                base = self.root / name
                base.mkdir()
                p = base / "input"
                p.write_bytes(data)
                out = base / "jobs"
                out.mkdir()
                result = run("archive", p, provenance(data), out, limits=limits)
                validate_result(result)
                self.assertEqual(result["parser_version"], "0.1.3")
                self.assertEqual(result["status"], "FAILED")
                self.assertEqual(result["failures"][0]["code"], "EMITTED_LIMIT")
                self.assertIsNone(result["published_job"])
                m = result["metrics"]
                self.assertEqual(
                    (m["decompressed_emitted_bytes"], m["input_consumed_bytes"], m["output_written_bytes"]),
                    (emitted, consumed, written),
                )
                self.assertLessEqual(emitted, limits.expanded + limits.tar_overhead)
                self.assertEqual(m["partial_logical_bytes_before_cleanup"], written)
                self.assertEqual(m["retained_logical_bytes"], 0)
                self.assertEqual(m["retained_allocated_bytes"], 0)
                self.assertEqual([p.name for p in out.iterdir()], [".research06.lock"])
                fd = os.open(out / ".research06.lock", os.O_RDWR)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                finally:
                    os.close(fd)
                next_result = run("archive", p, provenance(data), out)
                self.assertEqual(next_result["status"], "BLOCKED")
                validate_result(next_result)
                for version in ("0.1.2", "0.1.3"):
                    bounded = copy.deepcopy(result)
                    bounded["parser_version"] = version
                    validate_result(bounded)

    def test_modern_versions_and_all_observations_remain_strict(self):
        for version in ("0.1.2", "0.1.3"):
            for emitted in (1025, 1535, 1536, 1537):
                with self.subTest(version=version, emitted=emitted):
                    d = self.legacy()
                    d["parser_version"] = version
                    d["metrics"]["decompressed_emitted_bytes"] = emitted
                    with self.assertRaisesRegex(Refusal, "RESULT_EMITTED_BOUND"):
                        validate_result(d)
        p = self.root / "input"
        data = pack(tree())
        p.write_bytes(data)
        out = self.root / "jobs"
        out.mkdir()
        good = run("archive", p, provenance(data), out, entry="bin/llama-cli")
        self.assertEqual(good["status"], "OBSERVED")
        for version in ("0.1.0", "0.1.1", "0.1.2", "0.1.3"):
            for status in ("OBSERVED", "BLOCKED"):
                with self.subTest(version=version, status=status):
                    d = copy.deepcopy(good)
                    d["parser_version"] = version
                    accounting(d)
                    validate_result(d)
                    d["status"] = status
                    if status == "BLOCKED":
                        d["blockers"] = ["a-diagnostic-is-not-an-observation"]
                    d["metrics"]["decompressed_emitted_bytes"] = (
                        d["bounds"]["expanded"] + d["bounds"]["tar_overhead"] + 1
                    )
                    accounting(d)
                    with self.assertRaisesRegex(Refusal, "RESULT_EMITTED_BOUND"):
                        validate_result(d)

    def test_validation_document_only_and_does_not_authenticate_version(self):
        d = self.legacy()
        before = copy.deepcopy(d)
        with (
            patch("socket.socket", side_effect=AssertionError("network")),
            patch("socket.getaddrinfo", side_effect=AssertionError("DNS")),
            patch("subprocess.Popen", side_effect=AssertionError("execution")),
            patch("builtins.open", side_effect=AssertionError("payload/host read")),
        ):
            validate_result(d)  # packaged schema uses importlib.resources/io.open
            changed_version = copy.deepcopy(d)
            changed_version["parser_version"] = "0.1.1"
            validate_result(changed_version)  # version policy, not authenticity
        self.assertEqual(d, before)
