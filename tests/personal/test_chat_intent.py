"""Regression checks at the boundary of an owner gesture and an accepted turn."""
from copy import deepcopy

import pytest

from spl.personal import task_controls,task_process
from spl.personal.local_python.service import PythonFailure
from spl.personal.validation import new_id
from .test_chat_queue_lifecycle import accepted_chat,python_service
from .test_chat_ui2 import js
from .test_task_corrections import upload


def finish(x, text):
    state=x.s.chats.get(x.chat['id'])
    x.records[state['active']].update(state='succeeded',request_end_confirmed=True,text=text,
                                     native_dispatch_started=True,input_tokens=4,output_tokens=4)
    saved=x.s.chats.get(x.chat['id'])
    assert not saved['active']
    return saved['messages']


def anchor(rows):
    return dict(user=rows[-2]['id'],tail=rows[-1]['id'])


def test_new_answer_invalidates_the_anchor_even_for_the_same_question(accepted_chat):
    x=accepted_chat
    send=lambda **data:x.s.chats.send(x.chat['id'],data)
    send(text='Question')
    first=finish(x,'One')
    regeneration=dict(regenerate=True,expected_turn=anchor(first),operation_id=new_id())
    send(**regeneration)
    second=finish(x,'Two')
    assert anchor(first)['user']==anchor(second)['user'] and anchor(first)!=anchor(second)
    assert not send(**regeneration)['active']
    for command in (dict(edit_last=True,text='Revision'),dict(regenerate=True),{'continue':True}):
        with pytest.raises(PythonFailure) as error:
            send(expected_turn=anchor(first),operation_id=new_id(),**command)
        assert error.value.code=='turn_changed'
    assert len(x.calls)==2
    assert [m['content'] for m in x.s.chats.get(x.chat['id'])['messages']]==['Question','Two']


def test_only_exact_turn_files_survive_edit_and_empty_list_clears_metadata(accepted_chat):
    x=accepted_chat
    for name in ['first','last']:
        ref=upload(x.s.sources,('id\n'+name+'\n').encode(),name+'.csv')['media_ref']
        x.s.chats.send(x.chat['id'],dict(text=name,attachments=[ref]))
        rows=finish(x,'Answer')
    first=rows[0]['attachments'][0]
    old=rows[-2]['attachments'][0]
    def edit(files):
        return x.s.chats.send(x.chat['id'],dict(text='Changed',edit_last=True,operation_id=new_id(),
                                                expected_turn=anchor(rows),attachments=files))
    with pytest.raises(PythonFailure) as denied:
        edit([old,first])
    assert denied.value.status==403 and len(x.calls)==2
    assert x.s.chats.get(x.chat['id'])['messages'][-2]['content']=='last'
    edit([old])
    rows=finish(x,'Kept')
    assert rows[-2]['attachment_metadata'][old]['filename']=='last.csv'
    edit([])
    rows=finish(x,'Cleared')
    assert not rows[-2].get('attachments') and not rows[-2].get('attachment_metadata')
    assert not rows[-1]['accepted_request']['user'].get('attachments')


@pytest.mark.parametrize('bad',[{'files':[]},{'process_version':19},{'file_inputs':{'a':'x'}},
                                {'file_inputs':{'a':'x','b':'y','spare':'z'}},{'file_inputs':[] }])
def test_invalid_file_map_never_reaches_snapshot(bad):
    published=dict(version=20,fields=[dict(id=id_,type='file') for id_ in ('a','b')],columns={'a':[],'b':[]})
    saved=dict(task=dict(published=published))
    prior=deepcopy(saved)
    body=dict(file_inputs={'a':'x','b':'y'},process_version=20)
    with pytest.raises(PythonFailure) as err:
        task_process.repeat(None,saved,new_id(),body|bad)
    assert err.value.code=='task_repeat_files' and saved==prior


@pytest.mark.parametrize('text',['Запусти, если я подтвержу','Не надо запускать 👍🏻','👍 Запусти только шаг 3',
 'Запуск?','Удали слово «старт»','Запусти план №2 вместо №1','Start this task tomorrow','Bitte nicht starten',
 'Run plan 8?','👍🏻','Запусти файл с именем план 2.csv','Запусти и переименуй результат'])
def test_modifiers_never_grant_execution(text):
    chat=dict(task=dict(edition=2,accepted=2,phase='ready',revision=3,plan={'title':'Test'}),messages=[dict(content=text)])
    before=deepcopy(chat)
    assert not task_controls.local_control(chat,text) and chat==before


