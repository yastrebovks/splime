from .test_chat_ui2 import js


def test_reload_restores_message_question_and_authorized_media_without_dispatch():
    js('''const {ChatScreen}=await import(ROOT_URI+'/chat.js');globalThis.document={visibilityState:'hidden'};const saved=new Map(),calls=[];const client={session:{installation_id:'home-a'},call:async(path,o)=>{calls.push([path,o]);const record=saved.get(path)||{text:'',revision:0};if(o){if(record.revision!==o.body.expected_revision)throw {code:'revision_conflict'};saved.set(path,{text:o.body.text,revision:record.revision+1});}return saved.get(path)||record;}};
const h={route:()=> 'chat/a',owner:()=>1,owns:()=>true,render:()=>{}},chat={id:'a',messages:[{approval_run:{pending:{id:'question',kind:'question'}}}]},one=new ChatScreen(client,h);one.current=chat;await one.drafts.restore(chat);one.message='Сохранить частный черновик.';one.attachments=[{media_ref:'media:'+'a'.repeat(64),media_type:'image/png',name:'private.png'}];one.drafts.snapshot();one.questionDrafts.question={text:'Blue, with a white handle'};one.drafts.queue('question-question',one.questionDrafts.question.text);for(const record of one.drafts.records.values())await one.drafts.save(record);one.drafts.dispose();
const two=new ChatScreen(client,h);two.current=chat;await two.drafts.restore(chat);if(two.message!=='Сохранить частный черновик.'||two.questionDrafts.question.text!=='Blue, with a white handle'||two.attachments[0].name!=='private.png')throw Error('Reload lost acknowledged private draft');if(calls.some(([p,o])=>p.endsWith('/send')||p.endsWith('/answer')))throw Error('Recovery dispatched inference or answer');two.drafts.dispose();''')


def test_chat_navigation_does_not_move_drafts_and_late_load_cannot_overwrite_input():
    js('''const {ChatScreen}=await import(ROOT_URI+'/chat.js');const saved=new Map();const client={session:{installation_id:'one'},call:async(p,o)=>{const r=saved.get(p)||{revision:0,text:''};if(o)saved.set(p,{revision:r.revision+1,text:o.body.text});return saved.get(p)||r;}};const s=new ChatScreen(client,{route:()=> 'chat/a',render:()=>{}});s.current={id:'a',messages:[]};await s.drafts.restore(s.current);s.message='A only';s.drafts.snapshot();for(const r of s.drafts.records.values())await s.drafts.save(r);s.current={id:'b',messages:[]};await s.drafts.restore(s.current);if(s.message||s.attachments.length)throw Error('Chat A leaked into B');s.current={id:'a',messages:[]};await s.drafts.restore(s.current);if(s.message!=='A only')throw Error('Navigation erased A');s.message='Keep newer typing';await s.drafts.restore({id:'b',messages:[]},()=>false);if(s.message!=='Keep newer typing')throw Error('Late response overwrote another screen');s.drafts.dispose();''')


def test_conflicting_draft_is_kept_locally_and_never_blindly_overwrites_saved_revision():
    js('''const {ChatScreen}=await import(ROOT_URI+'/chat.js');let writes=0;const s=new ChatScreen({session:{installation_id:'one'},call:async(p,o)=>{if(o){writes++;throw {code:'revision_conflict'}}return {text:'Existing',revision:4};}},{route:()=> 'chat/a',render:()=>{}});s.current={id:'a',messages:[]};await s.drafts.restore(s.current);s.message='My unsaved text';s.drafts.snapshot();const row=s.drafts.records.get(s.drafts.scope('text'));await s.drafts.save(row);if(writes!==1||!row.dirty||s.message!=='My unsaved text'||!s.drafts.status().includes('another tab'))throw Error('Conflict erased input or was overwritten');s.drafts.dispose();''')


