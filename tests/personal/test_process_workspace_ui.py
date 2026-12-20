"""The workspace edits one canonical graph and renders real accepted facts."""
from .browser_test_support import chrome_options
from .test_chat_ui2 import js


def test_graph_geometry_and_result_legend_survive_real_csp_dom_patches(tmp_path):
    import functools
    from http.server import SimpleHTTPRequestHandler,ThreadingHTTPServer
    from pathlib import Path
    from threading import Thread
    from playwright.sync_api import sync_playwright,expect
    import spl.personal
    from spl.personal.control import CONTENT_SECURITY_POLICY
    module=r'''
import {ProcessScreen} from '/console/local/processes.js';
import {graphView} from '/console/local/process-graph.js';
import {renderResults} from '/console/local/result-renderer.js';
import {patchContent} from '/console/ui/patchContent.js';
const root=document.getElementById('workspace');
const graph={schema_version:1,fields:[{id:'input',label:'Input',type:'number'}],steps:[{id:'first',kind:'function',entity:'f',version:1,bindings:{n:{field:'input'}}},{id:'second',kind:'function',entity:'f',version:1,bindings:{n:{step:{id:'first',output:'result'}}}}],outputs:{answer:{schema:{type:'number'},binding:{step:{id:'second',output:'result'}}}},budgets:{seconds:60,tokens:100,calls:2}};
const screen=new ProcessScreen({}, {route:()=> 'studio/process/p',render,owner:()=>1,owns:()=>true});screen.graph=graph;screen.card={id:'p',graph};
screen.definitions.set('function|f|||1',{name:'Measure',inputs:{properties:{n:{type:'number'}}},outputs:{result:{type:'number'}}});
const results={version:1,run_id:'r',process_id:'p',process_version:1,state:'succeeded',end_confirmed:true,entries:[{id:'chart',name:'Measured values',version:1,type:'chart',availability:'ready',preview:{kind:'line',x:[1,2],series:[{name:'Observed',values:[2,3]},{name:'Comparison',values:[3,5]}]},provenance:{run_id:'r'}}]};
function render(){const scroll=screen.captureGraphScroll?.(root);patchContent(root,graphView(screen.graphModel(),{selected:screen.selectedNode,scale:screen.graphScale})+renderResults(results));screen.afterRender?.(root,scroll);}
root.addEventListener('click',event=>{const button=event.target.closest('[data-process]');if(button)screen.action(button.dataset.process,button.dataset.id);});
root.addEventListener('keydown',event=>screen.keydown(event));
window.workspaceFixture={screen,render};render();document.documentElement.dataset.ready='1';
'''
    page_html=b'<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/console/local/local.css"><link rel="stylesheet" href="/console/local/density.css"><body class="personal-density"><main id="workspace"></main><script type="module" src="/workspace-test.js"></script>'
    class Handler(SimpleHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            if self.path=='/':raw=page_html;kind='text/html'
            elif self.path=='/workspace-test.js':raw=module.encode();kind='text/javascript'
            else:return super().do_GET()
            self.send_response(200);self.send_header('Content-Security-Policy',CONTENT_SECURITY_POLICY)
            self.send_header('Content-Type',kind);self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
    server=ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(Path(spl.personal.__file__).parent)))
    worker=Thread(target=server.serve_forever,daemon=True);worker.start()
    try:
        with sync_playwright() as pw:
            browser=pw.chromium.launch(headless=True,**chrome_options())
            try:
                for width in (1440,375):
                    page=browser.new_page(viewport={'width':width,'height':1000});violations=[]
                    page.expose_function('recordViolation',lambda v:violations.append(v))
                    page.add_init_script("addEventListener('securitypolicyviolation',e=>recordViolation({directive:e.effectiveDirective,uri:e.blockedURI}))")
                    response=page.goto('http://127.0.0.1:'+str(server.server_port));assert response.headers['content-security-policy']==CONTENT_SECURITY_POLICY
                    page.wait_for_function("document.documentElement.dataset.ready==='1'")
                    page.evaluate('()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))')
                    assert not violations,violations
                    stage=page.locator('.process-graph-stage');viewport=page.locator('.process-graph-viewport')
                    expected=page.evaluate('()=>workspaceFixture.screen.graphModel().width')
                    assert stage.evaluate('el=>parseFloat(getComputedStyle(el).width)')==expected
                    first=page.locator('.process-graph-node[data-id="first"]');second=page.locator('.process-graph-node[data-id="second"]')
                    assert second.bounding_box()['x']>=first.bounding_box()['x']+first.bounding_box()['width']
                    assert page.locator('.process-graph-edges path').count()==3
                    page.get_by_role('button',name='Zoom in',exact=True).click()
                    assert stage.evaluate('el=>getComputedStyle(el).transform').startswith('matrix(1.12,')
                    page.get_by_role('button',name='Pan right',exact=True).click()
                    assert viewport.evaluate('el=>el.scrollLeft')>0
                    first.focus();before=viewport.evaluate('el=>el.scrollLeft');page.evaluate('workspaceFixture.render()')
                    assert viewport.evaluate('el=>el.scrollLeft')==before and first.evaluate('el=>document.activeElement===el')
                    first.press('ArrowDown');expect(second).to_have_attribute('aria-pressed','true')
                    assert second.evaluate('el=>document.activeElement===el')
                    assert page.locator('.result-series svg circle').first.get_attribute('fill')=='#3a9bce'
                    page.evaluate("workspaceFixture.screen.graphScale='1);color:red';workspaceFixture.render()")
                    assert stage.evaluate('el=>getComputedStyle(el).transform')=='matrix(1, 0, 0, 1, 0, 0)'
                    page.evaluate('()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))')
                    assert not violations,violations
                    page.close()
            finally:browser.close()
    finally:server.shutdown();server.server_close();worker.join(2)


