"""Native local model owner: pinned artifacts, persistent process, isolated slots.

This private llama.cpp endpoint is never published as an API or a remote target.
All effects are owner commands on the existing authenticated Personal service.
"""
from .workload_limits import current as workload_limits
from . import generation_identity

from copy import deepcopy
import fcntl
import hashlib
import http.client
from importlib.resources import files
import json
import math
import os
from pathlib import Path
import platform
import re
import secrets
import socket
import sqlite3
import stat
import tarfile
from threading import Event, RLock, Thread
import time

from jsonschema import Draft202012Validator, SchemaError
from referencing import Registry
from spl.hardware import hardware, cache_directory
from .database import safe_directory
from .inference_adapter import BoundedConnection, InterruptWait, close_transport, output_schema, validated_output
from .local_python.environment import write_json
from .local_python.service import PythonFailure
from .local_python.supervisor import OwnedProcess
from .native_artifacts import NativeArtifacts
from .model_catalog import ModelError
from .model_pool import ModelPool, RecoveredProcess
from .validation import new_id,loads
from .errors import PersonalError

GIB = 1 << 30
TERMINAL = {"succeeded", "failed", "cancelled", "unknown", "interrupted"}


class RequestThreadUnavailable(PythonFailure, RuntimeError):
    """Keep RuntimeError compatibility and a safe structured API failure."""

    def __init__(self, error):
        super().__init__('request_thread_unavailable',503,'The model request could not start.')
        self.args = error.args


def fail(code, message, status=422):
    raise PythonFailure(code, status, message)


