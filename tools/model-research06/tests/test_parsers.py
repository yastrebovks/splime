import gzip
import os
from pathlib import Path
import struct
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from splime_research06.core import Limits, Clock, Refusal, read_regular, load_json
from splime_research06.inspect import run, validate_result
from splime_research06 import gguf, macho
from splime_research06.workspace import Workspace
from fixtures import binary, gguf as model, kv, pack, patch_tar, provenance, string, tar_bytes, tree


class ParserTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.jobs = self.root / "jobs"
        self.jobs.mkdir()
        self.counter = 0

    def archive(self, data, limits=Limits(), entry="bin/llama-cli"):
        self.counter += 1
        self.jobs = self.root / f"inspection-{self.counter}"
        self.jobs.mkdir()
        source = self.root / "input.tar.gz"
        source.write_bytes(data)
        return run("archive", source, provenance(data), self.jobs, limits=limits, entry=entry)

    def no_partial(self, r):
        self.assertIn(r["status"], ("FAILED", "BLOCKED"))
        self.assertIsNone(r["published_job"])
        self.assertEqual([p for p in self.jobs.iterdir() if p.name != ".research06.lock"], [])
        validate_result(r)

    def test_archive_positive_transitive_scope(self):
        r = self.archive(pack(tree()))
        self.assertEqual(r["status"], "OBSERVED", r)
        d = r["observations"]
        self.assertEqual(len(d["dependency_closure"]["visited"]), 3)
        self.assertEqual(
            [e["classification"] for e in d["dependency_closure"]["edges"]],
            ["packaged", "packaged", "system_policy_assumed"],
        )
        validate_result(r)
        self.assertFalse(r["runtime_qualified"])
        self.assertFalse(r["profile_complete"])
        folder = self.jobs / r["published_job"]
        self.assertTrue((folder / "result.json").is_file())
        for f in folder.glob("member-*"):
            self.assertEqual(f.stat().st_mode & 0o777, 0o600)
        self.assertEqual(r["metrics"]["output_written_bytes"], sum(len(x[1]) for x in tree()))
        self.assertGreater(r["metrics"]["decompressed_emitted_bytes"], r["metrics"]["output_written_bytes"])

    def test_archive_hash_mismatch_no_publication(self):
        source = self.root / "bad"
        data = pack(tree())
        source.write_bytes(data)
        p = provenance(data)
        p["full_sha256"] = "b" * 64
        r = run("archive", source, p, self.jobs)
        self.no_partial(r)
        self.assertEqual(r["failures"][0]["code"], "ARCHIVE_HASH")

    def test_archive_cancel(self):
        data = pack(tree())
        f = self.root / "cancel"
        f.write_bytes(data)
        r = run("archive", f, provenance(data), self.jobs, cancel=lambda: True)
        self.no_partial(r)
        self.assertEqual(r["failures"][0]["code"], "CANCELLED")

    def test_archive_enospc_and_short_write(self):
        with patch("os.write", side_effect=OSError(28, "synthetic ENOSPC")):
            r = self.archive(pack(tree()))
        self.no_partial(r)
        self.assertEqual(r["failures"][0]["code"], "FILESYSTEM_IO")
        actual = os.write
        with patch("os.write", side_effect=lambda fd, b: actual(fd, b[:1])):
            r = self.archive(pack(tree()))
        self.assertEqual(r["status"], "OBSERVED", r)

    def test_archive_truncated_crc_concat_and_trailing(self):
        good = pack(tree())
        cases = [good[:-1], good + b"trailing", good + good, bytes(bytearray(good[:-8]) + b"12345678")]
        for data in cases:
            with self.subTest(size=len(data)):
                self.no_partial(self.archive(data))

    def test_archive_names_and_collisions(self):
        bad = [
            "/tmp/escaped",
            "../escaped",
            "a/../b",
            "./a",
            "a//b",
            "a\\b",
            "a:b",
            "a/%2e",
            "a/ b",
            "a/",
            "x/" * 9 + "z",
            "x" * 101 + "/a",
        ]
        for name in bad:
            with self.subTest(name=name):
                self.no_partial(self.archive(pack([(name, b"x", tarfile.REGTYPE)])))
        for names in [("a", "a"), ("Foo", "foo"), ("a", "a/b"), ("a/b", "a")]:
            with self.subTest(names=names):
                self.no_partial(self.archive(pack([(n, b"x", tarfile.REGTYPE) for n in names])))
        self.assertFalse((self.root / "escaped").exists())

    def test_archive_all_special_types(self):
        for typ in (
            tarfile.SYMTYPE,
            tarfile.LNKTYPE,
            tarfile.CHRTYPE,
            tarfile.BLKTYPE,
            tarfile.FIFOTYPE,
            tarfile.GNUTYPE_LONGNAME,
            tarfile.GNUTYPE_LONGLINK,
            tarfile.GNUTYPE_SPARSE,
            tarfile.XHDTYPE,
            tarfile.XGLTYPE,
            b"s",
            b"Z",
        ):
            with self.subTest(typ=typ):
                self.no_partial(self.archive(pack([("danger", b"", typ)])))

    def test_archive_sizes_count_overhead_bomb(self):
        data = pack([("a", b"x" * 8192, tarfile.REGTYPE)])
        for limits in [
            Limits(expanded=1024),
            Limits(member_bytes=1024),
            Limits(tar_overhead=1024),
            Limits(archive_bytes=16),
            Limits(members=1),
        ]:
            with self.subTest(limits=limits):
                candidate = pack(tree()) if limits.members == 1 else data
                self.no_partial(self.archive(candidate, limits=limits))
        raw = tar_bytes([("a", b"x", tarfile.REGTYPE)])
        for offset, value in [
            (124, b"77777777777\0"),
            (124, b"\x80" + b"\0" * 11),
            (0, b"a\0hidden"),
            (257, b"ustar  "),
            (512, b"x"),
            (156, b"x"),
        ]:
            with self.subTest(offset=offset, value=value):
                self.no_partial(self.archive(gzip.compress(patch_tar(raw, offset, value), mtime=0)))
        bad = bytearray(raw)
        bad[148] = 48
        self.no_partial(self.archive(gzip.compress(bad, mtime=0)))

    def test_archive_block_alignment_padding_and_end(self):
        raw = tar_bytes([("a", b"x", tarfile.REGTYPE)])
        for data in (raw[:-1], raw[:512], raw[:1024] + b"x" * 1024, raw + b"\0"):
            self.no_partial(self.archive(gzip.compress(data, mtime=0)))

    def test_unknown_layouts_and_version(self):
        for data in [
            b"\xca\xfe\xba\xbe" + bytes(28),
            b"\xfe\xed\xfa\xcf" + bytes(28),
            struct.pack("<8I", 0xFEEDFACF, 0x1000007, 0, 2, 0, 0, 0, 0),
        ]:
            with self.subTest(magic=data[:4]):
                self.no_partial(self.archive(pack([("bin/llama-cli", data, tarfile.REGTYPE)])))
        b, n = model()
        b = b[:4] + struct.pack("<I", 99) + b[8:]
        with self.assertRaisesRegex(Refusal, "UNSUPPORTED_GGUF_VERSION"):
            gguf.parse(b, n, Limits(), Clock(5))

    def test_macho_malformed_counts_offsets_commands(self):
        good = binary()
        mutations = [
            (16, struct.pack("<I", 2**32 - 1)),
            (20, struct.pack("<I", 2**32 - 1)),
            (36, struct.pack("<I", 7)),
            (32, struct.pack("<I", 0x8000FFFF)),
            (8, struct.pack("<I", 2)),
        ]
        for off, value in mutations:
            b = bytearray(good)
            b[off : off + len(value)] = value
            with self.subTest(off=off):
                with self.assertRaises(Refusal):
                    macho.parse(bytes(b), len(b), Limits(), Clock(5))
        for b in (good[:31], good[:-1]):
            with self.assertRaises(Refusal):
                macho.parse(b, len(b), Limits(), Clock(5))
        s = bytearray(binary(("libx",)))
        struct.pack_into("<I", s, 32 + 24 + 8, 9999)
        with self.assertRaisesRegex(Refusal, "MACHO_STRING_OFFSET"):
            macho.parse(bytes(s), len(s), Limits(), Clock(5))

    def test_macho_library_not_entry_unresolved_ambiguity_and_cycle(self):
        for entries in [
            [("bin/llama-cli", binary(library=True), tarfile.REGTYPE)],
            [("bin/llama-cli", binary(("@rpath/absent",), ("@loader_path",)), tarfile.REGTYPE)],
        ]:
            r = self.archive(pack(entries))
            self.assertEqual(r["status"], "BLOCKED", r)
        entries = tree()
        entries[2] = (
            "lib/libbar.dylib",
            binary(("@loader_path/libfoo.dylib",), library=True),
            tarfile.REGTYPE,
        )
        r = self.archive(pack(entries))
        self.assertEqual(r["status"], "OBSERVED", r)
        entries = [
            (
                "bin/llama-cli",
                binary(("@rpath/foo",), ("@loader_path/../lib", "@loader_path/../other")),
                tarfile.REGTYPE,
            ),
            ("lib/foo", binary(library=True), tarfile.REGTYPE),
            ("other/foo", binary(library=True), tarfile.REGTYPE),
        ]
        r = self.archive(pack(entries))
        self.assertIn("AMBIGUOUS_DEPENDENCY", r["blockers"])

    def test_gguf_positive_digest_representation(self):
        b, n = model()
        s = self.root / "prefix"
        s.write_bytes(b)
        r = run("gguf", s, provenance(b, n, True), self.jobs)
        self.assertEqual(r["status"], "OBSERVED", r)
        validate_result(r)
        d = r["observations"]
        self.assertEqual(d["context_observed"], 8192)
        self.assertEqual(d["additional_tensor_read_bytes"], 0)
        self.assertEqual(d["full_file_integrity"], "NOT_VERIFIED")
        self.assertNotEqual(r["hash_scope"]["observed_sha256"], "a" * 64)
        self.assertEqual(d["metadata"]["tokenizer.ggml.tokens"]["array_count"], 2)
        self.assertFalse(d["metadata"]["tokenizer.chat_template"]["external_file"])

    def test_gguf_counts_strings_arrays_duplicate_encoding(self):
        good, n = model()
        bad = []
        for offset in (8, 16):
            b = bytearray(good)
            struct.pack_into("<Q", b, offset, 2**64 - 1)
            bad.append(bytes(b))
        bad += [
            b"GGUF" + struct.pack("<IQQQ", 3, 0, 1, 2**64 - 1),
            model([kv("general.architecture", 8, "qwen2")])[0],
            model([kv("general.alignment", 4, 3)])[0],
            model([kv("qwen2.context_length", 8, "8192")])[0],
            model([kv("tokenizer.chat_template", 4, 5)])[0],
            b"GGUF" + struct.pack("<IQQ", 3, 0, 1) + string(b"\xff") + struct.pack("<II", 4, 1),
            model([string("array") + struct.pack("<IIQ", 9, 8, 2**64 - 1)])[0],
            model([string("array") + struct.pack("<IIQ", 9, 9, 1)])[0],
            model([string("bool") + struct.pack("<IB", 7, 3)])[0],
            model([string("unknown") + struct.pack("<I", 99)])[0],
        ]
        for b in bad:
            with self.subTest(size=len(b)):
                with self.assertRaises(Refusal):
                    gguf.parse(b, max(n, len(b) + 4), Limits(), Clock(5))

    def test_gguf_every_truncation_and_offsets(self):
        b, n = model()
        # Exact tensor header ends before alignment. Data prefix padding is not metadata.
        for cut in range(len(b) - 31):
            with self.subTest(cut=cut):
                with self.assertRaises(Refusal):
                    gguf.parse(b[:cut], n, Limits(), Clock(5))
        for offset, ttype in ((1, 0), (2**64 - 32, 0), (0, 999)):
            data, size = model(offset=offset, ttype=ttype)
            with self.assertRaises(Refusal):
                gguf.parse(data, n, Limits(), Clock(5))
        with self.assertRaisesRegex(Refusal, "PREFIX_LIMIT"):
            gguf.parse(b, n, Limits(prefix=32), Clock(5))

    def test_gguf_adversarial_array_loop_and_deadline(self):
        extra = string("array") + struct.pack("<IIQ", 9, 0, 4000) + bytes(4000)
        b, n = model([extra])
        d = gguf.parse(b, n, Limits(array=4000), Clock(5))
        self.assertEqual(d["metadata"]["array"]["array_count"], 4000)
        with self.assertRaisesRegex(Refusal, "ARRAY_LIMIT"):
            gguf.parse(b, n, Limits(array=3999), Clock(5))
        c = Clock(5)
        c.end = 0
        with self.assertRaisesRegex(Refusal, "DEADLINE"):
            gguf.parse(b, n, Limits(), c)

    def test_input_symlink_parent_swap_and_no_execution(self):
        target = self.root / "target"
        target.write_bytes(b"untouched")
        link = self.root / "link"
        link.symlink_to(target)
        with self.assertRaises(OSError):
            read_regular(link, 100)
        parent = self.root / "parent"
        parent.mkdir()
        (self.root / "alias").symlink_to(parent, target_is_directory=True)
        with self.assertRaises(OSError):
            Workspace(self.root / "alias")
        w = Workspace(parent)
        outside = self.root / "outside"
        outside.mkdir()
        moved = parent / "moved"
        (parent / w.name).rename(moved)
        (parent / w.name).symlink_to(outside, target_is_directory=True)
        try:
            with self.assertRaises(Refusal):
                w.write("member-0000", b"escape")
            self.assertEqual(list(outside.iterdir()), [])
        finally:
            w.close()
        # Neither archive contents nor parser imports are executable entrypoints.
        marker = self.root / "executed"
        script = f"#!/bin/sh\ntouch {marker}\n".encode()
        with (
            patch("subprocess.Popen", side_effect=AssertionError("execution")),
            patch("socket.socket", side_effect=AssertionError("egress")),
        ):
            r = self.archive(pack([("script", script, tarfile.REGTYPE)]), entry=None)
        self.assertEqual(r["status"], "BLOCKED")
        self.assertFalse(marker.exists())

    def test_result_unknown_version_extra_fields_and_json_duplicate(self):
        r = self.archive(pack(tree()))
        for key, value in [("format_version", "future"), ("runtime_qualified", True), ("unknown_extra", 0)]:
            d = dict(r)
            d[key] = value
            with self.assertRaises(Refusal):
                validate_result(d)
        source = self.root / "bad.json"
        source.write_text('{"x":1,"x":2}')
        with self.assertRaises(Refusal):
            load_json(source)


if __name__ == "__main__":
    unittest.main()