def test_graph_uses_real_expanded_instances_edges_ports_and_actual_states():
    js(r'''const {processGraphModel,graphView}=await import(ROOT_URI+'/process-graph.js');
const graph={fields:[{id:'input',label:'Input'}],steps:[{id:'left',kind:'process'},{id:'right',kind:'process'}],outputs:{}},flat={fields:graph.fields,steps:[{id:'left__square',kind:'function',bindings:{n:{field:'input'}}},{id:'right__square',kind:'function',bindings:{n:{value:3}}},{id:'join',kind:'function',bindings:{a:{step:{id:'left__square',output:'result'}},b:{step:{id:'right__square',output:'result'}}}}],outputs:{answer:{binding:{step:{id:'join',output:'result'}}}}};
const op={name:'Square <script>',inputs:{properties:{n:{type:'number'}}},outputs:{result:{type:'number'}}};const run={snapshot:{expanded_graph:flat,process_steps:{left__square:{operation:op},right__square:{operation:op},join:{operation:{name:'Join',inputs:{properties:{a:{},b:{}}},outputs:{result:{}}}}}},steps:[{id:'left__square',state:'failed',end_confirmed:true},{id:'right__square',state:'succeeded',end_confirmed:true,result:9}]};
const model=processGraphModel({graph,run,snapshot:true,stale:['left']});if(model.nodes.filter(n=>n.step).length!==3||model.nodes.some(n=>n.id==='left'||n.id==='right')||model.links.length!==4||!model.nodes.find(n=>n.id==='left__square').stale||model.nodes.find(n=>n.id==='right__square').state!=='succeeded')throw Error('Invented/mixed graph or independent fact lost');
const html=graphView(model,{selected:'right__square'});if(html.includes('<script>')||!html.includes('data-from="left__square" data-to="join"')||!html.includes('aria-pressed="true"')||!html.includes('Accepted run snapshot')||!html.includes('Sequential'))throw Error('Unsafe/inaccessible or fictitious plan');''')


