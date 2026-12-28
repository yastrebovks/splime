from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import sqlite3

import pytest

from .test_local_python import python_service, source
from spl.personal import PersonalError, PersonalStore
from spl.personal.function_info import change,read,suggestion
from spl.personal.local_python.service import PythonFailure
from spl.personal.registry_mcp_service import tools
from spl.personal.validation import canonical,new_id


@pytest.fixture
def pair(python_service,monkeypatch):
    monkeypatch.setenv('SPL_FUNCTION_INFO','1')
    p=python_service
    def create():
        saved=p.save(source(source='def f1(days: int, limit: int=3) -> bool:\n    """Просроченные поставки\n\n    :param days: Дни задержки\n    :param missing: Ignore\n    :return: Есть просрочка\n    """\n    return days > limit',name='f1'))
        return p.approve(saved['id'],dict(operation_id=new_id(),source_digest=saved['source_digest']))
    return p,create(),create()


def request(p,f,action='approve'):
    info=read(p,f['id'])
    return dict(operation_id=new_id(),format=info['format'],function_ref=f['function_ref'],
                expected_revision=info['revision'],action=action,**({} if action=='withdraw' else {'body':info['suggestion']['body']}))


def test_pin_and_audiences(pair,monkeypatch):
    p,a,b=pair
    def snapshot():
        return canonical([p.functions.get(a['id']),p.functions.export(a['id']),tools(p)])
    prior=snapshot()
    req=request(p,a)
    assert req['body']['inputs']=={'days':'Дни задержки'}
    assert read(p,a['id'])['suggestion']['warnings']==['missing']
    assert read(p,a['id'])['suggestion']['origin']=='declared'
    approved=change(p,a['id'],req)
    assert read(p,b['id'])['revision']==0
    draft=request(p,a,'save')
    change(p,a['id'],draft)
    assert read(p,a['id'])['active']==1
    change(p,a['id'],request(p,a,'withdraw'))
    assert change(p,a['id'],req)==approved and read(p,a['id'])['active'] is None
    assert snapshot()==prior
    monkeypatch.delenv('SPL_FUNCTION_INFO')
    assert not read(p,a['id'])['enabled']
    with pytest.raises(PythonFailure):change(p,a['id'],req)


def test_stale_editor_and_rollback(pair):
    p,a,b=pair
    original=request(p,a)
    def attempt(req):
        try:return change(p,a['id'],req)['revision']
        except PythonFailure as exc:return exc.code
    with ThreadPoolExecutor(2) as pool:
        assert set(pool.map(attempt,[original,dict(original,operation_id=new_id())]))=={1,'function_info_changed'}
    with p.store.transaction() as c:
        c.execute("CREATE TRIGGER stop BEFORE UPDATE ON function_info_heads BEGIN SELECT RAISE(ABORT,'stop'); END")
    req=request(p,a)
    with pytest.raises(PersonalError,match='storage_io'):change(p,a['id'],req)
    assert read(p,a['id'])['revision']==1
    with p.store.transaction() as c:c.execute('DROP TRIGGER stop')
    assert change(p,a['id'],req)['revision']==2
    assert attempt(dict(req,action='save'))=='idempotency_conflict'
    assert attempt(dict(req,operation_id=new_id(),function_ref=b['function_ref']))=='function_info_invalid'


def test_closed_card(pair):
    p,a,_=pair
    cmd=request(p,a)
    for patch in [dict(extra='x'),dict(format='unknown'),dict(expected_revision=True)]:
        with pytest.raises(PythonFailure):change(p,a['id'],dict(cmd,**patch))
    for patch in [dict(summary=' '),dict(inputs={'unknown':'x'}),dict(outputs={'fake':'a'}),
                  dict(summary='a'*601),dict(examples=[{}]),dict(unknown=1),dict(inputs={'days':'x\0'})]:
        with pytest.raises(PythonFailure):change(p,a['id'],dict(cmd,body=dict(cmd['body'],**patch)))
    assert read(p,a['id'])['revision']==0


def test_ast_never_executes(tmp_path):
    path=tmp_path/'unexpected'
    code=f'open({str(path)!r},"w")\ndef other(): pass\ndef f(n=bad()):\n    """!!python/object:malicious"""\n    return n'
    f=dict(source=code,entrypoint='f',input_schema={'properties':{}},output_schema=None)
    assert suggestion(f)['origin']=='unknown'
    assert suggestion(f)['body']['summary']=='!!python/object:malicious'
    assert not suggestion(dict(f,source=code+'\ndef f(): pass'))['body']
    assert not path.exists()


