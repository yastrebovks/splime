"""Real process outputs, bounded transport, artifact grants and safe fallback."""
from copy import deepcopy
import json
import base64
import sys

import pytest

from spl.personal.local_python.service import PythonFailure
from spl.personal.result_presentation import declaration,PREVIEW_BYTES,Preview
from spl.personal.validation import new_id
from .test_local_python import python_service,source
from .test_process_graph import graph,saved,finish


def test_nested_preview_exhaustion_preserves_exact_parent_keys():
    original={'parent':{'measured_values':['x'*1024]*50},'count':9}
    preview=Preview(64);value=preview.value(original)
    assert set(value)=={'parent'} and set(value['parent'])=={'measured_values'}
    assert preview.truncated and original['count']==9
    # Even a child's own bookkeeping exhausting the remaining budget cannot
    # turn a known parent into an invented empty-string field.
    short=Preview(16);assert set(short.value({'parent':'child'}))=={'parent'}
    assert short.truncated


def test_unicode_preview_keys_are_reserved_before_children_and_never_collide():
    key='ключ'*8;original={key:{'payload':'я'*4096},'retained':3}
    preview=Preview(80);value=preview.value(original)
    assert set(value)=={key} and preview.truncated
    assert '' not in value and len(json.dumps(value,ensure_ascii=False).encode())<256
    prefix='a'*120;oversized={prefix+'1':1,prefix+'2':2,'count':3}
    bounded=Preview(512);assert bounded.value(oversized)=={'count':3}
    assert bounded.truncated and len(oversized)==3


def execute(p,value=None,*,code=None,annotation=None,outputs=None):
    s=p.service;p.setup({'operation_id':new_id()})
    annotation=annotation or {dict:'dict',list:'list',str:'str',int:'int',float:'float',bool:'bool'}[type(value)]
    f=p.save(source(source=code or 'def public() -> '+annotation+':\n    return '+repr(value)+'\n',side_effects=False))
    f=p.approve(f['id'],{'operation_id':new_id(),'source_digest':f['source_digest']})
    item=saved(s,graph([{'id':'actual','kind':'function','entity':f['id'],'bindings':{}}],outputs=outputs or {'answer':{'schema':f.get('output_schema') or {},'binding':{'step':{'id':'actual','output':'result'}}}}))
    run=finish(s,s.processes.start(item['id'],{'operation_id':new_id(),'version':1,'inputs':{}})['id'])
    assert run['state']=='succeeded',(run.get('error'),[{k:step.get(k) for k in ('id','state','error','error_code','child_id')} for step in run['steps']])
    return s,item,run,f


@pytest.mark.parametrize('kind,data,expected',[
    ('table',[{'new_domain_field':'alpha','accepted':True},{'new_domain_field':'beta','accepted':False}],'rows'),
    ('metrics',{'count':3,'iqr':1.5},'metrics'),
    ('chart',{'kind':'line','x':[0,2,7],'series':[{'name':'Measured','values':[2,4,3]}],'x_label':'Time index','y_unit':'units'},'series'),
    ('markdown','# Notes\n<script>not executable</script>','text'),
])
def test_unfamiliar_function_metadata_uses_actual_data_and_historical_provenance(python_service,kind,data,expected):
    value={'$splime_view':{'version':1,'type':kind,'title':'New operation result'},'data':data}
    s,item,run,f=execute(python_service,value)
    manifest=s.processes.presentation(run['id']);entry=manifest['entries'][0]
    assert manifest['version']==1 and manifest['process_version']==1 and entry['type']==kind
    assert expected in entry['preview'] and entry['provenance']['step_id']=='actual'
    assert entry['provenance']['identity']['source_digest']==f['source_digest']
    assert entry['provenance']['child_id']==run['steps'][0]['child_id']
    assert not entry['stale'] and entry['original_url'].endswith('/outputs/answer')
    assert len(python_service.list('tasks'))==1


def test_declared_metrics_do_not_extract_numbers_from_free_model_text(python_service):
    s,item,run,f=execute(python_service,{'$splime_view':{'version':1,'type':'metrics'},'data':'There may be 19 outliers.'})
    entry=s.processes.presentation(run['id'])['entries'][0]
    assert entry['type']=='json' and 'numeric' in entry['message']
    assert 'metrics' not in entry['preview'] and entry['preview']['value']['data']=='There may be 19 outliers.'


def test_unknown_version_type_and_ordinary_dollar_key_remain_data(python_service):
    value={'$splime_view':{'version':7,'type':'javascript','html':'<script>run()</script>'},'data':{'number':4}}
    s,item,run,f=execute(python_service,value)
    entry=s.processes.presentation(run['id'])['entries'][0]
    assert entry['type']=='json' and 'Unsupported presentation' in entry['message']
    assert entry['preview']['value']==value and entry['original_url']
    assert declaration({'$splime_view':'ordinary field','extra':9},{})==(None,{'$splime_view':'ordinary field','extra':9},None)
    assert declaration({'$splime_view':{'version':1,'type':[]},'data':1},{})[2]


