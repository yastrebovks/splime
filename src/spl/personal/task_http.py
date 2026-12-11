"""Task-model owner routes, within the existing session/Origin/CSRF boundary."""

import asyncio
import re
from urllib.parse import quote
from quart import Response, jsonify, request
from .local_python.service import PythonFailure
from .media import CHUNK_BYTES
from .task_contracts import contracts


def register(app, service, body, envelope, prefix):
    def owner_scope():
        return ("owner", service.store.owner_id)

    def media_scope(ref):
        # Only the authenticated owner reaches this route. Capabilities in
        # Functions/Agents use their exact run scope, never this owner readback.
        with service.store.transaction() as conn:
            row = conn.execute("SELECT scope_kind,scope_id FROM media_refs WHERE ref=?", (ref,)).fetchone()
        if not row:
            raise PythonFailure("media_missing", 404, "The media reference was not found.")
        return tuple(row)

    @app.get(prefix + "/search")
    async def task_search():
        try:
            limit = int(request.args.get("limit", "20"))
        except ValueError:
            raise PythonFailure("invalid_schema", 422, "Choose a search limit from 1 to 100.") from None
        scope = request.args.get("scope", "all")
        if scope not in {"all", "models", "actions", "functions", "agents", "tasks", "settings"}:
            raise PythonFailure("invalid_schema", 422, "Choose a supported search scope.")
        return jsonify(
            envelope(
                await asyncio.to_thread(service.search.search, request.args.get("q", ""), scope=scope, limit=limit)
            )
        )

    @app.post(prefix + "/chats/<entity>/speech/settings")
    async def chat_speech_settings(entity):
        from .chat_speech import preferences

        return jsonify(envelope(await asyncio.to_thread(preferences, service.chats, entity, await body(None))))

    @app.post(prefix + "/chats/<entity>/speech/read-aloud")
    async def chat_read_aloud(entity):
        from .chat_speech import start

        return jsonify(envelope(await asyncio.to_thread(start, service.chats, entity, await body(None))))

    @app.post(prefix + "/chats/<entity>/speech/dictation")
    async def chat_dictation(entity):
        from .chat_speech import start

        return jsonify(
            envelope(await asyncio.to_thread(start, service.chats, entity, await body(None), dictation=True))
        )

    @app.post(prefix + "/chats/<entity>/speech/deliver")
    async def chat_dictation_deliver(entity):
        from .chat_speech import deliver

        return jsonify(envelope(await asyncio.to_thread(deliver, service.chats, entity, await body(None))))

    @app.get(prefix + "/recipes")
    async def task_recipes():
        return jsonify(envelope(service.recipes.list()))

    @app.post(prefix + "/recipes/<entity>/add")
    async def task_recipe_add(entity):
        return jsonify(envelope(service.recipes.add(entity, await body({"operation_id"}))))

    @app.post(prefix + "/functions/<entity>/host-review")
    async def code_host_review(entity):
        return jsonify(envelope(await asyncio.to_thread(service.code_placements.review, entity, await body(None))))

    @app.post(prefix + "/functions/<entity>/approve-host")
    async def code_host_approve(entity):
        return jsonify(envelope(await asyncio.to_thread(service.code_placements.approve, entity, await body(None))))

    @app.post(prefix + "/agents/runs/<entity>/approve-host-code")
    async def agent_host_code(entity):
        from .code_placements import approve_proposal

        return jsonify(envelope(await asyncio.to_thread(approve_proposal, service, entity, await body(None))))

    @app.get(prefix + "/local-ai/tasks")
    async def task_definitions():
        catalog = await asyncio.to_thread(service.local_ai.catalog)
        definitions = []
        for task, schema in contracts().items():
            profiles = [p for p in catalog["profiles"] if task in p.get("tasks", {})]
            definitions.append(
                {
                    "id": task,
                    "title": schema["title"],
                    "contract": schema,
                    "profiles": [p["id"] for p in profiles],
                    "ready_profiles": [
                        p["id"]
                        for p in profiles
                        if task in p.get("ready_tasks", [])
                        and not p["fit"]["capacity"]["status"].startswith("Won't fit")
                    ],
                    "blocked_profiles": [
                        {
                            "id": p["id"],
                            "title": p["title"],
                            "reason": p["fit"]["availability"]["status"] + ". " + p["fit"]["availability"]["hint"],
                        }
                        for p in profiles
                        if task in p.get("ready_tasks", []) and p["fit"]["capacity"]["status"].startswith("Won't fit")
                    ],
                    "languages": {p["id"]: p.get("languages", []) for p in profiles},
                    "profile_titles": {p["id"]: p["title"] for p in profiles},
                    "profile_status": {
                        p["id"]: "check_required"
                        if p.get("runtime_check_required") and p["state"] == "ready"
                        else p["state"]
                        for p in profiles
                    },
                    "profile_execution": {p["id"]: p.get("selected_execution", {}) for p in profiles},
                    "profile_options": {p["id"]: p["tasks"][task] for p in profiles},
                    "recommended": next(
                        (p["id"] for p in profiles if task in p.get("recommended_for_tasks", [])), None
                    ),
                }
            )
        return jsonify(envelope(definitions))

    @app.post(prefix + "/media/uploads")
    async def media_start():
        service.local_python._mutation()
        return jsonify(
            envelope(
                await asyncio.to_thread(
                    service.media.start, await body({"operation_id", "filename", "bytes"}), owner_scope()
                )
            )
        )

    @app.get(prefix + "/media/uploads/<entity>")
    async def media_status(entity):
        return jsonify(envelope(service.media.status(entity, owner_scope())))

    @app.put(prefix + "/media/uploads/<entity>/chunks")
    async def media_chunk(entity):
        service.local_python._mutation()
        if request.mimetype != "application/octet-stream":
            raise PythonFailure("task_unsupported_input", 415, "Send the media chunk as application/octet-stream.")
        try:
            offset = int(request.args.get("offset", "-1"))
        except ValueError:
            raise PythonFailure("invalid_upload_chunk", 422, "Provide an integer upload offset.") from None
        raw = await request.get_data()
        if len(raw) > CHUNK_BYTES:
            raise PythonFailure("task_input_too_large", 413, "Upload chunks up to 8 MiB.")
        return jsonify(
            envelope(
                await asyncio.to_thread(
                    service.media.chunk, entity, raw, offset, request.headers.get("X-Content-SHA256", ""), owner_scope()
                )
            )
        )

    @app.post(prefix + "/media/uploads/<entity>/finish")
    async def media_finish(entity):
        service.local_python._mutation()
        value = await body({"sha256"})
        return jsonify(envelope(await asyncio.to_thread(service.media.finish, entity, value["sha256"], owner_scope())))

    @app.get(prefix + "/media/<ref>")
    async def media_get(ref):
        scope = media_scope(ref)
        obj = service.media.resolve(ref, scope)
        size = obj["bytes"]
        start = 0
        end = size - 1
        status = 200
        range_header = request.headers.get("Range")
        if range_header:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header)
            if not match or not any(match.groups()):
                return Response(status=416, headers={"Content-Range": "bytes */" + str(size)})
            left, right = match.groups()
            if left:
                start = int(left)
                end = min(size - 1, int(right)) if right else size - 1
            else:
                start = max(0, size - int(right))
            if start >= size or end < start:
                return Response(status=416, headers={"Content-Range": "bytes */" + str(size)})
            status = 206

        async def chunks():
            with service.media.opened(ref, scope) as (stream, _):
                stream.seek(start)
                remaining = end - start + 1
                while remaining:
                    raw = await asyncio.to_thread(stream.read, min(256 << 10, remaining))
                    if not raw:
                        break
                    remaining -= len(raw)
                    yield raw

        extension = {
            "image/png": ".png",
            "image/jpeg": ".jpg",
            "image/webp": ".webp",
            "image/tiff": ".tiff",
            "image/gif": ".gif",
            "audio/wav": ".wav",
            "audio/mpeg": ".mp3",
            "audio/flac": ".flac",
            "audio/ogg": ".ogg",
            "video/webm": ".webm",
            "video/mp4": ".mp4",
            "application/pdf": ".pdf",
        }.get(obj["media_type"], "")
        name = service.media.metadata(ref, scope).get("filename") or "media"
        if name == "Source media":
            name = "media"
        if extension and not name.lower().endswith(extension):
            name = (name.rsplit(".", 1)[0] or "media") + extension
        disposition = 'attachment; filename="media' + extension + "\"; filename*=UTF-8''" + quote(name, safe="")
        headers = {
            "Accept-Ranges": "bytes",
            "Content-Length": str(end - start + 1),
            "Content-Disposition": disposition,
            "X-Content-Type-Options": "nosniff",
        }
        if status == 206:
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        return Response(chunks(), status=status, content_type=obj["media_type"], headers=headers)

    def terminal_media_scopes():
        return service.media.terminal_scopes()

    @app.get(prefix + "/media/cleanup")
    async def media_cleanup_plan():
        return jsonify(envelope(service.media.cleanup(terminal_media_scopes())))

    @app.post(prefix + "/media/cleanup")
    async def media_cleanup():
        service.local_python._mutation()
        value = await body({"consent", "plan_digest"})
        if value["consent"] is not True:
            raise PythonFailure("consent_required", 403, "Confirm cleanup of expired unpinned input media.")
        if not isinstance(value["plan_digest"], str) or not re.fullmatch("[a-f0-9]{64}", value["plan_digest"]):
            raise PythonFailure("invalid_schema", 422, "Review the exact cleanup plan first.")
        return jsonify(
            envelope(service.media.cleanup(terminal_media_scopes(), execute=True, expected_digest=value["plan_digest"]))
        )

    @app.post(prefix + "/media/<ref>/pin")
    async def media_pin(ref):
        service.local_python._mutation()
        value = await body({"pinned"})
        if type(value["pinned"]) is not bool:
            raise PythonFailure("invalid_schema", 422, "Choose whether to pin this result.")
        return jsonify(envelope(service.media.pin(ref, media_scope(ref), value["pinned"])))

    @app.get(prefix + "/media/usage")
    async def media_usage():
        return jsonify(envelope(service.media.usage()))

    @app.put(prefix + "/media/retention")
    async def media_retention():
        value = await body({"days"})
        return jsonify(envelope(service.media.retention(value["days"])))

    @app.post(prefix + "/task-models/run")
    async def task_run():
        return jsonify(envelope(await asyncio.to_thread(service.task_models.run, await body(None))))

    @app.get(prefix + "/task-models")
    async def task_runs():
        return jsonify(envelope(service.task_models.list()))

    @app.get(prefix + "/task-models/<entity>")
    async def task_status(entity):
        return jsonify(envelope(service.task_models.status(entity)))

    @app.post(prefix + "/task-models/<entity>/speakers")
    async def task_speakers(entity):
        service.local_python._mutation()
        value = await body({"labels"})
        return jsonify(envelope(service.task_models.speaker_labels(entity, value["labels"])))

    @app.post(prefix + "/task-models/<entity>/continue")
    async def task_continue(entity):
        value = await body(None)
        if (
            not isinstance(value, dict)
            or not {"task"} <= set(value) <= {"task", "index", "accept_scoped_settings"}
            or not isinstance(value["task"], str)
            or type(value.get("index", 0)) is not int
            or type(value.get("accept_scoped_settings", False)) is not bool
        ):
            raise PythonFailure("invalid_schema", 422, "Choose a compatible task and saved image.")
        return jsonify(
            envelope(
                service.task_models.continue_input(
                    entity,
                    value["task"],
                    value.get("index", 0),
                    accept_scoped_settings=value.get("accept_scoped_settings", False),
                )
            )
        )

    @app.post(prefix + "/task-models/<entity>/pin")
    async def task_pin(entity):
        service.local_python._mutation()
        value = await body({"pinned"})
        return jsonify(envelope(service.task_models.pin(entity, value["pinned"])))

    @app.post(prefix + "/task-models/<entity>/cancel")
    async def task_cancel(entity):
        await body(set())
        return jsonify(envelope(await asyncio.to_thread(service.task_models.cancel, entity)))

    @app.post(prefix + "/task-models/<entity>/force-stop")
    async def task_force_stop(entity):
        await body(set())
        service.local_python._mutation()
        return jsonify(envelope(await asyncio.to_thread(service.task_models.cancel, entity, force=True)))

    @app.get(prefix + "/local-ai/models/<entity>/setup-plan")
    async def task_setup_plan(entity):
        return jsonify(envelope(service.task_setup.plan(service.local_ai.profile(entity))))

    @app.post(prefix + "/local-ai/models/<entity>/install")
    async def task_install(entity):
        return jsonify(envelope(service.task_setup.start(service.local_ai.profile(entity), await body(None))))

    @app.get(prefix + "/local-ai/models/<entity>/delete-plan")
    async def task_delete_plan(entity):
        return jsonify(envelope(service.blobs.plan(entity)))

    @app.post(prefix + "/local-ai/task-setup/cancel")
    async def task_setup_cancel():
        await body(set())
        return jsonify(envelope(await asyncio.to_thread(service.task_setup.cancel)))

    @app.get(prefix + "/local-ai/runtimes/migration")
    async def task_migration():
        return jsonify(
            envelope(
                [
                    p
                    for p in service.placements.list()
                    if p.get("source") == "migration_0_7"
                    and not p.get("migration_reviewed")
                    and not p.get("revoked_at")
                ]
            )
        )

    @app.get(prefix + "/local-ai/runtimes")
    async def task_runtimes():
        return jsonify(
            envelope(
                {
                    "placements": service.placements.view(),
                    "docker": service.placements.docker(),
                    "profile_titles": {p["id"]: p["title"] for p in service.local_ai.all_profiles(history=True)},
                }
            )
        )

    @app.put(prefix + "/local-ai/runtimes/<engine>/placement")
    async def task_placement(engine):
        return jsonify(envelope(service.placements.choose(engine, await body(None))))

    @app.post(prefix + "/local-ai/runtimes/consents/<entity>/revoke")
    async def task_revoke(entity):
        await body(set())
        return jsonify(envelope(await asyncio.to_thread(service.placements.revoke, entity)))

    @app.get(prefix + "/local-ai/runtimes/consents/<entity>/revoke-plan")
    async def task_revoke_plan(entity):
        return jsonify(envelope(service.placements.review_revoke(entity)))

    @app.post(prefix + "/local-ai/runtimes/consents/<entity>/keep")
    async def task_keep(entity):
        await body(set())
        return jsonify(envelope(service.placements.keep_migration(entity)))

    @app.get(prefix + "/local-ai/docker")
    async def task_docker():
        return jsonify(envelope(service.placements.docker()))

    @app.post(prefix + "/local-ai/docker/rescan")
    async def task_docker_rescan():
        await body(set())
        return jsonify(envelope(await asyncio.to_thread(service.placements.docker, rescan=True)))