def test_draft_limit_is_reported_without_truncating_or_changing_message_limit():
    js('''const {ChatScreen}=await import(ROOT_URI+'/chat.js');
const long='я'.repeat(20000),attempts=[],budgetMessage='The selected draft byte budget was reached. Review Resources.';let reject=false,revision=0;
const s=new ChatScreen({session:{installation_id:'one'},call:async(p,o)=>{if(!o)return {text:'',revision};attempts.push([p,o]);if(reject)throw {code:'invalid_schema',publicMessage:budgetMessage};if(o.body.expected_revision!==revision)throw Error('Wrong revision');return {text:o.body.text,revision:++revision};}},{route:()=> 'chat/a',render:()=>{}});
s.current={id:'a',messages:[]};await s.drafts.restore(s.current);s.message=long;s.drafts.snapshot();const row=s.drafts.records.get(s.drafts.scope('text'));await s.drafts.save(row);
if(attempts.length!==1||attempts[0][1].method!=='PUT'||attempts[0][1].body.text!==long||s.message!==long||row.dirty||row.revision!==1||!s.drafts.status().includes('saved'))throw Error('Configured budget did not accept intact input above the former 32 KiB limit');
reject=true;s.message=long+' unchanged after rejection';s.drafts.snapshot();await s.drafts.save(row);
if(attempts.length!==2||attempts[1][1].body.text!==s.message||attempts[1][1].body.expected_revision!==1||s.message!==long+' unchanged after rejection'||row.revision!==1||!row.dirty||s.drafts.status()!==budgetMessage||attempts.some(([p])=>!p.startsWith('/input-drafts/')))throw Error('Backend budget rejection changed input, revision, or dispatched a message');
s.drafts.dispose();''')


def test_chat_drafts_removed_atomically_and_blocked_on_reopen(tmp_path, monkeypatch):
    from contextlib import closing
    import pytest
    from spl.personal.local_service import LocalService
    from spl.personal.validation import new_id
    from spl.personal.errors import PersonalError

    ids=tuple(new_id() for _ in range(3))
    monkeypatch.setenv('SPL_PERSONAL_HOST_ROOT', str(tmp_path/'host'))
    def open_service():
        return closing(LocalService(tmp_path/'home',ids,reserve_bytes=0))
    with open_service() as s:
        monkeypatch.setattr(s.local_ai,'model',lambda _: {'state':'ready'})
        a,b=[s.chats.create(dict(backend='local',model='qwen3.5-4b'))['id'] for _ in range(2)]
        run=new_id()
        prefix='chat-'+a+'-'
        keys=[prefix+scope+suffix for scope in ('',new_id()+'-') for suffix in
              ('text','media','composer-v2','name-'+run,'save-'+run,'repeat-3-'+run,'question-'+run)]
        keep=['chat-'+b+'-composer-v2',prefix+'text-other',prefix+'question-', 'chat-large-text','native-function-compose']
        for key in keys+keep:
            s.scheduler.input(key,dict(expected_revision=0,text='private'))
        s.chats.delete(a,dict(confirm=True))
        with s.store.transaction() as db:
            assert set(keys).isdisjoint(r[0] for r in db.execute('SELECT scope FROM input10'))
            db.execute('INSERT INTO input10 VALUES(?,1,?)',(keys[0],'{"text":"legacy"}'))
    with open_service() as s:
        for k in keys+[prefix+'question-'+new_id()]:
            for value in (None,dict(expected_revision=0,text='late'),dict(expected_revision=1,text='retry')):
                with pytest.raises(PersonalError,match='missing_entity'):
                    s.scheduler.input(k,value)
        for k in keep:
            assert s.scheduler.input(k)['text']=='private'
        with s.store.transaction() as db:
            assert db.execute("SELECT body FROM input10 WHERE scope=?",(keys[0],)).fetchone()[0]=='{"text":"legacy"}'


def test_instruction_is_bound_to_edition_and_exact_edit():
    js(r"""
    import assert from 'node:assert/strict';
    const {rememberNote,restoreNote}=await import(ROOT_URI+'/task-chat.js');
    globalThis.document={};
    const screen={client:{session:{generation:1}},current:{id:'room',task:{id:'A',edition:2}}};
    const field={dataset:{stepNote:'same'},value:'\n  Ω',selectionStart:1,selectionEnd:3,selectionDirection:'backward'};
    const original=rememberNote(screen,field);
    screen.current.task.revision=89;
    function read(){
        const other={dataset:field.dataset,value:'',setSelectionRange(...args){this.range=args;}};
        restoreNote(screen,other);
        return other;
    }
    assert.equal(read().value,field.value);
    assert.deepEqual(read().range,[1,3,'backward']);
    screen.current.task.id='B';
    assert.equal(read().value,'');
    rememberNote(screen,{...field,value:'different'});
    screen.current.task.id='A';
    assert.equal(read().value,field.value);
    rememberNote(screen,{...field,value:'newer'});
    assert.notEqual(rememberNote(screen,field),original);
    screen.current.task.edition++;
    assert.equal(read().value,'');
    screen.current.task.edition--;
    screen.client.session.generation++;
    assert.equal(read().value,'');
    """)


