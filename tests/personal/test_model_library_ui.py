from .browser_test_support import chrome_options
from .test_chat_ui2 import js


def test_pending_catalog_search_keeps_real_input_focus_selection_and_owner_focus():
    import mimetypes
    from pathlib import Path
    from urllib.parse import urlsplit
    from playwright.sync_api import sync_playwright, expect

    console = Path(__file__).parents[2] / 'src/spl/personal/console'
    html = '''<!doctype html><meta charset="utf-8"><main id="library"></main>
<button id="elsewhere">Another control</button><script type="module" src="/fixture.js"></script>'''
    module = '''import {TaskWorkspace} from '/console/local/task-workspace.js';
import {patchContent} from '/console/ui/patchContent.js';
import {captureRenderContinuity,restoreRenderContinuity} from '/console/ui/renderContinuity.js';
location.hash='library/models?scope=discover';
window.catalogRequests=[];
const client={isSessionLoss:()=>false,call:path=>new Promise((resolve,reject)=>{
 window.catalogRequests.push(path);window.pendingCatalog={resolve,reject};
})};
const render=()=>{const c=captureRenderContinuity(document,window);patchContent(document.querySelector('#library'),w.models());restoreRenderContinuity(document,window,c);};
const w=window.workspace=new TaskWorkspace(client,{route:()=> 'models',owner:()=>1,owns:()=>true,render});
w.catalog={scope:'discover',profiles:[],total:0,unfiltered_total:0};w.preferences={};render();
document.querySelector('#library').addEventListener('input',event=>w.input(event.target));
window.completeCatalog=()=>{const p=window.pendingCatalog;window.pendingCatalog=null;p.resolve({scope:'discover',profiles:[],total:0,unfiltered_total:0});};
window.failCatalog=()=>{const p=window.pendingCatalog;window.pendingCatalog=null;p.reject({publicMessage:'Unavailable fixture response'});};
'''

    def serve(route):
        path = urlsplit(route.request.url).path
        if path == '/':
            return route.fulfill(content_type='text/html', body=html)
        if path == '/fixture.js':
            return route.fulfill(content_type='text/javascript', body=module)
        target = (console / path.removeprefix('/console/')).resolve()
        if path.startswith('/console/') and target.is_relative_to(console.resolve()) and target.is_file():
            return route.fulfill(content_type=mimetypes.guess_type(target.name)[0] or 'application/octet-stream', body=target.read_bytes())
        return route.fulfill(status=404, body='Missing fixture asset')

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, **chrome_options())
        try:
            page = browser.new_page()
            page.route('http://model-library.test/**', serve)
            page.goto('http://model-library.test/')
            query = page.get_by_role('searchbox', name='Search Discover', exact=True)
            query.fill('расшифровать')
            query.evaluate('input=>input.setSelectionRange(2,7)')
            page.wait_for_function('window.pendingCatalog!==undefined && window.pendingCatalog!==null')
            expect(query).to_be_visible()
            expect(query).to_be_focused()
            expect(query).to_have_value('расшифровать')
            assert query.evaluate('input=>[input.selectionStart,input.selectionEnd]') == [2, 7]
            assert page.locator('.task-model-card').count() == 0
            page.evaluate('completeCatalog()')
            page.wait_for_function('workspace.catalog!==null')
            expect(query).to_be_focused()
            assert query.evaluate('input=>[input.selectionStart,input.selectionEnd]') == [2, 7]
            query.fill('новый запрос')
            page.wait_for_function('window.pendingCatalog!==null')
            page.get_by_role('button', name='Another control', exact=True).focus()
            page.evaluate('failCatalog()')
            expect(page.get_by_text('Could not read Discover. Saved models have not been removed.', exact=True)).to_be_visible()
            expect(query).to_have_value('новый запрос')
            expect(page.get_by_role('button', name='Another control', exact=True)).to_be_focused()
            assert page.evaluate('catalogRequests.length') == 2
            page.evaluate('workspace.retire()')
        finally:
            browser.close()


