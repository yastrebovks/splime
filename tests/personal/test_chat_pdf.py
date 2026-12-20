"""Synthetic document preparation, with decoder and OCR boundaries explicit."""

import io
import json
from pathlib import Path
from types import SimpleNamespace
import sys

from PIL import Image
import pytest

from spl.personal import chat_pdf, chat_ocr, task_media_worker


class TextPage:
    def __init__(self, text):
        self.text = text

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def close(self):
        pass

    def count_chars(self):
        return len(self.text)

    def get_text_bounded(self, *, errors):
        assert errors == "strict"
        return self.text


class Page:
    def __init__(self, text, *, objects=(), size=(612, 792)):
        self.text = text
        self.objects = objects
        self.size = size
        self.closed = False
        self.rendered = []

    def get_textpage(self):
        return TextPage(self.text)

    def get_objects(self):
        return iter(self.objects)

    def get_size(self):
        return self.size

    def render(self, *, scale):
        self.rendered.append(scale)
        return SimpleNamespace(to_pil=lambda: Image.new("RGB", (300, 180), "white"), close=lambda: None)

    def close(self):
        self.closed = True


class Document:
    def __init__(self, pages):
        self.pages = pages
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.closed = True

    def __len__(self):
        return len(self.pages)

    def __getitem__(self, index):
        return self.pages[index]


def decoder(monkeypatch, pages):
    document = Document(pages)
    monkeypatch.setitem(
        sys.modules,
        "pypdfium2",
        SimpleNamespace(
            PdfDocument=lambda source: document, raw=SimpleNamespace(FPDF_PAGEOBJ_IMAGE=3, FPDF_PAGEOBJ_FORM=5)
        ),
    )
    return document


def ocr(source, *, max_bytes):
    assert Path(source).is_file() and max_bytes > 0
    return {
        "text": "Recognized Лимон 74213",
        "engine": "synthetic OCR",
        "recognition": "Recognition may contain errors.",
    }


def test_pdf_preserves_native_text_and_ocr_page_sources_with_no_partial_preview(tmp_path, monkeypatch):
    pages = [
        Page("Native exact 45292.125"),
        Page("", objects=[SimpleNamespace(type=3)]),
        Page("Mixed ALPHA", objects=[SimpleNamespace(type=3)]),
    ]
    doc = decoder(monkeypatch, pages)
    result = chat_pdf.prepare_document(
        tmp_path / "source.pdf", tmp_path / "out", "application/pdf", max_bytes=1 << 20, ocr=ocr
    )
    data = json.loads(result["text"])
    assert [row["page"] for row in data["pages"]] == [1, 2, 3]
    assert data["pages"][0] == {"page": 1, "source": "PDF text layer", "text": "Native exact 45292.125"}
    assert data["pages"][1]["ocr"]["text"] == "Recognized Лимон 74213"
    assert data["pages"][2]["text"] == "Mixed ALPHA" and data["pages"][2]["ocr"]["engine"] == "synthetic OCR"
    assert result["receipt"]["text_pages"] == [1, 3] and result["receipt"]["ocr_pages"] == [2, 3]
    assert result["receipt"]["pages"] == 3 and "may repeat" in result["receipt"]["warnings"][1]
    assert not pages[0].rendered and pages[1].rendered and doc.closed and all(p.closed for p in pages)
    assert not list((tmp_path / "out").glob("*.png"))


def test_text_pdf_does_not_require_ocr_and_all_pages_are_extracted(tmp_path, monkeypatch):
    pages = [Page("page " + str(i)) for i in range(20)]
    decoder(monkeypatch, pages)

    def unavailable(*_, **__):
        raise AssertionError("Text layers must not start OCR")

    result = chat_pdf.prepare_document(
        tmp_path / "source.pdf", tmp_path / "out", "application/pdf", max_bytes=1 << 20, ocr=unavailable
    )
    assert len(json.loads(result["text"])["pages"]) == 20
    assert result["receipt"]["ocr_pages"] == [] and result["receipt"]["text_pages"] == list(range(1, 21))


