from .test_chat_ui2 import js


def test_generic_result_renderer_escapes_data_and_uses_existing_markdown():
    js('''const {renderResults}=await import(ROOT_URI+'/result-renderer.js');
const base={version:1,run_id:'00000000-0000-7000-8000-000000000001',entries:[{id:'new',name:'<unsafe>',version:1,type:'markdown',preview:{text:'# Notes\\n<script>alert(1)</script>\\n**kept**'},artifacts:[],provenance:{},original_url:'/personal/v1/process-runs/00000000-0000-7000-8000-000000000001/outputs/new'}]};
const html=renderResults(base);if(html.includes('<script>')||!html.includes('&lt;script&gt;')||!html.includes('<strong>kept</strong>'))throw Error('Untrusted document gained markup authority');
if(!html.includes('download')||!html.includes('data-process="ask-result"')||!html.includes(encodeURIComponent(JSON.stringify({run:base.run_id,output:'new'}))))throw Error('Missing original or exact result context');''')


def test_chart_uses_declared_numbers_axes_units_and_accessible_table():
    js('''const {renderResults}=await import(ROOT_URI+'/result-renderer.js');
const html=renderResults({version:1,entries:[{id:'chart',name:'Measured',version:1,type:'chart',presentation:{y_unit:'kg'},preview:{kind:'line',x:[0,2,7],series:[{name:'Actual',values:[2,null,4]}],x_label:'Time index'},artifacts:[]}]});
for(const marker of ['viewBox="0 0 580 280"','role="img"','Time index','kg','<table>','tabindex="0"','Actual'])if(!html.includes(marker))throw Error('Missing chart alternative '+marker);
if(html.includes('NaN')||html.includes('Infinity'))throw Error('Invalid SVG geometry');
if(html.includes('style=')||!html.includes('fill="#3a9bce"')||!html.includes('stroke="#3a9bce"'))throw Error('Legend requires a CSP-blocked style or no longer matches its measured series');
const bad=renderResults({version:1,entries:[{id:'bad',name:'Bad',version:1,type:'chart',preview:{kind:'line',x:[0],series:[{name:'Injection',values:['<script>']} ]}}]});if(bad.includes('<svg'))throw Error('Text promoted to chart number');''')


def test_extreme_finite_chart_data_and_single_point_have_valid_geometry():
    js('''const {renderResults}=await import(ROOT_URI+'/result-renderer.js');
const render=v=>renderResults({version:1,entries:[{id:'edge',name:'Edge',version:1,type:'chart',preview:v}]});
let html=render({kind:'line',x:[-1e308,1e308],series:[{name:'Finite',values:[-1e308,1e308]}]});if(html.includes('NaN')||html.includes('Infinity'))throw Error('Finite values generated invalid coordinates');
html=render({kind:'line',x:[1],series:[{name:'Single',values:[2]}]});if(!html.includes('<circle cx="64" cy="214" r="3"'))throw Error('Single numeric point is invisible');''')


def test_media_urls_and_inline_types_are_verified_and_audio_is_not_preloaded():
    js('''const {renderResults}=await import(ROOT_URI+'/result-renderer.js');const ref='media:'+'a'.repeat(64)+'.00000000-0000-7000-8000-000000000001';
let html=renderResults({version:1,entries:[{id:'audio',name:'Recording',version:1,type:'audio',preview:{inline:true,media_ref:ref},artifacts:[{media_ref:ref,media_type:'audio/wav',bytes:4000,filename:'sound.wav'}]}]});
if(!html.includes('<audio')||!html.includes('preload="none"'))throw Error('Audio downloaded automatically');
html=renderResults({version:1,entries:[{id:'image',name:'Unsafe',version:1,type:'image',preview:{inline:true,media_ref:ref},artifacts:[{media_ref:ref,media_type:'text/html',bytes:9,filename:'<img onerror=x>'}],original_url:'javascript:alert(1)'}]},{mediaUrl:()=> 'javascript:alert(1)'});
if(html.includes('src=')||html.includes('href="javascript:')||html.includes('<img onerror'))throw Error('Result supplied browser authority');''')


def test_unknown_versions_keep_original_downloads_and_preview_states_are_visible():
    js('''const {renderResults}=await import(ROOT_URI+'/result-renderer.js');const original='/personal/v1/process-runs/00000000-0000-7000-8000-000000000001/outputs/value';
let html=renderResults({version:9,entries:[{name:'Original',original_url:original}]});if(!html.includes(original)||html.includes('<svg'))throw Error('Unknown version lost safe original');
html=renderResults({version:1,offset:12,has_more:true,entries:[{id:'rows',name:'Rows',version:1,type:'table',stale:true,truncated:true,preview:{columns:[{name:'Long <header>'}],rows:[['<img onerror=x>']]}}]});
if(!html.includes('&lt;img onerror=x&gt;')||html.includes('<img onerror')||!html.includes('role="status"')||!html.includes('role="note"')||!html.includes('presentation-next')||!html.includes('presentation-prev'))throw Error('Missing bounded historical table semantics');''')