def test_consumer_query_filters_the_task_before_canonical_pagination():
    js('''const {libraryQuery}=await import(ROOT_URI+'/model-library.js');
let q=libraryQuery(new URLSearchParams('consumer=studio&task=ocr.document&scope=my&page=6&q=owner'));
if(q.get('scope')!=='my'||q.get('offset')!=='120'||q.get('limit')!=='24'||q.get('task')!=='ocr.document'||q.get('q')!=='owner')throw Error('Task compatibility was not applied before canonical paging');
q=libraryQuery(new URLSearchParams('consumer=studio&task=ocr.document&filter_task=chat&page=2'));
if(q.get('task')!=='ocr.document'||q.get('offset')!=='24')throw Error('Another task filter bypassed the consumer task');
q=libraryQuery(new URLSearchParams('scope=discover&filter_task=vision.describe&page=2'));
if(q.get('task')!=='vision.describe'||q.get('offset')!=='24')throw Error('Explicit task filter or page lost');
q=libraryQuery(new URLSearchParams('model=exact'));
if(q.toString()!=='model=exact')throw Error('Exact model direct link lost compatible API');''')


def test_visible_availability_uses_existing_catalog_status_and_preserves_navigation():
    js('''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');
const {libraryQuery}=await import(ROOT_URI+'/model-library.js');
globalThis.location={hash:'#library/models?scope=my&q=owner&status=downloaded&page=4&consumer=chat&task=chat&return=chat%2Fdraft&view=list'};
const owner={},calls=[],s=new TaskWorkspace({call:async(...args)=>{calls.push(args);throw Error('Filter navigation must not mutate or prepare models');}},{owner:()=>owner,owns:()=>true,render:()=>{}});
s.query='owner';s.preferences={};s.catalog={scope:'my',local_total:31,total:27,unfiltered_total:31,profiles:[{id:'cached',title:'Cached only',tasks:{chat:{}},ready_tasks:[],state:'in_cache',library:{member:true,files_status:'complete'}}]};
let h=s.models();
const selectedStatuses=html=>html.split('<select data-tm-filter="status"').slice(1).map(part=>[...part.slice(part.indexOf('>')+1,part.indexOf('</select>')).matchAll(/<option value="([^"]*)" selected>/g)].map(option=>option[1]).join());
if(selectedStatuses(h).join('|')!=='downloaded|downloaded')throw Error('Availability and advanced Status disagree when the downloaded facet is absent');
if(!h.includes('Availability')||!h.includes('<option value="downloaded" selected>Downloaded files</option>')||!h.includes('<option value="ready" >Ready to use</option>')||!h.includes('Runtime setup or checks may still be needed.')||!h.includes('Set up'))throw Error('Cached files were hidden or incorrectly presented as runtime-ready');
let q=libraryQuery(new URLSearchParams(location.hash.split('?')[1]));
if(q.get('status')!=='downloaded'||q.get('offset')!=='72'||q.get('scope')!=='my')throw Error('Availability lost canonical server paging or file-status facet');
s.input({dataset:{tmFilter:'status'},value:'ready'});
let p=new URLSearchParams(location.hash.split('?')[1]);
if(p.get('status')!=='ready'||p.has('page')||p.get('q')!=='owner'||p.get('scope')!=='my'||p.get('consumer')!=='chat'||p.get('task')!=='chat'||p.get('return')!=='chat/draft'||p.get('view')!=='list')throw Error('Availability changed another filter or lost pending Chat navigation');
h=s.models();if(!h.includes('<option value="ready" selected>Ready to use</option>'))throw Error('Reloadable URL status did not select the ready filter');
if(selectedStatuses(h).join('|')!=='ready|ready')throw Error('Availability and advanced Status disagree when the ready facet is absent');
await s.action('filter-remove','status');if(new URLSearchParams(location.hash.split('?')[1]).has('status'))throw Error('Availability cannot be removed');
location.hash='#library/models?scope=my&status=failed';h=s.models();if(!h.includes('<option value="failed" selected>Custom status: failed</option>'))throw Error('Legacy advanced status became an invisible filter');
if(selectedStatuses(h).join('|')!=='failed|failed')throw Error('Advanced Status lost an existing raw status absent from the facet snapshot');
s.catalog={scope:'my',local_total:0,total:0,unfiltered_total:0,profiles:[],facet_counts:{}};location.hash='#library/models?scope=my&status=downloaded';h=s.models();
if(selectedStatuses(h).join('|')!=='downloaded|downloaded'||!h.includes('No models added yet'))throw Error('Empty library reset one selected status control to All');
s.catalog.facet_counts={status:{downloaded:2,ready:1}};h=s.models();
if(selectedStatuses(h).join('|')!=='downloaded|downloaded'||!h.includes('Downloaded files (2)'))throw Error('Existing status facet lost its label, count or unique selection');
location.hash='#library/models?scope=discover';s.catalog.scope='discover';h=s.models();if(h.includes('model-availability-filter'))throw Error('Downloaded-only shortcut confused Discover with the local inventory');
if(calls.length)throw Error('Filtering installed or downloaded a model');s.retire();''')


