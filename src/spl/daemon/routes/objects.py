"""Object registry routes for the local daemon."""

from __future__ import annotations

from http import HTTPStatus
import math
from typing import Any

from spl.daemon.routes._helpers import RouteContext, RouteRegistrar
from spl.core.publications import PUBLIC_OBJECT_PROFILE_CAPABILITY
from spl.daemon.publications import require_server_publication_capability
from spl.daemon.signature import build_signature, summarize_object
from spl.daemon.store import validate_name


def register_object_routes(
    app: RouteRegistrar,
    *,
    runtime: Any,
    context: RouteContext,
) -> None:
    route_errors = context.route_errors
    json_response = context.json_response

    @app.get("/server/objects")
    @route_errors
    async def list_server_objects() -> Any:
        _, server = await context.connected_server_client_async()
        view = (context.first_query_value("view") or "").lower()
        compact = context.query_bool("compact", accept_on=False)
        return json_response(
            await context.run_blocking(
                server.list_objects,
                owner_id=context.first_query_value("owner", "owner_id"),
                library=context.first_query_value("library"),
                compact=view == "summary" or compact,
            )
        )

    @app.get("/server/objects/<name_or_id>/public-status")
    @route_errors
    async def public_object_status(name_or_id: str) -> Any:
        _, server = await context.connected_server_client_async()
        await context.run_blocking(
            require_server_publication_capability,
            server,
            PUBLIC_OBJECT_PROFILE_CAPABILITY,
        )
        return json_response(
            await context.run_blocking(
                server.object_profile_status,
                validate_name(name_or_id),
                library=context.first_query_value("library"),
            )
        )

    @app.post("/server/objects/<name_or_id>/profile")
    @route_errors
    async def update_public_object_profile(name_or_id: str) -> Any:
        body = await context.read_json_body()
        _, server = await context.connected_server_client_async()
        await context.run_blocking(
            require_server_publication_capability,
            server,
            PUBLIC_OBJECT_PROFILE_CAPABILITY,
        )
        return json_response(
            await context.run_blocking(
                server.update_object_profile,
                validate_name(name_or_id),
                body,
            )
        )

    @app.post("/server/objects/<name_or_id>/public-preflight")
    @route_errors
    async def preflight_public_object(name_or_id: str) -> Any:
        body = await context.read_json_body()
        _, server = await context.connected_server_client_async()
        await context.run_blocking(
            require_server_publication_capability,
            server,
            PUBLIC_OBJECT_PROFILE_CAPABILITY,
        )
        return json_response(
            await context.run_blocking(
                server.preflight_public_object,
                validate_name(name_or_id),
                body,
            )
        )

    @app.post("/server-objects/pull")
    @route_errors
    async def pull_server_object() -> Any:
        body = await context.read_json_body()
        name = body.get("name") or body.get("object_name")
        if name is None or str(name) == "":
            raise ValueError("name is required")
        raw_version = body.get("version")
        version = None if raw_version is None or raw_version == "" else int(raw_version)
        return json_response(
            await context.run_blocking(
                runtime.pull_server_object,
                validate_name(str(name)),
                version=version,
                owner_id=body.get("owner_id") or body.get("owner"),
                library=body.get("library"),
                all_versions=context.strict_body_bool(body, "all_versions"),
                dry_run=context.strict_body_bool(body, "dry_run"),
            )
        )

    @app.get("/objects")
    @route_errors
    async def list_objects() -> Any:
        query = context.first_query_value("q", "query")
        view = (context.first_query_value("view") or "").lower()
        compact = context.query_bool("compact", accept_on=False)
        if query is None:
            records = runtime.store.list_objects()
            if view == "summary" or compact:
                return json_response({name: summarize_object(record) for name, record in records.items()})
            return json_response(records)

        search_records = runtime.store.search_objects(query)
        if view == "summary" or compact:
            return json_response([summarize_object(record) for record in search_records])
        return json_response(search_records)

    @app.get("/objects/search")
    @route_errors
    async def search_objects() -> Any:
        return json_response(runtime.store.search_objects(context.first_query_value("q", "query") or ""))

    @app.post("/objects/prune-stale-mirrors")
    @route_errors
    async def prune_stale_mirrors() -> Any:
        owner_id = context.first_query_value("owner", "owner_id")
        return json_response(
            runtime.run_registry_mutation(
                runtime.store.prune_stale_mirrors,
                owner_id=runtime.resolve_user_ref(owner_id) if owner_id is not None else None,
                library=context.first_query_value("library"),
            )
        )

    @app.get("/objects/<name_or_id>")
    @route_errors
    async def get_object(name_or_id: str) -> Any:
        include_yaml = context.query_bool("include_yaml", accept_on=False)
        return json_response(
            await context.object_from_local_or_server_async(
                validate_name(name_or_id),
                include_yaml=include_yaml,
            )
        )

    @app.delete("/objects/<name_or_id>")
    @route_errors
    async def forget_object(name_or_id: str) -> Any:
        version = context.first_query_value("version")
        owner_id = context.first_query_value("owner", "owner_id")
        owner_id = runtime.resolve_user_ref(owner_id) if owner_id is not None else None
        library = context.first_query_value("library")
        if version is not None and version != "":
            return json_response(
                runtime.run_registry_mutation(
                    runtime.store.forget_object_version,
                    validate_name(name_or_id),
                    version,
                    owner_id=owner_id,
                    library=library,
                )
            )
        return json_response(
            runtime.run_registry_mutation(
                runtime.store.forget_object,
                validate_name(name_or_id),
                owner_id=owner_id,
                library=library,
            )
        )

    @app.get("/objects/<name_or_id>/signature")
    @route_errors
    async def object_signature(name_or_id: str) -> Any:
        object_name, function = context.object_function_ref(name_or_id)
        record = await context.object_from_local_or_server_async(
            object_name,
            include_yaml=False,
        )
        return json_response(build_signature(record, function=function))

    @app.get("/objects/<name_or_id>/decomposition")
    @route_errors
    async def object_decomposition(name_or_id: str) -> Any:
        record = await context.object_from_local_or_server_async(
            validate_name(name_or_id),
            include_yaml=False,
        )
        return json_response(record["decomposition"])

    @app.get("/objects/<name_or_id>/inputs")
    @route_errors
    async def object_inputs(name_or_id: str) -> Any:
        object_name, function = context.object_function_ref(name_or_id)
        record = await context.object_from_local_or_server_async(
            object_name,
            include_yaml=False,
        )
        return json_response(build_signature(record, function=function)["inputs"])

    @app.get("/objects/<name_or_id>/outputs")
    @route_errors
    async def object_outputs(name_or_id: str) -> Any:
        object_name, function = context.object_function_ref(name_or_id)
        record = await context.object_from_local_or_server_async(
            object_name,
            include_yaml=False,
        )
        return json_response(build_signature(record, function=function)["outputs"])

    @app.get("/objects/<name_or_id>/versions")
    @route_errors
    async def list_object_versions(name_or_id: str) -> Any:
        owner_id = context.first_query_value("owner", "owner_id")
        library = context.first_query_value("library")
        refresh = await context.run_blocking(
            runtime.refresh_server_object_if_available,
            validate_name(name_or_id),
            owner_id=owner_id,
            library=library,
        )
        if refresh and refresh.get("current_version"):
            name_or_id = refresh["current_version"]["name"]
        owner_id = runtime.resolve_user_ref(owner_id) if owner_id is not None else None
        return json_response(
            runtime.store.list_object_versions(
                validate_name(name_or_id),
                owner_id=owner_id,
                library=library,
            )
        )

    @app.delete("/objects/<name_or_id>/versions/<version_ref>")
    @route_errors
    async def forget_object_version(name_or_id: str, version_ref: str) -> Any:
        owner_id = context.first_query_value("owner", "owner_id")
        return json_response(
            runtime.run_registry_mutation(
                runtime.store.forget_object_version,
                validate_name(name_or_id),
                version_ref,
                owner_id=runtime.resolve_user_ref(owner_id) if owner_id is not None else None,
                library=context.first_query_value("library"),
            )
        )

    @app.post("/objects")
    @route_errors
    async def register_object() -> Any:
        body = await context.read_json_body()
        wait_for_server = context.strict_body_bool(body, "wait_for_server")
        sync_timeout = body.get("sync_timeout_seconds", 30)
        if type(sync_timeout) not in (int, float) or not math.isfinite(sync_timeout) or not 0 < sync_timeout <= 120:
            raise ValueError("sync_timeout_seconds must be a finite number between 0 and 120")
        profile_description = body.get("profile_description")
        preserve_description = False
        description = body.get("description")
        if profile_description is not None:
            if not isinstance(profile_description, dict) or set(profile_description) not in (
                {"mode"},
                {"mode", "value"},
            ):
                raise ValueError("profile_description must be a versioned description intent")
            mode = profile_description.get("mode")
            if mode == "preserve" and set(profile_description) == {"mode"}:
                preserve_description = True
                description = None
            elif mode == "set" and set(profile_description) == {"mode", "value"}:
                description = profile_description.get("value")
                if not isinstance(description, str):
                    raise ValueError("profile_description set value must be a string")
            else:
                raise ValueError("profile_description mode must be preserve or set")
        create_library_field = "create_library" if "create_library" in body else "create"
        create_library = context.strict_body_bool(body, create_library_field)
        local_only = context.strict_body_bool(body, "local_only")
        record = runtime.register_object(
            body["name"],
            body["entrypoint"],
            body["env"],
            yaml_text=body.get("yaml"),
            yaml_path=body.get("yaml_path"),
            workdir=body.get("workdir"),
            description=description,
            preserve_description=preserve_description,
            version_label=body.get("version_label"),
            object_id=body.get("object_id"),
            owner_id=body.get("owner_id") or body.get("object_owner_id"),
            library=body.get("library") or body.get("library_slug"),
            runtime_config=body.get("runtime_config"),
        )
        if not local_only:
            record["sync_event"] = runtime.enqueue_object_sync(
                record,
                library=body.get("library") or body.get("library_slug"),
                create_library=create_library,
                library_display_name=(body.get("library_display_name") or body.get("library_name")),
            )
            record["sync"] = runtime._local_sync_status()
            runtime._kick_server_sync()
            if wait_for_server:
                confirmation = await context.run_blocking(
                    runtime.confirm_object_publication,
                    record["sync_event"],
                    timeout_seconds=float(sync_timeout),
                )
                if confirmation is not None:
                    record["server_publication"] = confirmation
                    if not confirmation["confirmed"]:
                        return json_response(
                            {
                                "error": "The object is stored locally, but server publication was not confirmed. "
                                "Do not publish again: check client.sync_status() for this publication.",
                                **confirmation,
                                "local_object_id": record["id"],
                                "version_id": record["version_id"],
                            },
                            HTTPStatus.GATEWAY_TIMEOUT
                            if confirmation["code"] == "publication_confirmation_timeout"
                            else HTTPStatus.CONFLICT,
                        )
        record["environment_build"] = runtime.prepare_object_environment(record)
        return json_response(record, HTTPStatus.CREATED)
