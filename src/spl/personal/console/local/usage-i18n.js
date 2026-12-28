import {translated,ui} from './ui-copy.js';
/** Open locale registry: missing locales and keys fall back to English. */
const locales = new Map();
export function registerUsageLocale(locale, strings) { locales.set(locale, {...strings}); }
export function usageText(key, fallback, values = {}, locale = globalThis.document?.documentElement?.lang || 'en') {
 const text=translated(fallback,locale) ?? locales.get(locale)?.[key] ?? locales.get(locale.split('-')[0])?.[key] ?? ui(fallback,locale);
 return text.replace(/\{([A-Za-z_]+)\}/g,(_,name)=>String(values[name]??''));
}
export function usageNumber(value, locale=globalThis.document?.documentElement?.lang||'en') { try{return new Intl.NumberFormat(locale).format(value);}catch{return new Intl.NumberFormat('en').format(value);} }
export function usageDate(value, locale=globalThis.document?.documentElement?.lang||'en') { if(!value)return usageText('state.unknown','Unknown');const d=new Date(typeof value==='number'&&value<1e12?value*1000:value);if(!Number.isFinite(d.getTime()))return usageText('state.unknown','Unknown');try{return new Intl.DateTimeFormat(locale,{dateStyle:'medium',timeStyle:'short'}).format(d);}catch{return new Intl.DateTimeFormat('en',{dateStyle:'medium',timeStyle:'short'}).format(d);} }

import {usage} from './interface-catalog.js';
registerUsageLocale('ru',usage);
