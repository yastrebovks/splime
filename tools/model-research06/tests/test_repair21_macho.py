"""Thin64 metadata-only structural bounds. Synthetic bytes are never executed."""

import struct
import unittest
from splime_research06 import macho
from splime_research06.core import Clock, Limits, Refusal


def binary(
    *,
    offset=400,
    size=16,
    fileoff=0,
    filesize=512,
    addr=None,
    vmaddr=0x1000,
    vmsize=512,
    typ=0,
    align=2,
    reloff=0,
    nreloc=0,
    flags=0,
):
    if addr is None:
        addr = vmaddr + offset - fileoff
    sec = struct.pack(
        "<16s16sQQIIIIIIII", b"__text", b"__TEXT", addr, size, offset, align, reloff, nreloc, typ, 0, 0, 0
    )
    seg = (
        struct.pack("<II16sQQQQiiII", 0x19, 152, b"__TEXT", vmaddr, vmsize, fileoff, filesize, 7, 5, 1, flags)
        + sec
    )
    build = struct.pack("<6I", 0x32, 24, 1, 0xB0000, 0xE0000, 0)
    main = struct.pack("<IIQQ", 0x80000028, 24, 400, 0)
    body = build + main + seg
    data = struct.pack("<8I", 0xFEEDFACF, 0x100000C, 0, 2, 3, len(body), 0, 0) + body
    return data + bytes(512 - len(data))


class MachBounds(unittest.TestCase):
    def parse(self, **kw):
        data = binary(**kw)
        return macho.parse(data[:232], 512, Limits(), Clock(5))

    def test_original_two_refusals_and_valid_section(self):
        self.assertEqual(self.parse()["blockers"], [])
        for kwargs in [
            dict(reloff=0xFFFFFFFF, nreloc=1),
            dict(offset=32, fileoff=256, filesize=256, addr=0x1020),
        ]:
            with self.subTest(kwargs=kwargs), self.assertRaises(Refusal):
                self.parse(**kwargs)

    def test_exact_end_zerofill_and_file_vm_spans(self):
        for kwargs in [
            dict(offset=496),
            dict(offset=400, fileoff=256, filesize=256),
            dict(offset=0, size=65536, addr=0x1200, vmsize=66048, typ=1),
            dict(offset=0xFFFFFFFF, size=0, addr=0x1200, typ=12),
        ]:
            with self.subTest(kwargs=kwargs):
                self.assertEqual(self.parse(**kwargs)["blockers"], [])
        for kwargs in [
            dict(offset=500),
            dict(addr=0x11FF),
            dict(size=2**64 - 1),
            dict(vmaddr=2**64 - 1, vmsize=512, addr=2**64 - 1),
            dict(fileoff=2**64 - 1, addr=0x1000),
            dict(vmsize=16),
            dict(offset=401),
            dict(align=32),
        ]:
            with self.subTest(kwargs=kwargs), self.assertRaises(Refusal):
                self.parse(**kwargs)

    def test_relocation_record_bounds_and_unsupported_semantics(self):
        for kwargs, code in [
            (dict(reloff=504, nreloc=1), "UNSUPPORTED_MACHO_RELOCATIONS"),
            (dict(reloff=508, nreloc=1), "MACHO_FILE_BOUNDS"),
            (dict(reloff=0, nreloc=2**32 - 1), "MACHO_FILE_BOUNDS"),
            (dict(reloff=503, nreloc=1), "MACHO_RELOCATION_ALIGNMENT"),
            (dict(flags=1), "UNSUPPORTED_MACHO_SEGMENT_FLAGS"),
            (dict(typ=2), "UNSUPPORTED_MACHO_SECTION_TYPE"),
        ]:
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(Refusal, code):
                self.parse(**kwargs)
        self.assertEqual(self.parse(reloff=0xFFFFFFFF, nreloc=0)["blockers"], [])
