"""File receipts explain text recognition without pretending to see pictures."""
from .test_chat_ui2 import js


def test_image_text_receipt_names_each_processed_file_and_explicit_empty_result():
    js(r'''const {fileDelivery}=await import(ROOT_URI+'/chat-file-status.js');
const image=(filename,n)=>({filename,media_type:'image/png',delivery:'extracted_text',original_included:false,preparation:{ocr_pages:[1],recognized_text_characters:n},warnings:[]});
const html=fileDelivery({attachment_delivery:[image('teapot.png',0),image('table.png',143)]},{id:'exact-chat',model:'text-model',backend:'local'});
const summary=html.slice(0,html.indexOf('</summary>'));const expanded=html.slice(html.indexOf('<div class="chat-service-details-content">'));const visible=expanded.slice(0,expanded.indexOf('<details class="chat-file-delivery"'));if(!summary.includes('Text recognition')||/<details[^>]*chat-service-disclosure[^>]* open/.test(html))throw Error('Completed file preparation must use a closed, labelled disclosure');
if(!visible.includes('Text recognition · 2 images')||!visible.includes('teapot.png')||!visible.includes('table.png')||!visible.includes('No text found')||!visible.includes('Text recognized'))throw Error('Image count, filenames or empty OCR outcome are hidden');
if(!visible.includes('recognized words')||!visible.includes('objects, colors or scenes')||!html.includes('chat-service-warning'))throw Error('Empty OCR is confused with visual understanding');
if(html.includes('model received'))throw Error('Prepared text was incorrectly described as dispatched');''')


def test_dispatched_receipt_separates_analysis_of_recognized_text_from_seeing_originals():
    js(r'''const {fileDelivery}=await import(ROOT_URI+'/chat-file-status.js');
const html=fileDelivery({native_dispatch_started:true,attachment_delivery:[{filename:'table.png',media_type:'image/png',delivery:'extracted_text',original_included:false,preparation:{ocr_pages:[1],recognized_text_characters:72},warnings:[]}]});
if(!html.includes('The model received only recognized words and file details')||!html.includes('It can analyze that text')||!html.includes('cannot see their objects, colors or scenes')||html.includes('Original image included')||html.includes('prepared for this response'))throw Error('OCR was represented as a visual input or undispatched preparation');''')


def test_old_receipts_do_not_invent_empty_ocr_results_or_scan_other_turns():
    js(r'''const {fileDelivery}=await import(ROOT_URI+'/chat-file-status.js');
const file={filename:'current.png',media_type:'image/png',delivery:'extracted_text',preparation:{ocr_pages:[1]},warnings:[]};
const html=fileDelivery({attachment_delivery:[file]},{id:'chat',model:'text',backend:'local',messages:[{attachment_delivery:[{...file,filename:'previous.png'}]}]});
if(!html.includes('Text recognition · 1 image')||!html.includes('Processed with text recognition')||html.includes('No text found')||html.includes('previous.png')||html.includes('2 images')||html.includes('chat-service-warning'))throw Error('An old receipt inferred an empty result or combined different turns');''')


def test_native_images_and_opaque_files_are_not_misreported_as_recognized_text():
    js(r'''const {fileDelivery}=await import(ROOT_URI+'/chat-file-status.js');
const native={filename:'photo.png',media_type:'image/png',delivery:'original_image',original_included:true,warnings:[]};
let html=fileDelivery({native_dispatch_started:true,attachment_delivery:[native]},{id:'c',model:'vision',backend:'local'});
if(!html.includes('Original image included')||html.includes('Text recognition ·')||html.includes('Enable image understanding'))throw Error('Native vision was mistaken for OCR');
html=fileDelivery({attachment_delivery:[{filename:'unread.png',media_type:'image/png',delivery:'metadata_only',warnings:[]}]},{id:'c',model:'text',backend:'local'});
if(!html.includes('chat-service-warning')||!html.includes('Some file contents could not be read')||html.includes('Text recognition ·')||html.includes('No text found'))throw Error('An unread file was mistaken for an empty OCR result');''')


def test_image_receipts_keep_escaped_filenames_and_offer_review_with_exact_chat_context():
    js(r'''const {fileDelivery}=await import(ROOT_URI+'/chat-file-status.js');
const image={filename:'<img src=x onerror=alert(1)>.png',media_type:'image/png',delivery:'extracted_text',original_included:false,preparation:{ocr_pages:[1],recognized_text_characters:0},warnings:[]};
const conversation={id:'exact-chat',model:'exact-model',backend:'local'};
const html=fileDelivery({attachment_delivery:[image]},conversation);
if(html.includes('<img ')||!html.includes('&lt;img src=x onerror=alert(1)&gt;.png')||!html.includes('class="button secondary chat-file-vision-link"')||!html.includes('Opens model setup.')||!html.includes('in a new chat'))throw Error('Unsafe filename, unstyled link or automatic model-switch promise');
const raw=html.match(/href="([^"]+)"/)[1].replaceAll('&amp;','&'),p=new URLSearchParams(raw.split('?')[1]);
if(p.get('model')!=='exact-model'||p.get('return')!=='chat/exact-chat'||p.get('add')!=='vision')throw Error('Vision review lost the exact context');
if(fileDelivery({attachment_delivery:[image]},{...conversation,backend:'remote'}).includes('Enable image understanding')||fileDelivery({attachment_delivery:[image]},{...conversation,id:''}).includes('Enable image understanding'))throw Error('Review link has an invalid local chat target');''')


def test_mixed_native_and_text_images_only_count_the_text_prepared_subset():
    js(r'''const {fileDelivery}=await import(ROOT_URI+'/chat-file-status.js');
const html=fileDelivery({native_dispatch_started:true,attachment_delivery:[{filename:'native.png',media_type:'image/png',delivery:'original_image',original_included:true},{filename:'table.png',media_type:'image/png',delivery:'extracted_text',original_included:false,preparation:{recognized_text_characters:12,ocr_pages:[1]}}]});
const summary=html.slice(0,html.indexOf('</summary>'));const expanded=html.slice(html.indexOf('<div class="chat-service-details-content">'));const visible=expanded.slice(0,expanded.indexOf('<details class="chat-file-delivery"'));if(!summary.includes('Text recognition')||/<details[^>]*chat-service-disclosure[^>]* open/.test(html))throw Error('Completed file preparation must use a closed, labelled disclosure');
if(!visible.includes('Text recognition · 1 image')||!visible.includes('table.png')||visible.includes('native.png')||!visible.includes('images listed below')||!html.includes('Original image included'))throw Error('OCR notice incorrectly includes an original image sent natively');''')
