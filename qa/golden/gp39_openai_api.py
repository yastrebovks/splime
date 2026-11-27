#!/usr/bin/env python3
"""Draft B6 contract: official client, local tokens and positive native END."""
import json,os,secrets,time
from pathlib import Path
from openai import OpenAI,AuthenticationError,PermissionDeniedError,APIError
from support import Personal,main,operation,wait
from model_support import prepare,PROFILE

def connection(app,profiles):
    saved=app.request('/model-api/connections',{'operation_id':operation(),'name':'Official OpenAI SDK',
                       'profiles':profiles,'operations':['chat','embeddings'],'expires_seconds':300})
    config=app.request('/model-api/connections/'+saved['id']+'/config')
    return saved,OpenAI(base_url=config['base_url'],api_key=config['api_key'],max_retries=0,timeout=180)

def ended(app,identity):
    entity=identity.removeprefix('chatcmpl-').removeprefix('embd-')
    result=wait(lambda:app.request('/local-ai/generations/'+entity),lambda g:g['state'] in {'succeeded','failed','cancelled','unknown'},seconds=12)
    assert result['request_end_confirmed'] and result['state']!='unknown',result
    return result

def check():
    measurements=[]
    with Personal() as app:
        prepare(app);prepare(app,'qwen3-embedding-0.6b')
        resources=app.request('/resources')
        app.request('/resource-policy',{'schema_version':1,'operation_id':operation(),'expected_revision':resources['policy']['revision'],
                    'limits':{**resources['resource_presets']['balanced'],'memory_cap_bytes':65<<30}},method='PATCH')
        scope,client=connection(app,[PROFILE,'qwen3-embedding-0.6b'])
        limited=app.request('/model-api/connections',{'operation_id':operation(),'name':'Chat only',
                            'profiles':[PROFILE],'operations':['chat'],'expires_seconds':300})
        limited_cfg=app.request('/model-api/connections/'+limited['id']+'/config')
        with OpenAI(base_url=limited_cfg['base_url'],api_key=limited_cfg['api_key'],max_retries=0,timeout=30) as scoped:
            assert [m.id for m in scoped.models.list()]==[PROFILE]
            for request in [lambda:scoped.chat.completions.create(model='qwen3.6-35b-a3b',messages=[{'role':'user','content':'Hello.'}]),
                            lambda:scoped.embeddings.create(model='qwen3-embedding-0.6b',input='A note')]:
                try:request()
                except PermissionDeniedError:pass
                else:raise AssertionError('A request outside the model/operation scope was accepted')
        assert not any(m.get('profile_id')=='qwen3.6-35b-a3b' and m.get('state')!='unloaded' for m in app.request('/local-ai/runtime')['models'])
        assert {m.id for m in client.models.list()}=={PROFILE,'qwen3-embedding-0.6b'}
        prompt=[{'role':'user','content':'Reply with hello.'}]
        start=time.monotonic();plain=client.chat.completions.create(model=PROFILE,messages=prompt,max_tokens=32)
        assert plain.choices[0].message.content and plain.usage.total_tokens>0
        measurements.append({'case':'plain','seconds':time.monotonic()-start,'native':ended(app,plain.id)})
        start=time.monotonic();parts=[];identity=None;api_ttft=None
        with client.chat.completions.create(model=PROFILE,messages=prompt,max_tokens=32,stream=True,stream_options={'include_usage':True}) as stream:
            for chunk in stream:
                identity=chunk.id
                if chunk.choices:
                    text=chunk.choices[0].delta.content or ''
                    if text and api_ttft is None:api_ttft=time.monotonic()-start
                    parts.append(text)
        assert ''.join(parts).strip()
        measurements.append({'case':'stream','seconds':time.monotonic()-start,'api_ttft_seconds':api_ttft,'native':ended(app,identity)})
        token='canary-'+secrets.token_hex(4)
        schema={'type':'object','properties':{'value':{'type':'string','enum':[token]}},'required':['value'],'additionalProperties':False}
        structured=client.chat.completions.create(model=PROFILE,messages=[{'role':'user','content':'Return the constrained object.'}],max_tokens=128,
                      response_format={'type':'json_schema','json_schema':{'name':'canary','strict':True,'schema':schema}})
        assert json.loads(structured.choices[0].message.content)=={'value':token};ended(app,structured.id)
        tool=client.chat.completions.create(model=PROFILE,messages=[{'role':'user','content':'Call record_note with the permitted value. Do not answer with prose.'}],
              tools=[{'type':'function','function':{'name':'record_note','description':'Record one note.','parameters':schema}}],max_tokens=128)
        calls=tool.choices[0].message.tool_calls
        assert len(calls)==1 and calls[0].function.name=='record_note' and json.loads(calls[0].function.arguments)=={'value':token}
        ended(app,tool.id)
        embeddings=client.embeddings.create(model='qwen3-embedding-0.6b',input=['orchid','brook'])
        assert len(embeddings.data)==2 and all(len(row.embedding)==1024 for row in embeddings.data)
        invalid=OpenAI(base_url=str(client.base_url),api_key='wrong',max_retries=0)
        try:invalid.models.list()
        except AuthenticationError:pass
        else:raise AssertionError('Wrong token accepted')
        finally:invalid.close()
        live=client.chat.completions.create(model=PROFILE,messages=[{'role':'user','content':'List one hundred unusual place names with descriptions.'}],max_tokens=1024,stream=True)
        identity=None
        for chunk in live:
            identity=chunk.id
            if chunk.choices and (chunk.choices[0].delta.content or getattr(chunk.choices[0].delta,'reasoning_content',None)):break
        assert identity;live.close();disconnected=ended(app,identity)
        assert disconnected['state']=='cancelled'
        # Revocation also drains an already generating request, not just later reads.
        live=client.chat.completions.create(model=PROFILE,messages=[{'role':'user','content':'List one hundred unusual place names with descriptions.'}],max_tokens=1024,stream=True)
        identity=None
        for chunk in live:
            identity=chunk.id
            if chunk.choices and chunk.choices[0].delta.content:break
        assert identity
        current=app.request('/local-ai/generations/'+identity.removeprefix('chatcmpl-'))
        assert current['state']=='generating' and not current['request_end_confirmed']
        app.request('/model-api/connections/'+scope['id']+'/revoke',{'operation_id':operation()})
        try:
            for _ in live:pass
        except APIError:pass  # SSE error after HTTP200; never a successful final chunk.
        finally:live.close()
        revoked=ended(app,identity);assert revoked['state']=='cancelled'
        try:client.models.list()
        except AuthenticationError:pass
        else:raise AssertionError('Revoked token accepted')
        client.close()
        out=Path(os.environ['SPL_GOLDEN_EVIDENCE']);out.mkdir(parents=True,exist_ok=True)
        (out/'gp39-openai-api.json').write_text(json.dumps({'measurements':measurements,'disconnect':disconnected,'active_revoke':revoked,'wrong_and_revoked_refused':True,'model_and_operation_scope_refused':True},indent=2))
if __name__=='__main__':main(39,check)