def test_fleet_independent_edits_and_addressed_retries():
    js("""
    import assert from 'node:assert/strict';
    const {action,input,deleted,retire}=await import(ROOT_URI+'/fleet-chat.js');
    globalThis.document={getElementById:()=>null};
    const h={open(){},render(){},owner:()=>1,owns:()=>true};
    let model={selection:'ticket',grant_revision:1,model:{profile:'first'}},release;
    const requests=[];
    const client={session:{generation:1},isSessionLoss:()=>false,call:async(url,data)=>{
        if(url.endsWith('models'))return [model];
        assert(url.endsWith('prepare'));
        requests.push(data.body);
        return new Promise(ok=>release=ok);
    }};
    const s={h,client},edit=value=>input(s,{id:'fleet-text',value});
    const source=id=>({id,messages:[{content:'unchanged'}],fleet_actions:{choose:true}});
    const select=async()=>{await action(s,'models');input(s,{id:'fleet-model',value:model.selection});};
    const choose=async id=>{s.current=source(id);await action(s,'choose');s.current=null;};
    const pick=id=>action(s,'resume',{dataset:{buffer:id}});
    await select();edit('first');
    const root=s.fleetDraft.id;
    await choose('B');edit('same');const b=s.fleetDraft.id;
    await choose('C');edit('same');const c=s.fleetDraft.id;
    deleted(s,source('B'));deleted(s,source('C'));
    assert.notEqual(b,c);assert.equal(s.fleetBuffers.size,3);
    await choose('untouched');deleted(s,source('untouched'));
    assert.equal(s.fleetBuffers.size,3);
    await pick(b);await select();
    const slow=action(s,'prepare');
    retire(s);await pick(root);release({id:'opened'});await slow;
    assert.equal(s.fleetDraft.text,'first');
    assert.equal(s.fleetBuffers.get(b).pending.result,'opened');
    await pick(b);model={...model,selection:'rotated'};await select();
    const retry=action(s,'prepare');assert.equal(requests[1],requests[0]);
    edit('keep this');release({id:'opened'});await retry;
    assert.equal(s.fleetDraft.text,'keep this');
    await pick(c);await select();
    const separate=action(s,'prepare');
    assert.notEqual(requests[2].operation_id,requests[0].operation_id);
    assert.deepEqual(Object.keys(requests[2]).sort(),['operation_id','selection','text']);
    retire(s);release({id:'next'});await separate;
    model={selection:'third',grant_revision:2,model:{profile:'second'}};
    await select();const changed=action(s,'prepare');
    assert.notEqual(requests[2].operation_id,requests[3].operation_id);
    release({id:'changed'});await changed;
    assert.equal(s.fleetDraft.text,'first');
    client.session.generation++;
    await action(s,'models');
    assert.equal(s.fleetDraft.text,'');
    """)


