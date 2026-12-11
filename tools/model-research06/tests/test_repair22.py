"""Review22 public-boundary regressions. Own synthetic inputs; no telemetry substitution."""

import copy
import fcntl
import gzip
import io
import json
import os
from pathlib import Path
import struct
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from splime_research06.archive import GzipStream
from splime_research06.core import Clock, Limits, Refusal, encoded, load_json
from splime_research06.inspect import run, validate_result
from fixtures import provenance, string, kv, tar_bytes
from test_repair21_contract import accounting


def empty_archive():
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.USTAR_FORMAT) as t:
        info = tarfile.TarInfo("empty")
        t.addfile(info, io.BytesIO(b""))
    return gzip.compress(buffer.getvalue(), mtime=0)


def unicode_gguf(text="{{ messages }}", name="weight"):
    entries = [
        kv("general.architecture", 8, "qwen2"),
        kv("qwen2.context_length", 4, 8192),
        kv("tokenizer.chat_template", 8, text),
        string("tokenizer.ggml.tokens") + struct.pack("<IIQ", 9, 8, 2) + string("а") + string("🙂"),
    ]
    b = b"GGUF" + struct.pack("<IQQ", 3, 1, len(entries)) + b"".join(entries)
    b += string(name) + struct.pack("<IQIQ", 1, 1, 0, 0)
    b += bytes((-len(b)) % 32)
    return b, len(b) + 4


