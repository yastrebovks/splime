#!/usr/bin/env python3
"""Real one-shot image generation/edit/upscale, scoped SDK/Function outputs."""

from support import main, Personal, operation, wait
from task_models_support import setup, upload, run, note, qualify, denied


def gp69():
    with Personal() as app:
        measurements = {}
        for profile in ("flux2-klein-4b-q4", "z-image-turbo-q4", "realesrgan-x4plus"):
            setup(app, profile, placement="host")
            task = "image.upscale" if profile == "realesrgan-x4plus" else "image.generate"
            measurements[profile] = qualify(app, profile, task)
        measurements["flux2-edit"] = qualify(app, "flux2-klein-4b-q4", "image.edit")
        from spl import SPLClient

        client = SPLClient(personal_home=app.home)
        handle = client.models.images.generate(
            "A red ceramic teapot on a plain light blue table.",
            width=256,
            height=256,
            seed=42,
            profile="flux2-klein-4b-q4",
            wait=False,
        )
        result = handle.result(timeout=300)
        assert handle.current["end_confirmed"] and result["images"][0]["seed"] == 42
        assert handle.current["peak_memory_bytes"] <= handle.current["hold"]["memory_bytes"]
        continued = app.request("/task-models/" + handle.id + "/continue", {"task": "image.edit", "index": 0})
        edit = client.models.images.edit(
            continued["input"]["image"], "Make the teapot green.", seed=43, profile="flux2-klein-4b-q4", wait=False
        )
        edited = edit.result(timeout=300)
        assert edit.current["end_confirmed"] and edited["images"][0]["media"]
        continued = app.request("/task-models/" + edit.id + "/continue", {"task": "image.upscale"})
        upscale = client.models.images.upscale(
            continued["input"]["image"], scale=2, profile="realesrgan-x4plus", wait=False
        )
        larger = upscale.result(timeout=180)
        assert larger["image"]["width"] == larger["image"]["height"] == 512 and upscale.current["end_confirmed"]
        denied(
            lambda: app.request("/task-models/" + edit.id + "/continue", {"task": "image.upscale", "index": 99}),
            "task_unsupported_input",
        )
        app.setup()
        recipe = app.request("/recipes/upscale-image/add", {"operation_id": operation()})
        recipe = app.approve(recipe)
        row = app.run(recipe, {"image": continued["input"]["image"], "scale": 2}, timeout=180)
        row = wait(lambda: app.task(row), lambda t: t.get("exit_confirmed"), seconds=180)
        assert row["state"] == "succeeded" and row["result"]["image"]["media"].startswith("media:")
        note(
            69,
            {
                "placement": "macOS host Metal",
                "qualifications": measurements,
                "sdk_wait_false": "PASS",
                "reviewed_task_function": "PASS",
                "scoped_generated_image_continuation": "PASS",
                "peak_memory_bytes": handle.current.get("peak_memory_bytes"),
                "end_confirmed": True,
                "native_linux_cuda": "NOT_RUN",
            },
        )


if __name__ == "__main__":
    main(69, gp69)