def test_cards_distinguish_files_ready_task_and_residency_actions():
    js('''const {modelAxes,primaryModelAction}=await import(ROOT_URI+'/model-library.js');
const s={};const base={id:'exact',tasks:{chat:{},'vision.describe':{}},ready_tasks:['chat'],library:{member:true,files_status:'complete'},residency:{loaded:false},state:'ready'};
if(!modelAxes(base,'chat').ready||modelAxes(base,'vision.describe').ready)throw Error('Ready task scope collapsed');
if(!primaryModelAction(s,base,'chat').includes('#chat?model=exact'))throw Error('Use selected another profile');
let m={...base,ready_tasks:[],state:'in_cache'};if(!primaryModelAction(s,m,'chat').includes('Set up'))throw Error('Local files downloaded again');
m={...m,library:{files_status:'partial'}};if(!primaryModelAction(s,m,'chat').includes('Continue download'))throw Error('Incomplete set lost continuation');
m={...m,import_id:'job',import_job:{id:'job',state:'downloading'}};if(!primaryModelAction(s,m,'chat').includes('Cancel download'))throw Error('Active job gained duplicate setup');
m={...base,library:{files_status:'missing'},import_id:'job'};if(!primaryModelAction(s,m,'chat').includes('Review source')&&!primaryModelAction(s,m,'chat').includes('Locate file'))throw Error('Missing file silently downloaded');
if(modelAxes({...base,residency:{loaded:true}},'chat').state!=='Ready'||modelAxes(base,'chat').state!=='Ready')throw Error('Auto unload removed readiness');''')


def test_local_library_ignores_discover_preferences_and_preserves_long_exact_values():
    js('''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');globalThis.location={hash:'#library/models?scope=my'};
const s=new TaskWorkspace({},{}),name='Long owner name '.repeat(15);s.preferences={commercial_only:true,hide_unfit:true};s.catalog={scope:'my',local_total:1,total:1,unfiltered_total:1,profiles:[{id:'precise',title:name,tasks:{chat:{}},kind:'chat',bytes:100,ready_tasks:[],library:{member:true,files_status:'complete'},fit:{status:"Won't fit"},license_details:{commercial:'not_allowed'}}]};
let h=s.models();if(!h.includes(name)||!h.includes('Non-commercial use only')||!h.includes('Set up')||h.includes('models hidden'))throw Error('Discover preferences hid local file');
location.hash='#library/models?scope=my&view=table';h=s.models();if(!h.includes('model=precise')||!h.includes(name)||!h.includes('Estimated memory'))throw Error('Table lost exact identity or memory axis');''')


