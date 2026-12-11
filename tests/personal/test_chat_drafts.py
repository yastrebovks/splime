from .test_chat_ui2 import js


def test_reload_restores_message_question_and_authorized_media_without_dispatch():
    js("""const {ChatScreen}=await import(ROOT_URI+'/chat.js');globalThis.document={visibilityState:'hidden'};const saved=new Map(),calls=[];const client={session:{installation_id:'home-a'},call:async(path,o)=>{calls.push([path,o]);const record=saved.get(path)||{text:'',revision:0};if(o){if(record.revision!==o.body.expected_revision)throw {code:'revision_conflict'};saved.set(path,{text:o.body.text,revision:record.revision+1});}return saved.get(path)||record;}};
const h={route:()=> 'chat/a',owner:()=>1,owns:()=>true,render:()=>{}},chat={id:'a',messages:[{approval_run:{pending:{id:'question',kind:'question'}}}]},one=new ChatScreen(client,h);one.current=chat;await one.drafts.restore(chat);one.message='Сохранить частный черновик.';one.attachments=[{media_ref:'media:'+'a'.repeat(64),media_type:'image/png',name:'private.png'}];one.drafts.snapshot();one.questionDrafts.question={text:'Blue, with a white handle'};one.drafts.queue('question-question',one.questionDrafts.question.text);for(const record of one.drafts.records.values())await one.drafts.save(record);one.drafts.dispose();
const two=new ChatScreen(client,h);two.current=chat;await two.drafts.restore(chat);if(two.message!=='Сохранить частный черновик.'||two.questionDrafts.question.text!=='Blue, with a white handle'||two.attachments[0].name!=='private.png')throw Error('Reload lost acknowledged private draft');if(calls.some(([p,o])=>p.endsWith('/send')||p.endsWith('/answer')))throw Error('Recovery dispatched inference or answer');two.drafts.dispose();""")


def test_chat_navigation_does_not_move_drafts_and_late_load_cannot_overwrite_input():
    js(
        """const {ChatScreen}=await import(ROOT_URI+'/chat.js');const saved=new Map();const client={session:{installation_id:'one'},call:async(p,o)=>{const r=saved.get(p)||{revision:0,text:''};if(o)saved.set(p,{revision:r.revision+1,text:o.body.text});return saved.get(p)||r;}};const s=new ChatScreen(client,{route:()=> 'chat/a',render:()=>{}});s.current={id:'a',messages:[]};await s.drafts.restore(s.current);s.message='A only';s.drafts.snapshot();for(const r of s.drafts.records.values())await s.drafts.save(r);s.current={id:'b',messages:[]};await s.drafts.restore(s.current);if(s.message||s.attachments.length)throw Error('Chat A leaked into B');s.current={id:'a',messages:[]};await s.drafts.restore(s.current);if(s.message!=='A only')throw Error('Navigation erased A');s.message='Keep newer typing';await s.drafts.restore({id:'b',messages:[]},()=>false);if(s.message!=='Keep newer typing')throw Error('Late response overwrote another screen');s.drafts.dispose();"""
    )


def test_conflicting_draft_is_kept_locally_and_never_blindly_overwrites_saved_revision():
    js(
        """const {ChatScreen}=await import(ROOT_URI+'/chat.js');let writes=0;const s=new ChatScreen({session:{installation_id:'one'},call:async(p,o)=>{if(o){writes++;throw {code:'revision_conflict'}}return {text:'Existing',revision:4};}},{route:()=> 'chat/a',render:()=>{}});s.current={id:'a',messages:[]};await s.drafts.restore(s.current);s.message='My unsaved text';s.drafts.snapshot();const row=s.drafts.records.get(s.drafts.scope('text'));await s.drafts.save(row);if(writes!==1||!row.dirty||s.message!=='My unsaved text'||!s.drafts.status().includes('another tab'))throw Error('Conflict erased input or was overwritten');s.drafts.dispose();"""
    )


def test_draft_limit_is_reported_without_truncating_or_changing_message_limit():
    js("""const {ChatScreen}=await import(ROOT_URI+'/chat.js');
const long='я'.repeat(20000),attempts=[],budgetMessage='The selected draft byte budget was reached. Review Resources.';let reject=false,revision=0;
const s=new ChatScreen({session:{installation_id:'one'},call:async(p,o)=>{if(!o)return {text:'',revision};attempts.push([p,o]);if(reject)throw {code:'invalid_schema',publicMessage:budgetMessage};if(o.body.expected_revision!==revision)throw Error('Wrong revision');return {text:o.body.text,revision:++revision};}},{route:()=> 'chat/a',render:()=>{}});
s.current={id:'a',messages:[]};await s.drafts.restore(s.current);s.message=long;s.drafts.snapshot();const row=s.drafts.records.get(s.drafts.scope('text'));await s.drafts.save(row);
if(attempts.length!==1||attempts[0][1].method!=='PUT'||attempts[0][1].body.text!==long||s.message!==long||row.dirty||row.revision!==1||!s.drafts.status().includes('saved'))throw Error('Configured budget did not accept intact input above the former 32 KiB limit');
reject=true;s.message=long+' unchanged after rejection';s.drafts.snapshot();await s.drafts.save(row);
if(attempts.length!==2||attempts[1][1].body.text!==s.message||attempts[1][1].body.expected_revision!==1||s.message!==long+' unchanged after rejection'||row.revision!==1||!row.dirty||s.drafts.status()!==budgetMessage||attempts.some(([p])=>!p.startsWith('/input-drafts/')))throw Error('Backend budget rejection changed input, revision, or dispatched a message');
s.drafts.dispose();""")
