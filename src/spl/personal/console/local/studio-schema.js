/** Contract codecs shared by preset controls, saved task settings and bindings. */
export const variants=schema=>schema?.oneOf||schema?.anyOf||[];
export const allowsNull=schema=>schema?.type==='null'||Array.isArray(schema?.type)&&schema.type.includes('null')||schema?.enum?.includes(null)||variants(schema).some(allowsNull);
export const unionJson=schema=>variants(schema).filter(s=>s.type!=='null').length>1||Array.isArray(schema?.type)&&schema.type.filter(t=>t!=='null').length>1;
export function scalarSchema(schema={}){
 const branches=variants(schema).filter(s=>s.type!=='null');
 return branches.length===1?{...schema,...scalarSchema(branches[0])}:schema;
}
export function optionValue(value,schema){
 const spec=scalarSchema(schema);
 if(value==='')return undefined;
 if(['number','integer'].includes(spec.type)||spec.enum?.every(v=>typeof v==='number'))return Number(value);
 if(spec.type==='boolean')return value===true||value==='true';
 return value;
}
export function inputField(key,spec,required=false,id=key){
 const media=JSON.stringify(spec).includes('media:')||spec.format==='media-ref',s=scalarSchema(spec);
 const type=media?(s.type==='array'?'files':'file'):s.enum?'choice':s.type==='boolean'?'boolean':['number','integer'].includes(s.type)?'number':'multiline';
 return {id,label:spec.title||key.replaceAll('_',' ').replace(/^./,c=>c.toUpperCase()),type,required,value_schema:spec,help:spec.description||'',...(s.enum?{choices:s.enum.map(v=>typeof v==='string'?v:JSON.stringify(v))}:{}),...(s.type==='array'&&s.items?.type==='string'&&!media?{presentation:'document-list'}:{})};
}
export function nativeKeys(schema={},bindings={}){
 const alternatives=schema.oneOf||[],alternate=new Set(alternatives.flatMap(s=>s.required||[]));
 const selected=alternatives.find(s=>(s.required||[]).some(k=>Object.hasOwn(bindings,k)))||alternatives[0];
 return Object.keys(schema.properties||{}).filter(k=>!alternate.has(k)||selected?.required?.includes(k));
}
export function requiredKeys(schema={}){
 return [...new Set([...(schema.required||[]),...(variants(schema).find(s=>s.required)?.required||[])])];
}