@pytest.mark.parametrize("case", ["text", "ocr", "json-overhead", "objects", "page-count", "dimensions"])
def test_pdf_work_and_output_limits_fail_explicitly_before_partial_success(tmp_path, monkeypatch, case):
    maximum = 1000
    page = Page("A" * 2000)
    options = {}
    reader = ocr
    if case == "ocr":
        page = Page("")

        def reader(*a, **k):
            return {"text": "Z" * 2000}
    elif case == "json-overhead":
        page = Page("a")
        maximum = 10
    elif case == "objects":
        page = Page("a", objects=[SimpleNamespace(type=1)] * 4)
        monkeypatch.setattr(chat_pdf, "MAX_OBJECTS", 3)
    elif case == "page-count":
        page = Page("a")
        options["max_pages"] = 1
    elif case == "dimensions":
        page = Page("", size=(float("inf"), 100))
    doc = decoder(monkeypatch, [page, page] if case == "page-count" else [page])
    with pytest.raises(ValueError) as error:
        chat_pdf.prepare_document(
            tmp_path / "source", tmp_path / "out", "application/pdf", max_bytes=maximum, ocr=reader, **options
        )
    assert str(error.value) == (
        "task_pages_exceeded"
        if case == "page-count"
        else "task_pdf_corrupt"
        if case == "dimensions"
        else "chat_attachment_too_large"
    )
    assert doc.closed and not list((tmp_path / "out").glob("*.png"))


def test_deep_form_is_rendered_instead_of_assuming_it_contains_no_images(tmp_path, monkeypatch):
    page = Page("Native", objects=[SimpleNamespace(type=5, level=14)])
    decoder(monkeypatch, [page])
    result = chat_pdf.prepare_document(
        tmp_path / "source", tmp_path / "out", "application/pdf", max_bytes=10000, ocr=ocr
    )
    assert result["receipt"]["ocr_pages"] == [1]


def test_image_ocr_preserves_frame_sources_and_cleans_rendered_files(tmp_path):
    path = tmp_path / "animated.gif"
    Image.new("RGB", (50, 40), "white").save(
        path, save_all=True, append_images=[Image.new("RGB", (50, 40), "red")], format="GIF"
    )
    result = chat_pdf.prepare_document(path, tmp_path / "out", "image/gif", max_bytes=10000, ocr=ocr)
    assert (
        result["receipt"]["format"] == "image"
        and result["receipt"]["pages"] == 2
        and result["receipt"]["ocr_pages"] == [1, 2]
    )
    assert [row["source"] for row in json.loads(result["text"])["pages"]] == ["image frame", "image frame"]
    assert not list((tmp_path / "out").glob("*.png"))


def test_image_ocr_unavailable_is_explicit_and_does_not_leave_derivative(tmp_path, monkeypatch):
    path = tmp_path / "image.png"
    Image.new("RGB", (50, 40), "white").save(path)
    monkeypatch.setattr(chat_ocr.sys, "platform", "linux")
    import shutil

    monkeypatch.setattr(shutil, "which", lambda _: None)
    with pytest.raises(ValueError, match="^chat_ocr_unavailable$"):
        chat_pdf.prepare_document(path, tmp_path / "out", "image/png", max_bytes=10000)
    assert path.is_file() and not list((tmp_path / "out").glob("*.png"))


@pytest.mark.parametrize(
    "languages,expected", [("eng\nrus\nosd", ["eng", "rus"]), ("eng\nosd", ["eng"]), ("deu\nfra\nosd", ["deu"])]
)
def test_portable_ocr_uses_only_installed_languages_and_bounded_stdin(tmp_path, monkeypatch, languages, expected):
    import shutil

    monkeypatch.setattr(chat_ocr.sys, "platform", "linux")
    monkeypatch.setattr(shutil, "which", lambda name: "/opt/local/bin/tesseract")
    calls = []

    def command(args, **kwargs):
        calls.append((args, kwargs))
        return (
            ("List of available languages (3):\n" + languages + "\n").encode()
            if "--list-langs" in args
            else "Exact OCR Лимон\n".encode()
        )

    monkeypatch.setattr(chat_ocr, "_command", command)
    result = chat_ocr.recognize(tmp_path / "bounded.png", max_bytes=10000)
    assert result["text"] == "Exact OCR Лимон\n" and result["languages"] == expected
    assert calls[0] == (["/opt/local/bin/tesseract", "--list-langs"], {"max_bytes": 65536, "timeout": 5})
    assert calls[1] == (
        ["/opt/local/bin/tesseract", "stdin", "stdout", "-l", "+".join(expected), "--oem", "1", "--psm", "3"],
        {"max_bytes": 10000, "timeout": 60, "source": tmp_path / "bounded.png"},
    )


