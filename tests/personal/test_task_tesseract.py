import io
import tarfile
from pathlib import Path
import pytest
from spl.personal.task_debian import extract
from spl.personal.task_tesseract_worker import parse_tsv
from spl.personal.task_contracts import validate_output
from spl.personal.task_catalog import load_catalog
from .test_local_python import python_service as python_service


def deb(path, entries):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:xz") as tar:
        for name, raw, link in entries:
            info = tarfile.TarInfo(name)
            if link:
                info.type = tarfile.SYMTYPE
                info.linkname = link
                tar.addfile(info)
            else:
                info.size = len(raw)
                tar.addfile(info, io.BytesIO(raw))
    raw = data.getvalue()
    header = f"{'data.tar.xz/':<16}{0:<12}{0:<6}{0:<6}{'100644':<8}{len(raw):<10}`\n".encode()
    path.write_bytes(b"!<arch>\n" + header + raw + (b"\n" if len(raw) % 2 else b""))


def test_runtime_extracts_elf_and_local_aliases_without_installing_package_scripts(tmp_path):
    archive = tmp_path / "package.deb"
    elf = b"\x7fELFtest"
    deb(
        archive,
        [
            ("usr/bin/tesseract", elf, None),
            ("usr/lib/aarch64-linux-gnu/libtest.so.1.0", elf, None),
            ("usr/lib/aarch64-linux-gnu/libtest.so.1", b"", "libtest.so.1.0"),
            ("usr/lib/aarch64-linux-gnu/libtest.so.0", b"", "libtest.so.1"),
            ("usr/share/doc/example/copyright", b"license", None),
            ("usr/bin/unrelated", b"never run", None),
        ],
    )
    out = tmp_path / "runtime"
    extract([("example", archive)], out)
    assert (out / "bin/tesseract").read_bytes() == elf and (out / "lib/libtest.so.1").read_bytes() == elf
    assert (out / "lib/libtest.so.0").read_bytes() == elf
    assert (out / "legal/example-copyright.txt").read_text() == "license" and not (out / "bin/unrelated").exists()


@pytest.mark.parametrize(
    "name,link", [("../escape", None), ("usr/lib/libtest.so.1", "/outside"), ("usr/lib/libtest.so.1", "missing.so")]
)
def test_runtime_refuses_path_escape_and_unresolved_alias(tmp_path, name, link):
    archive = tmp_path / "package.deb"
    deb(archive, [("usr/bin/tesseract", b"\x7fELF", None), (name, b"bad", link)])
    with pytest.raises(ValueError):
        extract([("example", archive)], tmp_path / "runtime")
    assert not (tmp_path / "escape").exists()


def test_tsv_preserves_page_pixels_and_rejects_outside_word_boxes():
    header = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
    row = "5\t1\t1\t1\t1\t1\t10\t20\t30\t10\t95.5\tHello\n"
    page = parse_tsv(header + row, 3, 200, 100, "blocks")
    validate_output("ocr.document", {"pages": [page], "text": page["text"]})
    assert page["text"] == "Hello" and page["index"] == 3 and page["blocks"][0]["bbox"] == [10, 20, 30, 10]
    assert page["blocks"][0]["confidence"] == 0.955
    with pytest.raises(ValueError):
        parse_tsv(header + row, 3, 20, 100, "blocks")
    with pytest.raises(ValueError):
        parse_tsv(header + row.replace("95.5", "NaN"), 3, 200, 100, "blocks")


def test_catalog_tesseract_has_only_docker_cpu_and_two_pinned_languages():
    profile = next(p for p in load_catalog()["profiles"] if p["id"] == "tesseract-5-eng-rus")
    assert profile["placement"] == {"docker": {"cpu": True}} and profile["languages"] == ["en", "ru"]
    assert {c["role"] for c in profile["components"]} == {"eng", "rus"} and profile["engine"]["id"] == "tesseract"


def test_catalog_ready_ocr_requires_projector_only_for_llama(python_service, monkeypatch):
    service = python_service.service
    monkeypatch.setattr(
        service.local_ai,
        "model",
        lambda _: {"state": "ready", "hash_verified": True, "placement": "docker", "task_components": {}},
    )
    profiles = {p["id"]: p for p in service.local_ai.catalog()["profiles"]}
    assert profiles["tesseract-5-eng-rus"]["ready_tasks"] == ["ocr.document"]
    assert "ocr.document" not in profiles["glm-ocr"]["ready_tasks"]
    assert "vision.describe" not in profiles["qwen3.5-4b"]["ready_tasks"]
