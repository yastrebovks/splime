import {ui as interfaceText} from './ui-copy.js';
import {answerView} from './answer-view.js';
import {readablePassages} from './task-transcript.js';
import {escapeText as e} from './client.js';
const stamp=n=>String(Math.floor(n/60)).padStart(2,'0')+':'+String(Math.floor(n)%60).padStart(2,'0');

export function speakerTimeline(result,page=0,{key='speaker-timeline'}={}){
 const turns=result.turns||[],speakers=result.speakers||[],limit=100,offset=Math.max(0,Math.min(Math.floor(page),Math.max(0,Math.ceil(turns.length/limit)-1)))*limit,shown=turns.slice(offset,offset+limit);
 const start=shown[0]?.start||0,end=shown.length?Math.max(...shown.map(t=>t.end)):result.duration_s||1,span=Math.max(1,end-start);
 const label=id=>speakers.find(s=>s.id===id)?.label||id;
 return (typeof result.text==='string'?answerView(result.text,{key:key+':page:'+page+':answer'}):turns.some(t=>typeof t.text==='string')?answerView(turns.map(t=>t.text||'').join('\n'),{key:key+':page:'+page+':answer'}):'')+`<section aria-label="${interfaceText("Speaker timeline")}"><h3>${speakers.length} speaker${speakers.length===1?'':'s'} · ${stamp(result.duration_s||0)}</h3><p>${stamp(start)}–${stamp(end)} · Turns ${turns.length?offset+1:0}–${offset+shown.length} of ${turns.length}. Choose a turn to play from its start.</p><div class="task-speaker-overview" aria-hidden="true">${speakers.map((s,i)=>`<div class="task-speaker-channel"><span>${e(s.label||s.id)}</span><div class="task-speaker-track">${shown.filter(t=>t.speaker===s.id).map(t=>`<span class="task-speaker-turn tone-${i%4}" data-timeline-left="${((t.start-start)/span*100).toFixed(3)}" data-timeline-width="${((t.end-t.start)/span*100).toFixed(3)}"></span>`).join('')}</div></div>`).join('')}</div><ol class="task-speaker-list" start="${offset+1}">${shown.map(t=>`<li><button class="button secondary" data-tm="seek" data-id="${t.start}" aria-label="Play ${e(label(t.speaker))} from ${stamp(t.start)}">${stamp(t.start)}–${stamp(t.end)} · ${e(label(t.speaker))}</button></li>`).join('')}</ol>${turns.length>limit?`<div class="local-actions"><button class="button secondary" data-tm="timeline-page" data-id="${offset/limit-1}" ${offset===0?'disabled':''}>${interfaceText("Earlier turns")}</button><button class="button secondary" data-tm="timeline-page" data-id="${offset/limit+1}" ${offset+limit>=turns.length?'disabled':''}>${interfaceText("Later turns")}</button></div>`:''}</section>`;
}

export function readableResult(value,{key='function:result'}={}){
 if(typeof value==='string')return answerView(value,{key});
 const ref=v=>typeof v==='string'&&/^media:[a-f0-9]{64}(?:\.[a-f0-9-]{36})?$/.test(v),url=v=>'/personal/v1/media/'+encodeURIComponent(v),advanced=()=>`<details><summary>${interfaceText("Advanced · JSON result")}</summary><pre class="local-text">${e(JSON.stringify(value,null,2))}</pre></details>`;
 if(ref(value?.audio)&&Number.isFinite(value?.duration_s))return `<section aria-label="${interfaceText("Generated speech")}"><audio controls preload="metadata" src="${e(url(value.audio))}"></audio><p>${value.duration_s.toFixed(1)} seconds · <a href="${e(url(value.audio))}" download="speech.wav">${interfaceText("Download WAV")}</a></p></section>`+advanced();
 const images=(Array.isArray(value?.images)?value.images:value?.image||value?.mask?[value]:[]).slice(0,16).flatMap((item,i)=>ref(item?.media)?[{label:'Image '+(i+1),ref:item.media}]:['image','mask'].filter(k=>ref(item?.[k]?.media)).map(k=>({label:(k==='image'?'Image ':'Mask ')+(i+1),ref:item[k].media})));
 if(images.length)return `<section class="task-result-media" aria-label="${interfaceText("Generated images")}">${images.map(image=>`<figure><img loading="lazy" src="${e(url(image.ref))}" alt="${e(image.label)}"><figcaption>${e(image.label)} · <a href="${e(url(image.ref))}" download="${e(image.label.replace(' ','-'))}.png">${interfaceText("Download PNG")}</a></figcaption></figure>`).join('')}</section>`+advanced();
 if(value?.notes&&typeof value.notes==='object'){
  const notes=value.notes,list=(name,items,prose=true)=>`<h3>${name}</h3>${Array.isArray(items)&&items.length?`<ul>${items.map((item,i)=>`<li>${prose&&typeof item==='string'?answerView(item,{key:key+':'+name+':'+i}):e(typeof item==='string'?item:JSON.stringify(item))}</li>`).join('')}</ul>`:`<p>${interfaceText("No items extracted. Review the transcript for details that may need adding.")}</p>`}`;
  const speakers=value.speakers||[],transcript=value.transcript;
  return `<section aria-label="${interfaceText("Meeting notes")}">${value.notes_language?`<p>Notes language: ${value.notes_language==='ru'?'Russian':'English'}</p>`:''}${(value.notes_warnings||[]).map(warning=>`<p role="status">${e(warning)}</p>`).join('')}<h3>${interfaceText("Summary")}</h3>${answerView(notes.summary||'No summary returned.',{key:key+':summary'})}${list('Decisions',notes.decisions)}${list('Action items',notes.actions)}${speakers.length?list('Speakers',speakers.map(s=>s.label||s.id),false):''}${value.notes_evidence?.length?`<details><summary>Sources for notes · ${value.notes_evidence.length}</summary>${value.notes_evidence.map(f=>`<p><strong>${e(f.text)}</strong><br>Source ${e(f.source_id)} · ${stamp(f.start)}–${stamp(f.end)}: «${e(f.quote)}»</p>`).join('')}</details>`:''}${transcript?.segments?`<details><summary>Transcript · ${readablePassages(transcript).length} passages · ${transcript.segments.length} timed segments</summary>${answerView(typeof transcript.text==='string'?transcript.text:readablePassages(transcript).map(s=>s.text).join('\n'),{key:key+':transcript'})}</details>`:''}</section><details><summary>${interfaceText("Advanced · JSON result")}</summary><pre class="local-text">${e(JSON.stringify(value,null,2))}</pre></details>`;
 }
 const answer=answerView(value,{key});
 if(answer)return answer+advanced();
 return `<details open><summary>${interfaceText("Structured result")}</summary><pre class="local-text">${e(JSON.stringify(value,null,2))}</pre></details>`;
}

/** Geometry is assigned by the trusted module through CSSOM, under style-src self. */
export function applyResultGeometry(root=document){
 const percent=value=>Math.max(0,Math.min(100,Number(value)));
 for(const node of root.querySelectorAll('[data-timeline-left]')){const left=percent(node.dataset.timelineLeft),width=percent(node.dataset.timelineWidth);if(Number.isFinite(left)&&Number.isFinite(width)){node.style.left=left+'%';node.style.width=Math.min(width,100-left)+'%';}}
 for(const node of root.querySelectorAll('[data-compare-position]')){const position=percent(node.dataset.comparePosition);if(Number.isFinite(position))node.style.clipPath='inset(0 0 0 '+position+'%)';}
}