def test_large_inline_table_is_bounded_paginated_and_original_unchanged(python_service):
    rows=[{'label':'x'*256,'number':i} for i in range(700)]
    outputs={f'out_{i:02d}':{'schema':{'type':'array'},'binding':{'step':{'id':'actual','output':'result'}}} for i in range(15)}
    s,item,run,f=execute(python_service,rows,code="def public() -> list:\n    return [{'label':'x'*256,'number':i} for i in range(700)]\n",outputs=outputs)
    manifest=s.processes.presentation(run['id'],limit=1)
    entry=manifest['entries'][0];assert manifest['has_more'] and manifest['total']==15
    assert len(entry['preview']['rows'])<=50 and entry['truncated']
    assert len(json.dumps(manifest).encode())<2*PREVIEW_BYTES
    assert len(s.processes.presentation(run['id'],offset=12,limit=3)['entries'])==3
    workspace=s.processes.workspace(run['id'])
    assert workspace['workspace_projection'] and workspace['steps'][0]['result_truncated']
    assert len(json.dumps(workspace).encode())<PREVIEW_BYTES
    assert workspace['snapshot']['graph']['outputs']['out_00']['binding']==outputs['out_00']['binding']
    with pytest.raises(PythonFailure):s.processes.presentation(run['id'],limit=13)
    from spl.personal.result_presentation import original
    assert original(s.processes,run['id'],entry['id'])==rows
    assert s.processes.run(run['id'])['steps'][0]['result']==rows


def test_actual_function_csv_artifact_preview_and_repeated_reads_do_not_mint_refs(python_service,monkeypatch):
    monkeypatch.setattr(python_service.environment,'function',lambda _: (sys.executable,[],None))
    code='''def public() -> str:
    from splime_task import client
    target=client.artifacts.output('measurements.csv')
    target.write_text('t,x\\n'+''.join(str(i)+','+str(i*2)+'\\n' for i in range(120)),encoding='utf-8')
    return client.artifacts.publish(target)
'''
    s,item,run,f=execute(python_service,code=code,annotation='str')
    def count():
        with s.store.transaction() as c:return c.execute('SELECT count(*) FROM media_refs').fetchone()[0]
    manifest=s.processes.presentation(run['id']);before=count();entry=manifest['entries'][0]
    assert entry['type']=='table' and entry['truncated'] and len(entry['preview']['rows'])==50
    assert entry['preview']['rows'][2]==[2,4]
    artifact=entry['artifacts'][0]
    assert artifact['filename']=='measurements.csv'
    assert s.media.metadata(artifact['media_ref'],('owner',s.store.owner_id))['filename']=='measurements.csv'
    with s.media.opened(artifact['media_ref'],('owner',s.store.owner_id)) as (stream,_):assert len(stream.read().splitlines())==121
    assert s.processes.presentation(run['id'])==manifest and count()==before
    assert len(python_service.list('tasks'))==1


def test_actual_published_image_preview_and_missing_original_are_bounded(python_service,monkeypatch):
    monkeypatch.setattr(python_service.environment,'function',lambda _: (sys.executable,[],None))
    encoded='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='
    code=f'''def public() -> str:
    import base64
    from splime_task import client
    target=client.artifacts.output('thumbnail.png')
    target.write_bytes(base64.b64decode({encoded!r}))
    return client.artifacts.publish(target)
'''
    s,item,run,f=execute(python_service,code=code,annotation='str')
    entry=s.processes.presentation(run['id'])['entries'][0]
    assert entry['type']=='image' and entry['preview']['inline'] and entry['artifacts'][0]['filename']=='thumbnail.png'
    original=entry['artifacts'][0]['media_ref'];sha=original.split('.',1)[0][6:]
    path=s.media.root/'objects'/sha[:2]/sha
    path.rename(path.with_name(sha+'.fixture-moved'))
    missing=s.processes.presentation(run['id'])['entries'][0]
    assert missing['availability']=='artifact_unavailable' and not missing['artifacts']
    assert 'unavailable' in missing['message']


def test_xlsx_presentation_uses_exact_published_name_and_cached_values(python_service,monkeypatch):
    from .test_sources import workbook
    monkeypatch.setattr(python_service.environment,'function',lambda _: (sys.executable,[],None))
    encoded=base64.b64encode(workbook()).decode()
    code=f'''def public() -> dict:
    import base64
    from splime_task import client
    target=client.artifacts.output('result.xlsx')
    target.write_bytes(base64.b64decode({encoded!r}))
    return {{'$splime_view':{{'version':1,'type':'file','options':{{'sheet':'First'}}}},'data':client.artifacts.publish(target)}}
'''
    s,item,run,f=execute(python_service,code=code,annotation='dict')
    entry=s.processes.presentation(run['id'])['entries'][0]
    assert entry['type']=='table' and entry['artifacts'][0]['filename']=='result.xlsx'
    assert entry['preview']['rows']==[[45292,42]]
    assert 'formulas_not_executed' in {issue['code'] for issue in entry['preview']['issues']}


