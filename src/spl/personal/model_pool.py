"""Subordinate native runtimes, all fenced by Personal's existing owner lock."""
from copy import deepcopy
from pathlib import Path
import json,time
import psutil
from .local_python.environment import write_json
from .local_python.service import PythonFailure

class RecoveredProcess:
    """Cleanup-only handle. Never spawn, replay, or signal an unbound PID."""
    def __init__(self,directory,identity):
        self.directory,self.identity=Path(directory),identity
    def status(self):
        path=self.directory/'status.json'
        return json.loads(path.read_text()) if path.is_file() else {'exit_confirmed':False}
    def ended(self):
        if not self.status().get('exit_confirmed'):return False
        try:
            p=psutil.Process(self.identity['pid'])
            return p.create_time()!=self.identity['started_at'] or p.status()==psutil.STATUS_ZOMBIE
        except psutil.NoSuchProcess:return True
    def close(self):
        if not self.directory.is_dir():return False
        (self.directory/'cancel').touch()
        deadline=time.monotonic()+4
        while time.monotonic()<deadline:
            if self.ended():return True
            time.sleep(.025)
        return False

class ModelPool:
    @property
    def owner(self):return getattr(self,'model_owner',None) or self

    def _members(self):
        root=self.owner
        values=[root,*getattr(root,'runtimes',{}).values(),getattr(root,'embedding',None)]
        return list({id(v):v for v in values if v is not None}.values())

    def runtime_for(self,entity):
        root=self.owner;profile=root.profile(entity)
        with root.lock:
            if entity in root.runtimes:return root.runtimes[entity]
            if profile['kind']=='embedding' and root.embedding.bound_profile in (None,entity):runtime=root.embedding
            elif root.bound_profile in (None,entity):runtime=root
            else:
                runtime=type(root)(root.service,model_owner=root,runtime_key=entity)
            runtime.bound_profile=entity;root.runtimes[entity]=runtime
            return runtime

    def set_pin(self,run):
        root=self.owner
        with root.pin_lock:
            from .agents import TERMINAL
            if run['state'] not in TERMINAL or not run.get('end_confirmed') and run.get('active'):
                root.pins[run['id']]={'profile_id':run['model_profile'],'name':run['name'],'state':run['state']}
            else:root.pins.pop(run['id'],None)

    def pinned(self,profile):
        root=self.owner
        with root.pin_lock:return any(p['profile_id']==profile for p in root.pins.values()) or profile in getattr(getattr(root,'qualifications',None),'active',{})

    def resident_limit(self,*,automatic=False):
        root=self.owner;limits=root.service.host.policy()['limits']
        if not automatic and limits.get('model_resident_limit',0):return limits['model_resident_limit']
        demands=sorted(root.selected_demands());total=count=0
        for demand in demands:
            if total+demand<=limits['memory_cap_bytes']:count+=1;total+=demand
        return max(1,min(8,count,limits['processes']//2,max(1,limits['cpu_millicores']//1000)))

    def _make_room(self,memory,other_memory,limits):
        root=self.owner
        while True:
            residents=[r for r in root._members() if r.loaded]
            available=root.service.host.resources()['inventory']['readings']['available_memory']['value']
            physical_pressure=available is not None and memory>available
            if not physical_pressure and len(residents)<root.resident_limit() and root.reservation()['memory_bytes']+memory+other_memory<=limits['memory_cap_bytes']:return
            candidates=sorted((r for r in residents if r is not self and r.loaded['state']=='loaded'
                and not root.pinned(r.loaded['profile_id']) and not any(s['busy'] for s in r.slots)),key=lambda r:r.loaded['last_used'])
            evicted=False
            for candidate in candidates:
                if not candidate.request_lock.acquire(blocking=False):continue
                try:
                    if not candidate._unload()['exit_confirmed']:
                        raise PythonFailure('model_end_unproven',409,'An idle model has not confirmed exit. Its resources remain reserved.')
                    evicted=True;break
                finally:candidate.request_lock.release()
            if not evicted:
                self._resource_wait('a resident model slot' if len(residents)>=root.resident_limit() else 'memory')

    def _runtime_view(self):
        return {'profile_id':self.bound_profile,**deepcopy(self.loaded or self.last_runtime),'reservation':self._own_reservation(),
                'slots':[{'id':i,'busy':s['busy'],'namespace_bound':s['namespace'] is not None} for i,s in enumerate(self.slots)]}

    def _checkpoint(self):
        value=deepcopy(self.loaded or self.last_runtime)
        if self.server:value['process_directory']=str(self.server.directory)
        write_json(self.root/'runtime.json',value)

    def _recover_generation_ends(self,identity=None):
        # Only records restored by this owner can lose a vanished request thread.
        # Dispatched work additionally needs the exact native process's positive END.
        for entity in list(getattr(self,'_recovered_generations',set())):
            g=self.generations[entity]
            undispatched=g.get('native_dispatch_started') is False
            if undispatched or identity is not None and g.get('process_identity')==identity:
                self._generation(entity,request_end_confirmed=True,ended_at=time.time(),
                                 process_exit_confirmed=not undispatched)
                self._recovered_generations.discard(entity)

    def _restore_runtime(self):
        path=self.root/'runtime.json'
        if not path.is_file():return
        saved=json.loads(path.read_text())
        if saved.get('exit_confirmed'):
            self.last_runtime=saved;self.bound_profile=saved.get('profile_id',self.bound_profile)
            self._recover_generation_ends(saved.get('process_identity'));return
        directory=Path(saved['process_directory'])
        if directory.parent!=self.root or not directory.name.startswith('process-') or directory.is_symlink():
            raise PythonFailure('model_owner_unknown',409,'The recorded model process is outside its owned runtime directory.')
        self.bound_profile=saved['profile_id'];self.server=RecoveredProcess(directory,saved['process_identity'])
        if self.server.ended():
            self._recover_generation_ends(saved['process_identity'])
            self.server=None;self.last_runtime={'state':'unloaded','profile_id':self.bound_profile,'exit_confirmed':True,'process_identity':saved['process_identity'],**({'qualification_id':saved['qualification_id']} if saved.get('qualification_id') else {})};self._checkpoint()
        else:
            self.loaded={**saved,'state':'unknown','exit_confirmed':False}
            self.slots=[{'busy':True,'namespace':None}]