def test_slots_do_not_compact_and_composer_marker_is_literal_text():
    js("""const {replayFiles,ChatDrafts}=await import(ROOT_URI+'/chat-drafts.js');
    const task={published:{version:4,fields:['left','right'].map(id=>({type:'file',id}))}};
    const a={},b={},c={};
    replayFiles(task,[a,b]);
    if(replayFiles(task,[b]).slots.has('left'))throw Error('Compacted a missing field');
    const result=replayFiles(task,[b,c]);
    if(result.slots.get('right')!==b||result.slots.get('left')!==c)throw Error('Wrong binding');
    task.published.version++;
    if(replayFiles(task,[c,b]).slots.size)throw Error('Carried files into a different version');
    const records=new Map(),chat={id:'demo',messages:[]};
    const make=()=>({current:chat,message:'',attachments:[],h:{route:()=>'',render(){}},
      client:{session:{installation_id:'test'},call:async(k,o)=>{
       if(o)records.set(k,{text:o.body.text,revision:o.body.expected_revision+1});
       return records.get(k)||{text:'',revision:0};
      }}});
    const first=make(),second=make(),original=new ChatDrafts(first),loaded=new ChatDrafts(second);
    await original.restore(chat);
    first.message='@splime/composer/2:{"text":"surprise"}';
    await original.flushComposer();original.dispose();
    await loaded.restore(chat);
    if(second.message!==first.message||second.editing||second.attachments.length)throw Error('Interpreted plain text as a draft');
    loaded.dispose();""")


def test_numeric_controls_check_the_wire_value_in_every_notation():
    js("""const {parseArgument}=await import(ROOT_URI+'/inputs.js');
    globalThis.document={documentElement:{lang:'ru'}};
    const read=text=>parseArgument(text,{type:'number'});
    for(const raw of ['9007199254740993.0','-9007199254740993e0','9,007199254740993e15','9e-400','1e309']){
        let message;
        try{read(raw);}catch(error){message=error.message;}
        if(!message||!/[а-я]/.test(message))throw Error('Missing local diagnostic for '+raw);
    }
    for(const [raw,expected] of [['1e30',1e30],['0e-400',0],['-1,25',-1.25],['9007199254740991.0',Number.MAX_SAFE_INTEGER]]){
        if(read(raw)!==expected)throw Error('Changed numeric value for '+raw);
    }""")


def test_acknowledged_text_cannot_be_reintroduced_by_a_failed_refresh():
    js("""const {ChatScreen}=await import(ROOT_URI+'/chat.js');
    const owner={}, sent=[];
    const screen=new ChatScreen({isSessionLoss:()=>false,call:async(path,options)=>{
        if(options){sent.push(options.body.text);return {};}
        throw {status:422,publicMessage:'Refresh failed'};
    }},{owner:()=>owner,route:()=> 'chat/a',owns:o=>o===owner,render(){}});
    screen.current={id:'a',messages:[],active:null};screen.message='Delivered';
    const pending=screen.submit({id:'chat-send'});
    screen.input({id:'chat-message',value:'New draft'});
    await pending;
    if(screen.message!=='New draft'||sent.length!==1||!screen.pendingSend()?.unconfirmed)
        throw Error('A read error after acceptance restored the previous send');
    screen.retire();""")


def test_rejected_send_with_files_stays_separate_from_later_typing():
    js("""const {ChatScreen}=await import(ROOT_URI+'/chat.js');
    const owner={};
    const screen=new ChatScreen({isSessionLoss:()=>false,call:async()=>{throw {status:422};}},
      {owner:()=>owner,route:()=> 'chat/a',owns:o=>o===owner,render(){}});
    screen.current={id:'a',messages:[],active:null};screen.message='Review';
    screen.attachments=[{media_ref:'media:one',name:'input.csv'},{media_ref:'media:two',name:'input.csv'}];
    const panel=screen.attachmentPanel();
    for(const n of [1,2])if(!panel.includes('aria-label="Remove attachment input.csv · '+n+'"'))
        throw Error('Cannot distinguish same-name files');
    const pending=screen.submit({id:'chat-send'});
    screen.input({id:'chat-message',value:'Other request'});
    await pending;
    if(screen.message!=='Other request'||screen.attachments.length||screen.rejectedDraft?.media.length!==2)
        throw Error('Rejected uploads crossed into later typing');
    screen.retire();""")
