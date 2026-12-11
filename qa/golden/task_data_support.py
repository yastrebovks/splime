"""Real data task probes, under the same approved cache and runtime lifecycle."""

from support import Personal, operation, wait
from task_models_support import setup, upload, run, note


def gp70():
    with Personal() as app:
        model = setup(app, "birefnet-lite-onnx", placement="host")
        from spl.personal.task_qualification import fixture_bytes

        picture = upload(app, "foreground.png", fixture_bytes("foreground.png"))
        row = run(
            app,
            "image.remove_background",
            "birefnet-lite-onnx",
            {"images": [picture["media_ref"], picture["media_ref"]]},
            {"output": "both"},
            seconds=180,
        )
        assert row["placement"] == "host" and row["accelerator"] == "cpu"
        assert row["peak_memory_bytes"] <= row["hold"]["memory_bytes"]
        assert row["completed_units"] == row["total_units"] == 2 and len(row["result"]["images"]) == 2
        for item, checks in zip(row["result"]["images"], row["output_checks"]):
            assert item["image"]["width"] == item["mask"]["width"] == 256
            assert item["image"]["height"] == item["mask"]["height"] == 256
            assert (
                checks["rgba_png"]
                and checks["existing_transparency_preserved"]
                and checks["alpha_min"] < 250
                and checks["alpha_max"] > 1
            )
            assert (
                checks["mask_min"] < 127
                and checks["mask_max"] > 128
                and checks["removed_pixels"] >= 256
                and checks["foreground_pixels"] >= 64
            )
        qual = app.request(
            "/local-ai/models/birefnet-lite-onnx/qualify",
            {"operation_id": operation(), "task": "image.remove_background"},
        )
        qual = wait(
            lambda: app.request("/local-ai/qualifications/" + qual["id"]),
            lambda r: r["state"] in {"succeeded", "failed", "unknown"} and r["end_confirmed"],
            seconds=180,
        )
        assert qual["state"] == "succeeded", qual.get("reason")
        from spl import SPLClient

        client = SPLClient(personal_home=app.home)
        handle = client.models.images.remove_background(
            picture["media_ref"], output="both", profile="birefnet-lite-onnx", wait=False
        )
        result = handle.result(timeout=120)
        assert result["image"]["media"] and result["mask"]["media"] and handle.current["end_confirmed"]
        app.setup()
        recipe = app.request("/recipes/remove-background/add", {"operation_id": operation()})
        recipe = app.approve(recipe)
        function = app.run(recipe, {"images": [picture["media_ref"]], "output": "both"}, timeout=120)
        function = wait(lambda: app.task(function), lambda t: t.get("exit_confirmed"), seconds=120)
        assert function["state"] == "succeeded" and function["result"]["images"][0]["image"]["media"].startswith(
            "media:"
        )
        note(
            70,
            {
                "batch_count": 2,
                "placement": "host CPU on macOS",
                "native_linux_hardware": "NOT_RUN",
                "checks": row["output_checks"],
                "peak_memory_bytes": row.get("peak_memory_bytes"),
                "qualification": qual["metrics"],
                "sdk_wait_false": "PASS",
                "reviewed_task_function": "PASS",
                "end_confirmed": True,
            },
        )


def gp71():
    with Personal() as app:
        results = []
        for profile in ["kokoro-en-v1-int8", "vosk-tts-ru-0.9-multi"]:
            setup(app, profile)
            qual = app.request(
                "/local-ai/models/" + profile + "/qualify", {"operation_id": operation(), "task": "tts.speak"}
            )
            qual = wait(
                lambda: app.request("/local-ai/qualifications/" + qual["id"]),
                lambda r: r["state"] in {"succeeded", "failed", "unknown"} and r["end_confirmed"],
                seconds=180,
            )
            assert qual["state"] == "succeeded", qual.get("reason")
            probes = qual["metrics"]["probes"]
            assert len(probes) == 3 and len({p["voice"] for p in probes}) == 2
            assert probes[1]["speed_duration_ratio"] < 0.9 and all(
                p["audio_rms"] > 10 and p["duration_s"] > 0.2 for p in probes
            )
            results.append({"profile": profile, "placement": "host CPU", "metrics": qual["metrics"]})
        from spl import SPLClient

        client = SPLClient(personal_home=app.home)
        handle = client.models.speak(
            "Hello world. This is a local speech test.", profile="kokoro-en-v1-int8", voice="af_alloy", wait=False
        )
        value = handle.result(timeout=120)
        assert value["duration_s"] > 0.2 and handle.current["end_confirmed"]
        saved = app.request("/task-models/" + handle.id + "/continue", {"task": "tts.speak"})
        assert (
            saved["profile"] == "kokoro-en-v1-int8"
            and saved["options"]["voice"] == "af_alloy"
            and saved["input"]["text"]
        )
        recipe = app.request("/recipes/read-aloud/add", {"operation_id": operation()})
        app.setup()
        recipe = app.approve(recipe)
        row = app.run(recipe, {"text": "Hello world.", "voice": "af_alloy"}, timeout=120)
        row = wait(lambda: app.task(row), lambda t: t.get("exit_confirmed"), seconds=120)
        assert row["state"] == "succeeded" and row["result"]["audio"].startswith("media:") and row["exit_confirmed"]
        note(
            71,
            {
                "profiles": results,
                "sdk_wait_false": "PASS",
                "reviewed_task_function": "PASS",
                "reuse_without_replay": "PASS",
                "synthetic_sanity_only": True,
                "end_confirmed": True,
            },
        )
