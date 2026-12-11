"""Offline decoder and inference driver inside the selected container."""

import json
from pathlib import Path
import subprocess
import signal
import sys

sys.path.insert(0, str(Path(__file__).parent))
from task_media_worker import audio, audio_chunks, images, write, PageRangeError
from task_speech_text import SpeechRuntimeError


def bounded_json(path):
    path = Path(path)
    if path.stat().st_size > 8 << 20:
        raise ValueError("runtime_invalid_output")
    return json.loads(path.read_text())


def main():
    spec = json.loads(Path(sys.argv[1]).read_text())
    out = Path("/outputs")
    options = spec["options"]
    components = spec["components"]
    try:
        if spec["task"] in {"tts.speak", "image.remove_background", "image.generate", "image.edit", "image.upscale"}:
            from task_data_worker import run

            result = run(spec["data_job"])
        elif spec["task"] in {"asr.transcribe", "audio.diarize"}:
            prepared = audio(
                spec["inputs"][0]["path"], out / "audio.wav", spec.get("limits", {}).get("max_audio_seconds", 7200)
            )
            chunked = bool(spec.get("chunk_seconds"))
            chunks = (
                audio_chunks(prepared["path"], out, spec["chunk_seconds"]) if chunked else [{**prepared, "offset_s": 0}]
            )
            values = []
            for i, chunk in enumerate(chunks):
                command = [part.replace("{audio}", chunk["path"]) for part in spec["command"]]
                text = out / "native-output.txt"
                with text.open("wb") as stdout:
                    completed = subprocess.run(
                        command,
                        stdin=subprocess.DEVNULL,
                        stdout=stdout,
                        stderr=subprocess.DEVNULL,
                        close_fds=True,
                        timeout=7000,
                        check=False,
                    )
                if completed.returncode:
                    # A child SIGKILL does not establish an OOM cause. Only the
                    # exact container owner's OOMKilled receipt can establish it.
                    raise ValueError(
                        "runtime_killed" if completed.returncode == -signal.SIGKILL else "runtime_unavailable"
                    )
                if text.stat().st_size > 8 << 20:
                    raise ValueError("runtime_invalid_output")
                native = (
                    bounded_json(out / "native-result.json") if spec["engine"] == "whisper.cpp" else text.read_text()
                )
                values.append({"native": native, "duration_s": chunk["duration_s"], "offset_s": chunk["offset_s"]})
                if chunked:
                    # Atomically publish complete chunks only. The parent
                    # validates them before exposing partial text; END remains
                    # exclusively the container owner's responsibility.
                    write(
                        out / "speech-partial.json",
                        {"native_chunks": values, "duration_s": prepared["duration_s"], "total_units": len(chunks)},
                    )
                write(
                    out / "progress.json",
                    {
                        "phase": "Transcribing " + str(i + 1) + "/" + str(len(chunks)),
                        "total_units": len(chunks),
                        "usage": {"audio_seconds": chunk["offset_s"] + chunk["duration_s"]},
                    },
                )
            result = (
                {"native_chunks": values, "duration_s": prepared["duration_s"]}
                if chunked
                else {"native": values[0]["native"], "duration_s": prepared["duration_s"]}
            )
        else:
            pages = []
            for index, value in enumerate(spec["inputs"]):
                target = out / ("prepared-" + str(index))
                target.mkdir(exist_ok=True)
                decoded = images(
                    value["path"],
                    target,
                    value["media_type"],
                    options,
                    4194304,
                    spec.get("limits", {}).get("max_pages", 1000),
                )
                if decoded.get("document_pages") is not None:
                    write(out / "document.json", {"page_count": decoded["document_pages"]})
                prepared = decoded["pages"]
                for page in prepared:
                    page["media_ref"] = value["media_ref"]
                pages += prepared
            if spec.get("engine") == "tesseract":
                from task_tesseract_worker import run

                result = run(spec, pages, out)
            elif spec.get("prepare_only"):
                result = {"pages": pages}
            else:
                raise ValueError("runtime_unavailable")
        progress_path = out / "progress.json"
        usage = bounded_json(progress_path).get("usage", {}) if progress_path.is_file() else {}
        metrics = {}
        if spec["engine"] == "tesseract":
            peak = Path("/sys/fs/cgroup/memory.peak")
            if peak.is_file():
                metrics = {"memory_peak_bytes": int(peak.read_text().strip())}
        write(out / "result.json", {"ok": True, "result": result, "usage": usage, "metrics": metrics})
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.TimeoutExpired) as error:
        code = (
            str(error)
            if isinstance(error, ValueError)
            and str(error)
            in {
                "task_limit_exceeded",
                "task_input_too_large",
                "runtime_invalid_output",
                "runtime_killed",
                "task_audio_needs_pauses",
                "task_pdf_encrypted",
                "task_pdf_corrupt",
                "task_pages_exceeded",
            }
            else "runtime_unavailable"
        )
        write(
            out / "error.json",
            {
                "ok": False,
                "error_code": code,
                **({"page_count": error.page_count} if isinstance(error, PageRangeError) else {}),
                **({"diagnostic": error.diagnostic} if isinstance(error, SpeechRuntimeError) else {}),
            },
        )
        raise SystemExit(1)


if __name__ == "__main__":
    main()
