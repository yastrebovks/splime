"""Owner conversations. Local execution belongs exclusively to LocalAI's queue.

No fallback, background polling, or provider secrets in conversation data.
"""
from copy import deepcopy
from threading import Event, RLock, Thread
from urllib.parse import urlsplit
import http.client
import json
import socket
import time

from .database import decode, encode
from .local_python.service import PythonFailure
from .validation import new_id, validate

ACTIVE={'queued','loading','generating','cancelling'}

def fail(code,message,status=422):raise PythonFailure(code,status,message)

def bounded(value,limit,label,*,empty=True):
    if not isinstance(value,str) or len(value.encode())>limit or not empty and not value.strip():
        fail('invalid_chat',f'{label} must be text of at most {limit} bytes.')
    return value

def endpoint(value):
    bounded(value,2048,'Base URL',empty=False)
    try:u=urlsplit(value);port=u.port
    except ValueError:fail('invalid_provider','Use an HTTPS base URL, or HTTP on loopback.')
    if (u.scheme not in {'https','http'} or not u.hostname or u.username or u.password or u.query or u.fragment or
        u.scheme=='http' and u.hostname not in {'127.0.0.1','localhost','::1'} or any(ord(c)<=32 for c in value)):
        fail('invalid_provider','Use an HTTPS base URL without credentials, query or fragment; HTTP is allowed only on loopback.')
    # Both https://host and https://host/v1 are accepted; never follow redirects.
    path=u.path.rstrip('/')
    return u, path if path.endswith('/v1') else path+'/v1'

