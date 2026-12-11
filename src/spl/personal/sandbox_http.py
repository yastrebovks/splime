"""Normal owner-cookie/CSRF routes only; no tool/model connection can mutate policy."""

import asyncio
from quart import jsonify


def register(app, service, body, envelope, prefix):
    manager = service.local_python.sandbox

    @app.get(prefix + "/sandbox/status")
    async def sandbox_status_b8():
        return jsonify(envelope(await asyncio.to_thread(manager.status)))

    @app.post(prefix + "/sandbox/image")
    async def sandbox_image_b8():
        return jsonify(envelope(await asyncio.to_thread(manager.prepare_image, await body(None))))

    @app.get(prefix + "/sandbox/defaults")
    async def sandbox_defaults_b8():
        return jsonify(envelope(manager.settings()))

    @app.post(prefix + "/sandbox/defaults/preview")
    async def sandbox_preview_b8():
        return jsonify(envelope(manager.preview(await body(None))))

    @app.put(prefix + "/sandbox/defaults")
    async def sandbox_save_b8():
        return jsonify(envelope(manager.save_settings(await body(None))))

    @app.post(prefix + "/functions/<entity>/approve-sandbox")
    @app.post(prefix + "/python/solutions/<entity>/approve-sandbox")
    async def sandbox_approve_b8(entity):
        return jsonify(envelope(service.local_python.approve_sandbox(entity, await body(None))))

    @app.post(prefix + "/functions/<entity>/adopt")
    async def sandbox_adopt_b8(entity):
        return jsonify(envelope(service.local_python.adopt(entity, await body(None))))

    @app.post(prefix + "/functions/<entity>/sandbox-dependencies/review")
    async def sandbox_dependencies_b8(entity):
        return jsonify(envelope(await asyncio.to_thread(manager.review_dependencies, entity, await body(None))))

    @app.post(prefix + "/functions/<entity>/sandbox-dependencies/confirm")
    async def sandbox_confirm_b8(entity):
        return jsonify(envelope(await asyncio.to_thread(manager.confirm_dependencies, entity, await body(None))))
