import {ui as interfaceText} from './ui-copy.js';
import {ui} from './ui-copy.js';
/** Presentation of existing capabilities only. No execution commands or registry. */
import {escapeText as e} from './client.js';
import {icon} from '../icons.js';
import {taskTable} from './density.js';
import {usageText as t} from './usage-i18n.js';
const uuid13='[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}';
const valid13=new RegExp(`^(hub|hub/trust|hub/publish|hub/plan/[0-9a-f-]{36}|privacy|studio|studio/processes|studio/sources|studio/process/${uuid13}|studio/presets/new|studio/presets/edit/${uuid13}|studio/preset/${uuid13}|studio/run/${uuid13}|studio/(?:asr.transcribe|audio.diarize|ocr.document|vision.describe|tts.speak|image.remove_background|image.generate|image.edit|image.upscale|text.rerank)|runtimes|recipes|chat|chat/${uuid13}|agents|agent/${uuid13}|agent-run/${uuid13}|overview|setup|sandbox|general|about|proxy|external-mcp|mcp|tasks|attention|queue|schedules|inbox|new|diagnostics|resources|models|rules|solutions|devices|remote/[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}|solution/${uuid13}|schedule/${uuid13}|draft/${uuid13}|task/${uuid13})$`);
const aliases13={'settings/proxy':'proxy','settings/integrations/mcp':'external-mcp','settings/privacy':'privacy','settings/advanced/runtimes':'runtimes','library/recipes':'recipes','settings/advanced':'sandbox',system:'resources',install:'setup',automation:'tasks',context:'rules',home:'overview',library:'solutions','library/solutions':'solutions','library/agents':'agents','library/functions':'solutions','library/models':'models',settings:'general','settings/general':'general','settings/resources':'resources','settings/devices':'devices','settings/integrations':'mcp','settings/diagnostics':'diagnostics','settings/context':'rules','settings/about':'about','tasks/scheduled':'schedules','tasks/inbox':'inbox'};
const paths13={proxy:'settings/proxy','external-mcp':'settings/integrations/mcp',privacy:'settings/privacy',runtimes:'settings/advanced/runtimes',recipes:'library/recipes',sandbox:'settings/advanced',agents:'library/agents',overview:'home',solutions:'library/functions',models:'library/models',general:'settings/general',resources:'settings/resources',devices:'settings/devices',mcp:'settings/integrations',diagnostics:'settings/diagnostics',rules:'settings/context',about:'settings/about',attention:'tasks?filter=attention',queue:'tasks?filter=running',schedules:'tasks/scheduled',inbox:'tasks/inbox'};
export function routeInfo13(hash){
 const raw=String(hash||'').replace(/^#/,''),mark=raw.indexOf('?'),path=mark<0?raw:raw.slice(0,mark),suffix=mark<0?'':raw.slice(mark);
 let route=aliases13[path]||path||'overview';
 if(path.startsWith('function/'))route='solution/'+path.slice(9);
 if(path.startsWith('remote/')){try{route='remote/'+decodeURIComponent(path.slice(7));}catch{return {route:'missing',hash:'#'+raw,alias:false};}}
 let decodedLength;try{decodedLength=decodeURIComponent(raw).length;}catch(error){if(!(error instanceof URIError))throw error;return {route:'missing',hash:'#'+raw,alias:false};}
 if(raw.length>8192||decodedLength>1024||!valid13.test(route))return {route:'missing',hash:'#'+raw,alias:false};
 let canonical=paths13[route]||(route.startsWith('solution/')?'function/'+route.slice(9):route);
 if(['attention','queue'].includes(route))route='tasks';
 const target='#'+canonical+(canonical.includes('?')?(suffix?'&'+suffix.slice(1):''):suffix);
 return {route,hash:target,alias:target!=='#'+raw};
}
export function section13(r){return ['privacy','runtimes','setup','sandbox','general','resources','diagnostics','devices','proxy','external-mcp','mcp','rules','about'].includes(r)?'settings':r==='recipes'||r==='models'||r==='solutions'||r==='agents'||r.startsWith('agent/')||r.startsWith('solution/')?'library':r==='hub'||r.startsWith('hub/')?'hub':r==='overview'||r==='missing'?'home':'tasks';}
export function hubTitle13(r){return r==='hub/trust'?t('hub.route.trust','Hub trust'):r==='hub/publish'?t('hub.route.publish','Publish to Hub'):r.startsWith('hub/plan/')?t('hub.route.plan','Installation review'):null;}
export function navigation13(r,hash=globalThis.location?.hash||''){
 const section=r==='studio'||r.startsWith('studio/')?'studio':r==='chat'||r.startsWith('chat/')?'chat':section13(r),top=[['home','Home','home'],[globalThis.matchMedia?.('(max-width:600px)').matches?'chat?view=list':'chat','Chat','chat'],['studio','Studio','studio'],['tasks','Tasks','tasks'],['hub','Hub','hub'],['library/functions','Library','library'],['settings/general','Settings','settings']];
 const children=section==='settings'?[['general','General'],['privacy','Privacy & usage'],['resources','Resources'],['sandbox','Advanced'],['runtimes','Model runtimes'],['devices','Devices'],['mcp','Integrations'],['proxy','Proxy'],['rules','Context'],['diagnostics','Diagnostics'],['about','About']]:section==='library'?[['solutions','Functions'],['agents','Agents'],['models','Models'],['recipes','Recipes']]:section==='tasks'?[['tasks','All'],['tasks?filter=running','Running'],['tasks?filter=attention','Needs attention'],['schedules','Scheduled'],['tasks?filter=drafts','Drafts'],['inbox','Inbox']]:[];
 const filter=new URLSearchParams(hash.split('?')[1]||'').get('filter');
 const active=x=>x.includes('?')?r==='tasks'&&filter===x.split('filter=')[1]:(r==='external-mcp'&&x==='mcp'||r===x&&!(x==='tasks'&&['attention','running','drafts'].includes(filter)))||(x==='tasks'&&(r.startsWith('task/')||r.startsWith('agent-run/')))||(x==='solutions'&&r.startsWith('solution/'))||(x==='agents'&&r.startsWith('agent/'))||(x==='schedules'&&r.startsWith('schedule/'));
 const link=([path,label,key],secondary=false)=>`<a href="#${path}" ${secondary?'class="personal-nav-secondary"':''} aria-label="${e(ui(label))}" title="${e(ui(label))}" ${section===key?'aria-current="page"':''}>${icon({hub:'org',studio:'studio',home:'grid',chat:'chat',tasks:'pulse',library:'library',settings:'settings'}[key])}<span>${e(ui(label))}</span></a>`;
 const more=t('navigation.more',ui('More'));
 return {sidebar:top.map((item,i)=>link(item,i>=4)).join('')+`<details class="personal-nav-more"><summary aria-label="${e(more)}" ${['hub','library','settings'].includes(section)?'class="is-current"':''}>${icon('more')}<span>${e(more)}</span></summary><nav aria-label="${e(t('navigation.moreSections','More sections'))}">${top.slice(4).map(item=>link(item)).join('')}</nav></details>`,subnav:children.length?`<nav class="local-subnav" aria-label="${e(ui(section+' pages'))}" >${children.map(([path,label])=>`<a href="#${paths13[path]||path}" ${active(path)?'aria-current="page"':''}>${e(ui(label))}</a>`).join('')}</nav>`:'',section};
}
export function status13(code){return ({waiting_docker:"Waiting for Docker",partial:"Partial result",queued:"Queued",running:"Running",awaiting_input:"Waiting for your answer",waiting_resources:"Waiting for resources",needs_review:"Status needs checking",succeeded:"Completed",failed:"Failed",cancel_requested:"Stopping",cancelled:"Cancelled",expired:"Expired"})[code]||"Status unknown";}
export function reason13(code){return ({owned_solution_environment_unprepared:"Set up the environment for this solution. Saved requests and tests are kept.",fixed_backend_qualification81_succeeded:"The result passed the saved tests. Open the file or create a new task.",execution_disabled:"Execution is stopped. Tasks stay queued.",queue_paused:"Queue paused.",resource_wait:"Resources need checking.",resource_wait_expired:"The wait expired. Open the task to continue explicitly.",telemetry_unknown:"Resource data is unavailable.",telemetry_stale:"Resource data is outdated.",backend_unselected:"Choose an execution environment.",desired_backend_not_qualified:"The selected environment needs checking.",no_trusted_dependency_preparation_evidence:"Dependencies are not prepared.",planned_budget_only_no_admission_or_reservation:"Resources have not been checked or reserved.",no_qualified_solution_security_isolation:"An isolated environment has not been prepared.",solution_tests_not_run:"Solution tests have not run.",full11_hr11_unaccepted_full12_execution_unqualified:"This is the status when the request was saved. Current readiness is shown separately.",exact_solution_full_manifest_and_suite_digests_verified:"Exact versions and references verified.",bounded_metadata_validated_not_executed:"Saved metadata checked. No code was executed.",solution_archived:"Solution archived. Existing requests are kept."})[code]||"Open Diagnostics to see the reason and check the item.";}
export function capabilityBanner13(value){return value?.capabilities?.solutions12?.live_ready?'Solution setup is available.':'Solution setup needs checking. Open Diagnostics for details.';}
export function taskFilter13(tasks,{search='',status='all',archived=false}={}){
 const q=String(search).slice(0,256).toLocaleLowerCase('en-US');
 return tasks.filter(t=>(archived===true?t.archived===true:archived==='all'||!t.archived||!['succeeded','failed','cancelled','expired'].includes(t.state)||(t.effect_hold_refs||[]).length>0)&&(status==='all'||t.state===status)&&(!q||String(t.original_request||'').toLocaleLowerCase('en-US').includes(q)));
}
export function boundedText13(value,limit=8192){const text=String(value??'');return e(text.slice(0,limit))+(text.length>limit?"\n… Showing a limited excerpt.":'');}
export function taskList13(tasks,empty="No tasks yet.",options={}) {
 return taskTable(tasks,{label:status13,empty,...options});
}
export class Overview13 {
 constructor(client,h){this.client=client;this.h=h;this.reset();}
 reset(){this.seq=(this.seq||0)+1;this.sources={};this.busy=false;this.remaining=0;this.next=0;this.delay=2000;}
 retire(){this.seq++;this.busy=false;this.remaining=0;}
 async enter(){this.remaining=3;this.delay=2000;await this.refresh();}
 async refresh(){
  if(this.busy)return;const owner=this.h.owner(),seq=++this.seq;this.busy=true;this.h.render();
  const paths={tasks:'/tasks',schedules:'/schedules',resources:'/resources'};
  const result=await Promise.allSettled(Object.values(paths).map(p=>this.client.call(p)));
  if(seq!==this.seq||!this.h.owns(owner))return;
  if(result.some(x=>x.status==='rejected'&&this.h.auth(x.reason,owner)))return;
  for(const [i,key] of Object.keys(paths).entries()){
   const item=result[i],previous=this.sources[key];
   this.sources[key]=item.status==='fulfilled'?{data:item.value,at:Date.now(),state:'fresh'}:{data:previous?.data,at:previous?.at,state:previous?.data?'stale':'unavailable',error:item.reason?.code||'connection_lost'};
  }
  this.busy=false;this.next=Date.now()+this.delay;this.delay=Math.min(this.delay*2,16000);this.h.render();
 }
 async tick(){if(this.remaining>0&&!this.busy&&Date.now()>=this.next){this.remaining--;await this.refresh();}}
 page(){return `<section class="local-card"><h2>${interfaceText("Home")}</h2><p>${interfaceText("Run your Python solutions on this computer.")}</p><a href="#home">${interfaceText("Open Home")}</a></section>`;}
}
