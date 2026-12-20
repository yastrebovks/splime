from .test_chat_ui2 import js


def test_preset_task_links_only_to_its_recorded_saved_scenario():
    js(r'''import assert from 'node:assert/strict';const {taskFacts}=await import(ROOT_URI+'/task-workspace.js');
const parent='01a2838d-ae9c-7df4-9423-a86bb17150f2',row={id:'child',task:'vision.describe',source:'Studio preset '+parent,input_scope:['preset',parent],state:'cancelled',end_confirmed:true,profile_title:'Vision model'};
let html=taskFacts(row);assert.match(html,new RegExp('class="button secondary" href="#studio/run/'+parent+'">Open saved scenario'));assert.equal((html.match(/Open saved scenario/g)||[]).length,1);assert.doesNotMatch(html,/data-tm="(?:continue|run)"/);
for(const input_scope of [['function',parent],['chat',parent],['owner',parent],['preset'],['preset',''],['preset','../../chat/other'],['preset',parent,'extra'],null]){html=taskFacts({...row,input_scope});assert.doesNotMatch(html,/Open saved scenario/);}
assert.match(taskFacts({...row,state:'waiting_resources',end_confirmed:false}),new RegExp('href="#studio/run/'+parent+'"'));''')


def test_direct_run_uses_accepted_model_files_and_question_without_replacing_draft():
    js(r'''import assert from 'node:assert/strict';
const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');
globalThis.document={visibilityState:'hidden'};globalThis.location={hash:'#studio/vision.describe?run=accepted'};globalThis.history={replaceState:()=>{}};
const row={id:'accepted',task:'vision.describe',state:'queued',end_confirmed:false,dispatched:true,profile_id:'exact',profile_title:'Selected vision model',placement:'host',input:{images:['media:accepted'],prompt:'Read this accepted diagram'},input_media:[{media_ref:'media:accepted',filename:'selected <diagram>.png',media_type:'image/png',bytes:327541,width:2880,height:1800}],queue_stage:'model_admission',native_dispatch_started:false,media_preparation_end_confirmed:true};
const definitions=[{id:'vision.describe',ready_profiles:['exact']}],calls=[];
const w=new TaskWorkspace({isSessionLoss:()=>false,call:async(path)=>{calls.push(path);return path==='/local-ai/tasks'?definitions:path==='/task-models/accepted'?row:path==='/task-models'?[]:{profiles:[]};}},{owner:()=>1,owns:()=>true,route:()=> 'studio/vision.describe',render:()=>{}});
w.drafts.set('vision.describe',{files:[],media:[{filename:'separate-draft.png',media_ref:'draft'}],profile:'draft-model',options:{prompt:'Keep my draft'}});
await w.enter();const html=w.executor('vision.describe');
assert.match(html,/Selected vision model/);assert.match(html,/selected &lt;diagram&gt;\.png/);assert.match(html,/2880 × 1800/);assert.match(html,/Read this accepted diagram/);assert.match(html,/Media preparation completed\. The current model request has not been sent/);
assert.doesNotMatch(html,/id="studio-profile"/);assert.doesNotMatch(html,/id="studio-files"/);assert.doesNotMatch(html,/Waiting for runtime END/);
assert.equal(w.profile,'draft-model');assert.equal(w.media[0].filename,'separate-draft.png');assert.equal(w.options.prompt,'Keep my draft');assert.deepEqual(calls,['/local-ai/tasks','/task-models','/local-ai/catalog?scope=my&limit=100&offset=0','/task-models/accepted']);w.retire();''')


def test_unknown_end_is_explicit_and_legacy_file_names_are_not_invented():
    js(r'''import assert from 'node:assert/strict';const {taskFacts}=await import(ROOT_URI+'/task-workspace.js');
const row={id:'old',task:'vision.describe',state:'queued',end_confirmed:false,profile_id:'model-uuid',profile_title:'Human model name',input_media:[{filename:'Source media',media_type:'image/png',bytes:327541,width:2880,height:1800}]};
let html=taskFacts(row);assert.match(html,/Human model name/);assert.match(html,/Source image/);assert.match(html,/original filename not recorded/);assert.match(html,/319\.9 KiB/);assert.match(html,/2880 × 1800/);assert.match(html,/<summary>Run details<\/summary>/);assert.doesNotMatch(html,/Waiting for runtime END/);assert.doesNotMatch(html,/data-tm="queue-try"/);
html=taskFacts({...row,state:'unknown'});assert.match(html,/Runtime END is not confirmed\. Resources remain reserved/);''')