@pytest.mark.parametrize('fail',range(1,6))
def test_upgrade30_crash_and_schema_guard(tmp_path,ids,fail):
    home=tmp_path/'data'
    with PersonalStore(home,*ids,reserve_bytes=0):pass
    path=home/'personal.sqlite3'
    c=sqlite3.connect(path)
    c.executescript("DROP TABLE skill_bindings; DROP TABLE skill_versions; DROP TABLE skill_commands; DROP TABLE inference_steps; DROP TABLE function_info_heads; DROP TABLE function_info_versions; PRAGMA user_version=30; INSERT INTO function_operations VALUES('old','original','entity');")
    c.close()
    hits=[]
    def fault(at):
        if at.startswith('function_info_'):
            hits.append(at)
            if len(hits)==fail:raise RuntimeError('power loss')
    with pytest.raises(RuntimeError,match='power loss'):PersonalStore(home,*ids,reserve_bytes=0,fault=fault)
    c=sqlite3.connect(path)
    assert c.execute('PRAGMA user_version').fetchone()==(30,)
    assert not c.execute("SELECT name FROM sqlite_master WHERE name LIKE 'function_info_%'").fetchall()
    c.close()
    for _ in range(2):
        with PersonalStore(home,*ids,reserve_bytes=0) as store,store.transaction() as c:
            assert c.execute("SELECT digest FROM function_operations WHERE id='old'").fetchone()[0]=='original'
            assert not c.execute('PRAGMA foreign_key_check').fetchall()
            assert c.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
    c=sqlite3.connect(path)
    c.execute('ALTER TABLE function_info_heads ADD COLUMN surprise TEXT')
    c.close()
    with pytest.raises(PersonalError,match='invalid_schema'):PersonalStore(home,*ids,reserve_bytes=0)


def test_palette_only_verified_fields(pair,monkeypatch):
    from spl.personal.function_info import project_function_info
    from spl.personal.search.semantic import description
    p,a,b=pair
    # Same input hardware sample on both sides, including timestamp and RAM.
    catalog=p.service.local_ai.catalog()
    monkeypatch.setattr(p.service.local_ai,'catalog',lambda:deepcopy(catalog))
    palette=p.service.search
    def search(query):return palette.search(query,scope='functions')['results']
    assert not search('просроченные')
    baseline=palette.search('speech to text',scope='models')
    cmd=request(p,a)
    cmd['body']['examples']=[dict(label='privatecanary',expected='needle')]
    cmd['body']['inputs']['limit']='allowed_duration'
    card=change(p,a['id'],cmd)
    assert search('просроченные')[0]['id']=='function:'+a['id']
    assert search('duration')[0]['matched']==['ports']
    assert not search('privatecanary')
    assert palette.search('speech to text',scope='models')==baseline
    assert 'duration' not in description(project_function_info(a,card,'embedding'))
    assert project_function_info(a,card,'remote') is None
    assert len(search('f1'))==2
    with p.store.transaction() as c:c.execute("UPDATE function_info_versions SET body='{}'")
    assert read(p,a['id'])['damaged'] and not search('просроченные') and len(search('f1'))==2
    change(p,a['id'],request(p,a))
    assert search('просроченные')
    p.revoke(a['id'],dict(operation_id=new_id(),source_digest=a['source_digest']))
    assert not search('просроченные')


def test_supplement_does_not_change_other_scopes_or_caps():
    from spl.personal.search import SearchIndex
    for n in (0,1,100,1024,1025,5000):
        docs=[dict(id=str(i),kind='function',title='f'+str(i),facets={}) for i in range(n)]
        extra=SearchIndex([dict(d,description='speech to text') for d in docs])
        hits=extra.search('speech to text',ignore_parsed=('task',),_ranked=True)
        assert len(hits)==n
        index=SearchIndex(docs+[dict(id='m',kind='model_profile',title='speech',facets={'task':['asr.transcribe']})])
        matches=[(key,'summary') for key,_ in hits]
        assert index.search('speech to text',scope='functions',function_matches=matches)['total']==n
        for scope in ('settings','actions','models','agents','tasks'):
            for sort in ('name','recent','recommended','smallest','largest','best_match'):
                opts=dict(sort=sort,scope=scope)
                assert index.search('speech',function_matches=matches,**opts)==index.search('speech',**opts)


