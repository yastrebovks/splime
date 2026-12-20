"""Saved task results retain their exact accepted originals beside the answer."""
from .test_chat_ui2 import js


def test_completed_task_shows_every_original_not_only_the_last_image():
    js(r'''import assert from 'node:assert/strict';
const {taskFacts}=await import(ROOT_URI+'/task-run-ui.js');
const originals=[{media_ref:'media:first',filename:'First <diagram>.png',media_type:'image/png',bytes:1200,width:240,height:120},{media_ref:'media:last',filename:'Last "photo".webp',media_type:'image/webp',bytes:2500,width:320,height:200},{media_ref:'media:audio',filename:'Recording.wav',media_type:'audio/wav',bytes:2400}];
const row={id:'saved',task:'vision.describe',state:'succeeded',end_confirmed:true,profile_title:'Chosen Vision',input_media:originals,input:{images:['media:first','media:last']},result:{text:'The answer',images:['media:output']}};
const before=JSON.stringify(row),html=taskFacts(row),sources=html.slice(html.indexOf('<section class="task-source-images"'),html.indexOf('</section>',html.indexOf('<section class="task-source-images"')));
assert.equal((sources.match(/data-task-source-preview/g)||[]).length,2);assert.equal((sources.match(/Download original/g)||[]).length,2);
for(const ref of ['media%3Afirst','media%3Alast']){assert.match(sources,new RegExp('src="/personal/v1/media/'+ref+'"'));assert.match(sources,new RegExp('href="/personal/v1/media/'+ref+'" download'));}
assert.match(sources,/First &lt;diagram&gt;\.png/);assert.match(sources,/Last &quot;photo&quot;\.webp/);assert.match(sources,/240 × 120/);assert.match(sources,/320 × 200/);assert.doesNotMatch(sources,/media%3A(?:audio|output)/);assert.equal((sources.match(/loading="lazy" decoding="async"/g)||[]).length,2);assert.equal(JSON.stringify(row),before);''')


def test_result_sources_use_accepted_run_not_a_new_draft_or_output():
    js(r'''import assert from 'node:assert/strict';const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');
const w=new TaskWorkspace({call(){assert.fail('Rendering saved originals must not fetch, grant or run anything.');}},{route:()=> 'studio/vision.describe',owner:()=>1,owns:()=>true,render(){}});
w.media=[{media_ref:'media:unrelated-draft',media_type:'image/png',filename:'New draft.png'}];w.imagePreview='blob:unrelated-draft';
const html=w.result({id:'past',task:'vision.describe',state:'succeeded',end_confirmed:true,profile_title:'Accepted model',input_scope:['preset','saved-parent'],input_media:[{media_ref:'media:accepted-one',media_type:'image/png',filename:'Accepted one.png'},{media_ref:'media:accepted-two',media_type:'image/jpeg',filename:'Accepted two.jpg'}],result:{text:'Both originals were accepted.'}});
assert.match(html,/src="\/personal\/v1\/media\/media%3Aaccepted-one"/);assert.match(html,/src="\/personal\/v1\/media\/media%3Aaccepted-two"/);assert.doesNotMatch(html,/unrelated-draft|New draft/);assert.match(html,/Both originals were accepted/);w.retire();''')


def test_unknown_or_expired_reference_does_not_guess_another_upload():
    js(r'''import assert from 'node:assert/strict';const {taskSourceImages}=await import(ROOT_URI+'/task-run-ui.js');
const media=[{filename:'Source media',media_type:'image/png',bytes:327541,width:2880,height:1800},{media_ref:'media:expired',available:false},{media_ref:'media:safe:/../?"onerror="alert(1)',filename:'<script>no</script>.png',media_type:'image/png'}],before=JSON.stringify(media),html=taskSourceImages(media);
assert.match(html,/Source image 1/);assert.match(html,/Original filename not recorded/);assert.match(html,/original image reference was not recorded/);assert.match(html,/original file is no longer available/);assert.doesNotMatch(html,/src="[^"]*expired|href="[^"]*expired/);assert.equal((html.match(/data-task-source-preview/g)||[]).length,1);assert.doesNotMatch(html,/<script>| onerror=|blob:|data:image/);assert.match(html,/media%3Asafe%3A%2F\.\.%2F%3F%22onerror%3D%22alert\(1\)/);assert.equal(JSON.stringify(media),before);''')


