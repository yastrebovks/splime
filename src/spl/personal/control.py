"""Closed opt-in loopback HTTP surface, with narrow explicit dispatch commands."""

from __future__ import annotations
from .workload_limits import current as workload_limits

from importlib.resources import files
from importlib.metadata import version as distribution_version
import asyncio
import hashlib
import json
import re
import secrets
import sys
from typing import Any
from urllib.parse import urlsplit

from quart import Quart, Response, g, jsonify, request
from quart.wrappers import Request as QuartRequest
from werkzeug.exceptions import HTTPException

from spl.fleet import FleetError, manifest as fleet_manifest, negotiate as fleet_negotiate
from spl.fleet.offline114 import manifest as offline_manifest
from .errors import ErrorCode, PersonalError
from .migrations import SCHEMA_VERSION
from .public_events import public_event
from .local_auth import LocalAuth, LocalFailure
from .local_service import LocalService, closed
from .validation import BODY_BYTES, integer, loads, new_id, validate
from .model_catalog import ModelError
from .sandbox_adapter12 import BackendError
from spl.daemon.resource_boundary import BoundaryError, api_output
from .validation import canonical

CONTENT_SECURITY_POLICY = "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; media-src 'self' blob:; font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; object-src 'none'"

COOKIE = "spl_personal_session"
STATUS = {
    "invalid_json": 400,
    "invalid_schema": 400,
    "unsupported_format": 400,
    "identity_mismatch": 403,
    "scope_denied": 403,
    "missing_entity": 404,
    "idempotency_conflict": 409,
    "summary_changed": 409,
    "hold_active": 409,
    "overlap": 409,
    "artifact_expired": 410,
    "revision_conflict": 412,
    "stale_question": 412,
    "input_too_large": 413,
    "pin_missing": 422,
    "budget_exhausted": 429,
    "revoked": 403,
    "receipt_pending": 503,
    "storage_busy": 503,
    "storage_io": 503,
    "schema_too_new": 503,
    "artifact_unavailable": 503,
    "storage_reserve": 503,
    "runtime_unavailable": 409,
    "process_uncertain": 503,
    "result_invalid": 422,
    "host_authority_conflict": 409,
    "resource_wait": 503,
    "telemetry_stale": 503,
    "enforcement_unavailable": 422,
    "queue_full": 429,
}


