import {ui as interfaceText} from './ui-copy.js';
/** Exact saved process inputs for the existing native schedule editor. */
import {escapeText as e} from './client.js';
import {inputFields,defaultInputs} from './inputs.js';
import {fieldSchema} from './process-inputs.js';
export class ProcessSchedule {
 constructor(editor){this.editor=editor;this.target=null;this.sources=[];this.offset=0;this.more=false;}
 async enter(){const q=new URLSearchParams(globalThis.location?.hash?.split('?')[1]||''),id=q.get('process'),raw=q.get('version');if(!id||!/^[a-f0-9-]{36}$/.test(id)||!raw||!/^[1-9]\d*$/.test(raw)||!Number.isSafeInteger(Number(raw)))return;
  const key=id+':'+raw;if(this.key===key)return;const ed=this.editor,owner=ed.h.owner();
  const item=await ed.client.call('/processes/'+id+'?version='+raw);if(!ed.h.owns(owner))return;
  const properties=Object.fromEntries(item.graph.fields.map(f=>[f.id,{...fieldSchema(f),title:f.label}]));
  this.target={id:item.id,name:item.name,version:Number(raw),graph:item.graph,input_schema:{type:'object',properties,required:item.graph.fields.filter(f=>f.required).map(f=>f.id)}};this.key=key;
  Object.assign(ed.draft,{kind:'process',entity:id,process_version:Number(raw),values:defaultInputs(this.target.input_schema),raw:{},grant:false,timeout:item.graph.budgets.seconds});
  this.offset=0;await this.loadSources();
 }
 async loadSources(){const ed=this.editor,owner=ed.h.owner(),page=await ed.client.call('/sources?limit=100&offset='+this.offset);if(!ed.h.owns(owner))return;this.sources=page.sources||[];this.more=!!page.has_more;}
 input(target){const key=target.dataset?.nativeScheduleSource;if(!key)return false;const ed=this.editor;ed.draft.grant=false;ed.preview=null;if(target.value)ed.draft.values[key]=JSON.parse(target.value);else delete ed.draft.values[key];ed.h.render();return true;}
 inputs(){const ed=this.editor,d=ed.draft,t=this.target;if(!t)return `<p>${interfaceText("Open a saved process in Studio and choose Schedule this saved version.")}</p>`;
  const files=t.graph.fields.filter(f=>['file','files'].includes(f.type)),ids=new Set(files.map(f=>f.id)),schema={...t.input_schema,properties:Object.fromEntries(Object.entries(t.input_schema.properties).filter(([key])=>!ids.has(key)))};
  return `<p>Saved process: ${e(t.name)} · Version ${e(t.version)}. Each occurrence uses this exact graph, bindings and budgets.</p><a href="#studio/process/${e(t.id)}?version=${e(t.version)}">${interfaceText("Review this process and its permissions")}</a><details><summary>${interfaceText("Per-occurrence budgets")}</summary><dl>${Object.entries(t.graph.budgets).map(([k,v])=>`<dt>${e(k.replaceAll('_',' '))}</dt><dd>${e(v)}</dd>`).join('')}</dl></details>`+inputFields(schema,d.values,{},'process-schedule',d.raw).replaceAll('data-argument=','data-native-schedule-argument=')+files.map(f=>`<label>${e(f.label)}<select data-native-schedule-source="${e(f.id)}"><option value="">${interfaceText("Choose a durable source version")}</option>${this.sources.filter(s=>f.type==='files'?s.kind==='files':s.kind==='file').map(s=>{const ref={source_id:s.id,revision:s.revision};return `<option value="${e(JSON.stringify(ref))}" ${JSON.stringify(d.values[f.id])===JSON.stringify(ref)?'selected':''}>${e(s.name)} · Version ${e(s.revision)}</option>`;}).join('')}</select></label>`).join('')+`<p>${interfaceText("Save temporary attachments as Sources before recurring use. Lost files or revoked permissions block future starts.")}</p><a href="#studio/sources">${interfaceText("Manage sources")}</a>${this.offset?`<button type="button" class="button secondary" data-action="native-sources-prev10">${interfaceText("Previous sources")}</button>`:''}${this.more?`<button type="button" class="button secondary" data-action="native-sources-next10">${interfaceText("Next sources")}</button>`:''}`;
 }
}
