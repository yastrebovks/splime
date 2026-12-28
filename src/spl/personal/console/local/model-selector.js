import {ui as interfaceText} from './ui-copy.js';
import {ui} from './ui-copy.js';
import {escapeText as e} from './client.js';

/** One selector over the existing local inventory. It never prepares or runs a model. */
const idValue=value=>typeof value==='string'&&value.length>0&&value.length<=256&&!/[\u0000-\u001f]/u.test(value)?value:null;
const parameters=()=>new URLSearchParams((globalThis.location?.hash||'').split('?')[1]||'');
const cleanReturn=(value,consumer,task)=>{
 if(typeof value!=='string'||value.length>2048||value.includes('#')||value.startsWith('/'))return null;
 const [route,query='']=value.split('?'),source=new URLSearchParams(query),kept=new URLSearchParams();
 let keys;
 if(consumer==='chat'&&task==='chat'&&/^chat(?:\/[a-zA-Z0-9-]+)?$/.test(route))keys=['model','new_model_chat'];
 else if(consumer==='chat'&&['asr.transcribe','tts.speak'].includes(task)&&/^chat\/[a-zA-Z0-9-]+$/.test(route)&&source.get('speech')===(task==='asr.transcribe'?'asr':'tts'))keys=['speech'];
 else if(consumer==='agent'&&task==='chat'&&['agents','library/agents'].includes(route)&&source.get('new')==='1')keys=['new','version_of'];
 else if(consumer==='studio'&&/^[-a-z0-9]+\.[-a-z0-9.]+$/.test(task)&&route==='studio/'+task)keys=['run','profile','preset','return','model_draft'];
 else return null;
 for(const key of keys)if(source.has(key))kept.set(key,source.get(key));
 return route+(kept.size?'?'+kept:'');
};

export function selectorContext(p=parameters()){
 const consumer=p.get('consumer'),task=p.get('task'),returnTo=cleanReturn(p.get('return'),consumer,task);
 return returnTo?{consumer,task,returnTo,model:idValue(p.get('model'))}:null;
}
export function modelLibraryURL({consumer,task,returnTo,model,add=false}){
 const target=cleanReturn(returnTo,consumer,task);
 if(!target)return '#library/models';
 const p=new URLSearchParams({consumer,task,return:target});
 if(idValue(model))p.set('model',model);
 if(add)p.set('add','1');
 return '#library/models?'+p;
}
export function modelReturnURL(context,modelId){
 const target=context&&cleanReturn(context.returnTo,context.consumer,context.task);
 if(!target||!idValue(modelId))return null;
 const [route,query='']=target.split('?'),p=new URLSearchParams(query);
 p.set('selected_model',modelId);p.set('selected_task',context.task);p.set('model_consumer',context.consumer);
 return '#'+route+'?'+p;
}
export function returnedModel({consumer,task,parameters:p=parameters()}){
 return p.get('model_consumer')===consumer&&p.get('selected_task')===task?idValue(p.get('selected_model')):null;
}
export function clearReturnedModel(){
 if(!globalThis.location||!globalThis.history?.replaceState)return;
 const [route,query='']=location.hash.split('?'),p=new URLSearchParams(query);
 for(const key of ['selected_model','selected_task','model_consumer'])p.delete(key);
 history.replaceState(null,'',route+(p.size?'?'+p:''));
}

