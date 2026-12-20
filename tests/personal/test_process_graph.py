"""Process composition and commands use real SDK topology and Studio Tasks."""
from copy import deepcopy
import sys
import time

import pytest

from .test_local_python import python_service, source
from spl.personal.validation import new_id
from spl.personal.local_python.service import PythonFailure
from spl.personal.process_graph import empty_graph, checked_graph, from_pipeline, affected


@pytest.mark.parametrize('cancel',[False,True])
def test_cold_function_preparation_is_not_process_end_or_a_settled_result(python_service,tmp_path,monkeypatch,cancel):
    p=python_service;s=p.service;f=function(p)
    entered=tmp_path/'preparation-entered';release=tmp_path/'preparation-release'
    wait_code=("from pathlib import Path; import time\n"
        f"Path({str(entered)!r}).touch()\n"
        f"release=Path({str(release)!r}); deadline=time.monotonic()+15\n"
        "while not release.exists() and time.monotonic()<deadline:time.sleep(.01)\n")
    # Two actual preparation subprocesses expose the former phase-exit race;
    # neither downloads packages or prewarms the approved Function environment.
    calls=[]
    def environment(saved):
        calls.append(saved['id'])
        commands=[] if len(calls)>1 else [
            {'phase':'preparing_environment','command':[sys.executable,'-c','pass']},
            {'phase':'installing_dependencies','command':[sys.executable,'-c',wait_code]}]
        return sys.executable,commands,None
    monkeypatch.setattr(p.environment,'function',environment)
    item=saved(s,graph([step('cold',f,3),step('after',f,from_step='cold')]))
    accepted=s.processes.start(item['id'],{'operation_id':new_id(),'inputs':{}})
    try:
        deadline=time.monotonic()+8
        while time.monotonic()<deadline:
            s.studio.tick();current=s.processes.run(accepted['id']);first=current['steps'][0]
            child=p.task(first['child_id']) if first.get('child_id') else {}
            if entered.exists() and child.get('state')=='installing_dependencies':break
            time.sleep(.01)
        assert entered.exists(),'The actual preparation subprocess did not reach its held phase.'
        assert child['state']=='installing_dependencies' and not child['exit_confirmed']
        assert not current['end_confirmed'] and not first['end_confirmed'] and not first.get('settled')
        assert not current['steps'][1]['child_id'] and current['usage']['calls']==1
        # Defend independently against an older owner's inconsistent projection.
        status=s.studio._status
        def old_phase_marker(kind,saved,step=None):
            result=status(kind,saved,step)
            if kind=='function' and result['state']=='installing_dependencies':result['end_confirmed']=True
            return result
        monkeypatch.setattr(s.studio,'_status',old_phase_marker)
        s.studio.tick();held=s.processes.run(accepted['id'])
        assert not held['end_confirmed'] and not held['steps'][0]['end_confirmed'] and not held['steps'][0].get('settled')
        monkeypatch.setattr(s.studio,'_status',status)
        if cancel:
            s.processes.cancel(accepted['id']);done=finish(s,accepted['id'])
            assert done['state']=='cancelled' and done['steps'][0]['state']=='cancelled'
            assert not done['steps'][1]['child_id'] and len(p.list('tasks'))==1
            assert p.task(first['child_id'])['exit_confirmed'] and done['usage']['calls']==1
        else:
            release.touch();done=finish(s,accepted['id'])
            assert done['state']=='succeeded' and done['steps'][0]['result']==9 and done['steps'][1]['result']==81
            assert len(p.list('tasks'))==2 and done['usage']['calls']==2
            assert all(p.task(row['child_id'])['exit_confirmed'] for row in done['steps'])
    finally:release.touch()