def test_unvalidated_draft_does_not_invent_subprocess_internals_or_execution():
    js(r'''const {processGraphModel,graphChanges,diffView}=await import(ROOT_URI+'/process-graph.js');const before={fields:[],steps:[{id:'producer',kind:'function',bindings:{}},{id:'consumer',kind:'process',bindings:{x:{step:{id:'producer',output:'result'}}}},{id:'other',kind:'function',bindings:{}}],outputs:{},budgets:{calls:3}},after=structuredClone(before);after.steps[0].bindings.x={value:4};const changes=graphChanges(before,after);if(changes.affected.join('|')!=='producer|consumer'||changes.added.length||changes.removed.length)throw Error('Wrong dependent branch invalidation');const model=processGraphModel({graph:after,dirty:true});if(model.validated||model.nodes.filter(n=>n.step).length!==3)throw Error('Draft pretends expansion/execution');if(!diffView(changes).includes('Historical results remain available'))throw Error('Diff loses history explanation');''')


def test_review_validation_has_no_commit_until_explicit_cas_accept_and_rejects_late_edit():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');const graph={schema_version:1,fields:[],steps:[],outputs:{},budgets:{seconds:60,tokens:100,calls:3}},card={id:'p',name:'Original',draft_revision:4,saved_version:1,graph},calls=[],s=new ProcessScreen({isSessionLoss:()=>false,call:async(path,o)=>{calls.push([path,o]);if(path.endsWith('/validate'))return {valid:true,expanded_graph:o.body.graph,requirements:[]};if(path.endsWith('/commands'))return {...card,name:'Changed',draft_revision:5};throw Error(path);}},{route:()=> 'studio/process/p',render:()=>{},owner:()=>1,owns:()=>true});s.intentKey='p';s.acceptedCard(card);s.name='Changed';s.dirty=true;
await s.action('review-changes');if(calls.length!==1||!calls[0][0].endsWith('/validate')||s.card.draft_revision!==4||!s.editorPage().includes('Review changes before accepting'))throw Error('Review committed graph');s.name='Late edit';await s.action('confirm-changes');if(calls.length!==1||!s.error.includes('changed after review'))throw Error('Late proposal overwrote tab');s.name='Changed';await s.action('confirm-changes');if(calls.length!==2||calls[1][1].body.expected_revision!==4||!calls[1][1].body.operation_id||s.card.draft_revision!==5)throw Error('Explicit CAS review not accepted');''')


def test_unknown_object_array_and_choice_schema_has_controls_and_no_required_json_edit():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');const {valueControl,setNested}=await import(ROOT_URI+'/process-inputs.js');const schema={type:'object',properties:{threshold:{type:'number',minimum:0,description:'Cutoff',unit:'ms'},mode:{type:'string',enum:['fast','safe']},items:{type:'array',items:{type:'object',properties:{name:{type:'string'},enabled:{type:'boolean'}},additionalProperties:false}}},additionalProperties:false};const html=valueControl(schema,{threshold:2,mode:'fast',items:[{name:'a',enabled:true}]},'data-process-value="1" data-step="a" data-port="config"',undefined,{step:'a',port:'config'});if(!html.includes('Cutoff')||!html.includes('ms')||!html.includes('Add item')||html.includes('placeholder="JSON value"')||!html.includes('data-process-path="[&quot;threshold&quot;]"'))throw Error('Declared shape fell back to mandatory JSON');const s=new ProcessScreen({}, {route:()=> 'studio/process/p',render:()=>{}});s.graph={fields:[],steps:[{id:'a',kind:'function',entity:'f',version:1,bindings:{config:{value:{threshold:2,mode:'fast',items:[]}}}}],outputs:{},budgets:{}};s.definitions.set('function|f|||1',{inputs:{properties:{config:schema}}});s.update({dataset:{processValue:'1',step:'a',port:'config',processPath:'["threshold"]'},value:'3,5'});if(s.graph.steps[0].bindings.config.value.threshold!==3.5)throw Error('Nested typed number lost');s.update({dataset:{processValue:'1',step:'a',port:'config',processPath:'["threshold"]'},value:'bad'});if(!Object.keys(s.inputErrors).length||s.graph.steps[0].bindings.config.value.threshold!==3.5)throw Error('Invalid nested edit silently accepted');const result=setNested({},['__proto__','polluted'],'data');if({}.polluted||!Object.hasOwn(result,'__proto__'))throw Error('Data key became prototype authority');''')


