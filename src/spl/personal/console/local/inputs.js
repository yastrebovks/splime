import { escapeText as e } from './client.js';

export function inputType(spec = {}) {
  return Array.isArray(spec.type) ? spec.type.join(' | ') : spec.type || (spec.anyOf ? spec.anyOf.map(inputType).join(' | ') : 'JSON');
}
export function defaultInputs(schema = {}) {
  return Object.fromEntries(Object.entries(schema.properties || {}).filter(([, s]) => Object.hasOwn(s, 'default')).map(([k, s]) => [k, s.default]));
}
function numericType(spec) {
  const types=inputType(spec).split(' | ');
  return types.every(t=>['integer','number','null'].includes(t))&&types.some(t=>t!=='null')
    ? types.includes('number')?'number':'integer' : null;
}
function textType(spec) {
  const types=inputType(spec).split(' | ');
  return types.includes('string')&&types.every(t=>t==='string'||t==='null');
}
const decimalPattern=/^[+-]?(?:[0-9]+(?:[.,][0-9]*)?|[.,][0-9]+)(?:[eE][+-]?[0-9]+)?$/;
export function decimalText(raw) {
  const text=raw.trim(),value=Number(text.replace(',','.'));
  return decimalPattern.test(text)&&Number.isFinite(value)?String(value):raw;
}
export function inputFields(schema = {}, values = {}, errors = {}, prefix = 'home-input', rawValues = {}, order = []) {
  const required = new Set(schema.required || []);
  const names=[...new Set([...order,...Object.keys(schema.properties||{})])].filter(n=>Object.hasOwn(schema.properties||{},n));
  names.sort((a,b)=>Number(required.has(b))-Number(required.has(a)));
  return names.map((name, index) => {
    const spec=schema.properties[name];
    const id = `${prefix}-${index}`, type = inputType(spec), value = values[name];
    const raw = Object.hasOwn(rawValues,name) ? rawValues[name] : value === undefined ? '' : textType(spec)&&typeof value==='string' ? value : JSON.stringify(value);
    const help = `${type}${Object.hasOwn(spec, 'default') ? ` · default: ${JSON.stringify(spec.default)}` : required.has(name) ? ' · required' : ' · optional'}`;
    const attrs = `id="${id}" data-argument="${e(name)}" aria-describedby="${id}-help${errors[name] ? ` ${id}-error` : ''}" ${errors[name] ? 'aria-invalid="true"' : ''}`;
    const control = spec.enum ? `<select ${attrs}><option value="">Choose a value</option>${spec.enum.map(v => `<option value="${e(JSON.stringify(v))}" ${JSON.stringify(v) === JSON.stringify(value) ? 'selected' : ''}>${e(String(v))}</option>`).join('')}</select>`
      : type === 'boolean' ? `<select ${attrs}><option value="">${required.has(name) ? 'Choose a value' : 'Use default'}</option><option value="true" ${value === true ? 'selected' : ''}>True</option><option value="false" ${value === false ? 'selected' : ''}>False</option></select>`
      : `<input ${attrs} type="text" ${numericType(spec) ? 'inputmode="decimal" data-numeric-argument' : ''} ${required.has(name) ? 'required' : ''} value="${e(raw)}" placeholder="${['array', 'object', 'JSON'].includes(type) ? 'JSON value' : 'Enter a value'}">`;
    return `<div class="personal-input-field"><label for="${id}">${e(name)}</label>${control}<span id="${id}-help" class="field-help">${e(help)}</span>${errors[name] ? `<span id="${id}-error" class="field-error">${e(errors[name])}</span>` : ''}</div>`;
  }).join('');
}
export function parseArgument(raw, spec = {}) {
  const type = inputType(spec);
  if (raw === '' && type !== 'string') return undefined;
  const numeric=numericType(spec);
  let value;
  if(numeric&&!spec.enum&&raw.trim()!=='null') {
    if(!decimalPattern.test(raw.trim()))throw new Error(numeric==='integer'?'Enter a whole number.':'Enter a finite number.');
    value=Number(raw.trim().replace(',','.'));
    if(numeric==='integer'&&!Number.isSafeInteger(value))throw new Error('Enter a whole number.');
    if(!Number.isFinite(value))throw new Error('Enter a finite number.');
  } else value = textType(spec) && !spec.enum && !(spec.anyOf&&raw.trim()==='null') ? raw : JSON.parse(raw);
  if(numeric&&value===null&&!type.split(' | ').includes('null'))throw new Error(numeric==='integer'?'Enter a whole number.':'Enter a finite number.');
  return validateArgument(value,spec);
}
export function parseNumbers(raw) {
  let value;
  try { value=JSON.parse(raw); } catch { throw new Error('Enter a JSON array of whole numbers.'); }
  if(!Array.isArray(value)||value.length<1||value.length>64||value.some(n=>!Number.isSafeInteger(n)||Math.abs(n)>1000000))throw new Error('Use 1–64 whole numbers between −1,000,000 and 1,000,000.');
  return value;
}
function validateArgument(value,spec){
  if(spec.anyOf){
    for(const part of spec.anyOf){try{return validateArgument(value,part);}catch{ /* Try the next declared type. */ }}
    throw new Error('Enter a value matching this type.');
  }
  const type=inputType(spec);
  if(type==='null'&&value!==null)throw new Error('Enter null.');
  if(type==='string'&&typeof value!=='string')throw new Error('Enter text.');
  if (type === 'integer' && (!Number.isSafeInteger(value))) throw new Error('Enter a whole number.');
  if (type === 'number' && (typeof value !== 'number' || !Number.isFinite(value))) throw new Error('Enter a finite number.');
  if (type === 'boolean' && typeof value !== 'boolean') throw new Error('Choose True or False.');
  if (type === 'array' && !Array.isArray(value)) throw new Error('Enter a JSON array.');
  if (type === 'object' && (!value || typeof value !== 'object' || Array.isArray(value))) throw new Error('Enter a JSON object.');
  if (spec.enum && !spec.enum.some(v => JSON.stringify(v) === JSON.stringify(value))) throw new Error('Choose an allowed value.');
  if (spec.minimum !== undefined && value < spec.minimum) throw new Error(`Minimum: ${spec.minimum}.`);
  if (spec.maximum !== undefined && value > spec.maximum) throw new Error(`Maximum: ${spec.maximum}.`);
  if(spec.minLength!==undefined&&typeof value==='string'&&value.length<spec.minLength)throw new Error(`Enter at least ${spec.minLength} characters.`);
  if(spec.maxLength!==undefined&&typeof value==='string'&&value.length>spec.maxLength)throw new Error(`Use at most ${spec.maxLength} characters.`);
  if(Array.isArray(value)){
    if(spec.maxItems!==undefined&&value.length>spec.maxItems)throw new Error(`Use at most ${spec.maxItems} items.`);
    if(spec.items)value.forEach(item=>validateArgument(item,spec.items));
  }
  if(value&&typeof value==='object'&&!Array.isArray(value)&&spec.additionalProperties&&typeof spec.additionalProperties==='object'){
    Object.values(value).forEach(item=>validateArgument(item,spec.additionalProperties));
  }
  return value;
}
