import {escapeText as e} from './client.js';
import {t} from './studio-messages.js';
/** Application notices are separate from model-authored Markdown. Content is authored HTML. */
export function chatService(content,{level='info',role='',className='',key=''}={}){
 return `<section class="chat-service-notice chat-service-${level} ${className}" ${role?`role="${role}"`:''} ${key?`data-render-key="${e(key)}"`:''}><span class="chat-service-label">${e(t('chat.serviceLabel'))}</span><div class="chat-service-content">${content}</div></section>`;
}
/** Saved service facts stay available without competing with the answer. */
export function serviceDisclosure(content,{summary='Activity details',key='',className='',open=false}={}){
 if(!content)return '';
 return `<details class="chat-extras chat-service-disclosure ${className}" ${key?`data-render-key="${e(key)}"`:''}${open?' open':''}><summary><span class="local-muted">${e(t('chat.serviceLabel'))}</span><span>${e(summary)}</span></summary><div class="chat-service-details-content">${content}</div></details>`;
}
const paths={copy:'M6 6h12v14H6z M10 2h12v14',edit:'m3 17 1 4 4-1L21 7l-5-5Z',regenerate:'M20 6v5h-5 M20 11a8 8 0 1 0-1 7',continue:'m9 5 7 7-7 7',settings:'M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8 M12 2v3 M12 19v3 M2 12h3 M19 12h3 M5 5l2 2 M17 17l2 2 M5 19l2-2 M17 7l2-2',details:'M12 10v7 M12 6v1 M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20',attach:'m8 12 7-7a4 4 0 0 1 6 6L10 22a6 6 0 0 1-8-8L13 3 M5 16l10-10',mic:'M9 4a3 3 0 0 1 6 0v8a3 3 0 0 1-6 0Z M5 10v2a7 7 0 0 0 14 0v-2 M12 19v4 M8 23h8',check:'m5 12 4 4L20 5'};
export function chatButton(action,label,id='',extra='',state=''){
 const glyph=state==='success'?'check':action==='retry'?'regenerate':action==='copy-code'?'copy':action==='chat-details'||action==='message-details'||action==='diagnostics'?'details':action==='attach-file'?'attach':action;
 return `<button type="button" class="button secondary chat-icon${['copy','edit','attach-file'].includes(action)?' chat-compact-control':''}" data-chat="${e(action)}" ${id?`data-id="${e(id)}"`:''} aria-label="${e(label)}" title="${e(label)}" ${state?`data-copy-state="${e(state)}"`:''} ${extra}><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="${paths[glyph]||paths.settings}"/></svg></button>`;
}
