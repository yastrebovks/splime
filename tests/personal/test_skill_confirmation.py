"""Command reads, rendering reads and server transactions have independent lifetimes."""
import pytest

from .test_chat_ui2 import js


@pytest.mark.parametrize("case", ["stale", "lost", "empty", "edit", "conflict", "success"])
def test_command_read(case):
    js("const scenario="+repr(case)+";"+r"""
    import assert from 'node:assert/strict';
    import {setImmediate as tick} from 'node:timers/promises';
    const {AgentScreen}=await import(ROOT_URI+'/agents.js');
    const {action,input}=await import(ROOT_URI+'/skills.js');
    const field={id:'skill-prompt-card',value:'revised',isConnected:true,closest:()=>null};
    let accept,opened;
    globalThis.window={addEventListener(){},removeEventListener(){}};
    globalThis.document={body:{append(){}},getElementById:k=>k===field.id?field:null,
      createElement:()=>({querySelectorAll:()=>[{focus(){}}],querySelector:()=>null,remove(){},
        addEventListener(k,f){if(k==='click')accept=()=>f({target:{closest:()=>({dataset:{decision:'yes'}})}});}})};
    const agent={id:'a',state:'approved',definition:{tools:[]}};
    const selection={id:'card',revision:1,fingerprint:'doc'};
    const row={...selection,state:'reviewed',bindings:[{agent:'a',mode:'manual',revision:1}]};
    const old={agent_id:'a',selection,operation_id:'original',state:'accepted',generation:1,run_id:'first'};
    const changed={agent_id:'a',selection,operation_id:'different',state:'prepared',generation:2};
    const catalog=fact=>({enabled:true,intent_version:1,items:[row],intents:[fact],prompt_bytes:2048});
    const replies=[],writes=[];
    let fact=old;
    const client={session:{installation_id:'local',project_id:'p',generation:1,owner_id:'o'},isSessionLoss:()=>false,
      async call(path,{body}={}){
        if(body){
          writes.push(body);
          if(body.action==='seen')return fact={...old,state:'seen'};
          if(body.action==='prepare'){
            assert.equal(body.expected,1);
            if(scenario==='conflict'){fact=changed;throw Object.assign(new Error('occupied'),{status:409});}
            return fact={...changed,operation_id:body.operation_id};
          }
          assert.equal(body.operation_id,fact.operation_id);
          assert.equal(body.intent.generation,2);
          return {id:'second'};
        }
        if(path==='/skills'&&replies.length<2)return new Promise((ok,fail)=>replies.push({ok,fail}));
        if(path==='/skills')return catalog(fact);
        if(path==='/agents/a')return agent;
        return path.startsWith('/local-ai/catalog')?{profiles:[]}:[];
      }};
    const h={owner:()=>1,owns:()=>true,route:()=>'agent/a',query:()=>new URLSearchParams(),
      open:x=>opened=x,render(){},manualSkills:()=>true};
    const screen=new AgentScreen(client,h);
    screen.skills=catalog(old);screen.current=agent;screen.page=()=>'';screen.schedule=()=>{};
    input(screen,field);
    const operation=action(screen,'new','card');
    accept();await tick();
    const background=screen.enter(h.route());await tick();
    assert.equal(replies.length,2);
    assert.equal(writes.length,0);
    if(scenario==='edit')for(const text of ['x','revised']){field.value=text;input(screen,field);}
    if(scenario==='lost')replies[0].fail(new Error('offline'));
    else replies[0].ok(scenario==='empty'?{...catalog(old),intents:null}:catalog(scenario==='stale'?changed:old));
    await operation;
    replies[1].ok(catalog(old));await background;
    const draft=[...screen.skillDrafts.values()][0];
    assert(!screen.busy&&!draft.sending);
    if(scenario==='success'){
      assert.deepEqual(writes.map(x=>x.action||'run'),['seen','prepare','run']);
      assert.notEqual(writes[1].operation_id,old.operation_id);
      assert.equal(opened,'agent-run/second');
    }else{
      assert.equal(writes.length,scenario==='conflict'?2:0);
      assert.equal(opened,undefined);
      assert.equal(draft.text,'revised');
      assert.ok(screen.error);
      if(['conflict','stale'].includes(scenario))assert.equal(screen.skills.intents[0].operation_id,'different');
    }
    """)
