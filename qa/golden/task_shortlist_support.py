"""Real additional catalog profiles; exact placement stays part of every result."""

from support import Personal, operation, wait
from task_models_support import setup, upload, run, qualify, note
from task_api_support import approved


def three_pages():
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R 4 0 R 5 0 R] /Count 3 >>"]
    for i in range(3):
        objects.append(
            (
                "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 9 0 R >> >> /Contents "
                + str(i + 6)
                + " 0 R >>"
            ).encode()
        )
    for i in range(3):
        content = ("BT /F1 22 Tf 50 700 Td (Invoice 729314 - Page " + str(i + 1) + ") Tj ET").encode()
        objects.append(b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream")
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    data = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for i, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(str(i).encode() + b" 0 obj\n" + obj + b"\nendobj\n")
    xref = len(data)
    data.extend(("xref\n0 " + str(len(objects) + 1) + "\n0000000000 65535 f \n").encode())
    for offset in offsets[1:]:
        data.extend(f"{offset:010d} 00000 n \n".encode())
    data.extend(
        (
            "trailer\n<< /Size " + str(len(objects) + 1) + " /Root 1 0 R >>\nstartxref\n" + str(xref) + "\n%%EOF\n"
        ).encode()
    )
    return bytes(data)


def gp84():
    checks = {}
    with Personal() as app:
        for profile, task in [
            ("whisper-small", "asr.transcribe"),
            ("pyannote-3.0-wespeaker-resnet34", "audio.diarize"),
            ("gemma-4-e4b-it", "vision.describe"),
            ("birefnet-onnx", "image.remove_background"),
        ]:
            setup(app, profile, placement="host")
            checks[profile] = qualify(app, profile, task)
        profile = "tesseract-5-eng-rus"
        setup(app, profile, placement="docker")
        definitions = app.request("/local-ai/tasks")
        assert profile in next(t for t in definitions if t["id"] == "ocr.document")["ready_profiles"]
        checks[profile] = qualify(app, profile, "ocr.document")
        peak = checks[profile]["metrics"]["peak_memory_bytes"]
        assert type(peak) is int and peak > 0
        media = upload(app, "three-pages.pdf", three_pages())
        row = run(app, "ocr.document", profile, {"document": media["media_ref"]}, {"pages": "1-3", "output": "blocks"})
        assert row["completed_units"] == row["total_units"] == 3 and [p["index"] for p in row["result"]["pages"]] == [
            1,
            2,
            3,
        ]
        assert len(row["page_previews"]) == 3 and all(
            "729314" in p["text"] and p["blocks"] for p in row["result"]["pages"]
        )
        assert 0 < row["peak_memory_bytes"] <= row["hold"]["docker_memory_bytes"]
        from spl import SPLClient

        client = SPLClient(personal_home=app.home)
        handle = client.models.ocr(media["media_ref"], pages="2", output="text", profile=profile, wait=False)
        result = handle.result(timeout=120)
        assert result["pages"][0]["index"] == 2 and handle.current["end_confirmed"]
        app.setup()
        recipe = approved(app, "document-markdown", profile)
        result = app.run(recipe, {"document": media["media_ref"], "pages": "1-3"}, timeout=120)
        result = wait(lambda: app.task(result), lambda r: r.get("exit_confirmed"), seconds=120)
        assert result["state"] == "succeeded" and "729314" in result["result"]["markdown"], {
            "state": result["state"],
            "error": result.get("error"),
        }
        docker_pairs = check_docker_task_pairs(app)
        codecs = check_input_codecs(app)
        pdf_errors = check_pdf_errors(app)
        speech_auto = check_speech_auto(app)
        note(
            84,
            {
                "docker_pairs": docker_pairs,
                "input_codecs": codecs,
                "pdf_errors": pdf_errors,
                "speech_auto": speech_auto,
                "qualifications": checks,
                "ocr_pages": 3,
                "ocr_word_boxes": "PASS",
                "ocr_page_previews": "PASS",
                "sdk_wait_false": "PASS",
                "approved_document_function": "PASS",
                "peak_memory_bytes": row["peak_memory_bytes"],
                "end_confirmed": True,
                "native_linux_cuda": "NOT_RUN; Docker CPU on Mac is separate",
            },
        )


def check_speech_auto(app):
    for profile, placement in [
        ("whisper-base", "host"),
        ("gigaam-v3-e2e-int8", "docker"),
        ("kokoro-en-v1-int8", "host"),
        ("vosk-tts-ru-0.9-multi", "host"),
    ]:
        setup(app, profile, placement=placement)
    audio = upload(app, "jfk.wav")
    row = run(app, "asr.transcribe", "auto", {"audio": audio["media_ref"]}, {"language": "en"})
    assert row["profile_id"] == "whisper-base" and row["end_confirmed"]
    from spl import SPLClient

    client = SPLClient(personal_home=app.home)
    handle = client.models.speak(
        "Привет мир. Это проверка русского голоса.", language="ru", voice="female_0", wait=False
    )
    result = handle.result(timeout=120)
    assert (
        handle.current["profile_id"] == "vosk-tts-ru-0.9-multi"
        and result["duration_s"] > 0.2
        and handle.current["end_confirmed"]
    )
    return {
        "asr_english_auto": "whisper-base",
        "tts_russian_voice_auto": "vosk-tts-ru-0.9-multi",
        "scope": "Direct task/SDK Auto considers options before pinning; Function/Agent profiles remain pinned before their code starts",
        "end_confirmed": True,
    }


def check_input_codecs(app):
    checks = []
    for profile, placement in [("whisper-base", "host"), ("gigaam-v3-e2e-int8", "docker")]:
        setup(app, profile, placement=placement)
        for suffix, expected in [("ogg", "audio/ogg"), ("webm", "video/webm"), ("mp4", "video/mp4")]:
            media = upload(app, "vosk-ru-0." + suffix)
            assert media["media_type"] == expected
            row = run(app, "asr.transcribe", profile, {"audio": media["media_ref"]}, {"language": "ru"})
            assert row["result"]["text"].strip() and 4 < row["result"]["duration_s"] < 7
            assert row["placement"] == placement and row["end_confirmed"]
            checks.append({"profile": profile, "placement": placement, "input": suffix, "end_confirmed": True})
    return checks


def check_pdf_errors(app):
    results = []
    for profile, placement in [("glm-ocr", "host"), ("tesseract-5-eng-rus", "docker")]:
        setup(app, profile, placement=placement)
        for name, code in [("encrypted.pdf", "task_pdf_encrypted"), ("corrupt.pdf", "task_pdf_corrupt")]:
            ref = upload(app, name)["media_ref"]
            row = app.request(
                "/task-models/run",
                {"task": "ocr.document", "profile": profile, "input": {"document": ref}, "options": {}},
            )
            row = wait(lambda: app.request("/task-models/" + row["id"]), lambda t: t["end_confirmed"], seconds=60)
            assert row["state"] == "failed" and row["error_code"] == code and not row.get("result"), {
                "state": row["state"],
                "error_code": row["error_code"],
            }
            assert "PDF" in row["error"] and row["placement"] == placement
            results.append({"placement": placement, "error": code, "end_confirmed": True})
    return results


def check_docker_task_pairs(app):
    checks = {}
    for profile, task in [
        ("parakeet-tdt-0.6b-v3-int8", "asr.transcribe"),
        ("pyannote-3.0-campplus", "audio.diarize"),
        ("kokoro-en-v1-int8", "tts.speak"),
        ("vosk-tts-ru-0.9-multi", "tts.speak"),
        ("qwen3.5-4b", "vision.describe"),
    ]:
        setup(app, profile, placement="docker")
        checks[profile] = qualify(app, profile, task)
    return checks
