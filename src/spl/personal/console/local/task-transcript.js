import {ui as interfaceText} from './ui-copy.js';
import {escapeText as e} from './client.js';
import {answerView} from './answer-view.js';

const stamp=n=>String(Math.floor(n/60)).padStart(2,'0')+':'+String(Math.floor(n)%60).padStart(2,'0');
const seek=(time,label)=>`<button class="button secondary" data-tm="seek" data-id="${time}">${e(label)}</button>`;
export const VISION_PROMPTS={describe:'Describe this image.',alt:'Write concise, accessible alt text for this image.',table:'Extract the visible table as Markdown. Preserve empty cells and do not invent values.',chart:'Explain the chart, including its axes, units, main trend and visible uncertainties.'};

export function readingControls(task,options,settings={}){
 if(task==='asr.transcribe')return `<label>${interfaceText("Timestamps")}<select aria-label="${interfaceText("Timestamps")}" data-tm-option="timestamps">${['segment','word'].map(v=>`<option value="${v}" ${options.timestamps===v?'selected':''}>${v==='word'?'Words':'Segments'}</option>`).join('')}</select></label>${!settings.chunk_seconds?`<label><input type="checkbox" data-tm-option="vad" ${options.vad!==false?'checked':''}>${interfaceText("Detect speech with VAD")}</label><label>${interfaceText("Glossary (one phrase per line)")}<textarea data-tm-option="glossary" maxlength="8255" rows="3">${e(options.glossary||'')}</textarea></label>`:`<p>${interfaceText("This model uses pause-separated speech chunks and word timing. Glossary and optional VAD controls are available with Whisper.")}</p>${options.glossary?.trim()||options.vad===false?`<button class="button secondary" data-tm="reading-reset">${interfaceText("Use this profile’s speech settings")}</button>`:''}`}${options.diarize?`<label>${interfaceText("Number of speakers (optional)")}<input data-tm-option="speakers" inputmode="numeric" value="${e(options.speakers)}" placeholder="${interfaceText("Detect automatically")}"></label>`:''}`;
 if(task==='ocr.document')return `<label>${interfaceText("Output format")}<select aria-label="${interfaceText("Output format")}" data-tm-option="ocrOutput">${[['markdown','Markdown'],['text','Text'],['blocks','Blocks (reading order)']].map(([value,label])=>`<option value="${value}" ${options.ocrOutput===value?'selected':''}>${label}</option>`).join('')}</select></label><p>${settings.layout_boxes?'Word boxes refer to rendered page pixels.':'Paragraph blocks preserve reading order. This model does not provide verified layout boxes.'}</p>`;
 if(task==='vision.describe')return `<div class="local-actions" aria-label="${interfaceText("Question shortcuts")}">${[['describe','Describe'],['alt','Alt text'],['table','Extract table'],['chart','Explain chart']].map(([value,label])=>`<button class="button secondary" data-tm="vision-prompt" data-id="${value}">${label}</button>`).join('')}</div><details><summary>${interfaceText("Structured output")}</summary><label>${interfaceText("JSON object schema")}<textarea data-tm-option="schema" maxlength="16384" rows="5" placeholder='{"type":"object","properties":{"caption":{"type":"string"}},"required":["caption"],"additionalProperties":false}'>${e(options.schema||'')}</textarea></label><p>${interfaceText("Leave empty for text. Use a bounded object schema with local references.")}</p></details>`;
 return '';
}

export function readingError(task,options,settings={}){
 if((task==='audio.diarize'||task==='asr.transcribe'&&options.diarize)&&options.speakers!==''&&(!Number.isInteger(Number(options.speakers))||Number(options.speakers)<1||Number(options.speakers)>20))return 'Choose 1–20 speakers, or leave empty for automatic clustering.';
 if(task==='asr.transcribe'&&settings.chunk_seconds&&(options.glossary?.trim()||options.vad===false))return 'Clear the glossary and use this profile’s speech settings, or choose Whisper.';
 if(task==='asr.transcribe'&&!settings.chunk_seconds){const glossary=(options.glossary||'').split('\n').map(s=>s.trim()).filter(Boolean);if(glossary.length>64||glossary.some(s=>s.length>128))return 'Glossary: use up to 64 phrases, each up to 128 characters.';}
 if(task==='vision.describe'&&options.schema?.trim()){
  try{const schema=JSON.parse(options.schema);if(!schema||typeof schema!=='object'||Array.isArray(schema)||schema.type!=='object')return 'Structured output: enter a JSON object schema with type "object".';}
  catch{return 'Structured output: enter valid JSON or clear the schema.';}
 }
 return '';
}

