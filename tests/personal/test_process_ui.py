from .test_chat_ui2 import js


def test_process_routes_preserve_legacy_studio_and_reject_external_routes():
    js(r'''const {routeInfo13}=await import(ROOT_URI+'/console13.js');const id='00000000-0000-7000-8000-000000000001';
for(const route of ['studio','studio/processes','studio/sources','studio/process/'+id,'studio/presets/new','studio/asr.transcribe'])if(routeInfo13('#'+route).route!==route)throw Error('Lost route '+route);
if(routeInfo13('#studio/process/https://evil.test').route!=='missing')throw Error('External process route accepted');''')


def test_process_enter_reads_metadata_only_and_late_read_is_retired():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');let release;const calls=[];let route='studio/processes';const client={isSessionLoss:()=>false,call:async(p,o)=>{calls.push([p,o]);if(p==='/sources?limit=100')return await new Promise(r=>release=r);return {items:[]};}},s=new ProcessScreen(client,{route:()=>route,owner:()=>1,owns:()=>true,render:()=>{}});
const pending=s.enter();await Promise.resolve();s.retire();release({sources:[{id:'retired'}]});await pending;if(s.sources.length||calls.some(([p,o])=>o?.method==='POST'))throw Error('Discovery executed or retired data applied');''')


def test_bindings_typed_values_and_invalid_literal_cannot_save_old_value():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');const calls=[];let renders=0;const s=new ProcessScreen({call:async(p,o)=>{calls.push([p,o]);},isSessionLoss:()=>false},{route:()=> 'studio/process/p',render:()=>{renders++;},owner:()=>1,owns:()=>true});s.intentKey='p';s.card={id:'p',draft_revision:2,saved_version:1,graph:{fields:[],steps:[],outputs:{},budgets:{seconds:60,tokens:100,calls:2}}};s.graph=structuredClone(s.card.graph);const step={id:'a',kind:'function',entity:'f',version:1,bindings:{amount:{value:7}},reuse:'never'};s.graph.steps.push(step);s.definitions.set('function|f|||1',{inputs:{properties:{amount:{type:'number'}}},outputs:{result:{type:'number'}}});
s.update({dataset:{processValue:'1',step:'a',port:'amount'},value:'invalid'});await s.action('apply');if(calls.length||!s.inputErrors['a:amount']||step.bindings.amount.value!==7||!renders)throw Error('Invalid literal committed old value or controls not refreshed');
s.update({dataset:{processValue:'1',step:'a',port:'amount'},value:'3,5'});if(step.bindings.amount.value!==3.5||Object.keys(s.inputErrors).length)throw Error('Typed correction lost');s.update({dataset:{processBinding:'1',step:'a',port:'amount'},value:'field:input'});if(step.bindings.amount.field!=='input'||Object.hasOwn(step.bindings.amount,'value'))throw Error('Binding not replaced');''')


def test_atomic_apply_carries_expected_revision_and_double_click_is_one_command():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');let release;const calls=[],graph={schema_version:1,fields:[],steps:[],outputs:{},budgets:{seconds:60,tokens:100,calls:2}},card={id:'p',name:'Process',draft_revision:4,saved_version:1,graph},s=new ProcessScreen({isSessionLoss:()=>false,call:async(p,o)=>{calls.push([p,o]);return await new Promise(r=>release=r);}},{route:()=> 'studio/process/p',render:()=>{},owner:()=>1,owns:()=>true});s.intentKey='p';s.acceptedCard(card);s.name='Edited';s.dirty=true;
const a=s.action('apply');await Promise.resolve();await s.action('apply');if(calls.length!==1||calls[0][1].body.expected_revision!==4||!calls[0][1].body.operation_id||!calls[0][1].body.changes.some(c=>c.op==='rename'&&c.name==='Edited'))throw Error('Missing CAS or duplicated acceptance');if(!s.editorPage().includes('process-edit-lock" disabled'))throw Error('Accepted command leaves editor writable');release({...card,name:'Edited',draft_revision:5});await a;if(s.dirty||s.card.draft_revision!==5||s.pending)throw Error('Acceptance not committed');''')


def test_lost_ack_requires_read_only_receipt_then_same_request():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');const calls=[];let fail=true,route='studio/processes';const graph={schema_version:1,fields:[],steps:[],outputs:{},budgets:{seconds:60,tokens:100,calls:2}},client={isSessionLoss:()=>false,call:async(p,o)=>{calls.push([p,o]);if(!o)throw {status:404};if(fail)throw new Error('Disconnected');return {id:'accepted',name:'Name',draft_revision:1,saved_version:0,graph};}},s=new ProcessScreen(client,{route:()=>route,render:()=>{},owner:()=>1,owns:()=>true,open:()=>{}});s.intentKey=route;s.name='Name';await s.action('new');const first=s.pending;await s.action('new');if(calls.length!==1||!first)throw Error('Unknown request resent');await s.action('check');if(calls[1][1]||!s.pendingChecked)throw Error('Receipt check mutated');fail=false;await s.action('retry-command');if(calls.length!==3||JSON.stringify(calls[2][1].body)!==JSON.stringify(first.body)||s.pending)throw Error('Explicit retry changed accepted identity');''')