def test_source_file_handles_are_not_cache_identity_and_revision_changes_invalidate(python_service,monkeypatch):
    from .test_sources import file_source,ref,upload
    p=python_service;s=p.service;p.setup({'operation_id':new_id()})
    monkeypatch.setattr(p.environment,'function',lambda _: (sys.executable,[],None))
    first=file_source(s.sources,b'alpha\nbeta\n','notes.txt')
    documents=s.sources.save({'operation_id':new_id(),'name':'Documents','kind':'files','items':[first['artifact']['media_ref']]})
    reader=p.save(source(source='''def public(documents: list[str]) -> dict:
    from splime_task import client
    texts=[]
    for document in documents:
        with client.artifacts.open(document, 'r') as stream:
            texts.append(stream.read())
    return {'count':len(texts),'characters':sum(len(text) for text in texts)}
''',side_effects=False))
    reader=p.approve(reader['id'],{'operation_id':new_id(),'source_digest':reader['source_digest']})
    report=p.save(source(source='''def public(data: dict, label: str) -> dict:
    return {'label':label,'count':data['count'],'characters':data['characters']}
''',side_effects=False))
    report=p.approve(report['id'],{'operation_id':new_id(),'source_digest':report['source_digest']})
    steps=[{'id':'read','kind':'function','entity':reader['id'],'bindings':{'documents':{'field':'documents'}},'reuse':'pure'}]
    steps += [{'id':name,'kind':'function','entity':report['id'],'bindings':{'data':{'step':{'id':'read','output':'result'}},'label':{'value':name}},'reuse':'pure'} for name in ('left','right')]
    item=saved(s,graph(steps,fields=[{'id':'documents','label':'Documents','type':'files','required':True}],outputs={name:{'schema':{'type':'object'},'binding':{'step':{'id':name,'output':'result'}}} for name in ('left','right')}))
    def start(source,reuse=None):
        return finish(s,s.processes.start(item['id'],{'operation_id':new_id(),'inputs':{'documents':ref(source)},**({'reuse_run':reuse['id']} if reuse else {})})['id'])
    one=start(documents);assert len(p.list('tasks'))==3
    changed=deepcopy(item['graph']['steps'][1]);changed['bindings']['label']={'value':'Revised left'}
    draft=s.processes.command(item['id'],{'operation_id':new_id(),'expected_revision':1,'changes':[{'op':'replace_step','id':'left','step':changed}]})
    s.processes.save(item['id'],{'operation_id':new_id(),'expected_revision':draft['draft_revision']})
    two=start(documents,one)
    assert one['snapshot']['inputs']['documents']!=two['snapshot']['inputs']['documents']
    assert [step['state'] for step in two['steps']]==['reused','succeeded','reused']
    assert len(p.list('tasks'))==4 and two['usage']['calls']==1
    assert two['steps'][0]['reuse_signature_version']==2
    assert s.processes.results(two['id'])['outputs']['left']['value']=={'label':'Revised left','count':1,'characters':11}
    replacement=s.sources.save({'operation_id':new_id(),'id':documents['id'],'expected_revision':1,'name':'Documents','kind':'files','items':[first['artifact']['media_ref']]})
    three=start(replacement,two)
    assert all(step['state']=='succeeded' for step in three['steps']) and len(p.list('tasks'))==7
    different=upload(s.sources,b'gamma\n','new.txt')
    replacement=s.sources.save({'operation_id':new_id(),'id':documents['id'],'expected_revision':2,'name':'Documents','kind':'files','items':[different['media_ref']]})
    four=start(replacement,three)
    assert all(step['state']=='succeeded' for step in four['steps']) and len(p.list('tasks'))==10
    assert four['steps'][0]['result']=={'count':1,'characters':6}
    assert one['steps'][0]['result']=={'count':1,'characters':11}