def test_mac_ocr_falls_back_only_when_vision_is_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_ocr.sys, "platform", "darwin")
    seen = []

    def unavailable(*a, **k):
        raise ValueError("chat_ocr_unavailable")

    monkeypatch.setattr(chat_ocr, "_vision", unavailable)
    monkeypatch.setattr(chat_ocr, "_tesseract", lambda *a, **k: seen.append(k) or {"text": "fallback"})
    assert chat_ocr.recognize(tmp_path / "image", max_bytes=500) == {"text": "fallback"} and len(seen) == 1
    for code in ("chat_ocr_failed", "chat_attachment_too_large"):

        def failed(*a, **k):
            raise ValueError(code)

        monkeypatch.setattr(chat_ocr, "_vision", failed)
        with pytest.raises(ValueError, match="^" + code + "$"):
            chat_ocr.recognize(tmp_path / "image", max_bytes=500)
    assert len(seen) == 1


@pytest.mark.parametrize(
    "mode,code", [("large", "chat_attachment_too_large"), ("timeout", "chat_ocr_failed"), ("exit", "chat_ocr_failed")]
)
def test_portable_ocr_command_bounds_stdout_time_and_complete_exit(tmp_path, monkeypatch, mode, code):
    import subprocess

    children = []
    popen = subprocess.Popen

    def start(*a, **k):
        process = popen(*a, **k)
        children.append(process)
        return process

    monkeypatch.setattr(subprocess, "Popen", start)
    source = tmp_path / "input"
    source.write_bytes(b"bounded image bytes")
    programs = {
        "large": 'import sys; sys.stdout.buffer.write(b"x"*1000); sys.stdout.flush()',
        "timeout": "import time; time.sleep(10)",
        "exit": "raise SystemExit(3)",
    }
    with pytest.raises(ValueError, match="^" + code + "$"):
        chat_ocr._command([sys.executable, "-I", "-c", programs[mode]], max_bytes=32, timeout=0.2, source=source)
    assert len(children) == 1 and children[0].poll() is not None


def test_portable_ocr_command_streams_exact_stdin_without_text_conversion(tmp_path):
    source = tmp_path / "input"
    source.write_bytes(b"\x00\xffraw\nimage")
    result = chat_ocr._command(
        [sys.executable, "-I", "-c", "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"],
        max_bytes=100,
        timeout=2,
        source=source,
    )
    assert result == source.read_bytes()


def test_empty_visible_text_is_recorded_without_claiming_image_understanding(tmp_path):
    path = tmp_path / "photo.png"
    Image.new("RGB", (50, 40), "blue").save(path)
    result = chat_pdf.prepare_document(
        path,
        tmp_path / "out",
        "image/png",
        max_bytes=10000,
        ocr=lambda *a, **k: {"text": "", "engine": "synthetic OCR"},
    )
    assert json.loads(result["text"])["pages"][0]["ocr"]["text"] == ""
    assert "does not describe" in result["receipt"]["warnings"][0]
    assert result['receipt']['recognized_text_characters']==0
    assert result['receipt']['empty_ocr_pages']==[1]
    assert any('No readable text was recognized' in w for w in result['receipt']['warnings'])