class Repair22(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.index = 0

    def archive(self, data, **kw):
        self.index += 1
        base = self.root / str(self.index)
        base.mkdir()
        p = base / "input"
        p.write_bytes(data)
        out = base / "output"
        out.mkdir()
        d = run("archive", p, provenance(data), out, **kw)
        validate_result(d)
        return d, out

    def model(self, text="{{ messages }}", name="weight", **kw):
        self.index += 1
        base = self.root / str(self.index)
        base.mkdir()
        b, full = unicode_gguf(text, name)
        p = base / "input"
        p.write_bytes(b)
        out = base / "output"
        out.mkdir()
        d = run("gguf", p, provenance(b, full, True), out, **kw)
        validate_result(d)
        return d

    def failure(self, d, out, emitted, written):
        self.assertEqual(d["status"], "FAILED")
        self.assertEqual(d["failures"][0]["code"], "EMITTED_LIMIT")
        self.assertIsNone(d["published_job"])
        self.assertEqual(d["observations"], {})
        self.assertEqual(d["hash_scope"], {})
        self.assertEqual(d["metrics"]["decompressed_emitted_bytes"], emitted)
        self.assertEqual(d["metrics"]["output_written_bytes"], written)
        self.assertEqual(d["metrics"]["partial_logical_bytes_before_cleanup"], written)
        self.assertEqual(d["metrics"]["retained_logical_bytes"], 0)
        self.assertEqual(d["metrics"]["retained_allocated_bytes"], 0)
        self.assertEqual([p.name for p in out.iterdir()], [".research06.lock"])
        fd = os.open(out / ".research06.lock", os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)

    def test_original_minimal_direct_public_api_and_next_explicit_run(self):
        data = empty_archive()
        self.assertEqual(len(data), 88)
        d, out = self.archive(data, limits=Limits(expanded=1, tar_overhead=1))
        self.failure(d, out, 0, 0)
        self.assertEqual(d["metrics"]["input_consumed_bytes"], 0)
        p = out.parent / "input"
        next_result = run("archive", p, provenance(data), out)
        self.assertEqual(next_result["status"], "BLOCKED")
        validate_result(next_result)

    def test_block_and_chunk_budget_below_exact_above(self):
        for chunk in (1, 7, 511, 512, 513, 65536):
            request = max(512, chunk)
            for delta in (-1, 0, 1):
                with self.subTest(chunk=chunk, request=request, budget_delta=delta):
                    cap = request + delta
                    source = io.BytesIO(gzip.compress(b"x" * request, mtime=0))
                    metrics = {"input_consumed_bytes": 0}
                    reader = GzipStream(
                        source, Limits(chunk=chunk, expanded=1, tar_overhead=cap - 1), Clock(30), metrics
                    )
                    if delta < 0:
                        with self.assertRaisesRegex(Refusal, "EMITTED_LIMIT"):
                            reader.read(request)
                        self.assertEqual(source.tell(), 0)
                        self.assertEqual(metrics["decompressed_emitted_bytes"], 0)
                    else:
                        self.assertEqual(reader.read(request), b"x" * request)
                        self.assertEqual(metrics["decompressed_emitted_bytes"], request)
                        self.assertLessEqual(reader.emitted, cap)

    def test_partial_member_accounting_cleanup_and_lock(self):
        for size, cap, emitted, written in [
            (1, 1023, 513, 1),
            (1, 1024, 1024, 1),
            (65537, 66048, 66048, 65536),
            (65537, 66049, 66049, 65537),
        ]:
            with self.subTest(size=size, cap=cap):
                data = gzip.compress(tar_bytes([("x", b"x" * size, tarfile.REGTYPE)]), mtime=0)
                d, out = self.archive(data, limits=Limits(expanded=size, tar_overhead=cap - size))
                self.failure(d, out, emitted, written)
                self.assertGreater(d["metrics"]["input_consumed_bytes"], 0)
                self.assertGreater(d["metrics"]["partial_allocated_bytes_before_cleanup"], 0)

    def test_public_small_chunk_with_trailer_headroom(self):
        raw = tar_bytes([("x", b"x", tarfile.REGTYPE)])[:2048]
        data = gzip.compress(raw, mtime=0)
        for chunk in (1, 7, 511, 512, 513, 65536):
            with self.subTest(chunk=chunk):
                d, _ = self.archive(data, limits=Limits(chunk=chunk, expanded=1, tar_overhead=4096))
                self.assertEqual(d["status"], "BLOCKED")
                self.assertEqual(d["metrics"]["decompressed_emitted_bytes"], 2048)
                self.assertEqual(d["metrics"]["output_written_bytes"], 1)

    def test_exact_total_budget_with_unknown_trailer_fails_closed(self):
        raw = tar_bytes([("x", b"x", tarfile.REGTYPE)])[:2048]
        data = gzip.compress(raw, mtime=0)
        for chunk in (1, 7, 511, 512, 513, 65536):
            with self.subTest(chunk=chunk):
                d, out = self.archive(data, limits=Limits(chunk=chunk, expanded=1, tar_overhead=2047))
                self.assertEqual(d["metrics"]["decompressed_emitted_bytes"], 2048)
                if chunk in (1, 7):
                    # Compressed trailer has not reached zlib yet. The existing
                    # conservative tail policy cannot assume a zero-output read.
                    self.assertEqual(d["status"], "FAILED")
                    self.assertEqual(d["failures"][0]["code"], "TAR_OVERHEAD_LIMIT")
                    self.assertIsNone(d["published_job"])
                    self.assertEqual([p.name for p in out.iterdir()], [".research06.lock"])
                    self.assertEqual(d["metrics"]["retained_logical_bytes"], 0)
                else:
                    self.assertEqual(d["status"], "BLOCKED")

    def test_historical_truthful_overshoot_only_strict_negative_form(self):
        d, _ = self.archive(empty_archive(), limits=Limits(expanded=1, tar_overhead=1))
        d["parser_version"] = "0.1.0"
        d["metrics"].update(input_consumed_bytes=88, decompressed_emitted_bytes=512)
        for version in ("0.1.0", "0.1.1"):
            good = copy.deepcopy(d)
            good["parser_version"] = version
            validate_result(good)
        changes = [
            ("parser_version", "0.1.2"),
            ("status", "OBSERVED"),
            ("kind", "gguf"),
            ("failures", [{"code": "CANCELLED", "detail": "", "blocked": False}]),
            ("failures", [{"code": "EMITTED_LIMIT", "detail": "", "blocked": True}]),
        ]
        for k, v in changes:
            with self.subTest(field=k, value=v):
                bad = copy.deepcopy(d)
                bad[k] = v
                with self.assertRaises(Refusal):
                    validate_result(bad)
        # R23 corrects the inclusive upper edge; this mutation exceeds it.
        for key, value in [
            ("decompressed_emitted_bytes", 65539),
            ("decompressed_emitted_bytes", 2**62),
            ("input_consumed_bytes", 0),
            ("input_consumed_bytes", 89),
            ("parser_steps", 0),
            ("partial_logical_bytes_before_cleanup", 1),
        ]:
            with self.subTest(metric=key, value=value):
                bad = copy.deepcopy(d)
                bad["metrics"][key] = value
                with self.assertRaisesRegex(Refusal, "RESULT_EMITTED_BOUND"):
                    validate_result(bad)
        # Ordinary failures and successes cannot use the historical exception.
        positive, _ = self.archive(empty_archive())
        positive["parser_version"] = "0.1.0"
        positive["bounds"].update(expanded=1, tar_overhead=1)
        accounting(positive)
        with self.assertRaisesRegex(Refusal, "RESULT_EMITTED_BOUND"):
            validate_result(positive)

    def test_parser_negative_controls(self):
        for name, data, kw, code in [
            ("manifest", empty_archive(), {"limits": Limits(manifest=1)}, "RESULT_SIZE_LIMIT"),
            ("cancel", empty_archive(), {"cancel": lambda: True}, "CANCELLED"),
            ("gzip", b"not-gzip", {}, "INVALID_GZIP"),
        ]:
            with self.subTest(name=name):
                d, out = self.archive(data, **kw)
                self.assertEqual(d["failures"][0]["code"], code)
                self.assertEqual(d["status"], "FAILED")
                self.assertEqual([p.name for p in out.iterdir()], [".research06.lock"])

    def test_unicode_original_sites_and_nested_keys_values_direct_and_loaded(self):
        good = self.model()
        for text in ("\ud800", "\udfff", "\ud800\ud800", "\udfff\ud800"):
            for site in (
                "metadata-key",
                "metadata-value",
                "tensor-name",
                "revision",
                "extra-key",
                "extra-value",
            ):
                with self.subTest(text=repr(text), site=site):
                    d = copy.deepcopy(good)
                    if site == "metadata-key":
                        rows = d["observations"]["metadata"]
                        rows[text] = rows.pop("tokenizer.chat_template")
                    elif site == "metadata-value":
                        d["observations"]["metadata"]["tokenizer.chat_template"]["value"] = text
                    elif site == "tensor-name":
                        d["observations"]["tensor_descriptors"][0]["name"] = text
                    elif site == "revision":
                        d["input"]["revision"] = text
                    else:
                        d["extra"] = [{text: "value"}] if site == "extra-key" else [{"key": [text]}]
                    accounting(d)
                    with self.assertRaisesRegex(Refusal, "RESULT_UNICODE"):
                        validate_result(d)
                    p = self.root / "malformed.json"
                    p.write_bytes(encoded(d))
                    with self.assertRaisesRegex(Refusal, "RESULT_UNICODE"):
                        validate_result(load_json(p))
        failed, _ = self.archive(b"not-gzip")
        failed["failures"][0]["detail"] = "\ud800"
        with self.assertRaisesRegex(Refusal, "RESULT_UNICODE"):
            validate_result(failed)

    def test_unicode_scalar_pairs_display_characters_and_utf8_bytes(self):
        for text in ("x" * 1024, "x" * 1025, "é" * 1024, "🙂" * 256, "🙂" * 1024, "🙂" * 1025):
            with self.subTest(characters=len(text), bytes=len(text.encode())):
                d = self.model(text, "вес🙂")
                self.assertEqual(d["status"], "OBSERVED")
                row = d["observations"]["metadata"]["tokenizer.chat_template"]
                self.assertEqual(row["bytes"], 8 + len(text.encode()))
                self.assertEqual(row["value"], text if len(text) <= 1024 else None)
                # ensure_ascii emits escaped pairs, load_json decodes to scalars.
                p = self.root / "unicode.json"
                p.write_bytes(encoded(d))
                self.assertIn(b"\\ud83d\\ude42", p.read_bytes())
                validate_result(load_json(p))
        d = self.model("🙂" * 256, limits=Limits(string=1023))
        self.assertEqual(d["failures"][0]["code"], "STRING_LIMIT")
        good = self.model()
        rows = good["observations"]["metadata"]
        rows["ключ"] = rows.pop("tokenizer.chat_template")
        accounting(good)
        with self.assertRaisesRegex(Refusal, "RESULT_KEY_BOUND"):
            validate_result(good)

    def test_complexity_duplicate_size_and_unrelated_programming_errors(self):
        d = self.model()
        for depth in (33, 100):
            v = 0
            for _ in range(depth):
                v = [v]
            with self.assertRaisesRegex(Refusal, "RESULT_COMPLEXITY"):
                validate_result({"x": v})
        with self.assertRaisesRegex(Refusal, "RESULT_COMPLEXITY"):
            validate_result({"x": [0] * 262144})
        with self.assertRaisesRegex(Refusal, "RESULT_SIZE_LIMIT"):
            validate_result({"x": "x" * 1048576})
        p = self.root / "duplicate"
        p.write_text('{"x":1,"x":2}')
        with self.assertRaisesRegex(Refusal, "DUPLICATE_JSON_KEY"):
            load_json(p)
        with patch("splime_research06.inspect.semantics", side_effect=RuntimeError("programming error")):
            with self.assertRaisesRegex(RuntimeError, "programming error"):
                validate_result(d)
        with (
            patch("socket.socket", side_effect=AssertionError("network")),
            patch("socket.getaddrinfo", side_effect=AssertionError("DNS")),
            patch("subprocess.Popen", side_effect=AssertionError("execution")),
            patch("builtins.open", side_effect=AssertionError("host read")),
        ):
            validate_result(json.loads(encoded(d)))