def test_schema_collections_public_input_and_operation_replace_share_canonical_graph():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');const s=new ProcessScreen({}, {route:()=> 'studio/process/p',render:()=>{}});const schema={type:'array',items:{type:'integer'}};s.card={id:'p'};s.graph={fields:[],steps:[{id:'a',kind:'function',entity:'old',version:1,bindings:{values:{value:[2]}}}],outputs:{},budgets:{}};s.definitions.set('function|old|||1',{inputs:{properties:{values:schema}},outputs:{result:{type:'integer'}}});await s.action('add-value-item',encodeURIComponent(JSON.stringify({step:'a',port:'values',path:[]})));if(s.graph.steps[0].bindings.values.value.join(',')!=='2,0')throw Error('Array item not added');await s.action('expose-input',encodeURIComponent(JSON.stringify({step:'a',port:'values'})));const field=s.graph.fields[0];if(field.value_schema.items.type!=='integer'||s.graph.steps[0].bindings.values.field!==field.id)throw Error('Schema public IO forked');s.operations=[{kind:'function',entity:'new',version:8,inputs:{properties:{values:schema}}}];s.operation='0';await s.action('replace-step','a');if(s.graph.steps[0].id!=='a'||s.graph.steps[0].entity!=='new'||s.graph.steps[0].version!==8||s.graph.steps[0].bindings.values.field!==field.id)throw Error('Replacement lost canonical instance/binding');''')


def test_result_question_uses_exact_historical_manifest_run_and_does_not_send():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');let chosen;const s=new ProcessScreen({}, {route:()=> 'studio/process/p',render:()=>{},askResult:async c=>chosen=c});s.card={id:'p',saved_version:4};s.run={id:'new',snapshot:{process_version:4}};s.previousPresentation={run_id:'old',process_version:2};await s.action('ask-result',encodeURIComponent(JSON.stringify({run:'old',output:'report'})));if(chosen.runId!=='old'||chosen.version!==2||chosen.outputId!=='report')throw Error('Question switched to latest result');''')


def test_workspace_tabs_keyboard_and_url_keep_chat_version_and_exact_run_without_http():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');const calls=[];let url;globalThis.location={hash:'#studio/process/p?chat=c&version=2&run=r'};globalThis.history={replaceState:(a,b,c)=>url=c};const s=new ProcessScreen({call:async(...args)=>calls.push(args)},{route:()=> 'studio/process/p',render:()=>{}});s.card={id:'p'};s.chatId='c';s.selectedVersion=2;s.workspaceTab='process';let prevented=false;s.keydown({key:'ArrowRight',target:{closest:()=>({dataset:{id:'process'}})},preventDefault:()=>prevented=true});if(!prevented||s.workspaceTab!=='results'||!url.includes('chat=c')||!url.includes('version=2')||!url.includes('run=r')||calls.length)throw Error('Tab lost continuity or dispatched work');''')


def test_previous_result_and_unavailable_new_preview_keep_original_provenance():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');const s=new ProcessScreen({}, {route:()=> 'studio/process/p',render:()=>{}});s.run={id:'new',state:'failed',end_confirmed:true,steps:[]};s.presentation={version:1,run_id:'new',entries:[]};s.previousPresentation={version:1,run_id:'old',process_version:2,entries:[{id:'report',name:'Report',version:1,type:'text',preview:{text:'Confirmed old bytes'},provenance:{run_id:'old'},availability:'ready'}]};const html=s.runPage();if(!html.includes('Confirmed old bytes')||!html.includes('Previous confirmed results')||!html.includes(encodeURIComponent(JSON.stringify({run:'old',output:'report'})))||!html.includes('&quot;run_id&quot;: &quot;old&quot;'))throw Error('Recalculation erased or relabelled old result');''')


def test_presentation_fetch_is_owned_by_same_run_and_late_response_is_retired():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');let release;const s=new ProcessScreen({isSessionLoss:()=>false,call:async()=>await new Promise(r=>release=r)},{route:()=> 'studio/process/p',render:()=>{},owner:()=>1,owns:()=>true});s.run={id:'old'};const pending=s.loadPresentation();s.run={id:'new'};release({version:1,run_id:'old',entries:[]});await pending;if(s.presentation)throw Error('Late old manifest replaced new run');''')


