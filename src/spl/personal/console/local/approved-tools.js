import {ui as interfaceText} from './ui-copy.js';
/** Registry MCP configuration. Tokens live only in the new-connection view. */
import {escapeText as e,operationKey} from './client.js';
import {ModelAPIScreen} from './model-api.js';
export class ApprovedToolsScreen {
  constructor(client,hooks){this.client=client;this.h=hooks;this.api=new ModelAPIScreen(client,hooks);this.reset();}
  reset(){this.api.reset();this.tab='tools';this.configuration=null;this.tools=[];this.functions=[];this.connections=[];this.newConfig=null;this.error='';this.formError='';this.draft={name:'',expires:'3600',versions:[]};this.busy=false;}
  retire(){this.newConfig=null;this.busy=false;this.api.retire();}
  handles(route){return this.h.supported?.()!==false&&route==='mcp'&&(this.h.query?.()||new URLSearchParams()).get('mode')!=='advanced';}
  async enter(){
    if(this.tab==='models'){await this.api.enter();return;}
    const owner=this.h.owner();
    try{
      const [configuration,tools,functions,connections,agents]=await Promise.all(['/registry/mcp/config','/registry/mcp/tools','/functions','/registry/mcp/connections','/agents'].map(path=>this.client.call(path)));
      if(!this.h.owns(owner))return;
      const versions=await Promise.all((Array.isArray(functions)?functions:[]).map(f=>this.client.call('/functions/'+f.id+'/versions')));
      if(!this.h.owns(owner))return;
      this.configuration=configuration;this.tools=tools;this.connections=connections;
      this.functions=[...versions.flat().filter(f=>f.state==='approved'&&(f.provenance==='owner'||f.trust_mode==='docker_sandbox')),...agents.filter(a=>a.state==='approved').map(a=>({...a,function_ref:a.agent_ref}))];this.error='';
    }catch(error){if(!this.client.isSessionLoss(error)&&this.h.owns(owner))this.error=error.publicMessage||'Functions could not be read. Check the connection to Personal.';}
    finally{if(this.h.owns(owner))this.h.render();}
  }
  selected(){return this.functions.filter(f=>this.draft.versions.includes(f.id));}
  scopeHint(){const n=this.selected().length;return !n?interfaceText('Select at least one approved Function or Agent version (up to 16).'):n>16?interfaceText('Select no more than 16 versions.'):n+' approved version(s) selected.';}
  canCreate(){return !this.busy&&!!this.draft.name.trim()&&this.selected().length>0&&this.selected().length<=16;}
  input(target){
    if(this.tab==='models')return this.api.input(target);
    const form=target.closest?.('form');if(form?.id!=='registry-mcp-create')return false;
    if(target.name==='version')this.draft.versions=target.checked?[...new Set([...this.draft.versions,target.value])]:this.draft.versions.filter(id=>id!==target.value);
    else if(['name','expires'].includes(target.name))this.draft[target.name]=target.value;
    else return false;
    this.formError='';const submit=form.querySelector('button[type="submit"]'),hint=form.querySelector('#registry-mcp-scope-help'),error=form.querySelector('#registry-mcp-form-error');
    if(submit)submit.disabled=!this.canCreate();if(hint)hint.textContent=this.scopeHint();if(error){error.textContent='';error.hidden=true;}
    return true;
  }
  async create(form){
    if(form.id==='model-api-create'){await this.api.create(form);return;}
    if(this.busy)return;const owner=this.h.owner(),data=new FormData(form);
    this.draft={name:String(data.get('name')||''),expires:String(data.get('expires')||'3600'),versions:data.getAll('version')};
    const refs=this.selected().map(f=>f.function_ref);
    this.formError=!this.draft.name.trim()?'Enter a name for this connection.':!refs.length||refs.length>16?'Select 1–16 approved Function or Agent versions.':'';
    if(this.formError){this.h.render();if(typeof document!=='undefined')document.querySelector(this.draft.name.trim()?'#registry-mcp-create input[name="version"]':'#registry-mcp-create input[name="name"]')?.focus();return;}
    this.busy=true;this.error='';this.h.render();
    try{
      const saved=await this.client.call('/registry/mcp/connections',{method:'POST',body:{operation_id:operationKey(),name:this.draft.name,exports:refs,expires_seconds:Number(this.draft.expires)}});
      if(!this.h.owns(owner))return;
      const configuration=await this.client.call('/registry/mcp/connections/'+saved.id+'/config');
      if(!this.h.owns(owner))return;
      this.newConfig=configuration;this.draft={name:'',expires:'3600',versions:[]};await this.enter();
    }catch(error){if(this.h.owns(owner)&&!this.client.isSessionLoss(error))this.formError=error.code==='invalid_schema'?'Check the connection name, select 1–16 approved versions and choose an expiry. Your entries are kept.':error.publicMessage||'Connection could not be created. Your entries are kept. Check its saved status before trying again.';}
    finally{if(this.h.owns(owner)){this.busy=false;this.h.render();if(this.formError&&typeof document!=='undefined')document.getElementById('registry-mcp-form-error')?.focus();}}
  }
  async action(action,id){
    if(action==='api-tab'||action==='tools-tab'){if(this.busy||this.api.busy)return;this.newConfig=null;this.api.retire();this.tab=action==='api-tab'?'models':'tools';await this.enter();return;}
    if(action.startsWith('api-')){await this.api.action(action.slice(4),id);return;}
    const owner=this.h.owner();
    if(action==='hide'){this.newConfig=null;this.h.render();return;}
    try{
      if(action==='copy'&&this.newConfig)await navigator.clipboard.writeText(JSON.stringify(this.newConfig,null,2));
      if(action==='revoke'){await this.client.call('/registry/mcp/connections/'+id+'/revoke',{method:'POST',body:{operation_id:operationKey()}});if(!this.h.owns(owner))return;this.newConfig=null;await this.enter();}
    }catch(error){if(this.h.owns(owner)&&!this.client.isSessionLoss(error)){this.error=error.publicMessage||'The action could not be completed.';this.h.render();}}
  }
  tabs(){return `<nav class="local-segments" aria-label="${interfaceText("Integration type")}"><button class="button secondary" data-registry-mcp="tools-tab" aria-pressed="${this.tab==='tools'}" ${this.busy||this.api.busy?'disabled':''}>${interfaceText("Functions and Agents · MCP")}</button><button class="button secondary" data-registry-mcp="api-tab" aria-pressed="${this.tab==='models'}" ${this.busy||this.api.busy?'disabled':''}>${interfaceText("Model API")}</button></nav>`;}
  page(){if(this.tab==='models')return `<div class="local-section-stack">${this.tabs()}${this.api.page()}</div>`;return `<div class="local-section-stack">${this.tabs()}<section class="local-card local-section-stack">
    <header class="local-section"><h2>${interfaceText("Approved Functions and Agents over MCP")}</h2><p>${interfaceText("Only explicitly approved versions are exposed. Each Function keeps its reviewed execution mode: native Docker sandbox, owner code on this computer, or separately consented host code. Agents retain the execution modes and approvals of their pinned Functions. Calls appear in Tasks.")}</p></header>
    ${this.error?`<p role="alert">${e(this.error)}</p>`:''}
    <section class="local-section"><h3>${interfaceText("Client configuration · stdio")}</h3><p>${interfaceText("Keep Personal running. Add this configuration to Claude Desktop or Cursor, then reconnect.")}</p><pre class="local-text">${e(this.configuration?JSON.stringify(this.configuration,null,2):'Reading configuration…')}</pre></section>
    <section class="local-section"><h3>${interfaceText("Available tools")}</h3>${this.tools.length?`<ul>${this.tools.map(tool=>`<li>${e(tool.name)}<p>${e(tool.description)}</p><details><summary>${interfaceText("Inputs")}</summary><pre class="local-text">${e(JSON.stringify(tool.inputSchema,null,2))}</pre></details></li>`).join('')}</ul>`:`<p>${interfaceText("No approved Functions yet.")}</p>`}</section>
    <section class="local-section"><h3>${interfaceText("Loopback HTTP connections")}</h3><p>${interfaceText("Each connection pins the selected approved versions. Revoking it immediately refuses new requests.")}</p><form id="registry-mcp-create" class="local-form"><label class="local-field">${interfaceText("Name")}<input name="name" required maxlength="100" placeholder="${interfaceText("My MCP client")}" value="${e(this.draft.name)}" ${this.busy?'disabled':''}></label><label class="local-field">${interfaceText("Expires after")}<select name="expires" ${this.busy?'disabled':''}><option value="3600" ${this.draft.expires==='3600'?'selected':''}>1 hour</option><option value="86400" ${this.draft.expires==='86400'?'selected':''}>24 hours</option></select></label><fieldset aria-describedby="registry-mcp-scope-help" ${this.busy?'disabled':''}><legend>${interfaceText("Functions, Agents and versions (up to 16)")}</legend><p id="registry-mcp-scope-help" role="status">${e(this.scopeHint())}</p>${this.functions.map(f=>`<label class="agent-choice"><input type="checkbox" name="version" value="${e(f.id)}" ${this.draft.versions.includes(f.id)?'checked':''}>${e(f.name)} · Version ${e(f.version)}</label>`).join('')||`<p>${interfaceText("Approve a Function or Agent version first.")}</p>`}</fieldset><p id="registry-mcp-form-error" role="alert" tabindex="-1" ${this.formError?'':'hidden'}>${e(this.formError)}</p><div class="local-actions"><button type="submit" class="button primary" aria-describedby="registry-mcp-scope-help" ${this.canCreate()?'':'disabled'}>${this.busy?interfaceText('Creating connection…'):interfaceText('Create connection')}</button></div></form>
    ${this.newConfig?`<section class="local-section" aria-label="${interfaceText("New connection configuration")}"><h3>${interfaceText("Save this configuration now")}</h3><p>Its bearer token grants access to the selected Functions. This configuration is shown here once; it disappears when you leave or close it.</p><pre class="local-text">${e(JSON.stringify(this.newConfig,null,2))}</pre><div class="local-actions"><button class="button secondary" data-registry-mcp="copy">${interfaceText("Copy configuration")}</button><button class="button secondary" data-registry-mcp="hide">${interfaceText("Close configuration")}</button></div></section>`:''}
    <ul>${this.connections.map(c=>`<li>${e(c.name)} · ${c.revoked?'Revoked':c.expires_at*1000<=Date.now()?'Expired':'Active'} · ${e(new Date(c.expires_at*1000).toLocaleString('en-US'))}${!c.revoked?` <button class="button secondary" data-registry-mcp="revoke" data-id="${e(c.id)}">${interfaceText("Revoke")}</button>`:''}</li>`).join('')}</ul></section>
    <footer class="local-actions"><a class="button secondary" href="#library/functions">${interfaceText("Open Functions")}</a></footer><details class="local-section"><summary>${interfaceText("Advanced")}</summary><a href="#mcp?mode=advanced">${interfaceText("VM integrations")}</a></details></section></div>`;}
}