def test_review_follows_decisions_not_selector_or_equal_text():
    js(r"""
    import assert from 'node:assert/strict';
    const {action,input,chooser}=await import(ROOT_URI+'/fleet-chat.js');
    globalThis.document={documentElement:{lang:'en'},getElementById:()=>null};
    const calls=[],opened=[];
    let finish;
    const a={selection:'a',owner:'alice',target:{machine_id:'mac',installation_id:'here'},
       grant_revision:1,model:{profile:'local',revision:1},limits:{tokens:200,requests:4}};
    const b={...a,selection:'b',owner:'bob'};
    let items=[a,b];
    const screen={h:{owner:()=>1,owns:()=>true,render(){},open:k=>opened.push(k),fleetChat:()=>true},
      client:{session:{generation:1},isSessionLoss:()=>false,call:(url,options)=>{
        if(url.endsWith('/models'))return items;
        assert(url.endsWith('/prepare'));
        calls.push(options.body);
        return new Promise((ok,fail)=>finish={ok,fail});
      }}};
    const select=value=>input(screen,{id:'fleet-model',value});
    const edit=value=>input(screen,{id:'fleet-text',value});
    const load=()=>action(screen,'models');
    const original='\n  One\nTwo  ';
    const retry=()=>{
      const html=chooser(screen);
      assert.match(html,/fleet-separate/);
      assert.match(html,/Retry preparation/);
    };
    const distinct=()=>{
      const html=chooser(screen);
      assert.doesNotMatch(html,/fleet-separate/);
      assert.match(html,/separate review/i);
    };
    const lost=async()=>{
      const sent=action(screen,'prepare');
      finish.fail(new Error('lost'));
      await sent;
      retry();
    };
    await load();edit(original);await lost();
    edit(original);await load();retry();
    items=[{...a,selection:'refreshed',limits:{requests:4,tokens:200}},b];
    await load();
    if(!screen.fleetDraft.selection)select('refreshed');
    retry();await lost();assert.equal(calls[0],calls[1]);
    select('b');select('refreshed');distinct();
    await lost();
    assert.notEqual(calls[2].operation_id,calls[0].operation_id);
    assert.equal(calls[2].selection,'refreshed');
    edit('edited');edit(original);distinct();
    const later=action(screen,'prepare');
    edit('edited');edit(original);
    finish.ok({id:'late'});await later;
    assert.deepEqual(opened,[]);distinct();
    assert.match(chooser(screen),/#chat\/late/);
    assert.equal(screen.fleetDraft.text,original);
    await lost();
    for(const changed of [{grant_revision:2},{model:{...a.model,revision:2}},{availability:'busy'}]){
      const old=calls.at(-1);
      items=[{...items[0],...changed}];
      await load();
      assert.equal(screen.fleetDraft.selection,'');distinct();
      const n=calls.length;
      await action(screen,'prepare');
      assert.equal(calls.length,n);
      items=[{...a,selection:'refreshed'}];await load();
      select('refreshed');distinct();await lost();
      assert.notEqual(calls.at(-1).operation_id,old.operation_id);
    }
    const request=action(screen,'prepare');
    edit('Another request');
    finish.fail({status:409});await request;
    assert.equal(screen.fleetDraft.text,'Another request');
    assert.equal(screen.fleetDraft.selection,'refreshed');
    assert.equal(screen.error,'');
    assert.deepEqual(opened,[]);
    """)


def test_review_identity_survives_out_of_order_responses_and_refuses_a_stale_control():
    js(r"""
    import assert from 'node:assert/strict';
    const {chooser,action,input,retire}=await import(ROOT_URI+'/fleet-chat.js');
    globalThis.document={documentElement:{lang:'en'},getElementById:()=>null};
    const posted=[],opened=[],resolvers=[];
    const item={owner:'user',selection:'choice',target:{machine_id:'device',installation_id:'id'},
        grant_revision:1,model:{profile:'sample',revision:'1'}};
    const s={h:{owner:()=>1,owns:()=>true,fleetChat:()=>true,render(){},open:id=>opened.push(id)},
        client:{session:{generation:1},isSessionLoss:()=>false,call:(url,options)=>{
          if(url.endsWith('/models'))return [item];
          posted.push(options.body);return new Promise((ok,fail)=>resolvers.push({ok,fail}));
        }}};
    const edit=value=>input(s,{id:'fleet-text',value});
    await action(s,'models');edit('A');
    const a=action(s,'prepare');
    retire(s);edit('B');
    const b=action(s,'prepare');
    resolvers[1].fail(new Error('lost'));await b;
    resolvers[0].ok({id:'first'});await a;
    assert.doesNotMatch(chooser(s),/#chat\/first/);
    assert.equal(opened.length,0);
    const old={dataset:{attempt:posted[0].operation_id},isConnected:true};
    const stale=action(s,'prepare',old);
    assert.equal(posted.length,2);await stale;
    const retry=action(s,'prepare');assert.equal(posted[1],posted[2]);
    resolvers[2].fail(new Error('lost again'));await retry;
    assert.doesNotMatch(chooser(s),/#chat\/first/);
    const final=action(s,'prepare');assert.equal(posted[1],posted[3]);
    resolvers[3].ok({id:'second'});await final;
    assert.deepEqual(opened,['chat/second']);
    await action(s,'models');edit('C');
    const third=action(s,'prepare');
    s.client.session.generation++;
    resolvers[4].ok({id:'another'});await third;
    assert.deepEqual(opened,['chat/second']);assert.doesNotMatch(chooser(s),/#chat\/another/);
    """)
