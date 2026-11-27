"""Shared stdlib SDK transport for owner and scoped task models."""
from pathlib import Path
import json
import os
import stat
import threading
import time
from uuid import uuid4

class ModelGenerationError(RuntimeError):
    def __init__(self, generation):
        self.generation=generation
        super().__init__(generation.get('error') or 'The model request did not finish with confirmed END.')

class ModelClient:
    def __init__(self, home=None, *, transport=None):
        if transport is None:
            from .personal.local_python.mcp import PersonalClient
            home=Path(home)
            if not home.is_absolute():raise ValueError('personal_home must be absolute.')
            transport=PersonalClient(home)
        self.client=transport

    def cuda_runtime(self,*,consent=False,runtime_digest=None,cancel=False):
        """Read the exact paired offer; installation needs its reviewed digest."""
        if cancel:return self.client.call('/local-ai/cuda-runtime/cancel',{})
        if consent:
            if not runtime_digest:raise ValueError('Read cuda_runtime() and confirm its exact runtime digest and bytes first.')
            return self.client.call('/local-ai/cuda-runtime',{'consent':True,'runtime_digest':runtime_digest})
        return self.client.call('/local-ai/cuda-runtime')

    def select_backend(self,backend):
        """Explicit choice for the next load; resident models retain their backend."""
        return self.client.call('/local-ai/backend',{'backend':backend})

    def qualify(self,profile,*,timeout=900,operation_id=None):
        if type(timeout) not in (int,float) or not 0<timeout<=3600:raise ValueError('Use a qualification timeout up to one hour.')
        current=self.client.call('/local-ai/models/'+profile+'/qualify',{'operation_id':operation_id or str(uuid4())})
        entity=current['id'];deadline=time.monotonic()+timeout
        try:
            while current['state'] not in {'succeeded','failed','cancelled','unknown','interrupted'}:
                if time.monotonic()>=deadline:
                    self.client.call('/local-ai/qualifications/'+entity+'/cancel',{})
                    raise TimeoutError('Qualification timed out; cancellation was requested. Check its saved END status.')
                time.sleep(.05);current=self.client.call('/local-ai/qualifications/'+entity)
        except KeyboardInterrupt:
            self.client.call('/local-ai/qualifications/'+entity+'/cancel',{})
            raise
        return current

    def generate(self, prompt, *, schema=None, thinking='off', profile=None, max_tokens=512, timeout=2400):
        if thinking not in ('on','off'):raise ValueError('thinking must be on or off.')
        if type(timeout) not in (int,float) or not 0<timeout<=86400:raise ValueError('Use a finite model timeout of at most 24 hours.')
        value={'prompt':prompt,'thinking':thinking,'max_tokens':max_tokens}
        if schema is not None:value['schema']=schema
        if profile is not None:value['profile_id']=profile
        current=self.client.call('/local-ai/generate',value);entity=current['id'];deadline=time.monotonic()+timeout
        try:
            while current['state'] not in {'succeeded','failed','cancelled','unknown','interrupted'}:
                if time.monotonic()>=deadline:
                    self.client.call('/local-ai/generations/'+entity+'/cancel',{})
                    raise ModelGenerationError({**current,'error':'Model request timed out; cancellation was requested. Polling is required to prove END.'})
                time.sleep(.03)
                current=self.client.call('/local-ai/generations/'+entity)
        except KeyboardInterrupt:
            self.client.call('/local-ai/generations/'+entity+'/cancel',{})
            raise
        if current['state']!='succeeded' or not current.get('request_end_confirmed'):raise ModelGenerationError(current)
        return current['result'] if schema is not None else current['text']


def private_json(path, *, limit=262144):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,'rb') as stream:
        info=os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size>limit:raise ValueError('Task model control data exceeds its supported bounds.')
        raw=stream.read(limit+1)
    if len(raw)>limit:raise ValueError('Task model control data exceeds its supported bounds.')
    def invalid(_):raise ValueError('Nonfinite JSON is unavailable.')
    def pairs(items):
        result={}
        for key,value in items:
            if key in result:raise ValueError('Duplicate JSON keys are unavailable.')
            result[key]=value
        return result
    return json.loads(raw,parse_constant=invalid,object_pairs_hook=pairs)


def write_private(path,value):
    temporary=path.with_name('.'+path.name+'-'+uuid4().hex)
    fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'w',encoding='utf-8') as stream:
        json.dump(value,stream,allow_nan=False,ensure_ascii=False);stream.flush();os.fsync(stream.fileno())
    os.replace(temporary,path)

class TaskTransport:
    def __init__(self, context):
        self.context=context
        self.operations=set()
        self.lock=threading.Lock()
    def call(self,path,body=None):
        context=self.context
        if not context:raise ModelGenerationError({'error':'Approve Function model access before calling a model. Functions must not load models directly.'})
        root=Path(context['directory'])
        if path=='/local-ai/generate' and isinstance(body,dict):
            with self.lock:
                if len(self.operations)>=64:raise ModelGenerationError({'error':'The task model operation limit is64. No further request was accepted.'})
                entity=str(uuid4());folder=root/entity;folder.mkdir(mode=0o700)
                self.operations.add(entity)
            request={'operation_id':entity,'capability':context['capability'],'value':body,
                     'main_thread':threading.current_thread() is threading.main_thread()}
            # A broker sees only completed request.json files, never half a write.
            write_private(folder/'request.json',request);self.operations.add(entity)
            return {'id':entity,'state':'queued'}
        prefix='/local-ai/generations/'
        if not path.startswith(prefix):raise ValueError('Task model access exposes generation, status and cancellation only.')
        parts=path[len(prefix):].split('/');entity=parts[0]
        if entity not in self.operations:raise ValueError('This model operation is outside the current task scope.')
        folder=root/entity
        if len(parts)==2 and parts[1]=='cancel' and body=={}:
            write_private(folder/'cancel.json',{'capability':context['capability']})
            return {'id':entity,'state':'cancelling'}
        if len(parts)!=1 or body is not None:raise ValueError('Unsupported task model operation.')
        try:return private_json(folder/'response.json')
        except FileNotFoundError:return {'id':entity,'state':'queued'}
