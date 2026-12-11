"""Pinned one-shot image plans. Prompts cannot load files or change the runtime."""

import secrets
from .local_python.service import PythonFailure

TASKS = {"image.generate", "image.edit", "image.upscale"}


def settings(task, value, profile, media=(), limits=None):
    limits = limits or {}
    options = dict(value.get("options", {}))
    spec = profile["tasks"][task]
    if task != "image.upscale":
        prompt = value["input"]["prompt"]
        if not prompt.strip() or len(prompt) + len(value["input"].get("negative_prompt", "")) > limits.get(
            "max_characters", 32768
        ):
            raise PythonFailure("task_unsupported_input", 422, "Enter an image instruction within the text allowance.")
        # The pinned engine interprets LoRA tags as file requests. They are not
        # part of the task prompt contract; weights come only from the profile.
        if "<lora:" in prompt.casefold() or "<embedding:" in prompt.casefold():
            raise PythonFailure(
                "task_unsupported_input", 422, "Remove model-loading directives. Choose model files in Models instead."
            )
        if value["input"].get("negative_prompt", "").strip() and not spec.get("negative_prompt", False):
            raise PythonFailure(
                "task_unsupported_input", 422, "This distilled profile does not support a negative prompt."
            )
        if options.get("seed") is None:
            options["seed"] = secrets.randbelow(2147483647)
        options["steps"] = options.get("steps") or spec["default_steps"]
        if options["steps"] > spec["max_steps"]:
            raise PythonFailure("task_input_too_large", 422, "Reduce the step count to this profile’s limit.")
        negative = value["input"].get("negative_prompt", "")
        if "<lora:" in negative.casefold() or "<embedding:" in negative.casefold():
            raise PythonFailure(
                "task_unsupported_input", 422, "Remove model-loading directives from the negative prompt."
            )
    if task == "image.generate":
        options.setdefault("width", 512)
        options.setdefault("height", 512)
        options.setdefault("count", 1)
        width, height = options["width"], options["height"]
        if any(n < 256 or n > 1024 or n % 64 for n in (width, height)):
            raise PythonFailure(
                "task_unsupported_input", 422, "Choose image dimensions from 256 to 1024, in multiples of 64."
            )
        if options.get("guidance") is None:
            options["guidance"] = spec.get("default_guidance", 1)
        low, high = spec.get("guidance_range", [1, 1])
        if not low <= options["guidance"] <= high:
            raise PythonFailure(
                "task_unsupported_input",
                422,
                "Choose guidance within this profile’s supported range: " + str(low) + "–" + str(high) + ".",
            )
        output_pixels = width * height * options["count"]
        if options["count"] > limits.get("max_images", 4):
            raise PythonFailure("task_limit_exceeded", 429, "The image variants exceed this task access allowance.")
    else:
        if task == "image.edit" and len(value["input"].get("references", [])) > spec["max_references"]:
            raise PythonFailure(
                "task_input_too_large", 422, "Choose at most " + str(spec["max_references"]) + " reference images."
            )
        images = {m["media_ref"]: m for m in media}
        source = images.get(value["input"]["image"])
        if source and source.get("width") and source.get("height"):
            width, height = source["width"], source["height"]
            if width * height > spec["max_input_pixels"]:
                raise PythonFailure(
                    "task_input_too_large", 413, "Choose an image within this profile’s input pixel limit."
                )
            if task == "image.edit":
                if width < 256 or height < 256 or width > 1024 or height > 1024 or width % 64 or height % 64:
                    raise PythonFailure(
                        "task_unsupported_input",
                        422,
                        "For this editing profile, choose dimensions from 256 to 1024 in multiples of 64.",
                    )
                mask = images.get(value["input"].get("mask"))
                if mask and mask.get("width") and (mask["width"], mask["height"]) != (width, height):
                    raise PythonFailure(
                        "task_unsupported_input", 422, "The edit mask must have the same dimensions as the input image."
                    )
                if len(value["input"].get("references", [])) > spec["max_references"]:
                    raise PythonFailure(
                        "task_input_too_large",
                        422,
                        "Choose at most " + str(spec["max_references"]) + " reference images.",
                    )
            output_pixels = width * height * (options.get("scale", 4) ** 2 if task == "image.upscale" else 1)
        else:
            output_pixels = spec.get("max_output_pixels", 16777216)
        if task == "image.upscale":
            options.setdefault("scale", 4)
        elif options.get("strength") is None:
            options["strength"] = 1
    if output_pixels > limits.get("max_pixels", 1_000_000_000):
        raise PythonFailure("task_limit_exceeded", 429, "The generated pixels exceed this task access allowance.")
    return options


def disk_reservation(row, profile):
    task = row["task"]
    o = row["options"]
    if task == "image.generate":
        pixels = o.get("width", 512) * o.get("height", 512) * o.get("count", 1)
    else:
        m = row["input_media"][0] if row.get("input_media") else {}
        pixels = (
            (m.get("width") or 4096)
            * (m.get("height") or 4096)
            * (o.get("scale", 4) ** 2 if task == "image.upscale" else 1)
        )
    return pixels * 24 + (64 << 20)


