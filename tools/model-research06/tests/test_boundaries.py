"""Additional filesystem/publication/count oracles, not runtime qualification."""

import gzip
import json
import os
from pathlib import Path
import struct
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from splime_research06.core import Clock, Limits, Refusal
from splime_research06 import gguf, macho
from splime_research06.inspect import run, validate_result
from splime_research06.preflight import inspect as preflight
from splime_research06.workspace import Workspace
from fixtures import command, gguf as model, kv, pack, provenance, string, tar_bytes, tree


class Boundaries(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.jobs = self.root / "jobs"
        self.jobs.mkdir()

    def archive(self, data):
        source = self.root / "archive"
        source.write_bytes(data)
        return run("archive", source, provenance(data), self.jobs, entry="bin/llama-cli")

    def test_no_second_expanded_tree_and_owner_lock(self):
        r = self.archive(pack(tree()))
        self.assertEqual(r["status"], "OBSERVED")
        before = list(self.jobs.glob("job-*"))
        with self.assertRaisesRegex(Refusal, "RETAINED_TREE_REQUIRES_EXPLICIT_CLEANUP"):
            self.archive(pack(tree()))
        self.assertEqual(list(self.jobs.glob("job-*")), before)
        other = self.root / "other"
        other.mkdir()
        w = Workspace(other)
        try:
            with self.assertRaises(BlockingIOError):
                Workspace(other)
        finally:
            w.cleanup()
            w.close()

    def test_parent_race_during_actual_extraction(self):
        foreign = self.root / "foreign"
        foreign.mkdir()
        saved = []
        original = os.write

        def substitute(fd, b):
            # The first bounded data write moves/replaces the actual owned job parent.
            if not saved:
                folder = next(self.jobs.glob("job-*"))
                moved = self.root / "moved"
                folder.rename(moved)
                folder.symlink_to(foreign, target_is_directory=True)
                saved.append(moved)
            return original(fd, b)

        with patch("os.write", side_effect=substitute):
            r = self.archive(pack(tree()))
        self.assertEqual(r["status"], "FAILED")
        self.assertIsNone(r["published_job"])
        self.assertEqual(list(foreign.iterdir()), [])
        self.assertFalse((saved[0] / "result.json").exists())
        self.assertTrue(any(f["code"] == "OWNED_ROOT_CHANGED" for f in r["failures"]))

    def test_member_symlink_injection_never_follows(self):
        target = self.root / "foreign"
        target.write_bytes(b"unchanged")
        actual = os.open
        made = []

        def opening(path, flags, *a, **kw):
            if path == "member-0000" and not made:
                os.symlink(target, path, dir_fd=kw["dir_fd"])
                made.append(path)
            return actual(path, flags, *a, **kw)

        with patch("os.open", side_effect=opening):
            r = self.archive(pack(tree()))
        self.assertEqual(r["status"], "FAILED")
        self.assertIsNone(r["published_job"])
        self.assertEqual(target.read_bytes(), b"unchanged")

    def test_manifest_partial_not_published_and_actual_size(self):
        actual = Workspace.write

        def fail(self, name, data):
            if name == "manifest.tmp":
                actual(self, name, data[:5])
                raise OSError(28, "synthetic manifest disk full")
            return actual(self, name, data)

        with patch.object(Workspace, "write", fail):
            r = self.archive(pack(tree()))
        self.assertEqual(r["status"], "FAILED")
        self.assertEqual(list(self.jobs.glob("job-*")), [])
        r = self.archive(pack(tree()))
        p = self.jobs / r["published_job"] / "result.json"
        self.assertEqual(r["metrics"]["retained_manifest_bytes"], p.stat().st_size)
        self.assertEqual(json.loads(p.read_text()), r)

    def test_actual_emitted_tar_overhead_is_bounded_early(self):
        raw = tar_bytes([("x", b"", tarfile.REGTYPE)]) + bytes(200000)
        source = self.root / "bomb"
        data = gzip.compress(raw, mtime=0)
        source.write_bytes(data)
        r = run(
            "archive", source, provenance(data), self.jobs, limits=Limits(expanded=512, tar_overhead=2048)
        )
        self.assertEqual(r["status"], "FAILED")
        self.assertLessEqual(r["metrics"]["decompressed_emitted_bytes"], 2560)
        self.assertEqual(list(self.jobs.glob("job-*")), [])

    def test_every_metadata_tensor_header_truncation(self):
        b, n = model()
        d = gguf.parse(b, n, Limits(), Clock(5))
        end = d["header_metadata_bytes"]
        for cut in range(end):
            with self.subTest(cut=cut):
                with self.assertRaises(Refusal):
                    gguf.parse(b[:cut], n, Limits(), Clock(5))

    def test_quantized_spans_are_layout_not_tensor_verification(self):
        for typ, block, width in [
            (0, 1, 4),
            (1, 1, 2),
            (8, 32, 34),
            (12, 256, 144),
            (13, 256, 176),
            (14, 256, 210),
        ]:
            b, n = model(tensor=False)
            # Assemble independent GGUF header + one tensor descriptor. No tensor data follows.
            b = b[:16] + struct.pack("<Q", 5) + b[24:]
            b = bytearray(b)
            struct.pack_into("<Q", b, 8, 1)
            # Strip the metadata-only alignment pad at the known metadata endpoint.
            metadata_end = gguf.parse(model(tensor=False)[0], n, Limits(), Clock(5))["header_metadata_bytes"]
            b = bytes(b[:metadata_end]) + string("quant") + struct.pack("<IQIQ", 1, block, typ, 0)
            full = ((len(b) + 31) // 32) * 32 + width
            d = gguf.parse(b, full, Limits(), Clock(5))
            self.assertEqual(d["tensor_descriptors"][0]["bytes"], width)
            self.assertEqual(d["additional_tensor_read_bytes"], 0)
            with self.assertRaises(Refusal):
                gguf.parse(b, full - 1, Limits(), Clock(5))
        b, n = model(ttype=12)
        with self.assertRaisesRegex(Refusal, "TENSOR_BLOCK_ALIGNMENT"):
            gguf.parse(b, n, Limits(), Clock(5))

    def test_tensor_dimensions_nonfinite_bool_encoding(self):
        b, n = model()
        header_end = gguf.parse(b, n, Limits(), Clock(5))["header_metadata_bytes"]
        # Last 24 bytes are ndim, dim, type, offset.
        for off, value in [
            (header_end - 24, struct.pack("<I", 5)),
            (header_end - 20, struct.pack("<Q", 2**63)),
        ]:
            t = bytearray(b)
            t[off : off + len(value)] = value
            with self.assertRaises(Refusal):
                gguf.parse(bytes(t), n, Limits(), Clock(5))
        for extra in [
            kv("nan", 6, float("nan")),
            kv("inf", 12, float("inf")),
            kv("badtext", 8, b"\xff"),
            kv("null", 8, b"a\0b"),
        ]:
            data, size = model([extra])
            with self.assertRaises(Refusal):
                gguf.parse(data, size, Limits(), Clock(5))

    def test_unsupported_macho_segment_and_file_spans(self):
        header = struct.pack("<8I", 0xFEEDFACF, 0x100000C, 0, 2, 1, 16, 0, 0)
        for off, size in [(100, 1), (0, 2**32 - 1)]:
            body = command(0x1D, payload=struct.pack("<II", off, size))
            with self.assertRaisesRegex(Refusal, "MACHO_FILE_BOUNDS"):
                macho.parse(header + body, 48, Limits(), Clock(5))
        commands = struct.pack("<8I", 0xFEEDFACF, 0x100000C, 0, 2, 512, 4096, 0, 0) + bytes(4096)
        with self.assertRaises(Refusal):
            macho.parse(commands, len(commands), Limits(), Clock(5))

    def test_output_nested_contract_rejects_mutated_member(self):
        r = self.archive(pack(tree()))
        r["observations"]["members"][0]["executable_ready"] = True
        with self.assertRaisesRegex(Refusal, "RESULT_SCHEMA"):
            validate_result(r)
        r["observations"]["members"][0].pop("executable_ready")
        r["recipe_version"] = True
        with self.assertRaises(Refusal):
            validate_result(r)

    def test_native_preflight_scope_and_no_reservation(self):
        r = preflight(self.jobs, 1048576)
        self.assertEqual(r["production_payload_budget"], 0)
        self.assertEqual(r["os_reserve_bytes"], 4294967296)
        self.assertEqual(r["host_admission"], "NOT_GRANTED_READ_ONLY_OBSERVATION")
        self.assertGreater(r["disk_available_bytes"], 0)
        self.assertGreater(r["controller_peak_rss_bytes"], 0)
        self.assertEqual(list(self.jobs.iterdir()), [])


if __name__ == "__main__":
    unittest.main()


class ControlledConnector(unittest.TestCase):
    def test_dns_peer_tls_pipeline_is_controlled_only(self):
        import ssl
        from splime_research06.transport import controlled_https_connect

        calls = []

        class Handle:
            def __init__(self, ip="8.8.8.8", version="TLSv1.3"):
                self.ip = ip
                self.tls = version
                self.closed = False

            def getpeername(self):
                return self.ip, 443

            def close(self):
                self.closed = True

            def version(self):
                return self.tls

        def resolve(host, port, timeout):
            calls.append(("resolve", host, port, timeout))
            return ["8.8.8.8"]

        def connect(ip, port, timeout):
            calls.append(("connect", ip, port, timeout))
            return Handle()

        def wrap(raw, ctx, host):
            calls.append(("tls", host, ctx.check_hostname))
            return raw

        ctx = ssl.create_default_context()
        url = "https://example.org/pin"
        with (
            patch("socket.getaddrinfo", side_effect=AssertionError("uncontrolled resolver")),
            patch("socket.socket", side_effect=AssertionError("real socket")),
        ):
            h = controlled_https_connect(url, {url}, ctx, resolve, connect, wrap)
            h.close()
            self.assertEqual(
                calls,
                [
                    ("resolve", "example.org", 443, 2.0),
                    ("connect", "8.8.8.8", 443, 2.0),
                    ("tls", "example.org", True),
                ],
            )
            calls.clear()
            with self.assertRaisesRegex(Refusal, "DNS_NOT_PUBLIC"):
                controlled_https_connect(url, {url}, ctx, lambda *a: ["8.8.8.8", "127.0.0.1"], connect, wrap)
            self.assertEqual(calls, [])
            raw = Handle("127.0.0.1")
            with self.assertRaisesRegex(Refusal, "PEER_NOT_PINNED"):
                controlled_https_connect(url, {url}, ctx, resolve, lambda *a: raw, wrap)
            self.assertTrue(raw.closed)
            raw = Handle()

            def rebind(raw, ctx, host):
                raw.ip = "1.1.1.1"
                return raw

            with self.assertRaisesRegex(Refusal, "PEER_NOT_PINNED"):
                controlled_https_connect(url, {url}, ctx, resolve, lambda *a: raw, rebind)
            self.assertTrue(raw.closed)
            raw = Handle(version="TLSv1.1")
            with self.assertRaisesRegex(Refusal, "TLS_POLICY"):
                controlled_https_connect(url, {url}, ctx, resolve, lambda *a: raw, wrap)
            self.assertTrue(raw.closed)


class PriorOutputBudget(unittest.TestCase):
    def test_prior_unpublished_large_and_entry_bomb_refuse(self):
        from splime_research06.workspace import bounded_names

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prior = root / ("job-" + "a" * 32)
            prior.mkdir()
            with self.assertRaisesRegex(Refusal, "STALE_UNPUBLISHED_JOB"):
                Workspace(root, allow_existing=True)
            report = prior / "result.json"
            with report.open("wb") as stream:
                stream.truncate(1048577)
            with self.assertRaisesRegex(Refusal, "PRIOR_MANIFEST_LIMIT"):
                Workspace(root, allow_existing=True)
            self.assertEqual(report.stat().st_size, 1048577)
            crowd = root / "crowd"
            crowd.mkdir()
            for i in range(20):
                (crowd / str(i)).write_bytes(b"")
            fd = os.open(crowd, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with self.assertRaisesRegex(Refusal, "DIRECTORY_ENTRY_LIMIT"):
                    bounded_names(fd, 9)
            finally:
                os.close(fd)
            self.assertEqual(len(list(crowd.iterdir())), 20)


class IncidentalPrefixBytes(unittest.TestCase):
    def test_tensor_range_inside_prefix_is_observed_not_decoded(self):
        header, full = model()
        prefix = header + b"\x00\x00\x80\x3f"
        result = gguf.parse(prefix, full, Limits(), Clock(5))
        self.assertEqual(result["prefix_bytes_at_or_after_data_base"], 4)
        self.assertEqual(result["additional_tensor_read_bytes"], 0)
        self.assertEqual(result["full_file_integrity"], "NOT_VERIFIED")