export const modelSupportsTask=(profile,task)=>Boolean(profile&&(!task||Object.hasOwn(profile.tasks||{},task)||task==='chat'&&profile.kind==='chat'));
export function modelStatus(profile,task){
 if(!profile)return {code:'unavailable',compatible:false,ready:false,label:'Unavailable model',reason:'This exact model is no longer in the local library. Locate its files or choose another model.'};
 const compatible=modelSupportsTask(profile,task);
 if(!compatible)return {compatible:false,ready:false,label:'Choose a model for this task',reason:'This saved model does not support '+(task==='chat'?'Chat':task)+'. Choose a compatible model or open its supported task in Models.'};
 const readiness=profile.readiness||{},readyTasks=readiness.ready_tasks??profile.ready_tasks;
 const ready=!profile.pending_import&&(Array.isArray(readyTasks)?readyTasks.includes(task):profile.state==='ready');
 if(ready)return {compatible:true,ready:true,label:'Ready',reason:'Ready for this task. The model loads into memory only when work starts.'};
 const files=profile.library?.files_status,state=readiness.state||profile.state;
 const label=files==='missing'?'File missing':['partial','incomplete'].includes(files)?'Files incomplete':({setting_up:'Preparing',importing:'Importing',downloading:'Downloading',verifying:'Checking',failed:'Setup failed',error:'Setup failed',file_missing:'File missing',missing:'File missing',in_cache:'Files on this computer · Setup needed',needs_setup:'Needs setup',setup_needed:'Needs setup',review_needed:'Review needed',not_added:'Files needed',not_installed:'Files needed',cancelled:'Preparation cancelled'})[state]||'Needs setup';
 const reason=readiness.reason||profile.setup?.error||profile.import_job?.error||profile.error||profile.compatibility?.reason||profile.block_reason||profile.library?.reason;
 return {compatible:true,ready:false,label,reason:typeof reason==='string'&&reason?reason:profile.pending_import?'The import has not produced an executable model yet. Continue its saved import in Models.':label==='File missing'?'The saved file is unavailable. Locate it in Models; this choice will not download a replacement.':'Open Models to review and complete only the missing preparation for this exact variant.'};
}
export function localModelOptions(profiles,{task,value}){
 const rows=[...new Map(profiles.map(p=>[p.id,p])).values()],selected=rows.find(p=>p.id===value);
 // Retain a saved value without turning an unsupported model into a selectable
 // choice, or letting the browser silently select the first compatible model.
 const saved=value&&!modelSupportsTask(selected,task)?selected?`<option value="${e(value)}" selected disabled hidden>${interfaceText("Choose a model for this task")}</option>`:`<option value="${e(value)}" selected>${ui('Unavailable model')} · ${e(value)}</option>`:'';
 return saved+rows.filter(p=>modelSupportsTask(p,task)).map(p=>`<option value="${e(p.id)}" ${value===p.id?'selected':''}>${e(p.display_name||p.title||p.name||p.id)} · ${e(modelStatus(p,task).label)}</option>`).join('');
}
export function modelSelector({profiles,task,value,consumer,returnTo,selectAttrs='',label='Model',id='local-model-selector'}){
 const selected=profiles.find(p=>p.id===value),status=modelStatus(selected,task),prepare=modelLibraryURL({consumer,task,returnTo,model:value}),add=modelLibraryURL({consumer,task,returnTo,add:true}),marker=consumer==='studio'?' data-model-chooser="studio"':'',available=profiles.some(p=>modelSupportsTask(p,task));
 const notice=value?(selected&&!status.compatible?e(selected.display_name||selected.title||selected.name||selected.id)+'. ':'')+e(ui(status.label))+'. '+e(status.ready||status.code==='unavailable'?ui(status.reason):status.reason):ui(available?'Choose the exact local variant to use.':profiles.length?'No models for this task have been added yet. Add a model or browse Models.':'No models have been added to this library yet.');
 return `<div class="local-field model-selector"><label for="${e(id)}">${e(label==='Model'?ui(label):label)} · ${ui('On this computer')}</label><select id="${e(id)}" ${selectAttrs} aria-describedby="${e(id)}-status">${!value?`<option value="" selected>${ui('Choose a local model')}</option>`:''}${localModelOptions(profiles,{task,value})}</select><p id="${e(id)}-status" class="field-help" role="status">${notice}</p><div class="local-actions">${value&&!status.ready?`<a class="button secondary"${marker} href="${e(prepare)}">${ui(status.compatible?'Prepare selected model':'Review selected model')}</a>`:''}<a class="button secondary"${marker} href="${e(add)}">${ui('Add model')}</a><a${marker} href="${e(modelLibraryURL({consumer,task,returnTo,model:value}))}">${ui('My models')}</a></div></div>`;
}

/** Pagination belongs to the canonical inventory, never the first Discover page. */
export async function readLocalModels(client,options){
 const rows=new Map();let offset=0;
 for(;;){
  const page=await client.call('/local-ai/catalog?scope=my&limit=100&offset='+offset,options);
  for(const p of page.profiles||[])rows.set(p.id,p);
  const count=(page.profiles||[]).length,next=(page.offset??offset)+count;
  if(!page.has_more)return {...page,profiles:[...rows.values()]};
  if(!count||next<=offset)throw Error('local_inventory_page_did_not_advance');
  offset=next;
 }
}

// A tab-scoped return buffer contains draft input only, never model inventory.
function draftKey(client,consumer,intent){const s=client.session;return s?.installation_id&&s?.project_id?'splime.model-return.v1:'+s.installation_id+':'+s.project_id+':'+consumer+':'+intent:null;}
function storageFailure(error){return ['SecurityError','QuotaExceededError'].includes(error?.name);}
export function saveModelDraft(client,consumer,intent,value){
 const key=draftKey(client,consumer,intent);if(!key||!globalThis.sessionStorage)return;
 try{sessionStorage.setItem(key,JSON.stringify(value,(_key,item)=>typeof item==='number'&&!Number.isFinite(item)?'Invalid number':item));}catch(error){if(!storageFailure(error))throw error;}
}
export function readModelDraft(client,consumer,intent){
 const key=draftKey(client,consumer,intent);if(!key||!globalThis.sessionStorage)return null;
 let raw;try{raw=sessionStorage.getItem(key);}catch(error){if(!storageFailure(error))throw error;return null;}
 if(!raw)return null;
 try{const value=JSON.parse(raw);return value&&typeof value==='object'&&!Array.isArray(value)?value:null;}catch(error){if(!(error instanceof SyntaxError))throw error;return null;}
}
export function clearModelDraft(client,consumer,intent){const key=draftKey(client,consumer,intent);if(key&&globalThis.sessionStorage)try{sessionStorage.removeItem(key);}catch(error){if(!storageFailure(error))throw error;}}
