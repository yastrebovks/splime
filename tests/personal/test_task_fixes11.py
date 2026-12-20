"""Fixes11 regression tests. Real loopback HTTP, no API key or local model."""
import ast
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
import sys
from threading import Thread
import time

import pytest

from spl.personal import task_observations,task_lineage,remote_profiles
from spl.personal.chat import endpoint
from spl.personal.local_python.service import PythonFailure
from spl.personal.validation import new_id
from .test_local_python import python_service
from .test_process_graph import graph,step,saved,finish,function
from .test_task_fixes10 import resolve,intent
from .test_task_chat import decide


def test_one_span_cannot_authorize_two_operations():
    s='Прибавь к минимуму 5.'
    action=intent(s,'add',operand='5')
    with pytest.raises(PythonFailure):
        resolve(s,[action,action])
    assert resolve(s+' '+s,[action,action])['task_conditions'][0]['value']==30


@pytest.mark.parametrize('text,expected',[
    ('Сравни первый и третий запуски',[1,3]),('Медиана в 1-м и 3-м запусках?',[1,3]),
    ('Compare the last two runs',[3,4]),('Compare runs 1 and 3',[1,3]),
    ('Compare the first and third runs',[1,3]),('Сравни 1-й и 8-й запуски',[]),
    ('Compare groups 1 and 3 in the last run',[4]),('Compare runs 1, 2 and 3',[]),
    ('Compare these runs',[]),('Сравни последние два запуска',[3,4])])
def test_history_pair(text,expected):
    ctx={'interpret':{'run_refs':[dict(number=i) for i in range(1,5)]}}
    q=task_observations.query({},text)
    assert [r['number'] for r in task_observations.reference_list(None,ctx,q)]==expected


@pytest.mark.parametrize('body,reads',[
    ('with client.artifacts.open(ref) as f:\n        return f.name',False),
    ('with client.artifacts.open(ref) as f:\n        tmp=f.read()\n    return 1',False),
    ('unused=list(client.artifacts.rows(ref))\n    return 1',False),
    ('rows=list(client.artifacts.rows(ref))\n    rows=[]\n    return len(rows)',False),
    ('with client.artifacts.open(ref) as f:\n        tmp=f.read()\n    return len(tmp)',True),
    ('rows=list(client.artifacts.rows(ref))\n    return len(rows)',True)])
def test_data_dependency(body,reads):
    fn=ast.parse('def load(ref: str):\n    from splime_task import client\n    '+body).body[0]
    assert list(task_lineage.readers(fn))==(['ref'] if reads else [])


@pytest.fixture
def provider(python_service):
    s=python_service.service
    requests=[]
    replies=[]
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):
            assert self.path=='/v1beta/openai/chat/completions'
            assert self.headers['Authorization']=='Bearer synthetic-test-key'
            body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            requests.append(body)
            reply=replies.pop(0) if replies else 429
            if isinstance(reply,int):
                self.send_error(reply,'synthetic-test-key')
                return
            if isinstance(reply,tuple):
                name,args=reply
                call=dict(index=0,id='call_one',type='function',function=dict(name=name,arguments=json.dumps(args)))
                delta=dict(tool_calls=[call])
                reason='tool_calls'
            else:
                delta=dict(content=reply if isinstance(reply,str) else json.dumps(reply))
                reason='stop'
            event=dict(choices=[dict(index=0,delta=delta,finish_reason=reason)])
            self.send_response(200)
            self.send_header('Content-Type','text/event-stream')
            self.end_headers()
            self.wfile.write(('data: '+json.dumps(event)+'\n\ndata: [DONE]\n\n').encode())
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    worker=Thread(target=server.serve_forever,args=(.025,),daemon=True)
    worker.start()
    try:
        def connect(**kwargs):
            return s.chats.add_provider(dict(name='Cloud',api_key='synthetic-test-key',
                base_url=f'http://127.0.0.1:{server.server_port}/v1beta/openai/',**kwargs))
        yield s,connect,requests,replies
    finally:
        server.shutdown()
        server.server_close()
        worker.join(2)