def test_actual_source_function_output_and_reuse_preserve_exact_selected_filenames(python_service,monkeypatch):
    from .test_sources import file_source,ref
    p=python_service;s=p.service;p.setup({'operation_id':new_id()})
    monkeypatch.setattr(p.environment,'function',lambda _: (sys.executable,[],None))
    selected=file_source(s.sources,b'Name,value\nAlpha,2\nBeta,3\n','Selected dataset.csv')
    # Identical bytes in another owner upload must not become this input's name.
    file_source(s.sources,b'Name,value\nAlpha,2\nBeta,3\n','Other private name.csv')
    prepare=p.save(source(source='''def public(document: str) -> str:
    from splime_task import client
    metadata=client.artifacts.metadata(document)
    if not metadata['filename'].endswith('.csv'):
        raise ValueError('The selected CSV filename was lost: '+metadata['filename'])
    output=client.artifacts.output(metadata['filename'][:-4]+'-prepared.csv')
    with client.artifacts.open(document, 'r') as incoming:
        output.write_text(incoming.read(),encoding='utf-8')
    return client.artifacts.publish(output)
''',side_effects=False))
    prepare=p.approve(prepare['id'],{'operation_id':new_id(),'source_digest':prepare['source_digest']})
    overview=p.save(source(source='''def public(document: str, label: str) -> dict:
    from splime_task import client
    preview=client.artifacts.inspect(document)
    rows=list(client.artifacts.rows(document))
    return {'filename':client.artifacts.metadata(document)['filename'],
            'columns':[column['name'] for column in preview['columns']],
            'count':len(rows),'label':label}
''',side_effects=False))
    overview=p.approve(overview['id'],{'operation_id':new_id(),'source_digest':overview['source_digest']})
    first={'id':'prepare','kind':'function','entity':prepare['id'],'bindings':{'document':{'field':'document'}},'reuse':'pure'}
    second={'id':'overview','kind':'function','entity':overview['id'],'bindings':{'document':{'step':{'id':'prepare','output':'result'}},'label':{'value':'initial'}},'reuse':'pure'}
    outputs={'file':{'schema':{'type':'string'},'binding':{'step':{'id':'prepare','output':'result'}}},
             'overview':{'schema':{'type':'object'},'binding':{'step':{'id':'overview','output':'result'}}}}
    item=saved(s,graph([first,second],fields=[{'id':'document','label':'Dataset','type':'file','required':True}],outputs=outputs))
    def start(reuse=None):
        return finish(s,s.processes.start(item['id'],{'operation_id':new_id(),'inputs':{'document':ref(selected)},
            **({'reuse_run':reuse['id']} if reuse else {})})['id'])
    one=start()
    assert one['state']=='succeeded',[(step['id'],step.get('error')) for step in one['steps']]
    expected={'filename':'Selected dataset-prepared.csv','columns':['Name','value'],'count':2,'label':'initial'}
    assert one['steps'][1]['result']==expected
    assert all(p.task(step['child_id'])['exit_confirmed'] for step in one['steps'])
    public=s.processes.results(one['id'])['outputs']['file']['value']
    assert s.media.metadata(public,('owner',s.store.owner_id))['filename']==expected['filename']
    assert s.media.metadata(one['steps'][0]['result'],('preset',one['id']))['filename']==expected['filename']
    changed=deepcopy(second);changed['bindings']['label']={'value':'after reuse'}
    draft=s.processes.command(item['id'],{'operation_id':new_id(),'expected_revision':1,
        'changes':[{'op':'replace_step','id':'overview','step':changed}]})
    s.processes.save(item['id'],{'operation_id':new_id(),'expected_revision':draft['draft_revision']})
    two=start(one)
    assert two['state']=='succeeded' and [step['state'] for step in two['steps']]==['reused','succeeded']
    assert two['steps'][1]['result']=={**expected,'label':'after reuse'}
    assert len(p.list('tasks'))==3
    # Copying a filename is still conditional on resolving that exact grant;
    # a Function-scoped handle cannot be selected as an owner Process input.
    foreign=s.media.grant(selected['artifact']['media_ref'],('owner',s.store.owner_id),('function',new_id()),preserve_filename=True)['media_ref']
    with pytest.raises(PythonFailure) as error:
        s.processes.start(item['id'],{'operation_id':new_id(),'inputs':{'document':foreign}})
    assert error.value.code=='media_scope_denied' and len(p.list('tasks'))==3


def test_reuse_rechecks_current_scopes_availability_and_approval(python_service,monkeypatch):
    from .test_sources import file_source,ref
    p=python_service;s=p.service;p.setup({'operation_id':new_id()})
    monkeypatch.setattr(p.environment,'function',lambda _: (sys.executable,[],None))
    selected=file_source(s.sources,b'neutral','notes.txt')
    f=p.save(source(source='''def public(document: str) -> int:
    from splime_task import client
    with client.artifacts.open(document, 'r') as stream:
        return len(stream.read())
''',side_effects=False));f=p.approve(f['id'],{'operation_id':new_id(),'source_digest':f['source_digest']})
    item=saved(s,graph([{'id':'read','kind':'function','entity':f['id'],'bindings':{'document':{'field':'document'}},'reuse':'pure'}],fields=[{'id':'document','label':'Document','type':'file','required':True}]))
    def start(reuse=None):return s.processes.start(item['id'],{'operation_id':new_id(),'inputs':{'document':ref(selected)},**({'reuse_run':reuse['id']} if reuse else {})})
    one=finish(s,start()['id']);assert one['steps'][0]['result']==7
    with s.studio.lock:
        foreign=start(one);foreign['snapshot']['inputs']['document']=one['snapshot']['inputs']['document'];s.studio.write('studio-run/'+foreign['id'],foreign)
    refused=finish(s,foreign['id']);assert refused['state']=='failed' and refused['steps'][0]['error_code']=='media_scope_denied'
    with s.studio.lock:
        tampered=start(one);handle=tampered['snapshot']['inputs']['document'];tampered['snapshot']['inputs']['document']='media:'+('0'*64)+handle[70:];s.studio.write('studio-run/'+tampered['id'],tampered)
    refused=finish(s,tampered['id']);assert refused['state']=='failed' and refused['steps'][0]['error_code']=='media_missing'
    with s.studio.lock:
        missing=start(one);sha=selected['artifact']['media_ref'].split('.',1)[0][6:];path=s.media.root/'objects'/sha[:2]/sha
        moved=path.with_name(sha+'.fixture-moved');path.rename(moved)
    refused=finish(s,missing['id']);assert refused['state']=='failed' and refused['steps'][0]['error_code']=='process_artifact_unavailable'
    moved.rename(path)
    from .test_agent_process import grant,manager_run
    _,parent=manager_run(s,grant(functions=[f['id']],processes=[{'id':item['id'],'version':1}],sources=[ref(selected)]),monkeypatch)
    with s.studio.lock:
        inherited=s.processes.start(item['id'],{'operation_id':new_id(),'inputs':{'document':ref(selected)},'reuse_run':one['id']},agent_context={
            'agent_run_id':parent['id'],'root_run_id':parent['id'],'budgets':{'seconds':10,'tokens':100,'calls':1},'depth_remaining':1,'fanout_remaining':1})
        s.agents._update(parent['id'],state='cancelling',stop_reason='cancelled')
    refused=finish(s,inherited['id']);assert refused['state']=='failed' and refused['steps'][0]['error_code']=='parent_agent_stopped'
    assert not refused['steps'][0].get('reused_from')
    with s.studio.lock:
        revoked=start(one);p.revoke(f['id'],{'operation_id':new_id(),'source_digest':f['source_digest']})
    refused=finish(s,revoked['id']);assert refused['state']=='failed' and refused['steps'][0]['error_code']=='approval_required'
    assert len(p.list('tasks'))==1


