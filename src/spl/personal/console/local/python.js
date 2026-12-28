import {ui as interfaceText} from './ui-copy.js';
import * as infoUI from './function-info.js';
import {icon} from '../icons.js';
import {chatPlacement,ui,isRu} from './ui-copy.js';
import {t as studioMessage} from './studio-messages.js';
import {editedText,pastedText} from './string-editor.js';
import {filePicker} from './file-picker.js';
import {accessFields,accessInput,taskAccessReview} from './task-access.js';
import {uploadMedia} from './media-upload.js';
import {gpuSetup} from './gpu.js';
import {sandboxWarning} from './sandbox.js';
import {SandboxFields,sandboxSummary,sandboxConfirmations,readSandboxConfirmations,dockerSetup} from './sandbox.js';
/** Trusted local Python uses direct public APIs; VM flows remain in Advanced. */
import {escapeText as e,operationKey} from './client.js';
import {tokenLabel,tokenLimit,tokenUsage} from './token-limits.js';
import {agentLabel} from './agents.js';
import {defaultInputs,inputFields,parseArgument,functionInputSchema,textType} from './inputs.js';
import {taskTable,solutionTable,masterDetail} from './density.js';
import {taskFacts} from './task-workspace.js';
import {readableResult} from './task-result.js';

const terminal = state => state?.startsWith('budget_')||['queue_timeout','answer_timeout','denied','revoked','succeeded','failed','cancelled','timed_out','interrupted','unknown','cancel_unknown','stale','partial','waiting_docker'].includes(state);
const label = (state,row) => row?.kind==='agent'?agentLabel(state,row):tokenLabel(row)||( state==='waiting_for_answer'||state?.startsWith('budget_')?agentLabel(state,row):({not_ready:'Not ready',ready:'Ready',queued:'Queued',starting:'Starting',preparing_environment:'Preparing Python',installing_dependencies:'Installing dependencies',running:'Running',cancelling:'Cancelling',cancelled:'Cancelled',timed_out:'Timed out',interrupted:'Interrupted',failed:'Failed',succeeded:'Succeeded',unknown:'Outcome unknown',cancel_unknown:'Cancellation END unknown',assigned:'Assigned',fetching_object:'Fetching Function',preparing:'Preparing',stale:'Stale'})[state] || agentLabel(state,row));
const setupPython=()=>`<a href="#setup">${ui('Set up Python')}</a>`;
const codeStatus=(s,env)=>`<p>${ui(s.state==='approved'?'Code approved':s.state==='revoked'?'Revoked':s.state==='migration_pending'?'Needs review':s.state==='deleted'?'Deleted from Library':s.provenance==='generated'?'Generated draft':'Not approved')}</p>${s.trust_mode!=='docker_sandbox'&&env?.state!=='ready'?`<p>${ui('Python setup required')} · ${setupPython()}</p>`:''}`;
const notice = ()=>isRu()?'<p>Функция выполняется на этом компьютере с правами вашей учётной записи, без изоляции.</p><p>Приложение проверяет и учитывает расход ресурсов. Операционная система не ограничивает его принудительно.</p>':`<p>${interfaceText("Runs on this computer with your user permissions. Not a sandbox.")}</p><p>${interfaceText("Resource checks and usage tracking. Not OS-enforced limits.")}</p>`;

