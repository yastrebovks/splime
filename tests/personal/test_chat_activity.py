"""Deterministic projections, independent of the renderer clock and UI locale."""
from .test_chat_ui2 import js

BASE=r"""
import assert from 'node:assert/strict';
const {activity,activityBar}=await import(ROOT_URI+'/chat-activity.js');
const m={role:'assistant',request_id:'r',state:'generating',end_confirmed:false};
const c={id:'a',active:'r',messages:[m],dialogue:{response_language:'ru'}};
const screen={stopRequests:new Map()};
const status=(t=1)=>activity(c,screen,t).code;
"""

def test_polling_clocks_are_not_a_heartbeat():
    js(BASE+r"""
assert.equal(status(0),'waiting');
assert.equal(status(29999),'waiting');
m.duration_seconds=3001;m.revision=3001;c.updated_at=67892;
assert.equal(status(30000),'stale');
assert.equal(activity(c,screen,31000).detail,'Жду ответа модели');
m.reasoning='one';assert.equal(status(31001),'generating');
assert.equal(status(62000),'stale');
m.content='first';assert.equal(status(62001),'generating');
m.request_id=c.active='next';m.content='';m.reasoning='';assert.equal(status(92001),'waiting');
screen.activityOffline=true;assert.equal(status(92002),'offline');
screen.activityOffline=false;assert.equal(status(92003),'waiting');
""")

def test_queue_question_stop_and_task_outcome_have_priority():
    js(BASE+r"""
m.state='queued';assert.equal(status(0),'queued');assert.equal(status(70000),'queued');
screen.stopRequests.set('a:r','unconfirmed');assert.equal(status(),'unconfirmed');
screen.stopRequests.set('a:r','sending');assert.equal(status(),'stopping');
screen.stopRequests.clear();
m.state='waiting_for_answer';m.pending={kind:'question'};assert.equal(status(),'answer');
m.pending={kind:'approval'};assert.equal(status(),'review');
c.active=null;c.task={phase:'clarify'};m.state='failed';m.end_confirmed=true;
assert.equal(status(),'failed');m.state='cancelled';assert.equal(status(),'cancelled');
c.task.phase='running';assert.equal(status(),'task');
c.task.summary=[{state:'queued'}];assert.equal(status(),'queued');
c.task.phase='paused';assert.equal(status(),'review');
c.task.phase='succeeded';assert.equal(status(),'finished');
c.task=null;c.messages=[];assert.equal(status(),'idle');
""")

def test_hint_is_attempt_bound_and_has_no_private_content():
    js(BASE+r"""
m.state='running';m.agent_phase='model';
c.activity={request_id:'old',kind:'model',produced:true,progress:18};
assert.equal(status(),'waiting');c.activity.request_id='r';assert.equal(status(),'generating');
m.agent_phase='tools';c.activity.kind='plan';assert.equal(status(),'planning');
c.activity.kind='native';assert.equal(status(),'executing');
m.content='NEVER_SHOW_THIS';assert(!activityBar(c,screen).includes(m.content));
assert.equal(activity(c,screen).label,'Выполняется действие');
""")

def test_no_idle_or_hidden_inactive_poll():
    js(BASE+r"""
const {ChatScreen}=await import(ROOT_URI+'/chat.js');
let scheduled=0;
globalThis.document={visibilityState:'hidden',querySelector:()=>({})};
const s=new ChatScreen({},{});
const saved=globalThis.setTimeout;
globalThis.setTimeout=(fn,ms)=>{scheduled++;assert.equal(ms,5000);return 1;};
s.current={id:'c',messages:[]};s.schedule();assert.equal(scheduled,0);
s.current=c;m.state='waiting_for_answer';m.pending={kind:'question'};s.schedule();assert.equal(scheduled,0);
m.state='running';m.pending=null;s.schedule();assert.equal(scheduled,1);
s.hiddenDone=true;s.schedule();assert.equal(scheduled,1);
globalThis.setTimeout=saved;
""")