def function(python, expression='n * n', *, side_effects=False, name='Square', annotation='int'):
    python.setup({'operation_id':new_id()})
    saved = python.save(source(source=f'def public(n: int) -> {annotation}:\n    return {expression}\n', name=name, side_effects=side_effects))
    return python.approve(saved['id'], {'operation_id':new_id(), 'source_digest':saved['source_digest']})


def graph(steps, *, fields=None, outputs=None):
    return {**empty_graph(), 'fields':fields or [], 'steps':steps,
            'outputs':outputs if outputs is not None else {'answer':{'schema':{'type':'integer'},'binding':{'step':{'id':steps[-1]['id'],'output':'result'}}}}}


def step(sid, f, value=None, *, from_step=None, reuse='never', when=None):
    result = {'id':sid, 'kind':'function','entity':f['id'],'bindings':{'n':{'step':{'id':from_step,'output':'result'}} if from_step else {'value':value}},'reuse':reuse}
    if when is not None: result['when']=when
    return result


def saved(service, value, name='Calculation'):
    result = service.processes.create({'operation_id':new_id(),'name':name,'graph':value})
    return service.processes.save(result['id'],{'operation_id':new_id(),'expected_revision':result['draft_revision']})


def finish(service, entity, timeout=15):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        service.studio.tick(); run=service.processes.run(entity)
        if run['end_confirmed']: return run
        time.sleep(.02)
    raise AssertionError('Process did not reach confirmed END: '+str(run))


def test_commands_cas_receipts_and_atomic_batch(python_service):
    p=python_service.service.processes; item=p.create({'operation_id':new_id(),'name':'Draft'})
    operation=new_id(); body={'operation_id':operation,'expected_revision':1,'changes':[{'op':'rename','name':'Accepted'}]}
    accepted=p.command(item['id'],body)
    assert p.command(item['id'],body)==accepted and accepted['draft_revision']==2
    assert p.receipt(operation)['result']==accepted
    with pytest.raises(PythonFailure) as error:p.command(item['id'],{**body,'operation_id':new_id()})
    assert error.value.code=='process_conflict'
    with pytest.raises(PythonFailure):p.command(item['id'],{'operation_id':new_id(),'expected_revision':2,'changes':[{'op':'rename','name':'Must roll back'},{'op':'nonsense'}]})
    assert p.get(item['id'])==accepted
    with pytest.raises(PythonFailure) as error:p.command(item['id'],{**body,'changes':[]})
    assert error.value.code=='idempotency_conflict'


def test_sdk_pipeline_roundtrip_real_ports_and_cycle_rejection(python_service):
    s=python_service.service; f=function(python_service)
    item=saved(s,graph([step('upstream',f,3),step('branch',f,from_step='upstream')]))
    pipeline=s.processes.export_pipeline(item['id'],1)
    assert len(pipeline.nodes)==2 and len(pipeline.links)==2
    restored=from_pipeline(pipeline)
    assert restored['schema_version']==1
    assert {x['id'] for x in restored['steps']}=={'upstream','branch'}
    imported=s.processes.import_pipeline(pipeline,{'operation_id':new_id(),'name':'SDK copy'})
    assert s.processes.validate(imported['id'])['dependencies']=={'upstream':[],'branch':['upstream']}
    invalid=graph([step('first',f,from_step='second'),step('second',f,from_step='first')])
    with pytest.raises(PythonFailure) as error:checked_graph(invalid,s.processes._describe,s.processes.get)
    assert error.value.code=='process_cycle'


