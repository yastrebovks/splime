"""On-demand OCR inside the already supervised media worker.

The macOS implementation uses the OS Vision framework. A locally installed
Tesseract is the portable fallback. No package/model download, network access
or persistent worker is needed. This module must not be imported by Personal's
idle path; document preparation imports it only in its admitted decoder process.
"""

import sys


def recognize(source, *, max_bytes):
    """Return bounded visible text and an honest OCR provenance record."""
    if type(max_bytes) is not int or max_bytes < 1:
        raise ValueError("chat_attachment_too_large")
    if sys.platform == "darwin":
        try:
            return _vision(source, max_bytes=max_bytes)
        except ValueError as error:
            # A real Vision decoding/budget failure must not silently retry a
            # second engine. Fallback is only for an unavailable OS facility.
            if str(error) != "chat_ocr_unavailable":
                raise
    return _tesseract(source, max_bytes=max_bytes)


def _command(command, *, max_bytes, timeout, source=None):
    """Bound stdout and time for one child of the supervised decoder tree.

    No shell, new process session, stderr content or arbitrary data leaves this
    worker. A regular bounded input file becomes stdin without buffering a copy.
    Parent cancellation also reaches the CLI through the existing process tree.
    """
    from contextlib import ExitStack
    import os
    import stat
    import subprocess
    import time

    with ExitStack() as stack:
        if source is None:
            stdin = subprocess.DEVNULL
        else:
            stdin = stack.enter_context(open(source, "rb"))
            info = os.fstat(stdin.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > 32 << 20:
                raise ValueError("chat_attachment_too_large")
        environment = {**os.environ, "OMP_THREAD_LIMIT": "1", "OMP_NUM_THREADS": "1"}
        try:
            process = subprocess.Popen(
                command, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, close_fds=True, env=environment
            )
        except (OSError, ValueError):
            raise ValueError("chat_ocr_unavailable") from None
        output = bytearray()
        deadline = time.monotonic() + timeout
        try:
            # Python >=3.13 also supports nonblocking anonymous pipes on
            # Windows; select() would restrict this fallback to POSIX pipes.
            os.set_blocking(process.stdout.fileno(), False)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ValueError("chat_ocr_failed")
                try:
                    raw = os.read(process.stdout.fileno(), min(65536, max_bytes - len(output) + 1))
                except BlockingIOError:
                    time.sleep(min(0.02, remaining))
                    continue
                if not raw:
                    break
                output.extend(raw)
                if len(output) > max_bytes:
                    raise ValueError("chat_attachment_too_large")
            try:
                code = process.wait(timeout=max(0.001, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                raise ValueError("chat_ocr_failed") from None
            if code:
                raise ValueError("chat_ocr_failed")
            return bytes(output)
        finally:
            process.stdout.close()
            if process.poll() is None:
                process.kill()
                process.wait()


def _tesseract(source, *, max_bytes):
    import re
    import shutil

    binary = shutil.which("tesseract")
    if binary is None:
        raise ValueError("chat_ocr_unavailable")
    try:
        listing = _command([binary, "--list-langs"], max_bytes=65536, timeout=5).decode("utf-8", "strict")
    except UnicodeError:
        raise ValueError("chat_ocr_failed") from None
    available = []
    for line in listing.splitlines():
        name = line.strip()
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_/-]{0,63}", name) and name != "osd":
            available.append(name)
    available = sorted(set(available))
    if not available or len(available) > 256:
        raise ValueError("chat_ocr_unavailable")
    selected = [name for name in ("eng", "rus") if name in available]
    # A local installation may contain another language only. It remains useful
    # without guessing that English/Russian data or a network download exists.
    if not selected:
        selected = [available[0]]
    command = [binary, "stdin", "stdout", "-l", "+".join(selected), "--oem", "1", "--psm", "3"]
    try:
        text = _command(command, max_bytes=max_bytes, timeout=60, source=source).decode("utf-8", "strict")
    except UnicodeError:
        raise ValueError("chat_ocr_failed") from None
    return {
        "text": text,
        "engine": "Tesseract (" + "+".join(selected) + ")",
        "languages": selected,
        "recognition": "OCR; may contain recognition or reading-order errors; does not describe image content.",
    }


def _vision(source, *, max_bytes):
    import ctypes as c
    from pathlib import Path

    try:
        objc = c.CDLL("/usr/lib/libobjc.A.dylib")
        c.CDLL("/System/Library/Frameworks/Foundation.framework/Foundation")
        c.CDLL("/System/Library/Frameworks/Vision.framework/Vision")
    except OSError:
        raise ValueError("chat_ocr_unavailable") from None
    objc.objc_getClass.argtypes = [c.c_char_p]
    objc.objc_getClass.restype = c.c_void_p
    objc.sel_registerName.argtypes = [c.c_char_p]
    objc.sel_registerName.restype = c.c_void_p

    def send(receiver, selector, result=c.c_void_p, *arguments):
        types = [kind for kind, _ in arguments]
        call = c.CFUNCTYPE(result, c.c_void_p, c.c_void_p, *types)(("objc_msgSend", objc))
        return call(receiver, objc.sel_registerName(selector.encode()), *(value for _, value in arguments))

    def cls(name):
        value = objc.objc_getClass(name.encode())
        if not value:
            raise ValueError("chat_ocr_unavailable")
        return value

    def string(value):
        return send(cls("NSString"), "stringWithUTF8String:", c.c_void_p, (c.c_char_p, value.encode("utf-8")))

    pool = send(send(cls("NSAutoreleasePool"), "alloc"), "init")
    request = None
    handler = None
    try:
        request = send(send(cls("VNRecognizeTextRequest"), "alloc"), "init")
        if not request:
            raise ValueError("chat_ocr_unavailable")
        # Accurate recognition; no language-correction rewriting of source data.
        send(request, "setRecognitionLevel:", None, (c.c_long, 0))
        send(request, "setUsesCPUOnly:", None, (c.c_bool, True))
        send(request, "setUsesLanguageCorrection:", None, (c.c_bool, False))
        send(request, "setAutomaticallyDetectsLanguage:", None, (c.c_bool, True))
        error = c.c_void_p()
        languages = send(
            request, "supportedRecognitionLanguagesAndReturnError:", c.c_void_p, (c.POINTER(c.c_void_p), c.byref(error))
        )
        if error.value or not languages:
            raise ValueError("chat_ocr_unavailable")
        count = send(languages, "count", c.c_ulong)
        if not 1 <= count <= 256:
            raise ValueError("chat_ocr_unavailable")
        send(request, "setRecognitionLanguages:", None, (c.c_void_p, languages))
        options = send(cls("NSDictionary"), "dictionary")
        url = send(cls("NSURL"), "fileURLWithPath:", c.c_void_p, (c.c_void_p, string(str(Path(source).resolve()))))
        handler = send(
            send(cls("VNImageRequestHandler"), "alloc"),
            "initWithURL:options:",
            c.c_void_p,
            (c.c_void_p, url),
            (c.c_void_p, options),
        )
        requests = send(cls("NSArray"), "arrayWithObject:", c.c_void_p, (c.c_void_p, request))
        error = c.c_void_p()
        ok = send(
            handler, "performRequests:error:", c.c_bool, (c.c_void_p, requests), (c.POINTER(c.c_void_p), c.byref(error))
        )
        if not ok or error.value:
            raise ValueError("chat_ocr_failed")
        observations = send(request, "results")
        count = send(observations, "count", c.c_ulong) if observations else 0
        if count > 100000:
            raise ValueError("chat_attachment_too_large")
        lines = []
        used = 0
        for index in range(count):
            observation = send(observations, "objectAtIndex:", c.c_void_p, (c.c_ulong, index))
            candidates = send(observation, "topCandidates:", c.c_void_p, (c.c_ulong, 1))
            if not send(candidates, "count", c.c_ulong):
                continue
            candidate = send(candidates, "objectAtIndex:", c.c_void_p, (c.c_ulong, 0))
            value = send(candidate, "string")
            length = send(value, "lengthOfBytesUsingEncoding:", c.c_ulong, (c.c_ulong, 4))
            # NSString UTF8String uses a NUL terminator. Decode its explicit byte
            # length, preserving an embedded NUL rather than truncating data.
            if length > max_bytes - used:
                raise ValueError("chat_attachment_too_large")
            pointer = send(value, "UTF8String")
            raw = c.string_at(pointer, length)
            used += len(raw) + (1 if lines else 0)
            if used > max_bytes:
                raise ValueError("chat_attachment_too_large")
            lines.append(raw.decode("utf-8", "strict"))
        return {
            "text": "\n".join(lines),
            "engine": "macOS Vision",
            "recognition": "OCR; may contain recognition or reading-order errors; does not describe image content.",
        }
    finally:
        if handler:
            send(handler, "release", None)
        if request:
            send(request, "release", None)
        send(pool, "drain", None)