def test_empty_error_and_context_incompatibility_are_separate():
    js('''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');globalThis.location={hash:'#library/models?scope=my'};const s=new TaskWorkspace({},{});s.preferences={};s.catalog={scope:'my',profiles:[],total:0,unfiltered_total:0};
if(!s.models().includes('No models added yet'))throw Error('Empty library unclear');s.catalog.unfiltered_total=2;if(!s.models().includes('No models match these filters'))throw Error('Filtered result pretended library empty');
s.catalog=null;s.error='Read failed';if(!s.models().includes('Could not read My models')||s.models().includes('No models added yet'))throw Error('Read error offered a download');
location.hash='#library/models?scope=my&consumer=studio&task=ocr.document&return=studio%2Focr.document';s.error='';s.catalog={scope:'my',profiles:[{id:'chat-only',title:'Saved Chat',kind:'chat',tasks:{chat:{}},library:{member:true,files_status:'complete'},ready_tasks:['chat']}]};
const h=s.models();if(h.includes('Other saved models')||h.includes('Saved Chat')||h.includes('Review compatibility')||!h.includes('No compatible models match'))throw Error('Chooser displayed a model for another task');''')


def test_all_context_library_views_hide_incompatible_models_and_keep_full_library_complete():
    js('''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');
const s=new TaskWorkspace({},{});s.preferences={};
const profiles=[{id:'chat-only',title:'Saved Chat',kind:'chat',tasks:{chat:{}},ready_tasks:['chat'],library:{member:true,files_status:'complete'}},{id:'vision',title:'Ready image model',tasks:{'vision.describe':{}},ready_tasks:['vision.describe'],library:{member:true,files_status:'complete'}},{id:'vision-setup',title:'Image model needs setup',tasks:{'vision.describe':{}},ready_tasks:[],state:'needs_setup',library:{member:true,files_status:'complete'}}];
s.catalog={scope:'my',profiles,total:3,unfiltered_total:3};
for(const view of ['cards','list','table']){
 globalThis.location={hash:'#library/models?scope=my&consumer=studio&task=vision.describe&return=studio%2Fvision.describe&filter_task=chat&view='+view};
 const h=s.models();if(h.includes('Saved Chat')||h.includes('Other saved models')||h.includes('Review compatibility')||!h.includes('Ready image model')||!h.includes('Image model needs setup')||!h.includes('Set up'))throw Error('Compatibility differs by library view or hid a model needing setup');
 if(!h.includes('<select data-tm-filter="filter_task" disabled>')||!h.includes('<option value="vision.describe" selected>Describe image</option>'))throw Error('Context task can be overridden by All tasks');
 if(h.includes('Task: Chat'))throw Error('An ignored task filter is still shown as active');
 location.hash='#library/models?scope=my&view='+view;const full=s.models();if(!full.includes('Saved Chat')||!full.includes('Ready image model')||!full.includes('Image model needs setup'))throw Error('General library lost saved inventory');
}
s.retire();''')


def test_studio_return_keeps_draft_and_exact_unavailable_selection_without_running():
    js('''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');globalThis.document={visibilityState:'hidden'};globalThis.location={hash:'#studio/image.generate?selected_model=new-exact&selected_task=image.generate&model_consumer=studio'};globalThis.history={replaceState:(a,b,h)=>location.hash=h};const owner={},calls=[];
const s=new TaskWorkspace({call:async path=>{calls.push(path);return path.startsWith('/local-ai/catalog?')?{profiles:[{id:'new-exact',title:'Unprepared exact',tasks:{'image.generate':{}},ready_tasks:[],state:'needs_setup'}]}:path==='/local-ai/tasks'?[{id:'image.generate',ready_profiles:[]}]:[]},isSessionLoss:()=>false},{owner:()=>owner,owns:()=>true,route:()=> 'studio/image.generate',render:()=>{}});
s.activeTask='image.generate';s.options.prompt='Keep this original prompt';s.saveDraft();await s.enter('studio/image.generate');
if(s.options.prompt!=='Keep this original prompt'||s.profile!=='new-exact'||!s.studioModelSelector('image.generate').includes('Unprepared exact')||!s.runDisabled('image.generate')||calls.some(p=>p.includes('/run')||p.includes('/install')))throw Error('Model choice changed input, replaced exact model, or started work');s.retire();''')