def test_saved_scenario_sources_use_only_the_authorized_presentation_metadata():
    js(r'''import assert from 'node:assert/strict';const {presetRunSources}=await import(ROOT_URI+'/task-run-ui.js');
const m=(id)=>({media_ref:'media:'+id,media_type:'image/png',filename:id+'.png'}),run={input_media:[m('parent')],snapshot:{inputs:{file:'media:must-not-guess'}},steps:[{input_media:[m('child')],actual_input:{images:['media:also-do-not-guess']},attempts:[{input_media:[m('previous')]}]}]};
assert.match(presetRunSources(run),/media%3Aparent/);assert.doesNotMatch(presetRunSources(run),/child|previous|must-not-guess/);assert.match(presetRunSources(run,run.steps[0]),/media%3Achild/);assert.doesNotMatch(presetRunSources(run,run.steps[0]),/parent|previous|also-do-not-guess/);assert.match(presetRunSources(run,run.steps[0].attempts[0]),/media%3Aprevious/);assert.equal(presetRunSources(run,{}),'');assert.equal(presetRunSources({snapshot:run.snapshot}),'');''')


def test_saved_scenario_final_current_and_previous_results_keep_their_own_originals():
    js(r'''import assert from 'node:assert/strict';const {StudioPresets}=await import(ROOT_URI+'/studio-presets.js');
const s=new StudioPresets({client:{call(){assert.fail('Rendering history must not fetch or dispatch.');}},h:{}}),m=(id)=>({media_ref:'media:'+id,media_type:'image/png',filename:id+'.png'});
s.run={id:'parent',name:'Saved workflow',state:'succeeded',end_confirmed:true,usage:{tokens:0,calls:2},snapshot:{version:1,config:{kind:'workflow',budgets:{tokens:100,calls:4},steps:[{kind:'native',task:'vision.describe',name:'First image'},{kind:'native',task:'vision.describe',name:'Final image'}]}},input_media:[m('parent-fallback')],steps:[{state:'succeeded',end_confirmed:true,child_id:'first',input_media:[m('first-source')],result:{text:'First answer'},attempts:[{state:'failed',end_confirmed:true,child_id:'earlier',input_media:[m('earlier-source')],result:{text:'Earlier answer'}}]},{state:'succeeded',end_confirmed:true,child_id:'final',input_media:[m('final-source-a'),m('final-source-b')],result:{text:'Final answer'}}]};
const before=JSON.stringify(s.run),html=s.runPage();for(const ref of ['first-source','earlier-source','final-source-a','final-source-b'])assert.equal((html.match(new RegExp('src="/personal/v1/media/media%3A'+ref+'"','g'))||[]).length,1,ref);assert.doesNotMatch(html,/parent-fallback/);const finalStart=html.indexOf('<section class="sp-final-result"'),details=html.indexOf('Execution details and budgets');assert.ok(html.indexOf('media%3Afinal-source-a',finalStart)<details);assert.equal(JSON.stringify(s.run),before);
s.run.steps[1].input_media=[];assert.match(s.runPage(),/src="\/personal\/v1\/media\/media%3Aparent-fallback"/);''')


def test_lazy_preview_failure_is_visible_and_does_not_poll_or_repeat_listeners():
    js(r'''import assert from 'node:assert/strict';const {bindTaskSourcePreviews}=await import(ROOT_URI+'/task-run-ui.js');
globalThis.fetch=()=>assert.fail('Preview binding must use only the existing image request.');globalThis.setTimeout=()=>assert.fail('No preview polling.');
const fallback={hidden:true},listeners={},image={dataset:{},complete:false,naturalWidth:0,hidden:false,closest(selector){assert.equal(selector,'.task-source-image');return {querySelector(selector){assert.equal(selector,'[data-task-source-error]');return fallback;}};},addEventListener(type,fn){assert.ok(!listeners[type]);listeners[type]=fn;}},root={querySelectorAll(selector){assert.equal(selector,'[data-task-source-preview]');return [image];}};
bindTaskSourcePreviews(root);bindTaskSourcePreviews(root);assert.deepEqual(Object.keys(listeners),['error','load']);assert.equal(fallback.hidden,true);listeners.error();assert.equal(image.hidden,true);assert.equal(fallback.hidden,false);listeners.load();assert.equal(image.hidden,false);assert.equal(fallback.hidden,true);
const oldFallback={hidden:true},oldImage={...image,dataset:{},complete:true,naturalWidth:0,closest(){return {querySelector:()=>oldFallback};},addEventListener(){}};bindTaskSourcePreviews({querySelectorAll:()=>[oldImage]});assert.equal(oldFallback.hidden,false);assert.equal(oldImage.hidden,true);bindTaskSourcePreviews({});''')