def test_withdraw_preserves_edit_and_history_without_republishing(pair):
    import json
    p,f,_=pair
    entity=f['id']
    change(p,entity,request(p,f))
    q=request(p,f,'save')
    q['body'].update(summary='new draft',examples=[dict(label='q',expected='a')])
    change(p,entity,q)
    assert read(p,entity)['active']==1
    cmd=request(p,f,'withdraw')
    card=change(p,entity,cmd)
    assert card['revision']==3 and card['state']=='withdrawn' and not read(p,entity)['active']
    assert all(card[k]==v for k,v in q['body'].items())
    with p.store.transaction() as db:
        legacy=dict(card,inputs={},outputs={},examples=[],summary='')
        db.execute('UPDATE function_info_versions SET body=? WHERE entity=? AND revision=3',(json.dumps(legacy),entity))
    assert read(p,entity)['recovery']==q['body']
    assert change(p,entity,cmd)==legacy and read(p,entity)['revision']==3
    change(p,entity,request(p,f,'approve'))
    with p.store.transaction() as db:
        db.execute("UPDATE function_info_versions SET body='{}' WHERE entity=? AND revision=4",(entity,))
    assert read(p,entity)['damaged']
    assert change(p,entity,request(p,f,'withdraw'))['revision']==5
    assert read(p,entity)['active'] is None


def test_hint_warnings_and_first_value():
    f=dict(entrypoint='f',source='def f(n):\n    """'+'a'*602+'\n:param n: first\n:param n: next\n:return:\n"""\n    pass',
           input_schema={'properties':{'n':{}}},output_schema=None)
    v=suggestion(f)
    assert set(v['warnings'])=={'summary:truncated','inputs.n:duplicate','outputs.result:empty'}
    assert v['body']['inputs']=={'n':'first'} and v['body']['outputs']=={}


def test_visibility_and_private_fields_do_not_replace_approval(pair,monkeypatch):
    from spl.personal.function_info import project_function_info
    p,a,_=pair
    monkeypatch.setenv('SPL_TASK_ENRICHMENT','1')
    cmd=request(p,a)
    cmd['body'].update(summary='Накладные XLSX/CSV при n >= 1',inputs={'days':'руб/кг'})
    card=change(p,a['id'],cmd)
    assert project_function_info(a,card,'embedding') is None
    assert read(p,a['id'])['visibility']==dict(palette=True,task=True,excluded=[])
    for text in ('root/XLSX/CSV','Authorization: Bearer demo','user@example.test','x=y'):
        cmd=request(p,a)
        cmd['body']['summary']=text
        with pytest.raises(PythonFailure,match='function_info_private'):
            change(p,a['id'],cmd)
        change(p,a['id'],dict(cmd,action='save'))
        assert read(p,a['id'])['active']==1
    assert p.service.search.search('Накладные',scope='functions')['total']==1


def test_delayed_save_and_exact_retry():
    from .test_chat_ui2 import js
    js("""
    import assert from 'node:assert/strict';
    const {PythonScreen}=await import(ROOT_URI+'/python.js');
    const ui=await import(ROOT_URI+'/function-info.js');
    let route='function/a',calls=[],finish,lost=false;
    const card={summary:'old',inputs:{},outputs:{},examples:[],revision:1};
    const draft=structuredClone(card);
    const b={generation:1,draft,info:{enabled:true,revision:0,card,local_version_id:'a'}};
    const screen=Object.create(PythonScreen.prototype);
    const other={info:{local_version_id:'b'}};
    screen.h={route:()=>route,render(){}};
    screen.client={isSessionLoss:()=>false,call:async(path,options)=>{
      if(!options)return {...b.info,card,revision:card.revision};
      calls.push(options.body);
      if(lost)throw new Error('reply lost');
      return new Promise(r=>finish=r);
    }};
    screen.infoEdit=b;
    const save=screen.infoAction('save','a');
    await screen.infoAction('save','a');
    assert.equal(calls.length,1);
    b.draft=ui.edit(b.draft,{dataset:{info:'summary'},value:'new'});
    b.generation++;
    route='function/b';screen.infoEdit=other;
    finish(card);await save;
    assert.equal(b.draft.summary,'new');assert.equal(b.info.revision,1);
    assert.equal(screen.infoEdit,other);
    route='function/a';screen.infoEdit=b;
    globalThis.document={querySelector:()=>null};
    lost=true;await screen.infoAction('save','a');
    assert.equal(calls[1].expected_revision,1);
    lost=false;
    const retry=screen.infoAction('retry','a');
    assert.deepEqual(calls[1],calls[2]);
    card.revision=2;card.summary='new';finish(card);
    await retry;
    assert.equal(b.draft,null);assert.equal(b.info.revision,2);
    """)


