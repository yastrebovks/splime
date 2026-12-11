from pathlib import Path
import json
import stat
import subprocess
import zipfile
import pytest
from spl.personal.task_catalog import load_catalog
from spl.personal.task_images import settings, job
from spl.personal.task_setup import unpack
from spl.personal.local_python.service import PythonFailure
from spl.personal.model_catalog import ModelError


def profile(id="flux2-klein-4b-q4"):
    return next(p for p in load_catalog()["profiles"] if p["id"] == id)


def test_image_request_refuses_loader_directives_and_untrained_guidance():
    p = profile()
    for value in (
        {"input": {"prompt": "<lora:/private/model:1>"}},
        {"input": {"prompt": "red bird", "negative_prompt": "low quality"}},
        {"input": {"prompt": "red bird"}, "options": {"guidance": 7}},
        {"input": {"prompt": "red bird"}, "options": {"width": 300}},
    ):
        with pytest.raises(PythonFailure) as error:
            settings("image.generate", value, p)
        assert error.value.code == "task_unsupported_input"
    with pytest.raises(PythonFailure) as error:
        settings(
            "image.generate",
            {"input": {"prompt": "red bird"}, "options": {"width": 1024, "height": 1024, "count": 4}},
            p,
            limits={"max_pixels": 1048576},
        )
    assert error.value.code == "task_limit_exceeded"


def test_image_seed_is_persistable_and_component_backends_are_explicit(tmp_path):
    p = profile()
    options = settings(
        "image.generate", {"input": {"prompt": "--lora-model-dir /private"}, "options": {"seed": 42, "count": 2}}, p
    )
    row = {
        "task": "image.generate",
        "accelerator": "metal",
        "options": options,
        "input": {"prompt": "--lora-model-dir /private"},
        "input_media": [],
    }
    value = job(row, p, {"weights": "w", "encoder": "e", "vae": "v"}, [], "sd-cli", tmp_path)
    assert len(value["commands"]) == 2
    for command in value["commands"]:
        assert command[command.index("--backend") + 1] == "MTL0"
        assert command[command.index("--auto-fit") + 1] == "off"
        assert "--lora-model-dir" not in command and "--prompt-file" in command
        assert command[command.index("--params-backend") + 1] == "CPU"
    assert value["commands"][1][value["commands"][1].index("--seed") + 1] == "43"


def test_mask_and_edit_geometry_rejected_before_dispatch():
    p = profile()
    value = {"input": {"image": "source", "mask": "mask", "prompt": "red shape"}}
    with pytest.raises(PythonFailure) as error:
        settings(
            "image.edit",
            value,
            p,
            [{"media_ref": "source", "width": 256, "height": 256}, {"media_ref": "mask", "width": 512, "height": 256}],
        )
    assert error.value.code == "task_unsupported_input"
    with pytest.raises(PythonFailure):
        settings("image.edit", value, p, [{"media_ref": "source", "width": 300, "height": 256}])
    with pytest.raises(PythonFailure) as error:
        settings(
            "image.upscale",
            {"input": {"image": "source"}, "options": {"scale": 4}},
            profile("realesrgan-x4plus"),
            [{"media_ref": "source", "width": 256, "height": 256}],
            {"max_pixels": 10000},
        )
    assert error.value.code == "task_limit_exceeded"


@pytest.mark.parametrize(
    "name,mode",
    [("../escape", stat.S_IFREG), ("/absolute", stat.S_IFREG), ("lib", stat.S_IFLNK), ("a\\b", stat.S_IFREG)],
)
def test_runtime_zip_rejects_escape_and_alias(tmp_path, name, mode):
    packed = tmp_path / "engine.zip"
    with zipfile.ZipFile(packed, "w") as archive:
        info = zipfile.ZipInfo(name)
        info.external_attr = mode << 16
        archive.writestr(info, b"bad")
    with pytest.raises(ModelError):
        unpack(packed, tmp_path / "runtime")
    assert not (tmp_path / "escape").exists()


def test_native_mask_composite_protects_pixels_and_strips_engine_metadata(tmp_path, monkeypatch):
    from PIL import Image, PngImagePlugin
    from spl.personal.task_image_worker import run

    source = tmp_path / "source-input.png"
    mask = tmp_path / "mask-input.png"
    out = tmp_path / "out"
    out.mkdir()
    Image.new("RGBA", (256, 256), (20, 30, 40, 255)).save(source)
    m = Image.new("L", (256, 256), 0)
    m.paste(255, (0, 0, 128, 256))
    m.save(mask)
    p = profile()
    row = {
        "task": "image.edit",
        "accelerator": "cpu",
        "options": {"seed": 42, "steps": 4, "strength": 1},
        "input": {"image": "source", "mask": "mask", "prompt": "change red"},
        "input_media": [{"media_ref": "source"}, {"media_ref": "mask"}],
    }
    value = job(row, p, {"weights": "w", "encoder": "e", "vae": "v"}, [str(source), str(mask)], "sd-cli", out)

    def native(command, **kwargs):
        meta = PngImagePlugin.PngInfo()
        meta.add_text("parameters", "/private/engine/path")
        Image.new("RGB", (256, 256), "red").save(out / "native-0.png", pnginfo=meta)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", native)
    result = run(value)
    with Image.open(result["images"][0]["path"]) as image:
        assert image.getpixel((200, 128)) == (20, 30, 40, 255)
        assert image.getpixel((64, 128)) == (255, 0, 0, 255)
        assert image.info == {}
    assert result["images"][0]["checks"]["changed_pixels"] == 32768


