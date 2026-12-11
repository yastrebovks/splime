"""Pinned native task adapters. Engine output never chooses an execution target."""

from dataclasses import dataclass
from pathlib import Path
import json
import math
import re
from typing import Protocol
from .runtime_placements import ResourceDemand
from .local_python.service import PythonFailure


class RuntimeAdapter(Protocol):
    engine: str

    def capabilities(self, host, docker): ...
    def artifacts(self, host, placement, accelerator): ...
    def estimate(self, profile, options, placement, accelerator): ...
    def start(self, profile, placement, accelerator, demand): ...


class NativeAdapter:
    mode = "one_shot"

    def capabilities(self, host, docker=None):
        return {
            "engine": self.engine,
            "version": self.version,
            "host": self.accelerators,
            "docker": ["cpu", "cuda"]
            if "cuda" in self.accelerators and docker and docker.get("nvidia_runtime")
            else ["cpu"],
        }

    def artifacts(self, host, placement, accelerator):
        return list(self.pins)

    def estimate(self, profile, options, placement, accelerator):
        weights = sum(c["bytes"] for c in profile["components"]) if self.engine == "llama.cpp" else profile["bytes"]
        workspace = max(512 << 20, weights // 2, profile.get("workspace_bytes", 0)) + (
            512 << 20 if self.engine == "llama.cpp" else 0
        )
        kv = (profile.get("kv_bytes_per_token") or 0) * 8192 if self.engine == "llama.cpp" else 0
        margin = 128 << 20
        memory = weights + workspace + kv + margin
        return ResourceDemand(
            unified_bytes=memory if accelerator == "metal" else 0,
            ram_bytes=0 if accelerator == "metal" else memory,
            vram_bytes=memory - margin if accelerator == "cuda" else 0,
            cpu_millicores=1000,
            tmp_bytes=max(64 << 20, profile.get("tmp_bytes", 0)),
            weights_bytes=weights,
            workspace_bytes=workspace,
            kv_bytes=kv,
            uncertainty_bytes=margin,
        )

    def start(self, profile, placement, accelerator, demand):
        return TaskRuntime(self, profile, placement, accelerator, demand)


@dataclass
class TaskRuntime:
    adapter: object
    profile: dict
    placement: object
    accelerator: str
    demand: ResourceDemand
    mode: str = "one_shot"

    def submit(self, job, progress):
        return self.placement.submit(self.adapter, job, progress)

    def cancel(self, job_id):
        return self.placement.cancel(job_id)

    def health(self):
        return self.placement.health()

    def stop(self):
        return self.placement.stop()


class WhisperAdapter(NativeAdapter):
    engine = "whisper.cpp"
    version = "v1.9.6"
    accelerators = ["metal", "cuda", "cpu"]
    pins = ()

    def command(self, binary, components, audio, output, options, accelerator, threads=1):
        command = [
            str(binary),
            "--model",
            str(components["weights"]),
            "--file",
            str(audio),
            "--output-json-full",
            "--output-file",
            str(output),
            "--language",
            options.get("language", "auto"),
            "--threads",
            str(threads),
            "--no-prints",
        ]
        if accelerator == "cpu":
            command.append("--no-gpu")
        if options.get("vad", True):
            command += ["--vad", "--vad-model", str(components["vad"])]
        if options.get("glossary"):
            command += ["--prompt", ", ".join(options["glossary"])]
        if options.get("timestamps") == "word":
            command += ["--max-len", "1", "--split-on-word"]
        return command

    def result(self, value, duration):
        segments = []
        text_parts = []
        for row in value.get("transcription", []):
            offsets = row.get("offsets", {})
            start = offsets.get("from", 0) / 1000
            end = offsets.get("to", 0) / 1000
            if not 0 <= start <= end <= duration + 0.5:
                raise PythonFailure("runtime_invalid_output", 422, "The transcription has invalid time ranges.")
            raw_text = row.get("text", "")
            if not raw_text.strip():
                continue
            segment = {"start": start, "end": end, "text": raw_text.strip()}
            text_parts.append(raw_text)
            words = []
            for token in row.get("tokens", []):
                raw = token.get("text", "")
                text = raw.strip()
                times = token.get("offsets", {})
                if text and not text.startswith("[_") and times.get("from", -1) >= 0:
                    begin = times["from"] / 1000
                    finish = max(times["from"], times.get("to", times["from"])) / 1000
                    # Whisper tokens are subwords. Leading whitespace establishes a
                    # word boundary; punctuation and continuation tokens attach.
                    if not words or raw[0].isspace():
                        words.append({"start": begin, "end": finish, "text": text})
                    else:
                        words[-1]["text"] += text
                        words[-1]["end"] = max(words[-1]["end"], finish)
            if words:
                segment["words"] = words
            segments.append(segment)
        return {
            "language": value.get("result", {}).get("language", "unknown"),
            "duration_s": duration,
            "text": "".join(text_parts).strip(),
            "segments": segments,
        }