def test_conflict_without_input_and_visibility_recovery():
    from .test_chat_ui2 import js
    js("""
    import assert from 'node:assert/strict';
    const {PythonScreen}=await import(ROOT_URI+'/python.js');
    const screen=Object.create(PythonScreen.prototype);
    globalThis.document={querySelector:()=>null};
    screen.h={route:()=>'function/f',render(){}};
    const card={summary:'mine',inputs:{n:'number'},outputs:{},examples:[{label:'old',expected:'n'}]};
    const b=screen.infoEdit={generation:0,info:{card,enabled:true,local_version_id:'f',revision:1,visibility:{palette:false}}};
    let posts=0,offline=true;
    screen.client={isSessionLoss:()=>false,call:async(path,opts)=>{
      if(!opts){
        if(offline)throw Error('offline');
        return {...b.info,revision:2,card:{...card,summary:'other'}};
      }
      if(++posts===1)throw {code:'function_info_changed'};
      assert.equal(opts.body.body.summary,'mine');
      assert.equal(opts.body.expected_revision,2);
      return {...card,revision:3};
    }};
    const act=name=>screen.infoAction(name,'f');
    await act('approve');assert(b.readFailed);assert(b.conflict);
    await act('saved');assert(b.conflict);
    offline=false;await act('read');
    assert.deepEqual(b.draft,card);assert.equal(b.info.card.summary,'other');
    await act('local');assert.equal(posts,1);
    offline=true;await act('approve');
    assert.equal(posts,2);assert.equal(b.info.visibility,null);assert.equal(b.info.active,3);
    await act('read');assert.equal(posts,2);
    """)


def test_blank_edit_is_a_history_boundary(pair):
    p,f,_=pair
    change(p,f['id'],request(p,f))
    q=request(p,f,'save')
    q['body']=dict(summary='',inputs={},outputs={},examples=[])
    change(p,f['id'],q)
    change(p,f['id'],request(p,f,'withdraw'))
    view=read(p,f['id'])
    assert not view['recovery'] and not view['card']['summary'] and not view['active']


