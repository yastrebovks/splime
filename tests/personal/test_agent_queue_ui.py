from .test_chat_ui2 import js


def test_agent_memory_review_is_a_service_notice_in_chat_and_run_with_scoped_actions():
    js(r'''import assert from 'node:assert/strict';
const {agentQueueReview}=await import(ROOT_URI+'/agent-queue.js');
const {agentTurn}=await import(ROOT_URI+'/chat-agent.js');
const {queueDetails}=await import(ROOT_URI+'/chat-queue.js');
const row={id:'accepted-run',queue_review_digest:'exact-review',queue_actions:['extend','try'],starts_automatically:false,memory_assessment:{blocked:true,risk_required:true,can_try:true,title:'Part of this model’s memory use is unknown',summary:'Recurrent state is unknown. There is enough free memory.',message:'Review this exact configuration.',memory_bytes:41.2e9,available_bytes:82.7e9,limits:{'Personal memory limit':100e9},hard_exceeded:[]}};
let html=agentQueueReview(row,{chat:true});assert.match(html,/chat-service-warning/);assert.match(html,/data-chat="agent-queue-try" data-id="accepted-run"/);assert.match(html,/This needs your decision/);assert.match(html,/Cancel queued request/);assert.match(html,/class="button secondary" href="#settings\/resources"/);assert.doesNotMatch(html,/Starts automatically|Close other apps/);
html=agentQueueReview(row);assert.match(html,/data-agent-action="queue-try"/);assert.doesNotMatch(html,/data-chat="stop"/);
const m={id:'message',role:'assistant',state:'queued',request_id:'accepted-run',agent_run_id:'accepted-run',agent_queue_review:row,usage:{steps:0},trace:[],budgets:{steps:8}};
assert.match(agentTurn(m,{current:{id:'chat'},h:{}}),/agent-queue-try/);
assert.equal(queueDetails(m,{active:'accepted-run',messages:[m]},{}),'','Only one resource notice may own these controls');
assert.equal(agentQueueReview({...row,queue_review_digest:null}), '');
html=agentQueueReview({...row,queue_actions:['extend'],memory_assessment:{...row.memory_assessment,can_try:false,risk_required:false}});assert.doesNotMatch(html,/queue-try/);''')


def test_agent_extension_lost_response_reuses_one_operation_and_exact_review():
    js(r'''import assert from 'node:assert/strict';const {agentQueueCommand}=await import(ROOT_URI+'/agent-queue.js');
const calls=[];let lose=true;const screen={h:{render:()=>{}},client:{call:async(path,options)=>{calls.push([path,structuredClone(options)]);if(lose){lose=false;throw Error('lost response');}return {};}}};
const row={id:'same-run',queue_review_digest:'frozen-review'};
await assert.rejects(agentQueueCommand(screen,row,'extend'),/lost response/);assert.equal(screen.agentQueueBusy,false);assert.equal(screen.agentQueueCommands.size,1);
await agentQueueCommand(screen,{...row,queue_review_digest:'newer-poll'},'extend');assert.deepEqual(calls[0],calls[1]);assert.equal(calls[0][0],'/agents/runs/same-run/queue');assert.equal(calls[0][1].body.seconds,1800);assert.equal(calls[0][1].body.review_digest,'frozen-review');assert.equal(calls[0][1].body.confirmed,undefined);assert.equal(screen.agentQueueCommands.size,0);
''')


def test_agent_unconfirmed_action_cannot_change_into_a_different_action():
    js(r'''import assert from 'node:assert/strict';const {agentQueueCommand}=await import(ROOT_URI+'/agent-queue.js');
const screen={agentQueueCommands:new Map([['run',{action:'extend',operation_id:'existing'}]]),h:{render:()=>{}},client:{call:()=>{throw Error('No request expected');}}};
await assert.rejects(agentQueueCommand(screen,{id:'run',queue_review_digest:'review'},'try'),/unconfirmed resource action/);''')


def test_definitive_changed_review_does_not_trap_the_owner_in_an_old_command():
    js(r'''import assert from 'node:assert/strict';const {agentQueueCommand}=await import(ROOT_URI+'/agent-queue.js');
const calls=[];let changed=true;const screen={h:{render:()=>{}},client:{call:async(path,options)=>{calls.push(structuredClone(options.body));if(changed){changed=false;throw {status:409,code:'agent_review_changed'};}return {};}}};
await assert.rejects(agentQueueCommand(screen,{id:'run',queue_review_digest:'old'},'extend'));assert.equal(screen.agentQueueCommands.size,0);
await agentQueueCommand(screen,{id:'run',queue_review_digest:'new'},'extend');assert.equal(calls[1].review_digest,'new');assert.notEqual(calls[0].operation_id,calls[1].operation_id);''')
