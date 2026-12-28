import {controlLocale,translated} from './ui-copy.js';
/** Stable message IDs; user titles/prompts never act as localization keys. */
import {english,russian,german} from './interface-catalog.js';
const catalogs=new Map([['de',german],['en',english],['ru',russian],['ru-RU',russian]]);
export function registerStudioMessages(locale,messages){catalogs.set(locale,{...messages});}
let renderingLocale;
export function withDialogue(c,render){
 const previous=renderingLocale;
 try{renderingLocale=c?.dialogue?.response_language;return render();}
 finally{renderingLocale=previous;}
}
export function t(id,chosen){const locale=controlLocale(chosen||renderingLocale);return translated(english[id],locale)??catalogs.get(locale)?.[id]??(locale==='de'&&id.startsWith('solve.')?'Übersetzung fehlt. Eingaben bleiben erhalten.':english[id]??id);}
