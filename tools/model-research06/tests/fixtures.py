"""Own synthetic bytes only. Nothing here is executable or a real model."""

import gzip
import struct
import io
import tarfile
from splime_research06.core import digest


def command(cmd, text=None, payload=b""):
    if text is not None:
        prefix = struct.pack("<I", 24 if cmd in (12, 13, 0x80000018, 0x8000001F) else 12)
        if len(prefix) == 4 and cmd in (12, 13, 0x80000018, 0x8000001F):
            prefix += bytes(12)
        payload = prefix + text.encode() + b"\0"
    size = (8 + len(payload) + 7) // 8 * 8
    return struct.pack("<II", cmd, size) + payload + bytes(size - 8 - len(payload))


def binary(deps=(), rpaths=(), library=False, main=True):
    cmds = [command(0x32, payload=struct.pack("<4I", 1, 0x0B0000, 0x0E0000, 0))]
    cmds += [command(12, text=x) for x in deps]
    cmds += [command(0x8000001C, text=x) for x in rpaths]
    if not library and main:
        cmds.append(command(0x80000028, payload=struct.pack("<QQ", 32, 0)))
    body = b"".join(cmds)
    return (
        struct.pack("<8I", 0xFEEDFACF, 0x100000C, 0, 6 if library else 2, len(cmds), len(body), 0, 0) + body
    )


def tar_bytes(entries):
    target = io.BytesIO()
    with tarfile.open(fileobj=target, mode="w", format=tarfile.USTAR_FORMAT) as t:
        for name, data, typ in entries:
            h = tarfile.TarInfo(name)
            h.size = len(data)
            h.type = typ
            h.mode = 0o755
            if typ in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                h.linkname = "/outside"
            t.addfile(h, io.BytesIO(data))
    return target.getvalue()


def pack(entries):
    return gzip.compress(tar_bytes(entries), mtime=0)


def tree():
    return [
        ("bin/llama-cli", binary(("@rpath/libfoo.dylib",), ("@loader_path/../lib",)), tarfile.REGTYPE),
        (
            "lib/libfoo.dylib",
            binary(("@loader_path/libbar.dylib", "/usr/lib/libSystem.B.dylib"), library=True),
            tarfile.REGTYPE,
        ),
        ("lib/libbar.dylib", binary(library=True), tarfile.REGTYPE),
    ]


def patch_tar(raw, offset, value):
    b = bytearray(raw)
    b[offset : offset + len(value)] = value
    b[148:156] = b" " * 8
    checksum = sum(b[:512])
    b[148:156] = f"{checksum:06o}\0 ".encode()
    return bytes(b)


def string(s):
    b = s.encode() if isinstance(s, str) else s
    return struct.pack("<Q", len(b)) + b


def kv(key, typ, value):
    formats = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "B", 10: "Q", 11: "q", 12: "d"}
    v = string(value) if typ == 8 else struct.pack("<" + formats[typ], value)
    return string(key) + struct.pack("<I", typ) + v


def gguf(extra=(), tensor=True, offset=0, ttype=0):
    tokens = string("tokenizer.ggml.tokens") + struct.pack("<IIQ", 9, 8, 2) + string("a") + string("b")
    entries = [
        kv("general.architecture", 8, "qwen2"),
        kv("qwen2.context_length", 4, 8192),
        kv("tokenizer.ggml.model", 8, "gpt2"),
        kv("tokenizer.chat_template", 8, "{{ messages }}"),
        tokens,
    ] + list(extra)
    b = b"GGUF" + struct.pack("<IQQ", 3, int(tensor), len(entries)) + b"".join(entries)
    if tensor:
        b += string("weight") + struct.pack("<IQIQ", 1, 1, ttype, offset)
    b += bytes((-len(b)) % 32)
    return b, len(b) + max(4, offset + 4)


def provenance(data, full_size=None, prefix=False):
    return {
        "kind": "synthetic",
        "url": "synthetic://own-fixture/research06",
        "revision": "fixture-v1",
        "full_bytes": full_size or len(data),
        "full_sha256": digest(data) if not prefix else "a" * 64,
        "response": {
            "requested_range": f"bytes=0-{len(data) - 1}" if prefix else None,
            "status": 206 if prefix else 200,
            "etag": '"fixture-v1"',
            "content_range": f"bytes 0-{len(data) - 1}/{full_size}" if prefix else None,
        },
    }
