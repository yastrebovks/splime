"""Standalone decoder worker. Run in the selected runtime's placement only."""

import json
from pathlib import Path
import sys
import wave
import math
from array import array
import bisect

MEDIA_ERRORS = {
    "task_audio_needs_pauses": "This speech profile needs a pause at least every 20 seconds. Choose a Whisper profile for continuous speech.",
    "task_pdf_encrypted": "This PDF requires a password. Export an unencrypted copy and choose it again.",
    "task_pdf_corrupt": "This PDF is damaged or has invalid pages. Repair or export a new PDF and choose it again.",
    "task_pages_exceeded": "Pages: choose an ascending range within the document page count and task limit.",
}


class PageRangeError(ValueError):
    def __init__(self, total):
        super().__init__("task_pages_exceeded")
        self.page_count = total


def write(path, value):
    p = Path(path)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False))
    tmp.replace(p)


def audio(source, target, maximum=7200):
    import av

    count = 0
    with av.open(str(source)) as container, wave.open(str(target), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
        stream = next(iter(container.streams.audio), None)
        if stream is None:
            raise ValueError("task_unsupported_input")
        for frame in container.decode(stream):
            for converted in resampler.resample(frame):
                count += converted.samples
                if count > maximum * 16000:
                    raise ValueError("task_input_too_large")
                out.writeframesraw(bytes(converted.planes[0])[: converted.samples * 2])
        for converted in resampler.resample(None):
            count += converted.samples
            if count > maximum * 16000:
                raise ValueError("task_input_too_large")
            out.writeframesraw(bytes(converted.planes[0])[: converted.samples * 2])
    return {"path": str(target), "duration_s": count / 16000}


def selected_pages(value, total):
    if value == "all":
        return list(range(total))
    result = set()
    for item in value.split(","):
        parts = item.split("-")
        first = int(parts[0])
        last = int(parts[-1])
        if first < 1 or last < first or last > total:
            raise ValueError("task_pages_exceeded")
        result.update(range(first - 1, last))
        if len(result) > 1000:
            raise ValueError("task_pages_exceeded")
    return sorted(result)


def audio_chunks(source, out, maximum=20):
    """Split at observed pauses; never cut a continuous utterance at a window."""
    blocks = []
    rate = 16000
    frame = 320
    with wave.open(str(source), "rb") as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, rate):
            raise ValueError("task_unsupported_input")
        total = wav.getnframes()
        if total <= maximum * rate:
            return [{"path": str(source), "duration_s": total / rate, "offset_s": 0}]
        while raw := wav.readframes(frame):
            samples = array("h", raw)
            if sys.byteorder != "little":
                samples.byteswap()
            blocks.append(math.sqrt(sum(s * s for s in samples) / max(1, len(samples))))
    threshold = max(30, min(500, max(blocks, default=0) * 0.06))
    silences = []
    start = None
    for i, rms in enumerate(blocks + [threshold + 1]):
        if rms <= threshold:
            if start is None:
                start = i
        elif start is not None:
            if i - start >= 10:
                silences.append((start + i) * frame // 2)
            start = None
    boundaries = [0]
    while total - boundaries[-1] > maximum * rate:
        index = bisect.bisect_right(silences, boundaries[-1] + maximum * rate) - 1
        if index < 0 or silences[index] - boundaries[-1] < rate:
            raise ValueError("task_audio_needs_pauses")
        boundaries.append(silences[index])
        if len(boundaries) > 7200:
            raise ValueError("task_input_too_large")
    boundaries.append(total)
    result = []
    with wave.open(str(source), "rb") as wav:
        for i, (first, last) in enumerate(zip(boundaries, boundaries[1:])):
            target = out / f"chunk-{i}.wav"
            wav.setpos(first)
            with wave.open(str(target), "wb") as chunk:
                chunk.setparams(wav.getparams())
                chunk.writeframes(wav.readframes(last - first))
            result.append({"path": str(target), "offset_s": first / rate, "duration_s": (last - first) / rate})
    return result


def join_wavs(paths, target, maximum_seconds=7200):
    """Stream already generated PCM clips into an atomically published WAV."""
    target = Path(target)
    staged = target.with_name(target.name + ".joining")
    parameters = None
    frames = 0
    with wave.open(str(staged), "wb") as out:
        for path in paths:
            with wave.open(str(path), "rb") as clip:
                current = (clip.getnchannels(), clip.getsampwidth(), clip.getframerate())
                if (
                    current[0] != 1
                    or current[1] != 2
                    or not 8000 <= current[2] <= 48000
                    or clip.getcomptype() != "NONE"
                ):
                    raise ValueError("runtime_invalid_output")
                if parameters is None:
                    parameters = current
                    out.setparams((*current, 0, "NONE", "not compressed"))
                if current != parameters:
                    raise ValueError("runtime_invalid_output")
                frames += clip.getnframes()
                if frames > parameters[2] * maximum_seconds:
                    raise ValueError("task_input_too_large")
                copied = 0
                while raw := clip.readframes(65536):
                    out.writeframesraw(raw)
                    copied += len(raw)
                if copied != clip.getnframes() * current[0] * current[1]:
                    raise ValueError("runtime_invalid_output")
        if parameters is None:
            raise ValueError("runtime_invalid_output")
    staged.replace(target)
    return {"path": str(target), "duration_s": frames / parameters[2], "sample_rate": parameters[2]}


def opaque_image(image):
    """Orient first, then composite visible pixels on white for RGB runtimes.

    White is also the PDF rasterizer's default paper colour. Converting straight
    to RGB exposes invisible colour in cutouts, LA and palette transparency.
    Never modify the source image or its transparent stored result.
    """
    from PIL import Image, ImageOps

    image = ImageOps.exif_transpose(image)
    if "A" in image.getbands() or "transparency" in image.info:
        rgba = image.convert("RGBA")
        return Image.alpha_composite(Image.new("RGBA", rgba.size, (255, 255, 255, 255)), rgba).convert("RGB")
    return image.convert("RGB")


def images(source, out, kind, options, max_pixels, max_pages=1000):
    from PIL import Image

    result = []
    document_pages = None

    def save(image, index):
        if image.width * image.height > max(32 << 20, max_pixels * 8):
            raise ValueError("task_input_too_large")
        image = opaque_image(image)
        if image.width * image.height > max_pixels:
            scale = math.sqrt(max_pixels / (image.width * image.height))
            image = image.resize((max(1, int(image.width * scale)), max(1, int(image.height * scale))))
        target = out / f"page-{index}.png"
        image.save(target, "PNG")
        result.append({"index": index, "path": str(target), "width": image.width, "height": image.height})

    if kind == "application/pdf":
        import pypdfium2 as pdfium

        try:
            document = pdfium.PdfDocument(str(source))
        except pdfium.PdfiumError as error:
            if error.err_code == pdfium.raw.FPDF_ERR_PASSWORD:
                raise ValueError("task_pdf_encrypted") from None
            if error.err_code in {pdfium.raw.FPDF_ERR_FORMAT, pdfium.raw.FPDF_ERR_PAGE}:
                raise ValueError("task_pdf_corrupt") from None
            raise
        with document as doc:
            if len(doc) > 10000:
                raise ValueError("task_pages_exceeded")
            document_pages = len(doc)
            try:
                selected = selected_pages(options.get("pages", "all"), document_pages)
            except ValueError:
                raise PageRangeError(document_pages) from None
            if len(selected) > max_pages:
                raise ValueError("task_pages_exceeded")
            for index in selected:
                page = doc[index]
                try:
                    w, h = page.get_size()
                    scale = min(options.get("dpi", 200) / 72, math.sqrt(max_pixels / max(1, w * h)))
                    bitmap = page.render(scale=scale)
                    try:
                        save(bitmap.to_pil(), index + 1)
                    finally:
                        bitmap.close()
                finally:
                    page.close()
    else:
        with Image.open(source) as image:
            save(image, 1)
    return {"pages": result, **({"document_pages": document_pages} if document_pages is not None else {})}


def main():
    value = json.loads(Path(sys.argv[1]).read_text())
    out = Path(value["output_directory"])
    out.mkdir(parents=True, exist_ok=True)
    try:
        if value["operation"] == "audio":
            result = audio(value["source"], out / "audio.wav", value.get("max_audio_seconds", 7200))
            if value.get("chunk_seconds"):
                result["chunks"] = audio_chunks(result["path"], out, value["chunk_seconds"])
        elif value["operation"] == "images":
            result = images(
                value["source"],
                out,
                value["media_type"],
                value.get("options", {}),
                value.get("max_image_pixels", 4194304),
                value.get("max_pages", 1000),
            )
        else:
            raise ValueError("task_unsupported_input")
        write(value["result_path"], {"ok": True, "result": result})
    except (OSError, ValueError, RuntimeError) as error:
        # Decoder exception messages may contain paths or media. Only codes cross.
        code = (
            str(error)
            if str(error)
            in {
                "task_unsupported_input",
                "task_input_too_large",
                "task_pages_exceeded",
                "task_audio_needs_pauses",
                "task_pdf_encrypted",
                "task_pdf_corrupt",
            }
            else "task_unsupported_input"
        )
        write(
            value["result_path"],
            {
                "ok": False,
                "error_code": code,
                **({"page_count": error.page_count} if isinstance(error, PageRangeError) else {}),
            },
        )
        raise SystemExit(1)


if __name__ == "__main__":
    main()
