import {ui as interfaceText} from './ui-copy.js';
import {ui} from './ui-copy.js';
import {filePicker} from './file-picker.js';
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
export function functionInputSchema(saved){
  const schema=structuredClone(saved?.input_schema||{});
  if(saved?.generated_by?.name!=='splime-official')return schema;
  const fields={transcribe:{audio:'audio/*,video/*'},'find-speakers':{audio:'audio/*,video/*'},'meeting-notes':{audio:'audio/*,video/*'},'read-text':{document:'application/pdf,image/*'},'document-markdown':{document:'application/pdf,image/*'},'describe-image':{images:'image/png,image/jpeg,image/webp'},'image-alt-text':{images:'image/png,image/jpeg,image/webp'},'edit-image':{image:'image/png,image/jpeg,image/webp'},'upscale-image':{image:'image/png,image/jpeg,image/webp'},'remove-background':{images:'image/png,image/jpeg,image/webp'}}[saved.generated_by.recipe_id]||{};
  for(const [name,accept] of Object.entries(fields))if(schema.properties?.[name])schema.properties[name]={...schema.properties[name],format:'media-ref','x-media-accept':accept};
  if(saved.generated_by.recipe_id==='meeting-notes'){if(schema.properties?.transcript)schema.properties.transcript['x-advanced']=true;if(schema.properties?.language)schema.properties.language.title='Audio language';if(schema.properties?.notes_language){schema.properties.notes_language.title='Notes language';schema.properties.notes_language['x-enum-labels']={auto:'Auto · recording / transcript language',ru:'Russian',en:'English'};schema.properties.notes_language.description='Auto follows the recording or saved transcript language. RU / EN override only the notes.';}}
  if(['create-image','edit-image'].includes(saved.generated_by.recipe_id)&&schema.properties?.prompt)schema.properties.prompt['x-multiline']=true;
  if(saved.generated_by.recipe_id==='rerank'&&schema.properties?.documents)schema.properties.documents['x-document-list']=true;
  if(saved.generated_by.recipe_id==='read-aloud'&&schema.properties?.text)schema.properties.text['x-multiline']=true;
  return schema;
}
export function textType(spec) {
  const types=inputType(spec).split(' | ');
  return types.includes('string')&&types.every(t=>t==='string'||t==='null');
}
const decimalPattern=/^[+-]?(?:[0-9]+(?:[.,][0-9]*)?|[.,][0-9]+)(?:[eE][+-]?[0-9]+)?$/;
export function decimalText(raw) {
  const text=raw.trim(),value=Number(text.replace(',','.'));
  return decimalPattern.test(text)&&Number.isFinite(value)?String(value):raw;
}
export function inputFields(schema = {}, values = {}, errors = {}, prefix = 'home-input', rawValues = {}, order = [], media = {}) {
  const required = new Set(schema.required || []);
  const names=[...new Set([...order,...Object.keys(schema.properties||{})])].filter(n=>Object.hasOwn(schema.properties||{},n));
  names.sort((a,b)=>Number(required.has(b))-Number(required.has(a)));
  return names.map((name, index) => {
    const spec=schema.properties[name];
    const id = `${prefix}-${index}`, type = inputType(spec), value = values[name];
    const complex=type.split(' | ').some(t=>['array','object','JSON'].includes(t));
    const raw = Object.hasOwn(rawValues,name) ? rawValues[name] : value === undefined ? '' : textType(spec)&&typeof value==='string' ? value : JSON.stringify(value,null,complex?2:undefined);
    const help = `${type}${Object.hasOwn(spec, 'default') ? ` · default: ${JSON.stringify(spec.default)}` : required.has(name) ? ' · required' : ' · optional'}`;
    const attrs = `id="${id}" data-argument="${e(name)}" aria-describedby="${id}-help${errors[name] ? ` ${id}-error` : ''}" ${errors[name] ? 'aria-invalid="true"' : ''}`;
    const control = spec['x-document-list'] ? `<textarea ${attrs} rows="8" maxlength="65536" placeholder="${interfaceText("Separate documents with a blank line")}">${e(Object.hasOwn(rawValues,name)?raw:Array.isArray(value)?value.join('\n\n'):'')}</textarea><p>${interfaceText("Separate documents with a blank line. Up to 64 documents and 65,536 total characters.")}</p>` : spec.enum ? `<select ${attrs}><option value="">${interfaceText("Choose a value")}</option>${spec.enum.map(v => `<option value="${e(JSON.stringify(v))}" ${JSON.stringify(v) === JSON.stringify(value) ? 'selected' : ''}>${e(spec['x-enum-labels']?.[v]||String(v))}</option>`).join('')}</select>`
      : type === 'boolean' ? `<select ${attrs}><option value="">${required.has(name) ? 'Choose a value' : 'Use default'}</option><option value="true" ${value === true ? 'selected' : ''}>${interfaceText("True")}</option><option value="false" ${value === false ? 'selected' : ''}>${interfaceText("False")}</option></select>`
      : textType(spec)||complex||spec['x-multiline'] ? `<textarea ${attrs} rows="${complex||spec['x-multiline']||String(raw).includes('\n')?6:2}" ${spec.maxLength?`maxlength="${spec.maxLength}"`:''} ${required.has(name)?'required':''}>
${e(raw)}</textarea>`
      : `<input ${attrs} type="text" ${numericType(spec) ? 'inputmode="decimal" data-numeric-argument' : ''} ${required.has(name)&&spec.format!=='media-ref' ? 'required' : ''} value="${e(raw)}" placeholder="${['array', 'object', 'JSON'].includes(type) ? 'JSON value' : 'Enter a value'}">`;
    if(spec.format==='media-ref')return `<div class="personal-input-field"><label for="${id}-file">${e(name==='audio'?'Audio or video':name)}</label>${filePicker(`id="${id}-file"  data-function-media="${e(name)}" accept="${e(spec['x-media-accept']||'')}" ${type==='array'?'multiple':''}`)}<p>${interfaceText("Choose a file · up to 2 GiB · stays on this computer")}</p>${value&&(Array.isArray(value)?value.length:value.length)?`<p>${e((media[name]||[]).map(m=>m.filename).join(', ')||'File ready for this Function.')} <button type="button" class="button secondary" data-function-media-remove="${e(name)}">${interfaceText("Remove file")}</button></p>`:''}${errors[name]?`<p role="alert">${e(errors[name])}</p>`:''}<details><summary>${interfaceText("Advanced · media reference")}</summary>${control}</details></div>`;
    const field=`<div class="personal-input-field"><label for="${id}">${e(spec.title||name)}</label>${control}<span id="${id}-help" class="field-help">${e(help)}</span>${spec.description?`<p class="field-help">${e(spec.description)}</p>`:''}${errors[name] ? `<span id="${id}-error" class="field-error">${e(errors[name])}</span>` : ''}</div>`;
    return spec['x-advanced']?`<details><summary>${interfaceText("Advanced · use a saved transcript")}</summary>${field}</details>`:field;
  }).join('');
}
// Check decimal scale before Number can round away a fractional part.
function integralDecimal(text){
  const [mantissa,power='0']=text.split(/[eE]/);
  const [whole,part='']=mantissa.replace(/^[+-]/,'').split(/[.,]/);
  const digits=whole+part;
  let end=digits.length;
  while(end&&digits[end-1]==='0')end--;
  return !end||end<=whole.length+Number(power);
}
export function parseArgument(raw, spec = {}) {
  const type = inputType(spec);
  if(spec['x-document-list'])return validateArgument(raw.split(/\n\s*\n/).map(s=>s.trim()).filter(Boolean),spec);
  if (raw === '' && type !== 'string') return undefined;
  const numeric=numericType(spec);
  let value;
  if(numeric&&!spec.enum&&raw.trim()!=='null') {
    if(!decimalPattern.test(raw.trim()))throw new Error(ui(numeric==='integer'?'Enter a whole number.':'Enter a finite number.'));
    const decimal=raw.trim().replace(',','.');
    value=Number(decimal);
    if(value===0&&/[1-9]/.test(decimal.split(/[eE]/)[0]))throw new Error(ui('This number is too small to represent.'));
    // The JSON reader rejects unsafe integer tokens. Check the wire form
    // too, since a decimal point or exponent may disappear in JSON.
    if(numeric==='number'&&Number.isInteger(value)&&!Number.isSafeInteger(value)
       &&(/^[+-]?[0-9]+$/.test(decimal)||!JSON.stringify(value).includes('e')))
      throw new Error(ui('This whole number exceeds the exact input range.'));
    if(numeric==='integer'&&(!Number.isSafeInteger(value)||!integralDecimal(raw.trim())))throw new Error(ui('Enter a whole number.'));
    if(!Number.isFinite(value))throw new Error(ui('Enter a finite number.'));
  } else value = textType(spec) && !spec.enum && !(spec.anyOf&&raw.trim()==='null') ? raw : JSON.parse(raw);
  if(numeric&&value===null&&!type.split(' | ').includes('null'))throw new Error(ui(numeric==='integer'?'Enter a whole number.':'Enter a finite number.'));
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
  if (type === 'integer' && (!Number.isSafeInteger(value))) throw new Error(ui('Enter a whole number.'));
  if (type === 'number' && (typeof value !== 'number' || !Number.isFinite(value))) throw new Error(ui('Enter a finite number.'));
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
