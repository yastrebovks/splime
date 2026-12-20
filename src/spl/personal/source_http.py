"""Shared source owner routes inside Personal's existing session boundary."""
import asyncio

from quart import jsonify, request

from .local_python.service import PythonFailure


def positive_revision(raw):
    if raw is None:
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise PythonFailure('invalid_schema', 422, 'Choose a positive source revision.') from None
    if isinstance(raw, bool) or value < 1 or str(value) != str(raw):
        raise PythonFailure('invalid_schema', 422, 'Choose a positive source revision.')
    return value


def page():
    try:
        offset = int(request.args.get('offset', '0'))
        limit = int(request.args.get('limit', '24'))
    except ValueError:
        raise PythonFailure('invalid_schema', 422, 'Choose an integer page offset and page size.') from None
    if offset < 0 or not 1 <= limit <= 100:
        raise PythonFailure('invalid_schema', 422, 'Choose a page size from 1 to 100 and a nonnegative offset.')
    return offset, limit


def register(app, service, body, envelope, prefix):
    @app.get(prefix + '/sources')
    async def source_list():
        offset, limit = page()
        archived=request.args.get('archived','0')
        if archived not in {'0','1'}:
            raise PythonFailure('invalid_schema',422,'Choose active or removed sources.')
        return jsonify(envelope(await asyncio.to_thread(service.sources.list,
            q=request.args.get('q', ''), offset=offset, limit=limit,archived=archived=='1')))

    @app.post(prefix + '/sources')
    async def source_save():
        service.local_python._mutation()
        return jsonify(envelope(await asyncio.to_thread(service.sources.save, await body(None))))

    @app.get(prefix + '/sources/receipts/<operation>')
    async def source_receipt(operation):
        return jsonify(envelope(await asyncio.to_thread(service.sources.receipt, operation)))

    @app.get(prefix + '/sources/<entity>')
    async def source_get(entity):
        revision = positive_revision(request.args.get('revision'))
        return jsonify(envelope(await asyncio.to_thread(service.sources.get, entity, revision)))

    @app.post(prefix + '/sources/<entity>/presentation')
    async def source_presentation(entity):
        service.local_python._mutation()
        return jsonify(envelope(await asyncio.to_thread(service.sources.presentation,entity,await body(None))))

    @app.post(prefix + '/sources/<entity>/preview')
    async def source_preview(entity):
        value = await body(None)
        if set(value) - {'revision', 'options'}:
            raise PythonFailure('invalid_schema', 422, 'Choose a source revision and preview options.')
        revision = positive_revision(value.get('revision'))
        return jsonify(envelope(await asyncio.to_thread(service.sources.preview,
            entity, revision, value.get('options'))))
