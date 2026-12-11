"""CC0 fixture utility. Run with the pinned PyAV 19.0.2 worker environment.
Transcodes only the existing Apache-2.0 Vosk fixture; no TTS/system voice/download.
"""

import av
import json
from pathlib import Path

r = Path(__file__).resolve().parent
source = r / "vosk-ru-0.wav"
for suffix, fmt, codec, video in [
    ("ogg", "ogg", "libopus", False),
    ("webm", "webm", "libopus", False),
    ("mp4", "mp4", "aac", True),
]:
    path = r / ("vosk-ru-0." + suffix)
    with av.open(str(source)) as src, av.open(str(path), "w", format=fmt) as dst:
        audio = dst.add_stream(codec, rate=48000)
        audio.layout = "mono"
        audio.bit_rate = 32000
        stream = None
        if video:
            stream = dst.add_stream("mpeg4", rate=5)
            stream.width = 64
            stream.height = 64
            stream.pix_fmt = "yuv420p"
        rs = av.AudioResampler(format=audio.codec_context.format, layout="mono", rate=48000)
        for frame in src.decode(audio=0):
            for converted in rs.resample(frame):
                for packet in audio.encode(converted):
                    dst.mux(packet)
        for converted in rs.resample(None):
            for packet in audio.encode(converted):
                dst.mux(packet)
        for packet in audio.encode():
            dst.mux(packet)
        if video:
            # Actual video track, generated colour frames, no third-party imagery.
            for i in range(25):
                frame = av.VideoFrame(64, 64, "yuv420p")
                for plane, n in zip(frame.planes, [80, 90, 200]):
                    plane.update(bytes([n]) * plane.buffer_size)
                frame.pts = i
                for packet in stream.encode(frame):
                    dst.mux(packet)
            for packet in stream.encode():
                dst.mux(packet)
    with av.open(str(path)) as clip:
        tracks = [s.type for s in clip.streams]
        frames = sum(f.samples for f in clip.decode(audio=0))
    print(path.name, path.stat().st_size, tracks, frames, flush=True)

import hashlib
import struct
from pathlib import Path

r = Path(__file__).resolve().parent
pad = bytes.fromhex("28bf4e5e4e758a4164004e56fffa01082e2e00b6d0683e802f0ca9fe6453697a")


def padded(s):
    return (s.encode() + pad)[:32]


def rc4(key, raw):
    s = list(range(256))
    j = 0
    for i in range(256):
        j = (j + s[i] + key[i % len(key)]) % 256
        s[i], s[j] = s[j], s[i]
    i = j = 0
    out = bytearray()
    for n in raw:
        i = (i + 1) % 256
        j = (j + s[i]) % 256
        s[i], s[j] = s[j], s[i]
        out.append(n ^ s[(s[i] + s[j]) % 256])
    return bytes(out)


owner = rc4(hashlib.md5(padded("owner-test")).digest()[:5], padded("round-test"))
identifier = hashlib.md5(b"splime synthetic encrypted PDF fixture").digest()
key = hashlib.md5(padded("round-test") + owner + struct.pack("<i", -4) + identifier).digest()[:5]
user = rc4(key, pad)
objects = [
    b"<< /Type /Catalog /Pages 2 0 R >>",
    b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >>",
    b"<< /Filter /Standard /V 1 /R 2 /O <" + owner.hex().encode() + b"> /U <" + user.hex().encode() + b"> /P -4 >>",
]
data = bytearray(b"%PDF-1.4\n")
offsets = []
for i, obj in enumerate(objects, 1):
    offsets.append(len(data))
    data.extend(str(i).encode() + b" 0 obj\n" + obj + b"\nendobj\n")
xref = len(data)
data.extend(b"xref\n0 5\n0000000000 65535 f \n")
for offset in offsets:
    data.extend(f"{offset:010d} 00000 n \n".encode())
data.extend(
    b"trailer\n<< /Size 5 /Root 1 0 R /Encrypt 4 0 R /ID [<"
    + identifier.hex().encode()
    + b"><"
    + identifier.hex().encode()
    + b">] >>\nstartxref\n"
    + str(xref).encode()
    + b"\n%%EOF\n"
)
(r / "encrypted.pdf").write_bytes(data)
(r / "corrupt.pdf").write_bytes(
    b"%PDF-1.4\nThis synthetic PDF deliberately has no objects or cross-reference table.\n%%EOF\n"
)
print("encrypted", len(data), "corrupt", (r / "corrupt.pdf").stat().st_size)