def test_preflight_rejects_unknown_schema_port_missing_version_and_recursion(python_service):
    s=python_service.service; f=function(python_service); g=graph([step('one',f,3)])
    for change,code in [({'version':f['version']+1},'process_operation_version'),({'bindings':{'missing':{'value':3}}},'process_input_missing'),({'bindings':{'n':{'value':'wrong'}}},'process_schema_mismatch')]:
        bad=deepcopy(g);bad['steps'][0].update(change)
        with pytest.raises(PythonFailure) as error:checked_graph(bad,s.processes._describe,s.processes.get)
        assert error.value.code==code
    bad=deepcopy(g);bad['outputs']['answer']['binding']['step']['output']='absent'
    with pytest.raises(PythonFailure) as error:checked_graph(bad,s.processes._describe,s.processes.get)
    assert error.value.code=='process_port_missing'
    p=s.processes; item=p.create({'operation_id':new_id(),'name':'Recursive'})
    bad=graph([{'id':'self','kind':'process','entity':item['id'],'version':1,'bindings':{}}],outputs={})
    # A cyclic immutable reference is represented by a resolver, never written
    # to owner storage merely to make the fixture executable.
    with pytest.raises(PythonFailure) as error:checked_graph(bad,p._describe,lambda *args:{'graph':bad})
    assert error.value.code=='process_recursion'


def test_two_subprocess_instances_and_targeted_change_do_not_merge(python_service):
    s=python_service.service; f=function(python_service)
    child=saved(s,graph([{'id':'square','kind':'function','entity':f['id'],'bindings':{'n':{'field':'input'}},'reuse':'pure'}],
                        fields=[{'id':'input','label':'Input','type':'number','required':True,'value_schema':{'type':'integer'}}]),'Reusable square')
    def include(sid,value):return {'id':sid,'kind':'process','entity':child['id'],'version':1,'bindings':{'input':{'value':value}}}
    parent=saved(s,graph([include('left',2),include('right',3)],outputs={
        'left':{'schema':{'type':'integer'},'binding':{'step':{'id':'left','output':'answer'}}},
        'right':{'schema':{'type':'integer'},'binding':{'step':{'id':'right','output':'answer'}}}}))
    plan=s.processes.validate(parent['id']); assert plan['order']==['left__square','right__square']
    pipeline=s.processes.export_pipeline(parent['id'],1)
    assert len({n.uuid for n in pipeline.nodes})==2
    altered=deepcopy(parent['graph']); altered['steps'][0]['bindings']['input']={'value':4}
    before=s.processes._plan(parent['graph'],parent['id'])['graph'];after=s.processes._plan(altered,parent['id'])['graph']
    assert affected(before,after)==['left__square']
    run=s.processes.start(parent['id'],{'operation_id':new_id(),'inputs':{}}); complete=finish(s,run['id'])
    assert complete['state']=='succeeded'
    assert {k:v['value'] for k,v in s.processes.results(run['id'])['outputs'].items()}=={'left':4,'right':9}


def test_shared_upstream_fanout_fanin_uses_existing_real_function_tasks(python_service):
    s=python_service.service; f=function(python_service)
    join=python_service.save(source(source='def public(a: int, b: int) -> int:\n    return a+b\n', side_effects=False))
    join=python_service.approve(join['id'],{'operation_id':new_id(),'source_digest':join['source_digest']})
    g=graph([step('root',f,2),step('left',f,from_step='root'),step('right',f,from_step='root'),{'id':'join','kind':'function','entity':join['id'],'bindings':{'a':{'step':{'id':'left','output':'result'}},'b':{'step':{'id':'right','output':'result'}}}}])
    item=saved(s,g); op=new_id();body={'operation_id':op,'inputs':{}}
    run=s.processes.start(item['id'],body); assert s.processes.start(item['id'],body)['id']==run['id']
    complete=finish(s,run['id']); assert complete['state']=='succeeded' and complete['usage']['calls']==4
    assert s.processes.results(run['id'])['outputs']['answer']['value']==32
    assert len({r['child_id'] for r in complete['steps']})==4
    assert all(python_service.task(r['child_id'])['exit_confirmed'] for r in complete['steps'])


def test_condition_skips_effect_and_independent_failure_keeps_success(python_service):
    s=python_service.service; good=function(python_service); bad=function(python_service,'1 // 0',side_effects=True)
    condition=function(python_service,'n > 0',annotation='bool')
    item=saved(s,graph([step('condition',condition,-1),step('skipped',bad,1,when={'step':{'id':'condition','output':'result'}}),step('fails',bad,1),step('independent',good,5)],outputs={}))
    run=s.processes.start(item['id'],{'operation_id':new_id(),'inputs':{}}); complete=finish(s,run['id'])
    states={r['id']:r for r in complete['steps']}
    assert complete['state']=='failed' and complete['end_confirmed']
    assert states['skipped']['state']=='skipped_condition' and states['skipped']['child_id'] is None
    assert states['fails']['state']=='failed' and states['independent']['result']==25
    assert complete['usage']['calls']==3