def job(row, profile, components, paths, binary, out):
    from pathlib import Path

    out = Path(out)
    task = row["task"]
    o = row["options"]
    spec = profile["tasks"][task]
    refs = {m["media_ref"]: path for m, path in zip(row["input_media"], paths)}
    count = o.get("count", 1) if task == "image.generate" else 1
    commands = []
    for i in range(count):
        target = out / ("native-" + str(i) + ".png")
        backend = "MTL0" if row["accelerator"] == "metal" else "CPU"
        command = [str(binary), "--backend", backend, "--auto-fit", "off", "--threads", "1", "-o", str(target)]
        if task == "image.upscale":
            command += [
                "-M",
                "upscale",
                "--upscale-model",
                components["weights"],
                "--upscale-repeats",
                "1",
                "--upscale-tile-size",
                "128",
                "--init-img",
                str(out / "source.png"),
            ]
        else:
            command += [
                "--diffusion-model",
                components["weights"],
                "--llm",
                components["encoder"],
                "--vae",
                components["vae"],
                "--params-backend",
                "CPU",
                "--vae-tiling",
                "--vae-tile-size",
                "128x128",
                "--cfg-scale",
                str(o.get("guidance", spec.get("default_guidance", 1))),
                "--sampling-method",
                "euler",
                "--scheduler",
                spec["scheduler"],
                "--steps",
                str(o["steps"]),
                "--seed",
                str((o["seed"] + i) % 9223372036854775807),
                "--prompt-file",
                str(out / "prompt.txt"),
            ]
            if components.get("encoder_vision") and task == "image.edit":
                command += ["--llm_vision", components["encoder_vision"]]
            if spec.get("flow_shift") is not None:
                command += ["--flow-shift", str(spec["flow_shift"])]
            if spec.get("model_args"):
                command += ["--model-args", spec["model_args"]]
            if row["input"].get("negative_prompt"):
                command += ["--negative-prompt-file", str(out / "negative-prompt.txt")]
            if task == "image.generate":
                command += ["--width", str(o["width"]), "--height", str(o["height"])]
            else:
                command += ["--ref-image", str(out / "source.png")]
                for j, _ in enumerate(row["input"].get("references", [])):
                    command += ["--ref-image", str(out / ("reference-" + str(j) + ".png"))]
        commands.append(command)
    return {
        "task": task,
        "commands": commands,
        "output_directory": str(out),
        "progress_path": str(out / "progress.json"),
        "result_path": str(out / "result.json"),
        "input": row["input"],
        "paths": refs,
        "options": o,
        "settings": spec,
        "mask_mode": "transparent" if row.get("source") == "Model API" else "white",
        "max_total_pixels": row.get("limits", {}).get("max_pixels", 1_000_000_000),
    }


def checkpoint(manager, entity, *, final=False):
    import json
    from pathlib import Path
    from .task_data import output_path
    from .task_contracts import validate_output

    row = manager._read(entity)
    out = manager.root / entity / "outputs"
    path = out / "progress.json"
    if not path.is_file():
        return None
    if path.stat().st_size > 65536:
        raise PythonFailure("runtime_invalid_output", 422, "Image progress exceeds its bound.")
    value = json.loads(path.read_text())
    items = value["images"]
    total = row["options"].get("count", 1) if row["task"] == "image.generate" else 1
    saved = list(row.get("output_fragments", []))
    refs = list(row.get("output_media", []))
    if (
        not isinstance(items, list)
        or not len(saved) <= len(items) <= total
        or value.get("completed_units") != len(items)
        or value.get("total_units") != total
    ):
        raise PythonFailure("runtime_invalid_output", 422, "Image progress has invalid counters.")
    for item in items[len(saved) :]:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            raise PythonFailure("runtime_invalid_output", 422, "The image result is invalid.")
        generated = Path(item["path"])
        if row["placement"] == "docker":
            try:
                generated = out / generated.relative_to("/outputs")
            except ValueError:
                raise PythonFailure("runtime_invalid_output", 422, "The image is outside its output mount.") from None
        ref = manager.service.media.ingest_output(output_path(generated, out), ("task", entity))
        obj = manager.service.media.resolve(ref, ("task", entity))
        if obj["media_type"] != "image/png" or (obj["width"], obj["height"]) != (item.get("width"), item.get("height")):
            raise PythonFailure("runtime_invalid_output", 422, "The PNG header does not match the image result.")
        descriptor = {"media": ref, "width": obj["width"], "height": obj["height"]}
        if row["task"] != "image.upscale":
            descriptor["seed"] = (row["options"]["seed"] + len(saved)) % 9223372036854775807
        refs.append(ref)
        saved.append(descriptor)
    result = {"image": saved[0]} if row["task"] == "image.upscale" and saved else {"images": saved}
    if saved:
        validate_output(row["task"], result)
    checks = [i.get("checks") for i in items]
    if any(
        not isinstance(c, dict)
        or set(c) != {"luminance_stddev", "changed_pixels", "alpha_min", "alpha_max"}
        or type(c["luminance_stddev"]) not in (int, float)
        or not 0 <= c["luminance_stddev"] <= 255
        or type(c["changed_pixels"]) is not int
        or not 0 <= c["changed_pixels"] <= 16777216
        or any(type(c[k]) is not int or not 0 <= c[k] <= 255 for k in ("alpha_min", "alpha_max"))
        for c in checks
    ):
        raise PythonFailure("runtime_invalid_output", 422, "The generated image checks are invalid.")
    manager._update(
        entity,
        output_fragments=saved,
        output_media=refs,
        output_checks=checks,
        completed_units=len(saved),
        total_units=total,
        usage={"images": len(saved), "pixels": sum(i["width"] * i["height"] for i in saved)},
        phase="Completed images " + str(len(saved)) + "/" + str(total),
        result=result if final and saved else row.get("result"),
    )
    return result if final and saved else None