export function readablePassages(result){
 let all=(result.segments||[]).filter(s=>s.text?.trim());
 if(all.length&&all.every(s=>!s.words?.length||s.words.length===1&&s.text.trim()===s.words[0].text.trim())){const groups=[];for(const segment of all){const words=(segment.words?.length?segment.words:[segment]).filter(w=>w.text?.trim());for(const word of words){let g=groups.at(-1);if(!g||segment.speaker!==g.speaker||word.start-g.end>1.2||g.end-g.start>12||/[.!?][”"»]?$/.test(g.text.trim())){g={start:word.start,end:word.end,text:'',speaker:segment.speaker,words:[]};groups.push(g);}g.words.push(word);g.text+=(g.text?' ':'')+word.text.trim();g.end=word.end;}}all=groups;}
 return all;
}

export function transcriptView(result,query='',page=0,wordTiming=false,{key='transcript'}={}){
 const all=wordTiming?readablePassages(result):(result.segments||[]).filter(s=>s.text?.trim());
 const needle=query.trim().toLocaleLowerCase(),rows=all.filter(s=>!needle||s.text.toLocaleLowerCase().includes(needle)),pages=Math.max(1,Math.ceil(rows.length/100)),index=Math.min(Math.max(0,page),pages-1),shown=rows.slice(index*100,(index+1)*100);
 const label=s=>result.speakers?.find(p=>p.id===s.speaker)?.label||s.speaker||'';
 const wordUnits=shown.length&&shown.every(s=>s.words?.length===1&&s.text.trim()===s.words[0].text.trim()&&!/\s/.test(s.text.trim()));
 const prose=!needle&&index===0&&shown.length===all.length&&typeof result.text==='string'?result.text:shown.map(s=>s.text).join(wordUnits?' ':'\n');
 const timing=shown.map(s=>`<p>${seek(s.start,stamp(s.start))} ${label(s)?`<strong>${e(label(s))}</strong> `:''}${wordTiming&&s.words?.length?s.words.map(w=>`<button class="task-word" data-tm="seek" data-id="${w.start}" aria-label="Seek to ${stamp(w.start)}: ${e(w.text)}">${e(w.text)}</button>`).join(' '):e(s.text)}</p>`).join('');
 return `<label>${interfaceText("Search transcript")}<input type="search" id="studio-transcript-query" value="${e(query)}" maxlength="256"></label><p>${rows.length} of ${all.length} ${wordTiming?'readable passages':'segments'}</p><div class="task-result-text" tabindex="0">${shown.length?answerView(prose,{key:key+':page:'+index})+`<details class="task-transcript-timing" ${result.speakers?.length?'open':''}><summary>${interfaceText("Timing and speakers")}</summary>`+timing+'</details>':`<p>${interfaceText("No matching segments.")}</p>`}</div>${pages>1?`<div class="local-actions"><button class="button secondary" data-tm="transcript-page" data-id="${index-1}" ${index===0?'disabled':''}>${interfaceText("Previous segments")}</button><span>Page ${index+1} of ${pages}</span><button class="button secondary" data-tm="transcript-page" data-id="${index+1}" ${index===pages-1?'disabled':''}>${interfaceText("Next segments")}</button></div>`:''}`;
}

export function rttm(result,recording='recording'){
 return (result.turns||[]).map(t=>`SPEAKER ${recording} 1 ${t.start.toFixed(3)} ${(t.end-t.start).toFixed(3)} <NA> <NA> ${t.speaker} <NA> <NA>`).join('\n')+'\n';
}

export function ocrPageText(page,format,{key='ocr:page:'+page?.index}={}){
 if(!page)return `<p>${interfaceText("Waiting for this page.")}</p>`;
 if(format!=='blocks')return answerView(format==='markdown'?(page.markdown??page.text??''):(page.text??page.markdown??''),{key});
 const blocks=page.blocks||[];
 return `<ol>${blocks.slice(0,200).map((b,i)=>`<li>${answerView(b.text||'',{key:key+':block:'+i})}${b.bbox?`<p class="local-muted">Page pixels: x ${e(b.bbox[0])}, y ${e(b.bbox[1])} · ${e(b.bbox[2])} × ${e(b.bbox[3])}${Number.isFinite(b.confidence)?' · '+Math.round(b.confidence*100)+'% confidence':''}</p>`:''}</li>`).join('')}</ol>${blocks.length>200?`<p>Showing 200 of ${blocks.length} blocks. Export JSON to keep every block and coordinate.</p>`:''}`;
}
