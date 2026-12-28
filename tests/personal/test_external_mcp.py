"""Real loopback MCP peer. No model, process launch, outbound network or shell."""
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from threading import Thread
import json
import time
import pytest
from .test_process_graph import python_service,saved,graph,finish,new_id,PythonFailure
from .test_agents import publish,approve,NativeBackend


@pytest.fixture
def peer():
    log=[]
    tool=dict(name='measure',description='Return a metric <b>as text</b>',
              inputSchema={'type':'object','properties':{'data':{'type':'integer'}},'required':['data'],'additionalProperties':False},
              outputSchema={'type':'object','properties':{'metric':{'type':'integer'}},'required':['metric']})
    class Peer(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def reply(self,status,data=b'',mime='application/json'):
            self.send_response(status)
            self.send_header('Content-Type',mime)
            self.send_header('Content-Length',str(len(data)))
            self.send_header('Mcp-Session-Id','local-session')
            self.end_headers()
            self.wfile.write(data)
        def do_DELETE(self):
            log.append(('delete',{},self.headers))
            self.reply(204)
        def do_POST(self):
            req=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            method=req['method']
            log.append((method,req,self.headers))
            if self.path=='/redirect':
                return self.reply(302)
            if method=='initialize':
                result=dict(protocolVersion='2025-06-18',capabilities={'tools':{}},serverInfo={'name':'Test','version':'1'})
            elif method=='notifications/initialized':
                return self.reply(202)
            elif method=='tools/list':
                result={'tools':[tool]} if req['params'] else {'tools':[],'nextCursor':'next'}
            elif method=='tools/call':
                if self.path=='/drop':return
                result={'content':[],'structuredContent':{'metric':'bad' if self.path=='/bad' else req['params']['arguments']['data']**2}}
            raw=json.dumps(dict(jsonrpc='2.0',id=req['id'],result=result)).encode()
            if method=='tools/list':self.reply(200,b': progress\n\ndata: '+raw+b'\n\n','text/event-stream')
            else:self.reply(200,raw)
    server=ThreadingHTTPServer(('127.0.0.1',0),Peer)
    t=Thread(target=server.serve_forever,kwargs={'poll_interval':.02},daemon=True)
    t.start()
    try:yield f'http://127.0.0.1:{server.server_port}',tool,log
    finally:
        server.shutdown();server.server_close();t.join()


def connect(s,peer,path='/mcp'):
    client=s.external_mcp
    row=client.edit(dict(action='add',name='Analytics',revision=0,url=peer[0]+path,token='fixture-token'))
    assert not list(client.catalog()) and 'fixture-token' not in json.dumps(row)
    assert [e[0] for e in peer[2]]==['initialize','notifications/initialized','tools/list','tools/list','delete']
    assert peer[2][2][2]['MCP-Protocol-Version']=='2025-06-18'
    assert peer[2][2][2]['Mcp-Session-Id']=='local-session'
    assert peer[2][2][2]['Authorization']=='Bearer fixture-token'
    server=row['servers'][0]
    entity=server['tools'][0]['id']
    client.edit(dict(action='allow',id=server['id'],tool=entity,revision=1))
    assert s.processes.operations('measure')['items'][0]['entity']==entity
    return entity


def wait(client,op):
    deadline=time.monotonic()+4
    while time.monotonic()<deadline:
        row=client.status(op)
        if row['state']!='running':return row
        time.sleep(.01)
    raise AssertionError('timeout')


@pytest.mark.parametrize('action',['approve','reject','drift','cancel','revoke'])
def test_studio(python_service,peer,action):
    s=python_service.service
    client=s.external_mcp
    entity=connect(s,peer)
    value=graph([dict(kind='mcp',id='measure',entity=entity,bindings={'data':{'value':7}})],
        outputs={'score':{'schema':{'type':'object'},'binding':{'step':{'id':'measure','output':'result'}}}})
    item=saved(s,value)
    with pytest.raises(PythonFailure,match='mcp_confirmation'):
        s.processes.snapshot(item['id'],{},scheduled=True)
    args=dict(operation_id=new_id())
    run=s.processes.start(item['id'],args)
    s.studio.tick()
    current=s.processes.run(run['id'])['steps'][0]
    review=current['mcp_review']
    assert review['arguments']=={'data':7} and not any(t[0]=='tools/call' for t in peer[2])
    op=current['child_id']
    with pytest.raises(PythonFailure):
        client.decide(op,dict(request='old',approve=True))
    if action=='cancel':s.processes.cancel(run['id'])
    elif action=='revoke':
        client.edit(dict(action='revoke',id=client.view()['servers'][0]['id'],tool=entity,revision=2))
        with pytest.raises(PythonFailure,match='mcp_revoked'):client.decide(op,dict(request=review['request'],approve=True))
        s.processes.cancel(run['id'])
    else:
        if action=='drift':peer[1]['description']='changed'
        client.decide(op,dict(request=review['request'],approve=action!='reject'))
    with pytest.raises(PythonFailure):client.decide(op,dict(request=review['request'],approve=True))
    final=finish(s,run['id'])
    assert s.processes.start(item['id'],args)['id']==run['id']
    assert (final['state']=='succeeded')==(action=='approve')
    assert sum(v[0]=='tools/call' for v in peer[2])==int(action=='approve')
    if action=='approve':assert final['steps'][0]['result']=={'metric':49}
    if action=='drift':
        server=client.view()['servers'][0]
        row=client.edit(dict(action='refresh',id=server['id'],revision=2))
        assert row['servers'][0]['tools'][0]['changed'] and not list(client.catalog())


@pytest.mark.parametrize('path',['/drop','/bad','/mcp'])
def test_call_receipt(python_service,peer,path):
    s=python_service.service
    entity=connect(s,peer,path)
    client=s.external_mcp
    with pytest.raises(PythonFailure):client.start(entity,new_id(),{'data':'abc'},'test')
    op=new_id()
    client.start(entity,op,{'data':9},'test')
    row=wait(client,op)
    assert row['state']==('succeeded' if path=='/mcp' else 'unknown')
    assert row['end_confirmed']==(path=='/mcp')
    assert client.start(entity,op,{'data':9},'test')==row
    assert sum(t[0]=='tools/call' for t in peer[2])==1


@pytest.mark.parametrize('decision',['approve','deny'])
def test_agent(python_service,peer,monkeypatch,decision):
    s=python_service.service
    entity=connect(s,peer)
    tool=dict(name='measure',engine='mcp',approval='ask',entity=entity)
    with pytest.raises(PythonFailure):publish(s,tools=[dict(tool,approval='auto')])
    a=approve(s,publish(s,tools=[tool]))
    assert not any('agent_' in t['name'] for t in NativeBackend(s).call('catalog',{})['tools'])
    pinned=s.agents._pin(a)
    r=s.agents._new_run(pinned,'hello',caller={'kind':'owner'})
    r.update(state='running',phase='tools',calls=[{'id':'agent-call','name':'measure','arguments':{'data':6}}])
    s.agents._save(r)
    monkeypatch.setattr(s.agents,'_launch',lambda entity:None)
    s.agents._tools(r['id'])
    pending=s.agents._read(r['id'])
    proposal=pending['pending']
    assert proposal['review']['destination']==peer[0]+'/mcp'
    assert not any(t[0]=='tools/call' for t in peer[2])
    from uuid import uuid4
    data=dict(operation_id=str(uuid4()),expected_revision=pending['revision'],pending_id=proposal['id'],
              pending_digest=proposal['digest'],decision=decision)
    s.agents.decision(r['id'],data)
    s.agents._tools(r['id'])
    final=s.agents._read(r['id'])
    assert final['usage']['tool_calls']==int(decision=='approve')
    assert '36' in str(final['messages'][-1]) if decision=='approve' else 'denied' in str(final['messages'][-1])
    s.agents.decision(r['id'],data)
    assert sum(t[0]=='tools/call' for t in peer[2])==int(decision=='approve')


def test_url_and_protocol(python_service,peer):
    from spl.personal.mcp_transport import endpoint,compatible
    for bad in ['http://example.com','https://a:b@example.com','ftp://localhost','https://example.org#path','https://example.org?a=b']:
        with pytest.raises(PythonFailure):endpoint(bad)
    assert not compatible({'type':'object','properties':{'a':{'$ref':'https://example.org'}}})
    client=python_service.service.external_mcp
    with pytest.raises(PythonFailure):client.edit(dict(action='add',url=peer[0]+'/redirect',name='Redirect',revision=0))
    assert not client.view()['servers']


def test_search_has_no_authority(python_service,peer):
    from spl.personal.task_discovery import discover
    s=python_service.service
    entity=connect(s,peer)
    found=discover(s,{'goal':'measure'},1)
    assert found['proof']
    row=next(v for v in found['items'] if v.get('entity')==entity)
    assert row['kind']=='mcp' and not row['available']
    assert not any(event[0]=='tools/call' for event in peer[2])


def test_ambiguous_result_stops_without_replay(python_service,peer):
    s=python_service.service
    entity=connect(s,peer,'/drop')
    item=saved(s,graph([dict(kind='mcp',id='measure',entity=entity,bindings={'data':{'value':4}})],
        outputs={'score':{'schema':{'type':'object'},'binding':{'step':{'id':'measure','output':'result'}}}}))
    r=s.processes.start(item['id'],dict(operation_id=new_id()))
    s.studio.tick()
    first=s.processes.workspace(r['id'])['steps'][0]
    client=s.external_mcp
    client.decide(first['child_id'],dict(approve=True,request=first['mcp_review']['request']))
    assert wait(client,first['child_id'])['state']=='unknown'
    s.studio.tick()
    s.studio.tick()
    state=s.processes.run(r['id'])
    assert state['state']=='outcome_unknown' and not state['end_confirmed']
    assert s.processes.cancel(r['id'])['state']=='outcome_unknown'
    assert r['id'] not in s.studio.active
    with pytest.raises(PythonFailure):
        s.processes.retry(r['id'],dict(operation_id=new_id(),confirm_effect_retry=True))
    assert sum(event[0]=='tools/call' for event in peer[2])==1