def test_model_api_mask_uses_transparency_in_selected_worker(tmp_path, monkeypatch):
    from PIL import Image
    from spl.personal.task_image_worker import run

    source = tmp_path / "source.png"
    mask = tmp_path / "mask.png"
    out = tmp_path / "output"
    out.mkdir()
    Image.new("RGBA", (256, 256), (20, 30, 40, 255)).save(source)
    m = Image.new("RGBA", (256, 256), (255, 255, 255, 255))
    m.paste((0, 0, 0, 0), (0, 0, 128, 256))
    m.save(mask)
    row = {
        "task": "image.edit",
        "source": "Model API",
        "accelerator": "cpu",
        "options": {"seed": 42, "steps": 4, "strength": 1},
        "input": {"image": "source", "mask": "mask", "prompt": "red"},
        "input_media": [{"media_ref": "source"}, {"media_ref": "mask"}],
    }
    value = job(row, profile(), {"weights": "w", "encoder": "e", "vae": "v"}, [str(source), str(mask)], "sd-cli", out)
    assert value["mask_mode"] == "transparent"

    def native(command, **kwargs):
        Image.new("RGB", (256, 256), "red").save(out / "native-0.png")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", native)
    result = run(value)
    with Image.open(result["images"][0]["path"]) as image:
        assert image.getpixel((200, 128)) == (20, 30, 40, 255)
        assert image.getpixel((64, 128)) == (255, 0, 0, 255)


@pytest.mark.parametrize(
    "id,cfg,extra",
    [
        ("flux2-klein-9b-q4", "1", []),
        ("flux3-klein-q4", "1", []),
        ("qwen-image-2512-q4", "2.5", ["--flow-shift"]),
        ("qwen-image-edit-2511-q4", "2.5", ["--flow-shift", "--model-args", "--llm_vision"]),
        ("qwen-image-2.1-q4", "6", ["--llm_vision"]),
    ],
)
def test_image_family_settings_select_exact_components_and_fixed_flags(tmp_path, id, cfg, extra):
    p = profile(id)
    task = "image.edit" if "--llm_vision" in extra else "image.generate"
    data = {
        "prompt": "an image",
        **(
            {"image": "source"}
            if task == "image.edit"
            else {"negative_prompt": "blur"}
            if p["tasks"][task].get("negative_prompt")
            else {}
        ),
    }
    options = settings(task, {"input": data}, p)
    row = {"task": task, "accelerator": "metal", "options": options, "input": data, "input_media": []}
    value = job(
        row, p, {"weights": "w", "encoder": "e", "encoder_vision": "projector", "vae": "v"}, [], "sd-cli", tmp_path
    )
    command = value["commands"][0]
    assert float(command[command.index("--cfg-scale") + 1]) == float(cfg)
    assert all(flag in command for flag in extra)
    if data.get("negative_prompt"):
        assert command[command.index("--negative-prompt-file") + 1] == str(tmp_path / "negative-prompt.txt")
    if "--model-args" in extra:
        assert command[command.index("--model-args") + 1] == "qwen_image_zero_cond_t=true"
    assert command[command.index("--auto-fit") + 1] == "off" and command[command.index("--backend") + 1] == "MTL0"


def test_image_auto_filters_requested_negative_guidance_and_steps_before_pinning():
    from spl.personal.task_catalog import accepts_options

    klein = profile()
    qwen = profile("qwen-image-2512-q4")
    assert not accepts_options(klein, "image.generate", {"guidance": 2.5}, {"negative_prompt": "blur"})
    assert accepts_options(qwen, "image.generate", {"guidance": 2.5, "steps": 40}, {"negative_prompt": "blur"})
    assert not accepts_options(qwen, "image.generate", {"steps": 100}, {})
    with pytest.raises(PythonFailure):
        settings("image.generate", {"input": {"prompt": "safe", "negative_prompt": "<lora:private:1>"}}, qwen)


def test_negative_prompt_counts_towards_the_approved_character_allowance():
    with pytest.raises(PythonFailure) as error:
        settings(
            "image.generate",
            {"input": {"prompt": "safe", "negative_prompt": "blur"}},
            profile("qwen-image-2512-q4"),
            limits={"max_characters": 7},
        )
    assert error.value.code == "task_unsupported_input"


def test_native_edit_composites_visible_input_but_keeps_protected_original_rgba(tmp_path, monkeypatch):
    from PIL import Image
    from spl.personal.task_image_worker import run

    source = tmp_path / "original.png"
    mask = tmp_path / "mask.png"
    reference = tmp_path / "reference.png"
    out = tmp_path / "out"
    out.mkdir()
    Image.new("RGBA", (256, 256), (255, 235, 41, 0)).save(source)
    Image.new("L", (256, 256), 0).save(mask)
    Image.new("RGBA", (256, 256), (10, 20, 30, 0)).save(reference)
    original = source.read_bytes()
    row = {
        "task": "image.edit",
        "accelerator": "cpu",
        "options": {"seed": 42, "steps": 4, "strength": 1},
        "input": {"image": "source", "mask": "mask", "references": ["reference"], "prompt": "edit"},
        "input_media": [{"media_ref": "source"}, {"media_ref": "mask"}, {"media_ref": "reference"}],
    }
    value = job(
        row,
        profile(),
        {"weights": "w", "encoder": "e", "vae": "v"},
        [str(source), str(mask), str(reference)],
        "sd-cli",
        out,
    )

    def native(command, **kwargs):
        for name in ["source.png", "reference-0.png"]:
            with Image.open(out / name) as prepared:
                assert prepared.mode == "RGB" and prepared.getpixel((0, 0)) == (255, 255, 255)
        Image.new("RGB", (256, 256), "red").save(out / "native-0.png")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", native)
    result = run(value)
    assert source.read_bytes() == original
    with Image.open(source) as before, Image.open(result["images"][0]["path"]) as after:
        assert after.mode == "RGBA" and after.tobytes() == before.tobytes()