def test_saved_revision_gate_and_exact_source_version_are_visible():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');const s=new ProcessScreen({}, {route:()=> 'studio/process/p',render:()=>{}});s.card={id:'p',name:'x',draft_revision:3,saved_version:1,saved_draft_revision:2};s.name='x';s.graph={schema_version:1,fields:[{id:'file',label:'Document',type:'file'}],steps:[],outputs:{},budgets:{seconds:60,tokens:100,calls:2}};s.sources=[{id:'src',name:'Document',revision:7}];s.inputs.file={source_id:'src',revision:7};const html=s.editorPage();if(!/data-process="run" disabled/.test(html)||!html.includes('revision&quot;:7')||!html.includes('Sequential')&&!html.includes('sequentially'))throw Error('Wrong saved run/source or false parallelism');s.card.saved_draft_revision=3;if(/data-process="run" disabled/.test(s.editorPage()))throw Error('Matching saved draft cannot run');''')


def test_source_upload_reconnect_reuses_same_operation_and_streams_chunks():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');const calls=[];let failed=true,offset=0;const file=Object.assign(new Blob(['plain source']),{name:'notes.txt',lastModified:1});const c={isSessionLoss:()=>false,call:async(p,o)=>{calls.push([p,o]);if(p==='/media/uploads')return {id:'upload',offset};if(p.includes('/chunks?')){offset=file.size;return {};}if(p.endsWith('/finish')){if(failed)throw Error('Lost finish');return {media_ref:'media:selected'};}if(p==='/sources'&&o)return {id:'source',revision:1};if(p.startsWith('/sources?'))return {sources:[{id:'source',name:'Notes',revision:1}]};throw Error(p);}},s=new ProcessScreen(c,{route:()=> 'studio/sources',render:()=>{},owner:()=>1,owns:()=>true});s.intentKey='studio/sources';await s.files([file]);if(s.uploadReceipts.length!==1||calls.some(([p])=>p==='/sources'))throw Error('Lost finish fabricated source');failed=false;await s.files([file]);const starts=calls.filter(([p])=>p==='/media/uploads');if(starts.length!==2||starts[0][1].body.operation_id!==starts[1][1].body.operation_id||starts[0][1].body.purpose!=='source'||calls.filter(([p])=>p.includes('/chunks?')).length!==1||s.sources[0].id!=='source')throw Error('Reselection resent completed chunks or changed operation');''')


def test_source_preview_does_not_execute_document_and_renders_bounded_table():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');const s=new ProcessScreen({}, {route:()=> 'studio/sources',render:()=>{}});s.previewSource={id:'s',name:'<script>not permissions</script>'};s.preview={kind:'table',columns:[{name:'x'}],rows:[['<img src=x onerror=alert(1)>']],sampled_rows:1,truncated:true,sheets:['First','Second'],issues:[{message:'Choose the date convention.'}]};const html=s.previewView();if(html.includes('<script>')||html.includes('<img src=x')||!html.includes('<table>')||!html.includes('Second')||!html.includes('truncated')||!html.includes('data-process-preview="date_format"'))throw Error('Unsafe or incomplete bounded preview');''')