def create_local_app(service: LocalService, auth: LocalAuth) -> Quart:
    cookie_name = COOKIE + "_" + hashlib.sha256(auth.installation.encode()).hexdigest()[:32]
    app = Quart(__name__, static_folder=None)
    app.config.update(MAX_CONTENT_LENGTH=67_108_864, MAX_FORM_MEMORY_SIZE=67_108_864)
    public = files("spl.personal").joinpath("console")
    manifest = json.loads(public.joinpath("manifest.json").read_text())
    host = urlsplit(auth.origin).netloc
    prefix = "/personal/v1"
    session_checks = 0
    class PersonalRequest(QuartRequest):
        def __init__(self,method,scheme,path,*args,**kwargs):
            if method=='PUT' and re.fullmatch(re.escape(prefix)+r'/media/uploads/[a-f0-9-]+/chunks',path):
                from .media import CHUNK_BYTES
                kwargs['max_content_length']=CHUNK_BYTES
            elif method=='PUT' and re.fullmatch(re.escape(prefix)+r'/local-ai/imports/uploads/[a-f0-9-]+/chunks',path):
                from .model_imports import UPLOAD_CHUNK_BYTES
                kwargs['max_content_length']=UPLOAD_CHUNK_BYTES
            elif method=='POST' and path in {'/v1/audio/transcriptions','/v1/audio/speech','/v1/images/generations','/v1/images/edits','/v1/rerank'}:
                kwargs['max_content_length']=25<<20
            elif method=='POST' and path=='/mcp':kwargs['max_content_length']=14<<20
            super().__init__(method,scheme,path,*args,**kwargs)
    app.request_class=PersonalRequest

    def no_query():
        if request.args: raise PersonalError(ErrorCode.INVALID_SCHEMA)

    def envelope(data: Any) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "installation_id": auth.installation,
            "generation": auth.generation,
            "revision": 1,
            "data": data,
        }

    def session_view() -> dict[str, Any]:
        return {
            "installation_id": auth.installation,
            "project_id": service.store.project_id,
            "owner_id": service.store.owner_id,
            "generation": auth.generation,
            "session_nonce": g.local_session.nonce,
            "csrf": g.local_session.csrf,
            "telemetry": service.telemetry.session_notice() if hasattr(service,"telemetry") else None,
            "idle_seconds": None,
            "absolute_seconds": None,
        }

    def set_cookie(response: Response, token: str) -> Response:
        response.set_cookie(cookie_name, token, httponly=True, samesite="Strict", secure=False, path=prefix)
        return response

    async def body(keys: set[str] | None) -> dict[str, Any]:
        if request.mimetype != "application/json":
            raise PersonalError(ErrorCode.UNSUPPORTED_FORMAT)
        raw = await request.get_data()
        if not isinstance(raw, bytes):
            raise PersonalError(ErrorCode.INVALID_JSON)
        from .workload_limits import current
        value=loads(raw,max_bytes=current(service)['request_bytes'])
        if keys is None:
            if not isinstance(value,dict):raise PersonalError(ErrorCode.INVALID_SCHEMA)
            return value
        return closed(value, keys)

    @app.before_request
    async def boundary() -> None:
        forwarded = any(
            k.lower() == "forwarded" or k.lower().startswith("x-forwarded-") for k in request.headers.keys()
        )
        origin = request.headers.get("Origin")
        for name in ("Host", "Origin", "X-CSRF-Token", "X-SPL-Generation", "X-SPL-Fleet-Generation"):
            if len(request.headers.getlist(name)) > 1:
                raise LocalFailure("origin_denied", 403)
        if len(request.cookies.getlist(cookie_name)) > 1:
            raise LocalFailure("session_expired", 401)
        if request.headers.get("Host") != host or forwarded:
            raise LocalFailure("origin_denied", 403)
        # A file opened by the owner launcher submits a one-use 256-bit grant.
        # Only this credential exchange accepts an opaque file origin; it never
        # authorizes a private API request or supplies anonymous credentials.
        launcher_form=(request.path==prefix+'/bootstrap/launcher' and request.method=='POST'
                       and origin=='null' and request.mimetype=='application/x-www-form-urlencoded'
                       and request.headers.get('Sec-Fetch-Mode')=='navigate')
        if origin is not None and origin != auth.origin and not launcher_form:
            raise LocalFailure("origin_denied", 403)
        if request.headers.get("Sec-Fetch-Site") in {"cross-site", "same-site"} and not launcher_form:
            raise LocalFailure("origin_denied", 403)
        # MCP bearer credentials are separate from browser cookies/CSRF. Host,
        # forwarding and any supplied Origin were already checked above.
        if request.path.startswith('/v1/'):
            if request.path in {'/v1/audio/transcriptions','/v1/audio/speech','/v1/images/generations','/v1/images/edits','/v1/rerank'}:
                request.max_content_length=25<<20;request.max_form_memory_size=25<<20;request.max_form_parts=32
            from .model_api import ModelAPIError
            if getattr(service,'model_api',None) is None:
                raise ModelAPIError('model_api_unavailable',503,'The local model API is unavailable in this controller. Use the current Personal service.')
            if len(request.headers.getlist('Authorization'))!=1:
                raise ModelAPIError('invalid_api_key',401,'Provide a model API bearer token from Integrations.')
            g.model_api_connection=service.model_api.authenticate(request.headers.get('Authorization'))
            return
        if request.path == '/mcp':
            if len(request.headers.getlist('Authorization')) != 1:
                raise LocalFailure('mcp_auth_required', 401)
            g.registry_mcp_connection = service.registry_mcp.authenticate(request.headers.get('Authorization'))
            request.max_content_length=14<<20;request.max_form_memory_size=14<<20
            return
        if request.path.startswith('/mcp-media/'):
            from .task_mcp_media import authorize
            g.mcp_media_scope=authorize(service.registry_mcp,request.path[len('/mcp-media/'):],request.args)
            return
        mutation = request.method not in {"GET", "HEAD"}
        if mutation and origin != auth.origin and not launcher_form:
            raise LocalFailure("origin_denied", 403)
        if request.path.startswith(prefix):
            if request.path in {prefix+'/bootstrap/exchange',prefix+'/bootstrap/launcher'} and request.method == "POST":
                return
            token = request.cookies.get(cookie_name)
            g.local_session = (
                auth.logout_session(token)
                if request.path == prefix + "/session" and request.method == "DELETE"
                else auth.session(token)
            )
            if mutation:
                if (service.store.home/'maintenance15.json').exists():
                    raise LocalFailure('maintenance_pending',503)
                if request.headers.get("X-SPL-Generation") != auth.generation:
                    raise LocalFailure("identity_mismatch", 403)
                csrf = request.headers.get("X-CSRF-Token", "")
                if not csrf.isascii() or not secrets.compare_digest(csrf, g.local_session.csrf):
                    raise LocalFailure("csrf_denied", 403)

    @app.after_request
    async def headers(response: Response) -> Response:
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Cross-Origin-Resource-Policy": "same-origin",
                "Content-Security-Policy": CONTENT_SECURITY_POLICY,
                "X-SPL-Installation": auth.installation,
                "X-SPL-Generation": auth.generation,
            }
        )
        return response

    @app.errorhandler(Exception)
    async def error(exc: Exception) -> tuple[Response, int]:
        revision = None
        if isinstance(exc, FleetError):
            code, status = exc.code, exc.status
        elif isinstance(exc, LocalFailure):
            code, status = exc.code, exc.status
            if code == 'home_revision_conflict' and type(getattr(exc, 'current_revision', None)) is int:
                revision = exc.current_revision
        elif isinstance(exc, BoundaryError):
            code, status = exc.code, exc.status
        elif isinstance(exc, PersonalError):
            code, status = exc.code.value, STATUS[exc.code.value]
            revision = exc.current_revision
        elif isinstance(exc, BackendError):
            code,status=exc.code,503 if exc.unknown else 409

        elif isinstance(exc, ModelError):
            code = exc.code
            status = 503 if code in {'receipt_pending','file_io','io_end_unknown'} else 429 if code in {'network_budget_exhausted','download_queue_full'} else 409 if code in {
                'model_references_active','model_files_busy','revision_conflict','idempotency_conflict','plan_changed','return_context_stale','shared_source_changed','shared_budget_changed'
            } else 422
        elif isinstance(exc, HTTPException):
            status = 413 if exc.code == 413 else 404 if exc.code == 404 else 400
            code = "input_too_large" if status == 413 else "missing_entity" if status == 404 else "invalid_schema"
        else:
            # No arbitrary exception string, paths, SQL, request data or traceback.
            # A programming failure is not evidence of retryable storage I/O.
            code, status = "internal_error", 500
        if request.path.startswith('/v1/'):
            kind='authentication_error' if status==401 else 'permission_error' if status==403 else 'rate_limit_error' if status==429 else 'server_error' if status>=500 else 'invalid_request_error'
            return jsonify({'error':{'message':getattr(exc,'public_message',code),'type':kind,'code':code,'param':None,**getattr(exc,'response_details',{})}}),status
        out = {
            "schema_version": 1,
            "code": code,
            "message": getattr(exc, "public_message", code),
            "retryable": status == 503,
            "correlation_id": new_id(),
        }
        if isinstance(exc,BackendError):
            out.update(outcome='unknown' if exc.unknown else 'unavailable',primary_code=exc.code,cleanup_errors=list(exc.cleanup_errors))
        if code=='function_info_private':
            field = getattr(exc,'details',{}).get('field')
            if isinstance(field,str) and len(field)<=256 and re.fullmatch(
                    r'summary|(?:inputs|outputs):[\w.]+',field):
                out['details']={'field':field}
        if code=='model_storage_limit':
            storage=getattr(exc,'details',{}).get('storage')
            numbers={'used_bytes','quota_bytes','existing_staging_bytes','staging_bytes','managed_copy_bytes','free_disk_bytes','reserve_bytes','deduplicated_bytes'}
            flags={'quota_exceeded','disk_exceeded'}
            if isinstance(storage,dict) and all(type(storage.get(k)) is int and storage[k]>=0 for k in numbers) and all(type(storage.get(k)) is bool for k in flags):
                out['details']={'storage':{k:storage[k] for k in numbers|flags}}
        if code=='model_exceeds_memory_limit' and hasattr(exc,'details'):out['details']=exc.details
        if code in {'process_columns_missing','process_header_unverified','process_file_contract'}:
            detail=getattr(exc,'details',None)
            if isinstance(detail,dict) and isinstance(detail.get('filename'),str):
                out['details']={'filename':detail['filename']}
                columns=detail.get('columns')
                if isinstance(columns,list) and all(isinstance(c,str) for c in columns):
                    out['details']['columns']=columns
        if code in {'task_unsupported_input','task_pages_exceeded','task_limit_exceeded'}:
            details=getattr(exc,'details',None);field=details.get('field') if isinstance(details,dict) else None
            if field in {'input.audio','input.document','input.images','input.image','options.pages'}:out['details']={'field':field}
        if code.startswith('preset_'):
            details=getattr(exc,'details',None);field=details.get('field') if isinstance(details,dict) else None
            if isinstance(field,str) and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*(?:\.(?:[A-Za-z_][A-Za-z0-9_]*|[0-9]+))*',field):out['details']={'field':field}
        if code.startswith('home_'):
            details=getattr(exc,'details',None);field=details.get('field') if isinstance(details,dict) else None
            if isinstance(field,str) and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*(?:\.(?:[A-Za-z_][A-Za-z0-9_]*|[0-9]+))*',field):out['details']={'field':field}
        if isinstance(exc,BoundaryError) and exc.rejection is not None:
            out["rejection"] = api_output("DefinitiveRejection",exc.rejection)
        if hasattr(exc, "resource_refusal"):
            out["resource_refusal"] = exc.resource_refusal
        if revision is not None:
            out["current_revision"] = revision
        return jsonify({"error": out, "installation_id": auth.installation, "generation": auth.generation}), status

    @app.get("/")
    @app.get("/local.html")
    async def index() -> Response:
        return await asset("local.html")

    @app.get("/appearance.js")
    async def appearance() -> Response:
        no_query()
        # A blocking, same-origin head script restores the home preference
        # before paint without changing any integrity-checked asset bytes.
        # This public identity/preference was previously embedded in root HTML.
        theme=service.experience.preferences().get('theme','dark')
        script=('(()=>{document.documentElement.dataset.installation='+json.dumps(auth.installation)+
                ';document.documentElement.dataset.theme='+json.dumps('light' if theme=='light' else 'dark')+';})();\n')
        return Response(script,content_type='text/javascript; charset=utf-8')

    @app.get("/assets/<path:name>")
    async def asset(name: str) -> Response:
        if name not in manifest["files"]:
            raise LocalFailure("missing_entity", 404)
        raw = public.joinpath(name).read_bytes()
        if hashlib.sha256(raw).hexdigest() != manifest["files"][name]:
            raise LocalFailure("asset_integrity", 503)
        suffix = name.rsplit(".", 1)[-1]
        mime = {
            "html": "text/html",
            "js": "text/javascript",
            "css": "text/css",
            "svg": "image/svg+xml",
            "png": "image/png",
        }.get(suffix, "application/octet-stream")
        return Response(raw, content_type=mime + ("; charset=utf-8" if suffix in {"html", "js", "css"} else ""))

    @app.post(prefix + "/bootstrap/exchange")
    async def exchange() -> Response:
        value = await body({"code", "installation_id", "generation"})
        if not isinstance(value["code"], str) or re.fullmatch(r"[0-9]{8}", value["code"]) is None:
            # Invalid code still consumes an attempt, without reflecting input.
            value["code"] = "invalid"
        token, session = auth.exchange(value["code"], value["installation_id"], value["generation"])
        g.local_session = session
        return set_cookie(jsonify(envelope(session_view())), token)

    @app.post(prefix+'/bootstrap/launcher')
    async def launcher_exchange():
        no_query();request.max_content_length=4096
        fields={'ticket','installation_id','generation'}
        if request.mimetype=='application/json':value=await body(fields);navigate=False
        elif request.mimetype=='application/x-www-form-urlencoded':
            form=await request.form
            if set(form)!=fields or any(len(form.getlist(k))!=1 for k in form):raise PersonalError(ErrorCode.INVALID_SCHEMA)
            value=dict(form);navigate=True
        else:raise PersonalError(ErrorCode.UNSUPPORTED_FORMAT)
        token,session=auth.exchange_ticket(value['ticket'],value['installation_id'],value['generation'])
        g.local_session=session
        # A redirect retains cross-site Fetch Metadata from the file POST.
        # Start a same-origin document first, then replace its URL without a
        # credential. All subsequent requests keep the normal origin boundary.
        response=Response('<!doctype html><meta charset="utf-8"><title>Opening Personal</title><p>Opening Personal…</p><script src="/assets/local/launcher-complete.js"></script>',content_type='text/html; charset=utf-8') if navigate else jsonify(envelope(session_view()))
        return set_cookie(response,token)

    @app.get(prefix+'/desktop')
    async def desktop_status():
        from .desktop import status
        return jsonify(envelope(status(service.store.home)))
    @app.post(prefix+'/desktop/<action>')
    async def desktop_action(action):
        from .desktop import install,uninstall,status,paths,_write
        from .local_python.service import PythonFailure
        value=await body(None)
        service.local_python._mutation()
        try:
            if action=='install' and value=={}:await asyncio.to_thread(install,service.store.home)
            elif action=='uninstall' and value=={}:await asyncio.to_thread(uninstall,service.store.home)
            elif action=='autostart' and set(value)=={'enabled'} and type(value['enabled']) is bool:
                from .desktop import set_autostart
                await asyncio.to_thread(set_autostart,service.store.home,value['enabled'])
            else:raise PythonFailure('invalid_desktop',422,'Choose install, uninstall or autostart.')
        except (OSError,ValueError) as exc:raise PythonFailure('desktop_unavailable',422,str(exc)) from None
        return jsonify(envelope(status(service.store.home)))

    @app.get(prefix+'/chat-providers')
    async def chat_providers():
        return jsonify(envelope(service.chats.providers()))
    @app.post(prefix+'/chat-providers')
    async def chat_provider_create():
        return jsonify(envelope(await asyncio.to_thread(service.chats.add_provider,await body(None))))
    @app.post(prefix+'/chat-providers/<entity>/test')
    async def chat_provider_test(entity):
        await body(set())
        return jsonify(envelope(await asyncio.to_thread(service.chats.test_provider,entity)))
    @app.post(prefix+'/chat-providers/<entity>/probe')
    async def chat_provider_probe(entity):
        return jsonify(envelope(await asyncio.to_thread(service.chats.probe_model,entity,await body(None))))
    @app.delete(prefix+'/chat-providers/<entity>')
    async def chat_provider_delete(entity):
        await body(set())
        return jsonify(envelope(service.chats.delete_provider(entity)))
    @app.post(prefix+'/fleet-access/<verb>')
    async def fleet_access(verb):
        from .fleet_access import access
        return jsonify(envelope(await asyncio.to_thread(access,service,verb,await body(None))))

    @app.get(prefix+'/fleet-chat/models')
    async def fleet_chat_models():
        from .fleet_chat import local
        return jsonify(envelope(await asyncio.to_thread(local,service,"catalog",{})))

    @app.post(prefix+'/fleet-chat/prepare')
    async def fleet_chat_prepare():
        from .fleet_chat import local
        return jsonify(envelope(await asyncio.to_thread(local,service,"prepare",await body(None))))

    @app.post(prefix+'/fleet-chat/<entity>/<verb>')
    async def fleet_chat_command(entity,verb):
        from .fleet_chat import local
        if verb not in ("submit","refresh","cancel","discard","close_missing"):
            raise LocalFailure("invalid_schema",400)
        return jsonify(envelope(await asyncio.to_thread(local,service,verb,await body(None),entity)))

    @app.get(prefix+'/chats')
    async def chats():
        return jsonify(envelope(await asyncio.to_thread(service.chats.list)))
    @app.post(prefix+'/chats')
    async def chat_create():
        return jsonify(envelope(await asyncio.to_thread(service.chats.create,await body(None))))
    @app.get(prefix+'/chats/<entity>')
    async def chat_get(entity):
        return jsonify(envelope(await asyncio.to_thread(service.chats.get,entity)))

    @app.get(prefix+'/chats/<entity>/workspace')
    async def chat_workspace_get(entity):
        return jsonify(envelope(await asyncio.to_thread(service.chats.workspace,entity)))

    @app.post(prefix+'/chats/<entity>/workspace')
    async def chat_workspace_set(entity):
        return jsonify(envelope(await asyncio.to_thread(service.chats.workspace,entity,await body(None))))
    @app.get(prefix+'/chats/<entity>/messages/<message_id>/details')
    async def chat_message_details(entity,message_id):
        return jsonify(envelope(await asyncio.to_thread(service.chats.message_details,entity,message_id)))
    @app.get(prefix+'/chats/<entity>/settings')
    async def chat_settings(entity):
        return jsonify(envelope(await asyncio.to_thread(service.chats.settings,entity)))
    @app.post(prefix+'/chats/<entity>/settings/preview')
    async def chat_settings_preview(entity):
        return jsonify(envelope(await asyncio.to_thread(service.chats.settings,entity,await body(None))))
    @app.patch(prefix+'/chats/<entity>')
    async def chat_update(entity):
        return jsonify(envelope(await asyncio.to_thread(service.chats.update,entity,await body(None))))
    @app.delete(prefix+'/chats/<entity>')
    async def chat_delete(entity):
        return jsonify(envelope(await asyncio.to_thread(service.chats.delete,entity,await body(None))))
    @app.get(prefix+'/chats/<entity>/export')
    async def chat_export(entity):
        return jsonify(envelope(await asyncio.to_thread(service.chats.export,entity)))
    @app.post(prefix+'/chats/<entity>/attachment-task')
    async def chat_attachment_task(entity):
        return jsonify(envelope(await asyncio.to_thread(service.chats.attachment_task,entity,await body(None))))
    @app.post(prefix+'/chats/<entity>/task')
    async def chat_task_command(entity):
        from .task_chat import command
        return jsonify(envelope(await asyncio.to_thread(command,service.chats,entity,await body(None))))

    @app.post(prefix+'/chats/<entity>/send')
    async def chat_send(entity):
        value=await body(None)
        if isinstance(value,dict) and (value.get('edit_last') or value.get('regenerate')) and 'expected_turn' not in value:
            from .chat import fail
            fail('turn_changed','Refresh the conversation and select the message again.',409)
        return jsonify(envelope(await asyncio.to_thread(service.chats.send,entity,value)))
    @app.post(prefix+'/chats/<entity>/stop')
    async def chat_stop(entity):
        return jsonify(envelope(await asyncio.to_thread(service.chats.stop,entity,await body(None))))

    @app.post(prefix+'/chats/<entity>/queue')
    async def chat_queue_action(entity):
        return jsonify(envelope(await asyncio.to_thread(service.chats.queue_action,entity,await body(None))))

    @app.post(prefix+'/chats/<entity>/decision')
    async def chat_decision(entity):
        return jsonify(envelope(await asyncio.to_thread(service.chats.decision,entity,await body(None))))
    @app.post(prefix+'/chats/<entity>/answer')
    async def chat_answer(entity):
        return jsonify(envelope(await asyncio.to_thread(service.chats.answer,entity,await body(None))))
    @app.get(prefix+'/experience/starters')
    async def experience_starters():
        from .experience import starter_models
        return jsonify(envelope(starter_models((await asyncio.to_thread(service.local_ai.catalog))['profiles'])))
    @app.get(prefix+'/experience/starter-status')
    async def experience_starter_status():
        from .experience import starter_status
        return jsonify(envelope(starter_status((await asyncio.to_thread(service.local_ai.catalog))['profiles'])))
    @app.route(prefix+'/experience/external-mcp', methods=['GET','POST'])
    async def external_connections():
        no_query()
        client=service.external_mcp
        if request.method=='POST':
            return jsonify(envelope(await asyncio.to_thread(client.edit,await body(None))))
        return jsonify(envelope(await asyncio.to_thread(client.view)))

    @app.post(prefix+'/experience/external-mcp/<operation>/decision')
    async def external_decision(operation):
        no_query()
        return jsonify(envelope(await asyncio.to_thread(service.external_mcp.decide,operation,await body(None))))

    @app.route(prefix+'/experience/proxy', methods=['GET','POST'])
    async def proxy_settings():
        from .outbound import settings
        no_query()
        change = await body(None) if request.method == 'POST' else None
        if change is not None:service.local_python._mutation()
        return jsonify(envelope(await asyncio.to_thread(settings,service.store,change)))

    @app.route(prefix+'/experience/languages', methods=['GET', 'POST'])
    async def interface_languages():
        from .interface_languages import languages
        no_query()
        change = await body(None) if request.method == 'POST' else None
        return jsonify(envelope(await asyncio.to_thread(languages, service.store, change)))

    @app.get(prefix+'/experience/preferences')
    async def experience_preferences():
        return jsonify(envelope(service.experience.preferences()))
    @app.get(prefix+'/experience/home')
    async def experience_home():
        no_query()
        return jsonify(envelope(await asyncio.to_thread(service.experience.home)))
    @app.post(prefix+'/experience/home')
    async def experience_home_save():
        no_query()
        return jsonify(envelope(await asyncio.to_thread(service.experience.home,await body(None))))
    @app.post(prefix+'/experience/preferences')
    async def experience_preferences_save():
        return jsonify(envelope(service.experience.preferences(await body(None))))
    @app.get(prefix+'/experience/setup')
    async def experience_setup():
        return jsonify(envelope(service.experience.setup()))
    @app.get(prefix+'/experience/recovery')
    async def experience_recovery():
        return jsonify(envelope(service.runtime_session.notice))
    @app.post(prefix+'/experience/recovery/dismiss')
    async def experience_recovery_dismiss():
        await body(set());service.runtime_session.dismiss()
        return jsonify(envelope({'dismissed':True}))
    @app.post(prefix+'/experience/setup')
    async def experience_setup_save():
        return jsonify(envelope(service.experience.setup(await body(None))))
    @app.post(prefix+'/experience/setup/offer')
    async def experience_setup_offer():
        await body(set())
        return jsonify(envelope(service.experience.offer()))
    @app.post(prefix+'/experience/server/<action>')
    async def experience_server(action):
        if action not in {'test','connect'}:raise PersonalError(ErrorCode.MISSING_ENTITY)
        return jsonify(envelope(await asyncio.to_thread(service.experience.server,await body(None),connect=action=='connect')))

    @app.get(prefix + "/session")
    async def session() -> Response:
        nonlocal session_checks
        session_checks += 1
        return jsonify(envelope(session_view()))

    @app.delete(prefix + "/session")
    async def logout() -> Response:
        if await request.get_data():
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        # A separate home may share a host whose strict-resource authority
        # belongs to another installation. This session cannot own its grants.
        if service.boundary.bound:service.boundary.revoke(resource_actor()["actor_id"])
        auth.logout(request.cookies.get(cookie_name, ""))
        response = jsonify(envelope({"logged_out": True}))
        response.delete_cookie(cookie_name, path=prefix, httponly=True, samesite="Strict")
        return response

    @app.post(prefix + "/session/rotate")
    async def rotate() -> Response:
        if await request.get_data():
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        token, session = auth.rotate(request.cookies.get(cookie_name, ""))
        g.local_session = session
        return set_cookie(jsonify(envelope(session_view())), token)

    def trusted_capabilities():
        from .skills import enabled as manual_enabled
        legacy = service.capabilities()
        ready = service.local_python.environment.status()['state'] == 'ready'
        model_ready = service.native_models.view()['state'] == 'ready' or any(service.local_ai.model(entity)['state']=='ready' for entity in service.local_ai.models)
        chat_ready=any('chat' in service.local_ai.profile(entity)['tasks'] and service.local_ai.model(entity)['state']=='ready' for entity in service.local_ai.models)
        allowed = not service.restore_pending15 and not getattr(service, '_closing', False)
        native_setup = any(model['downloadable'] for model in service.native_models.catalog())
        def feature(available, reason, notice):
            return {'implemented': True, 'available': bool(available and allowed), 'qualified': False,
                    'reason': None if available and allowed else reason, 'version': 1,
                    'trust_mode': 'trusted_local', 'notice': notice}
        sandbox=getattr(service.local_python,'sandbox',None)
        docker=sandbox.status() if sandbox else {'available':False,'ready':False,'reason':'Docker source execution is unavailable in this controller.'}
        execution = feature(ready, 'python_setup_required', 'Runs on this computer with your user permissions. Not a sandbox.')
        return {**legacy, 'execution': execution,
                **({'fleet_chat':feature(True,None,'One message through the selected Server.')} if getattr(service,'fleet_chat',None) else {}),
                'processes':{**legacy['processes'],'available':bool(allowed and legacy['processes']['available']),
                    'workspace_version':1,'presentation_version':1,'conversation_context_version':1,
                    'reason':legacy['processes']['reason'] if allowed else 'personal_unavailable'},
                'sources':{**legacy['sources'],'available':bool(allowed and legacy['sources']['available']),
                    'reason':legacy['sources']['reason'] if allowed else 'personal_unavailable'},
                'agents':{**feature(chat_ready,'model_setup_required','Agents use a Ready chat model and only their approved Function versions; each Function keeps its reviewed execution mode.'),
                    **({'manual_skills':1} if manual_enabled() else {}),
                    'management':{'version':1,'default_enabled':False,'mcp_exposed':False,
                        'process_format':'spl.personal.process.v1','scope':'exact_saved_version_grant',
                        'schedule_targets':['function','agent','preset','process']}},
                'registry_functions':{**feature(True,'personal_unavailable','Versioned Functions can be reviewed and approved. Running checks the selected Python or Docker runtime.'),'versioned': True, 'mcp_transports': ['stdio','streamable-http']},
                'admission11':feature(True,'personal_unavailable','Local models, Functions and Agents share resource admission and accounting. This does not claim OS hard limits.'),
                'scheduler':{**legacy['scheduler'],'available':bool(service.engine is not None and allowed),'reason':'once_daily_skip300_no_overlap' if service.engine is not None else 'advanced_vm_schedule_setup_required','trust_mode':'advanced_vm'},
                'trusted_local_python': execution, 'docker_sandbox':{'implemented':sandbox is not None,'available':docker['ready'] and allowed,'reason':docker['reason'],'trust_mode':'docker_sandbox','notice':'Container limits enforced by Docker'},
                'inference': feature(model_ready, 'model_setup_required', 'Resource checks and usage tracking. Not OS-enforced limits.'),
                'model_preparation': feature(native_setup, 'model_setup_unavailable', 'Resource checks and usage tracking. Not OS-enforced limits.'),
                'approved_solutions_mcp': feature(True, 'personal_unavailable', 'Only explicitly approved owner or Docker-sandboxed Function versions are exposed.')}

    @app.get(prefix + "/capabilities")
    async def capabilities() -> Response:
        return jsonify(
            envelope(
                {
                    "capabilities": trusted_capabilities(),
                    "advanced_vm_capabilities": service.capabilities(),
                    "http_design_revision": 9,
                    "storage_schema": SCHEMA_VERSION,
                    "storage_design_revision": 8,
                    "device_fleet": fleet_manifest(),
                    "fleet_console": {"contract":"spl.device_fleet.console/v1","schema_min":1,"schema_max":1},
                    "fleet_offline": offline_manifest(),
                    "wire_schema": 1,
                    "wire_design_revision": 3,
                    "version": distribution_version('splime'),
                    "static_build": manifest["build_sha256"],
                }
            )
        )

    @app.post(prefix + '/fleet/v1/negotiate')
    async def fleet_negotiation():
        no_query()
        return jsonify(envelope(fleet_negotiate(await body(None))))

    @app.post(prefix + '/fleet/v1/contracts')
    async def fleet_attachment():
        no_query()
        return jsonify(envelope(service.fleet_contracts.attach(await body({'server_run_id', 'request'}))))

    @app.get(prefix + '/fleet/v1/operations/<key>')
    async def fleet_readback(key):
        no_query()
        return jsonify(envelope(service.fleet_contracts.read(key)))

    @app.post(prefix + '/fleet/v1/operations/<key>/refresh')
    async def fleet_refresh(key):
        no_query()
        await body(set())
        return jsonify(envelope(service.fleet_contracts.refresh(key)))

    @app.post(prefix + '/fleet/v1/tasks')
    async def fleet_delivery_submit():
        no_query()
        return jsonify(envelope(service.fleet_delivery.submit(await body(None))))

    @app.get(prefix + '/fleet/v1/tasks/<key>')
    async def fleet_delivery_read(key):
        no_query()
        return jsonify(envelope(service.fleet_delivery.read(key)))

    @app.post(prefix + '/fleet/v1/tasks/<key>/refresh')
    async def fleet_delivery_refresh(key):
        no_query();await body(set())
        return jsonify(envelope(service.fleet_delivery.read(key,refresh=True)))

    @app.post(prefix + '/fleet/v1/tasks/<key>/cancel')
    async def fleet_delivery_cancel(key):
        no_query();await body(set())
        return jsonify(envelope(service.fleet_delivery.cancel(key)))

    def fleet_generation112():
        return request.headers.get('X-SPL-Fleet-Generation')

    @app.get(prefix + '/fleet/v1/console/connections')
    async def fleet_console_connections():
        no_query()
        return jsonify(envelope(await asyncio.to_thread(service.fleet_console.connections,)))

    @app.post(prefix + '/fleet/v1/console/select')
    async def fleet_console_select():
        no_query()
        return jsonify(envelope(await asyncio.to_thread(service.fleet_console.select,await body({'connection_id'}),generation=fleet_generation112())))

    @app.get(prefix + '/fleet/v1/console')
    async def fleet_console_view():
        no_query()
        return jsonify(envelope(await asyncio.to_thread(service.fleet_console.view,generation=fleet_generation112())))

    @app.post(prefix + '/fleet/v1/console/intents')
    async def fleet_console_prepare():
        no_query()
        return jsonify(envelope(await asyncio.to_thread(service.fleet_console.prepare,await body(None),generation=fleet_generation112())))

    @app.get(prefix + '/fleet/v1/console/intents/<key>')
    async def fleet_console_read(key):
        no_query()
        return jsonify(envelope(await asyncio.to_thread(service.fleet_console.read,key,generation=fleet_generation112())))

    @app.post(prefix + '/fleet/v1/console/intents/<key>/deliver')
    async def fleet_console_deliver(key):
        no_query();await body(set())
        return jsonify(envelope(await asyncio.to_thread(service.fleet_console.deliver,key,generation=fleet_generation112())))

    @app.post(prefix + '/fleet/v1/console/intents/<key>/cancel')
    async def fleet_console_cancel(key):
        no_query();await body(set())
        return jsonify(envelope(await asyncio.to_thread(service.fleet_console.cancel,key,generation=fleet_generation112())))

    @app.post(prefix + '/fleet/v1/console/intents/<key>/result')
    async def fleet_console_result(key):
        no_query();await body(set())
        return jsonify(envelope(await asyncio.to_thread(service.fleet_console.result,key,generation=fleet_generation112())))

    @app.get(prefix + '/fleet/v1/console/intents/<key>/terminal-recovery')
    async def fleet_terminal_status115(key):
        no_query()
        return jsonify(envelope(await asyncio.to_thread(service.fleet_console.terminal_status,key,generation=fleet_generation112())))

    @app.post(prefix + '/fleet/v1/console/intents/<key>/terminal-recovery')
    async def fleet_terminal_authorize115(key):
        no_query()
        value=await body({'command_id','run_id','attempt_id','digest','target'})
        return jsonify(envelope(await asyncio.to_thread(service.fleet_console.terminal_authorize,key,value,generation=fleet_generation112())))

    @app.get(prefix + '/fleet/v1/offline')
    async def fleet_offline_view():
        no_query()
        return jsonify(envelope(await asyncio.to_thread(service.fleet_console.offline_view,generation=fleet_generation112())))

    @app.post(prefix + '/fleet/v1/offline/schedules')
    async def fleet_offline_save_schedule():
        no_query()
        return jsonify(envelope(await asyncio.to_thread(service.fleet_console.offline_save_schedule,await body(None),generation=fleet_generation112())))

    @app.post(prefix + '/fleet/v1/offline/schedules/<schedule_id>/command')
    async def fleet_offline_schedule_command(schedule_id):
        no_query()
        return jsonify(envelope(await asyncio.to_thread(service.fleet_console.offline_schedule_command,schedule_id,await body(None),generation=fleet_generation112())))

    @app.post(prefix + '/fleet/v1/offline/grants')
    async def fleet_offline_issue_grant():
        no_query()
        return jsonify(envelope(await asyncio.to_thread(service.fleet_console.offline_issue_grant,await body(None),generation=fleet_generation112())))

    @app.get(prefix + '/fleet/v1/offline/grants/<grant_id>')
    async def fleet_offline_read_grant(grant_id):
        no_query()
        return jsonify(envelope(await asyncio.to_thread(service.fleet_console.offline_read_grant,grant_id,generation=fleet_generation112())))

    @app.post(prefix + '/fleet/v1/offline/grants/<grant_id>/revoke')
    async def fleet_offline_revoke_grant(grant_id):
        no_query()
        return jsonify(envelope(await asyncio.to_thread(service.fleet_console.offline_revoke_grant,grant_id,await body(None),generation=fleet_generation112())))

    def hr_envelope(kind: str, data: Any) -> dict[str, Any]:
        return envelope(api_output(kind,data))

    def resource_actor() -> dict[str, str]:
        return {"owner_id": service.store.owner_id, "actor_id": hashlib.sha256(g.local_session.family.encode()).hexdigest(), "role": "owner"}

    async def hr_body() -> dict[str, Any]:
        if request.mimetype != "application/json":
            raise BoundaryError("invalid_schema",400)
        raw = await request.get_data()
        if len(raw)>65536:
            raise BoundaryError("input_too_large",413)
        value=loads(raw,max_bytes=65536)
        if not isinstance(value,dict):raise BoundaryError("invalid_schema",400)
        return value

    @app.get(prefix + "/resource-boundary/capability")
    async def hr_capability() -> Response:
        return jsonify(hr_envelope("CapabilityStatus",service.boundary.capability()))

    @app.get(prefix + "/resource-boundary/policy")
    async def hr_policy() -> Response:
        return jsonify(hr_envelope("BoundaryState",service.boundary.status()))

    @app.post(prefix + "/resource-boundary/previews")
    async def hr_preview() -> Response:
        try:return jsonify(hr_envelope("PreviewOutput",service.boundary.preview(await hr_body(),resource_actor())))
        except ValueError as e:raise BoundaryError("invalid_policy",400) from e

    @app.post(prefix + "/resource-boundary/operations")
    async def hr_apply() -> Response:
        return jsonify(hr_envelope("JournalReceipt",service.boundary.apply(await hr_body(),resource_actor())))

    @app.post(prefix + "/resource-boundary/force")
    async def hr_force() -> Response:
        v=closed(await hr_body(),{"request","confirmed"})
        return jsonify(hr_envelope('JournalReceipt',service.boundary.force_apply(v['request'],resource_actor(),v['confirmed'])))

    @app.get(prefix + "/resource-boundary/operations/<key>")
    async def hr_operation(key: str) -> Response:
        return jsonify(hr_envelope("JournalReceipt",service.boundary.operation(key)))

    @app.post(prefix + "/resource-boundary/operations/<key>/<action>")
    async def hr_operation_action(key: str, action: str) -> Response:
        v=await hr_body();actor=resource_actor()
        if action=="cancel-pending":out=service.boundary.cancel(key,v,actor)
        elif action in ("continue","reconcile"):
            closed(v,set())
            out=service.boundary.advance(key,actor) if action=="continue" else service.boundary.reconcile(key,actor)
        else:raise BoundaryError("missing_entity",404)
        return jsonify(hr_envelope("JournalReceipt",out))

    @app.post(prefix + "/resource-boundary/revalidate")
    async def hr_revalidate() -> Response:
        closed(await hr_body(),set())
        return jsonify(hr_envelope("BoundaryState",service.boundary.revalidate(resource_actor())))

    @app.get(prefix + "/resource-boundary/events")
    async def hr_events() -> Response:
        value=request.args.get("after","0")
        if not re.fullmatch(r"[0-9]{1,12}",value):raise BoundaryError("invalid_schema",400)
        return jsonify(hr_envelope("BoundaryEvents",service.boundary.events(int(value))))

    @app.get(prefix + '/workload-profiles')
    async def workload_profiles():
        from .workload_limits import profiles
        return jsonify(envelope(profiles(service)))

    @app.put(prefix + '/workload-profiles')
    async def workload_profile_save():
        from .workload_limits import profiles
        return jsonify(envelope(profiles(service,await body(None))))

    @app.get(prefix + "/resources")
    async def resources() -> Response:
        service.host.reconcile()
        service.sync_host_gates()
        value = service.host.resources()
        from .launch_options import preferences
        value['launch_preferences'] = preferences(value['policy']['limits'])
        from .resource_defaults import presets, performance_cores
        value['resource_presets'] = presets(value['inventory'], selected=service.local_ai.selected_demands())
        value['performance_cores'] = performance_cores()
        value['shared_gpu_memory'] = sys.platform == 'darwin'
        from .workload_limits import profiles
        value['workload_profiles']=profiles(service)
        from spl.hardware import hardware
        value['gpu_devices'] = service.local_ai.hardware_view()['gpus']
        value['dedicated_gpu_memory_limit_supported'] = any(g.get('available') and not g.get('unified_memory') for g in value['gpu_devices'])
        value['model_pool'] = service.local_ai.runtime()
        value['model_storage_bytes'] = service.models.files.storage_bytes() + service.local_ai.storage_bytes()
        value['media_storage'] = service.media.usage()
        python_usage = service.local_python.usage()
        model_usage = service.native_models.reservation()
        current_model_usage = service.local_ai.reservation()
        model_usage = {k: model_usage[k] + current_model_usage[k] for k in model_usage}
        value['trusted_local_usage'] = {key: python_usage[key] + model_usage[key] for key in python_usage}
        for target, key in [('committed_memory_bytes', 'memory_bytes'), ('cpu_millicores', 'cpu_millicores'), ('processes', 'processes')]:
            value['usage'][target] += value['trusted_local_usage'][key]
        limits = value['policy']['limits']
        value['over_limit'] = value['over_limit'] or value['usage']['committed_memory_bytes'] > limits['memory_cap_bytes'] or any(value['usage'][key] > limits[key] for key in ['cpu_millicores', 'processes'])
        return jsonify(envelope(value))

    @app.get(prefix + "/resource-policy")
    async def resource_policy() -> Response:
        return jsonify(envelope(service.host.policy()))

    @app.patch(prefix + "/resource-policy")
    async def update_resource_policy() -> Response:
        return jsonify(
            envelope(
                service.host.mutate(
                    "policy", await body({"schema_version", "operation_id", "expected_revision", "limits"})
                )
            )
        )

    @app.get(prefix + "/resource-operations/<operation_id>")
    async def resource_operation(operation_id: str) -> Response:
        receipt = service.host.operation(operation_id)
        if receipt["kind"] == "lifecycle":
            service.sync_host_gates()
        return jsonify(envelope(receipt))

    @app.get(prefix + "/execution")
    async def execution_state() -> Response:
        service.host.reconcile()
        return jsonify(envelope(service.sync_host_gates()))

    @app.post(prefix + "/execution")
    async def execution_intent() -> Response:
        receipt = service.host.mutate(
            "lifecycle", await body({"schema_version", "operation_id", "expected_revision", "action"})
        )
        service.store._hit("host_lifecycle_after_commit")
        service.sync_host_gates()
        return jsonify(envelope(receipt))

    @app.post(prefix + "/resource-assessments")
    async def resource_assessment() -> Response:
        from spl.daemon.host_assessment import assess

        return jsonify(
            envelope(
                assess(
                    service.host,
                    await body({"schema_version", "profile", "hardware_id", "policy_revision", "estimate"}),
                )
            )
        )

    @app.get(prefix + "/plans")
    async def plans() -> Response:
        return jsonify(envelope(service.registry.plans()))

    async def model_body(keys: set[str]) -> dict[str,Any]:
        value = await body(keys | {'schema_version'})
        if type(value['schema_version']) is not int or value['schema_version'] != 1:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        return value

    @app.get(prefix + '/models')
    async def model_catalog() -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.model_catalog_view)))

    @app.get(prefix + '/parallel-profiles')
    async def parallel_profiles_view() -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.parallel.view)))

    @app.post(prefix + '/parallel-profiles/preview')
    async def parallel_profiles_preview() -> Response:
        v=await model_body({'expected_revision','action','profile_id'})
        return jsonify(envelope(await asyncio.to_thread(service.parallel.preview,v)))

    @app.post(prefix + '/parallel-profiles/commit')
    async def parallel_profiles_commit() -> Response:
        v=await model_body({'operation_id','preview_id','preview_digest','expected_revision'})
        return jsonify(envelope(await asyncio.to_thread(service.parallel.commit,v)))

    @app.get(prefix + '/parallel-profiles/operations/<operation_id>')
    async def parallel_profiles_operation(operation_id: str) -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.parallel.operation,operation_id)))

    @app.get(prefix + '/model-runtime')
    async def model_runtime_view() -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.inference.view)))

    @app.post(prefix + '/model-preparation-plans')
    async def preparation_plan() -> Response:
        v = await model_body({'profile_id','profile_revision','settings','return_context'})
        return jsonify(envelope(await asyncio.to_thread(service.inference.plan, v['profile_id'],v['profile_revision'],v['settings'],v['return_context'])))

    @app.post(prefix + '/model-preparations')
    async def prepare_model() -> Response:
        v = await model_body({'operation_id','plan_id','digest'})
        return jsonify(envelope(await asyncio.to_thread(service.inference.prepare,v['operation_id'],v['plan_id'],v['digest'])))

    @app.post(prefix + '/model-preparations/<operation_id>/close-unaccepted')
    async def close_preparation(operation_id: str) -> Response:
        v = await model_body({'plan_id','digest'})
        return jsonify(envelope(await asyncio.to_thread(service.inference.prepare,operation_id,v['plan_id'],v['digest'],close_unaccepted=True)))

    @app.post(prefix + '/model-runtime/load')
    async def load_model() -> Response:
        v = await model_body({'operation_id','profile_id','profile_revision','settings'})
        return jsonify(envelope(await asyncio.to_thread(service.inference.load,v['operation_id'],v['profile_id'],v['profile_revision'],v['settings'])))

    @app.post(prefix + '/model-runtime/unload')
    async def unload_model() -> Response:
        v = await model_body({'operation_id','generation'})
        return jsonify(envelope(await asyncio.to_thread(service.inference.unload,v['operation_id'],v['generation'])))

    @app.post(prefix + '/model-runtime/recheck')
    async def recheck_model() -> Response:
        v = await model_body({'operation_id','profile_id','profile_revision','settings'})
        return jsonify(envelope(await asyncio.to_thread(service.inference.load,v['operation_id'],v['profile_id'],v['profile_revision'],v['settings'],recheck=True)))

    @app.post(prefix + '/model-runtime/reconcile')
    async def reconcile_model() -> Response:
        await model_body(set())
        return jsonify(envelope(await asyncio.to_thread(service.inference.reconcile)))

    @app.get(prefix + '/model-runtime/operations/<operation_id>')
    async def runtime_operation(operation_id: str) -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.inference.operation,operation_id)))

    @app.post(prefix + '/model-runtime/operations/<operation_id>/cancel')
    async def cancel_runtime_operation(operation_id: str) -> Response:
        await model_body(set())
        return jsonify(envelope(await asyncio.to_thread(service.inference.cancel,operation_id)))

    @app.post(prefix + '/model-inference-sequence')
    async def inference_sequence09() -> Response:
        v=await body({'operation_id','generation','requests'})
        return jsonify(envelope(await asyncio.to_thread(service.inference.infer_sequence,v['operation_id'],v['generation'],v['requests'])))

    @app.post(prefix + '/model-inference-arm')
    async def inference_arm() -> Response:
        v=await body({'operation_id','generation','request'})
        return jsonify(envelope(await asyncio.to_thread(service.inference.infer_arm,v['operation_id'],v['generation'],v['request'])))

    @app.post(prefix + '/model-inference')
    async def model_inference() -> Response:
        v = await model_body({'operation_id','generation','prompt','schema','max_tokens','thinking','native_tools'})
        return jsonify(envelope(await asyncio.to_thread(service.inference.infer,v['operation_id'],v['generation'],v['prompt'],v['schema'],v['max_tokens'],thinking=v['thinking'],native_tools=v['native_tools'])))

    @app.get(prefix + '/model-runtime/operations/<operation_id>/events')
    async def runtime_events(operation_id: str) -> Response:
        # Same session/Origin/generation checks as all Local API requests.
        service.inference.operation(operation_id)
        stream_token = request.cookies.get(cookie_name)
        async def stream():
            seq = 0
            sent_bytes = 0
            try:
                for _ in range(600):
                    auth.session(stream_token)
                    for event in await asyncio.to_thread(service.inference.events,operation_id,seq):
                        seq = event['seq']
                        frame = 'data: ' + canonical(envelope(event)).decode() + '\n\n'
                        sent_bytes += len(frame.encode())
                        if sent_bytes > 1 << 20:
                            raise ModelError('runtime_stream_limit')
                        yield frame
                    state, boundary = await asyncio.to_thread(service.inference.event_boundary, operation_id)
                    if state in {'completed','failed','unavailable','cancelled','paused','unknown'} and seq >= boundary:
                        return
                    if seq < boundary:
                        continue
                    await asyncio.sleep(.1)
            finally:
                receipt = service.inference.operation(operation_id)
                if receipt['kind'] == 'inference' and receipt['state'] in {'accepted','generating'}:
                    await asyncio.to_thread(service.inference.cancel,operation_id)
        response = Response(stream(), content_type='text/event-stream')
        response.timeout = 65
        return response

    @app.post(prefix + '/model-source-plans')
    async def model_source_plan() -> Response:
        v = await model_body({'profile_id','profile_revision'})
        return jsonify(envelope(await asyncio.to_thread(service.models.candidate_plan,v['profile_id'],v['profile_revision'])))

    @app.post(prefix + '/model-download-consents')
    async def model_download_consent() -> Response:
        v = await model_body({'plan_id','digest','envelope'})
        return jsonify(envelope(await asyncio.to_thread(service.models.approve_plan,v['plan_id'],v['digest'],v['envelope'])))

    @app.post(prefix + '/model-attempt-grants')
    async def model_attempt_grant() -> Response:
        v = await model_body({'plan_id','digest','sha256','authorization'})
        return jsonify(envelope(await asyncio.to_thread(service.models.approve_attempt,v['plan_id'],v['digest'],v['sha256'],v['authorization'])))

    @app.post(prefix + '/model-download-plans')
    async def model_download_plan() -> Response:
        value = await model_body({'profile_id','profile_revision','settings','return_context'})
        result = await asyncio.to_thread(service.models.plan,value['profile_id'],value['profile_revision'],value['settings'],value['return_context'])
        return jsonify(envelope(result))

    @app.get(prefix + '/model-download-plans/<plan_id>')
    async def saved_model_plan(plan_id: str) -> Response:
        validate('personal_id',plan_id)
        with service.store.transaction() as conn:
            row = conn.execute('SELECT body FROM model_download_plans WHERE id=?',(plan_id,)).fetchone()
        if row is None:
            raise ModelError('plan_missing')
        return jsonify(envelope(loads(row[0])))

    @app.post(prefix + '/model-downloads')
    async def model_download_accept() -> Response:
        value = await model_body({'operation_id','plan_id','digest'})
        result = await asyncio.to_thread(service.models.accept,value['operation_id'],value['plan_id'],value['digest'])
        return jsonify(envelope(result))

    @app.get(prefix + '/model-downloads')
    async def model_downloads() -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.models.operations)))

    @app.get(prefix + '/model-downloads/<operation_id>')
    async def model_download_receipt(operation_id: str) -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.models.operation,operation_id)))

    @app.post(prefix + '/model-downloads/<operation_id>/commands')
    async def model_download_command(operation_id: str) -> Response:
        value = await model_body({'command_id','action','expected_revision'})
        result = await asyncio.to_thread(service.models.command,operation_id,value['command_id'],value['action'],value['expected_revision'])
        return jsonify(envelope(result))

    @app.post(prefix + '/model-downloads/<operation_id>/close-unaccepted')
    async def model_download_close(operation_id: str) -> Response:
        value = await model_body({'plan_id','digest'})
        result = await asyncio.to_thread(service.models.accept,operation_id,value['plan_id'],value['digest'],close_unaccepted=True)
        return jsonify(envelope(result))

    @app.post(prefix + '/model-installations/<installation_id>/delete-preview')
    async def model_delete_preview(installation_id: str) -> Response:
        await model_body(set())
        return jsonify(envelope(await asyncio.to_thread(service.models.delete_preview,installation_id)))

    @app.post(prefix + '/model-file-deletions')
    async def model_delete_files() -> Response:
        value = await model_body({'operation_id','plan_id','digest'})
        result = await asyncio.to_thread(service.models.delete_files,value['operation_id'],value['plan_id'],value['digest'])
        return jsonify(envelope(result))

    @app.get(prefix + '/execution-profile')
    async def execution_profile09() -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.host.execution_profile)))

    @app.post(prefix + '/execution-profile')
    async def select_execution_profile09() -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.select_execution_profile,await body({'schema_version','operation_id','expected_revision','mode','decision_ref'}))))

    @app.get(prefix + '/execution-rules')
    async def rules09() -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.context.policies.view)))

    @app.post(prefix + '/execution-rules/drafts')
    async def save_rules09() -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.context.policies.save,await body(None))))

    @app.post(prefix + '/execution-rules/preview')
    async def preview_rules09() -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.context.policies.preview,await body({'reference','expected_active_revision'}))))

    @app.post(prefix + '/execution-rules/activate')
    async def activate_rules09() -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.context.policies.activate,await body({'operation_id','reference','expected_active_revision','preview_digest'}))))

    @app.post(prefix + '/execution-rules/revoke')
    async def revoke_rules09() -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.context.policies.retire,await body({'operation_id','reference'}))))

    @app.get(prefix + '/context-workspace')
    async def context_workspace13() -> Response:
        return jsonify(envelope(service.context.workspace()))

    @app.post(prefix + '/context-components/state')
    async def context_component_state18() -> Response:
        from .context_components18 import change
        return jsonify(envelope(await asyncio.to_thread(change,service.context,await body({'operation_id','target','expected_revision','enabled'}))))

    @app.get(prefix + '/installation-plan')
    async def installation_plan15() -> Response:
        from .deployment15 import managed_plan
        return jsonify(envelope(dict(resource_composition=managed_plan(service.host),restore_rebind_required=service.restore_pending15,maintenance_pending=(service.store.home/'maintenance15.json').exists(),strict_host_total=False)))

    @app.post(prefix + '/context-retention/preview')
    async def context_retention_preview15() -> Response:
        from .context_retention15 import preview
        return jsonify(envelope(await asyncio.to_thread(preview,service.context,await body({'kind','target'}))))

    @app.post(prefix + '/context-retention/delete')
    async def context_retention_delete15() -> Response:
        from .context_retention15 import remove
        return jsonify(envelope(await asyncio.to_thread(remove,service.context,await body({'operation_id','preview_id','preview_digest'}))))

    @app.post(prefix + '/context-retention/resume')
    async def context_retention_resume15() -> Response:
        from .context_retention15 import resume
        return jsonify(envelope(await asyncio.to_thread(resume,service.context,await body({'operation_id'}))))

    @app.get(prefix + '/context-operations/<operation_id>')
    async def context_command09(operation_id: str) -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.context.policies.command,operation_id)))

    @app.post(prefix + '/context-corpora/preview')
    async def context_corpus_preview() -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.context.corpus_preview,await body({'sources'}))))

    @app.post(prefix + '/context-corpora/prepare')
    async def context_corpus_prepare() -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.context.prepare_corpus,await body({'operation_id','sources','manifest_digest'}))))

    @app.get(prefix + '/context-jobs/<operation_id>')
    async def context_job(operation_id: str) -> Response:
        if service.context.retrieval is None:raise ModelError('xerj_component_not_prepared')
        return jsonify(envelope(await asyncio.to_thread(service.context.retrieval.job,operation_id)))

    @app.post(prefix + '/context-jobs/<operation_id>/checkpoint')
    async def context_checkpoint(operation_id: str) -> Response:
        q=await body({'command_id'})
        return jsonify(envelope(await asyncio.to_thread(service.context.checkpoint,operation_id,**q)))

    @app.post(prefix + '/context-jobs/<operation_id>/reconcile')
    async def context_reconcile(operation_id: str) -> Response:
        q=await body({'command_id','checkpoint_id'})
        return jsonify(envelope(await asyncio.to_thread(service.context.reconcile,operation_id,**q)))

    @app.get(prefix + '/context-sources')
    async def context_sources() -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.context.sources.list)))

    @app.post(prefix + '/context-sources')
    async def context_source_save() -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.context.sources.save,await body({'operation_id','id','expected_revision','name','content_base64'}))))

    @app.post(prefix + '/context-sources/revoke')
    async def context_source_revoke() -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.context.sources.revoke,await body({'operation_id','reference'}))))

    @app.get(prefix + '/context-source-folders')
    async def context_folder_list() -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.context.sources.folder_list)))

    @app.post(prefix + '/context-source-folders')
    async def context_folder_grant() -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.context.sources.folder_grant,await body({'exclusions', 'operation_id', 'path', 'limits'}))))

    @app.post(prefix + '/context-source-folders/preview')
    async def context_folder_preview() -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.context.sources.folder_preview,await body({'grant_ref'}))))

    @app.post(prefix + '/context-source-folders/ingest')
    async def context_folder_ingest() -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.context.sources.folder_ingest,await body({'grant_ref', 'operation_id', 'selected', 'preview_digest'}))))

    @app.post(prefix + '/context-source-folders/revoke')
    async def context_folder_revoke() -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.context.sources.folder_revoke,await body({'operation_id', 'grant_ref'}))))

    @app.get(prefix + '/tasks/<task_id>/context')
    async def task_context09(task_id: str) -> Response:
        t=await asyncio.to_thread(service.store.task,task_id)
        ref=t['context'].get('context_plan_digest')
        if ref is None:raise PersonalError(ErrorCode.PIN_MISSING)
        return jsonify(envelope(await asyncio.to_thread(service.context.task_view,task_id)))

    @app.get(prefix + '/tasks/<task_id>/tool-view')
    async def task_tool_view09(task_id: str) -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.context.result_view,task_id)))

    @app.get(prefix + '/context-capabilities')
    async def context_capabilities09() -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.context.capabilities)))

    @app.post(prefix + '/model-recommendations')
    async def recommendations09() -> Response:
        q=await body(None)
        if set(q)-{'purpose','language','manual','required_capabilities','privacy','priority','behavior_filter'}:raise PersonalError(ErrorCode.INVALID_SCHEMA)
        return jsonify(envelope(await asyncio.to_thread(service.context.router.recommendations,**q)))

    @app.get(prefix + "/drafts")
    async def drafts() -> Response:
        return jsonify(envelope(service.drafts()))

    @app.get(prefix + '/native-schedules')
    async def native_schedules_list():
        return jsonify(envelope(await asyncio.to_thread(service.native_schedules.list)))

    @app.get(prefix + '/native-schedules/receipts/<operation>')
    async def native_schedule_receipt(operation):
        return jsonify(envelope(await asyncio.to_thread(service.native_schedules.receipt,operation)))

    @app.post(prefix + '/native-schedules')
    async def native_schedule_save():
        return jsonify(envelope(await asyncio.to_thread(service.native_schedules.save,await body(None))))

    @app.post(prefix + '/native-schedules/<sid>/change')
    async def native_schedule_change(sid):
        return jsonify(envelope(await asyncio.to_thread(service.native_schedules.change,sid,await body(None))))

    @app.get(prefix + '/schedule-settings')
    async def schedule_settings10() -> Response:
        return jsonify(envelope(service.scheduler.settings()))

    @app.put(prefix + '/schedule-settings')
    async def schedule_settings_put10() -> Response:
        return jsonify(envelope(service.scheduler.settings(await body({'timezone'}))))

    @app.post(prefix + '/calendar-preview')
    async def calendar_preview10() -> Response:
        from .calendar10 import calendar,instants,describe
        from .schedules10 import iso
        from itertools import islice
        q=await body({'calendar'});cal=calendar(q['calendar'])
        return jsonify(envelope({'calendar':cal,'preview':[describe(t,cal['timezone']) for t in islice(instants(cal,after=iso(service.scheduler.clock())),5)]}))

    @app.get(prefix + '/schedules')
    async def schedules10() -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.scheduler.list)))

    @app.get(prefix + '/schedules/<sid>')
    async def schedule_view10(sid: str) -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.scheduler.view,sid)))

    @app.post(prefix + '/schedules')
    async def schedule_save10() -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.scheduler.save,await body(None))))

    @app.post(prefix + '/schedules/<sid>/change')
    async def schedule_change10(sid: str) -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.scheduler.change,sid,await body(None))))

    @app.post(prefix + '/schedules/<sid>/run-now')
    async def schedule_run10(sid: str) -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.scheduler.run_now,sid,await body(None))))

    @app.get(prefix + '/inbox')
    async def inbox_get10() -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.scheduler.inbox)))

    @app.post(prefix + '/inbox')
    async def inbox_post10() -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.scheduler.inbox,await body(None))))

    @app.post(prefix + '/inbox/<key>/close-unaccepted')
    async def inbox_close10(key: str) -> Response:
        await body(set())
        return jsonify(envelope(await asyncio.to_thread(service.scheduler.resolve_initial,key,close_unaccepted=True)))

    @app.get(prefix + '/input-drafts/<scope>')
    async def input_get10(scope: str) -> Response:
        return jsonify(envelope(service.scheduler.input(scope)))

    @app.put(prefix + '/input-drafts/<scope>')
    async def input_put10(scope: str) -> Response:
        return jsonify(envelope(service.scheduler.input(scope,await body(None))))

    @app.post(prefix + '/tasks/<task_id>/schedule-template')
    async def schedule_from_task10(task_id: str) -> Response:
        await body(set())
        t=service.store.task(task_id);s=t['accepted_snapshot']
        return jsonify(envelope({'draft_id':s['draft_id'],'draft_revision':s['draft_revision']}))

    def tasks08() -> Any:
        from .task_executor import TaskExecutor
        if not isinstance(service.engine,TaskExecutor):raise PersonalError(ErrorCode.RUNTIME_UNAVAILABLE)
        return service.engine

    @app.post(prefix + '/task-attachments')
    async def task_attachment() -> Response:
        return jsonify(envelope(await asyncio.to_thread(tasks08().upload,await body({'name','content_base64'}))))

    @app.post(prefix + '/task-drafts')
    async def save_task_draft() -> Response:
        return jsonify(envelope(await asyncio.to_thread(tasks08().save,await body(None))))

    @app.post(prefix + '/task-intents')
    async def task_intent() -> Response:
        return jsonify(envelope(await asyncio.to_thread(tasks08().intent,await body({'request_key','request_digest','draft_id','draft_revision','core_version_id','summary_digest'}))))

    @app.post(prefix + '/tasks/<task_id>/replan-preview')
    async def task_replan_preview09(task_id: str) -> Response:
        return jsonify(envelope(await asyncio.to_thread(tasks08().replan_preview,task_id,await body({'expected_revision','context_options'}))))

    @app.post(prefix + '/tasks/<task_id>/replan')
    async def task_replan09(task_id: str) -> Response:
        return jsonify(envelope(await asyncio.to_thread(tasks08().replan,task_id,await body({'operation_id','preview_digest'}))))

    @app.post(prefix + '/tasks/<task_id>/answer')
    async def answer_task(task_id: str) -> Response:
        return jsonify(envelope(await asyncio.to_thread(tasks08().answer,task_id,await body({'expected_revision','question_id','question_revision','operation_key','text'}))))

    @app.post(prefix + '/tasks/<task_id>/new-draft')
    async def new_task_from(task_id: str) -> Response:
        await body(set());return jsonify(envelope(await asyncio.to_thread(tasks08().lineage,task_id)))

    @app.post(prefix + '/tasks/<task_id>/resume')
    async def resume_task08(task_id: str) -> Response:
        value=await body({'expected_revision'});return jsonify(envelope(tasks08().resume(task_id,value['expected_revision'])))

    @app.get(prefix + '/tasks/<task_id>/result-file')
    async def task_result_file(task_id: str) -> Response:
        import base64
        result=service.task_result(task_id);raw=service.store.read_artifact(result['artifact']['id'])
        return jsonify(envelope({'name':'task-result.json','content_base64':base64.b64encode(raw).decode(),'sha256':result['artifact']['sha256'],'media_type':'application/json'}))

    @app.post(prefix + "/drafts")
    async def save() -> Response:
        return jsonify(envelope(service.save(await body({"id", "expected_revision", "text", "core_version_id"}))))

    @app.get(prefix + "/drafts/<draft_id>")
    async def draft(draft_id: str) -> Response:
        return jsonify(envelope(service.draft_view(service.store.draft(draft_id))))

    @app.post(prefix + "/intents")
    async def intent() -> Response:
        return jsonify(
            envelope(
                service.intent(
                    await body(
                        {
                            "request_key",
                            "request_digest",
                            "draft_id",
                            "draft_revision",
                            "core_version_id",
                            "summary_digest",
                        }
                    )
                )
            )
        )

    @app.get(prefix + "/intents/pending")
    async def pending() -> Response:
        return jsonify(envelope(service.pending()))

    @app.get(prefix + "/operations")
    async def history() -> Response:
        with service.store.transaction() as conn:
            rows = [
                (r[0], r[1])
                for r in conn.execute(
                    "SELECT key,digest FROM operations WHERE caller=? AND operation='admit' ORDER BY rowid DESC LIMIT 100",
                    (service.store.owner_id,),
                )
            ]
        return jsonify(envelope([service.outcome(k, d) for k, d in rows]))

    @app.get(prefix + "/operations/<key>")
    async def operation(key: str) -> Response:
        if set(request.args) != {"digest"} or len(request.args.getlist("digest")) != 1:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        return jsonify(envelope(service.outcome(key, request.args["digest"])))

    @app.post(prefix + "/operations/<key>/admit")
    async def admission(key: str) -> Response:
        return jsonify(envelope(service.admit(key, (await body({"digest"}))["digest"])))

    @app.post(prefix + "/operations/<key>/close")
    async def close(key: str) -> Response:
        return jsonify(envelope(service.close_intent(key, (await body({"digest"}))["digest"])))

    @app.get(prefix + "/tasks")
    async def tasks() -> Response:
        if set(request.args) - {'archived'} or len(request.args.getlist('archived')) > 1:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        return jsonify(envelope(service.tasks(request.args.get('archived','false'))))

    @app.post(prefix + "/tasks/<task_id>/archive")
    async def archive_task(task_id: str) -> Response:
        value = await body({'archived','expected_revision'})
        integer(value['expected_revision'], minimum=1)
        return jsonify(envelope(service.store.archive(task_id, archived=value['archived'], expected_revision=value['expected_revision'])))

    @app.get(prefix + "/tasks/<task_id>")
    async def task(task_id: str) -> Response:
        return jsonify(envelope(service.task_view(task_id)))

    @app.post(prefix + "/tasks/<task_id>/dispatch")
    async def dispatch(task_id: str) -> Response:
        return jsonify(
            envelope(
                service.dispatch_task(
                    task_id, await body({"expected_revision", "capability_version", "profile_digest"})
                )
            )
        )

    @app.post(prefix + "/tasks/<task_id>/retry")
    async def retry_task(task_id: str) -> Response:
        return jsonify(
            envelope(
                service.dispatch_task(
                    task_id,
                    await body({"expected_revision", "capability_version", "profile_digest", "previous_attempt_id"}),
                    retry=True,
                )
            )
        )

    @app.post(prefix + "/tasks/<task_id>/cancel")
    async def cancel_task(task_id: str) -> Response:
        value = await body({"expected_revision"})
        integer(value["expected_revision"], minimum=1)
        return jsonify(envelope(service.context.accounting.cancel(task_id,value['expected_revision']) if service.context.accounting.for_task(task_id) else service.dispatch_engine().cancel(task_id,value['expected_revision'])))

    @app.post(prefix + "/tasks/<task_id>/reconcile")
    async def reconcile_task(task_id: str) -> Response:
        await body(set())
        return jsonify(envelope(service.dispatch_engine().reconcile(task_id, allow_recovery=True)))

    @app.get(prefix + "/tasks/<task_id>/result")
    async def task_result(task_id: str) -> Response:
        return jsonify(envelope(service.task_result(task_id)))

    @app.get(prefix + "/tasks/<task_id>/events")
    async def events(task_id: str) -> Response:
        validate("personal_id", task_id)
        if set(request.args) - {"after"} or len(request.args.getlist("after")) > 1:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        raw = request.args.get("after", "0")
        if re.fullmatch(r"[0-9]{1,16}", raw) is None:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        after = int(raw)
        integer(after)
        return jsonify(envelope([public_event(event) for event in service.store.events(task_id, after=after)]))

    async def criteria_body(keys):
        if request.mimetype != 'application/json': raise PersonalError(ErrorCode.UNSUPPORTED_FORMAT)
        return closed(loads(await request.get_data(), max_bytes=workload_limits(service)['request_bytes']), keys)

    @app.post(prefix + '/solution-suites')
    async def save_solution_suite() -> Response:
        from .solution_qualification12 import SUITE_KEYS
        return jsonify(envelope(service.solution_qualification.save_suite(await criteria_body(SUITE_KEYS))))

    @app.get(prefix + '/solution-suites/<entity>/revisions/<int:revision>')
    async def solution_suite(entity: str, revision: int) -> Response:
        if request.args: raise PersonalError(ErrorCode.INVALID_SCHEMA)
        return jsonify(envelope(service.solution_qualification.get_suite(entity, revision)))

    @app.post(prefix + '/solution-qualification-requests')
    async def create_solution_qualification_request() -> Response:
        from .solution_qualification12 import REQUEST_KEYS
        return jsonify(envelope(service.solution_qualification.create_request(await criteria_body(REQUEST_KEYS))))

    @app.get(prefix + '/solution-qualification-requests/<entity>')
    async def solution_qualification_request(entity: str) -> Response:
        if request.args: raise PersonalError(ErrorCode.INVALID_SCHEMA)
        return jsonify(envelope(service.solution_qualification.get_request(entity)))

    @app.post(prefix + '/solution-qualification-attempts')
    async def create_qualification_attempt() -> Response:
        return jsonify(envelope(await asyncio.to_thread(service.qualification_attempts.create, await criteria_body({'operation_id','id','request_id'}))))

    @app.get(prefix + '/solution-qualification-attempts/<entity>')
    async def qualification_attempt(entity: str) -> Response:
        if request.args: raise PersonalError(ErrorCode.INVALID_SCHEMA)
        return jsonify(envelope(service.qualification_attempts.get(entity)))

    @app.get(prefix + '/solution-qualification-requests/<entity>/attempts')
    async def qualification_attempts(entity: str) -> Response:
        if request.args: raise PersonalError(ErrorCode.INVALID_SCHEMA)
        return jsonify(envelope(service.qualification_attempts.list(entity)))

    @app.post(prefix + '/solution-qualification-attempts/<entity>/<action>')
    async def qualification_attempt_command(entity: str, action: str) -> Response:
        if action not in {'advance','cancel','reconcile','finalize'}: raise PersonalError(ErrorCode.INVALID_SCHEMA)
        value=await criteria_body({'operation_id','expected_revision'})
        return jsonify(envelope(await asyncio.to_thread(getattr(service.qualification_attempts,action),entity,value)))

    @app.get(prefix + '/solution-drafts/<entity>/criteria')
    async def solution_criteria(entity: str) -> Response:
        if request.args: raise PersonalError(ErrorCode.INVALID_SCHEMA)
        return jsonify(envelope(service.solution_qualification.for_solution(entity)))

    @app.get(prefix + '/mcp/connections/options')
    async def mcp14_options():
        if set(request.args) - {'query'}: raise PersonalError(ErrorCode.INVALID_SCHEMA)
        return jsonify(envelope(service.mcp.options(request.args.get('query',''))))

    @app.get(prefix + '/mcp/connections')
    async def mcp14_list():
        no_query()
        return jsonify(envelope(service.mcp.list()))

    @app.post(prefix + '/mcp/connections')
    async def mcp14_create():
        result=service.mcp.create(await criteria_body({'operation_id','id','name','exports','budget_limits','expires_at'}))
        service.mcp.activate_control()
        return jsonify(envelope(result))

    @app.get(prefix + '/mcp/connections/<entity>')
    async def mcp14_get(entity):
        no_query()
        return jsonify(envelope(service.mcp.get(entity)))

    @app.get(prefix + '/mcp/connections/<entity>/config')
    async def mcp14_config(entity):
        no_query()
        return jsonify(envelope(service.mcp.config(entity)))

    @app.get(prefix + '/mcp/connections/<entity>/operations/<key>')
    async def mcp14_operation(entity,key):
        no_query()
        return jsonify(envelope(service.mcp.operation(entity,key)))

    @app.post(prefix + '/mcp/connections/<entity>/<action>')
    async def mcp14_change(entity,action):
        if action=='check':
            await body(set())
            result=await asyncio.to_thread(service.mcp.check,entity)
        elif action=='test':
            value=await criteria_body({'operation_key','solution_ref','arguments'})
            result=await asyncio.to_thread(service.mcp.test,entity,value)
        elif action in {'disable','revoke','rebind','revoke-execution'}:
            result=service.mcp.change(entity,action,await body({'operation_id','expected_revision'}))
        else: raise PersonalError(ErrorCode.INVALID_SCHEMA)
        return jsonify(envelope(result))

    @app.get(prefix + '/solution-drafts/options')
    async def solution_draft_options() -> Response:
        if request.args:raise PersonalError(ErrorCode.INVALID_SCHEMA)
        return jsonify(envelope(service.solutions.options()))

    @app.get(prefix + '/solution-drafts')
    async def solution_drafts() -> Response:
        if request.args:raise PersonalError(ErrorCode.INVALID_SCHEMA)
        return jsonify(envelope(service.solutions.list()))

    @app.post(prefix + '/solution-drafts')
    async def save_solution_draft() -> Response:
        return jsonify(envelope(service.solutions.save(await body({'operation_id','id','expected_revision','manifest'}))))

    @app.get(prefix + '/solution-drafts/<entity>')
    async def solution_draft(entity: str) -> Response:
        if request.args:raise PersonalError(ErrorCode.INVALID_SCHEMA)
        return jsonify(envelope(service.solutions.get(entity)))

    @app.get(prefix + '/solution-drafts/<entity>/revisions/<int:revision>')
    async def solution_draft_revision(entity: str,revision: int) -> Response:
        if request.args:raise PersonalError(ErrorCode.INVALID_SCHEMA)
        return jsonify(envelope(service.solutions.get(entity,revision)))

    @app.post(prefix + '/solution-drafts/<entity>/archive')
    async def archive_solution_draft(entity: str) -> Response:
        return jsonify(envelope(service.solutions.archive(entity,await body({'operation_id','expected_revision'}))))

    @app.post(prefix + '/solution-authoring/preview')
    async def solution_authoring_preview():
        from .solution_authoring85 import preview
        return jsonify(envelope(await asyncio.to_thread(preview,service,await criteria_body({'operation_id','description','model_ref'}))))

    @app.post(prefix + '/solution-resolver/search')
    async def solution_resolver_search() -> Response:
        return jsonify(envelope(service.solution_execution.search(await body({'query','arguments'}))))

    @app.post(prefix + '/solution-resolver/describe')
    async def solution_resolver_describe() -> Response:
        return jsonify(envelope(service.solution_execution.describe(await body({'solution_ref'}))))

    @app.get(prefix + '/solution-operations/<entity>')
    async def solution_operation13(entity):
        validate('personal_id',entity)
        if request.args:raise PersonalError(ErrorCode.INVALID_SCHEMA)
        with service.store.transaction() as c:
            row=c.execute('SELECT result FROM solution12_commands WHERE id=? AND owner_id=? AND project_id=?',(entity,service.store.owner_id,service.store.project_id)).fetchone()
        if row is None:raise PersonalError(ErrorCode.RECEIPT_PENDING)
        from .database import decode
        return jsonify(envelope(decode(row[0])))

    @app.post(prefix + '/solution-sources/inspect')
    async def solution_source_inspect():
        from .source_signature import inspect_source
        value=await criteria_body({'text','entrypoint'});limits=workload_limits(service)
        if isinstance(value.get('text'),str) and len(value['text'].encode())>limits['source_bytes']:
            from .local_python.service import PythonFailure
            raise PythonFailure('input_too_large',413,f"The source has {len(value['text'].encode())} UTF-8 bytes; the active workload profile allows {limits['source_bytes']}. Increase Source bytes in Resources, save the profile, then retry inspection. Your code has not run.")
        from .function_info import enabled
        return jsonify(envelope(inspect_source(value,limits=limits,preview=enabled())))

    @app.post(prefix + '/solution-sources')
    async def solution_source():
        return jsonify(envelope(await asyncio.to_thread(service.solution_sources.intake,await criteria_body({'operation_id','request','provenance'}))))

    @app.get(prefix + '/solution-sources/<entity>')
    async def solution_source_read(entity):
        if request.args:raise PersonalError(ErrorCode.INVALID_SCHEMA)
        return jsonify(envelope(service.solution_sources.get(entity)))

    @app.post(prefix + '/solution-drafts/<entity>/<action>')
    async def solution_lifecycle_command(entity: str,action: str) -> Response:
        if action in {'approve','retire','revoke'}:
            value=await criteria_body({'operation_id','expected_revision','manifest_digest','expected_state_revision'})
            return jsonify(envelope(service.solution_lifecycle.change(entity,action,value)))
        if action=='compose':
            value=loads(await request.get_data(),max_bytes=16384)
            if request.mimetype!='application/json':raise PersonalError(ErrorCode.UNSUPPORTED_FORMAT)
            return jsonify(envelope(service.solution_execution.compose(entity,value)))
        if action not in {'test','run','promote','generate','export'}:raise PersonalError(ErrorCode.INVALID_SCHEMA)
        await body(set());service.solutions.unavailable(entity)
        raise AssertionError('unreachable')

    @app.route('/mcp', methods=['POST', 'GET', 'DELETE'])
    async def registry_mcp_http():
        if request.method == 'GET':
            return Response(status=405)  # JSON-response Streamable HTTP; no SSE stream.
        session_id = request.headers.get('Mcp-Session-Id')
        if len(request.headers.getlist('Mcp-Session-Id')) > 1 or session_id and len(session_id) > 128:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        if request.method == 'DELETE':
            with service.registry_mcp.lock:
                entry = service.registry_mcp.sessions.get(session_id)
                if entry is None or entry['connection'] != g.registry_mcp_connection['id']:
                    raise LocalFailure('mcp_session_missing', 404)
                service.registry_mcp.sessions.pop(session_id)
            return Response(status=200)
        if request.mimetype!='application/json':raise PersonalError(ErrorCode.UNSUPPORTED_FORMAT)
        raw=await request.get_data();message=loads(raw,max_bytes=14<<20)
        if len(raw)>BODY_BYTES and not (type(message) is dict and message.get('method')=='tools/call' and isinstance(message.get('params'),dict) and message['params'].get('name')=='splime_media_put'):
            raise PersonalError(ErrorCode.INPUT_TOO_LARGE)
        identity, result = await asyncio.to_thread(service.registry_mcp.protocol,
            g.registry_mcp_connection['id'], session_id, message, distribution_version('splime'))
        response = jsonify(result) if result is not None else Response(status=202)
        if identity is not None:
            response.headers['Mcp-Session-Id'] = identity
        return response

    @app.post(prefix + '/registry/mcp/rpc')
    async def registry_mcp_owner_rpc():
        from .registry_mcp_service import NativeBackend
        value = await body(None)
        if set(value) not in ({'method','params'}, {'method','params','functions_only'}) or type(value.get('functions_only',False)) is not bool or not isinstance(value['method'], str) or not isinstance(value['params'], dict):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        return jsonify(envelope(await asyncio.to_thread(NativeBackend(service,functions_only=value.get('functions_only',False)).call, value['method'], value['params'])))

    @app.post(prefix + '/registry/mcp/connections')
    async def registry_mcp_create():
        return jsonify(envelope(service.registry_mcp.create(await body(None))))

    @app.get(prefix + '/registry/mcp/connections')
    async def registry_mcp_connections():
        return jsonify(envelope(service.registry_mcp.list()))

    @app.get(prefix + '/registry/mcp/config')
    async def registry_mcp_stdio_config():
        from .registry_mcp_config import config
        return jsonify(envelope(config(service.store.home)))

    @app.get(prefix + '/registry/mcp/connections/<entity>/config')
    async def registry_mcp_config(entity):
        return jsonify(envelope(service.registry_mcp.config(entity, auth.origin)))

    @app.post(prefix + '/registry/mcp/connections/<entity>/revoke')
    async def registry_mcp_revoke(entity):
        return jsonify(envelope(service.registry_mcp.revoke(entity, await body({'operation_id'}))))

    @app.get(prefix + '/skills/intents/<key>')
    async def skill_receipt(key):
        from .skill_intents import status
        if 'X-Splime-Source' in request.headers:
            raise LocalFailure('skill_scope',403)
        return jsonify(envelope(await asyncio.to_thread(status, service.agents, key)))

    @app.get(prefix + '/skills/intents/<key>/slot')
    async def skill_slot(key):
        from .skill_intents import slot
        if 'X-Splime-Source' in request.headers:
            raise LocalFailure('skill_scope',403)
        args = request.args
        if (set(args) != {'agent','skill','revision','fingerprint','generation'}
                or any(len(args.getlist(k)) != 1 for k in args)
                or any(not (args[k].isascii() and args[k].isdecimal() and len(args[k]) <= 16)
                       for k in ('generation','revision'))):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        selection = dict(id=args['skill'], revision=int(args['revision']), fingerprint=args['fingerprint'])
        return jsonify(envelope(await asyncio.to_thread(slot, service.agents, key, args['agent'],
                                                         selection, int(args['generation']))))

    @app.post(prefix + '/skills/intents')
    async def skill_intent():
        from .skill_intents import update
        if 'X-Splime-Source' in request.headers:
            raise LocalFailure('skill_scope',403)
        return jsonify(envelope(await asyncio.to_thread(update, service.agents, await body(None))))

    @app.post(prefix + '/skills/runs')
    async def skill_turn():
        value=await body(None)
        if 'intent' in value and type(value['intent']) is not dict:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        intent=value.pop('intent', None)
        value=closed(value, {'operation_id','agent_id','prompt','selection'})
        if not value.get('selection') or 'X-Splime-Source' in request.headers:
            raise LocalFailure('skill_scope',403)
        selection=value.pop('selection')
        return jsonify(envelope(await asyncio.to_thread(service.agents.start,value,manual_skill=selection,skill_intent=intent)))

    @app.get(prefix + '/skills')
    async def skill_catalog():
        from .skills import catalog
        return jsonify(envelope(await asyncio.to_thread(catalog, service.agents,
            include_intents='X-Splime-Source' not in request.headers)))

    @app.get(prefix + '/skills/<entity>')
    async def skill_inspect(entity):
        from .skills import inspect
        return jsonify(envelope(await asyncio.to_thread(inspect, service.agents, entity)))

    @app.post(prefix + '/skills')
    async def skill_command():
        from .skills import command
        return jsonify(envelope(await asyncio.to_thread(command, service.agents, await body(None))))

    @app.get(prefix + '/agents')
    async def agents_list():
        return jsonify(envelope(service.agents.list(all_versions=request.args.get('versions')=='all')))

    @app.post(prefix + '/agents')
    async def agents_create():
        return jsonify(envelope(await asyncio.to_thread(service.agents.publish, await body(None))))

    @app.get(prefix + '/agents/runs')
    async def agent_runs():
        return jsonify(envelope(service.agents.history()))

    @app.post(prefix + '/agents/runs')
    async def agent_run():
        # Descriptive provenance only; the owner/session/CSRF authority is unchanged.
        caller={'kind':'sdk','owner_id':service.store.owner_id} if request.headers.get('X-Splime-Source')=='sdk' else None
        return jsonify(envelope(await asyncio.to_thread(service.agents.start, await body(None),caller=caller)))

    @app.get(prefix + '/agents/runs/<entity>')
    async def agent_status(entity):
        return jsonify(envelope(service.agents.status(entity)))

    @app.post(prefix + '/agents/runs/<entity>/cancel')
    async def agent_cancel(entity):
        await body(set())
        return jsonify(envelope(service.agents.cancel(entity)))

    @app.post(prefix + '/agents/runs/<entity>/continue')
    async def agent_continue(entity):
        return jsonify(envelope(await asyncio.to_thread(service.agents.continue_run,entity,await body(None))))

    @app.post(prefix + '/agents/runs/<entity>/queue')
    async def agent_queue_action(entity):
        return jsonify(envelope(await asyncio.to_thread(service.agents.queue_action,entity,await body(None))))

    @app.post(prefix + '/agents/runs/<entity>/decision')
    async def agent_decision(entity):
        return jsonify(envelope(await asyncio.to_thread(service.agents.decision,entity,await body(None))))

    @app.post(prefix + '/agents/runs/<entity>/answer')
    async def agent_answer(entity):
        return jsonify(envelope(await asyncio.to_thread(service.agents.answer,entity,await body(None))))

    @app.get(prefix + '/agents/<entity>')
    async def agent_get(entity):
        return jsonify(envelope(service.agents.get(entity)))

    @app.get(prefix + '/agents/<entity>/versions')
    async def agent_versions(entity):
        return jsonify(envelope(service.agents.versions(entity)))

    @app.post(prefix + '/agents/<entity>/approve')
    async def agent_approve(entity):
        return jsonify(envelope(await asyncio.to_thread(service.agents.approval,entity,await body(None))))

    @app.post(prefix + '/agents/<entity>/revoke')
    async def agent_revoke(entity):
        return jsonify(envelope(await asyncio.to_thread(service.agents.approval,entity,await body(None),approve=False)))

    @app.get(prefix + '/local-ai/imports/contracts')
    async def import_task_contracts():
        from .task_import_bundle import contracts
        return jsonify(envelope(await asyncio.to_thread(contracts,service.local_ai.imports)))

    @app.get(prefix + '/native-task-history')
    async def native_task_history():
        from .native_history import page
        if any(len(request.args.getlist(k))!=1 for k in request.args):raise PersonalError(ErrorCode.INVALID_SCHEMA)
        return jsonify(envelope(await asyncio.to_thread(page,service,dict(request.args))))

    @app.get(prefix + '/function-tasks')
    async def unified_function_tasks():
        from .function_tasks import list_tasks
        if request.args.getlist('view') not in ([],['summary']):raise PersonalError(ErrorCode.INVALID_SCHEMA)
        return jsonify(envelope(await asyncio.to_thread(list_tasks, service, summary=request.args.get('view')=='summary')))

    @app.get(prefix + '/function-tasks/<entity>')
    async def unified_function_task(entity):
        from .function_tasks import task
        return jsonify(envelope(await asyncio.to_thread(task, service, entity)))

    @app.post(prefix + '/function-tasks/<entity>/cancel')
    async def unified_function_task_cancel(entity):
        from .function_tasks import task
        return jsonify(envelope(await asyncio.to_thread(task, service, entity, cancel=True)))

    @app.get(prefix + '/functions/migration')
    async def function_migration():
        return jsonify(envelope(service.local_python.functions.migration()))

    @app.get(prefix+'/functions/generated-drafts/cleanup')
    async def function_draft_preview():
        return jsonify(envelope(await asyncio.to_thread(service.local_python.functions.draft_cleanup_preview)))
    @app.post(prefix+'/functions/generated-drafts/cleanup')
    async def function_draft_delete():
        return jsonify(envelope(await asyncio.to_thread(service.local_python.functions.delete_drafts,await body(None))))

    @app.get(prefix + '/functions')
    async def functions():
        if request.args.get('versions')=='all':return jsonify(envelope(service.local_python.functions.list(all_versions=True)))
        versions = service.local_python.list('solutions')
        heads = {}
        for saved in versions:
            heads.setdefault(saved['function_id'], saved)
        return jsonify(envelope(list(heads.values())))

    @app.post(prefix + '/functions')
    async def function_create():
        return jsonify(envelope(service.local_python.save(await body(None))))

    @app.get(prefix + '/functions/<entity>')
    async def function_get(entity):
        if set(request.args) - {'version'} or request.args.get('version', 'pinned') not in {'pinned', 'latest'}:
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        return jsonify(envelope(service.local_python.functions.get(entity, latest=request.args.get('version') == 'latest')))

    @app.get(prefix + '/functions/<entity>/info')
    async def function_info_read(entity):
        from .function_info import read
        return jsonify(envelope(await asyncio.to_thread(read, service.local_python, entity)))

    @app.post(prefix + '/functions/<entity>/info')
    async def function_info_change(entity):
        from .function_info import change
        return jsonify(envelope(await asyncio.to_thread(change, service.local_python, entity, await body(None))))

    @app.get(prefix + '/functions/<entity>/run-plan')
    @app.post(prefix + '/functions/<entity>/run-plan')
    async def function_run_plan(entity):
        from .local_python.service import PythonFailure
        saved=service.local_python.functions.get(entity)
        if not saved.get('model_access'):raise PythonFailure('model_access_invalid',422,'This Function has no model stages.')
        args=(await body({'arguments'}))['arguments'] if request.method=='POST' else None
        plan=await asyncio.to_thread(service.local_python.model_calls.plan,saved,args)
        return jsonify(envelope({k:v for k,v in plan.items() if k!='access'}))

    @app.get(prefix + '/functions/<entity>/versions')
    async def function_versions(entity):
        return jsonify(envelope(service.local_python.functions.versions(entity)))

    @app.post(prefix + '/functions/<entity>/versions')
    async def function_version_create(entity):
        saved = service.local_python.functions.get(entity)
        if saved['state'] == 'migration_pending':
            raise LocalFailure('migration_review_required', 409)
        return jsonify(envelope(service.local_python.save(await body(None), function_id=saved['function_id'])))

    @app.get(prefix + '/functions/<entity>/export')
    async def function_export(entity):
        return jsonify(envelope(service.local_python.functions.export(entity)))

    @app.post(prefix + '/functions/<entity>/dependency-lock')
    async def function_dependency_lock(entity):
        from .function_dependencies import prepare
        return jsonify(envelope(await asyncio.to_thread(prepare, service.local_python.functions, entity, await body(None))))

    @app.post(prefix + '/functions/<entity>/dependency-lock/confirm')
    async def function_dependency_confirm(entity):
        from .function_dependencies import confirm
        return jsonify(envelope(confirm(service.local_python.functions, entity, await body(None))))

    @app.post(prefix + '/python/solutions/<entity>/revoke')
    @app.post(prefix + '/functions/<entity>/revoke')
    async def function_revoke(entity):
        value = await body({'operation_id', 'source_digest'})
        return jsonify(envelope(service.local_python.revoke(entity, value)))

    # Trusted local is an explicit direct path, never a VM qualification claim.
    @app.get(prefix + '/python/mcp/config')
    async def python_mcp_config():
        from .local_python.mcp import config
        return jsonify(envelope(config(service.store.home)))

    @app.get(prefix + '/registry/mcp/tools')
    async def registry_mcp_tools():
        from .registry_mcp_service import NativeBackend
        return jsonify(envelope(NativeBackend(service).call('catalog',{})['tools']))

    @app.get(prefix + '/python/mcp/tools')
    async def python_mcp_tools():
        from .local_python.mcp import tools
        return jsonify(envelope(tools(service.local_python)))

    @app.post(prefix + '/python/mcp/call')
    async def python_mcp_call():
        from .local_python.mcp import invoke
        return jsonify(envelope(await asyncio.to_thread(invoke, service.local_python, await body(None))))

    @app.get(prefix+'/diagnostics/overhead')
    async def personal_overhead():
        import psutil,threading
        from .idle_memory import stats
        p=psutil.Process();cpu=p.cpu_times()
        return jsonify(envelope({'rss_bytes':p.memory_info().rss,'cpu_seconds':cpu.user+cpu.system,'threads':p.num_threads(),
            'request_worker_threads':sum(t.name.startswith(('asyncio_','personal-request_')) for t in threading.enumerate()),
            'session_checks':session_checks,'idle_cleanup':dict(stats),
            'memory_protection':service.runtime_session.memory_diagnostics(service),
            'children':[{'pid':c.pid,'name':c.name()} for c in p.children(recursive=True)],
            'maintenance_polls':{'models':sum(r.maintenance_polls for r in service.local_ai._members()),'agents':service.agents.maintenance_polls}}))

    @app.get(prefix + '/local-ai/cuda-runtime')
    async def official_cuda_status():
        return jsonify(envelope(await asyncio.to_thread(service.local_ai.official_cuda.view)))

    @app.post(prefix + '/local-ai/cuda-runtime')
    async def official_cuda_start():
        service.local_python._mutation()
        return jsonify(envelope(await asyncio.to_thread(service.local_ai.official_cuda.start,await body(None))))

    @app.post(prefix + '/local-ai/cuda-runtime/cancel')
    async def official_cuda_cancel():
        service.local_python._mutation();await body(set())
        return jsonify(envelope(service.local_ai.official_cuda.cancel()))

    @app.post(prefix + '/local-ai/backend')
    async def select_model_backend():
        service.local_python._mutation()
        return jsonify(envelope(await asyncio.to_thread(service.local_ai.official_cuda.select,await body(None))))

    @app.get(prefix + '/local-ai/cuda-build')
    async def cuda_build_status():
        return jsonify(envelope(service.local_ai.cuda_build.view()))

    @app.post(prefix + '/local-ai/cuda-build')
    async def cuda_build_start():
        service.local_python._mutation()
        return jsonify(envelope(await asyncio.to_thread(service.local_ai.cuda_build.start,await body(None))))

    @app.post(prefix + '/local-ai/cuda-build/cancel')
    async def cuda_build_cancel():
        service.local_python._mutation()
        await body(set())
        return jsonify(envelope(service.local_ai.cuda_build.cancel()))

    @app.post(prefix + '/local-ai/hardware/rescan')
    async def local_ai_hardware_rescan():
        service.local_python._mutation()
        await body(set())
        return jsonify(envelope(await asyncio.to_thread(service.local_ai.rescan_hardware)))

    @app.get(prefix + '/local-ai/hardware')
    async def local_ai_hardware():
        from spl.hardware import hardware
        return jsonify(envelope(await asyncio.to_thread(service.local_ai.hardware_view)))

    @app.post(prefix+'/local-ai/imports/uploads')
    async def model_upload_start():
        return jsonify(envelope(await asyncio.to_thread(service.local_ai.imports.upload_start,await body(None))))
    @app.get(prefix+'/local-ai/imports/uploads')
    async def model_upload_list():
        if set(request.args)-{'operation_id'} or len(request.args.getlist('operation_id'))>1:raise PersonalError(ErrorCode.INVALID_SCHEMA)
        return jsonify(envelope(await asyncio.to_thread(service.local_ai.imports.upload_list,request.args.get('operation_id'))))
    @app.get(prefix+'/local-ai/imports/uploads/<entity>')
    async def model_upload_status(entity):
        no_query()
        return jsonify(envelope(await asyncio.to_thread(service.local_ai.imports.upload_status,entity)))
    @app.put(prefix+'/local-ai/imports/uploads/<entity>/chunks')
    async def model_upload_binary(entity):
        import tempfile
        from .local_python.service import PythonFailure
        from .model_imports import UPLOAD_CHUNK_BYTES
        service.local_python._mutation()
        if request.mimetype!='application/octet-stream':raise PythonFailure('invalid_upload_chunk',415,'Send the file chunk as application/octet-stream.')
        if set(request.args)!={'offset'} or len(request.args.getlist('offset'))!=1 or re.fullmatch('[0-9]{1,16}',request.args['offset']) is None:
            raise PythonFailure('invalid_upload_chunk',422,'Provide one nonnegative integer upload offset.')
        if len(request.headers.getlist('X-Content-SHA256'))!=1:raise PythonFailure('invalid_upload_chunk',422,'Provide one SHA256 for the binary file chunk.')
        # Consume Quart's supported body iterator. get_data() retains a complete
        # cached body in the request context; repeated large blocks can leave a
        # large allocator footprint. This owned anonymous spool is always closed.
        with tempfile.TemporaryFile() as incoming:
            length=0
            async with asyncio.timeout(request.body_timeout):
                async for raw in request.body:
                    length+=len(raw)
                    if length>UPLOAD_CHUNK_BYTES:raise PythonFailure('invalid_upload_chunk',413,'Upload file chunks up to 32 MiB.')
                    await asyncio.to_thread(incoming.write,raw)
            return jsonify(envelope(await asyncio.to_thread(service.local_ai.imports.upload_stream,entity,incoming,int(request.args['offset']),request.headers['X-Content-SHA256'],length)))
    @app.post(prefix+'/local-ai/imports/uploads/<entity>/chunks')
    async def model_upload_chunk(entity):
        return jsonify(envelope(await asyncio.to_thread(service.local_ai.imports.upload_chunk,entity,await body(None))))
    @app.post(prefix+'/local-ai/imports/uploads/<entity>/finish')
    async def model_upload_finish(entity):
        await body(set())
        return jsonify(envelope(await asyncio.to_thread(service.local_ai.imports.upload_finish,entity)))
    @app.post(prefix+'/local-ai/imports/uploads/<entity>/cancel')
    async def model_upload_cancel(entity):
        await body(set())
        return jsonify(envelope(await asyncio.to_thread(service.local_ai.imports.upload_cancel,entity)))

    @app.post(prefix+'/local-ai/imports/preview')
    async def model_import_preview():
        return jsonify(envelope(await asyncio.to_thread(service.local_ai.imports.preview,await body(None))))
    @app.post(prefix+'/local-ai/imports/hf/analyze')
    async def model_import_analyze_hf():
        return jsonify(envelope(await asyncio.to_thread(service.local_ai.imports.analyze_hf,await body(None))))
    @app.post(prefix+'/local-ai/imports/vision/discover')
    async def model_import_discover_vision():
        return jsonify(envelope(await asyncio.to_thread(service.local_ai.imports.discover_vision,await body(None))))
    @app.get(prefix+'/local-ai/imports/vision/discover')
    async def model_import_local_vision():
        return jsonify(envelope(await asyncio.to_thread(service.local_ai.imports.discover_vision,{'existing_profile_id':request.args.get('existing_profile_id')})))
    @app.get(prefix+'/local-ai/imports')
    async def model_import_list():
        return jsonify(envelope(service.local_ai.imports.list()))
    @app.post(prefix+'/local-ai/imports')
    async def model_import_create():
        return jsonify(envelope(await asyncio.to_thread(service.local_ai.imports.create,await body(None))))
    @app.get(prefix+'/local-ai/imports/<entity>')
    async def model_import_get(entity):
        return jsonify(envelope(service.local_ai.imports.get(entity)))
    @app.post(prefix+'/local-ai/imports/<entity>/cancel')
    async def model_import_cancel(entity):
        await body(set())
        return jsonify(envelope(service.local_ai.imports.cancel(entity)))
    @app.post(prefix+'/local-ai/imports/<entity>/retry')
    async def model_import_retry(entity):
        await body(set())
        return jsonify(envelope(await asyncio.to_thread(service.local_ai.imports.retry,entity)))
    @app.post(prefix+'/local-ai/imports/<entity>/repair')
    async def model_import_repair(entity):
        return jsonify(envelope(await asyncio.to_thread(service.local_ai.imports.repair,entity,await body(None))))
    @app.delete(prefix+'/local-ai/imports/<entity>')
    async def model_import_delete(entity):
        return jsonify(envelope(await asyncio.to_thread(service.local_ai.imports.delete,entity,await body(None))))

    @app.get(prefix + '/local-ai/catalog')
    async def local_ai_catalog():
        return jsonify(envelope(await asyncio.to_thread(service.search.catalog,dict(request.args))))

    @app.post(prefix + '/local-ai/selection')
    async def local_ai_selection():
        value = await body({'profile_id'})
        return jsonify(envelope(service.local_ai.select(value['profile_id'])))

    @app.post(prefix+'/local-ai/models/<entity>/trial')
    async def imported_model_trial(entity):
        from .import_trials import configure
        return jsonify(envelope(await asyncio.to_thread(configure,service,entity,await body(None))))

    @app.post(prefix+'/local-ai/models/<entity>/settings/preview')
    async def local_ai_settings_preview(entity):
        return jsonify(envelope(await asyncio.to_thread(service.chats.model_settings,entity,await body(None))))
    @app.get(prefix + '/local-ai/models/<entity>')
    async def local_ai_model(entity):
        return jsonify(envelope(service.local_ai.model(entity)))

    @app.post(prefix + '/local-ai/models/<entity>/display-name')
    async def local_ai_model_display_name(entity):
        from .model_inventory import display_name
        return jsonify(envelope(await asyncio.to_thread(display_name,service,entity,await body({'display_name'}))))

    @app.post(prefix + '/local-ai/models/<entity>/qualify')
    async def qualify_model(entity):
        return jsonify(envelope(service.local_ai.qualifications.start(entity,await body(None))))

    @app.get(prefix + '/local-ai/qualifications/<entity>')
    async def model_qualification(entity):
        return jsonify(envelope(await asyncio.to_thread(service.local_ai.qualifications.get,entity)))

    @app.get(prefix+'/local-ai/qualification-operations/<entity>')
    async def model_qualification_operation(entity):
        return jsonify(envelope(await asyncio.to_thread(service.local_ai.qualifications.operation,entity)))

    @app.post(prefix + '/local-ai/qualifications/<entity>/cancel')
    async def cancel_qualification(entity):
        await body(set())
        return jsonify(envelope(service.local_ai.qualifications.cancel(entity)))

    @app.post(prefix + '/local-ai/models/download')
    async def local_ai_download():
        return jsonify(envelope(service.local_ai.download(await body(None))))

    @app.post(prefix + '/local-ai/models/pause')
    async def local_ai_pause():
        await body(set())
        return jsonify(envelope(service.local_ai.pause()))

    @app.delete(prefix + '/local-ai/models/<entity>')
    async def local_ai_delete(entity):
        return jsonify(envelope(service.local_ai.delete(entity, await body(None))))

    @app.get(prefix + '/local-ai/runtime')
    async def local_ai_runtime():
        return jsonify(envelope(service.local_ai.runtime()))

    @app.post(prefix + '/local-ai/runtime/load')
    async def local_ai_load():
        return jsonify(envelope(await asyncio.to_thread(service.local_ai.load, await body(None))))

    @app.post(prefix + '/local-ai/runtime/unload')
    async def local_ai_unload():
        value=await body(None)
        if not isinstance(value,dict) or set(value)-{'profile_id'} or 'profile_id' in value and not isinstance(value['profile_id'],str):
            raise PersonalError(ErrorCode.INVALID_SCHEMA)
        result=await asyncio.to_thread(service.local_ai.unload,value.get('profile_id'))
        if not any(r.loaded for r in service.local_ai._members()):
            from .request_executor import release_finished_burst
            release_finished_burst()
        return jsonify(envelope(result))

    @app.post(prefix+'/local-ai/runtime/force-stop')
    async def local_ai_force_stop():
        value=await body(None)
        if not isinstance(value,dict) or set(value)-{'profile_id'}:raise PersonalError(ErrorCode.INVALID_SCHEMA)
        return jsonify(envelope(await asyncio.to_thread(service.local_ai.force_stop,value.get('profile_id'))))

    @app.post(prefix+'/local-ai/memory-risk')
    async def local_ai_memory_risk():
        value=await body({'profile_id','settings','confirmations'})
        info=await asyncio.to_thread(service.chats.model_settings,value['profile_id'],value['settings'])
        from .memory_admission import accept_risk
        return jsonify(envelope(accept_risk(service,info['plan']['memory_demand'],value['confirmations'])))

    @app.post(prefix + '/local-ai/generate')
    async def local_ai_generate():
        return jsonify(envelope(await asyncio.to_thread(service.local_ai.generate, await body(None))))

    @app.post(prefix + '/local-ai/chat')
    async def local_ai_chat():
        return jsonify(envelope(await asyncio.to_thread(service.local_ai.chat, await body(None))))

    @app.get(prefix + '/local-ai/generations/<entity>')
    async def local_ai_generation(entity):
        return jsonify(envelope(service.local_ai.generation(entity)))

    @app.post(prefix + '/local-ai/generations/<entity>/cancel')
    async def local_ai_cancel(entity):
        await body(set())
        return jsonify(envelope(service.local_ai.cancel(entity)))

    @app.post(prefix + '/local-ai/embeddings')
    async def local_ai_embeddings():
        return jsonify(envelope(await asyncio.to_thread(service.local_ai.embed, await body(None))))

    @app.post(prefix + '/local-ai/tools/validate')
    async def local_ai_validate():
        from .local_ai import validate_call
        value = await body({'tools', 'call'})
        return jsonify(envelope(validate_call(value['tools'], value['call'])))

    @app.get(prefix + '/python/model/catalog')
    async def native_model_catalog():
        return jsonify(envelope(service.native_models.catalog()))

    @app.get(prefix + '/python/model')
    async def native_model_status():
        return jsonify(envelope(service.native_models.view()))

    @app.post(prefix + '/python/model/download')
    async def native_model_download():
        return jsonify(envelope(service.native_models.download(await body({'profile_id', 'catalog_digest', 'consent'}))))

    @app.post(prefix + '/python/model/cancel')
    async def native_model_pause():
        await body(set())
        return jsonify(envelope(service.native_models.pause()))

    @app.post(prefix + '/python/model/generate')
    async def native_model_generate():
        return jsonify(envelope(service.native_models.generate(await body({'prompt', 'max_tokens'}))))

    @app.get(prefix + '/python/model/generations/<entity>')
    async def native_model_generation(entity):
        return jsonify(envelope(service.native_models.generation(entity)))

    @app.post(prefix + '/python/model/generations/<entity>/cancel')
    async def native_model_cancel(entity):
        await body(set())
        return jsonify(envelope(service.native_models.cancel(entity)))

    @app.get(prefix + '/python/environment')
    async def python_environment():
        return jsonify(envelope(service.local_python.environment.status()))

    @app.post(prefix + '/python/environment')
    async def python_setup():
        return jsonify(envelope(await asyncio.to_thread(service.local_python.setup, await body({'operation_id'}))))

    @app.get(prefix + '/python/solutions')
    async def python_solutions():
        return jsonify(envelope(service.local_python.list('solutions')))

    @app.post(prefix + '/python/solutions')
    async def python_source():
        return jsonify(envelope(service.local_python.save(await body(None))))

    @app.get(prefix + '/python/solutions/<entity>')
    async def python_solution(entity):
        return jsonify(envelope(service.local_python._get('solutions', entity)))

    @app.post(prefix + '/functions/<entity>/approve')
    @app.post(prefix + '/python/solutions/<entity>/approve')
    async def python_approve(entity):
        return jsonify(envelope(service.local_python.approve(entity, await body(None))))

    @app.get(prefix + '/python/tasks')
    async def python_tasks():
        return jsonify(envelope(service.local_python.list('tasks')))

    @app.post(prefix + '/python/tasks')
    async def python_run():
        return jsonify(envelope(await asyncio.to_thread(service.local_python.run, await body(None))))

    @app.get(prefix + '/python/tasks/<entity>')
    async def python_task(entity):
        return jsonify(envelope(service.local_python.task(entity)))

    @app.post(prefix + '/python/tasks/<entity>/reuse-inputs')
    async def python_reuse_inputs(entity):
        await body(set())
        return jsonify(envelope(await asyncio.to_thread(service.local_python.reuse_inputs, entity)))

    @app.post(prefix + '/python/tasks/<entity>/cancel')
    async def python_cancel(entity):
        await body(set())
        return jsonify(envelope(service.local_python.cancel(entity)))

    if getattr(getattr(service,'local_python',None),'sandbox',None) is not None:
        from .sandbox_http import register as register_sandbox
        register_sandbox(app,service,body,envelope,prefix)
    if hasattr(service,'telemetry'):
        from .telemetry_control import register_telemetry_routes
        register_telemetry_routes(app,service,envelope=envelope,body=body)
    if hasattr(service,'hub_recipes'):
        from .hub_recipes import register_hub_recipe_routes
        register_hub_recipe_routes(app,service,envelope=envelope,read_body=lambda:body(None))

    app.extensions["personal_service"] = service
    app.extensions["personal_auth"] = auth
    if getattr(service,'media',None) is not None:
        from .task_http import register as register_tasks
        register_tasks(app,service,body,envelope,prefix)
        from .studio_http import register as register_studio
        register_studio(app,service,body,envelope,prefix)
        if getattr(service,'sources',None) is not None:
            from .source_http import register as register_sources
            register_sources(app,service,body,envelope,prefix)
        if getattr(service,'processes',None) is not None:
            from .process_http import register as register_processes
            register_processes(app,service,body,envelope,prefix)
        if getattr(service,'registry_mcp',None) is not None:
            from .task_mcp_media import register as register_mcp_media
            register_mcp_media(app,service.registry_mcp,auth.origin)
    from .model_api_http import register as register_model_api
    if getattr(service,'model_api',None) is not None:register_model_api(app,service,auth,envelope)
    return app