class SherpaDiarizationAdapter(NativeAdapter):
    engine = "sherpa-onnx"
    version = "v2.0.3"
    accelerators = ["cpu"]
    pins = ()

    def command(self, binary, components, audio, output, options, accelerator, threads=1):
        command = [
            str(binary),
            "--print-args=false",
            "--segmentation.pyannote-model=" + str(components["segmentation"]),
            "--embedding.model=" + str(components["embedding"]),
            "--segmentation.num-threads=" + str(threads),
            "--embedding.num-threads=" + str(threads),
            "--segmentation.provider=" + accelerator,
            "--embedding.provider=" + accelerator,
        ]
        if options.get("speakers"):
            command += ["--clustering.num-clusters=" + str(options["speakers"])]
        command.append(str(audio))
        return command

    def result(self, value, duration):
        mapping = {}
        turns = []
        for match in re.finditer(
            r"^\s*([0-9]+(?:\.[0-9]+)?)\s*--\s*([0-9]+(?:\.[0-9]+)?)\s+(speaker_[0-9]+)\b", value, re.MULTILINE
        ):
            start, end = float(match[1]), float(match[2])
            if not 0 <= start <= end <= duration + 0.5:
                raise PythonFailure("runtime_invalid_output", 422, "Speaker time ranges exceed the audio duration.")
            speaker = mapping.setdefault(match[3], "S" + str(len(mapping) + 1))
            turns.append({"start": start, "end": end, "speaker": speaker})
        return {
            "duration_s": duration,
            "turns": turns,
            "speakers": [{"id": s, "label": "Speaker " + s[1:]} for s in mapping.values()],
        }


