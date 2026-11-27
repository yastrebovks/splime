"""Per-task model transport; existing LocalPython/LocalAI remain owners."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import secrets
import sqlite3
from threading import Thread,Event
import time
from uuid import UUID

from spl.model_client import private_json,write_private
from .local_python.service import PythonFailure
from .errors import PersonalError
from .local_auth import LocalFailure

FINISHED={'succeeded','failed','cancelled','unknown','interrupted'}

def checked_access(ai,value):
    if (not isinstance(value,dict) or set(value)!={'profiles','calls','tokens'}
        or not isinstance(value['profiles'],list) or not 1<=len(value['profiles'])<=8
        or any(not isinstance(p,str) for p in value['profiles']) or len(set(value['profiles']))!=len(value['profiles'])
        or type(value['calls']) is not int or not 1<=value['calls']<=64
        or type(value['tokens']) is not int or not 1<=value['tokens']<=262144):
        raise PythonFailure('model_access_invalid',422,'Choose chat profiles, 1–64 calls and a finite token budget up to 262144.')
    for profile in value['profiles']:
        if ai.profile(profile)['kind']!='chat':raise PythonFailure('model_access_invalid',422,'Function model access requires chat profiles, not embeddings.')
    return deepcopy(value)

class ModelCalls:
    def __init__(self,python):
        self.python,self.service=python,python.service
        self.scopes={}
        self.recovery_stop=Event();self.recovery_thread=None
    def prepare(self,saved,entity,directory):
        if not saved.get('model_access'):return None
        root=directory/'model-control';root.mkdir(mode=0o700)
        cap=secrets.token_urlsafe(32)
        self.scopes[entity]={'access':deepcopy(saved['model_access']),'solution_id':saved['id'],
                             'digest':saved['execution_digest'],'cap_hash':hashlib.sha256(cap.encode()).hexdigest(),
                             'directory':root,'operations':{},'closed':False,'expires_at':time.time()+86400}
        return {'directory':str(root),'capability':cap}
    def _guard(self,entity):
        scope=self.scopes[entity];p=self.python
        with p.lock:
            if scope['closed'] or p.closing or getattr(self.service,'_closing',False) or time.time()>=scope['expires_at']:
                raise PythonFailure('task_model_revoked',403,'The calling Function has ended or was cancelled.')
            task=p._get('tasks',entity)
            if task['state'] in FINISHED|{'cancelling','timed_out'} or (p.root/entity/'cancel').exists():
                raise PythonFailure('task_model_revoked',403,'The calling Function has ended or was cancelled.')
            saved=p._get('solutions',scope['solution_id'])
            if saved['state']!='approved' or saved['execution_digest']!=scope['digest']:
                raise PythonFailure('task_model_revoked',403,'Function model access was revoked or changed.')
            if task.get('mcp_connection_id'):
                try:connection=self.service.registry_mcp.connection(task['mcp_connection_id'])
                except (PersonalError,LocalFailure) as exc:
                    raise PythonFailure('task_model_revoked',403,'The originating MCP connection is no longer available.') from exc
                if saved['function_ref'] not in connection['exports']:
                    raise PythonFailure('task_model_revoked',403,'The originating Function export was revoked.')
            return task
    def _response(self,entity,op,value):
        write_private(self.scopes[entity]['directory']/op/'response.json',value)
    def _change(self,entity,op,**changes):
        p=self.python
        with p.lock:
            task=p._get('tasks',entity)
            call=next(c for c in task['model_calls'] if c['operation_id']==op)
            call.update(changes);p._put('tasks',task)
            return deepcopy(call)
    def pump(self,entity):
        if entity not in self.scopes:return
        scope=self.scopes[entity];p=self.python
        with p.lock:
            task=p._get('tasks',entity)
            if p.closing or task['state']=='cancelling' or (p.root/entity/'cancel').exists():scope['closed']=True
            for folder in list(scope['directory'].iterdir())[:64]:
                if folder.is_symlink() or not folder.is_dir():continue
                try:valid=str(UUID(folder.name))==folder.name
                except ValueError:valid=False
                if not valid:continue
                op=folder.name
                if op in scope['operations']:
                    cancel=folder/'cancel.json'
                    if cancel.is_file():
                        try:value=private_json(cancel,limit=1024)
                        except (OSError,ValueError):continue
                        if isinstance(value,dict) and self._cap(scope,value.get('capability')):self._cancel(entity,op)
                    continue
                try:request=private_json(folder/'request.json',limit=131072)
                except FileNotFoundError:continue
                except (OSError,ValueError):
                    scope['operations'][op]={'thread':None,'cancelled':False}
                    self._response(entity,op,{'id':op,'state':'failed','request_end_confirmed':True,'error':'Invalid or oversized task model request.'})
                    continue
                scope['operations'][op]={'thread':None,'cancelled':False}
                try:
                    self._guard(entity)
                    if (not isinstance(request,dict) or set(request)!={'operation_id','capability','value','main_thread'}
                        or request['operation_id']!=op or not self._cap(scope,request['capability']) or type(request['main_thread']) is not bool):
                        raise PythonFailure('task_model_scope',403,'Invalid task model capability.')
                    if not isinstance(request['value'],dict):raise PythonFailure('invalid_schema',400,'Provide a model request object.')
                    value=deepcopy(request['value']);value.setdefault('profile_id',scope['access']['profiles'][0])
                    if value['profile_id'] not in scope['access']['profiles']:raise PythonFailure('task_model_scope',403,'This profile is outside approved Function model access.')
                    # Validate before publishing an accepted operation. This never loads a model.
                    self.service.local_ai.generate_value(value)
                    if task['model_usage']['calls']>=scope['access']['calls']:raise PythonFailure('task_model_calls',429,'The Function model call budget was exhausted.')
                    task['model_usage']['calls']+=1
                    task['model_calls'].append({'operation_id':op,'profile_id':value['profile_id'],'state':'queued',
                        'created_at':time.time(),'main_thread':request['main_thread'],'request_end_confirmed':False,
                        'generation_id':None,'reserved_tokens':0,'billed_tokens':0})
                    p._put('tasks',task)
                    thread=Thread(target=self._run,args=(entity,op,value),daemon=True,name='function-model-'+op)
                    scope['operations'][op]['thread']=thread;thread.start()
                except (PythonFailure,TypeError,ValueError,KeyError) as exc:
                    self._response(entity,op,{'id':op,'state':'failed','request_end_confirmed':True,
                        'error':getattr(exc,'public_message','Invalid task model request.'),'error_code':getattr(exc,'code','task_model_invalid')})
    @staticmethod
    def _cap(scope,cap):
        return isinstance(cap,str) and len(cap)<=128 and secrets.compare_digest(hashlib.sha256(cap.encode()).hexdigest(),scope['cap_hash'])
    def _cancel(self,entity,op):
        control=self.scopes[entity]['operations'][op]
        if control.get('end_confirmed') or control.get('cancelled'):return
        control['cancelled']=True
        if control.get('generation_id'):self.service.local_ai.cancel(control['generation_id'])
    def revoke(self,entity):
        scope=self.scopes.get(entity)
        if not scope:return
        with self.python.lock:
            scope['closed']=True
            for op in scope['operations']:self._cancel(entity,op)
    def _aborted(self,entity,op):
        try:self._guard(entity)
        except PythonFailure:return True
        return self.scopes[entity]['operations'][op]['cancelled']
    def _phase(self,entity,op,state,reason=None):
        call=self._change(entity,op,state=state,queue_reason=reason)
        self._response(entity,op,{'id':op,'state':state,'queue_reason':reason,'request_end_confirmed':False})
    def _run(self,entity,op,value):
        from .agents import StopAgent
        from .model_catalog import ModelError
        from .local_ai import count_prompt
        import http.client
        p=self.python;scope=self.scopes[entity];ai=None
        generation=None;bound=0;agent_charged=False;agent_id=None
        failure=None;actual=0;proven=False
        try:
            task=self._guard(entity);agent_id=task.get('agent_run_id')
            payload=self.service.local_ai.generate_value(value)
            ai=self.service.local_ai.runtime_for(value['profile_id'])
            waits=self.service.agents._check(agent_id).get('wait_timeouts',{}) if agent_id else {}
            queue_seconds=waits.get('queue_seconds',1800);queue_deadline=time.monotonic()+queue_seconds
            while not ai.request_lock.acquire(timeout=.05):
                if time.monotonic()>=queue_deadline:raise PythonFailure('task_model_queue_timeout',409,'The Function model queue wait timed out.')
                if self._aborted(entity,op):raise PythonFailure('task_model_revoked',403,'The calling Function was cancelled.')
                self._phase(entity,op,'queued',ai._queue_reason('a model slot'))
            try:
                self._guard(entity)
                ai.load({'profile_id':value['profile_id']},aborted=lambda:self._aborted(entity,op),queue_seconds=max(.1,queue_deadline-time.monotonic()),
                        on_admitted=lambda:self._phase(entity,op,'loading'),
                        on_resource_wait=lambda reason:self._phase(entity,op,'queued',reason))
                self._guard(entity);self._phase(entity,op,'generating')
                input_bound=count_prompt(ai,payload)
                agent_remaining=None
                if agent_id:
                    agent=self.service.agents._check(agent_id)
                    agent_remaining=agent['budgets']['tokens']-agent['usage']['tokens']-agent['allocation']['tokens']
                with p.lock:
                    task=self._guard(entity)
                    remaining=scope['access']['tokens']-task['model_usage']['tokens']
                    maximum=min(payload['max_tokens'],ai.loaded['context_tokens']-input_bound,remaining-input_bound,
                                agent_remaining-input_bound if agent_remaining is not None else payload['max_tokens'])
                    if maximum<1:raise PythonFailure('task_model_tokens',429,'No approved Function or Agent token budget remains for this model request.')
                    bound=input_bound+maximum;task['model_usage']['tokens']+=bound;p._put('tasks',task)
                    self._change(entity,op,reserved_tokens=bound)
                # The Agent owns its existing budget. Never acquire its lock inside the resource fence.
                if agent_id:
                    self.service.agents._reserve(agent_id,steps=1,tokens=bound);agent_charged=True
                payload.update(max_tokens=maximum,session_id='function-'+entity,cache=False)
                def accepted(record):
                    self._change(entity,op,generation_id=record['id'])
                    scope['operations'][op]['generation_id']=record['id']
                with p.lock:
                    self._guard(entity)
                    if self._aborted(entity,op):raise PythonFailure('task_model_revoked',403,'The model request was cancelled before dispatch.')
                    generation=ai.chat(payload,request_label='Function '+task['name'],on_accepted=accepted,
                        guard=lambda:self._guard(entity),queue_seconds=queue_seconds)
            finally:ai.request_lock.release()
            while True:
                generation=ai.generation(generation['id'])
                if self._aborted(entity,op) and generation['state'] not in FINISHED:ai.cancel(generation['id'])
                scope['operations'][op]['end_confirmed']=bool(generation['request_end_confirmed'])
                self._change(entity,op,state=generation['state'],queue_reason=generation.get('queue_reason'),
                             input_tokens=generation['input_tokens'],output_tokens=generation['output_tokens'],
                             request_end_confirmed=bool(generation['request_end_confirmed']))
                self._response(entity,op,generation)
                if generation['state'] in FINISHED:break
                time.sleep(.03)
            proven=bool(generation['request_end_confirmed'])
            known=proven and generation.get('usage_confirmed')
            actual=(0 if proven and generation.get('native_dispatch_started') is False else generation['input_tokens']+generation['output_tokens'] if known else bound)
            if actual>bound:raise PythonFailure('task_model_usage',500,'Runtime usage exceeded the Function reservation.')
        except (PythonFailure,StopAgent,PersonalError,ModelError,OSError,ValueError,KeyError,TypeError,sqlite3.Error,http.client.HTTPException) as exc:
            failure={'error':getattr(exc,'public_message',None) or getattr(exc,'message',None) or str(exc),
                     'error_code':getattr(exc,'code','function_model_failed')}
            if generation is None:
                call=next(c for c in p._get('tasks',entity)['model_calls'] if c['operation_id']==op)
                if call.get('generation_id'):generation=ai.generation(call['generation_id'])
            if generation is None:proven=True;actual=0
            else:
                ai.cancel(generation['id']);deadline=time.monotonic()+7
                while time.monotonic()<deadline:
                    generation=ai.generation(generation['id'])
                    if generation['state'] in FINISHED:break
                    time.sleep(.03)
                proven=bool(generation.get('request_end_confirmed'))
                actual=(0 if proven and generation.get('native_dispatch_started') is False else generation['input_tokens']+generation['output_tokens'] if proven and generation.get('usage_confirmed') else bound)
        finally:
            # Unknown native END retains the full token hold. A request never accepted by chat has no native effect.
            charged=actual if proven else bound
            if agent_charged:
                with self.service.agents.lock:
                    agent=self.service.agents._read(agent_id);agent['usage']['tokens']-=bound-charged;self.service.agents._save(agent)
                self.service.agents._event(agent_id,'function_model',task_id=entity,operation_id=op,profile_id=value['profile_id'],
                    generation_id=generation['id'] if generation else None,input_tokens=generation.get('input_tokens',0) if generation else 0,
                    output_tokens=generation.get('output_tokens',0) if generation else 0,billed_tokens=charged,end_confirmed=proven,
                    error=(failure or {}).get('error') or (generation or {}).get('error'))
            with p.lock:
                task=p._get('tasks',entity);task['model_usage']['tokens']-=bound-charged;p._put('tasks',task)
                cancelled=scope['operations'][op]['cancelled']
                state=('cancelled' if cancelled else 'failed') if failure else (generation or {}).get('state','failed')
                if not proven:state='unknown'
                changes={'state':state,'request_end_confirmed':proven,'billed_tokens':charged,'settled':True}
                if failure:changes.update(failure)
                self._change(entity,op,**changes)
                response={**(generation or {}),'id':op,'state':state,'request_end_confirmed':proven,**(failure or {})}
                self._response(entity,op,response)
    def waiting(self,entity):
        if entity not in self.scopes:return None
        task=self.python._get('tasks',entity)
        active=[c for c in task.get('model_calls',[]) if c['state'] not in FINISHED]
        main=[c for c in active if c.get('main_thread')]
        queued=bool(main) and all(c['state']=='queued' for c in active)
        reason=next((c.get('queue_reason') for c in main if c.get('queue_reason')),None) if queued else None
        # Only this owner writes the supervisor clock projection; user results cannot assert it.
        write_private(self.python.root/entity/'model-wait.json',{'queued':queued,'queue_reason':reason,'sampled_at':time.time()})
        return reason if queued else None
    def drain(self,entity,*,seconds=8):
        self.revoke(entity);scope=self.scopes.get(entity)
        if not scope:return True
        deadline=time.monotonic()+seconds
        for control in scope['operations'].values():
            thread=control['thread']
            if thread:thread.join(max(0,deadline-time.monotonic()))
        task=self.python._get('tasks',entity)
        ended=self.end_confirmed(task)
        self.python._put('tasks',task)
        return ended

    def end_confirmed(self,task):
        """Reconcile only a recorded native request or its exact process END."""
        ai=getattr(self.service,'local_ai',None)
        for call in task.get('model_calls',[]):
            if call.get('request_end_confirmed'):continue
            if not call.get('generation_id'):
                if task.get('python_exit_confirmed'):call.update(state='interrupted',request_end_confirmed=True)
                continue
            if ai is None:continue
            g=ai.generation(call['generation_id'])
            runtime=ai.runtime_for(call['profile_id'])
            process_end=(runtime.last_runtime.get('exit_confirmed') and g.get('process_identity')
                         and runtime.last_runtime.get('process_identity')==g['process_identity'])
            undispatched=g['state']=='interrupted' and not g.get('native_dispatch_started')
            if g.get('request_end_confirmed') or process_end or undispatched:
                call.update(request_end_confirmed=True,state=g['state'] if g['state']!='unknown' else 'interrupted')
        return all(c.get('request_end_confirmed') for c in task.get('model_calls',[]))

    def reconcile_recovered(self):
        pending=False
        with self.python.lock:
            for task in self.python.list('tasks'):
                if not task.get('model_calls') or not task.get('python_exit_confirmed') or task['state']!='unknown':continue
                if self.end_confirmed(task):
                    task.update(state='interrupted',exit_confirmed=True,result=None,
                        recovery={'reason':'model_requests_ended','action':'Python and model END are confirmed. The interrupted Function was not replayed.'})
                    self.python._put('tasks',task)
                else:pending=True
        return pending

    def recover(self):
        if not self.reconcile_recovered():return
        def settle():
            deadline=time.monotonic()+10
            while not self.recovery_stop.wait(.1) and time.monotonic()<deadline:
                if not self.reconcile_recovered():return
        self.recovery_thread=Thread(target=settle,daemon=True,name='function-model-recovery')
        self.recovery_thread.start()

    def close(self):
        self.recovery_stop.set()
        if self.recovery_thread:self.recovery_thread.join(2)
        self.reconcile_recovered()