def test_visible_workspace_reads_only_bounded_run_and_presentation_with_exact_stale_facts():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');const calls=[],graph={schema_version:1,fields:[],steps:[{id:'a',kind:'function',bindings:{value:{value:[1,2,3]}}},{id:'b',kind:'function',bindings:{}}],outputs:{},budgets:{}},s=new ProcessScreen({isSessionLoss:()=>false,call:async path=>{calls.push(path);if(path.endsWith('/workspace'))return {id:'r',state:'succeeded',end_confirmed:true,workspace_projection:true,stale_steps:['b'],steps:[{id:'a',state:'succeeded',result:[1],result_truncated:true}],snapshot:{process_id:'p',process_version:1,graph:{...graph,steps:[{...graph.steps[0],bindings:{value:{value:[1]}}},graph.steps[1]]},expanded_graph:graph}};if(path.includes('/presentation?'))return {version:1,run_id:'r',entries:[]};throw Error('Unbounded fetch '+path);}},{route:()=> 'studio/process/p',render:()=>{},owner:()=>1,owns:()=>true});s.card={id:'p',graph};s.graph=graph;s.run={id:'r'};s.graphSnapshot=true;await s.refreshRun();if(calls.length!==2||s.runResults||s.graphModel().nodes.find(n=>n.id==='a').stale||!s.graphModel().nodes.find(n=>n.id==='b').stale||!s.inspectorPage(s.graphModel()).includes('Preview truncated'))throw Error('Bounded preview caused raw fetch/false stale or lost truncation');''')


def test_workspace_fallback_only_for_old_endpoint_not_for_transport_or_permissions():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');const calls=[];let status=404;const s=new ProcessScreen({call:async path=>{calls.push(path);if(path.endsWith('/workspace'))throw {status};return {id:'r'};}},{route:()=> 'studio/process/p'});if((await s.readRun('r')).id!=='r'||calls.length!==2)throw Error('Old service fallback unavailable');status=403;let refused=false;try{await s.readRun('r');}catch{refused=true;}if(!refused||calls.length!==3)throw Error('Permission failure fell back to raw data');''')


def test_lost_run_ack_reconciles_same_actual_run_without_launch_or_raw_result_fetch():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');globalThis.document={visibilityState:'hidden'};const calls=[],s=new ProcessScreen({isSessionLoss:()=>false,call:async(path,options)=>{calls.push([path,options]);if(options)throw Error('Replayed execution');if(path==='/processes/receipts/op')return {result:{id:'accepted'}};if(path==='/process-runs/accepted/workspace')return {id:'accepted',state:'succeeded',end_confirmed:true,workspace_projection:true,snapshot:{process_id:'p',process_version:2},steps:[]};if(path.includes('/presentation?'))return {version:1,run_id:'accepted',entries:[]};throw Error(path);}},{route:()=> 'studio/process/p',render:()=>{},owner:()=>1,owns:()=>true});s.pending={path:'/processes/p/runs',body:{operation_id:'op',version:2}};await s.checkPending();if(s.pending||s.run.id!=='accepted'||!s.run.end_confirmed||calls.length!==3||calls.some(([,o])=>o))throw Error('Receipt failed to restore the actual accepted run');s.retire();''')


def test_removing_array_item_reindexes_invalid_sibling_without_losing_its_raw_value():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');const s=new ProcessScreen({}, {route:()=> 'studio/process/p',render:()=>{}});s.graph={fields:[],steps:[{id:'a',kind:'function',entity:'f',version:1,bindings:{items:{value:[1,2,3]}}}],outputs:{},budgets:{}};s.definitions.set('function|f|||1',{inputs:{properties:{items:{type:'array',items:{type:'integer'}}}}});for(const [i,v] of [[0,'first bad'],[2,'last bad']])s.update({dataset:{processValue:'1',step:'a',port:'items',processPath:JSON.stringify([i])},value:v});await s.action('remove-value-item',encodeURIComponent(JSON.stringify({step:'a',port:'items',path:[0]})));if(s.graph.steps[0].bindings.items.value.join(',')!=='2,3'||Object.keys(s.inputErrors).join()!=='a:items:[1]'||s.raw['a:items:[1]']!=='last bad')throw Error('Removed item blocked forever or remaining invalid edit vanished');s.update({dataset:{processBinding:'1',step:'a',port:'items'},value:'field:external'});if(Object.keys(s.inputErrors).length||Object.keys(s.raw).length)throw Error('Replaced binding retained errors for discarded literals');''')


