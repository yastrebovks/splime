"""Source editing, named files, bounded previews and reversible removal."""
from .test_chat_ui2 import js


def test_all_studio_views_keep_the_archived_navigation_entry():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');
for(const route of ['studio/processes','studio/sources','studio/process/example']){
const screen=new ProcessScreen({}, {route:()=>route,render:()=>{}}),html=screen.tabs();
for(const href of ['#studio','#studio?view=archived','#studio/processes','#studio/sources'])if(!html.includes('href="'+href+'"'))throw Error('Lost Studio destination '+href+' from '+route);
if((html.match(/aria-current="page"/g)||[]).length!==1)throw Error('Current Studio view is ambiguous');}''')


def test_source_cards_show_original_names_sizes_versions_and_safe_actions():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');
const screen=new ProcessScreen({}, {route:()=> 'studio/sources',render:()=>{}});
screen.sources=[{id:'one',name:'Analytics Sample',revision:1,created_at:1797595200,kind:'file',artifact:{filename:'first.xlsx',bytes:2048,media_type:'application/zip',media_ref:'media:first'},availability:{state:'ready'}},{id:'two',name:'Analytics Sample',revision:2,kind:'file',artifact:{filename:'<img src=x onerror=alert(1)>.json',bytes:4096,media_ref:'media:second'}}];
const html=screen.sourcePage();for(const text of ['first.xlsx','2.0 KiB','4.0 KiB','source-one','source-two','Version 2','Source details','2026-12-18 12:00:00 UTC','Value (optional)','data-process="remove-source"'])if(!html.includes(text))throw Error('Missing source identity/control '+text);
if(html.includes('data-process-key="source.kind"')||html.includes('<img src=x')||!html.includes('&lt;img src=x'))throw Error('Unsafe filename or redundant Type field');
if(!html.includes('data-process="preview-source"')||!html.includes('source-card-actions'))throw Error('Preview cannot be reopened or actions lack grouping');''')


def test_inline_values_detect_json_preserve_text_and_reject_empty_values():
    js(r'''const {inlineSource}=await import(ROOT_URI+'/source-ux.js');
for(const [raw,kind,value] of [['{"Name":"A"}','json',{Name:'A'}],['[1,2]','json',[1,2]],['false','json',false],['0','json',0],['plain\n text','text','plain\n text'],['{unfinished','text','{unfinished']]){
const parsed=inlineSource(raw);if(parsed.kind!==kind||JSON.stringify(parsed.value)!==JSON.stringify(value))throw Error('Content detection changed input '+raw);}
let denied=false;try{inlineSource(' \n ');}catch{denied=true;}if(!denied)throw Error('Empty optional value created an unusable source');''')


def test_legacy_display_filename_does_not_rewrite_saved_artifact_metadata():
    js(r'''const {sourceFiles,sourceCard}=await import(ROOT_URI+'/source-ux.js');const source={id:'legacy',name:'Analytics Sample',revision:2,kind:'file',artifact:{media_ref:'media:original',filename:'Source file',display_filename:'actual-workbook.xlsx',bytes:2048}};const before=JSON.stringify(source),files=sourceFiles(source),html=sourceCard(source,{button:()=>''});
if(files[0].filename!=='actual-workbook.xlsx'||!html.includes('actual-workbook.xlsx')||JSON.stringify(source)!==before||files[0].media_ref!=='media:original')throw Error('Display recovery changed immutable metadata or lost original identity');''')


