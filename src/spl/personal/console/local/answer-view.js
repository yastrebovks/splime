import {ui as interfaceText} from './ui-copy.js';
import {markdown} from './markdown.js';
import {escapeText as e} from './client.js';

/** Human output slots only; inputs, source, logs and arbitrary JSON are not prose. */
export function answerText(value){
 if(typeof value==='string')return value;
 if(!value||typeof value!=='object'||Array.isArray(value)||Object.hasOwn(value,'object')||value.structured===true)return null;
 for(const key of ['markdown','text','answer'])if(typeof value[key]==='string')return value[key];
 return null;
}

/** The Chat renderer owns all parsing and escaping, including partial responses. */
export function answerView(value,{key='answer',feedback}={}){
 const text=answerText(value);
 return text===null?'':`<div class="chat-markdown">${markdown(text,{key,feedback})}</div>`;
}

/** A human answer must not hide adjacent numeric or structured result fields. */
export function resultAnswerView(value,options={}){
 const answer=answerView(value,options);
 if(!answer)return '';
 const mixed=value&&typeof value==='object'&&Object.keys(value).some(key=>!['markdown','text','answer'].includes(key));
 return answer+(mixed?`<details><summary>${interfaceText("Structured result data")}</summary><pre class="local-text">${e(JSON.stringify(value,null,2))}</pre></details>`:'');
}
