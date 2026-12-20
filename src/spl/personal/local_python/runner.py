"""Executed by the function's venv. Only standard library imports are needed."""
import asyncio
import inspect
import json
import linecache
from pathlib import Path
import sys
import traceback
import types
import dataclasses
from datetime import date, datetime, time
from decimal import Decimal
from enum import Enum
import math


def json_result(value):
    """Normalize supported Python values without adding optional dependencies."""
    nonfinite = 0
    active = set()

    def convert(item, depth=0):
        nonlocal nonfinite
        def unsupported():
            raise TypeError(f'Return a JSON-compatible value (got {type(item).__name__})')
        if depth > 64 or id(item) in active:
            unsupported()
        if isinstance(item, Enum):
            return convert(item.value, depth + 1)
        if item is None or type(item) in (str, int, bool):
            return item
        if isinstance(item, float):
            if not math.isfinite(item):
                nonfinite += 1
                return None
            return float(item)
        if isinstance(item, Decimal):
            if not item.is_finite():
                nonfinite += 1
                return None
            return str(item)
        if isinstance(item, (datetime, date, time)):
            return item.isoformat()
        active.add(id(item))
        try:
            if isinstance(item, dict):
                if any(not isinstance(k, str) for k in item):
                    unsupported()
                return {k: convert(v, depth + 1) for k, v in item.items()}
            if isinstance(item, (list, tuple, set, frozenset)):
                return [convert(v, depth + 1) for v in item]
            if dataclasses.is_dataclass(item) and not isinstance(item, type):
                return {f.name: convert(getattr(item, f.name), depth + 1) for f in dataclasses.fields(item)}
            bases = tuple(module.BaseModel for name in ('pydantic', 'pydantic.v1')
                          if (module := sys.modules.get(name)) is not None)
            if bases and isinstance(item, bases):
                return convert(item.model_dump() if hasattr(item, 'model_dump') else item.dict(), depth + 1)
            numpy = sys.modules.get('numpy')
            if numpy and isinstance(item, (numpy.generic, numpy.ndarray)):
                # longdouble.item() remains a numpy scalar. Convert numerical
                # scalar kinds explicitly to avoid recursive scalar objects.
                if isinstance(item, numpy.floating):
                    return convert(float(item), depth + 1)
                if isinstance(item, numpy.integer):
                    return int(item)
                return convert(item.tolist() if isinstance(item, numpy.ndarray) else item.item(), depth + 1)
            pandas = sys.modules.get('pandas')
            if pandas and isinstance(item, (pandas.DataFrame, pandas.Series)):
                return convert(item.to_dict(orient='records') if isinstance(item, pandas.DataFrame) else item.tolist(), depth + 1)
            unsupported()
        finally:
            active.remove(id(item))

    result = convert(value)
    if nonfinite:
        print(f'Converted {nonfinite} NaN/Infinity value(s) to null in the JSON result.', file=sys.stderr, flush=True)
    return result


def main():
    job = json.loads(Path(sys.argv[1]).read_text())
    import runpy
    if 'model_client' in job:
        sdk=runpy.run_path(job['model_client'])
        facade=types.ModuleType('splime_task')
        facade.ModelGenerationError=sdk['ModelGenerationError']
        facade.client=types.SimpleNamespace(models=sdk['ModelClient'](transport=sdk['TaskTransport'](job.get('model_context'))))
        if job.get('artifact_client'):
            artifacts=runpy.run_path(job['artifact_client'])
            facade.client.artifacts=artifacts['ArtifactClient'](job.get('artifact_context'))
        sys.modules['splime_task']=facade
    source_path = Path(job['source_path'])
    output = Path(job['worker_result'])

    def save(value):
        encoded = json.dumps(value, allow_nan=False, ensure_ascii=False).encode('utf-8')
        if len(encoded) > 262144:
            raise ValueError('The result exceeds the 256 KB limit. Return a smaller JSON value.')
        temporary = output.with_suffix('.tmp')
        temporary.write_bytes(encoded)
        temporary.replace(output)

    def exception(kind, value, tb):
        frames = [{'filename': job['filename'], 'line': f.lineno, 'function': f.name,
                   'source': f.line or ''} for f in traceback.extract_tb(tb)
                  if f.filename == str(source_path)]
        message = str(value)[:2048]
        if isinstance(value, ModuleNotFoundError) and value.name:
            message += f'. Add {value.name.split(".")[0]} to Dependencies'
        if isinstance(value, SystemExit):
            code = value.code if isinstance(value.code, int) else 0 if value.code is None else 1
            message = f'The function called sys.exit with exit code {code}.'
        trace = '\n'.join(f'  File "{f["filename"]}", line {f["line"]}, in {f["function"]}\n    {f["source"]}' for f in frames)
        trace += f'\n{kind.__name__}: {message}'
        error = {'type': kind.__name__, 'message': message, 'frames': frames,
                 'traceback': trace.strip()[:12288]}
        if isinstance(value, SystemExit):
            error['exit_code'] = code
        save({'state': 'failed', 'error': error, 'result': None})
        print(error['traceback'], file=sys.stderr, flush=True)

    # The interpreter calls this only for an actual uncaught worker exception.
    # No internal stack is printed and no error is converted to success.
    sys.excepthook = exception
    # This check precedes user-module creation and source execution. The parent
    # also checks admission, but installed packages can change while queued.
    if job.get('provided_framework'):
        from spl.runtime_environment import validate_provided_dependencies
        validate_provided_dependencies(job['dependencies'])
    module = types.ModuleType('__splime_user__')
    module.__file__ = str(source_path)
    sys.modules[module.__name__] = module
    source = source_path.read_text(encoding='utf-8')
    linecache.cache[str(source_path)] = (len(source), None, source.splitlines(True), str(source_path))
    try:
        exec(compile(source, str(source_path), 'exec'), module.__dict__)
        value = getattr(module, job['entrypoint'])(**job['arguments'])
        if inspect.isawaitable(value):
            value = asyncio.run(value)
        save({'state': 'succeeded', 'result': json_result(value), 'error': None})
    except SystemExit as exc:
        exception(type(exc), exc, exc.__traceback__)
        raise


if __name__ == '__main__':
    main()