def test_draft_buffer_keeps_original_route_and_stale_tabs_can_fork():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');const data=new Map();globalThis.sessionStorage={getItem:k=>data.get(k),setItem:(k,v)=>data.set(k,v),removeItem:k=>data.delete(k)};let route='studio/process/old';const client={session:{installation_id:'i',project_id:'p'}},s=new ProcessScreen(client,{route:()=>route,render:()=>{}});s.intentKey='old';s.graph={schema_version:1,fields:[],steps:[],outputs:{},budgets:{seconds:60,tokens:100,calls:2}};s.card={id:'old',draft_revision:2};s.dirty=true;route='studio/process/new';s.remember();if(!data.has('splime.model-return.v1:i:p:process:old')||data.has('splime.model-return.v1:i:p:process:new'))throw Error('Navigation wrote former draft into new process');s.conflictDraft={graph:{steps:[]},name:'My tab'};if(!s.page().includes('data-process="fork-conflict"'))throw Error('Stale tab work cannot be retained');''')


def test_retire_clears_active_poll_and_navigation_does_not_cancel_run():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');globalThis.document={visibilityState:'hidden'};const calls=[],s=new ProcessScreen({call:async(p,o)=>{calls.push([p,o]);}},{route:()=> 'studio/process/p',render:()=>{}});s.run={id:'r',end_confirmed:false};s.schedule();if(s.timer)throw Error('Hidden view polled');s.retire();if(calls.length)throw Error('Navigation cancelled or replayed accepted run');''')


def test_retry_review_does_not_dispatch_until_explicit_effect_choice():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');const calls=[],s=new ProcessScreen({isSessionLoss:()=>false,call:async(p,o)=>{calls.push([p,o]);return {id:'r',state:'running',end_confirmed:false};}},{route:()=> 'studio/process/p',render:()=>{},owner:()=>1,owns:()=>true});s.run={id:'r',state:'failed',end_confirmed:true,steps:[]};await s.action('retry');if(calls.length||!s.runPage().includes('data-process-confirm-retry'))throw Error('Review replayed a step');s.update({dataset:{processConfirmRetry:'1'},checked:true});await s.action('confirm-retry');if(calls.length!==1||calls[0][0]!=='/process-runs/r/retry'||calls[0][1].body.confirm_effect_retry!==true)throw Error('Exact explicit retry choice lost');s.retire();''')


def test_preview_options_create_new_exact_version_without_uploading_again():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');const calls=[],s=new ProcessScreen({isSessionLoss:()=>false,call:async(p,o)=>{calls.push([p,o]);return o?{id:'s',revision:3}:{sources:[]};}},{route:()=> 'studio/sources',render:()=>{},owner:()=>1,owns:()=>true});s.previewSource={id:'s',revision:2,name:'Workbook',artifact:{media_ref:'media:chosen'}};s.previewOptions={sheet:'Second',date_format:'dmy',columns:['t','x']};await s.action('save-preview-options');const b=calls[0][1].body;if(calls.some(([p])=>p.startsWith('/media/uploads'))||b.expected_revision!==2||b.id!=='s'||b.media_ref!=='media:chosen'||b.options.sheet!=='Second')throw Error('Options replaced bytes or lost immutable version');''')


def test_active_run_blocks_a_second_dispatch():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');const calls=[],s=new ProcessScreen({call:async(p,o)=>calls.push([p,o])},{route:()=> 'studio/process/p',render:()=>{}});s.run={id:'r',state:'running',end_confirmed:false};await s.action('run');if(calls.length||!s.notice.includes('already has an accepted run'))throw Error('Active request dispatched again');''')


def test_cancel_uses_empty_existing_contract_and_checks_exact_run_after_lost_ack():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');globalThis.document={visibilityState:'hidden'};const calls=[];const s=new ProcessScreen({isSessionLoss:()=>false,call:async(p,o)=>{calls.push([p,o]);if(o){if(p!=='/process-runs/original/cancel'||Object.keys(o.body).length)throw Error('Existing cancel contract changed');throw Error('Lost cancellation ACK');}if(p!=='/process-runs/original/workspace')throw Error('Cancel status checked wrong receipt');return {id:'original',state:'cancelling',cancel_requested:true,end_confirmed:false};}},{route:()=> 'studio/process/p',render:()=>{},owner:()=>1,owns:()=>true});s.run={id:'original',state:'running',end_confirmed:false};await s.action('cancel');if(!s.pending||calls.length!==1)throw Error('Lost cancel pretended complete');await s.action('check');if(calls.length!==2||calls[1][1]||s.pending||s.run.end_confirmed||s.run.state!=='cancelling')throw Error('Read-only cancellation reconciliation replayed or invented END');s.retire();''')
