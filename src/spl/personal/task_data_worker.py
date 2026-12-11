"""One-shot data task driver, run only in the selected locked placement."""

import json
from pathlib import Path
import signal
import subprocess
import sys
import wave

if __package__:
    from .task_media_worker import write
    from .task_speech_text import SpeechRuntimeError
else:
    sys.path.insert(0, str(Path(__file__).parent))
    from task_media_worker import write
    from task_speech_text import SpeechRuntimeError


def run(job):
    if job["task"] in {"image.generate", "image.edit", "image.upscale"}:
        if __package__:
            from .task_image_worker import run as images_run
        else:
            from task_image_worker import run as images_run
        return images_run(job)
    if job["task"] == "tts.speak" and job["engine"] == "sherpa-onnx":
        clips = []
        out = Path(job["output_directory"])
        for i, command in enumerate(job["commands"]):
            completed = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                timeout=600,
                check=False,
            )
            if completed.returncode:
                raise ValueError("runtime_killed" if completed.returncode == -signal.SIGKILL else "runtime_unavailable")
            target = out / ("speech-" + str(i) + ".wav")
            with wave.open(str(target), "rb") as audio:
                if (
                    audio.getnchannels() != 1
                    or audio.getsampwidth() != 2
                    or not 8000 <= audio.getframerate() <= 48000
                    or audio.getcomptype() != "NONE"
                ):
                    raise ValueError("runtime_invalid_output")
                duration = audio.getnframes() / audio.getframerate()
            clips.append({"path": str(target), "duration_s": duration})
            write(job["progress_path"], {"completed_units": i + 1, "total_units": len(job["commands"]), "audio": clips})
        return {"audio": clips}
    if __package__:
        from .task_onnx_worker import speak, remove_background
    else:
        from task_onnx_worker import speak, remove_background
    if job["task"] == "tts.speak":
        return speak(job)
    if job["task"] == "image.remove_background":
        return remove_background(job)
    raise ValueError("task_unsupported_input")


def main():
    job = json.loads(Path(sys.argv[1]).read_text())
    Path(job["output_directory"]).mkdir(exist_ok=True, parents=True)
    try:
        write(job["result_path"], {"ok": True, "result": run(job)})
    except (OSError, ValueError, RuntimeError, KeyError, wave.Error, EOFError, subprocess.TimeoutExpired) as error:
        code = (
            str(error)
            if str(error)
            in {
                "task_limit_exceeded",
                "task_unsupported_input",
                "task_input_too_large",
                "runtime_invalid_output",
                "runtime_killed",
                "runtime_provider_changed",
                "runtime_model_incompatible",
            }
            else "runtime_unavailable"
        )
        write(
            job["result_path"],
            {
                "ok": False,
                "error_code": code,
                **({"diagnostic": error.diagnostic} if isinstance(error, SpeechRuntimeError) else {}),
            },
        )
        raise SystemExit(1)


if __name__ == "__main__":
    main()