@pytest.mark.parametrize('size',[16380,16381,16383,16384])
@pytest.mark.parametrize('action',['save','approve'])
def test_withdrawal_at_revision_ten(pair,size,action):
    p,_,_=pair
    ports=['p'+str(i) for i in range(20)]
    fn=p.save(source(name='unit',source='def unit('+', '.join(k+': int' for k in ports)+') -> int:\n    return p0'))
    fn=p.approve(fn['id'],dict(operation_id=new_id(),source_digest=fn['source_digest']))
    entity=fn['id']
    def put(body):
        q=request(p,fn,action)
        q['body']=body
        return change(p,entity,q)
    body=dict(summary='Description',inputs=dict.fromkeys(ports,'x'),outputs={},examples=[])
    for i in range(8):
        seed=put(body)
    delta=size-len(canonical(seed))
    for key in ports:
        n=min(delta,952)
        body['inputs'][key]+='🌳'*(n//4)+'x'*(n%4)
        delta-=n
    saved=put(body)
    assert len(canonical(saved))==size
    cmd=request(p,fn,'withdraw')
    receipt=change(p,entity,cmd)
    info=read(p,entity)
    assert info['revision']==10 and info['edit_state']=='withdrawn' and not info['active']
    assert len(canonical(info['card']))<=16384 and not info['visibility']['palette']
    assert all(info['card'][k]==v for k,v in body.items())
    if size==16384:
        with pytest.raises(PythonFailure) as failure:
            put(body)
        assert failure.value.code=='function_info_size'
        assert read(p,entity)==info
    body['summary']='OK'
    assert put(body)['revision']==11
    assert change(p,entity,cmd)==receipt and read(p,entity)['revision']==11


def test_meaningful_publication_and_old_description(pair):
    from spl.personal.function_info import verified
    from spl.personal.validation import canonical
    p,f,_=pair
    origin=change(p,f['id'],request(p,f))
    revision=origin['revision']
    for field in ('summary','label','expected','input'):
        q=request(p,f)
        value='\u2800\u3164\ufe0f'
        if field=='summary':q['body'][field]=value
        elif field=='input':q['body']['inputs']['days']=value
        else:q['body']['examples']=[dict(dict(label='Days',expected='?'),**{field:value})]
        with pytest.raises(PythonFailure,match='^function_info_invalid$'):
            change(p,f['id'],q)
        assert read(p,f['id'])['revision']==revision
    old=dict(origin,summary=value)
    assert verified(f,canonical(old).decode(),revision)==old
    for text in ('0','?', '∑','№','👍🏿','а\u0301'):
        q=request(p,f)
        q['body']['summary']=text
        assert change(p,f['id'],q)['summary']==text


def test_comparison_keeps_inputs_and_tracks_latest_snapshot():
    from .test_chat_ui2 import js
    js("""
    import assert from 'node:assert/strict';
    const {edit,updateComparison,problem,command}=await import(ROOT_URI+'/function-info.js');
    const info={revision:4,format:'f',local_version_id:'v',function_ref:{},card:{summary:'first',inputs:{n:'before'},outputs:{},examples:[]}};
    const comparison={innerHTML:''};
    const target={closest:()=>({querySelector:()=>comparison}),dataset:{info:'inputs:n'},value:''};
    const b={info,conflict:true,draft:edit(info.card,target)};
    assert.deepEqual(command(info,b.draft,'approve').body.inputs,{});
    assert.equal(problem(info,b.draft,'approve'),undefined);
    for(const [key,value] of Object.entries({'inputs:n':'<new>',summary:'after','outputs:result':'value','label:0':'sum','expected:0':'amount'})){
        target.dataset.info=key;target.value=value;
        b.draft=edit(b.draft,target);
        updateComparison(b,target);
        assert.ok(comparison.innerHTML.includes(value==='<new>'?'&lt;new&gt;':value));
        assert.ok(!comparison.innerHTML.includes('<new>'));
    }
    assert.equal(command(info,b.draft,'approve').body.examples[0].expected,'amount');
    """)


def test_comparison_projects_saved_values_without_mutation():
    import json
    from spl.personal.function_info import clean
    from .test_chat_ui2 import js
    samples = ['  Team\t  blue ', 'A\u00a0\u0085B', 'A\x1cB', '  —  ', '\u2009\u3000', 'v2  → v3']
    rows = [(s, clean(s, 240, required=False)) for s in samples]
    js("""
    import assert from 'node:assert/strict';
    const {updateComparison, command,problem}=await import(ROOT_URI+'/function-info.js');
    const pane={};
    const target={closest:()=>({querySelector:()=>pane})};
    const ex={label:'Blue',expected:'12'};
    const saved={summary:'Purpose',inputs:{},outputs:{},examples:[ex]};
    const info={revision:1,format:'v',local_version_id:'1',function_ref:{},card:saved};
    const draft={...saved, examples:[{}, {label:'  ',expected:''}, {label:' Blue',expected:'12  '}]};
    for (const [raw,normal] of """+json.dumps(rows)+""") {
        draft.summary=raw;saved.summary=normal;
        const snapshot=JSON.stringify(draft);
        updateComparison({conflict:true,info,draft},target);
        assert.match(pane.innerHTML,/fields match/);
        const payload=command(info,draft,'save').body;
        assert.equal(payload.summary,normal);
        assert.deepEqual(payload.examples,[ex]);
        assert.equal(JSON.stringify(draft),snapshot);
    }
    draft.inputs={x:'—'};
    updateComparison({conflict:true,info,draft},target);
    assert.match(pane.innerHTML,/Not filled/);assert.match(pane.innerHTML,/—/);
    draft.summary=String.fromCodePoint(0xfeff);
    assert.equal(problem(info,draft,'save').key,'summary');
    """)