class SherpaASRAdapter(NativeAdapter):
    engine = "sherpa-onnx"
    version = "v2.0.3"
    accelerators = ["cpu"]
    pins = ()

    def command(self, binary, components, audio, output, options, accelerator, threads=1):
        return [
            str(binary),
            "--model-type=nemo_transducer",
            "--num-threads=" + str(threads),
            "--provider=" + accelerator,
            *["--" + role + "=" + str(components[role]) for role in ("encoder", "decoder", "joiner", "tokens")],
            str(audio),
        ]

    def result(self, value, duration, language="unknown"):
        try:
            row = json.loads(value)
        except (ValueError, TypeError):
            raise PythonFailure(
                "runtime_invalid_output", 422, "The speech runtime did not return valid JSON."
            ) from None
        if not isinstance(row, dict):
            raise PythonFailure("runtime_invalid_output", 422, "The speech runtime did not return an object.")
        text = row.get("text")
        tokens = row.get("tokens", [])
        times = row.get("timestamps", [])
        durations = row.get("durations", [])
        if (
            not isinstance(text, str)
            or len(text) > 32768
            or not all(isinstance(v, list) for v in (tokens, times, durations))
            or len(tokens) > 16384
            or len(tokens) != len(times)
            or durations
            and len(durations) != len(times)
        ):
            raise PythonFailure("runtime_invalid_output", 422, "The speech result has invalid text or token timing.")
        if any(type(t) not in (int, float) or not math.isfinite(t) for t in times + durations):
            raise PythonFailure("runtime_invalid_output", 422, "The speech result has invalid token ranges.")
        words = []
        last = 0
        for i, (token, start) in enumerate(zip(tokens, times)):
            end = start + durations[i] if durations else times[i + 1] if i + 1 < len(times) else duration
            if (
                not isinstance(token, str)
                or any(type(t) not in (int, float) or not math.isfinite(t) for t in (start, end))
                or not last <= start <= end <= duration + 0.5
            ):
                raise PythonFailure("runtime_invalid_output", 422, "The speech result has invalid token ranges.")
            end = min(end, duration)
            start = min(start, duration)
            last = start
            if not token.strip():
                continue
            if not words or token[0].isspace():
                words.append({"text": token.strip(), "start": start, "end": end})
            else:
                words[-1].update(text=words[-1]["text"] + token, end=end)
        segment = {
            "start": words[0]["start"] if words else 0,
            "end": words[-1]["end"] if words else duration,
            "text": text.strip(),
        }
        if words:
            segment["words"] = words
        return {
            "language": language,
            "duration_s": duration,
            "text": text.strip(),
            "segments": [segment] if text.strip() else [],
        }

    def chunked_result(self, chunks, duration, language="unknown"):
        if (
            not isinstance(chunks, list)
            or len(chunks) > 7200
            or type(duration) not in (int, float)
            or not math.isfinite(duration)
            or duration < 0
        ):
            raise PythonFailure("runtime_invalid_output", 422, "The speech chunk list is invalid.")
        segments = []
        texts = []
        last = 0
        for chunk in chunks:
            if (
                not isinstance(chunk, dict)
                or not {"native", "offset_s", "duration_s"} <= set(chunk)
                or any(
                    type(chunk[k]) not in (int, float) or not math.isfinite(chunk[k]) or chunk[k] < 0
                    for k in ("offset_s", "duration_s")
                )
            ):
                raise PythonFailure("runtime_invalid_output", 422, "The speech chunk ranges are invalid.")
            offset = chunk["offset_s"]
            length = chunk["duration_s"]
            if not last <= offset <= offset + length <= duration + 0.001:
                raise PythonFailure("runtime_invalid_output", 422, "Speech chunks exceed the input duration.")
            value = self.result(chunk["native"], length, language)
            last = offset + length
            for segment in value["segments"]:
                for part in [segment, *segment.get("words", [])]:
                    part.update(start=part["start"] + offset, end=part["end"] + offset)
            segments.extend(value["segments"])
            texts.append(value["text"])
        return {"language": language, "duration_s": duration, "text": " ".join(texts), "segments": segments}


class SherpaTTSAdapter(NativeAdapter):
    engine = "sherpa-onnx"
    version = "v2.0.3"
    accelerators = ["cpu"]
    pins = ()

    def command(self, binary, components, text, output, options, accelerator, threads=1):
        return [
            str(binary),
            "--num-threads=" + str(threads),
            "--provider=cpu",
            "--kokoro-model=" + str(components["weights"]),
            "--kokoro-voices=" + str(components["voices"]),
            "--kokoro-tokens=" + str(components["tokens"]),
            "--kokoro-lexicon="
            + str(components["lexicon_gb" if options.get("_voice_locale") == "en-GB" else "lexicon_us"]),
            "--sid=" + str(options["_speaker_id"]),
            "--speed=" + str(options.get("speed", 1)),
            "--output-filename=" + str(output),
            "--",
            text,
        ]


class ONNXTaskAdapter(NativeAdapter):
    engine = "onnxruntime"
    version = "1.32.0"
    accelerators = ["cpu"]
    pins = ()

    def estimate(self, profile, options, placement, accelerator):
        weights = sum(c["bytes"] for c in profile["components"])
        workspace = profile.get("workspace_bytes", 2 << 30)
        margin = 256 << 20
        return ResourceDemand(
            ram_bytes=weights + workspace + margin,
            cpu_millicores=1000,
            tmp_bytes=1 << 30,
            weights_bytes=weights,
            workspace_bytes=workspace,
            uncertainty_bytes=margin,
        )