def wait(s,c):
    end=time.monotonic()+10
    while time.monotonic()<end:
        current=s.chats.get(c['id'])
        if not current['active']:return current
        time.sleep(.02)
    raise AssertionError('Conversation did not complete')


@pytest.mark.parametrize('protocol',['openai','minimal','compatible'])
def test_no_local_model_required(provider,protocol):
    s,connect,requests,replies=provider
    p=connect(protocol=protocol,planning='json')
    c=s.chats.create(dict(backend='remote',model='test',provider_id=p['id'],task_mode=True))
    assert not requests and 'synthetic-test-key' not in str(s.chats.providers())
    from .test_sources import upload
    ref=upload(s.sources,b'column\nPRIVATE_TEST_MARKER\n','secret-name.csv')['media_ref']
    def send():
        return s.chats.send(c['id'],dict(operation_id=new_id(),text='Count data rows in this CSV.',attachments=[ref]))
    with pytest.raises(PythonFailure) as e:send()
    assert e.value.code=='remote_tools_not_allowed' and not requests
    s.chats.update(c['id'],dict(allow_remote_tools=True,confirm_remote_tools=True))
    replies.append(dict(question='',title='Count rows',stages=[dict(role='compute',goal='Count data rows',expected='Row count',needs=[])],limits=[]))
    c=wait(s,send())
    assert c['task']['phase']=='review',str(c['messages'][-1].get('error'))+str(c['task'].get('rejected'))
    assert len(requests)==1 and not s.chats.agent_models
    wire=requests[0]
    assert 'JSON' in wire['messages'][0]['content'] and 'tools' not in wire
    assert ('max_completion_tokens' in wire)==(protocol=='openai')
    assert ('response_format' in wire)==(protocol!='minimal')
    assert 'synthetic-test-key' not in str(c)+str(requests)
    python=s.local_python
    python.setup(dict(operation_id=new_id()))
    c=decide(s,c,'approve')
    replies.append(('propose_function',dict(source='def calculate(n: int) -> int:\n    return n ** 2\n',dependencies=[],mode='draft')))
    replies.append(('propose_function',dict(source="def count(file1: str) -> int:\n    from splime_task import client\n    with client.artifacts.open(file1,'r') as f:\n        return sum(1 for row in f)-1\n",dependencies=[],mode='draft')))
    c=wait(s,decide(s,c,'create',kind='function',decline_reuse=True))
    assert c['task']['phase']=='draft',str(c['messages'][-1].get('error'))
    assert c['task_review']['state']=='draft' and not python.list('tasks')
    assert 'PRIVATE_TEST_MARKER' not in str(requests) and 'secret-name.csv' not in str(requests)
    assert len(requests)==3 and [r['function']['name'] for r in requests[-1]['tools']]==['propose_function']
    if protocol!='openai':return
    draft=c['task_review']
    review=s.code_placements.review(draft['id'],dict(source_digest=draft['source_digest'],consent_metadata_lookup=True))
    approved=s.code_placements.approve(draft['id'],dict(operation_id=new_id(),source_digest=draft['source_digest'],
        review_id=review['id'],review_digest=review['digest'],confirmations=['host_generated_code']))
    ready=decide(s,c,'connect',entity=approved['id'])
    assert ready['task']['phase']=='ready'
    started=decide(s,ready,'run')
    result=finish(s,started['task']['run_id'])
    assert result['state']=='succeeded' and result['steps'][0]['result']==1
    done=s.chats.get(c['id'])
    sid=done['task']['plan']['steps'][0]['id']
    stored=decide(s,done,'save',name='Row count',outputs=[sid],parameters=[])
    assert stored['task']['published']['version'] and len(requests)==3
    assert stored['task']['published']['replay']==dict(known=True,model_steps=[])
    question='What was the result of the last run?'
    fact=dict(property='value',run='latest',version='',successful=False)
    replies.append(dict(intents=[intent(question,'question',sid,'',fact=fact)],question='',decision=''))
    restored=wait(s,s.chats.send(c['id'],dict(text=question,operation_id=new_id())))
    assert len(requests)==4 and restored['messages'][-1]['state']=='succeeded',restored['messages'][-1].get('error')
    assert '1' in restored['messages'][-1]['content'] and restored['task']['phase']=='saved'
    assert 'PRIVATE_TEST_MARKER' not in str(requests)
    stored=restored
    s.chats.delete_provider(p['id'])
    second=upload(s.sources,b'column\none\ntwo\n','another.csv')['media_ref']
    repeat=decide(s,stored,'repeat',files=[second])
    result=finish(s,repeat['task']['run_id'])
    assert result['state']=='succeeded' and result['steps'][0]['result']==2 and len(requests)==4


