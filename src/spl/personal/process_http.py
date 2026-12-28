"""Versioned process owner routes over the shared Studio execution service."""
import asyncio
import json

from quart import jsonify, request, Response

from .local_python.service import PythonFailure
from .source_http import page


def version(raw):
    if raw is None:
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise PythonFailure('invalid_schema', 422, 'Choose a positive process version.') from None
    if isinstance(raw, bool) or value < 1 or str(value) != str(raw):
        raise PythonFailure('invalid_schema', 422, 'Choose a positive process version.')
    return value


def register(app, service, body, envelope, prefix):
    @app.get(prefix + '/processes')
    async def process_list():
        offset, limit = page()
        return jsonify(envelope(await asyncio.to_thread(service.processes.list,
            query=request.args.get('q', ''), offset=offset, limit=limit)))

    @app.post(prefix + '/processes')
    async def process_create():
        return jsonify(envelope(await asyncio.to_thread(service.processes.create, await body(None))))

    @app.get(prefix + '/processes/operations')
    async def process_operations():
        offset, limit = page()
        return jsonify(envelope(await asyncio.to_thread(service.processes.operations,
            query=request.args.get('q', ''), offset=offset, limit=limit)))

    @app.post(prefix + '/processes/describe')
    async def process_describe():
        value = await body(None)
        if 'kind' not in value or set(value) - {'kind', 'entity', 'task', 'version', 'profile'}:
            raise PythonFailure('invalid_schema', 422, 'Describe one supported operation and exact version.')
        if (not isinstance(value['kind'], str) or value['kind'] not in {'function', 'agent', 'native', 'text', 'process', 'mcp'}
                or any(value.get(key) is not None and not isinstance(value[key], str)
                       for key in ('entity', 'task', 'profile'))):
            raise PythonFailure('invalid_schema', 422, 'Choose an operation kind and its exact reference.')
        return jsonify(envelope(await asyncio.to_thread(service.processes.describe, **value)))

    @app.get(prefix + '/processes/receipts/<operation>')
    async def process_receipt(operation):
        return jsonify(envelope(await asyncio.to_thread(service.processes.receipt, operation)))

    @app.get(prefix + '/processes/<entity>')
    async def process_get(entity):
        return jsonify(envelope(await asyncio.to_thread(service.processes.workspace_card,
            entity, version(request.args.get('version')))))

    @app.post(prefix + '/processes/<entity>/commands')
    async def process_commands(entity):
        return jsonify(envelope(await asyncio.to_thread(service.processes.command, entity, await body(None))))

    @app.post(prefix + '/processes/<entity>/validate')
    async def process_validate(entity):
        value=await body(None)
        result=await asyncio.to_thread(service.processes.validate,entity,value)
        if value and value.get('inspect_text') is True:
            from .process_prompts import preview
            # Bind the answer to the owner's current draft, including edits
            # committed by another client during graph validation.
            current=await asyncio.to_thread(service.processes.get,entity)
            revision=current['draft_revision']
            expected=value.get('expected_revision',revision)
            if type(expected) is not int or expected!=revision:
                raise PythonFailure('process_conflict',409,'Review the current draft revision.')
            result['draft_revision']=revision
            result['text_instructions']=preview(result['graph'])
        return jsonify(envelope(result))

    @app.post(prefix + '/processes/<entity>/diff')
    async def process_diff(entity):
        value = await body(None)
        if set(value) - {'from_version', 'to_version'}:
            raise PythonFailure('invalid_schema', 422, 'Compare two saved process versions or the current draft.')
        return jsonify(envelope(await asyncio.to_thread(service.processes.diff, entity,
            version(value.get('from_version')), version(value.get('to_version')))))

    @app.post(prefix + '/processes/<entity>/save')
    async def process_save(entity):
        return jsonify(envelope(await asyncio.to_thread(service.processes.save, entity, await body(None))))

    @app.post(prefix + '/processes/<entity>/clone')
    async def process_clone(entity):
        return jsonify(envelope(await asyncio.to_thread(service.processes.clone, entity, await body(None))))

    @app.post(prefix + '/processes/<entity>/runs')
    async def process_start(entity):
        return jsonify(envelope(await asyncio.to_thread(service.processes.start, entity, await body(None))))

    @app.get(prefix + '/process-runs/<entity>')
    async def process_status(entity):
        return jsonify(envelope(await asyncio.to_thread(service.processes.run, entity)))

    @app.get(prefix + '/process-runs/<entity>/results')
    async def process_results(entity):
        return jsonify(envelope(await asyncio.to_thread(service.processes.results, entity)))

    @app.get(prefix + '/process-runs/<entity>/presentation')
    async def process_presentation(entity):
        from .result_presentation import present
        offset,limit=page()
        # The ordinary shared paging default is 24; result previews have a
        # smaller transport page rather than sending every output/file.
        if 'limit' not in request.args:limit=12
        return jsonify(envelope(await asyncio.to_thread(present,service.processes,entity,offset,limit)))

    @app.get(prefix + '/process-runs/<entity>/workspace')
    async def process_workspace(entity):
        from .result_presentation import workspace
        return jsonify(envelope(await asyncio.to_thread(workspace,service.processes,entity)))

    @app.get(prefix + '/process-runs/<entity>/outputs/<name>')
    async def process_output_original(entity,name):
        from .result_presentation import original
        value=await asyncio.to_thread(original,service.processes,entity,name)
        async def chunks():
            for chunk in json.JSONEncoder(ensure_ascii=False,allow_nan=False).iterencode(value):
                for start in range(0,len(chunk),65536):yield chunk[start:start+65536].encode('utf-8')
        return Response(chunks(),content_type='application/json',headers={
            'Content-Disposition':'attachment; filename="process-result.json"','X-Content-Type-Options':'nosniff'})

    @app.post(prefix + '/process-runs/<entity>/cancel')
    async def process_cancel(entity):
        await body(set())
        service.local_python._mutation()
        return jsonify(envelope(await asyncio.to_thread(service.processes.cancel, entity)))

    @app.post(prefix + '/process-runs/<entity>/retry')
    async def process_retry(entity):
        return jsonify(envelope(await asyncio.to_thread(service.processes.retry, entity, await body(None))))
