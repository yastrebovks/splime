"""Document-derived state/kind/bounds cross checks, including all six Review21 negatives."""

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from splime_research06.core import Refusal, encoded, load_json
from splime_research06.inspect import run, validate_result
from splime_research06.workspace import Workspace
from fixtures import gguf, provenance, pack, tree


def accounting(d):
    if d["published_job"] is not None:
        for _ in range(8):
            n = len(encoded(d))
            if d["metrics"]["retained_manifest_bytes"] == n:
                break
            d["metrics"]["retained_manifest_bytes"] = n
    return d


class ResultContract(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.counter = 0

    def result(self, kind="gguf", **kw):
        self.counter += 1
        base = self.root / str(self.counter)
        base.mkdir()
        out = base / "out"
        out.mkdir()
        if kind == "gguf":
            data, full = gguf()
            identity = provenance(data, full, True)
        else:
            data = pack(tree())
            identity = provenance(data)
        p = base / "input"
        p.write_bytes(data)
        return run(kind, p, identity, out, **kw)

    def rejected(self, d):
        # Repair length after the mutation: reject the semantic contradiction,
        # not merely a stale fixed-point counter.
        accounting(d)
        with self.assertRaises(Refusal):
            validate_result(d)

    def test_original_six_semantic_contradictions(self):
        good = self.result()
        blocked = copy.deepcopy(good)
        blocked["observations"]["metadata"].pop("tokenizer.chat_template")
        # A real missing-metadata report is covered separately; this test changes
        # OBSERVED state with blockers independently of all other relationships.
        for name in ["no-observation", "blockers", "kind", "consumed", "bound", "range"]:
            with self.subTest(name=name):
                d = copy.deepcopy(good)
                if name == "no-observation":
                    d.update(observations={}, hash_scope={}, known=[], published_job=None)
                elif name == "blockers":
                    d["blockers"] = ["tokenizer.chat_template_NOT_OBSERVED"]
                elif name == "kind":
                    d["kind"] = "archive"
                elif name == "consumed":
                    d["metrics"]["input_consumed_bytes"] = 0
                elif name == "bound":
                    d["bounds"]["metadata"] = 1
                else:
                    d["hash_scope"]["scope"] = "bytes=10-20"
                self.rejected(d)

    def test_state_publication_metrics_scope_matrix(self):
        good = self.result()
        edits = [
            ("status", "FAILED"),
            ("published_job", None),
            ("failures", [{"code": "X", "detail": "", "blocked": False}]),
            ("hash_scope", {}),
            ("known", []),
            ("parser_version", "99"),
        ]
        for key, value in edits:
            with self.subTest(key=key):
                d = copy.deepcopy(good)
                d[key] = value
                self.rejected(d)
        for metric, value in [
            ("invented_bytes", 0),
            ("output_written_bytes", 1),
            ("retained_logical_bytes", 1),
            ("retained_allocated_bytes", 1),
            ("retained_manifest_bytes", 0),
            ("input_consumed_bytes", 2**63),
        ]:
            with self.subTest(metric=metric):
                d = copy.deepcopy(good)
                d["metrics"][metric] = value
                if metric == "retained_manifest_bytes":
                    with self.assertRaises(Refusal):
                        validate_result(d)
                else:
                    self.rejected(d)
        for field, value in [("scope", "bytes=1-2"), ("trusted_full_sha256", "b" * 64)]:
            d = copy.deepcopy(good)
            d["hash_scope"][field] = value
            self.rejected(d)
        for field, value in [("status", 200), ("content_range", "bytes 0-1/10"), ("requested_range", None)]:
            d = copy.deepcopy(good)
            d["input"]["response"][field] = value
            self.rejected(d)

    def test_gguf_nested_bounds_and_spans(self):
        good = self.result()
        edits = [("metadata", 1), ("tensors", 1), ("array", 1), ("key", 4), ("string", 4), ("prefix", 32)]
        for key, value in edits:
            with self.subTest(bound=key):
                d = copy.deepcopy(good)
                d["bounds"][key] = value
                if key == "tensors":
                    d["observations"]["tensor_descriptors"] *= 2
                self.rejected(d)
        for field, value in [
            ("header_metadata_bytes", 24),
            ("data_base", 1),
            ("prefix_bytes_at_or_after_data_base", 100),
            ("context_observed", 5),
            ("context_key", "llama.context_length"),
            ("alignment", 3),
        ]:
            d = copy.deepcopy(good)
            d["observations"][field] = value
            self.rejected(d)
        for field, value in [("offset", 1), ("bytes", 0), ("type", 9), ("array_count", 2)]:
            d = copy.deepcopy(good)
            d["observations"]["metadata"]["general.architecture"][field] = value
            self.rejected(d)
        for field, value in [("relative_offset", 1), ("bytes", 2**40), ("name", ""), ("bytes", 0)]:
            d = copy.deepcopy(good)
            d["observations"]["tensor_descriptors"][0][field] = value
            self.rejected(d)

    def test_archive_accounting_graph_and_narrowed_bounds(self):
        good = self.result("archive", entry="bin/llama-cli")
        for key, value in [
            ("members", 1),
            ("member_bytes", 1),
            ("expanded", 1),
            ("archive_bytes", 1),
            ("tar_overhead", 1),
            ("commands", 1),
        ]:
            d = copy.deepcopy(good)
            d["bounds"][key] = value
            self.rejected(d)
        for field, value in [
            ("expanded_bytes", 1),
            ("compressed_bytes", 1),
            ("tar_emitted_bytes", 512),
            ("tar_overhead_bytes", 0),
            ("archive_sha256", "a" * 64),
        ]:
            d = copy.deepcopy(good)
            d["observations"][field] = value
            self.rejected(d)
        for field, value in [
            ("object", "member-9999"),
            ("path", "../escape"),
            ("bytes", 0),
            ("permissions", "logical-only"),
        ]:
            d = copy.deepcopy(good)
            d["observations"]["members"][0][field] = value
            self.rejected(d)
        for field, value in [
            ("visited", []),
            ("edges", []),
            ("static_closure", "BLOCKED"),
            ("blockers", ["X"]),
        ]:
            d = copy.deepcopy(good)
            d["observations"]["dependency_closure"][field] = value
            self.rejected(d)
        d = copy.deepcopy(good)
        d["observations"]["dependency_closure"]["edges"] *= 4097
        self.rejected(d)

    def test_positive_negative_cleanup_unknown_and_prior_v1(self):
        for kind in ["archive", "gguf"]:
            good = self.result(kind, **({"entry": "bin/llama-cli"} if kind == "archive" else {}))
            validate_result(good)
            old = copy.deepcopy(good)
            old["parser_version"] = "0.1.0"
            accounting(old)
            validate_result(old)
            cancelled = self.result(kind, cancel=lambda: True)
            validate_result(cancelled)
            self.assertEqual(cancelled["status"], "FAILED")
            self.assertIsNone(cancelled["published_job"])
        blocked = self.result("archive")
        self.assertEqual(blocked["status"], "BLOCKED")
        validate_result(blocked)
        with patch.object(Workspace, "cleanup", side_effect=Refusal("OWNERSHIP_UNKNOWN")):
            failed = self.result(cancel=lambda: True)
        validate_result(failed)
        self.assertTrue(failed["blockers"])
        d = copy.deepcopy(failed)
        d["blockers"] = []
        # Measured zero but cleanup ownership unresolved still has failure facts;
        # only a positive zero cleanup shape may omit the blocker.
        d["metrics"]["retained_logical_bytes"] = 1
        self.rejected(d)

    def test_hostile_json_encoding_no_external_reads(self):
        for d in [{"x": float("nan")}, {"x": set()}]:
            with self.assertRaisesRegex(Refusal, "RESULT_ENCODING"):
                validate_result(d)
        x = {}
        x["x"] = x
        with self.assertRaisesRegex(Refusal, "RESULT_ENCODING"):
            validate_result(x)
        p = self.root / "huge"
        p.write_bytes(b"x" * 1048577)
        with self.assertRaisesRegex(Refusal, "INPUT_LIMIT"):
            load_json(p)
        good = self.result()
        with (
            patch("socket.socket", side_effect=AssertionError("egress")),
            patch("builtins.open", side_effect=AssertionError("payload read")),
        ):
            # importlib.resources uses io.open for the packaged schema only.
            validate_result(json.loads(encoded(good)))

    def test_archive_bad_response_identity_returns_valid_negative_without_reads(self):
        data = pack(tree())
        p = self.root / "archive"
        p.write_bytes(data)
        out = self.root / "out"
        out.mkdir()
        identity = provenance(data)
        identity["response"]["content_range"] = "bytes 0-1/2"
        d = run("archive", p, identity, out, entry="bin/llama-cli")
        validate_result(d)
        self.assertEqual(d["status"], "FAILED")
        self.assertEqual(d["metrics"]["input_consumed_bytes"], 0)
        self.assertEqual(d["hash_scope"], {})
        self.assertIsNone(d["published_job"])
