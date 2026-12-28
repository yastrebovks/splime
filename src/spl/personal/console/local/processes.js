import {ui as interfaceText} from './ui-copy.js';
import {ui} from './ui-copy.js';
import {stepFlow,flowText} from './process-flow.js';
import {answerView,resultAnswerView} from './answer-view.js';
/** Basic process actions over the same versioned owner API used programmatically. */
import {escapeText as e,operationKey} from './client.js';
import {saveModelDraft,readModelDraft,clearModelDraft} from './model-selector.js';
import {filePicker} from './file-picker.js';
import {uploadMedia} from './media-upload.js';
import {t,withDialogue} from './studio-messages.js';
import {savedParameters} from './task-parameters.js';

function measurements(manifest){
 const values=(manifest.entries||[]).filter(v=>v.availability==='ready'&&v.measurement&&Number.isFinite(v.preview?.value));
 if(!values.length)return '';
 return `<dl class="run-values">${values.map(v=>{
  const {language,count}=v.measurement;
  const value=new Intl.NumberFormat(['ru','en','de','fr','es','it','pt','zh','ja','uk'].includes(language)?language:'en',{maximumSignificantDigits:16}).format(v.preview.value);
  return `<div><dt>${e(v.name)}</dt><dd><strong>${e(value)}</strong><small>${e(t('solve.recordCount'))} · ${e(count)}</small></dd></div>`;
 }).join('')}</dl>`;
}
import {fileRule,inputFailure,fieldSchema,valueControl,parseValue,bindingOptions,bindingKey,bindingFrom,nestedValue,setNested,nestedSchema,defaultValue} from './process-inputs.js';
import {icon} from '../icons.js';
const work=k=>t('work.'+k),word=k=>e(work(k));
import {nodeStatus,nodeKind,nodeTitle,processGraphModel,graphView,graphChanges,diffView,clampScale,syncGraphGeometry} from './process-graph.js';
import {renderResults} from './result-renderer.js';
import {inlineSource,sourceCard,sourceFiles,sourceSize} from './source-ux.js';
const clone=x=>structuredClone(x),p=k=>t('process.'+k),label=s=>String(s||'unknown').replaceAll('_',' ');
const btn=(action,text,disabled=false,extra='',primary=false)=>`<button type="button" class="button ${primary?'primary':'secondary'}" data-process="${e(action)}" ${disabled?'disabled':''} ${extra}>${e(text)}</button>`;
const opKey=o=>[o.kind,o.entity||'',o.task||'',o.profile||'',o.version||''].join('|');
const sourceKey=s=>JSON.stringify({source_id:s.id,revision:s.revision});
const emptyGraph=()=>({schema_version:1,fields:[],steps:[],outputs:{},budgets:{seconds:900,tokens:65536,calls:32}});
const pageItems=x=>Array.isArray(x)?x:x?.items||x?.sources||[];
export class ProcessScreen{
 constructor(client,h){this.client=client;this.h=h;this.reset();}
 handles(r){return r==='studio/processes'||r==='studio/sources'||r.startsWith('studio/process/');}
 reset(){this.retire();this.intentKey=null;this.definitions=new Map();this.inputErrors={};this.uploadReceipts=[];this.sourceOffset=0;this.editingSource=null;this.previewOptions={};this.items=[];this.sources=[];this.operations=[];this.graph=null;this.card=null;this.run=null;this.runResults=null;this.inputs={};this.runFilenames={};this.raw={};this.pending=null;this.upload=null;this.sourceDraft={name:'',kind:'text',value:''};this.query='';this.offset=0;this.operationOffset=0;this.name='';this.notice='';this.error='';this.busy=false;this.dirty=false;this.conflictDraft=null;this.presentation=null;this.previousPresentation=null;this.presentationError='';this.presentationOffset=0;this.proposalReview=null;this.validation=null;this.validationGraph=null;this.workspaceTab='process';this.selectedNode=null;this.selectedResult=null;this.selectedVersion=null;this.historyVersion='';this.chatId=null;this.graphScale=1;this.graphSnapshot=false;this.valueNewKeys={};this.editorOpen=false;this.retryReview=false;this.confirmEffectRetry=false;this.reuseRun=null;}
 retire(){this.endTextReview();this.sequence=(this.sequence||0)+1;clearTimeout(this.timer);this.upload?.controller?.abort();}
 intent(){return this.intentKey;}
 remember(){
  if(this.textReview&&!this.sameDraft(this.textReview))this.outdatedText();
  const review=this.proposalReview;
  if(review&&(Object.keys(this.inputErrors||{}).length||review.base!==this.card?.draft_revision||
     review.name!==this.name||JSON.stringify(review.graph)!==JSON.stringify(this.graph)))this.proposalReview=null;
  if(!this.intentKey)return;saveModelDraft(this.client,'process',this.intent(),{graph:this.graph,inputs:this.inputs,runFilenames:this.runFilenames,raw:this.raw,pending:this.pending,sourceDraft:this.sourceDraft,sourceSelection:this.sourceSelection,uploadReceipts:this.uploadReceipts,inputErrors:this.inputErrors,editingSource:this.editingSource,previewOptions:this.previewOptions,baseRevision:this.card?.draft_revision,dirty:this.dirty,name:this.name,conflictDraft:this.conflictDraft,workspaceTab:this.workspaceTab,selectedNode:this.selectedNode,selectedResult:this.selectedResult,graphScale:this.graphScale,runId:this.run?.id});}
 current(owner,seq){return seq===this.sequence&&this.h.owns(owner);}
 async enter(){
  this.retire();const owner=this.h.owner(),seq=this.sequence;this.intentKey=this.h.route().startsWith('studio/process/')?this.h.route().slice(15):this.h.route();this.loading=true;this.busy=false;this.sourcesArchived=false;this.sourceRemoval=null;this.previewLoading=false;this.notice='';this.preview=null;this.previewSource=null;this.error='';this.card=null;this.graph=null;this.run=null;this.reuseRun=null;this.runResults=null;this.review=null;this.pending=null;this.conflictDraft=null;this.inputs={};this.runFilenames={};this.raw={};this.inputErrors={};this.dirty=false;
  let saved;
  try{
   const r=this.h.route(),id=r.startsWith('studio/process/')?r.slice(15):null;
   const params=new URLSearchParams(globalThis.location?.hash?.split('?')[1]||'');this.chatId=params.get('chat');this.taskLimit=this.chatId&&['calls','tokens'].includes(params.get('limit'))?params.get('limit'):null;this.workspaceTab=['conversation','process','results'].includes(params.get('view'))?params.get('view'):'process';this.presentation=null;this.proposalReview=null;this.validation=null;
   const version=params.get('version');
   if(version!==null&&!/^[1-9][0-9]*$/.test(version))throw Error(p('invalidVersion'));
   this.parallelism=1;this.studioLayout='steps';this.moreOpen=false;this.inspecting=false;this.selectedNode=null;this.selectedResult=null;this.graphScale=1;this.valueNewKeys={};this.presentationOffset=0;this.graphSnapshot=false;this.previousPresentation=null;this.selectedVersion=version===null?null:Number(version);if(this.selectedVersion&&!Number.isSafeInteger(this.selectedVersion))throw Error(p('invalidVersion'));
   if(this.selectedVersion)this.intentKey+=':version:'+this.selectedVersion;
   saved=readModelDraft(this.client,'process',this.intent());
   const results=await Promise.all([this.client.call('/sources?limit=100'),this.client.call('/processes/operations?limit=24'),id?this.client.call('/processes/'+id+(this.selectedVersion?'?version='+this.selectedVersion:'')):this.client.call('/processes?offset='+this.offset+'&limit=24')]);
   if(!this.current(owner,seq))return;
   this.sources=pageItems(results[0]);this.sourcesMore=!!results[0]?.has_more;this.operations=pageItems(results[1]);this.operationsMore=!!results[1]?.has_more;this.operationOffset=0;
   if(id){this.card=results[2];this.graph=clone(this.card.graph);this.name=this.card.name;await this.describeSteps(owner,seq);}
   else{this.items=pageItems(results[2]);this.more=!!results[2]?.has_more;}
   if(!this.current(owner,seq))return;
   if(saved){this.workspaceTab=params.get('view')||(params.get('from')==='home'?'process':saved.workspaceTab)||this.workspaceTab;this.selectedNode=saved.selectedNode;this.selectedResult=saved.selectedResult?.processId===this.card?.id?saved.selectedResult:null;this.graphScale=saved.graphScale||1;this.proposalReview=null;this.conflictDraft=saved.conflictDraft||null;this.inputs=saved.inputs||{};this.runFilenames=saved.runFilenames||{};this.raw=saved.raw||{};this.pending=saved.pending||null;this.sourceDraft=saved.sourceDraft||this.sourceDraft;this.sourceSelection=saved.sourceSelection;this.uploadReceipts=saved.uploadReceipts||[];this.inputErrors=saved.inputErrors||{};this.editingSource=saved.editingSource||null;this.previewOptions=saved.previewOptions||{};
    if(!this.selectedVersion&&saved.dirty&&saved.graph){if(saved.baseRevision===this.card?.draft_revision){this.graph=saved.graph;this.name=saved.name;this.dirty=true;}else{this.conflictDraft=saved;this.notice=p('draftConflict');
     // Keep the losing draft intact for Fork. Raw fields from that revision
     // must not overprint the active graph or block its validation.
     this.raw=Object.fromEntries(Object.entries(this.raw).filter(([key])=>key.startsWith('input:')));
     this.inputErrors=Object.fromEntries(Object.entries(this.inputErrors).filter(([key])=>key.startsWith('input:')));}}
   }
   const run=params.get('run')||saved?.runId;if(run&&id){const result=await this.readRun(run);if(result.snapshot?.process_id&&result.snapshot.process_id!==id)throw Error(t('solve.reuseScope'));if(this.current(owner,seq)){this.run=result;this.reuseRun=result.id;this.graphSnapshot=!saved?.dirty;await this.loadRunResults(owner,seq);}}
  }catch(err){if(this.current(owner,seq)&&!this.client.isSessionLoss(err))this.error=err.publicMessage||err.message||p('loadFailed');}
  finally{if(this.current(owner,seq)){this.loading=false;this.h.render();this.schedule();}}
 }
 async describeSteps(owner=this.h.owner(),seq=this.sequence){
  this.definitions=this.definitions||new Map();
  await Promise.all((this.graph?.steps||[]).map(async step=>{const key=opKey(step);if(this.definitions.has(key))return;const body=Object.fromEntries(['kind','entity','task','profile','version'].filter(k=>step[k]!==undefined).map(k=>[k,step[k]]));try{const d=await this.client.call('/processes/describe',{method:'POST',body});if(this.current(owner,seq))this.definitions.set(key,d);}catch(err){if(this.client.isSessionLoss(err))throw err;if(this.current(owner,seq))this.definitions.set(key,{name:step.id,inputs:{properties:{}},outputs:{},error:err.publicMessage||p('unavailable')});}}));
 }
 definition(step){return this.definitions?.get(opKey(step))||this.operations.find(o=>opKey(o)===opKey(step))||{name:step.id,inputs:{properties:{}},outputs:{}};}
 forgetValues(base,removedPath=null,arrayItem=false){for(const store of [this.raw,this.inputErrors]){const replacement={};for(const [key,value] of Object.entries(store)){if(key!==base&&!key.startsWith(base+':')){replacement[key]=value;continue;}if(removedPath===null)continue;let path;try{path=JSON.parse(key.slice(base.length+1));}catch{replacement[key]=value;continue;}const parent=removedPath.slice(0,-1),index=removedPath.at(-1);if(parent.every((part,i)=>path[i]===part)&&path.length>parent.length){if(path[parent.length]===index)continue;if(arrayItem&&typeof path[parent.length]==='number'&&path[parent.length]>index)path[parent.length]--;}replacement[base+':'+JSON.stringify(path)]=value;}for(const key of Object.keys(store))delete store[key];Object.assign(store,replacement);}}
 async request(path,body,accept){
  if(this.busy||this.pending)return;const owner=this.h.owner(),seq=this.sequence;this.busy=true;this.error='';this.pending={path,body};this.remember();this.h.render();
  try{const result=await this.client.call(path,{method:'POST',body});if(!this.current(owner,seq))return;this.pending=null;await accept(result);this.remember();}
  catch(err){if(this.current(owner,seq)&&!this.client.isSessionLoss(err)){if([400,403,404,409,413,422].includes(err.status))this.pending=null;this.error=err.code==='process_reuse_scope'?t('solve.reuseScope'):inputFailure(err)||err.message||p('unknownAcceptance');this.remember();}}
  finally{if(this.current(owner,seq)){this.busy=false;this.h.render();this.schedule();}}
 }
 acceptedCard(card){this.endTextReview();this.card=card;this.graph=clone(card.graph);this.name=card.name;this.dirty=false;this.review=null;this.proposalReview=null;this.raw={};this.notice=p('draftSaved');}
 async checkPending(){
  if(!this.pending||this.busy)return;const command=this.pending,owner=this.h.owner(),seq=this.sequence;this.busy=true;
  try{if(command.path.endsWith('/cancel')){const row=await this.readRun(command.path.split('/')[2]);if(!this.current(owner,seq))return;this.run=row;if(row.cancel_requested||row.end_confirmed||row.state==='cancelling'){this.pending=null;this.notice=p('cancelChecked');}else{this.pendingChecked=true;this.error=p('cancelUnconfirmed');}return;}const endpoint=command.path.startsWith('/sources')?'/sources/receipts/':'/processes/receipts/';const receipt=await this.client.call(endpoint+command.body.operation_id);if(!this.current(owner,seq))return;
   if(receipt){const result=receipt.result||receipt.value||receipt;if(command.path.endsWith('/runs')){const run=await this.readRun(result.id);if(!this.current(owner,seq))return;this.run=run;this.pending=null;this.notice=p('accepted');await this.loadRunResults(owner,seq);this.schedule();}
    else if(result.id&&result.graph){this.acceptedCard(result);this.pending=null;}else if(command.path.startsWith('/sources')){this.pending=null;this.sourceRemoval=null;this.previewRequest=(this.previewRequest||0)+1;this.preview=null;this.previewSource=null;this.previewLoading=false;await this.reloadSources();this.notice=p('accepted');}else{this.notice=p('accepted');this.pending=null;}}
  }catch(err){if(this.current(owner,seq)&&!this.client.isSessionLoss(err)){this.error=err.status===404?p('notAccepted'):err.publicMessage||err.message;this.pendingChecked=err.status===404;}}
  finally{if(this.current(owner,seq)){this.busy=false;this.remember();this.h.render();}}
 }
 changes(){const before=this.card.graph,after=this.graph;return [
  ...before.steps.filter(s=>!after.steps.some(a=>a.id===s.id)).map(s=>({op:'remove_step',id:s.id})),
  ...after.steps.map(s=>before.steps.some(a=>a.id===s.id)?{op:'replace_step',id:s.id,step:s}:{op:'add_step',step:s}),
  {op:'set_fields',fields:after.fields},{op:'set_outputs',outputs:after.outputs},{op:'set_budgets',budgets:after.budgets},...(this.name!==this.card.name?[{op:'rename',name:this.name}]:[])];}
 async reloadSources(){const result=await this.client.call('/sources?offset='+this.sourceOffset+'&limit=100'+(this.sourcesArchived?'&archived=1':''));this.sources=pageItems(result);this.sourcesMore=!!result.has_more;}
 async previewSavedSource(source,{reset=false,automatic=false}={}){const owner=this.h.owner(),seq=this.sequence,request=this.previewRequest=(this.previewRequest||0)+1;if(reset){this.preview=null;this.previewSource=source;this.previewOptions=clone(source.options||{});}this.previewLoading=true;try{const v=await this.client.call('/sources/'+source.id+'/preview',{method:'POST',body:{revision:source.revision,options:this.previewOptions||{}}});if(this.current(owner,seq)&&request===this.previewRequest){this.preview=v;this.previewSource=source;}}catch(err){if(this.current(owner,seq)&&request===this.previewRequest&&!this.client.isSessionLoss(err)){if(automatic)this.notice=p('sourceSaved')+' '+p('previewUnavailable')+' '+(err.publicMessage||err.message);else this.error=err.publicMessage||err.message;}}finally{if(this.current(owner,seq)&&request===this.previewRequest){this.previewLoading=false;this.h.render();}}}
 async readRun(id){const path='/process-runs/'+encodeURIComponent(id);try{return await this.client.call(path+'/workspace');}catch(err){if(err.status!==404)throw err;return await this.client.call(path);}}
 async loadRunResults(owner=this.h.owner(),seq=this.sequence){const id=this.run?.id;if(!id)return;if(this.run.workspace_projection)this.runResults=null;else{const result=await this.client.call('/process-runs/'+id+'/results');if(!this.current(owner,seq)||this.run?.id!==id)return;this.runResults=result;}await this.loadPresentation(owner,seq);}
 async loadPresentation(owner=this.h.owner(),seq=this.sequence){if(!this.run)return;const id=this.run.id;try{const result=await this.client.call('/process-runs/'+id+'/presentation?offset='+(this.presentationOffset||0)+'&limit=12');if(this.current(owner,seq)&&this.run?.id===id)this.presentation=result;}catch(err){if(this.client.isSessionLoss(err))throw err;if(this.current(owner,seq)&&this.run?.id===id){this.presentation=null;this.presentationError=err.status===404?'':err.publicMessage||err.message;}}}
 async refreshRun(){if(!this.run||this.busy)return;const owner=this.h.owner(),seq=this.sequence,id=this.run.id,request=this.runRead=(this.runRead||0)+1;try{const row=await this.readRun(id);if(request===this.runRead&&this.current(owner,seq)&&this.run?.id===id&&!this.busy){this.run=row;await this.loadRunResults(owner,seq);if(this.current(owner,seq)&&this.run?.id===id)this.h.render();}}catch(err){if(this.current(owner,seq)&&!this.client.isSessionLoss(err)){this.error=err.publicMessage||err.message;this.h.render();}}}
 schedule(){clearTimeout(this.timer);if(this.run&&!this.run.end_confirmed&&!this.unconfirmedMcp()&&globalThis.document?.visibilityState!=='hidden'&&this.handles(this.h.route()))this.timer=setTimeout(async()=>{await this.refreshRun();this.schedule();},1500);}
 writeWorkspaceURL(extra={}){if(!this.card)return;const params=new URLSearchParams(globalThis.location?.hash?.split('?')[1]||'');if(this.chatId)params.set('chat',this.chatId);if(this.selectedVersion)params.set('version',String(this.selectedVersion));params.set('view',this.workspaceTab||'process');for(const [key,value] of Object.entries(extra))if(value!==undefined&&value!==null)params.set(key,String(value));globalThis.history?.replaceState(null,'','#studio/process/'+this.card.id+'?'+params);}
 context(output,runId){return {processId:this.card?.id,version:this.selectedVersion||this.run?.snapshot?.process_version||this.card?.saved_version||null,runId:runId||this.run?.id||null,outputId:output||null,chatId:this.chatId||null};}
 graphModel(){const stale=this.run?.workspace_projection?[...new Set([...(this.run.stale_steps||[]),...(this.dirty&&this.card?.graph?graphChanges(this.card.graph,this.graph).affected:[])])]:this.run?.snapshot?.graph&&this.graph?graphChanges(this.run.snapshot.graph,this.graph).affected:[];return processGraphModel({graph:this.graph,validation:this.validation,run:this.run,definitions:s=>this.definition(s),savedView:!!this.selectedVersion,snapshot:!!this.graphSnapshot,dirty:this.dirty&&this.validationGraph!==JSON.stringify(this.graph),stale});}
 captureGraphScroll(root){const viewport=root?.querySelector?.('.process-graph-viewport');return viewport?{left:viewport.scrollLeft,top:viewport.scrollTop}:null;}
 afterRender(root=globalThis.document,scroll=null){
  if(!this.card||!this.graph||!this.handles(this.h.route()))return;
  syncGraphGeometry(root,this.graphModel(),this.graphScale);
  const viewport=root?.querySelector?.('.process-graph-viewport');
  if(viewport&&scroll){if(Number.isFinite(scroll.left))viewport.scrollLeft=scroll.left;if(Number.isFinite(scroll.top))viewport.scrollTop=scroll.top;}
 }
 revealSelection(){
  const vp=globalThis.document?.querySelector?.('.process-graph-viewport');
  const node=vp?.querySelector?.('.process-graph-node.selected');
  if(!node)return;
  const rect=vp.getBoundingClientRect(),box=node.getBoundingClientRect();
  vp.scrollBy({left:box.left-rect.left+(box.width-rect.width)/2,top:box.top-rect.top+(box.height-rect.height)/2});
 }
 endTextReview(){
  clearTimeout(this.textTimer);
  this.textReview=null;this.textToken=null;
 }
 sameDraft(r){
  return this.card?.id===r.entity&&this.card.draft_revision===r.base&&
    this.current(r.owner,r.seq)&&!this.selectedVersion&&JSON.stringify(this.graph)===r.snapshot;
 }
 paintText(r){
  // Only replace the status and actions. Never recreate a composing editor.
  const field=globalThis.document?.getElementById?.('system-editor');
  const details=field?.closest?.('.process-instructions')?.querySelector('[data-instruction-details]');
  if(details&&field.dataset.textTemplate===r.id)
    details.innerHTML=this.instructionDetails(r,this.busy||!!this.pending||!!this.selectedVersion);
 }
 outdatedText(){
  const r=this.textReview;
  clearTimeout(this.textTimer);
  r.change++;r.parts=null;r.error='previewStale';
  this.paintText(r);
 }
 async readText(r){
  const graph=clone(r.graph);
  graph.steps.find(s=>s.id===r.id).system_prompt=r.edited;
  const plan=await this.client.call('/processes/'+r.entity+'/validate',
    {method:'POST',body:{graph,inspect_text:true,expected_revision:r.base}});
  const parts=plan.text_instructions?.[r.id];
  if(!parts||!Array.isArray(parts.additions)||plan.draft_revision!==r.base)
    throw Object.assign(new Error(work('previewStale')),{status:409});
  return parts;
 }
 previewText(r,immediate=false){
  clearTimeout(this.textTimer);
  if(!this.sameDraft(r))return this.outdatedText();
  const change=++r.change;
  r.parts=null;r.error=null;
  this.paintText(r);
  const latest=()=>this.textReview===r&&change===r.change&&this.current(r.owner,r.seq);
  const refresh=async()=>{
   if(!latest())return;
   if(!this.sameDraft(r))return this.outdatedText();
   try{
    const parts=await this.readText(r);
    if(!latest())return;
    if(!this.sameDraft(r))return this.outdatedText();
    r.parts=parts;
   }catch(err){
    if(!latest()||this.client.isSessionLoss(err))return;
    r.error=err.status===409?'previewStale':'previewFailed';
   }
   this.paintText(r);
  };
  if(immediate)return refresh();
  this.textTimer=setTimeout(refresh,140);
 }
 async workspaceAction(action,id){
  if(['select-node','workspace-tab','graph-snapshot','graph-draft','studio-return'].includes(action))
    this.endTextReview();
  if(action==='workspace-tab'){
   this.workspaceTab=['conversation','process','results'].includes(id)?id:'process';
   this.remember();this.writeWorkspaceURL();this.h.render();
   globalThis.document?.getElementById?.('process-tab-'+this.workspaceTab)?.focus();
   return true;
  }

  if(action==='studio-more'){this.moreOpen=!this.moreOpen;this.h.render();return true;}
  if(action==='studio-layout'){
   this.inspecting=false;this.studioLayout=id==='diagram'?'diagram':'steps';
   this.h.render();
   if(this.studioLayout==='diagram')this.revealSelection();
   return true;
  }
  if(action==='studio-return'){
   this.inspecting=false;this.h.render();
   const target=globalThis.document?.querySelector?.('.studio-choice[aria-pressed="true"],.process-graph-node.selected');
   target?.focus({preventScroll:true});target?.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'});
   return true;
  }
  if(action==='select-node'){
   this.inspecting=!!globalThis.matchMedia?.('(max-width:1050px)').matches;
   this.selectedNode=id;this.remember();this.h.render();
   this.revealSelection();
   const box=globalThis.document?.getElementById?.('studio-inspection');
   const column=box?.closest('.studio-split')?.querySelector('.studio-sidebar');
   if(box&&(this.inspecting||!column||column.getBoundingClientRect().bottom<=box.getBoundingClientRect().top+1)){
    box.focus({preventScroll:true});
    const anchor=this.inspecting?box.closest('.studio-workbench'):box;
    const reveal=()=>{if(box.isConnected&&document.activeElement===box)anchor.scrollIntoView({block:'start',behavior:'instant'});};
    reveal();globalThis.requestAnimationFrame?.(reveal);
   }else if(box&&box.getBoundingClientRect().top<0){
    box.scrollIntoView({block:'start',behavior:'instant'});
   }
   return true;
  }
  if(['graph-left','graph-right','graph-up','graph-down'].includes(action)){const viewport=globalThis.document?.querySelector('.process-graph-viewport');viewport?.scrollBy?.({left:action==='graph-left'?-240:action==='graph-right'?240:0,top:action==='graph-up'?-160:action==='graph-down'?160:0});return true;}
  if(['graph-zoom-in','graph-zoom-out','graph-fit'].includes(action)){this.graphScale=action==='graph-fit'?.52:clampScale((this.graphScale||1)+(action==='graph-zoom-in'?.12:-.12));this.remember();this.h.render();this.revealSelection();return true;}
  if(action==='graph-draft'||action==='graph-snapshot'){this.graphSnapshot=action==='graph-snapshot';this.selectedNode=null;this.h.render();return true;}
  if(action==='show-catalog'){this.editorOpen=true;this.workspaceTab='process';this.h.render();const catalog=globalThis.document?.querySelector?.('.process-manual-editor');if(catalog)catalog.open=true;globalThis.document?.querySelector?.('[data-process-key="operation"]')?.focus();return true;}
  if(action==='pin-home'||action==='schedule-process'){const hook=action==='pin-home'?this.h.pinProcess:this.h.scheduleProcess;if(hook)await hook(this.context());else{this.notice='Open the saved process actions to review this exact version. Nothing has run.';this.h.render();}return true;}
  if(action==='validate-plan'){if(!this.graph||this.busy||this.pending)return true;const owner=this.h.owner(),seq=this.sequence;try{const graph=clone(this.graph),plan=await this.client.call('/processes/'+this.card.id+'/validate',{method:'POST',body:{graph}});if(this.current(owner,seq)&&JSON.stringify(this.graph)===JSON.stringify(graph)){this.validation=plan;this.validationGraph=JSON.stringify(graph);this.graphSnapshot=false;this.notice=work('validated');this.h.render();}}catch(err){if(this.current(owner,seq)&&!this.client.isSessionLoss(err)){this.error=err.publicMessage||err.message;this.h.render();}}return true;}
  if(action==='ask-result'){let output=id,runId=this.presentation?.run_id||this.run?.id;try{const selected=JSON.parse(decodeURIComponent(id));if(selected&&typeof selected==='object'){output=selected.output;runId=selected.run;}}catch{}const context=this.context(output,runId);const manifest=[this.presentation,this.previousPresentation].find(m=>m?.run_id===runId);if(manifest)context.version=manifest.process_version;if(this.h.askResult)await this.h.askResult(context);else if(this.chatId){const params=new URLSearchParams({process:context.processId,run:context.runId,output:context.outputId});if(context.version)params.set('version',String(context.version));this.h.open('chat/'+this.chatId+'?'+params);}else{this.workspaceTab='conversation';this.notice='Choose a conversation for this exact result. No message has been sent.';this.selectedResult=context;this.remember();this.writeWorkspaceURL();this.h.render();}return true;}
  if(action==='presentation-next'||action==='presentation-prev'){this.presentationOffset=Math.max(0,(this.presentationOffset||0)+(action==='presentation-next'?12:-12));await this.loadPresentation();this.h.render();return true;}
  if(action==='open-version'){const version=Number(this.historyVersion);if(!Number.isSafeInteger(version)||version<1||version>this.card.saved_version){this.error='Choose an existing saved version.';this.h.render();return true;}const params=new URLSearchParams({version:String(version),view:'process'});if(this.chatId)params.set('chat',this.chatId);this.h.open('studio/process/'+this.card.id+'?'+params);return true;}
  if(['inspect-text','cancel-text','apply-text','edit-text','retry-text'].includes(action)){
   if(this.busy||this.pending||this.selectedVersion)return true;
   const step=this.graph.steps.find(s=>s.id===id&&s.kind==='text');
   if(!step)return true;
   if(action==='inspect-text'){
    this.endTextReview();
    const token=this.textToken={};
    const r={id,entity:this.card.id,owner:this.h.owner(),seq:this.sequence,base:this.card.draft_revision,
      graph:clone(this.graph),snapshot:JSON.stringify(this.graph),edited:step.system_prompt||'',change:0};
    try{
     const parts=await this.readText(r);
     if(token!==this.textToken||!this.sameDraft(r))return true;
     this.textReview=Object.assign(r,{parts,protocol:parts.protocol});
     this.h.render();globalThis.document?.getElementById('system-editor')?.focus();
    }catch(err){if(this.current(r.owner,r.seq)&&token===this.textToken){
     this.error=err.status===409?work('previewStale'):err.publicMessage||p('loadFailed');this.h.render();
    }}
    return true;
   }
   const review=this.textReview;
   if(review?.id!==id)return true;
   if(action==='retry-text'){await this.previewText(review,true);return true;}
   if(action!=='cancel-text'){
    if(!this.sameDraft(review)){this.outdatedText();return true;}
    if(!review.parts||review.protocol)return true;
    const text=action==='edit-text'?review.edited:review.parts.exact?review.parts.proposal:null;
    if(typeof text==='string'&&text!==(step.system_prompt||'')){
     step.system_prompt=text;this.dirty=true;this.remember();
    }
   }
   this.endTextReview();
   this.h.render();globalThis.document?.querySelector('[data-process="inspect-text"]')?.focus();
   return true;
  }
  if(!['review-changes','confirm-changes','dismiss-changes','replace-step','expose-input','add-value-item','remove-value-item'].includes(action))return false;
  if(this.busy||this.pending||this.selectedVersion&&!['add-value-item','remove-value-item'].includes(action))return true;
  if(action==='dismiss-changes'){this.proposalReview=null;this.h.render();return true;}
  if(action==='review-changes'){this.workspaceTab='process';this.writeWorkspaceURL();if(Object.keys(this.inputErrors).length){this.error=Object.values(this.inputErrors)[0];this.h.render();return true;}const owner=this.h.owner(),seq=this.sequence;const review=this.proposalReview={base:this.card.draft_revision,graph:clone(this.graph),name:this.name,diff:graphChanges(this.card.graph,this.graph)};this.remember();this.h.render();try{const plan=await this.client.call('/processes/'+this.card.id+'/validate',{method:'POST',body:{graph:clone(this.graph)}});if(this.current(owner,seq)&&this.proposalReview===review){review.validation=plan;this.h.render();}}catch(err){if(this.current(owner,seq)&&this.proposalReview===review&&!this.client.isSessionLoss(err)){this.proposalReview=null;this.error=err.publicMessage||err.message;this.h.render();}}return true;}
  if(action==='confirm-changes'){const review=this.proposalReview;if(!review||Object.keys(this.inputErrors).length||review.base!==this.card.draft_revision||review.name!==this.name||JSON.stringify(review.graph)!==JSON.stringify(this.graph)){this.error='This draft changed after review. Review the current changes before accepting.';this.h.render();return true;}if(!review.validation?.valid){this.error='Validate and correct the proposed graph before accepting changes.';this.h.render();return true;}this.validation=review.validation;await this.action('apply');return true;}
  if(action==='replace-step'){const step=this.graph.steps.find(s=>s.id===id),op=this.operations[Number(this.operation)];if(!step||!op)return true;const replacement={id:step.id,kind:op.kind,reuse:'never',bindings:Object.fromEntries(Object.entries(step.bindings||{}).filter(([key])=>Object.hasOwn(op.inputs?.properties||{},key))),...Object.fromEntries(['entity','profile','task','version'].filter(k=>op[k]!=null).map(k=>[k,op[k]]))};this.graph.steps[this.graph.steps.indexOf(step)]=replacement;this.definitions.set(opKey(replacement),op);this.dirty=true;this.remember();this.h.render();return true;}
  const context=JSON.parse(decodeURIComponent(id)),step=context.step?this.graph.steps.find(s=>s.id===context.step):null,field=context.input?this.graph.fields.find(f=>f.id===context.input):null;
  if(this.selectedVersion&&step)return true;
  if(action==='expose-input'){if(!step)return true;const schema=clone(this.definition(step).inputs?.properties?.[context.port]||{});let name=(step.id+'_'+context.port).replace(/[^A-Za-z0-9_]/g,'_'),n=1;while(this.graph.fields.some(f=>f.id===name))name+='_'+n++;const type=schema.format==='media-ref'?(schema.type==='array'?'files':'file'):schema.type==='boolean'?'boolean':['number','integer'].includes(schema.type)?'number':['object','array'].includes(schema.type)?'multiline':'text';this.graph.fields.push({id:name,label:schema.title||context.port,type,required:true,value_schema:schema});step.bindings[context.port]={field:name};this.dirty=true;this.remember();this.h.render();return true;}
  const schema=step?this.definition(step).inputs?.properties?.[context.port]||{}:field?fieldSchema(field):null;if(!schema)return true;let value=clone(step?step.bindings?.[context.port]?.value:this.inputs[field.id]);const path=context.path||[];
  if(action==='add-value-item'){const spec=nestedSchema(schema,path),collection=nestedValue(value,path)??defaultValue(spec);if(Array.isArray(collection))collection.push(defaultValue(spec.items||{}));else{const key=(this.valueNewKeys?.[id]||'').trim();if(!key||Object.hasOwn(collection,key)){this.error='Enter a new, distinct field name.';this.h.render();return true;}Object.defineProperty(collection,key,{value:defaultValue(typeof spec.additionalProperties==='object'?spec.additionalProperties:{type:'string'}),enumerable:true,writable:true,configurable:true});}value=setNested(value,path,collection);}
  else{const parent=path.slice(0,-1),key=path.at(-1),collection=nestedValue(value,parent),isArray=Array.isArray(collection);if(isArray)collection.splice(key,1);else if(collection)delete collection[key];value=setNested(value,parent,collection);this.forgetValues(step?step.id+':'+context.port:'input:'+field.id,path,isArray);}
  if(step){step.bindings[context.port]={value};this.dirty=true;}else this.inputs[field.id]=value;this.remember();this.h.render();return true;
 }
 keydown(event){if(!event.isComposing&&event.key==='Escape'&&this.textReview&&event.target.closest?.('.process-instructions')){
  event.preventDefault();this.action('cancel-text',this.textReview.id);return true;
 }const tab=event.target.closest?.('[data-process="workspace-tab"]');if(tab&&['ArrowLeft','ArrowRight','Home','End'].includes(event.key)){event.preventDefault();const tabs=['conversation','process','results'],index=tabs.indexOf(tab.dataset.id),next=event.key==='Home'?0:event.key==='End'?2:(index+(event.key==='ArrowRight'?1:2))%3;this.workspaceTab=tabs[next];this.remember();this.writeWorkspaceURL();this.h.render();globalThis.document?.getElementById('process-tab-'+tabs[next])?.focus();return true;}const node=event.target.closest?.('[data-process="select-node"]');if(node&&['ArrowDown','ArrowUp','Home','End'].includes(event.key)){event.preventDefault();const list=node.closest?.('.studio-index-list'),nodes=list?Array.from(list.querySelectorAll('.studio-choice'),el=>({id:el.dataset.id})):this.graphModel().nodes,index=nodes.findIndex(n=>n.id===node.dataset.id),next=event.key==='Home'?0:event.key==='End'?nodes.length-1:Math.max(0,Math.min(nodes.length-1,index+(event.key==='ArrowDown'?1:-1)));if(nodes[next]){this.selectedNode=nodes[next].id;this.remember();this.h.render();Array.from(globalThis.document?.querySelectorAll('[data-process="select-node"]')||[]).find(n=>n.dataset.id===this.selectedNode)?.focus();}return true;}return false;}
 update(target){
  if(target.id==='studio-branches'){this.parallelism=Number(target.value);return true;}
  if(target.id==='remote-run-grant'){
   if(this.error===t('solve.remoteCheck')){this.error='';this.h.render();}
   return true;
  }
  const d=target.dataset;if(!d)return false;
  if(d.textTemplate&&d.textTemplate===this.textReview?.id){
   const r=this.textReview;
   if(!r.protocol&&r.edited!==target.value){r.edited=target.value;this.previewText(r);}
   return true;
  }
  if(d.inputContract&&!this.selectedVersion){
   const field=this.graph.fields.find(f=>f.id===d.inputContract);
   if(!field||this.card.graph.fields.find(f=>f.id===field.id)?.file_contract?.mode==='table')return false;
   const names=target.value.split(/\r?\n/).filter(x=>x.trim());
   field.file_contract=names.length?{mode:'table',format:'delimited',columns:names,options:{separator:',',encoding:'utf-8-sig',header_row:0}}:{mode:'any'};
   this.dirty=true;this.remember();return true;
  }
  if(d.processPropertyKey){this.valueNewKeys||={};this.valueNewKeys[d.processPropertyKey]=target.value;return true;}
  if(d.processKey){const key=d.processKey;if(key==='name')this.name=target.value;else if(key==='query')this.query=target.value;else if(key.startsWith('source.'))this.sourceDraft[key.slice(7)]=target.value;else if(key==='sourceSelection')this.sourceSelection=target.value;else if(key==='historyVersion')this.historyVersion=target.value;else if(key==='newInput')this.newInput=target.value;else if(key==='newInputType')this.newInputType=target.value;else if(key==='operation')this.operation=target.value;else if(key==='newOutput')this.newOutput=target.value;else if(key==='outputStep')this.outputStep=target.value;else if(key.startsWith('budget.')){this.graph.budgets[key.slice(7)]=Number(target.value);this.dirty=true;}if(key==='name'&&this.graph)this.dirty=true;this.remember();this.h.render();return true;}
  if(d.processBinding){const step=this.graph.steps.find(s=>s.id===d.step);step.bindings[d.port]=bindingFrom(target.value,step.bindings?.[d.port]);this.forgetValues(step.id+':'+d.port);this.dirty=true;this.remember();this.h.render();return true;}
  if(d.processValue){const step=this.graph.steps.find(s=>s.id===d.step);if(!step)return false;const path=JSON.parse(d.processPath||'[]'),schema=nestedSchema(this.definition(step).inputs?.properties?.[d.port]||{},path),base=step.id+':'+d.port,key=base+(path.length?':'+JSON.stringify(path):'');this.raw[key]=target.value;try{const value=parseValue(target.value,schema);if(value===undefined&&!path.length)delete step.bindings[d.port];else step.bindings[d.port]={value:setNested(step.bindings[d.port]?.value,path,value)};delete this.inputErrors[key];this.error='';}catch(err){this.inputErrors[key]=err.message;this.error=err.message;}this.dirty=true;this.remember();this.h.render();return true;}
  if(d.processRunInput){if(d.processSourceInput){delete this.runFilenames[d.processRunInput];const upload=globalThis.document?.getElementById?.('run-'+d.processRunInput+'-file');if(upload)upload.value='';}const f=this.graph.fields.find(f=>f.id===d.processRunInput);if(!f)return false;const path=JSON.parse(d.processPath||'[]'),base='input:'+f.id,key=base+(path.length?':'+JSON.stringify(path):'');this.raw[key]=target.value;try{this.inputs[f.id]=d.processSourceInput?(target.value?JSON.parse(target.value):undefined):setNested(this.inputs[f.id],path,parseValue(target.value,nestedSchema(fieldSchema(f),path)));delete this.inputErrors[key];this.error='';}catch(err){this.inputErrors[key]=err.message;this.error=path.length?err.message:'';}this.remember();this.h.render();return true;}
  if(d.processPreview){const k=d.processPreview,v=target.value;if(v==='')delete this.previewOptions[k];else this.previewOptions[k]=k==='header_row'?Number(v):k==='columns'?v.split(',').map(x=>x.trim()).filter(Boolean):v;this.remember();this.h.render();return true;}
  if(d.processConfirmRetry){this.confirmEffectRetry=target.checked;this.h.render();return true;}
  if(d.processReuse){this.graph.steps.find(s=>s.id===d.processReuse).reuse=target.value;this.dirty=true;this.remember();this.h.render();return true;}
  return false;
 }
 async action(action,id){
  if(await this.workspaceAction(action,id))return;
  if(action==='check'){await this.checkPending();return;}
  if(action==='retry-command'&&this.pendingChecked){const old=this.pending;this.pending=null;this.pendingChecked=false;await this.request(old.path,old.body,async result=>{if(old.path.endsWith('/runs'))this.run=result;else if(result.graph)this.acceptedCard(result);else await this.reloadSources();});return;}
  if(this.busy||this.pending)return;
  if(action==='source-view'){this.sourcesArchived=id==='removed';this.sourceOffset=0;this.sourceRemoval=null;this.previewRequest=(this.previewRequest||0)+1;this.previewLoading=false;this.preview=null;this.previewSource=null;await this.reloadSources();this.h.render();return;}
  if(action==='remove-source'||action==='remove-source-file'){const [sourceId,index]=id.split(':'),source=this.sources.find(s=>s.id===sourceId),file=source&&index!==undefined?sourceFiles(source)[Number(index)]:null;if(!source||index!==undefined&&!file)return;this.sourceRemoval={id:source.id,revision:source.revision,...(file?{file}:{})};this.h.render();return;}
  if(action==='dismiss-remove-source'){this.sourceRemoval=null;this.h.render();return;}
  if(action==='confirm-remove-source'||action==='restore-source'){const source=this.sources.find(s=>s.id===id),removal=this.sourceRemoval;if(!source||action==='confirm-remove-source'&&(!removal||removal.id!==id||removal.revision!==source.revision))return;
   const files=sourceFiles(source).filter(file=>file.media_ref!==removal?.file?.media_ref);
   const changed=action==='confirm-remove-source'&&removal.file&&files.length;
   const path=changed?'/sources':'/sources/'+id+'/presentation';
   const body=changed?{operation_id:operationKey(),id,expected_revision:source.revision,name:source.name,options:source.options||{},kind:files.length===1?'file':'files',...(files.length===1?{media_ref:files[0].media_ref}:{items:files.map(file=>file.media_ref)})}:{operation_id:operationKey(),expected_revision:source.revision,expected_presentation_revision:source.presentation_revision||0,action:action==='restore-source'?'restore':'archive'};
   await this.request(path,body,async()=>{this.sourceRemoval=null;if(this.previewSource?.id===id){this.preview=null;this.previewSource=null;}await this.reloadSources();this.notice=p(action==='restore-source'?'sourceRestored':changed?'fileRemoved':'sourceRemoved');});return;}
  if(action==='close-preview'){this.previewRequest=(this.previewRequest||0)+1;this.previewLoading=false;this.preview=null;this.previewSource=null;this.h.render();return;}
  if(this.selectedVersion&&['apply','save','add-step','remove-step','add-input','remove-input','add-output','remove-output','validate'].includes(action)){this.notice=p('pinnedHelp');this.h.render();return;}
  if(['apply','save','run'].includes(action)&&Object.keys(this.inputErrors).length){this.error=Object.values(this.inputErrors)[0];this.h.render();return;}
  if(action==='source-next'||action==='source-prev'){this.sourceOffset=Math.max(0,this.sourceOffset+(action==='source-next'?100:-100));await this.reloadSources();this.h.render();return;}
  if(action==='reload'){await this.enter();return;}
  if(action==='fork-conflict'){const saved=this.conflictDraft;if(!saved)return;await this.request('/processes',{operation_id:operationKey(),name:(saved.name||this.name)+' copy',graph:clone(saved.graph)},async card=>{this.conflictDraft=null;this.h.open('studio/process/'+card.id);});return;}
  if(action==='new'){await this.request('/processes',{operation_id:operationKey(),name:this.name||p('new'),graph:emptyGraph()},async card=>{this.h.open('studio/process/'+card.id);});return;}
  if(action==='search'||action==='more-operations'){const offset=action==='search'?0:this.operationOffset+24,owner=this.h.owner(),seq=this.sequence;try{const r=await this.client.call('/processes/operations?q='+encodeURIComponent(this.query)+'&offset='+offset+'&limit=24');if(this.current(owner,seq)){this.operations=pageItems(r);this.operationOffset=offset;this.operationsMore=!!r.has_more;this.operation='';this.h.render();}}catch(err){if(this.current(owner,seq)&&!this.client.isSessionLoss(err)){this.error=err.publicMessage||err.message;this.h.render();}}return;}
  if(action==='page-next'||action==='page-prev'){this.offset=Math.max(0,this.offset+(action==='page-next'?24:-24));await this.enter();return;}
  if(action==='add-step'){const op=this.operations[Number(this.operation)];if(!op)return;let n=1;while(this.graph.steps.some(s=>s.id==='step_'+n))n++;const step={id:'step_'+n,kind:op.kind,bindings:{},reuse:'never',...Object.fromEntries(['entity','profile','task','version'].filter(k=>op[k]!=null).map(k=>[k,op[k]]))};this.graph.steps.push(step);this.definitions=this.definitions||new Map();this.definitions.set(opKey(step),op);this.dirty=true;}
  if(action==='remove-step'){this.graph.steps=this.graph.steps.filter(s=>s.id!==id);for(const key of Object.keys(this.raw).filter(k=>k.startsWith(id+':')))this.forgetValues(key.split(':').slice(0,2).join(':'));this.dirty=true;}
  if(action==='add-input'){const name=(this.newInput||'').trim();if(!/^[A-Za-z_][A-Za-z0-9_]*$/.test(name)||this.graph.fields.some(f=>f.id===name)){this.error=p('inputName');this.h.render();return;}const kind=this.newInputType||'text',schema=kind==='json'?{type:'object'}:undefined;this.graph.fields.push({id:name,label:name,type:kind==='json'?'multiline':kind,required:true,...(schema?{value_schema:schema}:{})});this.newInput='';this.dirty=true;}
  if(action==='remove-input'){this.graph.fields=this.graph.fields.filter(f=>f.id!==id);this.forgetValues('input:'+id);this.dirty=true;}
  if(action==='add-output'){const [step,...port]=(this.outputStep||'').split(':'),name=this.newOutput?.trim()||port.join('_');const producer=this.graph.steps.find(s=>s.id===step),schema=this.definition(producer||{}).outputs?.[port.join(':')];if(!/^[A-Za-z_][A-Za-z0-9_]*$/.test(name)||!schema){this.error=p('outputName');this.h.render();return;}this.graph.outputs[name]={schema,binding:{step:{id:step,output:port.join(':')}}};this.dirty=true;}
  if(action==='remove-output'){delete this.graph.outputs[id];this.dirty=true;}
  if(action==='apply'){await this.request('/processes/'+this.card.id+'/commands',{operation_id:operationKey(),expected_revision:this.card.draft_revision,changes:this.changes()},async card=>{this.acceptedCard(card);await this.describeSteps();});return;}
  if(action==='validate'){const owner=this.h.owner(),seq=this.sequence;try{const result=await this.client.call('/processes/'+this.card.id+'/validate',{method:'POST',body:{}});if(this.current(owner,seq)){this.review=result;this.validation=result;this.graphSnapshot=false;this.notice=p('validated');this.h.render();}}catch(err){if(this.current(owner,seq)&&!this.client.isSessionLoss(err)){this.error=err.publicMessage||err.message;this.h.render();}}return;}
  if(action==='save'){await this.request('/processes/'+this.card.id+'/save',{operation_id:operationKey(),expected_revision:this.card.draft_revision},async card=>this.acceptedCard(card));return;}
  if(action==='clone'){await this.request('/processes/'+this.card.id+'/clone',{operation_id:operationKey(),version:this.selectedVersion||this.card.saved_version,name:this.name+' copy'},async card=>this.h.open('studio/process/'+card.id));return;}
  if(action==='run'&&this.upload)return;
  if(action==='run'&&this.selectedVersion){
   const missing=this.graph.fields.find(f=>f.type==='file'&&f.required&&!this.inputs[f.id]);
   if(missing){this.error=t('solve.selectInput')+' · '+missing.label;this.h.render();globalThis.document?.getElementById?.('run-'+missing.id+'-file')?.focus();return;}
  }
  if(action==='run'&&this.run&&!this.run.end_confirmed){this.notice=p('activeRun');this.h.render();return;}
  if(action==='run'){
   const remote=[...new Set(this.externalSteps().map(s=>s.profile))].sort();
   if(remote.length){
    const box=globalThis.document?.getElementById('remote-run-grant');
    if(!box?.checked){
     if(box){box.focus();box.required=true;box.reportValidity();box.required=false;}
     else{this.error=t('solve.remoteCheck');this.h.render();}
     return;
    }
    box.checked=false;
   }
   await this.request('/processes/'+this.card.id+'/runs',{operation_id:operationKey(),...(remote.length?{remote_profiles:remote}:{}),...this.branchLimit(),version:this.selectedVersion||this.card.saved_version,inputs:clone(this.inputs),...(this.reuseRun&&this.run?.id===this.reuseRun&&this.run.snapshot?.process_id===this.card.id?{reuse_run:this.reuseRun}:{})},async run=>{if(this.presentation?.state==='succeeded')this.previousPresentation=this.presentation;this.presentation=null;this.parallelism=1;this.run=run;this.reuseRun=run.id;this.graphSnapshot=true;this.presentationOffset=0;this.presentationError='';this.runResults=null;
   if(this.selectedVersion){this.workspaceTab='results';this.notice='';}
   else this.notice=p('accepted');
   this.writeWorkspaceURL({run:run.id});
   if(run.end_confirmed)await this.loadRunResults();
  });
  if(this.selectedVersion&&this.workspaceTab==='results')globalThis.document?.getElementById?.('process-tab-results')?.focus();
  else if(this.selectedVersion&&this.error)globalThis.document?.querySelector?.('.pinned-inputs .run-feedback')?.focus();
  return;}
  if(['approve-mcp','deny-mcp'].includes(action)){
   const row=this.run?.steps.find(s=>s.child_id===id&&s.mcp_review);if(!row||this.busy)return;
   this.runRead=(this.runRead||0)+1;
   this.error='';
   const owner=this.h.owner(),seq=this.sequence;this.busy=true;this.h.render();
   try{await this.client.call('/experience/external-mcp/'+id+'/decision',{method:'POST',body:{request:row.mcp_review.request,approve:action==='approve-mcp'}});}
   catch(err){if(this.current(owner,seq))this.error=ui('Check the current call status before continuing.');}
   finally{if(this.current(owner,seq)){this.busy=false;await this.refreshRun();if(this.current(owner,seq)){this.h.render();this.schedule();}}}
   return;
  }
  if(action==='status'){await this.refreshRun();return;}
  if(action==='retry'){this.retryReview=true;this.confirmEffectRetry=false;this.h.render();return;}
  if(action==='dismiss-retry'){this.retryReview=false;this.h.render();return;}
  if(action==='cancel'||action==='confirm-retry'){await this.request('/process-runs/'+this.run.id+'/'+(action==='confirm-retry'?'retry':action),action==='cancel'?{}:{operation_id:operationKey(),confirm_effect_retry:!!this.confirmEffectRetry},async run=>{this.run=run;this.retryReview=false;});return;}
  if(action==='replace-source'){const owner=this.h.owner(),seq=this.sequence;const source=await this.client.call('/sources/'+id);if(this.current(owner,seq)){this.editingSource={id:source.id,revision:source.revision};this.sourceDraft={name:source.name,kind:['text','json'].includes(source.kind)?source.kind:'text',value:source.kind==='json'?JSON.stringify(source.value,null,2):source.kind==='text'?source.value:''};this.previewOptions=source.options||{};this.notice=p('replaceHelp');this.remember();this.h.render();}return;}
  if(action==='new-source'){this.editingSource=null;this.sourceDraft={name:'',kind:'text',value:''};this.previewOptions={};this.remember();this.h.render();return;}
  if(action==='save-source'){let payload;try{payload=inlineSource(this.sourceDraft.value);}catch(err){this.error=err.message;this.h.render();return;}await this.request('/sources',{operation_id:operationKey(),name:this.sourceDraft.name||p('source'),...payload,...(this.editingSource?{id:this.editingSource.id,expected_revision:this.editingSource.revision}:{}),options:{}},async saved=>{await this.reloadSources();this.editingSource=null;this.sourceDraft={name:'',kind:'text',value:''};this.notice=p('sourceSaved');await this.previewSavedSource(saved,{reset:true,automatic:true});});return;}
  if(action==='save-preview-options'){const source=this.previewSource;if(!source?.artifact?.media_ref)return;await this.request('/sources',{operation_id:operationKey(),id:source.id,expected_revision:source.revision,name:source.name,kind:'file',media_ref:source.artifact.media_ref,options:clone(this.previewOptions)},async()=>{await this.reloadSources();this.preview=null;this.previewSource=null;this.notice=p('sourceSaved');});return;}
  if(action==='preview-source'){const source=this.sources.find(s=>s.id===id);if(!source)return;await this.previewSavedSource(source,{reset:this.previewSource?.id!==id});return;}
  if(action==='cancel-upload'){this.upload?.controller.abort();if(this.upload)this.upload.cancelled=true;return;}
  this.review=null;this.remember();this.h.render();
 }
 async runFile(id,file){
  if(!file||this.busy||this.pending||this.upload)return;
  const owner=this.h.owner(),seq=this.sequence,controller=new AbortController();
  this.upload={controller,filename:file.name};this.error='';this.h.render();
  try{
   const result=await uploadMedia(this.client,file,{purpose:'source',operation:operationKey(),signal:controller.signal});
   if(!this.current(owner,seq))return;
   this.inputs[id]=result.media_ref;this.runFilenames[id]=file.name;delete this.raw['input:'+id];delete this.inputErrors['input:'+id];
   this.remember();
  }catch(err){if(this.current(owner,seq)&&!this.client.isSessionLoss(err))this.error=err.publicMessage||err.message;}
  finally{if(this.current(owner,seq)){this.upload=null;this.h.render();}}
 }
 externalSteps(){return this.graph.steps.filter(s=>s.kind==='text'&&s.profile?.startsWith('remote_'));}
 remoteReview(){
  const steps=this.externalSteps();
  if(!steps.length)return '';
  return `<section class="remote-review"><strong>${e(t('solve.executor'))}</strong>
   <ul>${steps.map(s=>`<li>${e(s.id)} · ${e(this.definition(s).name)} · ${e(Object.keys(s.bindings||{}).join(', '))}</li>`).join('')}</ul>
   <label class="remote-opt"><input type="checkbox" id="remote-run-grant">${e(t('solve.remoteRun'))}</label></section>`;
 }
 branchLimit(){
  const limit=Number(globalThis.document?.getElementById?.('studio-branches')?.value);
  return Number.isInteger(limit)&&limit>1&&limit<=this.card?.branch_limit?{parallelism:limit}:{};
 }
 branchOptions(){
  const limit=this.card?.branch_limit;
  if(!Number.isInteger(limit)||limit<2)return '';
  return `<label>${e(ui('Maximum concurrent branches'))}<select id="studio-branches" aria-describedby="branch-help"><option value="1">${e(ui('One at a time'))}</option>${[2,3,4].filter(n=>n<=limit).map(n=>`<option value="${n}" ${this.parallelism===n?'selected':''}>${n}</option>`).join('')}</select></label>
   <small id="branch-help">${e(ui('Only independent Functions without side effects or model access can overlap. Later steps wait for all their inputs.'))}</small>`;
 }
 runInputs(){
  return this.graph.fields.map(f=>{
   const id=e(f.id),name=e(f.label),file=f.type==='file';
   if(!file&&f.type!=='files'){
    const issue=this.inputErrors['input:'+f.id];
    const attrs=`data-process-run-input="${id}"`+(issue?` aria-invalid="true" aria-describedby="run-error-${id}"`:'');
    return `<label>${name}${valueControl(fieldSchema(f),this.inputs[f.id]??f.default,attrs,this.raw['input:'+f.id],{input:f.id,raws:this.raw,rawKey:'input:'+f.id})}
     ${issue?`<span class="local-error" id="run-error-${id}" role="alert">${e(issue)}</span>`:''}</label>`;
   }
   const value=this.inputs[f.id],selected=!!value&&typeof value==='object',uploaded=this.runFilenames?.[f.id];
   const candidates=this.sources.filter(s=>s.kind===f.type);
   // A saved revision may be older than the catalogue page. Keep its
   // identity visible without offering other unverified inputs.
   if(selected&&typeof value.source_id==='string'&&Number.isSafeInteger(value.revision)&&
      !candidates.some(s=>s.id===value.source_id&&s.revision===value.revision)){
    const source=this.sources.find(s=>s.id===value.source_id);
    candidates.unshift({id:value.source_id,revision:value.revision,name:source?.name||f.label});
   }
   const locked=this.busy||this.upload||this.pending;
   return `<div class="process-run-field" data-render-key="run-${id}">
    ${file?`<label>${this.selectedVersion&&f.label===f.id&&this.graph.fields.length===1?'':name+' · '}${e(t('solve.fromDisk'))}${filePicker(`id="run-${id}-file" data-run-file="${id}" ${locked?'disabled':''}`)}</label>
    ${uploaded?`<p role="status" class="run-filename">${e(uploaded)}</p>`:''}
    ${fileRule(f)}
    ${!this.selectedVersion&&!f.file_contract?`<label>${e(t('solve.changeRule'))} · CSV (UTF-8)<textarea data-input-contract="${id}" placeholder="${e(t('solve.colOne'))}"></textarea></label>`:''}`:''}
    <details ${selected||!file?'open':''}><summary>${e(file?t('solve.useSource'):f.label)}</summary>
    <label>${name}<select data-process-run-input="${id}" data-process-source-input="1" ${locked?'disabled':''}><option value="">${e(p('chooseSource'))}</option>${candidates.map(s=>`<option value="${e(sourceKey(s))}" ${value?.source_id===s.id&&value?.revision===s.revision?'selected':''}>${e(s.name)} · ${e(p('version'))} ${e(s.revision)}</option>`).join('')}</select></label></details></div>`;
  }).join('');
 }
 async files(files){
  if(this.busy||this.pending||this.upload)return;const owner=this.h.owner(),seq=this.sequence;this.upload={controller:new AbortController(),completed:0,total:Array.from(files).reduce((n,f)=>n+f.size,0)};this.error='';this.h.render();const refs=[];
  try{for(const file of files){const key=[file.name,file.size,file.lastModified].join(':');let hint=this.uploadReceipts.find(r=>r.key===key);if(!hint){hint={key,operation:operationKey(),filename:file.name,bytes:file.size};this.uploadReceipts.push(hint);this.remember();}const operation=hint.operation;this.upload.operation=operation;const media=await uploadMedia(this.client,file,{purpose:'source',operation,signal:this.upload.controller.signal,progress:(done,total)=>{if(this.current(owner,seq)){this.upload.progress=done;this.upload.fileTotal=total;this.upload.filename=file.name;this.h.render();}}});refs.push(media.media_ref||media.ref||media);hint.completed=true;this.remember();if(!this.current(owner,seq))return;}
   this.upload=null;await this.request('/sources',{operation_id:operationKey(),name:this.sourceDraft.name||Array.from(files).map(f=>f.name).join(', '),...(this.editingSource?{id:this.editingSource.id,expected_revision:this.editingSource.revision}:{}),options:this.editingSource?this.previewOptions:{},kind:refs.length===1?'file':'files',...(refs.length===1?{media_ref:refs[0]}:{items:refs})},async saved=>{await this.reloadSources();this.editingSource=null;this.sourceDraft={name:'',kind:'text',value:''};const picker=globalThis.document?.getElementById?.('process-source-files');if(picker)picker.value='';this.notice=p('sourceSaved');await this.previewSavedSource(saved,{reset:true,automatic:true});});
  }catch(err){if(this.current(owner,seq)&&!this.client.isSessionLoss(err)){this.error=err.name==='AbortError'?p('uploadPaused'):err.publicMessage||err.message;}}
  finally{if(this.current(owner,seq)){this.upload=null;this.h.render();}}
 }
 tabs(){return `<nav class="local-tabs" aria-label="${interfaceText("Studio views")}"><a href="#studio">${e(p('presets'))}</a><a href="#studio?view=archived">${e(t('studio.archived'))}</a><a href="#studio/processes" ${this.h.route()!=='studio/sources'?'aria-current="page"':''}>${e(p('processes'))}</a><a href="#studio/sources" ${this.h.route()==='studio/sources'?'aria-current="page"':''}>${e(p('sources'))}</a></nav>`;}
 sourcePage(){const locked=this.busy||!!this.pending||!!this.upload,previewBusy=locked||this.previewLoading;return `<section class="local-card source-composer" data-render-key="source-composer"><h2>${e(this.editingSource?p('replace'):p('addSource'))}</h2><p>${e(p('sourceHelp'))}</p>${this.editingSource?`<p role="status">${e(p('replaceHelp'))} · ${e(p('version'))} ${e(this.editingSource.revision)}</p><div class="local-actions">${btn('new-source',p('newSource'))}</div>`:''}<fieldset class="process-edit-lock local-form" ${locked?'disabled':''}><legend class="sr-only">${e(p('source'))}</legend><label>${e(p('name'))}<input data-process-key="source.name" value="${e(this.sourceDraft.name)}" placeholder="${e(p('sourceNameHint'))}"></label><label class="source-file-picker">${e(p('chooseFiles'))}${filePicker('id="process-source-files" data-process-files multiple')}<span class="field-help">${e(p('sourceUploadHelp'))}</span></label><label>${e(p('valueOptional'))}<textarea data-process-key="source.value" placeholder="${e(p('sourceValueHint'))}">${e(this.sourceDraft.value)}</textarea><span class="field-help">${e(p('sourceValueHelp'))}</span></label><div class="local-actions">${btn('save-source',p('saveValue'),locked||!this.sourceDraft.value.trim(),'',true)}</div></fieldset>${this.upload?`<section class="source-upload" role="status"><strong>${e(this.upload.filename||p('uploading'))}</strong><p>${e(sourceSize(this.upload.progress||0))} / ${e(sourceSize(this.upload.fileTotal||this.upload.total))}</p><progress value="${e(this.upload.progress||0)}" max="${e(this.upload.fileTotal||this.upload.total||1)}" aria-label="${e(p('uploading'))}"></progress><div class="local-actions">${btn('cancel-upload',p('pauseUpload'))}</div></section>`:''}</section><section class="local-card source-library"><header class="source-library-heading"><div><h2>${e(p('savedSources'))}</h2><p class="field-help">${e(p('sourceNamesHelp'))}</p></div><div class="local-actions" role="group" aria-label="${e(p('sourceViews'))}">${btn('source-view',p('activeSources'),locked,`data-id="active" aria-pressed="${!this.sourcesArchived}"`)}${btn('source-view',p('removed'),locked,`data-id="removed" aria-pressed="${!!this.sourcesArchived}"`)}</div></header><div class="source-card-grid">${this.sources.length?this.sources.map(source=>sourceCard(source,{button:btn,busy:previewBusy,removal:this.sourceRemoval,preview:this.previewSource?.id===source.id})).join(''):`<p>${e(this.sourcesArchived?p('noRemovedSources'):p('noSources'))}</p>`}</div>${this.sourcesMore||this.sourceOffset?`<nav class="local-actions">${this.sourceOffset?btn('source-prev',p('previous'),locked):''}${this.sourcesMore?btn('source-next',p('next'),locked):''}</nav>`:''}</section>${this.previewLoading?`<p role="status">${e(p('previewLoading'))} ${e(this.previewSource?.name||'')}</p>`:''}${this.previewView()}`;}