def test_explicit_reuse_confirmed_pure_only_and_immutable_snapshot(python_service):
    s=python_service.service; f=function(python_service)
    item=saved(s,graph([step('a',f,3,reuse='pure'),step('b',f,4,reuse='pure')]))
    first=finish(s,s.processes.start(item['id'],{'operation_id':new_id(),'inputs':{}})['id'])
    newstep=deepcopy(item['graph']['steps'][0]);newstep['bindings']['n']={'value':5}
    updated=s.processes.command(item['id'],{'operation_id':new_id(),'expected_revision':1,'changes':[{'op':'replace_step','id':'a','step':newstep}]})
    s.processes.save(item['id'],{'operation_id':new_id(),'expected_revision':updated['draft_revision']})
    second=finish(s,s.processes.start(item['id'],{'operation_id':new_id(),'inputs':{},'reuse_run':first['id']})['id'])
    assert second['steps'][0]['result']==25 and second['steps'][1]['state']=='reused'
    assert second['usage']['calls']==1 and first['snapshot']['graph']['steps'][0]['bindings']['n']['value']==3
    prior_result=s.processes.results(first['id'])
    assert prior_result['stale_steps']==['a'] and not prior_result['outputs']['answer']['stale']
    unsafe=graph([step('bad',function(python_service,side_effects=True),1,reuse='pure')])
    with pytest.raises(PythonFailure) as error:checked_graph(unsafe,s.processes._describe,s.processes.get)
    assert error.value.code=='process_reuse_unsafe'


def test_cancel_before_dispatch_and_unknown_end_block_retry(python_service,monkeypatch):
    s=python_service.service; f=function(python_service)
    item=saved(s,graph([step('one',f,2),step('two',f,from_step='one')]))
    with s.studio.lock:
        run=s.processes.start(item['id'],{'operation_id':new_id(),'inputs':{}})
        s.processes.cancel(run['id'])
    complete=finish(s,run['id'])
    assert complete['state']=='cancelled' and complete['usage']['calls']==0 and all(r['child_id'] is None for r in complete['steps'])
    unknown=s.processes.start(item['id'],{'operation_id':new_id(),'inputs':{}})
    unknown['steps'][0].update(child_id=new_id(),state='unknown',end_confirmed=False)
    unknown['state']='outcome_unknown'; s.studio.write('studio-run/'+unknown['id'],unknown)
    with pytest.raises(PythonFailure) as error:s.processes.retry(unknown['id'],{'operation_id':new_id()})
    assert error.value.code=='process_retry_unavailable'


def test_recovery_observes_only_and_never_dispatches_pending_work(python_service,monkeypatch):
    from spl.personal.studio_presets import StudioPresets
    s=python_service.service; f=function(python_service)
    item=saved(s,graph([step('one',f,2)])); run=s.processes.start(item['id'],{'operation_id':new_id(),'inputs':{}})
    replacement=StudioPresets(s); assert run['id'] not in replacement.active
    monkeypatch.setattr(s,'studio',replacement); monkeypatch.setattr(s.processes,'studio',replacement)
    def forbidden(*a,**k):raise AssertionError('Recovery dispatched a new task')
    monkeypatch.setattr(replacement,'_dispatch',forbidden)
    recovered=s.processes.run(run['id'])
    assert recovered['state']=='recovery_required' and recovered['end_confirmed'] and recovered['usage']['calls']==0
    assert recovered['steps'][0]['state']=='pending'


def test_batch_is_one_real_function_with_distinguishable_item_errors(python_service):
    s=python_service.service; python_service.setup({'operation_id':new_id()})
    code='''def public(items: list[int]) -> list[dict[str, str]]:
    results = []
    for index, item in enumerate(items):
        try:
            results.append({'id': str(index), 'state': 'succeeded', 'value': str(12 // item)})
        except ZeroDivisionError:
            results.append({'id': str(index), 'state': 'failed', 'error': 'division by zero'})
    return results
'''
    f=python_service.save(source(source=code,side_effects=False)); f=python_service.approve(f['id'],{'operation_id':new_id(),'source_digest':f['source_digest']})
    schema={'type':'array','items':{'type':'object','additionalProperties':{'type':'string'}}}
    g=graph([{'id':'batch','kind':'function','entity':f['id'],'bindings':{'items':{'value':[3,0,4]}}}],outputs={'items':{'schema':schema,'binding':{'step':{'id':'batch','output':'result'}}}})
    item=saved(s,g); completed=finish(s,s.processes.start(item['id'],{'operation_id':new_id(),'inputs':{}})['id'])
    assert completed['state']=='succeeded' and completed['usage']['calls']==1
    assert len(completed['steps'])==1 and completed['steps'][0]['child_id']
    assert [r['state'] for r in completed['steps'][0]['result']]==['succeeded','failed','succeeded']
    assert completed['steps'][0]['result'][2]['value']=='3'