def test_stale_view_preserves_run_value_and_exact_function_identity(python_service):
    s,item,run,f=execute(python_service,{'original':3})
    changed=python_service.save(source(source='def public() -> dict:\n    return {"changed":8}\n',side_effects=False))
    changed=python_service.approve(changed['id'],{'operation_id':new_id(),'source_digest':changed['source_digest']})
    replacement={**item['graph']['steps'][0],'entity':changed['id']}
    s.processes.command(item['id'],{'operation_id':new_id(),'expected_revision':1,'changes':[{'op':'replace_step','id':'actual','step':replacement}]})
    entry=s.processes.presentation(run['id'])['entries'][0]
    assert entry['stale'] and entry['preview']['value']=={'original':3}
    assert entry['provenance']['identity']['source_digest']==f['source_digest']
    assert len(python_service.list('tasks'))==1
    assert s.processes.workspace(run['id'])['stale_steps']==['actual']


def test_missing_artifact_and_foreign_handle_are_unavailable_without_grant(python_service,monkeypatch):
    s,item,run,f=execute(python_service,'neutral')
    # Controlled corrupt producer data tests the boundary; no real foreign file
    # or unconfirmed process is represented as a successful execution proof.
    stored=deepcopy(run);stored['steps'][0]['result']='media:'+('f'*64)+'.'+new_id();s.studio.write('studio-run/'+run['id'],stored)
    before=s.media.usage()['objects'];entry=s.processes.presentation(run['id'])['entries'][0]
    assert entry['availability']=='artifact_unavailable' and not entry['artifacts']
    assert s.media.usage()['objects']==before


@pytest.mark.asyncio
async def test_presentation_owner_http_and_original_attachment(local):
    from .test_local_control import login
    s,auth,_,app=local;client,headers=await login(app,auth)
    item=s.processes.create({'operation_id':new_id(),'name':'No output yet'})
    # A valid accepted process needs a real leaf; use the local service's normal
    # approved Function path without a model or an external runtime download.
    p=s.local_python;p.setup({'operation_id':new_id()})
    f=p.save(source(source='def public() -> dict:\n    return {"checked":7}\n',side_effects=False));f=p.approve(f['id'],{'operation_id':new_id(),'source_digest':f['source_digest']})
    configuration=graph([{'id':'actual','kind':'function','entity':f['id'],'bindings':{}}],outputs={'answer':{'schema':{'type':'object'},'binding':{'step':{'id':'actual','output':'result'}}}})
    item=saved(s,configuration);run=finish(s,s.processes.start(item['id'],{'operation_id':new_id(),'inputs':{}})['id'])
    path='/personal/v1/process-runs/'+run['id']
    assert (await app.test_client().get(path+'/presentation',headers={'Host':headers['Host']})).status_code in {401,403}
    assert (await app.test_client().get(path+'/workspace',headers={'Host':headers['Host']})).status_code in {401,403}
    workspace=await client.get(path+'/workspace',headers=headers)
    assert workspace.status_code==200 and (await workspace.get_json())['data']['workspace_projection'] is True
    reply=await client.get(path+'/presentation?limit=1',headers=headers);value=await reply.get_json()
    assert reply.status_code==200 and value['data']['entries'][0]['preview']['value']=={'checked':7}
    original=await client.get(path+'/outputs/answer',headers=headers)
    assert original.status_code==200 and original.headers['Content-Disposition'].startswith('attachment;')
    assert original.headers['X-Content-Type-Options']=='nosniff' and json.loads(await original.get_data())=={'checked':7}
    assert (await client.get(path+'/presentation?limit=13',headers=headers)).status_code==422
    assert (await client.get(path+'/outputs/missing',headers=headers)).status_code==404


from .test_local_control import local


def test_result_download_reuses_only_the_matching_filename(python_service):
    from spl.personal.result_presentation import artifact
    from .test_sources import upload
    s=python_service.service
    owner=('owner',s.store.owner_id)
    scope=('preset',new_id())
    raw=b'a,b\n1,2\n'
    first=upload(s.sources,raw,'other.csv')['media_ref']
    second=upload(s.sources,raw,'results.csv')['media_ref']
    ref=s.media.grant(second,owner,scope,preserve_filename=True)['media_ref']
    result=artifact(s,ref,scope)
    assert result['media_ref']!=first and result==artifact(s,ref,scope)
    assert s.media.metadata(result['media_ref'],owner)['filename']=='results.csv'
    assert s.media.metadata(first,owner)['filename']=='other.csv'
