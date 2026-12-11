"""Locked CPU ONNX task driver; only the selected runtime imports these libraries."""

import json
from pathlib import Path
import sys
import wave
import math

if not __package__:
    sys.path.insert(0, str(Path(__file__).parent))
    from task_media_worker import opaque_image
else:
    from .task_media_worker import opaque_image


def write(path, value):
    target = Path(path)
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False))
    temporary.replace(target)


def session(path, *, low_memory=False):
    import onnxruntime as ort

    ort.disable_telemetry_events()
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    if low_memory:
        options.enable_cpu_mem_arena = False
        options.enable_mem_pattern = False
    value = ort.InferenceSession(str(path), sess_options=options, providers=["CPUExecutionProvider"])
    value.disable_fallback()
    if value.get_providers() != ["CPUExecutionProvider"]:
        raise ValueError("runtime_provider_changed")
    return value


class VoskModel:
    """The local-only subset of the pinned Apache Vosk Model initializer."""

    def __init__(self, components):
        from tokenizers.implementations import BertWordPieceTokenizer

        config = Path(components["config"])
        if config.stat().st_size > 65536:
            raise ValueError("runtime_invalid_output")
        self.config = json.loads(config.read_text())
        if self.config.get("model_type") != "multistream_v1":
            raise ValueError("runtime_model_incompatible")
        self.onnx = session(components["weights"])
        self.bert_onnx = session(components["bert"])
        self.tokenizer = BertWordPieceTokenizer(vocab=components["vocab"], unk_token="[UNK]", lowercase=True)
        self.dic = {}
        probabilities = {}
        with Path(components["dictionary"]).open(encoding="utf-8") as stream:
            for line in stream:
                if len(line) > 8192:
                    raise ValueError("runtime_model_incompatible")
                parts = line.split(maxsplit=2)
                if len(parts) != 3:
                    raise ValueError("runtime_model_incompatible")
                word, probability, phones = parts
                probability = float(probability)
                if not math.isfinite(probability):
                    raise ValueError("runtime_model_incompatible")
                if probability > probabilities.get(word, -1):
                    self.dic[word] = phones
                    probabilities[word] = probability


def speak(job):
    import numpy as np

    if __package__:
        from .task_vosk.synth import Synth
        from .task_speech_text import SpeechRuntimeError
    else:
        from task_vosk.synth import Synth
        from task_speech_text import SpeechRuntimeError
    model = VoskModel(job["components"])
    voice = job["voice"]
    speed = job["speed"]
    if type(voice) is not int or not 0 <= voice < model.config["num_speakers"] or not 0.5 <= speed <= 2:
        raise ValueError("task_unsupported_input")
    synth = Synth(model)
    result = []
    for i, text in enumerate(job["fragments"]):
        if not isinstance(text, str) or not text.strip() or len(text) > 500:
            raise ValueError("task_input_too_large")
        try:
            audio = synth.synth_audio(text, speaker_id=voice, speech_rate=speed)
        except (OSError, ValueError, RuntimeError, KeyError, IndexError) as error:
            raise SpeechRuntimeError(i, len(job["fragments"]), len(text), error) from None
        if audio.ndim != 1 or not 0 < audio.size <= 22050 * 180 or not np.isfinite(audio).all():
            raise ValueError("runtime_invalid_output")
        target = Path(job["output_directory"]) / ("speech-" + str(i) + ".wav")
        with wave.open(str(target), "wb") as out:
            out.setparams((1, 2, 22050, 0, "NONE", "not compressed"))
            out.writeframes(audio.astype("<i2").tobytes())
        result.append({"path": str(target), "duration_s": audio.size / 22050})
        write(job["progress_path"], {"completed_units": i + 1, "total_units": len(job["fragments"]), "audio": result})
    return {"audio": result}


