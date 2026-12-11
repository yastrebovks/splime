"""Image decoding, fixed native inference and metadata-free PNG in its placement."""

from pathlib import Path
import signal
import subprocess

if __package__:
    from .task_media_worker import write, opaque_image
else:
    from task_media_worker import write, opaque_image


def run(job):
    from PIL import Image, ImageOps, ImageStat, ImageChops

    Image.MAX_IMAGE_PIXELS = 16777216
    out = Path(job["output_directory"])
    kind = job["task"]
    source = None
    mask = None

    def opened(ref, maximum):
        path = job["paths"][ref]
        with Image.open(path) as im:
            if im.width * im.height > maximum or getattr(im, "n_frames", 1) != 1:
                raise ValueError("task_input_too_large")
            im.load()
            return ImageOps.exif_transpose(im).convert("RGBA")

    if kind != "image.generate":
        source = opened(job["input"]["image"], job["settings"]["max_input_pixels"])
        width, height = source.size
        if kind == "image.edit" and (
            min(width, height) < 256 or max(width, height) > 1024 or width % 64 or height % 64
        ):
            raise ValueError("task_unsupported_input")
        scale = job["options"].get("scale", 4) if kind == "image.upscale" else 1
        if width * height * scale * scale > job["max_total_pixels"]:
            raise ValueError("task_limit_exceeded")
        opaque_image(source).save(out / "source.png")
        if kind == "image.edit":
            if job["input"].get("mask"):
                # White permits editing; black protects the exact original.
                # This is explicit compositing around reference-image editing,
                # not an advertised native inpainting checkpoint.
                supplied = opened(job["input"]["mask"], job["settings"]["max_input_pixels"])
                mask = (
                    ImageOps.invert(supplied.getchannel("A"))
                    if job.get("mask_mode") == "transparent"
                    else supplied.convert("L")
                )
                if mask.size != source.size:
                    raise ValueError("task_unsupported_input")
            for i, ref in enumerate(job["input"].get("references", [])):
                opaque_image(opened(ref, job["settings"]["max_input_pixels"])).save(
                    out / ("reference-" + str(i) + ".png")
                )
    else:
        width, height = job["options"]["width"], job["options"]["height"]
    if kind != "image.upscale":
        (out / "prompt.txt").write_text(job["input"]["prompt"], encoding="utf-8")
        if job["input"].get("negative_prompt"):
            (out / "negative-prompt.txt").write_text(job["input"]["negative_prompt"], encoding="utf-8")
    results = []
    for i, command in enumerate(job["commands"]):
        # Native logs may contain local paths/prompts. They remain private task
        # files and never become the user result or controller service log.
        with (out / ("engine-" + str(i) + ".log")).open("wb") as log:
            completed = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                close_fds=True,
                timeout=1800,
                check=False,
            )
        if completed.returncode:
            raise ValueError(
                "runtime_killed" if completed.returncode == -signal.SIGKILL else "runtime_model_incompatible"
            )
        path = out / ("native-" + str(i) + ".png")
        if not path.is_file() or path.stat().st_size > 256 << 20:
            raise ValueError("runtime_invalid_output")
        with Image.open(path) as im:
            expected = (width * 4, height * 4) if kind == "image.upscale" else (width, height)
            if im.size != expected:
                raise ValueError("runtime_invalid_output")
            im.load()
            image = im.convert("RGBA")
        if kind == "image.upscale":
            if job["options"].get("scale", 4) == 2:
                image = image.resize((width * 2, height * 2), Image.Resampling.LANCZOS)
            # Preserve source transparency even if a native conversion drops it.
            image.putalpha(source.getchannel("A").resize(image.size, Image.Resampling.BILINEAR))
        elif kind == "image.edit":
            strength = job["options"].get("strength", 1)
            if strength < 1:
                image = Image.blend(source, image, strength)
            if mask is not None:
                image = Image.composite(image, source, mask)
        # New image object excludes engine text chunks, source EXIF and paths.
        clean = Image.new("RGBA", image.size)
        clean.paste(image)
        target = out / ("image-" + str(i) + ".png")
        clean.save(target, format="PNG")
        changed = 0
        if source is not None and kind == "image.edit":
            diff = ImageChops.difference(source.convert("RGB"), clean.convert("RGB")).convert("L")
            changed = clean.width * clean.height - diff.histogram()[0]
        alpha = clean.getchannel("A").getextrema()
        checks = {
            "luminance_stddev": ImageStat.Stat(clean.convert("L")).stddev[0],
            "changed_pixels": changed,
            "alpha_min": alpha[0],
            "alpha_max": alpha[1],
        }
        results.append({"path": str(target), "width": clean.width, "height": clean.height, "checks": checks})
        write(job["progress_path"], {"images": results, "completed_units": i + 1, "total_units": len(job["commands"])})
    return {"images": results}
