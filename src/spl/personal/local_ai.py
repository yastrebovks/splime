"""Native local model owner: pinned artifacts, persistent process, isolated slots.

This private llama.cpp endpoint is never published as an API or a remote target.
All effects are owner commands on the existing authenticated Personal service.
"""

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


def fail(code, message, status=422):
    raise PythonFailure(code, status, message)


def reasoning_budget(value):
    # Keep an answer allowance inside this one request's existing token cap.
    return min(512,value['max_tokens']//2) if value.get('thinking','off')=='on' else 0


def validate_final_answer(text, calls):
    # Tool-only assistant turns are valid; only a final answer needs content.
    if not calls and (not isinstance(text,str) or not text.strip()):
        raise ModelError('empty_model_answer')


def render_prompt(ai,value):
    payload={'messages':value['messages'],'add_generation_prompt':True,
             'chat_template_kwargs':{'enable_thinking':value.get('thinking','off')=='on'},
             'reasoning_effort':'medium' if value.get('thinking','off')=='on' else 'none'}
    if value.get('tools'):
        payload.update(tools=value['tools'],tool_choice=value.get('_options',{}).get('tool_choice','auto'),parallel_tool_calls=value.get('_options',{}).get('parallel_tool_calls',False))
    for key in ('tool_choice','parallel_tool_calls'):
        if key in value.get('_options',{}):payload[key]=value['_options'][key]
    if 'schema' in value:payload['response_format']={'type':'json_schema','json_schema':{'schema':value['schema']}}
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


def checked_tools(tools):
    if not isinstance(tools, list) or len(tools) > 32 or len(json.dumps(tools).encode()) > 65536:
        fail("tools_invalid", "Use up to 32 bounded Function schemas.")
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


def validate_call(tools, call):
    schemas = checked_tools(tools)
    if not isinstance(call, dict) or set(call) - {"name", "arguments", "id"} or call.get("name") not in schemas:
        fail("tool_unknown", "The model requested a tool outside this run’s approved list.")
    arguments = call.get("arguments")
    try:
        # Python's JSON parser accepts NaN/Infinity; the wire contract does not.
        encoded = json.dumps(arguments, allow_nan=False)
        if len(encoded.encode()) > 65536:
            fail('tool_arguments_invalid', 'Tool arguments exceed the 64 KB limit.')
        valid = isinstance(arguments, dict) and Draft202012Validator(
            schemas[call["name"]], registry=Registry()
        ).is_valid(arguments)
    except (RecursionError, ValueError, TypeError):
        valid = False
    if not valid:
        fail("tool_arguments_invalid", "Arguments for " + call["name"] + " do not match its JSON Schema.")
    return call


def count_prompt(ai, value):
    """Count the same native template/options used by the accepted request."""
    prompt=render_prompt(ai,value)
    tokens=ai._json('POST','/tokenize',{'content':prompt,'add_special':True}).get('tokens')
    if not isinstance(tokens,list) or any(type(t) is not int or t<0 for t in tokens):
        fail('model_tokens_unknown','The model token count was unavailable.')
    return len(tokens)+4


def estimate(profile, host, context=4096, slots=1, gpu_use="auto", gpu_device=-1):
    weights = profile["bytes"]
    kv = (profile["kv_bytes_per_token"] or 0) * context * slots
    recurrent = profile.get("recurrent_bytes", 0) * slots
    workspace = max(512 << 20, weights // 20)
    uncertainty = max(profile.get("estimate_margin_bytes",512 << 20), (weights + kv + recurrent + workspace) // 5)
    reserve = max(2 * GIB, int(host["memory"]["total_bytes"] * 0.15))
    resident = weights + kv + recurrent + workspace + uncertainty
    capacity = max(0, host["memory"]["total_bytes"] - reserve)
    available = host["memory"]["available_bytes"]
    from .gpu import offload_plan,selected_gpu
    gpu=selected_gpu(host,gpu_device)
    terms={'resident_bytes':resident,'kv_bytes':kv,'workspace_bytes':workspace,'recurrent_bytes':recurrent}
    current_plan=offload_plan(profile,{'terms':terms},gpu,gpu_use,-1)
    machine_gpu={k:v for k,v in gpu.items() if k!='available_memory_bytes'} if gpu else None
    capacity_plan=offload_plan(profile,{'terms':terms},machine_gpu,gpu_use,-1)
    ram=capacity_plan['ram_bytes'];current_ram=current_plan['ram_bytes']
    capacity_status = "Won't fit on this computer" if ram > capacity else "Not assessed: incomplete GGUF memory geometry" if profile.get("compatibility_unknown") else "Fits on this computer"
    availability_status = "Not assessed: incomplete GGUF memory geometry" if profile.get("compatibility_unknown") else "Not enough free memory now" if current_ram > available else "Enough free memory now"
    status = "Won't fit" if ram > capacity else "Unknown" if profile.get("compatibility_unknown") else "Tight" if current_ram > available * .8 else "Fits"
    return {
        "status": status,
        "reason": "RAM and dedicated VRAM are assessed separately; unified memory is counted once. Speed is unmeasured.",
        "gpu":current_plan,
        "capacity": {"status": capacity_status, "bytes": capacity},
        "availability": {"status": availability_status, "hint": "Close other apps or unload idle models to free memory." if current_ram > available else "Memory availability is checked again at launch."},
        "recommended_quantization": profile["quantization"],
        "speed": "Not measured on this computer",
        "sampled_at": host.get("sampled_at"),
        "terms": {
            "weights_bytes": weights,
            "kv_bytes": None if profile.get("compatibility_unknown") else kv,
            "kv_method": profile.get("kv_method", "Conservative context estimate"),
            "recurrent_bytes": recurrent,
            "workspace_bytes": workspace,
            "uncertainty_bytes": uncertainty,
            "resident_bytes": None if profile.get("compatibility_unknown") else resident,
            **({"resident_lower_bound_bytes":resident} if profile.get("compatibility_unknown") else {}),
            "os_reserve_bytes": reserve,
            "available_bytes": available,
            "context_tokens": context,
            "slots": slots,
            "unified_memory_counted_once": any(g.get("unified_memory") for g in host.get("gpus", [])),
        },
    }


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
        self.snapshot = json.loads(files("spl.personal").joinpath("local-ai-catalog.json").read_text())
        from .gpu_runtime import official_runtime
        selected=official_runtime(hardware(),service.host.policy()['limits'].get('gpu_device',-1),service.host.policy()['limits'].get('gpu_use','auto'))
        if selected:self.snapshot['runtime']=selected
        self.digest = hashlib.sha256(json.dumps(self.snapshot, sort_keys=True).encode()).hexdigest()
        if model_owner is None:
            from .model_imports import ModelImports
            self.imports=ModelImports(self)
        self.lock = model_owner.lock if model_owner else RLock()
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
            self.generations[data["id"]] = data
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
        self._restore_runtime()
        if self.loaded:self.maintenance.set()
        self.watcher = Thread(target=self._idle, daemon=True, name="local-model-idle")
        self.watcher.start()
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
        return [*self.snapshot['profiles'],*(imports.profiles(history=history) if imports else [])]

    def profile(self, entity):
        value = next((x for x in self.all_profiles(history=True) if x["id"] == entity), None)
        if value is None:
            fail("missing_entity", "Model profile not found.", 404)
        return value

    def refresh_backend(self,host=None,limits=None,*,verify_cuda=False):
        root=self.owner
        from threading import current_thread
        if getattr(root,'cuda_build',None) and not root.cuda_build.state.get('end_confirmed'):return
        if getattr(root,'official_cuda',None) and not root.official_cuda.state.get('end_confirmed'):return
        if getattr(root,'download_thread',None) and root.download_thread.is_alive():return
        from .gpu_runtime import official_runtime
        host=host or hardware();limits=limits or self.service.host.policy()['limits']
        built=root.cuda_build.runtime(host) if getattr(root,'cuda_build',None) and limits.get('gpu_use')!='off' else None
        cuda=getattr(root,'official_cuda',None)
        if cuda:
            from .gpu_runtime import runtime_choice
            runtime,root.backend_reason=runtime_choice(host,limits.get('gpu_device',-1),limits.get('gpu_use','auto'),
                installed_cuda=cuda.installed(host,verify=verify_cuda),built_cuda=built,preference=cuda.selection['backend'],rejected=cuda.rejected(host))
        else:runtime=built or official_runtime(host,limits.get('gpu_device',-1),limits.get('gpu_use','auto'))
        if runtime and runtime!=root.snapshot['runtime']:
            with root.lock:
                for member in root._members():
                    member.snapshot['runtime']=deepcopy(runtime)
                    member.digest=hashlib.sha256(json.dumps(member.snapshot,sort_keys=True).encode()).hexdigest()

    def hardware_view(self,*,rescan=False):
        host=hardware(rescan=rescan)
        self.refresh_backend(host,verify_cuda=rescan)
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
        return host

    def rescan_hardware(self):
        with self.lock:
            if self.download_thread and self.download_thread.is_alive():
                fail('model_busy','Finish or cancel runtime setup before rescanning.',409)
            host=self.hardware_view(rescan=True)
            self.owner._rescan_receipt={'message':'Hardware refreshed. Loaded models keep their current backend until unloaded; the new backend applies on the next load.','refreshed_at':time.time()}
        return {**host,**self.owner._rescan_receipt}

    def storage_bytes(self):
        return sum(p.stat().st_size for p in self.cache.rglob("*") if p.is_file() and not p.is_symlink())

    def select(self, entity):
        self.service.local_python._mutation()
        profile = self.profile(entity)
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
            if fn['state']=='approved':chosen.update(fn.get('model_access',{}).get('profiles',[]))
        return [
            estimate(self.profile(p), host, limits.get("model_context_tokens", 4096), limits.get("model_slots", 1))[
                "terms"
            ]["resident_bytes"]
            for p in chosen if not self.profile(p).get("deleted") and not self.profile(p).get("compatibility_unknown")
        ]

    def catalog(self):
        host = self.hardware_view()
        limits = self.service.host.policy()["limits"]
        self.refresh_backend(host,limits)
        profiles = []
        for item in self.all_profiles():
            value = deepcopy(item)
            value["catalog_digest"] = self.digest
            value["fit"] = estimate(value, host, limits.get("model_context_tokens", 4096), limits.get("model_slots", 1),limits.get("gpu_use","auto"),limits.get("gpu_device",-1))
            value.update(
                state=self.model(value["id"])["state"],
                downloadable=(platform.system(),platform.machine()) == (self.snapshot["runtime"]["os"],self.snapshot["runtime"]["arch"]),
                runtime_download_bytes=self.snapshot["runtime"]["bytes"],
                runtime_source=self.snapshot["runtime"]["sources"][0],
            )
            from .gpu_runtime import runtime_files
            value['runtime_files']=deepcopy(runtime_files(self.snapshot['runtime']))
            from .gpu import selected_gpu,offload_plan
            gpu=selected_gpu(host,limits.get('gpu_device',-1))
            value['gpu_plan']=offload_plan(value,value['fit'],gpu,limits['gpu_use'],limits['gpu_layers']) if value['fit']['terms']['resident_bytes'] else None
            manager=getattr(self.owner,'qualifications',None)
            value['qualification']=manager.summary(item['id'],host,limits) if manager else None
            value['qualification_pending']=manager.pending(item['id']) if manager else None
            if value['qualification'] and not value['qualification']['stale']:
                value['fit']['speed']=value['qualification']['status']+' on this computer'
            profiles.append(value)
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
                if present and value.get('runtime_sha256',self.snapshot['runtime']['sha256'])!=self.snapshot['runtime']['sha256']:
                    value.update(state='needs_setup',error='Hardware backend changed. Verify and set up the selected runtime; existing loaded models keep their backend until unloaded.')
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
            write_json(self.root / ("model-" + entity + ".json"), data)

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
                state="verifying" if self.model(profile["id"])["state"] in {"in_cache", "ready"} else "downloading",
                total_bytes=profile["bytes"],
                downloaded_bytes=0,
                hash_verified=False,
                error=None,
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
                    paths.append(str(path))
                self._state(state="setting_up", model_path=paths[0], model_paths=paths, cache_hit=cached)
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
            deleted = 0
            for file in self.profile(entity)["files"]:
                with (self._lease_path(file)).open("a") as lease:
                    try:
                        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        fail("model_busy", "Another local service has loaded these weights.", 409)
                    path = self._artifact(file)
                    if path.is_file():
                        deleted += path.stat().st_size
                        path.unlink()
            self.models[entity] = {
                "profile_id": entity,
                "state": "not_downloaded",
                "hash_verified": False,
                "deleted_bytes": deleted,
            }
            write_json(self.root / ("model-" + entity + ".json"), self.models[entity])
            return self.model(entity)

    def _own_reservation(self):
        with self.lock:
            if not self.loaded:
                return {"memory_bytes": 0, "cpu_millicores": 0, "processes": 0}
            return {
                "memory_bytes": self.loaded["memory_bytes"],
                "cpu_millicores": self.loaded["threads"] * 1000 if self.loaded["state"] != "loaded" or any(s["busy"] for s in self.slots) else 0,
                "processes": 2,
            }

    def reservation(self):
        with self.lock:
            members=self._members() if not getattr(self,'model_owner',None) else [self]
            build=self.cuda_build.reservation() if getattr(self,'cuda_build',None) else {}
            cuda=self.official_cuda.reservation() if getattr(self,'official_cuda',None) else {}
            return {k:sum(r._own_reservation()[k] for r in members)+build.get(k,0)+cuda.get(k,0) for k in ('memory_bytes','cpu_millicores','processes')}

    def runtime(self):
        with self.lock:
            if self.model_owner:return self._runtime_view()
            members=self._members();views=[r._runtime_view() for r in members if r.bound_profile or r.loaded]
            primary=next((r for r in views if r['state']!='unloaded'),self._runtime_view())
            return {**primary,'reservation':self.reservation(),'models':views,'resident_limit':self.resident_limit(),'automatic_resident_limit':self.resident_limit(automatic=True),
                    'exit_confirmed':all(r.get('exit_confirmed',False) for r in views),
                    'embedding':self.embedding._runtime_view() if self.embedding else None}

    def _json(self, method, path, value=None, *, seconds=5):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=seconds)
        try:
            connection.request(method, path, None if value is None else json.dumps(value), self.headers)
            response = connection.getresponse()
            raw = response.read((1 << 20) + 1)
            if response.status != 200 or len(raw) > 1 << 20:
                raise ModelError("runtime_protocol_error")
            return json.loads(raw)
        finally:
            connection.close()

    def load(self, value, *, aborted=None, on_wait=None, queue_seconds=1800, on_admitted=None, on_resource_wait=None, qualification=None,configuration_owner=None):
        if getattr(self,'model_owner',None) is None and hasattr(self,'runtimes') and isinstance(value,dict):
            runtime=self.runtime_for(value.get('profile_id'))
            if runtime is not self:return runtime.load(value,aborted=aborted,on_wait=on_wait,queue_seconds=queue_seconds,on_admitted=on_admitted,on_resource_wait=on_resource_wait,qualification=qualification,configuration_owner=configuration_owner)
        deadline = time.monotonic() + queue_seconds
        last_reason = None
        notified = False
        while True:
            if self.stopping.is_set() or (aborted and aborted()):
                raise ModelError('model_load_aborted')
            if time.monotonic() >= deadline:
                fail('model_queue_timeout', 'Timed out waiting for the active model. Review running tasks.', 409)
            if self.request_lock.acquire(timeout=.05):
                try:
                    return self._load(value, aborted=aborted, on_admitted=on_admitted, qualification=qualification,configuration_owner=configuration_owner)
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
                    if exc.code not in {'model_busy', 'resource_wait'}:
                        raise
                    if on_resource_wait and exc.public_message != last_reason:
                        on_resource_wait(exc.public_message); last_reason = exc.public_message
                finally:
                    self.request_lock.release()
            if on_wait and not notified:
                on_wait(); notified = True
            self.stopping.wait(.05)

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

    def _load(self, value, *, aborted=None, on_admitted=None, qualification=None,configuration_owner=None):
        self.service.local_python._mutation()
        build=getattr(self.owner,'cuda_build',None)
        from threading import current_thread
        if build and not build.state.get('end_confirmed') and current_thread() is not build.thread:self._resource_wait('CUDA runtime build or probe')
        if not isinstance(value, dict) or set(value) - {"profile_id", "idle_seconds", "configuration"}:
            fail("invalid_schema", "Choose a model and idle timeout.")
        profile = self.profile(value.get("profile_id"))
        if profile.get('deleted'):fail('model_deleted','This imported model was removed. Choose another model.',409)
        if profile.get('compatibility_unknown'):fail('model_estimate_unavailable','This GGUF does not provide enough memory geometry for admission. Its compatibility has not been established.',409)
        config=value.get('configuration')
        if config is not None:
            from .chat_settings import checked_configuration
            config=checked_configuration(config,profile)
        idle = value.get("idle_seconds", 300)
        if type(idle) is not int or not 1 <= idle <= 3600:
            fail("invalid_schema", "Idle timeout must be 1–3600 seconds.")
        with self.service.local_python.lock, self.lock:
            self._qualification_wait(profile['id'],qualification)
            if self.loaded:
                different_configuration=config is not None and self.loaded.get('configuration',{'context_tokens':self.loaded['context_tokens'],'run_on':'cpu' if self.loaded.get('backend')=='CPU' else 'auto','gpu_layers':-1})!=config
                if self.loaded['profile_id']!=profile['id'] or different_configuration:
                    # No Store access or runtime aggregation under pin_lock: the
                    # Agent maintenance owner acquires Store before this lock.
                    with self.owner.pin_lock:
                        pinned=self.owner.pinned(profile['id'])
                        if configuration_owner is not None:
                            pinned=any(k!=configuration_owner and p['profile_id']==profile['id'] for k,p in self.owner.pins.items()) or profile['id'] in getattr(getattr(self.owner,'qualifications',None),'active',{})
                        if different_configuration and (any(s['busy'] for s in self.slots) or pinned):
                            fail('model_configuration_busy','An Agent or another conversation is using this model. Wait before switching its context or backend.',409)
                        if any(s['busy'] for s in self.slots):fail('model_busy','An active model request must finish before reloading.',409)
                        if not self._unload()['exit_confirmed']:fail('model_end_unproven','The previous model has not confirmed exit. Its memory remains reserved.',409)
                else:
                    if self.loaded['state']!='loaded':
                        if isinstance(self.server,RecoveredProcess):self._resource_wait('the previous model process to confirm END')
                        fail('model_end_unproven','The model process has not confirmed END. Its resources remain reserved.',409)
                    self.loaded['idle_seconds']=idle;self.loaded['last_used']=time.monotonic()
                    return self.runtime()
            self.refresh_backend(verify_cuda=True)
            data = self.model(profile["id"])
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
            context, slots = limits.get("model_context_tokens", 4096), limits.get("model_slots", 1)
            if profile["kind"]=="embedding":slots=1
            if not profile.get('layers'):
                from .model_facts import gguf
                try:
                    with self._artifact(profile['files'][0]).open('rb') as stream:metadata=gguf(stream,imported=True)
                    profile={**profile,'layers':metadata['facts'].get(metadata['architecture']+'.block_count')}
                except (OSError,ModelError):pass  # Unknown geometry means no partial GPU estimate.
            host=self.hardware_view()
            if self.snapshot['runtime'].get('backend')=='CUDA':
                from .gpu import selected_gpu
                cuda_device=selected_gpu(host,limits.get('gpu_device',-1))
                if cuda_device and cuda_device.get('vendor')=='NVIDIA' and cuda_device.get('driver',{}).get('loaded') and cuda_device.get('cuda',{}).get('driver_max_version'):
                    cuda_device.update(backend='CUDA',available=True)
            force_cpu=limits['gpu_use']=='off' or getattr(self.owner,'official_cuda',None) and self.owner.official_cuda.selection['backend']=='CPU'
            fit = estimate(profile, host, context, slots,'off' if force_cpu else limits.get("gpu_use","auto"),limits.get("gpu_device",-1))
            from .gpu import selected_gpu,offload_plan,runtime_environment
            gpu=selected_gpu(host,limits.get('gpu_device',-1))
            if limits.get('gpu_device',-1)>=0 and gpu is None and limits['gpu_use']!='off':fail('gpu_device_unavailable','The selected GPU is not present. Rescan hardware and choose Auto or another GPU in Resources.',409)
            if gpu and self.snapshot['runtime'].get('backend')=='CUDA':gpu={**gpu,'backend':'CUDA'}
            held=sum(r.loaded.get('vram_bytes',0) for r in self.owner._members() if r.loaded and r.loaded.get('gpu_device_id')==(gpu or {}).get('id'))
            plan=offload_plan(profile,fit,gpu,limits['gpu_use'],limits['gpu_layers'],held)
            if force_cpu or self.snapshot['runtime'].get('backend')=='CPU':
                plan=offload_plan(profile,fit,None,'off',0,0);plan['reason']=getattr(self.owner,'backend_reason','CPU runtime selected.')
            if not force_cpu and limits['gpu_use']=='on' and plan['layers']==0 and not (getattr(self.owner,'official_cuda',None) and self.owner.official_cuda.rejected(host)):
                if gpu and gpu.get('available') and held:self._resource_wait('GPU memory')
                fail('gpu_unavailable',plan['reason']+' Choose GPU Off to use CPU, or repair GPU software in Setup.',409)
            memory=plan['ram_bytes']
            threads = min(limits['model_cpu_threads']//self.owner.resident_limit(),max(1,(limits['cpu_millicores']-1000)//(1000*self.owner.resident_limit())))
            threads=max(1,threads)
            if fit['capacity']['status']=="Won't fit on this computer":
                fail('model_capacity','This model will not fit this computer after the OS memory reserve.',409)
            usage=self.service.local_python.usage();native=self.service.native_models.reservation();host=self.service.host.resources()['usage']
            other_memory=usage['memory_bytes']+native['memory_bytes']+host['committed_memory_bytes']
            self._make_room(memory,other_memory,limits)
            from .personal_admission import check
            check(self.service,{'memory_bytes':memory,'cpu_millicores':threads*1000,'processes':2})
            layers=plan['layers']
            server_environment=runtime_environment(gpu if layers else None)
            if self.snapshot['runtime'].get('official_cuda'):server_environment['LD_LIBRARY_PATH']=str(Path(data['runtime_path']).parent)+(os.pathsep+server_environment['LD_LIBRARY_PATH'] if server_environment.get('LD_LIBRARY_PATH') else '')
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
            if profile["kind"] == "embedding":
                command += ["--embedding", "--pooling", "last"]
            started = time.monotonic()
            runtime_spec=deepcopy(self.snapshot['runtime'])
            self.server = OwnedProcess(self.root / ("process-" + new_id()), command, timeout=86400,environment=server_environment)
            self.loaded = {
                "state": "loading",
                "profile_id": profile["id"],
                "process_identity": self.server.identity,
                "memory_bytes": memory,
                "vram_bytes":plan['vram_bytes'],'gpu_device_id':plan['device_id'],'gpu_plan':plan,
                'backend':plan['backend'],'runtime_sha256':self.snapshot['runtime']['sha256'],
                'runtime_variant':self.snapshot['runtime'].get('cuda_version'),
                'backend_fallback':deepcopy(self.owner.official_cuda.selection['failures']) if getattr(self.owner,'official_cuda',None) else [],
                'driver_version':(gpu or {}).get('driver',{}).get('version'),
                "threads": threads,
                "context_tokens": context,
                "configuration":config or {"context_tokens":context,"run_on":"cpu" if limits["gpu_use"]=="off" else "auto","gpu_layers":limits["gpu_layers"]},
                "idle_seconds": idle,
                "last_used": started,
                "model_revision": profile["revision"],
                "runtime_release": self.snapshot["runtime"]["release"],
                **({"qualification_id":qualification} if qualification else {}),
                "exit_confirmed": False,
            }
            self.slots = [{"namespace": None, "busy": False} for _ in range(slots)]
            self.maintenance.set()
            self._checkpoint()
        try:
            deadline = started + 180
            while time.monotonic() < deadline:
                if aborted and aborted():
                    raise ModelError("model_load_aborted")
                if self.server.process.poll() is not None:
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
            with self.lock:
                self.loaded.update(state="loaded", load_seconds=time.monotonic() - started, last_used=time.monotonic())
                self._checkpoint()
                return self.runtime()
        except (OSError, ValueError, http.client.HTTPException, ModelError) as exc:
            gpu_failure=bool(layers and getattr(exc,'code',None) in {'model_process_exited','model_start_timeout','gpu_offload_refused'})
            with self.lock:
                self._unload()
                if gpu_failure:self.last_runtime.update(error=plan['backend']+' initialization failed: '+str(exc),error_code='gpu_initialization_failed',failed_backend=plan['backend'],failed_runtime=runtime_spec)
            if gpu_failure:fail('gpu_initialization_failed',plan['backend']+' initialization failed: '+str(exc)+'. A prepared fallback can be tried only after confirmed process exit.',409)
            raise

    def _unload(self):
        ended = self.server.close() if self.server else True
        previous=self.loaded or self.last_runtime
        self.last_runtime = {"state": "unloaded" if ended else "unknown", "exit_confirmed": ended,
                             'profile_id':previous.get('profile_id') or self.bound_profile,
                             'process_identity':previous.get('process_identity'),
                             **({'qualification_id':previous['qualification_id']} if previous.get('qualification_id') else {})}
        if ended:
            self._recover_generation_ends(previous.get("process_identity"))
            for lease in getattr(self, "leases", []):
                lease.close()
            self.server = self.loaded = None
            self.slots = []
        elif self.loaded:
            self.loaded["state"] = "unknown"
        self._checkpoint()
        return self._runtime_view()

    def unload(self):
        self.service.local_python._mutation()
        members=self._members() if self.model_owner is None else [self]
        with self.lock:
            if any(any(s['busy'] for s in r.slots) or r.loaded and self.owner.pinned(r.loaded['profile_id']) for r in members):
                fail('model_busy','Cancel or finish active Agents and generations first.',409)
        for runtime in members:
            with runtime.request_lock,self.lock:
                if any(s['busy'] for s in runtime.slots) or runtime.loaded and self.owner.pinned(runtime.loaded['profile_id']):
                    fail('model_busy','An Agent or generation is using this model.',409)
                runtime._unload()
        return self.runtime()

    def _idle(self):
        while not self.stopping.is_set():
            self.maintenance.wait(.25 if self.loaded else None);self.maintenance.clear()
            if self.stopping.is_set():break
            self.maintenance_polls+=1
            with self.lock:
                if self.loaded and self.loaded['state']=='unknown' and isinstance(self.server,RecoveredProcess) and self.server.ended():
                    self._unload()  # Positive supervisor END, never a restart/EOF assumption.
                if (
                    self.loaded
                    and self.loaded['state']=='loaded'
                    and not self.owner.pinned(self.loaded['profile_id'])
                    and not any(s["busy"] for s in self.slots)
                    and time.monotonic() - self.loaded["last_used"] >= self.loaded["idle_seconds"]
                ):
                    self._unload()

    def generation(self, entity):
        with self.lock:
            if entity not in self.generations:
                for runtime in self._members():
                    if runtime is not self and entity in runtime.generations:return runtime.generation(entity)
                fail("missing_entity", "Generation not found.", 404)
            value=deepcopy(self.generations[entity])
            if value['state']=='queued':
                queue=sorted((g for g in self.generations.values() if g['state']=='queued'),key=lambda g:(g['created_at'],g['id']))
                value.update(queue_position=next(i+1 for i,g in enumerate(queue) if g['id']==entity),starts_automatically=True,
                             queue_reason=self._queue_reason(value.get('queue_resource','a model slot')))
            return value

    def _generation(self, entity, **changes):
        with self.lock:
            self.generations[entity].update(changes)
            write_json(self.root / ("generation-" + entity + ".json"), self.generations[entity])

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
            who=(' Used by '+', '.join(sorted(occupants))+'.') if occupants else ' Other apps or running tasks must release it.'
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

    def generate_value(self,value):
        if not isinstance(value,dict) or set(value)-{'profile_id','prompt','schema','thinking','max_tokens','run_on','gpu_layers','confirm_reload'} or 'prompt' not in value:
            fail('invalid_schema','Provide a prompt, optional object schema, thinking on/off and chat profile.')
        prompt=value['prompt']
        if not isinstance(prompt,str) or not 1<=len(prompt.encode())<=8192:
            fail('invalid_prompt','Use a prompt of at most 8 KB.')
        entity=value.get('profile_id')
        if entity is None:
            candidates=[p for p in self.owner.selected if self.profile(p)['kind']=='chat' and self.model(p)['state']=='ready']
            if not candidates:fail('model_profile_required','Choose a ready chat profile. No model is downloaded automatically.',409)
            entity=candidates[0]
        if self.profile(entity)['kind']!='chat':fail('model_kind_invalid','Use a chat profile, not an embedding model.')
        thinking=value.get('thinking','off')
        if thinking not in ('on','off'):fail('invalid_thinking','Choose thinking on or off.')
        maximum=value.get('max_tokens',512)
        if type(maximum) is not int or not 1<=maximum<=8192:fail('invalid_tokens','Choose 1–8192 output tokens.')
        payload={'profile_id':entity,'session_id':'generate-'+new_id(),'messages':[{'role':'user','content':prompt}],
                 'tools':[],'max_tokens':maximum,'cache':False,'thinking':thinking}
        if 'schema' in value:
            try:payload['schema']=deepcopy(output_schema(value['schema']))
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

    def chat(self, value, *, queue_seconds=1800, request_label=None, on_accepted=None, guard=None, qualification=None, options=None, prepare_messages=None, configuration=None,configuration_owner=None):
        self.service.local_python._mutation()
        if self.model_owner is None and isinstance(value,dict):
            runtime=self.runtime_for(value.get('profile_id'))
            if runtime is not self:return runtime.chat(value,queue_seconds=queue_seconds,request_label=request_label,on_accepted=on_accepted,guard=guard,qualification=qualification,options=options,prepare_messages=prepare_messages,configuration=configuration,configuration_owner=configuration_owner)
        keys = {"profile_id", "session_id", "messages", "tools", "max_tokens", "cache"}
        if not isinstance(value, dict) or not keys<=set(value) or set(value)-keys-{"schema","thinking"}:
            fail("invalid_schema", "Provide model, session, messages, tools, token limit and cache preference.")
        session, messages, maximum = value["session_id"], value["messages"], value["max_tokens"]
        if (
            not isinstance(session, str)
            or not 1 <= len(session.encode()) <= 128
            or not isinstance(messages, list)
            or not 1 <= len(messages) <= 128
            or len(json.dumps(messages).encode()) > 131072
            or type(maximum) is not int
            or not 1 <= maximum <= 8192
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
        checked_tools(value["tools"])
        if value.get('thinking','off') not in ('on','off'):fail('invalid_thinking','Choose thinking on or off.')
        if 'schema' in value:
            if value['tools']:fail('schema_with_tools','Use structured output for the final response after tool calls.')
            try:output_schema(value['schema'])
            except ModelError:fail('output_schema_unsupported','Use a bounded JSON object schema with additionalProperties false.')
        profile = self.profile(value["profile_id"])
        if profile["kind"] != "chat":
            fail("model_kind_invalid", "Use a text-generation model for chat.")
        value=deepcopy(value)
        value['_options']=completion_options(options,value['tools'])
        if prepare_messages is not None:value['_prepare_messages']=prepare_messages
        if configuration is not None:
            from .chat_settings import checked_configuration
            value['_configuration']=checked_configuration(configuration,profile)
            value['_configuration_owner']=configuration_owner
        return self._accept(value,queue_seconds,request_label,on_accepted,guard,qualification)

    def _accept(self,value,queue_seconds,request_label,on_accepted,guard,qualification,*,embedding=False):
        profile=self.profile(value["profile_id"])
        entity = new_id()
        with self.lock:
            pending=sum(not g.get('request_end_confirmed',False) for runtime in self.owner._members() for g in runtime.generations.values())
            if pending>=128:fail('queue_full','The native model queue is full. Wait for accepted requests to confirm END.',429)
            self.generations[entity] = {
                'id': entity, 'profile_id': profile['id'], 'state': 'queued',
                'queue_reason': 'Waiting for a model slot. Starts automatically.',
                'queue_resource': 'a model slot', 'queue_timeout_seconds':queue_seconds,
                'request_label':request_label or 'Model preview',
                'text': '', 'reasoning': '', 'tool_calls': [], 'error': None,
                'request_end_confirmed': False, 'process_exit_confirmed': False,
                'created_at': time.time(), 'input_tokens': 0, 'output_tokens': 0,
                'kind':'embedding' if embedding else 'chat','native_dispatch_started':False,'usage_confirmed':False,'thinking':value.get('thinking','off'),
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
                raise
            thread = Thread(target=self._queued_chat, args=(entity, deepcopy(value), qualification, embedding), daemon=True)
            self.threads[entity] = thread
            try:thread.start()
            except RuntimeError:
                self.cancels[entity].set();self.guards.pop(entity,None);self.threads.pop(entity,None)
                self._generation(entity,state='failed',request_end_confirmed=True,error_code='request_thread_unavailable',error='The model request could not start.')
                raise
            return self.generation(entity)

    def _queued_chat(self, entity, value, qualification=None, embedding=False):
        cancel = self.cancels[entity]
        deadline = time.monotonic() + getattr(self,'generations',{}).get(entity,{}).get('queue_timeout_seconds',1800)
        admitted = False
        try:
            while not admitted:
                if cancel.is_set() or self.stopping.is_set():
                    raise ModelError('model_load_aborted')
                if time.monotonic() >= deadline:
                    raise ModelError('model_queue_timeout')
                if not self.request_lock.acquire(timeout=.05):
                    continue
                try:
                    if self.guards.get(entity):self.guards[entity]()
                    if cancel.is_set() or self.stopping.is_set():raise ModelError('model_load_aborted')
                    if not self.loaded or self.loaded['profile_id'] != value['profile_id'] or value.get('_configuration') is not None:
                        self.load({'profile_id': value['profile_id'],**({'configuration':value['_configuration']} if '_configuration' in value else {})}, aborted=cancel.is_set,configuration_owner=value.get('_configuration_owner'), queue_seconds=max(.1,deadline-time.monotonic()),on_admitted=lambda:self._generation(entity,state='loading',queue_reason=None),qualification=qualification)
                    with self.service.local_python.lock, self.lock:
                        if self.guards.get(entity):self.guards[entity]()
                        self._qualification_wait(value['profile_id'],qualification)
                        if cancel.is_set():raise ModelError('model_load_aborted')
                        available = [i for i, slot in enumerate(self.slots) if not slot['busy']]
                        if available:
                            self._admit_request()
                            namespace = hashlib.sha256((str(self.service.store.installation_id)+'\0'+str(self.service.store.owner_id)+'\0'+value['session_id']).encode()).hexdigest()
                            slot = next((i for i in available if self.slots[i]['namespace'] == namespace), available[0])
                            self.slots[slot]['busy'] = True
                            self._generation(entity, state='generating', queue_reason=None, slot=slot,
                                process_identity=self.loaded['process_identity'], owner_session_digest=namespace,
                                cache_erased=False, ttft_seconds=None, threads=self.loaded['threads'],
                                metal=self.loaded['metal'], offloaded_layers=self.loaded['offloaded_layers'],backend=self.loaded.get('backend'),runtime_variant=self.loaded.get('runtime_variant'),backend_fallback=deepcopy(self.loaded.get('backend_fallback',[])),gpu_plan=deepcopy(self.loaded.get('gpu_plan')),gpu_memory=self.loaded.get('gpu_memory'),gpu_verified=self.loaded.get('gpu_verified'),
                                gpu_observation=self.loaded.get('gpu_observation','Unverified'),
                                load_seconds=self.loaded['load_seconds'])
                            admitted = True
                except PythonFailure as exc:
                    if exc.code not in {'resource_wait', 'model_busy'}:
                        raise
                    self._generation(entity, state='queued', queue_reason=exc.public_message, queue_resource=getattr(exc,'queue_resource','a model slot'))
                finally:
                    self.request_lock.release()
                if not admitted:
                    cancel.wait(.05)
            if embedding:self._embedding(entity,value)
            else:self._chat(entity, value)
        except (PythonFailure, ModelError, OSError, ValueError) as exc:
            self._generation(entity, state='cancelled' if cancel.is_set() or self.stopping.is_set() else 'failed',
                error=None if cancel.is_set() else getattr(exc, 'public_message', str(exc)),
                error_code=None if cancel.is_set() else getattr(exc,'code','native_request_failed'),
                request_end_confirmed=not admitted, queue_reason=None)
            if not admitted:self.guards.pop(entity,None)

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
        slot_before={'id':slot,'busy':self.slots[slot]['busy'],'namespace_bound':self.slots[slot].get('namespace') is not None,'process_identity':self.loaded.get('process_identity')}
        try:
            options=value.get("_options",{})
            if self.guards.get(entity):self.guards[entity]()
            if value.get('_prepare_messages'):value['messages']=value['_prepare_messages'](self,value)
            rendered_prompt=render_prompt(self,value)
            if options.get("check_context") and count_prompt(self,value)+value["max_tokens"]>self.loaded["context_tokens"]:
                fail("context_length_exceeded","The prompt and requested output exceed the current model context. Shorten the messages or output allowance, or change Resources and reload the model.",400)
            if not value["cache"] or self.slots[slot]["namespace"] != record["owner_session_digest"]:
                self._erase(slot)
                self._generation(entity, cache_erased=True)
            remaining = 180
            conn = BoundedConnection(self.port, timeout=remaining, seconds=remaining)
            monitor = InterruptWait(conn, cancel.is_set)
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
            self._generation(entity,native_request_options={k:payload[k] for k in ('temperature','top_p','top_k','min_p','repeat_penalty','presence_penalty','frequency_penalty','seed','stop') if k in payload})
            with self.service.local_python.lock:
                if self.guards.get(entity):self.guards[entity]()
                if cancel.is_set():raise ModelError('inference_cancelled')
                self._generation(entity,native_dispatch_started=True)
            conn.request("POST", "/v1/chat/completions", json.dumps(payload), self.headers)
            response = conn.getresponse()
            if response.status != 200 or not response.getheader("Content-Type", "").startswith("text/event-stream"):
                raise ModelError("native_chat_refused")
            text = reasoning = ""
            calls = {}
            total = 0
            usage = timings = {}
            finish_reason = None
            ttft = None
            while True:
                monitor.check()
                line = response.readline(65537)
                total += len(line)
                if not line or len(line) > 65536 or total > 1 << 20:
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
                try:part=loads(line[6:],max_bytes=65536)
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
                peak = self.server.status().get("memory_bytes", 0)
                self._generation(entity, text=text, reasoning=reasoning, memory_bytes=peak)
            raw_calls=deepcopy(list(calls.values()))
            known=(isinstance(usage,dict) and type(usage.get('prompt_tokens')) is int and usage['prompt_tokens']>=0
                   and type(usage.get('completion_tokens')) is int and usage['completion_tokens']>=0
                   and usage['prompt_tokens']+usage['completion_tokens']>0)
            self._generation(entity,input_tokens=usage.get('prompt_tokens',0),output_tokens=usage.get('completion_tokens',0),
                usage_confirmed=known,finish_reason=finish_reason,ttft_seconds=ttft,
                cache_tokens=timings.get('cache_n',usage.get('prompt_tokens_details',{}).get('cached_tokens',0)),
                tokens_per_second=timings.get('predicted_per_second',0),timings=timings)
            if finish_reason not in {'stop','tool_calls'} and not (finish_reason=='length' and options.get('allow_length') and 'schema' not in value):raise ModelError('model_output_limit')
            if 'schema' in value:self._generation(entity,result=validated_output(text,value['schema']))
            parsed = []
            for call in calls.values():
                try:
                    call["arguments"] = loads(call["arguments"].encode(),max_bytes=65536)
                except (PersonalError, ValueError, RecursionError):
                    fail("tool_arguments_invalid", "Native tool arguments were not valid JSON.")
                parsed.append(validate_call(value["tools"], call))
            if finish_reason=='tool_calls' and not parsed:raise ModelError('native_tool_calls_missing')
            if options.get('tool_choice')=='none' and parsed or options.get('tool_choice')=='required' and not parsed:
                raise ModelError('tool_choice_not_honored')
            if 'parallel_tool_calls' in options and not options['parallel_tool_calls'] and len(parsed)>1:raise ModelError('parallel_tools_not_honored')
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
            state = "cancelled" if cancel.is_set() else "failed"
            if not cancel.is_set():
                diagnostic={'raw_response':{'text':text,'reasoning':reasoning,'finish_reason':finish_reason,
                            'tool_calls':raw_calls if raw_calls is not None else deepcopy(list(calls.values())),'usage':usage},'slot_id':slot,'slot_before':slot_before,'last_chunk':last_chunk,'raw_line':last_line}
                if rendered_prompt is not None:diagnostic['rendered_prompt']=rendered_prompt
                else:diagnostic['prompt_error']='Prompt render did not complete before dispatch; no final response was accepted.'
                try:diagnostic['slot_state']=self._json('GET','/slots')
                except (OSError,ValueError,ModelError,http.client.HTTPException) as error:
                    diagnostic['slot_error']=type(error).__name__
                self._generation(entity,diagnostic=diagnostic)
            self._generation(
                entity,
                error_code=None if cancel.is_set() else getattr(exc, "code", "native_inference_failed"),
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
                if end:
                    try:
                        if state != "succeeded" or not value["cache"]:
                            self._erase(slot)
                        else:
                            self.slots[slot]["namespace"] = record["owner_session_digest"]
                    except (OSError, ValueError, http.client.HTTPException, ModelError):
                        end = False
                if end:
                    self.slots[slot]["busy"] = False
                    if self.loaded:
                        self.loaded["last_used"] = time.monotonic()
                else:
                    state = "unknown"
                if end and cancel.is_set():state = "cancelled"
                self._generation(
                    entity, state=state, request_end_confirmed=end, elapsed_seconds=time.monotonic() - started,ended_at=time.time() if end else None
                )
                self.guards.pop(entity,None)

    def embed_async(self,value,*,queue_seconds=1800,request_label=None,on_accepted=None,guard=None):
        self.service.local_python._mutation()
        if self.model_owner is None:
            return self.runtime_for(value.get('profile_id')).embed_async(value,queue_seconds=queue_seconds,
                request_label=request_label,on_accepted=on_accepted,guard=guard)
        if not isinstance(value,dict) or set(value)!={'profile_id','texts'}:fail('invalid_schema','Choose an embedding profile and bounded texts.')
        profile=self.profile(value['profile_id']);texts=value['texts']
        if (profile['kind']!='embedding' or not isinstance(texts,list) or not 1<=len(texts)<=16
            or any(not isinstance(t,str) or not 0<len(t.encode())<=8192 for t in texts)):
            fail('invalid_schema','Use1–16 texts of at most8KiB with an embedding profile.')
        internal={**deepcopy(value),'session_id':'embedding-'+new_id(),'cache':False}
        return self._accept(internal,queue_seconds,request_label or 'Embedding request',on_accepted,guard,None,embedding=True)

    def _embedding(self,entity,value):
        cancel=self.cancels[entity];record=self.generation(entity);slot=record['slot'];started=time.monotonic()
        conn=monitor=response=None;state='failed'
        try:
            self._erase(slot)
            conn=BoundedConnection(self.port,timeout=60,seconds=60);monitor=InterruptWait(conn,cancel.is_set);monitor.thread.start()
            with self.service.local_python.lock:
                if self.guards.get(entity):self.guards[entity]()
                if cancel.is_set():raise ModelError('inference_cancelled')
                self._generation(entity,native_dispatch_started=True)
            conn.request('POST','/v1/embeddings',json.dumps({'input':value['texts'],'encoding_format':'float'}),self.headers)
            response=conn.getresponse()
            if response.status!=200 or not response.getheader('Content-Type','').startswith('application/json'):raise ModelError('native_embedding_refused')
            raw=response.read((1<<20)+1);monitor.check()
            if len(raw)>1<<20:raise ModelError('embedding_protocol_error')
            result=json.loads(raw)
            if not isinstance(result,dict):raise ModelError('embedding_protocol_error')
            rows=result.get('data',[])
            if (not isinstance(rows,list) or len(rows)!=len(value['texts']) or any(type(r) is not dict for r in rows)
                or sorted(r.get('index',-1) for r in rows)!=list(range(len(rows)))):raise ModelError('embedding_protocol_error')
            vectors=[r.get('embedding') for r in sorted(rows,key=lambda r:r['index'])]
            if any(not isinstance(v,list) or len(v)!=1024 or any(type(x) not in (int,float) or not math.isfinite(x) for x in v) for v in vectors):
                raise ModelError('embedding_protocol_error')
            u=result.get('usage',{})
            if not isinstance(u,dict):u={}
            known=(isinstance(u,dict) and type(u.get('prompt_tokens')) is int and u['prompt_tokens']>0
                and type(u.get('total_tokens')) is int and u['total_tokens']==u['prompt_tokens'])
            self._generation(entity,vectors=vectors,input_tokens=u.get('prompt_tokens',0),output_tokens=0,
                usage_confirmed=known,memory_bytes=self.server.status().get('memory_bytes',0),cache=False)
            state='succeeded'
        except (OSError,ValueError,KeyError,TypeError,http.client.HTTPException,ModelError,PythonFailure) as exc:
            state='cancelled' if cancel.is_set() else 'failed'
            self._generation(entity,error_code=None if cancel.is_set() else getattr(exc,'code','embedding_failed'),
                error=None if cancel.is_set() else getattr(exc,'public_message','The embedding request did not complete with valid finite1024-dimensional vectors.'))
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
                if not end:end=bool(self._unload()['exit_confirmed'])
                elif self.loaded:
                    self.slots[slot]['busy']=False;self.loaded['last_used']=time.monotonic()
                if not end:state='unknown'
                elif cancel.is_set():state='cancelled'
                self._generation(entity,state=state,request_end_confirmed=end,elapsed_seconds=time.monotonic()-started,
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
        if current["state"] not in TERMINAL:
            self.cancels[entity].set()
            self._generation(entity, state="cancelling")
        return self.generation(entity)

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
        for event in self.cancels.values():
            event.set()
        for thread in [self.download_thread, *self.threads.values(), self.watcher]:
            if thread:
                thread.join(timeout=6)
        with self.lock:
            result = self._unload()
        if self.model_owner is None and getattr(self,'qualifications',None):self.qualifications.reconcile()
        if not result["exit_confirmed"] or any(t.is_alive() for t in self.threads.values()):
            raise RuntimeError("Local model shutdown END is unknown")