def test_pinned_validation_home_and_schedule_use_exact_owner_selection_without_running():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');const calls=[],chosen=[],graph={schema_version:1,fields:[],steps:[],outputs:{},budgets:{seconds:60,tokens:10,calls:1}},s=new ProcessScreen({isSessionLoss:()=>false,call:async(path,opts)=>{calls.push([path,opts]);return {valid:true,expanded_graph:opts.body.graph};}},{route:()=> 'studio/process/p',render:()=>{},owner:()=>1,owns:()=>true,pinProcess:async c=>chosen.push(['home',c]),scheduleProcess:async c=>chosen.push(['schedule',c])});s.card={id:'p',saved_version:7};s.graph=graph;s.selectedVersion=3;await s.action('validate-plan');await s.action('pin-home');await s.action('schedule-process');if(calls.length!==1||!calls[0][0].endsWith('/validate')||JSON.stringify(calls[0][1].body)!==JSON.stringify({graph})||chosen.some(([,c])=>c.processId!=='p'||c.version!==3))throw Error('Manual intent ran work or drifted to latest version');s.presentation={private:'old'};s.proposalReview={private:'draft'};s.selectedResult={outputId:'secret'};s.reset();if(s.presentation||s.proposalReview||s.selectedResult||s.chatId)throw Error('Session reset leaked workspace state');''')


def test_saved_version_accepts_new_typed_run_input_items_without_changing_immutable_graph():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');const s=new ProcessScreen({}, {route:()=> 'studio/process/p',render:()=>{}});s.selectedVersion=2;s.graph={fields:[{id:'samples',label:'Samples',type:'multiline',value_schema:{type:'array',items:{type:'number'}}}],steps:[],outputs:{},budgets:{}};const before=JSON.stringify(s.graph);s.inputs={samples:[3]};await s.action('add-value-item',encodeURIComponent(JSON.stringify({input:'samples',path:[]})));if(s.inputs.samples.join(',')!=='3,0'||JSON.stringify(s.graph)!==before||s.dirty)throw Error('Saved process input editor either locked or mutated immutable graph');''')



def test_current_and_previous_results_have_distinct_dom_ids_and_exact_run_actions():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');
const current='11111111-1111-4111-8111-111111111111',prior='22222222-2222-4222-8222-222222222222',s=new ProcessScreen({}, {route:()=> 'studio/process/p',render:()=>{}});
const result=(run,text)=>({version:1,run_id:run,process_id:'p',process_version:run===current?3:2,entries:[{id:'report',name:'Report',version:1,type:'text',preview:{text},provenance:{run_id:run},availability:'ready',original_url:'/personal/v1/process-runs/'+run+'/outputs/report'}]});
s.run={id:current,state:'succeeded',end_confirmed:true,steps:[]};s.presentation=result(current,'New calculated bytes');s.previousPresentation=result(prior,'Confirmed old bytes');
const before=JSON.stringify([s.presentation,s.previousPresentation]),html=s.runPage(),ids=[...html.matchAll(/\bid="([^"]+)"/g)].map(m=>m[1]);
if(new Set(ids).size!==ids.length||ids.filter(id=>id==='result-report').length!==1)throw Error('Current and previous cards collide in the DOM');
if(!html.includes('New calculated bytes')||!html.includes('Confirmed old bytes')||!html.includes('Previous confirmed results'))throw Error('Result history disappeared');
for(const run of [current,prior])if(!html.includes('/personal/v1/process-runs/'+run+'/outputs/report')||!html.includes(encodeURIComponent(JSON.stringify({run,output:'report'}))))throw Error('Historical download or question changed run');
if(JSON.stringify([s.presentation,s.previousPresentation])!==before)throw Error('Rendering rewrote original manifests');''')