export class PythonScreen {
  constructor(client,hooks) { this.client=client;this.h=hooks;this.buffers=new Map();this.reset(); }
  reset(){this.retire();this.info=null;this.infoEdits=new Map();this.infoEdit=null;this.recentChats=[];this.environment=null;this.solutions=[];this.heads=null;this.tasks=[];this.error='';this.loading=false;this.busy=false;this.pending=null;this.task=null;this.versions=[];this.historyWarnings=[];this.lockPlan=null;this.legacyRoute=null;this.hardware=null;this.agents=[];this.modelProfiles=[];this.sandboxFields=null;this.sandboxFormKey=null;this.sandboxDefaults=null;this.docker=null;this.sandboxDependencyReview=null;this.sandboxDependencyOperation=null;this.draftFilter='all';this.draftCleanup=null;this.modelPlan=null;this.modelPlanError='';}
  retire(){clearTimeout(this.timer);clearTimeout(this.historyDebounce);this.readGeneration=(this.readGeneration||0)+1;this.timer=null;}
  handles(route){
    if(this.h.supported?.()===false||this.h.remote?.())return false;
    if(route==='tasks'&&(this.h.query?.()||new URLSearchParams()).get('filter')==='drafts')return false;
    if(route===this.legacyRoute||(this.h.query?.()||new URLSearchParams()).get('mode')==='advanced')return false;
    return ['overview','setup','solutions','tasks'].includes(route)||route.startsWith('solution/')||route.startsWith('task/');
  }
  buffer(){
    const scope=this.client.session?.installation_id;
    if(!this.buffers.has(scope))this.buffers.set(scope,{source:'',filename:'my_function.py',entrypoint:null,name:'',dependencies:'',inspection:null,versionOf:null,selected:'',values:{},raw:{},errors:{},timeout:'30',operation:null});
    return this.buffers.get(scope);
  }
  historyURL(key,value){clearTimeout(this.historyDebounce);const p=this.h.query?.()||new URLSearchParams(location.hash.split('?')[1]||'');if(this.historySearch)p.set('q',this.historySearch);else p.delete('q');p.delete('cursor');if(key==='status')p.delete('filter');if(value&&value!=='all')p.set(key,value);else p.delete(key);const hash='tasks'+(p.size?'?'+p:'');if(key==='q'){history.replaceState(null,'','#'+hash);this.enter('tasks');}else location.hash=hash;}
  tasksPath(){return this.h.registry?.()===false?'/python/tasks':'/function-tasks';}
  functionsPath(){return this.h.registry?.()===false?'/python/solutions':'/functions';}
  async enter(route){
    const owner=this.h.owner(),read=this.readGeneration=(this.readGeneration||0)+1;this.loading=true;this.error='';
    try{
      if(route==='overview')await this.restoreRunDraft();
      const params=this.h.query?.()||new URLSearchParams(location.hash.split('?')[1]||'');if(route==='tasks'){this.taskKind=params.get('kind')||'all';this.historySearch=params.get('q')||'';}const historyQuery=new URLSearchParams([...params].filter(([key])=>['q','kind','status','sort','cursor','limit'].includes(key)));if(['running','attention'].includes(params.get('filter')))historyQuery.set('status',params.get('filter')==='running'?'active':'attention');
      historyQuery.set('view','summary');
      const history=route==='tasks'&&params.get('scope')!=='worker'?'/native-task-history?'+historyQuery:this.tasksPath()+(this.h.registry?.()===false?'':'?view=summary');
      const [environment,solutions,tasks]=await Promise.all(['/python/environment',this.functionsPath(),history].map(path=>this.client.call(path)));
      if(!this.h.owns(owner)||read!==this.readGeneration)return;this.historyNext=tasks.next_cursor||null;
      if(route.startsWith('solution/')||route==='solutions'&&(this.h.query?.()||new URLSearchParams()).get('new')==='1'){const catalog=await this.client.call('/local-ai/catalog');if(!this.h.owns(owner)||read!==this.readGeneration)return;this.taskProfiles=catalog.profiles||[];this.modelProfiles=(catalog.profiles||[]).filter(m=>m.kind==='chat'&&['ready','in_cache','verifying','needs_setup'].includes(m.state));}
      if(route==='setup'){
        this.hardwareState='loading';this.setupErrors={};
        const parts=await Promise.allSettled(['/local-ai/hardware','/local-ai/cuda-build','/local-ai/catalog'].map(path=>this.client.call(path)));
        if(!this.h.owns(owner)||read!==this.readGeneration)return;
        for(const [index,name] of ['hardware','cudaBuild','gpuModels'].entries()){
          if(parts[index].status==='fulfilled')this[name]=name==='gpuModels'?parts[index].value.profiles:parts[index].value;
          else this.setupErrors[name]=parts[index].reason.publicMessage||'Could not read this section. Retry setup.';
        }
        this.hardwareState=parts[0].status==='fulfilled'?'ready':'error';
      }
      if(this.h.sandboxSupported?.()&&['setup','solutions','overview'].includes(route)){
        const [docker,defaults]=await Promise.all([this.client.call('/sandbox/status'),this.client.call('/sandbox/defaults')]);if(!this.h.owns(owner)||read!==this.readGeneration)return;this.docker=docker;this.sandboxDefaults=defaults;
      }
      if(route==='overview'&&this.migrationGeneration!==this.client.session.generation){this.migrations=await this.client.call('/local-ai/runtimes/migration');if(!this.h.owns(owner)||read!==this.readGeneration)return;this.migrationGeneration=this.client.session.generation;}
      this.environment=environment;this.solutions=solutions;this.heads=solutions.slice();this.tasks=Array.isArray(tasks)?tasks:tasks.tasks;this.historyWarnings=tasks.unavailable_engines||[];
      if(this.h.agents?.()){const agents=await this.client.call('/agents');if(!this.h.owns(owner)||read!==this.readGeneration)return;this.agents=agents;}
      const taskList=this.tasks;
      if(route.startsWith('task/')||route.startsWith('solution/')&&!solutions.some(t=>t.id===route.slice(9))){
        const isTask=route.startsWith('task/'),kind=isTask?'tasks':'solutions',id=route.split('/')[1];
        try{const saved=await this.client.call(isTask?this.tasksPath()+'/'+id:'/python/'+kind+'/'+id);if(!this.h.owns(owner)||read!==this.readGeneration)return;if(kind==='tasks'){const index=taskList.findIndex(t=>t.id===id);if(index>=0)taskList[index]=saved;else taskList.unshift(saved);}else solutions.unshift(saved);}
        catch(error){if(error.status===404){this.legacyRoute=route;return;}throw error;}
      }
      if(route.startsWith('solution/')&&this.h.registry?.()!==false){
        const versions=await this.client.call('/functions/'+route.slice(9)+'/versions');
        if(!this.h.owns(owner)||read!==this.readGeneration)return;this.versions=versions;
        const id=route.slice(9),key=this.client.session?.installation_id+':'+id;
        const previous=this.infoEdits.get(key),ticket={};
        if(previous)previous.read=ticket;
        const info=await this.client.call('/functions/'+id+'/info');
        if(!this.h.owns(owner)||read!==this.readGeneration)return;
        if(!info.enabled){this.info=info;this.infoEdit=null;}
        else if(info.local_version_id===id){
          const b=previous||{generation:0,info};
          if(b.read===ticket&&info.revision>=b.info.revision){
            if(b.draft&&info.revision!==b.info.revision&&!b.pending)b.conflict=true;
            b.info=info;b.readFailed=false;b.committed=false;
          }
          this.infoEdits.set(key,b);this.infoEdit=b;this.info=b.info;
        }
      }
      const query=this.h.query?.()||new URLSearchParams(),versionOf=query.get('version_of');
      if(route==='solutions'&&query.get('new')==='1'){
        if(!versionOf&&this.buffer().versionOf){const b=this.buffer();Object.assign(b,{versionOf:null,source:'',filename:'my_function.py',entrypoint:null,name:'',dependencies:'',inspection:null,model_access:null});this.sandboxFields=null;this.sandboxFormKey=null;}
        else if(this.buffer().versionOf!==versionOf){
          const original=solutions.find(s=>s.id===versionOf)||await this.client.call('/functions/'+versionOf);
          if(!this.h.owns(owner)||read!==this.readGeneration)return;this.prepareVersion(original);
        }
        if(versionOf&&!this.buffer().inspection){await this.inspect();if(!this.h.owns(owner)||read!==this.readGeneration)return;}
      }
      this.task=route.startsWith('task/')?taskList.find(t=>t.id===route.slice(5)):null;
      const agentSelected=this.h.query?.().get('agent');if(agentSelected&&this.agents.some(a=>a.id===agentSelected))this.buffer().selected='agent:'+agentSelected;
      const selected=(this.h.query?.()||new URLSearchParams()).get('function')||(this.h.query?.()||new URLSearchParams()).get('solution');
      if(selected&&this.solutions.some(s=>s.id===selected)&&this.buffer().selected!==selected)this.select(selected);
      if(route==='overview')await this.refreshModelPlan();
    }catch(error){if(!this.client.isSessionLoss(error)&&this.h.owns(owner))this.error=error.publicMessage||'Could not read local Python status. Check that Personal is running.';}
    finally{if(this.h.owns(owner)&&read===this.readGeneration){this.loading=false;this.h.render();this.poll(route,owner);}}
  }
  poll(route,owner){
    this.retire();
    if(document.visibilityState!=='visible')return;
    if((route==='setup'&&(this.cudaBuild&&!this.cudaBuild.end_confirmed||this.hardware?.cuda_runtime&&!this.hardware.cuda_runtime.end_confirmed)||this.tasks.some(t=>['studio','preset'].includes(t.kind)?!t.end_confirmed:!terminal(t.state)||t.state==='unknown'&&(t.trust_mode==='docker_sandbox'&&!t.exit_confirmed||t.kind==='agent'&&!t.end_confirmed||(t.runtime||t.engine)==='dependency_preparation'&&!t.exit_confirmed)))&&this.h.owns(owner))this.timer=setTimeout(()=>{if(document.visibilityState==='visible'&&this.h.owns(owner))this.enter(route);},400);
  }
  select(id){this.modelPlan=null;this.modelPlanError='';const b=this.buffer(),s=this.solutions.find(s=>s.id===id);b.mediaMetadata={};b.timeout=s?.generated_by?.name==='splime-official'?'300':'30';b.selected=id;b.values=s?defaultInputs(s.input_schema):{};b.raw={};b.errors={};b.operation=null;}
  input(target){
    if(target.dataset?.info&&this.info?.enabled){
      const b=this.infoEdit;
      b.draft=infoUI.edit(b.draft||this.info.card||this.info.suggestion.body,target);
      b.generation++;b.invalid=null;
      infoUI.updateComparison(b,target);
      return true;
    }
    if(target.dataset&&'generatedDraftFilter' in target.dataset){this.draftFilter=target.value;this.h.render();return true;}
    const taskAccess=accessInput(target,this.buffer().model_access);if(taskAccess){if(taskAccess==='render')this.h.render();return true;}
    if(['python-task-kind','python-history-status','python-history-sort'].includes(target.id)){this.historyURL(({'python-task-kind':'kind','python-history-status':'status','python-history-sort':'sort'})[target.id],target.value);return true;}if(target.id==='python-history-search'){this.historySearch=target.value;this.readGeneration=(this.readGeneration||0)+1;const p=this.h.query?.()||new URLSearchParams(location.hash.split('?')[1]||'');if(this.historySearch)p.set('q',this.historySearch);else p.delete('q');p.delete('cursor');history.replaceState(null,'','#tasks'+(p.size?'?'+p:''));clearTimeout(this.historyDebounce);this.historyDebounce=setTimeout(()=>this.historyURL('q',this.historySearch),150);return true;}
    if(target.id==='python-provenance'){this.buffer().provenance=target.value;if(target.value!=='owner')this.buffer().model_access=null;this.h.render();return true;}
    if(this.handles(this.h.route())&&this.sandboxFields?.input(target)){const b=this.buffer();b.sandbox_profile=structuredClone(this.sandboxFields.profile);b.sandbox_mounts=this.sandboxFields.mounts;return true;}
    if(target.id==='python-model-access'){const b=this.buffer();b.model_access=target.checked?{profiles:(this.modelProfiles[0]?[this.modelProfiles[0].id]:[]),calls:2,tokens:4096}:null;this.h.render();return true;}
    if(target.dataset?.modelScopeProfile){const b=this.buffer();if(!b.model_access)return false;const id=target.dataset.modelScopeProfile;b.model_access.profiles=b.model_access.profiles.filter(p=>p!==id);if(target.checked)b.model_access.profiles.push(id);return true;}
    if(target.dataset?.modelScopeLimit){const b=this.buffer();if(!b.model_access)return false;b.model_access[target.dataset.modelScopeLimit]=Number(target.value);return true;}
    if(target.id==='python-side-effects'){this.buffer().side_effects=target.checked;return true;}
    if(!this.handles(this.h.route()))return false;
    const b=this.buffer();
    if(target.id==='agent-prompt'){b.agentPrompt=target.value;b.operation=null;this.queueRunDraft();return true;}
    if(target.id==='python-solution'){this.select(target.value);this.queueRunDraft();this.h.render();this.refreshModelPlan();return true;}
    if(target.dataset.argument!==undefined){const name=target.dataset.argument,s=this.solutions.find(s=>s.id===b.selected);const spec=s.input_schema.properties[name],isString=textType(spec);const raw=isString?editedText(b.raw[name]??b.values[name]??'',target.value):target.value;b.raw[name]=raw;try{const value=parseArgument(raw,spec);if(value===undefined)delete b.values[name];else b.values[name]=value;delete b.errors[name];}catch{b.errors[name]='Enter a value matching this type.';}b.operation=null;this.queueRunDraft();if(name==='transcript'&&s?.generated_by?.recipe_id==='meeting-notes')this.refreshModelPlan();return true;}
    const field=({'python-source':'source','python-name':'name','python-dependencies':'dependencies','python-timeout':'timeout','python-entrypoint':'entrypoint'})[target.id];
    if(!field)return false;b[field]=target.value;
    if(field==='timeout')this.queueRunDraft();
    if(field==='source'||field==='entrypoint'){b.inspection=null;clearTimeout(this.inspectTimer);this.inspectTimer=setTimeout(()=>this.inspect(),200);}
    return true;
  }
  async stageFunctionInputs(id,values){this.select(id);this.buffer().values={...this.buffer().values,...structuredClone(values)};await this.saveRunDraft();}
  async restoreRunDraft(){const b=this.buffer();if(b.runDraftLoaded)return;const saved=await this.client.call('/input-drafts/native-function-compose');b.runDraftRevision=saved.revision;b.runDraftLoaded=true;if(saved.text&&!b.selected){try{const draft=JSON.parse(saved.text);for(const k of ['selected','values','raw','timeout','agentPrompt','mediaMetadata'])if(Object.hasOwn(draft,k))b[k]=draft[k];this.runDraftStatus='Saved inputs restored.';}catch{this.runDraftStatus='Saved inputs could not be decoded; they have been kept.';}}}
  queueRunDraft(){clearTimeout(this.runDraftTimer);this.runDraftStatus='Saving inputs…';const owner=this.h.owner();this.runDraftTimer=setTimeout(()=>{if(this.h.owns(owner))this.saveRunDraft();},350);}
  async saveRunDraft(){const b=this.buffer();if(b.runDraftSaving){this.queueRunDraft();return;}b.runDraftSaving=true;const owner=this.h.owner();try{await this.restoreRunDraft();const text=JSON.stringify(Object.fromEntries(['selected','values','raw','timeout','agentPrompt','mediaMetadata'].map(k=>[k,b[k]])));const saved=await this.client.call('/input-drafts/native-function-compose',{method:'PUT',body:{expected_revision:b.runDraftRevision,text}});b.runDraftRevision=saved.revision;this.runDraftStatus='Inputs saved on this computer.';}catch(err){this.runDraftStatus=err.code==='revision_conflict'?'Another tab changed the saved inputs. Your current inputs are kept in this tab; reload a separate tab to compare.':err.publicMessage||'Inputs are still in this tab; saving failed.';}finally{b.runDraftSaving=false;if(this.h.owns(owner))this.h.render();}}
  pasteString(ev){const target=ev.target,name=target.dataset?.argument;if(name===undefined||target.tagName!=='TEXTAREA')return false;const b=this.buffer(),spec=this.solutions.find(s=>s.id===b.selected)?.input_schema.properties[name];if(!spec||!textType(spec))return false;const text=ev.clipboardData?.getData('text/plain');if(text===undefined)return false;const previous=b.raw[name]??b.values[name]??'',value=pastedText(previous,target.selectionStart,target.selectionEnd,text);ev.preventDefault();target.setRangeText(text,target.selectionStart,target.selectionEnd,'end');b.raw[name]=value;try{b.values[name]=parseArgument(value,spec);delete b.errors[name];}catch{b.errors[name]='Enter a value matching this type.';}b.operation=null;this.queueRunDraft();return true;}
  async attachAgent(files){
    const owner=this.h.owner(),b=this.buffer();this.busy=true;this.h.render();
    try{for(const file of Array.from(files||[]).slice(0,16)){const value=await uploadMedia(this.client,file);if(!this.h.owns(owner))return;b.agentMedia=[...(b.agentMedia||[]),value].slice(0,16);}}
    catch(error){if(this.h.owns(owner)&&!this.client.isSessionLoss(error))this.error=error.publicMessage||'Could not upload this input file.';}
    finally{this.busy=false;if(this.h.owns(owner))this.h.render();}
  }
  async attachFunction(name,files){
    if(this.busy||!files?.length)return;
    const owner=this.h.owner(),b=this.buffer(),selected=b.selected,s=this.solutions.find(s=>s.id===selected),spec=functionInputSchema(s).properties?.[name];
    if(spec?.format!=='media-ref')return;
    this.busy=true;this.error='';this.h.render();
    try{
      const selectedFiles=Array.from(files).slice(0,spec.type==='array'?16:1),refs=[],metadata=[];
      for(const file of selectedFiles){
        const accept=spec['x-media-accept'].split(',');if(!accept.some(t=>t.endsWith('/*')?file.type.startsWith(t.slice(0,-1)):file.type===t))throw Error('Choose a file of the indicated type.');
        const media=await uploadMedia(this.client,file);if(!this.h.owns(owner)||b.selected!==selected)return;refs.push(media.media_ref);metadata.push(media);
      }
      b.values[name]=spec.type==='array'?refs:refs[0];delete b.raw[name];delete b.errors[name];b.operation=null;b.mediaMetadata={...(b.mediaMetadata||{}),[name]:metadata};
    }catch(error){if(this.h.owns(owner)&&b.selected===selected&&!this.client.isSessionLoss(error))b.errors[name]=error.publicMessage||error.message||'The file could not be uploaded.';}
    finally{this.busy=false;if(this.h.owns(owner))this.h.render();}
  }
  async inspect(){
    const b=this.buffer(),source=b.source,entrypoint=b.entrypoint,owner=this.h.owner();
    try{const value=await this.client.call('/solution-sources/inspect',{method:'POST',body:{text:source,entrypoint}});if(!this.h.owns(owner)||b.source!==source||b.entrypoint!==entrypoint)return;const previous=b.inspection?.selected;if(this.inspectionError)this.error='';this.inspectionError=false;b.inspection=value;if(value.selected&&(!b.name||b.name===previous))b.name=value.selected;this.h.render();}
    catch(error){if(this.h.owns(owner)&&!this.client.isSessionLoss(error)){this.error=error.publicMessage||'The source could not be inspected. Your code is kept; retry inspection.';this.inspectionError=true;this.h.render();}}
  }
  async upload(target){
    if(target.id!=='python-upload')return false;const file=target.files?.[0];if(!file)return true;
    if(!file.name.endsWith('.py')){this.error='Choose a Python .py file. The selected workload profile controls source size.';this.h.render();return true;}
    const b=this.buffer(),owner=this.h.owner(),source=await file.text();if(!this.h.owns(owner))return true;
    b.source=source;b.filename=file.name;b.entrypoint=null;await this.inspect();return true;
  }
  prepareVersion(saved){
    this.sandboxFields=null;this.sandboxFormKey=null;const b=this.buffer();Object.assign(b,{source:saved.source,filename:saved.filename,entrypoint:saved.entrypoint,name:saved.name,
      sandbox_profile:saved.sandbox_profile?structuredClone(saved.sandbox_profile):null,sandbox_mounts:null,model_access:saved.model_access?structuredClone(saved.model_access):null,dependencies:saved.dependencies.join('\n'),side_effects:saved.side_effects!==false,provenance:saved.provenance,versionOf:saved.id,saveOperation:null,inspection:null});
  }
  async refreshModelPlan(){const selected=this.buffer().selected,s=this.solutions.find(f=>f.id===selected);if(!s?.model_access||s.state!=='approved')return;const owner=this.h.owner();this.modelPlan=null;this.modelPlanError='';try{const plan=await this.client.call('/functions/'+s.id+'/run-plan',{method:'POST',body:{arguments:this.buffer().values}});if(this.h.owns(owner)&&this.buffer().selected===selected)this.modelPlan=plan;}catch(error){if(this.h.owns(owner)&&this.buffer().selected===selected&&!this.client.isSessionLoss(error))this.modelPlanError=error.publicMessage||'The exact model stages could not be checked. Review model setup.';}finally{if(this.h.owns(owner)&&this.buffer().selected===selected)this.h.render();}}
  modelPlanView(selected){if(!selected?.model_access)return '';const plan=this.modelPlan;return `<section class="task-function-plan" aria-label="${interfaceText("Function model stages")}"><h3>${interfaceText("Models for this run")}</h3>${this.modelPlanError?`<p role="alert">${e(this.modelPlanError)}</p><a href="#library/models">${interfaceText("Review model setup")}</a>`:plan?`<ol>${(plan.profiles||[]).map(p=>`<li><strong>${e(p.task)}</strong> → ${e(p.title)} · revision ${e(p.revision)} · ${p.placement==='docker'?'Docker':'On this computer'}<p>${Object.entries(p.limits).map(([k,v])=>e(k.replaceAll('_',' '))+': '+e(v)).join(' · ')}</p></li>`).join('')}</ol><p>This exact model plan is pinned at acceptance. A changed model or placement requires another review; it does not select a replacement silently.</p>`:`<p role="status">${interfaceText("Checking the approved model stages…")}</p>`}<button type="button" class="button secondary" data-python-action="model-plan-refresh">${interfaceText("Review current model plan")}</button></section>`;}
  async infoAction(action,id){
    const b=this.infoEdit;
    if(!b||b.saving||!b.info.enabled||id!==b.info.local_version_id)return;
    const current=()=>this.infoEdit===b&&this.h.route().endsWith('/'+id);
    const render=()=>{if(current()){this.info=b.info;this.h.render();}};
    const focus=selector=>{
      if(!current())return;
      const field=document.querySelector('[aria-labelledby=info-title] '+selector);
      field?.focus({preventScroll:true});
      field?.scrollIntoView?.({behavior:'instant',block:'nearest'});
    };
    const path='/functions/'+id+'/info';
    const refresh=async()=>{
      const ticket=b.read={};
      try{
        const latest=await this.client.call(path);
        if(b.read!==ticket||latest.local_version_id!==id||latest.revision<b.info.revision)return;
        if(b.draft&&latest.revision!==b.info.revision)b.conflict=true;
        b.info=latest;b.readFailed=false;b.committed=false;
      }catch(error){
        if(b.read===ticket&&!this.client.isSessionLoss(error))b.readFailed=true;
      }
    };
    if(action==='read'){
      b.saving=true;render();
      try{await refresh();}finally{b.saving=false;render();}
      if(b.readFailed)focus('[data-python-action=info-read]');
      return;
    }
    if(b.conflict){
      if(b.readFailed||!['local','saved'].includes(action))return;
      if(action==='saved')b.draft=null;
      b.conflict=false;b.invalid=null;b.generation++;render();focus('[data-info=summary]');return;
    }
    if(b.pending&&action!=='retry')return;
    if(action==='suggest'||action==='recover'){
      b.draft=infoUI.fillEmpty(b.draft||b.info.card,action==='recover'?b.info.recovery:b.info.suggestion.body);
      b.generation++;b.invalid=null;render();return;
    }
    if(action!=='retry'){
      b.invalid=infoUI.problem(b.info,b.draft,action);
      if(b.invalid){render();focus(b.invalid.key?'[aria-invalid=true]':'[role=alert]');return;}
      b.draft=infoUI.snapshot(b.info,b.draft);
      const body=structuredClone(infoUI.command(b.info,b.draft,action));
      b.pending={body,generation:b.generation};
    }
    if(!b.pending)return;
    const {body,generation}=b.pending;
    b.read=null;
    b.saving=true;render();
    try{
      const card=await this.client.call(path,{method:'POST',body});
      if(card.revision>=b.info.revision){
        const active=body.action==='approve'?card.revision:body.action==='withdraw'?null:b.info.active;
        b.info={...b.info,card,active,edit_state:card.state,revision:card.revision,damaged:false,recovery:null,visibility:null};
        b.committed=true;
        if(b.generation===generation&&body.action!=='withdraw')b.draft=null;
      }else b.conflict=true;
      b.pending=null;
      await refresh();
    }catch(error){
      if(this.client.isSessionLoss(error))return;
      if(error.code==='function_info_changed'){
        b.pending=null;b.conflict=true;
        b.readFailed=true;
        await refresh();
      }else if(error.status>=400&&error.status<500){
        b.pending=null;b.invalid={key:error.details?.field,text:error.code==='function_info_private'?
          (isRu()?'Описание не опубликовано. Уберите адреса, пути или секреты либо сохраните черновик.':'Not published. Remove addresses, paths or secrets, or save a draft.'):
          (isRu()?'Проверьте поля описания и размер в байтах.':'Check the fields and the description byte limit.')};
      }
    }finally{
      b.saving=false;render();
      if(b.conflict||b.invalid||b.pending)focus(b.invalid?.key?'[aria-invalid=true]':'[role=alert]');
    }
  }
  async action(action,id){
    if(action.startsWith('info-'))return this.infoAction(action.slice(5),id);
    if(action==='inspect'){await this.inspect();return;}
    if(action==='model-plan-refresh'){await this.refreshModelPlan();return;}
    if(action.startsWith('draft-cleanup-')){await this.draftAction(action);return;}
    if(this.busy)return;const runtimeConsent=action==='cuda-runtime-download';const cudaConsent=action==='cuda-build'&&document.getElementById('cuda-build-consent')?.checked,cudaProbe=action==='cuda-build'?document.getElementById('cuda-probe-model')?.value:null;const confirmations=action==='approve-sandbox'?readSandboxConfirmations(id):[],adoption=action==='adopt'&&document.getElementById('adopt-'+id)?.checked,imageConsent=action==='docker-image'&&document.getElementById('docker-image-consent')?.checked,suspiciousConsent=action==='sandbox-deps-review'&&document.getElementById('suspicious-consent-'+id)?.checked,metadataConsent=action==='sandbox-deps-review'&&document.getElementById('metadata-consent-'+id)?.checked,downloadConsent=action==='sandbox-deps-confirm'&&document.getElementById('dependency-consent-'+id)?.checked;const owner=this.h.owner(),b=this.buffer(),pending={};this.pending=pending;this.busy=true;this.error='';this.h.render();
    try{
      if(action==='docker-image'){if(!imageConsent)throw Object.assign(new Error(),{publicMessage:'Confirm the exact pinned image download first.'});this.docker=await this.client.call('/sandbox/image',{method:'POST',timeoutMs:190000,body:{image:this.docker.image,consent:true}});}
      if(action==='approve-sandbox'){const saved=this.solutions.find(s=>s.id===id);await this.client.call('/functions/'+id+'/approve-sandbox',{method:'POST',body:{operation_id:operationKey(),source_digest:saved.source_digest,sandbox_digest:saved.sandbox_digest,confirmations}});}
      if(action==='adopt'){if(!adoption)throw Object.assign(new Error(),{publicMessage:'Read the entire source and dependencies and confirm manual review first.'});const saved=this.solutions.find(s=>s.id===id);const next=await this.client.call('/functions/'+id+'/adopt',{method:'POST',body:{operation_id:operationKey(),source_digest:saved.source_digest,confirm_manual_review:true}});if(this.h.owns(owner))this.h.open('function/'+next.id);return;}
      if(action==='sandbox-deps-review'){if(!metadataConsent)throw Object.assign(new Error(),{publicMessage:'Review the package names before permitting a public PyPI metadata lookup.'});const saved=this.solutions.find(s=>s.id===id);this.sandboxDependencyReview=await this.client.call('/functions/'+id+'/sandbox-dependencies/review',{method:'POST',timeoutMs:75000,body:{source_digest:saved.source_digest,consent_metadata_lookup:true,...(suspiciousConsent?{confirm_suspicious_names:true}:{})}});this.sandboxDependencyOperation=null;}
      if(action==='sandbox-deps-confirm'){if(!downloadConsent)throw Object.assign(new Error(),{publicMessage:'Confirm the exact wheels, hashes and total download size first.'});const review=this.sandboxDependencyReview;this.sandboxDependencyOperation=this.sandboxDependencyOperation||operationKey();const next=await this.client.call('/functions/'+id+'/sandbox-dependencies/confirm',{method:'POST',timeoutMs:240000,body:{operation_id:this.sandboxDependencyOperation,review_id:review.id,review_digest:review.digest,consent:true}});if(this.h.owns(owner)){this.sandboxDependencyReview=null;this.sandboxDependencyOperation=null;this.h.open('function/'+next.id);}return;}
      if(action==='prepare-lock'){const plan=await this.client.call('/functions/'+id+'/dependency-lock',{method:'POST',timeoutMs:100000,body:{operation_id:operationKey()}});if(!this.h.owns(owner))return;this.lockPlan=plan;}
      if(action==='confirm-lock'){const saved=await this.client.call('/functions/'+id+'/dependency-lock/confirm',{method:'POST',body:{operation_id:operationKey(),plan_id:this.lockPlan.id,lock_digest:this.lockPlan.lock_digest}});if(!this.h.owns(owner))return;this.lockPlan=null;this.h.open('function/'+saved.id);return;}
      if(action==='rescan-hardware'){const hardware=await this.client.call('/local-ai/hardware/rescan',{method:'POST',body:{}});if(!this.h.owns(owner))return;this.hardware=hardware;this.hardwareState='ready';if(this.setupErrors)delete this.setupErrors.hardware;}
      if(action==='cuda-runtime-download'){if(!runtimeConsent)throw {publicMessage:'Review both CUDA archives and confirm the exact total bytes first.'};const result=await this.client.call('/local-ai/cuda-runtime',{method:'POST',body:{consent:true,runtime_digest:this.hardware.cuda_runtime.offer.runtime.sha256}});if(!this.h.owns(owner))return;this.hardware={...this.hardware,cuda_runtime:result};}
      if(action==='cuda-runtime-cancel'){const result=await this.client.call('/local-ai/cuda-runtime/cancel',{method:'POST',body:{}});if(!this.h.owns(owner))return;this.hardware={...this.hardware,cuda_runtime:result};}
      if(action==='cuda-build'){if(!cudaConsent)throw {publicMessage:'Confirm the pinned source download and build first.'};this.cudaBuild=await this.client.call('/local-ai/cuda-build',{method:'POST',body:{consent:true,profile_id:cudaProbe}});}
      if(action==='cuda-cancel'){this.cudaBuild=await this.client.call('/local-ai/cuda-build/cancel',{method:'POST',body:{}});}
      if(action==='setup'){const environment=await this.client.call('/python/environment',{method:'POST',body:{operation_id:operationKey()}});if(!this.h.owns(owner))return;this.environment=environment;}
      if(action==='save'){
        b.saveOperation=b.saveOperation||operationKey();
        const saved=await this.client.call(b.versionOf?'/functions/'+b.versionOf+'/versions':this.functionsPath(),{method:'POST',body:{operation_id:b.saveOperation,source:b.source,filename:b.filename,entrypoint:b.inspection?.selected||null,name:b.name||null,dependencies:b.dependencies.split(/\r?\n/).map(v=>v.trim()).filter(Boolean),provenance:b.provenance||'owner',side_effects:b.side_effects!==false,...(b.model_access?{model_access:b.model_access}:{}),...((b.provenance||'owner')!=='owner'?{sandbox_profile:this.sandboxFields.value()}:{})}});
        if(!this.h.owns(owner))return;b.saveOperation=null;b.versionOf=null;this.h.open('function/'+saved.id);return;
      }
      if(action==='approve'){const s=this.solutions.find(s=>s.id===id);await this.client.call(this.functionsPath()+'/'+id+'/approve',{method:'POST',body:{operation_id:operationKey(),source_digest:s.source_digest}});}
      if(action==='new-version'){
        this.prepareVersion(this.solutions.find(s=>s.id===id));
        this.h.open('library/functions?new=1&version_of='+encodeURIComponent(id));return;
      }
      if(action==='keep-runtime'){await this.client.call('/local-ai/runtimes/consents/'+id+'/keep',{method:'POST',body:{}});this.migrations=this.migrations.filter(p=>p.id!==id);return;}
      if(action==='run'){
        if(b.selected.startsWith('agent:')){
          const task=await this.client.call('/agents/runs',{method:'POST',body:{operation_id:b.operation||operationKey(),agent_id:b.selected.slice(6),prompt:b.agentPrompt||'',media:(b.agentMedia||[]).map(m=>m.media_ref)}});
          if(!this.h.owns(owner))return;b.operation=null;b.agentMedia=[];this.h.open('agent-run/'+task.id);return;
        }
        const selected=this.solutions.find(s=>s.id===b.selected),schema=functionInputSchema(selected);
        for(const [name,spec] of Object.entries(schema.properties||{}))if(spec.format==='media-ref'&&!b.values[name]?.length&&!b.values.transcript)b.errors[name]='Choose a file before running this Function.';
        if(Object.keys(b.errors).length)throw {publicMessage:'Check the highlighted function inputs.'};
        if(selected?.model_access&&(!this.modelPlan?.digest||this.modelPlan.function_id!==selected.id))throw {publicMessage:'Review the exact model stages before running this Function.'};
        const body={operation_id:b.operation||operationKey(),solution_id:b.selected,arguments:b.values,timeout_seconds:Number(b.timeout),...(selected?.model_access?{model_plan_digest:this.modelPlan.digest}:{})};b.operation=body.operation_id;
        const task=await this.client.call('/python/tasks',{method:'POST',body});
        if(!this.h.owns(owner))return;b.operation=null;this.tasks.unshift(task);this.h.open('task/'+task.id);return;
      }
      if(action==='cancel')await this.client.call(this.tasksPath()+'/'+id+'/cancel',{method:'POST',body:{}});
      if(action==='studio-force')await this.client.call('/task-models/'+id+'/force-stop',{method:'POST',body:{},timeoutMs:30000});
      if(action==='edit'){const t=this.tasks.find(t=>t.id===id);if(!this.solutions.some(s=>s.id===t.solution_id)){const saved=await this.client.call('/functions/'+t.solution_id);if(!this.h.owns(owner))return;this.solutions.push(saved);}const reused=await this.client.call('/python/tasks/'+id+'/reuse-inputs',{method:'POST',body:{}});if(!this.h.owns(owner))return;this.select(reused.solution_id);b.values={...reused.arguments};b.operation=null;await this.saveRunDraft();if(this.h.owns(owner))this.h.open('home');return;}
      if(this.h.owns(owner))await this.enter(this.h.route());
    }catch(error){if(!this.client.isSessionLoss(error)&&this.h.owns(owner))this.error=error.publicMessage||'The action is not confirmed. Check its saved status before starting another.';}
    finally{if(this.pending===pending){this.pending=null;this.busy=false;if(this.h.owns(owner))this.h.render();}}
  }
  async draftAction(action){
    if(this.busy)return;const owner=this.h.owner(),review=this.draftCleanup,consent=action==='draft-cleanup-delete'&&document.getElementById('draft-delete-consent')?.checked;
    if(action==='draft-cleanup-close'){this.draftCleanup=null;this.h.render();return;}
    this.busy=true;this.error='';this.h.render();
    try{
      if(action==='draft-cleanup-review'){const next=await this.client.call('/functions/generated-drafts/cleanup');if(this.h.owns(owner))this.draftCleanup=next;}
      if(action==='draft-cleanup-delete'){
        if(!consent)throw {publicMessage:'Confirm the exact listed drafts before deletion.'};
        await this.client.call('/functions/generated-drafts/cleanup',{method:'POST',body:{operation_id:operationKey(),preview_digest:review.digest,ids:review.candidates.map(x=>x.id),consent:true}});
        if(this.h.owns(owner)){this.draftCleanup=null;await this.enter(this.h.route());}
      }
    }catch(error){if(this.h.owns(owner)&&!this.client.isSessionLoss(error))this.error=error.publicMessage||'Draft deletion is not confirmed. Review the current list before trying again.';}
    finally{this.busy=false;if(this.h.owns(owner))this.h.render();}
  }
  title(route){return route.startsWith('task/')?this.tasks.find(t=>t.id===route.slice(5))?.name:null;}
  table(tasks=this.tasks,selected=null,serverOrder=false){return taskTable(tasks.map(t=>({...t,display:{name:t.name+(t.code_placement?' · Outside sandbox':'')+(t.engine==='worker'?' · Worker':t.source==='MCP'?' · MCP':''),function:t.kind==='agent'?`${t.name} · Version ${t.agent_version||'Not recorded'}`:t.function,device:t.engine==='worker'?(t.target||'Not recorded'):'This computer'},budget:{active_ms:Number.isFinite(t.duration_seconds)?t.duration_seconds*1000:undefined}})),{label,sort:serverOrder?null:this.h.sort?.(),selected,emptyAction:true});}
  functionTable(){
    const isDraft=s=>s.provenance==='generated'&&s.state==='draft',all=this.heads||this.solutions,items=all.filter(s=>this.draftFilter==='all'||(this.draftFilter==='generated'?isDraft(s):!isDraft(s)));
    const render=rows=>solutionTable(rows.map(s=>({manifest:{solution:{id:s.id},manifest:{title:s.name,input_schema:s.input_schema}},function_name:s.entrypoint,pending_version:s.pending_version,code_approved:s.state==='approved',python_setup:s.trust_mode!=='docker_sandbox'&&this.environment?.state!=='ready',status_label:s.code_placement?'Outside sandbox':s.provenance==='generated'&&s.state==='draft'?'Generated draft':s.state==='approved'?null:s.state==='migration_pending'?'Needs review':'Not approved',capabilities:{run:s.state==='approved'&&(s.trust_mode==='docker_sandbox'?this.docker?.ready:this.environment?.state==='ready')}})));
    const groups=new Map();for(const s of items.filter(s=>isDraft(s)&&s.generated_by)){const g=s.generated_by,key=g.run_id;if(!groups.has(key))groups.set(key,[]);groups.get(key).push(s);}
    return `<div class="local-filter-panel"><div class="local-field"><label for="generated-draft-filter">${ui('Show Functions')}</label><select id="generated-draft-filter" data-generated-draft-filter><option value="all" ${this.draftFilter==='all'?'selected':''}>${ui('All Functions')}</option><option value="owner" ${this.draftFilter==='owner'?'selected':''}>${ui('Approved and owner Functions')}</option><option value="generated" ${this.draftFilter==='generated'?'selected':''}>${ui('Generated drafts')}</option></select></div></div>${items.some(s=>!isDraft(s)||!s.generated_by)?render(items.filter(s=>!isDraft(s)||!s.generated_by)):items.length?'':`<p>${interfaceText("No Functions match this filter.")}</p>`}${[...groups.entries()].map(([id,rows])=>`<section class="local-section"><h3>Generated drafts · ${e(rows[0].generated_by.agent_name)} · v${e(rows[0].generated_by.agent_version)}</h3><p><a href="#agent-run/${e(id)}">Agent run ${e(id.slice(-8))}</a></p>${render(rows)}</section>`).join('')}${all.some(isDraft)?`<button class="button secondary" data-python-action="draft-cleanup-review">${interfaceText("Review unused drafts")}</button>`:''}${this.draftCleanup?`<section class="local-section" aria-label="${interfaceText("Delete unused generated drafts")}"><h3>${interfaceText("Delete unused generated drafts?")}</h3><p>${e(this.draftCleanup.notice)}</p><ul>${this.draftCleanup.candidates.map(c=>`<li>${e(c.name)} · ${e(c.generated_by.agent_name)} · run ${e(c.generated_by.run_id.slice(-8))}</li>`).join('')||`<li>${interfaceText("No unused generated drafts.")}</li>`}</ul><div class="local-form"><label class="agent-choice"><input type="checkbox" id="draft-delete-consent">${interfaceText("I confirm deletion of exactly these unused generated drafts from Library.")}</label></div><div class="local-actions"><button class="button secondary" data-python-action="draft-cleanup-delete" ${!this.draftCleanup.candidates.length?'disabled':''}>${interfaceText("Delete listed drafts")}</button><button class="button secondary" data-python-action="draft-cleanup-close">${interfaceText("Keep drafts")}</button></div></section>`:''}`;
  }
  modelAccessFields(){
    const access=this.buffer().model_access,profiles=[...this.modelProfiles,...(access?.profiles||[]).filter(id=>!this.modelProfiles.some(m=>m.id===id)).map(id=>({id,title:id,state:'not_ready'}))];
    return `<details ${access?'open':''}><summary>${interfaceText("Model access")}</summary><label class="agent-choice"><input type="checkbox" id="python-model-access" ${access?'checked':''}>${interfaceText("Allow this Function to call local models")}</label>${access?`<fieldset><legend>${interfaceText("Allowed models")}</legend>${profiles.map(m=>`<label class="agent-choice"><input type="checkbox" data-model-scope-profile="${e(m.id)}" ${(access.profiles||[]).includes(m.id)?'checked':''}>${e(m.title||m.id)} · ${m.state==='ready'?'Ready':m.state==='in_cache'?'In cache':'Needs setup'}</label>`).join('')||'<p>Choose and verify a model in Library → Models first.</p>'}</fieldset><label class="local-field">${interfaceText("Model calls")}<input type="text" inputmode="numeric" pattern="[0-9]+" data-model-scope-limit="calls" required value="${e(access.calls??access.max_calls??2)}"></label><label class="local-field">${interfaceText("Total model tokens")}<input type="text" inputmode="numeric" pattern="[0-9]+" data-model-scope-limit="tokens" required value="${e(access.tokens??access.max_tokens??8192)}"></label>${accessFields(access,this.taskProfiles||[])}<p>This total includes language-model input and output, including instructions, tool descriptions and repeated history. It can exceed one model context. Calls share Personal resources and the calling Agent's budget; this is one shared charge, not a second Agent charge. These permissions belong to the new version and require your approval.</p>`:''}</details>`;
  }
  sandboxEditor(){const b=this.buffer(),key=String(this.client.session?.installation_id)+':'+(b.versionOf||'new');if(this.sandboxDefaults&&(!this.sandboxFields||this.sandboxFormKey!==key)){this.sandboxFields=new SandboxFields(b.sandbox_profile||this.sandboxDefaults.profile,()=>this.h.render());if(b.sandbox_mounts)this.sandboxFields.mounts=b.sandbox_mounts;this.sandboxFormKey=key;}return this.sandboxFields?.page()||`<p>${interfaceText("Sandbox defaults are unavailable. Open Setup.")}</p>`;}
  sandboxApproval(s){const review=this.sandboxDependencyReview?.solution_id===s.id?this.sandboxDependencyReview:null;return `${sandboxSummary(s)}${(s.dependency_preview?.standard_library||[]).map(x=>`<p>${e(x.name)} · standard library, not installed</p>`).join('')}${s.dependency_preview?.suspicious?.length?`<ul>${s.dependency_preview.suspicious.map(x=>`<li>${e(x.warning)}</li>`).join('')}</ul><div class="local-form"><label class="agent-choice"><input type="checkbox" id="suspicious-consent-${e(s.id)}">${interfaceText("I separately confirm these suspicious package spellings before contacting PyPI.")}</label></div>`:''}${s.dependencies.length&&!s.dependency_lock?`<label class="agent-choice"><input type="checkbox" id="metadata-consent-${e(s.id)}">${interfaceText("I reviewed these exact package names and permit binary-only resolution on public PyPI, including reading wheel metadata. No source builds or host installation.")}</label><button class="button secondary" data-python-action="sandbox-deps-review" data-python-id="${e(s.id)}">${interfaceText("Review binary dependencies")}</button>`:''}${review?`<section aria-label="${interfaceText("Binary dependency review")}"><h3>${interfaceText("Review exact wheel download")}</h3><p>${e(review.lock.total_bytes)} bytes total · Linux ${e(review.lock.machine)} / Python ${e(review.lock.python_version)}</p><ul>${review.lock.packages.map(w=>`<li>${e(w.filename)} · ${e(w.bytes)} bytes<br>SHA256 ${e(w.sha256)}</li>`).join('')}</ul><label class="agent-choice"><input type="checkbox" id="dependency-consent-${e(s.id)}">${interfaceText("I approve downloading these exact binary wheels under their licenses and creating a new unapproved Function version.")}</label><button class="button secondary" data-python-action="sandbox-deps-confirm" data-python-id="${e(s.id)}">${interfaceText("Prepare reviewed wheels and create version")}</button></section>`:''}${s.state==='approved'?`<a class="button primary" href="#home?function=${e(s.id)}">${ui('Run on Home')}</a>`:`${sandboxConfirmations(s,s.id)}<button class="button primary" data-python-action="approve-sandbox" data-python-id="${e(s.id)}" ${this.busy||s.state==='deleted'||s.dependencies.length&&!s.dependency_lock?'disabled':''}>${interfaceText("Approve sandbox version")}</button>`}<details><summary>${interfaceText("Adopt as trusted owner code")}</summary><p>${interfaceText("This creates a new owner version with your account permissions, outside Docker. The historical sandbox version remains unchanged. The new version needs separate approval.")}</p><label class="agent-choice"><input type="checkbox" id="adopt-${e(s.id)}">${interfaceText("I manually reviewed all source and dependencies and accept this as my trusted owner code.")}</label><button class="button secondary" data-python-action="adopt" data-python-id="${e(s.id)}">${interfaceText("Create trusted owner draft")}</button></details>`;}
  page(route){
    const b=this.buffer(),message=this.error?`<p class="local-message local-error" role="alert">${e(this.error)}</p>`:'';
    if(route.startsWith('task/')&&this.task?.kind==='preset')return message+`<section class="local-card"><h2>${e(this.task.name)}</h2><a href="#studio/run/${e(this.task.id)}">${interfaceText("Open Studio run")}</a></section>`;
    if(route.startsWith('task/')&&this.task?.kind==='studio')return message+`<section class="local-card task-run-detail"><h2>${e(this.task.name)}</h2>${taskFacts(this.task)}${!this.task.end_confirmed?`<button class="button secondary" data-python-action="cancel" data-python-id="${e(this.task.id)}" ${this.busy?'disabled':''}>${interfaceText("Stop")}</button>${['unknown','cancelling'].includes(this.task.state)?`<button class="button secondary" data-python-action="studio-force" data-python-id="${e(this.task.id)}" ${this.busy?'disabled':''}>${interfaceText("Force stop model")}</button>`:''}`:''}<a class="button primary" href="#studio/${e(this.task.task)}?run=${e(this.task.id)}">${interfaceText("Open Studio result")}</a></section>`;
    if(this.loading&&!this.environment)return message+`<p role="status">${interfaceText("Reading local Python status…")}</p>`;
    if(route==='setup')return message+`${this.hardware?`<section class="local-card"><h2>${interfaceText("This computer")}</h2><p>${e(this.hardware.cpu.name||this.hardware.os)} · ${e(this.hardware.cpu.performance??'Unknown')} performance / ${e(this.hardware.cpu.efficiency??'Unknown')} efficiency cores · ${Math.round(this.hardware.memory.total_bytes/2**30)} GiB RAM</p><p>${Math.round(this.hardware.memory.available_bytes/2**30)} GiB available · ${Math.round(this.hardware.disk.free_bytes/2**30)} GiB disk free · ${e(this.hardware.gpus.map(g=>(g.backend==='Metal'?'Metal':g.vendor)+' '+(g.available?'available':'detected; runtime unverified')).join(', ')||'No supported GPU detected')}</p><p><a href="#library/models">${interfaceText("Choose a model and review compatibility")}</a></p></section>`:''}${gpuSetup(this.hardware,this.cudaBuild,this.gpuModels||[])}<section class="local-card"><h2>${interfaceText("Python")}</h2><p role="status">${e(label(this.environment?.state||'not_ready'))}</p>${notice()}${this.environment?.state==='ready'?`<p>Python ${e(this.environment.version.join('.'))}</p><p><code>${e(this.environment.python)}</code></p><a class="button primary" href="#library/functions?new=1">${interfaceText("Add a function")}</a>`:`<button class="button primary" data-python-action="setup" ${this.busy?'disabled':''}>${ui(this.busy?'Preparing Python…':'Set up Python')}</button>`}<details><summary>${interfaceText("Advanced")}</summary><p><a href="#solutions?mode=advanced">${interfaceText("VM execution")}</a> · <a href="#new">${interfaceText("Advanced task options")}</a></p></details></section>${dockerSetup(this.docker)}`;
    if(route==='solutions'){
      if((this.h.query?.()||new URLSearchParams()).get('new')==='1')return message+`<section class="local-card"><h2>${b.versionOf?'New Function version':'New function'}</h2><form id="python-save" class="local-form"><div class="local-field"><label for="python-source">${interfaceText("Python source")}</label><textarea id="python-source" rows="10"  placeholder="${interfaceText("Paste your own Python function")}">${e(b.source)}</textarea></div><div class="local-actions"><button class="button secondary" type="button" data-python-file>${interfaceText("Choose Python file")}</button>${filePicker(`accept=".py,text/x-python" id="python-upload" hidden aria-label="Python file"`)}<span class="personal-cell-value">${e(b.filename)}</span></div>${(b.inspection?.functions?.length||0)>1?`<label class="local-field" for="python-entrypoint">${interfaceText("Function")}<select id="python-entrypoint"><option value="">${interfaceText("Choose a function")}</option>${b.inspection.functions.map(f=>`<option ${b.inspection.selected===f.name?'selected':''}>${e(f.name)}</option>`).join('')}</select></label>`:''}<label class="local-field" for="python-name">${interfaceText("Name")}<input id="python-name" value="${e(b.name)}" placeholder="${interfaceText("Name from the selected function")}"></label><div class="local-field"><label for="python-dependencies">${interfaceText("Dependencies (PyPI, one per line)")}</label><textarea id="python-dependencies" rows="2" placeholder="${interfaceText("numpy")}">${e(b.dependencies)}</textarea></div><label class="agent-choice"><input type="checkbox" id="python-side-effects" ${b.side_effects!==false?'checked':''}>${interfaceText("Has side effects")}</label>${this.h.sandboxSupported?.()?`<div class="local-field"><label for="python-provenance">${interfaceText("Code origin")}</label><select id="python-provenance"><option value="owner" ${!b.provenance||b.provenance==='owner'?'selected':''}>${interfaceText("My own reviewed code (trusted local)")}</option><option value="generated" ${b.provenance==='generated'?'selected':''}>${interfaceText("Model-generated code (Docker)")}</option><option value="external" ${b.provenance==='external'?'selected':''}>${interfaceText("External code (Docker)")}</option></select></div>${(b.provenance||'owner')!=='owner'?this.sandboxEditor():this.modelAccessFields()}`:this.modelAccessFields()}${infoUI.preview(b.inspection)}<p>${interfaceText("Source is inspected without running it. You will approve it separately.")}</p>${this.inspectionError?`<p>${interfaceText("Keep this editor open. Change the saved workload profile in another tab, then retry here.")}</p><a href="#settings/resources" target="_blank" rel="noopener">${interfaceText("Review parsing budgets in Resources")}</a><button type="button" class="button secondary" data-python-action="inspect">${interfaceText("Retry inspection")}</button>`:''}${b.inspection?.functions?.find(f=>f.name===b.inspection.selected)?.diagnostic?`<p role="alert">${e(b.inspection.functions.find(f=>f.name===b.inspection.selected).diagnostic)}</p>`:''}<button class="button primary" type="submit" ${this.busy||!b.inspection?.functions?.find(f=>f.name===b.inspection.selected)?.supported?'disabled':''}>${b.versionOf?'Create version':'Create function'}</button></form></section>`;
      return message+`<section class="local-card local-section-stack"><div class="local-actions"><a class="button primary" href="#library/functions?new=1">${ui('New function')}</a></div>${this.functionTable()}<details><summary>${ui('Advanced')}</summary><a href="#solutions?mode=advanced">${interfaceText("VM functions")}</a></details></section>`;
    }
    if(route.startsWith('solution/')){
      const s=this.solutions.find(s=>s.id===route.slice(9));if(!s)return message+`<p>${interfaceText("Function not found.")}</p>`;
      return message+masterDetail(this.functionTable(),`<section class="local-card"><h2>${e(s.name)}</h2>${this.info?.local_version_id===s.id?infoUI.editor(this.info,this.infoEdit):''}<a class="button secondary" href="#studio/presets/new?function=${e(s.id)}">${e(studioMessage('studio.createScenario'))}</a><p>${e(studioMessage('studio.entityHomeHelp'))}</p>${s.trust_mode==='docker_sandbox'?`<p>${interfaceText("Container limits enforced by Docker")}</p>`:notice()}${s.generated_by?.name==='splime-official'?`<p>${interfaceText("Official splime recipe · reviewed draft")}</p>`:s.generated_by?`<p>${s.state==='draft'?'Generated draft':'Generated by'} · ${e(s.generated_by.agent_name)} · v${e(s.generated_by.agent_version)} · <a href="#agent-run/${e(s.generated_by.run_id)}">${interfaceText("Agent run")}</a></p>`:''}${codeStatus(s,this.environment)}${s.migration_notice?`<p role="alert">${e(s.migration_notice)}</p>`:''}${s.function_ref?`<p><code title="${e(s.function_ref.version_id)}">Version ${e(s.version||1)} · ${e(s.function_ref.version_id.slice(0,7))}</code></p><button class="button secondary" data-python-action="new-version" data-python-id="${e(s.id)}">${interfaceText("New version")}</button>${this.versions.length>1?`<details><summary>${interfaceText("Version history")}</summary><ul>${this.versions.map(v=>`<li><a href="#function/${e(v.id)}">Version ${e(v.version)}</a> · ${v.state==='approved'?'Approved':v.state==='revoked'?'Revoked':v.state==='deleted'?'Deleted from Library':'Not approved'}</li>`).join('')}</ul></details>`:''}`:''}<p>Has side effects: ${s.side_effects!==false?'Yes':'No'}. Change this in a new version and approve that version separately.</p>${s.code_placement?`<p>${interfaceText("Outside sandbox · host consent for this version")}</p>`:''}${s.model_access?`<h3>${interfaceText("Model access")}</h3>${taskAccessReview(s.model_access,this.taskProfiles)}<p>${interfaceText("Changes need a new version and approval.")}</p>`:`<p>${interfaceText("Model access: Not allowed.")}</p>`}<pre class="local-text">${e(s.source)}</pre><p>Dependencies: ${e(s.dependencies.join(', ')||'None')}</p>${s.state==='approved'&&s.trust_mode!=='docker_sandbox'?`<button class="button secondary" data-python-action="prepare-lock" data-python-id="${e(s.id)}" ${this.busy?'disabled':''}>${interfaceText("Prepare worker export")}</button>`:''}${this.lockPlan?.function_id===s.id?`<section aria-label="${interfaceText("Dependency lock review")}"><h3>${interfaceText("Review dependency lock")}</h3><pre>${e(this.lockPlan.dependencies.join('\n'))}</pre><p>${e(this.lockPlan.notice)}</p><button class="button secondary" data-python-action="confirm-lock" data-python-id="${e(s.id)}">${interfaceText("Confirm lock and create version")}</button></section>`:''}${s.trust_mode==='docker_sandbox'?this.sandboxApproval(s):s.state==='approved'?`<a class="button primary" href="#home?function=${e(s.id)}">${ui('Run on Home')}</a>`:`<p>${interfaceText("Approve this exact code and its dependencies for execution with your user permissions.")}</p><button class="button primary" data-python-action="approve" data-python-id="${e(s.id)}" ${this.busy||s.state==='migration_pending'?'disabled':''}>${interfaceText("Approve code")}</button>`}</section>`,{kind:'solutions',selected:true});
    }
    if(route.startsWith('task/')){
      const t=this.tasks.find(t=>t.id===route.slice(5));if(!t)return message+`<p>${interfaceText("Task not found.")}</p>`;
      const detail=`<section class="local-card"><h2>${e(t.name)}</h2><p role="status">${e(label(t.state,t))} · ${t.trust_mode==='docker_sandbox'?'Docker sandbox':(t.runtime||t.engine)==='dependency_preparation'?'Dependency preparation':t.engine==='worker'?'Worker':'Native Python'} · ${e(t.source)}</p>${t.approval_mode==='one_shot'?`<p>${interfaceText("Approved for this run · exact proposed code and sandbox.")}</p>`:''}${t.queue_reason?`<p role="status">${e(t.queue_reason)}</p>`:''}${tokenLimit(t,{functionId:t.solution_id,agentId:t.agent_version_id})}${tokenUsage(t.token_accounting)}${t.model_calls?.length?`<details><summary>${interfaceText("Model calls")}</summary><p>${e(t.model_usage.calls)} ${t.model_usage.calls===1?'call':'calls'} · ${e(t.model_usage.tokens)} tokens used or conservatively reserved.</p><ul>${t.model_calls.map(c=>`<li><a href="#library/models?model=${e(c.profile_id)}">${e(c.profile_id)}</a> · ${e(label(c.state,c))} · ${c.request_end_confirmed?'END confirmed':'Waiting for END'}${c.task_model_id&&c.task&&c.task!=='chat'?` · <a href="#studio/${e(c.task)}?run=${e(c.task_model_id)}">${interfaceText("Open stage result")}</a>`:''}</li>`).join('')}</ul></details>`:''}${t.trust_mode==='docker_sandbox'?`<p>${interfaceText("Container limits enforced by Docker")}</p>${t.sandbox_weakenings?.length?`<h3>${interfaceText("Custom sandbox")}</h3><ul>${t.sandbox_weakenings.map(k=>`<li>${sandboxWarning(t,k)}</li>`).join('')}</ul>`:''}`:''}${t.error?`<h3>${e(t.error.type)}</h3><p>${e(t.error.message)}</p>${t.error.traceback?`<pre class="local-text">${e(t.error.traceback)}</pre>`:''}`:''}${t.state==='succeeded'?`<h3>${interfaceText("Result")}</h3>${readableResult(t.result,{key:'function:'+t.id+':result'})}`:''}${t.events?.length&&!terminal(t.state)?`<p role="status">${e(t.events.at(-1).message)}</p>`:''}${!terminal(t.state)?`<button class="button secondary" data-python-action="cancel" data-python-id="${e(t.id)}" ${t.state==='cancelling'?'disabled':''}>${interfaceText("Cancel")}</button>`:(t.runtime||t.engine)==='dependency_preparation'?`<p>${interfaceText("Dependency metadata is retained for the explicit source review. Open the Function to continue.")}</p>`:t.engine==='worker'?`<p>${interfaceText("Open this Run in Console or submit an explicit new SDK call. Worker inputs and logs may not have been retained.")}</p>`:`<button class="button primary" data-python-action="edit" data-python-id="${e(t.id)}">${interfaceText("Edit inputs and run")}</button>`}<details><summary>${interfaceText("Inputs and logs")}</summary><pre class="local-text">${e(JSON.stringify(t.arguments,null,2))}</pre><h3>${interfaceText("stdout")}</h3><pre class="local-text">${e(t.stdout??'Not recorded')}</pre><h3>${interfaceText("stderr")}</h3><pre class="local-text">${e(t.stderr??'Not recorded')}</pre><p>Logs are capped at 64 KB per stream.${t.logs_truncated?' Additional output was discarded.':''}</p></details>${t.recovery?`<p>${e(t.recovery.action)}</p>`:''}</section>`;
      return message+masterDetail('<section class="local-card">'+this.table(this.tasks,t.id)+'</section>',detail,{selected:true});
    }
    if(route==='tasks'){
      const historyParams=this.h.query?.()||new URLSearchParams(),filter=historyParams.get('filter'),worker=historyParams.get('scope')==='worker';const historyLink=(cursor)=>{const copy=new URLSearchParams(historyParams);if(cursor)copy.set('cursor',cursor);else copy.delete('cursor');return '#tasks'+(copy.size?'?'+copy:'');};
      const visible=worker?this.tasks.filter(t=>t.engine==='worker'):this.tasks;
      return message+`<section class="local-card local-section-stack"><header class="local-section"><p>${ui(worker?'Worker Runs from configured connections.':'Native Functions, Agents and Studio. Search covers saved names, types, models and IDs; audio, OCR and result contents are excluded.')}</p><div class="local-actions">${worker?`<a href="#tasks">${ui("Back to native tasks")}</a>`:`<a href="#tasks?scope=worker">${ui("Worker Run history")}</a>`}</div></header><div class="local-filter-panel"><label class="local-field">${ui('Search native tasks')}<input id="python-history-search" type="search" maxlength="256" value="${e(this.historySearch||'')}" ${worker?'disabled':''}></label><div class="local-actions"><label class="local-field">${ui('Status')}<select id="python-history-status">${['all','active','attention','queued','running','waiting_for_answer','succeeded','partial','failed','cancelled','unknown'].map(v=>`<option value="${v}" ${(filter==='running'?'active':filter==='attention'?'attention':historyParams.get('status')||'all')===v?'selected':''}>${e(ui(v==='all'?'All statuses':label(v)))}</option>`).join('')}</select></label><label class="local-field">${ui('Sort')}<select id="python-history-sort"><option value="newest" ${historyParams.get('sort')!=='oldest'?'selected':''}>${ui('Newest first')}</option><option value="oldest" ${historyParams.get('sort')==='oldest'?'selected':''}>${ui('Oldest first')}</option></select></label><label class="local-field">${ui('Kind')}<select id="python-task-kind">${['all','function','agent','studio'].map(k=>`<option value="${k}" ${(this.taskKind||'all')===k?'selected':''}>${e(ui(k[0].toUpperCase()+k.slice(1)))}</option>`).join('')}</select></label></div></div><section class="local-section" aria-label="${interfaceText("Task history")}">${this.historyWarnings.map(w=>`<p role="status">${e(w.reason)}</p>`).join('')}${!visible.length&&(this.tasks.length||['q','status','kind','filter'].some(k=>historyParams.has(k)))?`<p>${filter==='running'||historyParams.get('status')==='active'?ui('No active tasks.'):ui('No tasks match these filters.')}</p><a href="#tasks">${ui('Clear filters and view history')}</a>`:this.table(visible,null,!worker)}${!worker?`<nav class="local-actions" aria-label="${interfaceText("Native task pages")}">${historyParams.has('cursor')?`<a class="button secondary" href="${e(historyLink(null))}">${ui('First page')}</a>`:''}${this.historyNext?`<a class="button secondary" href="${e(historyLink(this.historyNext))}">${ui('Next page')}</a>`:`<p>${ui('End of saved history for these filters.')}</p>`}<p>${ui('Up to 50 tasks per page.')}</p></nav>`:''}</section><details class="personal-task-options"><summary>${ui('Task options')}</summary><a href="#tasks?mode=advanced">${ui('Advanced VM history · separate task system')}</a></details></section>`;
    }
    const agent=this.agents.find(a=>'agent:'+a.id===b.selected),selected=this.solutions.find(s=>s.id===b.selected),fields=selected?inputFields(functionInputSchema(selected),b.values,b.errors,'python-argument',b.raw,selected.input_order,b.mediaMetadata):'';
    const attention=this.tasks.filter(t=>['queue_timeout','answer_timeout','waiting_for_answer','failed','timed_out','interrupted','unknown','revoked'].includes(t.state)||t.state.startsWith('budget_'));
    return message+`${(this.migrations||[]).map(p=>`<section class="local-card"><p>${interfaceText("Your installed chat models keep running on this computer. Review the runtime placement when convenient.")}</p><button class="button secondary" data-python-action="keep-runtime" data-python-id="${e(p.id)}">${interfaceText("Keep")}</button><a href="#settings/advanced/runtimes">${interfaceText("Review")}</a></section>`).join('')}${this.h.homeActions?.page()||''}<p class="personal-info-line">${isRu()?'При запуске проверяем права и доступные ресурсы.':'Local execution uses your permissions and resource checks.'} <a href="#about" title="${interfaceText("Owner Functions are trusted local code, not a sandbox. Resource checks track usage; they are not hard OS limits. Generated or external code requires the reviewed Docker sandbox.")}">${ui('About safety and limits')}</a></p><div class="personal-home-grid"><section class="local-card personal-composer"><h2>${ui('Run a task')}</h2>${selected?.trust_mode==='docker_sandbox'?`<p>${interfaceText("Container limits enforced by Docker")}</p>`:selected?notice()+codeStatus(selected,this.environment):agent?`<p>${interfaceText("Each selected Function keeps its approved trust mode.")}</p>`:''}${selected?.trust_mode==='docker_sandbox'?(!this.docker?.ready?`<p>${interfaceText("Docker needs setup.")} <a href="#setup">${interfaceText("Open setup")}</a></p>`:''):!agent&&!selected&&this.environment?.state!=='ready'?`<p>${ui('Python setup required')} · ${setupPython()}</p>`:''}${this.solutions.length||this.agents.length?`<form id="python-run" class="local-form"><label class="local-field" for="python-solution">${ui('Function or Agent')}<select id="python-solution"><option value="">${ui('Choose a Function or Agent')}</option>${this.solutions.map(s=>`<option value="${e(s.id)}" ${s.id===b.selected?'selected':''}>${e(s.name)}${s.state==='approved'?'':' · Not approved'}</option>`).join('')}${this.agents.map(a=>`<option value="agent:${e(a.id)}" ${a===agent?'selected':''}>${e(a.name)} · Agent${a.state==='approved'?'':' · Not approved'}</option>`).join('')}</select></label>${agent?`<p>Model: ${e(agent.definition.model_profile)}</p><label class="local-field" for="agent-prompt">${interfaceText("Task")}<textarea id="agent-prompt" required  rows="4" placeholder="${interfaceText("Describe the task for this Agent")}">${e(b.agentPrompt||'')}</textarea></label><label class="local-field">Files for this Agent${filePicker(`id="agent-media"  multiple accept="audio/*,video/*,image/png,image/jpeg,image/webp,application/pdf"`)}</label>${(b.agentMedia||[]).map(m=>`<p>${e(m.filename||m.media_type)} · available only to this run and its descendants</p>`).join('')}`:''}${selected?.generated_by?.recipe_id==='meeting-notes'&&b.values.transcript?`<p role="status">Using a saved transcript · ${b.values.transcript.segments?.length||0} segments. The recording is optional; transcription and speaker detection are not repeated.</p>`:''}${fields}${this.runDraftStatus?`<p role="status">${e(this.runDraftStatus)}</p>`:''}${this.modelPlanView(selected)}${this.solutions.filter(s=>s.pending_version).map(s=>`<p>${e(s.name)} · <a href="#function/${e(s.pending_version.id)}">Version ${e(s.pending_version.version)} · awaiting approval</a></p>`).join('')}<details class="personal-options"><summary>${ui('Options')}</summary><label class="local-field" for="python-timeout">${ui('Timeout (seconds)')}<input id="python-timeout" type="text" inputmode="decimal" data-numeric-argument value="${e(b.timeout)}"></label><a href="#new">${ui('Advanced task options')}</a></details><button class="button primary" type="submit" ${this.busy||(agent?agent.state!=='approved':selected?.state!=='approved'||selected?.model_access&&!this.modelPlan?.digest||(selected?.trust_mode==='docker_sandbox'?!this.docker?.ready:this.environment?.state!=='ready'))?'disabled':''}>${ui('Run')}</button></form>`:`<p>${interfaceText("Add your own Python function to start.")}</p><a class="button primary" href="#library/functions?new=1">${interfaceText("Add a function")}</a>`}</section>${attention.length?`<section class="local-card personal-attention"><h2><a href="#tasks?filter=attention">${ui('Needs attention')}</a></h2>${this.table(attention.slice(0,3))}</section>`:''}<section class="local-card personal-recent"><h2>${ui('Recent conversations')}</h2>${(this.recentChats||[]).length?`<ul class="home-conversations">${this.recentChats.slice(0,3).map(c=>`<li><a href="#chat/${e(c.id)}">${icon('chat')}<span>${e(c.title)}</span><small>${chatPlacement(c.backend)}</small></a></li>`).join('')}</ul>`:`<p><a href="#chat">${ui('Start a chat')}</a></p>`}<h2>${ui('Recent tasks')}</h2>${this.tasks.length?this.table(this.tasks.slice(0,5)):`<p>${ui('Your results will appear here.')}</p>`}<a href="#tasks">${ui('View all tasks')}</a></section></div>`;
  }
}