def reasoning_budget(value):
    # Keep an answer allowance inside this one request's existing token cap.
    return min(512,value['max_tokens']//2) if value.get('thinking','off')=='on' else 0


def validate_final_answer(text, calls):
    # Tool-only assistant turns are valid; only a final answer needs content.
    if not calls and (not isinstance(text,str) or not text.strip()):
        raise ModelError('empty_model_answer')


def _prompt_payload(value):
    payload={'messages':value['messages'],'add_generation_prompt':True,
             'chat_template_kwargs':{'enable_thinking':value.get('thinking','off')=='on'},
             'reasoning_effort':'medium' if value.get('thinking','off')=='on' else 'none'}
    if value.get('tools'):
        payload.update(tools=value['tools'],tool_choice=value.get('_options',{}).get('tool_choice','auto'),parallel_tool_calls=value.get('_options',{}).get('parallel_tool_calls',False))
    for key in ('tool_choice','parallel_tool_calls'):
        if key in value.get('_options',{}):payload[key]=value['_options'][key]
    if 'schema' in value:payload['response_format']={'type':'json_schema','json_schema':{'schema':value['schema']}}
    return payload


def render_prompt(ai,value):
    payload=_prompt_payload(value)
    rendered=ai._json('POST','/apply-template',payload)
    if not isinstance(rendered.get('prompt'),str):fail('model_template_invalid','The model prompt could not be rendered.')
    return rendered['prompt']


def observed_gpu(directory,layers):
    """Only positive native facts imply offload; absent capped logs are unknown."""
    from spl.model_client import private_json
    try:
        value=private_json(Path(directory)/'runtime-gpu.json',limit=1024)
        count,total=value['offloaded_layers'],value['total_layers']
        if type(count) is not int or type(total) is not int or not 0<=count<=total<=65536:raise ValueError
    except (OSError,ValueError,KeyError,TypeError):
        try:raw=(Path(directory)/'stderr.log').read_bytes()[:65536].decode(errors='replace')
        except OSError:raw=''
        match=re.search(r'offloaded (\d{1,6})/(\d{1,6}) layers to GPU',raw)
        if not match:
            return {'metal':False if layers==0 else None,'offloaded_layers':0 if layers==0 else None,
                    'gpu_observation':'Disabled by settings or unavailable hardware' if layers==0 else 'Unverified: native offload proof is unavailable.'}
        count,total=map(int,match.groups())
        if not 0<=count<=total<=65536:return {'metal':None,'offloaded_layers':None,'gpu_observation':'Unverified: native offload proof is invalid.'}
    return {'metal':count>0,'offloaded_layers':count,'gpu_observation':f'Runtime confirmed {count}/{total} layers offloaded to GPU.'}


def completion_options(options,tools):
    if options is None:return {}
    allowed={'temperature','top_p','top_k','min_p','repeat_penalty','presence_penalty','frequency_penalty','seed','stop','tool_choice','parallel_tool_calls','allow_length','check_context'}
    if not isinstance(options,dict) or set(options)-allowed:fail('invalid_options','Unsupported native generation option.')
    checked=deepcopy(options)
    for name,low,high in [('temperature',0,2),('top_p',0,1),('min_p',0,1),('repeat_penalty',0,2),('presence_penalty',-2,2),('frequency_penalty',-2,2)]:
        if name in checked:
            n=checked[name]
            if type(n) not in (int,float) or not math.isfinite(n) or not low<=n<=high or name=='top_p' and n==0:
                fail('invalid_options','Sampling is outside the supported range.')
    for name,lo,hi in [('top_k',0,1000),('seed',-1,2147483647)]:
        if name in checked and (type(checked[name]) is not int or not lo<=checked[name]<=hi):fail('invalid_options','Sampling integer is outside the supported range.')
    for name in ('parallel_tool_calls','allow_length','check_context'):
        if name in checked and type(checked[name]) is not bool:fail('invalid_options','Generation flags must be boolean.')
    choice=checked.get('tool_choice','auto' if tools else 'none')
    if not isinstance(choice,str) or choice not in {'auto','none','required'} or choice=='required' and not tools:
        fail('invalid_options','Choose auto, none or required for declared tools.')
    if 'stop' in checked:
        values=[checked['stop']] if isinstance(checked['stop'],str) else checked['stop']
        if not isinstance(values,list) or not 1<=len(values)<=4 or any(not isinstance(s,str) or not 1<=len(s.encode())<=128 for s in values):
            fail('invalid_options','Use up to4 bounded stop strings.')
    return checked


def checked_tools(tools, *, limits=None):
    from .workload_limits import current
    limits=limits or current()
    if not isinstance(tools, list) or len(json.dumps(tools).encode()) > limits['schema_bytes']:
        fail("tools_invalid", "Tool schemas exceed the selected workload profile schema byte budget. Open Resources to review it.")
    result = {}
    for tool in tools:
        function = tool.get("function") if isinstance(tool, dict) and tool.get("type") == "function" else None
        if not isinstance(function, dict) or set(function) - {"name", "description", "parameters"}:
            fail("tools_invalid", "Each tool needs a name, description and JSON Schema.")
        name = function.get("name")
        if (
            not isinstance(name, str)
            or not name.isascii()
            or not name.replace("_", "").replace("-", "").isalnum()
            or len(name) > 64
            or name in result
        ):
            fail("tools_invalid", "Tool names must be unique ASCII identifiers.")
        schema = function.get("parameters")
        try:
            Draft202012Validator.check_schema(schema)
        except (TypeError, ValueError, SchemaError):
            fail("tools_invalid", "Tool parameters must be a valid JSON Schema.")

        # Remote schema retrieval is never allowed. Local references only.
        def refs(node):
            if isinstance(node, dict):
                if "$ref" in node and (not isinstance(node["$ref"], str) or not node["$ref"].startswith("#/")):
                    fail("tools_invalid", "External schema references are unavailable.")
                for value in node.values():
                    refs(value)
            elif isinstance(node, list):
                for value in node:
                    refs(value)

        refs(schema)
        result[name] = schema
    return result


def validate_call(tools, call, *, limits=None):
    schemas = checked_tools(tools,limits=limits)
    if not isinstance(call, dict) or set(call) - {"name", "arguments", "id"} or call.get("name") not in schemas:
        fail("tool_unknown", "The model requested a tool outside this run’s approved list.")
    arguments = call.get("arguments")
    try:
        # Python's JSON parser accepts NaN/Infinity; the wire contract does not.
        encoded = json.dumps(arguments, allow_nan=False)
        if len(encoded.encode()) > (limits or workload_limits())['request_bytes']//2:
            fail('tool_arguments_invalid', 'Tool arguments exceed the selected JSON request envelope.')
        validator = Draft202012Validator(schemas[call["name"]], registry=Registry())
        valid = isinstance(arguments, dict) and validator.is_valid(arguments)
    except (RecursionError, ValueError, TypeError):
        valid = False
        validator = None
    if not valid:
        exc=PythonFailure("tool_arguments_invalid",422,"Arguments for " + call["name"] + " do not match its JSON Schema.")
        if validator and call['name'] in ('plan_task','revise_task'):
            from .plan_checks import schema_report
            exc.details=schema_report(validator,arguments)
        raise exc
    return call



def native_protocol_failure(path,status,raw,*,oversized=False):
    """Closed diagnostics from an owned native endpoint, never request text.

    Native error strings can echo prompts, paths or credentials. Retain only
    recognized protocol reasons and bounded structural HTTP metadata.
    """
    message='';kind=None
    if not oversized:
        try:body=json.loads(raw)
        except (ValueError,UnicodeError,RecursionError):body=None
        error=body.get('error') if isinstance(body,dict) else None
        if isinstance(error,dict):
            message=error.get('message') if isinstance(error.get('message'),str) else ''
            if isinstance(error.get('type'),str) and error['type'] in {'invalid_request_error','server_error','not_supported_error','not_found_error','authentication_error'}:kind=error['type']
    details={'source':'owned native runtime','http_status':status,'endpoint':path.split('?',1)[0],
             'native_error_type':kind,'response_exceeded_limit':oversized}
    normalized=message.casefold()
    if normalized.startswith('image input is not supported'):
        code='model_image_input_unavailable'
        public='This model runtime cannot read images in its current setup. Add its matching vision projector (mmproj) in Models, then explicitly retry. The attached image is kept.'
        details.update(category='image_input_unavailable',native_message='image input is not supported - hint: if this is unexpected, you may need to provide the mmproj')
    elif normalized.startswith('audio input is not supported'):
        code='model_audio_input_unavailable'
        public='This model runtime cannot read audio in its current setup. Review its audio components in Models, then explicitly retry. The attached file is kept.'
        details.update(category='audio_input_unavailable',native_message='audio input is not supported - hint: if this is unexpected, you may need to provide the mmproj')
    elif normalized.startswith('video input is not supported'):
        code='model_video_input_unavailable'
        public='This model runtime cannot read video in its current setup. Review its vision components in Models, then explicitly retry. The attached file is kept.'
        details.update(category='video_input_unavailable',native_message='video input is not supported - hint: if this is unexpected, you may need to provide the mmproj')
    elif normalized.startswith('unsupported content[].type'):
        code='model_input_type_unsupported'
        public='This model runtime does not accept this attachment content type. The attached file is kept; review the file format and model runtime before explicitly retrying.'
        details.update(category='input_type_unsupported',native_message='unsupported content[].type')
    else:
        code='runtime_protocol_error'
        public='The model runtime rejected the request (HTTP '+str(status)+'). Review the saved native diagnostic and model setup before explicitly retrying.'
        details.update(category='native_response_too_large' if oversized else 'native_request_refused',native_message=None)
    failure=ModelError(code);failure.public_message=public;failure.details=details
    return failure


def count_prompt(ai, value):
    """Count the same native template/options used by the accepted request."""
    if any(isinstance(m.get('content'),list) and any(p.get('type')!='text' for p in m['content'] if isinstance(p,dict)) for m in value['messages']):
        payload=_prompt_payload(value)
        count=ai._json('POST','/v1/chat/completions/input_tokens',payload).get('input_tokens')
        if type(count) is not int or count<0:fail('model_tokens_unknown','The multimodal input token count was unavailable. No generation was dispatched.')
        return count+4
    prompt=render_prompt(ai,value)
    tokens=ai._json('POST','/tokenize',{'content':prompt,'add_special':True}).get('tokens')
    if not isinstance(tokens,list) or any(type(t) is not int or t<0 for t in tokens):
        fail('model_tokens_unknown','The model token count was unavailable.')
    return len(tokens)+4


def native_connection(ai,seconds):
    if getattr(ai,'docker_socket',None):
        from .docker_llama import UnixConnection
        return UnixConnection(ai.docker_socket,seconds=seconds)
    return BoundedConnection(ai.port,timeout=seconds,seconds=seconds)



def verified_component_paths(profile,paths):
    """Hydrate only components present in the verified imported manifest.

    A legacy top-level projector record never selected or verified a runtime
    component. It cannot silently become a grant when an old home is reopened.
    """
    if profile.get('origin')!='imported':return {}
    matched=[]
    for file,path in zip(profile.get('files',[]),paths):
        for component in profile.get('components',[]):
            if component.get('role') in {'weights','projector'} and all(component.get(key)==file.get(key) for key in ('name','sha256','bytes')):
                matched.append((component['role'],path));break
    projectors=[path for role,path in matched if role=='projector']
    weights=[path for role,path in matched if role=='weights']
    if len(projectors)!=1 or not weights:return {}
    return {'weights':weights[0],'projector':projectors[0]}


def runtime_profile(profile,installed):
    if profile.get('origin')=='imported' and installed.get('trial_memory_bytes'):
        profile={**profile,'trial_memory_bytes':installed['trial_memory_bytes']}
    roles=installed.get('task_components',{})
    if not roles.get('projector'):return profile
    components=[c for c in profile.get('components',[]) if c['role'] in roles]
    return {**profile,'bytes':sum(c['bytes'] for c in components),'projector_bytes':sum(c['bytes'] for c in components if c['role']=='projector')}


def estimate(profile, host, context=4096, slots=1, gpu_use="auto", gpu_device=-1):
    weights=profile["bytes"];unknown=list(profile.get('unknown_memory_terms',[]))
    kv_rate=profile.get('kv_bytes_per_token')
    recurrent_rate=profile.get('recurrent_bytes',0)
    # Recompute derived geometry from retained GGUF facts for older imports.
    # Unrelated unknown expenses keep their original uncertainty designation.
    if profile.get('origin')=='imported' and profile.get('metadata'):
        from .model_import_profile import memory_geometry
        facts=memory_geometry(profile['metadata'])
        kv_rate=facts['kv_bytes_per_token'];recurrent_rate=facts['recurrent_bytes']
        unknown=list(dict.fromkeys([key for key in unknown if key not in {'kv_bytes','recurrent_bytes'}]+facts['unknown_memory_terms']))
    kv=kv_rate*context*slots if kv_rate is not None else None
    recurrent=recurrent_rate*slots if recurrent_rate is not None else None
    workspace=max(512 << 20,weights//20)
    if profile.get('origin')=='imported':
        from .model_import_profile import import_memory_margin
        uncertainty=import_memory_margin(profile)
    else:uncertainty=profile.get('estimate_margin_bytes',512 << 20)
    engine=profile.get('engine',{}).get('id','llama.cpp')
    if engine!='llama.cpp':
        from .task_adapters import task_adapter,ADAPTERS
        if engine in ADAPTERS:
            adapter=task_adapter(profile,next(iter(profile['tasks'])))
            demand=adapter.estimate(profile,{},'host','cpu').admission()['memory_terms']
            weights=demand['weights_bytes'];workspace=demand['workspace_bytes'];kv=demand.get('kv_bytes',0)
            recurrent=demand.get('recurrent_bytes',0);uncertainty=demand['uncertainty_bytes']
            unknown=[k for k in ('kv_bytes','recurrent_bytes','workspace_bytes') if demand.get(k,0) is None]
            if not any(mode in adapter.accelerators for mode in ('metal','cuda','vulkan')):gpu_use='off'
        else:gpu_use='off'
    if kv is None and 'kv_bytes' not in unknown:unknown.append('kv_bytes')
    if recurrent is None and 'recurrent_bytes' not in unknown:unknown.append('recurrent_bytes')
    known=weights+(kv or 0)+(recurrent or 0)+workspace
    trial=bool(profile.get('trial_memory_bytes'))
    resident=profile.get('trial_memory_bytes') or known+uncertainty
    if trial:uncertainty=max(0,resident-known)
    # Fixed planning allowance only. Actual admission uses the owner's OS
    # reserve once; MemAvailable is never reduced by another machine percentage.
    reserve=host['memory'].get('os_reserve_bytes',2*GIB)
    capacity=max(0,host['memory']['total_bytes']-reserve)
    available=host['memory']['available_bytes']
    from .gpu import offload_plan,selected_gpu
    gpu=selected_gpu(host,gpu_device)
    numeric={'resident_bytes':resident,'kv_bytes':kv,'workspace_bytes':workspace,'recurrent_bytes':recurrent}
    current_plan=offload_plan(profile,{'terms':numeric},gpu,gpu_use,-1)
    machine_gpu={k:v for k,v in gpu.items() if k!='available_memory_bytes'} if gpu else None
    capacity_plan=offload_plan(profile,{'terms':numeric},machine_gpu,gpu_use,-1)
    ram=capacity_plan['ram_bytes'];current_ram=current_plan['ram_bytes']
    incomplete=bool(unknown) and not trial
    capacity_status='Not assessed: incomplete GGUF memory geometry' if incomplete else 'Trial reservation; compatibility unproven' if trial else 'Estimate exceeds memory capacity; review or try with warning' if ram>capacity else 'Fits on this computer'
    availability_status='Not assessed: incomplete GGUF memory geometry' if incomplete else 'Memory reading unavailable' if available is None else 'Not enough free memory now' if current_ram>available else 'Enough free memory now'
    status='Unknown' if incomplete or available is None else 'Tight' if ram>capacity or current_ram>available else 'Fits'
    return {
        'status':status,'trial_reservation_bytes':profile.get('trial_memory_bytes'),
        'reason':'RAM and dedicated VRAM are assessed separately; unified memory is counted once. Estimates and sampled process RSS are not a verified physical minimum.',
        'gpu':current_plan,'capacity':{'status':capacity_status,'bytes':capacity},
        'availability':{'status':availability_status,'hint':'Resources are checked again before launch. Waiting can release owned idle runtimes.'},
        'recommended_quantization':profile['quantization'],'speed':'Not measured on this computer',
        'sampled_at':host.get('sampled_at'),'estimate_source':profile.get('estimate_method','Catalog geometry and runtime allowances; not a measurement'),
        'terms':{'weights_bytes':weights,'kv_bytes':kv,'kv_method':profile.get('kv_method','Conservative context estimate'),
            'recurrent_bytes':recurrent,'workspace_bytes':workspace,'uncertainty_bytes':uncertainty,
            'resident_bytes':None if profile.get('compatibility_unknown') and not trial else resident,'reserved_bytes':resident,
            'known_components_estimate_bytes':known,'physical_minimum_bytes':None,
            'loading_peak_bytes':None,'loading_peak_source':'Not measured; runtime allowance is reserved',
            'unknown_memory_terms':unknown,'trial_reservation_bytes':profile.get('trial_memory_bytes'),
            **({'resident_lower_bound_bytes':known,'resident_lower_bound_verified':False} if unknown else {}),
            'os_reserve_bytes':reserve,'available_bytes':available,'context_tokens':context,'slots':slots,
            'unified_memory_counted_once':bool(gpu and gpu.get('unified_memory'))}}


class LocalAI(ModelPool, NativeArtifacts):
    def __init__(self, service, *, model_owner=None, runtime_key=None):
        self.service = service
        self.model_owner = model_owner
        self.root = (model_owner.root / "embedding-runtime" if runtime_key == "embedding" else model_owner.root / "runtimes" / runtime_key) if model_owner else service.store.home / "local-ai"
        self.bound_profile = None if runtime_key == "embedding" else runtime_key
        self.runtimes = {}
        self.pin_lock = RLock()
        self.pins = {}
        self.agent_models = {}
        os.close(safe_directory(self.root))
        self.cache = cache_directory()
        os.close(safe_directory(self.cache))
        from .task_catalog import load_catalog
        # Bundled profile definitions are read-only; each instance changes only
        # its top-level runtime selection. Do not retain another full catalog
        # for every model used during a long Personal session.
        self.snapshot = {**model_owner.snapshot} if model_owner else load_catalog()
        from .gpu_runtime import official_runtime
        selected=official_runtime(hardware(),service.host.policy()['limits'].get('gpu_device',-1),service.host.policy()['limits'].get('gpu_use','auto'))
        if selected:self.snapshot['runtime']=selected
        self.digest = hashlib.sha256(json.dumps(self.snapshot, sort_keys=True).encode()).hexdigest()
        if model_owner is None:
            from .model_imports import ModelImports
            self.imports=ModelImports(self)
        self.lock = model_owner.lock if model_owner else RLock()
        self.resource_changed = model_owner.resource_changed if model_owner else Event()
        self.download_thread = None
        self.download_id = None
        self.cancel_download = Event()
        self.response = None
        self.models = {}
        for path in self.root.glob("model-*.json"):
            data = json.loads(path.read_text())
            if data["state"] == "setting_up":
                data.update(state="needs_setup", error="Runtime setup was interrupted. Choose Set up runtime to continue.")
                write_json(path, data)
            elif data["state"] in {"downloading", "verifying"}:
                data["state"] = "paused"
                write_json(path, data)
            self.models[data["profile_id"]] = data
        selection = self.root / "selection.json"
        self.selected = json.loads(selection.read_text()) if selection.is_file() else []
        self.generations = {}
        self.memory_observations = []
        self.guards = {}
        self.threads = {}
        self.cancels = {}
        for path in self.root.glob("generation-*.json"):
            data = json.loads(path.read_text())
            if data["state"] not in TERMINAL:
                data.update(
                    state="interrupted",
                    error="Personal restarted. This inference is not replayed.",
                    request_end_confirmed=False,
                )
                write_json(path, data)
            self.generations[data["id"]] = self._history_summary(data)
            self._remember_memory_observation(data)
        self._recovered_generations={entity for entity,g in self.generations.items() if not g.get("request_end_confirmed")}
        self._recover_generation_ends()
        self.request_lock = RLock()
        self.server = None
        self.loaded = None
        self.slots = []
        self.last_runtime = {"state": "unloaded", "exit_confirmed": True}
        self.stopping = Event()
        self.maintenance = Event()
        self.maintenance_polls = 0
        from .linux_memory import MemoryPressure
        self.pressure=MemoryPressure()
        self._restore_runtime()
        if self.loaded:self.maintenance.set()
        self.watcher=None
        if model_owner is None or self.loaded:self._start_idle()
        self.embedding = LocalAI(service, model_owner=self, runtime_key="embedding") if model_owner is None else None
        if model_owner is None:
            if self.bound_profile:self.runtimes[self.bound_profile]=self
            if self.embedding.bound_profile:self.runtimes[self.embedding.bound_profile]=self.embedding
            for folder in (self.root/"runtimes").glob("*"):
                if folder.is_dir() and not folder.is_symlink():
                    self.profile(folder.name)
                    self.runtimes[folder.name]=LocalAI(service,model_owner=self,runtime_key=folder.name)
            from .model_qualification import Qualifications
            self.qualifications=Qualifications(self)
            from .cuda_build import CudaBuild
            self.cuda_build=CudaBuild(self)
            from .official_cuda import OfficialCuda
            self.official_cuda=OfficialCuda(self)
            self.refresh_backend()

    def all_profiles(self,*,history=False):
        imports=getattr(self.owner,'imports',None)
        from .task_catalog import compatible_profile
        return [*self.snapshot['profiles'],*([compatible_profile(p) if 'files' in p else p for p in imports.profiles(history=history)] if imports else [])]

    def profile(self, entity):
        # A lookup of one bundled model must not copy and normalize every
        # imported bundle. Catalog/readiness checks do hundreds of lookups;
        # those temporary trees otherwise inflate the long-lived allocator.
        value = next((x for x in self.snapshot['profiles'] if x['id'] == entity), None)
        if value is None:
            imports=getattr(self.owner,'imports',None)
            snapshot=imports.profile_snapshot if imports is not None else {}
            imported=snapshot.get(entity) if isinstance(entity,str) else None
            if imported is not None:
                from .task_catalog import compatible_profile
                value=compatible_profile(imported) if 'files' in imported else deepcopy(imported)
        if value is None:
            fail("missing_entity", "Model profile not found.", 404)
        return value

    def request_runtime(self,host=None,limits=None,*,verify_cuda=False,preference=None):
        root=self.owner
        from .gpu_runtime import official_runtime
        host=host or hardware();limits=limits or self.service.host.policy()['limits']
        built=root.cuda_build.runtime(host) if getattr(root,'cuda_build',None) and limits.get('gpu_use')!='off' else None
        cuda=getattr(root,'official_cuda',None)
        if cuda:
            preference=preference or cuda.selection['backend']
            from .gpu_runtime import runtime_choice
            runtime,reason=runtime_choice(host,limits.get('gpu_device',-1),limits.get('gpu_use','auto'),
                installed_cuda=cuda.installed(host,verify=verify_cuda) if limits.get('gpu_use')!='off' and preference!='CPU' else None,built_cuda=built,preference=preference,rejected=cuda.rejected(host))
        else:runtime=built or official_runtime(host,limits.get('gpu_device',-1),limits.get('gpu_use','auto'));reason='Selected from owner backend preferences.'
        return runtime,reason

    def refresh_backend(self,host=None,limits=None,*,verify_cuda=False):
        root=self.owner
        from threading import current_thread
        if getattr(root,'cuda_build',None) and not root.cuda_build.state.get('end_confirmed'):return
        if getattr(root,'official_cuda',None) and not root.official_cuda.state.get('end_confirmed'):return
        if getattr(root,'download_thread',None) and root.download_thread.is_alive():return
        runtime,root.backend_reason=self.request_runtime(host,limits,verify_cuda=verify_cuda)
        if runtime and runtime!=root.snapshot['runtime']:
            with root.lock:
                for member in root._members():
                    member.snapshot['runtime']=deepcopy(runtime)
                    member.digest=hashlib.sha256(json.dumps(member.snapshot,sort_keys=True).encode()).hexdigest()

    def hardware_view(self,*,rescan=False,limits=None):
        host=hardware(rescan=rescan)
        self.refresh_backend(host,limits,verify_cuda=rescan)
        runtime=self.owner.snapshot['runtime']
        if runtime.get('backend')=='CUDA' and (runtime.get('official_cuda') or runtime.get('built')):
            from .gpu import selected_gpu
            gpu=selected_gpu(host,self.service.host.policy()['limits'].get('gpu_device',-1))
            if gpu and gpu.get('vendor')=='NVIDIA' and gpu.get('driver',{}).get('loaded') and gpu.get('cuda',{}).get('driver_max_version'):
                gpu.update(default_backend=gpu.get('backend'),backend='CUDA',available=True,state='Ready',reason=('Consented official CUDA pair selected; only the loaded NVIDIA driver is required.' if runtime.get('official_cuda') else 'Verified user-built CUDA runtime selected; Vulkan software is optional for this backend.'))
                host['selected_runtime']={'backend':'CUDA','device_id':gpu['id'],'fingerprint':runtime['sha256']}
        limits=self.service.host.policy()['limits'];cuda=getattr(self.owner,'official_cuda',None)
        force_cpu=limits.get('gpu_use')=='off' or cuda and cuda.selection['backend']=='CPU'
        host['chosen_backend']='CPU' if force_cpu else runtime.get('backend','CPU');host['backend_reason']=getattr(self.owner,'backend_reason','')
        if getattr(self.owner,'official_cuda',None):host['cuda_runtime']=self.owner.official_cuda.view(host)
        host.update(getattr(self.owner,'_rescan_receipt',{}))
        telemetry=getattr(self.service,'telemetry',None)
        if telemetry:telemetry.hardware(host)
        return host

    def rescan_hardware(self):
        with self.lock:
            if self.download_thread and self.download_thread.is_alive():
                fail('model_busy','Finish or cancel runtime setup before rescanning.',409)
            host=self.hardware_view(rescan=True)
            self.owner._rescan_receipt={'message':'Hardware refreshed. Loaded models keep their current backend until unloaded; the new backend applies on the next load.','refreshed_at':time.time()}
        return {**host,**self.owner._rescan_receipt}

    def storage_bytes(self):
        # Stream names without constructing/interning a Path for every cache
        # entry. Group inode sets by device instead of allocating one tuple
        # and a second device integer per file. Hard links still count once.
        seen={};total=0
        for directory,_,names in os.walk(self.cache,followlinks=False):
            for name in names:
                try:info=os.stat(os.path.join(directory,name),follow_symlinks=False)
                except FileNotFoundError:continue  # concurrent atomic publication
                if not stat.S_ISREG(info.st_mode):continue
                inodes=seen.get(info.st_dev)
                if inodes is None:inodes=seen[info.st_dev]=set()
                if info.st_ino not in inodes:inodes.add(info.st_ino);total+=info.st_size
        return total

    def select(self, entity):
        self.service.local_python._mutation()
        profile = self.profile(entity)
        if profile.get('engine',{}).get('id','llama.cpp')!='llama.cpp':fail('model_kind_invalid','Run this task engine through Studio or the task SDK.',409)
        if profile.get('deleted'):fail('model_deleted','This imported model was removed. Choose another model.',409)
        with self.lock:
            if entity not in self.selected:self.selected.append(entity)
            write_json(self.root / "selection.json", self.selected)
            return {"selected_profile_ids": self.selected}

    def selected_demands(self):
        host = hardware()
        limits = self.service.host.policy()["limits"]
        with self.owner.pin_lock:chosen=set(self.selected)|set(self.owner.agent_models.values())
        for fn in self.service.local_python.list('solutions'):
            if fn['state']=='approved':
                chosen.update(p for p in fn.get('model_access',{}).get('profiles',[]) if p!='auto')
                chosen.update(p for rule in fn.get('model_access',{}).get('tasks',{}).values() for p in rule['profiles'] if p!='auto')
        with self.owner.pin_lock:
            chosen.update(p for pin in self.owner.pins.values() for p in pin.get('task_profiles',[]))
        return [
            estimate(runtime_profile(self.profile(p),self.owner.models.get(p,{})), host, limits.get("model_context_tokens", 4096), limits.get("model_slots", 1))[
                "terms"
            ]["resident_bytes"]
            for p in chosen if not self.profile(p).get("deleted") and not self.profile(p).get("compatibility_unknown")
        ]

    def catalog(self,*,configuration=None,placement=None):
        if placement not in {None,'host','docker'}:fail('invalid_schema','Choose a catalog placement of host or docker.')
        host = hardware() if configuration else self.hardware_view()
        limits = dict(self.service.host.policy()["limits"])
        if configuration:
            if configuration.get('run_on') not in {'auto','cpu','gpu'} or type(configuration.get('context_tokens')) is not int or not 512<=configuration['context_tokens']<=9007199254740991:
                fail('invalid_chat_settings','Choose Auto, CPU or GPU and a finite context of at least 512 tokens. The selected model and available memory are checked before loading.')
            limits['model_context_tokens']=configuration['context_tokens']
            if configuration['run_on']!='auto':limits['gpu_use']='off' if configuration['run_on']=='cpu' else 'on'
        if not configuration:self.refresh_backend(host,limits)
        profiles = []
        memory_resources=self.service.host.resources()
        docker_facts=self.service.placements.docker()
        for item in self.all_profiles():
            value = deepcopy(item)
            value["catalog_digest"] = self.digest
            geometry=runtime_profile(value,self.owner.models.get(value["id"],{}))
            installed=self.model(value['id'])
            if installed.get('id') and installed.get('placement_id'):
                value['setup']={key:deepcopy(installed[key]) for key in ('id','operation_id','state','phase','end_confirmed','error','error_code','error_phase','source_host','component_role','downloaded_bytes','download_total_bytes','verified_bytes','verification_total_bytes','transfer_bytes_per_second','transfer_eta_seconds') if key in installed}
            target=placement or self.service.placements.preferred(value) or installed.get('placement') or ('docker' if docker_facts.get('available') else 'host')
            planning_gpu='off' if target=='docker' and not (platform.system()=='Linux' and docker_facts.get('nvidia_runtime')) else limits.get('gpu_use','auto')
            value["fit"] = estimate(geometry, host, limits.get("model_context_tokens", 4096), limits.get("model_slots", 1),planning_gpu,limits.get("gpu_device",-1))
            value.update(
                state=installed['state'],
                selected_execution={'placement':target,'runtime_backend':(installed.get('runtime_backend') if installed.get('placement')==target else None) or ('CPU' if planning_gpu=='off' else 'Not configured; capability only'),'consent_required':self.service.placements.resolve(value) is None},
                downloadable=(platform.system(),platform.machine()) == (self.snapshot["runtime"]["os"],self.snapshot["runtime"]["arch"]),
                runtime_download_bytes=self.snapshot["runtime"]["bytes"],
                runtime_source=self.snapshot["runtime"]["sources"][0],
            )
            from .gpu_runtime import runtime_files
            value['runtime_files']=deepcopy(runtime_files(self.snapshot['runtime']))
            from .gpu import selected_gpu,offload_plan
            gpu=selected_gpu(host,limits.get('gpu_device',-1))
            value['gpu_plan']=offload_plan(geometry,value['fit'],gpu,planning_gpu,limits['gpu_layers']) if value['fit']['terms']['resident_bytes'] else None
            if value['gpu_plan']:
                from .memory_admission import assessment
                amount=value['gpu_plan']['ram_bytes']
                if value.get('engine',{}).get('id')!='llama.cpp':
                    from .task_adapters import ADAPTERS
                    engine=ADAPTERS.get(value['engine']['id'])
                    if engine:
                        accelerator='metal' if limits['gpu_use']!='off' and gpu and gpu.get('backend')=='Metal' and 'metal' in engine.accelerators else 'cpu'
                        amount=engine.estimate(value,{},'host',accelerator).admission()['memory_bytes']
                memory=assessment(self.service,{'profile_id':value['id'],'configuration':configuration,'memory_bytes':amount,'memory_terms':value['fit']['terms']},resources=memory_resources)
                value['fit']['memory_assessment']=memory
                if memory['blocked']:
                    if memory['hard_exceeded']:
                        status="Won't fit"
                        capacity='Exceeds configured memory budget' if 'Personal memory limit' in memory['hard_exceeded'] else "Won't fit on this computer"
                    elif memory['reason_code']=='memory_estimate_unknown':
                        status='Unknown';capacity='Not assessed: incomplete GGUF memory geometry'
                    elif memory['reason_code'] in {'memory_measurement_unavailable','memory_measurement_stale'}:
                        status='Unknown';capacity='Not assessed: memory reading '+('unavailable' if memory['reason_code']=='memory_measurement_unavailable' else 'stale')
                    else:
                        status='Tight';capacity='Needs memory pressure review' if memory['reason_code']=='soft_memory_estimate' else 'Waiting for available memory'
                    known_limits=[n for n in memory['limits'].values() if type(n) is int and n>=0]
                    value['fit']['status']=status
                    value['fit']['capacity'].update(status=capacity,bytes=min(known_limits))
                    value['fit']['availability'].update(status=memory['message'],hint=memory['summary'])
            from .catalog_fit import project
            committed=sum(r.loaded.get('docker_memory_bytes',0) for r in self.owner._members() if r.loaded and r.loaded.get('profile_id')!=value['id'])+sum(h.get('docker_memory_bytes',0) for h in getattr(getattr(self.service,'task_models',None),'holds',{}).values())
            value['fit']=project(value['fit'],target,docker_facts,host['memory']['total_bytes'],limits['memory_cap_bytes'],committed=committed)
            manager=getattr(self.owner,'qualifications',None)
            value['qualification']=manager.summary(item['id'],host,limits) if manager and item['kind']=='chat' else None
            from .task_qualification import SUPPORTED
            value['task_qualifications']={task:manager.summary(item['id'],host,limits,task=task) for task in value['tasks'] if task in SUPPORTED} if manager else {}
            if item['kind']=='task':value['qualification']=next((q for q in value['task_qualifications'].values() if q and not q.get('stale') and q.get('state')=='succeeded'),next(iter(value['task_qualifications'].values()),None))
            value['qualification_pending']=manager.pending(item['id']) if manager else None
            if value['qualification'] and not value['qualification']['stale']:
                value['fit']['speed']=value['qualification']['status']+' on this computer'
            profiles.append(value)
        from .task_catalog import recommendations
        experience=getattr(self.service,'experience',None)
        commercial_only=experience.preferences().get('commercial_only',False) if experience else False
        chosen=recommendations(profiles,host['memory']['total_bytes'],commercial_only=commercial_only)
        for value in profiles:
            value['recommended_for_tasks']=[task for task,entity in chosen.items() if entity==value['id']]
            value['recommended']=bool(value['recommended_for_tasks'])
            value['ready_tasks']=[task for task in value['tasks'] if value['engine']['id']!='llama.cpp' or task not in {'vision.describe','ocr.document'} or self.model(value['id']).get('task_components',{}).get('projector')] if value['state']=='ready' else []
            if value.get('requires_task_qualification'):
                value['ready_tasks']=[task for task in value['ready_tasks'] if (value.get('task_qualifications',{}).get(task) or {}).get('state')=='succeeded' and not value['task_qualifications'][task].get('stale')]
                value['runtime_check_required']=not bool(value['ready_tasks'])
        return {"digest": self.digest, "profiles": profiles}

    def model(self, entity):
        profile=self.profile(entity)
        if profile.get('deleted'):return {'profile_id':entity,'state':'deleted','hash_verified':False}
        if self.model_owner:
            return self.model_owner.model(entity)
        with self.lock:
            value = deepcopy(self.models.get(entity, {'profile_id': entity, 'state': 'not_downloaded', 'hash_verified': False}))
            if value['state'] == 'ready':
                try:
                    present = all(self._artifact(f).is_file() and self._artifact(f).stat().st_size == f['bytes'] for f in self.profile(entity)['files'])
                    present = present and Path(value.get('runtime_path', '')).is_file()
                except FileNotFoundError:
                    present = False
                if present and profile['engine']['id']=='llama.cpp' and value.get('placement','host')=='host' and value.get('runtime_sha256',self.snapshot['runtime']['sha256'])!=self.snapshot['runtime']['sha256']:
                    value.update(state='needs_setup',error_code='runtime_backend_changed',error='Hardware backend changed. Verify and set up the selected runtime; existing loaded models keep their backend until unloaded.')
                placements=getattr(getattr(self,'service',None),'placements',None)
                decision=placements.resolve(profile) if placements else None
                if value.get('placement_id') and (decision is None or decision['placement']!=value.get('placement','host')):
                    value.update(state='needs_setup',error='Choose and set up this runtime in the approved placement before running it.')
                if not present:
                    value.update(state='not_downloaded', hash_verified=False, error='Cached files are missing. Download and verify this model again.')
            if value['state'] == 'not_downloaded' and all(
                self._artifact(f).is_file() and self._artifact(f).stat().st_size == f['bytes']
                for f in self.profile(entity)['files']
            ):
                value['state'] = 'in_cache'
            return value

    def _state(self, **changes):
        with self.lock:
            entity = self.download_id
            data = self.models.setdefault(entity, {"profile_id": entity})
            data.update(changes)
            from .telemetry_generation import preparation_marker,reconcile
            telemetry=getattr(self.service,'telemetry',None)
            dirty=preparation_marker(data,'download') if telemetry and data.get('telemetry_operation_id') else False
            write_json(self.root / ("model-" + entity + ".json"), data)
            search=getattr(self.service,'search',None)
            if search:search.invalidate()
            saved=deepcopy(data) if dirty else None
        if saved is not None:reconcile(saved,telemetry)

    def download(self, value):
        self.service.local_python._mutation()
        if set(value) - {"profile_id", "catalog_digest", "consent", "capacity_warning_ack"} or not {"profile_id", "catalog_digest", "consent"} <= set(value) or value.get("consent") is not True:
            fail("consent_required", "Review size, license and sources before downloading.", 403)
        if getattr(self.owner,'official_cuda',None) and not self.owner.official_cuda.state.get('end_confirmed'):fail('download_busy','Finish or cancel the CUDA runtime installation first.',409)
        self.refresh_backend()
        if value["catalog_digest"] != self.digest:
            fail("catalog_changed", "Review the current catalog before downloading.", 409)
        profile = self.profile(value["profile_id"])
        if profile.get('deleted'):fail('model_deleted','This import was removed. Import a new copy to use it.',409)
        imports=getattr(self.owner,'imports',None)
        with self.lock:
            if imports and any(u['state']=='uploading' for u in getattr(imports,'uploads',{}).values()):fail('model_busy','Finish or cancel the browser file upload first.',409)
        if imports and imports.thread and imports.thread.is_alive() and profile['id']!='import-'+str(imports.current):
            fail('model_busy','Finish or cancel the current model import first.',409)
        placements=getattr(self.service,'placements',None)
        decision=placements.resolve(profile) if placements else None
        if decision is None:fail('placement_consent_required','Choose and confirm where this runtime should run. Open Library → Models → Set up → Where to run.',403)
        if decision['placement']=='docker':
            return self.service.task_setup.start(profile,{'catalog_digest':value['catalog_digest'],'placement':'docker','confirmations':decision['confirmations'],'scope':decision['scope'],'accelerator':decision['accelerator']})
        limits = self.service.host.policy()["limits"]
        fit = estimate(profile, self.hardware_view(), limits.get('model_context_tokens', 4096), limits.get('model_slots', 1),limits.get('gpu_use','auto'),limits.get('gpu_device',-1))
        if fit['capacity']['status'] == "Won't fit on this computer" and value.get('capacity_warning_ack') is not True:
            fail('capacity_warning_required', "Won't fit on this computer. Confirm explicitly to download files that cannot run within this machine's memory estimate.", 409)
        self.select(profile["id"])
        runtime = self.snapshot["runtime"]
        if (platform.system(), platform.machine()) != (runtime["os"], runtime["arch"]):
            fail(
                "runtime_unavailable",
                "This pinned runtime is for macOS arm64; no automatic driver or runtime install is available.",
            )
        with self.lock:
            if imports and any(u['state']=='uploading' for u in getattr(imports,'uploads',{}).values()):fail('model_busy','Finish or cancel the browser file upload first.',409)
            if self.download_thread and self.download_thread.is_alive():
                if self.download_id != profile["id"]:
                    fail("download_busy", "Pause or finish the current download.", 409)
                return self.model(profile["id"])
            self.download_id = profile["id"]
            self.cancel_download.clear()
            self._state(
                telemetry_operation_id=new_id(),telemetry_markers_v1=[],
                state="verifying" if self.model(profile["id"])["state"] in {"in_cache", "ready"} else "downloading",
                total_bytes=profile["bytes"],
                downloaded_bytes=0,
                hash_verified=False,
                error=None,
                placement='host',placement_id=decision['id'],
                consent={
                    "catalog_digest": self.digest,
                    "at": time.time(),
                    "files": profile["files"],
                    "runtime": runtime,
                },
            )
            self.download_thread = Thread(target=self._download, args=(profile,), daemon=True)
            self.download_thread.start()
            return self.model(profile["id"])

    def _download(self, profile):
        self._verified_artifacts = {}
        try:
            with (self.cache / "download.lock").open("a") as lease:
                from .gpu_runtime import runtime_files
                cached_files = [*profile["files"], *runtime_files(self.snapshot["runtime"])]
                all_cached = all(
                    self._artifact(f).is_file()
                    and self._artifact(f).stat().st_size == f["bytes"]
                    and self._verify(f, self._artifact(f)) == f["sha256"]
                    for f in cached_files
                )
                if self.cancel_download.is_set():
                    self._state(state="paused")
                    return
                while True:
                    if all_cached:
                        break  # Verified immutable files can be reused during another download.
                    try:
                        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if self.cancel_download.wait(0.1):
                            self._state(state="paused")
                            return
                limits = self.service.host.policy()["limits"]
                remaining = 0
                for file in profile['files']:
                    final = self._artifact(file)
                    verified = final.is_file() and final.stat().st_size == file['bytes'] and self._verify(file, final) == file['sha256']
                    if not verified:
                        partial = final.with_suffix(final.suffix + '.part')
                        present = min(file['bytes'], partial.stat().st_size) if partial.is_file() else 0
                        remaining += file['bytes'] - present
                required = remaining + (0 if all_cached else max(self.snapshot['runtime']['bytes']*4,(4<<30) if self.snapshot['runtime'].get('backend')=='ROCm' else 0))
                projected = self.storage_bytes() + required
                if (
                    required > 0 and projected > limits["model_storage_quota_bytes"]
                    or hardware()["disk"]["free_bytes"] < required + limits["disk_reserve_bytes"]
                ):
                    fail(
                        "model_storage_limit",
                        "Model files exceed the storage quota or disk reserve. Review Resources.",
                        409,
                    )
                self._state(state="verifying" if all_cached else "downloading")
                paths = []
                cached = True
                for file in profile["files"]:
                    path = self._fetch(file, weights=True)
                    if path is None:
                        self._state(state="paused")
                        return
                    cached &= self.last_fetch_cache_hit
                    blobs=getattr(self.service,'blobs',None)
                    if blobs:
                        component=next(c for c in profile['components'] if c['sha256']==file['sha256'])
                        shared=blobs.adopt(profile['id'],component,path)
                        # llama.cpp resolves GGUF siblings from the first split's
                        # filename. Register shared blobs while preserving the
                        # verified managed shard names used by that runtime.
                        if not (file.get('import_id') and re.fullmatch(r'weights-[0-9]{5}-of-[0-9]{5}\.gguf',file['name'])):path=shared
                    paths.append(str(path))
                components=verified_component_paths(profile,paths)
                self._state(state="setting_up", model_path=components.get('weights',paths[0]), model_paths=paths, cache_hit=cached,
                            **({'task_components':components} if components else {}))
                if self.snapshot['runtime'].get('built'):
                    self._state(state='ready',hash_verified=True,runtime_path=self.snapshot['runtime']['binary'],runtime_sha256=self.snapshot['runtime']['sha256'])
                    return
                if self.snapshot['runtime'].get('official_cuda'):
                    runtime=self.owner.official_cuda.installed(hardware())
                    if runtime is None or runtime['sha256']!=self.snapshot['runtime']['sha256']:
                        fail('cuda_consent_required','Verify and install the CUDA pair explicitly in Setup. Model setup never downloads CUDA archives.',409)
                    self._state(state='ready',hash_verified=True,runtime_path=runtime['binary'],runtime_sha256=runtime['sha256'])
                    return
                packed = self._fetch(self.snapshot["runtime"])
                if packed is None:
                    self._state(state="paused")
                    return
                self._state(state="setting_up")
                directory = self.cache / ("runtime-" + self.snapshot["runtime"]["sha256"])
                os.close(safe_directory(directory))
                if self.snapshot['runtime']['os']=='Linux':
                    from .cpu_runtime import extract_cpu_runtime
                    large=self.snapshot['runtime'].get('backend')=='ROCm'
                    extract_cpu_runtime(packed,directory,max_file_bytes=(2<<30) if large else (200<<20),max_total_bytes=(4<<30) if large else (400<<20),reserve_bytes=limits['disk_reserve_bytes'])
                with tarfile.open(packed, "r:gz") as archive:
                    for member in archive.getmembers():
                        if self._setup_cancelled():return
                        # Only bounded regular runtime files. Never follow archive links.
                        if not member.isfile():
                            continue
                        name = Path(member.name).name
                        if not (name == "llama-server" or name.endswith((".dylib", ".metal", ".metallib"))):
                            continue
                        if member.size > 200 << 20:
                            fail("runtime_archive_invalid", "Unexpected runtime member size.")
                        target = directory / name
                        temporary = directory / (name + "." + secrets.token_hex(8) + ".tmp")
                        with archive.extractfile(member) as source, temporary.open("xb") as output:
                            while chunk := source.read(1 << 20):
                                if self._setup_cancelled():
                                    temporary.unlink(missing_ok=True)
                                    return
                                output.write(chunk)
                        temporary.chmod(0o700 if name == "llama-server" else 0o600)
                        temporary.replace(target)
                with tarfile.open(packed, "r:gz") as archive:
                    aliases = [m for m in archive.getmembers() if m.issym() and m.name.endswith(".dylib")]
                    for _ in range(len(aliases) + 1):
                        pending = []
                        for member in aliases:
                            if self._setup_cancelled():return
                            name, target = Path(member.name).name, member.linkname
                            if Path(target).name != target or target in {".", ".."}:
                                fail("runtime_archive_invalid", "Runtime alias leaves its directory.")
                            resolved = (directory / target).resolve()
                            if not resolved.is_relative_to(directory.resolve()):
                                fail("runtime_archive_invalid", "Runtime alias leaves its directory.")
                            if not resolved.is_file():
                                pending.append(member)
                                continue
                            temporary = directory / (name + "." + secrets.token_hex(8) + ".tmp")
                            temporary.symlink_to(target)
                            temporary.replace(directory / name)
                        if not pending:
                            break
                        if len(pending) == len(aliases):
                            fail("runtime_archive_invalid", "Runtime alias target is missing.")
                        aliases = pending
                if not (directory / "llama-server").is_file():
                    fail("runtime_archive_invalid", "Runtime does not contain llama-server.")
                write_json(directory/'ready.json',{'runtime_sha256':self.snapshot['runtime']['sha256']})
                self._state(state="ready", hash_verified=True, runtime_path=str(directory / "llama-server"), runtime_sha256=self.snapshot['runtime']['sha256'])
        except (OSError, ValueError, KeyError, tarfile.TarError, ModelError, PythonFailure) as exc:
            self._state(
                state="paused" if self.cancel_download.is_set() else "failed",
                error=getattr(exc, "code", "model_download_failed"),
            )

    def _setup_cancelled(self):
        if self.cancel_download.is_set():
            self._state(state='paused')
            return True
        return False

    def pause(self):
        self.cancel_download.set()
        response = self.response
        if response:
            try:
                response.socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        return self.model(self.download_id) if self.download_id else {"state": "not_downloaded"}

    def delete(self, entity, value):
        self.service.local_python._mutation()
        if value != {"delete_cached_weights": True, "consent": True}:
            fail("consent_required", "Confirm removal of these cached weights.", 403)
        if self.profile(entity).get('origin')=='imported':
            fail('import_removal_required','Use the import removal action; catalog-cache deletion does not remove imports.',409)
        with self.lock, (self.cache / "download.lock").open("a") as transfer:
            try:
                fcntl.flock(transfer, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                fail("model_busy", "A download is using the cache.", 409)
            if any(r.loaded and r.loaded['profile_id']==entity for r in self._members()):
                fail("model_busy", "Unload the model before deleting it.", 409)
            if any(r['profile_id']==entity and not r.get('end_confirmed') for r in self.service.task_models.list()):
                fail('model_busy','Finish or cancel tasks using this profile before deleting it.',409)
            from contextlib import ExitStack
            with ExitStack() as leases:
                for file in self.profile(entity)["components"]:
                    lease=leases.enter_context((self._lease_path(file)).open("a"))
                    try:
                        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        fail("model_busy", "Another local service has loaded these weights.", 409)
                deleted,kept=self.service.blobs.release(entity)
            self.models[entity] = {
                "profile_id": entity,
                "state": "not_downloaded",
                "hash_verified": False,
                "deleted_bytes": deleted,
                "kept_shared":kept,
            }
            write_json(self.root / ("model-" + entity + ".json"), self.models[entity])
            return self.model(entity)

    def _own_reservation(self):
        with self.lock:
            if not self.loaded:
                return {"memory_bytes": 0, "cpu_millicores": 0, "processes": 0}
            return {
                "memory_bytes": self.loaded["memory_bytes"],
                "cpu_millicores": self.loaded["threads"] * 1000 if self.loaded["state"] != "loaded" or any(s["busy"] for s in self.slots) or getattr(self,'input_counting_active',False) else 0,
                "processes": self.loaded.get("processes",2),
            }

    def reservation(self):
        with self.lock:
            members=self._members() if not getattr(self,'model_owner',None) else [self]
            build=self.cuda_build.reservation() if getattr(self,'cuda_build',None) else {}
            cuda=self.official_cuda.reservation() if getattr(self,'official_cuda',None) else {}
            service=getattr(self,'service',None);is_root=not getattr(self,'model_owner',None)
            tasks=getattr(service,'task_models',None);task_hold=tasks.reservation() if tasks and is_root else {}
            setup=getattr(service,'task_setup',None);setup_hold=setup.reservation() if setup and is_root else {}
            return {k:sum(r._own_reservation()[k] for r in members)+build.get(k,0)+cuda.get(k,0)+task_hold.get(k,0)+setup_hold.get(k,0) for k in ('memory_bytes','cpu_millicores','processes')}

    def runtime(self):
        with self.lock:
            if self.model_owner:return self._runtime_view()
            members=self._members();views=[r._runtime_view() for r in members if r.bound_profile or r.loaded]
            primary=next((r for r in views if r['state']!='unloaded'),self._runtime_view())
            return {**primary,'reservation':self.reservation(),'models':views,'resident_limit':self.resident_limit(),'automatic_resident_limit':self.resident_limit(automatic=True),
                    'exit_confirmed':all(r.get('exit_confirmed',False) for r in views),
                    'embedding':self.embedding._runtime_view() if self.embedding else None}

    def _json(self, method, path, value=None, *, seconds=5):
        if getattr(self,'docker_socket',None):
            from .docker_llama import UnixConnection
            connection=UnixConnection(self.docker_socket,seconds=seconds)
        else:connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=seconds)
        try:
            connection.request(method, path, None if value is None else json.dumps(value), self.headers)
            response = connection.getresponse()
            raw = response.read((1 << 20) + 1)
            if response.status != 200 or len(raw) > 1 << 20:
                raise native_protocol_failure(path,response.status,raw,oversized=len(raw)>1<<20)
            return json.loads(raw)
        finally:
            connection.close()

    def load(self, value, *, aborted=None, on_wait=None, queue_seconds=1800, on_admitted=None, on_resource_wait=None, qualification=None,configuration_owner=None,request_id=None,memory_trial=False,queue_deadline=None,guard=None,_single_attempt=False):
        if getattr(self,'model_owner',None) is None and hasattr(self,'runtimes') and isinstance(value,dict):
            runtime=self.runtime_for(value.get('profile_id'))
            if runtime is not self:return runtime.load(value,aborted=aborted,on_wait=on_wait,queue_seconds=queue_seconds,on_admitted=on_admitted,on_resource_wait=on_resource_wait,qualification=qualification,configuration_owner=configuration_owner,request_id=request_id,memory_trial=memory_trial,queue_deadline=queue_deadline,guard=guard,_single_attempt=_single_attempt)
        deadline = time.monotonic() + queue_seconds
        last_reason = None
        notified = False
        while True:
            if guard:guard()
            if self.stopping.is_set() or (aborted and aborted()):
                raise ModelError('model_load_aborted')
            if request_id is not None:
                accepted_deadline=self._generation_record(request_id).get('queue_deadline_at')
                if accepted_deadline is not None:deadline=time.monotonic()+max(0,accepted_deadline-time.time())
            if callable(queue_deadline):
                epoch=queue_deadline()
                if epoch is not None:deadline=time.monotonic()+max(0,epoch-time.time())
            if time.monotonic() >= deadline:
                fail('model_queue_timeout', 'Timed out waiting for the active model. Review running tasks.', 409)
            if request_id is not None and not self._queue_turn(request_id):
                if _single_attempt:self._resource_wait('an earlier accepted model request')
                if on_resource_wait and last_reason!='Waiting for an earlier accepted model request. Starts automatically.':
                    last_reason='Waiting for an earlier accepted model request. Starts automatically.';on_resource_wait(last_reason)
                self._wait_for_resources(aborted)
                continue
            if self.request_lock.acquire(timeout=.05):
                try:
                    return self._load(value, aborted=aborted, on_admitted=on_admitted, qualification=qualification,configuration_owner=configuration_owner,request_id=request_id,memory_trial=memory_trial,guard=guard)
                except PythonFailure as exc:
                    cuda=getattr(self.owner,'official_cuda',None)
                    failed=self.last_runtime.get('failed_runtime',self.snapshot['runtime']) if cuda and exc.code=='gpu_initialization_failed' else {}
                    if exc.code=='gpu_initialization_failed' and cuda and self.loaded is None and self.last_runtime.get('exit_confirmed') and (failed.get('official_cuda') or failed.get('backend')=='Vulkan' and cuda.selection['failures']):
                        cuda.failed(failed,exc.public_message,hardware());self.refresh_backend()
                        try:self._cached_fallback(value['profile_id'],self.snapshot['runtime'])
                        except PythonFailure as missing:
                            if missing.code!='gpu_fallback_setup_required' or self.snapshot['runtime']['backend']!='Vulkan':raise
                            cuda.failed(self.snapshot['runtime'],missing.public_message,hardware());self.refresh_backend()
                            self._cached_fallback(value['profile_id'],self.snapshot['runtime'])
                        continue
                    if exc.code not in {'model_busy', 'model_configuration_busy', 'resource_wait'}:
                        raise
                    if _single_attempt:raise
                    if request_id is not None:
                        self._generation(request_id,memory_assessment=getattr(exc,'details',None))
                    if on_resource_wait and exc.public_message != last_reason:
                        on_resource_wait(exc.public_message); last_reason = exc.public_message
                finally:
                    self.request_lock.release()
            if on_wait and not notified:
                on_wait(); notified = True
            self._wait_for_resources(aborted)

    def _wait_for_resources(self,aborted=None):
        # There is no monitor for a merely remembered model. Only an accepted
        # waiter enters this bounded/event-assisted loop.
        event=getattr(self.owner,'resource_changed',None)
        if event:event.wait(.25);event.clear()
        else:self.stopping.wait(.25)
        if aborted and aborted():raise ModelError('model_load_aborted')

    def request_model(self,entity):
        data=self.model(entity)
        installed=self.owner.models.get(entity,{})
        # Per-request selection validates the prepared runtime separately below.
        # A global backend preview cannot revoke verified model weights.
        if data.get('error_code')=='runtime_backend_changed' and installed.get('state')=='ready' and installed.get('hash_verified'):
            data={**data,'state':'ready','error':None,'error_code':None}
        return data

    def _cached_fallback(self,profile,runtime):
        """Retry only before dispatch, after positive END, using prepared pins."""
        from .native_artifacts import sha256
        if not runtime or runtime['backend'] not in {'Vulkan','CPU'}:
            fail('gpu_fallback_unavailable','GPU initialization failed and no Vulkan or CPU fallback is available.',409)
        directory=self.cache/('runtime-'+runtime['sha256']);receipt=directory/'ready.json';archive=self._artifact(runtime)
        try:
            prepared=not directory.is_symlink() and json.loads(receipt.read_text())['runtime_sha256']==runtime['sha256']
            prepared=prepared and (directory/'llama-server').is_file() and not (directory/'llama-server').is_symlink()
            prepared=prepared and archive.stat().st_size==runtime['bytes'] and sha256(archive)==runtime['sha256']
        except (OSError,ValueError,KeyError):prepared=False
        if not prepared:
            fail('gpu_fallback_setup_required','GPU initialization failed. '+runtime['backend']+' was selected explicitly as fallback; verify and set up its pinned runtime in Models before trying again. No fallback files were downloaded.',409)
        with self.owner.lock:
            data=self.owner.models[profile];data.update(state='ready',runtime_path=str(directory/'llama-server'),runtime_sha256=runtime['sha256'])
            write_json(self.owner.root/('model-'+profile+'.json'),data)

    def _load(self, value, *, aborted=None, on_admitted=None, qualification=None,configuration_owner=None,request_id=None,memory_trial=False,guard=None):
        self.service.local_python._mutation()
        if guard:guard()
        if self.stopping.is_set() or aborted and aborted():raise ModelError('model_load_aborted')
        if request_id is not None:
            if self.guards.get(request_id):self.guards[request_id]()
            self._check_generation_profile(request_id)
        build=getattr(self.owner,'cuda_build',None)
        from threading import current_thread
        if build and not build.state.get('end_confirmed') and current_thread() is not build.thread:self._resource_wait('CUDA runtime build or probe')
        if not isinstance(value, dict) or set(value) - {"profile_id", "idle_seconds", "configuration"}:
            fail("invalid_schema", "Choose a model and idle timeout.")
        profile = deepcopy(self.profile(value.get("profile_id")))
        if profile.get('deleted'):fail('model_deleted','This imported model was removed. Choose another model.',409)
        if profile.get('compatibility_unknown') and not self.owner.models.get(profile['id'],{}).get('trial_memory_bytes'):fail('model_estimate_unavailable','GGUF memory geometry is unknown. Import is preserved. In this model’s settings, review an explicit trial memory reservation to attempt loading under the existing process and resource guards.',409)
        config=value.get('configuration')
        if config is None:
            defaults=self.service.host.policy()['limits']
            config={'context_tokens':defaults.get('model_context_tokens',4096),'run_on':'cpu' if defaults.get('gpu_use')=='off' else 'gpu' if defaults.get('gpu_use')=='on' else 'auto','gpu_layers':defaults.get('gpu_layers',-1)}
        if config is not None:
            from .chat_settings import checked_configuration
            config=checked_configuration(config,profile)
        idle = value.get("idle_seconds", 300)
        if type(idle) is not int or not 1 <= idle <= 3600:
            fail("invalid_schema", "Idle timeout must be 1–3600 seconds.")
        installed=self.owner.models.get(profile['id'],{})
        placements=getattr(self.service,'placements',None)
        decision=placements.resolve(profile) if placements else None
        if decision is None:fail('placement_consent_required','Choose and confirm where this runtime should run. Open Library → Models → Set up → Where to run.',403)
        if decision['placement']!=installed.get('placement','host'):fail('task_model_not_ready','Set up this model in the approved placement before running it.',409)
        with self.service.local_python.lock, self.lock:
            self._qualification_wait(profile['id'],qualification)
            if self.loaded:
                desired_placement=self.owner.models.get(profile['id'],{}).get('placement','host')
                placement_changed=self.loaded.get('placement','host')!=desired_placement
                identity_changed=not generation_identity.matches(self.loaded.get('model_identity'),generation_identity.resolved(profile))
                different_configuration=placement_changed or identity_changed or config is not None and self.loaded.get('configuration',{'context_tokens':self.loaded['context_tokens'],'run_on':'cpu' if self.loaded.get('backend')=='CPU' else 'auto','gpu_layers':-1})!=config
                if self.loaded['profile_id']!=profile['id'] or different_configuration:
                    # No Store access or runtime aggregation under pin_lock: the
                    # Agent maintenance owner acquires Store before this lock.
                    with self.owner.pin_lock:
                        pinned=self.owner.hard_pinned(profile['id'])
                        if configuration_owner is not None:
                            pinned=any(k!=configuration_owner and p['profile_id']==profile['id'] and p.get('hard',False) for k,p in self.owner.pins.items()) or profile['id'] in getattr(getattr(self.owner,'qualifications',None),'active',{})
                        if different_configuration and (any(s['busy'] for s in self.slots) or pinned):
                            holders=self.owner.holders(profile['id'])
                            fail('model_configuration_busy','; '.join(h['message']+' · Open · '+h['actions'][-1] for h in holders) or 'Waiting for the previous model process to confirm END. Force stop model in Resources.',409)
                        if any(s['busy'] for s in self.slots):fail('model_busy','An active model request must finish before reloading.',409)
                        if not self._unload(reason='configuration_changed',initiator={'kind':'request','id':request_id})['exit_confirmed']:self._resource_wait('the previous model process to confirm END')
                else:
                    if self.loaded['state']!='loaded':
                        if isinstance(self.server,RecoveredProcess):self._resource_wait('the previous model process to confirm END')
                        self._resource_wait('the previous model process to confirm END')
                    self.loaded['idle_seconds']=idle;self.loaded['last_used']=time.monotonic()
                    return self.runtime()
            runtime_limits=dict(self.service.host.policy()['limits'])
            if config and config['run_on']!='auto':runtime_limits['gpu_use']='off' if config['run_on']=='cpu' else 'on'
            selected_runtime,_=self.request_runtime(limits=runtime_limits,preference='auto' if config and config['run_on']=='gpu' else None)
            data = self.request_model(profile["id"])
            if data["state"] != "ready" or not data["hash_verified"]:
                fail("model_not_ready", "Download and verify the model first.", 409)
            for file in profile["files"]:
                path = self._artifact(file)
                if not path.is_file() or path.stat().st_size != file["bytes"]:
                    fail("model_not_ready", "Cached model is missing. Download again.", 409)
            limits = dict(self.service.host.policy()["limits"])
            if config:
                limits['model_context_tokens']=config['context_tokens'];limits['gpu_layers']=config['gpu_layers']
                if config['run_on']!='auto':limits['gpu_use']='off' if config['run_on']=='cpu' else 'on'
            docker=data.get('placement')=='docker'
            if docker:
                facts=self.service.placements.docker()
                if not facts['available']:fail('docker_unavailable',facts['reason'],409)
                cuda_ready=data.get('runtime_backend')=='CUDA' and facts.get('nvidia_runtime') and platform.system()=='Linux'
                if limits['gpu_use']=='on' and not cuda_ready:fail('docker_gpu_unavailable',facts.get('gpu_reason') or 'No verified CUDA runtime is installed for this Docker profile. Review runtime setup and Check again.',409)
                if not cuda_ready:limits['gpu_use']='off'
            context, slots = limits.get("model_context_tokens", 4096), limits.get("model_slots", 1)
            if profile["kind"]=="embedding" or 'text.rerank' in profile.get('tasks',{}):slots=1
            if not profile.get('layers'):
                from .model_facts import gguf
                try:
                    with self._artifact(profile['files'][0]).open('rb') as stream:metadata=gguf(stream,imported=True)
                    profile={**profile,'layers':metadata['facts'].get(metadata['architecture']+'.block_count')}
                except (OSError,ModelError):pass  # Unknown geometry means no partial GPU estimate.
            host=hardware()
            if selected_runtime.get('backend')=='CUDA':
                from .gpu import selected_gpu
                cuda_device=selected_gpu(host,limits.get('gpu_device',-1))
                if cuda_device and cuda_device.get('vendor')=='NVIDIA' and cuda_device.get('driver',{}).get('loaded') and cuda_device.get('cuda',{}).get('driver_max_version'):
                    cuda_device.update(backend='CUDA',available=True)
            force_cpu=limits['gpu_use']=='off' or (not config or config['run_on']=='auto') and getattr(self.owner,'official_cuda',None) and self.owner.official_cuda.selection['backend']=='CPU'
            estimate_profile=runtime_profile(profile,data)
            if data.get('trial_memory_bytes') and data['trial_memory_bytes']<profile['bytes']+(profile.get('kv_bytes_per_token') or 0)*context*slots:
                fail('trial_memory_insufficient','The selected context needs more weights/KV memory than the approved trial reservation. Reduce context or review this model’s trial budget in Models.',409)
            fit = estimate(estimate_profile, host, context, slots,'off' if force_cpu else limits.get("gpu_use","auto"),limits.get("gpu_device",-1))
            from .gpu import selected_gpu,offload_plan,runtime_environment
            gpu=selected_gpu(host,limits.get('gpu_device',-1))
            if limits.get('gpu_device',-1)>=0 and gpu is None and limits['gpu_use']!='off':fail('gpu_device_unavailable','The selected GPU is not present. Rescan hardware and choose Auto or another GPU in Resources.',409)
            if gpu and (selected_runtime.get('backend')=='CUDA' or docker and data.get('runtime_backend')=='CUDA'):gpu={**gpu,'backend':'CUDA','available':bool(gpu.get('driver',{}).get('loaded') and gpu.get('cuda',{}).get('driver_max_version'))}
            held=sum(r.loaded.get('vram_bytes',0) for r in self.owner._members() if r.loaded and r.loaded.get('gpu_device_id')==(gpu or {}).get('id'))
            plan=offload_plan(estimate_profile,fit,gpu,limits['gpu_use'],limits['gpu_layers'],held)
            if force_cpu or selected_runtime.get('backend')=='CPU' and not (docker and data.get('runtime_backend')=='CUDA'):
                plan=offload_plan(estimate_profile,fit,None,'off',0,0);plan['reason']=getattr(self.owner,'backend_reason','CPU runtime selected.')
            if not force_cpu and limits['gpu_use']=='on' and plan['layers']==0 and not (getattr(self.owner,'official_cuda',None) and self.owner.official_cuda.rejected(host)):
                if gpu and gpu.get('available') and held:self._resource_wait('GPU memory')
                fail('gpu_unavailable',plan['reason']+' Choose GPU Off to use CPU, or repair GPU software in Setup.',409)
            if not docker and data.get('runtime_sha256')!=selected_runtime['sha256']:
                if selected_runtime.get('binary'):
                    binary=Path(selected_runtime['binary'])
                else:
                    directory=self.cache/('runtime-'+selected_runtime['sha256']);binary=directory/'llama-server'
                    archive=self._artifact(selected_runtime)
                    try:
                        receipt=json.loads((directory/'ready.json').read_text())
                        stamp=tuple((info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns) for info in (archive.stat(),binary.stat()))
                        verified=getattr(self.owner,'_request_runtime_stamps',{})
                        if receipt.get('runtime_sha256')!=selected_runtime['sha256'] or binary.is_symlink() or directory.is_symlink():raise ValueError('Runtime receipt changed.')
                        if verified.get(selected_runtime['sha256'])!=stamp:
                            from .native_artifacts import sha256
                            if archive.stat().st_size!=selected_runtime['bytes'] or sha256(archive)!=selected_runtime['sha256']:raise ValueError('Runtime archive changed.')
                            verified[selected_runtime['sha256']]=stamp;self.owner._request_runtime_stamps=verified
                    except (OSError,ValueError,KeyError):
                        fail('gpu_fallback_setup_required','Set up the selected '+selected_runtime['backend']+' runtime in Models before loading this chat configuration.',409)
                data={**data,'runtime_path':str(binary),'runtime_sha256':selected_runtime['sha256']}
            container_memory=plan['ram_bytes']
            memory=container_memory+(128<<20) if docker else container_memory
            threads = min(limits['model_cpu_threads']//self.owner.resident_limit(),max(1,(limits['cpu_millicores']-1000)//(1000*self.owner.resident_limit())))
            threads=max(1,threads)
            if docker:threads=min(threads,max(1,facts.get('cpu_count') or threads))
            from .memory_admission import preflight,accept_risk,demand_identity,calibrate
            demand={'memory_bytes':memory,'cpu_millicores':threads*1000,'processes':4 if docker else 2,'vram_bytes':plan['vram_bytes'],'gpu_use':bool(plan['layers']),
                    **demand_identity(profile,data.get('runtime_sha256',selected_runtime['sha256']),plan['backend'],'docker' if docker else 'host',config,slots,bool((gpu or {}).get('unified_memory')),context=context),
                    'memory_terms':fit['terms'],**({'docker_memory_bytes':container_memory} if docker else {})}
            demand['memory_observations']=deepcopy(getattr(self,'memory_observations',[]))
            demand=calibrate(demand)
            memory=demand['memory_bytes'];container_memory=demand.get('docker_memory_bytes',memory)
            if request_id is not None:
                self._check_runtime_pin(request_id,demand)
                inherited=self._generation_record(request_id).get('resource_scope')
                if inherited:
                    from .resource_scope import ResourceScope
                    ResourceScope(inherited['owner_id'],tuple(inherited['limits'].items())).guard(demand)
            preflight(self.service,demand,capacity_only=True)
            if request_id is not None:
                self._generation(request_id,memory_demand=deepcopy(demand))
            trial=memory_trial() if callable(memory_trial) else memory_trial
            if trial or request_id is not None and self._generation_record(request_id).get('memory_trial'):
                accept_risk(self.service,demand,['memory_pressure_risk'])
            usage=self.service.local_python.usage();native=self.service.native_models.reservation();host=self.service.host.resources()['usage']
            other_memory=usage['memory_bytes']+native['memory_bytes']+host['committed_memory_bytes']
            from .memory_admission import assessment
            projected=assessment(self.service,demand)
            self._make_room(memory,other_memory,limits,physical_required=projected.get('admission_available_bytes',memory))
            from .personal_admission import check
            admission=check(self.service,demand)
            if request_id is not None:
                self._generation(request_id,memory_assessment=admission.get('memory_assessment'))
                if self.guards.get(request_id):self.guards[request_id]()
                self._check_generation_profile(request_id)
            if guard:guard()
            if self.stopping.is_set() or aborted and aborted():raise ModelError('model_load_aborted')
            layers=plan['layers']
            server_environment=runtime_environment(gpu if layers else None)
            if selected_runtime.get('official_cuda'):server_environment['LD_LIBRARY_PATH']=str(Path(data['runtime_path']).parent)+(os.pathsep+server_environment['LD_LIBRARY_PATH'] if server_environment.get('LD_LIBRARY_PATH') else '')
            if on_admitted:on_admitted()
            self.leases = []
            for file in profile["files"]:
                lease = (self._lease_path(file)).open("a")
                fcntl.flock(lease, fcntl.LOCK_SH)
                self.leases.append(lease)
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                self.port = sock.getsockname()[1]
            key = secrets.token_urlsafe(32)
            self.headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json", "Connection": "close"}
            slot_path = self.root / "slot-cache"
            os.close(safe_directory(slot_path))
            command = [
                data["runtime_path"],
                "--model",
                data["model_path"],
                "--host",
                "127.0.0.1",
                "--port",
                str(self.port),
                "--threads",
                str(threads),
                "--threads-batch",
                str(threads),
                "--ctx-size",
                str(context * slots),
                "--parallel",
                str(slots),
                "--n-gpu-layers",
                "all" if layers < 0 else str(layers),
                "--api-key",
                key,
                "--jinja",
                "--slots",
                "--slot-save-path",
                str(slot_path) + os.sep,
                "--cache-ram",
                "0",
                "--no-context-shift",
                "--no-warmup",
                "--verbosity", "4",
            ]
            if profile.get('template_sha256'):
                command += ['--chat-template-file',str(self.owner.imports.template_path(profile))]
            if 'text.rerank' in profile.get('tasks',{}):
                command += ["--embedding", "--pooling", "rank", "--reranking"]
            elif profile["kind"] == "embedding":
                command += ["--embedding", "--pooling", "last"]
            projector=data.get('task_components',{}).get('projector')
            if projector:
                command += ['--mmproj',projector]
                if not layers:command+=['--no-mmproj-offload']
            if not layers:command+=['--no-op-offload','--no-kv-offload','--device','none']
            started = time.monotonic()
            runtime_spec=deepcopy(selected_runtime)
            process_directory=self.root/('process-'+new_id())
            if request_id is not None:self._generation(request_id,prepare_started=True,preparation_end_confirmed=False,preparation_process_directory=str(process_directory))
            self.loaded = {
                "state": "loading",
                "profile_id": profile["id"],
                "process_identity": None,"process_directory":str(process_directory),
                "memory_bytes": memory,
                "estimated_memory_bytes":memory,"memory_assessment":admission.get('memory_assessment'),
                "memory_demand":deepcopy(demand),
                "vram_bytes":plan['vram_bytes'],'gpu_device_id':plan['device_id'],'gpu_plan':plan,
                'backend':plan['backend'],'runtime_sha256':data.get('runtime_sha256',selected_runtime['sha256']),'placement':'docker' if docker else 'host','placement_id':data.get('placement_id'),'processes':4 if docker else 2,'gpu_use':bool(plan['layers']),**({'docker_memory_bytes':container_memory} if docker else {}),
                'runtime_variant':selected_runtime.get('cuda_version'),
                'backend_fallback':deepcopy(self.owner.official_cuda.selection['failures']) if getattr(self.owner,'official_cuda',None) else [],
                'driver_version':(gpu or {}).get('driver',{}).get('version'),
                "threads": threads,
                "context_tokens": context,
                "configuration":config or {"context_tokens":context,"run_on":"cpu" if limits["gpu_use"]=="off" else "auto","gpu_layers":limits["gpu_layers"]},
                "idle_seconds": idle,
                "last_used": started,
                "model_revision": profile["revision"],
                "model_identity": generation_identity.loaded(profile,{**selected_runtime,"sha256":data.get("runtime_sha256",selected_runtime["sha256"]),"release":data.get("runtime_release",selected_runtime["release"])},backend=plan["backend"],placement="docker" if docker else "host"),
                "runtime_release": selected_runtime["release"],
                **({"qualification_id":qualification} if qualification else {}),
                "exit_confirmed": False,
            }
            self._checkpoint()
            from spl.daemon.docker_source import DockerSourceError
            try:
                if docker:
                    from .docker_llama import start
                    self.server,self.docker_socket=start(self,data,command,container_memory,threads,gpu if layers else None,process_directory=process_directory)
                else:
                    self.docker_socket=None
                    from .runtime_placements import host_environment
                    from .runtime_recovery import stop_grace
                    self.server = OwnedProcess(process_directory, command, timeout=86400,environment=host_environment(server_environment),stop_grace=stop_grace(config,plan['backend']),memory_bytes=memory,process_limit=limits['processes'])
            except (OSError,ValueError,DockerSourceError) as error:
                ended=self._unload(reason='load_failed',initiator={'kind':'request','id':request_id})['exit_confirmed']
                if request_id is not None:self._generation(request_id,preparation_end_confirmed=ended,process_exit_confirmed=ended)
                for lease in self.leases:lease.close()
                self.leases=[]
                fail('docker_unavailable' if docker else 'runtime_unavailable','The runtime could not start. Check its placement and setup, then try again.',409)
            self.loaded['process_identity']=self.server.identity
            if request_id is not None:self._generation(request_id,process_identity=deepcopy(self.server.identity))
            self.slots = [{"namespace": None, "busy": False} for _ in range(slots)]
            self._start_idle();self.maintenance.set()
            self._checkpoint()
        try:
            deadline = started + 180
            while time.monotonic() < deadline:
                self.pressure.check()
                if aborted and aborted():
                    raise ModelError("model_load_aborted")
                server=self.server
                if server is None:
                    if self.last_runtime.get('error_code')=='system_out_of_memory':raise PythonFailure('system_out_of_memory',409,self.last_runtime['error'])
                    raise ModelError('model_load_aborted')
                if server.process.poll() is not None:
                    error=server.status().get('error') or {}
                    if error.get('type')=='system_out_of_memory':raise PythonFailure('system_out_of_memory',409,error['message'])
                    raise ModelError("model_process_exited")
                try:
                    if self._json("GET", "/health", seconds=1).get("status") == "ok":
                        break
                except (OSError, ValueError, http.client.HTTPException, ModelError):
                    pass
                self.stopping.wait(0.1)
            else:
                raise ModelError("model_start_timeout")
            props = self._json("GET", "/props")
            if self.stopping.is_set() or aborted and aborted():raise ModelError('model_load_aborted')
            template = props.get("chat_template")
            if profile["kind"] == "chat" and (not isinstance(template, str) or not template):
                raise ModelError("native_template_unavailable")
            from .gpu import confirmed_observation,validate_gpu_offload
            fact=observed_gpu(self.server.directory,layers)
            validate_gpu_offload(fact,layers)
            self.loaded.update(confirmed_observation(fact,gpu,self.server,layers))
            if profile.get('origin')=='imported':
                self.owner.imports.runtime_observed(profile['id'],props)
            self.loaded.update(
                chat_template_sha256=hashlib.sha256(str(template).encode()).hexdigest(),
                chat_template_caps=props.get("chat_template_caps"),
            )
            self.loaded['model_identity']['engine']['build_info']=deepcopy(props.get('build_info'))
            self.loaded['model_identity']['chat_template_sha256']=self.loaded['chat_template_sha256']
            with self.lock:
                self.loaded.update(state="loaded", load_seconds=time.monotonic() - started, last_used=time.monotonic())
                if request_id is not None:self._generation(request_id,preparation_end_confirmed=True)
                self._checkpoint()
                return self.runtime()
        except (OSError, ValueError, http.client.HTTPException, ModelError,PythonFailure) as exc:
            if getattr(exc,'code',None)=='model_process_exited':
                from .import_trials import load_failure
                exc=load_failure(self.server,profile,runtime_spec) or exc
            gpu_failure=bool(layers and getattr(exc,'code',None) in {'model_process_exited','model_start_timeout','gpu_offload_refused'})
            with self.lock:
                ended=self._unload(reason='request_cancelled' if aborted and aborted() else 'load_failed',initiator={'kind':'request','id':request_id})['exit_confirmed']
                if request_id is not None:self._generation(request_id,preparation_end_confirmed=ended,process_exit_confirmed=ended)
                if getattr(exc,'code',None)=='system_out_of_memory':self.last_runtime.update(error_code=exc.code,error=exc.public_message);self._checkpoint()
                if gpu_failure:self.last_runtime.update(error=plan['backend']+' initialization failed: '+str(exc),error_code='gpu_initialization_failed',failed_backend=plan['backend'],failed_runtime=runtime_spec)
            if gpu_failure:fail('gpu_initialization_failed',plan['backend']+' initialization failed: '+str(exc)+'. A prepared fallback can be tried only after confirmed process exit.',409)
            raise exc

    def _unload(self,*,force=False,reason=None,initiator=None):
        cause=getattr(self,'_unload_cause',None) or {}
        self._unload_cause=None
        reason=reason or cause.get('reason') or 'unknown'
        initiator=initiator or cause.get('initiator') or {'kind':'unknown'}
        had_runtime=bool(self.loaded or self.server)
        if self.loaded:self.loaded['state']='stopping'
        ended = (self.server.close(force=True) if force else self.server.close()) if self.server else True
        previous=self.loaded or self.last_runtime
        self.last_runtime = {"state": "unloaded" if ended else "unknown", "exit_confirmed": ended,
                             'profile_id':previous.get('profile_id') or self.bound_profile,
                             'process_identity':previous.get('process_identity'),
                             'process_directory':previous.get('process_directory'),
                             'last_unload':{'at':time.time(),'reason':reason,'initiator':deepcopy(initiator),'profile_id':previous.get('profile_id') or self.bound_profile,'end_confirmed':ended}
                                 if had_runtime else deepcopy(previous.get('last_unload')),
                             **({'qualification_id':previous['qualification_id']} if previous.get('qualification_id') else {})}
        if ended:
            self._recover_generation_ends(previous.get("process_identity"),previous.get('process_directory'))
            for lease in getattr(self, "leases", []):
                lease.close()
            self.server = self.loaded = None
            self.docker_socket=None
            self.slots = []
            self._retire_generation_controls()
        elif self.loaded:
            self.loaded["state"] = "unknown"
        self._checkpoint()
        self._wake_resources()
        return self._runtime_view()

    def revoke_placement(self,decision):
        targets=[];threads=[]
        for runtime in self._members():
            def matches(profile):
                installed=self.owner.models.get(profile,{})
                return installed.get('placement_id')==decision['id'] or not installed.get('placement_id') and decision['scope']=='engine' and installed.get('placement','host')==decision['placement']
            with runtime.lock:
                for entity,generation in tuple(runtime.generations.items()):
                    if generation['state'] not in TERMINAL and matches(generation['profile_id']):
                        runtime.cancels[entity].set()
                        if entity in runtime.threads:threads.append(runtime.threads[entity])
                if runtime.loaded and runtime.loaded.get('placement','host')==decision['placement'] and matches(runtime.loaded['profile_id']):targets.append(runtime)
        deadline=time.monotonic()+8
        for thread in threads:thread.join(max(0,deadline-time.monotonic()))
        for runtime in targets:
            with runtime.lock:runtime._unload(reason='placement_revoked',initiator={'kind':'owner'})

    def unload(self,profile=None):
        self.service.local_python._mutation()
        members=self._members() if self.model_owner is None else [self]
        if profile is not None:
            self.owner.profile(profile)
            members=[r for r in members if r.bound_profile==profile]
        with self.lock:
            if any(any(s['busy'] for s in r.slots) or r.loaded and self.owner.hard_pinned(r.loaded['profile_id']) for r in members):
                fail('model_busy','Cancel or finish active Agents and generations first.',409)
        for runtime in members:
            with runtime.request_lock,self.lock:
                if any(s['busy'] for s in runtime.slots) or runtime.loaded and self.owner.hard_pinned(runtime.loaded['profile_id']):
                    fail('model_busy','An Agent or generation is using this model.',409)
                runtime._unload(reason='owner_unload',initiator={'kind':'owner'})
        return self.runtime()

    def force_stop(self,profile=None,*,include_tasks=True):
        """Explicit owner action. Requests are cancelled; END still needs proof."""
        self.service.local_python._mutation()
        for runtime in self._members():
            if profile and runtime.bound_profile!=profile:continue
            for entity,g in tuple(runtime.generations.items()):
                if not g.get('request_end_confirmed'):
                    cancel=runtime.cancels.get(entity)
                    if cancel:cancel.set()
            # Do not wait for the inference lock: its request may be stuck.
            with runtime.lock:
                identity=(runtime.loaded or {}).get('process_identity')
                result=runtime._unload(force=True,reason='owner_force_stop',initiator={'kind':'owner'})
                if result['exit_confirmed']:
                    for entity,g in tuple(runtime.generations.items()):
                        if not g.get('request_end_confirmed') and g.get('process_identity')==identity:
                            runtime._generation(entity,state='cancelled',request_end_confirmed=True,process_exit_confirmed=True,ended_at=time.time())
        pending=[];setup=None
        if include_tasks:
            tasks=getattr(self.service,'task_models',None)
            if tasks:
                for row in tasks.unfinished(profile):tasks.cancel(row['id'],force=True)
                pending=tasks.unfinished(profile)
            setup=getattr(self.service,'task_setup',None)
            if setup and setup.current and (profile is None or setup.current['profile_id']==profile):setup.cancel(force=True)
            else:setup=None
        result=self.runtime()
        if include_tasks:
            result['task_runs']=[{'id':r['id'],'profile_id':r['profile_id'],'state':r['state'],'end_confirmed':r['end_confirmed']} for r in pending]
            result['setup_end_confirmed']=setup is None or not setup.current or setup.current.get('end_confirmed',False)
            result['exit_confirmed']=result['exit_confirmed'] and not pending and result['setup_end_confirmed']
        return result

    def _start_idle(self):
        # A remembered profile is metadata, not an idle background thread.
        # Start its existing END/idle owner only while it has a native runtime.
        with self.lock:
            if self.stopping.is_set() or self.model_owner is not None and not self.loaded:return
            if self.watcher is None or not self.watcher.is_alive():
                self.watcher=Thread(target=self._idle,daemon=True,name='local-model-idle')
                self.watcher.start()

    def _idle(self):
        while not self.stopping.is_set():
            with self.lock:
                if self.model_owner is not None and self.loaded is None:
                    # Hand off under the same lock as load/start. A new load
                    # cannot mistake this retiring thread for its active owner.
                    self.watcher=None
                    return
            self.maintenance.wait(.25 if self.loaded else None);self.maintenance.clear()
            if self.stopping.is_set():break
            self.maintenance_polls+=1
            with self.lock:
                child=getattr(self.server,'process',None)
                exited=child is not None and child.poll() is not None
                if self.loaded and (self.loaded['state'] in {'unknown','stopping'} or exited) and self.server and self.server.ended():
                    identity=self.loaded.get('process_identity')
                    process_error=self.server.status().get('error') or {}
                    self._unload(reason='process_error' if process_error else 'process_exit',initiator={'kind':'runtime'})
                    if process_error.get('type')=='system_out_of_memory':
                        self.last_runtime.update(error_code='system_out_of_memory',error=process_error['message']);self._checkpoint()
                    for entity,g in tuple(self.generations.items()):
                        if not g.get('request_end_confirmed') and g.get('process_identity')==identity:
                            self._generation(entity,state='cancelled' if self.cancels.get(entity) and self.cancels[entity].is_set() else 'failed' if process_error.get('type')=='system_out_of_memory' else 'interrupted',request_end_confirmed=True,process_exit_confirmed=True,ended_at=time.time(),
                                **({'error_code':'system_out_of_memory','error':process_error['message']} if process_error.get('type')=='system_out_of_memory' else {}))
                if (
                    self.loaded
                    and self.loaded['state']=='loaded'
                    and not self.owner.pinned(self.loaded['profile_id'])
                    and not any(g.get('input_preparation_active') for g in self.generations.values())
                    and not any(s["busy"] for s in self.slots)
                    and time.monotonic() - self.loaded["last_used"] >= self.loaded["idle_seconds"]
                ):
                    self._unload(reason='idle_timeout',initiator={'kind':'idle_timer'})

    @staticmethod
    def _history_summary(value):
        # Exact responses, provenance and telemetry already have durable
        # records. Keep only a lifecycle index in memory for queue/admission,
        # and read full history only when explicitly requested. Unknown
        # END remains live: nothing is evicted on an unconfirmed outcome.
        if not value.get('request_end_confirmed') or value.get('state') not in TERMINAL:
            return value
        return {**{k:value[k] for k in ('id','state','profile_id','request_end_confirmed') if k in value},
                '_history_payload_on_disk':True}

    def _generation_record(self, entity):
        current=self.generations[entity]
        return json.loads((self.root / ('generation-'+entity+'.json')).read_text()) if current.get('_history_payload_on_disk') else current

    def _retire_generation_controls(self):
        # Durable history outlives request bookkeeping. A confirmed runtime END
        # alone does not prove its Python request thread has finished.
        with self.lock:
            for entity, thread in tuple(getattr(self, 'threads', {}).items()):
                current = self.generations.get(entity, {})
                if (current.get('state') in TERMINAL and current.get('request_end_confirmed') is True
                        and not thread.is_alive()):
                    self.threads.pop(entity, None)
                    self.cancels.pop(entity, None)

    def _reconcile_input_preparation_end(self,entity):
        """A read may settle exact child END; it never restarts input work."""
        tasks=getattr(self.service,'task_models',None)
        if tasks is None:return
        with self.lock:
            current=self.generations.get(entity,{})
            thread=self.threads.get(entity)
            child=(current.get('error_details') or {}).get('preparation_task_id')
            if (not child or current.get('request_end_confirmed') or current.get('native_dispatch_started')
                    or current.get('state')!='unknown' or thread and thread.is_alive()):return
        # Do not take a TaskModels/Store read beneath the model owner lock.
        try:prepared=tasks.status(child)
        except PythonFailure as exc:
            if exc.code=='missing_entity':return
            raise
        if (not prepared.get('end_confirmed') or prepared.get('id')!=child
                or prepared.get('parent_request_id')!=entity):return
        with self.lock:
            current=self.generations.get(entity,{})
            thread=self.threads.get(entity)
            if (current.get('request_end_confirmed') or current.get('native_dispatch_started')
                    or current.get('state')!='unknown' or thread and thread.is_alive()
                    or (current.get('error_details') or {}).get('preparation_task_id')!=child):return
            cancel=self.cancels.get(entity)
            self._generation(entity,state='cancelled' if cancel and cancel.is_set() else 'failed',
                             request_end_confirmed=True,preparation_end_confirmed=True,ended_at=time.time())

    def generation(self, entity):
        self._reconcile_input_preparation_end(entity)
        with self.lock:
            self._retire_generation_controls()
            if entity not in self.generations:
                for runtime in self._members():
                    if runtime is not self and entity in runtime.generations:return runtime.generation(entity)
                fail("missing_entity", "Generation not found.", 404)
            current=self.generations[entity]
            value=self._generation_record(entity) if current.get('_history_payload_on_disk') else deepcopy(current)
            value.setdefault('model_identity',generation_identity.unknown())
            if value['state']=='queued':
                queue=self._queue_rows()
                value.update(queue_position=next(i+1 for i,g in enumerate(queue) if g['id']==entity),starts_automatically=True,
                             queue_reason=self._queue_reason(value['queue_resource']) if value.get('queue_resource') else value.get('queue_reason'))
                value['wait_seconds']=max(0,time.time()-value.get('wait_started_at',value.get('created_at',time.time())))
            return value

    def _generation(self, entity, **changes):
        with self.lock:
            current=self._generation_record(entity)
            if current.get('request_end_confirmed') and current['state'] in TERMINAL and (
                    changes.get('request_end_confirmed') is False or changes.get('state',current['state'])!=current['state']):
                return  # A late request thread cannot undo an independently proved END.
            if current.get('private_fleet'):
                for key in ('text','reasoning','diagnostic','partial_response','result','error_details','tool_calls','timings'):
                    changes.pop(key,None)
                if changes.get('error'):changes['error']='The private Fleet request stopped.'
            if 'memory_bytes' in changes and changes['memory_bytes']!=current.get('memory_bytes'):
                changes['resource_measured_at']=time.time()
            if changes and all(current.get(k)==v for k,v in changes.items()):return
            current.update(changes)
            if changes.get('request_end_confirmed'):self._remember_memory_observation(current)
            from .telemetry_generation import marker,reconcile
            telemetry=getattr(self.service,'telemetry',None)
            marker_dirty=marker(current,telemetry)
            write_json(self.root / ("generation-" + entity + ".json"), current)
            saved=deepcopy(current) if marker_dirty else None
            self.generations[entity]=self._history_summary(current)
            if changes.get('state') in TERMINAL or changes.get('request_end_confirmed') or changes.get('queue_deadline_at'):
                self._wake_resources()
        if saved is not None:reconcile(saved,telemetry)

    def _remember_memory_observation(self,value):
        demand=value.get('memory_demand')
        if (value.get('state')!='succeeded' or not value.get('request_end_confirmed') or not demand
                or type(value.get('memory_bytes')) is not int or value['memory_bytes']<=0):return
        from .memory_admission import configuration_identity
        from .validation import digest
        rows=getattr(self,'memory_observations',[])
        rows=[r for r in rows if r.get('generation_id')!=value['id']]
        rows.append({'generation_id':value['id'],'configuration_digest':digest(configuration_identity(demand)),
                     'memory_bytes':value['memory_bytes'],'sampled_at':value.get('resource_measured_at'),
                     'end_confirmed':True,'source':'successful_generation','scope':'Owned process RSS sample; not a load or Metal peak'})
        self.memory_observations=rows[-64:]

    def _queue_reason(self,resource):
        with self.lock:
            occupants={g.get('request_label','Another model request') for runtime in self._members() for g in runtime.generations.values() if g['state'] in {'loading','generating','cancelling'}}
            root=self.owner
            if hasattr(root,'pin_lock'):
                resident={r.loaded['profile_id'] for r in root._members() if r.loaded}
                with root.pin_lock:occupants.update('Agent '+p['name'] for p in root.pins.values() if p['profile_id'] in resident)
            python=getattr(getattr(self,'service',None),'local_python',None)
            if python:
                occupants.update('Function '+t.get('name','task') for t in python.list('tasks') if t['state'] not in {'succeeded','failed','cancelled','timed_out','interrupted'})
            tasks=getattr(getattr(self,'service',None),'task_models',None)
            if tasks:
                for entity in tuple(tasks.holds):
                    # Native TaskModels has a cheap saved-row reader. Older
                    # compatible owners may expose only their public status.
                    reader=getattr(tasks,'_read',None) or tasks.status
                    task=reader(entity)
                    occupants.add(task['name']+' ('+task['profile_id']+') — '+task['state']+' · Open in Studio · '+('Force stop model' if task['state']=='unknown' else 'Stop task'))
            for runtime in root._members():
                if runtime.loaded:
                    occupants.add(runtime.loaded['profile_id']+(' — waiting for the previous model process to confirm END; Force stop model' if runtime.loaded['state'] in {'unknown','stopping'} else ' — Unload in Resources'))
            who=(' Used by '+', '.join(sorted(occupants))+'.') if occupants else ' Close other apps or review Resources.'
            return 'Waiting for '+resource+'.'+who+' Starts automatically.'

    def _resource_wait(self,resource):
        exc=PythonFailure('resource_wait',409,self._queue_reason(resource))
        exc.queue_resource=resource
        raise exc

    def _qualification_wait(self,profile,token):
        manager=getattr(self.owner,'qualifications',None)
        if manager and manager.blocked(profile,token):self._resource_wait('model qualification')

    def _admit_request(self):
        from .personal_admission import check
        check(self.service,{'memory_bytes':0,'cpu_millicores':self.loaded['threads']*1000,'processes':0},
              credit={'cpu_millicores':self._own_reservation()['cpu_millicores']},available_memory=False)

    def count_prepared_prompt(self,entity,value):
        """Lease existing native CPU only after managed file reading has ended."""
        leased=False
        with self.service.local_python.lock,self.lock:
            current=self.generations[entity]
            if self.guards.get(entity):self.guards[entity]()
            if self.stopping.is_set() or self.cancels[entity].is_set():raise ModelError('inference_cancelled')
            self._check_generation_profile(entity,loaded=True)
            if current.get('input_preparation_active'):
                if current['state']=='queued' and not self._queue_turn(entity):self._resource_wait('an earlier accepted model request')
                self._qualification_wait(current['profile_id'],None)
                self._admit_request()
                self.input_counting_active=True;leased=True
        try:
            return count_prompt(self,value)
        finally:
            if leased:
                with self.service.local_python.lock,self.lock:self.input_counting_active=False
                self._wake_resources()

    def generate_value(self,value):
        if not isinstance(value,dict) or set(value)-{'profile_id','prompt','schema','thinking','max_tokens','run_on','gpu_layers','confirm_reload'} or 'prompt' not in value:
            fail('invalid_schema','Provide a prompt, optional object schema, thinking on/off and chat profile.')
        prompt=value['prompt']
        if not isinstance(prompt,str) or not 1<=len(prompt.encode())<=workload_limits(self.service)['request_bytes']//2:
            fail('invalid_prompt','The prompt exceeds the selected workload profile request envelope. Review Workload profiles in Resources, or reduce the input.')
        entity=value.get('profile_id')
        if entity is None:
            candidates=[p for p in self.owner.selected if self.profile(p)['kind']=='chat' and self.model(p)['state']=='ready']
            if not candidates:fail('model_profile_required','Choose a ready chat profile. No model is downloaded automatically.',409)
            entity=candidates[0]
        if self.profile(entity)['kind']!='chat':fail('model_kind_invalid','Use a chat profile, not an embedding model.')
        thinking=value.get('thinking','off')
        if thinking not in ('on','off'):fail('invalid_thinking','Choose thinking on or off.')
        maximum=value.get('max_tokens',512)
        if type(maximum) is not int or not 1<=maximum<=workload_limits(self.service)['output_tokens']:fail('invalid_tokens','Choose output tokens within the selected workload profile. The actual model context is checked before generation.')
        payload={'profile_id':entity,'session_id':'generate-'+new_id(),'messages':[{'role':'user','content':prompt}],
                 'tools':[],'max_tokens':maximum,'cache':False,'thinking':thinking}
        if 'schema' in value:
            try:payload['schema']=deepcopy(output_schema(value['schema'],max_bytes=workload_limits(self.service)['schema_bytes'],max_depth=workload_limits(self.service)['schema_depth']))
            except ModelError as exc:fail('output_schema_unsupported','Use a bounded JSON object schema with additionalProperties false and no external references.')
        return payload

    def generate(self,value):
        payload=self.generate_value(value)
        if 'run_on' not in value and 'gpu_layers' not in value:return self.chat(payload,request_label='Owner model request')
        from .chat_settings import configuration
        info=self.service.chats.model_settings(payload['profile_id'],{k:value[k] for k in ('run_on','gpu_layers') if k in value});plan=info['plan']
        if plan['blocked']:fail('model_configuration_busy',plan['reason'],409)
        if plan['requires_reload'] and value.get('confirm_reload') is not True:fail('reload_confirmation_required',plan['notice'],409)
        if info['settings']['run_on']=='gpu' and not plan['gpu_ready']:fail('gpu_unavailable',plan['gpu_reason'],409)
        return self.chat(payload,request_label='Owner model request',configuration=configuration(info['settings']))

    def chat(self, value, *, queue_seconds=1800, request_label=None, on_accepted=None, guard=None, qualification=None, options=None, prepare_messages=None,prepare_inputs=None, configuration=None,configuration_owner=None,task_kind=None,api_connection=None,memory_trial=False,resource_scope=None,_fleet_output=None):
        self.service.local_python._mutation()
        if self.model_owner is None and isinstance(value,dict):
            runtime=self.runtime_for(value.get('profile_id'))
            if runtime is not self:return runtime.chat(value,queue_seconds=queue_seconds,request_label=request_label,on_accepted=on_accepted,guard=guard,qualification=qualification,options=options,prepare_messages=prepare_messages,prepare_inputs=prepare_inputs,configuration=configuration,configuration_owner=configuration_owner,task_kind=task_kind,api_connection=api_connection,memory_trial=memory_trial,resource_scope=resource_scope,_fleet_output=_fleet_output)
        keys = {"profile_id", "session_id", "messages", "tools", "max_tokens", "cache"}
        if not isinstance(value, dict) or not keys<=set(value) or set(value)-keys-{"schema","thinking"}:
            fail("invalid_schema", "Provide model, session, messages, tools, token limit and cache preference.")
        session, messages, maximum = value["session_id"], value["messages"], value["max_tokens"]
        if (
            not isinstance(session, str)
            or not 1 <= len(session.encode()) <= 128
            or not isinstance(messages, list)
            or not messages
            or len(json.dumps(messages).encode()) > workload_limits(self.service)['request_bytes']
            or type(maximum) is not int
            or not 1 <= maximum <= workload_limits(self.service)['output_tokens']
            or type(value["cache"]) is not bool
        ):
            fail("invalid_schema", "Messages, session or token budget exceed the supported bounds.")
        for message in messages:
            if (
                not isinstance(message, dict)
                or set(message) - {"role", "content", "tool_calls", "tool_call_id", "reasoning_content"}
                or message.get("role") not in {"system", "user", "assistant", "tool"}
            ):
                fail("invalid_schema", "Use bounded standard chat messages.")
        checked_tools(value["tools"],limits=workload_limits(self.service))
        if value.get('thinking','off') not in ('on','off'):fail('invalid_thinking','Choose thinking on or off.')
        if 'schema' in value:
            if value['tools']:fail('schema_with_tools','Use structured output for the final response after tool calls.')
            try:output_schema(value['schema'],max_bytes=workload_limits(self.service)['schema_bytes'],max_depth=workload_limits(self.service)['schema_depth'])
            except ModelError:fail('output_schema_unsupported','Use a bounded JSON object schema with additionalProperties false.')
        profile = self.profile(value["profile_id"])
        if profile["kind"] != "chat" and (task_kind not in {'ocr.document','vision.describe'} or task_kind not in profile.get('tasks',{})):
            fail("model_kind_invalid", "Use a text-generation model for chat.")
        value=deepcopy(value)
        if type(memory_trial) is not bool:fail('invalid_schema','Choose whether to accept the memory estimate warning.')
        value['_memory_trial']=memory_trial
        if resource_scope is not None:
            prior_guard=guard
            def inherited_guard():
                resource_scope.guard()
                if prior_guard:prior_guard()
            guard=inherited_guard;value['_resource_scope']=resource_scope
        if task_kind in {'ocr.document','vision.describe'}:value['_native_seconds']=600;value['_task_kind']=task_kind
        if profile.get('tasks',{}).get(task_kind,{}).get('request_mode')=='one_shot':value['_fresh_runtime']=True
        value['_options']=completion_options(options,value['tools'])
        if prepare_messages is not None:value['_prepare_messages']=prepare_messages
        if prepare_inputs is not None:
            if not callable(prepare_inputs):fail('invalid_schema','Input preparation must be a trusted callable.')
            value['_prepare_inputs']=prepare_inputs
        if configuration is not None:
            from .chat_settings import checked_configuration
            value['_configuration']=checked_configuration(configuration,profile)
            value['_configuration_owner']=configuration_owner
        if _fleet_output is not None:
            if (not guard or not on_accepted or value["tools"] or value["cache"] or "schema" in value
                    or value.get("thinking", "off") != "off" or not callable(_fleet_output)):
                fail("fleet_invalid_schema", "Fleet requires an isolated text request.")
            value["_fleet_output"] = _fleet_output
            value["_resident_only"] = True
        return self._accept(value,queue_seconds,request_label,on_accepted,guard,qualification,api_connection=api_connection)

    def _accept(self,value,queue_seconds,request_label,on_accepted,guard,qualification,*,embedding=False,api_connection=None):
        profile=deepcopy(self.profile(value["profile_id"]))
        if type(queue_seconds) not in (int,float) or not math.isfinite(queue_seconds) or not 0<queue_seconds<=86400:
            fail('invalid_schema','Choose a resource wait deadline up to 24 hours.')
        if value.get('_configuration') is None:
            if self.loaded and self.loaded.get('profile_id')==profile['id'] and self.loaded.get('configuration'):
                value['_configuration']=deepcopy(self.loaded['configuration'])
            else:
                limits=self.service.host.policy()['limits']
                value['_configuration']={'context_tokens':limits.get('model_context_tokens',4096),
                    'run_on':'cpu' if limits.get('gpu_use')=='off' else 'gpu' if limits.get('gpu_use')=='on' else 'auto','gpu_layers':limits.get('gpu_layers',-1)}
        if self.loaded and self.loaded.get('configuration')==value['_configuration'] and generation_identity.matches(self.loaded.get('model_identity'),generation_identity.resolved(profile)):
            engine=self.loaded.get('model_identity',{}).get('engine',{})
            runtime_pin={'runtime_sha256':self.loaded.get('runtime_sha256') or engine.get('runtime_sha256'),
                         'backend':self.loaded.get('backend') or engine.get('backend'),
                         'placement':self.loaded.get('placement') or engine.get('placement'),'slots':len(self.slots)}
        elif profile.get('compatibility_unknown') and not self.owner.models.get(profile['id'],{}).get('trial_memory_bytes'):
            # The typed estimate-unavailable refusal belongs to the accepted
            # worker. Do not run numeric planning on unknown GGUF geometry.
            limits=self.service.host.policy()['limits'];use={'cpu':'off','gpu':'on','auto':limits.get('gpu_use','auto')}[value['_configuration']['run_on']]
            runtime=self.request_runtime(limits={**limits,'gpu_use':use},preference='auto' if value['_configuration']['run_on']=='gpu' else None)[0]
            runtime_pin={'runtime_sha256':runtime.get('sha256'),'backend':None,
                         'placement':self.owner.models.get(profile['id'],{}).get('placement','host'),'slots':limits.get('model_slots',1)}
        else:
            from .chat_settings import runtime_plan
            planned=runtime_plan(self.service,profile['id'],value['_configuration'])['memory_demand']
            runtime_pin={k:planned.get(k) for k in ('runtime_sha256','backend','placement')}
            runtime_pin['slots']=planned.get('configuration',{}).get('slots')
        session=value.get('session_id','');source_url='#settings/resources'
        for prefix,url in (('chat-','#chat/'),('agent-','#agent-run/'),('function-','#task/')):
            if session.startswith(prefix) and re.fullmatch(r'[a-f0-9-]{36}',session[len(prefix):]):source_url=url+session[len(prefix):]
        if session.startswith('studio:') and value.get('_task_kind') in {'ocr.document','vision.describe','text.rerank','text.embed'}:source_url='#studio/'+value['_task_kind']+'?run='+session[7:]
        queue_order_at=None
        tasks=getattr(self.service,'task_models',None)
        resource_parent=value.get('_resource_parent_id') or (session[7:] if session.startswith('studio:') else None)
        if resource_parent and tasks:
            parent=tasks._read(resource_parent);queue_order_at=parent.get('queue_order_at',parent.get('created_at'))
        entity = new_id()
        with self.lock:
            self._retire_generation_controls()
            pending=sum(not g.get('request_end_confirmed',False) for runtime in self.owner._members() for g in runtime.generations.values())
            if pending>=128:fail('queue_full','The native model queue is full. Wait for accepted requests to confirm END.',429)
            self.generations[entity] = {
                'id': entity, 'request_id':entity,'profile_id': profile['id'], 'state': 'queued',
                'resolved_model_identity':generation_identity.resolved(profile),
                'accepted_runtime_identity':runtime_pin,
                **({'resource_scope':value['_resource_scope'].snapshot()} if value.get('_resource_scope') is not None else {}),
                'requested_configuration':{**deepcopy(value.get('_configuration') or {}),'max_output_tokens':value.get('max_tokens'),'thinking':value.get('thinking','off')},
                'model_identity':generation_identity.unknown('Native dispatch has not started.'),
                **({'model_api_connection_id':api_connection} if api_connection else {}),
                'queue_reason': 'Waiting for a model slot. Starts automatically.',
                'queue_resource': 'a model slot', 'queue_timeout_seconds':queue_seconds,
                'wait_started_at':time.time(),'queue_deadline_at':time.time()+queue_seconds,
                **({'queue_order_at':queue_order_at,'resource_parent_id':resource_parent} if queue_order_at is not None else {}),
                'prepare_started':False,'preparation_end_confirmed':True,'memory_trial':value.get('_memory_trial',False),
                **({'private_fleet':True} if value.get('_fleet_output') else {}),
                'request_label':request_label or 'Model preview','source_url':source_url,
                'response_limits':{k:workload_limits(self.service)[k] for k in ('response_bytes','response_event_bytes')},
                'text': '', 'reasoning': '', 'tool_calls': [], 'error': None,
                'request_end_confirmed': False, 'process_exit_confirmed': False,
                'created_at': time.time(), 'input_tokens': 0, 'output_tokens': 0,
                'submitted_monotonic':time.monotonic(),
                'telemetry_qualification':bool(qualification),'kind':'rerank' if value.get('_rerank') else 'embedding' if embedding else 'chat','native_dispatch_started':False,'usage_confirmed':False,'thinking':value.get('thinking','off'),
                'reasoning_budget_tokens':reasoning_budget(value),
                'cache_tokens': 0, 'memory_bytes': 0, 'threads': 0, 'metal': None,
                'offloaded_layers': None,'gpu_observation':'Not observed yet', 'load_seconds': 0, 'tokens_per_second': 0,
            }
            self.cancels[entity] = Event()
            self.guards[entity]=guard
            self._generation(entity)
            try:
                if on_accepted:on_accepted(deepcopy(self.generations[entity]))
            except (OSError,sqlite3.Error,PythonFailure,ValueError,KeyError,TypeError):
                # No native thread exists yet, so END is positively known.
                self.cancels[entity].set();self.guards.pop(entity,None)
                self._generation(entity,state='failed',request_end_confirmed=True,
                                 error_code='acceptance_failed',error='The calling task could not save the accepted model request.')
                self.cancels.pop(entity, None)
                raise
            thread = Thread(target=self._queued_chat, args=(entity, deepcopy(value), qualification, embedding), daemon=True)
            self.threads[entity] = thread
            try:thread.start()
            except RuntimeError as exc:
                self.cancels[entity].set();self.guards.pop(entity,None);self.threads.pop(entity,None)
                self._generation(entity,state='failed',request_end_confirmed=True,error_code='request_thread_unavailable',error='The model request could not start.')
                self.cancels.pop(entity, None)
                raise RequestThreadUnavailable(exc) from exc
            return self.generation(entity)

    def _queued_chat(self, entity, value, qualification=None, embedding=False):
        cancel = self.cancels[entity]
        deadline = time.monotonic() + self._generation_record(entity).get('queue_timeout_seconds',1800)
        admitted = False
        fresh_mark = None
        loaded_by_request=False
        load_elapsed=0
        inputs_prepared=False
        try:
            while not admitted:
                if cancel.is_set() or self.stopping.is_set():
                    raise ModelError('model_load_aborted')
                queue_deadline=self._generation_record(entity).get('queue_deadline_at')
                if queue_deadline is not None:deadline=time.monotonic()+max(0,queue_deadline-time.time())
                if time.monotonic() >= deadline:
                    raise ModelError('model_queue_timeout')
                if not self._queue_turn(entity):
                    self._generation(entity,queue_reason='Waiting for an earlier accepted model request. Starts automatically.',queue_resource=None)
                    self._wait_for_resources(cancel.is_set)
                    continue
                if not self.request_lock.acquire(timeout=.05):
                    continue
                try:
                    if self.guards.get(entity):self.guards[entity]()
                    if cancel.is_set() or self.stopping.is_set():raise ModelError('model_load_aborted')
                    if value.get('_resident_only') and (not self.loaded or self.loaded['profile_id']!=value['profile_id'] or self.loaded['state']!='loaded' or any(slot['busy'] for slot in self.slots)):
                        raise ModelError('search_model_not_idle_resident')
                    self._check_generation_profile(entity)
                    if value.get('_fresh_runtime'):
                        fresh_mark=self._fresh_request_runtime(value['profile_id'],fresh_mark,qualification)
                    if not self.loaded or self.loaded['profile_id'] != value['profile_id'] or '_configuration' in value and value['_configuration']!=self.loaded.get('configuration') or not generation_identity.matches(self.loaded.get('model_identity'),self._generation_record(entity)['resolved_model_identity']):
                        if value.get('_fleet_output'):
                            raise ModelError('fleet_resident_changed')
                        previous_process=deepcopy((self.loaded or {}).get('process_identity'))
                        self.load({'profile_id': value['profile_id'],**({'configuration':value['_configuration']} if '_configuration' in value else {})}, aborted=cancel.is_set,configuration_owner=value.get('_configuration_owner'), queue_seconds=max(.1,deadline-time.monotonic()),on_admitted=lambda:self._generation(entity,state='loading',queue_reason=None),on_resource_wait=lambda reason:self._generation(entity,state='queued',queue_reason=reason,queue_resource=None),qualification=qualification,request_id=entity,_single_attempt=True)
                        if previous_process!=(self.loaded or {}).get('process_identity'):
                            loaded_by_request=True;load_elapsed+=self.loaded.get('load_seconds',0)
                    # Auxiliary decoding owns its own TaskModels reservation.
                    # Run it while the loaded model is idle, before reserving
                    # its inference CPU and slot. Keep the request fence, but
                    # not owner/resource locks, throughout a cancellable child.
                    if value.get('_prepare_inputs') and not inputs_prepared:
                        self._check_generation_profile(entity,loaded=True)
                        self._generation(entity,prepare_started=True,preparation_end_confirmed=False,
                                         input_preparation_active=True,queue_reason='Reading attached files.',queue_resource=None)
                        try:
                            value['_prepare_inputs'](self,value)
                        except (PythonFailure,ModelError,OSError,ValueError) as exc:
                            unproven=getattr(exc,'code',None)=='task_end_unknown'
                            self._generation(entity,preparation_end_confirmed=not unproven,input_preparation_active=False)
                            raise
                        else:
                            inputs_prepared=True
                            self._generation(entity,preparation_end_confirmed=True,input_preparation_active=False)
                    # Trusted input preparation can request a larger exact context.
                    # Re-enter load/admission before reserving an inference slot.
                    if value.get('_configuration') and value['_configuration']!=self.loaded.get('configuration'):
                        from .chat_settings import checked_configuration
                        wanted=checked_configuration(value['_configuration'],self.profile(value['profile_id']))
                        original=self._generation_record(entity).get('requested_configuration',{})
                        if any(wanted[k]!=original.get(k,wanted[k]) for k in ('run_on','gpu_layers')) or wanted['context_tokens']<original.get('context_tokens',512):
                            fail('model_profile_changed','Automatic sizing may only increase context within the selected model and backend.',409)
                        self._generation(entity,original_requested_configuration=self._generation_record(entity).get('original_requested_configuration',deepcopy(original)),
                            requested_configuration={**original,**wanted,'max_output_tokens':value.get('max_tokens')},memory_trial=False)
                        inputs_prepared=False
                        continue
                    with self.service.local_python.lock, self.lock:
                        if self.guards.get(entity):self.guards[entity]()
                        self._qualification_wait(value['profile_id'],qualification)
                        if cancel.is_set():raise ModelError('model_load_aborted')
                        if value.get('_fresh_runtime'):
                            fresh_mark=(deepcopy(self.loaded['process_identity']),self.loaded['last_used'])
                        available = [i for i, slot in enumerate(self.slots) if not slot['busy']]
                        if available:
                            self._check_generation_profile(entity,loaded=True)
                            self._admit_request()
                            namespace = hashlib.sha256((str(self.service.store.installation_id)+'\0'+str(self.service.store.owner_id)+'\0'+value['session_id']).encode()).hexdigest()
                            slot = next((i for i in available if self.slots[i]['namespace'] == namespace), available[0])
                            self.slots[slot]['busy'] = True
                            self._generation(entity, state='generating', queue_reason=None, slot=slot,
                                process_identity=self.loaded['process_identity'], owner_session_digest=namespace,
                                model_identity=deepcopy(self.loaded.get('model_identity') or generation_identity.unknown()),
                                cache_erased=False, ttft_seconds=None, threads=self.loaded['threads'],
                                effective_configuration={**deepcopy(self.loaded.get('configuration',{})),'context_tokens':self.loaded['context_tokens'],'max_output_tokens':value.get('max_tokens'),'thinking':value.get('thinking','off')},
                                runtime_concurrency=len(self.slots),
                                cold_start=loaded_by_request,queue_ms=max(0,(time.monotonic()-self._generation_record(entity)['submitted_monotonic']-load_elapsed)*1000),
                                resource_snapshot={'estimated_memory_bytes':self.loaded.get('memory_bytes'),'reserved_memory_bytes':self.loaded.get('memory_bytes'),'budget_memory_bytes':self.service.host.policy()['limits'].get('memory_cap_bytes')},
                                metal=self.loaded['metal'], offloaded_layers=self.loaded['offloaded_layers'],backend=self.loaded.get('backend'),runtime_variant=self.loaded.get('runtime_variant'),backend_fallback=deepcopy(self.loaded.get('backend_fallback',[])),gpu_plan=deepcopy(self.loaded.get('gpu_plan')),gpu_memory=self.loaded.get('gpu_memory'),gpu_verified=self.loaded.get('gpu_verified'),
                                gpu_observation=self.loaded.get('gpu_observation','Unverified'),
                                load_seconds=load_elapsed)
                            admitted = True
                except PythonFailure as exc:
                    if exc.code not in {'resource_wait', 'model_busy','model_configuration_busy'}:
                        raise
                    self._generation(entity, state='queued', queue_reason=exc.public_message, queue_resource=getattr(exc,'queue_resource','a model slot'),memory_assessment=getattr(exc,'details',None))
                finally:
                    self.request_lock.release()
                if not admitted:
                    self._wait_for_resources(cancel.is_set)
            if embedding:self._embedding(entity,value)
            else:self._chat(entity, value)
        except (PythonFailure, ModelError, OSError, ValueError) as exc:
            if getattr(exc,'code',None)=='resource_scope_cancelled':cancel.set()
            preparation_end=self._generation_record(entity).get('preparation_end_confirmed',True)
            details=getattr(exc,'details',None)
            native_diagnostic={}
            if (not cancel.is_set() and isinstance(exc,ModelError) and isinstance(details,dict)
                    and details.get('source')=='owned native runtime'):
                # Input token counting can fail before inference admission.
                # Retain the same closed protocol diagnostic as _chat without
                # capturing request contents or claiming native dispatch.
                native_diagnostic={'diagnostic':{'native_protocol':deepcopy(details)}}
            self._generation(entity, state='unknown' if not admitted and not preparation_end else 'cancelled' if cancel.is_set() or self.stopping.is_set() else 'failed',
                error=None if cancel.is_set() else getattr(exc, 'public_message', str(exc)),
                error_code=None if cancel.is_set() else getattr(exc,'code','native_request_failed'),
                error_details=getattr(exc,'details',None),limit_reason=getattr(exc,'limit_reason',None),
                error_recorded_at=None if cancel.is_set() else time.time(),
                ended_at=time.time() if not admitted and preparation_end else None,
                request_end_confirmed=not admitted and preparation_end, queue_reason=None,**native_diagnostic)
            if not admitted:self.guards.pop(entity,None)

    def _check_generation_profile(self,entity,*,loaded=False):
        expected=self._generation_record(entity).get('resolved_model_identity')
        if expected is None:return  # Legacy requests have no resolvable historical pin.
        actual=self.loaded.get('model_identity') if loaded and self.loaded else generation_identity.resolved(self.profile(expected['profile_id']))
        if not generation_identity.matches(actual,expected):
            fail('model_profile_changed','The model profile or artifacts changed while this request was queued. No inference was dispatched. Review the selected revision before submitting a new request.',409)
        requested=self._generation_record(entity).get('requested_configuration',{})
        if loaded and self.loaded and any(self.loaded.get('configuration',{}).get(k)!=requested[k]
                for k in ('context_tokens','run_on','gpu_layers') if k in requested):
            fail('model_profile_changed','The loaded configuration differs from the accepted request. No inference was dispatched.',409)
        if loaded and self.loaded:
            engine=self.loaded.get('model_identity',{}).get('engine',{})
            self._check_runtime_pin(entity,{'runtime_sha256':self.loaded.get('runtime_sha256') or engine.get('runtime_sha256'),
                'backend':self.loaded.get('backend') or engine.get('backend'),'placement':self.loaded.get('placement') or engine.get('placement'),
                'configuration':{'slots':len(self.slots)}})

    def _check_runtime_pin(self,entity,demand):
        pin=self._generation_record(entity).get('accepted_runtime_identity')
        if not pin:return
        actual={k:demand.get(k) for k in ('runtime_sha256','backend','placement')}
        actual['slots']=demand.get('configuration',{}).get('slots')
        if any(v is not None and actual.get(k)!=v for k,v in pin.items()):
            fail('model_runtime_changed','The selected runtime, placement, backend or slot configuration changed while this request was waiting. No inference was dispatched. Review the configuration and start a new attempt explicitly.',409)

    def queue_action(self,entity,value):
        """Owner intent for this attempt; never resurrect a terminal attempt."""
        if entity not in self.generations:
            for runtime in self._members():
                if runtime is not self and entity in runtime.generations:return runtime.queue_action(entity,value)
        from uuid import UUID
        if not isinstance(value,dict) or set(value)-{'action','operation_id','seconds'} or value.get('action') not in {'extend','wait','try'}:
            fail('invalid_schema','Choose a resource wait action and operation ID.')
        try:valid=isinstance(value.get('operation_id'),str) and str(UUID(value['operation_id']))==value['operation_id']
        except ValueError:valid=False
        if not valid:fail('invalid_schema','Use a valid operation ID for this wait action.')
        seconds=value.get('seconds',1800)
        if type(seconds) is not int or not 60<=seconds<=86400:fail('invalid_schema','Extend the resource wait by 60–86400 seconds.')
        with self.service.local_python.lock,self.lock:
            if entity not in self.generations:fail('missing_entity','Generation not found.',404)
            current=self._generation_record(entity);operations=deepcopy(current.get('queue_operations',{}));key=value['operation_id']
            if key in operations:
                if operations[key]['request']!=value:fail('operation_conflict','This wait operation ID already belongs to a different action.',409)
                return self.generation(entity)
            if current.get('state') not in {'queued','loading'} or current.get('request_end_confirmed'):
                fail('queue_action_unavailable','This attempt is no longer waiting. Start a linked new attempt explicitly to continue.',409)
            if len(operations)>=64:fail('queue_action_limit','This attempt has reached its wait adjustment limit. Cancel and explicitly start a linked new attempt.',409)
            if self.cancels[entity].is_set():fail('queue_action_unavailable','Cancellation has already been accepted for this attempt.',409)
            trial=current.get('memory_trial',False)
            if value['action']=='try':
                demand=current.get('memory_demand')
                if demand:
                    from .memory_admission import accept_risk
                    accept_risk(self.service,demand,['memory_pressure_risk'])
                trial=True
            deadline=max(time.time(),current.get('queue_deadline_at',time.time()))+seconds if value['action']=='extend' else max(current.get('queue_deadline_at',0),time.time()+seconds)
            operations[key]={'request':deepcopy(value),'accepted_at':time.time(),'queue_deadline_at':deadline}
            self._generation(entity,queue_deadline_at=deadline,queue_operations=operations,memory_trial=trial)
        self._wake_resources()
        return self.generation(entity)

    def _fresh_request_runtime(self,profile,mark,qualification=None):
        """Bound a profile's per-request image workspace without raising caps.

        Called under request_lock. A load retained while admission waits is
        reused only until another request changes its exact process/last-use
        marker. Active work, pins and unknown END keep their existing holds.
        """
        with self.service.local_python.lock,self.lock:
            self._qualification_wait(profile,qualification)
            if not self.loaded:return None
            if self.loaded['state']!='loaded' or any(s['busy'] for s in self.slots) or self.owner.hard_pinned(profile) and qualification is None:
                self._resource_wait('the previous model request to finish and confirm END')
            current=(deepcopy(self.loaded['process_identity']),self.loaded['last_used'])
            if mark==current:return mark
            if not self._unload(reason='request_isolation',initiator={'kind':'request','profile_id':profile})['exit_confirmed']:
                self._resource_wait('the previous model process to confirm END')
            return None

    def _erase(self, slot):
        result = self._json("POST", f"/slots/{slot}?action=erase", {})
        if result.get("id_slot") != slot or type(result.get("n_erased")) is not int or result["n_erased"] < 0:
            raise ModelError("cache_erase_unproven")
        self.slots[slot]["namespace"] = None

    def _chat(self, entity, value):
        record = self.generation(entity)
        slot = record["slot"]
        cancel = self.cancels[entity]
        started = time.monotonic()
        conn = monitor = response = None
        final = False
        state = "failed"
        text=reasoning='';calls={};raw_calls=None;usage={};finish_reason=None;rendered_prompt=None;last_chunk=None;last_line=None
        from .response_budget import ResponseBudget
        response_limits=record.get('response_limits') or workload_limits(self.service)
        response_budget=ResponseBudget(response_limits['response_bytes'],entity,response_limits['response_event_bytes'])
        slot_before={'id':slot,'busy':self.slots[slot]['busy'],'namespace_bound':self.slots[slot].get('namespace') is not None,'process_identity':self.loaded.get('process_identity')}
        try:
            self._generation(entity,prepare_started=True,preparation_end_confirmed=False)
            options=value.get("_options",{})
            if self.guards.get(entity):self.guards[entity]()
            if cancel.is_set():raise ModelError('inference_cancelled')
            if value.get('_prepare_messages'):value['messages']=value['_prepare_messages'](self,value)
            if cancel.is_set():raise ModelError('inference_cancelled')
            rendered_prompt=render_prompt(self,value)
            if options.get("check_context") and count_prompt(self,value)+value["max_tokens"]>self.loaded["context_tokens"]:
                fail("context_length_exceeded","The prompt and requested output exceed the current model context. Shorten the messages or output allowance, or change Resources and reload the model.",400)
            if not value["cache"] or self.slots[slot]["namespace"] != record["owner_session_digest"]:
                self._erase(slot)
                self._generation(entity, cache_erased=True)
            remaining = value.get('_native_seconds',180)
            conn = native_connection(self,remaining)
            monitor = InterruptWait(conn, lambda:cancel.is_set() or self.pressure.stop_requested())
            monitor.thread.start()
            payload = {
                "messages": value["messages"],
                "n_predict": value["max_tokens"],
                "max_tokens": value["max_tokens"],
                "temperature": 0,
                "stream": True,
                "stream_options": {"include_usage": True},
                "id_slot": slot,
                "cache_prompt": value["cache"],
                "chat_template_kwargs": {"enable_thinking": value.get('thinking','off')=='on'},
                "reasoning_effort": 'medium' if value.get('thinking','off')=='on' else 'none',
                "reasoning_budget_tokens": reasoning_budget(value),
                "timings": True,
            }
            options=value.get('_options',{})
            payload.update({k:v for k,v in options.items() if k in {'temperature','top_p','top_k','min_p','repeat_penalty','presence_penalty','frequency_penalty','seed','stop','tool_choice','parallel_tool_calls'}})
            if value["tools"]:
                payload.update(tools=value["tools"],tool_choice=options.get('tool_choice','auto'),parallel_tool_calls=options.get('parallel_tool_calls',False))
            if 'schema' in value:payload['response_format']={'type':'json_schema','json_schema':{'schema':value['schema']}}
            self._generation(entity,dispatch_format={'mode':'json_schema' if 'schema' in value else payload.get('tool_choice','text'),
                'parallel':payload.get('parallel_tool_calls',False),'template':(self.loaded or {}).get('chat_template_sha256')})
            self._generation(entity,native_request_options={k:payload[k] for k in ('temperature','top_p','top_k','min_p','repeat_penalty','presence_penalty','frequency_penalty','seed','stop') if k in payload})
            with self.service.local_python.lock,self.lock:
                if self.guards.get(entity):self.guards[entity]()
                self._check_generation_profile(entity,loaded=True)
                if cancel.is_set():raise ModelError('inference_cancelled')
                self._generation(entity,native_dispatch_started=True)
                conn.request("POST", "/v1/chat/completions", json.dumps(payload), {**self.headers,"X-Splime-Timeout":str(remaining)})
            response = conn.getresponse()
            if response.status != 200 or not response.getheader("Content-Type", "").startswith("text/event-stream"):
                raw=response.read((1<<20)+1)
                raise native_protocol_failure('/v1/chat/completions',response.status,raw,oversized=len(raw)>1<<20)
            text = reasoning = ""
            calls = {}
            usage = timings = {}
            finish_reason = None
            ttft = None
            while True:
                monitor.check()
                line = response.readline(response_budget.event_limit+1)
                response_budget.line(line)
                if not line:
                    raise ModelError("inference_end_unproven")
                if line in {b"\n", b"\r\n"} or line.startswith(b":"):
                    continue
                if not line.startswith(b"data: "):
                    raise ModelError("runtime_protocol_error")
                if line[6:].strip() == b"[DONE]":
                    if not final:
                        raise ModelError("inference_end_unproven")
                    break
                last_line=line[6:].decode('utf-8',errors='replace')
                try:part=loads(line[6:],max_bytes=response_budget.event_limit)
                except PersonalError as error:raise ModelError('runtime_protocol_error') from error
                last_chunk=deepcopy(part)
                if not isinstance(part,dict):raise ModelError('runtime_protocol_error')
                if part.get('usage') is not None and not isinstance(part['usage'],dict):
                    usage=part['usage'];raise ModelError('runtime_protocol_error')
                if part.get('timings') is not None and not isinstance(part['timings'],dict):raise ModelError('runtime_protocol_error')
                if part.get("usage"):
                    usage = part["usage"]
                if part.get("timings"):
                    timings = part["timings"]
                for choice in part.get("choices", []):
                    if not isinstance(choice,dict):raise ModelError('runtime_protocol_error')
                    delta = choice.get("delta", {})
                    if not isinstance(delta,dict):raise ModelError('runtime_protocol_error')
                    if ttft is None and (
                        delta.get("content") or delta.get("tool_calls") or delta.get("reasoning_content")
                    ):
                        observed_at=time.time()
                        ttft = time.monotonic() - started
                        self._generation(entity,first_token_at=observed_at)
                    text += delta.get("content") or ""
                    reasoning += delta.get("reasoning_content") or ""
                    for call in delta.get("tool_calls", []):
                        if not isinstance(call,dict) or not isinstance(call.get("function",{}),dict):raise ModelError("runtime_protocol_error")
                        target = calls.setdefault(call["index"], {"id": "", "name": "", "arguments": ""})
                        target["id"] += call.get("id") or ""
                        function = call.get("function", {})
                        target["name"] += function.get("name") or ""
                        target["arguments"] += function.get("arguments") or ""
                    finish = choice.get("finish_reason")
                    if finish:
                        finish_reason=finish
                        final = True
                response_budget.part(part)
                peak = self.server.status().get("memory_bytes", 0)
                self._generation(entity, text=text, reasoning=reasoning, memory_bytes=peak,response_accounting=response_budget.snapshot())
            raw_calls=deepcopy(list(calls.values()))
            known=(isinstance(usage,dict) and type(usage.get('prompt_tokens')) is int and usage['prompt_tokens']>=0
                   and type(usage.get('completion_tokens')) is int and usage['completion_tokens']>=0
                   and usage['prompt_tokens']+usage['completion_tokens']>0)
            self._generation(entity,input_tokens=usage.get('prompt_tokens',0),output_tokens=usage.get('completion_tokens',0),
                usage_confirmed=known,finish_reason=finish_reason,ttft_seconds=ttft,
                cache_tokens=timings.get('cache_n',usage.get('prompt_tokens_details',{}).get('cached_tokens',0)),
                tokens_per_second=timings.get('predicted_per_second',0),timings=timings)
            if finish_reason not in {'stop','tool_calls'} and not (finish_reason=='length' and options.get('allow_length') and 'schema' not in value):raise ModelError('model_output_limit')
            if 'schema' in value:self._generation(entity,result=validated_output(text,value['schema'],max_bytes=response_budget.limit))
            parsed = []
            for call in calls.values():
                try:
                    from .task_protocol import strict
                    call["arguments"] = strict(call["arguments"],None,response_budget.limit)
                except (PersonalError, ValueError, RecursionError):
                    fail("tool_arguments_invalid", "Native tool arguments were not valid JSON.")
                parsed.append(validate_call(value["tools"], call,limits=workload_limits(self.service)))
            if finish_reason=='tool_calls' and not parsed:raise ModelError('native_tool_calls_missing')
            if options.get('tool_choice')=='none' and parsed or options.get('tool_choice')=='required' and not parsed:
                raise ModelError('tool_choice_not_honored')
            if 'parallel_tool_calls' in options and not options['parallel_tool_calls'] and len(parsed)>1:raise ModelError('parallel_tools_not_honored')
            if value.get('_fleet_output'):
                # The private receiver owns transport validation and measured
                # completion. Only the origin may accept the assembled answer.
                value['_fleet_output'](text)
            else:
                validate_final_answer(text,parsed)
            state = "succeeded"
            self._generation(
                entity,
                tool_calls=parsed,
                input_tokens=usage.get("prompt_tokens", 0),
                output_tokens=usage.get("completion_tokens", 0),
                cache_tokens=timings.get("cache_n", usage.get("prompt_tokens_details", {}).get("cached_tokens", 0)),
                ttft_seconds=ttft,
                tokens_per_second=timings.get("predicted_per_second", 0),
                timings=timings,
            )
        except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException, ModelError, PythonFailure) as exc:
            if getattr(exc,'code',None)=='resource_scope_cancelled':cancel.set()
            if self.pressure.reason:exc=PythonFailure('system_memory_pressure',409,self.pressure.reason)
            state = "cancelled" if cancel.is_set() else "failed"
            if not cancel.is_set():
                confirmed=isinstance(usage,dict) and type(usage.get('prompt_tokens')) is int and type(usage.get('completion_tokens')) is int
                self._generation(entity,text=text,reasoning=reasoning,response_accounting=response_budget.snapshot(),
                    partial_response={'text':text,'reasoning':reasoning,'tool_calls':deepcopy(list(calls.values())),'usage':usage,'usage_confirmed':confirmed},
                    **({'input_tokens':usage['prompt_tokens'],'output_tokens':usage['completion_tokens'],'usage_confirmed':True} if confirmed else {'usage_confirmed':False}))
                diagnostic={'raw_response':{'text':text,'reasoning':reasoning,'finish_reason':finish_reason,
                            'tool_calls':raw_calls if raw_calls is not None else deepcopy(list(calls.values())),'usage':usage},'slot_id':slot,'slot_before':slot_before,'last_chunk':last_chunk,'raw_line':last_line}
                if getattr(exc,'details',None):diagnostic['native_protocol']=deepcopy(exc.details)
                if rendered_prompt is not None:diagnostic['rendered_prompt']=rendered_prompt
                else:diagnostic['prompt_error']='Prompt render did not complete before dispatch; no final response was accepted.'
                try:diagnostic['slot_state']=self._json('GET','/slots')
                except (OSError,ValueError,ModelError,http.client.HTTPException) as error:
                    diagnostic['slot_error']=type(error).__name__
                observed=next((slot_info for slot_info in diagnostic.get('slot_state',[]) if isinstance(slot_info,dict) and slot_info.get('id')==slot),{}) if isinstance(diagnostic.get('slot_state'),list) else {}
                observed_usage={'source':'Native slot snapshot after interruption; not final confirmed usage','input_tokens':observed.get('n_prompt_tokens'),'output_tokens':next((t.get('n_decoded') for t in observed.get('next_token',[]) if isinstance(t,dict)),None)}
                self._generation(entity,diagnostic=diagnostic,observed_usage=observed_usage)
            self._generation(
                entity,
                error_code=None if cancel.is_set() else getattr(exc, "code", "native_inference_failed"),error_details=None if cancel.is_set() else getattr(exc,'details',None),limit_reason=getattr(exc,'limit_reason',None),
                error_recorded_at=None if cancel.is_set() else time.time(),
                error=None
                if cancel.is_set()
                else getattr(
                    exc,
                    "public_message",
                    'The model did not return a complete JSON object matching the schema.' if str(exc)=='structured_output_invalid'
                    else 'The model returned an empty final answer. Review the saved model diagnostic.' if str(exc)=='empty_model_answer'
                    else 'The output token limit was reached before a complete response.' if str(exc)=='model_output_limit'
                    else "The model response did not finish successfully. Review the generation details before trying again.",
                ),
            )
        finally:
            cleanup = True
            if conn and monitor:
                try:
                    close_transport(conn, monitor, response)
                except (OSError, ModelError):
                    cleanup = False
            # A closed socket alone is not END. Runtime must confirm the slot idle.
            end = False
            deadline = time.monotonic() + 5
            while cleanup and time.monotonic() < deadline:
                try:
                    slots = self._json("GET", "/slots")
                    if isinstance(slots, list) and any(
                        s.get("id") == slot and s.get("is_processing") is False for s in slots
                    ):
                        end = True
                        break
                except (OSError, ValueError, http.client.HTTPException, ModelError):
                    break
                time.sleep(0.05)
            with self.lock:
                if self.pressure.reason and self.server:
                    end=self._unload(reason='system_memory_pressure',initiator={'kind':'runtime_monitor'})['exit_confirmed']
                if self.pressure.reason:
                    state='failed'
                    self._generation(entity,error_code='system_memory_pressure',error=self.pressure.reason)
                if end:
                    try:
                        if not self.loaded:
                            pass
                        elif state != "succeeded" or not value["cache"]:
                            self._erase(slot)
                        else:
                            self.slots[slot]["namespace"] = record["owner_session_digest"]
                    except (OSError, ValueError, http.client.HTTPException, ModelError):
                        end = False
                if end:
                    if self.loaded:self.slots[slot]["busy"] = False
                    if self.loaded:
                        self.loaded["last_used"] = time.monotonic()
                else:
                    state = "unknown"
                    if self.loaded:
                        self.loaded['state']='unknown';self._checkpoint();self.maintenance.set()
                if end and cancel.is_set():state = "cancelled"
                self._generation(
                    entity, state=state, request_end_confirmed=end,preparation_end_confirmed=end, elapsed_seconds=time.monotonic() - started,ended_at=time.time() if end else None
                )
                self.guards.pop(entity,None)

    def embed_async(self,value,*,queue_seconds=1800,request_label=None,on_accepted=None,guard=None,resident_only=False,api_connection=None,qualification=None,configuration=None,max_total_tokens=None,task_kind=None,resource_parent_id=None):
        self.service.local_python._mutation()
        if self.model_owner is None:
            return self.runtime_for(value.get('profile_id')).embed_async(value,queue_seconds=queue_seconds,
                request_label=request_label,on_accepted=on_accepted,guard=guard,resident_only=resident_only,api_connection=api_connection,qualification=qualification,configuration=configuration,max_total_tokens=max_total_tokens,task_kind=task_kind,resource_parent_id=resource_parent_id)
        if not isinstance(value,dict) or set(value)!={'profile_id','texts'}:fail('invalid_schema','Choose an embedding profile and bounded texts.')
        profile=self.profile(value['profile_id']);texts=value['texts']
        if task_kind=='text.embed':
            from .task_embedding import checked
            checked(texts)
        if (profile['kind']!='embedding' or not isinstance(texts,list) or not 1<=len(texts)<=16
            or any(not isinstance(t,str) or not t or (task_kind!='text.embed' and len(t.encode())>8192) for t in texts)):
            fail('invalid_schema','Use1–16 texts of at most8KiB with an embedding profile.')
        internal={**deepcopy(value),'session_id':'embedding-'+new_id(),'cache':False}
        if resource_parent_id is not None:internal['_resource_parent_id']=resource_parent_id
        if task_kind=='text.embed':internal['_task_kind']='text.embed'
        if configuration is not None:internal['_configuration']=configuration
        if max_total_tokens is not None:internal['_max_total_tokens']=max_total_tokens
        if resident_only:internal['_resident_only']=True
        return self._accept(internal,queue_seconds,request_label or 'Embedding request',on_accepted,guard,qualification,embedding=True,api_connection=api_connection)

    def rerank_async(self,value,*,queue_seconds=1800,request_label=None,on_accepted=None,guard=None,qualification=None,configuration=None,max_total_tokens=None):
        self.service.local_python._mutation()
        if self.model_owner is None:
            return self.runtime_for(value.get('profile_id')).rerank_async(value,queue_seconds=queue_seconds,request_label=request_label,on_accepted=on_accepted,guard=guard,qualification=qualification,configuration=configuration,max_total_tokens=max_total_tokens)
        if not isinstance(value,dict) or set(value)-{'profile_id','query','documents','session_id'} or not {'profile_id','query','documents'}<=set(value):fail('invalid_schema','Provide a query and bounded documents for a rerank profile.')
        profile=self.profile(value['profile_id'])
        if 'text.rerank' not in profile['tasks']:fail('model_kind_invalid','Choose a rerank profile for this operation.')
        from .task_rerank import checked
        checked(value,profile)
        internal={**deepcopy(value),'session_id':value.get('session_id','rerank-'+new_id()),'cache':False,'_rerank':True,'_task_kind':'text.rerank'}
        if configuration is not None:internal['_configuration']=configuration
        if max_total_tokens is not None:internal['_max_total_tokens']=max_total_tokens
        return self._accept(internal,queue_seconds,request_label or 'Rerank documents',on_accepted,guard,qualification,embedding=True)

    def _embedding(self,entity,value):
        cancel=self.cancels[entity];record=self.generation(entity);slot=record['slot'];started=time.monotonic()
        conn=monitor=response=None;state='failed'
        try:
            self._generation(entity,prepare_started=True,preparation_end_confirmed=False)
            if cancel.is_set():raise ModelError('inference_cancelled')
            self._erase(slot)
            if value.get('_rerank'):
                from .task_rerank import token_budget
                token_budget(self,value,cancel,self.guards.get(entity))
            elif value.get('_task_kind')=='text.embed':
                from .task_embedding import token_budget
                token_budget(self,value,cancel,self.guards.get(entity))
            conn=native_connection(self,300 if value.get('_rerank') else 60);monitor=InterruptWait(conn,lambda:cancel.is_set() or self.pressure.stop_requested());monitor.thread.start()
            payload={'query':value['query'],'documents':value['documents']} if value.get('_rerank') else {'input':value['texts'],'encoding_format':'float'}
            with self.service.local_python.lock,self.lock:
                if self.guards.get(entity):self.guards[entity]()
                self._check_generation_profile(entity,loaded=True)
                if cancel.is_set():raise ModelError('inference_cancelled')
                self._generation(entity,native_dispatch_started=True)
                conn.request('POST','/v1/rerank' if value.get('_rerank') else '/v1/embeddings',json.dumps(payload),{**self.headers,**({'X-Splime-Timeout':'300'} if value.get('_rerank') else {})})
            response=conn.getresponse()
            if response.status!=200 or not response.getheader('Content-Type','').startswith('application/json'):raise ModelError('native_rerank_refused' if value.get('_rerank') else 'native_embedding_refused')
            raw=response.read((1<<20)+1);monitor.check()
            if len(raw)>1<<20:raise ModelError('embedding_protocol_error')
            result=json.loads(raw)
            if not isinstance(result,dict):raise ModelError('embedding_protocol_error')
            if value.get('_rerank'):
                from .task_rerank import result as rerank_result
                self._generation(entity,rerank_result=rerank_result(result,len(value['documents'])))
                vectors=[]
            else:
                rows=result.get('data',[])
                if (not isinstance(rows,list) or len(rows)!=len(value['texts']) or any(type(r) is not dict for r in rows)
                    or sorted(r.get('index',-1) for r in rows)!=list(range(len(rows)))):raise ModelError('embedding_protocol_error')
                vectors=[r.get('embedding') for r in sorted(rows,key=lambda r:r['index'])]
                if any(not isinstance(v,list) or len(v)!=1024 or any(type(x) not in (int,float) or not math.isfinite(x) for x in v) for v in vectors):
                    raise ModelError('embedding_protocol_error')
            u=result.get('usage',{})
            if not isinstance(u,dict):u={}
            known=(isinstance(u,dict) and type(u.get('prompt_tokens')) is int and u['prompt_tokens']>0
                and (value.get('_rerank') and u.get('total_tokens',u['prompt_tokens'])==u['prompt_tokens'] or type(u.get('total_tokens')) is int and u['total_tokens']==u['prompt_tokens']))
            self._generation(entity,vectors=vectors,input_tokens=u.get('prompt_tokens',0),output_tokens=0,
                usage_confirmed=known,memory_bytes=self.server.status().get('memory_bytes',0),cache=False)
            state='succeeded'
        except (OSError,ValueError,KeyError,TypeError,http.client.HTTPException,ModelError,PythonFailure) as exc:
            if getattr(exc,'code',None)=='resource_scope_cancelled':cancel.set()
            state='cancelled' if cancel.is_set() else 'failed'
            self._generation(entity,error_code=None if cancel.is_set() else getattr(exc,'code','embedding_failed'),limit_reason=getattr(exc,'limit_reason',None),
                error=None if cancel.is_set() else getattr(exc,'public_message','The rerank request did not return complete finite relevance scores.' if value.get('_rerank') else 'The embedding request did not complete with valid finite1024-dimensional vectors.'))
        finally:
            cleanup=True
            if conn and monitor:
                try:close_transport(conn,monitor,response)
                except (OSError,ModelError):cleanup=False
            end=False
            if cleanup:
                try:
                    slots=self._json('GET','/slots')
                    if isinstance(slots,list) and any(s.get('id')==slot and s.get('is_processing') is False for s in slots):
                        self._erase(slot);end=True
                except (OSError,ValueError,http.client.HTTPException,ModelError):pass
            with self.request_lock,self.service.local_python.lock,self.lock:
                if self.pressure.reason:end=bool(self._unload(reason='system_memory_pressure',initiator={'kind':'runtime_monitor'})['exit_confirmed'])
                elif self.loaded:
                    self.slots[slot]['busy']=False;self.loaded['last_used']=time.monotonic()
                if not end:state='unknown'
                elif cancel.is_set():state='cancelled'
                elif self.pressure.reason:
                    state='failed';self._generation(entity,error_code='system_memory_pressure',error=self.pressure.reason)
                if not end and self.loaded:self.loaded['state']='unknown';self._checkpoint();self.maintenance.set()
                self._generation(entity,state=state,request_end_confirmed=end,preparation_end_confirmed=end,elapsed_seconds=time.monotonic()-started,
                    ended_at=time.time() if end else None)
                self.guards.pop(entity,None)

    def embed(self,value):
        g=self.embed_async(value)
        while g['state'] not in TERMINAL:
            self.stopping.wait(.03);g=self.generation(g['id'])
        if g['state']!='succeeded' or not g['request_end_confirmed']:
            fail(g.get('error_code') or 'embedding_failed',g.get('error') or 'Embedding did not finish with confirmed END.',409)
        return {'vectors':g['vectors'],'elapsed_seconds':g['elapsed_seconds'],'load_seconds':g['load_seconds'],
                'memory_bytes':g['memory_bytes'],'profile_id':g['profile_id'],'revision':self.profile(g['profile_id'])['revision'],'cache':False}

    def cancel(self, entity):
        if entity not in self.generations:
            for runtime in self._members():
                if runtime is not self and entity in runtime.generations:return runtime.cancel(entity)
        with self.lock:
            if entity not in self.generations:fail("missing_entity","Generation not found.",404)
            current=deepcopy(self.generations[entity])
            if current["state"] not in TERMINAL and not current.get('request_end_confirmed'):
                self.cancels[entity].set()
                self._generation(entity, state="cancelling",cancellation_accepted_at=current.get('cancellation_accepted_at',time.time()))
            # Return the acceptance fact under this same lock. The worker may
            # immediately publish its later END/unknown state after release.
            accepted=deepcopy(self._generation_record(entity))
            accepted.setdefault('model_identity',generation_identity.unknown())
        self._wake_resources()
        return accepted

    def close(self):
        if getattr(self,'official_cuda',None):self.official_cuda.close()
        if self.model_owner is None:
            if getattr(self,'cuda_build',None):self.cuda_build.close()
            if getattr(self,'imports',None):self.imports.close()
            if getattr(self,'qualifications',None):self.qualifications.close()
            for runtime in self._members():
                if runtime is not self:runtime.close()
        self.stopping.set()
        self.maintenance.set()
        self.pause()
        with self.lock:
            cancels = tuple(self.cancels.values())
            threads = tuple(self.threads.values())
        for event in cancels:
            event.set()
        for thread in [self.download_thread, *threads, self.watcher]:
            if thread:
                thread.join(timeout=6)
        with self.lock:
            result = self._unload(reason='personal_shutdown',initiator={'kind':'personal'})
            live = any(t.is_alive() for t in self.threads.values())
        if self.model_owner is None and getattr(self,'qualifications',None):self.qualifications.reconcile()
        if not result["exit_confirmed"] or live:
            raise RuntimeError("Local model shutdown END is unknown")
