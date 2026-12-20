/** Versioned declarative output views. No HTML, scripts or result URLs execute. */
import {escapeText as e} from './client.js';
import {answerView} from './answer-view.js';
import {t} from './studio-messages.js';
const r=k=>t('result.'+k),finite=v=>typeof v==='number'&&Number.isFinite(v),text=v=>typeof v==='string'?v.slice(0,32768):v===null?'—':typeof v==='object'?JSON.stringify(v).slice(0,4096):String(v??'');
const mediaRef=/^media:[a-f0-9]{64}\.[a-f0-9-]{36}$/;
const number=v=>finite(v)?new Intl.NumberFormat(undefined,{maximumSignificantDigits:8}).format(v):text(v);
// Axis precision is presentation only; data tables, downloads and hover values
// keep the existing full source values and formatting.
function axisNumbers(minimum,maximum){
 const magnitude=Math.max(Math.abs(minimum),Math.abs(maximum));
 const scientific=magnitude>=1e6||magnitude>0&&magnitude<0.001;
 let precision=scientific?3:2,format;
 do{
  format=new Intl.NumberFormat(undefined,scientific?{notation:'scientific',maximumSignificantDigits:precision}:{maximumFractionDigits:precision});
  if(minimum===maximum||format.format(minimum)!==format.format(maximum))break;
  precision++;
 }while(precision<=15);
 return value=>format.format(Object.is(value,-0)?0:value);
}
function categoryLines(value){
 const label=text(value),chars=Array.from(label),lines=[];
 for(let i=0;i<Math.min(chars.length,54);i+=18)lines.push(chars.slice(i,i+18).join(''));
 if(chars.length>54)lines[2]=lines[2].slice(0,-1)+'…';
 return lines.length?lines:[''];
}
const safeImage=a=>a&&['image/png','image/jpeg','image/webp','image/gif'].includes(a.media_type)&&a.bytes<=8*1024*1024&&a.width>0&&a.height>0&&a.width*a.height<=20000000;
function mediaPath(ref,mediaUrl){if(!mediaRef.test(ref||''))return '';const path=mediaUrl?mediaUrl(ref):'/personal/v1/media/'+encodeURIComponent(ref);return typeof path==='string'&&/^\/personal\/v1\/media\/[^\s<>]*$/.test(path)?path:'';}
function originalPath(entry){const path=entry.original_url;return typeof path==='string'&&/^\/personal\/v1\/process-runs\/[a-f0-9-]+\/outputs\/[^\s<>]*$/.test(path)?path:'';}
function table(value,{caption=r('table')}={}){
 const columns=(Array.isArray(value?.columns)?value.columns:[]).slice(0,24),rows=(Array.isArray(value?.rows)?value.rows:[]).slice(0,50);
 if(!columns.length)return `<p>${e(r('emptyTable'))}</p>`;
 return `<div class="local-table-scroll result-table" role="region" aria-label="${e(caption)}" tabindex="0"><table><caption>${e(caption)}</caption><thead><tr>${columns.map(c=>`<th scope="col">${e(c?.name||c?.label||c)}${c?.unit?` (${e(c.unit)})`:''}</th>`).join('')}</tr></thead><tbody>${rows.map(row=>`<tr>${columns.map((_,i)=>`<td>${e(text(row?.[i]))}</td>`).join('')}</tr>`).join('')}</tbody></table></div>${!rows.length?`<p>${e(r('emptyTable'))}</p>`:''}${(Array.isArray(value?.issues)?value.issues:[]).slice(0,12).map(issue=>`<p role="note">${e(issue?.message||issue?.code||'')}</p>`).join('')}${(value?.rows?.length||0)>50||(value?.columns?.length||0)>24?`<p role="note">${e(r('truncated'))}</p>`:''}`;
}
function chart(value,meta={},inline=false){
 const x=Array.isArray(value?.x)?value.x.slice(0,200):[],series=Array.isArray(value?.series)?value.series.slice(0,8):[];
 if(!x.length)return `<p>${e(r('emptyChart'))}</p>`;
 if(!['line','bar','scatter'].includes(value.kind)||series.some(s=>!s||!Array.isArray(s.values)||s.values.length!==x.length||s.values.some(v=>v!==null&&!finite(v)))||x.some(v=>typeof v!=='string'&&!finite(v)))return `<p>${e(r('unsupported'))}</p>`;
 const values=series.flatMap(s=>s.values.filter(finite));if(!values.length)return `<p>${e(r('emptyChart'))}</p>`;
 const minimum=Math.min(...values,value.kind==='bar'?0:Infinity),maximum=Math.max(...values,value.kind==='bar'?0:-Infinity),scale=Math.max(1,Math.abs(minimum),Math.abs(maximum)),lo=minimum/scale,range=maximum/scale-lo||1;
 const numeric=x.every(finite),xmin=numeric?Math.min(...x):0,xmax=numeric?Math.max(...x):x.length-1,xscale=Math.max(1,Math.abs(xmin),Math.abs(xmax));
 const tick=axisNumbers(minimum,maximum),yTicks=[tick(maximum),tick(minimum)],xTick=axisNumbers(xmin,xmax);
 const labels=numeric?x.map(v=>[xTick(v)]):x.map(categoryLines),labelWidth=Math.max(...labels.map(lines=>Math.max(...lines.map(line=>Array.from(line).length))*12));
 const left=Math.ceil(Math.max(64,...yTicks.map(label=>Array.from(label).length*7.2+34),labelWidth/2+12));
 const narrow=globalThis.matchMedia?.('(max-width: 600px)').matches;
 const size=narrow?Math.max(155,globalThis.innerWidth-left-(inline?118:104)):inline?455:480;
 const plotWidth=numeric?size:Math.max(size,(x.length-1)*(labelWidth+18)),right=Math.ceil(Math.max(36,labelWidth/2+12));
 const width=Math.ceil(left+plotWidth+right),extra=(Math.max(...labels.map(lines=>lines.length))-1)*16,height=280+extra;
 const px=(v,i)=>left+(numeric?(v/xscale-xmin/xscale)/(xmax/xscale-xmin/xscale||1):i/Math.max(1,x.length-1))*plotWidth,py=v=>214-(v/scale-lo)/range*176;
 const colors=['#3a9bce','#d98f35','#3ba37b','#ac78cc','#d4697d','#4d87ba','#a69a39','#8c7b69'];
 const point=(i,x,y,tip)=>i%2?`<rect x="${x-3}" y="${y-3}" width="6" height="6" fill="${colors[i]}"><title>${tip}</title></rect>`:`<circle cx="${x}" cy="${y}" r="3" fill="${colors[i]}"><title>${tip}</title></circle>`;
 const graphics=series.map((s,n)=>{
  if(value.kind==='bar')return s.values.map((v,i)=>v===null?'':`<rect x="${px(x[i],i)-Math.min(20,360/x.length)/2+n*Math.min(20,360/x.length)/Math.max(1,series.length)}" y="${Math.min(py(v),py(0))}" width="${Math.max(1,Math.min(20,360/x.length)/Math.max(1,series.length))}" height="${Math.abs(py(v)-py(0))}" fill="${colors[n]}"><title>${e(s.name)} · ${e(text(x[i]))}: ${e(number(v))}</title></rect>`).join('');
  if(value.kind==='scatter'||x.length===1)return s.values.map((v,i)=>v===null?'':`<circle cx="${px(x[i],i)}" cy="${py(v)}" r="3" fill="${colors[n]}"><title>${e(s.name)} · ${e(text(x[i]))}: ${e(number(v))}</title></circle>`).join('');
  let path='';s.values.forEach((v,i)=>{if(v===null){path+=' ';return;}path+=(i===0||s.values[i-1]===null?'M':'L')+px(x[i],i)+' '+py(v)+' ';});
  return `<path d="${path}" fill="none" stroke="${colors[n]}" stroke-width="2" stroke-dasharray="${['none','7 4','2 3','7 3 2 3'][n%4]}"><title>${e(s.name)}</title></path>`+(x.length<=18?s.values.map((v,i)=>v===null?'':point(n,px(x[i],i),py(v),e(s.name)+' · '+e(number(v)))).join(''):'');
 }).join('');
 const xLabel=meta.x_label||value.x_label||r('xAxis'),yLabel=meta.y_label||value.y_label||r('yAxis'),xu=meta.x_unit||value.x_unit,yu=meta.y_unit||meta.unit||value.y_unit;
 const rows=x.map((v,i)=>[v,...series.map(s=>s.values[i])]);
 const ticks=narrow?3:6;
 const indices=numeric?[...new Set(Array.from({length:Math.min(ticks,x.length)},(_,i)=>Math.round(i*(x.length-1)/Math.max(1,Math.min(ticks,x.length)-1))))]:x.map((_,i)=>i);
 const xTicks=indices.map(i=>`<text class="result-x-tick" x="${px(x[i],i)}" y="234" text-anchor="middle" fill="currentColor"><title>${e(text(x[i]))}</title>${labels[i].map((line,n)=>`<tspan x="${px(x[i],i)}" dy="${n?16:0}">${e(line)}</tspan>`).join('')}</text>`).join('');
 const xTitle=text(xLabel)+(xu?' ('+text(xu)+')':''),yTitle=text(yLabel)+(yu?' ('+text(yu)+')':'');
 const titleLength=(label,available)=>Array.from(label).length*12>available?` textLength="${available}" lengthAdjust="spacingAndGlyphs"`:'';
 return `<figure class="result-chart"><div class="result-chart-viewport" role="region" aria-label="${e(meta.title||r('chart'))}" tabindex="0"><svg width="${width}" height="${height}" viewBox="0 0 ${width} ${height}" role="img" aria-label="${e(meta.title||r('chart'))}" font-size="12"><title>${e(meta.title||r('chart'))}</title><path d="M${left} 28V214H${left+plotWidth+6}" fill="none" stroke="currentColor"/><text class="result-y-tick" x="${left-10}" y="42" text-anchor="end" fill="currentColor">${e(yTicks[0])}</text><text class="result-y-tick" x="${left-10}" y="214" text-anchor="end" fill="currentColor">${e(yTicks[1])}</text>${graphics}${xTicks}<text x="${left+plotWidth/2}" y="${258+extra}" text-anchor="middle" fill="currentColor"${titleLength(xTitle,plotWidth)}>${e(xTitle)}</text><text x="16" y="134" transform="rotate(-90 16 134)" text-anchor="middle" fill="currentColor"${titleLength(yTitle,180)}>${e(yTitle)}</text></svg></div><figcaption>${series.map((s,i)=>`<span class="result-series"><svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true">${point(i,6,6,e(s.name))}</svg> ${e(s.name)}</span>`).join(' · ')}</figcaption></figure><details><summary>${e(r('chartTable'))}</summary>${table({columns:[{name:xLabel,unit:xu},...series.map(s=>({name:s.name,unit:yu}))],rows},{caption:r('chartTable')})}</details>`;
}
function content(entry,{mediaUrl,inline=false,compactJSON=false,answerKey='process-result'}={}){
 const v=entry.preview||{},meta=entry.presentation||{};
 if(entry.version!==1)return `<p>${e(r('unsupported'))}</p><pre class="process-data">${e(JSON.stringify(v,null,2).slice(0,24576))}</pre>`;
 if(entry.type==='markdown'||entry.type==='text')return answerView(typeof v.text==='string'?v.text:'',{key:answerKey+':'+entry.id});
 if(entry.type==='table')return table(v,{caption:meta.title||entry.name});
 if(entry.type==='metrics')return `<dl class="result-metrics">${(Array.isArray(v.metrics)?v.metrics:[]).slice(0,24).map(m=>m&&finite(m.value)?`<div><dt>${e(m.label)}</dt><dd>${e(number(m.value))}${m.unit||meta.unit?` <span>${e(m.unit||meta.unit)}</span>`:''}</dd></div>`:'').join('')}</dl>`;
 if(entry.type==='chart')return chart(v,meta,inline);
 if(entry.type==='image'||entry.type==='audio'){
  const artifact=(entry.artifacts||[]).find(a=>a.media_ref===v.media_ref),path=mediaPath(v.media_ref,mediaUrl);
  const image=safeImage(artifact);
  if(v.inline&&path&&(entry.type==='image'?image:artifact?.media_type?.startsWith('audio/')))return entry.type==='image'?`<img class="result-media" src="${e(path)}" alt="${e(v.alt||entry.name)}" loading="lazy" decoding="async">`:`<audio class="result-media" controls preload="none" src="${e(path)}" aria-label="${e(entry.name)}"></audio>`;
  return `<p>${e(r('downloadPreview'))}</p>`;
 }
 if(entry.type==='files'||entry.type==='file'||entry.type==='opaque')return `<p>${e(r('filesReady'))}</p>`;
 const json=`<pre class="process-data" tabindex="0" aria-label="${e(r('json'))}">${e(JSON.stringify(v.value===undefined?v:v.value,null,2).slice(0,24576))}</pre>`;
 return compactJSON?`<details><summary>${e(r('json'))}</summary>${json}</details>`:json;
}
export function renderResults(manifest,options={}){
 if(!manifest)return `<p>${e(r('notReady'))}</p>`;
 if(manifest.version!==1)return `<section class="local-message"><p>${e(r('unsupportedVersion'))}</p>${(Array.isArray(manifest.entries)?manifest.entries:[]).slice(0,12).map(entry=>{const path=originalPath(entry);return path?`<a class="button secondary" href="${e(path)}" download>${e(entry.name)} · ${e(r('original'))}</a>`:'';}).join('')}</section>`;
 const entries=Array.isArray(manifest.entries)?manifest.entries.slice(0,12):[];
 return `<section class="result-grid" aria-label="${e(r('results'))}">${entries.map(entry=>{
  const links=(entry.artifacts||[]).slice(0,24).map(a=>{const path=mediaPath(a.media_ref,options.mediaUrl);return path?`<a class="button secondary" href="${e(path)}" download>${e(a.filename||entry.name)} · ${e(r('download'))}</a>`:'';}).join(''),original=originalPath(entry);
  const images=entry.type==='image'?'':(entry.artifacts||[]).filter(a=>safeImage(a)&&a.bytes<=2*1024*1024&&a.width*a.height<=2000000).slice(0,4).map(a=>{const path=mediaPath(a.media_ref,options.mediaUrl);return path?`<figure><img class="result-media" src="${e(path)}" alt="${e(a.filename||entry.name)}" loading="lazy" decoding="async"><figcaption>${e(a.filename||entry.name)}</figcaption></figure>`:'';}).join('');
  return `<article class="local-card process-result" id="${e(options.idPrefix||'result')}-${e(entry.id)}"><h3>${e(entry.presentation?.title||entry.name)}</h3>${entry.stale?`<p class="local-message" role="status">${e(r('stale'))}</p>`:''}${entry.availability&&entry.availability!=='ready'?`<p role="status">${e(r('unavailable'))}</p>`:''}${entry.message?`<p class="local-message">${e(entry.message)}</p>`:''}${content(entry,{...options,answerKey:'process-result:'+manifest.run_id+':'+(options.idPrefix||'current')})}${images?`<div class="result-file-previews">${images}</div>`:''}${entry.truncated?`<p role="note">${e(r('truncated'))}</p>`:''}<div class="local-actions">${links}${original?`<a class="button secondary" href="${e(original)}" download>${e(r('original'))}</a>`:''}${options.inline?'':`<button type="button" class="button secondary" data-process="ask-result" data-id="${e(encodeURIComponent(JSON.stringify({run:manifest.run_id,output:entry.id})))}">${e(r('ask'))}</button>`}</div><details><summary>${e(r('provenance'))}</summary><pre class="process-data">${e(JSON.stringify({provenance:entry.provenance,schema:entry.schema,version:entry.version},null,2).slice(0,24576))}</pre></details></article>`;
 }).join('')||`<p>${e(r('empty'))}</p>`}<nav class="local-actions" aria-label="${e(r('pages'))}">${!options.inline&&manifest.offset?`<button type="button" class="button secondary" data-process="presentation-prev">${e(r('previous'))}</button>`:''}${!options.inline&&manifest.has_more?`<button type="button" class="button secondary" data-process="presentation-next">${e(r('next'))}</button>`:''}</nav></section>`;
}