def test_upload_opens_one_bounded_preview_and_keeps_the_saved_source_on_preview_failure():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');
const file=Object.assign(new Blob(['workbook bytes']),{name:'dataset.xlsx',lastModified:1}),calls=[];
let failPreview=false;
const source={id:'saved',revision:1,name:'Data',kind:'file',options:{},artifact:{filename:'dataset.xlsx',media_ref:'media:pinned'}};
const client={isSessionLoss:()=>false,call:async(path,options)=>{calls.push([path,options]);if(path==='/media/uploads')return {id:'upload',offset:0};if(path.includes('/chunks?'))return {};if(path.endsWith('/finish'))return {media_ref:'media:uploaded'};if(path==='/sources')return source;if(path.startsWith('/sources?'))return {sources:[source]};if(path==='/sources/saved/preview'){if(failPreview)throw Error('Choose an encoding');return {kind:'table',columns:[{name:'Name'}],rows:[['Example']],sampled_rows:1,revision:1,sheets:['Data']};}throw Error(path);}};
const s=new ProcessScreen(client,{route:()=> 'studio/sources',render:()=>{},owner:()=>1,owns:()=>true});s.sourceDraft.name='Data';s.previewOptions={sheet:'Different workbook'};await s.files([file]);
if(!s.preview||s.previewSource.id!=='saved'||s.sourceDraft.name||calls.filter(([path])=>path==='/sources/saved/preview').length!==1)throw Error('Upload did not open exactly one saved preview');
const save=calls.find(([path])=>path==='/sources')[1].body;if(Object.keys(save.options).length)throw Error('New upload inherited another source preview settings');
failPreview=true;s.preview=null;await s.previewSavedSource(source,{reset:true,automatic:true});if(!s.notice.includes('source is saved')||s.error||s.sources[0].id!=='saved')throw Error('Preview failure pretended save failure or lost source');s.retire();''')


def test_source_removal_requires_confirmation_and_preserves_content_references():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');const calls=[];
const source={id:'s',revision:3,presentation_revision:2,name:'Dataset',kind:'file',artifact:{media_ref:'media:pinned',filename:'data.csv'}};
const s=new ProcessScreen({isSessionLoss:()=>false,call:async(path,options)=>{calls.push([path,options]);return options?{...source,archived:true,presentation_revision:3}:{sources:[]};}},{route:()=> 'studio/sources',render:()=>{},owner:()=>1,owns:()=>true});s.sources=[source];
await s.action('remove-source','s');if(calls.length||!s.sourcePage().includes('Earlier runs and saved versions keep their original files'))throw Error('Removal mutated before review or hid preservation contract');
await s.action('confirm-remove-source','other');if(calls.length)throw Error('Confirmation accepted a different source');
await s.action('confirm-remove-source','s');if(calls.length!==2||calls[0][0]!=='/sources/s/presentation'||calls[0][1].method!=='POST'||calls[0][1].body.expected_revision!==3||calls[0][1].body.expected_presentation_revision!==2||calls[0][1].body.action!=='archive')throw Error('Removal lost identity/CAS or deleted bytes');
if(calls.some(([path,options])=>path.includes('/media')||options?.method==='DELETE'))throw Error('Source removal deleted historical bytes');''')


def test_file_removal_creates_new_version_of_the_same_collection():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');const calls=[];
const source={id:'s',revision:2,name:'Collection',kind:'files',options:{separator:';'},items:[{media_ref:'media:first',filename:'one.csv'},{media_ref:'media:second',filename:'two.csv'}]};
const s=new ProcessScreen({isSessionLoss:()=>false,call:async(path,options)=>{calls.push([path,options]);return options?{...source,revision:3,kind:'file',artifact:source.items[0]}:{sources:[]};}},{route:()=> 'studio/sources',render:()=>{},owner:()=>1,owns:()=>true});s.sources=[source];const original=JSON.stringify(source);await s.action('remove-source-file','s:1');if(calls.length||s.sourceRemoval.file.filename!=='two.csv')throw Error('Removal review targeted the wrong attachment');await s.action('confirm-remove-source','s');const [path,{body}]=calls[0];
if(path!=='/sources'||body.id!=='s'||body.expected_revision!==2||body.kind!=='file'||body.media_ref!=='media:first'||body.options.separator!==';'||JSON.stringify(source)!==original)throw Error('Removal destroyed a collection or changed historical selection');''')


def test_preview_options_do_not_leak_between_sources_and_closed_previews_stay_closed():
    js(r'''const {ProcessScreen}=await import(ROOT_URI+'/processes.js');const pending=[],calls=[];
const s=new ProcessScreen({isSessionLoss:()=>false,call:async(path,options)=>{calls.push([path,options]);return await new Promise(resolve=>pending.push(resolve));}},{route:()=> 'studio/sources',render:()=>{},owner:()=>1,owns:()=>true});const first={id:'one',revision:1,options:{sheet:'One'}},second={id:'two',revision:2,options:{sheet:'Two'}};
const a=s.previewSavedSource(first,{reset:true}),b=s.previewSavedSource(second,{reset:true});pending[1]({kind:'text',text:'second'});await b;pending[0]({kind:'text',text:'first'});await a;if(s.preview.text!=='second'||s.previewSource.id!=='two'||calls[0][1].body.options.sheet!=='One'||calls[1][1].body.options.sheet!=='Two')throw Error('Late preview replaced newer selection');
const c=s.previewSavedSource(first,{reset:true});await s.action('close-preview');pending[2]({kind:'text',text:'closed'});await c;if(s.preview||s.previewSource||s.previewLoading)throw Error('Closed preview reopened after late response');''')