def test_filter_clear_preserves_return_and_compare_removal_is_explicit():
    js('''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');globalThis.location={hash:'#library/models?scope=my&q=term&license=mit&consumer=chat&task=chat&return=chat%2Fdraft&view=list'};const owner={},s=new TaskWorkspace({},{owner:()=>owner,owns:()=>true,render:()=>{}});s.query='term';await s.action('clear');const p=new URLSearchParams(location.hash.split('?')[1]);
if(p.has('q')||p.has('license')||p.get('consumer')!=='chat'||p.get('return')!=='chat/draft'||p.get('scope')!=='my'||p.get('view')!=='list')throw Error('Filter clear lost pending consumer');s.compared=['a','b'];s.compareProfiles=new Map([['a',{}],['b',{}]]);await s.action('compare-remove','a');if(s.compared.join()!=='b'||s.compareProfiles.has('a'))throw Error('Compare selection cannot be removed');''')


def test_studio_chooser_stages_media_once_and_restores_input_after_reload():
    js('''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');globalThis.location={hash:'#studio/asr.transcribe'};globalThis.history={replaceState:(a,b,h)=>location.hash=h};globalThis.document={visibilityState:'hidden'};const stored=new Map();globalThis.sessionStorage={setItem:(k,v)=>stored.set(k,v),getItem:k=>stored.get(k)||null,removeItem:k=>stored.delete(k)};const owner={},calls=[];
const client={session:{installation_id:'install',project_id:'project'},isSessionLoss:()=>false,call:async(path,options)=>{calls.push(path);if(path==='/media/uploads')return {id:'upload',offset:0};if(path.includes('/chunks?'))return {};if(path.endsWith('/finish'))return {media_ref:'saved-source',filename:'neutral.wav',media_type:'audio/wav',bytes:24};return [];}};
const hooks={owner:()=>owner,owns:()=>true,route:()=> 'studio/asr.transcribe',render:()=>{}};const s=new TaskWorkspace(client,hooks);s.selectTask('asr.transcribe');s.options.glossary='Keep this glossary';s.files=[new File([new Uint8Array(24)],'neutral.wav',{type:'audio/wav'})];
await s.openModelChooser('#library/models?consumer=studio&task=asr.transcribe&return=studio%2Fasr.transcribe');
if(s.media[0]?.media_ref!=='saved-source'||!location.hash.startsWith('#library/models')||calls.length!==3||calls.some(p=>p.includes('/task-models')||p.includes('/install')))throw Error('Chooser lost media, copied twice, or executed model');
location.hash='#studio/asr.transcribe?selected_model=exact&selected_task=asr.transcribe&model_consumer=studio';const fresh=new TaskWorkspace(client,hooks);fresh.selectTask('asr.transcribe');if(fresh.options.glossary!=='Keep this glossary'||fresh.media[0]?.media_ref!=='saved-source'||fresh.files.length)throw Error('Reload lost source or staged a new upload');
const marker=JSON.parse([...stored.values()][0]).receipt;location.hash='#studio/asr.transcribe?selected_model=exact&selected_task=asr.transcribe&model_consumer=studio&model_draft='+marker;await fresh.enter('studio/asr.transcribe');if(new URLSearchParams(location.hash.split('?')[1]).get('profile')!=='exact')throw Error('Return lost exact model on next reload');const reloaded=new TaskWorkspace(client,hooks);await reloaded.enter('studio/asr.transcribe');if(reloaded.profile!=='exact'||reloaded.options.glossary!=='Keep this glossary'||reloaded.media[0]?.media_ref!=='saved-source')throw Error('Reload after return lost selected profile or draft');reloaded.input({id:'studio-profile',value:'another-exact',dataset:{}});const afterChoice=new TaskWorkspace(client,hooks);await afterChoice.enter('studio/asr.transcribe');if(afterChoice.profile!=='another-exact'||afterChoice.options.glossary!=='Keep this glossary'||afterChoice.media[0]?.media_ref!=='saved-source'||calls.some(p=>p.includes('/run')||p.includes('/install')))throw Error('Direct choice after return reverted on reload or executed work');s.retire();fresh.retire();reloaded.retire();afterChoice.retire();''')


