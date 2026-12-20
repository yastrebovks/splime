"""Complete bounded PDF text/OCR, run only in the locked media worker.

This module launches nothing. Its caller owns admission, cancellation, process
identity and END. Optional PDF/image decoders and OS OCR are loaded lazily here,
not into Personal's idle process.
"""

import json
import math

MAX_OUTPUT = 16 << 20
MAX_PAGES = 128
MAX_OBJECTS = 100000
MAX_PIXELS = 4 << 20


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def prepare_document(source, out, kind, *, max_bytes, max_pages=MAX_PAGES, max_pixels=MAX_PIXELS, ocr=None):
    """Return complete structured text plus page-specific preparation receipt.

    Native text and OCR are kept separate; a mixed page's visible OCR may repeat
    its text layer. OCR never claims to interpret a picture, chart or layout.
    Any exhausted work/output budget fails instead of returning a preview.
    """
    from pathlib import Path

    if type(max_bytes) is not int or max_bytes < 1:
        raise ValueError("chat_attachment_too_large")
    if type(max_pages) is not int or max_pages < 1:
        raise ValueError("task_pages_exceeded")
    if type(max_pixels) is not int or max_pixels < 1:
        raise ValueError("chat_attachment_too_large")
    maximum = min(max_bytes, MAX_OUTPUT)
    page_limit = min(max_pages, MAX_PAGES)
    pixel_limit = min(max_pixels, MAX_PIXELS)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    if ocr is None:
        if __package__:
            from .chat_ocr import recognize
        else:
            from chat_ocr import recognize
        ocr = recognize
    pages = []
    text_pages = []
    ocr_pages = []
    empty_ocr_pages = []
    recognized_text_characters = 0
    used = 0

    def add(page):
        nonlocal used
        used += len(_json(page).encode("utf-8")) + 1
        if used > maximum:
            raise ValueError("chat_attachment_too_large")
        pages.append(page)

    def read_image(image, index):
        nonlocal recognized_text_characters
        from PIL import ImageOps

        if image.width * image.height > max(32 << 20, pixel_limit * 8):
            raise ValueError("chat_attachment_too_large")
        image = ImageOps.exif_transpose(image)
        if image.width * image.height > pixel_limit:
            scale = math.sqrt(pixel_limit / (image.width * image.height))
            image = image.resize((max(1, int(image.width * scale)), max(1, int(image.height * scale))))
        # Use the same alpha policy as existing native image preparation.
        if __package__:
            from .task_media_worker import opaque_image
        else:
            from task_media_worker import opaque_image
        image = opaque_image(image)
        path = out / ("chat-ocr-" + str(index) + ".png")
        image.save(path, "PNG")
        try:
            value = ocr(path, max_bytes=max(1, maximum - used))
        finally:
            path.unlink(missing_ok=True)
        if (
            not isinstance(value, dict)
            or not isinstance(value.get("text"), str)
            or len(value["text"].encode("utf-8")) > maximum - used
        ):
            raise ValueError("chat_attachment_too_large")
        result = {
            "text": value["text"],
            "engine": value.get("engine", "configured OCR"),
            "notice": value.get(
                "recognition",
                "OCR may contain recognition or reading-order errors; it does not describe image content.",
            ),
        }
        # A successful OCR operation can produce no readable words. Preserve
        # that distinction in the small receipt: JSON/source metadata alone
        # must never make a photograph look like a successfully read image.
        visible_text = value['text'].strip()
        recognized_text_characters += len(visible_text)
        if not visible_text:
            empty_ocr_pages.append(index)
        if "languages" in value:
            result["languages"] = value["languages"]
        return result

    kind = kind.split(";", 1)[0].strip().casefold()
    if kind == "application/pdf":
        import pypdfium2 as pdfium

        try:
            document = pdfium.PdfDocument(str(source))
        except pdfium.PdfiumError as error:
            if error.err_code == pdfium.raw.FPDF_ERR_PASSWORD:
                raise ValueError("task_pdf_encrypted") from None
            raise ValueError("task_pdf_corrupt") from None
        with document as doc:
            if not 1 <= len(doc) <= page_limit:
                raise ValueError("task_pages_exceeded")
            object_count = 0
            for index in range(len(doc)):
                page = doc[index]
                try:
                    textpage = page.get_textpage()
                    try:
                        if textpage.count_chars() > maximum - used:
                            raise ValueError("chat_attachment_too_large")
                        text = textpage.get_text_bounded(errors="strict")
                    finally:
                        textpage.close()
                    record = {"page": index + 1, "source": "PDF text layer", "text": text}
                    if text.strip():
                        text_pages.append(index + 1)
                    has_image = False
                    for obj in page.get_objects():
                        object_count += 1
                        if object_count > MAX_OBJECTS:
                            raise ValueError("chat_attachment_too_large")
                        if obj.type == pdfium.raw.FPDF_PAGEOBJ_IMAGE:
                            has_image = True
                        # The object iterator has a bounded form recursion. A
                        # deeper form is rendered rather than silently losing
                        # possible nested images from the OCR decision.
                        if obj.type == pdfium.raw.FPDF_PAGEOBJ_FORM and obj.level >= 14:
                            has_image = True
                    if has_image or not text.strip():
                        width, height = page.get_size()
                        if not all(math.isfinite(x) and 0 < x <= 14400 for x in (width, height)):
                            raise ValueError("task_pdf_corrupt")
                        scale = min(200 / 72, math.sqrt(pixel_limit / (width * height)))
                        bitmap = page.render(scale=scale)
                        try:
                            record["ocr"] = read_image(bitmap.to_pil(), index + 1)
                        finally:
                            bitmap.close()
                        ocr_pages.append(index + 1)
                    add(record)
                finally:
                    page.close()
        format_name = "pdf"
    elif kind.startswith("image/"):
        from PIL import Image, UnidentifiedImageError

        try:
            with Image.open(source) as image:
                count = getattr(image, "n_frames", 1)
                if not 1 <= count <= page_limit:
                    raise ValueError("task_pages_exceeded")
                for index in range(count):
                    image.seek(index)
                    value = read_image(image, index + 1)
                    add({"page": index + 1, "source": "image frame", "ocr": value})
                    ocr_pages.append(index + 1)
        except (UnidentifiedImageError, Image.DecompressionBombError):
            raise ValueError("chat_document_invalid") from None
        format_name = "image"
    else:
        raise ValueError("task_unsupported_input")
    warnings = []
    if ocr_pages:
        warnings.append(
            "OCR reads visible text only. It may contain errors and does not describe pictures, charts or layout."
        )
    if text_pages and ocr_pages:
        warnings.append("Native text and visible-page OCR are separate sources and may repeat the same text.")
    if empty_ocr_pages:
        warnings.append(
            'No readable text was recognized on page/frame(s): '+', '.join(map(str,empty_ocr_pages))+'. '
            'This does not mean the image is blank. OCR does not provide its visual contents to the model.'
        )
    value = {
        "format": format_name,
        "scope": "All pages within the preparation budget. PDF text layers are preserved; visible text on image-bearing or textless pages is OCR. Embedded files, scripts and links are not opened. Images and layout are not described.",
        "pages": pages,
    }
    text = _json(value)
    if len(text.encode("utf-8")) > maximum:
        raise ValueError("chat_attachment_too_large")
    return {
        "text": text,
        "receipt": {
            "version": 1,
            "format": format_name,
            "pages": len(pages),
            "text_pages": text_pages,
            "ocr_pages": ocr_pages,
            "recognized_text_characters": recognized_text_characters,
            "empty_ocr_pages": empty_ocr_pages,
            "warnings": warnings,
        },
    }