def test_memory_risk_needs_current_capability_and_an_explicit_exact_confirmation():
    js(r'''import assert from 'node:assert/strict';const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');
globalThis.document={visibilityState:'hidden'};globalThis.location={hash:'#studio/vision.describe'};
const row={id:'run',task:'vision.describe',state:'queued',end_confirmed:false,profile_id:'exact',profile_title:'Exact vision model',accepted_configuration:{context_tokens:8192,run_on:'host',gpu_layers:0},queue_review_digest:'review-a',queue_actions:['try','extend'],memory_assessment:{can_try:true,risk_required:true,title:'Review model memory',summary:'Memory estimate is uncertain',memory_bytes:41*2**30,available_bytes:94*2**30,hard_exceeded:[]}};
const sent=[];const w=new TaskWorkspace({isSessionLoss:()=>false,call:async(path,options)=>{sent.push([path,options]);return {...row,state:'running',queue_actions:[]};}},{owner:()=>1,owns:()=>true,route:()=> 'studio/vision.describe',render:()=>{}});w.current=structuredClone(row);w.schedule=()=>{};
await w.action('queue-try');assert.equal(sent.length,0);assert.match(w.result(w.current),/Try this exact run with a memory warning/);await w.action('queue-confirm');assert.equal(sent.length,0,'Unconfirmed checkbox must not consent');
w.input({dataset:{tmRiskConfirm:''},checked:true});w.current.queue_review_digest='review-b';await w.action('queue-confirm');assert.equal(sent.length,0,'Changed assessment must not use stale confirmation');assert.match(w.result(w.current),/The assessment changed/);
await w.action('queue-try');w.input({dataset:{tmRiskConfirm:''},checked:true});await w.action('queue-confirm');assert.equal(sent.length,1);assert.equal(sent[0][0],'/task-models/run/queue');assert.equal(sent[0][1].body.action,'try');assert.equal(sent[0][1].body.review_digest,'review-b');assert.deepEqual(sent[0][1].body.confirmations,['memory_pressure_risk']);assert.match(sent[0][1].body.operation_id,/^[0-9a-f-]{36}$/);assert.equal(w.current.id,'run');
for(const change of [{queue_actions:[]},{memory_assessment:{...row.memory_assessment,can_try:false}},{end_confirmed:true}]){w.current={...row,...change};w.queueReview=null;await w.action('queue-try');assert.equal(w.queueReview,null);assert.equal(sent.length,1);}w.retire();''')


def test_queue_lost_response_reuses_one_reviewed_command_and_status_is_read_only():
    js(r'''import assert from 'node:assert/strict';const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');
globalThis.document={visibilityState:'visible'};const row={id:'run',task:'vision.describe',state:'queued',end_confirmed:false,queue_actions:['extend'],queue_review_digest:'review'};const sent=[];let lose=true;
const w=new TaskWorkspace({isSessionLoss:()=>false,call:async(path,options)=>{sent.push([path,options]);if(options?.method==='POST'&&lose){lose=false;throw {code:'connection_lost'};}return row;}},{owner:()=>1,owns:()=>true,route:()=> 'studio/vision.describe',render:()=>{}});w.current=row;w.schedule=()=>{};
await w.action('queue-extend');const body=structuredClone(sent[0][1].body);assert.equal(body.seconds,1800);assert.equal(w.queueCommands.get('run').unconfirmed,true);assert.match(w.result(row),/Resend the same reviewed action/);
await w.action('check-status');assert.equal(sent[1][0],'/task-models/run');assert.equal(sent[1][1],undefined,'Checking status must not cancel the task');
await w.action('queue-resend');assert.deepEqual(sent[2][1].body,body,'Unconfirmed command must retain its operation ID and reviewed body');assert.equal(w.queueCommands.size,0);w.retire();''')