class Conversations:
    def __init__(self,service):
        self.service,self.store=service,service.store
        self.lock=RLock();self.remote={};self.closing=False;self.facts={};self.agent_models={};self.profile_cache={}
        with self.store.transaction() as c:
            for row in c.execute('SELECT id,body FROM chats').fetchall():
                saved=decode(row['body'])
                if saved.get('active') and saved['backend']=='remote' and not saved.get('agent_id'):
                    saved['messages'][-1].update(state='interrupted',end_confirmed=False,error='Personal stopped during the remote response. Regenerate explicitly to try again.')
                    saved['active']=None
                    c.execute('UPDATE chats SET body=? WHERE id=?',(encode(saved),saved['id']))

    def _save(self,saved,connection=None):
        saved['updated_at']=time.time()
        raw=encode(saved)
        if len(raw.encode())>5_000_000:fail('chat_full','This conversation is full. Export it or start a new chat.')
        if connection is not None:connection.execute('INSERT INTO chats VALUES(?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body',(saved['id'],raw))
        else:
            with self.store.transaction() as c:c.execute('INSERT INTO chats VALUES(?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body',(saved['id'],raw))
        return deepcopy(saved)

    def _read(self,entity):
        validate('personal_id',entity)
        with self.store.transaction() as c:row=c.execute('SELECT body FROM chats WHERE id=?',(entity,)).fetchone()
        if not row:fail('missing_entity','Conversation not found.',404)
        return decode(row[0])

    def providers(self):
        with self.store.transaction() as c:rows=c.execute('SELECT body FROM chat_providers ORDER BY rowid').fetchall()
        return [{k:v for k,v in decode(r[0]).items() if k!='secret_ref'} for r in rows]

    def _provider(self,entity):
        validate('personal_id',entity)
        with self.store.transaction() as c:row=c.execute('SELECT body FROM chat_providers WHERE id=?',(entity,)).fetchone()
        if not row:fail('provider_required','Configure a remote provider in Settings → Integrations → Remote models.',409)
        return decode(row[0])

    def add_provider(self,value):
        self.service.local_python._mutation()
        if not isinstance(value,dict) or set(value)!={'name','base_url','api_key'}:fail('invalid_provider','Provide a name, base URL and API key.')
        name=bounded(value['name'],100,'Provider name',empty=False)
        endpoint(value['base_url']);key=bounded(value['api_key'],4096,'API key',empty=False)
        if any(ord(c)<33 or ord(c)>126 for c in key):fail('invalid_provider','The API key must use printable characters without spaces.')
        entity=new_id()
        ref=self.service.mcp.secrets.put('personal:'+self.store.installation_id+':remote-chat:'+entity,key)
        saved={'id':entity,'name':name,'base_url':value['base_url'].rstrip('/'),'secret_ref':ref}
        committed=False
        try:
            with self.store.transaction() as c:c.execute('INSERT INTO chat_providers VALUES(?,?)',(entity,encode(saved)))
            committed=True
        finally:
            if not committed:self.service.mcp.secrets.delete(ref)
        return {k:v for k,v in saved.items() if k!='secret_ref'}

    def delete_provider(self,entity):
        with self.lock:
            saved=self._provider(entity)
            if any(r['provider_id']==entity and r['thread'].is_alive() for r in self.remote.values()):
                fail('provider_busy','Stop this provider’s active responses before removing it.',409)
            with self.store.transaction() as c:active=c.execute("SELECT 1 FROM chats WHERE json_extract(body,'$.provider_id')=? AND json_extract(body,'$.active') IS NOT NULL LIMIT 1",(entity,)).fetchone()
            if active:fail('provider_busy','Stop this provider’s active Agent or chat response before removing it.',409)
            self.service.mcp.secrets.delete(saved['secret_ref'])
            with self.store.transaction() as c:c.execute('DELETE FROM chat_providers WHERE id=?',(entity,))
        return {'deleted':True}

    def _connection(self,p,seconds=15):
        u,path=endpoint(p['base_url'])
        if u.scheme=='https':
            from spl._http import verified_https_context
            return http.client.HTTPSConnection(u.hostname,u.port,timeout=seconds,context=verified_https_context()),path
        return http.client.HTTPConnection(u.hostname,u.port,timeout=seconds),path

    def test_provider(self,entity):
        p=self._provider(entity);conn,path=self._connection(p)
        try:
            conn.request('GET',path+'/models',headers={'Authorization':'Bearer '+self.service.mcp.secrets.get(p['secret_ref'])})
            res=conn.getresponse();raw=res.read(1_048_577)
            if res.status!=200 or len(raw)>1_048_576:fail('provider_test_failed','The provider did not return a model list. Check the URL and key, or enter a model ID manually.',409)
            data=json.loads(raw)
            models=[m['id'] for m in data['data'] if isinstance(m,dict) and isinstance(m.get('id'),str) and len(m['id'])<=256][:1000]
            p['models']=models
            with self.store.transaction() as c:c.execute('UPDATE chat_providers SET body=? WHERE id=?',(encode(p),entity))
            return {'ok':True,'models':models}
        except (OSError,ValueError,KeyError,TypeError,http.client.HTTPException):
            fail('provider_test_failed','Could not read the provider model list. Check the base URL and key, or use a manual model ID.',409)
        finally:conn.close()

    def _profile(self,model):
        if model in self.profile_cache:return self.profile_cache[model]
        profile=deepcopy(self.service.local_ai.profile(model))
        if profile.get('files'):
            from .model_facts import gguf
            from .model_catalog import ModelError
            try:
                with self.service.local_ai._artifact(profile['files'][0]).open('rb') as stream:metadata=gguf(stream,imported=True)
                profile['context_tokens']=metadata['context_tokens']
                template=metadata.get('chat_template') or metadata.get('facts',{}).get('tokenizer.chat_template','')
                profile['thinking_supported']='enable_thinking' in template
            except (OSError,ValueError,ModelError):pass  # No unsupported control is advertised without template evidence.
        self.profile_cache[model]=profile
        return profile

    def _default_key(self,saved):return 'chat-default:'+saved['backend']+':'+str(saved.get('provider_id') or '')+':'+saved['model']

    def settings(self,entity,value=None):
        from .chat_settings import defaults,checked_settings,runtime_plan
        saved=self.get(entity);profile=self._profile(saved['model']) if saved['backend']=='local' else {}
        current=saved.get('settings') or defaults(profile,saved['backend'])
        checked=checked_settings(value or {},profile,saved['backend'],current)
        plan=runtime_plan(self.service,saved['model'],checked) if saved['backend']=='local' else {'requires_reload':False,'blocked':False,'notice':'Applies from the next message; cannot change mid-generation.'}
        return {'settings':checked,'defaults':defaults(profile,saved['backend']),'maximum_context':profile.get('context_tokens') or 4096 if saved['backend']=='local' else 262144,
                'supported':list(defaults(profile,saved['backend'])),'plan':plan}

    def _profile(self,model):
        profile=deepcopy(self.service.local_ai.profile(model))
        if model not in self.facts and hasattr(self.service.local_ai,'_artifact'):
            from .model_facts import gguf
            from .model_catalog import ModelError
            try:
                with self.service.local_ai._artifact(profile['files'][0]).open('rb') as f:metadata=gguf(f,imported=True,features=True)
                self.facts[model]={'context_tokens':metadata['context_tokens'],'thinking_supported':metadata['thinking_supported']}
            except (OSError,ModelError):self.facts[model]={}
        return {**profile,**self.facts.get(model,{})}

    def settings(self,entity,value=None):
        from .chat_settings import defaults,checked_settings,runtime_plan,maximum_context
        saved=self._read(entity);profile=self._profile(saved['model']) if saved['backend']=='local' else {}
        current=saved.get('settings') or defaults(profile,saved['backend'])
        settings=checked_settings(value or {},profile,saved['backend'],current)
        plan=runtime_plan(self.service,saved['model'],settings) if saved['backend']=='local' else {'requires_reload':False,'notice':'Applies from the next message; cannot change mid-generation.','memory_bytes':None}
        return {'settings':settings,'defaults':defaults(profile,saved['backend']),'maximum_context':maximum_context(profile) if saved['backend']=='local' else 262144,'defaults_source':'Publisher non-thinking sampling guidance; bounded application context/output defaults.' if saved['backend']=='local' and saved['model'].startswith(('qwen3.5-','qwen3.6-')) else 'Profile settings when provided; otherwise application Balanced defaults.','plan':plan}

    def model_settings(self,model,value=None):
        from .chat_settings import defaults,checked_settings,runtime_plan
        profile=self._profile(model);context=self.service.host.policy()['limits'].get('model_context_tokens',4096)
        settings=checked_settings({'context_tokens':context,'max_tokens':min(256,context//3),**(value or {})},profile,'local')
        return {'settings':settings,'defaults':defaults(profile,'local'),'plan':runtime_plan(self.service,model,settings)}

    def create(self,value):
        self.service.local_python._mutation()
        if not isinstance(value,dict) or set(value)-{'backend','model','provider_id','system_prompt','context_window','agent_id'}:fail('invalid_chat','Choose a backend and model.')
        agent=self.service.agents.get(value['agent_id']) if value.get('agent_id') else None
        if agent and agent['state']!='approved':fail('approval_required','Choose an approved Agent version.',403)
        if agent and value.get('backend')=='local':value={**value,'model':agent['definition']['model_profile']}
        backend=value.get('backend');model=bounded(value.get('model'),256,'Model',empty=False)
        if backend=='local':
            profile=self.service.local_ai.profile(model)
            if profile['kind']!='chat':fail('model_kind_invalid','Choose a text-generation model.')
            if self.service.local_ai.model(model)['state']!='ready':fail('model_not_ready','Verify and set up this model in Models before starting a chat.',409)
        elif backend=='remote':self._provider(value.get('provider_id'))
        else:fail('invalid_chat','Choose Local or Remote; no automatic fallback is used.')
        window=value.get('context_window',self.service.host.policy()['limits'].get('model_context_tokens',4096) if backend=='local' else 8192)
        if type(window) is not int or not 512<=window<=262144:fail('invalid_chat','Context window must be 512–262144 tokens.')
        saved={'id':new_id(),'title':'New chat','backend':backend,'provider_id':value.get('provider_id') if backend=='remote' else None,
               'model':model,'system_prompt':bounded(value.get('system_prompt',''),8192,'System prompt'),'context_window':window,
               'messages':[],'active':None,'created_at':time.time(),'context':{'used':0,'window':window,'estimated':backend=='remote','dropped_turns':0,'notice':''}}
        from .chat_settings import defaults,checked_settings
        profile=self._profile(model) if backend=='local' else {}
        base=self.service.experience.read(self._default_key(saved),defaults(profile,backend)) if hasattr(self.service,'experience') else defaults(profile,backend)
        if 'context_window' in value:base={**base,'context_tokens':window,'max_tokens':min(base['max_tokens'],window//3)}
        if agent:saved.update(agent_id=agent['id'],agent_version=agent['version'],agent_name=agent['name'],agent_family=agent['agent_id'],turn_budget=deepcopy(agent['definition']['budgets']),allow_remote_tools=False)
        saved['settings']=checked_settings(base,profile,backend);saved['context_window']=saved['settings']['context_tokens'];saved['context']['window']=saved['context_window']
        with self.lock:return self._save(saved)

    def list(self):
        with self.store.transaction() as c:rows=c.execute('SELECT id FROM chats ORDER BY json_extract(body,\'$.updated_at\') DESC').fetchall()
        return [{k:v for k,v in self.get(r[0]).items() if k not in {'messages','system_prompt'}} for r in rows]

    def get(self,entity):
        with self.lock:
            saved=self._read(entity)
            if saved.get('active') and saved.get('agent_id'):self._agent_status(saved)
            elif saved.get('active') and saved['backend']=='local':
                g=self.service.local_ai.generation(saved['active'])
                msg=saved['messages'][-1]
                fields={'content':g['text'],'reasoning':g.get('reasoning',''),'state':('length_limit' if g['state']=='succeeded' and g.get('finish_reason')=='length' else g['state']),'end_confirmed':g.get('request_end_confirmed',False),
                        'tokens_per_second':g.get('tokens_per_second',0),'backend':g.get('backend') or 'Local','model':g['profile_id'],
                        'error':g.get('error'),'queue_reason':g.get('queue_reason'),'input_tokens':g.get('input_tokens',0),'output_tokens':g.get('output_tokens',0),'offloaded_layers':g.get('offloaded_layers'),'finish_reason':g.get('finish_reason')}
                changed=any(msg.get(k)!=v for k,v in fields.items())
                msg.update(fields)
                if g['state'] not in ACTIVE and g.get('request_end_confirmed'):saved['active']=None;changed=True
                if g['state'] in {'unknown','interrupted'}:saved['active']=None;changed=True
                if changed:self._save(saved)
            if saved.get('agent_id'):
                current=next((a for a in self.service.agents.list() if a['agent_id']==saved.get('agent_family') and a['state']=='approved'),None)
                saved['available_agent_version']=({'id':current['id'],'version':current['version']} if current and current['id']!=saved['agent_id'] else None)
            if saved['backend']=='local':
                runtime=getattr(self.service.local_ai,'runtimes',{}).get(saved['model'])
                loaded=getattr(runtime,'loaded',None) or {}
                saved['runtime_backend']=loaded.get('backend');saved['offloaded_layers']=loaded.get('offloaded_layers')
            if saved['backend']=='remote':
                with self.store.transaction() as c:saved['provider_removed']=c.execute('SELECT 1 FROM chat_providers WHERE id=?',(saved['provider_id'],)).fetchone() is None
            return saved

    def update(self,entity,value):
        if not isinstance(value,dict) or set(value)-{'title','system_prompt','settings','confirm_reload','save_default','allow_remote_tools','confirm_remote_tools','agent_id','turn_budget'}:fail('invalid_chat','Edit the title or system prompt.')
        with self.lock:
            saved=self.get(entity)
            if saved['active']:fail('chat_busy','Stop the current response before editing this chat.',409)
            if 'allow_remote_tools' in value:
                if type(value['allow_remote_tools']) is not bool or not saved.get('agent_id') or saved['backend']!='remote':fail('invalid_chat','Remote tool permission applies only to a remote Agent conversation.')
                if value['allow_remote_tools'] and value.get('confirm_remote_tools') is not True:fail('remote_tools_confirmation_required','Local Function and delegate results will leave this computer and go to the provider. Explicitly allow this conversation.',409)
                saved['allow_remote_tools']=value['allow_remote_tools']
            if 'agent_id' in value:
                a=self.service.agents.get(value['agent_id'])
                if not saved.get('agent_id') or a['state']!='approved' or a['agent_id']!=saved['agent_family']:fail('approval_required','Explicitly choose an approved version of this Agent.',403)
                saved.update(agent_id=a['id'],agent_version=a['version'],agent_name=a['name'])
                if saved['backend']=='local' and saved['model']!=a['definition']['model_profile']:fail('agent_model_changed','This Agent version uses a different model. Start a new Agent conversation.')
                saved['turn_budget']=deepcopy(a['definition']['budgets'])
            if 'turn_budget' in value:
                if not saved.get('agent_id'):fail('invalid_chat','Per-turn budgets apply to Agent conversations.')
                approved=self.service.agents.get(saved['agent_id'])['definition']['budgets'];budget=value['turn_budget']
                if not isinstance(budget,dict) or set(budget)!=set(approved) or any(type(budget[k]) is not int or not (0 if k in {'tool_calls','depth','fanout'} else 1)<=budget[k]<=approved[k] for k in approved):fail('invalid_budget','Each per-turn budget must be within the approved Agent limit.')
                saved['turn_budget']=deepcopy(budget)
            if 'settings' in value:
                info=self.settings(entity,value['settings']);plan=info['plan']
                if plan.get('blocked'):fail('model_configuration_busy',plan['reason'],409)
                if plan.get('requires_reload') and value.get('confirm_reload') is not True:fail('reload_confirmation_required',plan['notice'],409)
                if saved['backend']=='local' and info['settings']['run_on']=='gpu' and not plan['gpu_ready']:fail('gpu_unavailable',plan['gpu_reason'],409)
                if plan.get('fit',{}).get('capacity',{}).get('status')=="Won't fit on this computer":fail('model_capacity','These settings will not fit this computer. Reduce context size.',409)
                saved['settings']=info['settings'];saved['context_window']=info['settings']['context_tokens'];saved['context']['window']=saved['context_window']
                if value.get('save_default'):self.service.experience.write(self._default_key(saved),info['settings'])
            if 'title' in value:saved['title']=bounded(value['title'],200,'Title',empty=False)
            if 'system_prompt' in value:saved['system_prompt']=bounded(value['system_prompt'],8192,'System prompt')
            return self._save(saved)

    def delete(self,entity,value):
        if value!={'confirm':True}:fail('confirmation_required','Confirm deletion of this conversation.')
        with self.lock:
            if self.get(entity)['active']:fail('chat_busy','Stop this response and wait for confirmed END before deleting.',409)
            with self.store.transaction() as c:c.execute('DELETE FROM chats WHERE id=?',(entity,))
        return {'deleted':True}

    def export(self,entity):
        saved=self.get(entity)
        content='# '+saved['title']+'\n\n'+('Remote · messages leave this computer\n\n' if saved['backend']=='remote' else '')
        if saved['system_prompt']:content+='## System\n\n'+saved['system_prompt']+'\n\n'
        for msg in saved['messages']:
            content+=('## Action\n\nContinued response\n\n' if msg.get('action')=='continue' else '## '+msg['role'].title()+'\n\n'+msg['content']+'\n\n')
            if msg['role']=='assistant':content+=f"*{msg.get('model',saved['model'])} · {msg.get('backend',saved['backend'])}*\n\n"
        if saved['context']['notice']:content+='> '+saved['context']['notice']+'\n'
        return {'filename':'splime-chat-'+entity+'.md','content':content}

    def _messages(self,saved):
        messages=([{'role':'system','content':saved['system_prompt']}] if saved['system_prompt'] else [])
        messages += [{'role':m['role'],'content':m['content']} for m in saved['messages'] if m['role']=='user' or m.get('state') in {'succeeded','length_limit','cancelled'}]
        return messages

    def _trim(self,entity,messages,window,maximum,count,*,estimated=False):
        messages=deepcopy(messages);dropped=0
        while len(messages)>128 or len(json.dumps(messages).encode())>120000 or count(messages)+maximum>window:
            start=1 if messages and messages[0]['role']=='system' else 0
            # Preserve the last user turn; never silently truncate it or system.
            if len(messages)-start<=1:fail('chat_context_full','The last message and system prompt do not fit the context. Shorten them or start a new chat.')
            messages.pop(start)
            while start<len(messages) and messages[start]['role']!='user':messages.pop(start)
            dropped+=1
        used=count(messages)
        with self.lock:
            saved=self._read(entity)
            saved['context']={'used':used,'window':window,'estimated':estimated,'dropped_turns':dropped,
                              'notice':f'{dropped} oldest turn(s) omitted from this response because the context is full. Saved history is unchanged; no summary was made.' if dropped else ''}
            self._save(saved)
        return messages

    def send(self,entity,value):
        self.service.local_python._mutation()
        if not isinstance(value,dict) or set(value)-{'text','regenerate','edit_last','continue'}:fail('invalid_chat','Provide a message or regenerate the last response.')
        with self.lock:
            if self.closing:fail('chat_closing','Personal is stopping.',409)
            saved=self.get(entity)
            if saved['active']:fail('chat_busy','Wait for the response or stop it before sending another message.',409)
            if saved.get('provider_removed'):fail('provider_required','This provider was removed. Saved messages remain readable; configure a provider and start a new conversation.',409)
            if len(saved['messages'])>=100 and not value.get('regenerate') and not value.get('edit_last'):fail('chat_full','Start a new conversation after 50 turns. The saved history remains available.')
            original=deepcopy(saved)
            if value.get('regenerate') or value.get('edit_last'):
                if not saved['messages']:fail('invalid_chat','There is no user message to resend.')
                while saved['messages'] and saved['messages'][-1]['role']!='user':saved['messages'].pop()
                if not saved['messages']:fail('invalid_chat','There is no user message to resend.')
                if value.get('edit_last'):saved['messages'][-1]['content']=bounded(value.get('text'),32768,'Message',empty=False)
            elif not value.get('regenerate') and not value.get('edit_last'):
                text=bounded('Continue immediately after the final word of your last response. Do not repeat its last sentence or any earlier text.' if value.get('continue') else value.get('text'),32768,'Message',empty=False)
                saved['messages'].append({'id':new_id(),'role':'user','content':text,**({'action':'continue'} if value.get('continue') else {})})
                if saved['title']=='New chat':saved['title']=text.strip().splitlines()[0][:100]
            messages=self._messages(saved)
            saved['messages'].append({'id':new_id(),'role':'assistant','content':'','reasoning':'','state':'queued','end_confirmed':False,'model':saved['model'],'backend':saved['backend']})
            from .chat_settings import defaults,sampling,configuration
            settings=saved.get('settings') or defaults(self._profile(saved['model']) if saved['backend']=='local' else {},saved['backend'])
            maximum=settings['max_tokens']
            if saved.get('agent_id'):
                return self._send_agent(saved,original)
            if saved['backend']=='local':
                if hasattr(self.service.local_ai,'runtime_for'):
                    plan=self.settings(entity)['plan']
                    if plan.get('blocked'):fail('model_configuration_busy',plan['reason'],409)
                def prepare(ai,payload):
                    from .local_ai import count_prompt
                    window=min(saved['context_window'],ai.loaded['context_tokens'])
                    return self._trim(entity,payload['messages'],window,maximum,lambda m:count_prompt(ai,{**payload,'messages':m}))
                def accepted(g):
                    saved['active']=g['id'];self._save(saved)
                payload={'profile_id':saved['model'],'session_id':'chat-'+entity,'messages':messages,'tools':[],
                         'max_tokens':maximum,'cache':True,'thinking':settings.get('thinking','off')}
                self.service.local_ai.chat(payload,request_label='Chat: '+saved['title'],on_accepted=accepted,prepare_messages=prepare,options={**sampling(settings),'allow_length':True,'check_context':True},configuration=configuration(settings))
            else:
                p=self._provider(saved['provider_id'])
                messages=self._trim(entity,messages,saved['context_window'],maximum,lambda m:sum(len(x['content'].encode())+16 for x in m),estimated=True)
                # _trim wrote context against the previously saved conversation.
                saved['context']=self._read(entity)['context']
                request=new_id();saved['active']=request
                event=Event();record={'cancel':event,'connection':None,'provider_id':p['id']}
                thread=Thread(target=self._remote,args=(entity,request,p,messages,maximum,record),daemon=True,name='personal-chat-remote')
                record['thread']=thread;self.remote[request]=record;self._save(saved)
                try:thread.start()
                except RuntimeError:
                    self.remote.pop(request);self._save(original);raise
            return self.get(entity)

    def _send_agent(self,saved,original):
        from uuid import uuid4
        if saved['backend']=='remote' and not saved.get('allow_remote_tools'):
            fail('remote_tools_not_allowed','Tools are off for this remote conversation. Explicitly allow sending local Function results to this provider before using the Agent.',403)
        history=[];lengths=[]
        for previous in saved['messages'][:-2]:
            if previous.get('agent_wire'):
                history+=deepcopy(previous['agent_wire']);lengths.append(len(previous['agent_wire']))
        settings=saved['settings']
        if saved['backend']=='local':
            plan=self.settings(saved['id'])['plan']
            if plan.get('blocked'):fail('model_configuration_busy',plan['reason'],409)
        context={'conversation_id':saved['id'],'history':history,'history_lengths':lengths,'settings':settings,'system_prompt':saved['system_prompt'],
                 'backend':saved['backend'],'model':saved['model'],'provider_id':saved['provider_id'],'budgets':saved['turn_budget']}
        def accepted(run,connection):
            saved['active']=run['id'];saved['messages'][-1].update(agent_run_id=run['id'],budgets=run['budgets'],agent_version=run['agent_version'])
            self._save(saved,connection)
        self.service.agents.start({'operation_id':str(uuid4()),'agent_id':saved['agent_id'],'prompt':saved['messages'][-2]['content']},chat_context=context,on_accepted=accepted)
        return self.get(saved['id'])

    def _agent_status(self,saved):
        from .agents import TERMINAL
        run=self.service.agents.status(saved['active']);msg=saved['messages'][-1]
        fields={'agent_run_id':run['id'],'state':run['state'],'content':run['answer'],'error':run.get('error'),'end_confirmed':run['end_confirmed'],
                'trace':run['trace'],'pending':run['pending'],'revision':run['revision'],'budgets':run['budgets'],'usage':run['usage'],'queue_reason':run.get('queue_reason'),'approval_run':None}
        pending_run=run
        for _ in range(5):
            if not (pending_run.get('pending') or {}).get('child_run_id'):break
            pending_run=self.service.agents.status(pending_run['pending']['child_run_id'])
        if pending_run.get('pending'):fields['approval_run']={k:pending_run[k] for k in ('id','revision','pending')}
        active=run.get('active') or {}
        if active.get('kind') in {'model','remote_model'}:
            ai=self.remote_agent_runtime(self.service.agents._read(run['id'])) if active['kind']=='remote_model' else self.service.local_ai
            g=ai.generation(active['id']);fields.update(content=g['text'],reasoning=g.get('reasoning',''),backend=g.get('backend') or 'Local',offloaded_layers=g.get('offloaded_layers'),tokens_per_second=g.get('tokens_per_second',0))
        elif run['trace']:
            model=next((t for t in reversed(run['trace']) if t['type']=='model'),{})
            fields.update(backend=model.get('backend') or ('Remote' if saved['backend']=='remote' else 'Local'),offloaded_layers=model.get('offloaded_layers'),reasoning=model.get('reasoning',''),tokens_per_second=model.get('tokens_per_second',0))
            if run['state']=='succeeded' and model.get('finish_reason')=='length':fields['state']='length_limit'
        if run['state'] in TERMINAL:
            wire=self.service.agents._read(run['id']);fields['agent_wire']=wire['messages'][wire.get('chat_context',{}).get('turn_start',1):]
            if run['end_confirmed'] or run['state'] in {'interrupted','unknown'}:saved['active']=None
        if any(msg.get(k)!=v for k,v in fields.items()) or not saved['active']:
            msg.update(fields);self._save(saved)

    def remote_agent_runtime(self,run):
        if run['id'] not in self.agent_models:
            from .chat_remote import RemoteAgentModel
            self.agent_models[run['id']]=RemoteAgentModel(self,run['chat_context'])
        return self.agent_models[run['id']]

    def trim_agent(self,run,ai,tools):
        from .local_ai import count_prompt
        context=run['chat_context'];window=min(context['settings']['context_tokens'],ai.loaded['context_tokens'])
        maximum=min(context['settings']['max_tokens'],run['budgets']['tokens']-run['usage']['tokens']-1)
        count=(lambda m:len(encode({'messages':m,'tools':tools}).encode())+64) if context['backend']=='remote' else lambda m:count_prompt(ai,{'messages':m,'tools':tools,'thinking':context['settings'].get('thinking','off')})
        messages=deepcopy(run['messages']);dropped=0
        while len(messages)>128 or len(encode({'messages':messages,'tools':tools}).encode())>120000 or count(messages)+maximum>window:
            if not context['history_lengths']:fail('chat_context_full','The current Agent turn and its tool results fill the context. Increase context or start a new conversation.')
            n=context['history_lengths'].pop(0);del messages[1:1+n];context['turn_start']-=n;dropped+=1
        run=self.service.agents._update(run['id'],messages=messages,chat_context=context)
        with self.lock:
            saved=self._read(context['conversation_id']);old=saved['context'].get('dropped_turns',0)
            saved['context']={'used':count(messages),'window':window,'estimated':context['backend']=='remote','dropped_turns':old+dropped,
                              'notice':f'{old+dropped} oldest complete Agent turn(s), including their tool calls and results, omitted. Saved history is unchanged; no summary was made.' if old+dropped else ''}
            self._save(saved)
        return run

    def decision(self,entity,value):
        with self.lock:
            saved=self.get(entity)
            if not saved.get('agent_id') or not saved.get('active'):fail('proposal_changed','There is no active Agent approval.',409)
            msg=saved['messages'][-1];target=msg.get('approval_run')
            if not target:fail('proposal_changed','There is no pending Agent approval.',409)
            self.service.agents.decision(target['id'],value)
            return self.get(entity)

    def _remote(self,entity,request,p,messages,maximum,record):
        conn,path=self._connection(p,seconds=15);record['connection']=conn
        text=reasoning='';finish=False;ended=False;error=None;finish_reason=None;response=None
        try:
            if record['cancel'].is_set():return
            from .chat_settings import sampling
            conn.request('POST',path+'/chat/completions',json.dumps({'model':self._read(entity)['model'],'messages':messages,'max_tokens':maximum,'stream':True,**sampling(self._read(entity).get('settings',{}),remote=True)}),
                         {'Content-Type':'application/json','Authorization':'Bearer '+self.service.mcp.secrets.get(p['secret_ref'])})
            response=conn.getresponse()
            if response.status!=200 or not response.getheader('Content-Type','').startswith('text/event-stream'):
                fail('remote_chat_refused','The provider refused the streaming request. Check the model ID and provider settings.',409)
            total=0;deadline=time.monotonic()+180
            while not record['cancel'].is_set():
                if time.monotonic()>deadline:raise TimeoutError()
                line=response.readline(65537);total+=len(line)
                if not line or len(line)>65536 or total>2_000_000:fail('remote_end_unproven','The provider ended without a complete response.',409)
                if not line.startswith(b'data:'):continue
                raw=line[5:].strip()
                if raw==b'[DONE]':ended=finish;break
                part=json.loads(raw)
                if not isinstance(part,dict) or not isinstance(part.get('choices',[]),list):fail('remote_protocol_invalid','The provider returned an invalid chat stream.',409)
                for choice in part.get('choices',[]):
                    if not isinstance(choice,dict):fail('remote_protocol_invalid','The provider returned an invalid choice.',409)
                    delta=choice.get('delta') or {}
                    if not isinstance(delta,dict) or any(delta.get(k) is not None and not isinstance(delta[k],str) for k in ('content','reasoning_content','reasoning')):fail('remote_protocol_invalid','The provider returned non-text content; use a text chat model.',409)
                    text+=delta.get('content') or '';reasoning+=delta.get('reasoning_content') or delta.get('reasoning') or ''
                    finish_reason=choice.get('finish_reason') or finish_reason
                    finish=finish or finish_reason is not None
                with self.lock:
                    saved=self._read(entity)
                    if saved['active']!=request:return
                    saved['messages'][-1].update(content=text,reasoning=reasoning,state='generating');self._save(saved)
        except (OSError,ValueError,TypeError,KeyError,http.client.HTTPException,PythonFailure) as exc:
            error=exc.public_message if isinstance(exc,PythonFailure) else 'The remote response stopped. Check the provider connection and try Regenerate explicitly.'
        finally:
            if response:response.close()
            conn.close();record['connection']=None
            with self.lock:
                saved=self._read(entity)
                if saved['active']==request:
                    cancelled=record['cancel'].is_set()
                    saved['messages'][-1].update(content=text,reasoning=reasoning,state='cancelled' if cancelled else ('length_limit' if finish_reason=='length' else 'succeeded') if ended else 'failed',
                        end_confirmed=ended or cancelled,error=None if cancelled else error if error else None if ended else 'The provider did not confirm the end of its response.')
                    saved['active']=None;self._save(saved)
                self.remote.pop(request,None)

    def stop(self,entity):
        with self.lock:
            saved=self.get(entity);request=saved['active']
            if not request:return saved
            if saved.get('agent_id'):self.service.agents.cancel(request)
            elif saved['backend']=='local':self.service.local_ai.cancel(request)
            else:
                record=self.remote.get(request)
                if record:
                    record['cancel'].set();conn=record.get('connection')
                    if conn and conn.sock:
                        try:conn.sock.shutdown(socket.SHUT_RDWR)
                        except OSError:pass
                saved['messages'][-1]['state']='cancelling';self._save(saved)
            return self.get(entity)

    def close(self):
        self.closing=True
        with self.lock:
            with self.store.transaction() as c:ids=[r[0] for r in c.execute('SELECT id FROM chats')]
            for entity in ids:
                saved=self.get(entity)
                if saved.get('agent_id'):continue  # Agents.close owns active cleanup and preserves pending approvals.
                self.stop(entity)
            threads=[r['thread'] for r in self.remote.values()]
        for thread in threads:thread.join(17)
        if any(t.is_alive() for t in threads):raise RuntimeError('Remote chat transport END unproven')
