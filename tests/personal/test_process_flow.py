"""Notification lifetime, truthful progress, and historical version isolation."""
from .test_chat_ui2 import js

def test_each_visible_completion_owns_exactly_one_timeout():
    js(r"""
import assert from 'node:assert/strict';
const {activityTab,acknowledgeTab}=await import(ROOT_URI+'/chat-activity.js');
const base='/assets/assets/favicon.png',done='/assets/local/activity-done.svg';
let icon, timers=[],cleared=[];
globalThis.document={visibilityState:'visible',querySelector:()=>({getAttribute:()=>icon,setAttribute:(k,v)=>{icon=v}})};
globalThis.setTimeout=(fn,ms)=>{assert.equal(ms,20000);timers.push(fn);return timers.length};
globalThis.clearTimeout=id=>cleared.push(id);
const show=(signal,notice='A')=>activityTab({querySelector:()=>({dataset:{signal,notice}})});
show('done');assert.equal(icon,base);assert.equal(timers.length,0);
show('run');show('done');show('done');assert.equal(icon,done);assert.equal(timers.length,1);
show('wait','B');show('done','B');assert.deepEqual(cleared,[1]);
timers[0]();assert.equal(icon,done);
timers[1]();assert.equal(icon,base);show('done','B');assert.equal(icon,base);
show('model','C');show('done','C');assert.equal(icon,done);
activityTab(null);assert.equal(icon,base);assert.deepEqual(cleared,[1,3]);
show('done','C');assert.equal(icon,base);
""")

def test_hidden_completion_until_visible_then_no_rearm_from_old_render():
    js(r"""
import assert from 'node:assert/strict';
const {activityTab,acknowledgeTab}=await import(ROOT_URI+'/chat-activity.js');
const chat={id:'C',active:'R'},key=JSON.stringify(['C','R']);
let icon;
globalThis.document={visibilityState:'hidden',querySelector:()=>({getAttribute:()=>icon,setAttribute:(k,v)=>{icon=v}})};
globalThis.setTimeout=()=>assert.fail('Background result must not expire on a timer');
activityTab(null,'model',chat);
activityTab(null,'done',{id:'C',messages:[{request_id:'R'}]});
acknowledgeTab();assert.match(icon,/activity-done/);
document.visibilityState='visible';acknowledgeTab();assert.match(icon,/favicon.png/);
for(const signal of ['model','done','done']){
 activityTab({querySelector:()=>({dataset:{notice:key,signal}})});
 assert.match(icon,/favicon.png/);
}
""")

def test_progress_is_confirmed_and_parameters_are_plain_text():
    js(r"""
import assert from 'node:assert/strict';
const {stepState,stepFlow}=await import(ROOT_URI+'/process-flow.js');
const states=[['succeeded',true,'complete'],['reused',true,'complete'],['succeeded',false,'active'],
['pending',false,'future'],['running',false,'active'],['queued',false,'waiting'],['skipped_condition',true,'skipped'],
['failed',true,'error'],['cancelled',true,'skipped'],['outcome_unknown',false,'error']];
const rows=states.map(([state,end_confirmed,tone],id)=>{
 const row={id:String(id),name:'<img src=x>',state,end_confirmed,parameters:{task:'One\n<two>'}};
 assert.equal(stepState(row)[0],tone);return row;
});
const html=stepFlow(rows,'test');
assert.match(html,/value="2" max="10"/);assert.equal(html.split('data-tone="complete"').length,3);
assert.doesNotMatch(html,/<img|<two>|task =/);assert.match(html,/One\n&lt;two&gt;/);
assert.match(html,/aria-current="step"/);assert.equal(stepFlow([],1),'');
""")

def test_pinned_run_uses_its_recorded_plan():
    js(r"""
import assert from 'node:assert/strict';
const {ProcessScreen}=await import(ROOT_URI+'/processes.js');
const screen=new ProcessScreen({},{});
screen.graph={steps:[{id:'a',name:'Future change'}]};
screen.run={id:'X',state:'running',end_confirmed:false,steps:[{id:'a',state:'running',end_confirmed:false}],
 snapshot:{graph:{task_context:{policy:{outputs:{a:{goal:'Recorded goal'}}}}},process_steps:{a:{operation:{name:'Worker'}}}}};
const html=screen.runSummary('Original controls');
assert.match(html,/Recorded goal/);assert.match(html,/Worker/);assert.doesNotMatch(html,/Future change/);
assert.match(html,/data-process="cancel"/);assert.match(html,/Original controls/);
""")
