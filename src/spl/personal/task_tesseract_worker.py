"""Bounded Tesseract TSV reader and fixed offline OCR command."""

import csv
import io
import math
from pathlib import Path
import shutil
import subprocess

if __package__:
    from .task_media_worker import write
else:
    from task_media_worker import write


def parse_tsv(text, index, width, height, output):
    if len(text) > 8 << 20:
        raise ValueError("runtime_invalid_output")
    rows = csv.DictReader(io.StringIO(text), delimiter="\t", quoting=csv.QUOTE_NONE)
    expected = {
        "level",
        "page_num",
        "block_num",
        "par_num",
        "line_num",
        "word_num",
        "left",
        "top",
        "width",
        "height",
        "conf",
        "text",
    }
    if set(rows.fieldnames or []) != expected:
        raise ValueError("runtime_invalid_output")
    words = []
    lines = {}
    count = 0
    for row in rows:
        count += 1
        if count > 100000 or set(row) != expected:
            raise ValueError("runtime_invalid_output")
        if row["level"] != "5":
            continue
        content = row["text"].strip()
        if not content:
            continue
        x, y, w, h = [int(row[k]) for k in ("left", "top", "width", "height")]
        confidence = float(row["conf"])
        if (
            not 0 <= x < x + w <= width
            or not 0 <= y < y + h <= height
            or not math.isfinite(confidence)
            or not -1 <= confidence <= 100
            or len(content) > 32768
            or len(words) >= 10000
        ):
            raise ValueError("runtime_invalid_output")
        key = tuple(int(row[k]) for k in ("block_num", "par_num", "line_num"))
        lines.setdefault(key, []).append(content)
        words.append(
            {
                "type": "word",
                "order": len(words) + 1,
                "text": content,
                "bbox": [x, y, w, h],
                "confidence": max(0, confidence) / 100,
                "coordinate_space": "rendered_page_pixels",
            }
        )
    plain = "\n".join(" ".join(line) for line in lines.values())
    if len(plain) > 32768:
        raise ValueError("runtime_invalid_output")
    page = {
        "index": index,
        "text": plain,
        "markdown": plain,
        "warnings": ["Text OCR preserves reading order; document tables and formulas are not reconstructed."],
    }
    if output == "blocks":
        page["blocks"] = words
    return page


def run(spec, pages, out):
    data = out / "tessdata"
    data.mkdir(exist_ok=True)
    for language in ("eng", "rus"):
        shutil.copyfile(spec["components"][language], data / (language + ".traineddata"))
    complete = []
    write(out / "ocr-previews.json", {"pages": pages})
    for page in pages:
        prefix = out / ("ocr-" + str(page["index"]))
        command = [
            spec["binary"],
            page["path"],
            str(prefix),
            "--tessdata-dir",
            str(data),
            "-l",
            "eng+rus",
            "--oem",
            "1",
            "--psm",
            "3",
            "-c",
            "tessedit_create_tsv=1",
        ]
        result = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            timeout=600,
            check=False,
            env={
                "PATH": "/usr/bin:/bin",
                "HOME": "/tmp",
                "LANG": "C.UTF-8",
                "LD_LIBRARY_PATH": "/opt/splime/engine/lib",
                "OMP_THREAD_LIMIT": "1",
                "OMP_NUM_THREADS": "1",
            },
        )
        if result.returncode:
            raise ValueError("runtime_unavailable")
        path = prefix.with_suffix(".tsv")
        if not path.is_file() or path.stat().st_size > 8 << 20:
            raise ValueError("runtime_invalid_output")
        complete.append(
            parse_tsv(
                path.read_text(),
                page["index"],
                page["width"],
                page["height"],
                spec["options"].get("output", "markdown"),
            )
        )
        value = {"pages": complete, "text": "\n\n".join(p["text"] for p in complete)}
        write(out / "result.json", {"ok": True, "result": value})
        write(
            out / "progress.json",
            {
                "phase": "Reading page " + str(len(complete)) + "/" + str(len(pages)),
                "total_units": len(pages),
                "usage": {"pages": len(complete)},
            },
        )
    return value
