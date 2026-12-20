"""Bridge scoped media to the existing approved Function worker and lifecycle."""
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat

from spl.model_client import private_json
from .database import decode,encode
from .local_python.service import PythonFailure

PREFIX='artifact-output:'
TOKEN=re.compile(r'^artifact-output:([a-f0-9-]{36})$')


def _refs(value):
    if isinstance(value,str) and value.startswith('media:'):yield value
    elif isinstance(value,dict):
        for child in value.values():yield from _refs(child)
    elif isinstance(value,list):
        for child in value:yield from _refs(child)


def stage(service,entity,directory,arguments):
    """Stage selected bytes only; no directory scan, model call or code execution."""
    directory=Path(directory);root=directory/'artifacts';root.mkdir(mode=0o700)
    (root/'inputs').mkdir(mode=0o700);(root/'outputs').mkdir(mode=0o700);(root/'outputs'/'.published').mkdir(mode=0o700)
    inputs={};refs=list(dict.fromkeys(_refs(arguments)));media=service.media
    total=sum(media.resolve(ref,('function',entity))['bytes'] for ref in refs)
    if shutil.disk_usage(root).free<total+media.reserve_bytes:raise PythonFailure('media_storage_limit',409,'Free disk space above the storage reserve before staging selected inputs.')
    for index,ref in enumerate(refs):
        with media.opened(ref,('function',entity)) as (incoming,obj):
            path=root/'inputs'/str(index)
            with path.open('xb') as outgoing:shutil.copyfileobj(incoming,outgoing,1<<20)
            path.chmod(0o400)
            accepted=path.stat()
            metadata=media.metadata(ref,('function',entity))
            inputs[ref]=dict(path=str(path),bytes=obj['bytes'],sha256=obj['sha256'],media_type=obj['media_type'],filename=metadata['filename'],identity=[accepted.st_dev,accepted.st_ino,accepted.st_mtime_ns])
    return dict(schema_version=1,directory=str(root),max_file_bytes=media.max_bytes,inputs=inputs)


def materialize(service,task,directory):
    """Publish returned tokens only after the existing owner proves final END."""
    if task.get('state')!='succeeded' or not task.get('exit_confirmed'):return task
    root=Path(directory)/'artifacts';manifest_path=root/'artifact-manifest.json'
    def requested(value):
        if isinstance(value,str) and value.startswith(PREFIX):yield value
        elif isinstance(value,dict):
            for child in value.values():yield from requested(child)
        elif isinstance(value,list):
            for child in value:yield from requested(child)
    tokens=list(dict.fromkeys(requested(task.get('result'))))
    if not tokens:return task
    try:manifest=private_json(manifest_path)
    except (OSError,ValueError):raise PythonFailure('function_artifact_invalid',422,'A returned artifact has no valid task-owned publication manifest.') from None
    if not isinstance(manifest,dict):raise PythonFailure('function_artifact_invalid',422,'The artifact publication manifest must be an object.')
    resolved={};scope=('function',task['id'])
    for token in tokens:
        match=TOKEN.fullmatch(token);item=manifest.get(token)
        if not match or not isinstance(item,dict) or set(item)!={'filename','name','bytes','sha256'} or item['filename']!=match[1] or not isinstance(item['name'],str) or not 1<=len(item['name'])<=255 or item['name'] in {'.','..'} or Path(item['name']).name!=item['name'] or '\\' in item['name'] or any(ord(c)<32 for c in item['name']) or not isinstance(item['sha256'],str) or not re.fullmatch('[a-f0-9]{64}',item['sha256']) or type(item['bytes']) is not int or not 0<=item['bytes']<=service.media.max_bytes:
            raise PythonFailure('function_artifact_invalid',422,'The returned artifact is outside this task’s declared outputs.')
        receipt='function-artifact/'+task['id']+'/'+match[1]
        with service.store.transaction() as conn:prior=conn.execute('SELECT body FROM experience WHERE id=?',(receipt,)).fetchone()
        if prior:
            value=decode(prior[0])
            if value['item']!=item:raise PythonFailure('function_artifact_changed',409,'A published output changed after it was accepted.')
            service.media.resolve(value['media_ref'],scope);resolved[token]=value['media_ref'];continue
        path=root/'outputs'/'.published'/item['filename']
        # Verify only the accepted output, with no path supplied by the result.
        for parent in (root,root/'outputs',root/'outputs'/'.published',path):
            if parent.is_symlink():raise PythonFailure('function_artifact_invalid',422,'Artifact output links are unavailable.')
        try:
            fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
            with os.fdopen(fd,'rb') as stream:
                info=os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size!=item['bytes'] or hashlib.file_digest(stream,'sha256').hexdigest()!=item['sha256']:raise PythonFailure('function_artifact_changed',409,'A published output changed before it could be accepted.')
            ref=service.media.ingest_output(path,scope,purpose='source',filename=item['name'])
            if service.media.resolve(ref,scope)['sha256']!=item['sha256']:raise PythonFailure('function_artifact_changed',409,'The published output changed during transfer.')
        except OSError:raise PythonFailure('function_artifact_missing',409,'The declared task output is unavailable.') from None
        with service.store.transaction() as conn:conn.execute('INSERT INTO experience VALUES(?,?)',(receipt,encode(dict(item=item,media_ref=ref))))
        resolved[token]=ref
    def replace(value):
        if isinstance(value,str):return resolved.get(value,value)
        if isinstance(value,dict):return {k:replace(v) for k,v in value.items()}
        if isinstance(value,list):return [replace(v) for v in value]
        return value
    task['result']=replace(task['result']);task['artifact_outputs']=[service.media.metadata(ref,scope) for ref in resolved.values()]
    return task