def test_code_and_source_change_invalidate_only_their_consumers(python_service):
    s=python_service.service; f=function(python_service); changed=function(python_service,'n+1')
    source_value=s.sources.save({'operation_id':new_id(),'name':'First input','kind':'value','value':3,'schema':{'type':'integer'}})
    ref={'source_id':source_value['id'],'revision':1}
    fields=[{'id':'input','label':'Input','type':'number','required':True,'value_schema':{'type':'integer'}}]
    g=graph([{'id':'a','kind':'function','entity':f['id'],'bindings':{'n':{'field':'input'}},'reuse':'pure'},step('b',f,4,reuse='pure')],fields=fields)
    item=saved(s,g); first=finish(s,s.processes.start(item['id'],{'operation_id':new_id(),'inputs':{'input':ref}})['id'])
    replacement=deepcopy(item['graph']['steps'][0]); replacement.update(entity=changed['id'],version=changed['version'])
    edited=s.processes.command(item['id'],{'operation_id':new_id(),'expected_revision':1,'changes':[{'op':'replace_step','id':'a','step':replacement}]})
    s.processes.save(item['id'],{'operation_id':new_id(),'expected_revision':edited['draft_revision']})
    second=finish(s,s.processes.start(item['id'],{'operation_id':new_id(),'inputs':{'input':ref},'reuse_run':first['id']})['id'])
    assert second['steps'][0]['result']==4 and second['steps'][1]['state']=='reused'
    source2=s.sources.save({'operation_id':new_id(),'id':source_value['id'],'expected_revision':1,'name':'First input','kind':'value','value':3,'schema':{'type':'integer'}})
    third=finish(s,s.processes.start(item['id'],{'operation_id':new_id(),'inputs':{'input':{'source_id':source2['id'],'revision':2}},'reuse_run':second['id']})['id'])
    assert third['steps'][0]['state']=='succeeded' and third['steps'][1]['state']=='reused'
    assert first['snapshot']['source_inputs']=={'input':ref}


def test_lost_outer_acceptance_receipt_reconciles_existing_studio_operation(python_service):
    s=python_service.service; f=function(python_service)
    item=saved(s,graph([step('one',f,2)])); body={'operation_id':new_id(),'inputs':{}}
    first=s.processes.start(item['id'],body)
    with s.store.transaction() as c:c.execute('DELETE FROM experience WHERE id=?',('process/operation/'+body['operation_id'],))
    assert s.processes.start(item['id'],body)['id']==first['id']
    assert s.processes.receipt(body['operation_id'])['result']['id']==first['id']
    with pytest.raises(PythonFailure) as error:s.processes.start(item['id'],{**body,'inputs':{'new':'different'}})
    assert error.value.code=='idempotency_conflict'


def test_confirmed_effect_retry_is_reviewed_and_command_is_idempotent(python_service):
    s=python_service.service; f=function(python_service,'1 // 0',side_effects=True)
    item=saved(s,graph([step('effect',f,1)],outputs={}))
    first=finish(s,s.processes.start(item['id'],{'operation_id':new_id(),'inputs':{}})['id'])
    with pytest.raises(PythonFailure) as error:s.processes.retry(first['id'],{'operation_id':new_id()})
    assert error.value.code=='process_effect_retry_review'
    body={'operation_id':new_id(),'confirm_effect_retry':True}
    retried=s.processes.retry(first['id'],body); assert s.processes.retry(first['id'],body)['id']==first['id']
    assert len(retried['steps'][0]['attempts'])==1 and retried['steps'][0]['attempts'][0]['child_id']==first['steps'][0]['child_id']
    completed=finish(s,first['id']); assert completed['state']=='failed' and completed['usage']['calls']==2


def test_process_call_budget_blocks_unreservable_function_model_access(python_service,monkeypatch):
    s=python_service.service; dispatched=[]
    monkeypatch.setattr(python_service.functions,'get',lambda entity:{'model_access':{'calls':3,'tokens':1}})
    monkeypatch.setattr(python_service,'run',lambda *a,**k:dispatched.append(a))
    run={'id':new_id(),'snapshot':{'inputs':{},'process_graph_version':1,'config':{'budgets':{'calls':2,'tokens':10,'seconds':100}}},'usage':{'calls':1,'tokens':0}}
    with pytest.raises(PythonFailure) as error:s.studio._dispatch(run,{'id':'function','kind':'function','entity':new_id(),'bindings':{}},{'id':'function','operation_id':new_id()})
    assert error.value.code=='process_call_budget' and not dispatched


