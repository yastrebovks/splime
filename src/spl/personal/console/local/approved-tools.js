/** Registry MCP configuration. Tokens live only in the new-connection view. */
import {escapeText as e,operationKey} from './client.js';
import {ModelAPIScreen} from './model-api.js';
export class ApprovedToolsScreen {
  constructor(client,hooks){this.client=client;this.h=hooks;this.api=new ModelAPIScreen(client,hooks);this.reset();}
  reset(){this.api.reset();this.tab='tools';this.configuration=null;this.tools=[];this.functions=[];this.connections=[];this.newConfig=null;this.error='';this.busy=false;}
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
      this.functions=[...versions.flat().filter(f=>f.state==='approved'&&f.provenance==='owner'),...agents.filter(a=>a.state==='approved').map(a=>({...a,function_ref:a.agent_ref}))];this.error='';
    }catch(error){if(!this.client.isSessionLoss(error)&&this.h.owns(owner))this.error=error.publicMessage||'Functions could not be read. Check the connection to Personal.';}
    finally{if(this.h.owns(owner))this.h.render();}
  }
  input(target){return this.tab==='models'&&this.api.input(target); }
  async create(form){
    if(form.id==='model-api-create'){await this.api.create(form);return;}
    if(this.busy)return;const owner=this.h.owner(),data=new FormData(form);this.busy=true;this.error='';
    const refs=data.getAll('version').map(id=>this.functions.find(f=>f.id===id)?.function_ref).filter(Boolean);
    try{
      const saved=await this.client.call('/registry/mcp/connections',{method:'POST',body:{operation_id:operationKey(),name:String(data.get('name')),exports:refs,expires_seconds:Number(data.get('expires'))}});
      if(!this.h.owns(owner))return;
      const configuration=await this.client.call('/registry/mcp/connections/'+saved.id+'/config');
      if(!this.h.owns(owner))return;
      this.newConfig=configuration;await this.enter();
    }catch(error){if(this.h.owns(owner)&&!this.client.isSessionLoss(error))this.error=error.publicMessage||'Connection could not be created. Check its saved status before trying again.';}
    finally{if(this.h.owns(owner)){this.busy=false;this.h.render();}}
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
  tabs(){return `<nav aria-label="Integration type"><button class="button secondary" data-registry-mcp="tools-tab" aria-pressed="${this.tab==='tools'}" ${this.busy||this.api.busy?'disabled':''}>Functions and Agents · MCP</button><button class="button secondary" data-registry-mcp="api-tab" aria-pressed="${this.tab==='models'}" ${this.busy||this.api.busy?'disabled':''}>Model API</button></nav>`;}
  page(){if(this.tab==='models')return this.tabs()+this.api.page();return this.tabs()+`<section class="local-card"><h2>Approved Functions and Agents over MCP</h2><p>Only your explicitly approved Functions are exposed. Calls run with your user permissions and appear in Tasks. Not a sandbox.</p>${this.error?`<p role="alert">${e(this.error)}</p>`:''}<h3>Client configuration · stdio</h3><p>Keep Personal running. Add this configuration to Claude Desktop or Cursor, then reconnect.</p><pre class="local-text">${e(this.configuration?JSON.stringify(this.configuration,null,2):'Reading configuration…')}</pre><h3>Available tools</h3>${this.tools.length?`<ul>${this.tools.map(tool=>`<li>${e(tool.name)}<details><summary>Inputs</summary><pre class="local-text">${e(JSON.stringify(tool.inputSchema,null,2))}</pre></details></li>`).join('')}</ul>`:'<p>No approved Functions yet.</p>'}<h3>Loopback HTTP connections</h3><p>Each connection pins the selected approved versions. Revoking it immediately refuses new requests.</p><form id="registry-mcp-create" class="local-form"><label>Name<input name="name" required maxlength="100" placeholder="My MCP client"></label><label>Expires after<select name="expires"><option value="3600">1 hour</option><option value="86400">24 hours</option></select></label><fieldset><legend>Functions, Agents and versions (up to 16)</legend>${this.functions.map(f=>`<label><input type="checkbox" name="version" value="${e(f.id)}">${e(f.name)} · Version ${e(f.version)}</label>`).join('')||'<p>Approve a Function version first.</p>'}</fieldset><button class="button primary" ${this.busy||!this.functions.length?'disabled':''}>Create connection</button></form>${this.newConfig?`<section aria-label="New connection configuration"><h3>Save this configuration now</h3><p>Its bearer token grants access to the selected Functions. This configuration is shown here once; it disappears when you leave or close it.</p><pre class="local-text">${e(JSON.stringify(this.newConfig,null,2))}</pre><button class="button secondary" data-registry-mcp="copy">Copy configuration</button><button class="button secondary" data-registry-mcp="hide">Close configuration</button></section>`:''}<ul>${this.connections.map(c=>`<li>${e(c.name)} · ${c.revoked?'Revoked':c.expires_at*1000<=Date.now()?'Expired':'Active'} · ${e(new Date(c.expires_at*1000).toLocaleString('en-US'))}${!c.revoked?` <button class="button secondary" data-registry-mcp="revoke" data-id="${e(c.id)}">Revoke</button>`:''}</li>`).join('')}</ul><a class="button secondary" href="#library/functions">Open Functions</a><details><summary>Advanced</summary><a href="#mcp?mode=advanced">VM integrations</a></details></section>`;}
}
