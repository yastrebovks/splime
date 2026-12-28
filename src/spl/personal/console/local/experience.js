import {ui as interfaceText} from './ui-copy.js';
import {translated} from './ui-copy.js';
/** Guided front end over the existing setup actions; never auto-prepares. */
import {escapeText as e,operationKey} from './client.js';
import {humanBytes} from './density.js';
import {gpuSetup} from './gpu.js';
const providers=[
 ['OpenAI','https://api.openai.com/v1','openai'],
 ['Google Gemini','https://generativelanguage.googleapis.com/v1beta/openai','minimal'],
 ['Anthropic Claude','https://api.anthropic.com/v1','minimal'],
 ['Mistral AI','https://api.mistral.ai/openai/v1','minimal'],
 ['Groq','https://api.groq.com/openai/v1','minimal'],
 ['DeepSeek','https://api.deepseek.com/v1','minimal']
];
const label=(ru,en)=>translated(en)??(globalThis.document?.documentElement?.lang?.startsWith('ru')?ru:en);
const steps=['Python environment','Graphics','Docker sandbox','Where should models run?','Starter model','Server connection (optional)','Ready to go'];
export class ExperienceScreen {
 constructor(client,h){this.client=client;this.h=h;this.reset();}
 reset(){this.transitioning=false;this.state=null;this.recovery=null;this.modelPlacement='docker';this.hostConfirmed=false;this.placementSaved=false;this.open=false;this.error='';this.serverResult=null;this.serverTesting=false;this.serverSequence=0;this.serverDraft={};this.desktop=null;this.returnFocus=null;this.starters=[];this.providerModels=[];this.providers=[];this.providerResult='';this.providerResults={};this.removeProvider=null;}
 async offer(){const session=this.client.session;const state=await this.client.call('/experience/setup/offer',{method:'POST',body:{}});if(this.client.session!==session)return;this.state=state;this.recovery=state.recovery;if(state.open)await this.show();}
 recoveryBanner(){const n=this.recovery;if(!n)return '';return `<section class="local-message" role="status" aria-label="${interfaceText("Previous session recovery")}"><h2>${interfaceText("Personal recovered after an unexpected stop")}</h2><p>${e(new Date(n.started_at*1000).toLocaleString('en-US'))} · ${e(n.reason)}</p>${n.cleanup.map(m=>`<p>${e(m.profile_id)} · ${e(m.message)}</p>`).join('')}<p>${interfaceText("Use GPU, reduce context, choose a smaller model, or close other apps.")}</p><button class="button secondary" data-recovery-dismiss>${interfaceText("Dismiss")}</button></section>`;}
 input(t){
  if(t.id==='provider-template'){
   const [name,url,protocol]=providers[t.value]||['','','compatible'],f=t.form.elements;
   f.namedItem('name').value=name;f.base_url.value=url;f.protocol.value=protocol;
   f.api_key.value='';f.studio_model.value='';f.confirm_studio.checked=false;
   return true;
  }
  if(t.name==='base_url'&&t.form?.id==='remote-provider'){t.form.elements.api_key.value='';return true;}
  if(!t.dataset?.setupPlacement)return false;if(t.dataset.setupPlacement==='host')this.hostConfirmed=t.checked;else this.modelPlacement=t.value;this.placementSaved=false;this.h.render();return true;}
 async show(){
  const session=this.client.session;this.returnFocus=document.activeElement;this.open=true;this.loading=true;this.error='';this.h.render();
  try{
   const state=await this.client.call('/experience/setup');if(this.client.session!==session)return;this.state=state;this.modelPlacement=state.model_placement||this.modelPlacement;
   const results=await Promise.allSettled([this.h.python.enter('setup'),this.client.call('/experience/starter-status')]);
   if(this.client.session!==session)return;
   this.starterStatus=results[1].status==='fulfilled'?results[1].value:null;this.starters=this.starterStatus?.models||[];
   this.setupErrors={};
   if(results[0].status==='rejected')this.setupErrors.python='Python setup status could not be read.';
   if(results[1].status==='rejected')this.setupErrors.starters='Starter suggestions could not be read.';
  }finally{if(this.client.session===session){this.loading=false;this.h.render();queueMicrotask(()=>document.getElementById('setup-wizard-title')?.focus());}}
 }
 async action(action){
  if(this.transitioning)return;
  const session=this.client.session;this.error='';
  const move=['back','next','skip','finish','dismiss','close','model-placement'].includes(action);
  if(move){this.transitioning=true;this.h.render();}
  try{
   if(action==='open'){await this.show();return;}
   if(action==='close'&&!this.state){this.open=false;this.h.render();return;}
   if(action==='next'&&this.state.step===3){await this.client.call('/local-ai/runtimes/llama.cpp/placement',{method:'PUT',body:{placement:this.modelPlacement,engine_version:'b12722',risk_tier:'A',confirmations:this.modelPlacement==='host'&&this.hostConfirmed?['host_not_isolated']:[],scope:'engine'}});this.placementSaved=true;this.starterStatus=await this.client.call('/experience/starter-status');this.starters=this.starterStatus.models;}
   if(action==='back'){this.state=await this.client.call('/experience/setup',{method:'POST',body:{step:Math.max(0,this.state.step-2),action:'next'}});}
   if(['next','skip','finish','dismiss','close'].includes(action)){
    this.state=await this.client.call('/experience/setup',{method:'POST',body:{step:this.state.step,action}});
    if(['finish','dismiss','close'].includes(action)){this.open=false;queueMicrotask(()=>this.returnFocus?.isConnected?this.returnFocus.focus():document.querySelector('[data-setup="open"]')?.focus());}
   }
   if(action==='starter-refresh'){this.starterStatus=await this.client.call('/experience/starter-status');this.starters=this.starterStatus.models;this.h.render();return;}
   if(action==='model-placement'){await this.client.call('/local-ai/runtimes/llama.cpp/placement',{method:'PUT',body:{placement:this.modelPlacement,engine_version:'b12722',risk_tier:'A',confirmations:this.modelPlacement==='host'&&this.hostConfirmed?['host_not_isolated']:[],scope:'engine'}});this.placementSaved=true;this.starterStatus=await this.client.call('/experience/starter-status');this.starters=this.starterStatus.models;}
   if(action==='desktop-install'){this.desktop=await this.client.call('/desktop/install',{method:'POST',body:{}});}
   if(action==='rescan'){await this.h.python.action('rescan-hardware');}
  }catch(err){this.error=err.publicMessage||'Setup could not be updated. Your local features remain available.';}
  finally{if(move&&this.client.session===session)this.transitioning=false;}
  if(this.client.session===session)this.h.render();
 }
 async server(form,connect=false){const data=new FormData(form),body=Object.fromEntries(['server_url','user_token','machine_token','machine_id','display_name'].map(k=>[k,data.get(k)||''])),sequence=++this.serverSequence,session=this.client.session;
  form.querySelectorAll('input[type=password]').forEach(el=>{el.value='';});
  this.serverDraft={server_url:body.server_url,machine_id:body.machine_id,display_name:body.display_name};this.serverResult=null;this.serverTesting=true;this.h.render();
  let result;try{result=await this.client.call('/experience/server/'+(connect?'connect':'test'),{method:'POST',body,timeoutMs:25000});}
  catch(err){result={ok:false,message:err.publicMessage||'Connection could not be tested. Check the URL and tokens.'};}
  if(sequence!==this.serverSequence||session!==this.client.session)return;
  this.serverResult=result;this.serverTesting=false;this.h.render();
 }
 serverForm(){return `<section class="local-card" aria-label="${interfaceText("Connect to a server")}"><h3>${interfaceText("Connect to a splime server (optional)")}</h3><p>${interfaceText("Connect to see linked devices and send remote runs. Local files, history and secrets stay here unless you explicitly send selected inputs to a remote task. Local features work without a server.")}</p><p>${interfaceText("Enter tokens only in this trusted connection form; they are stored in the secret store. Get a worker token in")} <a href="https://splime.io/app/#workers" target="_blank" rel="noreferrer">${interfaceText("Console → Workers → Connect Worker")}</a> ${interfaceText("and an")} <a href="https://splime.io/app/#tokens" target="_blank" rel="noreferrer">${interfaceText("account token")}</a>.</p><form id="setup-server" class="local-form"><label>${interfaceText("Server URL")}<input name="server_url" type="url" required value="${e(this.serverDraft.server_url||'https://splime.io/api')}" autocomplete="off"></label><label>${interfaceText("Account token")}<input name="user_token" type="password" required autocomplete="off" spellcheck="false"></label><label>${interfaceText("Worker token")}<input name="machine_token" type="password" required autocomplete="off" spellcheck="false"></label><label>${interfaceText("Machine ID (if supplied with the worker token)")}<input name="machine_id" value="${e(this.serverDraft.machine_id||'')}" autocomplete="off" placeholder="${interfaceText("machine-…")}"></label><label>${interfaceText("Device name")}<input name="display_name" value="${e(this.serverDraft.display_name||'')}" placeholder="${interfaceText("This computer")}" autocomplete="off"></label><div class="local-actions"><button class="button secondary" type="submit" ${this.serverTesting?'disabled':''}>${interfaceText("Test connection")}</button><button class="button secondary" type="submit" value="connect" ${this.serverTesting?'disabled':''}>${interfaceText("Connect and save")}</button></div></form>${this.serverTesting?`<p role="status" aria-busy="true"><span class="personal-spinner" aria-hidden="true"></span>${interfaceText("Testing connection…")}</p>`:''}${this.serverResult?`<p role="status">${e(this.serverResult.message||(this.serverResult.ok?'Connected. This device is available in Devices.':'Could not connect. Check the URL and tokens.'))}</p>`:''}</section>`;}
 wizard(){if(!this.open)return '';if(this.loading||!this.state)return `<div class="personal-modal-backdrop"><section class="personal-dialog personal-wizard" role="dialog" aria-modal="true" aria-labelledby="setup-wizard-title"><h2 id="setup-wizard-title" tabindex="-1">${interfaceText("Set up splime on this computer")}</h2>${this.loading?`<p role="status">${interfaceText("Reading saved setup…")}</p>`:`<p role="alert">${e(this.error||'Setup could not be read. Your current features remain available.')}</p><button class="button secondary" data-setup="open">${interfaceText("Try again")}</button>`}<button class="button secondary" data-setup="close">${interfaceText("Close setup")}</button></section></div>`;const s=this.state.step,p=this.h.python,hardware=p.hardware,models=this.starters,setupErrors={...this.setupErrors,...p.setupErrors,...(p.error?{python:p.error}:{})};if(!p.error)delete setupErrors.python;
 const pages=[`<h3>Python environment · ${p.environment?.state==='ready'?'Ready':'Needs setup'}</h3><p>${interfaceText("Run your own approved Python functions on this computer.")}</p>${p.environment?.state==='ready'?'<p>Python is ready. Add a function in Library → Functions.</p>':`<button class="button secondary" data-python-action="setup">${interfaceText("Set up Python")}</button>`}`,
  `${gpuSetup(hardware,p.cudaBuild,p.gpuModels||[])}${!hardware?`<p role="status">${p.hardwareState==='error'?'Hardware detection failed. Retry to check GPU availability.':'Hardware detection is loading; GPU availability is not known yet.'}</p>`:''}<p>${interfaceText("The Graphics rescan above also refreshes this setup step.")}</p>`,
  `<h3>Docker sandbox · ${p.docker?.available?'Available':'Needs setup'}</h3><p>${interfaceText("Generated or external code runs in a Docker sandbox after your approval. Your own trusted functions do not require Docker.")}</p><p>${e(p.docker?.reason||p.docker?.message||'Check Docker in Setup. splime does not install Docker automatically.')}</p><a href="https://docs.docker.com/get-started/get-docker/" target="_blank" rel="noreferrer">${interfaceText("Docker installation instructions")}</a>`,
  `<h3>${interfaceText("Where should models run?")}</h3><label><input type="radio" name="setup-placement" data-setup-placement="placement" value="docker" ${this.modelPlacement==='docker'?'checked':''}>${interfaceText("In Docker · Recommended")}</label><p>Models run in an isolated runtime with no network and read-only model files.${hardware?.os==='Darwin'||hardware?.platform?.os==='Darwin'?'<strong> Docker on macOS is CPU-only; host Metal is a separate placement.</strong>':''}</p><label><input type="radio" name="setup-placement" data-setup-placement="placement" value="host" ${this.modelPlacement==='host'?'checked':''}>${interfaceText("On this computer · At your own risk")}</label>${this.modelPlacement==='host'?`<p>${interfaceText("Uses available Metal, CUDA, Vulkan or CPU. This runtime has your user permissions and is not isolated.")}</p><label><input type="checkbox" data-setup-placement="host" ${this.hostConfirmed?'checked':''}>${interfaceText("I understand this runtime is not isolated and I accept the risk.")}</label>`:''}<button class="button secondary" data-setup="model-placement" ${this.modelPlacement==='host'&&!this.hostConfirmed?'disabled':''}>${interfaceText("Confirm model placement")}</button>${this.placementSaved?`<p role="status">${interfaceText("Model placement saved.")}</p>`:''}`,
  `<h3>${interfaceText("Choose a starter model")}</h3><p>${interfaceText("Start with an already cached model where possible. These suggestions fit current free memory. Review current free memory, exact files and licenses in Models before agreeing to download.")}</p>${models.map(m=>`<p><strong>${e(m.title)}</strong> · ${humanBytes(m.files.reduce((n,f)=>n+f.bytes,0))} · ${e(m.license)} · ${e(m.state==='ready'?'Ready':m.state==='in_cache'?'In cache':'Not downloaded')}</p><p>${e(m.recommendation_reason)}</p>`).join('')||`<p role="status">${e(this.starterStatus?.message||'Starter suggestions could not be confirmed. Retry, or review Graphics and placement.')}</p><button class="button secondary" data-setup="starter-refresh">${interfaceText("Check suggestions again")}</button>`}<a class="button secondary" href="#models" data-setup-leave>${interfaceText("Review models and download")}</a>`,this.serverForm(),
  `<h3>${interfaceText("What works now")}</h3><ul><li>Functions: ${p.environment?.state==='ready'?'Python ready — Library → Functions':'finish Python setup to run your functions'}</li><li>Chat: ${models.some(m=>m.state==='ready')?'a starter model is ready — open Chat':'verify and set up a model in Library → Models, or add a remote provider'}</li><li>${interfaceText("Setup can be reopened at any time in Settings.")}</li></ul><h3>${interfaceText("Open splime from your desktop")}</h3><p>${interfaceText("Install a launcher for this Python environment and Personal home. Autostart stays off. The optional desktop extra adds a tray icon and app window when available.")}</p><button class="button secondary" data-setup="desktop-install">${interfaceText("Install desktop launcher")}</button>${this.desktop?`<p role="status">${interfaceText("Launcher installed in your Applications. You can uninstall it with splime-personal desktop uninstall.")}</p>`:''}`];
 const disabled=this.transitioning?'disabled':'';
 return `<div class="personal-modal-backdrop"><section class="personal-dialog personal-wizard" role="dialog" aria-modal="true" aria-labelledby="setup-wizard-title" ${this.transitioning?'aria-busy="true"':''}><header><h2 id="setup-wizard-title" tabindex="-1">${interfaceText("Set up splime on this computer")}</h2><button class="button secondary" data-setup="close" ${disabled} data-render-key="setup-close" aria-label="${interfaceText("Close setup")}">${interfaceText("Close")}</button></header><p>Step ${s+1} of ${steps.length} · ${steps[s]}</p><progress max="7" value="${s+1}" aria-label="${interfaceText("Setup progress")}"></progress>${this.error?`<p role="alert">${e(this.error)}</p>`:''}${Object.entries(setupErrors).map(([name,message])=>`<p role="alert">${e(name)}: ${e(message)}</p>`).join('')}${Object.keys(setupErrors).length?`<button class="button secondary" data-setup="open">${interfaceText("Retry setup information")}</button>`:''}${pages[s]}<footer class="local-actions">${s?`<button class="button secondary" data-setup="back" ${disabled} data-render-key="setup-back">${interfaceText("Back")}</button>`:''}${s<6?`<button class="button secondary" data-setup="skip" ${disabled} data-render-key="setup-skip">${interfaceText("Skip this step")}</button><button class="button primary" data-setup="next" ${disabled} data-render-key="setup-next">${interfaceText("Next")}</button>`:`<button class="button primary" data-setup="finish" ${disabled} data-render-key="setup-finish">${interfaceText("Finish setup")}</button>`}<button class="button secondary" data-setup="dismiss" ${disabled} data-render-key="setup-dismiss">Don't show again</button></footer></section></div>`;
 }
 async loadProviders(){this.providers=await this.client.call('/chat-providers');this.h.render();}
 async saveProvider(form){const data=new FormData(form),body=Object.fromEntries(['name','base_url','api_key','protocol','planning','studio_model'].map(k=>[k,data.get(k).trim()]));
  body.confirm_studio=data.has('confirm_studio');
  if(body.studio_model&&!body.confirm_studio){const box=form.elements.confirm_studio;box.closest('details').open=true;box.required=true;box.reportValidity();box.required=false;return;}
  form.querySelector('[name=api_key]').value='';try{await this.client.call('/chat-providers',{method:'POST',body});form.reset();this.providerResult=label('Подключение сохранено. Обновите список моделей или укажите ID в чате.','Provider saved. Refresh the model list or enter a model ID in Chat.');await this.loadProviders();}catch(err){this.providerResult=err.publicMessage||'The provider could not be saved.';this.h.render();}}
 remoteForm(){
  const tr=label;
  return `<section class="local-card remote-setup"><h2>${tr('Внешние модели','Remote models')}</h2>
  <p>${tr('Планируйте в облаке и сохраняйте процессы на этом компьютере. Нужен ключ API провайдера. За запросы может взиматься плата.','Plan in the cloud and save workflows on this computer. Bring a provider API key. Usage charges may apply.')}</p>
  ${this.providerResult?`<p role="status">${e(this.providerResult)}</p>`:''}
  ${this.providers.map(p=>`<article class="remote-connection"><h3>${e(p.name)}</h3>
  <p>${e(p.base_url)} · ${e(p.protocol||'compatible')} · ${e(p.planning||'tools')}${p.studio_model?` · Studio ↗ ${e(p.studio_model)}`:''}</p>
  <div class="local-actions"><a class="button primary" href="#chat">${tr('Перейти в чат','Open Chat')}</a>
  <button class="button secondary" data-chat-provider="test" data-id="${e(p.id)}">${tr('Обновить список моделей','Test connection')}</button>
  <button class="button secondary" data-chat-provider="delete" data-id="${e(p.id)}">${tr('Отключить','Remove provider')}</button></div>
  <details class="probe-model"><summary>${tr('Проверить возможности модели','Test model capabilities')}</summary>
  <div class="local-form"><label>${tr('Идентификатор модели','Model ID')}<input id="probe-model-${e(p.id)}" maxlength="256" list="probe-options-${e(p.id)}" value="${e(p.probes?.[0]?.model||p.studio_model||'')}" required></label>
  <datalist id="probe-options-${e(p.id)}">${(p.models||[]).map(id=>`<option value="${e(id)}"></option>`).join('')}</datalist>
  <label>${tr('Что проверить','Capability')}<select id="probe-feature-${e(p.id)}">
  <option value="text">${tr('Потоковый текст','Streaming text')}</option><option value="json">${interfaceText("JSON")}</option><option value="tools">${tr('Вызов инструмента','Tool call')}</option></select></label>
  <p>${tr('Один тестовый запрос до 256 токенов ответа. Возможна оплата. История и файлы остаются на устройстве.','One synthetic request with up to 256 output tokens. Charges may apply. No chat history or files are sent.')}</p>
  <button class="button secondary" data-chat-provider="probe" data-id="${e(p.id)}">${tr('Отправить тестовый запрос','Send test request')}</button></div></details>
  ${(p.probes||[]).filter(r=>r.adapter===1).slice(0,6).map(r=>`<p>${e(r.model)} · ${e(r.feature)} · ${r.passed?tr('Подтверждено','Passed'):tr('Не подтверждено','Unconfirmed')+' · '+e(r.code)} · ${e(new Date(r.checked_at*1000).toLocaleString())}</p>`).join('')}
  ${this.providerResults[p.id]?`<p role="status">${e(this.providerResults[p.id])}</p>`:''}
  ${this.removeProvider===p.id?`<div role="group"><p>${tr('Удалить подключение и ключ? Чаты сохранятся. Связанные внешние шаги остановятся.','Remove this provider and key? Saved chats remain readable. Bound external steps will stop.')}</p>
  <button class="button secondary" data-chat-provider="confirm-delete" data-id="${e(p.id)}">${tr('Удалить подключение и ключ','Remove provider and key')}</button>
  <button class="button secondary" data-chat-provider="cancel-delete">${tr('Отмена','Keep provider')}</button></div>`:''}</article>`).join('')}
  <form id="remote-provider" class="local-form"><h3>${tr('Новое подключение','New connection')}</h3>
  <div class="remote-pair"><label>${tr('Провайдер','Provider')}<select id="provider-template">
  <option value="">${tr('Свой адрес API','Custom API endpoint')}</option>
  ${providers.map(([name],i)=>`<option value="${i}">${name}</option>`).join('')}</select></label>
  <label>${tr('Название подключения','Connection name')}<input name="name" required maxlength="100" placeholder="${tr('Рабочий аккаунт','Work account')}"></label></div>
  <label>${tr('Базовый адрес API','Base URL')}<input name="base_url" type="url" required placeholder="https://api.example.com/v1" autocomplete="off" spellcheck="false"></label>
  <label>${tr('Ключ API','API key')}<input name="api_key" type="password" required autocomplete="off" spellcheck="false"></label>
  <p class="local-muted">${tr('Проверьте адрес перед вводом ключа. Ключ хранится отдельно от чатов. Сохранение не отправляет запросов.','Check the address before entering your key. Keys are stored separately from chats. Saving makes no network request.')}</p>
  <details><summary>${tr('Протокол и планирование','Protocol and planning')}</summary>
  <label>${tr('Параметры Chat Completions','Chat Completions options')}<select name="protocol"><option value="compatible">${interfaceText("Compatible · max_tokens")}</option><option value="openai">${interfaceText("OpenAI · max_completion_tokens")}</option><option value="minimal">${tr('Минимум параметров','Minimal options')} · max_tokens</option></select></label>
  <label>${tr('Планирование задач','Task planning')}<select name="planning"><option value="json">${tr('JSON с проверкой в SPLIME','JSON with local validation')}</option><option value="tools">${tr('Вызовы инструментов','Tool calls')}</option></select></label>
  <p>${tr('Нужен потоковый ответ. Для создания функций нужна поддержка вызовов инструментов. Возможности зависят от модели.','Requires streaming. Creating functions also requires tool calls. Availability varies by model.')}</p></details>
  <details><summary>${tr('Модель для текстового шага Studio','Text model for Studio')}</summary>
  <label>${tr('ID модели для Studio','Studio model ID')}<input name="studio_model" maxlength="256" autocomplete="off" spellcheck="false"></label>
  <label class="remote-opt"><input name="confirm_studio" type="checkbox">${tr('Добавить модель в Studio. Перед отправкой текста я подтвержу каждый запуск вручную.','Make this model available in Studio. I will confirm each run that sends process text.')}</label></details>
  <button class="button primary">${tr('Сохранить подключение','Save provider')}</button></form></section>`;
 }
 async providerAction(action,id){try{
  if(action==='probe'){
   const model=document.getElementById('probe-model-'+id),feature=document.getElementById('probe-feature-'+id);
   if(!model.reportValidity()||this.probing)return;
   const button=model.closest('details').querySelector('button');
   this.probing=true;button.disabled=true;
   try{
    const result=await this.client.call('/chat-providers/'+id+'/probe',{method:'POST',body:{model:model.value.trim(),feature:feature.value,confirm:true},timeoutMs:47000});
    this.providerResults[id]=result.passed?label('Проверка пройдена','Test passed'):label('Проверка не пройдена','Test failed');
    await this.loadProviders();
   }finally{this.probing=false;button.disabled=false;}
   return;
  }
  if(action==='delete'){this.removeProvider=id;this.h.render();return;}if(action==='cancel-delete'){this.removeProvider=null;this.h.render();return;}if(action==='confirm-delete'){await this.client.call('/chat-providers/'+id,{method:'DELETE',body:{}});this.removeProvider=null;}else{const value=await this.client.call('/chat-providers/'+id+'/test',{method:'POST',body:{},timeoutMs:25000});this.providerResults[id]=label('Моделей в списке — '+value.models.length+'. Можно указать ID вручную.','Connection works · '+value.models.length+' models. You may also enter a model ID manually.');}await this.loadProviders();}catch(err){this.providerResults[id]=err.publicMessage||'The provider did not respond. Check the URL and key.';this.h.render();}}
}