class LlamaTaskAdapter(NativeAdapter):
    engine = "llama.cpp"
    version = "b12722"
    mode = "resident"
    accelerators = ["metal", "cuda", "vulkan", "cpu"]
    pins = ()


class ImageTaskAdapter(NativeAdapter):
    engine = "stable-diffusion.cpp"
    version = "master-1194-15f75a5"
    accelerators = ["metal", "cpu"]
    pins = ()

    def estimate(self, profile, options, placement, accelerator):
        weights = sum(c["bytes"] for c in profile["components"])
        pixels = options.get("width", 512) * options.get("height", 512)
        workspace = profile.get("workspace_bytes", 12 << 30) + max(0, pixels - 512 * 512) * 8192
        margin = 512 << 20
        memory = weights + workspace + margin
        return ResourceDemand(
            ram_bytes=memory if accelerator != "metal" else 0,
            unified_bytes=memory if accelerator == "metal" else 0,
            gpu_exclusive=accelerator == "metal",
            cpu_millicores=1000,
            tmp_bytes=profile.get("tmp_bytes", 1 << 30),
            weights_bytes=weights,
            workspace_bytes=workspace,
            uncertainty_bytes=margin,
        )


class TesseractAdapter(NativeAdapter):
    engine = "tesseract"
    version = "5.5.0-debian-13"
    accelerators = ["cpu"]
    pins = ()

    def capabilities(self, host, docker=None):
        return {"engine": self.engine, "version": self.version, "host": [], "docker": ["cpu"]}


ADAPTERS = {
    "llama.cpp": LlamaTaskAdapter(),
    "whisper.cpp": WhisperAdapter(),
    "sherpa-onnx": SherpaDiarizationAdapter(),
    "onnxruntime": ONNXTaskAdapter(),
    "stable-diffusion.cpp": ImageTaskAdapter(),
    "tesseract": TesseractAdapter(),
}


def task_adapter(profile, task):
    if profile["engine"]["id"] == "sherpa-onnx":
        if task == "asr.transcribe":
            return SherpaASRAdapter()
        if task == "tts.speak":
            return SherpaTTSAdapter()
    return ADAPTERS[profile["engine"]["id"]]


def task_binary(profile):
    engine = profile["engine"]["id"]
    if engine == "sherpa-onnx":
        return (
            "sherpa-onnx-offline-tts"
            if "tts.speak" in profile["tasks"]
            else "sherpa-onnx-offline"
            if "asr.transcribe" in profile["tasks"]
            else "sherpa-onnx-offline-speaker-diarization"
        )
    return {
        "llama.cpp": "llama-server",
        "whisper.cpp": "whisper-cli",
        "stable-diffusion.cpp": "sd-cli",
        "tesseract": "tesseract",
    }[engine]


def align_speakers(transcript, diarization):
    for segment in transcript["segments"]:
        overlaps = [
            (max(0, min(segment["end"], turn["end"]) - max(segment["start"], turn["start"])), -i, turn["speaker"])
            for i, turn in enumerate(diarization["turns"])
        ]
        if overlaps and max(overlaps)[0] > 0:
            segment["speaker"] = max(overlaps)[2]
    transcript["speakers"] = diarization["speakers"]
    return transcript


def ocr_page(index, markdown, output):
    """Paragraph blocks describe reading order, never invented layout boxes."""
    text = re.sub(r"^\s{0,3}#{1,6}\s+", "", markdown, flags=re.MULTILINE)
    text = re.sub(r"\[([^\]]+)\]\([^\n)]*\)", r"\1", text)
    text = re.sub(r"(\*\*|__|`)", "", text)
    result = {"index": index, "markdown": markdown, "text": text, "warnings": []}
    if output == "blocks":
        result["blocks"] = [
            {"type": "paragraph", "order": i + 1, "text": part.strip()}
            for i, part in enumerate(re.split(r"\n\s*\n", text))
            if part.strip()
        ]
    return result
