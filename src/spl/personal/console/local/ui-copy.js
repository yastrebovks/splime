/** Only authored interface strings belong here. Never pass conversation text,
 * saved titles, user-defined parameters, file names or generated values. */
import {ru} from './interface-catalog.js';
export function isRu(locale=globalThis.document?.documentElement?.lang||'en'){return /^ru(?:-|$)/i.test(locale);}
let activePack;
export function setInterfaceLanguage(locale,strings={}){
 const root=document.documentElement;
 root.lang=locale;
 activePack={locale,strings};
 const link=document.querySelector?.('a.skip-link');
 if(link)link.textContent=ui('Skip to content');
}
export function translated(text,locale=globalThis.document?.documentElement?.lang){
 if(!activePack||activePack.locale!==locale||typeof text!=='string'||locale==='en'||locale==='ru')return;
 return Object.hasOwn(activePack.strings,text)?activePack.strings[text]:text;
}
// Embedded views without a Personal shell can still supply their own locale.
export function controlLocale(fallback){
 return activePack?.locale||fallback||globalThis.document?.documentElement?.lang||'en';
}
export function ui(key,locale){
 const translation=translated(key,locale);
 if(translation!==undefined)return translation;
 return isRu(locale)&&Object.hasOwn(ru,key)?ru[key]:key;
}

export function chatPlacement(backend){
 if(backend==='fleet')return 'Fleet';
 if(backend==='local'||backend==='remote')return ui(backend==='remote'?'Remote':'Local');
 return isRu()?'Источник неизвестен':'Unknown source';
}