 previewView(){
  const v=this.preview;if(!v)return '';const options=this.previewOptions||{},option=(key,title,choices)=>`<label>${e(title)}<select data-process-preview="${key}"><option value="">${interfaceText("Choose explicitly")}</option>${choices.map(([value,name])=>`<option value="${e(value)}" ${options[key]===value?'selected':''}>${e(name)}</option>`).join('')}</select></label>`;
  const media=this.previewSource?.artifact?.media_ref;const content=v.kind==='image'&&media?`<img class="process-source-image" src="/personal/v1/media/${encodeURIComponent(media)}" alt="${e(this.previewSource.name)}">`:v.kind==='audio'&&media?`<audio controls src="/personal/v1/media/${encodeURIComponent(media)}"></audio>`:v.kind==='opaque'?`<p>${e(p('opaque'))}</p>`:v.kind==='table'?`<div class="personal-table-scroll" role="region" tabindex="0" aria-label="${interfaceText("Table preview")}"><table><thead><tr>${(v.columns||[]).map(c=>`<th scope="col">${e(c.name)}</th>`).join('')}</tr></thead><tbody>${(v.rows||[]).map(row=>`<tr>${row.map(cell=>`<td>${e(cell===null?'':typeof cell==='object'?JSON.stringify(cell):cell)}</td>`).join('')}</tr>`).join('')}</tbody></table></div><p>${e(v.sampled_rows||0)} sampled rows${v.truncated?' · preview truncated':''}</p>`:v.kind==='files'?`<ul>${(v.items||[]).map(item=>`<li>${e(item.filename||item.name||'File')} <a href="/personal/v1/media/${encodeURIComponent(item.media_ref)}" download>${e(p('download'))}</a></li>`).join('')}</ul>`:`<pre class="process-data">${e(v.text??JSON.stringify(v.value??v,null,2))}</pre>`;
  return `<section class="local-card source-preview" data-render-key="source-preview-${e(this.previewSource?.id)}"><header class="source-library-heading"><h2>${e(this.previewSource?.name)} · ${e(p('preview'))}</h2>${btn('close-preview',p('closePreview'))}</header><p>${e(p('version'))} ${e(v.revision??this.previewSource?.revision)} · ${e(p('previewBounded'))}${v.truncated?' · Truncated':''}</p>${v.kind==='table'?`<details open><summary>${e(p('previewOptions'))}</summary><div class="local-form">${v.sheets?option('sheet','Worksheet',v.sheets.map(s=>[s,s])):''}<label>${interfaceText("Header row (starts at 0)")}<input inputmode="numeric" data-process-preview="header_row" value="${e(options.header_row??'')}"></label><label>${interfaceText("Columns (comma-separated names)")}<input data-process-preview="columns" value="${e((options.columns||[]).join(', '))}"></label>${option('separator','CSV separator',[[',','Comma'],[';','Semicolon'],['\t','Tab'],['|','Pipe']])}<label>${interfaceText("Text encoding")}<input data-process-preview="encoding" value="${e(options.encoding||'')}" placeholder="${interfaceText("utf-8-sig")}"></label>${option('date_format','Date convention',[['iso','ISO'],['dmy','Day / month / year'],['mdy','Month / day / year'],['excel1900','Excel 1900'],['excel1904','Excel 1904']])}${option('decimal','Decimal convention',[['.','Point'],[',','Comma']])}<label>${interfaceText("Time column")}<input data-process-preview="time_column" value="${e(options.time_column??'')}"></label>${btn('preview-source',p('applyPreview'),this.busy,`data-id="${e(this.previewSource.id)}"`)}</div></details>`:''}${(v.issues||[]).map(i=>`<p class="local-message" role="status">${e(i.message)}</p>`).join('')}${content}${media&&v.kind==='table'?btn('save-preview-options',p('saveOptions'),this.busy||!!this.pending):''}${media?`<p><a class="button secondary" href="/personal/v1/media/${encodeURIComponent(media)}" download>${e(p('download'))}</a></p>`:''}<details><summary>${e(p('technical'))}</summary><pre class="process-data">${e(JSON.stringify(v,null,2))}</pre></details></section>`;
 }
 legacyStepPage(step){const d=this.definition(step);return `<article class="local-card process-step" data-render-key="process-step-${e(step.id)}"><div class="local-actions"><h3>${e(d.name||step.id)}</h3>${btn('remove-step',p('remove'),this.busy,`data-id="${e(step.id)}"`)}</div><p>${e(step.id)} · ${e(label(d.state||'saved'))}</p>${d.error?`<p role="alert">${e(d.error)}</p>`:''}<div class="local-form">${Object.entries(d.inputs?.properties||{}).map(([key,schema])=>{const b=step.bindings?.[key],mode=bindingKey(b);return `<fieldset><legend>${e(schema.title||(key==='task'&&step.kind==='text'?work('instruction'):key))}${d.inputs.required?.includes(key)?' *':''}</legend><label>${e(p('takeFrom'))}<select data-process-binding="1" data-step="${e(step.id)}" data-port="${e(key)}">${bindingOptions(this.graph,step.id,s=>this.definition(s)).map(([value,name])=>`<option value="${e(value)}" ${value===mode?'selected':''}>${e(name)}</option>`).join('')}</select></label>${mode==='value'?`<label>${e(p('value'))}${valueControl(schema,b?.value,`data-process-value="1" data-step="${e(step.id)}" data-port="${e(key)}"`,this.raw[step.id+':'+key])}</label>`:''}</fieldset>`;}).join('')}<label>${e(p('reuse'))}<select data-process-reuse="${e(step.id)}">${[['never',p('never')],['pure',p('pure')],['snapshot',p('snapshot')]].map(([v,n])=>`<option value="${v}" ${step.reuse===v?'selected':''}>${e(n)}</option>`).join('')}</select></label></div><details><summary>${e(p('technical'))}</summary><pre class="process-data">${e(JSON.stringify({definition:d,step},null,2))}</pre></details></article>`;}
 legacyEditorPage(){if(this.selectedVersion)return this.pinnedPage();const blocked=this.busy||!!this.pending,outputChoices=this.graph.steps.flatMap(s=>Object.keys(this.definition(s).outputs||{}).map(k=>[s.id+':'+k,s.id+' · '+k]));return `<fieldset class="process-edit-lock" ${blocked?'disabled':''}><legend class="sr-only">${e(p('processes'))}</legend><a href="#studio/processes">${e(p('back'))}</a><section class="local-card"><div class="local-form"><label>${e(p('name'))}<input data-process-key="name" value="${e(this.name)}"></label></div><p>${e(p('draft'))} ${e(this.card.draft_revision)} · ${e(p('saved'))} ${e(this.card.saved_version||p('notSaved'))}</p><p>${e(p('sequential'))}</p><div class="local-actions">${btn('apply',p('apply'),blocked||!this.dirty,'',true)}${btn('validate',p('validate'),blocked||this.dirty)}${btn('save',p('save'),blocked||this.dirty)}${btn('clone',p('clone'),blocked||!this.card.saved_version)}</div>${this.review?`<details open><summary>${e(p('review'))}</summary><pre class="process-data">${e(JSON.stringify(this.review,null,2))}</pre></details>`:''}</section><section class="local-card"><h2>${e(p('publicInputs'))}</h2>${this.graph.fields.map(f=>`<div class="local-actions">${e(f.label)} · ${e(f.type)} ${btn('remove-input',p('remove'),blocked,`data-id="${e(f.id)}"`)}</div>`).join('')}<div class="local-form"><label>${e(p('inputNameLabel'))}<input data-process-key="newInput" value="${e(this.newInput||'')}"></label><label>${e(p('type'))}<select data-process-key="newInputType">${['text','number','boolean','json','file','files'].map(k=>`<option ${k===(this.newInputType||'text')?'selected':''}>${k}</option>`).join('')}</select></label>${btn('add-input',p('addInput'),blocked)}</div></section><section class="local-card"><h2>${e(p('operations'))}</h2><div class="local-form"><label>${e(p('search'))}<input data-process-key="query" value="${e(this.query)}"></label>${btn('search',p('search'),blocked)}<label>${e(p('operation'))}<select data-process-key="operation"><option value="">${e(p('chooseOperation'))}</option>${this.operations.map((o,i)=>`<option value="${i}" ${String(i)===this.operation?'selected':''}>${e(o.name)} · ${e(label(o.kind))} · ${e(label(o.state))}</option>`).join('')}</select></label><div class="local-actions">${btn('add-step',p('addStep'),blocked)}${this.operationsMore?btn('more-operations',p('next'),blocked):''}</div></div></section><section class="local-section-stack" aria-label="${e(p('steps'))}">${this.graph.steps.length?this.graph.steps.map(s=>this.stepPage(s)).join(''):`<p>${e(p('noSteps'))}</p>`}</section><section class="local-card"><h2>${e(p('publicOutputs'))}</h2>${Object.entries(this.graph.outputs).map(([k,v])=>`<p>${e(k)} ← ${e(v.binding?.step?.id||'input')} ${e(v.binding?.step?.output||'')} ${btn('remove-output',p('remove'),blocked,`data-id="${e(k)}"`)}</p>`).join('')}<div class="local-form"><label>${e(p('name'))}<input data-process-key="newOutput" value="${e(this.newOutput||'')}"></label><label>${e(p('takeFrom'))}<select data-process-key="outputStep"><option value="">${e(p('chooseOutput'))}</option>${outputChoices.map(([v,n])=>`<option value="${e(v)}" ${v===this.outputStep?'selected':''}>${e(n)}</option>`).join('')}</select></label>${btn('add-output',p('addOutput'),blocked)}</div></section><section class="local-card"><h2>${e(p('run'))}</h2><p>${e(p('runHelp'))}</p><div class="local-form">${this.runInputs()}${this.branchOptions()}${this.remoteReview()}<a href="#studio/sources">${e(p('manageSources'))}</a><details><summary>${e(p('budgets'))}</summary>${Object.entries(this.graph.budgets).filter(([k])=>k!==this.taskLimit).map(([k,v])=>`<label>${e(k)}<input inputmode="numeric" data-process-key="budget.${e(k)}" value="${e(v)}"></label>`).join('')}</details>${btn('run',p('run'),blocked||this.dirty||!this.card.saved_version||this.card.saved_draft_revision!==this.card.draft_revision||this.run&&!this.run.end_confirmed,'',true)}</div></section>${btn('workspace-tab',t('result.results'),false,'data-id="results"')}</fieldset>`;}
 pinnedPage(){
  const blocked=this.busy||!!this.pending||!!this.upload||Object.keys(this.inputErrors).length>0||this.run&&!this.run.end_confirmed;
  return `<section class="local-card pinned-inputs">
   <div class="flow-version"><h4>${e(this.name||this.card.name)}</h4><span>${flowText('saved')} · v${e(this.selectedVersion)}</span></div><h3>${e(t('solve.runInputs'))}</h3><div class="local-form">
   ${savedParameters(this.graph.task_context)}
   ${this.runInputs()}${this.branchOptions()}${this.remoteReview()}
   ${this.error?`<p tabindex="-1" role="alert" class="local-message local-error run-feedback">${e(this.error)}</p>`:''}
   <div class="local-actions">${btn('run',t('solve.runAction'),blocked,'',true)}
   ${this.run?btn('workspace-tab',t('solve.viewReport'),false,'data-id="results"'):''}</div></div>
   <details><summary>${e(t('solve.processActions'))}</summary><p>${e(p('pinnedHelp'))}</p>
   <div class="local-actions"><a class="button secondary" href="#studio/process/${e(this.card.id)}">${e(p('openDraft'))}</a>${btn('clone',p('clone'),blocked)}</div>
   <pre class="process-data">${e(JSON.stringify(this.graph,null,2))}</pre></details></section>`;
 }
 legacyRunPage(){if(!this.run)return '';const r=this.run;return `<section class="local-card"><h2>${e(p('runResult'))}</h2><p role="status">${e(this.unconfirmedMcp()?ui('External result unknown'):r.steps?.some(s=>s.mcp_review)?ui('Waiting for your approval'):ui(label(r.state)))}${r.end_confirmed?'':' · '+e(p('endPending'))}</p><div class="local-actions">${btn('status',p('checkStatus'),this.busy)}${!r.end_confirmed?(this.unconfirmedMcp()?'':btn('cancel',p('cancel'),this.busy)):['failed','cancelled','interrupted','recovery_required'].includes(r.state)?btn('retry',p('retry'),this.busy):''}</div>${this.retryReview?`<section class="local-message"><p>${e(p('retryHelp'))}</p><label><input type="checkbox" data-process-confirm-retry="1" ${this.confirmEffectRetry?'checked':''}>${e(p('retryEffects'))}</label><div class="local-actions">${btn('confirm-retry',p('confirmRetry'),this.busy)}${btn('dismiss-retry',p('back'),this.busy)}</div></section>`:''}<ol class="process-run-steps">${(r.steps||[]).map(s=>`<li><strong>${e(s.name||s.id)}</strong> · ${e(label(s.state))}${s.child_id&&(s.kind||r.snapshot?.config?.steps?.find(step=>step.id===s.id)?.kind)!=='mcp'?` <a href="#${e(s.chat_id?'chat/'+s.chat_id:(s.kind||r.snapshot?.config?.steps?.find(step=>step.id===s.id)?.kind)==='agent'?'agent-run/'+s.child_id:'task/'+s.child_id)}">${e(p('task'))}</a>`:''}${s.error?`<p role="alert">${e(s.error.message||s.error)}</p>`:''}</li>`).join('')}</ol>${Object.entries(this.runResults?.outputs||{}).map(([name,out])=>{const refs=new Set();const walk=v=>{if(typeof v==='string'&&v.startsWith('media:'))refs.add(v);else if(Array.isArray(v))v.forEach(walk);else if(v&&typeof v==='object')Object.values(v).forEach(walk);};walk(out.value);return [...refs].map(ref=>`<p><a class="button secondary" href="/personal/v1/media/${encodeURIComponent(ref)}" download>${e(name)} · ${e(p('download'))}</a></p>`).join('');}).join('')}${Object.entries(this.runResults?.outputs||r.outputs||{}).map(([name,out])=>{const answer=answerView(out?.value??out,{key:'process:'+r.id+':output:'+name});return answer?`<section aria-label="${e(name)}"><h3>${e(name)}</h3>${answer}</section>`:'';}).join('')||answerView(r.result??r.results,{key:'process:'+r.id+':answer'})}<details><summary>${e(p('results'))}</summary><pre class="process-data">${e(JSON.stringify(this.runResults?.outputs||r.outputs||r.result||r.results||{},null,2))}</pre></details><details><summary>${e(p('technical'))}</summary><pre class="process-data">${e(JSON.stringify(r,null,2))}</pre></details></section>`;}
 instructions(step,blocked){
  if(step.kind!=='text')return '';
  const extra=`data-id="${e(step.id)}"`,r=this.textReview;
  if(!r||r.id!==step.id)return btn('inspect-text',work('inspect'),blocked,extra);
  return `<section class="process-instructions">
   <label>${word('template')}<textarea id="system-editor" rows="6" data-text-template="${e(step.id)}" ${r.protocol||blocked?'readonly':''}>${e(r.edited)}</textarea></label>
   <h4>${word('preview')}</h4>
   <div data-instruction-details aria-live="polite">${this.instructionDetails(r,blocked)}</div>
   ${btn('cancel-text',work('cancelText'),blocked,extra)}</section>`;
 }
 instructionDetails(r,blocked){
  const info=r.parts,extra=`data-id="${e(r.id)}"`;
  if(!info)return `<p role="${r.error?'alert':'status'}">${word(r.error||'previewLoading')}</p>`+
    (r.error==='previewFailed'?btn('retry-text',work('previewRetry'),blocked,extra):'');
  return `<pre class="process-data">${e(info.additions.join('\n')||work('none'))}</pre>
   ${info.language_added?`<p>${word('authority')}</p>`:''}
   ${info.proposal?`<h4>${word('proposal')}</h4><pre class="process-data">${e(info.proposal)}</pre>`:''}
   <p>${word('noSave')}</p><div class="local-actions">
   ${info.exact?btn('apply-text',work('applyText'),blocked,extra):''}
   ${r.protocol?'':btn('edit-text',work('applyEdit'),blocked,extra)}
   </div>`;
 }
 acceptedText(info){
  const block=(title,value)=>`<h4>${word(title)}</h4><pre class="process-data">${e(value)}</pre>`;
  return `<details class="process-instructions"><summary>${word('acceptedInstruction')}</summary>
    ${info?.template!=null?block('template',info.template):''}
    ${info?.additions?block('additions',info.additions.join('\n')||work('none')):''}
    ${info?.accepted_length==null?`<p>${word('unknown')}</p>`:
     block('acceptedInstruction',`${info.accepted_length} ${work('chars')}\n${info.accepted_system??(info.bindings?work('hidden'):work('unknown'))}`)}
   </details>`;
 }
 stepPage(step,inline=false){const d=this.definition(step),blocked=this.busy||!!this.pending||!!this.selectedVersion;return `<article class="local-card process-step" data-render-key="process-step-${e(step.id)}">${inline?this.instructions(step,blocked):''}${inline?'':`<div class="local-actions"><h3>${e(d.name||step.id)}</h3>${btn('remove-step',p('remove'),blocked,`data-id="${e(step.id)}"`)}${btn('replace-step','Replace with selected operation',blocked||this.operation==null||this.operation==='',`data-id="${e(step.id)}"`)}</div><p>${e(label(step.kind))} · ${e(label(d.state||'saved'))}</p>`}${d.error?`<p role="alert">${e(d.error)}</p>`:''}<fieldset class="local-form process-node-inputs" ${blocked?'disabled':''}><legend>${word("settings")}</legend>${Object.entries(d.inputs?.properties||{}).map(([key,schema])=>{const b=step.bindings?.[key],mode=bindingKey(b),context={step:step.id,port:key},rawKey=step.id+':'+key;return `<fieldset><legend>${e(schema.title||(key==='task'&&step.kind==='text'?work('instruction'):key))}${d.inputs.required?.includes(key)?' *':''}</legend><label>${e(p('takeFrom'))}<select data-process-binding="1" data-step="${e(step.id)}" data-port="${e(key)}">${bindingOptions(this.graph,step.id,s=>this.definition(s)).map(([value,name])=>`<option value="${e(value)}" ${value===mode?'selected':''}>${e(name)}</option>`).join('')}</select></label>${mode==='value'?`<label>${e(p('value'))}${valueControl(schema,b?.value,`data-process-value="1" data-step="${e(step.id)}" data-port="${e(key)}"`,this.raw[rawKey],{...context,raws:this.raw,rawKey})}</label>`:''}${btn('expose-input',work('expose'),blocked,`data-id="${e(encodeURIComponent(JSON.stringify(context)))}"`)}${Object.entries(this.inputErrors).filter(([id])=>id===rawKey||id.startsWith(rawKey+':')).map(([,error])=>`<p role="alert">${e(error)}</p>`).join('')}</fieldset>`;}).join('')}<label>${e(p('reuse'))}<select data-process-reuse="${e(step.id)}">${[['never',p('never')],['pure',p('pure')],['snapshot',p('snapshot')]].map(([v,n])=>`<option value="${v}" ${step.reuse===v?'selected':''}>${e(n)}</option>`).join('')}</select></label></fieldset>${inline?`<details class="studio-step-options"><summary>${word('manage')}</summary><div class="local-actions">
  ${btn('replace-step',work('replace'),blocked||this.operation==null||this.operation==='',`data-id="${e(step.id)}"`)}
  ${btn('remove-step',p('remove'),blocked,`data-id="${e(step.id)}"`)}
 </div>${this.operation==null||this.operation===''?`<p>${word('choose')}</p>`:''}</details>`:''}<details><summary>${e(p('technical'))}</summary><p>Exact version ${e(step.version??d.version??'not saved')}</p><pre class="process-data">${e(JSON.stringify({definition:d,step},null,2))}</pre></details></article>`;}
 inspectorPage(model){const node=model.nodes.find(n=>n.id===this.selectedNode)||model.nodes.find(n=>n.step)||model.nodes[0];if(!node)return `<section class="local-card process-inspector"><h2>${interfaceText("Step details")}</h2><p>${interfaceText("Add an operation from the catalogue to begin.")}</p></section>`;const fact=node.fact,rootStep=this.graph.steps.find(s=>s.id===node.id),parentStep=this.graph.steps.find(s=>s.kind==='process'&&node.id.startsWith(s.id+'__'));const original=this.run?.snapshot?.config?.steps?.find(s=>s.id===node.id),target=fact?.chat_id?'chat/'+fact.chat_id:original?.kind==='agent'?'agent-run/'+fact?.child_id:'task/'+fact?.child_id;return `<section class="process-inspector" aria-label="${interfaceText("Selected step")}"><section class="local-card">${this.inspectionTitle(model,node)}${fact&&!fact.end_confirmed?`<p>${word('unconfirmed')}</p>`:''}${fact?.queue_reason?`<p role="status">${e(fact.queue_reason)}</p>`:''}${fact?.error?`<p role="alert">${e(fact.error.message||fact.error)}</p>`:''}${fact?.started_at?`<p>Duration ${e(Math.max(0,(fact.finished_at||Date.now()/1000)-fact.started_at).toFixed(2))} s${fact.finished_at?'':' · still active'}</p>`:''}${fact&&original?.kind==='text'?this.acceptedText(fact.instruction_receipt):''}${fact?.child_id&&!fact.chat_id?`<a class="button secondary" href="#${e(target)}">Open actual ${original?.kind==='agent'?'Agent':fact.chat_id?'conversation':'Task'}</a>`:''}${parentStep?`<p>Included from ${e(this.definition(parentStep).name||parentStep.id)}. These leaf steps are separate accepted instances.</p>${btn('select-node','Edit this included instance',false,`data-id="${e(parentStep.id)}"`)}`:''}${node.field?`<p>Public input · ${e(node.field.label||node.field.id)}</p>`:''}${node.output?`<p>Public output from ${e(node.output.binding?.step?.id||node.output.binding?.field||'fixed value')}</p>`:''}${fact?.result!==undefined?`<details open><summary>${interfaceText("Observed result preview")}</summary>${resultAnswerView(fact.result,{key:'process:'+this.run?.id+':step:'+node.id})||`<pre class="process-data">${e(JSON.stringify(fact.result,null,2)?.slice(0,8192))}</pre>`}${fact.result_truncated||JSON.stringify(fact.result).length>8192?`<p>${interfaceText("Preview truncated. Open the actual Task for the original.")}</p>`:''}</details>`:''}<details class="studio-diagnostics"><summary>${word("diagnostics")}</summary><pre class="process-data">${e(JSON.stringify({operation:node.operation,step:node.step,provenance:node.provenance,actual_input:fact?.actual_input,actual_input_truncated:fact?.actual_input_truncated||false,result_truncated:fact?.result_truncated||false,reuse:fact?.reused_from},null,2))}</pre></details></section>${rootStep&&!this.graphSnapshot&&!this.selectedVersion?this.stepPage(rootStep,true):rootStep&&!this.selectedVersion?btn('graph-draft',work('current')):parentStep&&!this.selectedVersion&&!this.graphSnapshot?this.stepPage(parentStep):''}</section>`;}
 taskLimitPanel(){
  if(!this.taskLimit||this.selectedVersion)return '';
  const k=this.taskLimit;
  return `<div class="solve-return"><label>${e(t('solve.limit'+k))}<input id="process-limit" type="number" min="1" step="1" data-process-key="budget.${k}" value="${e(this.graph.budgets[k])}"></label>
  <p>${e(t('solve.budgetHint'))}</p>${!this.dirty&&!this.pending?`<a class="button primary" href="#chat/${e(this.chatId)}?review_task=1">${e(t('solve.backChat'))}</a>`:''}</div>`;
 }
draftHeading(blocked){
  const v=this.card.saved_version,synced=v&&this.card.draft_revision===this.card.saved_draft_revision;
  const versionParams=new URLSearchParams({version:String(v),view:'process'});
  if(this.chatId)versionParams.set('chat',this.chatId);
  const primary=this.dirty?btn('review-changes',this.taskLimit?t('solve.editDraft'):work('checkChanges'),blocked,'',true):
   synced&&!blocked?`<a class="button primary studio-prepare" href="#studio/process/${e(this.card.id)}?${e(versionParams.toString())}">${word('prepare')} · v${e(v)}</a>`:
   !synced?btn('save',work('save'),blocked||!this.graph.steps.length,'',true):'';
  return `<section class="local-card process-workspace-heading studio-heading">
   <div class="studio-heading-main">
    <div class="studio-heading-title"><h2>${e(this.name||this.card.name)}</h2>
     <div class="studio-revision"><span>${word('draft')} ${e(this.card.draft_revision)}</span>
      ${v?`<span>${word('version')} ${e(v)}</span>`:''}
      ${this.dirty||v&&!synced?`<strong role="status">${word(this.dirty?'dirty':'outdated')}</strong>`:''}
     </div>
    </div>
    <div class="studio-commands">${btn('validate-plan',work('check'),blocked||!this.graph.steps.length)}
     ${primary}
     <button type="button" class="button secondary studio-more" data-process="studio-more" title="${word('actions')}" aria-label="${word('actions')}" aria-expanded="${!!this.moreOpen}" aria-controls="studio-more">${icon('more')}</button>
    </div>
   </div>
   ${this.taskLimitPanel()}
   <div id="studio-more" ${this.moreOpen?'':'hidden'}>
    <div class="local-actions">
     ${btn('pin-home',work('pin')+(v?' · v'+this.context().version:''),blocked||!v)}
     ${btn('schedule-process',work('schedule')+(v?' · v'+this.context().version:''),blocked||!v)}
     ${btn('clone',work('clone'),blocked||!v)}
    </div>
    ${v?`<div class="studio-version-select"><label>${word('versionNumber')}<input inputmode="numeric" data-process-key="historyVersion" value="${e(this.historyVersion||v)}"></label>${btn('open-version',work('openVersion'),blocked)}</div>`:''}
   </div>
   ${this.run?`<div class="studio-run-switch">${word('snapshot')} · v${e(this.run.snapshot?.process_version??'—')} ${btn(this.graphSnapshot?'graph-draft':'graph-snapshot',work(this.graphSnapshot?'current':'accepted'))}</div>`:''}
   ${this.h.processActionsPanel?.(this.context())||''}
  </section>`;
 }
 workbench(model,inspector,blocked){
  const steps=model.nodes.filter(n=>n.step),ports=model.nodes.filter(n=>!n.step);
  const selected=model.nodes.find(n=>n.id===this.selectedNode)||steps[0]||ports[0];
  const diagram=this.studioLayout==='diagram';
  const option=(id,key,active)=>`<button type="button" data-process="studio-layout" data-id="${id}" aria-pressed="${active}">${word(key)}</button>`;
  const item=(node,i)=>{
   const title=nodeTitle(node),[tone,state]=nodeStatus(node);
   const tag=node.step&&node.name!==title?node.name:nodeKind(node);
   const stateVisible=node.fact||node.stale;
   return `<li data-render-key="studio-choice-${e(node.id)}">
    <button type="button" class="studio-choice" data-process="select-node" data-id="${e(node.id)}" data-tone="${tone}" aria-pressed="${node===selected}" title="${e(title)}">
     <span class="studio-index">${node.step?i+1:icon(node.field?'login':'logout')}</span>
     <span class="studio-choice-body"><strong>${e(title)}</strong>
      <span class="studio-meta">${e(tag)}${stateVisible?`<span class="studio-fact">${e(state)}</span>`:''}</span>
     </span>
     ${icon('chevron')}
    </button></li>`;
  };
  const view=diagram?graphView(model,{selected:selected?.id,scale:this.graphScale||1}):`<section class="studio-sidebar" aria-label="${word('steps')}">
    <ol class="studio-index-list">${steps.map(item).join('')}</ol>
    ${ports.length?`<details class="studio-ports" data-render-key="studio-ports-${e(this.card.id)}" ${!selected?.step?'open':''}>
      <summary>${word('io')}<span>${model.nodes.filter(n=>n.field).length} / ${model.nodes.filter(n=>n.output).length}</span>${icon('chevron')}</summary>
      <ul class="studio-index-list">${ports.map(item).join('')}</ul></details>`:''}
   </section>`;
  return `<section class="studio-workbench local-card" data-inspecting="${!!this.inspecting}" data-layout="${diagram?'diagram':'steps'}">
   <div class="studio-toolbar">
    <h2>${word('steps')} <span>${steps.length}</span></h2>
    <div class="studio-layout" role="group" aria-label="${word('layout')}">${option('steps','steps',!diagram)}${option('diagram','graph',diagram)}</div>
    ${this.selectedVersion||this.graphSnapshot?'':`<button type="button" class="button secondary studio-add" data-process="show-catalog" ${blocked?'disabled':''}>${icon('plus')}<span>${word('add')}</span></button>`}
   </div>
   ${model.nodes.length?`<div class="studio-split">${view}
    <div class="studio-inspection" tabindex="-1" id="studio-inspection">
     <button type="button" class="studio-return" data-process="studio-return">${icon('chevron')}${word('back')}</button>
     ${inspector}
    </div>
   </div>`:`<p class="studio-empty">${word('empty')}</p>`}
  </section>`;
 }
 inspectionTitle(model,node){
  const steps=model.nodes.filter(n=>n.step),index=steps.indexOf(node),title=nodeTitle(node);
  const [tone,state]=nodeStatus(node);
  const executor=node.step&&title!==node.name?node.name:'';
  const origin=l=>{
   const i=steps.findIndex(n=>n.id===l.source);
   const port=model.nodes.find(n=>n.id===l.source);
   return i>=0?work('step')+' '+(i+1):port?.name||l.source;
  };
  const sources=[...new Set(model.links?.filter(l=>l.target===node.id).map(origin)||[])];
  const fullInstruction=node.step?.kind==='text'?node.step?.bindings?.task?.value:null;
  return `<div class="studio-inspector-title" data-tone="${tone}">
   <div class="studio-kicker">${index===-1?'':`${word('step')} ${index+1} / ${steps.length} <span>·</span> `}${e(nodeKind(node))}
    ${node.fact||node.stale?`<span class="studio-fact">${e(state)}</span>`:''}</div>
   <h2>${e(title)}</h2>
   ${executor?`<p class="studio-executor">${e(executor)}</p>`:''}
   ${sources.length?`<div class="studio-sources"><span>${word('source')}</span> ${sources.map(x=>`<b>${e(x)}</b>`).join('')}</div>`:''}
   ${(this.selectedVersion||this.graphSnapshot)&&typeof fullInstruction==='string'&&fullInstruction!==title?`<p class="studio-instruction">${e(fullInstruction)}</p>`:''}
  </div>`;
 }
 savedHeading(blocked){
  const v=this.selectedVersion,rv=this.run?.snapshot?.process_version;
  return `<section class="local-card process-workspace-heading"><h2>${e(this.name)} · v${e(v)}</h2>
   ${rv&&rv!==v?`<p role="status">${e(t('solve.runVersion'))} · v${e(rv)}</p>`:''}
   <details><summary>${e(t('solve.processActions'))}</summary>
    <div class="local-actions">${btn('validate-plan',t('solve.validate'),blocked)}
    ${btn('pin-home',t('solve.pinSaved')+' · v'+v,blocked)}${btn('schedule-process',t('solve.scheduleSaved')+' · v'+v,blocked)}</div>
    <label>${e(t('solve.savedNumber'))}<input inputmode="numeric" data-process-key="historyVersion" value="${e(this.historyVersion||v)}"></label>
    ${btn('open-version',t('solve.openVersion'),blocked)}
    ${this.run?btn(this.graphSnapshot?'graph-draft':'graph-snapshot',this.graphSnapshot?t('solve.currentGraph'):t('solve.snapshotGraph')):''}
   </details>${this.h.processActionsPanel?.(this.context())||''}</section>`;
 }
 editorPage(){
  const context=this.graph.task_context;
  return this.selectedVersion&&context?.dialogue?withDialogue(context,()=>this.renderEditor()):this.renderEditor();
 }
 renderEditor(){const tab=this.workspaceTab||'process',blocked=this.busy||!!this.pending,model=this.graphModel(),directSelected=this.graph.steps.find(s=>s.id===this.selectedNode),inspector=directSelected&&!model.nodes.some(n=>n.id===directSelected.id)?this.stepPage(directSelected):this.inspectorPage(model),legacy=this.legacyEditorPage().replaceAll('data-process="apply"','data-process="review-changes"');const tabs=['conversation','process','results'];return `${this.selectedVersion?this.savedHeading(blocked):this.draftHeading(blocked)}<div class="process-workspace-tabs local-tabs" role="tablist" aria-label="${e(t('workspace.process'))}">${tabs.map(view=>`<button type="button" class="button secondary" role="tab" id="process-tab-${view}" aria-controls="process-panel-${view}" aria-selected="${tab===view}" tabindex="${tab===view?'0':'-1'}" data-process="workspace-tab" data-id="${view}">${view==='conversation'?t('workspace.conversation'):view==='process'?t('workspace.process'):t('result.results')}</button>`).join('')}</div><section class="process-workspace-panel" id="process-panel-conversation" role="tabpanel" aria-labelledby="process-tab-conversation" ${tab!=='conversation'?'hidden':''}>${this.h.conversationPanel?.(this.selectedResult||this.context())||`<section class="local-card"><h2>${interfaceText("Conversation")}</h2><p>${interfaceText("Continue in Chat with this process and its exact result references. Existing messages, attachments and pending decisions stay in that conversation.")}</p><a class="button secondary" href="#chat${this.chatId?'/'+e(this.chatId):''}">${interfaceText("Open conversation")}</a></section>`}</section><section class="process-workspace-panel" id="process-panel-process" role="tabpanel" aria-labelledby="process-tab-process" ${tab!=='process'?'hidden':''}><div data-render-key="validation-preview" ${this.proposalReview?'':'hidden'}>${this.proposalReview?diffView(this.proposalReview.diff)+`<div class="local-actions">${btn('confirm-changes',this.taskLimit?t('solve.acceptDraft'):'Accept reviewed changes',blocked||!this.proposalReview.validation?.valid,'',true)}${btn('dismiss-changes','Keep editing',blocked)}</div>`:''}</div>${this.selectedVersion?`${legacy}<details class="process-manual-editor" data-render-key="saved-structure-${e(this.card.id)}"><summary>${e(t('solve.openStructure'))}</summary>${this.workbench(model,inspector,blocked)}</details>`:`${this.workbench(model,inspector,blocked)}<details class="process-manual-editor" data-render-key="draft-structure-${e(this.card.id)}-${this.editorOpen?'catalog':'base'}" ${this.editorOpen||!this.graph.steps.length?'open':''}><summary>${word('setup')}</summary>${legacy}</details>`}</section><section class="process-workspace-panel" id="process-panel-results" role="tabpanel" aria-labelledby="process-tab-results" ${tab!=='results'?'hidden':''}>${this.runPage()||`<section class="local-card"><h2>${e(t('result.results'))}</h2><p>${word('noRun')}</p></section>`}</section>`;}
 runSummary(legacy){
  const r=this.run,done=r.end_confirmed,failed=done&&r.state!=='succeeded',steps=r.steps||[];
  const message=step=>step.error?.message||step.error?.public_message||(typeof step.error==='string'?step.error:'');
  const issue=steps.find(s=>s.state==='failed'&&message(s));
  const plan=r.snapshot?.config?.steps||r.snapshot?.graph?.steps||[];
  const progress=stepFlow(steps.map(s=>{
   const step=plan.find(x=>x.id===s.id);
   const policy=r.snapshot?.graph?.task_context?.policy?.outputs?.[s.id];
   return {id:s.id,title:policy?.goal||step?.name||s.name,executor:r.snapshot?.process_steps?.[s.id]?.operation?.name,
    state:s.state,end_confirmed:s.end_confirmed};
  }),r.id);
  const awaiting=steps.some(step=>step.mcp_review);
  const heading=this.unconfirmedMcp()?ui('External result unknown'):awaiting?ui('Waiting for your approval'):t(!done?'solve.progress':failed?'solve.failure':'solve.resultsReady');
  return `<section class="local-card run-summary"><h3 role="status">${e(heading)}</h3>
   ${r.snapshot?.parallelism>1?`<p>${e(ui('Concurrent branches'))} · ${e(r.snapshot.parallelism)}</p>`:''}
   ${progress}
   ${done&&!failed&&this.presentation?.run_id===r.id?measurements(this.presentation):''}
   ${issue?`<p class="local-error" role="alert">${e(message(issue))}</p>`:''}
   <div class="local-actions">${done?btn('workspace-tab',t('solve.changeInputs'),false,'data-id="process"',failed):
    btn('status',t('solve.checkStatus'),this.busy)+(this.unconfirmedMcp()?'':btn('cancel',t('solve.cancelRun'),this.busy))}</div>
   <details ${this.retryReview?'open':''}><summary>${e(t('solve.runDetails'))}</summary>${legacy}</details></section>`;
 }
 unconfirmedMcp(){
  if(this.run?.state!=='outcome_unknown')return false;
  return this.run.steps?.some(step=>step.state==='unknown'&&(step.kind||this.run.snapshot?.config?.steps?.find(s=>s.id===step.id)?.kind)==='mcp');
 }
 pendingTools(){
  if(this.unconfirmedMcp()){
   const step=this.run.steps.find(s=>s.state==='unknown');
   return `<section class="local-card process-mcp-review"><h3>${e(this.run.snapshot?.process_steps?.[step.id]?.operation?.name||step.name||step.id)}</h3>
     <p role="alert">${e(ui('The external service may have completed this request. Nothing was sent again. Check the service before starting a new run.'))}</p>
     <p>${e(ui('Local operation ID'))} · <code>${e(step.child_id)}</code></p></section>`;
  }
  return (this.run?.steps||[]).filter(s=>s.mcp_review).map(s=>`<section class="local-card process-mcp-review"><h3>${e(ui('Review external call'))}</h3>
    <p><strong>${e(this.run.snapshot?.process_steps?.[s.id]?.operation?.name||s.mcp_review.tool)}</strong></p>
    <p>${e(ui('Destination'))} · <bdi>${e(s.mcp_review.url)}</bdi></p>
    <p>${e(ui('Only these arguments will be sent to the tool.'))}</p>
    <pre tabindex="0" aria-label="${e(ui('Tool arguments'))}">${e(JSON.stringify(s.mcp_review.arguments,null,2))}</pre>
    <div class="local-actions">${btn('deny-mcp',ui('Decline'),this.busy,`data-id="${e(s.child_id)}"`)}${btn('approve-mcp',ui('Send once'),this.busy,`data-id="${e(s.child_id)}"`,true)}</div></section>`).join('');
 }
 runPage(){const legacy=this.legacyRunPage();if(!this.run)return legacy;const previous=this.previousPresentation&&this.previousPresentation.run_id!==this.presentation?.run_id?this.previousPresentation:null;const manifest=this.presentation;
  const visible=this.selectedVersion&&manifest?{...manifest,entries:(manifest.entries||[]).filter(x=>x.availability!=='unavailable').sort((a,b)=>Number(a.type==='json')-Number(b.type==='json'))}:manifest;
  return this.pendingTools()+(this.selectedVersion?this.runSummary(legacy):legacy)+`${this.presentationError?`<p role="status">Result preview unavailable: ${e(this.presentationError)}. Actual results and download references are kept below.</p>`:''}${visible&&(!this.selectedVersion||visible.entries.length)?renderResults(visible,{compactJSON:!!this.selectedVersion}):''}${previous?`<details ${this.selectedVersion?'':'open'}><summary>${this.selectedVersion?e(t('solve.previousResults')):'Previous confirmed results · stale for the current run'}</summary>${this.selectedVersion?'':`<p>${interfaceText("The previous values and provenance are kept while the next run is waiting, running or incomplete.")}</p>`}${renderResults({...previous,entries:(previous.entries||[]).map(entry=>({...entry,stale:true}))},{idPrefix:'previous-result-'+previous.run_id})}</details>`:''}${this.presentation?.has_more||this.presentationOffset?`<nav class="local-actions" aria-label="${interfaceText("Result pages")}">${this.presentationOffset?btn('presentation-prev','Previous results',this.busy):''}${this.presentation.has_more?btn('presentation-next','Next results',this.busy):''}</nav>`:''}`;}
 page(){const block=this.busy||!!this.pending;return `${this.tabs()}${this.error&&!(this.selectedVersion&&this.graph&&this.workspaceTab==='process')?`<p class="local-message local-error" role="alert">${e(this.error)}</p>`:''}${this.notice?`<p role="status">${e(this.notice)}</p>`:''}${this.pending?`<section class="local-message"><p>${e(p('unknownAcceptance'))}</p>${btn('check',p('checkStatus'),this.busy)}${this.pendingChecked?btn('retry-command',p('resendSame'),this.busy):''}</section>`:''}${this.conflictDraft?`<section class="local-message"><p>${e(p('draftConflict'))}</p>${btn('fork-conflict',p('forkConflict'),block)}<details><summary>${e(p('technical'))}</summary><pre class="process-data">${e(JSON.stringify(this.conflictDraft.graph,null,2))}</pre></details></section>`:''}${this.loading?`<p role="status">${e(p('loading'))}</p>`:this.h.route()==='studio/sources'?this.sourcePage():this.card&&this.graph?this.editorPage():`<section class="local-card"><h2>${e(p('processes'))}</h2><p>${e(p('intro'))}</p><div class="local-form"><label>${e(p('name'))}<input data-process-key="name" value="${e(this.name)}"></label>${btn('new',p('create'),block,'',true)}</div></section><section class="local-section-stack">${this.items.map(item=>`<article class="local-card"><h2><a href="#studio/process/${e(item.id)}">${e(item.name)}</a></h2><p>${e(p('saved'))} ${e(item.saved_version||p('notSaved'))}</p></article>`).join('')||`<p>${e(p('noProcesses'))}</p>`}<nav class="local-actions">${this.offset?btn('page-prev',p('previous'),block):''}${this.more?btn('page-next',p('next'),block):''}</nav></section>`}`;}
}
