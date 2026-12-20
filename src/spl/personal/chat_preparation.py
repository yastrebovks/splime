"""On-demand document decoding through the existing tracked TaskModels worker.

The parent Chat/Agent owns the request and cancellation. This is an auxiliary
TaskModels process, with the same reservation, process journal and END recovery
as Studio preparation. It never starts a model, installs packages or uses a
network connection.
"""
from pathlib import Path
from threading import Event, current_thread
import json
import os
import shutil
import time

from .database import encode, safe_directory
from .local_python.environment import write_json
from .local_python.service import PythonFailure
from .validation import new_id


def cleanup(directory):
    """Remove private duplicate inputs only after their exact worker END."""
    directory=Path(directory)
    (directory/'input').unlink(missing_ok=True)
    target=directory/'prepared'
    if target.exists():shutil.rmtree(target)


def prepare(service, raw, filename, media_type, *, max_bytes, guard=None,parent_request_id=None):
    tasks = service.task_models
    receipt = tasks.owner.cache / 'task-media/ready.json'
    if not receipt.is_file():
        raise PythonFailure('chat_document_preparation_unavailable', 409,
                            'File reading is not set up on this computer. Set up a document or vision runtime in Library to enable PDF reading and text recognition.')
    try:
        if receipt.stat().st_size>65536:raise ValueError('invalid_media_receipt')
        environment = json.loads(receipt.read_text())
        python = environment.get('python') if isinstance(environment,dict) else None
    except (OSError,ValueError):
        raise PythonFailure('chat_document_preparation_unavailable', 409, 'The file-reading runtime needs setup in Library.') from None
    if not isinstance(python, str) or not Path(python).is_file():
        raise PythonFailure('chat_document_preparation_unavailable', 409, 'The file-reading runtime needs setup in Library.')
    if guard:
        guard()
    entity = new_id()
    directory = tasks.root / entity
    os.close(safe_directory(directory))
    source = directory / 'input'
    target = directory / 'prepared'
    output = target / 'result.json'
    job = {'operation': 'document_text', 'source': str(source), 'media_type': media_type,
           'output_directory': str(target), 'result_path': str(output), 'max_bytes': max_bytes,
           'max_pages': 128, 'max_image_pixels': 4194304}
    path = directory / 'media-job.json'
    started = time.monotonic()
    row = {'id': entity, 'operation_id': entity, 'task': 'document.prepare',
           'name': 'Read attached file', 'profile_id': 'attachment-reader',
           'input_preparation': True, 'preparation_kind': 'chat_document',
           'placement': 'host', 'placement_id': None, 'engine': 'media',
           'created_at': time.time(), 'state': 'running', 'phase': 'Reading attached file',
           'end_confirmed': False, 'dispatched': False, 'timings': {}}
    if parent_request_id is not None:row['parent_request_id']=parent_request_id
    ended = True
    with tasks.lock, service.store.transaction() as conn:
        conn.execute('INSERT INTO task_model_runs VALUES(?,?,?)', (entity, entity, encode(row)))
        tasks.cancels[entity] = Event()
        tasks.guards[entity] = guard
        tasks.threads[entity] = current_thread()
    try:
        from .personal_admission import check
        # Reserve supervisor + decoder + the optional existing Tesseract CLI.
        # On macOS Vision runs in the decoder, so this remains an upper bound.
        demand = {'memory_bytes': 512 << 20, 'cpu_millicores': 1000, 'processes': 3,
                  'resident_auxiliary': True, 'disk_bytes': len(raw) + max_bytes + (32 << 20)}
        with service.local_python.lock, tasks.owner.lock, tasks.lock:
            check(service, demand)
            tasks.holds[entity] = demand
            tasks._update(entity, hold=demand, admitted_at=time.time())
        if guard:guard()
        source.write_bytes(raw)
        os.close(safe_directory(target))
        write_json(path, job)
        try:
            tasks._process(entity, [python, '-I', str(Path(__file__).with_name('task_media_worker.py')), str(path)])
        except PythonFailure as error:
            ended = error.code != 'task_end_unknown'
            if error.code not in {'task_end_unknown','task_cancelled','request_cancelled','runtime_killed','system_out_of_memory'} and ended and output.is_file() and output.stat().st_size <= 2048:
                failure = json.loads(output.read_text())
                from .task_media_worker import MEDIA_ERRORS
                code = failure.get('error_code') if isinstance(failure,dict) else None
                if isinstance(failure,dict) and failure.get('ok') is False and code in MEDIA_ERRORS:
                    raise PythonFailure(code, 422, MEDIA_ERRORS[code]) from error
            raise
        if not output.is_file() or output.stat().st_size > 2*max_bytes + (64 << 10):
            raise PythonFailure('chat_attachment_too_large', 413, 'The extracted document exceeds the request budget. The original file is kept.')
        result = json.loads(output.read_text())
        if not isinstance(result,dict) or result.get('ok') is not True or not isinstance(result.get('result'), dict):
            raise PythonFailure('chat_document_invalid', 422, 'The file could not be read completely. The original file is kept.')
        prepared=result['result']
        if not isinstance(prepared.get('text'),str) or not isinstance(prepared.get('receipt'),dict):
            raise PythonFailure('chat_document_invalid', 422, 'The file could not be read completely. The original file is kept.')
        if len(prepared['text'].encode('utf-8'))>max_bytes:
            raise PythonFailure('chat_attachment_too_large',413,'The extracted document exceeds the request budget. The original file is kept.')
        tasks._update(entity, state='succeeded', end_confirmed=True, finished_at=time.time(),
                      timings={'total_ms': (time.monotonic() - started) * 1000})
        return result['result']
    except (PythonFailure, OSError, ValueError) as error:
        process = tasks.processes.get(entity)
        if process is not None:
            ended = process.close()
            if ended:
                tasks.processes.pop(entity, None)
        code=getattr(error,'code','chat_document_invalid')
        tasks._update(entity, state=('cancelled' if code in {'task_cancelled','request_cancelled'} else 'failed') if ended else 'unknown', end_confirmed=ended,
                      error_code=code, finished_at=time.time())
        if not ended:
            failure=PythonFailure('task_end_unknown',409,'File-reading runtime END could not be confirmed. Resources remain reserved; check its saved status before retrying.')
            failure.details={'preparation_task_id':entity,'preparation_error_code':code}
            raise failure from error
        if isinstance(error,PythonFailure):raise
        raise PythonFailure('chat_document_invalid',422,'The file could not be read completely. The original file is kept.') from error
    finally:
        with tasks.lock:
            tasks.threads.pop(entity, None)
            tasks.guards.pop(entity, None)
            tasks.sampled.pop(entity,None)
            if ended:
                tasks.holds.pop(entity, None)
                tasks.cancels.pop(entity, None)
                tasks.force_stops.discard(entity)
                cleanup(directory)
        if not ended:
            tasks.wakeup.set()
        tasks.owner._wake_resources()
