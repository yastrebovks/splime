from .test_chat_ui2 import js


def test_attachment_delivery_never_claims_dispatch_or_image_understanding_from_preparation():
    js(r'''const {fileDelivery}=await import(ROOT_URI+'/chat-file-status.js');
const file={filename:'<scan>.pdf',delivery:'extracted_text',media_type:'application/pdf',preparation:{pages:3,ocr_pages:[2,3]},warnings:[]};
let html=fileDelivery({attachment_delivery:[file],native_dispatch_started:false});
if(!html.includes('prepared for this response')||!html.includes('OCR may contain mistakes')||!html.includes('&lt;scan&gt;.pdf')||!html.includes('3 page(s)')||html.includes('Image sent'))throw Error('Preparation misrepresented file delivery');
html=fileDelivery({attachment_delivery:[file],native_dispatch_started:true});if(!html.includes('model request'))throw Error('Dispatch state not shown');
html=fileDelivery({attachment_delivery:[{filename:'x.bin',delivery:'metadata_only',warnings:[]}]});if(!html.includes('chat-service-warning')||!html.includes('contents could not be read')||!html.includes('<details class="chat-file-delivery" open'))throw Error('Unreadable content hidden');
if(fileDelivery({})!=='')throw Error('Legacy history changed');''')


def test_vision_discovery_is_local_by_default_and_remote_only_after_explicit_action():
    js(r'''const {ModelImportScreen}=await import(ROOT_URI+'/model-import.js');
const calls=[],suggestion={id:'choice',title:'Matching component',license:'Apache-2.0',new_bytes:0,reused_bytes:899,evidence:['Exact verified weights'],available_profile_id:'installed-vision',preview_input:{existing_profile_id:'base',vision_recommendation_id:'choice'}};
const client={call:async(path,options)=>{calls.push([path,options]);return {recommendations:[suggestion],selected_recommendation_id:'choice',source_hint:{source:'author/repo',revision:'a'.repeat(40)}};}},hooks={owner:()=>1,owns:()=>true,render:()=>{}};
const screen=new ModelImportScreen(client,hooks);screen.visionSource={id:'base',name:'Base'};screen.draft.kind='vision';await screen.discoverVision();
if(calls.length!==1||calls[0][1].method||!calls[0][0].endsWith('?existing_profile_id=base'))throw Error('Local scan used network source');
let html=screen.visionFields();if(!html.includes('Open installed vision model')||!html.includes('data-id="installed-vision"')||!html.includes('Choose a component file manually')||html.includes('download automatically'))throw Error('Existing matching model not offered natively');
await screen.discoverVision(true);if(calls[1][1].body.source!=='author/repo'||calls[1][1].body.revision!=='a'.repeat(40))throw Error('Explicit repository check lost pinned source');''')


def test_vision_review_uses_exact_recommendation_and_stale_response_does_not_cross_sources():
    js(r'''const {ModelImportScreen}=await import(ROOT_URI+'/model-import.js');globalThis.sessionStorage={setItem:()=>{}};
const calls=[],hooks={owner:()=>1,owns:()=>true,render:()=>{}},client={isSessionLoss:()=>false,call:async(path,options)=>{calls.push([path,options]);return {id:'review',files:[{filename:'component.gguf'}],license:'Apache-2.0'};}};
const screen=new ModelImportScreen(client,hooks);screen.visionSource={id:'base',name:'Base'};screen.draft.kind='vision';screen.visionChoice='chosen';screen.visionRecommendations={recommendations:[{id:'chosen',preview_input:{existing_profile_id:'base',vision_recommendation_id:'chosen'}}]};await screen.preview();
if(calls.length!==1||calls[0][0]!=='/local-ai/imports/preview'||JSON.stringify(calls[0][1].body)!==JSON.stringify({existing_profile_id:'base',vision_recommendation_id:'chosen'})||!screen.review)throw Error('Review guessed file path or skipped pinned recommendation');
let resolve;client.call=()=>new Promise(r=>resolve=r);screen.busy=false;const pending=screen.discoverVision();screen.reset();resolve({recommendations:[{id:'stale'}]});await pending;if(screen.visionRecommendations)throw Error('Stale discovery crossed source boundary');''')


def test_image_ocr_receipt_offers_explicit_vision_setup_with_chat_context():
    js(r'''const {fileDelivery}=await import(ROOT_URI+'/chat-file-status.js');const {selectorContext}=await import(ROOT_URI+'/model-selector.js');
const html=fileDelivery({attachment_delivery:[{filename:'scan.png',media_type:'image/png',delivery:'extracted_text',preparation:{ocr_pages:[1]},warnings:[]}]},{id:'exact-chat',model:'exact-model',backend:'local'});
if(!html.includes('Text recognition · 1 image')||!html.includes('It can analyze that text, but cannot see their objects, colors or scenes.')||!html.includes('Enable image understanding'))throw Error('OCR substituted image understanding without explanation');
const raw=html.match(/href="([^"]+)"/)[1].replaceAll('&amp;','&'),params=new URLSearchParams(raw.split('?')[1]),context=selectorContext(params);
if(params.get('add')!=='vision'||context.consumer!=='chat'||context.model!=='exact-model'||context.returnTo!=='chat/exact-chat')throw Error('Setup link lost exact chat/model context');''')


def test_repository_typing_keeps_focus_and_drops_inapplicable_pinned_revision():
    js(r'''const {ModelImportScreen}=await import(ROOT_URI+'/model-import.js');let rendered=0;const screen=new ModelImportScreen({}, {render:()=>rendered++});screen.visionRevision='a'.repeat(40);
if(!screen.input({dataset:{visionField:'visionRepository'},value:'other/repository'})||rendered||screen.visionRevision||screen.visionRepository!=='other/repository')throw Error('Typing rebuilt the form or reused a different repository commit');
screen.input({dataset:{visionField:'visionChoice'},value:'exact'});if(rendered!==1||screen.visionChoice!=='exact')throw Error('Choice did not update the review');''')