def test_process_agent_budget_carves_parent_remaining_calls_and_time(python_service,monkeypatch):
    s=python_service.service; captured=[]
    approved={'steps':8,'tokens':10000,'seconds':300,'tool_calls':6,'depth':2,'fanout':2}
    monkeypatch.setattr(s.agents,'get',lambda entity:{'definition':{'budgets':approved}})
    monkeypatch.setattr(s.agents,'_save',lambda child,c:captured.append(deepcopy(child)))
    def start(body,**kwargs):
        child={'id':new_id(),'budgets':deepcopy(approved)}
        with s.store.transaction() as c:kwargs['on_accepted'](child,c)
        return child
    monkeypatch.setattr(s.agents,'start',start)
    run={'id':new_id(),'created_at':time.time()-10,'snapshot':{'fields':[],'inputs':{},'process_graph_version':1,'config':{'fields':[],'budgets':{'calls':3,'tokens':100,'seconds':60}}},'usage':{'calls':1,'tokens':0}}
    s.studio._dispatch(run,{'id':'agent','kind':'agent','entity':new_id(),'bindings':{'task':{'value':'Neutral request'}}},{'id':'agent','operation_id':new_id()})
    child=captured[0]
    assert child['budgets']['steps']==3 and child['budgets']['tool_calls']==0 and child['budgets']['tokens']==100
    assert child['budgets']['seconds']<=50


def test_function_artifact_is_scoped_to_process_then_exact_downstream_task(python_service):
    s=python_service.service; python_service.setup({'operation_id':new_id()})
    def approve(code):
        f=python_service.save(source(source=code,side_effects=False))
        return python_service.approve(f['id'],{'operation_id':new_id(),'source_digest':f['source_digest']})
    producer=approve('''def public(value: str) -> str:
    from splime_task import client
    path = client.artifacts.output('number.txt')
    path.write_text(value, encoding='utf-8')
    return client.artifacts.publish(path)
''')
    consumer=approve('''def public(ref: str) -> int:
    from splime_task import client
    with client.artifacts.open(ref, 'r') as incoming:
        return int(incoming.read())
''')
    g=graph([{'id':'produce','kind':'function','entity':producer['id'],'bindings':{'value':{'value':'42'}}},
             {'id':'consume','kind':'function','entity':consumer['id'],'bindings':{'ref':{'step':{'id':'produce','output':'result'}}}}])
    item=saved(s,g); completed=finish(s,s.processes.start(item['id'],{'operation_id':new_id(),'inputs':{}})['id'])
    assert completed['state']=='succeeded' and completed['steps'][1]['result']==42
    ref=completed['steps'][0]['result']; assert ref.startswith('media:')
    assert s.media.resolve(ref,('preset',completed['id']))
    child_id=completed['steps'][1]['child_id']; child_ref=python_service.task(child_id)['arguments']['ref']
    assert child_ref!=ref and s.media.resolve(child_ref,('function',child_id))['sha256']==s.media.resolve(ref,('preset',completed['id']))['sha256']
    with pytest.raises(PythonFailure):s.media.resolve(ref,('function',child_id))
    with pytest.raises(PythonFailure):s.media.resolve(ref,('function',new_id()))


def test_catalog_pages_saved_versions_before_drafts_and_rename(python_service):
    service = python_service.service
    processes = service.processes
    value = graph([step('calculate', function(python_service), 2)])
    original = saved(service, value, 'Catalogue original')
    expected = {original['id']}
    for i in range(100):
        processes.create({'operation_id': new_id(), 'name': 'Catalogue draft '+str(i)})
        if i >= 98:
            assert [item['entity'] for item in processes.operations('Catalogue')['items']] == [original['id']]
    processes.command(original['id'], {'operation_id': new_id(), 'expected_revision': 1,
                      'changes': [{'op': 'rename', 'name': 'Unpublished'}]})
    for i in range(102):
        expected.add(saved(service, value, 'Catalogue '+str(i))['id'])
    found = []
    while True:
        page = processes.operations('Catalogue', offset=len(found), limit=17)
        found.extend(item['entity'] for item in page['items'])
        if not page['has_more']:
            break
        assert len(page['items']) == 17 and len(found) < len(expected)
    assert len(found) == len(expected) and set(found) == expected
    assert processes.operations('Catalogue original')['items'][0]['version'] == 1
    assert not python_service.list('tasks')