def test_studio_chooser_failed_media_transfer_preserves_original_and_stays_in_editor():
    js('''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');globalThis.location={hash:'#studio/asr.transcribe'};const owner={},s=new TaskWorkspace({call:async()=>{throw {publicMessage:'Offline'};},isSessionLoss:()=>false},{owner:()=>owner,owns:()=>true,route:()=> 'studio/asr.transcribe',render:()=>{}});s.selectTask('asr.transcribe');const file=new File([new Uint8Array(24)],'neutral.wav',{type:'audio/wav'});s.files=[file];const ok=await s.openModelChooser('#library/models');if(ok||location.hash!=='#studio/asr.transcribe'||s.files[0]!==file||s.busy||s.error!=='Offline')throw Error('Failed transfer discarded input or navigated');s.retire();''')


def test_exact_detail_outside_page_and_ready_tasks_choose_only_qualified_destination():
    js('''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');const {primaryModelAction}=await import(ROOT_URI+'/model-library.js');globalThis.location={hash:'#library/models?scope=my&model=beyond-first-100'};const m={id:'beyond-first-100',title:'Exact beyond page',tasks:{chat:{},'vision.describe':{}},ready_tasks:['chat'],state:'ready',library:{member:true,files_status:'complete'}};const s=new TaskWorkspace({},{});s.catalog={scope:'my',profiles:[],selected_profile:m};s.preferences={};s.modelDetail=p=>'<p>Details '+p.title+'</p>';if(!s.models().includes('Details Exact beyond page'))throw Error('Direct detail lost exact record beyond result page');const action=primaryModelAction({},m);if(!action.includes('#chat?model=beyond-first-100')||action.includes('#studio/vision.describe'))throw Error('Primary action routed to an unqualified task');m.ready_tasks=['chat','vision.describe'];if(!primaryModelAction({},m).includes('Choose task'))throw Error('Multi-task use silently chose a destination');''')


def test_existing_setup_consent_is_retained_only_on_its_reviewed_placement():
    js('''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');const owner={},calls=[];const s=new TaskWorkspace({call:async path=>{calls.push(path);return path==='/local-ai/docker'?{available:false}:{effective_placement:'host',reusable_consent:{placement:'host',scope:'engine'},reusable_confirmations:['host_not_isolated','license_restricted']};},isSessionLoss:()=>false},{owner:()=>owner,owns:()=>true,render:()=>{}});s.catalog={profiles:[{id:'exact',tasks:{chat:{}},state:'in_cache'}]};await s.action('setup','exact');if(!s.wizard.host||!s.wizard.restricted||!s.wizard.scope||calls.some(p=>p.includes('/install')))throw Error('Asked for existing consent again or started setup from navigation');s.input({dataset:{tmWizard:'placement'},type:'radio',value:'docker'});if(s.wizard.host||s.wizard.restricted||s.wizard.scope)throw Error('Transferred consent to another placement');s.retire();''')


def test_legacy_task_filter_is_visible_and_clearable_without_losing_consumer_task():
    js('''const {TaskWorkspace}=await import(ROOT_URI+'/task-workspace.js');globalThis.location={hash:'#library/models?task=ocr.document'};const owner={},s=new TaskWorkspace({},{owner:()=>owner,owns:()=>true,render:()=>{}});s.catalog={profiles:[],total:0,unfiltered_total:2};s.preferences={};if(!s.models().includes('filter_task')||!s.models().includes('Task: Read text'))throw Error('Legacy task silently filtered an All tasks control');await s.action('clear');if(new URLSearchParams(location.hash.split('?')[1]).has('task'))throw Error('Clear kept hidden legacy task');''')
