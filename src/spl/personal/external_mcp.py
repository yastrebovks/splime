"""Owner-only tool grants and durable receipts, distinct from inbound MCP exports."""
from copy import deepcopy
import http.client
import re
import threading
import time

from .validation import new_id,digest,validate
from .local_python.service import PythonFailure

KEY='network.mcp'
ERRORS=(OSError,http.client.HTTPException,ValueError,RecursionError,OverflowError,UnicodeError)


def fail(code='mcp_changed',status=409):
    raise PythonFailure(code,status,{
        'mcp_changed':'MCP settings changed. Reload before saving.',
        'mcp_unavailable':'Could not verify the MCP tools. Check the URL and access token.',
        'mcp_invalid':'Check the MCP name, address and credentials.',
        'mcp_revoked':'The external tool changed or access was removed. Review the connection.',
        'mcp_confirmation':'Review the pending tool call in Studio.',
        'mcp_busy':'Wait for active tool calls before changing the connection.',
        'mcp_arguments':'The arguments do not match the approved tool schema.'
    }[code])


class ExternalMCP:
    def __init__(self,service):
        self.service=service
        self.lock=threading.RLock()
        self.workers={}
        self.closing=False

    def state(self,c=None):
        return self.service.studio.read(KEY,c) or {'revision':0,'servers':[]}

    def view(self):
        value=self.state()
        for server in value['servers']:
            server['authenticated']=bool(server.pop('secret',None))
        return value

    def edit(self,body):
        from .mcp_transport import endpoint, Session
        self.service.local_python._mutation()
        before=self.state()
        if not isinstance(body,dict) or type(body.get('revision')) is not int or body['revision']!=before['revision']:
            fail()
        action=body.get('action')
        rows=before['servers']
        record=next((s for s in rows if s['id']==body.get('id')),None)
        secret=None
        committed=False
        try:
            if action=='add':
                name,url,token=(body.get(k,'') for k in ('name','url','token'))
                if (not isinstance(name,str) or not re.fullmatch(r'[^\x00-\x1f\x7f]{1,64}',name) or not name.strip()
                        or not isinstance(token,str) or not re.fullmatch(r'[!-~]{0,4096}',token)
                        or len(rows)>=16 or any(s['url']==url for s in rows)):
                    fail('mcp_invalid',422)
                endpoint(url)
                record=dict(id=new_id(),name=name.strip(),url=url,tools=[])
                if token:
                    secret=self.service.mcp.secrets.put('personal:'+self.service.store.installation_id+':mcp-out:'+record['id'],token)
                    record['secret']=secret
                rows.append(record)
            elif not record:
                fail()
            if action in ('add','refresh'):
                old={t['name']:t for t in record['tools']}
                try:
                    session=Session(self.service,record)
                    try:tools=session.discover()
                    finally:session.close()
                except ERRORS:
                    fail('mcp_unavailable')
                for name,tool in tools.items():
                    prev=old.get(name)
                    same=prev and prev['pin']==tool['pin']
                    tool.update(id=prev['id'] if same else new_id(),
                                enabled=bool(same and prev['enabled'] and tool['supported']),
                                changed=bool(prev and not same))
                record.update(tools=list(tools.values()),checked=time.time(),
                              protocol=session.headers['MCP-Protocol-Version'])
            elif action=='remove':
                rows.remove(record)
            elif action in ('allow','revoke'):
                tool=next((t for t in record['tools'] if t['id']==body.get('tool')),None)
                if not tool or not tool['supported'] or tool['enabled']==(action=='allow'):fail()
                tool.update(enabled=action=='allow',changed=False)
                # Removed grants can never make a previous version runnable again.
                if action=='revoke':tool['id']=new_id()
            else:
                fail('mcp_invalid',422)
            with self.lock,self.service.store.transaction() as c:
                if self.state(c)['revision']!=before['revision']:fail()
                if any(row['server']==record['id'] for row in self.workers.values()):
                    fail('mcp_busy')
                before['revision']+=1
                self.service.studio.write(KEY,before,c)
            committed=True
            if action=='remove' and record.get('secret'):
                self.service.mcp.secrets.delete(record['secret'])
            return self.view()
        finally:
            if secret and not committed:self.service.mcp.secrets.delete(secret)

    def catalog(self,c=None):
        for server in self.state(c)['servers']:
            for tool in server['tools']:
                if tool['enabled'] and tool['supported']:
                    yield server,tool

    def pin(self,entity,c=None):
        for server,tool in self.catalog(c):
            if tool['id']==entity:
                return server,tool
        fail('mcp_revoked',403)

    def operation(self,entity,c=None):
        server,tool=self.pin(entity,c)
        return dict(kind='mcp',entity=entity,version=1,name=server['name']+' · '+tool['name'],
                    state='approved',available=True,inputs=tool['inputs'],side_effects=True,
                    outputs={'result':tool['output'] or {},'json_text':{'type':'string'}},
                    requirements=[{'approval':'ask','destination':server['url']}],
                    definition_identity=dict(entity=entity,pin=tool['pin'],destination=server['url'],tool=tool['name']))

    def start(self,entity,operation,args,source,*,review=False,seconds=30):
        from jsonschema import Draft202012Validator
        from .database import encode
        validate('personal_id',operation)
        self.service.local_python._mutation()
        with self.lock:
            server,tool=self.pin(entity)
            if not isinstance(args,dict) or len(encode(args).encode())>32768 or not Draft202012Validator(tool['inputs']).is_valid(args):
                fail('mcp_arguments',422)
            key='mcp-call/'+operation
            identity=digest([entity,args,source,review])
            old=self.service.studio.read(key)
            if old:
                if old['request']!=identity:fail()
                return self.status(operation)
            row=dict(id=operation,entity=entity,request=identity,server=server['id'],source=source,
                     url=server['url'],tool=tool['name'],pin=tool['pin'],created_at=time.time(),
                     state='awaiting_approval' if review else 'approved',end_confirmed=False)
            if review:
                row['arguments']=deepcopy(args)
                self.service.studio.write(key,row)
            else:
                self._launch(row,args,seconds)
            return row

    def decide(self,operation,body):
        self.service.local_python._mutation()
        if not isinstance(body,dict):fail('mcp_confirmation')
        with self.service.studio.lock,self.lock:
            row=self.status(operation)
            if (row['state']!='awaiting_approval' or body.get('request')!=row['request']
                    or type(body.get('approve')) is not bool):fail('mcp_confirmation')
            if not body['approve']:
                return self.cancel(operation)
            run=self.service.studio.read('studio-run/'+row['source'])
            if (not run or run['cancel_requested'] or run['end_confirmed']
                    or not any(s.get('child_id')==operation and not s['end_confirmed'] for s in run['steps'])):
                fail('mcp_confirmation')
            remaining=run['effective_budgets']['seconds']-(time.time()-run.get('attempt_started_at',run['created_at']))
            if remaining<=0:fail('mcp_confirmation')
            self.pin(row['entity'])
            self._launch(row,row.pop('arguments'),remaining)
            return {'accepted':True}

    def _launch(self,row,args,seconds):
        if self.closing or len(self.workers)>=4:fail('mcp_busy')
        op=row['id']
        row.update(state='running',approved_at=time.time())
        thread=threading.Thread(target=self._call,args=(deepcopy(row),deepcopy(args),min(30,seconds)),
                                name='splime-mcp-call',daemon=True)
        self.service.studio.write('mcp-call/'+op,row)
        self.workers[op]={'thread':thread,'server':row['server'],'cancel':False}
        thread.start()

    def _call(self,row,args,seconds):
        from .mcp_transport import Session
        op=row['id']
        sent=False
        session=None
        try:
            server,tool=self.pin(row['entity'])
            session=Session(self.service,server,seconds)
            fresh=session.discover().get(tool['name'])
            if not fresh or fresh['pin']!=row['pin'] or not fresh['supported']:
                fail('mcp_revoked')
            with self.lock:
                self.pin(row['entity'])
                if self.workers[op]['cancel'] or self.closing:
                    row.update(state='cancelled',end_confirmed=True)
                    return
                row['dispatched_at']=time.time()
                self.service.studio.write('mcp-call/'+op,row)
                sent=True
            data=session.call(tool,args)
            row.update(state='succeeded',end_confirmed=True,result=data)
        except (PythonFailure,*ERRORS) as exc:
            uncertain=sent and getattr(exc,'code',None)!='mcp_tool_error'
            row.update(state='unknown' if uncertain else 'failed',end_confirmed=not uncertain,
                       error_code=getattr(exc,'code','mcp_unavailable'),
                       error=('No confirmed MCP result. The request was not replayed.' if uncertain else
                              exc.public_message if isinstance(exc,PythonFailure) else 'MCP connection failed.'))
        finally:
            try:
                if session:session.close()
            finally:
                with self.lock:
                    row.update(finished_at=time.time())
                    self.service.studio.write('mcp-call/'+op,row)
                    self.workers.pop(op,None)
                self.service.scheduler.wake()

    def status(self,operation):
        validate('personal_id',operation)
        with self.lock:
            row=self.service.studio.read('mcp-call/'+operation)
            if not row:fail('mcp_confirmation')
            if row['state']=='running' and operation not in self.workers:
                row.update(state='unknown',end_confirmed=False,error='No confirmed MCP result. The request was not replayed.')
            return row

    def cancel(self,operation):
        with self.lock:
            row=self.status(operation)
            if row['state']=='awaiting_approval':
                row.pop('arguments',None)
                row.update(state='cancelled',end_confirmed=True,finished_at=time.time())
                self.service.studio.write('mcp-call/'+operation,row)
            if operation in self.workers:self.workers[operation]['cancel']=True
            return row

    def close(self):
        with self.lock:
            self.closing=True
            workers=list(self.workers.values())
        for w in workers:
            w['thread'].join(32)
            if w['thread'].is_alive():raise RuntimeError('Pending MCP request')