def test_manual_mixed_process(provider,python_service,monkeypatch):
    s,connect,requests,replies=provider
    with pytest.raises(PythonFailure):connect(studio_model='writer')
    assert not s.chats.providers()
    p=connect(studio_model='writer',confirm_studio=True,protocol='minimal')
    key=next(remote_profiles.catalog(s))['id']
    monkeypatch.setattr(python_service.environment,'function',lambda _:(sys.executable,[],None))
    f=function(python_service,"'count '+str(n*n)",annotation='str')
    b=dict(id='draft',kind='text',profile=key,bindings=dict(task=dict(step=dict(id='square',output='result'))),reuse='never')
    item=saved(s,graph([step('square',f,3),b],outputs=dict(answer=dict(schema=dict(type='string'),binding=dict(step=dict(id='draft',output='text'))))))
    ident=item['id']
    body=dict(operation_id=new_id(),inputs={})
    with pytest.raises(PythonFailure) as e:s.processes.start(ident,body)
    assert e.value.code=='remote_studio_consent'
    body['remote_profiles']=[key]
    with pytest.raises(PythonFailure):s.processes.snapshot(ident,body,scheduled=True)
    with pytest.raises(PythonFailure):s.processes.snapshot(ident,body,agent_context={})
    assert not requests
    replies.append('Nine')
    accepted=s.processes.start(ident,body)
    result=finish(s,accepted['id'])
    assert result['state']=='succeeded',str(result['error'])+str([r.get('error') for r in result['steps']])
    assert len(requests)==1 and requests[0]['model']=='writer'
    assert 'count 9' in str(requests[0]) and 'synthetic-test-key' not in str(result)
    assert s.processes.start(ident,body)['id']==result['id']
    s.chats.delete_provider(p['id'])
    with pytest.raises(PythonFailure):s.studio.verify_snapshot(result['snapshot'])
    assert len(requests)==1
    from spl.personal.task_discovery import discover
    # Removing one external step must not hide or block unrelated local functions.
    library=discover(s,{'goal':'Square'},0)
    assert library['proof'] and any(item.get('entity')==f['id'] for item in library['items'])
    # Rebinding is a separate version and old grants never carry over.
    new=connect(studio_model='other-writer',confirm_studio=True,protocol='openai')
    replacement=next(remote_profiles.catalog(s))['id']
    assert replacement!=key and new['id']!=p['id']
    draft=s.processes.command(ident,dict(operation_id=new_id(),expected_revision=item['draft_revision'],
            changes=[dict(op='replace_step',id='draft',step=dict(b,profile=replacement))]))
    version=s.processes.save(ident,dict(operation_id=new_id(),expected_revision=draft['draft_revision']))
    assert version['saved_version']==2 and s.processes.get(ident,1)['graph']['steps'][-1]['profile']==key
    with pytest.raises(PythonFailure):s.processes.start(ident,dict(body,operation_id=new_id(),version=2))
    assert len(requests)==1
    replies.append('Other response')
    other=s.processes.start(ident,dict(body,operation_id=new_id(),version=2,remote_profiles=[replacement]))
    assert finish(s,other['id'])['state']=='succeeded'
    assert len(requests)==2 and requests[1]['model']=='other-writer'