def test_mixed_image_frames_record_empty_ocr_without_hiding_text_from_other_frame(tmp_path):
    path=tmp_path/'two.gif'
    first=Image.new('RGB',(30,20),'blue');second=Image.new('RGB',(30,20),'white')
    first.save(path,save_all=True,append_images=[second],format='GIF')
    texts=iter([' \n\t','  Exact second frame  \n'])
    result=chat_pdf.prepare_document(path,tmp_path/'out','image/gif',max_bytes=10000,
        ocr=lambda *a,**k:{'text':next(texts),'engine':'controlled OCR'})
    pages=json.loads(result['text'])['pages']
    assert [p['ocr']['text'] for p in pages]==[' \n\t','  Exact second frame  \n']
    assert result['receipt']['ocr_pages']==[1,2]
    assert result['receipt']['recognized_text_characters']==len('Exact second frame')
    assert result['receipt']['empty_ocr_pages']==[1]


def test_ocr_failure_cleans_owned_png_and_never_returns_native_only_partial(tmp_path, monkeypatch):
    decoder(monkeypatch, [Page("First"), Page("", objects=[SimpleNamespace(type=3)])])

    def failed(*a, **k):
        raise ValueError("chat_ocr_failed")

    with pytest.raises(ValueError, match="^chat_ocr_failed$"):
        chat_pdf.prepare_document(tmp_path / "source", tmp_path / "out", "application/pdf", max_bytes=10000, ocr=failed)
    assert not list((tmp_path / "out").glob("*.png"))


def test_worker_document_operation_uses_same_result_and_safe_error_contract(tmp_path, monkeypatch):
    job = {
        "operation": "document_text",
        "source": str(tmp_path / "source.pdf"),
        "media_type": "application/pdf",
        "output_directory": str(tmp_path / "out"),
        "result_path": str(tmp_path / "result.json"),
        "max_bytes": 10000,
    }
    path = tmp_path / "job.json"
    path.write_text(json.dumps(job))
    monkeypatch.setattr(sys, "argv", ["worker", str(path)])
    monkeypatch.setattr(chat_pdf, "prepare_document", lambda *a, **k: {"text": "complete", "receipt": {"pages": 1}})
    task_media_worker.main()
    assert json.loads((tmp_path / "result.json").read_text()) == {
        "ok": True,
        "result": {"text": "complete", "receipt": {"pages": 1}},
    }

    def fail(*a, **k):
        raise ValueError("chat_ocr_unavailable")

    monkeypatch.setattr(chat_pdf, "prepare_document", fail)
    with pytest.raises(SystemExit) as error:
        task_media_worker.main()
    assert error.value.code == 1 and json.loads((tmp_path / "result.json").read_text()) == {
        "ok": False,
        "error_code": "chat_ocr_unavailable",
    }


def pdf_bytes(image):
    """Three actual PDF pages: native text, scan, and mixed content."""
    jpeg = io.BytesIO()
    image.save(jpeg, format="JPEG")
    image_data = jpeg.getvalue()
    objects = [
        b"",
        b"",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /XObject /Subtype /Image /Width "
        + str(image.width).encode()
        + b" /Height "
        + str(image.height).encode()
        + b" /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length "
        + str(len(image_data)).encode()
        + b" >>\nstream\n"
        + image_data
        + b"\nendstream",
    ]
    native = b"BT /F1 24 Tf 50 700 Td (Native ALPHA 51829) Tj ET\n"
    raster = b"q 500 0 0 210 40 300 cm /Im1 Do Q\n"
    children = []
    for content in (native, raster, native + raster):
        page_id = len(objects) + 1
        content_id = page_id + 1
        children.append(str(page_id).encode() + b" 0 R")
        objects.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> /XObject << /Im1 4 0 R >> >> /Contents "
            + str(content_id).encode()
            + b" 0 R >>"
        )
        objects.append(b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"endstream")
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objects[1] = b"<< /Type /Pages /Count 3 /Kids [" + b" ".join(children) + b"] >>"
    data = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, value in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(str(index).encode() + b" 0 obj\n" + value + b"\nendobj\n")
    xref = len(data)
    data.extend(b"xref\n0 " + str(len(objects) + 1).encode() + b"\n0000000000 65535 f \n")
    for offset in offsets[1:]:
        data.extend(f"{offset:010} 00000 n \n".encode())
    data.extend(
        b"trailer\n<< /Size "
        + str(len(objects) + 1).encode()
        + b" /Root 1 0 R >>\nstartxref\n"
        + str(xref).encode()
        + b"\n%%EOF\n"
    )
    return bytes(data)