def remove_background(job):
    import numpy as np
    from PIL import Image, ImageOps

    total = 0
    for source in job["images"]:
        with Image.open(source) as image:
            pixels = image.width * image.height
            total += pixels
            if pixels > job["max_pixels"] or total > job.get("max_total_pixels", 1_000_000_000):
                raise ValueError("task_input_too_large")
    model = session(job["components"]["weights"], low_memory=True)
    input_name = model.get_inputs()[0].name
    results = []
    for i, source in enumerate(job["images"]):
        with Image.open(source) as image:
            if image.width * image.height > job["max_pixels"]:
                raise ValueError("task_input_too_large")
            image = ImageOps.exif_transpose(image).convert("RGBA")
            size = image.size
            pixels = (
                np.asarray(opaque_image(image).resize((1024, 1024), Image.Resampling.BILINEAR), dtype=np.float32) / 255
            )
            normalized = (
                (pixels - np.array([0.485, 0.456, 0.406], dtype=np.float32))
                / np.array([0.229, 0.224, 0.225], dtype=np.float32)
            ).transpose(2, 0, 1)[None]
            values = model.run(None, {input_name: normalized})[-1]
            if values.shape != (1, 1, 1024, 1024) or not np.isfinite(values).all():
                raise ValueError("runtime_invalid_output")
            # The pinned conversion returns logits. Clip only for stable sigmoid.
            probability = 1 / (1 + np.exp(-np.clip(values[0, 0], -80, 80)))
            mask = Image.fromarray(np.rint(probability * 255).astype("uint8")).resize(size, Image.Resampling.BILINEAR)
            original_alpha = np.asarray(image.getchannel("A"), dtype=np.float32)
            alpha = original_alpha * np.asarray(mask, dtype=np.float32) / 255
            image.putalpha(Image.fromarray(np.rint(alpha).astype("uint8")))
            out = Path(job["output_directory"])
            target = out / ("foreground-" + str(i) + ".png")
            mask_path = out / ("mask-" + str(i) + ".png")
            image.save(target, "PNG")
            mask.save(mask_path, "PNG")
            with Image.open(target) as saved:
                final_alpha = np.asarray(saved.getchannel("A"))
                mask_values = np.asarray(mask)
                checks = {
                    "alpha_min": int(final_alpha.min()),
                    "alpha_max": int(final_alpha.max()),
                    "mask_min": int(mask_values.min()),
                    "mask_max": int(mask_values.max()),
                    "removed_pixels": int(np.count_nonzero((original_alpha > 128) & (final_alpha < 128))),
                    "foreground_pixels": int(np.count_nonzero(mask_values > 128)),
                    "existing_transparency_preserved": bool(np.all(final_alpha <= original_alpha)),
                    "rgba_png": saved.mode == "RGBA" and saved.format == "PNG",
                }
            results.append(
                {"image": str(target), "mask": str(mask_path), "width": size[0], "height": size[1], "checks": checks}
            )
        write(job["progress_path"], {"completed_units": i + 1, "total_units": len(job["images"]), "images": results})
    return {"images": results}


def main():
    job = json.loads(Path(sys.argv[1]).read_text())
    out = Path(job["output_directory"])
    out.mkdir(exist_ok=True, parents=True)
    try:
        if job["task"] == "tts.speak":
            result = speak(job)
        elif job["task"] == "image.remove_background":
            result = remove_background(job)
        else:
            raise ValueError("task_unsupported_input")
        write(job["result_path"], {"ok": True, "result": result})
    except (OSError, ValueError, RuntimeError, KeyError) as error:
        code = (
            str(error)
            if str(error)
            in {
                "task_unsupported_input",
                "task_input_too_large",
                "runtime_invalid_output",
                "runtime_provider_changed",
                "runtime_model_incompatible",
            }
            else "runtime_unavailable"
        )
        write(job["result_path"], {"ok": False, "error_code": code})
        raise SystemExit(1)


if __name__ == "__main__":
    main()