@pytest.mark.parametrize('status,code',[(401,'remote_auth'),(429,'remote_limit')])
def test_no_fallback_or_echo(provider,status,code):
    s,connect,requests,replies=provider
    p=connect()
    c=s.chats.create(dict(backend='remote',model='test',provider_id=p['id']))
    replies.append(status)
    c=wait(s,s.chats.send(c['id'],dict(operation_id=new_id(),text='Hello')))
    assert c['messages'][-1]['error_code']==code and len(requests)==1
    assert 'synthetic-test-key' not in str(c)
    assert endpoint('https://api.example.org')[1]=='/v1'


def test_remote_question_reentry_and_closed_tab(provider):
    s,connect,requests,replies=provider
    p=connect(protocol='openai',planning='json')
    c=s.chats.create(dict(backend='remote',model='vendor/model-v2',provider_id=p['id'],task_mode=True))
    s.chats.update(c['id'],dict(allow_remote_tools=True,confirm_remote_tools=True))
    replies.append(dict(question='Какие темы включить?',decision='topics',options=[]))
    c=s.chats.send(c['id'],dict(operation_id=new_id(),text='Сначала уточни темы, потом составь план выступления.'))
    entity=c['active']
    def settled():
        until=time.monotonic()+9
        while time.monotonic()<until:
            if entity not in s.agents.threads:return s.agents._read(entity)
            time.sleep(.04)
        raise AssertionError('Worker is still active')
    run=settled()
    assert run['state']=='waiting_for_answer' and entity not in s.chats.agent_models,run.get('error')
    q=run['pending']
    replies.append(dict(question='',title='План выступления',stages=[dict(role='report',goal='Перечислить темы о планетах',expected='Список тем',needs=[])],limits=[]))
    s.chats.answer(c['id'],dict(run_id=entity,operation_id=new_id(),expected_revision=run['revision'],pending_id=q['id'],pending_digest=q['digest'],text='Расскажи про планеты.'))
    assert settled()['state']=='succeeded'
    assert len(requests)==2 and entity not in s.chats.agent_models
    assert 'планеты' in requests[-1]['messages'][1]['content']
    assert 'Write all user-facing text in Russian.' in requests[-1]['messages'][0]['content']
    assert s.chats.get(c['id'])['task']['phase']=='review'


def test_probes_are_explicit_scoped_and_never_run_tools(provider):
    s,connect,requests,replies=provider
    p=connect(protocol='openai',planning='json')
    test=dict(model='m1',feature='text',confirm=False)
    with pytest.raises(PythonFailure):s.chats.probe_model(p['id'],test)
    assert not requests
    replies.extend(['OK',{'answer':'OK'},('verify_format',{'answer':'OK'}),429])
    for feature in ('text','json','tools'):
        result=s.chats.probe_model(p['id'],dict(test,confirm=True,feature=feature))
        assert result['passed'],result
    failed=s.chats.probe_model(p['id'],dict(test,confirm=True,model='m2'))
    assert not failed['passed'] and failed['code']=='remote_limit'
    assert len(s.chats.providers()[0]['probes'])==len(requests)==4
    assert all(len(r['messages'])==1 and r['max_completion_tokens']==256 for r in requests)
    assert not s.chats.list() and not s.local_python.list('tasks')


def test_file_free_proposal_never_claims_input_or_weakens_execution():
    op=dict(kind='function',available=True,inputs={'properties':{},'required':[]})
    row=dict(id='read',bindings={},recommendation='confirmed',_sole=True)
    assert task_lineage.independent(op,row)
    for change in [dict(role='compute'),dict(depends=[]),dict(recommendation=''),dict(_preserve=True)]:
        assert list(task_lineage.issues(op,dict(row,**change),{'file1':{}}))
    wrong=dict(op,inputs=dict(properties={'ref':{'type':'string'}},required=['ref']))
    graph=dict(fields=[dict(id='file1',type='file')],task_context=dict(dialogue={}),
               steps=[dict(id='read',bindings=dict(ref=dict(field='file1')))])
    with pytest.raises(PythonFailure):
        task_lineage.check_graph(graph,{'read':wrong})
