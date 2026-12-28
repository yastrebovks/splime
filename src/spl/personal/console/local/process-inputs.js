import {ui as interfaceText} from './ui-copy.js';
import {ui} from './ui-copy.js';
/** Typed values and port choices, shared by the minimal process forms. */
import {escapeText as e} from './client.js';
import {t} from './studio-messages.js';
import {parseArgument} from './inputs.js';
export const fieldSchema=f=>f.value_schema||({number:{type:'number'},boolean:{type:'boolean'},file:{type:'string',format:'media-ref'},files:{type:'array',items:{type:'string',format:'media-ref'}}}[f.type]||{type:'string'});
export const valueText=(value,schema)=>value===undefined?'':schema?.type==='string'?String(value):JSON.stringify(value,null,2);
export const valueContext=(context,path=[])=>encodeURIComponent(JSON.stringify({step:context.step,port:context.port,input:context.input,path}));
export const defaultValue=schema=>Object.hasOwn(schema||{},'default')?structuredClone(schema.default):schema?.type==='object'?{}:schema?.type==='array'?[]:schema?.type==='boolean'?false:['number','integer'].includes(schema?.type)?0:'';
export function nestedValue(value,path){for(const key of path||[])value=value?.[key];return value;}
export function setNested(value,path,next){if(!path?.length)return next;const result=structuredClone(value??(typeof path[0]==='number'?[]:{}));let target=result;for(let i=0;i<path.length-1;i++){const key=path[i];if(!Object.hasOwn(target,key)||target[key]==null)Object.defineProperty(target,key,{value:typeof path[i+1]==='number'?[]:{},enumerable:true,writable:true,configurable:true});target=target[key];}Object.defineProperty(target,path.at(-1),{value:next,enumerable:true,writable:true,configurable:true});return result;}
export function nestedSchema(schema,path){for(const key of path||[])schema=typeof key==='number'?schema?.items:schema?.properties?.[key]||(typeof schema?.additionalProperties==='object'?schema.additionalProperties:{});return schema||{};}
export function valueControl(schema,value,attrs='',raw,context={},path=[]){
 const savedRaw=context.raws?.[context.rawKey+(path.length?':'+JSON.stringify(path):'')];
 const text=savedRaw??raw??valueText(value,schema),type=schema?.type;
 const leafAttrs=attrs+` data-process-path="${e(JSON.stringify(path))}"`,help=[schema.description,schema['x-unit']||schema.unit].filter(Boolean).join(' · '),hint=help?`<span class="field-help">${e(help)}</span>`:'';
 if(type==='object'&&(schema.properties||schema.additionalProperties)){
  const props=schema.properties||{},keys=[...new Set([...Object.keys(props),...Object.keys(value||{})])],required=new Set(schema.required||[]),mapSchema=typeof schema.additionalProperties==='object'?schema.additionalProperties:{type:'string'};
  return `<fieldset class="process-value-object"><legend>${e(schema.title||'Fields')}</legend>${keys.map(key=>`<div class="personal-input-field"><label>${e(props[key]?.title||key)}${required.has(key)?' *':''}${valueControl(props[key]||mapSchema,value?.[key],attrs,undefined,context,[...path,key])}</label>${!Object.hasOwn(props,key)?`<button type="button" class="button secondary" data-process="remove-value-item" data-id="${e(valueContext(context,[...path,key]))}">Remove ${e(key)}</button>`:''}</div>`).join('')}${schema.additionalProperties?`<label>${interfaceText("New field name")}<input data-process-property-key="${e(valueContext(context,path))}"></label><button type="button" class="button secondary" data-process="add-value-item" data-id="${e(valueContext(context,path))}">${interfaceText("Add field")}</button>`:''}${hint}</fieldset>`;
 }
 if(type==='array'&&schema.items&&schema.items.type){return `<fieldset class="process-value-array"><legend>${e(schema.title||'Items')}</legend>${(Array.isArray(value)?value:[]).map((item,i)=>`<div class="personal-input-field"><label>Item ${i+1}${valueControl(schema.items,item,attrs,undefined,context,[...path,i])}</label><button type="button" class="button secondary" data-process="remove-value-item" data-id="${e(valueContext(context,[...path,i]))}">Remove item ${i+1}</button></div>`).join('')}<button type="button" class="button secondary" data-process="add-value-item" data-id="${e(valueContext(context,path))}">${interfaceText("Add item")}</button>${hint}</fieldset>`;}
 if(schema?.enum)return `<select ${leafAttrs}><option value="">${e(t('solve.chooseValue'))}</option>${schema.enum.map(v=>`<option value="${e(JSON.stringify(v))}" ${JSON.stringify(v)===JSON.stringify(value)?'selected':''}>${e(schema['x-enum-labels']?.[v]||(typeof v==='string'?v:JSON.stringify(v)))}</option>`).join('')}</select>${hint}`;
 if(type==='boolean')return `<select ${leafAttrs}><option value="">${e(ui('Choose a value'))}</option><option value="true" ${text==='true'?'selected':''}>${e(ui('True'))}</option><option value="false" ${text==='false'?'selected':''}>${e(ui('False'))}</option></select>${hint}`;
 return (type==='string'||['object','array'].includes(type)?`<textarea ${leafAttrs} rows="${type==='string'?2:4}" ${type==='string'?'':'placeholder="JSON value"'}>${e(text)}</textarea>`:`<input ${leafAttrs} ${['number','integer'].includes(type)?'inputmode="decimal"':''} value="${e(text)}">`)+hint;
}
export function parseValue(text,schema){
 try{return parseArgument(text,schema);}
 catch(err){
  if(schema?.type==='integer'&&!schema.enum){
   if(Number.isFinite(schema.minimum)&&(Number(text)<schema.minimum||!Number.isSafeInteger(Number(text))))throw Error(t('solve.integerMin')+' '+schema.minimum+'.');
   if(err.message==='Enter a whole number.'||!Number.isSafeInteger(Number(text)))throw Error(t('solve.whole'));
  }
  throw err;
 }
}
export function bindingOptions(graph,stepId,definitions){
 const options=[['value',ui('Enter a value')]];
 for(const f of graph.fields||[])options.push(['field:'+f.id,ui('Input')+' · '+f.label]);
 for(const step of graph.steps||[]){if(step.id===stepId)continue;for(const output of Object.keys(definitions(step)?.outputs||{}))options.push(['step:'+step.id+':'+output,step.id+' · '+output]);}
 return options;
}
export const bindingKey=b=>b?.field?'field:'+b.field:b?.step?'step:'+b.step.id+':'+b.step.output:'value';
export function bindingFrom(key,old){if(key.startsWith('field:'))return {field:key.slice(6)};if(key.startsWith('step:')){const [id,...port]=key.slice(5).split(':');return {step:{id,output:port.join(':')}};}return {value:old?.value};}

const local=k=>t('solve.'+k);
export function inputFailure(err){
 const d=err.details||{};
 if(err.code==='process_columns_missing'&&d.columns)return d.filename+' — '+local('missingColumns')+' · '+d.columns.join(', ')+'. '+local('replaceFile');
 if(err.code==='process_header_unverified'&&d.filename)return d.filename+' — '+local('headerError');
 return err.publicMessage;
}
export function fileRule(field){
 const spec=field.file_contract;
 if(!spec)return `<p class="field-help">${e(local('noRules'))}</p>`;
 if(spec.mode==='any')return '';
 const o=spec.options;
 return `<details class="process-contract"><summary>${e(local('fieldsNeeded'))} · ${spec.columns.length}</summary>
 <p>${e(spec.columns.join(', '))}</p>
 <p>${o.sheet?e(local('sheet'))+' · '+e(o.sheet)+' · ':''}${e(local('header'))} · ${o.header_row+1}
 ${o.encoding?' · '+e(o.encoding)+' · '+e(local('delimiter'))+' '+e(o.separator==='\t'?'Tab':o.separator):''}</p>
 <p>${e(local('ruleInfo'))}</p></details>`;
}
