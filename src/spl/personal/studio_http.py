"""Owner Studio routes inside Personal's existing session/CSRF boundary."""

import asyncio
from quart import jsonify, request
from .studio_presets import fail


def register(app, service, body, envelope, prefix):
    @app.get(prefix + "/studio/presets")
    async def preset_list():
        try:
            offset = int(request.args.get("offset", 0))
            limit = int(request.args.get("limit", 24))
        except ValueError:
            fail("Choose an integer page offset and page size.")
        if offset < 0 or not 1 <= limit <= 100:
            fail("Choose a page size from 1 to 100 and a nonnegative offset.")
        return jsonify(
            envelope(
                await asyncio.to_thread(
                    service.studio.list,
                    request.args.get("q", ""),
                    request.args.get("scope", "all"),
                    request.args.get("archived") == "1",
                    offset,
                    limit,
                )
            )
        )

    @app.post(prefix + "/studio/presets")
    async def preset_save():
        return jsonify(envelope(await asyncio.to_thread(service.studio.save, await body(None))))

    @app.get(prefix + "/studio/presets/<entity>")
    async def preset_get(entity):
        return jsonify(envelope(await asyncio.to_thread(service.studio.get, entity)))

    @app.post(prefix + "/studio/presets/<entity>/presentation")
    async def preset_presentation(entity):
        return jsonify(envelope(await asyncio.to_thread(service.studio.presentation, entity, await body(None))))

    @app.route(prefix + "/studio/drafts/<entity>", methods=["GET", "POST"])
    async def preset_draft(entity):
        return jsonify(
            envelope(
                await asyncio.to_thread(
                    service.studio.draft,
                    entity,
                    await body(None) if request.method == "POST" else None,
                    reconcile=request.method == "POST" or request.args.get("read_only") != "1",
                )
            )
        )

    @app.post(prefix + "/studio/preview")
    async def preset_preview():
        from .studio_presets import render_template, input_values

        b = await body(None)
        config = service.studio.checked(b["config"])
        values = input_values(config["fields"], b.get("inputs", {}))
        return jsonify(
            envelope(
                {
                    "config": config,
                    "prompt": render_template(config.get("prompt", ""), values, config["fields"]),
                    "executed": False,
                }
            )
        )

    @app.post(prefix + "/studio/runs")
    async def preset_run():
        return jsonify(envelope(await asyncio.to_thread(service.studio.start, await body(None))))

    @app.get(prefix + "/studio/runs")
    async def preset_history():
        return jsonify(envelope(await asyncio.to_thread(service.studio.history, request.args.get("preset"))))

    @app.get(prefix + "/studio/runs/<entity>")
    async def preset_status(entity):
        return jsonify(envelope(await asyncio.to_thread(service.studio.run, entity)))

    @app.post(prefix + "/studio/runs/<entity>/<action>")
    async def preset_run_action(entity, action):
        b = await body(None)
        if action == "cancel":
            value = await asyncio.to_thread(service.studio.cancel, entity)
        elif action == "retry":
            value = await asyncio.to_thread(service.studio.retry, entity, b)
        else:
            fail("Choose Stop or an explicit retry.")
        return jsonify(envelope(value))

    @app.post(prefix + "/studio/export")
    async def preset_export():
        return jsonify(envelope(await asyncio.to_thread(service.studio.export, (await body(None))["ids"])))

    @app.post(prefix + "/studio/import/<action>")
    async def preset_import(action):
        if action not in {"preview", "save"}:
            fail("Review the manifest before importing.")
        return jsonify(
            envelope(await asyncio.to_thread(service.studio.import_manifest, await body(None), commit=action == "save"))
        )