def test_declared_units_and_source_preview_issues_remain_visible():
    js('''const {renderResults}=await import(ROOT_URI+'/result-renderer.js');
const html=renderResults({version:1,entries:[{id:'metrics',name:'Metrics',version:1,type:'metrics',presentation:{unit:'kg'},preview:{metrics:[{label:'Weight',value:4}]}},{id:'table',name:'Cached',version:1,type:'table',preview:{columns:[{name:'x'}],rows:[[42]],issues:[{code:'formulas_not_executed',message:'Formula cached values only <safe>'}]}}]});
if(!html.includes('kg')||!html.includes('Formula cached values only &lt;safe&gt;'))throw Error('Declared units or preview conditions lost');''')


def test_chart_ticks_are_compact_all_categories_are_shown_and_exact_data_is_unchanged():
    js(r'''import assert from 'node:assert/strict';const {renderResults}=await import(ROOT_URI+'/result-renderer.js');
const v={kind:'bar',x:['WEB','','APP'],series:[{name:'Observed',values:[0.401032485999,0.414833215881,0.484816130482]}]},manifest={version:1,run_id:'r',entries:[{id:'chart',version:1,type:'chart',name:'Measured',presentation:{y_label:'Observed rate'},preview:v}]},before=JSON.stringify(manifest),html=renderResults(manifest),svg=html.match(/<svg\b[^>]*viewBox="[^"]+"[^>]*>[\s\S]*?<\/svg>/)[0];
assert.equal(JSON.stringify(manifest),before);const compact=new Intl.NumberFormat(undefined,{maximumFractionDigits:2}).format(v.series[0].values[2]),original=new Intl.NumberFormat(undefined,{maximumSignificantDigits:8}).format(v.series[0].values[2]),ticks=[...svg.matchAll(/<text class="result-y-tick"[^>]*>([^<]*)<\/text>/g)].map(m=>m[1]);assert.ok(ticks.includes(compact));assert.ok(!ticks.includes(original));assert.ok(svg.includes('<title>Observed · APP: '+original+'</title>'));
const labels=[...svg.matchAll(/<text class="result-x-tick"[^>]*>([\s\S]*?)<\/text>/g)].map(m=>m[1]);assert.equal(labels.length,3);assert.match(labels[0],/WEB/);assert.match(labels[2],/APP/);assert.doesNotMatch(labels[1],/Unknown|Missing|Other|Unspecified/);
for(const raw of v.series[0].values)assert.ok(html.includes('<td>'+raw+'</td>'),'Raw table value changed '+raw);assert.match(html,/class="result-chart-viewport"[^>]*role="region"[^>]*tabindex="0"/);''')


def test_long_chart_categories_have_bounded_readable_layout_and_small_ranges_keep_distinct_ticks():
    js(r'''import assert from 'node:assert/strict';const {renderResults}=await import(ROOT_URI+'/result-renderer.js');
const draw=v=>renderResults({version:1,entries:[{id:'chart',version:1,type:'chart',name:'Measured',preview:v}]});
let html=draw({kind:'bar',x:Array.from({length:20},(_,i)=>'Category '+i+' with a longer descriptive title'),series:[{name:'Actual',values:Array.from({length:20},(_,i)=>i+1)}]}),svg=html.match(/<svg\b[^>]*viewBox="[^"]+"[^>]*>[\s\S]*?<\/svg>/)[0],box=svg.match(/viewBox="0 0 (\d+) (\d+)"/);assert.ok(Number(box[1])>580);assert.equal((svg.match(/class="result-x-tick"/g)||[]).length,20);assert.ok(Number(box[2])>280);assert.doesNotMatch(svg,/NaN|Infinity/);
for(const values of [[0.0000000048123,0.0000000048128],[1000000000000,1000000000004],[-1e308,1e308]]){html=draw({kind:'line',x:[0,1],series:[{name:'Measured',values}]});svg=html.match(/<svg\b[^>]*viewBox="[^"]+"[^>]*>[\s\S]*?<\/svg>/)[0];const ticks=[...svg.matchAll(/<text class="result-y-tick"[^>]*>([^<]*)<\/text>/g)].map(m=>m[1]);assert.equal(ticks.length,2);assert.notEqual(ticks[0],ticks[1],'A small range collapsed into identical tick labels');assert.doesNotMatch(svg,/NaN|Infinity/);}
''')


def test_narrow_results_show_numeric_endpoints_and_units_without_scrolling():
    js(r'''import assert from 'node:assert/strict';
globalThis.matchMedia=()=>({matches:true});
globalThis.innerWidth=375;
const {renderResults}=await import(ROOT_URI+'/result-renderer.js');
const html=renderResults({version:1,entries:[{id:'chart',version:1,type:'chart',name:'Rates',
 presentation:{x_label:'Threshold',y_unit:'%'},preview:{kind:'line',x:[30,50,70],
 series:[{name:'Rates',values:[3.873,null,12.892]}]}}]});
const width=Number(html.match(/viewBox="0 0 (\d+) 280"/)[1]);
assert.ok(width<=317 && width>200);
assert.ok(html.includes('Threshold')&&html.includes('(%)')&&html.includes('<td>—</td>'));
assert.equal((html.match(/class="result-x-tick"/g)||[]).length,3);
assert.doesNotMatch(html,/stroke-dasharray=[^>]*><title>Rates<\/title><\/path><line/);
assert.match(html,/<path d="M[^L"]+M[^L"]+" fill="none" stroke="#3a9bce"/);''')
