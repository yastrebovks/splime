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
        from .runtime_recovery import confirm_end,read_record
        self.identity=self.identity or read_record(self.directory/'identity.json')
        return confirm_end(self.directory,self.identity,clean_orphan=True)
    def _docker_end(self):
        journal=self.directory/'docker-ownership.json'
        return not journal.is_file() or bool(json.loads(journal.read_text()).get('end_confirmed'))
    def close(self,*,force=False):
        if not self.directory.is_dir():return False
        (self.directory/'cancel').touch()
        if force:(self.directory/'force-stop').touch()
        deadline=time.monotonic()+4
        while time.monotonic()<deadline:
            journal=self.directory/'docker-ownership.json'
            if journal.is_file():
                from .task_docker import cleanup,DockerSourceError
                try:cleanup(journal)
                except (OSError,ValueError,DockerSourceError):return False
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
            elif 'text.rerank' in profile.get('tasks',{}):runtime=type(root)(root.service,model_owner=root,runtime_key=entity)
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
                tools=run.get('pinned',{}).get('definition',run.get('definition',{})).get('tools',[])
                profiles={p for tool in tools for rule in tool.get('task_model_access',{}).get('tasks',{}).values() for p in rule['profiles']}
                hard=run['state']!='waiting_for_answer' and (run.get('active') or {}).get('kind')=='model'
                root.pins[run['id']]={'profile_id':run['model_profile'],'task_profiles':sorted(profiles),'name':run['name'],'state':run['state'],'hard':hard}
            else:root.pins.pop(run['id'],None)

    def pinned(self,profile):
        root=self.owner
        with root.pin_lock:return any(p['profile_id']==profile or profile in p.get('task_profiles',[]) for p in root.pins.values()) or profile in getattr(getattr(root,'qualifications',None),'active',{})

    def hard_pinned(self,profile):
        root=self.owner
        with root.pin_lock:return any(p['profile_id']==profile and p.get('hard',False) for p in root.pins.values()) or profile in getattr(getattr(root,'qualifications',None),'active',{})

    def holders(self,profile):
        root=self.owner;result=[]
        with root.pin_lock:
            for entity,pin in root.pins.items():
                if pin['profile_id']==profile or profile in pin.get('task_profiles',[]):
                    result.append({'kind':'agent','id':entity,'name':pin['name'],'state':pin['state'],
                        'hard':pin.get('hard',False),'url':'#agent-run/'+entity,
                        'message':'Used by Agent “'+pin['name']+'” — '+('waiting for your approval or answer' if pin['state']=='waiting_for_answer' else 'generating' if pin.get('hard') else 'between calls'),
                        'actions':['Open','Cancel run']})
        for runtime in root._members():
            for entity,g in tuple(runtime.generations.items()):
                if g.get('profile_id')==profile and g.get('state') in {'loading','generating','cancelling','unknown'} and not g.get('request_end_confirmed'):
                    result.append({'kind':'request','id':entity,'name':g.get('request_label','Model request'),
                        'state':g['state'],'hard':True,'url':g.get('source_url','#settings/resources'),'message':'Used by '+g.get('request_label','a model request')+' — '+g['state'],
                        'actions':['Open','Stop']})
        manager=getattr(root,'qualifications',None)
        qualification=getattr(manager,'active',{}).get(profile)
        if qualification:
            job=manager.jobs.get(qualification,{})
            result.append({'kind':'qualification','id':qualification,'name':'Model qualification','state':job.get('state','running'),
                           'hard':True,'url':'#library/models?model='+profile,'message':'Used by model qualification — waiting for confirmed END.',
                           'actions':['Open','Cancel qualification']})
        return result

    def _unload_blockers(self):
        """Actual ownership, not merely a remembered or queued profile."""
        if not self.loaded:return []
        reasons=[]
        if self.loaded.get('state')!='loaded':reasons.append('The model process must confirm END.')
        if any(s['busy'] for s in self.slots):reasons.append('A model request still owns a slot.')
        if self.owner.hard_pinned(self.loaded['profile_id']):reasons.append('An active Agent or qualification holds this model.')
        if any(g.get('state') in {'loading','generating','cancelling','unknown'} and not g.get('request_end_confirmed')
               for g in self.generations.values()):reasons.append('Accepted model work has not confirmed END.')
        return reasons

    def _queue_rows(self):
        # A projection of accepted work, not a second reservation ledger. A
        # large oldest request gets the next opportunity before later small
        # requests can repeatedly consume its prospective memory.
        native=[{'id':entity,**g} for r in self.owner._members() for entity,g in tuple(r.generations.items())
                if g.get('state')=='queued' and not g.get('request_end_confirmed')]
        tasks=getattr(self.service,'task_models',None)
        return sorted([*native,*getattr(tasks,'_queue_projection',())],
                      key=lambda g:(g.get('queue_order_at',g.get('created_at',0)),g['id']))

    def _queue_turn(self,entity=None):
        rows=self._queue_rows()
        return not rows or rows[0]['id']==entity

    def _wake_resources(self):
        event=getattr(self.owner,'resource_changed',None)
        if event:event.set()

    def resident_limit(self,*,automatic=False):
        root=self.owner;limits=root.service.host.policy()['limits']
        if not automatic and limits.get('model_resident_limit',0):return limits['model_resident_limit']
        demands=sorted(root.selected_demands());total=count=0
        for demand in demands:
            if total+demand<=limits['memory_cap_bytes']:count+=1;total+=demand
        return max(1,min(8,count,limits['processes']//2,max(1,limits['cpu_millicores']//1000)))

    def _make_room(self,memory,other_memory,limits,*,evict_self=False,physical_required=None):
        root=self.owner
        physical_required=memory if physical_required is None else physical_required
        while True:
            residents=[r for r in root._members() if r.loaded]
            tasks=getattr(root.service,'task_models',None)
            task_count=sum(1 for entity,hold in tasks.holds.items() if hold.get('memory_bytes') and not hold.get('resident_auxiliary') and (tasks.status(entity)['engine']!='llama.cpp' or tasks.status(entity)['placement']=='docker')) if tasks else 0
            resident_count=len(residents)+task_count
            available=root.service.host.resources()['inventory']['readings']['available_memory']['value']
            physical_pressure=available is not None and physical_required>available
            if not physical_pressure and resident_count<root.resident_limit() and root.reservation()['memory_bytes']+memory+other_memory<=limits['memory_cap_bytes']:return
            candidates=sorted((r for r in residents if (evict_self or r is not self) and not r._unload_blockers()),
                              key=lambda r:(root.pinned(r.loaded['profile_id']),r.loaded['last_used'],r.loaded.get('load_seconds',0)))
            evicted=False
            for candidate in candidates:
                if not candidate.request_lock.acquire(blocking=False):continue
                try:
                    if candidate._unload_blockers():continue
                    candidate._unload_cause={'reason':'resource_reclamation','initiator':{'kind':'model','profile_id':self.bound_profile}}
                    if not candidate._unload()['exit_confirmed']:
                        self._resource_wait('an idle model process to confirm END; its memory remains reserved')
                    evicted=True;break
                finally:candidate.request_lock.release()
            if not evicted:
                from .memory_admission import gb
                self._resource_wait('a resident model slot — Unload in Resources' if resident_count>=root.resident_limit()
                    else gb(max(0,physical_required-(available or 0),root.reservation()['memory_bytes']+memory+other_memory-limits['memory_cap_bytes']))+' RAM to be freed — Unload in Resources')

    def _runtime_view(self):
        profile=(self.loaded or self.last_runtime).get('profile_id') or self.bound_profile
        holders=self.owner.holders(profile) if profile and hasattr(self.owner,'pin_lock') else []
        definition=self.owner.profile(profile) if profile else {}
        blockers=self._unload_blockers() if self.loaded else []
        observed=self.server.status().get('memory_bytes') if self.server else None
        name=definition.get('title') or definition.get('name') or profile
        return {'profile_id':self.bound_profile,**deepcopy(self.loaded or self.last_runtime),
                'profile_name':name,'title':name,
                'exit_confirmed':not self.loaded and bool(self.last_runtime.get('exit_confirmed')),'reservation':self._own_reservation(),
                'slots':[{'id':i,'busy':s['busy'],'namespace_bound':s['namespace'] is not None} for i,s in enumerate(self.slots)],
                'holders':holders,'unload_allowed':bool(self.loaded) and not blockers,'unload_blockers':blockers,
                'unload_reason':' '.join(blockers) if blockers else 'This model is idle.' if self.loaded else 'The model is not loaded.',
                'last_unload':deepcopy(self.last_runtime.get('last_unload')),
                'memory':{'estimated_bytes':(self.loaded or {}).get('estimated_memory_bytes',(self.loaded or {}).get('memory_bytes')),
                          'reserved_bytes':self._own_reservation()['memory_bytes'],'observed_bytes':observed,
                          'observation_source':'Owned runtime process sample' if observed is not None else None}}

    def _checkpoint(self):
        value=deepcopy(self.loaded or self.last_runtime)
        if self.server:value['process_directory']=str(self.server.directory)
        write_json(self.root/'runtime.json',value)

    def _recover_generation_ends(self,identity=None,directory=None):
        # Only records restored by this owner can lose a vanished request thread.
        # Dispatched work additionally needs the exact native process's positive END.
        for entity in list(getattr(self,'_recovered_generations',set())):
            g=self.generations[entity]
            undispatched=g.get('native_dispatch_started') is False
            no_preparation=not g.get('prepare_started') or g.get('preparation_end_confirmed') is True
            owned_end=identity is not None and g.get('process_identity')==identity or directory is not None and g.get('preparation_process_directory')==str(directory)
            if undispatched and no_preparation or owned_end:
                self._generation(entity,request_end_confirmed=True,ended_at=time.time(),
                                 preparation_end_confirmed=True,process_exit_confirmed=bool(owned_end))
                self._recovered_generations.discard(entity)

    def _restore_runtime(self):
        path=self.root/'runtime.json'
        if not path.is_file():return
        saved=json.loads(path.read_text())
        if saved.get('exit_confirmed'):
            self.last_runtime=saved;self.bound_profile=saved.get('profile_id',self.bound_profile)
            self._recover_generation_ends(saved.get('process_identity'),saved.get('process_directory'));return
        directory=Path(saved['process_directory'])
        if directory.parent!=self.root or not directory.name.startswith('process-') or directory.is_symlink():
            raise PythonFailure('model_owner_unknown',409,'The recorded model process is outside its owned runtime directory.')
        self.bound_profile=saved['profile_id'];self.server=RecoveredProcess(directory,saved['process_identity'])
        if self.server.ended():
            self._recover_generation_ends(saved['process_identity'],directory)
            self.server=None;self.last_runtime={'state':'unloaded','profile_id':self.bound_profile,'exit_confirmed':True,'process_identity':saved['process_identity'],**({'qualification_id':saved['qualification_id']} if saved.get('qualification_id') else {})};self._checkpoint()
        else:
            self.loaded={**saved,'state':'unknown','exit_confirmed':False}
            self.slots=[{'busy':True,'namespace':None}]
