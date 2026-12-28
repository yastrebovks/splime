import {ui as interfaceText} from './ui-copy.js';
import {escapeText as e} from './client.js';
import {chatService,serviceDisclosure} from './chat-controls.js';

/** Saved application facts only; displaying this notice never starts work. */
export function contextNotice(context,{key='context-memory'}={}){
 if(!context?.notice)return '';
 const facts=context.compaction,semantic=facts?.method==='semantic',coverage=facts?.coverage,compacted=facts?.compressed_groups||context.compacted_turns||context.compacted_groups||0;
 if(!compacted)return chatService(`<p>${e(context.notice)}</p>`,{level:'warning',role:'status',className:'chat-context',key});
 return serviceDisclosure(chatService(`<p><strong>${interfaceText("Context kept compact")}</strong></p><p>${semantic?'Earlier conversation and completed tool results are represented by a concise model-written memory, supported by exact source excerpts.':'Earlier conversation and completed tool results are represented by selected excerpts for this response.'} Full history and original files remain saved.</p><details class="chat-extras context-memory-details" data-render-key="${e(key+':details')}"><summary>${interfaceText("How context was condensed")}</summary><p>${e(context.notice)}</p>${coverage&&!coverage.complete_archive_supplied?'<p>The model received a bounded view of the older discussion. Some messages or parts were omitted; exact excerpts and the saved originals remain available.</p>':''}<p>Current instructions and your latest request stay intact. ${semantic?'The memory may omit details or contain model errors. Source references do not establish that a tool succeeded or that a complete file was analyzed.':'Excerpts can omit details and do not establish that a tool succeeded or that a complete file was analyzed.'} ${facts?.extra_model_requests?`${e(facts.extra_model_requests)} local service request(s) were recorded for context preparation. Their usage is included in saved accounting; reuse adds no new model request.`:'No extra model request was made.'}</p></details>`,{role:'status',className:'chat-context',key:key+':notice'}),{summary:'Conversation memory',key:key+':disclosure'});
}

/** A service-stage status, never the summary text or a model answer. */
export function contextPreparation(preparation,{key='context-preparation',parentState}={}){
 if(!preparation)return '';
 const active=['queued','loading','generating','running','preparing','settled'].includes(preparation.state)&&(!parentState||['queued','loading','generating','running','cancelling'].includes(parentState));
 if(active)return chatService(`<p><strong>${interfaceText("Preparing conversation memory")}</strong></p><p>${interfaceText("Condensing earlier discussion with the selected local model before answering. Original messages and files stay saved. Stop cancels this request.")}</p>`,{role:'status',className:'chat-context',key});
 if(preparation.state==='ready'&&preparation.method==='extractive'&&preparation.native_model_requests)return serviceDisclosure(chatService('<p>A model-written memory was unavailable. Exact excerpts were used to continue; full history and original files remain saved.</p>',{role:'status',className:'chat-context',key}),{summary:'Conversation memory · exact excerpts used',key:key+':fallback'});
 return '';
}
